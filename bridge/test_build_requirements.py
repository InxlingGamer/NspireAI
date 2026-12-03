"""Release dependency checks without building or downloading packages."""
import importlib.util
import io
from pathlib import Path
import sys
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

    def test_release_requires_clean_tree_current_stamp_and_public_tag(self):
        build = self.load_build_script("build-app")
        archive = mock.Mock(exists=mock.Mock(return_value=False))
        with mock.patch.object(build.subprocess, "run") as run, \
                mock.patch.object(build, "public_tag_commit", return_value="") as tag:
            with self.assertRaisesRegex(SystemExit, "working tree is not clean"):
                build.release_preflight("2.1", "head", True, archive, allow_unpublished_tag=True)
            run.assert_not_called()
            tag.assert_not_called()
            run.side_effect = [mock.Mock(stdout="head"), mock.Mock(returncode=1)]
            with self.assertRaisesRegex(SystemExit, "Page provenance check failed"):
                build.release_preflight("2.1", "head", False, archive)
            self.assertEqual(run.call_args.args[0][-2:], [str(build.ROOT / "scripts/win/page-stamp.py"), "verify"])
            tag.assert_not_called()
            run.side_effect = [mock.Mock(stdout="head"), mock.Mock(returncode=0)] * 3
            with self.assertRaisesRegex(SystemExit, "Public tag.*could not be verified"):
                build.release_preflight("2.1", "head", False, archive)
            with mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
                url = build.release_preflight("2.1", "head", False, archive, allow_unpublished_tag=True)
            self.assertIn("WARNING", stderr.getvalue())
            self.assertTrue(url.endswith("/tree/v2.1"))
            tag.return_value = "head"
            self.assertEqual(build.release_preflight("2.1", "head", False, archive), url)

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
