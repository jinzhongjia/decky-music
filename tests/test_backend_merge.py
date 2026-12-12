"""Single-backend bridge model: channels, routing, supervision.

Covers the merge contract end of py_modules: ``target`` on requests, event
routing by ``ev`` to per-channel queues, a blocked provider handler not
stalling player events, the log ``src`` whitelist, channel timeout killing
the one backend (lazy single respawn), and one spawn under concurrent
player+provider ``on_missing``.

Run: python -m unittest tests.test_backend_merge
"""

import asyncio
import json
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
decky_stub.DECKY_PLUGIN_LOG_DIR = "/tmp"
decky_stub.logger = logging.getLogger("test-decky")


async def _emit(*_a, **_k):
    pass


decky_stub.emit = _emit
sys.modules.setdefault("decky", decky_stub)

import child_process
import ipc
import log as log_mod
import protocol
import supervision
from bridge import Bridge
from ipc import Conn


class _LiveProc:
    returncode = None

    def __init__(self):
        self.killed = False

    def kill(self):
        self.killed = True
        self.returncode = -9

    terminate = kill


class _CapturingWriter:
    def __init__(self):
        self.lines = []

    def write(self, data):
        self.lines.append(data)

    async def drain(self):
        pass

    def close(self):
        pass

    async def wait_closed(self):
        pass


class _AutoWriter:
    """Fake backend endpoint: every frame gets an immediate ok response."""

    def __init__(self, conn):
        self.conn = conn

    def write(self, data):
        frame = json.loads(data)
        fut = self.conn.pending.get(frame["id"])
        if fut is not None and not fut.done():
            fut.set_result(protocol.ChildResponse(frame["id"], True, {}, None))

    async def drain(self):
        pass

    def close(self):
        pass

    async def wait_closed(self):
        pass


def _bridge():
    b = Bridge()
    b.backend = Conn()
    b.player = b.backend.player
    b.provider = b.backend.provider
    b.provider.route = lambda: b.selection.provider if b.selection else None
    b.backend_proc = None
    b.backend_lock = asyncio.Lock()
    b.provider_lock = asyncio.Lock()
    b.player_failed = False
    b.provider_error = None
    b.settings = {"provider": "qq", "accounts": {}, "volume": 0.4}
    return b


class TestTargetField(unittest.TestCase):
    def test_channels_tag_target_and_share_id_space(self):
        conn = Conn()
        writer = _CapturingWriter()
        conn.writer = writer
        conn.origin = ipc.ConnectionOrigin(1, None)
        conn.provider.route = lambda: "ncm"

        async def run():
            player_task = asyncio.create_task(conn.player.request("pause"))
            while not conn.pending:
                await asyncio.sleep(0)
            provider_task = asyncio.create_task(conn.provider.request("account"))
            while len(conn.pending) < 2:
                await asyncio.sleep(0)
            for rid, fut in list(conn.pending.items()):
                fut.set_result(protocol.ChildResponse(rid, True, {}, None))
            return await asyncio.gather(player_task, provider_task)

        results = asyncio.run(run())
        self.assertTrue(all(r.ok for r in results))
        frames = [json.loads(line) for line in writer.lines]
        self.assertEqual(len(frames), 2)
        by_cmd = {f["cmd"]: f for f in frames}
        self.assertEqual(by_cmd["pause"]["target"], "player")
        self.assertNotIn("provider", by_cmd["pause"])
        self.assertEqual(by_cmd["account"]["target"], "provider")
        self.assertEqual(by_cmd["account"]["provider"], "ncm")
        self.assertEqual({f["id"] for f in frames}, {1, 2})  # one shared id space


class TestEventRouting(unittest.IsolatedAsyncioTestCase):
    async def _start(self):
        conn = Conn()
        conn.writer = _CapturingWriter()
        origin = ipc.ConnectionOrigin(7, None)
        conn.origin = origin
        seen = {"player": [], "provider": []}

        async def on_player(event, _origin):
            seen["player"].append((event.ev, event.type))

        async def on_provider(event, _origin):
            seen["provider"].append((event.ev, event.type))

        conn.player.on_event = on_player
        conn.provider.on_event = on_provider
        tasks = [asyncio.create_task(ch._pump_events()) for ch in (conn.player, conn.provider)]
        self.addAsyncCleanup(self._stop, tasks)
        return conn, origin, seen

    async def _stop(self, tasks):
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def test_events_route_by_ev_and_unknown_is_dropped(self):
        conn, origin, seen = await self._start()
        conn._route_event(origin, protocol.ChildEvent("player", "playing", {}))
        conn._route_event(origin, protocol.ChildEvent("login", "qr", {}, provider="qq"))
        conn._route_event(origin, protocol.ChildEvent("provider", "error", {}, provider="qq"))
        conn._route_event(origin, protocol.ChildEvent("mystery", "x", {}))
        await asyncio.wait_for(conn.player._events.join(), 1)
        await asyncio.wait_for(conn.provider._events.join(), 1)
        self.assertEqual(seen["player"], [("player", "playing")])
        self.assertEqual(seen["provider"], [("login", "qr"), ("provider", "error")])

    async def test_blocked_provider_handler_does_not_block_player_events(self):
        conn, origin, seen = await self._start()
        gate, entered = asyncio.Event(), asyncio.Event()
        provider_done = []

        async def blocked(event, _origin):
            entered.set()
            await gate.wait()
            provider_done.append(event.type)

        conn.provider.on_event = blocked
        conn._route_event(origin, protocol.ChildEvent("login", "qr", {}, provider="qq"))
        await asyncio.wait_for(entered.wait(), 1)
        conn._route_event(origin, protocol.ChildEvent("player", "playing", {}))
        await asyncio.wait_for(conn.player._events.join(), 1)
        self.assertEqual(seen["player"], [("player", "playing")])  # player already through
        self.assertEqual(provider_done, [])  # provider callback still blocked on its own pump
        gate.set()
        await asyncio.wait_for(conn.provider._events.join(), 1)
        self.assertEqual(provider_done, ["qr"])


class TestLogSrcWhitelist(unittest.TestCase):
    def test_log_child_event_uses_whitelisted_src_else_backend(self):
        records = []
        saved = log_mod.log
        log_mod.log = lambda src, origin, level, msg: records.append((src, origin, level, msg))
        try:
            for raw_src in ("player", "provider", "backend", "evil", "", 123, None):
                event = protocol.decode_child_message(
                    {"ev": "log", "src": raw_src, "level": "info", "where": "audio", "msg": "upstream_timeout"}
                )
                log_mod.log_child_event("backend", event)
            # No src attribute at all (older/hand-made events) also lands on backend.
            bare = types.SimpleNamespace(level="info", where="audio", msg="upstream_timeout")
            log_mod.log_child_event("player", bare)
            # A whitelisted src on the event wins over the connection name argument.
            fake = types.SimpleNamespace(
                src="player", level="info", where="audio", msg="upstream_timeout"
            )
            log_mod.log_child_event("backend", fake)
        finally:
            log_mod.log = saved
        self.assertEqual(
            [r[0] for r in records],
            ["player", "provider", "backend", "backend", "backend", "backend", "backend", "backend", "player"],
        )
        self.assertNotIn("evil", repr(records))

    def test_stderr_pump_uses_backend_source(self):
        records = []
        saved = log_mod.log
        log_mod.log = lambda src, origin, level, msg: records.append((src, origin, level, msg))

        async def run():
            stream = asyncio.StreamReader()
            stream.feed_data(b"unexpected native line\n")
            stream.feed_eof()
            await log_mod.pump_stderr("backend", stream)

        try:
            asyncio.run(run())
        finally:
            log_mod.log = saved
        self.assertEqual(records, [("backend", "stderr", "warn", "unexpected child stderr")])


class TestBackendSupervisionMerge(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.b = _bridge()
        self._saved_spawn = child_process.spawn
        self._saved_timeout = ipc.REQUEST_TIMEOUT
        self.spawns = []

    async def asyncTearDown(self):
        child_process.spawn = self._saved_spawn
        ipc.REQUEST_TIMEOUT = self._saved_timeout
        await self.b.backend.close()
        if self.b._tasks:
            await asyncio.gather(*self.b._tasks, return_exceptions=True)

    def _install_fake_spawn(self, connect_delay=0.0):
        b = self.b

        async def fake_spawn(source, exe, _flag, path):
            self.assertEqual(source, "backend")
            self.assertTrue(exe.endswith("backend"), exe)
            self.spawns.append(path)
            if connect_delay:
                await asyncio.sleep(connect_delay)
            b.backend.origin = ipc.ConnectionOrigin(9000 + len(self.spawns), None)
            b.backend.writer = _AutoWriter(b.backend)
            b.backend.connected.set()
            return _LiveProc()

        child_process.spawn = fake_spawn

    def _wire_hooks(self):
        b = self.b
        b.player.on_dead = b._backend_unresponsive
        b.provider.on_dead = b._backend_unresponsive
        b.backend.on_lost = b._backend_connection_lost
        b.player.on_missing = b._player_missing
        b.provider.on_missing = b._provider_missing

    async def test_provider_timeout_kills_backend_and_next_command_respawns_once(self):
        b = self.b
        self._wire_hooks()
        gone = []

        def player_gone():
            gone.append(1)
            return {"ev": "player", "type": "paused", "data": {"pos": 3.0}} if len(gone) == 1 else None

        b.playback = types.SimpleNamespace(player_gone=player_gone)
        old_origin = ipc.ConnectionOrigin(9001, None)
        b.backend.origin = old_origin
        b.backend.writer = _CapturingWriter()  # never replies
        b.backend.connected.set()
        live = _LiveProc()
        b.backend_proc = live
        b.selection = supervision.Selection("qq", old_origin)
        self._install_fake_spawn()
        ipc.REQUEST_TIMEOUT = 0.05

        resp = await b.provider.request("song_url", {"id": "x"})
        self.assertFalse(resp.ok)
        self.assertEqual(resp.error.code, "timeout")
        self.assertTrue(live.killed)  # channel timeout = whole backend dead
        self.assertIsNone(b.backend_proc)
        self.assertIsNone(b.selection)  # selection invalidated on connection loss
        self.assertEqual(gone, [1])  # connection-level on_lost fires once per disconnect
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        resp2 = await b.provider.request("account")  # lazy respawn on next command
        self.assertTrue(resp2.ok)
        self.assertEqual(len(self.spawns), 1)
        self.assertIsNotNone(b.backend_proc)
        self.assertIsNotNone(b.selection)

        resp3 = await b.provider.request("account")
        self.assertTrue(resp3.ok)
        self.assertEqual(len(self.spawns), 1)  # alive now: no second spawn

    async def test_concurrent_player_and_provider_missing_spawn_once(self):
        b = self.b
        self._wire_hooks()
        self._install_fake_spawn(connect_delay=0.05)
        player_resp, provider_resp = await asyncio.gather(
            b.player.request("pause"),
            b.provider.request("account"),
        )
        self.assertTrue(player_resp.ok)
        self.assertTrue(provider_resp.ok)
        self.assertEqual(len(self.spawns), 1)  # backend_lock serializes the spawn


if __name__ == "__main__":
    unittest.main()
