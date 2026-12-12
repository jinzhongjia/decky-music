"""子进程死掉之后 bridge 必须还能活:两条真机复现过的路。

1. backend 崩了/被杀 → 再 set_provider 时 terminate() 抛 ProcessLookupError,
   异常从 set_provider 冒出去,之后永久切不动,只能重启 Steam。
2. backend 卡死不响应(issue #44 的 100% CPU 自旋)→ 任一通道的通道级 timeout。
   它不会自愈,必须判死杀掉,否则之后每个操作都先赔 30s。

decky 是 Decky 运行时注入的模块,测试里打桩。
运行:python -m unittest tests.test_child_death
"""

import asyncio
import logging
import os
import sys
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

import ipc
import protocol  # noqa: E402
from bridge import Bridge
from ipc import Conn
from child_process import stop_child  # noqa: E402


class _DeadProc:
    """已经退出的子进程:terminate/kill 抛 ProcessLookupError,同 asyncio 的行为。"""

    returncode = -9

    def terminate(self):
        raise ProcessLookupError()

    kill = terminate


class _LiveProc:
    returncode = None

    def __init__(self):
        self.killed = self.termed = False

    def kill(self):
        self.killed = True
        self.returncode = -9

    def terminate(self):
        self.termed = True


class TestStopChild(unittest.TestCase):
    def test_already_exited_does_not_raise(self):
        stop_child(_DeadProc())  # 不抛就是通过 —— 这正是"永久切不动"的根源
        stop_child(None)

    def test_hard_uses_kill(self):
        p = _LiveProc()
        stop_child(p, hard=True)
        self.assertTrue(p.killed)
        self.assertFalse(p.termed)


class _FakeWriter:
    def write(self, _d):
        pass

    async def drain(self):
        pass

    def close(self):
        pass

    async def wait_closed(self):
        pass


class _ResetWriter(_FakeWriter):
    def close(self):
        pass

    async def wait_closed(self):
        raise ConnectionResetError()


class TestConnDeath(unittest.TestCase):
    def setUp(self):
        self.conn = Conn()
        self.conn.writer = _FakeWriter()
        self._saved_log = ipc.log
        ipc.log = lambda *_a, **_k: None

    def tearDown(self):
        ipc.log = self._saved_log

    def test_disconnect_fails_inflight_requests_fast(self):
        """在途请求要立刻失败,而不是干等满 30s —— 对面进程都没了。"""

        async def run():
            task = asyncio.create_task(self.conn.provider.request("liked_ids"))
            while not self.conn.pending:
                await asyncio.sleep(0)
            self.conn.disconnect()  # 子进程死了
            return await asyncio.wait_for(task, 1)  # 1s 内必须有结果

        resp = asyncio.run(run())
        self.assertFalse(resp.ok)
        self.assertEqual(resp.error.code, "timeout")

    def test_request_after_death_short_circuits(self):
        self.conn.disconnect()
        resp = asyncio.run(self.conn.provider.request("liked_ids"))
        self.assertFalse(resp.ok)
        self.assertEqual(resp.error.code, "timeout")

    def test_timeout_declares_child_dead(self):
        called = []
        self.conn.provider.on_dead = lambda: called.append(1)
        saved = ipc.REQUEST_TIMEOUT
        ipc.REQUEST_TIMEOUT = 0.01
        try:
            resp = asyncio.run(self.conn.provider.request("liked_ids"))
        finally:
            ipc.REQUEST_TIMEOUT = saved
        self.assertFalse(resp.ok)
        self.assertEqual(called, [1])  # 判死回调必须被调到,否则不会重开进程

    def test_close_ignores_reset_writer(self):
        self.conn.writer = _ResetWriter()
        asyncio.run(self.conn.close())


class TestConnFrameLimit(unittest.TestCase):
    def setUp(self):
        self.conn = Conn()
        self.conn.writer = _FakeWriter()
        self.conn.origin = ipc.ConnectionOrigin(1, "qq")
        self.messages = []
        self._saved_log = ipc.log
        ipc.log = lambda *_args: self.messages.append(_args[-1])

    def tearDown(self):
        ipc.log = self._saved_log

    def test_rejects_oversized_outbound_request_without_waiting(self):
        args = {"value": "x" * protocol.MAX_FRAME_BYTES}
        response = asyncio.run(self.conn.provider.request("search_songs", args))
        self.assertFalse(response.ok)
        self.assertEqual(response.error.code, "invalid_request")
        self.assertEqual(self.conn.pending, {})

    def test_rejects_oversized_child_frame_without_crashing_read_loop(self):
        async def run():
            reader = asyncio.StreamReader(limit=protocol.MAX_FRAME_BYTES)
            reader.feed_data(b"x" * (protocol.MAX_FRAME_BYTES + 2) + b"\n")
            reader.feed_eof()
            await self.conn._read_loop(reader, self.conn.origin)

        asyncio.run(run())
        self.assertTrue(any("frame exceeded size limit" in message for message in self.messages))


class TestStaleDisconnect(unittest.TestCase):
    """backend 重连时旧连接的 EOF 晚到,不得把刚连上的新连接判死。

    backend 常驻,切换音源不再换进程;该窗口只在进程判死重开时出现。以下为
    当年按音源分进程时的真机复现记录:

    真机复现(1.0.0 发布前):QQ→网易云 每次必现。新旧子进程共用同一个 provider.sock,
    ncm-provider 启动仅几毫秒,先连上并发出 liked_ids;旧 qq 连接的 EOF 这才到达,
    其 _read_loop 的 finally 无条件 disconnect(),把新连接的在途请求塞
    ConnectionResetError → 日志 "died mid-request: liked_ids" → watchdog 白换一个进程,
    每次切换白扔 2.5~3.5s 且红心种子首次拿不到。qq-provider 启动慢反而躲开了这个窗口。
    """

    def setUp(self):
        self.conn = Conn()
        self._saved_log = ipc.log
        ipc.log = lambda *_a, **_k: None

    def tearDown(self):
        ipc.log = self._saved_log

    def test_old_connection_eof_does_not_kill_new_one(self):
        old_writer, new_writer = _FakeWriter(), _FakeWriter()

        async def run():
            self.conn.writer = old_writer  # 旧 provider 连着
            self.conn.writer = new_writer  # 新 provider 接入(_accept 覆盖 writer)
            self.conn.connected.set()

            task = asyncio.create_task(self.conn.provider.request("liked_ids"))
            while not self.conn.pending:
                await asyncio.sleep(0)

            self.conn.disconnect(old_writer)  # 旧连接的 EOF 这才到达
            await asyncio.sleep(0)

            # 新连接必须毫发无伤:请求仍在途、writer 还在、connected 未被清
            self.assertFalse(task.done(), "新连接的在途请求被旧连接的 EOF 误杀了")
            self.assertIs(self.conn.writer, new_writer)
            self.assertTrue(self.conn.connected.is_set())

            # 真正属于自己那条断开时,才照常拆
            self.conn.disconnect(new_writer)
            resp = await asyncio.wait_for(task, 1)
            self.assertFalse(resp.ok)
            self.assertIsNone(self.conn.writer)

        asyncio.run(run())

    def test_owning_connection_still_tears_down(self):
        w = _FakeWriter()
        self.conn.writer = w
        self.conn.connected.set()
        self.conn.disconnect(w)
        self.assertIsNone(self.conn.writer)
        self.assertFalse(self.conn.connected.is_set())

    def test_no_writer_argument_is_unconditional(self):
        """省略 writer = 无条件拆(close 等内部路径依赖这个语义)。"""
        self.conn.writer = _FakeWriter()
        self.conn.connected.set()
        self.conn.disconnect()
        self.assertIsNone(self.conn.writer)


class TestBackendRespawn(unittest.TestCase):
    def setUp(self):
        self.b = Bridge()
        self.b.backend = Conn()
        self.b.player = self.b.backend.player
        self.b.provider = self.b.backend.provider
        self._saved_log = ipc.log
        ipc.log = lambda *_a, **_k: None

    def tearDown(self):
        ipc.log = self._saved_log

    def test_unresponsive_kills_process(self):
        p = _LiveProc()
        self.b.backend_proc = p
        self.b._backend_unresponsive()
        self.assertTrue(p.killed)
        self.assertIsNone(self.b.backend_proc)  # 置空 → 下一条命令经 _ensure_backend 重开

    def test_repeated_calls_are_safe(self):
        """并发命令一起超时会连着调好几次,不能第二次就炸。"""
        self.b.backend_proc = _LiveProc()
        for _ in range(5):
            self.b._backend_unresponsive()
        self.assertIsNone(self.b.backend_proc)

    def test_dead_process_is_ignored(self):
        self.b.backend_proc = _DeadProc()
        self.b._backend_unresponsive()  # 抛 ProcessLookupError 就挂

    def test_connection_lost_invalidates_selection_and_records_breakpoint(self):
        """物理连接丢失:Selection 作废 + playback.player_gone() 记断点(只报一次事件)。"""
        import supervision

        gone = []

        class _Playback:
            def player_gone(self):
                gone.append(1)
                return {"ev": "player", "type": "paused", "data": {"pos": 1.0}} if len(gone) == 1 else None

        self.b.playback = _Playback()
        self.b.selection = supervision.Selection("qq", self.b.backend.origin)
        self.b.backend.on_lost = self.b._backend_connection_lost

        async def run():
            self.b.backend.disconnect()  # 连接级回调只触发一次
            await asyncio.sleep(0)
            await asyncio.sleep(0)

        asyncio.run(run())
        self.assertIsNone(self.b.selection)
        self.assertEqual(gone, [1])
        self.assertEqual(len(self.b._tasks), 0)  # emit 任务已完成并被回收


if __name__ == "__main__":
    unittest.main()
