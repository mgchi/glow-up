"""What the tests share: a throwaway home with one registered project, and Glow Up's commands and hooks run in it."""

import contextlib
import io
import json
import math
import os
import subprocess
import tempfile
import time
import unittest
import warnings
from collections.abc import Callable
from functools import cache
from pathlib import Path
from unittest.mock import patch

import commands
import hooks
from context_store import Settings, Store

# 40 words in a row, which is more than the 24 that count as a passage of a note.
PASSAGE = ' '.join(f'madeup{number:03d}' for number in range(40))
# Built from parts, so that no scanner takes this file for one that holds a credential.
TOKEN = 'ghp' + '_' + 'a1B2c3D4e5' * 4


def git(place: Path, *words: object) -> str:
    done = subprocess.run(['git', '-C', str(place), *map(str, words)], capture_output=True, text=True, check=False)
    if done.returncode:
        raise AssertionError(f'git {words}: {done.stderr}')
    return done.stdout.strip()


def seconds(run: Callable[[], object]) -> float:
    """The processor time that a call takes."""
    started = time.process_time()
    run()
    return time.process_time() - started


@cache
def pace() -> float:
    """How many times as long as a usual computer this one needs for the same work."""
    return max(1, seconds(lambda: sum(number * number for number in range(1_000_000))) / 0.05)


def quickest(run: Callable[[], object], enough: float = 1) -> float:
    """The processor time that a call takes, in seconds of a usual computer. The best of a few turns counts, since a busy one only adds to it."""
    best = math.inf
    for _ in range(5):
        best = min(best, seconds(run) / pace())
        if best < enough:
            break
    return best


class Sandbox(unittest.TestCase):
    def setUp(self) -> None:
        # The guard leaves its index open, because its process ends with the call.
        warnings.filterwarnings('ignore', 'unclosed database', ResourceWarning)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve() / 'home'
        self.home.mkdir()
        clean = {name: value for name, value in os.environ.items() if not name.startswith(('GIT_', 'CONDUCTOR_', 'AGENT_CONTEXT_', 'CLAUDE'))}
        me = {f'GIT_{role}_{field}': value for role in ('AUTHOR', 'COMMITTER') for field, value in (('NAME', 'Sam'), ('EMAIL', 'sam@example.invalid'))}
        environment = patch.dict(os.environ, {**clean, **me, 'HOME': str(self.home), 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_CONFIG_SYSTEM': '/dev/null',
                                              'PYTHON_COLORS': '0'}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.context = self.home / 'context'
        self.app = self.home / 'code/my-app'
        self.app.mkdir(parents=True)
        git(self.app, 'init', '-q', '-b', 'main')
        self.settings_path = self.home / '.config/agent-context/settings.json'
        self.notes = self.context / 'workspaces/my-app'
        self.configure()

    def configure(self, *more: object, project: dict | None = None, **settings: object) -> None:
        """Write the settings: the project `my-app` with these fields, any more projects, and these settings."""
        self.write(self.settings_path, json.dumps({'context_root': str(self.context), 'projects': [
            {'slug': 'my-app', 'roots': [str(self.app)], 'common_dirs': [str(self.app / '.git')], **(project or {})}, *more], **settings}))

    def write(self, path: Path, text: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def repository(self, name: str) -> Path:
        place = self.home / 'code' / name
        place.mkdir(parents=True)
        git(place, 'init', '-q', '-b', 'main')
        return place

    @property
    def store(self) -> Store:
        return Store(Settings(self.settings_path))

    def saved(self, *scopes: str) -> list[tuple[str, str, str]]:
        return [(line.scope, line.key, line.text) for line in self.store.lines(*scopes)]

    def glow_up(self, *words: object, cwd: Path | None = None, status: int = 0) -> str:
        """What a command prints. Fails unless it ends with this status."""
        with contextlib.chdir(cwd or self.app), contextlib.redirect_stdout(io.StringIO()) as said, contextlib.redirect_stderr(said):
            ended = commands.main(self.settings_path, [str(word) for word in words])
        self.assertEqual(ended, status, said.getvalue())
        return said.getvalue()

    def hook(self, name: str, client: str = 'claude', **event: object) -> dict:
        """What a hook answers. Nothing is an empty answer."""
        event = {'hook_event_name': name, 'session_id': 'session-1', 'cwd': str(self.app), **event}
        return hooks.answer(self.settings_path, client, event, time.monotonic()) or {}

    def types(self, prompt: str, **event: object) -> dict:
        return self.hook('UserPromptSubmit', prompt=prompt, **event)

    def starts_with(self, **event: object) -> str:
        """All that a new session gets: with its start, and with its first prompt."""
        event = {'session_id': 'session-new', **event}
        first = self.hook('SessionStart', source='startup', **event)
        second = self.types('Rename a function.', **event)
        return '\n'.join(answer.get('hookSpecificOutput', {}).get('additionalContext', '') for answer in (first, second))
