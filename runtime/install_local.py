"""Put this release in a home folder, and bring what an earlier one left there up to date.

`./install` runs this from the clone. So does `glow-up update`, after it pulled the clone. A second run changes nothing.
"""

import argparse
import compileall
import contextlib
import hashlib
import json
import os
import pwd
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
import tomllib
from pathlib import Path

from addons.refresh.refresh_settings import OPTIONS, RESOURCES, TEMPLATES, RefreshSettings, resources
from agent_context import VERSION
from codex_trust import with_hooks_on
from context_store import Problem, Settings, atomic_text, lock, read_settings
from passages import Passages
from uninstall_local import CLIENTS, COMMANDS, as_text, back_up, hook_command, read_object, remove, starts, write_all

SOURCE = Path(__file__).resolve().parent
EVENTS = ('SessionStart', 'UserPromptSubmit', 'PreToolUse', 'Stop')
# What follows was written by releases before 0.4 and goes with the update.
START, END = '<!-- agent-context-workflow:start -->', '<!-- agent-context-workflow:end -->'
INSTRUCTION_FILES = ('.agents/AGENTS.md', '.codex/AGENTS.md', '.claude/CLAUDE.md')
OLD_SETTINGS = {'packet_chars', 'providers', 'call_timeout', 'idle_timeout', 'provider_wait', 'adviser_wait', 'adviser_concurrency', 'adviser_cooldowns',
                'adviser_test_timeout', 'adviser_test_idle_timeout', 'run_days', 'max_runs', 'max_memory', 'max_capture', 'max_local_bytes',
                'max_database_bytes', 'core_memory_keys', 'lesson_topics', 'instruction_sources', 'local_adapters'}
OLD_PROJECT_FIELDS = {'source_max_age_days', 'knowledge_revision', 'private_github_repository', 'adviser_access', 'collaboration'}
# The first release stored its defaults as if they had been chosen, each model with this effort.
FIRST_MODELS = {'claude-fable-5-1', 'gpt-6-astra'}
NOT_CHOSEN = {'max', 'toolkit-default', '', None}
# How long every earlier release let a decision stand when it was given no day of its own.
HALF_A_YEAR = 180 * 86400
# Every release wrote this into the skill it called `context-workflow`, so one without it is the user's own.
SKILL_MARK = '.config/agent-context/settings.json'
OLD_SKILLS = {'39f9239374fe2c1222eea28237397b25b8cb50dededfbfb5be7ece41474d754d', 'a4d393e2f3117c6efa12b5c449eb604ba83ad7841aa70a0a371ae9f5c299b667',
              '7eaa59d6927b8fec69310df40c10380ed78af43b55c157501ba55709b813ad28', '4831ffef0d9b61957c1824819fece150ff26284a1846d1045e1d2e470491b55f'}
OLD_PROMPT = 'd7957209bf9a464be5333b1e4cca70f8880f8614a327c26705ffb2c6310d2ef8'
OLD_PERSONAL = ('# Personal context\n\nAdd concise, explicit working preferences here. Keep identity, contact details, and sensitive facts local. '
                'Current user instructions take precedence. Store task-specific preferences in the local context store with a stable key and '
                'supporting evidence.\n')
MAINTENANCE = 'local.agent-context-maintenance'
MEMORY_LINE = re.compile(r'^.*<!-- agent-memory:([a-f0-9]{64}) -->[ \t]*\n?', re.MULTILINE)
Write = tuple[Path, str, int]


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def text_in(path: Path) -> str | None:
    """What a file that the user may have written says. Empty when there is none, and None when it is not UTF-8."""
    try:
        return path.read_bytes().decode() if path.is_file() else ''
    except UnicodeDecodeError:
        return None


def new_settings(raw: dict, home: Path) -> dict:
    """The settings with only what the person chose, so that every other value follows the defaults of this and later releases."""
    if not raw:
        return {'context_root': str(home / 'context')}
    old = bool(OLD_SETTINGS & raw.keys())
    new = {key: value for key, value in raw.items() if key not in OLD_SETTINGS}
    if new.get('orchestration_exclusions') == []:
        del new['orchestration_exclusions']
    if new.get('capture_days') == 7:
        del new['capture_days']
    ask = dict(new.get('ask') or {})
    if raw.get('call_timeout', 480) != 480:
        ask['timeout'] = raw['call_timeout']
    for provider in raw.get('providers') or []:
        name, chosen = provider.get('name'), {key: provider[key] for key in ('model', 'effort') if provider.get(key) not in NOT_CHOSEN}
        if chosen.get('model') in FIRST_MODELS and provider.get('effort') == 'max':
            del chosen['model']
        if name in CLIENTS and chosen:
            ask[name] = {**chosen, **ask.get(name, {})}
    if ask:
        new['ask'] = ask
    if isinstance(raw.get('projects'), list):
        new['projects'] = []
        for entry in raw['projects']:
            if old and isinstance(entry, dict):
                # An entry without the field had advisers on.
                entry = {'advisers': True, **entry}
                entry = {key: value for key, value in entry.items() if key not in OLD_PROJECT_FIELDS and value not in (None, [], {}, '', False)}
            new['projects'].append(entry)
    refresh = raw.get('refresh')
    if old and isinstance(refresh, dict):
        refresh = {key: value for key, value in refresh.items() if value not in (None, {}, '') and value != OPTIONS.get(key, (None,))[0]}
        if refresh.get('resource_root') == str(home / '.context-refresh'):
            del refresh['resource_root']
        new['refresh'] = refresh
    if not new.get('refresh', True):
        del new['refresh']
    return new


def with_hooks(document: dict, client: str, command: str) -> dict:
    """A client's settings with our hooks. Codex approves a hook in its place in the list, so one that is there stays where it is."""
    hooks = dict(document.get('hooks', {}))
    for event in EVENTS:
        groups, merged, placed = hooks.get(event, []), [], False
        ours = {'type': 'command', 'command': command, 'timeout': 10}
        if client == 'codex' and event in ('SessionStart', 'UserPromptSubmit'):
            ours['additionalContextLimit'] = 5000
        for group in groups:
            found = [isinstance(handler, dict) and handler.get('command') == command for handler in group['hooks']]
            others = [handler for handler, own in zip(group['hooks'], found) if not own]
            if not any(found):
                merged.append(group)
            elif not placed and (not others or 'matcher' not in group):
                place = found.index(True)
                merged.append({**(group if others else {}), 'hooks': [*others[:place], ours, *others[place:]]})
                placed = True
            elif others:
                merged.append({**group, 'hooks': others})
        if client == 'codex' and event == 'Stop':
            # Nothing is left to do there. Ours goes unless another hook would move up into its place.
            if placed and merged[-1] == {'hooks': [ours]}:
                merged.pop()
            placed = True
        hooks[event] = merged if placed else [*merged, {'hooks': [ours]}]
        if not hooks[event]:
            del hooks[event]
    return {**document, 'hooks': hooks}


def without_section(text: str) -> str | None:
    """An instruction file without the section of earlier releases. None when it cannot be told where that ends."""
    if START not in text and END not in text:
        return text
    found = re.search(rf'(?:\A|(?<=\n))[ \t]*{re.escape(START)}[ \t]*\r?\n(?:(?!<!-- agent-context-workflow:)[\s\S])*?{re.escape(END)}[ \t]*(?:\r?\n|\Z)', text)
    if not found or text.count(START) != 1 or text.count(END) != 1:
        return None
    before, after = text[:found.start()].rstrip(), text[found.end():].lstrip('\r\n')
    return '\n\n'.join(part for part in (before, after.rstrip()) if part) + '\n' if before or after.strip() else ''


def without_prompt(text: str) -> str | None:
    """Conductor's settings without the prompt that the first release added. None when that would change anything else."""
    new = re.sub(rf'(?:\\n|\n)*{re.escape(START)}[\s\S]*?{re.escape(END)}(?:\\n|\n)?', '', text, count=1)
    try:
        before, after = tomllib.loads(text), tomllib.loads(new)
        was, now = before['prompts'].pop('general'), after['prompts'].pop('general')
    except (tomllib.TOMLDecodeError, KeyError, AttributeError):
        return None
    return new if before == after and START not in now and was.replace(now, '', 1).strip().startswith(START) else None


def shipped() -> list[str]:
    """The files of the runtime, with the ones that a program running now loads last at the end."""
    names = [str(path.relative_to(SOURCE)) for path in sorted(SOURCE.rglob('*')) if path.suffix in ('.py', '.md', '.txt') and not path.name.startswith('test_')]
    last = ('context_store.py', 'agent_context.py')
    return [name for name in names if name not in (*last, 'install_local.py')] + list(last)


def stale(runtime: Path, names: list[str]) -> list[Path]:
    """What an earlier release put in the runtime folder and this one does not. Python keeps a compiled copy of each module."""
    held = {runtime / name for name in names}
    found = []
    for place, folders, files in os.walk(runtime):
        folders[:] = [name for name in folders if name != '.venv']
        for file in (Path(place, name) for name in files if name.endswith(('.py', '.pyc', '.md', '.txt'))):
            origin = file.parent.parent / f'{file.name.split(".")[0]}.py' if file.suffix == '.pyc' else file
            if origin not in held:
                found.append(file)
    return sorted(found)


def old_files(home: Path, settings: Settings) -> tuple[list[Write], list[Path], list[str]]:
    """What releases before 0.4 left outside the runtime folder: the edits, the removals and what the person has to know."""
    edits: list[Write] = []
    removals: list[Path] = []
    told: list[str] = []
    files = [home / name for name in INSTRUCTION_FILES]
    for path in dict.fromkeys(file.resolve() for file in files):
        text = text_in(path)
        if text is None and START.encode() not in path.read_bytes():
            continue
        cleaned = None if text is None else without_section(text)
        if cleaned is None:
            told.append(f'Take the old Glow Up section out of {path} yourself: its markers do not stand as they were written.')
        elif cleaned != text:
            # A file that another one links to stays, even when nothing is left in it.
            if cleaned or any(file.is_symlink() and file.resolve() == path for file in files):
                edits.append((path, cleaned, path.stat().st_mode & 0o777))
            else:
                removals.append(path)
    conductor = home / '.conductor/settings.toml'
    text = text_in(conductor) or ''
    if START in text:
        cleaned = without_prompt(text)
        if cleaned is None:
            told.append(f'Take the old Glow Up section out of the general prompt in {conductor} yourself.')
        else:
            edits.append((conductor, cleaned, conductor.stat().st_mode & 0o777))
    for name in ('context-workflow', 'project-context'):
        skill, alias = home / '.claude/skills' / name / 'SKILL.md', home / '.agents/skills' / name
        text = text_in(skill) or ''
        ours = SKILL_MARK in text if name == 'context-workflow' else digest(text.replace(str(settings.root), '{{CONTEXT_ROOT}}')) in OLD_SKILLS
        if ours:
            removals.append(skill)
        elif skill.is_file() and name == 'project-context':
            told.append(f'You changed {skill}, so it stays. It names Glow Up commands that are gone.')
        if alias.is_symlink() and os.readlink(alias) == f'../../.claude/skills/{name}' and (ours or not skill.exists()):
            removals.append(alias)
    personal = settings.root / 'local/personal.md'
    if text_in(personal) == OLD_PERSONAL:
        removals.append(personal)
    config = home / '.config/agent-context'
    removals += [path for path in (config / 'settings.json.index', config / 'settings.json.prompts', config / 'preference-import.json',
                                   home / f'Library/LaunchAgents/{MAINTENANCE}.plist',
                                   *(settings.root / 'local' / name for name in ('maintenance.out', 'maintenance.err', 'cleanup.lock', 'sessions.lock',
                                                                                'provider-claude.lock', 'provider-codex.lock'))) if path.exists()]
    # A session that started before the update may still use its folder.
    removals += [path for path in (settings.root / 'local/runs').glob('run-*') if path.stat().st_mtime < time.time() - 86400]
    return edits, removals, told


def refresh_files(home: Path, settings: Settings) -> tuple[list[Write], list[Path], list[str]]:
    """The folder of the source refresh: complete when that is on or was made one's own, and gone otherwise."""
    given = settings.raw.get('refresh') or {}
    try:
        if not isinstance(given, dict):
            raise Problem(f'`refresh` in {settings.path} must hold an object.')
        config = RefreshSettings(**given)
    except Problem as error:
        return [], [], [str(error)]
    folder = config.folder(home)
    unedited = [folder / target for source, target in RESOURCES.items() if (folder / target).is_file()
                and digest(text_in(folder / target) or '') in (digest((TEMPLATES / source).read_text()), OLD_PROMPT)]
    edited = any((folder / target).is_file() and folder / target not in unedited for target in RESOURCES.values())
    if config.enabled or edited or (folder / 'settings.json').exists():
        return resources(home, folder), [], []
    return [], [*unedited, *([folder / 'refresh.sh'] if (folder / 'refresh.sh').is_file() else [])], []


def rows(database: Path, query: str) -> list[tuple]:
    if not database.exists():
        return []
    with contextlib.closing(sqlite3.connect(database, timeout=10)) as connection:
        return connection.execute(query).fetchall()


def old_rows(database: Path) -> tuple[list[tuple], list[str]]:
    """The decisions that would end by themselves, and the tables that nothing reads any more."""
    tables = {name for name, in rows(database, "SELECT name FROM sqlite_master WHERE type='table'")}
    changed = []
    for scope, key, expires, payload in rows(database, 'SELECT scope, key, expires, payload FROM memory') if 'memory' in tables else []:
        item = json.loads(payload)
        # A decision holds until the user takes it back. One with an earlier day than this was saved for some days only.
        if item['kind'] == 'decision' and expires == item['updated'] + HALF_A_YEAR:
            changed.append((json.dumps({**item, 'expires': 0}, ensure_ascii=False), scope, key))
    return changed, sorted(tables & {'outbox', 'cooldown', 'preference_import'})


def clean_inbox(inbox: Path, database: Path) -> str | None:
    """A project's inbox without the copies of saved decisions that earlier releases wrote in it. None when it holds none."""
    text = text_in(inbox) or ''
    if '<!-- agent-memory:' not in text:
        return None
    saved = {digest(item['scope'] + item['key'] + item['text']) for item in (json.loads(payload) for payload, in rows(database, 'SELECT payload FROM memory'))}
    # A line whose decision has left the store is the only copy of it.
    cleaned = MEMORY_LINE.sub(lambda match: '' if match[1] in saved else match[0], text)
    return cleaned.rstrip() + '\n' if cleaned != text else None


def changed(writes: list[Write]) -> list[Write]:
    return [(path, text, mode) for path, text, mode in writes
            if not path.is_file() or text_in(path) != text or path.stat().st_mode & 0o777 != mode]


def client_files(home: Path) -> tuple[list[Write], list[str]]:
    """The settings of each client with our hooks in them."""
    writes, told = [], []
    for client, name in CLIENTS.items():
        document = read_object(home / name)
        merged = with_hooks(document, client, hook_command(home, client))
        if merged != document:
            writes.append((home / name, as_text(merged), (home / name).stat().st_mode & 0o777 if document else 0o600))
    codex = home / '.codex/config.toml'
    text = text_in(codex)
    new, on = (None, False) if text is None else with_hooks_on(text)
    if new != text:
        writes.append((codex, new, codex.stat().st_mode & 0o777 if text else 0o600))
    if not on:
        told.append(f'Codex runs no hooks yet: set hooks = true under [features] in {codex}.')
    return writes, told


def news() -> str:
    """The changelog entry of this release."""
    entry = re.search(rf'(?ms)^## {re.escape(VERSION)}\b.*?(?=^## |\Z)', (SOURCE.parent / 'CHANGELOG.md').read_text(encoding='utf-8'))
    return entry[0].strip() if entry else ''


def stop_maintenance(home: Path) -> None:
    """End the daily job of earlier releases. Its file is gone by now, and macOS would start it until the next login."""
    if sys.platform == 'darwin' and home == Path(pwd.getpwuid(os.getuid()).pw_dir).resolve():
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(['/bin/launchctl', 'bootout', f'gui/{os.getuid()}/{MAINTENANCE}'], capture_output=True, timeout=10, check=False)


def install(home: Path) -> str:
    home = home.expanduser().resolve()
    runtime, config = home / '.local/share/agent-context', home / '.config/agent-context/settings.json'
    with lock(config.parent / 'install.lock'):
        script, record, finished = runtime / 'agent_context.py', runtime / 'installation.json', {}
        with contextlib.suppress(OSError, ValueError):
            finished = json.loads(record.read_text())
        earlier = re.search(r'^VERSION = "([\d.]+)"$', script.read_text(), re.MULTILINE) if script.is_file() else None
        before = finished.get('version') or (earlier[1] if earlier else '0.1.0' if script.is_file() else '')
        if before == VERSION and 'version' not in finished:
            # This release is in place, and what installed it did not get to its end.
            before = 'an earlier release' if finished else ''
        raw = read_settings(config) if config.exists() else {}
        chosen = new_settings(raw, home)
        settings = Settings(config, chosen)
        names = shipped()

        def git(*words: str) -> str:
            return subprocess.run(['git', '-C', str(SOURCE.parent), *words], capture_output=True, text=True, timeout=30, check=False).stdout.strip()

        manifest = {'version': VERSION, 'revision': git('rev-parse', 'HEAD'), 'source': str(SOURCE.parent), 'source_dirty': bool(git('status', '--porcelain'))}
        # The home folder's own packages and settings of Python stay out, which also makes a start faster.
        launcher = ('#!/bin/sh\nset -eu\numask 077\n'
                    f'exec {shlex.quote(str(runtime / ".venv/bin/python"))} -E -s -S {shlex.quote(str(script))} --settings {shlex.quote(str(config))} "$@"\n')
        # The new modules go in place before the ones that load them, so a hook that runs meanwhile finds a whole release.
        launchers = [home / '.local/bin' / name for name in COMMANDS]
        program = [*((runtime / name, (SOURCE / name).read_text(encoding='utf-8'), 0o600) for name in names), *((path, launcher, 0o700) for path in launchers)]
        own, told = client_files(home)
        edits, removals, more = old_files(home, settings)
        laid, unused, wrong = refresh_files(home, settings)
        database = settings.root / 'local/state.sqlite3'
        entries, tables = old_rows(database)
        if chosen != raw:
            own.append((config, json.dumps(chosen, indent=2, ensure_ascii=False) + '\n', 0o600))
        own += [*edits, *laid]
        inboxes = [inbox for inbox in (project.notes / 'inbox.md' for project in settings.projects) if clean_inbox(inbox, database)]
        program, own = changed(program), changed(own)
        removals = [*stale(runtime, names), *unused, *removals]
        if not program and not own and not removals and not entries and not tables and not inboxes and finished == manifest:
            return 'Already installed. Nothing changed.'

        # Another tool can have a command of the same name.
        others = [path for path, _, _ in program if path in launchers and (path.is_file() or path.is_symlink()) and not starts(path, script)]
        kept = [path for path in (*(path for path, _, _ in own), *inboxes, *others, *(path for path in removals if not path.is_relative_to(runtime))) if path.is_file()]
        backup = back_up(home, kept) if kept or entries or tables else None
        if entries or tables:
            with contextlib.closing(sqlite3.connect(database, timeout=10)) as connection:
                with contextlib.closing(sqlite3.connect(backup / 'state.sqlite3')) as copy:
                    connection.backup(copy)
                (backup / 'state.sqlite3').chmod(0o600)
                # An earlier release still reads the store after this, so it can go first: nothing else has changed if it fails.
                with connection:
                    connection.executemany('UPDATE memory SET expires=0, payload=? WHERE scope=? AND key=?', entries)
                    for table in tables:
                        connection.execute(f'DROP TABLE {table}')
        for path in others:
            # Written through a link, ours would end up in the other tool's folder.
            path.unlink()
        write_all([*program, *own])
        for inbox in inboxes:
            # The refresh job holds this lock while it puts a digest in place, so the inbox is read again under it.
            with lock(inbox.parent / 'local/publish.lock'):
                if text := clean_inbox(inbox, database):
                    atomic_text(inbox, text, inbox.stat().st_mode & 0o777)
        job = home / f'Library/LaunchAgents/{MAINTENANCE}.plist'
        for path in removals:
            try:
                remove(path)
            except OSError as error:
                told.append(f'{path} could not be removed: {error.strerror}.')
        for folder in {path.parent for path in removals} - {job.parent}:
            with contextlib.suppress(OSError):
                while folder != home and not folder.is_symlink():
                    # This fails for a folder that holds something, which ends the way up.
                    folder.rmdir()
                    folder = folder.parent
        if job in removals and not job.exists():
            stop_maintenance(home)
        # Last, because `glow-up update` installs again until this names the newest commit.
        atomic_text(record, json.dumps(manifest, indent=2) + '\n')
    compileall.compile_dir(runtime, quiet=2, rx=re.compile(r'/\.venv/'))
    # The first call that sends something would otherwise wait for this.
    with contextlib.suppress(sqlite3.Error, OSError, Problem):
        Passages(settings).update(time.monotonic() + 60)
    # What the person has to finish by hand is said once, with the update that leaves it.
    told += [*(more if 'version' not in finished else []), *wrong, *settings.warnings]
    if not before:
        # A shell that does not look in this folder needs the whole path.
        command, found = home / '.local/bin/glow-up', shutil.which('glow-up')
        name = 'glow-up' if found and command.samefile(found) else command
        head = (f'Glow Up {VERSION} is installed. Restart your agent sessions, then tell your agent how you like things done.\n'
                f'What you state once, later sessions start with. {name} status shows it.\n'
                'Codex asks you once to approve the hooks: open /hooks there.')
    elif before != VERSION:
        head = f'Glow Up is updated from {before} to {VERSION}. Restart your agent sessions.\n\n{news()}'.rstrip()
    else:
        head = f'Glow Up {VERSION} is installed again. Restart your agent sessions.'
    return '\n\n'.join([head, *(['\n'.join(told)] if told else []), *([f'The files it changed or removed are in {backup}'] if backup else [])])


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--home', type=Path, default=Path.home())
    try:
        print(install(parser.parse_args().home))
    except (Problem, OSError, sqlite3.Error, subprocess.SubprocessError, KeyboardInterrupt) as error:
        print(f'The installation did not finish. {error}\nTo finish it, run ./install in {SOURCE.parent}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
