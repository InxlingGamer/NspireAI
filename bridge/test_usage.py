from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import json
import tempfile
import unittest
import unittest.mock
from datetime import timezone

from bridge import usage
from bridge.usage import UsageSnapshot, UsageTracker, UsageWindow

NOW = 1_800_000_000.0   # 2027-01-15 08:00 UTC
UTC = timezone.utc


def headers(**values):
    return {f"x-codex-{name.replace('_', '-')}": str(value) for name, value in values.items()}


class ParseTests(unittest.TestCase):
    def test_headers_give_both_windows(self):
        snapshot = usage.from_headers(headers(
            primary_used_percent=62.5, primary_window_minutes=300, primary_reset_at=int(NOW + 3600),
            secondary_used_percent=31, secondary_window_minutes=10080, secondary_reset_at=int(NOW + 86400)), NOW)
        self.assertEqual(snapshot, UsageSnapshot((UsageWindow(62.5, 300, NOW + 3600),
                                                  UsageWindow(31.0, 10080, NOW + 86400, "secondary")), NOW))

    def test_header_names_are_case_insensitive_and_others_ignored(self):
        snapshot = usage.from_headers({"X-Codex-Primary-Used-Percent": "10", "Content-Type": "x"}, NOW)
        self.assertEqual(snapshot.windows, (UsageWindow(10.0, None, None),))

    def test_missing_or_unusable_headers_give_nothing(self):
        for bad in ({}, {"content-type": "text/event-stream"}, None, 5, "x-codex-primary-used-percent",
                    headers(primary_used_percent="nan"), headers(primary_used_percent="inf"),
                    headers(primary_used_percent="1" * 40), headers(primary_used_percent="-5"),
                    headers(primary_used_percent="5000"), headers(primary_used_percent="50, 60"),
                    headers(primary_used_percent="-1"), headers(primary_used_percent="-0.5")):
            with self.subTest(bad=bad):
                self.assertIsNone(usage.from_headers(bad, NOW))

    def test_values_are_clamped_and_bad_parts_dropped(self):
        snapshot = usage.from_headers(headers(primary_used_percent="100.4", primary_window_minutes="300.5",
                                              primary_reset_at=str(NOW + 10 ** 9)), NOW)
        self.assertEqual(snapshot.windows, (UsageWindow(100.0, None, None),))
        snapshot = usage.from_headers(headers(primary_used_percent="0", primary_window_minutes="0"), NOW)
        self.assertEqual(snapshot.windows, (UsageWindow(0.0, None, None),))

    def test_repeated_header_values(self):
        snapshot = usage.from_headers(headers(primary_used_percent="25, 25", primary_window_minutes="300,300"), NOW)
        self.assertEqual(snapshot.windows, (UsageWindow(25.0, 300, None),))

    def test_huge_numbers_are_dropped_not_raised(self):
        huge = 10 ** 400
        self.assertIsNone(usage.from_event({"rate_limits": {"primary": {"used_percent": huge}}}, NOW))
        snapshot = usage.from_event({"rate_limits": {"primary": {
            "used_percent": 5, "window_minutes": huge, "resets_at": huge, "reset_after_seconds": huge}}}, NOW)
        self.assertEqual(snapshot.windows, (UsageWindow(5.0, None, None),))
        snapshot = usage.from_event({"rate_limits": {"primary": {
            "used_percent": 5, "reset_after_seconds": huge}}}, NOW)
        self.assertEqual(snapshot.windows, (UsageWindow(5.0, None, None),))

    def test_millisecond_reset_times(self):
        snapshot = usage.from_headers(headers(primary_used_percent=1, primary_reset_at=int((NOW + 60) * 1000)), NOW)
        self.assertEqual(snapshot.windows[0].resets_at, NOW + 60)

    def test_event_forms(self):
        event = {"type": "codex.rate_limits", "rate_limits": {
            "primary": {"used_percent": 100.0, "window_minutes": 300, "resets_at": NOW + 600},
            "secondary": {"used_percent": 31, "window_minutes": 10080, "reset_after_seconds": 7200}}}
        snapshot = usage.from_event(event, NOW)
        self.assertEqual(snapshot.windows, (UsageWindow(100.0, 300, NOW + 600),
                                            UsageWindow(31.0, 10080, NOW + 7200, "secondary")))
        for bad in (None, [], {}, {"rate_limits": []}, {"rate_limits": {"primary": "full"}},
                    {"rate_limits": {"primary": {"used_percent": True}}}):
            with self.subTest(bad=bad):
                self.assertIsNone(usage.from_event(bad, NOW))


class TrackerTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "cache" / "usage.json"
        self.now = NOW
        self.key = UsageTracker.account_key("client", "subject")

    def tracker(self):
        return UsageTracker(self.path, clock=lambda: self.now)

    def test_account_key_is_short_and_one_way(self):
        self.assertEqual(len(self.key), usage.ACCOUNT_KEY_CHARS)
        self.assertEqual(self.key, UsageTracker.account_key("client", "subject"))
        self.assertNotEqual(self.key, UsageTracker.account_key("client", "other"))
        self.assertNotEqual(UsageTracker.account_key("a\0b", "c"), UsageTracker.account_key("a", "b\0c"))

    def test_reports_need_the_current_account(self):
        tracker = self.tracker()
        tracker.note_headers(headers(primary_used_percent=5), self.key)
        tracker.note_limit(self.key)
        self.assertEqual(tracker.state(), (None, None))   # no account yet
        tracker.set_account(self.key)
        tracker.note_headers(headers(primary_used_percent=5), "0" * 16)
        tracker.note_limit("0" * 16)
        self.assertEqual(tracker.state(), (None, None))   # another account's answer
        tracker.note_headers(headers(primary_used_percent=5), self.key)
        tracker.note_limit(self.key)
        self.assertEqual(tracker.state(), (UsageSnapshot((UsageWindow(5.0, None, None),), NOW), NOW))

    def test_saved_across_restarts_without_account_ids(self):
        tracker = self.tracker()
        tracker.set_account(self.key)
        tracker.note_event({"rate_limits": {"primary": {"used_percent": 40, "window_minutes": 300,
                                                        "resets_at": NOW + 60}}}, self.key)
        tracker.note_limit(self.key)
        text = self.path.read_text(encoding="utf-8")
        self.assertNotIn("client", text)
        self.assertNotIn("subject", text)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])   # no temp files left
        again = self.tracker()
        self.assertEqual(again.state(), tracker.state())
        again.set_account(self.key)
        self.assertEqual(again.state(), tracker.state())

    def test_new_account_forgets_old_reports(self):
        tracker = self.tracker()
        tracker.set_account(self.key)
        tracker.note_headers(headers(primary_used_percent=5), self.key)
        other = UsageTracker.account_key("client", "other")
        tracker.set_account(other)
        self.assertEqual(tracker.state(), (None, None))
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["account"], other)
        self.assertEqual(self.tracker().state(), (None, None))

    def test_damaged_or_odd_files_are_ignored(self):
        self.path.parent.mkdir(parents=True)
        window = {"used_percent": 5, "window_minutes": 300, "resets_at": NOW}
        good = {"account": self.key, "observed_at": NOW, "limit_at": NOW, "windows": [window]}
        for content in (b"{", b"[]", b"null", b"\xff\xfe", b"[" * 5000,
                        json.dumps({**good, "account": "short"}).encode(),
                        json.dumps({**good, "pad": "x" * usage.MAX_USAGE_FILE_BYTES}).encode()):
            with self.subTest(content=content[:20]):
                self.path.write_bytes(content)
                self.assertEqual(self.tracker().state(), (None, None))
        self.path.write_bytes(json.dumps({**good, "observed_at": NOW - 10 ** 9, "limit_at": "x",
                                          "windows": [window, "bad", {"used_percent": "nan"}]}).encode())
        self.assertEqual(self.tracker().state(), (None, None))
        self.path.write_bytes(json.dumps({**good, "windows": [{"used_percent": "nan"}, window]}).encode())
        self.assertEqual(self.tracker().state()[0].windows, (UsageWindow(5.0, 300, NOW, "secondary"),))
        self.path.write_bytes(json.dumps({**good, "observed_at": 10 ** 400}).encode())
        self.assertEqual(self.tracker().state(), (None, NOW))

    def test_weekly_only_report_keeps_its_slot_across_restarts(self):
        tracker = self.tracker()
        tracker.set_account(self.key)
        tracker.note_headers(headers(secondary_used_percent=31, secondary_window_minutes=10080), self.key)
        self.assertEqual(self.tracker().state()[0].windows, (UsageWindow(31.0, 10080, None, "secondary"),))

    def test_one_response_merges_and_a_new_response_replaces(self):
        tracker = self.tracker()
        tracker.set_account(self.key)
        first = object()
        tracker.note_headers(headers(primary_used_percent=10, primary_window_minutes=300,
                                     primary_reset_at=int(NOW + 60), secondary_used_percent=20), self.key, first)
        tracker.note_event({"rate_limits": {"primary": {"used_percent": 11}}}, self.key, first)
        self.assertEqual(tracker.state()[0].windows, (UsageWindow(11.0, 300, NOW + 60),
                                                      UsageWindow(20.0, None, None, "secondary")))
        tracker.note_event({"rate_limits": {"primary": {"used_percent": 12}}}, self.key, object())
        self.assertEqual(tracker.state()[0].windows, (UsageWindow(12.0, None, None),))

    def test_fields_without_a_percentage_still_merge(self):
        tracker = self.tracker()
        tracker.set_account(self.key)
        response = object()
        tracker.note_event({"rate_limits": {"primary": {"window_minutes": 300}}}, self.key, response)
        self.assertEqual(tracker.state(), (None, None))       # nothing to show yet
        tracker.note_headers(headers(primary_used_percent=25), self.key, response)
        tracker.note_event({"rate_limits": {"primary": {"reset_after_seconds": 120}}}, self.key, response)
        self.assertEqual(tracker.state()[0].windows, (UsageWindow(25.0, 300, NOW + 120),))
        # A later response with only partial fields keeps the last full report.
        tracker.note_event({"rate_limits": {"primary": {"window_minutes": 300}}}, self.key, object())
        self.assertEqual(tracker.state()[0].windows, (UsageWindow(25.0, 300, NOW + 120),))

    def test_unusable_absolute_reset_falls_back_to_the_countdown(self):
        for bad in ("", "soon", NOW + 10 ** 9, True):
            with self.subTest(bad=bad):
                snapshot = usage.from_event({"rate_limits": {"primary": {
                    "used_percent": 25, "reset_at": bad, "reset_after_seconds": 120}}}, NOW)
                self.assertEqual(snapshot.windows, (UsageWindow(25.0, None, NOW + 120),))

    def test_huge_integers_do_not_break_the_answer_stream(self):
        from bridge.chatgpt_backend import sse_events
        big = "9" * 5000
        lines = ['data: {"type":"codex.rate_limits","rate_limits":{"primary":{"used_percent":' + big + '}}}', "",
                 'data: {"type":"response.output_text.delta","delta":"ok","sequence_number":3}', ""]
        events = list(sse_events(lines))
        self.assertEqual(events[1]["sequence_number"], 3)
        self.assertIsNone(usage.from_event(events[0], NOW))

    def test_negative_countdown_keeps_the_percentage(self):
        snapshot = usage.from_event({"rate_limits": {"primary": {"used_percent": 25,
                                                                 "reset_after_seconds": -1}}}, NOW)
        self.assertEqual(snapshot.windows, (UsageWindow(25.0, None, None),))
        snapshot = usage.from_event({"rate_limits": {"primary": {"used_percent": 25,
                                                                 "resets_at": NOW - 60}}}, NOW)
        self.assertEqual(snapshot.windows, (UsageWindow(25.0, None, NOW - 60),))

    def test_menu_read_writes_nothing_and_never_waits_for_a_save(self):
        import threading
        from unittest.mock import patch
        tracker = self.tracker()
        tracker.set_account(self.key)
        before = self.path.read_bytes()
        other = UsageTracker.account_key("client", "other")
        self.assertEqual(tracker.state_for(other), (None, None))
        self.assertEqual(self.path.read_bytes(), before)
        tracker.state_for(self.key)
        started, release = threading.Event(), threading.Event()
        real_write = Path.write_text

        def slow_write(path, *args, **kwargs):
            started.set()
            release.wait(5)
            return real_write(path, *args, **kwargs)
        with patch.object(Path, "write_text", slow_write):
            saver = threading.Thread(target=tracker.note_limit, args=(self.key,))
            saver.start()
            started.wait(5)
            try:
                self.assertEqual(tracker.state_for(self.key), (None, NOW))   # not blocked by the write
            finally:
                release.set()
                saver.join()

    def test_save_retries_a_brief_sharing_violation(self):
        from unittest.mock import patch
        sleeps = []
        tracker = UsageTracker(self.path, clock=lambda: self.now, sleep=sleeps.append)
        tracker.set_account(self.key)
        real_replace = usage.os.replace
        failures = [PermissionError(32, "in use")]

        def flaky(source, target):
            if failures:
                raise failures.pop()
            return real_replace(source, target)
        with patch.object(usage.os, "replace", flaky):
            tracker.note_limit(self.key)
        self.assertEqual(sleeps, [0.05])
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["limit_at"], NOW)
        with patch.object(usage.os, "replace", side_effect=PermissionError(32, "in use")):
            tracker.note_headers(headers(primary_used_percent=5), self.key)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])   # temp file removed
        self.assertEqual(tracker.state()[0].windows, (UsageWindow(5.0, None, None),))

    def test_state_for_switches_accounts_in_one_step(self):
        tracker = self.tracker()
        tracker.set_account(self.key)
        tracker.note_limit(self.key)
        self.assertEqual(tracker.state_for(self.key), (None, NOW))
        other = UsageTracker.account_key("client", "other")
        self.assertEqual(tracker.state_for(other), (None, None))
        tracker.note_limit(self.key)      # a late answer from the old account
        self.assertEqual(tracker.state_for(other), (None, None))

    def test_unwritable_folder_keeps_memory_copy(self):
        self.path.parent.parent.joinpath("cache").write_text("a file, not a folder")
        tracker = self.tracker()
        tracker.set_account(self.key)
        tracker.note_headers(headers(primary_used_percent=5), self.key)
        self.assertEqual(tracker.state()[0].windows, (UsageWindow(5.0, None, None),))

    def test_no_path_keeps_memory_only(self):
        tracker = UsageTracker(None, clock=lambda: NOW)
        tracker.set_account(self.key)
        tracker.note_headers(headers(primary_used_percent=5), self.key)
        self.assertIsNotNone(tracker.state()[0])


class TextTests(unittest.TestCase):
    def test_window_names(self):
        self.assertEqual([usage.window_name(m) for m in (300, 10080, None, 1440, 120, 45)],
                         ["5-hour limit", "Weekly limit", "Usage limit", "1-day limit", "2-hour limit",
                          "45-minute limit"])

    def test_times(self):
        self.assertEqual(usage.when(NOW + 3600 * 14 + 26 * 60, NOW, UTC), "10:26 pm")
        self.assertEqual(usage.when(NOW - 8 * 3600, NOW, UTC), "12:00 am")
        self.assertEqual(usage.when(NOW + 86400 + 4 * 3600, NOW, UTC), "tomorrow 12:00 pm")
        self.assertEqual(usage.when(NOW - 86400, NOW, UTC), "yesterday 8:00 am")
        self.assertEqual(usage.when(NOW + 3 * 86400, NOW, UTC), "Mon 8:00 am")
        self.assertEqual(usage.when(NOW + 9 * 86400, NOW, UTC), "Jan 24, 8:00 am")
        self.assertEqual([usage.until(NOW + s, NOW) for s in (0, 59, 600, 3600, 3660 * 2, 86400, 90000)],
                         ["in 1 min", "in 1 min", "in 10 min", "in 1 h", "in 2 h 2 min", "in 1 d", "in 1 d 1 h"])

    def test_screen_lines(self):
        snapshot = UsageSnapshot((UsageWindow(31.0, 10080, NOW + 2 * 86400),
                                  UsageWindow(62.4, 300, NOW + 2 * 3600)), NOW - 300)
        self.assertEqual(usage.usage_lines(snapshot, None, NOW, UTC), [
            "**ChatGPT plan usage**", "",
            "5-hour limit: **38% left** (62% used)", "resets 10:00 am (in 2 h)",
            "Weekly limit: **69% left** (31% used)", "resets Sun 8:00 am (in 2 d)",
            "Updated 7:55 am", "Manage usage: chatgpt.com/settings/usage"])

    def test_screen_lines_after_reset_and_limit(self):
        snapshot = UsageSnapshot((UsageWindow(100.0, 300, NOW - 60),), NOW - 3600)
        lines = usage.usage_lines(snapshot, NOW - 3600, NOW, UTC)
        self.assertIn("5-hour limit: reset at 7:59 am", lines)
        self.assertIn("(new numbers with ChatGPT's next report)", lines)
        self.assertIn("Last limit hit: 7:00 am", lines)
        # An old limit hit that a newer report has replaced is left out.
        later = UsageSnapshot((UsageWindow(5.0, 300, None),), NOW)
        self.assertNotIn("Last limit hit", " ".join(usage.usage_lines(later, NOW - 2 * 86400, NOW, UTC)))

    def test_no_report_yet(self):
        lines = usage.usage_lines(None, None, NOW, UTC)
        self.assertIn("No usage report yet. ChatGPT may send one with its next answer.", lines)
        self.assertEqual(lines[-1], "Manage usage: chatgpt.com/settings/usage")


class BackendUsageTests(unittest.TestCase):
    def setUp(self):
        from bridge.chatgpt_auth import ChatGPTAuth
        from bridge.chatgpt_backend import ChatGPTPlanBackend
        from bridge.test_chatgpt import FakeHTTP, MemoryStore, credentials
        self.credentials = credentials
        self.store = MemoryStore(credentials())
        self.http = FakeHTTP()
        self.tracker = UsageTracker(None, clock=lambda: NOW)
        self.backend = ChatGPTPlanBackend(auth=ChatGPTAuth(self.store, self.http, clock=lambda: 1000),
                                          http=self.http, sleep=lambda _: None, wall_clock=lambda: NOW,
                                          usage=self.tracker)
        self.messages = [dict(role="user", content="hello")]

    def stream(self, response_headers=None, events=()):
        from bridge.chatgpt_auth import Reply
        self.http.streams.append((Reply(200, {}, response_headers), list(events) + [
            dict(type="response.output_text.delta", delta="answer"),
            dict(type="response.completed", response={"output": []})]))

    def test_answer_headers_are_recorded(self):
        self.stream(headers(primary_used_percent=12, primary_window_minutes=300, primary_reset_at=int(NOW + 60)))
        self.assertEqual(self.backend.complete(self.messages), "answer")
        snapshot, limit_at = self.backend.usage_state()
        self.assertEqual(snapshot.windows, (UsageWindow(12.0, 300, NOW + 60),))
        self.assertIsNone(limit_at)

    def test_rate_limit_event_is_recorded_and_not_shown(self):
        self.stream(events=[{"type": "codex.rate_limits", "rate_limits": {
            "secondary": {"used_percent": 31, "window_minutes": 10080}}}])
        self.assertEqual(self.backend.complete(self.messages), "answer")
        self.assertEqual(self.backend.usage_state()[0].windows, (UsageWindow(31.0, 10080, None, "secondary"),))

    def test_usage_limit_is_recorded(self):
        from bridge.chatgpt_auth import ChatGPTUsageLimit
        from bridge.test_chatgpt import failure
        self.http.streams.append(failure("subscription_sharing_usage_limit_exceeded", 429))
        with self.assertRaises(ChatGPTUsageLimit), self.assertLogs("bridge.chatgpt_auth", level="WARNING"):
            self.backend.complete(self.messages)
        self.assertEqual(self.backend.usage_state(), (None, NOW))

    def test_signed_out_and_account_change(self):
        self.stream(headers(primary_used_percent=12))
        self.backend.complete(self.messages)
        self.store.save(self.credentials(subject="someone-else"))
        self.assertEqual(self.backend.usage_state(), (None, None))
        self.store.forget()
        self.assertIsNone(self.backend.usage_state())
        self.store.save(self.credentials(subject=None))
        self.assertIsNone(self.backend.usage_state())

    def test_usage_read_never_waits_for_the_credentials(self):
        from bridge.usage import UsageUnavailable
        import threading
        held, release = threading.Event(), threading.Event()

        def hold():
            with self.store.locked():
                held.set()
                release.wait(5)
        worker = threading.Thread(target=hold)
        worker.start()
        held.wait(5)
        try:
            with self.assertRaisesRegex(UsageUnavailable, "busy"):
                self.backend.usage_state()
        finally:
            release.set()
            worker.join()
        self.assertEqual(self.backend.usage_state(), (None, None))

    def test_damaged_credentials_are_not_called_busy(self):
        from bridge.usage import UsageUnavailable
        from unittest.mock import patch
        with patch.object(self.store, "load", side_effect=ValueError("damaged")):
            with self.assertRaises(ValueError):
                self.backend.usage_state()

    def test_no_saved_account_reads_nothing(self):
        from unittest.mock import patch
        self.store.forget()
        with patch.object(self.store, "locked", side_effect=AssertionError("locked")):
            self.assertIsNone(self.backend.usage_state())

    def test_grant_without_plan_use(self):
        from bridge.usage import UsageUnavailable
        self.store.save(self.credentials(scopes=["openid"]))
        with self.assertRaisesRegex(UsageUnavailable, "plan use isn't enabled"):
            self.backend.usage_state()

    def test_only_the_bridge_saves_the_file(self):
        from bridge.chatgpt_auth import ChatGPTAuth, CredentialStore
        from bridge.chatgpt_backend import ChatGPTPlanBackend
        with tempfile.TemporaryDirectory() as folder:
            store = CredentialStore(Path(folder) / "chatgpt")
            self.assertIsNone(ChatGPTPlanBackend(auth=ChatGPTAuth(store=store)).usage.path)
            saved = ChatGPTPlanBackend(auth=ChatGPTAuth(store=store), save_usage=True).usage.path
            self.assertEqual(saved, Path(folder) / "cache" / "usage.json")

    def test_forget_account_removes_saved_usage(self):
        from bridge.chatgpt_auth import CredentialStore
        with tempfile.TemporaryDirectory() as folder:
            store = CredentialStore(Path(folder) / "chatgpt")
            saved = Path(folder) / "cache" / "usage.json"
            saved.parent.mkdir()
            for signed_in in (False, True):
                saved.write_text("{}", encoding="utf-8")
                if signed_in:
                    store.home.mkdir(exist_ok=True)
                    (store.home / "active").write_text("account-0", encoding="ascii")
                store.forget(unreadable=True)
                self.assertFalse(saved.exists())

    def test_other_threads_still_wait_for_the_credentials(self):
        import threading
        from bridge.chatgpt_auth import CredentialStore
        with tempfile.TemporaryDirectory() as folder:
            store = CredentialStore(Path(folder) / "chatgpt")
            held, release, got = threading.Event(), threading.Event(), []

            def hold():
                with store.locked():
                    held.set()
                    release.wait(5)

            def wait():
                with store.locked(timeout=0.01):
                    got.append(True)
            holder = threading.Thread(target=hold)
            holder.start()
            held.wait(5)
            waiter = threading.Thread(target=wait)
            waiter.start()
            waiter.join(0.3)
            self.assertTrue(waiter.is_alive())     # waits rather than failing as busy
            release.set()
            holder.join()
            waiter.join(5)
            self.assertEqual(got, [True])

    def test_report_from_previous_account_is_dropped(self):
        self.stream(events=[dict(type="response.output_text.delta", delta="a"),
                            {"type": "codex.rate_limits", "rate_limits": {"primary": {"used_percent": 99}}}])

        def switch(_delta):
            if self.store.record.get("subject") == "subject":
                self.store.save(self.credentials(subject="someone-else"))
                self.backend.usage_state()
        self.backend.on_delta = switch
        try:
            self.backend.complete(self.messages)
        except Exception:
            pass   # the answer itself may be refused for the changed account
        self.assertEqual(self.backend.usage_state(), (None, None))


import threading as _threading
_RealThread = _threading.Thread


class PageHostUsageTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        from bridge.bridge import EchoBackend
        from bridge.pagehost import PageHost
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.sent = []
        self.backend = EchoBackend()
        self.host = PageHost(lambda *frame: self.sent.append(frame), self.backend, home=Path(self.folder.name))
        self.host.web = None
        thread = patch("bridge.pagehost.threading.Thread",
                       side_effect=lambda target, **kw: unittest.mock.Mock(
                           start=target, is_alive=unittest.mock.Mock(return_value=False)))
        thread.start()
        self.addCleanup(thread.stop)

    def test_menu_entry_six(self):
        from unittest.mock import patch
        from bridge.pagehost import ACT_SEND_STAY, SCREEN_ROOT
        with patch.object(self.host, "_screen", wraps=self.host._screen) as screen:
            self.host.build_screens()
        root = next(call.args[2] for call in screen.call_args_list if call.args[0] == SCREEN_ROOT)
        self.assertIn(("6", "Usage", ACT_SEND_STAY, b"usage.show"), root)
        self.assertEqual([item[0] for item in root], sorted(item[0] for item in root))

    def test_usage_screen_is_sent_and_shown(self):
        from bridge import imagecodec
        from bridge.pagehost import MENU_HEIGHT, MENU_WIDTH, SCREEN_ROOT, SCREEN_USAGE
        from bridge.protocol import OP_SCREEN
        self.backend.usage_state = lambda: (UsageSnapshot((UsageWindow(5.0, 300, None),), NOW), None)
        self.host.on_action(b"usage.show")
        self.assertEqual(self.sent[-1][0], OP_SCREEN)
        screen = imagecodec.decode_screen(self.sent[-1][3])
        self.assertEqual((screen[0], screen[1] & 1), (SCREEN_USAGE, 1))
        self.assertEqual([(key.key, key.arg) for key in screen[2]], [("0", bytes([SCREEN_ROOT]))])
        self.assertLessEqual(screen[-1].size, (MENU_WIDTH, MENU_HEIGHT))
        self.assertNotEqual(SCREEN_USAGE, 0)
        self.assertLess(SCREEN_USAGE, 256)

    def test_screen_text_for_each_state(self):
        text = self.host.usage_text(NOW)
        self.assertIn("platform.openai.com/usage", text)            # API key backend
        self.backend.usage_state = lambda: None
        self.assertIn("Not signed in", self.host.usage_text(NOW))

        def broken():
            raise ValueError("private credential contents")
        self.backend.usage_state = broken
        with self.assertLogs("nspireai.pagehost", level="WARNING") as logs:
            text = self.host.usage_text(NOW)
        self.assertIn("Could not read the sign-in", text)
        self.assertNotIn("private", str(logs.output))
        self.backend.usage_state = lambda: (None, None)
        self.assertIn("No usage report yet", self.host.usage_text(NOW))
        self.assertTrue(self.host.usage_text(NOW).endswith("**0** back · **esc** close"))

    def test_slow_sign_in_read_does_not_hold_the_menu(self):
        import threading
        from unittest.mock import patch
        release = threading.Event()
        self.addCleanup(release.set)

        def stalled():
            release.wait(10)
            return (None, None)
        self.backend.usage_state = stalled
        with patch("bridge.pagehost.USAGE_READ_SECONDS", 0.2), \
                patch("bridge.deadlines.threading.Thread", _RealThread):
            text = self.host.usage_text(NOW)
            self.assertIn("slow to respond", text)
            # The stuck read still holds the only slot, so a second open returns at once.
            self.assertIn("slow to respond", self.host.usage_text(NOW))
        release.set()

    def test_unavailable_reason_is_shown(self):
        from bridge.usage import UsageUnavailable

        def busy():
            raise UsageUnavailable("Sign-in is busy on the PC. Try again in a moment.")
        self.backend.usage_state = busy
        self.assertIn("Sign-in is busy on the PC.", self.host.usage_text(NOW))

    def test_static_menus_leave_room_for_dynamic_screens(self):
        from unittest.mock import patch
        from bridge.pagehost import DYNAMIC_SCREENS, PAGE_MAX_SCREENS, SCREEN_ROOT
        many = [[unittest.mock.Mock(display=f"item {n}", type="insert", text="x")] for n in range(40)]
        with patch.object(self.host.commands, "pages", return_value=many), \
                self.assertLogs("nspireai.pagehost", level="WARNING") as logs:
            screens = self.host.build_screens()
        self.assertIn("command pages left out", str(logs.output))
        self.assertLessEqual(len(screens) + len(DYNAMIC_SCREENS), PAGE_MAX_SCREENS)
        categories = len(self.host.commands.categories[:5])
        ids = {screen[0] for screen in screens}
        for index in range(categories):
            self.assertIn(10 + 10 * index, ids)   # every root entry has its first page
        self.assertIn(SCREEN_ROOT, ids)

    def test_long_text_is_cropped_to_the_menu(self):
        from bridge import imagecodec
        from bridge.pagehost import MENU_HEIGHT
        windows = tuple(UsageWindow(float(n), 60 * (n + 1), NOW + 60) for n in range(2))
        self.backend.usage_state = lambda: (UsageSnapshot(windows, NOW), NOW)
        self.host.usage_text = lambda now=None: "line\n\n" * 60
        self.host.send_usage_screen()
        self.assertLessEqual(imagecodec.decode_screen(self.sent[-1][3])[-1].size[1], MENU_HEIGHT)


if __name__ == "__main__":
    unittest.main()
