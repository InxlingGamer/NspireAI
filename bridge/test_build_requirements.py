"""Release dependency checks without building or downloading packages."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock


class BuildRequirementsTests(unittest.TestCase):
    @staticmethod
    def load_build_script(name):
        path = Path(__file__).resolve().parents[1] / f"scripts/win/{name}.py"
        spec = importlib.util.spec_from_file_location(name.replace("-", "_"), path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_version_accepts_two_or_three_parts(self):
        build = self.load_build_script("build-app")
        for version, ok in (("2.0", True), ("2.1.0", True), ("2.1.0.1", False), ("v2.1", False), ("2", False)):
            with self.subTest(version=version):
                self.assertEqual(bool(build.VERSION_FORMAT.fullmatch(version)), ok)
        self.assertIn("filevers=(2, 1, 0, 0)", build.version_resource("2.1.0", "0" * 40))
        self.assertIn("filevers=(2, 0, 0, 0)", build.version_resource("2.0", "0" * 40))

    def test_release_requires_clean_tree_and_public_tag(self):
        build = self.load_build_script("build-app")
        archive = mock.Mock(exists=mock.Mock(return_value=False))
        with mock.patch.object(build.subprocess, "run") as run, \
                mock.patch.object(build, "public_tag_commit", return_value="") as tag:
            with self.assertRaisesRegex(SystemExit, "working tree is not clean"):
                build.release_preflight("2.1", "head", True, archive)
            run.assert_not_called()
            tag.assert_not_called()
            run.return_value = mock.Mock(stdout="head")
            build.release_preflight("2.1", "head", False, archive)
            with self.assertRaisesRegex(SystemExit, "Public tag.*could not be verified"):
                build.verify_public_tag("2.1", "head")
            with mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
                url = build.verify_public_tag("2.1", "head", allow_unpublished_tag=True)
            self.assertIn("WARNING", stderr.getvalue())
            self.assertTrue(url.endswith("/tree/v2.1"))
            tag.return_value = "head"
            self.assertEqual(build.verify_public_tag("2.1", "head"), url)

    def test_public_tag_lookup_uses_anonymous_git_outside_the_checkout(self):
        build = self.load_build_script("build-app")
        inherited = {"GIT_DIR": str(build.ROOT / ".git"), "GIT_CONFIG_COUNT": "1",
                     "GIT_CONFIG_KEY_0": "credential.helper", "GIT_CONFIG_VALUE_0": "fake-helper",
                     "GIT_ASKPASS": "fake-askpass", "GIT_CONFIG_GLOBAL": "fake-global",
                     "GIT_CONFIG_SYSTEM": "fake-system", "GIT_TERMINAL_PROMPT": "1", "NETRC": "fake-netrc"}

        def run(args, *, cwd, env, text, timeout):
            self.assertEqual(args, ["git", "-c", "credential.helper=", "-c", "http.followRedirects=false",
                                    "ls-remote", "https://github.com/InxlingGamer/NspireAI.git",
                                    "refs/tags/v2.1", "refs/tags/v2.1^{}"])
            self.assertEqual({key: value for key, value in env.items() if key.startswith("GIT_")},
                             {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                              "GIT_CEILING_DIRECTORIES": str(Path(cwd).parent),
                              "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": ""})
            self.assertEqual(env["HOME"], cwd)
            self.assertEqual(env["USERPROFILE"], cwd)
            self.assertEqual(env["CURL_HOME"], cwd)
            self.assertNotIn("NETRC", env)
            self.assertFalse((Path(cwd) / ".git").exists())
            self.assertTrue(text)
            self.assertEqual(timeout, build.PUBLIC_TAG_TIMEOUT_SECONDS)
            return "tag-object\trefs/tags/v2.1\ncommit\trefs/tags/v2.1^{}\n"

        with mock.patch.dict(os.environ, inherited), mock.patch.object(build.subprocess, "check_output", side_effect=run):
            self.assertEqual(build.public_tag_commit("2.1"), "commit")

    def test_release_verifies_hashes_and_archives_the_staged_page(self):
        build = self.load_build_script("build-app")
        original = build.ROOT / "src/page/nspire_ai.tns"
        stamp = original.with_suffix(".tns.stamp")
        staged = build.WORK / "stage" / original.name
        files = {original: b"verified page", stamp: b"verified stamp"}
        checked = []
        archived = {}
        lock = mock.MagicMock()
        temporary = self.enterContext(mock.patch.object(build.tempfile, "NamedTemporaryFile"))
        temporary.return_value.name = str(build.WORK / "staging.zip.tmp")
        self.enterContext(mock.patch.object(Path, "unlink"))
        self.enterContext(mock.patch.object(build.os, "replace"))

        def copy(source, destination):
            if source in files:
                lock.__enter__.assert_called_once_with()
                lock.__exit__.assert_not_called()
                files[destination] = files[source]

        def write(path, name):
            lock.__enter__.assert_called_once_with()
            lock.__exit__.assert_not_called()
            archived[name] = files.get(path)

        def write_text(path, content, **_):
            files[path] = content

        def run(command, **kwargs):
            if Path(command[1]).name == "page-stamp.py":
                self.assertEqual(command[2:], ["verify", str(staged)])
                self.assertEqual(files[staged.with_suffix(".tns.stamp")], b"verified stamp")
                checked.append(files[staged])
            elif Path(command[1]).name == "check-zehn.py":
                self.assertEqual(command[2], str(staged))
            elif "PyInstaller" in command:
                files[original] = b"replacement page"
            return mock.Mock(returncode=0, stdout=b"existing-tag")

        with mock.patch.object(sys, "argv", ["build-app.py"]), \
                mock.patch("bridge.hostlock.InstanceLock", return_value=lock) as acquire, \
                mock.patch.object(build, "git", side_effect=["head", ""]), \
                mock.patch.object(build, "release_preflight"), \
                mock.patch.object(build, "verify_public_tag", return_value=""), \
                mock.patch.object(build, "release_helper_classes", return_value=[]), \
                mock.patch.object(build, "check_lock_versions"), \
                mock.patch.object(build, "bundle_files", return_value=[]), \
                mock.patch.object(build, "script_imports", return_value=[]), \
                mock.patch.object(build, "generate_third_party_licenses"), \
                mock.patch.object(build.shutil, "rmtree"), \
                mock.patch.object(build.shutil, "copyfile", side_effect=copy) as copyfile, \
                mock.patch.object(build.subprocess, "run", side_effect=run), \
                mock.patch.multiple(Path, mkdir=mock.Mock(), exists=mock.Mock(return_value=False),
                                    is_dir=mock.Mock(return_value=False), glob=mock.Mock(return_value=[]),
                                    iterdir=mock.Mock(return_value=[]),
                                    stat=mock.Mock(return_value=mock.Mock(st_size=1)),
                                    read_text=mock.Mock(return_value="2.1")), \
                mock.patch.object(Path, "write_text", autospec=True, side_effect=write_text), \
                mock.patch.object(Path, "rglob", autospec=True,
                                  side_effect=lambda root, _: [path for path in files if path.is_relative_to(root)]), \
                mock.patch.object(Path, "is_file", autospec=True, side_effect=files.__contains__), \
                mock.patch.object(Path, "read_bytes", autospec=True, side_effect=files.__getitem__), \
                mock.patch.object(build.zipfile, "ZipFile") as zip_file, \
                mock.patch("builtins.print"):
            archive = zip_file.return_value.__enter__.return_value
            archive.write.side_effect = write
            archive.writestr.side_effect = archived.__setitem__
            build.main()
        acquire.assert_called_once_with(build.WORK / build.BUILD_LOCK_NAME)
        lock.__exit__.assert_called_once_with(None, None, None)
        source_copies = [call.args for call in copyfile.call_args_list if call.args[0] in (original, stamp)]
        self.assertEqual(source_copies, [(original, staged), (stamp, staged.with_suffix(".tns.stamp"))])
        self.assertEqual(checked, [b"verified page"])
        top = "NspireAI-2.1/"
        page_bytes = archived[top + "calculator/nspire_ai.tns"]
        self.assertEqual(page_bytes, b"verified page")
        page_sha = hashlib.sha256(page_bytes).hexdigest()
        self.assertEqual(archived[top + "calculator/nspire_ai.tns.sha256"], f"{page_sha}  nspire_ai.tns\n")
        self.assertEqual(json.loads(archived[top + "VERSION.txt"])["page_sha256"], page_sha)

    def test_release_zip_publishes_after_close_and_cleans_temp_on_failure(self):
        build = self.load_build_script("build-app")
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / "app"
            folder.mkdir()
            readme = Path(directory) / "readme.txt"
            readme.write_text("read me", encoding="utf-8")
            final = Path(directory) / "NspireAI-2.1.zip"
            for error_at in ("write", "close"):
                with self.subTest(error_at=error_at), mock.patch.object(build.zipfile, "ZipFile") as zip_file:
                    if error_at == "write":
                        zip_file.return_value.__enter__.return_value.write.side_effect = OSError("disk full")
                    else:
                        zip_file.return_value.__exit__.side_effect = OSError("disk full")
                    with self.assertRaisesRegex(OSError, "disk full"):
                        build.write_release_zip(final, folder, readme, "2.1", {})
                    self.assertFalse(final.exists())
                    self.assertEqual(list(final.parent.glob(final.name + ".*")), [])

            replace = build.os.replace

            def publish(source, destination):
                self.assertEqual(source.parent, final.parent)
                self.assertFalse(final.exists())
                with build.zipfile.ZipFile(source) as archive:
                    self.assertEqual(archive.read("NspireAI-2.1/README-FIRST.txt"), b"read me")
                replace(source, destination)

            with mock.patch.object(build.os, "replace", side_effect=publish) as publish_zip:
                build.write_release_zip(final, folder, readme, "2.1", {})
            publish_zip.assert_called_once()
            self.assertTrue(final.is_file())
            self.assertEqual(list(final.parent.glob(final.name + ".*")), [])

    def test_second_build_fails_before_any_shared_work(self):
        build = self.load_build_script("build-app")
        with mock.patch("bridge.hostlock.InstanceLock", side_effect=BlockingIOError) as acquire, \
                mock.patch.object(build, "build_app") as run:
            for args in ([], ["--dev"]):
                with self.subTest(args=args), mock.patch.object(sys, "argv", ["build-app.py", *args]):
                    with self.assertRaisesRegex(SystemExit, "Another NspireAI app build is already running"):
                        build.main()
        self.assertEqual(acquire.call_args_list, [mock.call(build.WORK / build.BUILD_LOCK_NAME)] * 2)
        run.assert_not_called()

    def test_page_stamp_detects_changed_source_or_binary(self):
        stamp = self.load_build_script("page-stamp")
        sources = {"page.c": b"source", "Makefile": b"recipe", "nspire_ai.tns": b"binary"}
        with mock.patch.object(stamp.subprocess, "check_output", return_value=b"src/page/page.c\0src/page/Makefile\0"), \
                mock.patch.object(Path, "read_bytes", autospec=True, side_effect=lambda path: sources[path.name]), \
                mock.patch.object(Path, "write_text") as write, mock.patch.object(Path, "read_text") as read:
            before = stamp.sources_sha256()
            stamp.write_stamp(stamp.PAGE, before)
            read.return_value = write.call_args.args[0]
            stamp.verify_stamp(stamp.PAGE)
            sources["page.c"] = b"changed"
            with self.assertRaisesRegex(ValueError, "Missing or stale"):
                stamp.verify_stamp(stamp.PAGE)
            with self.assertRaisesRegex(ValueError, "changed during"):
                stamp.write_stamp(stamp.PAGE, before)
            write.assert_called_once()
            sources["page.c"] = b"source"
            sources["nspire_ai.tns"] = b"replaced"
            with self.assertRaisesRegex(ValueError, "Missing or stale"):
                stamp.verify_stamp(stamp.PAGE)

    def test_release_compiles_checked_out_sources_and_requires_javac(self):
        from bridge import winhost

        build = self.load_build_script("build-app")
        helper = Path("checkout/bridge/nspire-navnet-helper")
        output = Path("stage/helper")
        ti = Path("installed-ti")
        with mock.patch.object(build, "bundle_files", side_effect=lambda path, names: [path / n for n in names]), \
                mock.patch.object(winhost, "locate_javac", return_value="fake-javac") as locate, \
                mock.patch.object(winhost, "locate_ti_home", return_value=ti), \
                mock.patch.object(winhost.subprocess, "run") as run, mock.patch.object(Path, "mkdir"):
            self.assertEqual(build.release_helper_classes(helper, output), [output / n for n in build.HELPER_CLASSES])
            run.assert_called_once_with(["fake-javac", "--release", "22", "-cp", str(ti / "lib/*"),
                                         "-d", str(output), *[str(helper / n) for n in build.HELPER_SOURCES]],
                                        check=True)
            run.reset_mock()
            locate.return_value = None
            with mock.patch.object(Path, "is_file", return_value=False):
                with self.assertRaisesRegex(SystemExit, "Release build needs javac"):
                    build.release_helper_classes(helper, output)
            run.assert_not_called()

    def test_dev_does_not_run_release_preflight_or_recompile_helper(self):
        build = self.load_build_script("build-app")
        staged_input = mock.Mock()
        staged_input.stat.return_value.st_mtime = 1
        with mock.patch.object(sys, "argv", ["build-app.py", "--dev"]), \
                mock.patch("bridge.hostlock.InstanceLock"), \
                mock.patch.object(Path, "read_text", return_value="2.1"), \
                mock.patch.object(build, "git", side_effect=["head", "dirty"]), \
                mock.patch.object(build, "check_lock_versions"), \
                mock.patch.object(build, "bundle_files", return_value=[staged_input]), \
                mock.patch.object(build, "release_preflight") as preflight, \
                mock.patch.object(build, "release_helper_classes") as compile_helper, \
                mock.patch.object(build.subprocess, "run", side_effect=RuntimeError("stop at format check")) as run:
            with self.assertRaisesRegex(RuntimeError, "stop at format check"):
                build.main()
            preflight.assert_not_called()
            compile_helper.assert_not_called()
            self.assertEqual(Path(run.call_args.args[0][1]).name, "check-zehn.py")

    def test_private_security_reporting_is_linked_from_readme(self):
        root = Path(__file__).resolve().parents[1]
        policy = (root / "SECURITY.md").read_text(encoding="utf-8")
        readme = (root / "README.md").read_text(encoding="utf-8")
        self.assertIn("https://github.com/InxlingGamer/NspireAI/security/advisories/new", policy)
        self.assertIn("Only the latest release is supported.", policy)
        self.assertIn("Do not open a public issue.", policy)
        self.assertIn("[SECURITY.md](SECURITY.md)", readme.split("## Safety and disclaimer", 1)[1])

    def test_version_drift_and_missing_packages_warn(self):
        path = Path(__file__).resolve().parents[1] / "scripts/win/build-app.py"
        spec = importlib.util.spec_from_file_location("build_app", path)
        build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(build)
        def version(name):
            if name == "missing":
                raise build.metadata.PackageNotFoundError(name)
            return {"same": "1.0", "drift": "2.0"}[name]
        with mock.patch.object(Path, "read_text", return_value="same==1.0 \\\n    --hash=sha256:abc\ndrift==1.0\nmissing==1.0\n"), \
                mock.patch.object(build.metadata, "version", side_effect=version), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as output:
            build.check_lock_versions(path, dev=True)
        self.assertNotIn("same", output.getvalue())
        self.assertIn("drift is 2.0; release lock requires 1.0", output.getvalue())
        self.assertIn("missing is not installed", output.getvalue())
