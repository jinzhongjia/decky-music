"""backend 启动兜底单测:缺二进制时 spawn 不裸炸,而是两域各报稳定错误码
(player_start_failed / provider_start_failed),连入超时报 provider_start_timeout;
spawn 成功则不发错误事件。

decky 是 Decky 运行时注入的模块,测试里打桩。运行:python -m unittest tests/test_player_spawn.py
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
# discover 跑全套时别的用例可能已装桩:补丁必须打在真正被 bridge 引用的那个模块上
decky_stub = sys.modules["decky"]

import child_process
import ipc
import supervision
from bridge import Bridge  # noqa: E402
from ipc import Conn  # noqa: E402


class _LiveProc:
    returncode = None

    def kill(self):
        self.returncode = -9

    terminate = kill


def _bridge():
    b = Bridge()
    b.backend = Conn()
    b.player = b.backend.player
    b.provider = b.backend.provider
    b.backend_proc = None
    b.backend_lock = asyncio.Lock()
    b.provider_lock = asyncio.Lock()
    b.player_failed = False
    b.provider_error = None
    b.settings = {"provider": "ncm", "accounts": {}, "volume": 0.8}
    return b


class TestBackendSpawn(unittest.TestCase):
    def setUp(self):
        self.b = _bridge()
        self.emitted = []

        async def capture(ev, payload):
            self.emitted.append((ev, payload))

        self._saved_emit = decky_stub.emit
        self._saved_spawn = child_process.spawn
        decky_stub.emit = capture

    def tearDown(self):
        decky_stub.emit = self._saved_emit
        child_process.spawn = self._saved_spawn

    def test_missing_binary_emits_both_errors_no_raise(self):
        async def boom(*_a, **_k):
            raise FileNotFoundError("bin/backend")  # 缺二进制的真实异常

        child_process.spawn = boom

        async def run():
            try:
                await self.b._spawn_backend()  # 关键:不应向上抛,否则启动流程整个挂掉
            finally:
                await self.b.backend.close()

        asyncio.run(run())
        by_channel = dict(self.emitted)
        self.assertEqual(
            by_channel["player"]["data"]["code"], "player_start_failed"
        )
        self.assertEqual(by_channel["player"]["type"], "error")
        self.assertEqual(
            by_channel["provider"]["data"]["code"], "provider_start_failed"
        )
        self.assertTrue(self.b.player_failed)  # 回灌兜底态:get_playback 据此让 UI 补显 banner(#38)
        self.assertEqual(self.b.provider_error, "provider_start_failed")

    def test_spawn_ok_no_error_event(self):
        async def ok(*_a, **_k):
            self.b.backend.connected.set()
            return _LiveProc()

        child_process.spawn = ok

        async def run():
            try:
                self.assertTrue(await self.b._spawn_backend())
            finally:
                await self.b.backend.close()

        asyncio.run(run())
        self.assertEqual(self.emitted, [])
        self.assertFalse(self.b.player_failed)
        self.assertIsNone(self.b.provider_error)
        self.assertIsNotNone(self.b.backend_proc)

    def test_connect_timeout_emits_provider_start_timeout_once_each(self):
        async def never_connects(*_a, **_k):
            return _LiveProc()

        child_process.spawn = never_connects
        saved = supervision.BACKEND_CONNECT_TIMEOUT
        supervision.BACKEND_CONNECT_TIMEOUT = 0.05
        try:

            async def run():
                try:
                    self.assertFalse(await self.b._spawn_backend())
                finally:
                    await self.b.backend.close()

            asyncio.run(run())
        finally:
            supervision.BACKEND_CONNECT_TIMEOUT = saved
        codes = [(ev, p["data"]["code"]) for ev, p in self.emitted]
        self.assertEqual(
            codes,
            [("player", "player_start_failed"), ("provider", "provider_start_timeout")],
        )
        self.assertEqual(self.b.provider_error, "provider_start_timeout")

    def test_spawn_fail_via_ensure_provider_sets_error_and_get_provider_relays(self):
        """缺二进制:_ensure_provider 兜住失败、记 provider_error,get_provider 回灌(#38)。"""

        async def boom(*_a, **_k):
            raise FileNotFoundError("bin/backend")

        child_process.spawn = boom

        async def scenario():
            try:
                await self.b._ensure_provider("ncm")
                self.assertEqual(self.b.provider_error, "provider_start_failed")
                st = await self.b.get_provider()
                self.assertEqual(st["error"], "provider_start_failed")
            finally:
                await self.b.backend.close()

        asyncio.run(scenario())


class TestSpawnChmod(unittest.TestCase):
    """full-zip 装机:Decky extractall 落地丢执行位,spawn 前应补 +x 才能 exec。"""

    def test_spawn_chmods_non_executable_binary(self):
        import stat
        import tempfile

        d = tempfile.mkdtemp()
        exe = os.path.join(d, "fake-bin")
        with open(exe, "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        os.chmod(exe, 0o644)  # 模拟 extractall:无执行位
        self.assertFalse(os.stat(exe).st_mode & stat.S_IXUSR)

        async def run():
            proc = await child_process.spawn("backend", exe)
            await proc.wait()
            return proc.returncode

        rc = asyncio.run(run())
        self.assertTrue(os.stat(exe).st_mode & stat.S_IXUSR)  # spawn 补了 +x
        self.assertEqual(rc, 0)  # 且确实 exec 起来了


if __name__ == "__main__":
    unittest.main()
