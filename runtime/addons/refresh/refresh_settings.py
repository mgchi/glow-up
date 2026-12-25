"""The settings of the source refresh and the files of its folder. Standard library only: `glow-up config` reads this too."""

import re
import shlex
import shutil
from pathlib import Path

from context_store import SLUG, Problem

# Each source, with the MCP server it uses unless the settings name another. GitHub is read with `gh`.
SOURCES = {'github': '', 'granola': 'granola', 'linear': 'linear-server', 'notion': 'notion', 'slack': 'slack'}
SERVER = re.compile(r'[A-Za-z0-9_-]{1,80}')
# The default, what is allowed (a pattern, or the lowest and highest number), and the meaning.
OPTIONS = {
    'enabled': (False, None, 'Turn the source refresh on.'),
    'project': ('', SLUG, 'The registered project that gets the digest.'),
    'github_repo': ('', re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+'), 'The owner/repository to read from GitHub.'),
    'github_user': ('', re.compile(r'[A-Za-z0-9-]+'), 'The GitHub user whose work to follow.'),
    'github_inventory_limit': (2000, (1, 10000), 'The most open pull requests to list.'),
    'model': ('sonnet', re.compile(r'[\w./:-]{1,128}'), 'The model for the refresh and its gatherers.'),
    'stale_after_hours': (26.0, (0.01, 8760), 'Hours after the last full success before a session is told.'),
    'bootstrap_days': (14, (1, 365), 'How many days back the first run starts.'),
    'max_window_days': (7, (1, 90), 'The most days one run reads from a source. Under a day more is read with them.'),
    'bootstrap_budget_usd': (40.0, (0.01, 200), 'The most US dollars for each run until one publishes.'),
    'incremental_budget_usd': (10.0, (0.01, 200), 'The most US dollars for each later run.'),
    'bootstrap_timeout': (5400, (1, 14400), 'Seconds for the model in each run until one publishes, and as many again to mend files.'),
    'incremental_timeout': (2400, (1, 14400), 'Seconds for the model in each later run, and as many again to mend files.'),
    'meeting_days': (90, (1, 730), 'Days to keep a meeting note, from the date its name starts with.'),
    'meeting_count': (160, (1, 160), 'The most meeting notes kept.'),
    **{f'sources.{name}.enabled': (True, None, f'Read {name}.') for name in SOURCES},
    **{f'sources.{name}.mcp_server': (server, SERVER, f'The MCP server for {name} in Claude Code.') for name, server in SOURCES.items() if server},
}


TEMPLATES = Path(__file__).resolve().parent / 'templates'
# Where each template goes in the refresh folder. They are the user's to edit from then on.
RESOURCES = {'refresh-prompt.md': 'prompt.md', **{f'gatherer-{name}.md': f'agents/{name}.md' for name in ('common', 'granola', 'linear', 'notion', 'slack')}}


def allowed(value: object, default: object, bounds: object) -> bool:
    """Whether a setting may hold a value: one of its default's type, within its bounds."""
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, str):
        return isinstance(value, str) and bool(bounds.fullmatch(value))
    return type(value) in (int, type(default)) and bounds[0] <= value <= bounds[1]


class RefreshSettings:
    """The `refresh` part of the settings file, with the default of each value that is not set."""

    def __init__(self, **given: object) -> None:
        self.sources: dict = given.get('sources') or {}
        if not isinstance(self.sources, dict) or not all(isinstance(source, dict) for source in self.sources.values()):
            raise Problem('`refresh.sources` must hold an object for each source.')
        for name, (default, bounds, _) in OPTIONS.items():
            holder, key = given, name
            if name.startswith('sources.'):
                _, source, key = name.split('.')
                holder = self.sources.get(source, {})
            value = holder.get(key)
            if value in (None, ''):
                value = default
            elif not allowed(value, default, bounds):
                raise Problem(f'`refresh.{name}` does not hold a value it can have. glow-up config show refresh.{name} says which.')
            if holder is given:
                setattr(self, name, value)
        self.permissions = given.get('permissions')
        self.resource_root = given.get('resource_root')
        servers = list(self.servers().values())
        if len(servers) != len(set(servers)):
            raise Problem('Each source needs an MCP server of its own.')

    def folder(self, home: Path) -> Path:
        return Path(self.resource_root).expanduser() if self.resource_root else home / '.context-refresh'

    def enabled_sources(self) -> set[str]:
        return {name for name in SOURCES if self.sources.get(name, {}).get('enabled', True)}

    def servers(self) -> dict[str, str]:
        return {name: self.sources.get(name, {}).get('mcp_server') or SOURCES[name] for name in sorted(self.enabled_sources() - {'github'})}


def runner(home: Path) -> str:
    """The script that a schedule starts. `uv` gives the job its packages, which nothing else in Glow Up needs."""
    runtime = home / '.local/share/agent-context'
    job = runtime / 'addons/refresh'
    places = [str(home / '.local/bin'), str(home / '.cargo/bin'), '/opt/homebrew/bin', '/usr/local/bin', '/usr/bin', '/bin', '/usr/sbin', '/sbin']
    uv = str(Path(shutil.which('uv') or '/usr/bin/uv').parent)
    words = ['--python', runtime / '.venv/bin/python', '--with-requirements', job / 'requirements.txt', job / 'refresh_context.py',
             '--settings', home / '.config/agent-context/settings.json']
    return ('#!/bin/sh\nset -eu\numask 077\n'
            f'export PATH={":".join(map(shlex.quote, places if uv in places else [*places, uv]))}\n'
            'unset CLAUDECODE CLAUDE_CODE_ENTRYPOINT CLAUDE_CODE_SSE_PORT\n'
            f'exec uv run --quiet --no-project {shlex.join(map(str, words))} "$@"\n')


def resources(home: Path, folder: Path) -> list[tuple[Path, str, int]]:
    """The files the refresh folder lacks, and its script, each with its mode."""
    missing = [(folder / target, (TEMPLATES / source).read_text(), 0o600) for source, target in RESOURCES.items() if not (folder / target).exists()]
    return [*missing, (folder / 'refresh.sh', runner(home), 0o700)]
