"""backend 崩了要能自己回来,音量要跟持久化值对上 —— 两条真机踩到的。

1. backend 崩掉(不是 bridge 挂)时必须有重启路径:两通道的 on_missing 都汇到
   `_ensure_backend`。加上 playback 的 `_loaded` 停在 True(它假设"bridge 与
   backend 同生共死"),之后每次 resume 都只是朝一个不存在的进程发命令 ——
   表现为"按播放键永远没反应",只能重启 plugin_loader。
2. bridge 只在用户拖音量 / clear_data 时下发 volume,启动路径从不发,而 backend 的
   player 组件自己默认满音量。于是重启后 UI 滑块显示持久化值(如 0.4)、实际却在
   100% 出声,MPRIS 的 Volume 属性也跟着偏。

运行:python -m unittest tests.test_player_selfheal
"""

import asyncio
import logging
import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "py_modules"))

decky_stub = types.ModuleType("decky")
decky_stub.DECKY_PLUGIN_DIR = "/tmp"
decky_stub.DECKY_PLUGIN_RUNTIME_DIR = "/tmp"
decky_stub.DECKY_PLUGIN_SETTINGS_DIR = "/tmp"
decky_stub.logger = logging.getLogger("test-decky")


async def _emit(*_a, **_k):
    pass


decky_stub.emit = _emit
sys.modules.setdefault("decky", decky_stub)
decky_stub = sys.modules["decky"]

import decky
import child_process
import music_settings
import supervision
import protocol  # noqa: E402
from bridge import Bridge
from ipc import Conn  # noqa: E402


class _LiveProc:
    returncode = None

    def kill(self):
        self.returncode = -9

    terminate = kill


class _PlayerConn:
    """够 _sync_player_volume / _ensure_backend 用的 player 通道替身。"""

    def __init__(self, connect=True):
        self.path = "/tmp/backend.sock"
        self.connected = asyncio.Event()
        if connect:
            self.connected.set()
        self.sent = []
        self.on_missing = None

    async def request(self, cmd, args=None, *, is_current=None):
        self.sent.append((cmd, args))
        return protocol.ChildResponse(1, True, {}, None)


def _bridge(volume=0.4, connect=True):
    b = Bridge()
    b.backend = Conn()
    b.player = _PlayerConn(connect=connect)  # 音量同步的落点替身(记录 sent)
    b.provider = b.backend.provider
    b.backend_proc = None
    b.backend_lock = asyncio.Lock()
    b.provider_lock = asyncio.Lock()
    b.provider_error = None
    b.player_failed = False
    b.settings = {"volume": volume}
    return b


class TestVolumeSyncOnSpawn(unittest.TestCase):
    def test_persisted_volume_is_pushed_after_spawn(self):
        """回归:不同步的话 UI 显示 40%、player 却在 100% 出声。"""
        b = _bridge(volume=0.4)
        asyncio.run(b._sync_player_volume())
        self.assertEqual(b.player.sent, [("volume", {"val": 0.4})])

    def test_default_volume_is_also_pushed(self):
        """默认 0.8 也得发 —— player 自己的默认是 1.0,不发就还是差着。"""
        b = Bridge()
        b.player = _PlayerConn()
        b.player_failed = False
        b.settings = {}
        asyncio.run(b._sync_player_volume())
        self.assertEqual(b.player.sent, [("volume", {"val": 0.8})])

    def test_not_synced_when_spawn_failed(self):
        b = _bridge()
        b.player_failed = True
        asyncio.run(b._sync_player_volume())
        self.assertEqual(b.player.sent, [])

    def test_never_connecting_player_does_not_hang_startup(self):
        """player 连不进来是它自己的问题,不该把启动挂死在这儿。"""
        b = _bridge(connect=False)
        saved = supervision.PLAYER_CONNECT_TIMEOUT
        supervision.PLAYER_CONNECT_TIMEOUT = 0.05
        try:
            asyncio.run(asyncio.wait_for(b._sync_player_volume(), 2))
        finally:
            supervision.PLAYER_CONNECT_TIMEOUT = saved
        self.assertEqual(b.player.sent, [])


class TestEnsureBackend(unittest.TestCase):
    def test_alive_and_connected_is_idempotent(self):
        """并发命令会连着调,不能每次都重开一个,也不重发音量同步。"""
        b = _bridge()
        b.backend_proc = _LiveProc()
        b.backend.connected.set()
        spawned = []

        async def spy(*a, **k):
            spawned.append(a)
            return _LiveProc()

        saved, child_process.spawn = child_process.spawn, spy
        try:
            asyncio.run(b._ensure_backend())
        finally:
            child_process.spawn = saved
        self.assertEqual(spawned, [])
        self.assertEqual(b.player.sent, [])

    def test_dead_backend_is_respawned_via_player_missing(self):
        b = _bridge()
        b.backend_proc = None  # 崩了

        async def spy(*_a, **_k):
            b.backend.connected.set()  # 真 backend spawn 后会连入 UDS
            return _LiveProc()

        saved_spawn, child_process.spawn = child_process.spawn, spy
        saved_bin, child_process.BIN = child_process.BIN, lambda n: "/tmp/" + n

        async def run():
            try:
                await b._player_missing()
            finally:
                await b.backend.close()

        try:
            asyncio.run(run())
        finally:
            child_process.spawn, child_process.BIN = saved_spawn, saved_bin
        self.assertIsNotNone(b.backend_proc)
        # 重开之后音量必须重新同步:新进程又是默认满音量
        self.assertEqual(b.player.sent, [("volume", {"val": 0.4})])

    def test_respawn_does_not_deadlock_on_its_own_lock(self):
        """_sync_player_volume 走 player.request,而 request 的 on_missing 就是本方法。
        锁内同步 = 自己等自己(asyncio.Lock 不可重入),必须在锁外做。"""
        b = _bridge()
        b.player.on_missing = b._ensure_backend  # 真实装配下的回环
        b.backend_proc = None

        async def spy(*_a, **_k):
            b.backend.connected.set()
            return _LiveProc()

        saved_spawn, child_process.spawn = child_process.spawn, spy
        saved_bin, child_process.BIN = child_process.BIN, lambda n: "/tmp/" + n

        async def run():
            try:
                await asyncio.wait_for(b._ensure_backend(), 2)  # 死锁则超时
            finally:
                await b.backend.close()

        try:
            asyncio.run(run())
        finally:
            child_process.spawn, child_process.BIN = saved_spawn, saved_bin

    def _run_ensure_capturing_warns(self, b):
        """跑一次 _ensure_backend 并返回其中 "backend gone" warn 的条数。"""
        messages = []

        def capture(*args):
            messages.append(args)

        async def spy(*_a, **_k):
            b.backend.connected.set()  # 真 backend spawn 后会连入 UDS
            return _LiveProc()

        saved_spawn, child_process.spawn = child_process.spawn, spy
        saved_bin, child_process.BIN = child_process.BIN, lambda n: "/tmp/" + n
        saved_log, supervision.log = supervision.log, capture

        async def run():
            try:
                await b._ensure_backend()
            finally:
                await b.backend.close()

        try:
            asyncio.run(run())
        finally:
            child_process.spawn, child_process.BIN = saved_spawn, saved_bin
            supervision.log = saved_log
        return [
            m for m in messages if m[-2] == "warn" and m[-1] == "backend gone, respawning"
        ]

    def test_first_spawn_does_not_warn_backend_gone(self):
        """启动时的首次拉起不是"进程没了",不该记 respawning —— 那句有误导性。"""
        b = _bridge()
        b.backend_proc = None  # 从未起过:Bridge.start() 的 _main 路径
        self.assertEqual(self._run_ensure_capturing_warns(b), [])

    def test_respawn_after_loss_warns_backend_gone(self):
        """真丢过一个进程才报:已有进程但断连时重拉,仍记一条 warn。"""
        b = _bridge()
        b.backend_proc = _LiveProc()  # 起过、此刻断连(connected 未置位)
        self.assertEqual(len(self._run_ensure_capturing_warns(b)), 1)


class TestConnMissingHook(unittest.TestCase):
    def test_request_pulls_child_up_before_giving_up(self):
        """writer 为空时先给一次拉起机会,而不是直接返回 timeout。"""
        c = Conn()
        calls = []

        async def pull():
            calls.append(1)  # 拉起后仍连不上:request 照旧返回 timeout,不能卡住

        c.player.on_missing = pull
        r = asyncio.run(c.player.request("pause"))
        self.assertEqual(calls, [1])
        self.assertFalse(r.ok)
        self.assertEqual(r.error.code, "timeout")

    def test_no_hook_keeps_old_behaviour(self):
        """通道不装 on_missing 时,行为必须原样(provider 通道走 _ensure_provider)。"""
        c = Conn()
        r = asyncio.run(c.provider.request("search_hot"))
        self.assertFalse(r.ok)
        self.assertEqual(r.error.code, "timeout")

    def test_disconnect_notifies_connection_on_lost_once(self):
        c = Conn()
        seen = []
        c.on_lost = lambda: seen.append(1)
        c.disconnect()
        self.assertEqual(seen, [1])


class TestPlaybackPlayerGone(unittest.TestCase):
    """player 猝死连 error 事件都发不出来,STREAM_DEATH_ERRORS 那条路走不到。"""

    def _pb(self):
        from playback import Playback

        pb = Playback(_PlayerConn(), None, "list_loop")
        return pb

    def test_records_resume_point_cools_loaded_and_notifies_ui(self):
        pb = self._pb()
        pb._loaded = True
        pb.playing = True
        pb.pos = 87.5
        event = pb.player_gone()
        self.assertFalse(pb._loaded)  # 否则 resume 只会朝不存在的进程发命令
        self.assertFalse(pb.playing)
        self.assertEqual(pb._resume_at, 87.5)
        self.assertEqual(event, {"ev": "player", "type": "paused", "data": {"pos": 87.5}})

    def test_not_loaded_keeps_resume_point_untouched(self):
        """没在播就没有中断处可记,别把上一次的 _resume_at 覆盖成 0。"""
        pb = self._pb()
        pb._loaded = False
        pb._resume_at = 42.0
        pb.player_gone()
        self.assertEqual(pb._resume_at, 42.0)


class TestBridgePlayerLostNotification(unittest.TestCase):
    def test_forwards_paused_event_to_ui_and_invalidates_selection(self):
        b = _bridge()
        event = {"ev": "player", "type": "paused", "data": {"pos": 87.5}}
        b.playback = types.SimpleNamespace(player_gone=lambda: event)
        b.selection = object()
        tasks = []
        b._track_task = tasks.append
        emitted = []

        async def emit(*args):
            emitted.append(args)

        old_emit = decky.emit
        decky.emit = emit
        try:
            b._backend_connection_lost()
            self.assertEqual(len(tasks), 1)
            asyncio.run(tasks[0])
        finally:
            decky.emit = old_emit

        self.assertEqual(emitted, [("player", event)])
        self.assertIsNone(b.selection)  # 跨旧连接的在途流程必须作废


class TestUnloadDetachesHooks(unittest.TestCase):
    def test_unload_clears_selfheal_hooks(self):
        """主动下线不是崩溃:close() 引发的断连不该被当成猝死,更不该顺手再拉起来。"""
        b = _bridge()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        b.backend.path = os.path.join(directory.name, "backend.sock")
        b.player = b.backend.player
        b.provider = b.backend.provider
        callbacks = []
        b.backend.on_lost = lambda: callbacks.append("unexpected loss")

        async def missing():
            callbacks.append("unexpected respawn")

        b.player.on_missing = missing
        b.provider.on_missing = missing
        b.backend_proc = None
        asyncio.run(b.unload())
        self.assertEqual(callbacks, [])
        self.assertIsNone(b.backend_proc)


class TestVolumePersistence(unittest.TestCase):
    def test_volume_is_applied_immediately_but_persisted_once(self):
        b = _bridge()
        saved = []
        original = music_settings.save_settings
        music_settings.save_settings = lambda data: saved.append(data.copy())

        async def check():
            await b.volume(0.65)
            self.assertEqual(b.player.sent, [("volume", {"val": 0.65})])
            self.assertEqual(saved, [])
            await b._flush_volume_persist()

        try:
            asyncio.run(check())
        finally:
            music_settings.save_settings = original
        self.assertEqual(saved, [{"volume": 0.65}])


class TestUnloadBackgroundTasks(unittest.TestCase):
    def test_unload_cancels_bridge_owned_tasks(self):
        b = _bridge()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        b.backend.path = os.path.join(directory.name, "backend.sock")
        b.player = b.backend.player
        b.provider = b.backend.provider
        b.backend_proc = None
        cancelled = asyncio.Event()
        original = music_settings.save_settings
        music_settings.save_settings = lambda _data: None

        async def linger():
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        async def check():
            task = b._track_task(linger())
            await asyncio.sleep(0)
            await b.unload()
            self.assertTrue(task.cancelled())
            self.assertTrue(cancelled.is_set())

        try:
            asyncio.run(check())
        finally:
            music_settings.save_settings = original


if __name__ == "__main__":
    unittest.main()
