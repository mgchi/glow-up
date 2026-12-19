"""Synthetic disclosure checks at streaming boundaries."""

import hashlib
import importlib.util
import io
import itertools
import os
import random
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from itertools import pairwise
from pathlib import Path
from types import CodeType, ModuleType
from unittest import mock

import disclosure
from disclosure import CHUNK, FIRST_LOOK, MAX_TOKEN, SECOND_LOOK, DisclosureError, DisclosureIndex, RawScanner, build_index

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

    def test_credentials_are_found_through_feeds_of_marks_alone(self) -> None:
        dashes, name = "-" * 5, "pass" + "word"
        # No word is looked for in a chunk of marks alone. A credential is: its dashes and signs are such marks.
        for category, feeds in (("private-key", (dashes, "BEGIN PRIVATE " + "KEY", dashes)),
                                ("credential-assignment", (f"the {name}", "=" + "-" * 16 + "\n"))):
            scanner = RawScanner(DisclosureIndex(root=self.root))
            with self.subTest(category=category), self.assertRaisesRegex(DisclosureError, category):
                for feed in feeds:
                    scanner.feed(feed.encode())
                scanner.feed(b"", final=True)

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

    def test_a_run_of_marks_longer_than_a_chunk_parts_words_as_one_blank_does(self) -> None:
        marks = b"!#$%&'()*+-./;<>?@^`|~\"_,:[]{} \n"
        words = [f"marked{number:04d}".encode() for number in range(60)]
        first, rest = b" ".join(words[:30]), b" ".join(words[30:])
        # What stands before the marks ends at a chunk's end, one byte before it or one byte after: the words, or
        # with `torn` the first bytes of a letter the marks leave unfinished.
        for torn, head, run in itertools.product((b"", b"\xce", b"\xe7\xa7"), (CHUNK - 1, CHUNK, CHUNK + 1),
                                                 (CHUNK - 1, CHUNK, 2 * CHUNK, 2 * CHUNK + 5)):
            data = b"-" * (head - len(first + torn)) + first + torn + (marks * run)[:run] + rest
            with self.subTest(torn=torn, head=head, run=run):
                self.assertEqual(self.collected(data, []).words, word_runs(data))
        self.assertTrue(word_runs(data))

    def test_words_after_a_feeds_first_bytes_of_marks_are_found(self) -> None:
        words = " ".join(f"after{number:04d}" for number in range(30)).encode()
        # A look at a feed's first bytes meets marks alone, so the rest of the feed decides: in a feed shorter than a
        # chunk, in a whole chunk with marks at both ends, and where the one letter is the byte after the look's last.
        for look in (FIRST_LOOK, SECOND_LOOK):
            rule = b"-" * (look + 900)
            for name, data, cuts in (("a short feed", rule + words, []),
                                     ("a whole chunk", (rule + words + b"\n").ljust(CHUNK, b"-"), []),
                                     ("one letter", words + b" " + b"-" * look + b"x" + b"-" * 10, [len(words) + 1])):
                with self.subTest(name, look=look):
                    self.assertTrue(word_runs(data))
                    self.assertEqual(self.collected(data, cuts).words, word_runs(data))

    def test_a_chunk_with_no_ascii_letter_gives_its_words(self) -> None:
        # Whole chunks of digits, and of letters past ASCII, with blanks between: a chunk of marks alone holds no word.
        for name, letters in (("digits", "0123456789"), ("Greek", "αβγδεζηθικ"), ("Hebrew", "אבגדהוזחטי"), ("Han", "一二三四五六七八九十")):
            table = str.maketrans("0123456789", letters)
            data = " ".join(f"{number:06d}".translate(table) for number in range(30000)).encode()
            self.assertGreater(len(data), 3 * CHUNK)
            with self.subTest(letters=name):
                found = word_runs(data)
                self.assertEqual(len(found), 30000 - 23)
                self.assertEqual(self.collected(data, []).words, found)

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


class KeptIndexTests(unittest.TestCase):
    """The index a call keeps for the next one must be the index that call would build from nothing."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve() / "context"
        self.local = self.root / "local"
        self.local.mkdir(parents=True)
        self.kept = self.local / "disclosure-index.json"
        self.rng = random.Random(1218)
        for name in ("brief.md", "projects/plan.md", "meetings/monday.md"):
            self.note(name)
        self.entries = [self.words(), self.words()]

    def words(self) -> str:
        return " ".join("".join(self.rng.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(self.rng.randint(4, 9))) for _ in range(60))

    def note(self, name: str) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.words())
        return path

    def through_the_copy(self, **sources: list[Path]) -> DisclosureIndex:
        """The index a call gets with a kept copy at hand, checked against one built from nothing."""
        index = build_index(self.root, self.entries, cache=self.kept, **sources)
        fresh = build_index(self.root, self.entries, **sources)
        self.assertEqual((index.words, index.files), (fresh.words, fresh.files))
        return index

    def reads_nothing(self, **sources: list[Path]) -> DisclosureIndex:
        """A call that has to take the kept copy: it fails if it reads one source for its words."""
        with mock.patch("disclosure.RawScanner", side_effect=AssertionError("A source was read again.")):
            return build_index(self.root, self.entries, cache=self.kept, **sources)

    def opened(self, **sources: list[Path]) -> Counter[Path]:
        """How often a call opens each file on its way to the index."""
        counts: Counter[Path] = Counter()
        opening = Path.open

        def counted(path: Path, *arguments: object, **more: object) -> io.IOBase:
            counts[path] += 1
            return opening(path, *arguments, **more)

        with mock.patch.object(Path, "open", counted):
            build_index(self.root, self.entries, cache=self.kept, **sources)
        return counts

    def scanner_at(self, path: Path, code: CodeType | None = None) -> ModuleType:
        """A scanner of its own, loaded from `path`. Given `code`, it runs that, whatever the file holds by then."""
        spec = importlib.util.spec_from_file_location(path.stem, path)
        scanner = importlib.util.module_from_spec(spec)
        if code is None:
            spec.loader.exec_module(scanner)
        else:
            exec(code, scanner.__dict__)
        return scanner

    def scanner_from_before(self, path: Path, on_disk_by_now: str) -> ModuleType:
        """A scanner that loaded its code and then found another file in its place, as a call does when an update lands."""
        loaded = compile(Path(disclosure.__file__).read_text(), path, "exec")
        path.write_text(on_disk_by_now)
        return self.scanner_at(path, loaded)

    def test_the_kept_index_is_the_index_built_from_nothing_after_every_change(self) -> None:
        brief = self.root / "brief.md"

        def edit_keeping_size_and_time() -> None:
            before = brief.stat()
            brief.write_text(brief.read_text()[::-1])
            os.utime(brief, ns=(before.st_atime_ns, before.st_mtime_ns))

        changes: dict[str, Callable[[], object]] = {
            "nothing": lambda: None,
            "a note edited": lambda: self.note("brief.md"),
            "a note edited, its size and time kept": edit_keeping_size_and_time,
            "a note added": lambda: self.note("customers/new.md"),
            "a note removed": (self.root / "projects/plan.md").unlink,
            "a note renamed": lambda: brief.rename(self.root / "renamed.md"),
            "a note emptied": lambda: (self.root / "meetings/monday.md").write_bytes(b""),
            "an entry saved": lambda: self.entries.append(self.words()),
            "an entry forgotten": lambda: self.entries.pop(0),
        }
        seen = set()
        for label, change in changes.items():
            with self.subTest(change=label):
                change()
                index = self.through_the_copy()
                again = self.reads_nothing()
                self.assertEqual((again.words, again.files), (index.words, index.files))
                seen.add((frozenset(index.words), frozenset(index.files)))
        # Every step but the rename gives another index, so the comparisons above had something to miss.
        self.assertEqual(len(seen), len(changes) - 1)

    def test_a_call_opens_each_source_once_whether_it_builds_or_takes_the_copy(self) -> None:
        brief = self.root / "brief.md"

        def rewrite(words: str, later: int) -> None:
            found = brief.stat()
            brief.write_text(words)
            os.utime(brief, ns=(found.st_atime_ns, found.st_mtime_ns + later))

        # Each change shows in a size, a time or the saved entries, so the guard knows the copy is stale before it opens a source.
        changes: dict[str, Callable[[], object]] = {
            "nothing kept yet": lambda: None,
            "a note longer": lambda: brief.write_text(brief.read_text() + " " + self.words()),
            "a note longer, its time kept": lambda: rewrite(brief.read_text() + " " + self.words(), 0),
            "a note of the same size with other words, at a later time": lambda: rewrite(brief.read_text()[::-1], 10**9),
            "a note of the same size with other words, a thousandth of a second later": lambda: rewrite(brief.read_text()[::-1], 10**6),
            "a note with the same words and a later time": lambda: rewrite(brief.read_text(), 10**9),
            "a note added": lambda: self.note("customers/new.md"),
            "a note removed": (self.root / "projects/plan.md").unlink,
            "a note renamed": lambda: brief.rename(self.root / "renamed.md"),
            "an entry saved": lambda: self.entries.append(self.words()),
        }
        for label, change in changes.items():
            with self.subTest(change=label):
                change()
                notes = sorted(self.root.rglob("*.md"))
                # A call that reads every source to learn the copy is stale, and then again for its words, opens each twice.
                built = self.opened()
                self.assertEqual({path: built[path] for path in notes}, dict.fromkeys(notes, 1))
                # The call after it takes the copy, and still reads what each source holds: sizes and times prove nothing.
                with mock.patch("disclosure.RawScanner", side_effect=AssertionError("A source was read again.")):
                    taken = self.opened()
                self.assertEqual({path: taken[path] for path in notes}, dict.fromkeys(notes, 1))

    def test_a_note_renamed_or_moved_leaves_the_copy_good(self) -> None:
        index = self.through_the_copy()
        (self.root / "brief.md").rename(self.root / "customers.md")
        (self.root / "projects/plan.md").rename(self.root / "meetings/plan.md")
        taken = self.reads_nothing()
        self.assertEqual((taken.words, taken.files), (index.words, index.files))
        # This name puts the first note read after the others, and the copy is still the one for these notes.
        (self.root / "customers.md").rename(self.root / "zebra.md")
        self.assertEqual(sorted(self.root.rglob("*.md"))[-1].name, "zebra.md")
        taken = self.reads_nothing()
        self.assertEqual((taken.words, taken.files), (index.words, index.files))

    def test_a_copy_turned_down_after_the_sources_were_read_is_removed(self) -> None:
        brief = self.root / "brief.md"

        def edit_keeping_size_and_time() -> None:
            before = brief.stat()
            brief.write_text(brief.read_text()[::-1])
            os.utime(brief, ns=(before.st_atime_ns, before.st_mtime_ns))

        self.through_the_copy()
        edit_keeping_size_and_time()
        # The note's name, size and time are as they were, so only a read of every source shows the copy is stale.
        # This call cannot keep what it builds, as a call out of time cannot.
        with mock.patch("disclosure.os.replace", side_effect=OSError("made-up")):
            self.through_the_copy()
        # Left in place, the stale copy would cost every later call that read before its build.
        self.assertEqual(list(self.local.iterdir()), [])
        notes = sorted(self.root.rglob("*.md"))
        built = self.opened()
        self.assertEqual({path: built[path] for path in notes}, dict.fromkeys(notes, 1))
        edit_keeping_size_and_time()
        opening = Path.open

        def removed_by_another_call(path: Path, *arguments: object, **more: object) -> io.IOBase:
            if path != self.kept:
                self.kept.unlink(missing_ok=True)
            return opening(path, *arguments, **more)

        # Two calls find the same stale copy. The other one removes it while this one still reads the sources.
        with mock.patch.object(Path, "open", removed_by_another_call):
            index = build_index(self.root, self.entries, cache=self.kept)
        fresh = build_index(self.root, self.entries)
        self.assertEqual((index.words, index.files), (fresh.words, fresh.files))
        self.reads_nothing()

    def test_a_copy_turned_down_is_removed_alone_and_by_a_call_that_keeps_nothing(self) -> None:
        brief = self.root / "brief.md"

        def stale() -> None:
            """A whole copy of an index these notes no longer give, under their names, sizes and times."""
            self.through_the_copy()
            before = brief.stat()
            brief.write_text(brief.read_text()[::-1])
            os.utime(brief, ns=(before.st_atime_ns, before.st_mtime_ns))

        def damaged() -> None:
            """A copy for these notes with one mark of its index changed, which its first line alone shows."""
            self.through_the_copy()
            whole = self.kept.read_bytes()
            self.kept.write_bytes(whole[:-3] + bytes([whole[-3] ^ 1]) + whole[-2:])

        def built_keeping_nothing() -> None:
            # A hook builds with `keeps` off, and one out of time never asks for its index to be kept.
            index = build_index(self.root, self.entries, cache=self.kept, keeps=False)
            fresh = build_index(self.root, self.entries)
            self.assertEqual((index.words, index.files), (fresh.words, fresh.files))

        # Beside the copy lie a file of the user's and a copy another call is still writing.
        theirs = self.local / "notes.txt"
        theirs.write_text(self.words())
        handle, being_written = tempfile.mkstemp(prefix=f".{self.kept.name}.", dir=self.local)
        os.close(handle)
        for label, prepare in (("stale", stale), ("damaged", damaged)):
            with self.subTest(copy=label):
                prepare()
                built_keeping_nothing()
                # Left in place, the copy would cost every later call a read of it and of each source before its build.
                self.assertEqual(sorted(self.local.iterdir()), sorted([theirs, Path(being_written)]))
        # A copy that cannot be removed costs later calls that read, and stops none of them.
        stale()
        with mock.patch.object(Path, "unlink", side_effect=PermissionError("made-up")):
            built_keeping_nothing()
        self.assertTrue(self.kept.exists())

    def test_a_source_that_cannot_be_looked_at_is_refused_the_same_with_a_copy_kept(self) -> None:
        self.through_the_copy()
        (self.root / "gone.md").symlink_to(self.root / "missing.md")
        for label, cache in (("with no copy kept", None), ("with a copy kept", self.kept)):
            with self.subTest(label), self.assertRaisesRegex(DisclosureError, "linked-file"):
                build_index(self.root, self.entries, cache=cache)

    def test_an_index_left_for_its_caller_is_kept_when_the_caller_asks(self) -> None:
        fresh = build_index(self.root, self.entries)
        index = build_index(self.root, self.entries, cache=self.kept, keeps=False)
        self.assertEqual((index.words, index.files), (fresh.words, fresh.files))
        self.assertEqual(list(self.local.iterdir()), [])
        disclosure.keep_built(index)
        self.assertEqual(list(self.local.iterdir()), [self.kept])
        taken = self.reads_nothing()
        self.assertEqual((taken.words, taken.files), (fresh.words, fresh.files))
        # An index kept once already, or taken from the copy, is not written again.
        written = self.kept.stat().st_ino
        disclosure.keep_built(index)
        disclosure.keep_built(build_index(self.root, self.entries, cache=self.kept, keeps=False))
        self.assertEqual(self.kept.stat().st_ino, written)

    def test_an_index_is_kept_only_when_that_ends_by_the_callers_limit(self) -> None:
        self.through_the_copy()
        older = self.kept.read_bytes()
        self.note("customers/new.md")
        fresh = build_index(self.root, self.entries)
        clock = [100.0]
        scanner = disclosure.RawScanner

        def two_seconds_a_source(*arguments: object, **more: object) -> RawScanner:
            clock[0] += 2.0
            return scanner(*arguments, **more)

        def built(slowly: bool) -> DisclosureIndex:
            with mock.patch("disclosure.time.monotonic", side_effect=lambda: clock[0]), \
                    mock.patch("disclosure.RawScanner", side_effect=two_seconds_a_source if slowly else scanner):
                return build_index(self.root, self.entries, cache=self.kept, keeps=False)

        def left_as_it_was() -> None:
            self.assertEqual(list(self.local.iterdir()), [self.kept])
            self.assertEqual(self.kept.read_bytes(), older)

        # The limit has passed, then the build took far longer than the time left: neither starts to write a copy.
        for label, slowly, left in (("limit passed", False, -1.0), ("too little time left for an index that took this long", True, 0.25)):
            with self.subTest(label), mock.patch("disclosure.time.monotonic", side_effect=lambda: clock[0]), \
                    mock.patch("disclosure.tempfile.mkstemp", side_effect=AssertionError("A copy was started.")):
                disclosure.keep_built(built(slowly), clock[0] + left)
                left_as_it_was()
        # Time runs out while the copy is written: it is dropped, and the older one stays whole.
        index, ticks = built(False), itertools.count(clock[0], 1.0)
        with mock.patch("disclosure.time.monotonic", side_effect=lambda: next(ticks)), \
                mock.patch("disclosure.tempfile.mkstemp", wraps=tempfile.mkstemp) as started:
            disclosure.keep_built(index, clock[0] + 0.5)
        started.assert_called_once()
        left_as_it_was()
        # The limit is far off, and the copy takes longer than its share of a twelve-second build: it is dropped too,
        # so a slow disk costs a call with a limit that share and no more.
        index, ticks = built(True), itertools.count(clock[0], 4.0)
        with mock.patch("disclosure.time.monotonic", side_effect=lambda: next(ticks)), \
                mock.patch("disclosure.tempfile.mkstemp", wraps=tempfile.mkstemp) as started:
            disclosure.keep_built(index, clock[0] + 600.0)
        started.assert_called_once()
        left_as_it_was()
        # With time enough the same index is kept, and the next call takes it.
        index = built(True)
        with mock.patch("disclosure.time.monotonic", side_effect=lambda: clock[0]):
            disclosure.keep_built(index, clock[0] + 600.0)
        taken = self.reads_nothing()
        self.assertEqual((taken.words, taken.files), (fresh.words, fresh.files))
        self.assertEqual(list(self.local.iterdir()), [self.kept])
        # A copy that takes two seconds is within a quarter of a build of twelve or more, so it is kept.
        # One that takes a quarter of a second is kept however quick the build was: it has half a second at least.
        for label, slowly, it_takes in (("a share of a long build", True, 2.0), ("the least any build gets", False, 0.25)):
            with self.subTest(label):
                self.note(f"customers/{'slow' if slowly else 'quick'}.md")
                # The clock reads the same from the first part written to the last, however many parts there are.
                index, ticks = built(slowly), itertools.chain([clock[0]], itertools.repeat(clock[0] + it_takes))
                with mock.patch("disclosure.time.monotonic", side_effect=lambda: next(ticks)):
                    disclosure.keep_built(index, clock[0] + 600.0)
                self.reads_nothing()
        # The share is a quarter of the build and the least is half a second: a copy just within either is kept,
        # and one just past it is dropped.
        for label, slowly, it_takes, stays in (("a fifth of a long build", True, 0.2, True), ("three tenths of a long build", True, 0.3, False),
                                               ("four tenths of a second", False, 0.4, True), ("six tenths of a second", False, 0.6, False)):
            with self.subTest(label):
                self.note(f"customers/{label.replace(' ', '-')}.md")
                older, index = self.kept.read_bytes(), built(slowly)
                if slowly:
                    it_takes *= 2.0 * (len(list(self.root.rglob("*.md"))) + len(self.entries))
                ticks = itertools.chain([clock[0]], itertools.repeat(clock[0] + it_takes))
                with mock.patch("disclosure.time.monotonic", side_effect=lambda: next(ticks)):
                    disclosure.keep_built(index, clock[0] + 600.0)
                if stays:
                    self.reads_nothing()
                else:
                    self.assertEqual(self.kept.read_bytes(), older)

    def test_a_copy_out_of_time_stops_between_two_parts_of_the_index(self) -> None:
        index = build_index(self.root, self.entries, cache=self.kept, keeps=False)
        # Enough values for many parts. The guard reads its clock between two, so a late copy costs one part more.
        index.words = {hashlib.sha256(str(number).encode()).hexdigest() for number in range(40000)}
        whole = sum(map(len, disclosure.in_parts(index)))
        parts, written = disclosure.in_parts, []

        def counted(given: DisclosureIndex) -> Iterator[bytes]:
            for part in parts(given):
                written.append(len(part))
                yield part

        # The clock stands still until the first part is written and is past the copy's time from then on.
        ticks = itertools.chain([100.0, 100.0], itertools.repeat(200.0))
        with mock.patch("disclosure.in_parts", side_effect=counted), mock.patch("disclosure.time.monotonic", side_effect=lambda: next(ticks)):
            disclosure.keep_built(index, 700.0)
        self.assertEqual(list(self.local.iterdir()), [])
        self.assertEqual(len(written), 2)
        self.assertLess(sum(written), whole / 4)

    def test_a_copy_kept_for_other_sources_is_not_used(self) -> None:
        self.through_the_copy()
        older = self.kept.read_bytes()
        self.note("brief.md")
        self.through_the_copy()
        # Whole and well formed, and made from a note that has changed since.
        self.kept.write_bytes(older)
        self.through_the_copy()
        self.reads_nothing()

    def test_a_damaged_copy_is_built_again(self) -> None:
        self.through_the_copy()
        others_check, _, _, others_index = self.kept.read_bytes().split(b"\n", 3)
        self.note("customers/new.md")
        self.through_the_copy()
        whole = self.kept.read_bytes()
        check, signed, named, index = whole.split(b"\n", 3)
        in_digits = disclosure.FROM_MARKS

        def checked(*rest: bytes) -> bytes:
            """A file of these lines under a first line that checks them, as the guard writes one."""
            return disclosure.in_marks(hashlib.sha256(b"\n".join(rest)).hexdigest()) + b"\n" + b"\n".join(rest)

        self.assertEqual(checked(signed, named, index), whole)
        rng = random.Random(600)
        damaged = {"empty": b"", "cut short": whole[:len(whole) // 2], "made of something else": b"made-up\n{}",
                   "its first line joined to the rest": whole.replace(b"\n", b" "),
                   "the lines of these notes on an index kept for others": b"\n".join([others_check, signed, named, others_index]),
                   "its marks turned back to digits": whole.translate(in_digits),
                   "its first line in digits": b"\n".join([check.translate(in_digits), signed, named, index]),
                   "its key in digits, under a first line that checks it": checked(signed, named.translate(in_digits), index),
                   "its sizes and times line in digits, under a first line that checks it": checked(signed.translate(in_digits), named, index)}
        for _ in range(40):
            place = rng.randrange(len(whole))
            damaged[f"one bit changed at {place}"] = whole[:place] + bytes([whole[place] ^ 1 << rng.randrange(8)]) + whole[place + 1:]
        for label, data in damaged.items():
            with self.subTest(damage=label):
                self.kept.write_bytes(data)
                self.through_the_copy()
                self.reads_nothing()
                # Taken as it stood, a copy in digits would stay one: a file of words to the next guard that reads it.
                self.assertIsNone(re.search(rb"[0-9A-Za-z]", self.kept.read_bytes()))

    def test_a_copy_that_cannot_be_opened_is_built_again(self) -> None:
        self.through_the_copy()
        elsewhere = self.root.parent / "elsewhere.json"
        self.kept.rename(elsewhere)
        whole = elsewhere.read_bytes()
        # A link to a whole copy is not followed, and what it points at is left alone.
        self.kept.symlink_to(elsewhere)
        with mock.patch("disclosure.RawScanner", side_effect=AssertionError("A source was read again.")), self.assertRaises(AssertionError):
            build_index(self.root, self.entries, cache=self.kept)
        self.through_the_copy()
        self.assertFalse(self.kept.is_symlink())
        self.assertEqual(elsewhere.read_bytes(), whole)
        opening = Path.open

        def swapped_for_a_link(path: Path, *arguments: object, **more: object) -> io.IOBase:
            if path != self.kept and not self.kept.is_symlink():
                self.kept.rename(elsewhere)
                self.kept.symlink_to(elsewhere)
            return opening(path, *arguments, **more)

        # A link put in the copy's place while the sources are read is not followed either.
        whole = self.kept.read_bytes()
        with mock.patch.object(Path, "open", swapped_for_a_link), self.assertRaises(AssertionError), \
                mock.patch("disclosure.RawScanner", side_effect=AssertionError("A source was read again.")):
            build_index(self.root, self.entries, cache=self.kept)
        # The link is what the guard removes. The file it points at is not the guard's to touch.
        self.assertFalse(self.kept.is_symlink())
        self.assertEqual(elsewhere.read_bytes(), whole)
        self.through_the_copy()
        self.assertFalse(self.kept.is_symlink())

        def no_pipe(path: Path, *arguments: object, **more: object) -> io.IOBase:
            self.assertFalse(path.is_fifo(), "A pipe was opened.")
            return opening(path, *arguments, **more)

        # A pipe in the copy's place would hold the call for as long as nothing writes to it, so it is never opened.
        self.kept.unlink()
        os.mkfifo(self.kept)
        with mock.patch.object(Path, "open", no_pipe):
            self.through_the_copy()
        self.reads_nothing()
        self.kept.chmod(0o000)
        self.through_the_copy()
        self.reads_nothing()

    def test_an_index_that_cannot_be_kept_is_still_whole(self) -> None:
        fresh = build_index(self.root, self.entries)
        # A folder stands where the copy goes, then the copy's own folder is missing.
        self.kept.mkdir()
        for place in (self.kept, self.root / "missing" / "disclosure-index.json"):
            with self.subTest(place=place.parent.name):
                index = build_index(self.root, self.entries, cache=place)
                self.assertEqual((index.words, index.files), (fresh.words, fresh.files))
        self.assertEqual(list(self.local.iterdir()), [self.kept])
        self.assertFalse((self.root / "missing").exists())

    def test_the_copy_is_readable_by_its_owner_alone_and_nothing_else_is_left(self) -> None:
        self.through_the_copy()
        self.note("brief.md")
        self.through_the_copy()
        self.assertEqual(self.kept.stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(self.local.iterdir()), [self.kept])

    def test_a_copy_left_half_written_is_removed_by_a_later_call(self) -> None:
        # Each call here dies between writing its copy and putting it in place, as one the client cuts off does.
        dies = ("import os, signal, sys\nfrom pathlib import Path\nimport disclosure\n"
                "os.replace = lambda *_: os.kill(os.getpid(), signal.SIGKILL)\n"
                "disclosure.build_index(Path(sys.argv[1]), cache=Path(sys.argv[2]))\n")
        for _ in range(2):
            done = subprocess.run([sys.executable, "-c", dies, str(self.root), str(self.kept)], cwd=Path(disclosure.__file__).parent)
            self.assertEqual(done.returncode, -signal.SIGKILL)
        old, new = self.local.iterdir()
        long_ago = time.time() - 3600
        os.utime(old, (long_ago, long_ago))
        self.through_the_copy()
        # The newer one may belong to a call that is still writing it.
        self.assertEqual(sorted(self.local.iterdir()), sorted([self.kept, new]))
        self.reads_nothing()

    def test_the_copy_is_no_source_where_a_privacy_root_holds_it(self) -> None:
        # Through `..` a folder is spelled another way on every system, and in capitals only where the volume folds case.
        spellings = {"as the guard spells it": self.local, "through ..": self.root / "projects" / ".." / "local",
                     "in capitals": self.root.parent / "CONTEXT" / "LOCAL"}
        for label, spelled in spellings.items():
            # Either the privacy root or the guard's own path to the copy can be the one spelled another way.
            for which, root, kept in (("privacy root", spelled, self.kept), ("copy", self.local, spelled / self.kept.name)):
                if not spelled.is_dir():
                    continue
                with self.subTest(spelling=label, spelled_that_way=which):
                    for path in self.local.iterdir():
                        path.unlink()
                    without = build_index(self.root, self.entries, private_roots=[root])
                    # A copy some call is still writing, named as the guard names one, with words enough to count as a note.
                    handle, _ = tempfile.mkstemp(prefix=f".{self.kept.name}.", dir=self.local)
                    with os.fdopen(handle, "w") as half_written:
                        half_written.write(self.words())
                    first = build_index(self.root, self.entries, private_roots=[root], cache=kept)
                    with mock.patch("disclosure.RawScanner", side_effect=AssertionError("A source was read again.")):
                        again = build_index(self.root, self.entries, private_roots=[root], cache=kept)
                    self.assertEqual((first.words, first.files), (without.words, without.files))
                    self.assertEqual((again.words, again.files), (without.words, without.files))

    def test_the_copy_is_no_source_under_the_name_its_volume_stored(self) -> None:
        without_the_file = build_index(self.root, self.entries, private_roots=[self.local])
        other_case = self.local / self.kept.name.upper()
        other_case.write_text(self.words())
        # Where the volume folds case this file stands where the copy goes, and a copy put there keeps the capitals.
        # Elsewhere it is a note of the user's beside the copy.
        expected = without_the_file if self.kept.exists() else build_index(self.root, self.entries, private_roots=[self.local])
        first = build_index(self.root, self.entries, private_roots=[self.local], cache=self.kept)
        again = self.reads_nothing(private_roots=[self.local])
        self.assertEqual((first.words, first.files), (expected.words, expected.files))
        self.assertEqual((again.words, again.files), (expected.words, expected.files))

    def test_a_file_of_the_users_named_like_the_copy_is_read_and_left(self) -> None:
        # The guard's own copies end in eight characters that mkstemp picks. These names only look like one.
        endings = ("backup", "made-up1", "ABCDEFGH", "abcdefg", "abcdefghi", "abcdefgh\n")
        theirs = [self.local / f".{self.kept.name}.{ending}" for ending in endings]
        theirs.append(self.local / f".{self.kept.name.upper()}.zyxwvuts")
        # In another folder the copy's own names are the user's too, in either letter case.
        theirs += [self.root / "projects" / self.kept.name.title(), self.root / "meetings" / self.kept.name,
                   self.root / "meetings" / f".{self.kept.name}.abcdefgh"]
        long_ago = time.time() - 3600
        for path in theirs:
            path.write_text(self.words())
            os.utime(path, (long_ago, long_ago))
        index = build_index(self.root, self.entries, private_roots=[self.root], cache=self.kept)
        again = self.reads_nothing(private_roots=[self.root])
        for path in theirs:
            with self.subTest(name=path.name):
                runs = word_runs(path.read_bytes())
                self.assertTrue(runs and runs <= index.words and runs <= again.words)
        # With no folder for the copy to go in, every file with one of its names is the user's.
        nowhere = build_index(self.root, self.entries, private_roots=[self.root], cache=self.root / "missing" / self.kept.name)
        fresh = build_index(self.root, self.entries, private_roots=[self.root])
        self.assertEqual((nowhere.words, nowhere.files), (fresh.words, fresh.files))

    def test_a_kept_index_read_as_a_private_file_adds_no_words(self) -> None:
        self.through_the_copy()
        whole = self.kept.read_bytes()
        # No letter and no digit: however its bytes are cut, joined or named, no guard reads a word in them.
        self.assertIsNone(re.search(r"[^\W_]", whole.decode()))
        without = build_index(self.root, self.entries)
        copy = self.root / "projects" / "copy.md"
        for label, data in {"whole": whole, "cut short": whole[:len(whole) // 2], "eight times over": whole * 8}.items():
            with self.subTest(copy=label):
                copy.write_bytes(data)
                self.assertEqual(build_index(self.root, self.entries).words, without.words)

    def test_a_kept_index_read_as_a_private_file_is_not_searched_for_words(self) -> None:
        self.through_the_copy()
        whole = self.kept.read_bytes()

        def searched(data: bytes) -> int:
            index, counted = DisclosureIndex(root=self.root), mock.Mock(wraps=disclosure.WORDS)
            with mock.patch("disclosure.WORDS", counted):
                RawScanner(index, collecting=True).feed(data, final=True)
            self.assertEqual((index.words, len(index.files)), (set(), 1))
            return sum(len(call.args[0]) for call in counted.findall.call_args_list)

        # Another installation's kept index can be hundreds of megabytes, and the search for words is most of reading one.
        self.assertLess(searched(whole * (8 * CHUNK // len(whole) + 1)), CHUNK)
        # The count is of the search every other chunk goes through. Words this short make no run that counts.
        self.assertGreater(searched(b"ab " * 4 * CHUNK), 8 * CHUNK)

    def test_two_guards_that_read_each_others_kept_index_keep_theirs_at_one_size(self) -> None:
        # Two installations with both contexts under one privacy root: to each guard the other's kept index is a private file.
        vault, other = self.root.parent, self.root.parent / "other"
        (other / "local").mkdir(parents=True)
        (other / "brief.md").write_text(self.words())
        kept = {self.root: self.kept, other: other / "local" / self.kept.name}
        without = {root: build_index(root, self.entries, private_roots=[vault]) for root in kept}
        sizes: dict[Path, set[int]] = {root: set() for root in kept}
        for turn in range(4):
            for root, copy in kept.items():
                others = [disclosure.digest_bytes(path.read_bytes()) for path in kept.values() if path != copy and path.exists()]
                index = build_index(root, self.entries, private_roots=[vault], cache=copy)
                self.assertEqual(index.words, without[root].words)
                # The other guard's kept index counts as one private file, whatever it holds by now.
                self.assertEqual(index.files - without[root].files, set(others))
                if turn:
                    sizes[root].add(copy.stat().st_size)
        self.assertEqual([len(seen) for seen in sizes.values()], [1, 1])
        # Each call above built again, the other guard's copy having changed. With that guard quiet, this one takes its own.
        build_index(self.root, self.entries, private_roots=[vault], cache=self.kept)
        self.reads_nothing(private_roots=[vault])

    def test_a_note_that_changes_while_the_index_is_built_is_kept_as_it_was_read(self) -> None:
        plan = self.root / "projects/plan.md"
        before, during = plan.read_text(), self.words()
        scanner = disclosure.RawScanner

        def edit_then_read(*arguments: object, **more: object) -> RawScanner:
            # The first note is about to be read. This one comes later, so it is read as edited.
            plan.write_text(during)
            return scanner(*arguments, **more)

        with mock.patch("disclosure.RawScanner", side_effect=edit_then_read):
            build_index(self.root, self.entries, cache=self.kept)
        # The copy just kept holds the note as edited, so it must not pass for the index of the note put back.
        plan.write_text(before)
        self.through_the_copy()

    def test_a_note_edited_right_after_it_was_read_is_kept_as_it_was_read(self) -> None:
        plan = self.root / "projects/plan.md"
        notes = sorted(self.root.rglob("*.md"))
        self.assertEqual(notes[-1], plan)

        def built_with_the_plan_edited_after_its_read() -> None:
            during, finished = self.words(), []

            class EditsAfterTheLastNote(disclosure.RawScanner):
                def feed(self, data: bytes, *, final: bool = False) -> None:
                    super().feed(data, final=final)
                    if not final:
                        return
                    finished.append(plan)
                    # The plan is the last note read, and its words are in the index by now.
                    if len(finished) == len(notes):
                        plan.write_text(during)

            with mock.patch("disclosure.RawScanner", EditsAfterTheLastNote):
                build_index(self.root, self.entries, cache=self.kept)
            self.assertEqual(plan.read_text(), during)

        built_with_the_plan_edited_after_its_read()
        # The copy just kept holds the plan as it was read, so it must not pass for the index of the plan as it is now.
        self.through_the_copy()
        # Another note changes, so the next call builds, and the plan is edited after its read once more.
        self.note("brief.md")
        built_with_the_plan_edited_after_its_read()
        # That copy is kept under the size and time the plan had before the build. So the call after it sees at once
        # that the copy is stale, and opens each source one time.
        built = self.opened()
        self.assertEqual({path: built[path] for path in notes}, dict.fromkeys(notes, 1))

    def test_a_note_removed_while_the_index_is_built_refuses_the_call(self) -> None:
        plan = self.root / "projects/plan.md"
        before = plan.read_bytes()
        scanner = disclosure.RawScanner

        def remove_then_read(*arguments: object, **more: object) -> RawScanner:
            # The first note is about to be read. This one comes later, and is gone by then.
            plan.unlink(missing_ok=True)
            return scanner(*arguments, **more)

        for label, cache in (("with no copy kept", None), ("with a copy to keep", self.kept)):
            with self.subTest(label), mock.patch("disclosure.RawScanner", side_effect=remove_then_read):
                with self.assertRaisesRegex(DisclosureError, "unreadable-file"):
                    build_index(self.root, self.entries, cache=cache)
                plan.write_bytes(before)
        # The note is back with its words, so a copy kept without them would let them through.
        self.assertEqual(list(self.local.iterdir()), [])
        self.through_the_copy()

    def test_every_check_on_the_sources_runs_with_a_copy_kept(self) -> None:
        outside = self.root.parent / "outside"
        outside.mkdir()
        brief = self.root / "brief.md"
        self.through_the_copy()
        # The note's words are the same wherever it really is, so only the check on its path can refuse.
        brief.rename(outside / "brief.md")
        brief.symlink_to(outside / "brief.md")
        with self.assertRaisesRegex(DisclosureError, "linked-file"):
            build_index(self.root, self.entries, cache=self.kept)
        brief.unlink()
        (outside / "brief.md").rename(brief)
        self.reads_nothing()
        (self.root / "workspaces").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(DisclosureError, "linked-context"):
            build_index(self.root, self.entries, cache=self.kept)
        (self.root / "workspaces").unlink()
        with self.assertRaisesRegex(DisclosureError, "invalid-private-root"):
            build_index(self.root, self.entries, private_roots=[self.root / "missing"], cache=self.kept)
        with self.assertRaisesRegex(DisclosureError, "nonregular-file"):
            build_index(self.root, self.entries, source_files=[outside], cache=self.kept)

    def test_a_changed_scanner_or_another_python_builds_again(self) -> None:
        self.through_the_copy()
        source = Path(disclosure.__file__).read_text()
        for label, text, takes_the_copy in (("same", source, True), ("changed", source + "\n# One more line.\n", False)):
            with self.subTest(scanner=label):
                path = Path(self.temporary.name) / f"scanner_{label}.py"
                path.write_text(text)
                scanner = self.scanner_at(path)
                with mock.patch.object(scanner, "RawScanner", side_effect=AssertionError("A source was read again.")):
                    if takes_the_copy:
                        scanner.build_index(self.root, self.entries, cache=self.kept)
                    else:
                        with self.assertRaises(AssertionError):
                            scanner.build_index(self.root, self.entries, cache=self.kept)
        with mock.patch.object(sys, "version", "0.0 (made-up)"), self.assertRaises(AssertionError):
            self.reads_nothing()
        self.reads_nothing()

    def test_an_update_never_takes_the_copy_of_a_call_that_loaded_the_scanner_before_it(self) -> None:
        path = Path(self.temporary.name) / "scanner_updated.py"
        updated_text = Path(disclosure.__file__).read_text() + "\nWINDOW += 1\n"
        self.scanner_from_before(path, updated_text).build_index(self.root, self.entries, cache=self.kept)
        updated = self.scanner_at(path)
        index = updated.build_index(self.root, self.entries, cache=self.kept)
        fresh = updated.build_index(self.root, self.entries)
        self.assertEqual((index.words, index.files), (fresh.words, fresh.files))
        # The update finds other runs of words, so an index from before it had something to get wrong.
        self.assertNotEqual(fresh.words, build_index(self.root, self.entries).words)

    def test_a_call_that_loaded_the_scanner_before_an_update_never_takes_the_copy_made_after_it(self) -> None:
        path = Path(self.temporary.name) / "scanner_updated.py"
        updated_text = Path(disclosure.__file__).read_text() + "\nWINDOW += 1\n"
        before = self.scanner_from_before(path, updated_text)
        updated = self.scanner_at(path)
        # A privacy root holds the copy here, so the call that takes none must still leave it out of its sources.
        fresh = build_index(self.root, self.entries, private_roots=[self.local])
        updated.build_index(self.root, self.entries, private_roots=[self.local], cache=self.kept)
        index = before.build_index(self.root, self.entries, private_roots=[self.local], cache=self.kept)
        self.assertEqual((index.words, index.files), (fresh.words, fresh.files))
        self.assertNotEqual(fresh.words, updated.build_index(self.root, self.entries).words)
        # The call from before the update keeps nothing either, so the update still finds its own copy.
        with mock.patch.object(updated, "RawScanner", side_effect=AssertionError("A source was read again.")):
            updated.build_index(self.root, self.entries, private_roots=[self.local], cache=self.kept)

    def test_a_call_that_finds_its_scanner_half_written_still_gets_the_whole_index(self) -> None:
        scanner = self.scanner_from_before(Path(self.temporary.name) / "scanner_half.py", "def half(")
        index = scanner.build_index(self.root, self.entries, cache=self.kept)
        fresh = build_index(self.root, self.entries)
        self.assertEqual((index.words, index.files), (fresh.words, fresh.files))

    def test_calls_that_build_at_once_each_get_the_whole_index(self) -> None:
        fresh = build_index(self.root, self.entries)
        with ThreadPoolExecutor(max_workers=8) as pool:
            built = list(pool.map(lambda _: build_index(self.root, self.entries, cache=self.kept), range(24)))
        for index in built:
            self.assertEqual((index.words, index.files), (fresh.words, fresh.files))
        self.reads_nothing()
        self.assertEqual(list(self.local.iterdir()), [self.kept])


if __name__ == "__main__":
    unittest.main()
