"""Synthetic disclosure checks at streaming boundaries."""

import hashlib
import random
import re
import tempfile
import time
import unittest
from itertools import pairwise
from pathlib import Path

from disclosure import CHUNK, MAX_TOKEN, DisclosureError, DisclosureIndex, RawScanner, build_index

# Words whose lowered form is longer than the word, or holds a mark that is no letter.
FOLDED_LONGER = ["Straße", "ﬁn", "İl", "ŉa", "ǰo", "ΐ", "ﬃ", "ẞ"]
BETWEEN_WORDS = [" ", " ", " ", "\n", "\t", "_", "-", ". ", "\u00a0", "\u200b", " \u0307 ", "__", "\u2028"]
NOT_TEXT = [b"\xff", b"\x80", b"\xc3", b"\xe2\x82", b"\xf0\x9f\x98", b"\xed\xa0\x80", b"\x00"]


def word_runs(data: bytes) -> set[str]:
    """Every run of 24 words a text holds that is long enough to count, read in one piece."""
    words = re.findall(r"[^\W_]+", data.decode(errors="replace"))
    runs = (" ".join(words[start:start + 24]).casefold() for start in range(len(words) - 23))
    return {hashlib.sha256(run.encode()).hexdigest() for run in runs if len(run) >= 120}


def made_up_text(rng: random.Random, words: int) -> bytes:
    """Words of the lengths, letters and breaks that decide whether a run counts and where a chunk may cut it."""
    # Words of three to five letters put a run of 24 on either side of the 120 characters that count.
    shortest, longest = rng.choice([(1, 3), (3, 5), (3, 5), (4, 4), (2, 12), (6, 20)])
    parts: list[bytes] = []
    for _ in range(words):
        kind = rng.random()
        if kind < 0.06:
            word = rng.choice(FOLDED_LONGER)
        elif kind < 0.08:
            word = rng.choice("αβγδεζ数据ابج٣٤") * rng.randint(1, 6)
        elif kind < 0.085:
            word = "q" * rng.randint(200, 3000)
        else:
            word = "".join(rng.choice("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
                           for _ in range(rng.randint(shortest, longest)))
        parts.append(word.encode())
        parts.append(rng.choice(NOT_TEXT) if rng.random() < 0.02 else rng.choice(BETWEEN_WORDS).encode())
    return b"".join(parts)


class DisclosureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.phrase = " ".join(f"confidentialrecord{number:03d}" for number in range(48))
        (self.root / "brief.md").write_text(self.phrase)
        self.index = build_index(self.root)

    def test_context_crosses_stream_and_utf8_boundaries(self) -> None:
        data = ("public résumé " + self.phrase + " end").encode()
        scanner = RawScanner(self.index)
        with self.assertRaisesRegex(DisclosureError, "private-context"):
            for value in data:
                scanner.feed(bytes([value]))
            scanner.feed(b"", final=True)

    def test_credentials_cross_read_boundaries_and_follow_large_prefixes(self) -> None:
        secret = "sk-" + "a" * 30
        data = ("public " * (CHUNK // 7) + " " + secret).encode()
        split = data.index(secret.encode()) + 9
        scanner = RawScanner(DisclosureIndex(root=self.root))
        scanner.feed(data[:split])
        with self.assertRaisesRegex(DisclosureError, "provider-token"):
            scanner.feed(data[split:], final=True)

    def test_whole_file_scan_checks_beyond_an_excerpt(self) -> None:
        path = self.root / "outgoing.txt"
        path.write_text("safe public content " * 5000 + self.phrase)
        with self.assertRaisesRegex(DisclosureError, "private-context"):
            self.index.scan_file(path)

    def test_short_exact_copy_uses_file_fingerprint(self) -> None:
        (self.root / "short.md").write_text("Synthetic internal label")
        index = build_index(self.root)
        with self.assertRaisesRegex(DisclosureError, "private-file"):
            index.scan("Synthetic internal label")
        index.scan("Unrelated public summary")

    def test_symlink_sources_and_outputs_are_rejected(self) -> None:
        linked = self.root / "linked.md"
        linked.symlink_to(self.root / "brief.md")
        with self.assertRaisesRegex(DisclosureError, "linked-file"):
            self.index.scan_file(linked)
        with self.assertRaisesRegex(DisclosureError, "linked-file"):
            build_index(self.root)

    def test_long_unfinished_token_is_bounded(self) -> None:
        with self.assertRaisesRegex(DisclosureError, "scan-limit"):
            self.index.scan("z" * (MAX_TOKEN + 1))

    def test_a_long_run_without_a_break_is_read_in_step_with_its_length(self) -> None:
        run = "0123456789abcdef" * 3000
        started = time.monotonic()
        self.index.scan(run + "\n")
        # Just enough private words to count, the last of them where the text ends.
        with self.assertRaisesRegex(DisclosureError, "private-context"):
            self.index.scan(run + "\n" + " ".join(self.phrase.split()[:24]))
        # A search that starts over at every letter of the run takes eight seconds for each scan here.
        self.assertLess(time.monotonic() - started, 2)

    def collected(self, data: bytes, cuts: list[int]) -> DisclosureIndex:
        index = DisclosureIndex(root=self.root)
        scanner = RawScanner(index, collecting=True)
        for start, end in pairwise([0, *cuts, len(data)]):
            scanner.feed(data[start:end])
        scanner.feed(b"", final=True)
        return index

    def test_a_text_cut_anywhere_gives_the_word_runs_it_gives_whole(self) -> None:
        rng = random.Random(24120)
        for number in range(240):
            data = made_up_text(rng, rng.randint(0, 260))
            cuts = sorted(rng.randrange(len(data) + 1) for _ in range(rng.choice([0, 1, 3, 12, 60])))
            with self.subTest(text=number, cuts=cuts):
                index = self.collected(data, cuts)
                self.assertEqual(index.words, word_runs(data))
                self.assertEqual(index.files, {hashlib.sha256(data).hexdigest()} if data else set())

    def test_a_text_longer_than_a_chunk_gives_the_word_runs_it_gives_whole(self) -> None:
        rng = random.Random(65536)
        for number in range(3):
            data = made_up_text(rng, 24000)
            self.assertGreater(len(data), 2 * CHUNK)
            with self.subTest(text=number):
                # Fed in one piece, the scanner cuts it itself: inside a word and inside a letter's bytes.
                self.assertEqual(self.collected(data, []).words, word_runs(data))

    def test_a_key_word_before_a_long_blank_run_is_read_in_step_with_its_length(self) -> None:
        started = time.monotonic()
        self.index.scan("pass" + "word" + " " * 48000 + "x")
        self.assertLess(time.monotonic() - started, 2)

    def test_a_credential_assignment_is_found_however_it_is_spaced_and_quoted(self) -> None:
        name, value = "pass" + "word", "v" * 16
        for text in (f"{name}={value}", f"{name} = {value}", f"{name}:\t{value};", f'"{name}" : "{value}"',
                     f"{name}  \"  =  '{value}'", f"{name} =\n{value}", f"api_key={value},", f"API-KEY: {value}\n",
                     f"client_secret = {value}\nnext", f"aws_secret_access_key={value}", f"refresh-token = '{value}'",
                     f"{name}=={value}", f"{name}={value}{value}"):
            with self.subTest(text=text), self.assertRaisesRegex(DisclosureError, "credential-assignment"):
                self.index.scan(text)
        # A shorter value, a value that ends in another character, or no sign between the two is not an assignment.
        for text in (f"{name}={value[:15]}", f"{name}={value}!", f"{name} {value}", f"my{name}={value}", f"{name} '=' {value}"):
            with self.subTest(text=text):
                self.index.scan(text)

    def test_project_kernels_and_nested_topics_are_indexed(self) -> None:
        for relative in ("workspaces/example/context.md", "workspaces/example/projects/topic.md"):
            with self.subTest(path=relative):
                path = self.root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                text = " ".join(f"projectrecord{number:03d}" for number in range(48))
                path.write_text(text)
                with self.assertRaisesRegex(DisclosureError, "private-context|private-file"):
                    build_index(self.root).scan(text)
                path.unlink()

    def test_configured_context_directories_are_indexed(self) -> None:
        path = self.root / "team/projects/topic.md"
        path.parent.mkdir(parents=True)
        text = " ".join(f"teamrecord{number:03d}" for number in range(48))
        path.write_text(text)
        build_index(self.root).scan(text)
        with self.assertRaisesRegex(DisclosureError, "private-context|private-file"):
            build_index(self.root, context_dirs=[self.root / "team"]).scan(text)

    def test_symlinked_workspace_container_is_rejected(self) -> None:
        destination = self.root / "external"
        destination.mkdir()
        (self.root / "workspaces").symlink_to(destination, target_is_directory=True)
        with self.assertRaisesRegex(DisclosureError, "linked-context"):
            build_index(self.root)

    def test_symlinked_project_directory_is_rejected(self) -> None:
        destination = self.root / "external"
        destination.mkdir()
        workspaces = self.root / "workspaces"
        workspaces.mkdir()
        (workspaces / "example").symlink_to(destination, target_is_directory=True)
        with self.assertRaisesRegex(DisclosureError, "linked-context"):
            build_index(self.root)


if __name__ == "__main__":
    unittest.main()
