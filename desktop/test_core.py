"""AppCore tests Windows start / stop / status behaviour (no USB, no real bridge)."""
from pathlib import Path
import hashlib
import io
import json
import os
import re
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


class SetupDocumentationTests(unittest.TestCase):
    def test_install_guide_contains_setup_anchors(self):
        guide = Path(__file__).resolve().parents[1] / "docs" / "INSTALL.md"
        headings = re.findall(r"^ {0,3}#{1,6}[ \t]+(.+?)\s*#*\s*$",
                              guide.read_text(encoding="utf-8"), re.MULTILINE)
        slugs = set()
        for heading in headings:
            base = re.sub(r"[^\w -]", "", heading.lower()).replace(" ", "-")
            slug = base
            suffix = 1
            while slug in slugs:
                slug = f"{base}-{suffix}"
                suffix += 1
            slugs.add(slug)

        for _, anchor in core.SETUP_STEPS:
            with self.subTest(anchor=anchor):
                self.assertIn(anchor, slugs)


class LicenseFileTests(unittest.TestCase):
    def test_release_file_next_to_executable(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            notices = folder / "THIRD-PARTY-LICENSES.txt"
            notices.write_text("licenses", encoding="utf-8")
            with mock.patch.object(sys, "frozen", True, create=True), \
                    mock.patch.object(sys, "executable", str(folder / "NspireAI.exe")):
                self.assertEqual(core.license_file(), notices)

    def test_dev_falls_back_to_repository_notice(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            self.assertEqual(core.license_file(folder, folder / "source"), folder / "source/NOTICE.md")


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
        self.home = Path(self.tmp.name).resolve() / "home"  # CI temp dirs can be 8.3 short paths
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
    def test_page_hint_at_one_minute_and_only_until_hello_or_disconnect(self):
        reply = dict(ok=True, calculator_connected=True, page_seen=False, calculator_connected_age=59.9)
        self.replies = [reply]
        self.assertFalse(self.core.status().show_page_hint)
        reply["calculator_connected_age"] = 60
        self.assertTrue(self.core.status().show_page_hint)
        reply["page_seen"] = True
        self.assertFalse(self.core.status().show_page_hint)
        reply.update(calculator_connected=False, page_seen=False, calculator_connected_age=None)
        self.assertFalse(self.core.status().show_page_hint)
        self.replies = [OSError()]
        self.assertFalse(self.core.status().show_page_hint)

    def test_invalid_control_metadata_or_overflow_is_not_running(self):
        for error in (ValueError("bad control metadata"), OverflowError("bad port")):
            with self.subTest(error=type(error).__name__), mock.patch.object(self.core, "control", side_effect=error):
                self.assertEqual(self.core.control_status(), {"ok": False, "unreachable": True})

    def test_usage_limit_status_clears_when_bridge_stops(self):
        self.replies = [{"ok": True, "chatgpt_usage_limit_at": 1700000000.5}]
        self.assertEqual(self.core.status().chatgpt_usage_limit_at, 1700000000.5)
        self.replies = [{"ok": True, "chatgpt_usage_limit_at": None}]
        self.assertIsNone(self.core.status().chatgpt_usage_limit_at)
        self.replies = [OSError()]
        self.assertIsNone(self.core.status().chatgpt_usage_limit_at)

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


class DiagnosticsTests(Base):
    def test_redacts_sensitive_log_text_before_support_copy(self):
        home = str(Path.home())
        secrets = ["signed-in@account.invalid", "another@example.com", "eyJheader.payload",
                   "eyJheader.payload.signature", "opaque-credential"]
        params = ("id_token_hint", "code", "state", "nonce", "code_verifier", "login_hint")
        url = "https://auth.openai.com/authorize?" + "&".join(key + "=" + key + "-secret" for key in params)
        log = " ".join(secrets[:-1]) + " Bearer opaque-credential " + url + "\n" + home.upper() + "\\log\n" + home.replace("\\", "/").lower()
        self.core.log_path.write_text(log, encoding="utf-8")
        self.replies = [{"ok": True, "detail": home + "\\file"}]
        with mock.patch.object(self.core, "chat_status", return_value=core.ChatStatus(True, secrets[0], True)):
            text = self.core.diagnostics({"version": "test"})
        for secret in secrets + [key + "-secret" for key in params]:
            self.assertNotIn(secret, text)
        self.assertNotIn(home.lower(), text.lower())
        self.assertNotIn(home.replace("\\", "/").lower(), text.lower())
        for expected in ("[email]", "[token]", "Bearer [token]", "?[query]", "%USERPROFILE%"):
            self.assertIn(expected, text)

    def test_redacts_all_url_queries_and_api_keys(self):
        key = "sk-proj-" + "aB_9-" * 5
        self.core.log_path.write_text(
            'https://www.bing.com/search?q=my-question&x=1 http://example.test/path?private#part '
            + key + ' https://example.test/plain', encoding="utf-8")
        with mock.patch.object(self.core, "chat_status", return_value=core.ChatStatus(False)):
            text = self.core.diagnostics({})
        for secret in ("my-question", "private", key):
            self.assertNotIn(secret, text)
        for url in ("https://www.bing.com/search?[query]", "http://example.test/path?[query]",
                    "https://example.test/plain", "[api-key]"):
            self.assertIn(url, text)


class CalculatorSetupTests(Base):
    PAGE_CONTENT = b"fake TNS"
    PAGE_SIZE = len(PAGE_CONTENT)
    PAGE_HASH = hashlib.sha256(PAGE_CONTENT).hexdigest()
    OLD_PAGE_HASH = hashlib.sha256(b"old page").hexdigest()
    INSTALLER_NAME = "ndless_installer.tns"

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(core, "UsbMutex")
        self.usb = patch.start()
        self.addCleanup(patch.stop)

    @classmethod
    def record(cls, **updates):
        return dict(dict(name="My calculator", platformName="TI-Nspire CX II CAS", os="6.4.0.74",
                         id="serial:fake", nodeType=77, hardwareVersion=8, ndlessFolder=True,
                         ndlessFiles=["ndless.cfg.tns", cls.INSTALLER_NAME, core.NDLESS_RESOURCES],
                         page=True, pageSize=cls.PAGE_SIZE, pageSha256=None), **updates)

    def test_support_verdicts_and_unverified_ids(self):
        from desktop.support import compatibility

        for record, expected, phrase in (
            (self.record(), "supported", "CX II CAS, OS 6.4.0.74: supported"),
            (self.record(os="6.2.0.333"), "untested", "should work"),
            (self.record(os="6.4.0.100"), "unsupported", "Don't update your calculator's OS."),
            (self.record(os="6.4.0.9"), "unsupported", "Not supported yet: CX II CAS 6.4.0.9"),
            (self.record(platformName="TI-Nspire CX II-T"), "unsupported", "CX II-T"),
            (self.record(name="TI-Nspire CX II", platformName="CX II CAS"), "supported", "CX II CAS"),
            (self.record(platformName="TI-Nspire CX II non-CAS"), "unsupported", "CX II"),
            (self.record(platformName="TI-Nspire CX CAS"), "unsupported", "CX CAS"),
            (self.record(platformName=None), "unknown", "Could not identify"),
            (self.record(os=None), "unknown", "Could not identify"),
            # The shape a real CX II CAS reported (2026-12-03): TI stores minor x10.
            (self.record(name="TI-Nspire CX II CAS", platformName=None, os="6.40.0.74",
                         nodeType=28, hardwareVersion=4), "supported", "CX II CAS, OS 6.4.0.74: supported"),
            (self.record(name="TI-Nspire CX II CAS", platformName=None, os="6.20.0.333"),
             "untested", "OS 6.2.0.333"),
            (self.record(name="TI-Nspire CX II CAS", platformName=None, os="6.50.0.1"),
             "unsupported", "Don't update your calculator's OS."),
        ):
            with self.subTest(record=record):
                result = compatibility(record)
                self.assertEqual(result["verdict"], expected)
                self.assertIn(phrase, result["message"])

    def test_check_persists_summary_and_logs_only_bundled_presence(self):
        self.stage_calculator_files()
        record = self.record(name='Test "calc" ✓', ndlessFiles=None)
        self.core.remote = mock.Mock(return_value="Java output\nCHECK " + json.dumps(record) + "\n")
        result = self.core.check_calculator()
        self.assertEqual(result, self.core.last_calculator_check())
        self.assertEqual(result["model"], "CX II CAS")
        self.assertEqual(result["os"], "6.4.0.74")
        self.assertTrue(result["time"])
        self.assertIsNone(result["ndlessFiles"])
        self.assertEqual(result["id"], record["id"])
        self.assertEqual(result["pageSize"], self.PAGE_SIZE)
        self.assertIsNone(result["pageSha256"])
        self.assertNotIn("hardwareVersion", result)
        self.core.remote.assert_called_once_with(("check",), timeout=60)

        unrelated = "Private notes.tns"
        record["ndlessFiles"] = [self.INSTALLER_NAME.upper(), unrelated]
        self.core.remote.return_value = "CHECK " + json.dumps(record)
        self.core.check_calculator()
        line = self.core.log_lines()[-1]
        self.assertNotIn(unrelated, line)
        self.assertEqual(json.loads(line[6:]), {"page": True, "ndless": {
            "ndless.cfg.tns": False, self.INSTALLER_NAME: True, core.NDLESS_RESOURCES: False}})

    def test_pending_copies_block_the_page_step_only_for_the_checked_device(self):
        self.stage_calculator_files()
        record = self.record()
        self.core.remote = mock.Mock(return_value="CHECK " + json.dumps(record))
        installer = f"{core.NDLESS_FOLDER}/{self.INSTALLER_NAME}"
        for target, expected in ((installer, ["to do", "to do"]),
                                 (core.PAGE_NAME, ["done", "to do"]),
                                 (None, ["done", "done"])):
            with self.subTest(target=target):
                copies = {"serial:other": {installer: self.PAGE_HASH, core.PAGE_NAME: self.PAGE_HASH}}
                if target:
                    copies[record["id"]] = {target: self.PAGE_HASH}
                self.core.set_app_setting(core.PENDING_COPIES_SETTING, copies)
                check = self.core.check_calculator()
                self.assertEqual(check, self.core.last_calculator_check())
                self.assertEqual(check["message"].endswith(core.COPY_INTERRUPTED), target is not None)
                self.assertTrue(check["page"])
                self.assertIn(self.INSTALLER_NAME, check["ndlessFiles"])
                steps = core.setup_steps(ti_found=True, student_running=False, connected=True,
                                         check=check, signed_in=True, api_key_saved=False)
                self.assertEqual([step["state"] for step in steps[2:4]], expected)
        self.assertNotIn(core.COPY_INTERRUPTED, self.core.app_settings()["last_calculator_check"]["message"])

    def test_check_and_install_guard_active_bridge_student_and_lock(self):
        self.core.remote = mock.Mock()
        operations = (self.core.check_calculator, lambda: self.core.install_calculator(mock.Mock()))
        for operation in operations:
            self.replies = [{"ok": True}]
            with self.assertRaisesRegex(UserError, "Stop the bridge first"):
                operation()
            self.replies = []
            self.win.names = ["TI-Nspire CX Student Software.exe"]
            with self.assertRaisesRegex(UserError, "Close TI-Nspire Student Software first"):
                operation()
            self.win.names = []
            with core.InstanceLock(self.home / "bridge.lock"):
                with self.assertRaisesRegex(UserError, "Stop the bridge first"):
                    operation()
        self.core.remote.assert_not_called()

    def test_check_timeout_keeps_last_result(self):
        last = self.record()
        self.core.set_app_setting("last_calculator_check", last)
        self.core.remote = mock.Mock(side_effect=subprocess.TimeoutExpired("check", 60))
        with self.assertRaisesRegex(UserError, "did not answer in time"):
            self.core.check_calculator()
        self.assertEqual(self.core.last_calculator_check(), last)

    def test_checklist_unknown_missing_and_done(self):
        self.stage_calculator_files()

        def steps(**changes):
            values = dict(ti_found=True, student_running=False, connected=None,
                          check={}, signed_in=None, api_key_saved=False)
            values.update(changes)
            return core.setup_steps(**values)

        def states(**changes):
            return [step["state"] for step in steps(**changes)]

        self.assertEqual(states(), ["done", "unknown", "unknown", "unknown", "unknown"])
        self.assertEqual(states(student_running=True, connected=True, signed_in=False,
                                check=self.record(ndlessFiles=["ndless.cfg.tns", core.NDLESS_RESOURCES], page=False)),
                         ["to do", "done", "to do", "to do", "to do"])
        self.assertEqual(states(ti_found=False, connected=False, api_key_saved=True),
                         ["to do", "to do", "unknown", "unknown", "done"])
        self.assertEqual(states(check=self.record(), api_key_saved=True), ["done"] * 5)
        self.assertEqual(states(check=self.record(ndlessFiles=None), signed_in=True),
                         ["done", "done", "unknown", "done", "done"])
        self.assertEqual(steps()[2]["title"], "Ndless files on the calculator")
        self.assertEqual(steps()[2]["help"], "After a reset, open ndless_installer on the calculator.")

    def test_checklist_page_uses_the_listed_size(self):
        self.stage_calculator_files()
        for changes, state, help_text in (
            ({}, "done", ""),
            ({"pageSize": self.PAGE_SIZE + 1}, "to do", core.OLDER_PAGE_HELP),
            ({"pageSize": 0}, "to do", core.OLDER_PAGE_HELP),
            ({"pageSize": str(self.PAGE_SIZE)}, "unknown", ""),
            ({"pageSize": True}, "unknown", ""),
            ({"pageSize": -1}, "unknown", ""),
            ({"pendingCopies": [core.PAGE_NAME]}, "to do", ""),
            ({"pageSize": None, "pendingCopies": [core.PAGE_NAME]}, "unknown", ""),
            ({"pageSize": self.PAGE_SIZE + 1, "pendingCopies": [core.PAGE_NAME]}, "to do", core.OLDER_PAGE_HELP),
        ):
            with self.subTest(changes=changes):
                step = core.setup_steps(ti_found=True, student_running=False, connected=True,
                                        check=self.record(**changes), signed_in=True, api_key_saved=False)[3]
                self.assertEqual((step["state"], step["help"]), (state, help_text))
    def test_checklist_prefers_known_page_hash_over_size(self):
        self.stage_calculator_files()
        for check, expected in (
            (self.record(pageSha256=self.OLD_PAGE_HASH), ("to do", core.OLDER_PAGE_HELP)),
            (self.record(pageSha256=self.PAGE_HASH, pageSize=self.PAGE_SIZE + 1), ("done", "")),
            (self.record(pageSha256=self.PAGE_HASH, pageSize=None), ("done", "")),
        ):
            with self.subTest(check=check):
                step = core.setup_steps(ti_found=True, student_running=False, connected=True,
                                        check=check, signed_in=True, api_key_saved=False)[3]
                self.assertEqual((step["state"], step["help"]), expected)

    def test_malformed_saved_pending_copies_are_ignored_at_startup(self):
        from PySide6.QtCore import QCoreApplication
        from desktop.ui import Controller

        self.application = QCoreApplication.instance() or QCoreApplication([])
        self.stage_calculator_files()
        for pending in (None, 1, True, core.PAGE_NAME, {core.PAGE_NAME: self.PAGE_HASH}, [None, 1]):
            with self.subTest(pending=pending), mock.patch("desktop.ui.ti_status", return_value=(True, "")), \
                    mock.patch.object(self.core, "api_key_stamp", return_value=None):
                self.core.set_app_setting(core.LAST_CALCULATOR_CHECK_SETTING, self.record(pendingCopies=pending))
                controller = Controller(self.core)
                self.addCleanup(controller.deleteLater)
                self.assertEqual([step["state"] for step in controller.state["setupSteps"]][2:4], ["done", "done"])

    def save_check(self, **updates):
        return self.core._save_calculator_check(self.record(**updates))

    def test_install_uses_one_invocation_bound_to_the_last_check(self):
        self.stage_calculator_files()
        self.save_check(page=False)
        before = self.record(ndlessFiles=["ndless.cfg.tns"], page=False)
        after = self.record(pageSha256=self.PAGE_HASH)
        self.core.remote = mock.Mock(return_value=f"CHECK {json.dumps(before)}\nCHECK {json.dumps(after)}")
        progress = mock.Mock()
        result = self.core.install_calculator(progress)
        progress.assert_called_once_with("Copying files… press OK on the calculator if it asks")
        self.core.remote.assert_called_once_with(
            ("install", before["id"], before["os"], str(self.page), "false", core.INSTALL_JOURNAL,
             str(self.ndless / "ndless.cfg.tns"),
             str(self.ndless / self.INSTALLER_NAME),
             str(self.ndless / core.NDLESS_RESOURCES)), timeout=core.INSTALL_TIMEOUT, on_copy=mock.ANY)
        self.assertEqual(result, self.core.last_calculator_check())
        self.assertEqual(result["ndlessFiles"], self.record()["ndlessFiles"])
        self.assertTrue(result["page"])

    def test_interrupted_install_retries_the_pending_copy_even_if_present(self):
        self.stage_calculator_files()
        device = self.record()["id"]
        other_device = "serial:other"
        first = "ndless/ndless.cfg.tns"
        interrupted = f"ndless/{self.INSTALLER_NAME}"
        other = f"ndless/{core.NDLESS_RESOURCES}"
        for stopped in (interrupted, core.PAGE_NAME):
            self.core.set_app_setting(core.PENDING_COPIES_SETTING, {other_device: {other: self.PAGE_HASH}})
            self.save_check(page=False, ndlessFiles=[])
            remote = {}

            def fake_runner(args, *, timeout, on_copy):
                eligible = (first, interrupted) if stopped == interrupted else (stopped,)
                retries = args[5].removeprefix(core.INSTALL_JOURNAL)
                self.assertEqual(retries, f"{self.PAGE_HASH}={stopped}" if remote else "")
                for target in eligible:
                    if target in remote and target not in retries:
                        continue
                    on_copy(True, target, self.PAGE_HASH)
                    stored = json.loads(self.core.app_settings_path.read_text())
                    self.assertEqual(stored[core.PENDING_COPIES_SETTING][device], {target: self.PAGE_HASH})
                    if target == stopped and target not in remote:
                        remote[target] = b"partial"
                        raise subprocess.TimeoutExpired(args, timeout)
                    remote[target] = self.PAGE_CONTENT
                    on_copy(False, target, self.PAGE_HASH)
                    self.assertNotIn(device, self.core.app_settings()[core.PENDING_COPIES_SETTING])
                return f"CHECK {json.dumps(self.record())}\nCHECK {json.dumps(self.record(pageSha256=self.PAGE_HASH))}"

            with self.subTest(file=stopped):
                self.core.remote = mock.Mock(side_effect=fake_runner)
                with self.assertRaisesRegex(UserError, "did not answer in time"):
                    self.core.install_calculator(mock.Mock())
                self.assertEqual(remote[stopped], b"partial")
                if stopped == core.PAGE_NAME:
                    check = self.save_check(pageSize=self.PAGE_SIZE + 1)
                    self.assertFalse(self.core.confirm_page_replacement(check))
                    self.core.set_app_setting(core.PENDING_COPIES_SETTING,
                                              {device: {stopped: self.OLD_PAGE_HASH},
                                               other_device: {other: self.PAGE_HASH}})
                    self.assertTrue(self.core.confirm_page_replacement(check))
                    self.core.set_app_setting(core.PENDING_COPIES_SETTING,
                                              {device: {stopped: self.PAGE_HASH},
                                               other_device: {other: self.PAGE_HASH}})
                self.core.install_calculator(mock.Mock())
                self.assertEqual(remote[stopped], self.PAGE_CONTENT)
                self.assertEqual(self.core.app_settings()[core.PENDING_COPIES_SETTING],
                                 {other_device: {other: self.PAGE_HASH}})

    def test_readback_timeout_keeps_replaced_page_pending_for_retry(self):
        self.stage_calculator_files()
        before = self.save_check(pageSize=self.PAGE_SIZE + 1)
        device, page = before["id"], core.PAGE_NAME
        written = []
        checked = "CHECK " + json.dumps(self.record())
        ready = "CHECK " + json.dumps(self.record(pageSha256=self.PAGE_HASH))

        def fake_install(args, *, timeout, on_copy):
            self.assertEqual(args[4], "false" if written else "true")
            retries = f"{core.INSTALL_JOURNAL}{self.PAGE_HASH}={page}" if written else core.INSTALL_JOURNAL
            self.assertEqual(args[5], retries)
            on_copy(True, page, self.PAGE_HASH)
            written.append(self.PAGE_CONTENT)
            if len(written) == 1:
                raise subprocess.CalledProcessError(1, args, output="ERROR " + core.CALCULATOR_READBACK_TIMEOUT)
            on_copy(False, page, self.PAGE_HASH)
            return f"{checked}\n{ready}"

        self.core.remote = mock.Mock(side_effect=fake_install)
        with self.assertRaisesRegex(UserError, core.CALCULATOR_READBACK_TIMEOUT):
            self.core.install_calculator(mock.Mock(), replace_page=True)
        self.assertEqual(self.core._pending_copies(device), {page: self.PAGE_HASH})
        self.core.remote = mock.Mock(return_value=checked)
        self.assertFalse(self.core.confirm_page_replacement(self.core.check_calculator()))
        self.core.remote = mock.Mock(side_effect=fake_install)
        self.core.install_calculator(mock.Mock())
        self.assertEqual(written, [self.PAGE_CONTENT, self.PAGE_CONTENT])
        self.assertEqual(self.core._pending_copies(device), {})
        self.assertNotIn(core.COPY_INTERRUPTED, self.core.last_calculator_check()["message"])

    def test_install_refuses_unsupported_unknown_and_unchecked_devices(self):
        self.core.remote = mock.Mock()
        for check, message in (({}, core.CHECK_FIRST),
                               (self.save_check(os="6.5.0.1"), "Not supported yet"),
                               (self.save_check(os=None), "Could not identify"),
                               (self.save_check(id=None), core.CHECK_FIRST)):
            with self.subTest(check=check):
                self.core.set_app_setting("last_calculator_check", check)
                with self.assertRaisesRegex(UserError, message):
                    self.core.install_calculator(mock.Mock())
        self.core.remote.assert_not_called()

    def test_install_reports_helper_refusals_without_opening_a_second_session(self):
        self.stage_calculator_files()
        last = self.save_check(page=False)
        for message in (*core.CALCULATOR_REFUSALS, "Could not copy all the files"):
            if message == core.RECHECK_PAGE:
                continue  # Covered by the same-size page refusal test.
            with self.subTest(message=message):
                self.core.remote = mock.Mock(side_effect=subprocess.CalledProcessError(
                    1, "install", output="ERROR " + message))
                with self.assertRaisesRegex(UserError, message):
                    self.core.install_calculator(mock.Mock())
                self.core.remote.assert_called_once()
                self.assertEqual(self.core.last_calculator_check(), last)
        message = core.CALCULATOR_REFUSALS[0]
        self.core.remote = mock.Mock(side_effect=subprocess.CalledProcessError(1, "check", output="ERROR " + message))
        with self.assertRaisesRegex(UserError, message):
            self.core.check_calculator()
        self.core.remote.assert_called_once()

    def test_page_replacement_requires_confirmation_for_a_known_different_page(self):
        self.stage_calculator_files()
        after = self.record(pageSha256=self.PAGE_HASH)
        for page, size, page_hash, replacement in (
                (True, self.PAGE_SIZE + 1, None, True), (True, self.PAGE_SIZE, self.OLD_PAGE_HASH, True),
                (True, self.PAGE_SIZE, None, False), (True, None, None, False),
                (True, self.PAGE_SIZE, self.PAGE_HASH, False), (False, None, None, False)):
            with self.subTest(page=page, size=size, page_hash=page_hash):
                check = self.save_check(page=page, pageSize=size, pageSha256=page_hash)
                self.assertEqual(self.core.confirm_page_replacement(check), replacement)
                before = self.record(page=page, pageSize=size, pageSha256=page_hash)
                self.core.remote = mock.Mock(return_value=f"CHECK {json.dumps(before)}\nCHECK {json.dumps(after)}")
                if replacement:
                    with self.assertRaisesRegex(UserError, core.RECHECK_PAGE):
                        self.core.install_calculator(mock.Mock())
                    self.core.remote.assert_not_called()
                self.core.install_calculator(mock.Mock(), replace_page=replacement)
                self.assertEqual(self.core.remote.call_args.args[0][4], str(replacement).lower())

    def test_helper_refusing_a_same_size_page_leads_to_the_replace_prompt(self):
        self.stage_calculator_files()
        stale_check = self.save_check(pageSha256=self.PAGE_HASH)
        self.assertFalse(self.core.confirm_page_replacement(stale_check))
        self.core.remote = mock.Mock(side_effect=subprocess.CalledProcessError(
            1, "install", output="ERROR " + core.RECHECK_PAGE))
        with self.assertRaisesRegex(UserError, core.PAGE_DIFFERS):
            self.core.install_calculator(mock.Mock())
        self.assertTrue(self.core.confirm_page_replacement(stale_check))
        saved = self.core.last_calculator_check()
        self.assertIsNone(saved["pageSha256"])
        step = core.setup_steps(ti_found=True, student_running=False, connected=True,
                                check=saved, signed_in=True, api_key_saved=False)[3]
        self.assertEqual((step["state"], step["help"]), ("to do", core.OLDER_PAGE_HELP))
        remote = mock.Mock(return_value="CHECK " + json.dumps(self.record()))
        self.core = AppCore(self.home, control=self.control, winapi=self.win, remote=remote)
        checked = self.core.check_calculator()
        self.assertTrue(checked["pageDiffers"])
        self.assertTrue(self.core.last_calculator_check()["pageDiffers"])
        self.assertTrue(self.core.confirm_page_replacement(checked))
        with self.assertRaisesRegex(UserError, core.RECHECK_PAGE):
            self.core.install_calculator(mock.Mock())
        before = "CHECK " + json.dumps(self.record())
        after = "CHECK " + json.dumps(self.record(pageSha256=self.PAGE_HASH))
        self.core.remote = mock.Mock(return_value=f"{before}\n{after}")
        self.core.install_calculator(mock.Mock(), replace_page=True)
        self.assertEqual(self.core.remote.call_args.args[0][4], "true")
        self.assertFalse(self.core.confirm_page_replacement(self.save_check()))

    def test_listing_a_missing_or_resized_page_clears_a_saved_refusal(self):
        self.stage_calculator_files()
        for change in (self.record(page=False), self.record(pageSize=self.PAGE_SIZE + 1)):
            with self.subTest(change=change):
                check = self.save_check()
                self.core.set_app_setting(core.LAST_CALCULATOR_CHECK_SETTING, dict(check, pageDiffers=True))
                remote = mock.Mock(side_effect=["CHECK " + json.dumps(record) for record in (
                    self.record(id="serial:other"), self.record(), change, self.record(),
                )])
                restarted = AppCore(self.home, control=self.control, winapi=self.win, remote=remote)
                self.assertNotIn("pageDiffers", restarted.check_calculator())
                restarted = AppCore(self.home, control=self.control, winapi=self.win, remote=remote)
                self.assertTrue(restarted.check_calculator()["pageDiffers"])
                self.assertNotIn("pageDiffers", restarted.check_calculator())
                same_size = restarted.check_calculator()
                self.assertNotIn("pageDiffers", same_size)
                steps = core.setup_steps(ti_found=True, student_running=False, connected=True,
                                         check=same_size, signed_in=True, api_key_saved=False)
                self.assertEqual(steps[3]["state"], "done")

    def test_install_requires_the_final_page_hash_to_match_the_bundle(self):
        self.stage_calculator_files()
        before = self.record(page=False, pageSha256=None)
        for digest in (None, self.OLD_PAGE_HASH):
            with self.subTest(digest=digest):
                after = self.record(pageSha256=digest)
                self.core.remote = mock.Mock(return_value=f"CHECK {json.dumps(before)}\nCHECK {json.dumps(after)}")
                self.core._save_calculator_check(before)
                with self.assertRaisesRegex(UserError, "Could not confirm all the files"):
                    self.core.install_calculator(mock.Mock())
                # A wrong final hash asks before replacing; an unread one lets the helper hash it.
                self.assertEqual(self.core.confirm_page_replacement(self.core.last_calculator_check()),
                                 digest is not None)

    def test_usb_mutex_busy_blocks_check_and_install_across_profiles(self):
        self.core.remote = mock.Mock()
        self.usb.side_effect = BlockingIOError
        for profile in (self.home, self.home / "other"):
            with mock.patch.object(self.core, "home", profile), mock.patch.object(self.core, "control_status"):
                self.core.control_status.return_value = {}
                with self.assertRaisesRegex(UserError, core.STOP_BRIDGE_FIRST):
                    self.core.check_calculator()
                with self.assertRaisesRegex(UserError, core.STOP_BRIDGE_FIRST):
                    self.core.install_calculator(mock.Mock())
        self.assertEqual(self.usb.call_args_list, [mock.call()] * 4)
        self.core.remote.assert_not_called()

    def stage_calculator_files(self):
        bundle = self.home / "App folder with spaces" / "calculator"
        self.page, self.ndless = bundle / core.PAGE_NAME, bundle / "ndless"
        self.ndless.mkdir(parents=True)
        for path in (self.page, self.ndless / core.NDLESS_RESOURCES,
                     self.ndless / "ndless.cfg.tns", self.ndless / self.INSTALLER_NAME):
            path.write_bytes(self.PAGE_CONTENT)
        fake_files = mock.patch.object(core, "calculator_files", return_value=(self.page, self.ndless))
        fake_files.start()
        self.addCleanup(fake_files.stop)

    def test_calculator_paths_follow_executable_or_checkout(self):
        folder = self.home / "App folder with spaces"
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "executable", str(folder / "NspireAI.exe")):
            self.assertEqual(core.calculator_files(), (folder / "calculator/nspire_ai.tns",
                                                        folder / "calculator/ndless"))
        self.assertEqual(core.calculator_files(), (core.ROOT / "src/page/nspire_ai.tns",
                                                   core.ROOT / "third_party/ndless-r2022"))


class ApiKeyTests(Base):
    KEY = "sk-proj-" + "A" * 32

    @staticmethod
    def fake_dpapi(data, decrypt=False):
        return data[::-1]

    def setUp(self):
        super().setUp()
        protection = mock.patch("bridge.chatgpt_auth.dpapi", side_effect=self.fake_dpapi)
        self.dpapi = protection.start()
        self.addCleanup(protection.stop)
        acl = mock.patch("bridge.chatgpt_auth.CredentialStore._secure_folder")
        acl.start()
        self.addCleanup(acl.stop)

    def test_key_round_trip_validation_and_removal(self):
        self.assertIsNone(self.core.api_key_stamp())
        for invalid in ("xyz", self.KEY + "\n", self.KEY + "é", " " + self.KEY, self.KEY * 20):
            with self.assertRaisesRegex(UserError, "valid OpenAI API key"):
                self.core.save_api_key(invalid)
        self.dpapi.assert_not_called()
        self.core.save_api_key(self.KEY)
        self.assertEqual(self.core.api_key_path.read_bytes(), self.KEY.encode("ascii")[::-1])
        store = core.CredentialStore(self.core.api_key_path.parent)
        self.assertEqual(store.load_api_key(), self.KEY)
        self.assertFalse(self.core.env_path.exists())
        self.assertFalse(self.core.app_settings_path.exists())
        self.core.remove_api_key()
        self.assertIsNone(store.load_api_key())
        self.core.remove_api_key()

    def test_child_gets_saved_key_only_in_api_mode(self):
        self.core.save_api_key(self.KEY)
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "inherited"}):
            for api in (False, True):
                self.core.set_app_setting("use_api_key", api)
                self.replies = [OSError(), {"ok": True}]
                self.core.start()
                self.win.processes.clear()
                command, kwargs = self.launched[-1]
                self.assertEqual(command[-2:], ["--bridge", "openai" if api else "chatgpt"])
                child = kwargs["env"]
                self.assertEqual(child.get("OPENAI_API_KEY"), self.KEY if api else None)
                if api:
                    self.assertEqual(child["OPENAI_MODEL"], core.DEFAULT_OPENAI_MODEL)
                self.assertEqual(os.environ["OPENAI_API_KEY"], "inherited")
        self.assertNotIn(self.KEY, self.core.log_path.read_text())
        self.assertNotIn(self.KEY, self.core.app_settings_path.read_text())

    def test_missing_key_refuses_start_and_model_is_validated(self):
        self.core.set_app_setting("use_api_key", True)
        with self.assertRaisesRegex(UserError, "Save an OpenAI API key"):
            self.core.start()
        self.assertEqual(self.launched, [])
        with self.assertRaisesRegex(UserError, "valid OpenAI model"):
            self.core.set_api_model("invalid model")
        self.core.set_api_model("gpt-test")
        self.core.save_api_key(self.KEY)
        self.assertEqual(self.core._bridge_backend()[1]["OPENAI_MODEL"], "gpt-test")

    def test_diagnostics_expose_only_whether_the_key_is_saved(self):
        with mock.patch.object(self.core, "chat_status", return_value=core.ChatStatus()):
            self.assertIn("api key: not set", self.core.diagnostics({}))
            self.core.save_api_key(self.KEY)
            self.core.log_path.write_text("old error " + self.KEY)
            report = self.core.diagnostics({})
        self.assertIn("api key: set", report)
        self.assertNotIn(self.KEY, report)


class AccountControllerTests(Base):
    def test_copy_diagnostics_notice_requests_review_before_posting(self):
        notices = []
        self.controller.notice.connect(lambda *args: notices.append(args))
        with mock.patch("desktop.ui.QGuiApplication") as application, \
                mock.patch.object(self.core, "diagnostics", return_value="diagnostics"):
            self.controller.copyDiagnostics()
        application.clipboard.return_value.setText.assert_called_once_with("diagnostics")
        self.assertEqual(notices[-1], ("success", "Diagnostics copied.", "Read it before posting it publicly."))

    def setUp(self):
        super().setUp()
        from PySide6.QtCore import QCoreApplication
        from desktop.ui import Controller
        self.application = QCoreApplication.instance() or QCoreApplication([])
        with mock.patch.object(Controller, "_read_settings"):
            self.controller = Controller(self.core)
        self.addCleanup(self.controller.deleteLater)
        self.controller._run = lambda work, done=None, **kwargs: done(work()) if done else work()
        self.controller.loadModels = mock.Mock()

    def test_plan_notice_only_once_across_startup_and_later_signins(self):
        chat = core.ChatStatus(True, "user@example.com", True)
        with mock.patch.object(self.core, "chat_status", return_value=chat):
            self.controller.refresh_chat()  # already signed in at app startup
            self.assertTrue(self.controller.state["planNoticePending"])
            self.assertFalse(self.core.app_settings().get("plan_notice_shown", False))
            self.controller.acknowledgePlanNotice()  # Got it or dialog closed
            self.assertTrue(self.core.app_settings()["plan_notice_shown"])
            self.controller.refresh_chat()
            self.assertFalse(self.controller.state["planNoticePending"])
            self.controller._set(signedIn=False, planUsage=False)
            self.controller.refresh_chat()  # later sign-in
            self.assertFalse(self.controller.state["planNoticePending"])

    def test_no_notice_without_plan_then_signin_enables_it(self):
        chat = core.ChatStatus(True, "user@example.com", False)
        with mock.patch.object(self.core, "chat_status", return_value=chat):
            self.controller.refresh_chat()
            self.assertFalse(self.controller.state["planNoticePending"])
            self.controller.loadModels.assert_not_called()
            chat.plan_usage = True
            with mock.patch("desktop.ui.subprocess.run", return_value=mock.Mock(
                    returncode=0, stdout="Signed in. Plan usage enabled.\n")):
                self.controller.signIn()
            self.assertTrue(self.controller.state["planNoticePending"])
            self.assertFalse(self.controller.state["signingIn"])

    def test_signout_passes_unconfirmed_message_through(self):
        message = ("Signed out on this PC. ChatGPT didn't confirm the sign-out; to be sure, "
                   "disconnect NspireAI in ChatGPT settings.")
        notices = []
        self.controller.notice.connect(lambda *args: notices.append(args))
        self.controller.refresh_chat = mock.Mock()
        with mock.patch("desktop.ui.subprocess.run", return_value=mock.Mock(stdout=message + "\n", stderr="")):
            self.controller.signOut()
        self.assertEqual(notices, [("info", message, "")])
        self.controller.refresh_chat.assert_called_once()

    def test_models_reload_on_account_change_and_ignore_previous_results(self):
        from desktop.ui import Controller

        controller = self.controller
        controller.loadModels = Controller.loadModels.__get__(controller)
        pending = []

        def run(work, done, **kwargs):
            if work == self.core.models:
                pending.append(done)
            else:
                done(work())

        controller._run = run
        email = "same@example.com"
        old = core.ChatStatus(True, email, True, account=("oaiapp_old", "old"))
        new = core.ChatStatus(True, email, True, account=("oaiapp_new", "new"))
        with mock.patch.object(self.core, "chat_status", side_effect=[old, new, core.ChatStatus(), old]):
            controller.refresh_chat()
            pending.pop(0)([("Old model", "old")])
            self.assertEqual(controller.models, [{"name": "Old model", "slug": "old"}])
            controller.loadModels()  # An old-account refresh is still in flight.

            controller.refresh_chat()
            self.assertEqual(controller.models, [])
            self.assertEqual(len(pending), 2)
            pending.pop(0)([("Stale model", "stale")])
            self.assertEqual(controller.models, [])
            controller.loadModels()
            self.assertEqual(len(pending), 1)  # The new-account load is still in flight.
            pending.pop(0)([("New model", "new")])
            self.assertEqual(controller.models, [{"name": "New model", "slug": "new"}])

            controller.refresh_chat()
            self.assertEqual(controller.models, [])
            self.assertEqual(pending, [])
            controller.refresh_chat()
            pending.pop(0)([("Old model", "old")])
            self.assertEqual(controller.models, [{"name": "Old model", "slug": "old"}])

    def test_expired_account_can_be_forgotten(self):
        record = {"client_id": "oaiapp_test", "subject": "old-account"}

        def sign_out(command, **kwargs):
            self.assertEqual(command[-1], "signout")
            record.clear()
            return mock.Mock(stdout="Signed out.\n", stderr="")

        with mock.patch("bridge.chatgpt_auth.CredentialStore") as store, \
                mock.patch("desktop.ui.subprocess.run", side_effect=sign_out):
            store.return_value.load.side_effect = lambda: dict(record)
            self.controller.refresh_chat()
            self.assertFalse(self.controller.state["signedIn"])
            self.assertTrue(self.controller.state["canForgetAccount"])
            self.controller.signOut()
            self.assertFalse(self.controller.state["canForgetAccount"])

    def test_unreadable_account_can_be_forgotten_without_network_or_losing_api_key(self):
        from bridge.chatgpt_auth import AuthAttempt, ChatGPTAuth, ChatGPTError, CredentialStore
        from scripts.chatgpt import main

        notices = []
        self.controller.notice.connect(lambda *args: notices.append(args))
        with mock.patch.object(CredentialStore, "_secure_folder"), \
                mock.patch("bridge.chatgpt_auth.dpapi", side_effect=ApiKeyTests.fake_dpapi) as dpapi:
            store = CredentialStore(self.home / "chatgpt")
            store.save_api_key(ApiKeyTests.KEY)
            http = mock.Mock()
            auth = ChatGPTAuth(store=store, http=http)

            def signout(command, **kwargs):
                self.assertEqual(command[-1], "signout")
                with mock.patch("scripts.chatgpt.ChatGPTAuth", return_value=auth), \
                        mock.patch("sys.stdout", new_callable=io.StringIO) as output:
                    self.assertEqual(main(["signout"]), 0)
                return mock.Mock(stdout=output.getvalue(), stderr="")

            for damage in ("dpapi", "pointer", "record"):
                with self.subTest(damage=damage):
                    with store.locked():
                        store.save({"client_id": "oaiapp_test", "subject": "old-account"})
                        record_path = store.home / (store._active_name() + ".dat")
                    active_path = store.home / "active"
                    if damage == "pointer":
                        active_path.write_bytes(b"invalid pointer")
                    elif damage == "record":
                        record_path.write_bytes(b"invalid record")
                    else:
                        dpapi.side_effect = ChatGPTError("Cannot unlock ChatGPT credentials for this Windows user.")

                    with mock.patch("desktop.ui.subprocess.run", side_effect=signout):
                        self.controller.refresh_chat()
                        self.assertFalse(self.controller.state["signedIn"])
                        self.assertTrue(self.controller.state["canForgetAccount"])
                        self.assertTrue(self.controller.state["chatError"])
                        self.controller.signOut()

                    self.assertIn("disconnect NspireAI in ChatGPT settings.", notices[-1][1])
                    self.assertFalse(self.controller.state["canForgetAccount"])
                    self.assertFalse(self.controller.state["chatError"])
                    self.assertFalse(active_path.exists())
                    self.assertFalse(record_path.exists())
                    self.assertEqual(http.mock_calls, [])
                    dpapi.side_effect = ApiKeyTests.fake_dpapi
                    self.assertEqual(store.load_api_key(), ApiKeyTests.KEY)
                    attempt = AuthAttempt(store.load(), store.host_id(), "http://127.0.0.1:1455/auth/callback")
                    self.assertIn("client_id=dynamic_agent_client&", attempt.url())

    def test_api_mode_hides_plan_notice_and_marks_running_bridge_for_restart(self):
        self.controller._set(bridge="running", backend="chatgpt", planNoticePending=True)
        self.controller._applied_env = self.controller._env_snapshot()
        # Use the real settings reader for this transition.
        self.controller.setApiMode(True)
        self.assertTrue(self.controller.state["useApiKey"])
        self.assertTrue(self.controller.state["restartPending"])
        self.assertFalse(self.controller.state["planNoticePending"])
        with mock.patch.object(self.core, "chat_status") as status:
            self.controller.refresh_chat()
            status.assert_not_called()
            status.return_value = core.ChatStatus()
            self.controller.setApiMode(False)
            status.assert_called_once()
        self.assertFalse(self.controller.state["restartPending"])

    def test_install_confirmation_requests_confirmation_before_copy(self):
        confirmations = []
        notices = []
        self.controller.confirmInstall.connect(confirmations.append)
        self.controller.notice.connect(lambda *args: notices.append(args))
        self.controller.requestInstall()
        self.assertEqual(notices[-1], ("warning", core.CHECK_FIRST, ""))
        check = CalculatorSetupTests.record(os="6.5.0.1")
        rejected = self.core._save_calculator_check(check)
        self.controller.requestInstall()
        self.assertEqual(notices[-1], ("warning", rejected["message"], ""))
        self.assertEqual(confirmations, [])
        size = CalculatorSetupTests.PAGE_SIZE
        cases = ((False, size, None, False), (True, size, None, False), (True, size + 1, None, True),
                 (True, size, CalculatorSetupTests.OLD_PAGE_HASH, True),
                 (True, size, CalculatorSetupTests.PAGE_HASH, False))
        page_file = mock.Mock(**{"stat.return_value.st_size": size})
        with mock.patch.object(core, "bundled_page_hash", return_value=CalculatorSetupTests.PAGE_HASH), \
                mock.patch.object(core, "calculator_files", return_value=(page_file, self.core.home / "no-ndless")), \
                mock.patch.object(self.core, "install_calculator", return_value={}) as install:
            for page, page_size, page_hash, replace in cases:
                self.core._save_calculator_check(CalculatorSetupTests.record(page=page, pageSize=page_size,
                                                                             pageSha256=page_hash))
                self.controller.requestInstall()
                self.assertEqual(confirmations[-1], replace)
            install.assert_not_called()
            self.controller.installCalculator(True)
            install.assert_called_once_with(mock.ANY, replace_page=True)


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
    def test_env_limit_applies_to_final_encoded_file_before_creating_temp(self):
        original = b"CHATGPT_MODEL=old\n"
        self.core.env_path.write_bytes(original)
        key = "NSPIREAI_EXTRA_PROMPT"
        expected = original + f'{key}="\\u00e9"\n'.encode("ascii")
        with mock.patch.object(core, "MAX_ENV_BYTES", len(expected) - 1), \
                mock.patch("desktop.core.tempfile.mkstemp") as temporary:
            with self.assertRaisesRegex(UserError, "^Extra instructions are too long$"):
                self.core.set_env_value(key, "é")
            temporary.assert_not_called()
        self.assertEqual(self.core.env_path.read_bytes(), original)
        with mock.patch.object(core, "MAX_ENV_BYTES", len(expected)):
            self.core.set_env_value(key, "é")
        self.assertEqual(self.core.env_path.read_bytes(), expected)

    def test_env_uses_distinct_temp_files_and_cleans_up_after_replace_failure(self):
        original = b"CHATGPT_MODEL=old\n"
        self.core.env_path.write_bytes(original)
        temporary_paths = []

        def fail_replace(source, destination):
            temporary = Path(source)
            self.assertEqual(temporary.parent, self.core.env_path.parent)
            self.assertEqual(temporary.suffix, ".tmp")
            self.assertEqual(temporary.read_bytes(), b"CHATGPT_MODEL=new\n")
            self.assertEqual(destination, self.core.env_path)
            temporary_paths.append(temporary)
            raise OSError("replace failed")

        with mock.patch("desktop.core.os.replace", side_effect=fail_replace):
            for _ in range(2):
                with self.assertRaisesRegex(OSError, "replace failed"):
                    self.core.set_env_value("CHATGPT_MODEL", "new")
        self.assertEqual(len(set(temporary_paths)), 2)
        self.assertFalse(any(path.exists() for path in temporary_paths))
        self.assertEqual(self.core.env_path.read_bytes(), original)

    def test_web_fails_closed_and_app_settings_require_json_booleans(self):
        settings = self.home / "settings.json"
        self.assertTrue(self.core.web_enabled())
        with self.assertLogs("desktop.core", "WARNING") as logs:
            settings.write_text('{"web": "false"}', encoding="utf-8")
            self.assertFalse(self.core.web_enabled())
            settings.write_text("[" * 2000, encoding="utf-8")
            self.assertFalse(self.core.web_enabled())
            self.core.app_settings_path.write_text(
                '{"start_bridge_on_open": "false", "tray_hint_shown": 1}', encoding="utf-8")
            self.assertEqual(self.core.app_settings(), {})
        self.assertEqual(len(logs.output), 2)
        settings.write_text('{"web": true}', encoding="utf-8")
        self.assertTrue(self.core.web_enabled())

    def test_only_lf_delimits_env_lines(self):
        self.core.env_path.write_bytes(b'CHATGPT_MODEL="one\rOTHER=two"\r\n')
        expected = {"CHATGPT_MODEL": "one\rOTHER=two"}
        self.assertEqual(self.core.env_values(), expected)
        self.core.set_env_value("CHATGPT_REASONING", "low")
        expected["CHATGPT_REASONING"] = "low"
        self.assertEqual(self.core.env_values(), expected)

    def test_extra_instructions_line_separators_round_trip(self):
        separators = "\u2028\u2029\u0085\v\f\x1c\x1d\x1e"
        value = "start" + "OTHER=value".join(separators) + "end"
        self.core.set_env_value("NSPIREAI_EXTRA_PROMPT", value)
        self.assertEqual(self.core.env_values(), {"NSPIREAI_EXTRA_PROMPT": value})
        self.assertEqual(len(self.core.env_path.read_text(encoding="utf-8").splitlines()), 1)
        # Legacy JSON with literal Unicode separators remains one setting on read and rewrite.
        self.core.env_path.write_text('NSPIREAI_EXTRA_PROMPT=' + json.dumps(value, ensure_ascii=False) + '\n',
                                      encoding="utf-8", newline="\n")
        self.assertEqual(self.core.env_values(), {"NSPIREAI_EXTRA_PROMPT": value})
        self.core.set_env_value("CHATGPT_MODEL", "test")
        self.assertEqual(self.core.env_values(), {"NSPIREAI_EXTRA_PROMPT": value, "CHATGPT_MODEL": "test"})

    def test_extra_instructions_round_trip_without_changing_other_settings(self):
        path = self.home / "env"
        path.write_text("# settings\nCHATGPT_MODEL=old\nNSPIREAI_EXTRA_PROMPT='old text'\n")
        instructions = 'Use "SI" units and \\LaTeX.\r\nCHATGPT_MODEL=instructions, not a setting\nUnicode: \u00e9'
        self.core.set_env_value("NSPIREAI_EXTRA_PROMPT", instructions)
        self.assertEqual(self.core.env_values(), {
            "CHATGPT_MODEL": "old",
            "NSPIREAI_EXTRA_PROMPT": instructions.replace("\r\n", "\n"),
        })
        from bridge.pagehost import DEFAULT_SYSTEM_PROMPT, effective_system_prompt
        with mock.patch.dict(os.environ, self.core.env_values(), clear=True):
            self.assertEqual(effective_system_prompt(),
                             DEFAULT_SYSTEM_PROMPT + "\n\n" + instructions.replace("\r\n", "\n"))
        self.assertEqual(len(path.read_text().splitlines()), 3)
        self.assertNotIn(b"\r", path.read_bytes())
        self.core.set_env_value("NSPIREAI_EXTRA_PROMPT", "updated\ntext")
        self.assertEqual(self.core.env_values()["NSPIREAI_EXTRA_PROMPT"], "updated\ntext")
        self.core.set_env_value("NSPIREAI_EXTRA_PROMPT", None)
        self.assertEqual(path.read_text(), "# settings\nCHATGPT_MODEL=old\n")

    def test_extra_instructions_refuse_control_characters_and_preserve_env(self):
        self.core.set_env_value("NSPIREAI_EXTRA_PROMPT", "Keep this")
        before = (self.home / "env").read_bytes()
        for bad in ("bad\0text", "bad\x1btext"):
            with self.assertRaises(ValueError):
                self.core.set_env_value("NSPIREAI_EXTRA_PROMPT", bad)
            self.assertEqual((self.home / "env").read_bytes(), before)
        with self.assertRaises(ValueError):
            self.core.set_env_value("NSPIREAI_SYSTEM_PROMPT", "not an editable setting")

    def test_settings_controller_loads_saves_and_marks_extra_instructions_for_restart(self):
        from PySide6.QtCore import QCoreApplication
        from desktop.ui import Controller

        application = QCoreApplication.instance() or QCoreApplication([])
        self.core.set_env_value("NSPIREAI_EXTRA_PROMPT", "Saved instructions")
        with mock.patch("bridge.winhost.locate_ti_home"):
            controller = Controller(self.core)
            self.assertEqual(controller.state["extraPrompt"], "Saved instructions")
            controller._state["bridge"] = "running"
            controller._applied_env = controller._env_snapshot()
            controller.setEnv("NSPIREAI_EXTRA_PROMPT", "New\ninstructions")
            self.assertEqual(self.core.env_values()["NSPIREAI_EXTRA_PROMPT"], "New\ninstructions")
            self.assertEqual(controller.state["extraPrompt"], "New\ninstructions")
            self.assertTrue(controller.state["restartPending"])
            controller.setEnv("NSPIREAI_EXTRA_PROMPT", "")
            self.assertNotIn("NSPIREAI_EXTRA_PROMPT", self.core.env_values())
            self.assertEqual(controller.state["extraPrompt"], "")
        controller.deleteLater()
        application.processEvents()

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

    def test_web_write_failure_warns_and_refreshes_the_switch_from_disk(self):
        from PySide6.QtCore import QCoreApplication
        from desktop.ui import Controller

        application = QCoreApplication.instance() or QCoreApplication([])
        path = self.home / "settings.json"
        path.write_text('{"web": true}', encoding="utf-8")
        notices, switch_values = [], []
        with mock.patch("bridge.winhost.locate_ti_home"):
            controller = Controller(self.core)
            controller.notice.connect(lambda *args: notices.append(args))
            controller.stateChanged.connect(lambda: switch_values.append(controller.state["web"]))
            with mock.patch.object(core.os, "replace", side_effect=PermissionError):
                with self.assertRaisesRegex(UserError, "^Could not save the web setting$"):
                    self.core.set_web(False)
                controller.setWeb(False)
        self.assertEqual(notices, [("warning", "Could not save the web setting", "")])
        self.assertEqual(switch_values, [True])
        self.assertTrue(json.loads(path.read_bytes())["web"])
        controller.deleteLater()
        application.processEvents()

    def test_app_settings(self):
        self.assertEqual(self.core.app_settings(), {})
        self.core.set_app_setting("start_bridge_on_open", True)
        self.assertEqual(self.core.app_settings(), {"start_bridge_on_open": True})


class ShortcutTests(Base):
    def test_once_per_exe_location(self):
        calls = []
        run = lambda command, **kwargs: calls.append((command, kwargs))
        exe = Path(self.tmp.name) / "NspireAI-'\u2018\u2019\u201a\u201b" / "NspireAI.exe"
        self.assertTrue(self.core.update_shortcuts(exe, run=run))
        self.assertFalse(self.core.update_shortcuts(exe, run=run))
        self.assertEqual(len(calls), 1)
        script = calls[0][0][-1]
        self.assertIn("'NspireAI Start','NspireAI Stop','NspireAI Status'", script)
        self.assertIn("-like '*NspireAI*.cmd'", script)
        self.assertNotIn(str(exe.resolve()), script)
        self.assertIn("$env:NSPIREAI_LNK_TARGET", script)
        self.assertIn("$env:NSPIREAI_LNK_DIR", script)
        self.assertEqual(calls[0][1]["env"]["NSPIREAI_LNK_TARGET"], str(exe.resolve()))
        self.assertEqual(calls[0][1]["env"]["NSPIREAI_LNK_DIR"], str(exe.resolve().parent))
        self.assertTrue(self.core.update_shortcuts(Path(self.tmp.name) / "NspireAI-2.1" / "NspireAI.exe", run=run))
        self.assertEqual(calls[1][0][-1], script)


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
    def test_desktop_bridge_consumes_secret_before_probing_and_pins_openai_endpoint(self):
        from scripts.win import run_bridge

        key = ApiKeyTests.KEY
        legacy = {"OPENAI_API_KEY": "legacy", "OPENAI_MODEL": "legacy-model",
                  "OPENAI_BASE_URL": "https://example.invalid/v1", "OPENAI_LOG": "debug"}
        child_env = {"OPENAI_API_KEY": key, "OPENAI_MODEL": "gpt-example",
                     "NSPIRE_SKIP_USB_GATE": "1"}

        def fake_bridge(argv, *, api_key):
            self.assertNotIn("OPENAI_API_KEY", os.environ)
            self.assertNotIn("OPENAI_LOG", os.environ)
            self.assertEqual(api_key, key)
            self.assertEqual(argv, ["--backend", "openai", "--model", "gpt-example",
                                    "--base-url", "https://api.openai.com/v1"])
            return 0

        with mock.patch.dict(os.environ, child_env, clear=True), \
                mock.patch.object(run_bridge, "read_env_file", return_value=legacy), \
                mock.patch.object(run_bridge, "env_file_path", return_value=core.ROOT / "unused"), \
                mock.patch.object(run_bridge, "default_home", return_value=core.ROOT), \
                mock.patch.object(run_bridge, "InstanceLock"), \
                mock.patch.object(run_bridge, "UsbMutex"), \
                mock.patch("bridge.winhost.require_student_closed") as student, \
                mock.patch("bridge.navnet_bridge.main", side_effect=fake_bridge) as bridge:
            self.assertEqual(run_bridge.main(["--desktop", "openai"]), 0)
            student.assert_called_once()
            bridge.assert_called_once()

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

    def test_desktop_keeps_profile_and_takeover_settings_after_loading_env(self):
        from scripts.win import run_bridge

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "env").write_text("nSpIrEaI_hOmE=elsewhere\nnspireai_no_takeover=0\n"
                                     "NSPIREAI_FORCE_TAKEOVER=1\nCHATGPT_MODEL=example\n",
                                     encoding="utf-8", newline="\n")

            def fake_script(path, args):
                self.assertEqual(path, runner.BRIDGE_SCRIPT)
                self.assertEqual(run_bridge.main(args), 0)
                self.assertEqual(os.environ["NSPIREAI_HOME"], str(home))
                self.assertEqual(os.environ["NSPIREAI_NO_TAKEOVER"], "1")
                self.assertEqual(os.environ["NSPIREAI_FORCE_TAKEOVER"], "0")
                self.assertEqual(os.environ["CHATGPT_MODEL"], "example")

            with mock.patch.dict(os.environ, {"NSPIREAI_HOME": tmp}, clear=True), \
                    mock.patch.object(sys, "meta_path", sys.meta_path.copy()), \
                    mock.patch("desktop.runner.threading.Thread") as watcher, \
                    mock.patch.object(runner, "run_script", side_effect=fake_script) as run, \
                    mock.patch.object(run_bridge, "InstanceLock") as lock, \
                    mock.patch.object(run_bridge, "UsbMutex"), \
                    mock.patch.object(run_bridge, "run_with_usb", return_value=0) as launch, \
                    mock.patch.object(sys, "stderr", new_callable=io.StringIO) as log:
                runner.bridge_mode(["chatgpt"])
            run.assert_called_once_with(runner.BRIDGE_SCRIPT, ["--desktop", "chatgpt"])
            self.assertEqual(watcher.call_args.kwargs["args"][0], home)
            lock.assert_called_once_with(home / "bridge.lock")
            launch.assert_called_once()
            self.assertEqual(log.getvalue().splitlines(), ["Ignoring env file overrides of desktop settings: "
                                                          "NSPIREAI_FORCE_TAKEOVER, NSPIREAI_HOME, NSPIREAI_NO_TAKEOVER"])

    def test_script_mode_only_runs_bundled_scripts(self):
        self.assertFalse(runner.script_mode(["--something"]))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "bundle"
            root.mkdir()
            bundled = root / "script.py"
            bundled.write_text("# bundled script\n")
            outside = Path(tmp) / "outside.py"
            outside.write_text("# outside the bundle\n")
            with mock.patch.object(runner, "ROOT", root), mock.patch.object(runner, "run_script") as run:
                self.assertTrue(runner.script_mode([str(bundled), "argument"]))
                run.assert_called_once_with(bundled.resolve(), ["argument"])
                run.reset_mock()
                with self.assertRaises(SystemExit):
                    runner.script_mode([str(outside)])
                run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
