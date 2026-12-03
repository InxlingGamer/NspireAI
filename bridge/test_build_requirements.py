"""Release dependency checks without building or downloading packages."""
import importlib.util
import io
from pathlib import Path
import unittest
from unittest import mock


class BuildRequirementsTests(unittest.TestCase):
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
