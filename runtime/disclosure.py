"""Local exact-match and credential checks for outgoing data."""

import codecs
import contextlib
import hashlib
import os
import re
import stat
import sys
import tempfile
import time
from collections.abc import Iterable
from itertools import accumulate
from pathlib import Path

from pydantic import BaseModel, Field

WINDOW = 24
CHUNK = 65536
MAX_TOKEN = 1024 * 1024
WORDS = re.compile(r"[^\W_]+", re.UNICODE)
WORD_LETTERS = re.compile(r"[^\W_]*", re.UNICODE)
PATTERNS = {
    "provider-token": re.compile(r"\b(?:sk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|xox[baprs]-[A-Za-z0-9-]{20,})\b"),
    "cloud-key": re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    # Each run of blanks and the value are taken whole and never given back, so a long run is read once.
    "credential-assignment": re.compile(r"(?i)\b(?:api[_-]?key|(?:access|auth|refresh)[_-]?token|client[_-]?secret|(?:aws[_-]?)?secret[_-]?(?:access[_-]?)?key|password|passwd)\s*+(?:[\"']\s*+)?[:=]\s*+[\"']?([A-Za-z0-9+/_.=-]{16,}+)(?:[\"'\s,;]|$)"),
    "bearer-token": re.compile(r"(?i)\bBearer\s+[A-Za-z0-9_.~+/=-]{24,}"),
    "authenticated-url": re.compile(r"(?i)\b(?:https?|postgres(?:ql)?|mysql|redis)://[^\s/:]+:[^\s/@]{6,}@"),
    "private-key": re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"),
}


class DisclosureError(ValueError):
    def __init__(self, category: str) -> None:
        self.category = category
        super().__init__(f"Disclosure blocked ({category}).")


def digest_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


# A kept index is good only for the code and the Python that made it, so its key holds both.
# An update can put another file in place while a call loads, so the code this call runs is held beside the file it read.
SOURCE = Path(__file__).read_bytes()
LOADED = sys._getframe().f_code
SCANNER = digest_bytes(SOURCE)


def linked(path: Path) -> bool:
    absolute = path.expanduser().absolute()
    aliases = {Path('/tmp'), Path('/var'), Path('/etc')}
    return any(part.is_symlink() and part not in aliases for part in (absolute, *absolute.parents))


def regular(path: Path) -> None:
    if linked(path):
        raise DisclosureError('linked-file')
    try:
        mode = path.stat().st_mode
    except OSError:
        raise DisclosureError('unreadable-file') from None
    if not stat.S_ISREG(mode):
        raise DisclosureError('nonregular-file')


def file_digest(path: Path) -> str:
    regular(path)
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def fingerprints(tokens: list[str]) -> set[str]:
    folded = [token.casefold() for token in tokens]
    # A run counts from 120 characters. Its length is added up first, so most runs in a file
    # that is not text are never joined or hashed.
    ends = list(accumulate(map(len, folded), initial=0))
    return {digest_bytes(' '.join(folded[offset:offset + WINDOW]).encode())
            for offset in range(len(folded) - WINDOW + 1)
            if ends[offset + WINDOW] - ends[offset] + WINDOW - 1 >= 120}


def secret_matches(text: str) -> set[tuple[str, str]]:
    return {(category, digest_bytes(match.group().encode()))
            for category, pattern in PATTERNS.items() for match in pattern.finditer(text)}


class DisclosureIndex(BaseModel):
    root: Path
    private_roots: list[Path] = Field(default_factory=list)
    source_files: list[Path] = Field(default_factory=list)
    words: set[str] = Field(default_factory=set)
    files: set[str] = Field(default_factory=set)
    private_github_repositories: dict[str, str] = Field(default_factory=dict)

    def scan(self, text: str) -> None:
        scanner = RawScanner(self)
        scanner.feed(text.encode(), final=True)

    def scan_file(self, path: Path) -> None:
        regular(path)
        scanner = RawScanner(self)
        with path.open('rb') as source:
            while chunk := source.read(CHUNK):
                scanner.feed(chunk)
            scanner.feed(b'', final=True)

    def matches(self, data: bytes) -> set[tuple[str, str]]:
        scanner = RawScanner(self, matching=True)
        scanner.feed(data, final=True)
        return scanner.matches


class RawScanner:
    def __init__(self, index: DisclosureIndex, *, collecting: bool = False,
                 matching: bool = False) -> None:
        self.index = index
        self.collecting = collecting
        self.matching = matching
        self.matches: set[tuple[str, str]] = set()
        self.decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
        self.hash = hashlib.sha256()
        self.carry = ''
        self.previous: list[str] = []
        self.secret_tail = ''
        self.done = False
        self.size = 0

    def feed(self, data: bytes, *, final: bool = False) -> None:
        if self.done:
            return
        # Scan in fixed chunks even when the caller supplies one large buffer.
        for offset in range(0, len(data), CHUNK):
            self._feed(data[offset:offset + CHUNK], False)
        if final:
            self._feed(b'', True)

    def _feed(self, data: bytes, final: bool) -> None:
        self.hash.update(data)
        self.size += len(data)
        decoded = self.decoder.decode(data, final=final)
        secret_text = self.secret_tail + decoded
        if self.matching:
            self.matches.update(secret_matches(secret_text))
        elif not self.collecting:
            for category, pattern in PATTERNS.items():
                if pattern.search(secret_text):
                    raise DisclosureError(category)
        self.secret_tail = secret_text[-4096:]
        text = self.carry + decoded
        # The word the text ends in may go on in the next chunk. It is read from the end backwards:
        # a search for it from the front starts over at every letter of a long run.
        unfinished = 0 if final else WORD_LETTERS.match(text[::-1]).end()
        self.carry = text[len(text) - unfinished:]
        if len(self.carry) > MAX_TOKEN:
            raise DisclosureError('scan-limit')
        complete = text[:-len(self.carry)] if self.carry else text
        tokens = self.previous + WORDS.findall(complete)
        found = fingerprints(tokens)
        if self.collecting:
            self.index.words.update(found)
        elif self.matching:
            self.matches.update(('private-context', value) for value in found & self.index.words)
        elif found & self.index.words:
            raise DisclosureError('private-context')
        self.previous = tokens[-(WINDOW - 1):]
        if final:
            self.done = True
            fingerprint = self.hash.hexdigest()
            if self.size and self.collecting:
                self.index.files.add(fingerprint)
            elif self.size and fingerprint in self.index.files:
                if self.matching:
                    self.matches.add(('private-file', fingerprint))
                else:
                    raise DisclosureError('private-file')


class KeptIndex(BaseModel):
    """What an index found, kept for the next call. `key` names the sources it was found in."""
    key: str
    words: set[str]
    files: set[str]


def sources_key(digests: Iterable[str]) -> str:
    return digest_bytes('\n'.join([SCANNER, sys.version, *sorted(digests)]).encode())


def runs_its_file() -> bool:
    """Whether the code this call runs is the code its file makes. A copy is kept under that file's name."""
    try:
        return compile(SOURCE, __file__, 'exec', dont_inherit=True) == LOADED
    except SyntaxError:
        # The file was read while an update was still writing it.
        return False


def half_written(kept: Path) -> list[Path]:
    """Copies of the kept index that a call wrote and never put in place."""
    try:
        return [path for path in kept.parent.iterdir() if path.name.startswith(f'.{kept.name}.')]
    except OSError:
        return []


def read_kept(kept: Path, key: str) -> KeptIndex | None:
    """The kept index, if it is whole and was found in these sources. Anything else is built again."""
    try:
        regular(kept)
        check, _, body = kept.read_bytes().partition(b'\n')
        if check != digest_bytes(body).encode():
            return None
        index = KeptIndex.model_validate_json(body)
    except (OSError, ValueError):
        return None
    return index if index.key == key else None


def keep(kept: Path, index: KeptIndex) -> None:
    body = index.model_dump_json().encode()
    handle, temporary = tempfile.mkstemp(prefix=f'.{kept.name}.', dir=kept.parent)
    try:
        with os.fdopen(handle, 'wb') as target:
            target.write(digest_bytes(body).encode() + b'\n' + body)
        os.replace(temporary, kept)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
    # A call cut off while it writes leaves its copy behind. One a minute old belongs to no call still running.
    for leftover in half_written(kept):
        if time.time() - leftover.stat().st_mtime > 60:
            leftover.unlink()


def build_index(root: Path, memories: Iterable[str] = (), *, source_files: Iterable[Path] = (),
                private_roots: Iterable[Path] = (), context_dirs: Iterable[Path] = (),
                cache: Path | None = None) -> DisclosureIndex:
    """Every check on the sources runs on each call. With `cache`, their words are read again only after a change."""
    if linked(root):
        raise DisclosureError('linked-context')
    index = DisclosureIndex(root=root.expanduser().resolve(), source_files=list(source_files), private_roots=list(private_roots))
    workspaces = root / 'workspaces'
    if linked(workspaces):
        raise DisclosureError('linked-context')
    roots = [root]
    for project in [*sorted(workspaces.glob('*')), *context_dirs]:
        if linked(project):
            raise DisclosureError('linked-context')
        if project.is_dir() and project not in roots:
            roots.append(project)
    files: set[Path] = set()
    for source in index.source_files:
        regular(source)
        files.add(source)
    for private_root in index.private_roots:
        if linked(private_root) or not private_root.is_dir():
            raise DisclosureError('invalid-private-root')
        for path in private_root.rglob('*'):
            if '.git' in path.relative_to(private_root).parts:
                continue
            if linked(path):
                raise DisclosureError('linked-private-source')
            if path.is_file():
                files.add(path)
    for context in roots:
        files.update(context.glob('*.md'))
        for folder in ('projects', 'customers', 'meetings', 'local'):
            directory = context / folder
            if linked(directory):
                raise DisclosureError('linked-context')
            files.update(directory.glob('*.md'))
    entries = [memory.encode() for memory in memories]
    if cache is not None:
        # Read as a source, the kept index would change its own key each time it is kept.
        files -= {cache, *half_written(cache)}
        found = read_kept(cache, sources_key([*(file_digest(path) for path in sorted(files)), *map(digest_bytes, entries)]))
        if found is not None:
            index.words, index.files = found.words, found.files
            return index
    digests = [digest_bytes(entry) for entry in entries]
    for path in sorted(files):
        regular(path)
        scanner = RawScanner(index, collecting=True)
        with path.open('rb') as source:
            while chunk := source.read(CHUNK):
                scanner.feed(chunk)
            scanner.feed(b'', final=True)
        digests.append(scanner.hash.hexdigest())
    for entry in entries:
        RawScanner(index, collecting=True).feed(entry, final=True)
    if cache is not None and runs_its_file():
        # The key is made from the bytes just read, so a note that changed since the look above is kept as read.
        # The index is whole either way: a disk that is full or read-only costs the next call another build.
        with contextlib.suppress(OSError):
            keep(cache, KeptIndex(key=sources_key(digests), words=index.words, files=index.files))
    return index
