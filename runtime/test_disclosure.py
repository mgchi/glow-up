"""Synthetic disclosure checks at streaming boundaries."""

import hashlib
import importlib.util
import os
import random
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from itertools import pairwise
from pathlib import Path
from types import CodeType, ModuleType
from unittest import mock

import disclosure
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
        whole = self.kept.read_bytes()
        rng = random.Random(600)
        damaged = {"empty": b"", "cut short": whole[:len(whole) // 2], "made of something else": b"made-up\n{}",
                   "its first line joined to the rest": whole.replace(b"\n", b" ")}
        for _ in range(40):
            place = rng.randrange(len(whole))
            damaged[f"one bit changed at {place}"] = whole[:place] + bytes([whole[place] ^ 1 << rng.randrange(8)]) + whole[place + 1:]
        for label, data in damaged.items():
            with self.subTest(damage=label):
                self.kept.write_bytes(data)
                self.through_the_copy()
                self.reads_nothing()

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
        without = build_index(self.root, self.entries, private_roots=[self.local])
        # A copy some call is still writing, with words enough to count if it were read as a note.
        (self.local / f".{self.kept.name}.made-up").write_text(self.words())
        first = build_index(self.root, self.entries, private_roots=[self.local], cache=self.kept)
        again = self.reads_nothing(private_roots=[self.local])
        self.assertEqual((first.words, first.files), (without.words, without.files))
        self.assertEqual((again.words, again.files), (without.words, without.files))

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
