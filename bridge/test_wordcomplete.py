from __future__ import annotations

# unittest discover -s bridge adds bridge/ ahead of the repository.
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import json
import tempfile
import unittest
from contextlib import nullcontext
from types import SimpleNamespace

from bridge import imagecodec
from bridge.bridge import EchoBackend
from bridge.pagehost import OP_IME, PageHost
from bridge.wordcomplete import WordCompleter, match_case
from unittest.mock import Mock, patch
from bridge.wordbase import load_base, BLOCKED, TOP

BASE = {"more": 6.0, "model": 4.9, "modern": 5.2, "modulation": 3.3, "modulator": 2.0,
        "mode": 5.0, "rayleigh": 2.6, "raymond": 3.5, "signal": 4.8, "signals": 4.5}


class CompleterTests(unittest.TestCase):
    def test_word_scan_stops_extracting_pdf_after_cumulative_text_budget(self):
        (self.home / "context").mkdir()
        (self.home / "context/slides.pdf").write_bytes(b"fake PDF")
        pages = [Mock(get_text=Mock(return_value=text)) for text in (
            "alpha alpha", "beta beta " + "x" * 30, "gamma gamma")]
        backend = SimpleNamespace(open=lambda _: nullcontext(pages))
        engine = WordCompleter(self.home, base_words=BASE)
        with patch.dict(sys.modules, {"pymupdf": backend}), \
                patch("bridge.wordcomplete.MAX_WORD_PDF_CHARS", 21), \
                self.assertLogs("bridge.wordcomplete", "WARNING") as logs:
            counts = engine.scan_context()
        self.assertEqual(counts, {"alpha": 2, "beta": 2})
        self.assertIn("21-character word scan limit", logs.output[0])
        pages[0].get_text.assert_called_once_with()
        pages[1].get_text.assert_called_once_with()
        pages[2].get_text.assert_not_called()
    def test_extraction_error_does_not_log_context_contents(self):
        (self.home / "context").mkdir()
        (self.home / "context/notes.txt").write_text("small")
        with patch("bridge.wordcomplete.extract_text", side_effect=ValueError("private context contents")), \
                self.assertLogs("bridge.wordcomplete", level="WARNING") as logs:
            self.completer()
        self.assertNotIn("private context contents", str(logs.output))
        self.assertIn("notes.txt", str(logs.output))
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.home = Path(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def completer(self) -> WordCompleter:
        found = WordCompleter(self.home, base_words=BASE)
        found.load()
        return found

    def test_most_frequent_first(self):
        self.assertEqual(self.completer().candidates("mo", 4), ["more", "modern", "mode", "model"])

    def test_a_suggestion_is_longer_than_the_typed_letters(self):
        found = self.completer().candidates("mod", 9)
        self.assertIn("mode", found)        # one letter more: the pick also adds the space
        self.assertEqual(self.completer().candidates("mode", 9), ["modern", "model"])

    def test_short_or_odd_input_gets_nothing(self):
        found = self.completer()
        self.assertEqual(found.candidates("m"), [])
        self.assertEqual(found.candidates("m2"), [])
        self.assertEqual(found.candidates("zzz"), [])

    def test_case_follows_the_typed_letters(self):
        found = self.completer()
        self.assertEqual(found.candidates("Sig", 1), ["Signal"])
        self.assertEqual(match_case("signal", "SI"), "SIGNAL")
        self.assertEqual(match_case("signal", "si"), "signal")

    def test_pack_files_rank_their_terms_higher_and_add_new_ones(self):
        pack = self.home / "context" / "Physics"
        pack.mkdir(parents=True)
        (pack / "lecture.txt").write_text(
            "Modulation and modulation again. Rayleigh fading, rayleigh. OFDM ofdm Multipath multipath "
            + "modulation " * 30, encoding="utf-8")
        found = self.completer()
        self.assertEqual(found.candidates("mod", 1), ["modulation"])
        self.assertEqual(found.candidates("ray", 1), ["rayleigh"])
        self.assertEqual(found.candidates("of", 1), ["ofdm"])   # not in the base list
        self.assertTrue((self.home / "cache" / "context-words.json").is_file())

    def test_every_pack_word_is_offered_even_once_and_short(self):
        pack = self.home / "context"
        pack.mkdir()
        (pack / "notes.md").write_text("qpsk once, snr", encoding="utf-8")
        found = self.completer()
        self.assertEqual(found.candidates("qp"), ["qpsk"])
        self.assertEqual(found.candidates("sn"), ["snr"])

    def test_pack_words_rank_above_common_words(self):
        pack = self.home / "context"
        pack.mkdir()
        (pack / "notes.md").write_text("modulator", encoding="utf-8")
        self.assertEqual(self.completer().candidates("mo", 1), ["modulator"])  # not "more"

    def test_ligatures_and_line_break_hyphens_are_whole_words(self):
        pack = self.home / "context"
        pack.mkdir()
        (pack / "notes.md").write_text("diﬀerent synch-\nronization", encoding="utf-8")
        found = self.completer()
        self.assertIn("different", found._context)
        self.assertIn("synchronization", found._context)
        self.assertNotIn("erent", found._context)

    def test_unchanged_files_come_from_the_cache(self):
        pack = self.home / "context"
        pack.mkdir()
        (pack / "a.txt").write_text("multipath multipath", encoding="utf-8")
        self.completer()
        cache = self.home / "cache" / "context-words.json"
        data = json.loads(cache.read_text(encoding="utf-8"))
        data["files"]["a.txt"]["w"] = {"cached": 5}
        cache.write_text(json.dumps(data), encoding="utf-8")
        found = self.completer()
        self.assertEqual(found.candidates("cac", 1), ["cached"])

    def test_context_word_cache_stops_at_aggregate_read_limit(self):
        from bridge import wordcomplete

        pack = self.home / "context"
        pack.mkdir()
        for name in ("a.txt", "b.txt", "c.txt", "d.txt"):
            (pack / name).write_text("placeholder", encoding="utf-8")
        engine = WordCompleter(self.home, base_words=BASE)
        limit = 190
        with patch.object(wordcomplete, "MAX_CACHE_BYTES", limit), \
                patch.object(wordcomplete, "extract_text", side_effect=["alpha alpha", "beta", "gamma"]) as extract, \
                self.assertLogs("bridge.wordcomplete", level="WARNING") as logs:
            for _ in range(2):
                self.assertEqual(engine.scan_context(), {"alpha": 2, "beta": 1})
            self.assertEqual(wordcomplete.read_object(engine.cache_path, limit)["files"].keys(), {"a.txt", "b.txt"})
        self.assertEqual([call.args[0].name for call in extract.call_args_list], ["a.txt", "b.txt", "c.txt"])
        self.assertLessEqual(engine.cache_path.stat().st_size, limit)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("reached its size limit", logs.output[0])

    def test_refresh_picks_up_new_files(self):
        found = self.completer()
        self.assertEqual(found.candidates("of"), [])
        (self.home / "context").mkdir()
        (self.home / "context" / "new.txt").write_text("ofdm ofdm", encoding="utf-8")
        found.refresh()
        self.assertEqual(found.candidates("of", 1), ["ofdm"])

    def test_a_damaged_pack_file_is_skipped(self):
        (self.home / "context").mkdir()
        (self.home / "context" / "broken.pdf").write_bytes(b"not a pdf")
        (self.home / "context" / "ok.txt").write_text("ofdm ofdm", encoding="utf-8")
        self.assertEqual(self.completer().candidates("of", 1), ["ofdm"])

    def test_sent_words_are_learned_and_kept(self):
        found = self.completer()
        found.learn_text("fspl modulator gain 2.4ghz")
        found.learn_text("modulator again")
        self.assertEqual(found.candidates("mod", 1), ["modulator"])
        self.assertEqual(found.candidates("fs"), [])   # a new word: once could be a typo
        found.learn_text("fspl again")
        self.assertEqual(found.candidates("fs", 1), ["fspl"])
        again = self.completer()
        self.assertEqual(again.candidates("mod", 1), ["modulator"])

    def test_names_that_take_numbers_get_no_suggestions(self):
        found = WordCompleter(self.home, base_words={"logic": 5.0, "logarithm": 3.0})
        found.load()
        self.assertEqual(found.candidates("log"), [])         # log2: the 2 is typed
        self.assertEqual(found.candidates("loga", 1), ["logarithm"])

    def test_a_damaged_learned_file_is_ignored(self):
        (self.home / "words-user.json").write_text("{nope", encoding="utf-8")
        self.assertEqual(self.completer().candidates("mo", 1), ["more"])

    def test_missing_wordfreq_uses_context_and_learned_words_only(self):
        (self.home / "context").mkdir()
        (self.home / "context" / "notes.txt").write_text("qpsk", encoding="utf-8")
        with patch("bridge.wordbase.metadata.version", side_effect=ModuleNotFoundError("wordfreq")):
            with self.assertLogs("bridge.wordbase", level="WARNING") as warnings:
                found = WordCompleter(self.home)
                found.load()
                found.load()
        self.assertEqual(len(warnings.output), 1)
        self.assertTrue(found.ready)
        self.assertEqual(found.candidates("qp"), ["qpsk"])
        self.assertEqual(found.candidates("freq"), [])  # no built-in domain list on failure
        found.learn_text("zebrafish zebrafish")
        self.assertEqual(found.candidates("zeb"), ["zebrafish"])

    def test_base_cache_reuses_scores_and_rebuilds_for_new_version(self):
        fake = Mock()
        fake.top_n_list.return_value = ["model", "a", "ABC", "two-words", "abc123"]
        fake.zipf_frequency.return_value = 4.567
        with patch("bridge.wordbase.metadata.version", return_value="fake-1"), \
                patch.dict(sys.modules, {"wordfreq": fake}):
            self.assertEqual(load_base(self.home), {"model": 4.57})
            fake.top_n_list.assert_called_once_with("en", TOP)
            fake.zipf_frequency.assert_called_once_with("model", "en")
            fake.top_n_list.side_effect = AssertionError("cache should avoid wordfreq calls")
            self.assertEqual(load_base(self.home), {"model": 4.57})
        fake.top_n_list.side_effect = None
        fake.top_n_list.return_value = ["modern"]
        with patch("bridge.wordbase.metadata.version", return_value="fake-2"), \
                patch.dict(sys.modules, {"wordfreq": fake}):
            self.assertEqual(load_base(self.home), {"modern": 4.57})
        cache = json.loads((self.home / "cache/en-base-words.json").read_text())
        self.assertEqual(cache["wordfreq"], "fake-2")

    def test_broken_wordfreq_falls_back_without_crashing(self):
        fake = Mock()
        fake.top_n_list.side_effect = RuntimeError("broken English data")
        with patch("bridge.wordbase.metadata.version", return_value="fake-1"), \
                patch.dict(sys.modules, {"wordfreq": fake}), \
                self.assertLogs("bridge.wordbase", level="WARNING") as warnings:
            found = WordCompleter(self.home)
            found.load()
        self.assertTrue(found.ready)
        self.assertEqual(found.candidates("freq"), [])
        self.assertEqual(len(warnings.output), 1)

    def test_base_filter_blocks_sha256_matches_and_rebuilds_damaged_cache(self):
        import hashlib
        cache = self.home / "cache/en-base-words.json"
        cache.parent.mkdir()
        cache.write_text("{broken", encoding="utf-8")
        fake = Mock()
        fake.top_n_list.return_value = ["model", "modern"]
        fake.zipf_frequency.return_value = 5.0
        blocked = BLOCKED | {hashlib.sha256(b"model").hexdigest()}
        with patch("bridge.wordbase.metadata.version", return_value="fake-1"), \
                patch.dict(sys.modules, {"wordfreq": fake}), \
                patch("bridge.wordbase.BLOCKED", blocked):
            self.assertEqual(load_base(self.home), {"modern": 5.0})


class FakeWords:
    ready = True

    def __init__(self, found):
        self.found = found
        self.asked: list[str] = []
        self.learned: list[str] = []

    def candidates(self, letters, limit=9):
        self.asked.append(letters)
        return list(self.found)[:limit]

    def learn_text(self, text):
        self.learned.append(text)


class PageHostWordTests(unittest.TestCase):
    def setUp(self):
        self.sent: list[tuple] = []
        self.dir = tempfile.TemporaryDirectory()
        self.host = PageHost(lambda *frame: self.sent.append(frame), EchoBackend(),
                             home=Path(self.dir.name))
        self.host.web = None

    def tearDown(self):
        self.dir.cleanup()

    def ask(self, letters: str, request: int = 7):
        self.sent.clear()
        self.host.on_ime(request, bytes([0x80]) + letters.encode("ascii"))
        self.assertEqual([frame[0] for frame in self.sent], [OP_IME])
        self.assertEqual(self.sent[0][1], request)
        return self.sent[0][3]

    def test_words_replace_the_typed_letters_and_add_a_space(self):
        self.host.words = FakeWords(["modulation", "modulator", "model"])
        payload = self.ask("mod")
        self.assertEqual(self.host.words.asked, ["mod"])
        count, flags, page = payload[0], payload[1], payload[2]
        self.assertEqual((count, flags, page), (3, 0, 0))
        position, found = 4, []
        for _ in range(count):
            consumed, length = payload[position], payload[position + 1]
            found.append((payload[position + 2:position + 2 + length].decode("ascii"), consumed))
            position += 2 + length
        self.assertEqual(found, [("modulation ", 3), ("modulator ", 3), ("model ", 3)])
        _kind, bpp, width, height, _block, _picture = imagecodec.decode_block(payload[position:])
        self.assertEqual((bpp, width), (2, 320))
        self.assertLessEqual(height, 40)

    def test_only_what_fits_one_bar_is_sent(self):
        self.host.words = FakeWords(["interference", "intermediate", "intensity", "intended",
                                     "internal", "integration", "interval", "interest", "into"])
        payload = self.ask("int")
        self.assertTrue(1 <= payload[0] < 9)

    def test_no_words_means_an_empty_answer(self):
        self.host.words = FakeWords([])
        self.assertEqual(self.ask("qx"), bytes([0, 0, 0, 0]))

    def test_not_loaded_yet_means_an_empty_answer(self):
        self.host.words = None
        self.assertEqual(self.ask("mo"), bytes([0, 0, 0, 0]))

    def test_an_old_pinyin_request_gets_an_empty_answer(self):
        self.host.words = FakeWords(["never"])
        self.sent.clear()
        self.host.on_ime(3, bytes([0]) + b"ni")
        self.assertEqual(self.host.words.asked, [])
        self.assertEqual([(frame[0], frame[1], frame[3]) for frame in self.sent],
                         [(OP_IME, 3, bytes([0, 0, 0, 0]))])

    def test_sent_questions_are_learned(self):
        self.host.words = FakeWords([])
        self.host.on_request(9, b"explain rayleigh fading")
        self.assertEqual(self.host.words.learned, ["explain rayleigh fading"])


if __name__ == "__main__":
    unittest.main()
