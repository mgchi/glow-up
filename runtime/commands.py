"""The commands that a person or an agent runs."""

import argparse
import contextlib
import fcntl
import json
import os
import re
import select
import stat
import subprocess
import sys
import time
import unicodedata
import zlib
from pathlib import Path

import credentials
from agent_context import VERSION, __doc__ as ABOUT
from context_store import (KEY, PERSONAL, RESERVED, ROOM, SLUG, Line, Problem, Project, Settings, Store, git_store, installed_home, lock,
                           read_settings, save_settings)
from hooks import cli
from operating_config import change, show
from session_text import Notes, parts, scopes, shown

# A model may write another quote or dash than the user typed.
SIGNS = str.maketrans({'‘': "'", '’': "'", '“': '"', '”': '"', '–': '-', '—': '-', '…': '...'})
ITEM = r'\s*(?:[-*+•]|\d{1,3}[.)])\s+'
# What parts one sentence from the next: the sign of an item, a blank line, the end of a line that does not lead on to the next, and the
# end of the sentence itself.
BREAK = re.compile(rf'(?:\A|\n){ITEM}|\n\s*\n|(?<![,;:])\n|(?<=[.!?])\s+|(?<=[。！？])\s*')
LONGEST = 1200
# A line says the same with and without these around it.
ENDS = ' .,;:!?。！？"\'`*_()-'
CLIENTS = {'claude': 'Claude Code', 'codex': 'Codex'}
# After how long a command says that it waits for what is piped in.
INPUT_SECONDS = 5
# Commands of earlier releases. A session that began before an update still knows them.
RETIRED = {
    **dict.fromkeys(('begin', 'finish', 'collect', 'refresh', 'cleanup', 'cooldown'), 'It is not needed any more, and nothing takes its place.'),
    'checkpoint': 'Nothing was saved. Save a line that the user typed with: {cli} remember "<the line, exactly as they typed it>"',
    'review': 'Ask for a second opinion with: {cli} ask claude, codex or both, with the question on standard input.',
    'adviser': 'Models are settings now, such as: {cli} config set ask.codex.model <model>. Try one with: {cli} ask codex "Say hello."',
    'adapter': 'Run the script itself.',
    'migrate': 'Glow Up 0.3.7 was the last release with it.',
}


def level(text: str) -> str:
    return ' '.join(text.translate(SIGNS).split()).casefold()


def sentence(text: str, line: str) -> str:
    """The whole sentence of a text, or the sentences, that a line of it is from."""
    text, words = text.translate(SIGNS), re.sub(f'^{ITEM}', '', line.translate(SIGNS)).split()
    place = re.search(r'\s+'.join(map(re.escape, words)), text, re.IGNORECASE)
    if not place:
        return line
    breaks = [found.span() for found in BREAK.finditer(text)]
    start = max((end for _, end in breaks if end <= place.start()), default=0)
    end = min((start for start, _ in breaks if start >= place.end()), default=len(text))
    return ' '.join(text[start:end].split())


def typed(store: Store, line: str) -> tuple[str, str]:
    """The newest prompt in which the user typed this line, outside quoted and pasted text, and the whole sentence it is from."""
    wanted = level(line)
    for name, text in store.prompts():
        if wanted in level(text):
            return name, sentence(text, line)
    raise Problem(f'The user typed no such line in the last {store.settings.capture_days} days. Pass their own words, exactly as they typed them, '
                  'and put your wording in --as "<the rule in one sentence>". Pasted and quoted text does not count.')


def key_for(text: str, taken: dict[str, Line]) -> str:
    words = re.findall('[a-z0-9]+', unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode().lower().replace("'", ''))
    key = '-'.join(words[:6])[:48].strip('-') or f'line-{zlib.crc32(text.encode()):08x}'
    return next(name for name in (key, *(f'{key}-{number}' for number in range(2, 1000))) if name not in taken)


def slug_for(name: str, settings: Settings) -> str:
    slug = '-'.join(re.findall('[a-z0-9]+', unicodedata.normalize('NFKD', name).encode('ascii', 'ignore').decode().lower()))[:44].strip('-')
    if not SLUG.fullmatch(slug) or slug in RESERVED:
        slug = f'project-{slug}'.strip('-')
    return next(found for found in (slug, *(f'{slug}-{number}' for number in range(2, 1000))) if not settings.project(found))


def as_on_disk(folder: Path) -> Path:
    """A folder's path in the letter case it has there. A Mac also finds one that is typed in another, and a session would not match it."""
    if not hasattr(fcntl, 'F_GETPATH'):
        return folder
    handle = os.open(folder, os.O_RDONLY)
    try:
        return Path(os.fsdecode(fcntl.fcntl(handle, fcntl.F_GETPATH, bytes(1024)).rstrip(b'\0')))
    finally:
        os.close(handle)


def add_project(settings_path: Path, folder: Path, name: str | None = None, advisers: bool | None = None) -> Project:
    """Register a folder, by its repository when it has one, so that each worktree of it counts as the same project."""
    folder = folder.expanduser().resolve()
    if not folder.is_dir():
        raise Problem(f'{folder} is not a folder.')
    folder = as_on_disk(folder)
    store = git_store(folder)
    top = next((place for place in (folder, *folder.parents) if (place / '.git').exists()), folder) if store else folder
    if top in (Path.home().resolve(), Path('/')):
        raise Problem('Register the folder of one project, not your whole home folder.')
    if name is not None and (not SLUG.fullmatch(name) or len(name) > 48 or name in RESERVED):
        raise Problem('Name a project with lowercase words joined by hyphens, such as my-app.')
    with lock(settings_path.parent / 'install.lock'):
        raw = read_settings(settings_path)
        settings = Settings(settings_path, raw)
        known = settings.project_at(folder)
        if known and name not in (None, known.slug):
            raise Problem(f'This folder already belongs to the project {known.slug}. To rename it, run glow-up project remove {known.slug} first.')
        # A worktree has a name of its own, so the repository's main folder gives the project its name.
        name = name or (known.slug if known else slug_for(store.parent.name if store and store.name == '.git' else top.name, settings))
        entries = raw.setdefault('projects', [])
        entry = next((entry for entry in entries if isinstance(entry, dict) and entry.get('slug') == name), None)
        if entry is None:
            entry = {'slug': name}
            entries.append(entry)
        try:
            Project(entry, settings.root)
        except Problem as error:
            raise Problem(f'The project {name} in {settings_path} cannot be used. {error}') from None
        for field, place in (('roots', top), ('common_dirs', store)):
            if place and str(place) not in (known := entry.get(field) or []):
                entry[field] = [*known, str(place)]
        if advisers is not None:
            entry['advisers'] = advisers
        save_settings(settings_path, raw)
    project = Settings(settings_path, raw).project(name)
    project.notes.mkdir(parents=True, exist_ok=True, mode=0o700)
    return project


def remember(settings_path: Path, folder: Path, options: argparse.Namespace) -> None:
    settings = Settings(settings_path)
    store = Store(settings)
    line = ' '.join(options.line.split())
    text = ' '.join((options.wording or line).split())
    if len(line) < 5 or len(text) < 5:
        raise Problem('Save a whole line.')
    if len(text) > LONGEST:
        raise Problem(f'Keep a saved line under {LONGEST:,} characters. Give a shorter form with --as.')
    if credentials.found(line + ' ' + text):
        raise Problem('This line holds a credential, which Glow Up does not keep.')
    if options.key and not KEY.fullmatch(options.key):
        raise Problem('A key is lowercase letters, digits, dots, hyphens and underscores, such as test-command.')
    source, whole = typed(store, line)
    # A wording, and a part of a sentence, can leave out what the user meant, so a session gets their whole sentence too.
    both, left_out = f'{text} (typed: "{whole}")', False
    if level(whole).strip(ENDS) not in level(text):
        left_out = len(both) > LONGEST
        if left_out and not options.wording:
            raise Problem(f'The user typed this in a sentence of {len(whole):,} characters, which is too long to keep whole. Give all that it says in a shorter form with --as.')
        text = text if left_out else both
    project, added = settings.project_at(folder), False
    if not project and not options.everywhere:
        if not git_store(folder.resolve()):
            raise Problem('This folder is no project yet. Add --everywhere to keep the line for every project, or run glow-up project add here first.')
        project, added = add_project(settings_path, folder), True
        settings = Settings(settings_path)
    # An agent can save two lines at once. The second has to see the key that the first one took.
    with lock(store.database.with_name('save.lock')):
        here = {saved.key: saved for saved in store.lines(project.slug)} if project else {}
        personal = {saved.key: saved for saved in store.lines(PERSONAL)}
        same = next((saved for saved in (*personal.values(), *here.values()) if level(saved.text) == level(text)), None)
        # The line that the key names. Where both have one, it is the one of the place that this line goes to.
        old = next((place[options.key] for place in ((personal, here) if options.everywhere else (here, personal)) if options.key in place), None)
        if same and (same.scope == PERSONAL or not options.everywhere):
            print(f'Already saved: {shown(same)[2:]}')
            leaving = {old} - {same, None}
        else:
            scope = PERSONAL if options.everywhere or old and old.scope == PERSONAL else project.slug
            key = options.key or (same.key if same and same.key not in personal else key_for(text, {**personal, **here}))
            # A line that is now kept for every project leaves this one.
            leaving = {old, same} - {None}
            size = [len(shown(saved)) + 1 for saved in (*here.values(), *personal.values())]
            new = sum(size) - sum(len(shown(saved)) + 1 for saved in leaving) + len(text) + len(key) + 6
            if new > max(ROOM, sum(size)):
                raise Problem(f'The saved lines have reached {ROOM:,} characters, and every session starts with them. Replace one with --key, or '
                              'drop one with glow-up forget <key>. glow-up status lists them.')
            store.save(scope, key, text, whole[:2400], source)
            print(f'Saved for {"every project" if scope == PERSONAL else scope}: {text} [{key}]')
            if left_out:
                print('The sentence that it is from is too long to keep with it, so make sure that this wording says all of it.')
            leaving = {saved for saved in leaving if (saved.scope, saved.key) != (scope, key)}
        for saved in leaving:
            store.forget(saved.scope, saved.key)
    if old and old != same:
        print(f'It takes the place of: {old.text}')
    if added:
        print(f'This folder is now the project {project.slug}. Longer notes for it go in {project.notes}/context.md')


def forget(settings_path: Path, folder: Path, options: argparse.Namespace) -> None:
    settings = Settings(settings_path)
    store, key = Store(settings), options.old_key or options.key
    if not key:
        raise Problem('Name the key of the line to drop. glow-up status shows each one in brackets.')
    project = settings.project_at(folder)
    for scope in [options.scope] if options.scope else [PERSONAL] if options.everywhere else reversed(scopes(project)):
        saved = next((line for line in store.lines(scope) if line.key == key), None)
        if saved and store.forget(scope, key):
            print(f'Forgotten: {saved.text}')
            return
    elsewhere = [line.scope for line in store.lines() if line.key == key]
    raise Problem(f'Nothing is saved here under {key}.' + (f' It is saved for {elsewhere[0]}: add --scope {elsewhere[0]}.' if elsewhere else
                                                          ' glow-up status lists the keys.'))


def seen(store: Store, client: str) -> str:
    moment = store.marked(f'seen:{client}')
    if moment:
        return f'{CLIENTS[client]}: last session {time.strftime("%Y-%m-%d %H:%M", time.localtime(moment))}.'
    return f'{CLIENTS[client]}: no session yet.' + (' Approve the Glow Up hooks in /hooks there.' if client == 'codex' else '')


def status(settings_path: Path, folder: Path, everything: bool) -> None:
    settings = Settings(settings_path)
    store, project = Store(settings), settings.project_at(folder)
    lines = store.lines()
    print(version())
    print(f'This folder is the project {project.slug}. Its notes are in {project.notes}' if project else
          'This folder is no project. The first line saved in a Git repository makes it one, and so does glow-up project add.')
    if settings.excludes(folder):
        print('It is listed in orchestration_exclusions, so its sessions get your personal lines and notes only.')
    for client in CLIENTS:
        print(seen(store, client))
    named = [*reversed(scopes(project))] if not everything else sorted({line.scope for line in lines}, key=lambda scope: (scope == PERSONAL, scope))
    for scope in named:
        saved = [line for line in lines if line.scope == scope]
        print(f'\nSaved for {"every project" if scope == PERSONAL else scope}: {len(saved) or "nothing yet"}')
        for line in saved:
            print(shown(line))
    others = {line.scope for line in lines} - set(named)
    if others:
        print(f'\nLines are saved for {len(others)} other project{"s" * (len(others) > 1)} too. glow-up status --all lists them.')
    notes = Notes(settings, project)
    print('\nNotes that a session starts with:' + ('' if notes.texts else ' none yet'))
    for path, _, cut in notes.texts:
        print(f'- {path}' + (' (only a part fits)' if cut else ''))
    if notes.refresh:
        from addons.refresh.refresh_health import report
        print('\n' + report(project.notes / 'local/refresh', notes.refresh))
    for warning in (*settings.warnings, *notes.warnings):
        print(f'\nTo fix: {warning}')


def project_command(settings_path: Path, folder: Path, options: argparse.Namespace) -> None:
    if options.action == 'add':
        # `add <name> <path>` is the form of earlier releases, and a lone word is a name.
        given = [word for word in (options.name, options.path) if word]
        is_path = len(given) == 1 and (re.match(r'[./~]', given[0]) or '/' in given[0])
        name, place = (None if is_path else given[0], given[0] if is_path else '.') if len(given) == 1 else (given or [None, '.'])
        project = add_project(settings_path, folder / Path(place).expanduser(), name, None if options.advisers is None else options.advisers == 'on')
        print(f'{project.slug} is registered. Glow Up loads its saved lines and notes in every session there.')
        print(f'Longer notes go in {project.notes}/context.md')
        from codex_trust import save_trust
        for note in save_trust(installed_home() / '.codex/config.toml', project):
            print(note)
        return
    settings = Settings(settings_path)
    saved = [line.scope for line in Store(settings).lines()]
    if options.action == 'remove':
        project = settings.project(options.name or '') or (None if options.name else settings.project_at(folder))
        if not project:
            raise Problem('Name a registered project. glow-up project list shows them.')
        with lock(settings_path.parent / 'install.lock'):
            raw = read_settings(settings_path)
            raw['projects'] = [entry for entry in raw['projects'] if not (isinstance(entry, dict) and entry.get('slug') == project.slug)]
            save_settings(settings_path, raw)
        print(f'{project.slug} is no longer registered. Its notes stay in {project.notes}')
        if count := saved.count(project.slug):
            print(f'Its {count} saved line{"s" * (count > 1)} stay too, and load again if you add it under this name.')
        return
    for project in settings.projects:
        print(f'{project.slug}: {", ".join(map(str, project.roots)) or "no folder"}. Saved lines: {saved.count(project.slug)}. Notes: {project.notes}')
    if not settings.projects:
        print('No project is registered yet. Run glow-up project add in one.')
    for warning in settings.warnings:
        print(f'To fix: {warning}')


def piped(needed: bool) -> str:
    """What comes on standard input, which an agent's client may leave open without ever writing to it."""
    if sys.stdin is None or sys.stdin.isatty():
        return ''
    # A shell pipes through a pipe or a file, and never through a socket.
    if not needed and not any(kind(os.fstat(sys.stdin.fileno()).st_mode) for kind in (stat.S_ISFIFO, stat.S_ISREG)):
        return ''
    if not select.select([sys.stdin], [], [], INPUT_SECONDS)[0]:
        # A test run in a pipe can take minutes, and a question without it is paid for as well.
        print('Glow Up waits for what is piped in' + ('.' if needed else ', and asks once it is there. To ask without it, add </dev/null.'), file=sys.stderr, flush=True)
    # More than any question may hold.
    return sys.stdin.buffer.read(2_000_000).decode('utf-8', errors='replace')


def ask(settings_path: Path, folder: Path, options: argparse.Namespace) -> int:
    from second_opinion import opinions
    texts = [options.question or '', options.file.expanduser().read_text(encoding='utf-8', errors='replace') if options.file else '']
    texts.append(piped(not ''.join(texts).strip()))
    question = '\n\n'.join(text.strip('\n') for text in texts if text.strip())
    given = {'model': options.model, 'effort': options.effort}
    return 0 if opinions(Settings(settings_path), folder, options.who, question, given, options.timeout, lambda text: print(text, flush=True)) else 1


def installation() -> dict:
    with contextlib.suppress(OSError, ValueError):
        found = json.loads((Path(__file__).resolve().parent / 'installation.json').read_text())
        return found if isinstance(found, dict) else {}
    return {}


def version() -> str:
    revision = str(installation().get('revision') or '')[:7]
    return f'Glow Up {VERSION}' + (f' ({revision})' if revision else '')


def git(place: Path, *words: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(['git', '-C', str(place), *words], capture_output=True, text=True, timeout=300, check=False)


def update() -> int:
    """Bring the clone this copy came from up to date, then install it."""
    source = Path(str(installation().get('source') or ''))
    by_hand = 'You can also update by hand: in your Glow Up clone, run git pull --ff-only, then ./install.'
    if not (source / 'install').is_file():
        raise Problem(f'The clone that Glow Up was installed from is not at {source} any more. Run ./install in the clone, or clone it again:\n'
                      'git clone https://github.com/mgchi/glow-up.git && cd glow-up && ./install')
    pull = git(source, 'pull', '--ff-only', '--quiet')
    if pull.returncode:
        raise Problem(f'Git could not update {source}. It said:\n{pull.stderr.strip()}\n{by_hand}')
    if git(source, 'rev-parse', 'HEAD').stdout.strip() == installation().get('revision') and not git(source, 'status', '--porcelain').stdout.strip():
        print(f'{version()} is the newest release.')
        return 0
    home = installed_home()
    return subprocess.run([str(source / 'install'), *(['--home', str(home)] if home != Path.home() else [])], check=False).returncode


def privacy(settings_path: Path, folder: Path) -> None:
    """The guard's look at what is staged, for a Git hook of your own."""
    from commits import Repository, check_commit
    from guard import Guard, Refusal
    guard = Guard(Settings(settings_path), folder)
    try:
        check_commit(guard, Repository(str(folder)))
    except Refusal as refusal:
        raise Problem(f'Glow Up stopped this commit. {refusal}') from None
    print(guard.unfinished or 'What is staged holds no private passage and no credential.')


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog='glow-up', description=ABOUT)
    root.add_argument('--version', action='version', version=version())
    names = root.add_subparsers(dest='command', required=True, metavar='command')

    def command(name: str, about: str) -> argparse.ArgumentParser:
        found = names.add_parser(name, help=about, description=about)
        found.add_argument('--cwd', type=Path, default=Path.cwd(), help=argparse.SUPPRESS)
        return found

    save = command('remember', 'Save a line you typed, for this project or for all of them.')
    save.add_argument('line', help='The line, exactly as it was typed.')
    save.add_argument('--as', dest='wording', metavar='RULE', help='The rule in one sentence, when the line does not stand alone.')
    save.add_argument('--everywhere', action='store_true', help='Keep it for every project.')
    save.add_argument('--key', help='Replace the saved line with this key.')
    drop = command('forget', 'Drop a saved line.')
    drop.add_argument('key', nargs='?')
    drop.add_argument('--everywhere', action='store_true', help='Drop the one that is kept for every project.')
    drop.add_argument('--scope', help='The project it is saved for, or `personal`.')
    drop.add_argument('--key', dest='old_key', help=argparse.SUPPRESS)
    state = command('status', 'Show what is saved, what a session starts with, and anything to fix.')
    state.add_argument('--all', action='store_true', help='List the lines of every project.')
    for old in ('--brief', '--client'):
        state.add_argument(old, nargs='?', help=argparse.SUPPRESS)
    project = command('project', 'Register a project, remove one, or list them.')
    project.add_argument('action', choices=['add', 'remove', 'list'])
    project.add_argument('name', nargs='?', help='A name such as my-app. By default the folder gives it.')
    project.add_argument('path', nargs='?', help='The folder to add. By default the current one.')
    project.add_argument('--advisers', choices=['on', 'off'], help='Whether the agent asks for a second opinion before a decision that is hard to undo.')
    project.add_argument('--adviser-access', help=argparse.SUPPRESS)
    project.add_argument('--brief', action='store_true', help=argparse.SUPPRESS)
    opinion = command('ask', 'Ask Claude, Codex or both for a second opinion.')
    opinion.add_argument('who', choices=['claude', 'codex', 'both'])
    opinion.add_argument('question', nargs='?', help='The question. What is piped in goes with it.')
    opinion.add_argument('--file', type=Path, help='Read the question from a file.')
    opinion.add_argument('--model')
    opinion.add_argument('--effort', choices=['low', 'medium', 'high', 'xhigh', 'max'])
    opinion.add_argument('--timeout', type=float, help='Seconds to wait for an answer.')
    config = command('config', 'Show or change a setting.')
    config.add_argument('action', choices=['show', 'set', 'reset'])
    config.add_argument('key', nargs='?')
    config.add_argument('value', nargs='?')
    command('update', 'Get the newest release and install it.')
    removal = command('uninstall', 'Show what removing Glow Up would change. Your notes, settings and saved lines stay.')
    removal.add_argument('--apply', action='store_true', help='Remove it.')
    return root


def run(settings_path: Path, words: list[str]) -> int:
    name = words[0] if words else ''
    if name in RETIRED:
        print(f'glow-up {name} left in Glow Up 0.4. {RETIRED[name].format(cli=cli())}')
        return 1 if name in ('checkpoint', 'review') else 0
    if name == 'memory':
        # `memory list` showed what is saved.
        words = ['status', '--all']
    elif name in ('load', 'privacy'):
        extra = argparse.ArgumentParser(prog=f'glow-up {name}')
        extra.add_argument('--cwd', type=Path, default=Path.cwd())
        folder = extra.parse_known_args(words[1:])[0].cwd
        if name == 'privacy':
            privacy(settings_path, folder)
        else:
            settings = Settings(settings_path)
            print('\n\n'.join(part for part in parts(settings, Store(settings), folder, str(cli())) if part))
        return 0
    options = parser().parse_args(words or ['--help'])
    if options.command == 'remember':
        remember(settings_path, options.cwd, options)
    elif options.command == 'forget':
        forget(settings_path, options.cwd, options)
    elif options.command == 'status':
        status(settings_path, options.cwd, options.all)
    elif options.command == 'project':
        project_command(settings_path, options.cwd, options)
    elif options.command == 'ask':
        return ask(settings_path, options.cwd, options)
    elif options.command == 'config':
        print('\n'.join(show(settings_path, options.key) if options.action == 'show' else
                        change(settings_path, options.key, options.value if options.action == 'set' else None, reset=options.action == 'reset')))
    elif options.command == 'update':
        return update()
    else:
        import uninstall_local
        print(uninstall_local.uninstall(installed_home(), apply=options.apply))
    return 0


def main(settings_path: Path, words: list[str]) -> int:
    try:
        return run(settings_path, words)
    except (Problem, OSError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
