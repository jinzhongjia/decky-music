"""bridge 协议模块单元测试(stdlib unittest,不给 bridge 引第三方依赖)。

运行:python -m unittest tests/test_protocol.py
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "py_modules"))

import protocol  # noqa: E402


class TestBuild(unittest.TestCase):
    def test_request(self):
        self.assertEqual(
            protocol.request(1, "search", {"keyword": "abc"}, target="player"),
            {"id": 1, "target": "player", "cmd": "search", "args": {"keyword": "abc"}},
        )

    def test_request_default_args(self):
        self.assertEqual(
            protocol.request(2, "account", target="player"),
            {"id": 2, "target": "player", "cmd": "account", "args": {}},
        )

    def test_request_target_is_required(self):
        with self.assertRaises(TypeError):
            protocol.request(9, "account")
        with self.assertRaises(TypeError):
            protocol.request(9, "account", provider="qq")  # provider 不再推断 target

    def test_request_provider_target_carries_route(self):
        self.assertEqual(
            protocol.request(3, "account", provider="qq", target="provider"),
            {"id": 3, "target": "provider", "cmd": "account", "args": {}, "provider": "qq"},
        )
        self.assertEqual(
            protocol.request(4, "account", {"x": 1}, provider="ncm", target="provider"),
            {
                "id": 4,
                "target": "provider",
                "cmd": "account",
                "args": {"x": 1},
                "provider": "ncm",
            },
        )

    def test_request_player_target_never_carries_route(self):
        self.assertEqual(
            protocol.request(5, "load", {"url": "u"}, provider="qq", target="player"),
            {"id": 5, "target": "player", "cmd": "load", "args": {"url": "u"}},
        )


class TestDecodeResponse(unittest.TestCase):
    def test_success(self):
        r = protocol.decode_child_message({"id": 1, "ok": True, "data": {"songs": []}})
        self.assertIsInstance(r, protocol.ChildResponse)
        self.assertTrue(r.ok)
        self.assertEqual(r.data, {"songs": []})
        self.assertIsNone(r.error)

    def test_error(self):
        r = protocol.decode_child_message(
            {"id": 6, "ok": False, "error": {"code": "no_playable", "message": "no_playable"}}
        )
        self.assertFalse(r.ok)
        self.assertEqual(r.error, protocol.ErrorBody("no_playable", "no_playable"))

    def test_missing_id(self):
        with self.assertRaises(protocol.ProtocolError):
            protocol.decode_child_message({"ok": True, "data": {}})

    def test_bool_id_rejected(self):
        with self.assertRaises(protocol.ProtocolError):
            protocol.decode_child_message({"id": True, "ok": True, "data": {}})

    def test_non_bool_ok(self):
        with self.assertRaises(protocol.ProtocolError):
            protocol.decode_child_message({"id": 1, "ok": "yes", "data": {}})

    def test_data_not_object(self):
        with self.assertRaises(protocol.ProtocolError):
            protocol.decode_child_message({"id": 1, "ok": True, "data": []})

    def test_error_missing_code(self):
        with self.assertRaises(protocol.ProtocolError):
            protocol.decode_child_message({"id": 1, "ok": False, "error": {"message": "x"}})


class TestDecodeEvent(unittest.TestCase):
    def test_domain_event(self):
        e = protocol.decode_child_message(
            {"ev": "player", "type": "playing", "data": {"pos": 0, "wall_ms": 1}}
        )
        self.assertIsInstance(e, protocol.ChildEvent)
        self.assertEqual((e.ev, e.type), ("player", "playing"))

    def test_log_event(self):
        e = protocol.decode_child_message(
            {"ev": "log", "level": "info", "where": "audio", "msg": "ok"}
        )
        self.assertIsInstance(e, protocol.LogEvent)
        self.assertEqual(e.level, "info")
        self.assertEqual(e.src, "backend")  # 缺 src 按 backend 记

    def test_log_event_src_whitelist(self):
        for raw_src, expected in (
            ("player", "player"),
            ("provider", "provider"),
            ("backend", "backend"),
            ("evil-source", "backend"),
            ("", "backend"),
            (123, "backend"),
            (None, "backend"),
        ):
            e = protocol.decode_child_message(
                {"ev": "log", "src": raw_src, "level": "info", "where": "w", "msg": "m"}
            )
            self.assertEqual(e.src, expected, raw_src)

    def test_bad_log_level(self):
        with self.assertRaises(protocol.ProtocolError):
            protocol.decode_child_message({"ev": "log", "level": "trace", "where": "", "msg": ""})

    def test_event_missing_type(self):
        with self.assertRaises(protocol.ProtocolError):
            protocol.decode_child_message({"ev": "player", "data": {}})


class TestDemux(unittest.TestCase):
    def test_distinguishes(self):
        self.assertIsInstance(
            protocol.decode_child_message({"id": 1, "ok": True, "data": {}}),
            protocol.ChildResponse,
        )
        self.assertIsInstance(
            protocol.decode_child_message({"ev": "login", "type": "waiting", "data": {}}),
            protocol.ChildEvent,
        )
        self.assertIsInstance(
            protocol.decode_child_message({"ev": "log", "level": "warn", "where": "", "msg": "m"}),
            protocol.LogEvent,
        )

    def test_non_dict_rejected(self):
        with self.assertRaises(protocol.ProtocolError):
            protocol.decode_child_message("nope")


if __name__ == "__main__":
    unittest.main()
