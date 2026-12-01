from __future__ import annotations

# unittest discover -s bridge adds bridge/ ahead of the repository.
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import io
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from bridge import wordcomplete
from bridge.coursepacks import CUT_NOTE, CoursePacks, course_instructions
from scripts.coursepacks import main


class CoursePackTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.packs = CoursePacks(self.home)

    def file(self, relative, text="course text"):
        path = self.home / "context" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def cache(self):
        return json.loads(self.packs.cache_path.read_text(encoding="utf-8"))

    def test_discovery(self):
        self.file("zoology/notes.txt")
        self.file("Alpha/nested/lect.MD")
        self.file(".hidden/notes.txt")
        self.file("empty/image.png")
        self.file("loose.txt")
        (self.home / "context" / "blank").mkdir()
        packs = self.packs.list()
        self.assertEqual([p.name for p in packs], ["Alpha", "zoology"])
        self.assertEqual(packs[0].files, ["nested/lect.MD"])
        self.assertEqual(packs[0].path, self.home / "context" / "Alpha")
        self.assertEqual(packs[0].chars, len(self.packs.text("Alpha")))
        self.assertEqual(packs[0].tokens, -(-packs[0].chars * 10 // 33))

    def test_txt_md_format_and_cleaning(self):
        self.file("Course/z.txt", "last\n")
        self.file("Course/Notes/a.md", "diﬀerent  \n\n\n\nsyn-\nchronization \t\n")
        self.assertEqual(self.packs.text("Course"),
                         "=== Notes/a ===\ndifferent\n\nsynchronization\n\n=== z ===\nlast")

    def test_pdf_page_markers(self):
        try:
            import pymupdf
        except ImportError:
            self.skipTest("pymupdf is not installed")
        path = self.file("Course/Lect 7.pdf", "")
        with pymupdf.open() as document:
            document.new_page().insert_text((40, 50), "First page")
            document.new_page().insert_text((40, 50), "Second page")
            document.save(path)
        pages = wordcomplete.extract_pages(path)
        self.assertEqual(len(pages), 2)
        self.assertEqual(wordcomplete.extract_text(path), "\n".join(pages))
        self.assertEqual(self.packs.text("Course"),
                         "=== Lect 7 ===\n[p. 1]\nFirst page\n[p. 2]\nSecond page")

    def test_indented_text_keeps_leading_spaces(self):
        self.file("Course/a.md", "\n  equation  \n    step \t\n\n")
        self.assertEqual(self.packs.text("Course"), "=== a ===\n  equation\n    step")

    def test_empty_pdf_pages_keep_the_original_numbers(self):
        self.file("Course/slides.pdf", "placeholder")
        with patch.object(wordcomplete, "extract_pages", return_value=["", "page two"]):
            self.assertEqual(self.packs.text("Course"), "=== slides ===\n[p. 2]\npage two")

    def test_pypdf_fallback(self):
        from unittest.mock import Mock
        reader = Mock()
        reader.pages = [Mock(), Mock()]
        reader.pages[0].extract_text.return_value = "first"
        reader.pages[1].extract_text.return_value = None
        with patch.dict(sys.modules, {"pymupdf": None}), \
                patch("pypdf.PdfReader", return_value=reader):
            self.assertEqual(wordcomplete.extract_pages(Path("slides.pdf")), ["first", ""])

    def test_other_suffix_has_no_pages(self):
        self.assertEqual(wordcomplete.extract_pages(Path("image.png")), [])
        self.assertEqual(wordcomplete.extract_text(Path("image.png")), "")

    def test_cache_reuse_changes_and_removal(self):
        path = self.file("Course/a.txt", "first")
        removed = self.file("Course/b.md", "second")
        with patch.object(wordcomplete, "extract_pages", wraps=wordcomplete.extract_pages) as extract:
            self.packs.refresh()
            self.assertEqual(extract.call_count, 2)
            extract.reset_mock()
            with patch.object(self.packs, "_format", wraps=self.packs._format) as format_text, \
                    patch.object(wordcomplete, "_write_json", wraps=wordcomplete._write_json) as write, \
                    patch.object(Path, "read_text", side_effect=AssertionError("cache re-read")):
                self.packs.list()
                self.packs.text("Course")
                self.packs.refresh()
                format_text.assert_not_called()
                write.assert_not_called()
            self.assertEqual(extract.call_count, 0)
            # A fresh instance uses the on-disk extraction cache too.
            CoursePacks(self.home).refresh()
            self.assertEqual(extract.call_count, 0)
            before = path.stat()
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
            self.packs.refresh()
            self.assertEqual(extract.call_count, 1)
            extract.reset_mock()
            path.write_text("longer replacement", encoding="utf-8")
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
            self.packs.refresh()
            self.assertEqual(extract.call_count, 1)
            removed.unlink()
            self.packs.refresh()
        self.assertEqual(set(self.cache()["files"]), {"Course/a.txt"})
        path.unlink()
        self.assertEqual(self.packs.list(), [])
        self.assertEqual(self.cache()["files"], {})

    def test_bad_cache_rebuilt(self):
        self.file("Course/a.txt", "fresh")
        self.packs.cache_path.parent.mkdir()
        for raw in ("{", "[]", '{"version": 2, "files": {}}',
                    '{"version": 1, "files": []}',
                    '{"version": 1, "files": {"Course/a.txt": {"pages": [3]}}}'):
            with self.subTest(raw=raw):
                self.packs.cache_path.write_text(raw, encoding="utf-8")
                packs = CoursePacks(self.home)
                self.assertIn("fresh", packs.text("Course"))
                self.assertEqual(self.cache()["version"], 1)
                self.assertEqual(self.cache()["files"]["Course/a.txt"]["pages"], ["fresh"])

    def test_extraction_failure_does_not_stop_other_files(self):
        self.file("Course/bad.pdf")
        self.file("Course/good.txt", "good")
        real = wordcomplete.extract_pages

        def extract(path):
            if path.suffix == ".pdf":
                raise ValueError("damaged")
            return real(path)

        with patch.object(wordcomplete, "extract_pages", side_effect=extract), \
                self.assertLogs("bridge.coursepacks", level="WARNING") as logs:
            self.assertEqual(self.packs.text("Course"), "=== good ===\ngood")
        self.assertIn("bad.pdf", logs.output[0])
        self.assertEqual(self.cache()["files"]["Course/bad.pdf"]["pages"], [])

    def test_empty_cache_only_written_when_changed(self):
        self.packs.cache_path.parent.mkdir()
        self.packs.cache_path.write_text('{"version": 1, "files": {}}', encoding="utf-8")
        with patch.object(wordcomplete, "_write_json") as write:
            self.packs.refresh()
        write.assert_not_called()
        self.packs.cache_path.write_text("broken", encoding="utf-8")
        CoursePacks(self.home).refresh()
        self.assertEqual(self.cache(), {"version": 1, "files": {}})

    def test_cap_and_warning_once_per_pack_size(self):
        path = self.file("Course/a.txt", "first line\n" + "x" * 200)
        packs = CoursePacks(self.home, max_chars=30)
        with self.assertLogs("bridge.coursepacks", level="WARNING") as logs:
            self.assertEqual(packs.text("Course"), "=== a ===\nfirst line" + CUT_NOTE)
            pack = packs.list()[0]
            # Force another format of the same size through a metadata change.
            path.write_text("first line\n" + "y" * 200, encoding="utf-8")
            packs.refresh()
        self.assertEqual(len(logs.output), 1)
        self.assertTrue(pack.truncated)
        self.assertEqual(pack.chars, len(packs.text("Course")))

    def test_environment_cap(self):
        with patch.dict(os.environ, {"NSPIREAI_PACK_MAX_CHARS": "1234"}):
            self.assertEqual(CoursePacks(self.home).max_chars, 1234)
            self.assertEqual(CoursePacks(self.home, 100).max_chars, 100)

    def test_unknown_or_empty_course_has_no_text(self):
        self.file("Course/a.txt", " \n\t")
        self.assertEqual(len(self.packs.list()), 1)
        for name in ("..\\x", "../Course", "missing", "course", "Course"):
            self.assertIsNone(self.packs.text(name))

    def test_concurrent_refresh_and_text(self):
        self.file("Course/a.txt", "reference")
        with patch.object(wordcomplete, "extract_pages", wraps=wordcomplete.extract_pages) as extract:
            with ThreadPoolExecutor(max_workers=3) as pool:
                results = list(pool.map(lambda _: self.packs.text("Course"), range(12)))
            self.assertEqual(extract.call_count, 1)
        self.assertEqual(set(results), {"=== a ===\nreference"})

    def test_instructions(self):
        instructions = course_instructions("Course", "reference")
        self.assertTrue(instructions.startswith("Course material for this chat: Course."))
        self.assertIn("<course_material>\nreference\n</course_material>", instructions)

    def test_cli_list_and_show(self):
        self.file("Course/a.txt", "reference")
        with patch.dict(os.environ, {"NSPIREAI_HOME": str(self.home)}):
            with patch("sys.stdout", new_callable=io.StringIO) as output:
                main(["list"])
            self.assertRegex(output.getvalue(), r"Course: 1 files, \d+ chars, ~\d+ tokens, not cut")
            with patch("sys.stdout", new_callable=io.StringIO) as output:
                main(["show", "Course"])
            self.assertEqual(output.getvalue(), "=== a ===\nreference\n")

    def test_package_runtime_includes_cli_and_coursepacks(self):
        import runpy
        root = Path(__file__).resolve().parents[1]
        package = runpy.run_path(str(root / "scripts" / "win" / "make-laptop-package.py"))
        paths = {path.relative_to(root).as_posix() for path in package["runtime_files"]()}
        self.assertTrue({"scripts/coursepacks.py", "bridge/coursepacks.py", "bridge/wordcomplete.py"} <= paths)


if __name__ == "__main__":
    unittest.main()
