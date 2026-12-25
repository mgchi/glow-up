"""Remove what the installer added. Settings, notes and saved lines stay."""

import contextlib
import json
import shlex
import shutil
import time
import uuid
from pathlib import Path

from context_store import Problem, Settings, atomic_text, lock
from passages import INDEX

CLIENTS = {'claude': '.claude/settings.json', 'codex': '.codex/hooks.json'}
COMMANDS = ('glow-up', 'agent-context')
LEFTOVER = 'agent-context.removing-'


def hook_command(home: Path, client: str) -> str:
    # The earlier name of the command: Codex approves a hook by its exact text, so another one would have to be approved again.
    return f'{shlex.quote(str(home / ".local/bin/agent-context"))} hook --client {client}'


def read_object(path: Path) -> dict:
    """A client's settings. Nothing is guessed: a file that does not read as expected is left to its owner."""
    try:
        text = path.read_text(encoding='utf-8') if path.exists() else ''
        document = json.loads(text) if text.strip() else {}
    except (OSError, ValueError) as error:
        raise Problem(f'{path} cannot be read: {error}') from None
    hooks = document.get('hooks', {}) if isinstance(document, dict) else None
    if not isinstance(hooks, dict) or not all(isinstance(groups, list) and all(isinstance(group, dict) and isinstance(group.get('hooks'), list)
                                                                               for group in groups) for groups in hooks.values()):
        raise Problem(f'The hooks in {path} do not have the form its client writes.')
    return document


def as_text(document: dict) -> str:
    return json.dumps(document, indent=2, ensure_ascii=False) + '\n'


def without_hooks(document: dict, command: str) -> dict:
    """A client's settings without our hooks, and without what held nothing else."""
    hooks = {}
    for event, groups in document.get('hooks', {}).items():
        kept = []
        for group in groups:
            others = [handler for handler in group['hooks'] if not (isinstance(handler, dict) and handler.get('command') == command)]
            if others or not group['hooks']:
                kept.append({**group, 'hooks': others})
        if kept or not groups:
            hooks[event] = kept
    if hooks == document.get('hooks', {}):
        return document
    return {**document, 'hooks': hooks} if hooks else {key: value for key, value in document.items() if key != 'hooks'}


def write_all(writes: list[tuple[Path, str, int]]) -> None:
    """Write every file, or leave each as it was."""
    before = [(path, path.read_text(encoding='utf-8') if path.exists() else None, path.stat().st_mode & 0o777 if path.exists() else 0) for path, _, _ in writes]
    try:
        for path, text, mode in writes:
            atomic_text(path, text, mode)
    except BaseException:
        for path, text, mode in reversed(before):
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True) if text is None else atomic_text(path, text, mode)
        raise


def back_up(home: Path, paths: list[Path]) -> Path:
    """Copy the person's own files before they change. The name of a copy says where it came from."""
    folder = home / '.config/agent-context/backups' / f'{time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())}-{uuid.uuid4().hex[:6]}'
    folder.mkdir(parents=True, mode=0o700)
    for path in paths:
        copy = folder / str(path.relative_to(home) if path.is_relative_to(home) else path).strip('/').replace('/', '__')
        shutil.copyfile(path, copy)
        copy.chmod(0o600)
    return folder


def starts(path: Path, script: Path) -> bool:
    """Whether a launcher is one the installer wrote for this script."""
    return path.is_file() and not path.is_symlink() and shlex.quote(str(script)).encode() in path.read_bytes()[:8192]


def remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        if path.name == 'agent-context':
            # Renamed first, so a deletion that stops partway never blocks a new installation.
            path = path.rename(path.with_name(LEFTOVER + uuid.uuid4().hex[:6]))
        shutil.rmtree(path)


def plan(home: Path) -> tuple[list[tuple[Path, str, int]], list[Path], list[Path]]:
    """The files to edit, the ones to remove and the ones that stay."""
    runtime, config = home / '.local/share/agent-context', home / '.config/agent-context'
    context, refresh = home / 'context', home / '.context-refresh'
    with contextlib.suppress(Problem):
        settings = Settings(config / 'settings.json')
        folder = (settings.raw.get('refresh') or {}).get('resource_root')
        context, refresh = settings.root, Path(folder).expanduser() if folder else refresh
    edits = []
    for client, name in CLIENTS.items():
        document = read_object(home / name)
        cleaned = without_hooks(document, hook_command(home, client))
        if cleaned != document:
            edits.append((home / name, as_text(cleaned), (home / name).stat().st_mode & 0o777))
    launchers = [home / '.local/bin' / name for name in COMMANDS]
    removals = [path for path, script in (*((path, runtime / 'agent_context.py') for path in launchers),
                                          (refresh / 'refresh.sh', runtime / 'addons/refresh/refresh_context.py')) if starts(path, script)]
    removals += [path for path in (config / INDEX, runtime) if path.exists()]
    removals += [path for path in runtime.parent.glob(LEFTOVER + '*') if path.is_dir()]
    return edits, removals, [path for path in (config, context, refresh) if path.exists()]


def uninstall(home: Path, *, apply: bool = False) -> str:
    """Remove Glow Up, or only say what that would change."""
    home = home.expanduser().resolve()
    edits, removals, kept = plan(home)
    if not edits and not removals:
        return 'Glow Up is not installed here. Nothing to remove.'

    def rows(head: str, paths: list[Path]) -> list[str]:
        return [head, *(f'  {path}' for path in paths)] if paths else []

    edited, stays = [path for path, _, _ in edits], rows('These stay, with your settings, notes and saved lines:', kept)
    if not apply:
        return '\n'.join([*rows('Glow Up would remove:', removals), *rows('It would take its hooks out of these files, after a backup:', edited), *stays,
                          'Nothing has changed. To remove Glow Up, run glow-up uninstall --apply'])
    with lock(home / '.config/agent-context/install.lock'):
        backup = back_up(home, edited) if edited else None
        write_all(edits)
        for path in removals:
            remove(path)
    return '\n'.join(['Glow Up is removed. Restart your agent sessions.', *rows('Removed:', removals), *rows(f'Edited, with backups in {backup}:', edited),
                      *stays, *(['Delete them yourself if you no longer want them.'] if stays else [])])
