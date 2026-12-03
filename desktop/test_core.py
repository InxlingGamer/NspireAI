"""AppCore keeps start.ps1 / stop.ps1 / status.ps1 behaviour (no USB, no real bridge)."""
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop import core, runner  # noqa: E402
from desktop.core import AppCore, UserError  # noqa: E402


class FakeHandle:
    def __init__(self, world, pid):
        if pid not in world.processes:
            raise OSError(87, "no such process")
        self.world, self.pid = world, pid

    def wait(self, seconds):
        self.world.waits.append((self.pid, seconds))
        return self.world.exits_on_wait.get(self.pid, False)

    def alive(self):
        return self.pid in self.world.processes

    def creation_time(self):
        return 1000 + self.pid

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


class FakeWinapi:
    def __init__(self):
        self.processes = set()
        self.names = ["explorer.exe"]
        self.listener = None
        self.exits_on_wait = {}
        self.waits = []
        self.recycled = []

    def process_names(self):
        return list(self.names)

    def process_alive(self, pid, created=None):
        return pid in self.processes and (created is None or created == 1000 + pid)

    def ProcessHandle(self, pid):
        return FakeHandle(self, pid)

    def listening_pid(self, port):
        return self.listener

    def recycle(self, path):
        self.recycled.append(path)
        shutil.rmtree(path)
        return True


class FakeProcess:
    def __init__(self, pid, exit_code=None):
        self.pid, self.exit_code = pid, exit_code

    def poll(self):
        return self.exit_code


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.win = FakeWinapi()
        self.replies = []           # control replies, consumed in order; last one repeats
        self.requests = []
        self.launched = []
        self.time = [0.0]
        self.core = AppCore(self.home, control=self.control, winapi=self.win, popen=self.popen,
                            clock=lambda: self.time[0], sleep=self.sleep)
        self.env_patch = mock.patch.dict(os.environ, {"NSPIREAI_ENV": ""})
        self.env_patch.start()
        os.environ.pop("NSPIREAI_ENV")

    def tearDown(self):
        self.env_patch.stop()
        self.tmp.cleanup()

    def control(self, request, timeout, home, tcp):
        self.requests.append(request)
        self.assertEqual(home, self.home)
        self.assertTrue(tcp)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0] if self.replies else OSError()
        if isinstance(reply, Exception):
            raise reply
        return reply

    def popen(self, command, **kwargs):
        self.launched.append((command, kwargs))
        self.win.processes.add(4242)
        return self.process

    def sleep(self, seconds):
        self.time[0] += seconds
        if self.on_sleep:
            self.on_sleep()

    on_sleep = None
    process = FakeProcess(4242)


class StatusTests(Base):
    def test_running_reports_the_bridge_fields(self):
        self.replies = [{"ok": True, "page_state": "silent", "helper_state": "restarting", "helper_restarts": 2}]
        status = self.core.status()
        self.assertEqual((status.bridge, status.page_state, status.helper_state, status.helper_restarts),
                         ("running", "silent", "restarting", 2))
        self.assertTrue(status.page_may_be_open)  # silent is never closed

    def test_unreachable_means_stopped(self):
        self.replies = [ConnectionRefusedError()]
        self.assertEqual(self.core.status().bridge, "stopped")
        self.replies = [{"ok": False}]
        self.assertEqual(self.core.status().bridge, "stopped")

    def test_page_states(self):
        for state, may in (("none", False), ("open", True), ("closed", False), ("silent", True)):
            self.replies = [{"ok": True, "page_state": state}]
            self.assertEqual(self.core.status().page_may_be_open, may, state)

    def test_tracked_launcher_waiting_or_starting(self):
        self.replies = [OSError()]
        self.win.processes.add(7)
        (self.home / "app-bridge.json").write_text(json.dumps({"pid": 7, "created": 1007, "marker": "=== m2 ==="}))
        (self.home / "bridge.log").write_text("=== m1 ===\nwaiting for a TI-Nspire CX II on USB (any port)...\n=== m2 ===\n")
        self.assertEqual(self.core.status().bridge, "starting")  # the wait line is from the earlier run
        with (self.home / "bridge.log").open("a") as log:
            log.write("waiting for a TI-Nspire CX II on USB (any port, hub or dock)...\n")
        self.assertEqual(self.core.status().bridge, "waiting")

    def test_dead_or_reused_pid_is_forgotten(self):
        self.replies = [OSError()]
        self.win.processes.add(7)
        (self.home / "app-bridge.json").write_text(json.dumps({"pid": 7, "created": 999, "marker": "x"}))
        self.assertEqual(self.core.status().bridge, "stopped")
        self.assertFalse((self.home / "app-bridge.json").exists())


class StartTests(Base):
    def test_already_running_launches_nothing(self):
        self.replies = [{"ok": True}]
        self.assertEqual(self.core.start().outcome, "already")
        self.assertEqual(self.launched, [])

    def test_student_software_either_edition_refuses(self):
        self.replies = [OSError()]
        for name in ("TI-Nspire CX CAS Student Software.exe", "TI-Nspire CX Student Software.exe"):
            self.win.names = [name]
            with self.assertRaisesRegex(UserError, "Close TI-Nspire Student Software first"):
                self.core.start()
        self.assertEqual(self.launched, [])

    def test_launch_matches_start_ps1(self):
        self.replies = [OSError(), OSError(), {"ok": True}]
        result = self.core.start()
        self.assertEqual(result.outcome, "running")
        self.assertEqual(result.message, "Bridge running. Open nspire_ai on the calculator.")
        command, kwargs = self.launched[0]
        self.assertEqual(command[-2:], ["--bridge", "chatgpt"])
        env = kwargs["env"]
        self.assertEqual((env["PYTHONUNBUFFERED"], env["NSPIREAI_NO_TAKEOVER"], env["NSPIREAI_FORCE_TAKEOVER"],
                          env["NSPIREAI_HOME"]), ("1", "1", "0", str(self.home)))
        self.assertEqual(kwargs["cwd"], str(core.ROOT))
        self.assertEqual(kwargs["stderr"], subprocess.STDOUT)
        # A hidden console (like Start-Process -WindowStyle Hidden), not CREATE_NO_WINDOW:
        # the USB probe and TI's Java share it instead of opening visible consoles.
        self.assertTrue(kwargs["creationflags"] & core.CREATE_NEW_CONSOLE)
        self.assertFalse(kwargs["creationflags"] & core.CREATE_NO_WINDOW)
        self.assertEqual(kwargs["startupinfo"].wShowWindow, 0)
        self.assertRegex((self.home / "bridge.log").read_text(),
                         r"^=== bridge start \d{4}-\d\d-\d\d \d\d:\d\d:\d\d \(app\) ===\n$")
        self.assertEqual(json.loads((self.home / "app-bridge.json").read_text())["pid"], 4242)

    def test_log_rotates_over_20_mb(self):
        self.replies = [OSError(), {"ok": True}]
        with (self.home / "bridge.log").open("wb") as log:
            log.truncate(core.LOG_ROTATE_BYTES + 1)
        self.core.start()
        self.assertEqual((self.home / "bridge.log.old").stat().st_size, core.LOG_ROTATE_BYTES + 1)
        self.assertLess((self.home / "bridge.log").stat().st_size, 100)

    def test_launcher_exit_shows_the_log_tail(self):
        self.replies = [OSError()]
        self.process = FakeProcess(4242, exit_code=2)
        (self.home / "bridge.log").write_text("".join(f"old {i}\n" for i in range(30)))
        with self.assertRaises(UserError) as caught:
            self.core.start()
        self.assertIn("old 29", str(caught.exception))
        self.assertNotIn("old 10\n", str(caught.exception))

    def test_usb_wait_after_this_marker(self):
        self.replies = [OSError()]
        (self.home / "bridge.log").write_text("waiting for a TI-Nspire CX II on USB (old run)\n")
        log = self.home / "bridge.log"
        def child_writes():
            if self.time[0] >= 3:
                with log.open("a") as stream:
                    stream.write("waiting for a TI-Nspire CX II on USB (any port, hub or dock)...\n")
        self.on_sleep = child_writes
        result = self.core.start()
        self.assertEqual(result.outcome, "waiting")
        self.assertEqual(self.time[0], 3)  # the earlier run's line did not count

    def test_still_starting_after_60_s(self):
        self.replies = [OSError()]
        self.assertEqual(self.core.start().outcome, "starting")
        self.assertEqual(self.time[0], 60)


class StopTests(Base):
    def setUp(self):
        super().setUp()
        (self.home / "bridge.port").write_text("50123")
        self.win.listener = 900
        self.win.processes.add(900)

    def test_not_running(self):
        self.replies = [OSError()]
        self.assertEqual(self.core.stop(), "Bridge is not running.")

    def test_refused_while_page_open(self):
        self.replies = [{"ok": True}, {"ok": False, "error": "page open", "page_state": "open"}]
        with self.assertRaisesRegex(UserError, "Press Esc on the calculator"):
            self.core.stop()
        self.assertEqual(self.requests[-1], {"cmd": "stop"})  # never forced
        self.assertEqual(self.win.waits, [])

    def test_stops_and_waits_30_s_never_kills(self):
        self.replies = [{"ok": True}, {"ok": True}]
        self.win.exits_on_wait[900] = True
        self.assertEqual(self.core.stop(), "Bridge stopped.")
        self.assertEqual(self.win.waits, [(900, 30.0)])
        self.replies = [{"ok": True}, {"ok": True}]
        self.win.exits_on_wait[900] = False
        with self.assertRaisesRegex(UserError, "no process was killed"):
            self.core.stop()
        self.assertIn(900, self.win.processes)

    def test_unknown_owner(self):
        self.replies = [{"ok": True}]
        self.win.listener = None
        with self.assertRaisesRegex(UserError, "Cannot identify"):
            self.core.stop()
        self.assertEqual(self.requests, [{"cmd": "status"}])

    def test_cancel_a_start_waiting_for_usb(self):
        self.replies = [OSError()]
        self.win.processes.add(77)
        (self.home / "app-bridge.json").write_text(json.dumps({"pid": 77, "created": 1077, "marker": "m"}))
        self.win.exits_on_wait[77] = True
        seen = []
        original = self.win.ProcessHandle
        def handle(pid):
            seen.append((self.home / f".cancel-start-{pid}").exists())
            return original(pid)
        self.win.ProcessHandle = handle
        self.assertEqual(self.core.stop(), "Start cancelled.")
        self.assertEqual(seen, [True])
        self.assertFalse((self.home / ".cancel-start-77").exists())
        self.win.exits_on_wait[77] = False
        with self.assertRaisesRegex(UserError, "past the USB wait"):
            self.core.stop()


class SettingsTests(Base):
    def test_env_file_keeps_other_lines(self):
        (self.home / "env").write_text("# mine\nOPENAI_API_KEY=abc\nCHATGPT_MODEL=old\n")
        self.core.set_env_value("CHATGPT_MODEL", "gpt-6.1-sol")
        self.core.set_env_value("CHATGPT_REASONING", "low")
        self.assertEqual((self.home / "env").read_text(),
                         "# mine\nOPENAI_API_KEY=abc\nCHATGPT_MODEL=gpt-6.1-sol\nCHATGPT_REASONING=low\n")
        self.core.set_env_value("CHATGPT_MODEL", None)
        self.assertNotIn("CHATGPT_MODEL", self.core.env_values())
        with self.assertRaises(ValueError):
            self.core.set_env_value("OPENAI_API_KEY", "x")
        with self.assertRaises(ValueError):
            self.core.set_env_value("CHATGPT_MODEL", "a b")

    def test_web_setting_only_while_stopped(self):
        self.replies = [{"ok": True}]
        with self.assertRaisesRegex(UserError, "menu 7"):
            self.core.set_web(False)
        self.replies = [OSError()]
        (self.home / "settings.json").write_text('{"web": true, "other": 1}')
        self.core.set_web(False)
        self.assertEqual(json.loads((self.home / "settings.json").read_text()), {"web": False, "other": 1})
        self.assertFalse(self.core.web_enabled())

    def test_app_settings(self):
        self.assertEqual(self.core.app_settings(), {})
        self.core.set_app_setting("start_bridge_on_open", True)
        self.assertEqual(self.core.app_settings(), {"start_bridge_on_open": True})


class ShortcutTests(Base):
    def test_once_per_exe_location(self):
        calls = []
        run = lambda command, **kwargs: calls.append(command)
        exe = Path(self.tmp.name) / "NspireAI-2.0" / "NspireAI.exe"
        self.assertTrue(self.core.update_shortcuts(exe, run=run))
        self.assertFalse(self.core.update_shortcuts(exe, run=run))
        self.assertEqual(len(calls), 1)
        script = calls[0][-1]
        self.assertIn("'NspireAI Start','NspireAI Stop','NspireAI Status'", script)
        self.assertIn("-like '*NspireAI*.cmd'", script)
        self.assertIn(str(exe.resolve()), script)
        self.assertTrue(self.core.update_shortcuts(Path(self.tmp.name) / "NspireAI-2.1" / "NspireAI.exe", run=run))


class ContextPackTests(Base):
    def test_names(self):
        for bad in ("", "  ", "a/b", "x:y", ".hidden", "end.", "CON", "com3", "x" * 61):
            with self.assertRaises(UserError, msg=bad):
                AppCore.check_pack_name(bad)
        self.assertEqual(AppCore.check_pack_name(" Physics notes "), "Physics notes")

    def test_add_list_remove(self):
        source = Path(self.tmp.name) / "src"
        source.mkdir()
        (source / "notes.txt").write_text("Friis transmission equation and path loss.")
        (source / "image.png").write_bytes(b"x")
        self.core.add_context_pack("Physics", [str(source / "notes.txt"), str(source / "image.png")])
        self.assertEqual(self.core.add_files("Physics", [str(source / "notes.txt")]), 1)
        packs = self.core.context_packs()
        self.assertEqual([c["name"] for c in packs], ["Physics"])
        self.assertEqual(packs[0]["files"], ["notes (2).txt", "notes.txt"])
        self.assertGreater(packs[0]["tokens"], 0)
        with self.assertRaisesRegex(UserError, "already exists"):
            self.core.add_context_pack("Physics", [])
        self.core.add_context_pack("Empty", [])
        # sorted by name: Empty, Physics
        self.assertEqual([c["files"] for c in self.core.context_packs()], [[], ["notes (2).txt", "notes.txt"]])
        self.core.remove_context_pack("Empty")
        self.assertEqual(len(self.win.recycled), 1)
        self.assertEqual([c["name"] for c in self.core.context_packs()], ["Physics"])


class RunnerTests(unittest.TestCase):
    def test_cancel_exits_only_before_the_usb_gate(self):
        gate = runner.StartGate()
        with mock.patch("desktop.runner.os._exit") as exit_, mock.patch.dict(sys.modules):
            sys.modules.pop(runner.GATE_MODULE, None)
            self.assertTrue(gate.cancel())
            exit_.assert_called_once_with(0)
            exit_.reset_mock()
            gate.find_spec("json")             # other imports do not close the gate
            self.assertTrue(gate.cancel())
            exit_.reset_mock()
            gate.find_spec(runner.GATE_MODULE)  # run_bridge.py imports the bridge: gate closed
            self.assertFalse(gate.cancel())
            exit_.assert_not_called()

    def test_gate_and_cancel_share_one_lock(self):
        gate = runner.StartGate()
        gate.lock.acquire()                   # a cancel decision in progress...
        passed = threading.Event()
        thread = threading.Thread(target=lambda: (gate.find_spec(runner.GATE_MODULE), passed.set()))
        thread.start()
        self.assertFalse(passed.wait(0.2))    # ...holds the import back until it is decided
        gate.lock.release()
        self.assertTrue(passed.wait(2))
        thread.join()

    def test_watcher_reacts_to_the_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            gate = runner.StartGate()
            (home / f".cancel-start-{os.getpid()}").write_text("cancel")
            with mock.patch.object(gate, "cancel") as cancel:
                runner._watch_cancel(home, gate)
            cancel.assert_called_once()
            gate.passed = True
            with mock.patch.object(gate, "cancel") as cancel:
                runner._watch_cancel(home, gate)
            cancel.assert_not_called()

    def test_env_file_cannot_turn_takeover_back_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "env").write_text("NSPIREAI_FORCE_TAKEOVER=1\n")
            environment = {"NSPIREAI_HOME": tmp, "NSPIREAI_ENV": str(Path(tmp) / "env")}
            with mock.patch.dict(os.environ, environment), \
                    mock.patch("desktop.runner.run_script") as run, self.assertRaises(SystemExit):
                runner.bridge_mode(["chatgpt"])
            run.assert_not_called()

    def test_script_mode_only_runs_bundled_scripts(self):
        self.assertFalse(runner.script_mode(["--something"]))
        with tempfile.NamedTemporaryFile(suffix=".py", delete=False) as outside:
            pass
        try:
            with self.assertRaises(SystemExit):
                runner.script_mode([outside.name])
        finally:
            os.unlink(outside.name)


if __name__ == "__main__":
    unittest.main()
