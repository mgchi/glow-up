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
from collections.abc import Iterable, Iterator
from itertools import accumulate, batched
from pathlib import Path

from pydantic import BaseModel, Field, PrivateAttr

WINDOW = 24
CHUNK = 65536
MAX_TOKEN = 1024 * 1024
WORDS = re.compile(r"[^\W_]+", re.UNICODE)
WORD_LETTERS = re.compile(r"[^\W_]*", re.UNICODE)
# The bytes that are no part of a word wherever they stand: all of ASCII but its letters and digits.
WORDLESS = bytes(byte for byte in range(128) if not chr(byte).isalnum())
# A chunk's first bytes are asked for a letter before the whole of it, in two looks. The first is all a note or a
# chunk of prose costs, and the second reaches past a table's rule or a run of blanks.
FIRST_LOOK, SECOND_LOOK = 64, 4096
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


class Unkept(BaseModel):
    """What keeps an index a call built: where it goes, the sources it was made from, and how long the build took."""
    kept: Path
    signature: str
    key: str
    seconds: float


class DisclosureIndex(BaseModel):
    root: Path
    private_roots: list[Path] = Field(default_factory=list)
    source_files: list[Path] = Field(default_factory=list)
    words: set[str] = Field(default_factory=set)
    files: set[str] = Field(default_factory=set)
    private_github_repositories: dict[str, str] = Field(default_factory=dict)
    # Where this index is kept between calls. No call may name a path in its folder.
    kept: Path | None = None
    _unkept: Unkept | None = PrivateAttr(default=None)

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
        # An index without words has nothing to compare them with, and finding them is most of reading a file.
        if self.collecting or self.index.words:
            self._feed_words(data, decoded, final)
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

    def _feed_words(self, data: bytes, decoded: str, final: bool) -> None:
        # A chunk of marks alone holds no word and ends the one before it, as its first character does. Another guard's
        # kept index is such a file, many times the size of the notes, and the search for words is most of reading it.
        # Nearly every other chunk shows a letter in its first bytes, so only one that shows none there is looked through.
        worded = (data[:FIRST_LOOK].translate(None, WORDLESS) or data[:SECOND_LOOK].translate(None, WORDLESS)
                  or data.translate(None, WORDLESS))
        text = self.carry + (decoded if worded else decoded[:1])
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


class KeptIndex(BaseModel):
    """What an index found, kept for the next call."""
    words: set[str]
    files: set[str]


def sources_key(digests: Iterable[str]) -> str:
    return digest_bytes('\n'.join([SCANNER, sys.version, *sorted(digests)]).encode())


def sources_signature(files: list[Path], entries: list[str]) -> str | None:
    """One value for the size and time of last change of every file, and the entries. None when a file cannot be read."""
    found: list[str] = []
    for path in files:
        try:
            source = path.stat()
        except OSError:
            # The build that follows says what is wrong with it, as it does with no index kept.
            return None
        found.append(f'{source.st_size} {source.st_mtime_ns}')
    # An index holds what the files hold and no name, so a file renamed or moved leaves this value as it was.
    return digest_bytes('\n'.join([SCANNER, sys.version, *sorted(found), *sorted(entries)]).encode())


def runs_its_file() -> bool:
    """Whether the code this call runs is the code its file makes. A copy is taken and kept under that file's name."""
    try:
        return compile(SOURCE, __file__, 'exec', dont_inherit=True) == LOADED
    except SyntaxError:
        # The file was read while an update was still writing it.
        return False


def half_written_name(name: str, kept: Path) -> bool:
    """Whether a name is one `keep` gives a copy before it puts it in place."""
    start = f'.{kept.name}.'
    # mkstemp ends a name in eight of these characters, so a file of the user's is not taken for a copy.
    return name.startswith(start) and re.fullmatch('[a-z0-9_]{8}', name[len(start):]) is not None


def half_written(kept: Path) -> list[Path]:
    """Copies of the kept index that a call wrote and never put in place."""
    try:
        return [path for path in kept.parent.iterdir() if half_written_name(path.name, kept)]
    except OSError:
        return []


def kept_or_half_written(path: Path, kept: Path) -> bool:
    """Whether a source is the kept index or a half-written copy of it, however a privacy root spells their folder."""
    try:
        if path.name == kept.name or half_written_name(path.name, kept):
            return os.path.samestat(path.parent.stat(), kept.parent.stat())
        # A volume that folds case keeps the spelling a name was first given there.
        return path.name.casefold() == kept.name.casefold() and os.path.samefile(path, kept)
    except OSError:
        return False


# To a guard every SHA-256 value is one long word, so a kept index in digits, read as a private file, would add
# an index of its own size. Each digit of its values and each letter of its two field names is written as a mark.
WRITTEN, MARKED = b'0123456789abcdefilorsw', b"!#$%&'()*+-./;<>?@^`|~"
TO_MARKS, FROM_MARKS = bytes.maketrans(WRITTEN, MARKED), bytes.maketrans(MARKED, WRITTEN)


def in_marks(text: str) -> bytes:
    return text.encode().translate(TO_MARKS)


def check_line(head: bytes, body: bytes) -> bytes:
    """The first line of a kept index: a SHA-256 value of the two lines and the index after it, as the file holds them."""
    check = hashlib.sha256(head)
    check.update(body)
    return in_marks(f'{check.hexdigest()}\n')


def kept_for(kept: Path, signature: str) -> bool:
    """Whether the kept index was made from sources of these sizes and times."""
    try:
        regular(kept)
        with kept.open('rb') as source:
            source.readline(100)
            return source.readline(100) == in_marks(f'{signature}\n')
    except (OSError, ValueError):
        return False


def read_kept(kept: Path, signature: str, key: str) -> KeptIndex | None:
    """The kept index, if it is whole and was found in these sources. Anything else is built again."""
    try:
        regular(kept)
        with kept.open('rb') as source:
            check, head = source.readline(100), source.readline(100) + source.readline(100)
            # A copy kept for other sources is turned down here, before the rest of it is read.
            if head != in_marks(f'{signature}\n{key}\n'):
                return None
            body = source.read()
        if check != check_line(head, body):
            return None
        return KeptIndex.model_validate_json(body.translate(FROM_MARKS))
    except (OSError, ValueError):
        return None


def in_parts(index: DisclosureIndex) -> Iterator[bytes]:
    """The two sets of an index as its kept file holds them, a part at a time: a call out of time stops between two."""
    for opening, values in (('{"words":[', index.words), ('],"files":[', index.files)):
        yield in_marks(opening)
        for number, part in enumerate(batched(values, 4096)):
            yield in_marks((',"' if number else '"') + '","'.join(part) + '"')
    yield in_marks(']}')


def keep(kept: Path, signature: str, key: str, index: DisclosureIndex, until: float | None = None) -> None:
    """Put the index in place for the next call. Past `until` the copy is dropped, and the one in place stays."""
    head = in_marks(f'{signature}\n{key}\n')
    handle, temporary = tempfile.mkstemp(prefix=f'.{kept.name}.', dir=kept.parent)
    try:
        with os.fdopen(handle, 'wb') as target:
            check = hashlib.sha256(head)
            # The first line checks all that follows it, so its place is held until the rest is written.
            target.write(in_marks('0' * 64 + '\n') + head)
            for part in in_parts(index):
                if until is not None and time.monotonic() > until:
                    return
                check.update(part)
                target.write(part)
            target.seek(0)
            target.write(in_marks(f'{check.hexdigest()}\n'))
        os.replace(temporary, kept)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


# Keeping an index took a tenth of the time building it did, on 10 and on 40 MB of prose. A call with a limit
# gives it a quarter, and half a second at least, so a slow disk costs that call no more than this.
KEEP_SHARE, KEEP_LEAST = 0.25, 0.5


def keep_built(index: DisclosureIndex, until: float | None = None) -> None:
    """Keep an index a call built, when that ends by `until`. One taken from the copy, or kept already, is left."""
    unkept, index._unkept = index._unkept, None
    if unkept is None:
        return
    by = None if until is None else time.monotonic() + max(KEEP_SHARE * unkept.seconds, KEEP_LEAST)
    # The index is whole either way: a disk that is full or read-only costs the next call another build.
    with contextlib.suppress(OSError):
        # A copy that could not end by the limit is not started: it would be dropped half-written.
        if by is None or by <= until:
            keep(unkept.kept, unkept.signature, unkept.key, index, by)
    # A call cut off while it writes leaves its copy behind. One a minute old belongs to no call still running.
    with contextlib.suppress(OSError):
        for leftover in half_written(unkept.kept):
            if time.time() - leftover.stat().st_mtime > 60:
                leftover.unlink()


def build_index(root: Path, memories: Iterable[str] = (), *, source_files: Iterable[Path] = (),
                private_roots: Iterable[Path] = (), context_dirs: Iterable[Path] = (),
                cache: Path | None = None, keeps: bool = True) -> DisclosureIndex:
    """Every check on the sources runs on each call. With `cache`, their words are read again only after a change.

    With `keeps` off, an index built here is left for the caller to hand to `keep_built`.
    """
    started = time.monotonic()
    if linked(root):
        raise DisclosureError('linked-context')
    index = DisclosureIndex(root=root.expanduser().resolve(), source_files=list(source_files), private_roots=list(private_roots), kept=cache)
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
        for folder in ('projects', 'customers', 'meetings', 'source-updates', 'local'):
            directory = context / folder
            if linked(directory):
                raise DisclosureError('linked-context')
            files.update(directory.glob('*.md'))
    entries = [memory.encode() for memory in memories]
    if cache is not None:
        # Read as a source, the kept index would change its own key each time it is kept.
        files = {path for path in files if not kept_or_half_written(path, cache)}
    # A call that loaded its code before an update runs the old scanner beside the new file. It takes no copy and keeps none.
    kept = cache if cache is not None and runs_its_file() else None
    ordered, digests = sorted(files), [digest_bytes(entry) for entry in entries]
    signature = sources_signature(ordered, digests) if kept is not None else None
    # Sources of other sizes or times made another index, so the build starts without a read of these.
    if signature is not None and kept_for(kept, signature):
        # The same sizes and times prove nothing: the kept index is taken once every source is read and holds the same.
        found = read_kept(kept, signature, sources_key([*map(file_digest, ordered), *digests]))
        if found is not None:
            index.words, index.files = found.words, found.files
            return index
        # Left in place, a copy turned down after that read would cost every later call the same read before its build.
        with contextlib.suppress(OSError):
            kept.unlink()
    for path in ordered:
        regular(path)
        scanner = RawScanner(index, collecting=True)
        with path.open('rb') as source:
            while chunk := source.read(CHUNK):
                scanner.feed(chunk)
            scanner.feed(b'', final=True)
        digests.append(scanner.hash.hexdigest())
    for entry in entries:
        RawScanner(index, collecting=True).feed(entry, final=True)
    if signature is not None:
        # The key is made from the bytes just read, so a note that changed since its size and time were taken is kept as read.
        index._unkept = Unkept(kept=kept, signature=signature, key=sources_key(digests), seconds=time.monotonic() - started)
        if keeps:
            keep_built(index)
    return index
