"""Host-only Windows regressions: no real helper or USB operations."""
from contextlib import nullcontext
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import importlib.util
import io
import json
import os
import socket
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch, Mock, MagicMock
from bridge import hostlock, winhost
from bridge.hostlock import InstanceLock
from bridge.navnet_bridge import NavNetBridge
from bridge.control import call
from bridge.hostconfig import default_home


class WindowsHostTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()  # CI temp dirs can be 8.3 short paths
        self.ti = self.root / 'TI install with spaces'
        for name in ('lib/navnet.jar', 'lib/navnet.dll', 'jre/bin/java.exe'):
            p = self.ti / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.touch()
        (self.ti / 'lib/connectors').mkdir()
        self.env = patch.dict(os.environ, {'NSPIRE_TI_HOME': str(self.ti)}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def helper_tree(self):
        source = self.root / 'bridge/nspire-navnet-helper'
        source.mkdir(parents=True)
        for name in ('NspireNavnetHelper', 'NspireRemoteControl'):
            (source / (name + '.java')).touch()
        return source

    def prebuilt(self, source):
        (source / 'build').mkdir()
        for name in ("NspireNavnetHelper.class", *winhost.REMOTE_CLASSES):
            (source / "build" / name).touch()

    def test_override_and_invalid_override(self):
        self.assertEqual(winhost.locate_ti_home(), self.ti.resolve())
        with patch.dict(os.environ, {'NSPIRE_TI_HOME': str(self.root / 'missing')}):
            with self.assertRaisesRegex(RuntimeError, 'NSPIRE_TI_HOME'):
                winhost.locate_ti_home()

    def test_default_precedes_registry_and_registry_fallback(self):
        os.environ.pop('NSPIRE_TI_HOME')
        os.environ['ProgramFiles'] = str(self.root)
        expected = self.root / 'TI Education/TI-Nspire CX CAS Student Software'
        with patch.object(winhost, 'registry_installs', return_value=iter([self.ti])):
            self.assertEqual(winhost.locate_ti_home(), self.ti.resolve())
        expected.parent.mkdir(exist_ok=True)
        self.ti.rename(expected)
        with patch.object(winhost, 'registry_installs', side_effect=AssertionError('registry should not be needed')):
            self.assertEqual(winhost.locate_ti_home(), expected.resolve())

    def test_prebuilt_command_cwd_and_no_unneeded_compile(self):
        source = self.helper_tree()
        self.prebuilt(source)
        with patch.object(winhost, 'locate_javac', side_effect=AssertionError('fresh build')):
            command, cwd = winhost.helper_command(self.root)
        self.assertEqual(cwd, self.ti / 'lib')
        self.assertEqual(command[-2:], ['NspireNavnetHelper', '--stdio'])
        self.assertIn(';', command[2])
        self.assertEqual(command[0], str((self.ti / 'jre/bin/java.exe').resolve()))

    def test_non_cas_default_under_program_files(self):
        os.environ.pop("NSPIRE_TI_HOME")
        os.environ["ProgramFiles"] = str(self.root / "Program Files")
        os.environ["ProgramFiles(x86)"] = str(self.root / "Program Files (x86)")
        expected = Path(os.environ["ProgramFiles(x86)"]) / "TI Education/TI-Nspire CX Student Software"
        expected.parent.mkdir(parents=True)
        self.ti.rename(expected)
        with patch.object(winhost, "registry_installs", side_effect=AssertionError("unexpected registry lookup")):
            self.assertEqual(winhost.locate_ti_home(), expected.resolve())

    @unittest.skipUnless(sys.platform == "win32", "Windows registry")
    def test_user_registry_accepts_versioned_non_cas_display_name(self):
        import winreg

        os.environ.pop("NSPIRE_TI_HOME")
        os.environ["ProgramFiles"] = str(self.root / "Program Files")
        parent = self.root / "Custom TI Education"
        edition = "TI-Nspire CX Student Software"
        expected = parent / edition
        parent.mkdir()
        self.ti.rename(expected)
        root, item = object(), object()

        def open_key(hive, name, *args):
            if hive == winreg.HKEY_CURRENT_USER:
                return nullcontext(root)
            if hive is root and name == "entry":
                return nullcontext(item)
            raise FileNotFoundError(name)

        values = {"DisplayName": edition + " 6.4", "InstallLocation": f'"{parent}"'}
        with patch.object(winreg, "OpenKey", side_effect=open_key), \
                patch.object(winreg, "QueryInfoKey", return_value=(1, 0, 0)), \
                patch.object(winreg, "EnumKey", return_value="entry"), \
                patch.object(winreg, "QueryValueEx", side_effect=lambda _, key: (values[key], 0)):
            self.assertEqual(winhost.locate_ti_home(), expected.resolve())

    def test_frozen_uses_bundled_classes_from_read_only_layout(self):
        source = self.helper_tree()
        self.prebuilt(source)
        for path in source.glob("*.java"):
            os.utime(path, (2000000000, 2000000000))
        os.environ["NSPIRE_NAVNET_JAVA_HELPER"] = str(self.root / "unused developer build")
        with patch.object(sys, "frozen", True, create=True), \
                patch.object(winhost, "locate_javac", side_effect=AssertionError("frozen javac")), \
                patch.object(winhost, "compile_helper", side_effect=AssertionError("frozen write")):
            command, cwd = winhost.helper_command(self.root, remote_args=("check",))
            self.assertEqual(command[2], f"{source / 'build'};{self.ti / 'lib' / '*'}")
            self.assertEqual(command[-2:], ["NspireRemoteControl", "check"])
            (source / "build" / "NspireRemoteControl.class").unlink()
            with self.assertRaisesRegex(RuntimeError, "Bundled Java helper files are missing"):
                winhost.helper_command(self.root)
        self.assertEqual(cwd, self.ti / "lib")

    def test_remote_timeout_reaps_the_owned_process(self):
        command = ["TI Java/java.exe", "-cp", "App Folder/classes;TI Java/lib/*",
                   "NspireRemoteControl", "check"]
        timed_out = subprocess.TimeoutExpired(command, 60)
        process = Mock(pid=77, returncode=None)
        process.wait.side_effect = [timed_out, 1]
        with patch.object(winhost, "helper_command", return_value=(command, self.ti / "lib")), \
                patch.object(winhost, "ServerOwner") as owner, \
                patch.object(winhost.subprocess, "Popen") as launch:
            launch.return_value.__enter__.return_value = process
            os.environ["OPENAI_API_KEY"] = "fake"
            with self.assertRaises(subprocess.TimeoutExpired):
                winhost.run_remote(("check",), timeout=60)
            self.assertEqual(launch.call_args.args[0], command)
            self.assertNotIn("OPENAI_API_KEY", launch.call_args.kwargs["env"])
            process.kill.assert_called_once()
            self.assertEqual(process.wait.call_args_list, [unittest.mock.call(timeout=60), unittest.mock.call()])
            owner.return_value.cleanup.assert_called_once_with(77)

    def test_remote_preserves_refusal_for_desktop_to_display(self):
        command = ["java", "NspireRemoteControl", "check"]
        refusal = b"ERROR More than one calculator is connected; unplug the others\n"
        process = Mock(pid=77, wait=Mock(return_value=1))
        with patch.object(winhost, "helper_command", return_value=(command, self.ti / "lib")), \
                patch.object(winhost, "ServerOwner"), \
                patch.object(winhost.tempfile, "TemporaryFile", return_value=io.BytesIO(refusal)), \
                patch.object(winhost.subprocess, "Popen") as launch:
            launch.return_value.__enter__.return_value = process
            with self.assertRaises(subprocess.CalledProcessError) as error:
                winhost.run_remote(("check",), timeout=60)
        self.assertEqual(error.exception.output, refusal.decode("ascii"))

    def test_remote_acknowledges_pending_copy_after_callback_and_drains_readback(self):
        command = ["java", "NspireRemoteControl", "install"]
        name = "ndless/test file.tns"
        digest = "a" * 64
        fields = f'{digest} "{name}"\r\n'.encode("ascii")
        process = Mock(pid=77)
        process.poll.return_value = None
        notified = Mock()

        def launch(*args, stdout, **kwargs):
            stdout.write(winhost.COPY_PENDING + fields)
            stdout.flush()

            def acknowledge(data):
                notified.assert_called_once_with(True, name, digest)
                self.assertEqual(data, winhost.COPY_ACK)
                stdout.write(winhost.COPY_VERIFIED + fields)
                stdout.flush()
                process.poll.return_value = 0

            process.stdin.write.side_effect = acknowledge
            manager = Mock()
            manager.__enter__ = Mock(return_value=process)
            manager.__exit__ = Mock(return_value=False)
            return manager

        with patch.object(winhost, "helper_command", return_value=(command, self.ti / "lib")), \
                patch.object(winhost, "ServerOwner"), \
                patch.object(winhost.subprocess, "Popen", side_effect=launch):
            winhost.run_remote(("install",), timeout=2, on_copy=notified)
        self.assertEqual(notified.call_args_list, [unittest.mock.call(True, name, digest),
                                                   unittest.mock.call(False, name, digest)])

    def test_missing_and_stale_classes(self):
        source = self.helper_tree()
        with patch.object(winhost, 'locate_javac', return_value=None):
            with self.assertRaisesRegex(RuntimeError, 'No prebuilt'):
                winhost.helper_command(self.root)
        self.prebuilt(source)
        for p in source.glob('*.java'):
            os.utime(p, (2000000000, 2000000000))
        with patch.object(winhost, 'locate_javac', return_value=None), patch.object(winhost.subprocess, 'run') as run:
            winhost.helper_command(self.root)
            run.assert_not_called()
        with patch.object(winhost, 'locate_javac', return_value='fake javac'), patch.object(winhost.subprocess, 'run') as run:
            winhost.helper_command(self.root)
            args = run.call_args.args[0]
            self.assertEqual(args[1:3], ['--release', '22'])
            self.assertEqual(args[-2:], [str(p) for p in sorted(source.glob('*.java'))])

    def test_windows_java_launch_uses_lifetime_pipe_and_owned_cleanup(self):
        owner = Mock()
        command = ['fake java.exe', '-cp', 'build;lib/*', 'NspireNavnetHelper', '--stdio']
        with patch('bridge.navnet_bridge.os.name', 'nt'), patch.object(winhost, 'helper_command', return_value=(command, self.ti / 'lib')), patch.object(winhost, 'require_student_closed') as check, patch.object(winhost, 'ServerOwner', return_value=owner), patch('bridge.navnet_bridge.subprocess.Popen') as popen:
            process = popen.return_value
            bridge = NavNetBridge('java', 'echo', '', None, 1)
            self.assertEqual(popen.call_args.args[0], command)
            self.assertEqual(popen.call_args.kwargs['cwd'], self.ti / 'lib')
            self.assertEqual(popen.call_args.kwargs['stdin'], subprocess.PIPE)
            check.assert_called_once()
            bridge.stop()
            process.stdin.close.assert_called_once()
            owner.cleanup.assert_called_once_with(process.pid)

    def test_missing_runtime(self):
        (self.ti / 'jre/bin/java.exe').unlink()
        with self.assertRaisesRegex(RuntimeError, 'Java runtime missing'):
            winhost.helper_command(self.root)

    def test_appdata_and_home_override(self):
        with patch('bridge.hostconfig.sys.platform', 'win32'), patch.dict(os.environ, {'APPDATA': str(self.root)}):
            self.assertEqual(default_home(), self.root / 'NspireAI')
            os.environ['NSPIREAI_HOME'] = str(self.root / 'custom')
            self.assertEqual(default_home(), self.root / 'custom')

    def test_student_software_refusal(self):
        for edition in winhost.STUDENT_EDITIONS:
            with self.assertRaisesRegex(RuntimeError, 'exclusively'):
                winhost.require_student_closed([{'Name': (edition + ".exe").upper()}])
        winhost.require_student_closed([{'Name': 'java.exe'}])
        from bridge.navnet_bridge import main
        with patch('bridge.navnet_bridge.os.name', 'nt'), patch('bridge.navnet_bridge.default_home', return_value=self.root), patch.object(winhost, 'require_student_closed', side_effect=RuntimeError('exclusive USB')), patch('bridge.navnet_bridge.subprocess.Popen') as popen:
            with self.assertRaisesRegex(RuntimeError, 'exclusive USB'):
                main(['--helper', 'custom'])
            popen.assert_not_called()


    def test_cleanup_preserves_preexisting_and_unrelated_servers(self):
        def server(pid, parent):
            return {'ProcessId': pid, 'ParentProcessId': parent, 'Name': 'java.exe', 'CommandLine': 'java -cp x ' + winhost.SERVER, 'CreationDate': '123'}
        before = [server(1, 0)]
        after = before + [server(2, 99), server(3, 88), {'ProcessId': 4, 'ParentProcessId': 99, 'Name': 'editor.exe', 'CommandLine': winhost.SERVER}]
        with patch.object(winhost, 'processes', side_effect=[before, after]), patch.object(winhost, 'powershell_json') as stop:
            owner = winhost.ServerOwner()
            owner.cleanup(99)
            stop.assert_called_once()
            self.assertIn('ProcessId=2', stop.call_args.args[0])
            self.assertIn('Ticks', stop.call_args.args[0])

    def test_lock_excludes_other_process_and_releases_on_crash(self):
        path = self.root / 'bridge.lock'
        lock = InstanceLock(path)
        with self.assertRaises(BlockingIOError):
            InstanceLock(path)
        script = 'from bridge.hostlock import InstanceLock; from pathlib import Path; import sys; lock=InstanceLock(Path(sys.argv[1])); import os; os._exit(0)'
        result = subprocess.run([sys.executable, '-c', script, str(path)], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        lock.close()
        result = subprocess.run([sys.executable, '-c', script, str(path)], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        with InstanceLock(path):
            pass


class TCPTests(unittest.TestCase):
    def test_invalid_or_oversize_endpoint_metadata_is_rejected_before_connecting(self):
        from bridge import control

        with tempfile.TemporaryDirectory() as directory, patch("bridge.control.socket.socket") as sock:
            home = Path(directory)
            port = home / "bridge.port"
            token = home / "bridge.token"
            token.write_bytes(b"a" * 64)
            for value in (b"0", b"65536", b"999999999999999999", b"garbage",
                          b"1" + b" " * control.MAX_CONTROL_METADATA_BYTES):
                port.write_bytes(value)
                with self.assertRaises(ValueError):
                    call({"cmd": "status"}, home=home, tcp=True)
            for boundary in (1, 65535):
                port.write_bytes(str(boundary).encode())
                self.assertEqual(control.read_port(home), boundary)
            for value in (b"a" * 63, b"z" * 64, b"a" * 64 + b" " * control.MAX_CONTROL_METADATA_BYTES):
                token.write_bytes(value)
                with self.assertRaises(ValueError):
                    call({"cmd": "status"}, home=home, tcp=True)
            sock.assert_not_called()

    def test_token_required_and_pagectl_client(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            bridge = NavNetBridge.__new__(NavNetBridge)
            requests = []
            bridge.control_command = lambda request: requests.append(request) or {'ok': True}
            bridge.start_control(home / 'bridge.sock', tcp=True)
            server, path = bridge.control
            try:
                self.assertEqual(server.server_address[0], '127.0.0.1')
                for token in (None, 'wrong'):
                    with socket.create_connection(server.server_address) as sock:
                        request = {'cmd': 'status'}
                        if token is not None:
                            request['token'] = token
                        sock.sendall((json.dumps(request) + '\n').encode())
                        reply = json.loads(sock.makefile('rb').readline())
                        self.assertFalse(reply['ok'])
                self.assertEqual(requests, [])
                self.assertTrue(call({'cmd': 'status'}, home=home, tcp=True)['ok'])
                self.assertEqual(requests, [{'cmd': 'status'}])
            finally:
                server.shutdown()
                server.server_close()

    def test_fake_helper_lifetime_and_endpoint_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            # A plain Python child consumes stdin until EOF, just like Java.
            real_popen = subprocess.Popen
            def fake_helper(*args, **kwargs):
                return real_popen([sys.executable, '-c', 'import sys; sys.stdin.read()'], **kwargs)
            with patch('bridge.navnet_bridge.subprocess.Popen', side_effect=fake_helper):
                bridge = NavNetBridge('fake', 'echo', '', None, 1)
            self.addCleanup(bridge.process.stdout.close)
            self.addCleanup(bridge.stop)
            bridge.start_control(Path(directory) / 'bridge.sock', tcp=True)
            bridge.stop()
            bridge.stop()
            self.assertIsNotNone(bridge.process.poll())
            self.assertFalse((Path(directory) / 'bridge.port').exists())
            self.assertFalse((Path(directory) / 'bridge.token').exists())


class WindowsEntrypointTests(unittest.TestCase):
    @staticmethod
    def load_script(name, relative):
        spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[1] / relative)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def setUp(self):
        self.launcher = self.load_script('run_bridge_win_test', 'scripts/win/run_bridge.py')
        self.environment = patch.dict(os.environ, {'NSPIRE_SKIP_USB_GATE': '1'}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        env_file = patch.object(self.launcher, 'read_env_file', return_value={})
        self.env = env_file.start()
        self.addCleanup(env_file.stop)
        self.path = patch.object(self.launcher, 'env_file_path', return_value=Path('unused'))
        self.path.start()
        self.addCleanup(self.path.stop)
        self.home = patch.object(self.launcher, 'default_home', return_value=Path('unused'))
        self.home.start()
        self.addCleanup(self.home.stop)
        mutex = patch.object(self.launcher, "UsbMutex")
        self.mutex = mutex.start()
        self.addCleanup(mutex.stop)

    def test_takeover_disabled_never_contacts_or_starts_helper(self):
        os.environ['NSPIREAI_NO_TAKEOVER'] = '1'
        with patch.object(self.launcher, 'InstanceLock', side_effect=BlockingIOError), patch.object(self.launcher, 'call') as call_control:
            self.assertEqual(self.launcher.main(['echo']), 75)
            call_control.assert_not_called()

    def test_pagectl_stop_only_forces_when_requested(self):
        pagectl = self.load_script('pagectl_test', 'scripts/pagectl.py')
        for args, request in (([], {'cmd': 'stop'}),
                              (['--force'], {'cmd': 'stop', 'force': True})):
            with self.subTest(args=args), patch.object(pagectl, 'call', return_value={'ok': True}) as call_control, patch('sys.stdout', new_callable=io.StringIO):
                self.assertEqual(pagectl.main(['pagectl.py', 'stop'] + args), 0)
                call_control.assert_called_once_with(request)

    def test_pagectl_prints_stop_refusal(self):
        pagectl = self.load_script('pagectl_test', 'scripts/pagectl.py')
        error = 'page is silent; close the page with Esc first'
        with patch.object(pagectl, 'call', return_value={'ok': False, 'error': error}), patch('sys.stdout', new_callable=io.StringIO), patch('sys.stderr', new_callable=io.StringIO) as err:
            self.assertEqual(pagectl.main(['pagectl.py', 'stop']), 1)
            self.assertIn(error, err.getvalue())

    def test_takeover_waits_for_lock_then_launches_client_mode(self):
        lock = Mock()
        with patch.object(self.launcher, 'InstanceLock', side_effect=[BlockingIOError, BlockingIOError, lock]), patch.object(self.launcher, 'call', return_value={'ok': True}) as call_control, patch.object(self.launcher.time, 'sleep') as sleep, patch.object(winhost, 'require_student_closed'), patch('bridge.navnet_bridge.main', return_value=0) as run:
            self.assertEqual(self.launcher.main(['echo']), 0)
            call_control.assert_called_once()
            self.assertEqual(call_control.call_args.args[0], {'cmd': 'stop'})
            sleep.assert_any_call(8)
            lock.close.assert_called_once()
            run.assert_called_once_with(['--backend', 'echo'], api_key=None)
            self.assertEqual(os.environ['NSPIRE_CLIENT_SERVICE_ID'], '0x5001')
            self.assertEqual(os.environ['NSPIRE_NAVNET_INITIAL_READ_DELAY_MS'], '0')

    def test_takeover_refusal_reports_error_and_hint(self):
        error = 'page is silent; stop refused'
        with patch.object(self.launcher, 'InstanceLock', side_effect=BlockingIOError) as lock, patch.object(self.launcher, 'call', return_value={'ok': False, 'error': error}) as call_control, patch('bridge.navnet_bridge.main') as run, patch('sys.stderr', new_callable=io.StringIO) as err:
            self.assertEqual(self.launcher.main(['echo']), 75)
            call_control.assert_called_once_with({'cmd': 'stop'}, timeout=5, home=Path('unused'), tcp=True)
            lock.assert_called_once()
            run.assert_not_called()
            self.assertIn(error, err.getvalue())
            self.assertIn('close the page with Esc', err.getvalue())
            self.assertIn('NSPIREAI_FORCE_TAKEOVER=1', err.getvalue())

    def test_failed_control_never_kills_or_starts_anything(self):
        with patch.object(self.launcher, 'InstanceLock', side_effect=BlockingIOError), patch.object(self.launcher, 'call', side_effect=OSError('unreachable')), patch('bridge.navnet_bridge.main') as run:
            self.assertEqual(self.launcher.main(['echo']), 75)
            run.assert_not_called()

    def test_takeover_reports_forced_open_page(self):
        os.environ['NSPIREAI_FORCE_TAKEOVER'] = '1'
        for state in ('open', 'silent', 'closed'):
            with self.subTest(state=state), patch.object(self.launcher, 'InstanceLock', side_effect=[BlockingIOError, Mock()]), patch.object(self.launcher, 'call', return_value={'ok': True, 'page_state': state}) as call_control, patch.object(self.launcher.time, 'sleep'), patch.object(winhost, 'require_student_closed'), patch('bridge.navnet_bridge.main', return_value=0), patch('sys.stdout', new_callable=io.StringIO) as out:
                self.assertEqual(self.launcher.main(['echo']), 0)
                self.assertEqual(call_control.call_args.args[0], {'cmd': 'stop', 'force': True})
                self.assertIn('takeover forced', out.getvalue())

    def test_launcher_refuses_student_software_even_with_gate_skipped(self):
        with patch.object(self.launcher, 'InstanceLock'), patch.object(winhost, 'require_student_closed', side_effect=RuntimeError('exclusive USB')), patch('bridge.navnet_bridge.main') as run:
            with self.assertRaisesRegex(RuntimeError, 'exclusive USB'):
                self.launcher.main(['echo'])
            run.assert_not_called()

    def test_launcher_refuses_busy_machine_mutex_before_usb_probe(self):
        os.environ.pop("NSPIRE_SKIP_USB_GATE")
        self.mutex.side_effect = BlockingIOError
        with patch.object(self.launcher, "InstanceLock"), \
                patch.object(winhost, "require_student_closed") as student, \
                patch.object(self.launcher.subprocess, "run") as probe, \
                patch("bridge.navnet_bridge.main") as bridge, \
                patch("sys.stderr", new_callable=io.StringIO) as error:
            self.assertEqual(self.launcher.main(["echo"]), 75)
        self.assertIn(hostlock.USB_BUSY, error.getvalue())
        self.mutex.assert_called_once_with()
        student.assert_not_called()
        probe.assert_not_called()
        bridge.assert_not_called()

    def test_cli_key_reaches_backend_argument_but_no_child(self):
        from bridge import webtools

        os.environ.pop("NSPIRE_SKIP_USB_GATE")
        guard = self.mutex.return_value

        def check_child_environment():
            self.assertNotIn("OPENAI_API_KEY", os.environ)
            guard.__enter__.assert_called_once_with()
            guard.__exit__.assert_not_called()

        def discover():
            check_child_environment()

        def probe(*args, **kwargs):
            check_child_environment()
            self.assertEqual(Path(args[0][1]).name, "probe-nspire-usb.py")
            return Mock(returncode=0, stdout='{"handhelds":[{"product":57378}]}')

        def worker(command, **kwargs):
            check_child_environment()
            self.assertEqual(command[-1], webtools.DDGS_WORKER_FLAG)
            return MagicMock(stdin=io.BytesIO(), stdout=io.BytesIO(b'{"results":[]}'),
                             wait=Mock(return_value=0), poll=Mock(return_value=0))

        for backend, values, key in (("openai", {"OPENAI_API_KEY": "file-key"}, "file-key"),
                                     ("chatgpt", {}, "inherited-key")):
            with self.subTest(backend=backend):
                os.environ["OPENAI_API_KEY"] = "inherited-key"
                self.env.return_value = values
                guard.reset_mock()

                def run(argv, *, api_key):
                    check_child_environment()
                    self.assertEqual(argv, ["--backend", backend])
                    self.assertEqual(api_key, key)
                    self.assertEqual(webtools._search_ddgs_isolated("query", 1, 1), [])
                    return 0

                with patch.object(self.launcher, "InstanceLock"), \
                        patch.object(winhost, "require_student_closed", side_effect=discover) as student, \
                        patch.object(self.launcher.subprocess, "run", side_effect=probe) as usb_probe, \
                        patch.object(webtools.subprocess, "Popen", side_effect=worker) as ddgs, \
                        patch.object(webtools, "run_with_timeout", side_effect=lambda work, *_, **__: work()), \
                        patch("bridge.navnet_bridge.main", side_effect=run):
                    self.assertEqual(self.launcher.main([backend]), 0)
                self.assertEqual(student.call_count, 2)
                usb_probe.assert_called_once()
                ddgs.assert_called_once()
                guard.__exit__.assert_called_once_with(None, None, None)

    def test_probe_windows_descriptors_and_running_app_report(self):
        probe = self.load_script('probe_usb_win_test', 'scripts/probe-nspire-usb.py')
        rows = [{'Name': 'CX II', 'PNPDeviceID': r'USB\VID_0451&PID_E022\123'},
                {'Name': 'dock', 'PNPDeviceID': r'USB\VID_0451&PID_ACE1\456'}]
        for edition in winhost.STUDENT_EDITIONS:
            with patch.object(winhost, 'powershell_json', return_value=rows), \
                    patch.object(winhost, 'processes', return_value=[{'Name': edition + '.exe'}]), \
                    patch.object(probe.platform, 'system', return_value='Windows'), \
                    patch('sys.stdout', new_callable=io.StringIO) as out:
                self.assertEqual(probe.main(['--json']), 0)
                report = json.loads(out.getvalue())
            self.assertTrue(report['student_software_running'])
            self.assertEqual([d['product'] for d in report['handhelds']], [0xE022])
            self.assertEqual([d['product'] for d in report['other_ti_devices']], [0xACE1])


class UsbMutexTests(unittest.TestCase):
    def test_named_mutex_releases_owned_or_abandoned_handle_and_closes_busy_handle(self):
        kernel = Mock()
        kernel.CreateMutexW.return_value = 20
        for result in (hostlock.WAIT_OBJECT_0, hostlock.WAIT_ABANDONED, hostlock.WAIT_TIMEOUT):
            with self.subTest(result=result):
                kernel.reset_mock()
                kernel.WaitForSingleObject.return_value = result
                if result == hostlock.WAIT_TIMEOUT:
                    with self.assertRaisesRegex(BlockingIOError, hostlock.USB_BUSY):
                        hostlock.UsbMutex(kernel)
                    kernel.ReleaseMutex.assert_not_called()
                else:
                    with hostlock.UsbMutex(kernel):
                        kernel.ReleaseMutex.assert_not_called()
                    kernel.ReleaseMutex.assert_called_once_with(20)
                kernel.CreateMutexW.assert_called_once_with(None, False, hostlock.USB_MUTEX_NAME)
                kernel.WaitForSingleObject.assert_called_once_with(20, 0)
                kernel.CloseHandle.assert_called_once_with(20)

    def test_direct_bridge_holds_mutex_through_cleanup(self):
        from bridge.navnet_bridge import main

        mutex, bridge = MagicMock(), Mock()

        def held():
            mutex.__enter__.assert_called_once_with()
            mutex.__exit__.assert_not_called()
            return 0

        bridge.run.side_effect = bridge.close.side_effect = held
        with patch.object(hostlock, "InstanceLock") as lock, \
                patch.object(hostlock, "UsbMutex", return_value=mutex), \
                patch("bridge.navnet_bridge.NavNetBridge", return_value=bridge), \
                patch("bridge.navnet_bridge.threading.Thread"), \
                patch("bridge.navnet_bridge.signal.signal"), \
                patch.object(winhost, "require_student_closed", side_effect=held):
            self.assertEqual(main(["--helper", "fake"]), 0)
        bridge.run.assert_called_once_with()
        bridge.close.assert_called_once_with()
        mutex.__exit__.assert_called_once_with(None, None, None)
        lock.return_value.close.assert_called_once_with()


class ServerWatchTests(unittest.TestCase):
    def row(self, pid=2, parent=99):
        return {"ProcessId": pid, "ParentProcessId": parent, "Name": "java.exe",
                "CommandLine": "java " + winhost.SERVER,
                "CreationDate": str(504911232000000120)}

    def test_descendant_preferred_shared_only_when_unambiguous(self):
        shared = self.row(1, 0)
        child = self.row(2, 50)
        middle = {"ProcessId": 50, "ParentProcessId": 99}
        self.assertIs(winhost.find_server([shared, child, middle], 99, {1}, shared=True), child)
        self.assertIsNone(winhost.find_server([shared], 99, {1}))
        self.assertIs(winhost.find_server([shared], 99, {1}, shared=True), shared)
        self.assertIsNone(winhost.find_server([shared, self.row(3, 88)], 99, {1}, shared=True))

    def kernel(self, ticks=123):
        kernel = Mock()
        kernel.OpenProcess.return_value = 987
        def times(handle, created, *args):
            created._obj.dwLowDateTime = ticks
            created._obj.dwHighDateTime = 0
            return True
        kernel.GetProcessTimes.side_effect = times
        kernel.WaitForSingleObject.return_value = 0
        return kernel

    def test_native_handle_wait_checks_identity_and_closes(self):
        kernel = self.kernel()
        self.assertTrue(winhost.wait_server_exit(self.row(), threading.Event(), kernel))
        kernel.OpenProcess.assert_called_once_with(0x101000, False, 2)
        kernel.WaitForSingleObject.assert_called_once_with(987, 500)
        kernel.CloseHandle.assert_called_once_with(987)

    def test_pid_reuse_never_waits_on_new_process(self):
        kernel = self.kernel(ticks=456)
        self.assertTrue(winhost.wait_server_exit(self.row(), threading.Event(), kernel))
        kernel.WaitForSingleObject.assert_not_called()
        kernel.CloseHandle.assert_called_once()

    def test_native_wait_cancellation_and_failure_close_handle(self):
        kernel = self.kernel()
        cancel = threading.Event()
        kernel.WaitForSingleObject.side_effect = lambda *args: cancel.set() or 258
        self.assertFalse(winhost.wait_server_exit(self.row(), cancel, kernel))
        kernel.CloseHandle.assert_called_once()
        kernel = self.kernel()
        kernel.GetProcessTimes.side_effect = OSError("fake failure")
        with self.assertRaises(OSError):
            winhost.wait_server_exit(self.row(), threading.Event(), kernel)
        kernel.CloseHandle.assert_called_once()

    def test_discovery_slow_poll_then_single_native_wait(self):
        owner, cancel, exited = Mock(before=set()), Mock(), Mock()
        cancel.is_set.return_value = False
        cancel.wait.return_value = False
        row = self.row()
        with patch.object(winhost, "processes", side_effect=[[], [], [], [row]]) as listing, patch.object(winhost, "wait_server_exit", return_value=True) as wait:
            winhost.watch_server(owner, 99, cancel, exited, fast_polls=2)
        self.assertEqual([c.args[0] for c in cancel.wait.call_args_list], [1, 1, 15])
        self.assertEqual(listing.call_count, 4)
        wait.assert_called_once_with(row, cancel)
        exited.assert_called_once()

    def test_discovery_failure_retries_and_cancel_suppresses_callback(self):
        cancel, exited = Mock(), Mock()
        cancel.is_set.side_effect = [False, False, True]
        cancel.wait.return_value = False
        with patch.object(winhost, "processes", side_effect=[OSError("fake CIM error"), [self.row()]]), patch.object(winhost, "wait_server_exit", return_value=True):
            winhost.watch_server(Mock(before=set()), 99, cancel, exited)
        cancel.wait.assert_called_once_with(1)
        exited.assert_not_called()

    def test_open_process_disappeared_or_access_denied(self):
        kernel = self.kernel()
        kernel.OpenProcess.return_value = 0
        with patch.object(winhost.ctypes, "get_last_error", return_value=87):
            self.assertTrue(winhost.wait_server_exit(self.row(), threading.Event(), kernel))
        with patch.object(winhost.ctypes, "get_last_error", return_value=5):
            with self.assertRaises(OSError):
                winhost.wait_server_exit(self.row(), threading.Event(), kernel)
        kernel.CloseHandle.assert_not_called()

    def test_never_found_keeps_polling_until_cancel(self):
        cancel = Mock()
        cancel.is_set.return_value = False
        cancel.wait.side_effect = [False, False, True]
        with patch.object(winhost, "processes", return_value=[]), patch.object(winhost, "wait_server_exit") as wait:
            winhost.watch_server(Mock(before=set()), 99, cancel, Mock(), fast_polls=1)
        self.assertEqual(cancel.wait.call_count, 3)
        wait.assert_not_called()


if __name__ == '__main__':
    unittest.main()
