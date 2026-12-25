"""Checks what a commit would add to a repository and what a push would send from it."""

import os
import re
import subprocess
import tempfile
import threading
from collections import namedtuple
from collections.abc import Sequence
from contextlib import nullcontext
from fnmatch import fnmatch
from functools import reduce
from itertools import islice, product
from pathlib import Path

import credentials
from guard import GIT_SECONDS, MAX_DIFF, Flow, Guard, Refusal, roles
from shell import MARK, Command, Shell, located

# `git replace` can show one object in place of another, and a setting can hand a diff to another program.
READ = ('git', '--no-replace-objects', '-c', 'core.quotePath=false')
DIFF = ('-U0', '--no-color', '--no-ext-diff', '--no-textconv', '--src-prefix=a/', '--dst-prefix=b/')
# What becomes of the values that `git commit` and `git tag` take: a message, a file with one, or neither.
LETTERS = {'m': 'says', 'F': 'goes', 't': 'goes', 'c': 'stays', 'C': 'stays', 'S': '', 'u': ''}
OPTIONS = {'message': 'says', 'trailer': 'says', 'file': 'goes', 'template': 'goes',
           **dict.fromkeys(('author', 'date', 'cleanup', 'reuse-message', 'reedit-message', 'fixup', 'squash', 'pathspec-from-file',
                            'branch', 'config', 'depth', 'filter', 'initial-branch', 'jobs', 'origin', 'reference'), 'stays')}
GOES_ON = {'am', 'cherry-pick', 'merge', 'rebase', 'revert'}
# What may move a branch or a tag before the push that names it.
MOVES = GOES_ON | {'branch', 'checkout', 'fetch', 'pull', 'reset', 'switch', 'tag', 'update-ref'}
GITHUB = re.compile(r'(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?')


# Where Git runs, with the options that name another repository than the one it finds there.
Repository = namedtuple('Repository', 'place options', defaults=[()])
# A Git command of a script, with the repositories it may mean.
Call = namedtuple('Call', 'command verb words repositories unsure')
# What makes a repository, and the letters of its options that take a value.
MAKES, MAKING = {'clone', 'init', 'worktree'}, dict.fromkeys('bBcjou', 'stays')
# What a command takes from the disk: every file or the ones under some paths, new ones too, and the ones that Git ignores.
Stage = namedtuple('Stage', 'every paths adds forced')


def output(guard: Guard, repository: Repository, *words: str, failed: str = '') -> str:
    """What Git prints, as far as there is time and room for it. Nothing where Git finds no repository. `failed` is what to tell then."""
    try:
        process = subprocess.Popen([*READ, '-C', repository.place, *repository.options, *words], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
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


def fresh(guard: Guard, repository: Repository, diff: str, mine: bool, more: dict[str, list[str]] | None = None, bases: Sequence[str] | None = None) -> dict[object, str]:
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
    lines = [line.strip() for name, held in holders.items() if held for line in gained[name] if 20 <= len(line.strip()) < 2000][:200]
    lines += [value for value in found if isinstance(value, str) and '\n' not in value]
    if bases is None:
        bases = ['HEAD', *output(guard, repository, 'rev-parse', '--verify', '--quiet', 'MERGE_HEAD').split()]
    # No argument of a program can hold a NUL.
    if bases and (words := [word for line in lines if '\0' not in line for word in ('-e', line)]):
        for value in matches(output(guard, repository, 'grep', '-hIF', *words, *bases, '--', ':/')):
            found.pop(value, None)
    return {value: kind + next((f' in {name}' for name, held in holders.items() if name and value in held), '') for value, kind in found.items()}


def top_of(guard: Guard, repository: Repository) -> tuple[str, bool, bool]:
    """The top of the repository a folder is in, whether it lies in the private folders, and whether the call makes it first."""
    if repository not in guard.tops:
        ways = [repository.place[:4096], *map(str, Path(repository.place[:4096]).parents)]
        there = next(at for at, way in enumerate(ways) if os.path.isdir(way))
        # The nearest repository counts, whether it is there or the call makes it.
        if new := next((way * (way in guard.made) for way in ways if way in guard.made or os.path.exists(f'{way}/.git')), ''):
            top = new
        elif there:
            # Git runs in a folder that is there. Another program may make the other ones, with a repository in them.
            if not (top := top_of(guard, repository._replace(place=ways[there]))[0]):
                top = new = ways[there - 1]
        else:
            top = output(guard, repository, 'rev-parse', '--show-toplevel').rstrip('\n')
            if not f'{os.path.realpath(ways[0])}/'.casefold().startswith(f'{top}/'.casefold()):
                # A setting puts the files elsewhere, and Git would not find the repository there.
                top = ways[0]
        guard.tops[repository] = guard.tops[repository._replace(place=top)] = top, bool(top) and guard.private(os.path.realpath(top)), bool(new)
    return guard.tops[repository]


def call_of(shell: Shell, command: Command) -> Call | None:
    """What a command asks of Git."""
    words, unsure = command.words, command.unsure
    values = [shell.expand(word)[0] for word in words]
    if command.program == 'gh' and values[:2] == ['repo', 'create'] and '--push' in values:
        source = next((value.partition('=')[2] or after for value, after in zip(values, [*values[1:], '']) if re.match('--source(?:=|$)|-s$', value)), '.')
        return Call(command, 'push', [], [Repository(located(source, folder)) for folder in command.folders], unsure)
    if command.program != 'git' and values[:2] != ['repo', 'clone']:
        return None
    at, moves, named = int(command.program == 'gh'), [], []
    while at < len(values) and values[at][:1] == '-':
        name, equals, value = values[at].partition('=')
        if name[:2] == '-C' and name[2:]:
            name, equals, value = '-C', '=', values[at][2:]
        if name in ('-C', '-c', '--git-dir', '--work-tree', '--namespace', '--config-env') and not equals:
            at += 1
            value = values[at] if at < len(values) else ''
        if name in ('-C', '--git-dir', '--work-tree'):
            if MARK.search(value):
                unsure = True
            elif name == '-C':
                moves.append([value] if equals else shell.expand(words[at]))
            else:
                named.append((name, value))
        at += 1
    # The files that Git is told of are named from there.
    command.folders = [reduce(lambda place, move: located(move, place), way, folder) for folder in command.folders for way in islice(product(*moves), 20)]
    places = [Repository(place, tuple(f'{name}={located(value, place)}' for name, value in named)) for place in command.folders]
    verb, rest = (values[at], words[at + 1:]) if at < len(values) else ('', [])
    if verb in GOES_ON and '--continue' in values:
        verb, rest = 'commit', []
    elif verb in ('lfs', 'subtree') and values[at + 1:at + 2] == ['push']:
        verb = 'push'
    if verb in MAKES:
        # It makes the folder that its second name says, or else the end of an address. `init` takes no address, and no other one a folder that holds
        # files. After a `cd` the shell may also be where it was. That counts only when no folder is still to be made.
        names = [shell.expand(word)[0] for word, role, _ in roles(rest, MAKING, OPTIONS, 'takes') if role == 'takes' and word.value[:1] != '-']
        address, folder, *_ = [*([''] if verb == 'init' else []), *names, '', '']
        made = [located(folder or re.split('[/:]', address.rstrip('/').removesuffix('.git').rstrip('/'))[-1], place) for place in command.folders]
        places = [Repository(place) for place in [place for place in made if not os.path.isdir(place)] or made if verb == 'init' or next(os.walk(place), ('', [], []))[1:] == ([], [])]
    return Call(command, verb, rest, places, unsure)


def stage_of(shell: Shell, call: Call, repository: Repository, top: str) -> Stage:
    commits, paths, flags = call.verb == 'commit', [], set()
    for word, role, flag in roles(call.words, LETTERS if commits else {}, OPTIONS, 'takes'):
        flags.update([flag] if flag[:2] == '--' else flag)
        if role == 'takes' and word.value[:1] != '-':
            paths += shell.expand(word, repository.place)
    # A name that the shell or another command works out may be any.
    unknown = call.command.open or '--pathspec-from-file' in flags or len(paths) > 500 or any(call.unsure or re.search(r'^:|\{.*\.\.', path) or MARK.search(path) for path in paths)
    every = unknown or not paths and bool(flags & ({'a', '--all'} if commits else {'A', 'u', '--all', '--update'}))
    # Git stops at a path that lies outside the repository.
    places = [located(path, repository.place) for path in paths if len(path) < 4096 and '\0' not in path] if not every else []
    inside = [place for place in places if (os.path.realpath(place) + '/').startswith(os.path.realpath(top) + '/')]
    return Stage(every, inside, not commits and not flags & {'u', '--update'}, bool(flags & {'f', '--force'}))


def on_disk(guard: Guard, repository: Repository, shell: Shell, stages: list[Stage]) -> tuple[str, dict[str, list[str]]]:
    """What the commands may stage: the changes to the files they name, and the new files that they add. `repository` is at its top."""
    def paths(taken: list[Stage]) -> list[str]:
        return [] if any(stage.every for stage in taken) else ['--', *dict.fromkeys(path for stage in taken for path in stage.paths)]

    diff, new, room, top = '', {}, MAX_DIFF, os.path.realpath(repository.place) + '/'
    if stages := [stage for stage in stages if stage.every or stage.paths]:
        diff = output(guard, repository, 'diff', *DIFF, *paths(stages))
    for forced in {stage.forced for stage in stages}:
        some = [stage for stage in stages if stage.forced == forced]
        if adds := [stage for stage in some if stage.adds]:
            for name in output(guard, repository, 'ls-files', '--others', '-z', *([] if forced else ['--exclude-standard']), *paths(adds)).split('\0'):
                path = f'{repository.place}/{name}'
                if name and os.path.isfile(path) and not os.path.islink(path) and room > 0:
                    new[name] = [guard.text_of(path)]
                    room -= len(new[name][0])
        # What the call writes to a file before it adds that one.
        made = {os.path.realpath(path).removeprefix(top): writers for path, writers in shell.wrote.items()
                if os.path.realpath(path).startswith(top) and any(
                    stage.every or any(path == taken or path.startswith(f'{taken}/') or fnmatch(path, taken) for taken in stage.paths) for stage in some)}
        ignored = output(guard, repository, 'check-ignore', '--', *made).split('\n') if made and not forced else []
        for name in made.keys() - set(ignored):
            flow = Flow(shell)
            for writer in made[name]:
                flow.take(writer, guard.way_of(writer, 'goes'))
            new[name] = [*new.get(name, []), *(guard.text_of(path) for path in guard.files_of(flow)), ' '.join(flow.texts)]
    if room <= 0:
        guard.unfinished = 'These are more new files than Glow Up can check in time, so its guard read only a part of them.'
    return diff, new


def check_commit(guard: Guard, repository: Repository, shell: Shell | None = None, calls: Sequence[Call] = ()) -> None:
    """Check what is staged, and what the calls to Git would stage first."""
    top, mine, new = top_of(guard, repository)
    found = {} if new else fresh(guard, repository, output(guard, repository, 'diff', '--cached', *DIFF), mine)
    stages = [stage_of(shell, call, place, top) for call in calls for place in call.repositories if top_of(guard, place)[0] == top]
    if not found and stages:
        with tempfile.TemporaryDirectory() if new else nullcontext() as folder:
            if new:
                # The call makes the repository first, so a passing one says which files Git would take.
                output(guard, Repository(folder), 'init', '--quiet', '--bare', folder)
            diff, added = on_disk(guard, Repository(top, (f'--git-dir={folder}', f'--work-tree={top}')) if new else repository, shell, stages)
        found = fresh(guard, repository, diff, mine, added)
    for kind in found.values():
        raise Refusal(f'The commit would add {kind}. Leave that file out, or take the text out of it, in a call of its own. Then commit.')


def check_push(guard: Guard, repository: Repository, shell: Shell, call: Call, calls: Sequence[Call]) -> None:
    """Check the commits that no remote holds yet."""
    _, mine, new = top_of(guard, repository)
    asked = [value for word in call.words for value in shell.expand(word)]
    said = {value for other in calls for word in other.words for value in shell.expand(word)}
    if mine:
        check_destination(guard, repository, said)
    if new or {'--delete', '-d', '--dry-run', '-n'}.intersection(word.value for word in call.words):
        # There is no commit yet, or none goes.
        return
    # No file can hold what parts one commit from the next here, since nobody can know it before.
    part = os.urandom(16).hex()
    refs = output(guard, repository, 'for-each-ref', f'--format={part}%(refname) %(if:equals=tag)%(objecttype)%(then)%(contents)%(end)', 'refs/heads', 'refs/tags')
    known = dict(ref.split(' ', 1) for ref in refs.split(part)[1:])
    # The call can also go to another branch first. A word such as `@{u}..HEAD` would take commits away.
    # A lone colon stands for each branch that both sides have, and a pattern for many.
    names = {value: 'HEAD' if value in (':', '+:') else re.split('[:~^]', value.removeprefix('+'))[0] for value in said}
    refs = {name: {start + name for start in ('', 'refs/', 'refs/heads/', 'refs/tags/')} & known.keys() for name in names.values()}
    named = set().union(*refs.values())
    sent = named | {name for name in refs if re.fullmatch('[0-9a-f]{7,64}', name)}
    # Without a branch or a tag of its own, and with one that the call moves first, the push may send the current branch.
    wanted = [names[value] for value in asked if value[:1] != '-'][1:]
    if not wanted or any(name and not refs[name] for name in wanted) or any(other.verb in MOVES for other in calls):
        sent.add('HEAD')
    flags = {*asked, *('--tags' if 'tags/' in value.split(':')[0] else '--branches' if 'heads/' in value else '--mirror' for value in asked if '*' in value)}
    every = [option for option, forms in (('--branches', {'--all', '--branches', '--mirror'}), ('--tags', {'--tags', '--mirror'})) if forms & flags]
    log = output(guard, repository, 'log', '-p', '--cc', *DIFF, f'--format={part}%P{part}%B{part}', '--ignore-missing', *every, *sorted(sent), '--not', '--remotes', '--',
                 failed='Git could not show every commit that this push would send, so the guard of Glow Up did not check them all.' if known else '').split(part)[1:]
    scan = guard.scan_credentials if mine else guard.scan
    for name in {*named, *(name for name in known if name.startswith('refs/tags/') and flags & {'--tags', '--follow-tags', '--mirror'})}:
        scan(known[name], f'The message of {name}, which this push would send,')
    for parents, message, diff in zip(log[::3], log[1::3], log[2::3]):
        scan(message, 'The message of a commit that this push would send')
        # A merge brings nothing new when it keeps the lines of both sides.
        for kind in fresh(guard, repository, diff, mine, bases=re.findall('[0-9a-f]{40,64}', parents)).values():
            raise Refusal(f'A commit that this push would send adds {kind}. Take it out of the commit first.')


def check_destination(guard: Guard, repository: Repository, words: set[str]) -> None:
    """A repository of private notes may go to a private repository on GitHub, and nowhere else."""
    addresses = {word for word in words if '://' in word or re.match(r'[\w.-]+@[\w.-]+:', word)}
    for remote in output(guard, repository, 'remote').split():
        addresses.update(output(guard, repository, 'remote', 'get-url', '--push', '--all', remote).split())
    for address in addresses:
        name = GITHUB.fullmatch(address)
        try:
            private = name and subprocess.run(['gh', 'api', '--hostname', 'github.com', f'repos/{name[1]}', '--jq', '.private'],
                                              capture_output=True, text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            private = ''
        if private != 'true':
            raise Refusal('This repository holds private notes, and they may go only to a GitHub repository that `gh` confirms is private.')


def check_git(guard: Guard, shell: Shell) -> None:
    """Check each commit and push of a script in the repository it runs in."""
    calls = [call for command in shell.runs if command.program in ('git', 'gh') and (call := call_of(shell, command))]
    guard.made = {made.place for call in calls if call.verb in MAKES for made in call.repositories if not os.path.exists(f'{made.place}/.git')}
    stages, checked = [call for call in calls if call.verb in ('add', 'stage', 'commit')], set()
    for call in calls:
        words = [(word, role, call.command) for word, role, _ in roles(call.words, LETTERS, OPTIONS, 'stays')] if call.verb in ('commit', 'tag') else []
        if any(role in ('says', 'goes') for _, role, _ in words):
            flow = Flow(shell)
            flow.follow(words)
            if any(role == 'goes' and word.value.endswith('-') for word, role, _ in words):
                flow.input(call.command, 'goes')
            guard.check_flow(flow, notes=not all(top_of(guard, repository)[1] for repository in call.repositories))
        # Where there is no repository, Git does nothing.
        for repository in dict.fromkeys(place._replace(place=top) for place in call.repositories if (top := top_of(guard, place)[0])):
            if call.verb == 'commit' and repository not in checked:
                checked.add(repository)
                check_commit(guard, repository, shell, stages)
            elif call.verb == 'push' and (once := (repository, *(word.value for word in call.words))) not in checked:
                checked.add(once)
                check_push(guard, repository, shell, call, calls)
