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
from types import SimpleNamespace

from bridge import contextpacks, wordcomplete
from bridge.contextpacks import CACHE_VERSION, CUT_NOTE, MAX_CONTEXT_FILE_BYTES, ContextPacks, context_instructions
from scripts.contextpacks import main


class ContextPackTests(unittest.TestCase):
    def test_context_scans_skip_pack_folders_and_files_resolved_outside(self):
        path = self.file("Escaped/private.txt")
        folder = path.parent
        outside = self.home / "outside"
        resolve = Path.resolve

        def resolved(candidate, *args, **kwargs):
            if candidate == folder:
                return outside
            if candidate == path:
                return outside / path.name
            return resolve(candidate, *args, **kwargs)

        with patch.object(Path, "resolve", resolved), \
                patch.object(wordcomplete, "extract_pages") as extract, \
                self.assertLogs("bridge.contextpacks", "WARNING"):
            self.assertEqual(self.packs.list(), [])
            self.assertEqual(wordcomplete.WordCompleter(self.home, {}).scan_context(), {})
        extract.assert_not_called()

    def test_pack_extraction_spends_one_budget_and_caches_only_the_prefix(self):
        self.file("Pack/first.txt", "a" * 12)
        self.file("Pack/second.txt", "b" * 12)
        self.file("Pack/third.txt", "c" * 12)
        self.packs = ContextPacks(self.home, max_chars=10)
        with patch.object(wordcomplete, "extract_pages", wraps=wordcomplete.extract_pages) as extract:
            expected = "a" * self.packs.max_chars + CUT_NOTE
            self.assertEqual(self.packs.text("Pack"), expected)
            self.assertEqual(self.packs.text("Pack"), expected)
        self.assertEqual([call.kwargs["max_chars"] for call in extract.call_args_list], [21, 9])
        entries = self.cache()["files"]
        self.assertEqual(set(entries), {"Pack/first.txt", "Pack/second.txt"})
        self.assertEqual(sum(len(page) for entry in entries.values() for page in entry["pages"]), 20)

    def test_total_cache_budget_marks_later_packs_and_formats_only_the_requested_pack(self):
        for folder in ("A", "B", "C"):
            self.file(f"{folder}/notes.txt")
        budget_bytes = 460
        packs = ContextPacks(self.home, max_chars=200)

        def extract_file(path, max_chars):
            text = "a" * 120 if path.parent.name == "A" else "Reference\n" + "\x01" * 200
            return [text[:max_chars]]

        with patch.object(contextpacks, "CONTEXT_CACHE_BUDGET_BYTES", budget_bytes), \
                patch.object(wordcomplete, "extract_pages", side_effect=extract_file) as extract, \
                patch.object(packs, "_format", wraps=packs._format) as format_text:
            packs.refresh()
            self.assertEqual([(pack.name, pack.truncated) for pack in packs.list()],
                             [("A", False), ("B", True), ("C", True)])
            format_text.assert_not_called()
            self.assertIsNone(packs.text("C"))
            format_text.assert_called_once()
            self.assertEqual(format_text.call_args.args[0], "C")
            self.assertEqual([call.args[0].parent.name for call in extract.call_args_list], ["A", "B"])
            self.assertIn("a" * 120, packs.text("A"))
            text = packs.text("B")
            self.assertIn("Reference", text)
            self.assertTrue(text.endswith(CUT_NOTE))
            self.assertLessEqual(packs.cache_path.stat().st_size, budget_bytes)
            self.assertEqual(packs._files, self.cache()["files"])
            self.assertLess(sum(len(page) for entry in packs._files.values() for page in entry["pages"]), 245)
            extract.reset_mock()
            reopened = ContextPacks(self.home, max_chars=200)
            self.assertEqual(reopened.text("B"), packs.text("B"))
            extract.assert_not_called()

    def test_word_scan_skips_oversize_and_rebuilds_invalid_cache(self):
        self.file("small.txt", "visible")
        large = self.file("large.txt")
        words = wordcomplete.WordCompleter(self.home, {})
        words.cache_path.parent.mkdir()
        words.cache_path.write_text("[]", encoding="utf-8")
        stat = Path.stat

        def sized(candidate, *args, **kwargs):
            original = stat(candidate, *args, **kwargs)
            if candidate == large:
                return SimpleNamespace(st_size=wordcomplete.MAX_CONTEXT_FILE_BYTES + 1,
                                       st_mode=original.st_mode)
            return original

        with patch.object(Path, "stat", sized), self.assertLogs("bridge.wordcomplete", "WARNING"):
            self.assertEqual(words.scan_context(), {"visible": 1})

    def test_oversize_file_is_skipped_once_with_relative_name(self):
        path = self.file("Pack/sub/large.txt")
        stat = Path.stat
        def sized(candidate, *args, **kwargs):
            result = stat(candidate, *args, **kwargs)
            if candidate == path:
                return SimpleNamespace(st_size=MAX_CONTEXT_FILE_BYTES + 1,
                                       st_mtime_ns=result.st_mtime_ns, st_mode=result.st_mode)
            return result
        with patch.object(Path, "stat", sized), patch.object(wordcomplete, "extract_pages") as extract, \
                self.assertLogs("bridge.contextpacks", level="WARNING") as logs:
            self.assertEqual(self.packs.list(), [])
            self.assertEqual(self.packs.list(), [])
        extract.assert_not_called()
        self.assertEqual(len(logs.output), 1)
        self.assertIn("sub/large.txt", logs.output[0])
        self.assertNotIn(str(self.home), logs.output[0])

    def test_outside_resolved_file_is_skipped(self):
        path = self.file("Pack/link.md")
        resolve = Path.resolve
        def resolved(candidate, *args, **kwargs):
            return self.home / "outside.md" if candidate == path else resolve(candidate, *args, **kwargs)
        with patch.object(Path, "resolve", resolved), patch.object(wordcomplete, "extract_pages") as extract, \
                self.assertLogs("bridge.contextpacks", level="WARNING") as logs:
            self.assertEqual(self.packs.list(), [])
        extract.assert_not_called()
        self.assertIn("link.md: outside the pack folder", logs.output[0])
        self.assertNotIn(str(self.home), logs.output[0])

    def test_pdf_page_limit_for_both_extractors_and_pack_note(self):
        from unittest.mock import MagicMock, Mock
        count = wordcomplete.MAX_CONTEXT_PDF_PAGES
        for backend in ("pymupdf", "pypdf"):
            with self.subTest(backend=backend):
                pages = MagicMock()
                pages.__len__.return_value = count + 1
                page = Mock()
                page.get_text.return_value = page.extract_text.return_value = "page"
                pages.__getitem__.return_value = page
                document = MagicMock()
                document.__enter__.return_value = pages
                modules = {"pymupdf": SimpleNamespace(open=lambda _: document)} if backend == "pymupdf" else {
                    "pymupdf": None, "pypdf": SimpleNamespace(PdfReader=lambda _: SimpleNamespace(pages=pages))}
                self.file("Pack/slides.pdf")
                self.packs = ContextPacks(self.home)
                self.packs._files = {}  # exercise extraction for each backend
                with patch.dict(sys.modules, modules):
                    text = self.packs.text("Pack")
                self.assertEqual(pages.__getitem__.call_count, count)
                self.assertEqual(pages.__getitem__.call_args.args, (count - 1,))
                self.assertIn(wordcomplete.PDF_CUT_NOTE, text)
                self.assertNotIn("[p. 2001]", text)

    def test_pack_scan_stops_extracting_pdf_after_cumulative_text_budget(self):
        from unittest.mock import MagicMock, Mock

        self.file("Pack/slides.pdf")
        pages = [Mock(get_text=Mock(return_value=text)) for text in (
            "First page words\n", "long page " * 12, "never extracted")]
        backend = SimpleNamespace(open=Mock(return_value=MagicMock(
            __enter__=Mock(return_value=pages))))
        with patch.dict(sys.modules, {"pymupdf": backend}):
            packs = ContextPacks(self.home, max_chars=40)
            text = packs.text("Pack")
            self.assertTrue(packs.list()[0].truncated)
        self.assertIn("First page words", text)
        self.assertTrue(text.endswith(CUT_NOTE))
        pages[0].get_text.assert_called_once_with()
        pages[1].get_text.assert_called_once_with()
        pages[2].get_text.assert_not_called()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()  # CI temp dirs can be 8.3 short paths
        self.packs = ContextPacks(self.home)

    def file(self, relative, text="pack text"):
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
        self.assertEqual(packs[0].chars, len("pack text"))
        self.assertEqual(packs[0].tokens, -(-packs[0].chars * 10 // 33))

    def test_txt_md_format_and_cleaning(self):
        self.file("Pack/z.txt", "last\n")
        self.file("Pack/Notes/a.md", "diﬀerent  \n\n\n\nsyn-\nchronization \t\n")
        self.assertEqual(self.packs.text("Pack"),
                         "=== Notes/a ===\ndifferent\n\nsynchronization\n\n=== z ===\nlast")

    def test_pdf_page_markers(self):
        try:
            import pymupdf
        except ImportError:
            self.skipTest("pymupdf is not installed")
        path = self.file("Pack/Lect 7.pdf", "")
        with pymupdf.open() as document:
            document.new_page().insert_text((40, 50), "First page")
            document.new_page().insert_text((40, 50), "Second page")
            document.save(path)
        pages = wordcomplete.extract_pages(path)
        self.assertEqual(len(pages), 2)
        self.assertEqual(wordcomplete.extract_text(path), "\n".join(pages))
        self.assertEqual(self.packs.text("Pack"),
                         "=== Lect 7 ===\n[p. 1]\nFirst page\n[p. 2]\nSecond page")

    def test_indented_text_keeps_leading_spaces(self):
        self.file("Pack/a.md", "\n  equation  \n    step \t\n\n")
        self.assertEqual(self.packs.text("Pack"), "=== a ===\n  equation\n    step")

    def test_empty_pdf_pages_keep_the_original_numbers(self):
        self.file("Pack/slides.pdf", "placeholder")
        with patch.object(wordcomplete, "extract_pages", return_value=["", "page two"]):
            self.assertEqual(self.packs.text("Pack"), "=== slides ===\n[p. 2]\npage two")

    def test_pypdf_fallback(self):
        from unittest.mock import Mock
        reader = Mock()
        reader.pages = [Mock(), Mock()]
        reader.pages[0].extract_text.return_value = "first"
        reader.pages[1].extract_text.return_value = None
        # pypdf is optional (not in requirements.txt), so stand in for it.
        pypdf = type(sys)("pypdf")
        pypdf.PdfReader = Mock(return_value=reader)
        with patch.dict(sys.modules, {"pymupdf": None, "pypdf": pypdf}):
            self.assertEqual(wordcomplete.extract_pages(Path("slides.pdf")), ["first", ""])

    def test_other_suffix_has_no_pages(self):
        self.assertEqual(wordcomplete.extract_pages(Path("image.png")), [])
        self.assertEqual(wordcomplete.extract_text(Path("image.png")), "")

    def test_cache_reuse_changes_and_removal(self):
        path = self.file("Pack/a.txt", "first")
        removed = self.file("Pack/b.md", "second")
        with patch.object(wordcomplete, "extract_pages", wraps=wordcomplete.extract_pages) as extract:
            self.packs.refresh()
            self.assertEqual(extract.call_count, 2)
            extract.reset_mock()
            with patch.object(self.packs, "_format", wraps=self.packs._format) as format_text, \
                    patch.object(wordcomplete, "_write_json", wraps=wordcomplete._write_json) as write, \
                    patch.object(Path, "read_text", side_effect=AssertionError("cache re-read")):
                self.packs.list()
                self.packs.text("Pack")
                self.packs.refresh()
                format_text.assert_called_once()
                write.assert_not_called()
            self.assertEqual(extract.call_count, 0)
            # A fresh instance uses the on-disk extraction cache too.
            ContextPacks(self.home).refresh()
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
        self.assertEqual(set(self.cache()["files"]), {"Pack/a.txt"})
        path.unlink()
        self.assertEqual(self.packs.list(), [])
        self.assertEqual(self.cache()["files"], {})

    def test_bad_cache_rebuilt(self):
        self.file("Pack/a.txt", "fresh")
        self.packs.cache_path.parent.mkdir()
        for raw in ("{", "[]", '{"version": 2, "files": {}}',
                    '{"version": 1, "files": []}',
                    '{"version": 1, "files": {"Pack/a.txt": {"pages": [3]}}}'):
            with self.subTest(raw=raw):
                self.packs.cache_path.write_text(raw, encoding="utf-8")
                packs = ContextPacks(self.home)
                self.assertIn("fresh", packs.text("Pack"))
                self.assertEqual(self.cache()["version"], CACHE_VERSION)
                self.assertEqual(self.cache()["files"]["Pack/a.txt"]["pages"], ["fresh"])

    def test_previous_cache_reextracts_pdf_with_new_page_limit(self):
        path = self.file("Pack/slides.pdf")
        stat = path.stat()
        self.packs.cache_path.parent.mkdir()
        self.packs.cache_path.write_text(json.dumps({"version": 1, "files": {"Pack/slides.pdf": {
            "m": stat.st_mtime_ns, "s": stat.st_size, "pages": ["old unbounded cache"]}}}), encoding="utf-8")
        with patch.object(wordcomplete, "extract_pages", return_value=["new limited pages"]) as extract:
            self.assertIn("new limited pages", self.packs.text("Pack"))
        extract.assert_called_once_with(path, max_chars=self.packs.max_chars * 2 + 1)

    def test_extraction_failure_does_not_stop_other_files(self):
        self.file("Pack/bad.pdf")
        self.file("Pack/good.txt", "good")
        real = wordcomplete.extract_pages

        def extract(path, **kwargs):
            if path.suffix == ".pdf":
                raise ValueError("private context contents")
            return real(path, **kwargs)

        with patch.object(wordcomplete, "extract_pages", side_effect=extract), \
                self.assertLogs("bridge.contextpacks", level="WARNING") as logs:
            self.assertEqual(self.packs.text("Pack"), "=== good ===\ngood")
        self.assertIn("bad.pdf", logs.output[0])
        self.assertNotIn("private context contents", str(logs.output))
        self.assertEqual(self.cache()["files"]["Pack/bad.pdf"]["pages"], [])

    def test_empty_cache_only_written_when_changed(self):
        self.packs.cache_path.parent.mkdir()
        self.packs.cache_path.write_text(json.dumps({"version": CACHE_VERSION, "files": {}}), encoding="utf-8")
        with patch.object(wordcomplete, "_write_json") as write:
            self.packs.refresh()
        write.assert_not_called()
        self.packs.cache_path.write_text("broken", encoding="utf-8")
        ContextPacks(self.home).refresh()
        self.assertEqual(self.cache(), {"version": CACHE_VERSION, "files": {}})

    def test_cap_and_warning_once_per_pack_size(self):
        path = self.file("Pack/a.txt", "first line\n" + "x" * 200)
        packs = ContextPacks(self.home, max_chars=30)
        with self.assertLogs("bridge.contextpacks", level="WARNING") as logs:
            self.assertEqual(packs.text("Pack"), "=== a ===\nfirst line" + CUT_NOTE)
            pack = packs.list()[0]
            # Force another format of the same size through a metadata change.
            path.write_text("first line\n" + "y" * 200, encoding="utf-8")
            packs.refresh()
        self.assertEqual(len(logs.output), 1)
        self.assertTrue(pack.truncated)
        self.assertEqual(pack.chars, packs.max_chars)

    def test_long_first_line_keeps_a_bounded_prefix(self):
        line = "a long first line " * 20
        self.file("Pack/a.txt", line)
        heading = "=== a ===\n"
        for limit, text in ((30, heading + line), (5, line)):
            with self.subTest(limit=limit), self.assertLogs("bridge.contextpacks", level="WARNING"):
                packs = ContextPacks(self.home, max_chars=limit)
                self.assertEqual(packs.text("Pack"), text[:limit].rstrip() + CUT_NOTE)
                self.assertTrue(packs.list()[0].truncated)

    def test_environment_cap(self):
        with patch.dict(os.environ, {"NSPIREAI_PACK_MAX_CHARS": "1234"}):
            self.assertEqual(ContextPacks(self.home).max_chars, 1234)
            self.assertEqual(ContextPacks(self.home, 100).max_chars, 100)

    def test_unknown_or_empty_pack_has_no_text(self):
        self.file("Pack/a.txt", " \n\t")
        self.assertEqual(len(self.packs.list()), 1)
        for name in ("..\\x", "../Pack", "missing", "pack", "Pack"):
            self.assertIsNone(self.packs.text(name))

    def test_concurrent_refresh_and_text(self):
        self.file("Pack/a.txt", "reference")
        with patch.object(wordcomplete, "extract_pages", wraps=wordcomplete.extract_pages) as extract:
            with ThreadPoolExecutor(max_workers=3) as pool:
                results = list(pool.map(lambda _: self.packs.text("Pack"), range(12)))
            self.assertEqual(extract.call_count, 1)
        self.assertEqual(set(results), {"=== a ===\nreference"})

    def test_instructions(self):
        instructions = context_instructions("Pack", "reference")
        self.assertTrue(instructions.startswith("Reference material for this chat: Pack."))
        self.assertIn("<context_material>\nreference\n</context_material>", instructions)

    def test_cli_list_and_show(self):
        self.file("Pack/a.txt", "reference")
        with patch.dict(os.environ, {"NSPIREAI_HOME": str(self.home)}):
            with patch("sys.stdout", new_callable=io.StringIO) as output:
                main(["list"])
            self.assertRegex(output.getvalue(), r"Pack: 1 files, \d+ chars, ~\d+ tokens, not cut")
            with patch("sys.stdout", new_callable=io.StringIO) as output:
                main(["show", "Pack"])
            self.assertEqual(output.getvalue(), "=== a ===\nreference\n")

if __name__ == "__main__":
    unittest.main()
