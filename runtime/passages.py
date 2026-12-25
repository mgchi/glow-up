"""Finds passages of the private notes in a text, with a small index kept beside the settings."""

import hashlib
import os
import re
import sqlite3
import time
import zlib
from bisect import bisect_left
from collections.abc import Iterator
from itertools import accumulate, batched
from pathlib import Path

from context_store import Settings, Store

# A passage is this many words in a row and at least this long. The index holds every fourth one of a note and a text is
# searched for all of its own, so 27 words copied from a note are always found.
WINDOW, LEAST, STEP = 24, 120, 4
# Chinese and Japanese put no blank between two words, so each of their characters counts as one, and a passage takes 40 of them.
ALONE = '\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff\U00020000-\U0003ffff'
WORDS = re.compile(rf'[{ALONE}]|[^\W_{ALONE}]+')
MARKUP = re.compile(r'</?[a-z][a-z0-9]{0,15}(?:\s[^<>]{0,500})?/?>|&#?\w{2,8};')
LARGEST = 8 * 1024 * 1024
INDEX = 'guard-index.sqlite3'
# What the index holds. Another number makes it anew.
FORMAT = 1
SAVED = 'your saved lines'


def hashes(text: str, step: int = 1) -> Iterator[int]:
    text = text.casefold()
    words = WORDS.findall(MARKUP.sub(' ', text) if '<' in text or '&' in text else text)
    # A letter of Hindi, Thai, Korean or Chinese says as much as three of these, so there a passage may take more words to be long enough.
    ends = list(accumulate((len(word) + 1 if word < '\u0900' else 3 * len(word) for word in words), initial=0))
    for start in range(0, len(words) - WINDOW + 1, step):
        end = start + WINDOW
        if ends[end] - ends[start] <= LEAST:
            if words[start] < '\u0900' or (end := bisect_left(ends, ends[start] + LEAST)) == len(ends):
                continue
        passage = ' '.join(words[start:end]).encode()
        yield int.from_bytes(hashlib.blake2b(passage, digest_size=8).digest(), signed=True)


def text_of(path: Path) -> str:
    """What the start of a file says, which is all of it for nearly every one. Empty for one that is not text."""
    try:
        with path.open('rb') as file:
            data = file.read(LARGEST)
    except OSError:
        return ''
    return '' if b'\0' in data[:8192] else data.decode('utf-8', errors='replace')


def files_in(folder: Path, *, notes_only: bool) -> Iterator[Path]:
    for place, folders, names in os.walk(folder):
        # What Glow Up keeps under `local` holds its own copies of the notes.
        folders[:] = [name for name in folders if not name.startswith('.') and not (notes_only and os.path.basename(place) == 'local')]
        yield from (Path(place, name) for name in names if name.endswith('.md') or not notes_only)


def private_notes(settings: Settings) -> set[Path]:
    found = {file for file in settings.private_files() if file.is_file()}
    for folder in {settings.root, *(project.notes for project in settings.projects)}:
        found.update(files_in(folder, notes_only=True))
    for folder in {folder for project in settings.projects for folder in project.private}:
        found.update(files_in(folder, notes_only=False))
    return found


class Passages:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.file = settings.path.with_name(INDEX)
        self.connection = self.opened()

    def opened(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.file, timeout=2)
        try:
            # A damaged index is made anew, so nothing has to wait for the disk.
            connection.execute('PRAGMA synchronous=OFF')
            if connection.execute('PRAGMA user_version').fetchone()[0] != FORMAT:
                connection.executescript(f'''
                    DROP TABLE IF EXISTS note; DROP TABLE IF EXISTS passage;
                    CREATE TABLE note (id INTEGER PRIMARY KEY, path TEXT UNIQUE, size INTEGER, changed INTEGER);
                    CREATE TABLE passage (hash INTEGER, note INTEGER);
                    CREATE INDEX passage_hash ON passage(hash);
                    CREATE INDEX passage_note ON passage(note);
                    PRAGMA user_version={FORMAT};
                ''')
        except sqlite3.DatabaseError:
            connection.close()
            raise
        return connection

    def update(self, until: float) -> bool:
        """Read the notes that changed. False when time ran out first: the next call goes on from there."""
        known = {path: tuple(state) for path, *state in self.connection.execute('SELECT path, size, changed FROM note')}
        saved = '\n'.join(line.text for line in Store(self.settings).lines())
        current = {SAVED: (len(saved), zlib.crc32(saved.encode()))}
        for file in private_notes(self.settings):
            try:
                state = file.stat()
            except OSError:
                continue
            if state.st_size <= LARGEST:
                current[str(file)] = (state.st_size, state.st_mtime_ns)
        for path in known.keys() - current.keys():
            with self.connection:
                self.drop(path)
        for path, state in current.items():
            if known.get(path) == state:
                continue
            if time.monotonic() > until:
                return False
            values = set(hashes(saved if path == SAVED else text_of(Path(path)), STEP))
            with self.connection:
                self.drop(path)
                number = self.connection.execute('INSERT INTO note (path, size, changed) VALUES (?, ?, ?)', (path, *state)).lastrowid
                self.connection.executemany('INSERT INTO passage VALUES (?, ?)', ((value, number) for value in values))
        return True

    def drop(self, path: str) -> None:
        # By its path, since another call may have read the note again in the meantime.
        self.connection.execute('DELETE FROM passage WHERE note IN (SELECT id FROM note WHERE path=?)', (path,))
        self.connection.execute('DELETE FROM note WHERE path=?', (path,))

    def found(self, text: str) -> dict[int, str]:
        """Each passage of the notes in a text, with the note it is from."""
        matches: dict[int, str] = {}
        for part in batched(set(hashes(text)), 900):
            rows = self.connection.execute('SELECT hash, path FROM passage JOIN note ON note.id=passage.note '
                                           f'WHERE hash IN ({",".join(map(str, part))})')
            matches.update((value, self.name(path)) for value, path in rows)
        return matches

    def name(self, path: str) -> str:
        return path if path == SAVED else os.path.relpath(path, self.settings.root) if Path(path).is_relative_to(self.settings.root) else path
