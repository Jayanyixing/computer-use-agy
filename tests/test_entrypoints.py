"""Exercise CLI, optional stdio and window controls without a real desktop."""

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from server import accessibility as ax
from server import automation, commands, cua_mcp, desktop, sessions

if __package__:
    from .test_accessibility import application
else:
    from test_accessibility import application


class CliTests(unittest.TestCase):
    def setUp(self):
        self.execute = self.enterContext(patch.object(automation, "execute", return_value=({"ok": True}, None)))

    def cli(self, *args, data="", ok=True):
        out, err = io.StringIO(), io.StringIO()
        with (patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(data.encode()), encoding="utf-8")),
              redirect_stdout(out), redirect_stderr(err)):
            code = desktop.main(list(args))
        self.assertEqual(code, 0 if ok else 1)
        self.assertEqual(err.getvalue(), "")
        receipt = json.loads(out.getvalue())
        self.assertIs(receipt["ok"], ok)
        return receipt

    def test_help_for_all_commands_needs_no_execution(self):
        for prefix in [[], *([name] for name in commands.SPECS)]:
            with self.subTest(prefix=prefix), redirect_stdout(io.StringIO()) as out:
                with self.assertRaises(SystemExit) as exit_info:
                    desktop.main([*prefix, "--help"])
                self.assertEqual(exit_info.exception.code, 0)
                self.assertIn("desktop", out.getvalue())
        self.execute.assert_not_called()

    def test_json_object_batch_array_and_exact_utf8_text(self):
        self.cli("click", "--app", "A", "--stdin", data='{"window_id":7,"label":"保存"}')
        self.execute.assert_called_with("click", {"app": "A", "window_id": 7, "label": "保存"})
        steps = [{"tool": "click", "args": {"label": "Save"}}]
        self.cli("batch", "--app", "A", "--stdin", "--dry-run", data=json.dumps(steps))
        self.execute.assert_called_with("batch", {"app": "A", "steps": steps, "dry_run": True})
        text = "  私密样例🪟\r\n\t字段\n"
        self.cli("type_text", "--app", "A", "--label", "Title", "--text-stdin", data=text)
        self.execute.assert_called_with("type_text", {"app": "A", "label": "Title", "text": text})

    def test_conflicting_invalid_and_oversized_input_never_dispatch(self):
        for args, data in [
            (["click", "--app", "A", "--stdin"], '{"app":"B"}'),
            (["click", "--stdin"], '{"app":"A","label":"Save","dry_run":true,"dry_run":false}'),
            (["set_value", "--stdin", "--text-stdin"], "sensitive"),
            (["type_text", "--text-stdin"], "x" * (1024 * 1024 + 1)),
            (["batch", "--stdin"], '[{"text":"sensitive"}'),
        ]:
            with self.subTest(args=args):
                self.assertNotIn("sensitive", str(self.cli(*args, data=data, ok=False)))
        self.execute.assert_not_called()

    def test_bad_steps_json_does_not_echo_the_payload(self):
        for steps in ['[{"tool":"type_text","args":{"text":"sensitive"}}',
                      '[{"tool":"click","args":{"label":"sensitive","dry_run":true,"dry_run":false}}]']:
            out, err = io.StringIO(), io.StringIO()
            with self.subTest(steps=steps), redirect_stdout(out), redirect_stderr(err):
                try:
                    code = desktop.main(["batch", "--app", "A", "--steps", steps])
                except SystemExit as exc:
                    code = exc.code
                self.assertNotEqual(code, 0)
                self.assertNotIn("sensitive", out.getvalue() + err.getvalue())
        self.execute.assert_not_called()

    def test_image_is_private_and_never_replaces_an_existing_or_racing_file(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "窗口.png"
        args = ("observe", "--app", "A", "--image", str(path))
        self.execute.return_value = ({"ok": True, "image": {}}, b"capture")
        receipt = self.cli(*args)
        self.assertEqual(Path(receipt["image"]["path"]), path)
        self.assertEqual(path.read_bytes(), b"capture")
        self.assertEqual(path.stat().st_mode & 0o077, 0)
        self.execute.reset_mock()
        self.cli(*args, ok=False)
        self.execute.assert_not_called()
        path.unlink()

        def race(name, options):
            path.write_bytes(b"other")
            return {"ok": True, "image": {}}, b"capture"

        self.execute.side_effect = race
        self.assertEqual(self.cli(*args, ok=False)["error"], "image_write_failed")
        self.assertEqual(path.read_bytes(), b"other")


class BatchTests(unittest.TestCase):
    def test_invalid_late_steps_fail_before_target_lookup(self):
        first = {"tool": "click", "args": {"label": "Save"}}
        for tool, args in [
            ("batch", {"steps": [first]}), ("click", {"app": "B", "label": "Save"}),
            ("click", {"window_id": 2, "label": "Save"}), ("click", {"x": True, "y": 2}),
            ("click", {"label": "Save", "count": True}), ("click", {"label": "Save", "auto_focus": True}),
            ("click", {"label": "Save", "dry_run": "false"}), ("click", {"label": "Save", "window_id": True}),
        ]:
            with self.subTest(tool=tool, args=args), patch.object(ax, "Target", side_effect=AssertionError) as target:
                result, _ = automation.execute("batch", {
                    "app": "A", "window_id": 1, "dry_run": True,
                    "steps": [first, {"tool": tool, "args": args},
                              {"tool": "wait_for", "args": {"window_id": 1, "label": "Saved"}}],
                })
                target.assert_not_called()
                self.assertEqual(result.get("error"), "invalid_arguments")

    def test_dry_run_cannot_be_downgraded_by_child(self):
        _, steps = commands.batch_steps({"app": "A", "window_id": 7, "dry_run": True, "steps": [
            {"tool": "click", "args": {"label": "Save", "dry_run": False}},
            {"tool": "wait", "args": {"ms": 0}},
            {"tool": "type_text", "args": {"label": "Title", "text": "Test"}},
        ]})
        self.assertEqual([args.get("dry_run") for _, args in steps], [True, None, True])


class StdioTests(unittest.TestCase):
    def test_handshake_parse_errors_and_ping_recovery(self):
        lines = [
            '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05"}}',
            '{"jsonrpc":"2.0","method":"notifications/initialized"}',
            '{"jsonrpc":"2.0","id":2,"method":"tools/list"}',
            '{"method":"tools/call","params":{"text":"mock-private-9472"',
            '{"id":NaN,"method":"ping"}',
            r'{"id":"\ud800","method":"ping"}',
            ('{"id":4,"method":"tools/call","params":{"name":"click","arguments":'
             '{"app":"A","label":"mock-private-9472","dry_run":true,"dry_run":false}}}'),
            '{"jsonrpc":"2.0","id":3,"method":"ping"}',
        ]
        buf, err = io.BytesIO(), io.StringIO()
        with (io.TextIOWrapper(buf, encoding="utf-8", write_through=True) as out, redirect_stdout(out),
              patch.object(sys, "stdin", io.StringIO("\n".join(lines))), redirect_stderr(err),
              patch.object(automation, "execute") as execute):
            cua_mcp.main()
            response = buf.getvalue().decode()
        execute.assert_not_called()
        self.assertNotIn("mock-private-9472", response + err.getvalue())
        init, listing, bad_json, *invalid, ping = map(json.loads, response.splitlines())
        self.assertIn("tools", init["result"]["capabilities"])
        self.assertEqual({t["name"] for t in listing["result"]["tools"]}, set(commands.SPECS))
        self.assertEqual(bad_json["error"]["code"], -32700)
        self.assertEqual(len(invalid), 3)
        for reply in invalid:
            self.assertIn("error", reply)
        self.assertEqual(ping, {"jsonrpc": "2.0", "id": 3, "result": {}})


class IsolatedWindowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(tempfile, "gettempdir", return_value=self.tmp))

    def mock_controls(self, role="AXButton", label="Save"):
        # Simulate a recycled window ID with the same title, frame and button.
        apps = {name: application(pid, name) for name, pid in (("A", 42), ("B", 43))}
        apps.update({str(app.processIdentifier()): app for app in apps.values()})
        window = {"id": 7, "x": 0, "y": 0, "w": 200, "h": 100, "name": "Draft", "onscreen": True}
        node = ax.Node(object(), (0,), role, label, None, "", (1, 2, 40, 20), False, True)
        self.enterContext(patch.object(ax, "AX", Mock()))
        self.enterContext(patch.object(ax, "application", side_effect=apps.__getitem__))
        self.enterContext(patch.object(ax.windows, "select_window", return_value=window))
        self.enterContext(patch.object(ax, "front_pid", return_value=99))
        self.enterContext(patch.object(ax, "scan", return_value=([node], False)))
        self.enterContext(patch.object(ax.Target, "check_element"))

    def test_old_mcp_index_cannot_click_an_identical_control_in_another_app(self):
        self.mock_controls()
        conn = cua_mcp.Connection()
        with patch.object(ax, "perform", return_value={"status": "dispatched"}) as press:
            for tool, args in [("click", {"index": 0}), ("batch", {"steps": [
                {"tool": "click", "args": {"index": 0}}]})]:
                with self.subTest(tool=tool):
                    self.assertFalse(conn.call("observe", {"app": "A"})["isError"])
                    self.assertTrue(conn.call(tool, {"app": "B", **args})["isError"])
                    press.assert_not_called()
            self.assertFalse(conn.call("observe", {"app": "A"})["isError"])
            self.assertFalse(conn.call("click", {"app": "A", "index": 0})["isError"])
            self.assertTrue(conn.call("click", {"app": "A", "index": 0})["isError"])
            press.assert_called_once()

    def test_session_records_no_text_or_selectors(self):
        self.mock_controls("AXTextField", "Title")
        with patch.object(ax, "text_edit", return_value={"status": "verified"}) as edit:
            receipt, _ = automation.execute("set_value", {"app": "A", "text": "sensitive", "label": "Title"})
        self.assertTrue(receipt["ok"], receipt)
        edit.assert_called_once()
        self.assertEqual(sessions.control(42, 7).last_action()["tool"], "set_value")
        for path in Path(self.tmp).rglob("*"):
            self.assertEqual(path.stat().st_mode & 0o077, 0)
            if path.is_file():
                self.assertNotRegex(path.read_text(), "sensitive|Title|Draft")

    def test_resume_permits_only_fresh_work_on_that_window(self):
        active = sessions.control(42, 7)
        sessions.control(42, 7).stop()
        stopped = sessions.control(42, 7)
        with self.assertRaises(sessions.Stopped):
            stopped.check()
        sessions.control(42, 8).check()
        stopped.resume()
        for old in (active, stopped):
            with self.assertRaises(sessions.Stopped):
                old.check()
        sessions.control(42, 7).check()

    def test_separate_process_cannot_write_another_window_of_the_same_app(self):
        script = """
from server import sessions
for pid in (42, 43):
    try:
        with sessions.control(pid, 8).exclusive():
            print("free")
    except RuntimeError:
        print("busy")
"""

        def probe():
            result = subprocess.run([sys.executable, "-B", "-S", "-c", script], check=True, timeout=5,
                                    cwd=Path(__file__).resolve().parents[1], env={"TMPDIR": self.tmp, "HOME": self.tmp},
                                    text=True, capture_output=True)
            return result.stdout.splitlines()

        with sessions.control(42, 7).exclusive():
            self.assertEqual(probe(), ["busy", "free"])
        self.assertEqual(probe(), ["free", "free"])
