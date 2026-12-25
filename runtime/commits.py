"""Checks what a commit would add to a repository and what a push would send from it."""

import os
import re
import subprocess
import tempfile
import threading
from itertools import batched
from pathlib import Path

import credentials
from guard import GIT_SECONDS, GIT_START, MAX_DIFF, MOVES, PARTS, RUNS, STEPS, VALUE, GIT, Guard, Refusal, tokens

# `git replace` can show one object in place of another, and a setting can hand a diff to another program.
READ = ('git', '--no-replace-objects', '-c', 'core.quotePath=false')
DIFF = ('-U0', '--no-color', '--no-ext-diff', '--no-textconv', '--src-prefix=a/', '--dst-prefix=b/')
INIT = re.compile(rf'{RUNS}{GIT_START}init\b')
STAGES = re.compile(rf'{RUNS}{GIT_START}(?P<stages>add|stage|commit)(?![\w.-])')
# What `git commit` is told that names no file it takes. `-am` stages too.
SAYS = re.compile(rf'\s(?:-([a-zA-Z]*?)[mFcCt]|--(?:message|file|author|date|trailer|cleanup|reuse-message|reedit-message|fixup|squash|template))[\s=]*{VALUE}')
# A name that the shell or another command works out may be any.
ANY = re.compile(r'[$`]|\{(?=[^{}\s]*+\})(?:\}|[^{}\s]*?(?:,|\.\.))|\b(?:xargs|parallel)\b|--pathspec-from-file')
GITHUB = re.compile(r'(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?')


def output(guard: Guard, place: Path, *words: str, failed: str = '') -> str:
    """What Git prints, as far as there is time and room for it. Nothing where Git finds no repository. `failed` is what to tell then."""
    try:
        process = subprocess.Popen([*READ, '-C', str(place), *words], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return ''
    late = threading.Event()
    timer = threading.Timer(GIT_SECONDS, lambda: (late.set(), process.kill()))
    timer.start()
    try:
        data = process.stdout.read(MAX_DIFF + 1)
        if len(data) <= MAX_DIFF:
            process.wait()
    finally:
        timer.cancel()
        process.kill()
        process.stdout.close()
        process.wait()
    if late.is_set() or len(data) > MAX_DIFF:
        guard.unfinished = 'This is more than Glow Up can check in time, so its guard read only a part of it.'
    elif process.returncode and failed:
        guard.unfinished = failed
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


def fresh(guard: Guard, place: Path, diff: str, mine: bool, more: dict[str, list[str]] | None = None, bases: list[str] | None = None) -> dict[object, str]:
    """What a diff adds that must not be there, and that none of its bases holds yet. `mine` is a repository of private notes."""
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
    if bases is None:
        bases = ['HEAD', *output(guard, place, 'rev-parse', '--verify', '--quiet', 'MERGE_HEAD').split()]
    if lines and bases:
        for value in matches(output(guard, place, 'grep', '-hIF', *(word for line in lines for word in ('-e', line)), *bases, '--', ':/')):
            found.pop(value, None)
    return {value: kind + next((f' in {name}' for name, held in holders.items() if name and value in held), '') for value, kind in found.items()}


def repository(guard: Guard, place: Path) -> tuple[str, bool]:
    """The top of the repository a folder is in, and whether it lies in the private folders."""
    top = output(guard, place, 'rev-parse', '--show-toplevel').rstrip('\n')
    return top, bool(top) and guard.private(os.path.realpath(top))


def staging(script: str) -> list[tuple[str, bool, str]]:
    """Each command of a script that stages files or commits: its name, whether something else works out what it takes, and what comes after
    the name, without a message."""
    found = []
    for step in STEPS.findall(MOVES.sub(' ', script)):
        if match := STAGES.search(step):
            rest = SAYS.sub(lambda said: f' -{said[1]} ' if said[1] else ' ', step[match.end():])
            found.append((match['stages'], bool(ANY.search(match[0] + rest)), rest))
    return found


def chosen(place: Path, top: str, stages: list[tuple[str, bool, str]], all_files: str) -> tuple[Path, list[str]] | None:
    """The files that commands take from the disk, as words for Git, with the folder to name them from. None when they take none. An option
    that matches `all_files` means every one."""
    words = {os.path.expanduser(word) for _, _, rest in stages for word in tokens(rest) if len(word) < 4096}
    # Git stops at a path that lies outside the repository.
    named = [word for word in words if word and word[0] not in '-:' and '\n' not in word
             and (os.path.realpath(place / word) + '/').startswith(os.path.realpath(top) + '/')]
    if len(named) > 500 or any(unknown for _, unknown, _ in stages) or any(re.fullmatch(all_files, word) for word in words):
        return Path(top), []
    return (place, ['--', *named]) if named else None


def on_disk(guard: Guard, place: Path, top: str, script: str, *repository: str) -> tuple[str, dict[str, list[str]]]:
    """What the commands may stage: the changes to the files they name, and the new files that they add."""
    stages = staging(script)
    adds, diff, new, room = [stage for stage in stages if stage[0] != 'commit'], '', {}, MAX_DIFF
    if taken := chosen(place, top, stages, r'-[a-zA-Z]*[aAu][a-zA-Z]*|--all|--update|:.*'):
        diff = output(guard, taken[0], *repository, 'diff', *DIFF, *taken[1])
    if taken := chosen(place, top, adds, r'-[a-zA-Z]*A[a-zA-Z]*|--all|:.*'):
        base, files = taken
        forced = files and any(re.search(r'\s(?:-[a-zA-Z]{0,20}f[a-zA-Z]{0,20}|--force)(?=\s|$)', rest) for _, _, rest in adds)
        for name in output(guard, base, *repository, 'ls-files', '--others', '-z', *([] if forced else ['--exclude-standard']), *files).split('\0'):
            path = base / name
            if name and path.is_file() and not path.is_symlink() and room > 0:
                new[name] = [guard.text_of(str(path))]
                room -= len(new[name][0])
        if room <= 0:
            guard.unfinished = 'These are more new files than Glow Up can check in time, so its guard read only a part of them.'
    return diff, new


def check_commit(guard: Guard, place: Path, script: str) -> None:
    top, mine = repository(guard, place)
    if top:
        found = fresh(guard, place, output(guard, place, 'diff', '--cached', *DIFF), mine)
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
        raise Refusal(f'The commit would add {kind}. Leave that file out of the commit, or take the text out of it first.')


def check_push(guard: Guard, place: Path, script: str) -> None:
    """Check the commits that no remote holds yet."""
    top, mine = repository(guard, place)
    if not top:
        return
    script = MOVES.sub(' ', script)
    words, asked = tokens(script), tokens('\n'.join(part for part in PARTS.findall(script) if GIT.search(part)))
    if mine:
        check_destination(guard, place, words)
    # The call can also go to another branch first. A word such as `@{u}..HEAD` would take commits away.
    known = set(output(guard, place, 'for-each-ref', '--format=%(refname)', 'refs/heads', 'refs/tags').split())
    names = {re.split('[:~^]', word.removeprefix('+'))[0] for word in words}
    sent = {name for name in names if re.fullmatch('[0-9a-f]{7,64}', name)} | known & {start + name for name in names for start in ('', 'refs/', 'refs/heads/', 'refs/tags/')}
    every = [option for option, forms in (('--branches', {'--all', '--branches', '--mirror'}), ('--tags', {'--tags', '--mirror'})) if forms & asked]
    log = output(guard, place, 'log', '-p', '--cc', *DIFF, '--format=%x00%P%x00%B%x00', '--ignore-missing', *every, *sorted(sent), 'HEAD', '--not', '--remotes', '--',
                 failed='Git could not show every commit that this push would send, so the guard of Glow Up did not check them all.' if known else '')
    for parents, message, diff in batched(log.split('\0')[1:], 3):
        (guard.scan_credentials if mine else guard.scan)(message, 'The message of a commit that this push would send')
        # A merge brings nothing new when it keeps the lines of both sides.
        for kind in fresh(guard, place, diff, mine, bases=parents.split()).values():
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
