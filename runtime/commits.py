"""Checks what a commit would add to a repository and what a push would send from it."""

import os
import re
import subprocess
import tempfile
import threading
from itertools import batched
from pathlib import Path

import credentials
from guard import GIT_SECONDS, MAX_DIFF, MOVES, Guard, Refusal, tokens

# `git replace` can show one object in place of another, and a setting can hand a diff to another program.
READ = ('git', '--no-replace-objects', '-c', 'core.quotePath=false')
DIFF = ('-U0', '--no-color', '--no-ext-diff', '--no-textconv', '--src-prefix=a/', '--dst-prefix=b/')
INIT = re.compile(r'\bgit\b[^\n;|&]*?\sinit\b')
GITHUB = re.compile(r'(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?')


def output(guard: Guard, place: Path, *words: str) -> str:
    """What Git prints, as far as there is time and room for it. Nothing where Git finds no repository."""
    try:
        process = subprocess.Popen([*READ, '-C', str(place), *words], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return ''
    late = threading.Event()
    timer = threading.Timer(GIT_SECONDS, lambda: (late.set(), process.kill()))
    timer.start()
    try:
        data = process.stdout.read(MAX_DIFF + 1)
    finally:
        timer.cancel()
        process.kill()
        process.stdout.close()
        process.wait()
    if late.is_set() or len(data) > MAX_DIFF:
        guard.unfinished = 'This is more than Glow Up can check in time, so its guard read only a part of it.'
    return data[:MAX_DIFF].decode('utf-8', errors='replace')


def changes(diff: str) -> tuple[dict[str, list[str]], list[str]]:
    """The lines each file gains, and every line that a diff takes away."""
    gained: dict[str, list[str]] = {}
    lost: list[str] = []
    name = ''
    for line in diff.split('\n'):
        if line.startswith('+++ '):
            name = line[4:].removeprefix('b/').rstrip()
        elif line.startswith('+'):
            gained.setdefault(name, []).append(line[1:])
        elif line.startswith('-') and not line.startswith('--- '):
            lost.append(line[1:])
    return gained, lost


def fresh(guard: Guard, place: Path, diff: str, mine: bool, more: dict[str, list[str]] | None = None, base: str = 'HEAD') -> dict[object, str]:
    """What a diff adds that must not be there, and that its base does not hold yet. `mine` is a repository of private notes."""
    def matches(text: str) -> dict[object, str]:
        found: dict[object, str] = dict(credentials.found(text))
        if not mine:
            found.update((value, f'a passage from {note}, which is private,') for value, note in guard.passages_in(text).items())
        return found

    gained, lost = changes(diff)
    gained.update(more or {})
    found = matches('\n'.join(line for lines in gained.values() for line in lines))
    if found and lost:
        for value in matches('\n'.join(lost)):
            found.pop(value, None)
    if not found:
        return found
    holders = {name: found.keys() & matches('\n'.join(lines)).keys() for name, lines in gained.items()}
    # Text that another file of the repository holds already is no news either.
    lines = [line.strip() for name, held in holders.items() if held for line in gained[name] if 20 <= len(line.strip()) < 4000][:300]
    lines += [value for value in found if isinstance(value, str) and '\n' not in value]
    if lines:
        for value in matches(output(guard, place, 'grep', '-hIF', *(word for line in lines for word in ('-e', line)), base, '--', ':/')):
            found.pop(value, None)
    return {value: kind + next((f' in {name}' for name, held in holders.items() if name and value in held), '') for value, kind in found.items()}


def repository(guard: Guard, place: Path) -> tuple[str, bool]:
    """The top of the repository a folder is in, and whether it lies in the private folders."""
    top = output(guard, place, 'rev-parse', '--show-toplevel').rstrip('\n')
    return top, bool(top) and guard.private(os.path.realpath(top))


def on_disk(guard: Guard, place: Path, top: str, script: str, *repository: str) -> tuple[str, dict[str, list[str]]]:
    """What a command may stage before it commits: the changes to the files it names, and the new files among them."""
    from passages import text_of
    words = tokens(MOVES.sub(' ', script))
    # A name the shell works out may be any. A letter after `-m` belongs to the message.
    every = bool(re.search(r'[$`]|\{[^{}\s]*(?:,|\.\.)[^{}\s]*\}', script)) or any(re.fullmatch(r'-[^\W\dmFcC]*[aAu]\w*|--all|--update|:.*', word) for word in words)
    # Git stops at a path that lies outside the repository.
    named = [word for word in words if word and word[0] not in '-:' and '\n' not in word
             and (os.path.realpath(place / word) + '/').startswith(os.path.realpath(top) + '/')]
    chosen, base = ([], Path(top)) if every or len(named) > 500 else (['--', *named], place)
    diff = output(guard, base, *repository, 'diff', *DIFF, *chosen)
    new: dict[str, list[str]] = {}
    if words & {'add', 'stage'}:
        forced = chosen and any(re.fullmatch(r'-[a-zA-Z]*f[a-zA-Z]*|--force', word) for word in words)
        room = MAX_DIFF
        for name in output(guard, base, *repository, 'ls-files', '--others', '-z', *([] if forced else ['--exclude-standard']), *chosen).split('\0'):
            path = base / name
            if name and path.is_file() and not path.is_symlink() and room > 0:
                new[name] = [text_of(path)]
                room -= len(new[name][0])
        if room <= 0:
            guard.unfinished = 'These are more new files than Glow Up can check in time, so its guard read only a part of them.'
    return diff, new


def check_commit(guard: Guard, place: Path, script: str) -> None:
    top, mine = repository(guard, place)
    if top:
        found = fresh(guard, place, output(guard, place, 'diff', '--cached', *DIFF), mine)
        if found and output(guard, place, 'rev-parse', '--verify', '--quiet', 'MERGE_HEAD'):
            # What the other side of a merge holds is not new.
            found = {value: kind for value, kind in found.items()
                     if value in fresh(guard, place, output(guard, place, 'diff', '--cached', *DIFF, 'MERGE_HEAD'), mine)}
        if not found and script:
            diff, new = on_disk(guard, place, top, script)
            found = fresh(guard, place, diff, mine, new)
    elif INIT.search(script) and place.is_dir() and not any(place in other.parents for other in guard.places(script)):
        # The call makes the repository first, so a passing one says which files Git would take.
        with tempfile.TemporaryDirectory() as folder:
            output(guard, place, 'init', '--quiet', '--bare', folder)
            _, new = on_disk(guard, place, str(place), script, '--git-dir', folder, '--work-tree', str(place))
        found = fresh(guard, place, '', guard.private(os.path.realpath(place)), new)
    else:
        return
    for kind in found.values():
        raise Refusal(f'The commit would add {kind}. Take it out of the file first.')


def check_push(guard: Guard, place: Path, script: str) -> None:
    """Check the commits that no remote holds yet."""
    top, mine = repository(guard, place)
    if not top:
        return
    words = tokens(MOVES.sub(' ', script))
    if mine:
        check_destination(guard, place, words)
    # A word that names no commit is left out by Git.
    names = {word.removeprefix('+').split(':')[0] for word in words if word and word[0] not in '-:' and not re.search(r'\s', word)}
    every = [option for option, asked in (('--branches', {'--all', '--branches', '--mirror'}), ('--tags', {'--tags', '--mirror'})) if asked & words]
    log = output(guard, place, 'log', '-p', '--cc', *DIFF, '--format=%x00%H%x00%B%x00', '--ignore-missing', *every, *sorted(names - {''}),
                 'HEAD', '--not', '--remotes', '--')
    for commit, message, diff in batched(log.split('\0')[1:], 3):
        (guard.scan_credentials if mine else guard.scan)(message, 'The message of a commit that this push would send')
        for kind in fresh(guard, place, diff, mine, base=f'{commit}^').values():
            raise Refusal(f'A commit that this push would send adds {kind}. Take it out of the commit first.')


def check_destination(guard: Guard, place: Path, words: set[str]) -> None:
    """A repository of private notes may go to a private repository on GitHub, and nowhere else."""
    addresses = {word for word in words if '://' in word or re.match(r'[\w.-]+@[\w.-]+:', word)}
    for remote in output(guard, place, 'remote').split():
        addresses.update(output(guard, place, 'remote', 'get-url', '--push', '--all', remote).split())
    for address in addresses:
        name = GITHUB.fullmatch(address)
        try:
            private = name and subprocess.run(['gh', 'api', '--hostname', 'github.com', f'repos/{name[1]}', '--jq', '.private'],
                                              capture_output=True, text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            private = ''
        if private != 'true':
            raise Refusal('This repository holds private notes, and they may go only to a GitHub repository that `gh` confirms is private.')
