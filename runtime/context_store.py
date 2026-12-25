"""Settings, projects and saved lines. Every hook loads this, so what takes longer to load waits until it is needed."""

import contextlib
import fcntl
import json
import os
import re
import time
from collections import namedtuple
from collections.abc import Iterator
from pathlib import Path

from credentials import REMOVED, redact

SLUG = re.compile(r'[a-z][a-z0-9]*(?:-[a-z0-9]+)*')
RESERVED = {'personal', 'local', 'workspaces', 'projects', 'customers', 'meetings'}
KEY = re.compile(r'[a-z0-9][a-z0-9_.-]{0,79}')
PERSONAL = 'personal'
# How the name of a kept prompt starts that holds only what the user typed.
TYPED = 'prompt-'
CAPTURE_DAYS = 7
PROMPT_CHARS = 24_000
# What one project and the personal lines may hold together. A session starts with all of it, in two parts that a line does not cross.
ROOM = 14_000

Line = namedtuple('Line', 'scope key kind text said updated expires')


class Problem(ValueError):
    """Something a person can fix. Its text is written for them."""


def installed_home() -> Path:
    """The home folder this copy was installed into, which `./install --home` can set apart from the user's own."""
    here = Path(__file__).resolve().parent
    return here.parents[2] if here.parts[-3:] == ('.local', 'share', 'agent-context') else Path.home()


def atomic_text(path: Path, text: str, mode: int = 0o600) -> None:
    """Put a whole new file in place, so that nothing reads half of one."""
    import tempfile
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle, temporary = tempfile.mkstemp(prefix=f'.{path.name}.', dir=path.parent)
    try:
        with os.fdopen(handle, 'w', encoding='utf-8') as target:
            os.fchmod(target.fileno(), mode)
            target.write(text)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


@contextlib.contextmanager
def lock(path: Path, *, blocking: bool = True, shared: bool = False) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(handle, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | (0 if blocking else fcntl.LOCK_NB))
        yield
    finally:
        os.close(handle)


def git_store(folder: Path) -> Path | None:
    """The Git folder that every worktree of a repository shares. Read from disk, since a hook has no time to start Git."""
    for place in (folder, *folder.parents):
        mark = place / '.git'
        if (mark / 'HEAD').is_file():
            return mark.resolve()
        if mark.is_file():
            own = (place / mark.read_text().removeprefix('gitdir:').strip()).resolve()
            shared = own / 'commondir'
            return (own / shared.read_text().strip()).resolve() if shared.is_file() else own
    return None


def paths(entry: dict, name: str) -> list[Path]:
    found = entry.get(name) or []
    if not isinstance(found, list) or not all(isinstance(value, str) for value in found):
        raise Problem(f'`{name}` must be a list of paths.')
    places = [Path(value).expanduser() for value in found]
    if not all(place.is_absolute() for place in places):
        raise Problem(f'`{name}` must hold full paths.')
    return places


class Project:
    """A registered project: where its code lies, and which notes belong to it."""

    def __init__(self, entry: object, context_root: Path) -> None:
        slug = entry.get('slug') if isinstance(entry, dict) else None
        if not isinstance(slug, str) or not SLUG.fullmatch(slug) or len(slug) > 48 or slug in RESERVED:
            raise Problem('Its `slug` must be lowercase words joined by hyphens, such as `my-app`.')
        self.slug = slug
        self.roots, self.common_dirs = paths(entry, 'roots'), paths(entry, 'common_dirs')
        # The files a session starts with beside the project's own, and the ones it only names.
        self.sources = paths(entry, 'context_sources')
        self.topics, self.topic_dirs = paths(entry, 'topic_sources'), paths(entry, 'topic_dirs')
        # Folders the guard also takes for private.
        self.private = paths(entry, 'privacy_roots')
        chosen = entry.get('context_dir')
        self.notes = Path(chosen).expanduser() if isinstance(chosen, str) and chosen else context_root / 'workspaces' / slug
        if not self.notes.is_absolute():
            raise Problem('`context_dir` must be a full path.')
        self.advisers = entry.get('advisers') is True
        self.overrides = entry.get('adviser_overrides') or {}

    def named_files(self) -> list[Path]:
        return [*self.topics, *(file for folder in self.topic_dirs for file in sorted(folder.glob('*.md')))]


class Settings:
    """The settings file. An entry that cannot be used is left out and named in `warnings`, so it never stops a session."""

    def __init__(self, path: Path, raw: dict | None = None) -> None:
        self.path = path
        self.raw = raw = read_settings(path) if raw is None else raw
        root = raw.get('context_root')
        if not isinstance(root, str) or not Path(root).expanduser().is_absolute():
            raise Problem(f'`context_root` in {path} must be a full path.')
        self.root = Path(root).expanduser().resolve()
        if self.root in (Path.home().resolve(), Path('/')):
            raise Problem(f'`context_root` in {path} must be a folder of its own, such as ~/context.')
        self.warnings: list[str] = []
        self.projects: list[Project] = []
        entries = raw.get('projects')
        for entry in entries if isinstance(entries, list) else []:
            try:
                project = Project(entry, self.root)
                if self.project(project.slug):
                    raise Problem('Another project has this name.')
                self.projects.append(project)
            except Problem as error:
                name = entry.get('slug') if isinstance(entry, dict) else entry
                self.warnings.append(f'The project {name} in {path} is left out. {error}')
        try:
            self.excluded = paths(raw, 'orchestration_exclusions')
        except Problem as error:
            self.excluded = []
            self.warnings.append(f'{error} No folder is left out of Glow Up.')
        days = raw.get('capture_days', CAPTURE_DAYS)
        self.capture_days = days if type(days) is int and 1 <= days <= 30 else CAPTURE_DAYS

    def project(self, slug: str) -> Project | None:
        return next((project for project in self.projects if project.slug == slug), None)

    def project_at(self, folder: Path) -> Project | None:
        """The project a folder belongs to: by its repository, then by the registered folder around it, then by its notes."""
        here = folder.resolve()
        store = git_store(here)
        if store:
            for project in self.projects:
                if any(common.resolve() == store for common in project.common_dirs):
                    return project
        around = [(len(place.parts), number) for number, project in enumerate(self.projects)
                  for place in (root.resolve() for root in project.roots)
                  if here.is_relative_to(place) and git_store(place) == store]
        if around:
            return self.projects[max(around)[1]]
        return next((project for project in self.projects if here.is_relative_to(project.notes.resolve())), None)

    def excludes(self, folder: Path) -> bool:
        """Whether a repository runs a workflow of its own. It is listed by its Git folder."""
        here = folder.resolve()
        store = git_store(here)
        return any(here.is_relative_to(place) or store == place for place in (listed.resolve() for listed in self.excluded))

    def private_folders(self) -> list[Path]:
        return [self.root, *(place for project in self.projects for place in (project.notes, *project.private))]

    def private_files(self) -> list[Path]:
        """The files outside the private folders that a session loads or names."""
        return [place for project in self.projects for place in (*project.sources, *project.named_files())]


def read_settings(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        raise Problem(f'{path} is missing. Run ./install in your Glow Up clone.') from None
    except (OSError, ValueError) as error:
        raise Problem(f'{path} cannot be read: {error}') from None
    if not isinstance(raw, dict):
        raise Problem(f'{path} must hold a JSON object.')
    return raw


def save_settings(path: Path, raw: dict) -> None:
    Settings(path, raw)
    atomic_text(path, json.dumps(raw, indent=2, ensure_ascii=False) + '\n')


class Store:
    """The saved lines, and the prompts of the last days that a new line is checked against."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.database = settings.root / 'local/state.sqlite3'
        self.database.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.connection() as connection:
            connection.executescript('''
                CREATE TABLE IF NOT EXISTS memory (key TEXT NOT NULL, scope TEXT NOT NULL, updated REAL NOT NULL,
                    expires REAL NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(scope, key));
                CREATE TABLE IF NOT EXISTS capture (run_id TEXT PRIMARY KEY, created REAL NOT NULL, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS session (key TEXT PRIMARY KEY, updated REAL NOT NULL, payload TEXT NOT NULL);
            ''')

    @contextlib.contextmanager
    def connection(self) -> Iterator:
        import sqlite3
        try:
            connection = sqlite3.connect(self.database, timeout=5)
        except sqlite3.OperationalError as error:
            raise Problem(self.unwritable(error)) from None
        try:
            connection.execute('PRAGMA secure_delete=ON')
            with connection:
                yield connection
        except sqlite3.OperationalError as error:
            raise Problem(self.unwritable(error)) from None
        except sqlite3.DatabaseError as error:
            raise Problem(f'{self.database} cannot be used: {error}. Move it out of the way, and Glow Up starts a new one. '
                          f'Copies from updates are in {self.settings.path.parent}/backups') from None
        finally:
            connection.close()

    def unwritable(self, error: Exception) -> str:
        return (f'{self.database} cannot be used: {error}. If this runs in a sandbox, run the same command '
                'with permission to write there.')

    def lines(self, *scopes: str) -> list[Line]:
        """The saved lines of these scopes, or of all of them, oldest first."""
        with self.connection() as connection:
            rows = connection.execute('SELECT payload, expires FROM memory WHERE expires=0 OR expires>? ORDER BY updated, key',
                                      (time.time(),)).fetchall()
        found = []
        for payload, expires in rows:
            item = json.loads(payload)
            if not scopes or item['scope'] in scopes:
                found.append(Line(item['scope'], item['key'], item['kind'], item['text'], item['evidence'], item['updated'], expires))
        return found

    def save(self, scope: str, key: str, text: str, said: str, source: str) -> None:
        now = time.time()
        # The fields of earlier releases, so that one of them can still read the store.
        payload = {'key': key, 'kind': 'preference', 'scope': scope, 'text': text, 'evidence': said, 'source': f'session:{source}',
                   'run_id': source, 'updated': now, 'expires': 0, 'review_after': 0}
        with self.connection() as connection:
            connection.execute('DELETE FROM memory WHERE expires>0 AND expires<=?', (now,))
            connection.execute('INSERT OR REPLACE INTO memory VALUES (?, ?, ?, 0, ?)', (key, scope, now, json.dumps(payload, ensure_ascii=False)))

    def forget(self, scope: str, key: str) -> bool:
        with self.connection() as connection:
            return connection.execute('DELETE FROM memory WHERE scope=? AND key=?', (scope, key)).rowcount > 0

    def record_prompt(self, prompt: str) -> None:
        """Keep what the user typed of a prompt."""
        from typed_text import direct_user_text
        text = redact(direct_user_text(prompt, complete=True)).strip()
        if not text:
            return
        if len(text) > PROMPT_CHARS:
            # A rule stands before or after a long log.
            text = f'{text[:PROMPT_CHARS // 2]}\n\n{text[-PROMPT_CHARS // 2:]}'
        now, name = time.time(), f'{TYPED}{os.urandom(12).hex()}'
        payload = {'run_id': name, 'prompt': text, 'scope': PERSONAL, 'final': '', 'created': now, 'preference_import': False}
        with self.connection() as connection:
            connection.execute('INSERT INTO capture VALUES (?, ?, ?)', (name, now, json.dumps(payload, ensure_ascii=False)))
            connection.execute('DELETE FROM capture WHERE created<?', (now - self.settings.capture_days * 86400,))

    def prompts(self) -> list[tuple[str, str]]:
        """What the user typed in the last days, newest first, each with the name of its prompt."""
        from typed_text import direct_user_text
        with self.connection() as connection:
            rows = connection.execute('SELECT run_id, payload FROM capture WHERE created>=? ORDER BY created DESC',
                                      (time.time() - self.settings.capture_days * 86400,)).fetchall()
        found = []
        for name, payload in rows:
            text = json.loads(payload)['prompt']
            if not name.startswith(TYPED):
                # Earlier releases kept the whole prompt. The end of a quoted text may be in what they cut off or took out.
                text = direct_user_text(text, complete=len(text) < PROMPT_CHARS and REMOVED not in text)
            found.append((name, text))
        return found

    def mark(self, key: str) -> None:
        now = time.time()
        with self.connection() as connection:
            connection.execute('INSERT OR REPLACE INTO session VALUES (?, ?, ?)', (key, now, '{}'))
            connection.execute("DELETE FROM session WHERE updated<? AND key NOT LIKE 'seen:%'", (now - 14 * 86400,))

    def take_mark(self, key: str) -> bool:
        with self.connection() as connection:
            return connection.execute('DELETE FROM session WHERE key=?', (key,)).rowcount > 0

    def marked(self, key: str) -> float:
        with self.connection() as connection:
            row = connection.execute('SELECT updated FROM session WHERE key=?', (key,)).fetchone()
        return row[0] if row else 0
