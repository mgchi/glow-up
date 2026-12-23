"""Best-effort disclosure checks at the supported clients' tool boundary."""

import base64
import binascii
import functools
import html
import json
import os
import re
import shlex
import stat
import subprocess
import tempfile
import time
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import NamedTuple
from urllib.parse import unquote

from pydantic import JsonValue

from disclosure import DisclosureError, DisclosureIndex, RawScanner, linked
from shell_reader import CHANGES_FOLDER, UNKNOWN_FOLDER, Command, Placed, beside, came_by, entered, in_order, read_script

MAX_BLOB = 8 * 1024 * 1024
MAX_HEAD_BYTES = 32 * 1024 * 1024
HEAD_SCAN_SECONDS = 4.0
PATHS = re.compile(r"(?:^|[\s\"'=(@])((?:/|~/|\./|\.\./)[^\s\"'<>;|)&]+)")
PATCH_PATH = re.compile(r"^\*\*\* (?:Add|Update|Delete|Move to) File: (.+)$|^\*\*\* Move to: (.+)$", re.MULTILINE)


# The form of a commit or push whose repository the guard can find and that takes only what is staged.
# It still checks what is staged there.
GIT_FORM = ' To commit or push, run git alone as one command: git -C <repository> commit -F <message file>.'


OPENS = ' To open a private file, use the read tool, or cat, grep, head, tail, ls, wc or sed -n in a call that does nothing else.'
TIME_LIMIT = ' The check ran out of time. Name fewer or smaller files in the call, or commit fewer files at a time.'
# A link a call names is followed, so only the sources of the index are refused for one.
LINKED = (' A file or folder of the private context is a symlink, which stops every call. Put the file or folder itself in its place.'
          ' To find it, run find <folder> -type l in a terminal, on your context folder and on each privacy root.')
SETTINGS = ' If every call is refused, run glow-up status and glow-up privacy in a terminal. Between them they show what is wrong.'


def denial(category: str) -> str:
    safe = re.sub(r'[^a-z0-9-]', '-', category.lower())[:64]
    # Git reads nothing staged where there is no repository yet.
    if safe in {'ambiguous-git-directory', 'ambiguous-git-command', 'git-scan-failed'} or safe.startswith('unstaged-'):
        hint = GIT_FORM
    elif safe == 'private-path-egress':
        hint = OPENS
    elif safe == 'guard-time-limit':
        hint = TIME_LIMIT
    elif safe.startswith('linked-'):
        hint = LINKED
    elif safe == 'hook-validation':
        hint = SETTINGS
    else:
        hint = ''
    return json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse',
        'permissionDecision': 'deny',
        'permissionDecisionReason': f'Local disclosure guard blocked this operation ({safe}).{hint}'}})


# The command's name, then the earlier name that hooks and folders keep.
COMMANDS = ('glow-up', 'agent-context')


def installed_home() -> Path:
    """The home folder this runtime was installed into, which `./install --home` can set apart from the user's own."""
    runtime = Path(__file__).resolve().parent
    if runtime.parts[-3:] == ('.local', 'share', 'agent-context'):
        return runtime.parents[2]
    return Path.home()


def installed_bin() -> Path:
    return installed_home() / '.local/bin'


def installed_cli() -> Path:
    return installed_bin() / COMMANDS[0]


def strings(value: JsonValue) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [text for child in value for text in strings(child)]
    if isinstance(value, dict):
        return [text for key, child in value.items() for text in [key, *strings(child)]]
    return []


def decoded_strings(value: JsonValue) -> list[str]:
    pending = [(text, 0) for text in strings(value)]
    seen: set[str] = set()
    size = 0
    while pending:
        text, depth = pending.pop()
        if text in seen:
            continue
        seen.add(text)
        size += len(text.encode())
        if depth > 8 or size > MAX_BLOB:
            raise DisclosureError('argument-scan-limit')
        variants = [unquote(text), html.unescape(text)]
        variants.append(re.sub(r'\\u([0-9a-fA-F]{4})|\\x([0-9a-fA-F]{2})',
                               lambda match: chr(int(match.group(1) or match.group(2), 16)), text))
        if text.lstrip().startswith(('"', '{', '[')):
            try:
                variants.extend(strings(json.loads(text)))
            except (ValueError, RecursionError):
                pass
        for token in re.findall(r'(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{32,}={0,2}(?![A-Za-z0-9+/])', text):
            try:
                decoded = base64.b64decode(token, validate=True).decode('utf-8')
                if decoded.isprintable() or '\n' in decoded:
                    variants.append(decoded)
            except (ValueError, UnicodeError, binascii.Error):
                pass
        pending.extend((variant, depth + 1) for variant in variants if variant != text and variant not in seen)
    return list(seen)


def path_at(value: str, cwd: Path) -> Path:
    return beside(value.removeprefix('@'), cwd)


@functools.lru_cache(maxsize=1)
def private_places(folders: tuple[Path, ...], files: tuple[Path, ...]) -> tuple[list[Path], set[Path]]:
    """Where the private folders and files lie. Kept for one call, which can name thousands of files to compare with them."""
    return [folder.resolve() for folder in folders], {file.resolve() for file in files}


def holds(index: DisclosureIndex, resolved: Path) -> bool:
    """Whether a path with no link in it lies in the private context."""
    folders, files = private_places((index.root, *index.private_roots), tuple(index.source_files))
    return resolved in files or any(map(resolved.is_relative_to, folders))


def private(path: Path, index: DisclosureIndex) -> bool:
    """Whether a path leads into the private context. A link counts as what it leads to, here and in every check below."""
    return holds(index, path.resolve())


def withheld(path: Path, index: DisclosureIndex) -> bool:
    """What only a private operation may name. No operation on the kept index's folder is private: the index
    holds a value for each run of private words, and no call has a use for it."""
    resolved = path.resolve()
    folder = index.kept.parent if index.kept is not None else None
    # A call can hold thousands of words, each a path it might name. The folder's name is looked for in each
    # before the disk is asked where the folder is.
    return holds(index, resolved) or (folder is not None and folder.name in resolved.parts and resolved.is_relative_to(folder.resolve()))


def called(tool: str) -> str:
    """A tool's own name, without its server's before it."""
    return tool.lower().split('__')[-1].split('.')[-1]


def temporary_input(path: Path, index: DisclosureIndex) -> bool:
    """Only disposable run inputs, never canonical context or run receipts."""
    if linked(path):
        return False
    try:
        parts = path.resolve().relative_to(index.root.resolve()).parts
    except ValueError:
        return False
    return (len(parts) == 5 and parts[:2] == ('local', 'runs')
            and re.fullmatch(r'run-[a-f0-9]{24}', parts[2]) is not None
            and parts[3] == 'task-inputs' and path.parent.is_dir()
            and (not path.exists() or stat.S_ISREG(path.stat().st_mode)))


def shell_script(tool: str, payload: JsonValue) -> str:
    """The command of a shell tool's call. Empty for any other call."""
    if called(tool) not in {'bash', 'exec_command', 'local_shell', 'monitor', 'shell', 'shell_command'} or not isinstance(payload, dict):
        return ''
    command = payload.get('command', payload.get('cmd'))
    if isinstance(command, list):
        words = [word for word in command if isinstance(word, str)]
        # As in `["bash", "-lc", <script>]`.
        handed = len(words) == 3 and Path(words[0]).name in {'bash', 'sh', 'zsh'} and re.fullmatch('-[il]*c', words[1])
        command = words[2] if handed else shlex.join(words)
    return command if isinstance(command, str) else ''


def operands(words: list[str], flags: str, valued: str = '') -> list[str] | None:
    """What follows a command's options, when it has only options of these letters. `valued` ones take a value."""
    found: list[str] = []
    rest = iter(words)
    for word in rest:
        if word == '--':
            return [*found, *rest]
        if word == '-' or not word.startswith('-'):
            found.append(word)
        elif found:
            # Programs differ on whether an option may follow a file.
            return None
        elif not (valued and word[1:].isdigit()):
            value = word[1:].lstrip(flags)
            if value and value[0] not in valued:
                return None
            if len(value) == 1:
                next(rest, None)
    return found


SYSTEM_PROGRAM = re.compile(r'(?:(?:/usr)?/bin/)?([a-z]+)')


def system_program(word: str | None) -> str:
    """The name of a program that comes with the system, called by that name or by its path there."""
    named = SYSTEM_PROGRAM.fullmatch(word or '')
    return named[1] if named else ''


# A `~` that opens a word, or a part of one in braces, stands for a folder.
PATTERN = re.compile(r'(?:~/|--[a-z-]+=)?(?:[\w.,+@%:/^#!*?\[\]{}-]|(?<=[^=:{,])~)+')
MAY_BE_OPTION = re.compile(r'-(?!-[a-z-]+=)|\{(?:.*[{},])?-')
# A pattern without one of these stands for one name, as `HEAD^` does.
SEVERAL = re.compile(r'[*?\[]|\{.*(?:,|\.\.)')


def stands_for_names(written: str) -> bool:
    """Whether a word the shell puts others in place of is a pattern for files or a commit's name. Each of those starts as it does."""
    return PATTERN.fullmatch(written) is not None and MAY_BE_OPTION.match(written) is None


QUOTED = re.compile(r"""'([^']*)'|"([^"$`\\]*)"|\\(.)""", re.DOTALL)


def unquoted_pattern(written: str) -> str | None:
    """A word such as `"My Notes"/*.md` without its quotes. None when a variable or a command makes a part of it."""
    if re.search(r'["$`]', QUOTED.sub('', written)):
        return None
    return QUOTED.sub(lambda part: part[1] or part[2] or part[3] or '', written)


class Reads(NamedTuple):
    """The options a program that reads may be given here: none that writes, runs a program or follows links."""
    flags: str
    valued: str = ''  # These take a value, in the same word or the next.
    first: int = 0  # How many words stand before the files it names.


GREP = Reads('EFHachilnoqrsvwx', 'ABCem', 1)
READS = {'cat': Reads('benstuv'), 'cut': Reads('s', 'bcdf'), 'egrep': GREP, 'fgrep': GREP, 'grep': GREP, 'head': Reads('', 'cn'),
         'ls': Reads('1ACFGRSacdfghiklmnopqrstux'), 'rg': Reads('FHINSachilnopqsvwx', 'ABCegmt', 1), 'sed': Reads('En', '', 1),
         'sort': Reads('Vbdfghinru', 'kt'), 'tail': Reads('', 'cn'), 'uniq': Reads('cdiu'), 'wc': Reads('clmw')}
SEARCHES = {'egrep', 'fgrep', 'grep', 'rg'}
# Long options that only say which files a search skips and how it prints.
WHICH_FILES = re.compile(r'--(?:include|exclude|exclude-dir|color)=.*', re.DOTALL)
# An option with a pattern in it, after which the first word is a file too.
GIVES_PATTERN = re.compile(r'-[A-Za-z]*e')
# What these are given is a text, and never a file.
SAYS = {'echo', 'printf', 'pwd', 'tr', 'true'}
# These can work out a number or the name of a variable from a word, and run a `$( )` in it.
WORKS_OUT = {'printf', 'test', '['}
# A `printf` with such a format puts each word in as it is.
ONLY_TEXT = re.compile(r'(?!-)(?:[^%]|%[-\d.$]*[bcqs%])*', re.DOTALL)
SOME_LINES = re.compile(r'(?:\d+|\$)(?:,(?:\d+|\$))?p')
# These have options that write a file or run a program, and a file's own name could be read as one.
STRICT = {'rg', 'sed', 'sort'}


def works_out(words: list[str | None]) -> bool:
    if words[0] not in WORKS_OUT or (words[0] == 'printf' and len(words) > 1 and ONLY_TEXT.fullmatch(words[1] or '-')):
        return False
    return any(word is not None and re.search(r'\$\(|`', word) for word in words)


def only_words(command: Command) -> bool:
    """Whether a command is given nothing but its words and sends no output to a file."""
    return not (command.inner or command.sets or command.beside) and set(command.files) <= {os.devnull}


def lone_words(commands: list[Placed]) -> list[str]:
    """The words of a call that is one command, when it is given nothing else. Empty for any other call."""
    command = commands[0].command if len(commands) == 1 else None
    return command.words if command and only_words(command) and None not in command.words else []


def named_files(program: str, words: list[str], patterns: set[str]) -> list[str] | None:
    """The files a reading program is given. None when one of its words may make it do more than read."""
    flags, valued, first = READS[program]
    if program in SEARCHES and '--' not in words:
        words = [word for word in words if not WHICH_FILES.fullmatch(word)]
    if program in SEARCHES and any(map(GIVES_PATTERN.match, words)):
        first = 0
    named = operands(words, flags, valued)
    if named is None or (program in STRICT and any(word[0] in '*?[^' or '#' in word for word in patterns)):
        return None
    # A script of `sed` can write files and run programs, and the second file `uniq` names is one it writes.
    if (program == 'sed' and not SOME_LINES.fullmatch(''.join(named[:1]))) or (program == 'uniq' and (len(named) > 1 or patterns)):
        return None
    return [word for word in named[first:] if word != '-']


def files_read(placed: Placed) -> list[Path] | None:
    """The files a command opens, when all it does is read and print. None for any other command."""
    program = system_program(placed.words[0]) if placed.words else ''
    if not only_words(placed.command):
        return None
    if program in SAYS:
        return None if works_out(placed.words) else []
    if program == 'cd':
        files = [entered(placed.words, placed.folder)]
    elif program in READS:
        words = list(zip(placed.words, placed.written))[1:]
        patterns = {written for word, written in words if word is None and stands_for_names(written)}
        given = [written if written in patterns else word for word, written in words]
        named = None if None in given else named_files(program, given, patterns)
        # Given no file, `ls` and `rg` read the folder they run in. The others read what a pipe gives them.
        if named is None or not (named or program in {'ls', 'rg'} or placed.command.joined == '|'):
            return None
        files = [beside(word, placed.folder) for word in named]
        # `ls` prints names. What it opens is a folder, and no file in it.
        if program == 'ls':
            files = [path if path.is_dir() else path.parent for path in files]
    else:
        return None
    return files if all(path.is_absolute() for path in files) else None


def files_opened(index: DisclosureIndex, cwd: Path, commands: list[Placed], tool: str, payload: JsonValue) -> list[list[Path]] | None:
    """The files each part of a call opens, when every part only works here as it may alone. None for any other call."""
    # The client's own search tools go by these very names. A tool of another server can search anywhere.
    if tool in {'Grep', 'Glob'} and isinstance(payload, dict):
        folder, pattern = payload.get('path', '.'), payload.get('pattern')
        if not isinstance(folder, str) or not isinstance(pattern, str):
            return None
        searched = beside(folder, cwd)
        return [[searched], [beside(pattern, searched)]] if tool == 'Glob' else [[searched]]
    found = [[] if private_command(placed, index) else files_read(placed) for placed in commands]
    return None if not found or None in found else found


GIT = {'git', '/usr/bin/git', '/opt/homebrew/bin/git'}
GIT_OPTIONS = {'--no-pager', '--paginate', '--no-optional-locks', '--no-replace-objects',
               '--literal-pathspecs', '--glob-pathspecs', '--noglob-pathspecs', '--icase-pathspecs'}
# Settings for one run that change neither the repository nor what a commit takes, and start no program of their own.
PLAIN_SETTING = re.compile(r'(?i:user\.(?:name|email)|(?:commit|tag)\.gpgsign|color\.\w+|advice\.\w+|core\.quotepath)(?:=.*)?'
                           r'|(?i:core\.(?:editor|pager))=(?:true|:|cat)?', re.DOTALL)


def git_directory(arguments: list[str], cwd: Path) -> Path:
    """Take git's leading options off the arguments and return the directory git will run in."""
    target = cwd
    while arguments and arguments[0].startswith('-'):
        option = arguments.pop(0)
        if option == '-C':
            if not arguments:
                raise DisclosureError('ambiguous-git-directory')
            target = beside(arguments.pop(0), target)
        elif option.startswith('-C'):
            target = beside(option[2:], target)
        elif option == '-c' and arguments and PLAIN_SETTING.fullmatch(arguments[0]):
            arguments.pop(0)
        elif option not in GIT_OPTIONS:
            raise DisclosureError('ambiguous-git-command')
    return target


def removed_files(words: list[str], cwd: Path) -> list[Path] | None:
    """The files a lone `rm` names."""
    named = operands(words[1:], 'f') if system_program(words[0]) == 'rm' else None
    return [path_at(word, cwd) for word in named] if named else None


def git_named_files(words: list[str], cwd: Path) -> list[Path] | None:
    """The files a lone `git add` or `git diff` names. A commit still checks what is staged."""
    # Git may pass a file to a filter or diff program the repository configures. Naming the file adds nothing
    # to that: `git add -A` and a bare `git diff` reach the same programs and name no file to check.
    if words[0] not in GIT:
        return None
    arguments = words[1:]
    directory = git_directory(arguments, cwd)
    if arguments[:1] == ['add']:
        named = operands(arguments[1:], '')
    elif arguments[:1] == ['diff']:
        named = operands(arguments[2:] if arguments[1:2] in (['--cached'], ['--staged']) else arguments[1:], '')
    else:
        return None
    return [path_at(word, directory) for word in named] if named else None


def private_command(placed: Placed, index: DisclosureIndex) -> bool:
    """Whether a command runs Glow Up on private files, or makes a private folder or removes a run's own input."""
    command, words, cwd = placed.command, placed.words, placed.folder
    if not words or None in words or not cwd.is_absolute() or not only_words(command):
        return False
    executable = words[0]
    if executable in {*COMMANDS, *(str(installed_bin() / name) for name in COMMANDS)} and len(words) > 1:
        offset = 1
        if words[offset] == '--settings' or words[offset].startswith('--settings='):
            if words[offset] == '--settings':
                if len(words) <= offset + 1:
                    return False
                settings = path_at(words[offset + 1], cwd)
                offset += 2
            else:
                settings = path_at(words[offset].split('=', 1)[1], cwd)
                offset += 1
            canonical = installed_home() / '.config/agent-context/settings.json'
            if linked(settings) or settings.resolve() != canonical.resolve():
                return False
        if len(words) <= offset or words[offset] not in {'load', 'status', 'collect', 'checkpoint', 'refresh', 'finish', 'privacy', 'cleanup', 'cooldown', 'forget', 'review', 'begin', 'project', 'adapter', 'adviser', 'config'}:
            return False
        if any(word == '--settings' or word.startswith('--settings=') for word in words[offset + 1:]):
            return False
        file_options = {'--file', '--local-file', '--answer-file', '--request-file', '--prompt-file', '--evidence'}
        for offset, word in enumerate(words):
            if word in file_options and (offset + 1 >= len(words) or not private(path_at(words[offset + 1], cwd), index)):
                return False
            if any(word.startswith(option + '=') for option in file_options):
                if not private(path_at(word.split('=', 1)[1], cwd), index):
                    return False
        return True
    if system_program(words[0]) == 'mkdir':
        made = operands(words[1:], 'p')
        return bool(made) and all(private(path_at(word, cwd), index) for word in made)
    # Removal is for a run's own input files only; canonical context stays.
    removed = removed_files(words, cwd)
    return removed is not None and all(temporary_input(path, index) for path in removed)


def local_file_target(cwd: Path, tool: str, payload: JsonValue, *, changing: bool = False) -> Path | None:
    """The file a plain read, write or edit call names; None when the call carries anything else."""
    if not isinstance(payload, dict):
        return None
    name = called(tool)
    allowed = {'file_path', 'path', 'offset', 'limit'}
    if name in {'write', 'write_file'}:
        allowed = {'file_path', 'path', 'content'}
    elif name in {'edit', 'edit_file'}:
        allowed = {'file_path', 'path', 'old_string', 'new_string', 'old_str', 'new_str', 'replace_all'}
    elif changing or name not in {'read', 'read_file'}:
        return None
    target = payload.get('file_path', payload.get('path'))
    if not set(payload) <= allowed or {'file_path', 'path'} <= set(payload) or not isinstance(target, str):
        return None
    return path_at(target, cwd)


def private_operation(index: DisclosureIndex, cwd: Path, tool: str, payload: JsonValue, commands: list[Placed]) -> bool:
    """Whether a call only works on private files where they lie."""
    if not isinstance(payload, dict):
        return False
    name = called(tool)
    if name in {'read', 'read_file', 'write', 'write_file', 'edit', 'edit_file'}:
        target = local_file_target(cwd, tool, payload)
        return target is not None and private(target, index)
    if commands:
        return all(private_command(placed, index) for placed in commands)
    patch = payload.get('patch', payload.get('input', payload.get('command', payload.get('cmd'))))
    if name == 'apply_patch' and isinstance(patch, str):
        targets = [first or second for first, second in PATCH_PATH.findall(patch)]
        if '*** Delete File:' in patch:
            # Deletion is local cleanup and attaches nothing. Mixed patches and
            # deletion outside the dedicated scratch directory stay guarded.
            return (len(payload) == 1 and bool(targets)
                    and re.fullmatch(r'\*\*\* Begin Patch\n(?:\*\*\* Delete File: [^\n]+\n)+\*\*\* End Patch\n?', patch) is not None
                    and all(temporary_input(path_at(value, cwd), index) for value in targets))
        return bool(targets) and '*** Delete File:' not in patch and all(private(path_at(value, cwd), index) for value in targets)
    return False


def local_files(cwd: Path, tool: str, payload: JsonValue, words: list[str]) -> set[Path]:
    """The files a plain local call names. Such a call sends nothing, so they are not matched against private text."""
    if not isinstance(payload, dict):
        return set()
    name = called(tool)
    patch = payload.get('patch', payload.get('input', payload.get('command', payload.get('cmd'))))
    files: list[Path] | None = None
    try:
        if name in {'read', 'read_file', 'write', 'write_file', 'edit', 'edit_file'}:
            target = local_file_target(cwd, tool, payload)
            files = None if target is None else [target]
        elif words:
            files = removed_files(words, cwd) or git_named_files(words, cwd)
        elif name == 'apply_patch' and isinstance(patch, str) and len(payload) == 1:
            targets = [first or second for first, second in PATCH_PATH.findall(patch)]
            written = re.findall(r'^\*\*\* (?:Add|Update) File: (.+)$', patch, re.MULTILINE)
            # A deletion or a move is not a plain edit, so a patch that holds one keeps the full check.
            files = [path_at(value, cwd) for value in written] if written == targets else None
    except DisclosureError:
        # A git option the guard cannot read: the call names no file here.
        return set()
    return set(files or [])


ATTACHES = {'--body-file', '--file', '--input', '--data-binary', '--data', '-d', '-F', '--form', '--upload-file', '-T', '--attach'}
ATTACHED = re.compile(r'(?:--(?:body-file|file|input|notes-file|post-file|upload-file|attach)=|-[FT])(.*)', re.DOTALL)
# As in `-d@notes.md`, `file=@notes.md;type=text/plain`, `notes=<notes.md` and `notes@notes.md`.
IN_FORM = re.compile(r'(?:.*?=@|[^\s@<]*[@<])(.*)')


def shell_split(text: str) -> list[str]:
    lexer = shlex.shlex(text, posix=True, punctuation_chars=';&|<>()')
    lexer.whitespace_split = True
    lexer.commenters = ''
    return list(lexer)


def split_by_line(text: str) -> list[str]:
    """The words of a command with an odd quote in it. A line that cannot be split alone is cut at each blank, quote and sign."""
    words: list[str] = []
    for line in text.split('\n'):
        try:
            words += shell_split(line)
        except ValueError:
            words += re.split(r'[\s\'"`;&|<>()]+', line)
    return words


def named_by_words(words: list[str]) -> Iterator[str]:
    """What the words of a command may name: each word that is no option, and the value of an option that attaches a file."""
    for offset, word in enumerate(words):
        if not word.startswith('-'):
            yield word
        if word in ATTACHES:
            yield from (value.split('=@', 1)[-1] for value in words[offset + 1:offset + 2])
        elif form := IN_FORM.fullmatch(word):
            yield from (form[1], *re.split('[;,"]', form[1]))
        elif attached := ATTACHED.fullmatch(word):
            yield attached[1]


def named_in_text(text: str) -> Iterator[str]:
    yield from (match.group(1).rstrip(',') for match in PATHS.finditer(text))
    yield from (first or second for first, second in PATCH_PATH.findall(text))
    # Whole string values preserve spaces in structured attachment paths.
    if len(text) < 4096 and '\n' not in text:
        yield text


# How many of the folders a call may be in the guard looks in. Each one more is a look at the disk for each name.
FOLDERS_BACK = 8


def placed_in(commands: list[Placed], cwd: Path) -> Iterator[tuple[Placed, list[Path]]]:
    """Each command with the folders it may run in, the likeliest last, whether or not each `cd` before it ran and worked."""
    been = [cwd]
    for placed in commands:
        folders = been if placed.folder == UNKNOWN_FOLDER else [placed.folder]
        yield placed, folders
        if placed.words and placed.words[0] in CHANGES_FOLDER:
            # `cd` alone goes home. `popd` and `cd -` go back to a folder the call has been in.
            names = ['~'] if placed.words in (['cd'], ['chdir']) else [name for name in placed.words[1:] if name and name[0] not in '-+']
            paths = [(Path(os.path.normpath(beside(name, came_by(folder)))), folder) for name in names for folder in folders]
            # One that is not there may be a folder the call makes, in the likeliest place.
            reached = [path for path, _ in paths if path.is_dir()] or [path for path, folder in paths if folder.is_dir()][-1:]
            been = [*(folder for folder in been if folder not in reached), *dict.fromkeys(reached)][-FOLDERS_BACK:]


# The dots and slashes that a name starts with, the rest of its first part, and what follows.
WAY = re.compile(r'([./]*)([^/]*)(.*)', re.DOTALL)


def nowhere(name: str, folder: Path) -> bool:
    """Whether a name leads to no file from a folder, because its first part after any `../` is not there."""
    up, first, rest = WAY.fullmatch(name.removeprefix('@')).groups()
    start = os.path.join(folder, up)
    # `../` leads out of a folder that is not there yet, as one the call makes.
    return first[:1] != '~' and '..' not in rest and (not up or os.path.lexists(start)) and not os.path.lexists(start + first)


def references(texts: list[str], commands: list[Placed], script: str, cwd: Path, index: DisclosureIndex) -> set[Path]:
    """The files a call names. `script` is the command of a shell tool, and `commands` what the shell makes of it."""
    named: dict[Path, set[str]] = {cwd: set()}
    for text in texts:
        try:
            words = shell_split(text)
        except ValueError:
            # An odd quote, as in a comment or a heredoc, hides every word of the text from this split.
            words = split_by_line(text) if text == script else []
        named[cwd].update(named_in_text(text), named_by_words(words))
    for placed, folders in placed_in(commands, cwd):
        words = [word for word in (*placed.words, *placed.command.files) if word]
        found = {*named_by_words(words), *(name for word in words for name in named_in_text(word))}
        named.setdefault(folders[-1], set()).update(found)
        # A full path leads to the same file from each of the other folders.
        for folder in folders[:-1]:
            named.setdefault(folder, set()).update(name for name in found if not name.startswith('/'))
    paths: set[Path] = set()
    for folder, names in named.items():
        private = withheld(folder, index)
        for name in names:
            # Most words name no file, and a call can hold tens of thousands of them.
            if not name or '\x00' in name or '://' in name or len(name) > 4096 or (not private and nowhere(name, folder)):
                continue
            try:
                # On disk no `..` leads out of a folder that is not there yet, as one the call makes.
                path = path_at(name, folder) if folder == cwd else path_at(name, folder).resolve()
                # A private glob or not-yet-created file is still a private
                # reference; existence must not turn a denied command public.
                if path.exists() or withheld(path, index):
                    paths.add(path)
            except (OSError, ValueError):
                continue
    return paths


# `git replace` makes Git show one object in place of another. A commit and a push take the object itself,
# so every read asks for it as it is stored.
GIT_READ = ['git', '--no-replace-objects']
# Each makes Git read the repository it names, in whatever folder a command runs. Git sets the first for a hook
# it runs in a linked working tree.
REPOSITORY_VARIABLES = ('GIT_DIR', 'GIT_COMMON_DIR')


def git_bytes(cwd: Path, args: list[str], *, missing: bool = False, timeout: float = 5, on_disk: bool = False) -> bytes:
    """With `on_disk`, read the repository `cwd` is in, whichever one the environment names."""
    environment = None
    if on_disk:
        environment = {name: value for name, value in os.environ.items() if name not in REPOSITORY_VARIABLES}
    with tempfile.TemporaryFile() as output:
        try:
            result = subprocess.run([*GIT_READ, '-C', str(cwd), *args], stdout=output, env=environment,
                                    stderr=subprocess.DEVNULL, timeout=timeout, check=False)
            if result.returncode:
                if missing:
                    return b''
                raise DisclosureError('git-scan-failed')
            output.seek(0)
            data = output.read(MAX_BLOB + 1)
            if len(data) > MAX_BLOB:
                raise DisclosureError('git-scan-limit')
            return data
        except (OSError, subprocess.SubprocessError):
            raise DisclosureError('git-scan-failed') from None


def head_matches(index: DisclosureIndex, cwd: Path) -> set[tuple[str, str]]:
    deadline = time.monotonic() + HEAD_SCAN_SECONDS
    matches: set[tuple[str, str]] = set()
    entries = git_bytes(cwd, ['ls-tree', '-r', '-l', '-z', 'HEAD'], missing=True,
                        timeout=HEAD_SCAN_SECONDS).split(b'\0')
    blobs: dict[bytes, int] = {}
    total = 0
    for entry in entries:
        if not entry:
            continue
        metadata, _ = entry.split(b'\t', 1)
        mode, kind, oid, raw_size = metadata.split()
        if kind != b'blob' or mode not in {b'100644', b'100755'}:
            continue
        size = int(raw_size)
        if size < 0 or size > MAX_BLOB or not re.fullmatch(rb'[0-9a-f]{40}|[0-9a-f]{64}', oid):
            raise DisclosureError('git-scan-limit')
        if oid not in blobs:
            total += size
            blobs[oid] = size
        if total > MAX_HEAD_BYTES or len(blobs) > 20000:
            raise DisclosureError('git-scan-limit')
    if not blobs:
        return matches
    with tempfile.TemporaryFile() as output:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise DisclosureError('git-scan-time-limit')
        try:
            result = subprocess.run([*GIT_READ, '-C', str(cwd), 'cat-file', '--batch'],
                                    input=b'\n'.join(blobs) + b'\n', stdout=output,
                                    stderr=subprocess.DEVNULL, timeout=remaining, check=False)
        except (OSError, subprocess.SubprocessError):
            raise DisclosureError('git-scan-failed') from None
        if result.returncode or output.tell() > total + len(blobs) * 128:
            raise DisclosureError('git-scan-failed')
        output.seek(0)
        for oid, size in blobs.items():
            header = output.readline(128).split()
            if header != [oid, b'blob', str(size).encode()]:
                raise DisclosureError('git-scan-incomplete')
            scanner = RawScanner(index, matching=True)
            unread = size
            while unread:
                if time.monotonic() >= deadline:
                    raise DisclosureError('git-scan-time-limit')
                chunk = output.read(min(unread, 65536))
                if not chunk:
                    raise DisclosureError('git-scan-incomplete')
                scanner.feed(chunk)
                unread -= len(chunk)
            scanner.feed(b'', final=True)
            matches.update(scanner.matches)
            if output.read(1) != b'\n':
                raise DisclosureError('git-scan-incomplete')
        if output.read(1) or time.monotonic() >= deadline:
            raise DisclosureError('git-scan-incomplete')
    return matches


def git_store(cwd: Path, *, on_disk: bool = False) -> Path | None:
    """The folder that holds the repository `cwd` is in, which every working tree of that repository shares."""
    found = git_bytes(cwd, ['rev-parse', '--git-common-dir'], missing=True, on_disk=on_disk).decode().rstrip('\n')
    return cwd / found if found else None


def registered_private(index: DisclosureIndex, cwd: Path) -> tuple[str, str] | None:
    """The registered private repository `cwd` is in, as its folder and its GitHub name."""
    if not index.private_github_repositories:
        return None
    # A commit goes to the repository the environment names. A registered folder is in the one it lies in on disk.
    store = git_store(cwd)
    for folder, name in index.private_github_repositories.items():
        registered = git_store(Path(folder), on_disk=True)
        try:
            # Compared as files on disk: another spelling of the path, the `.git` folder and a second working
            # tree all reach the same repository.
            if store and registered and store.samefile(registered):
                return folder, name
        except OSError:
            continue
    return None


def verified_private_repository(index: DisclosureIndex, cwd: Path) -> bool:
    registered = registered_private(index, cwd)
    if not registered:
        return False
    folder, expected = registered
    here = str(cwd.resolve())
    top = git_bytes(cwd, ['rev-parse', '--show-toplevel'], missing=True).decode().rstrip('\n')
    remotes = git_bytes(cwd, ['remote']).decode().splitlines()
    urls = git_bytes(cwd, ['remote', 'get-url', '--push', '--all', 'origin']).decode().splitlines()
    allowed = {f'https://github.com/{expected}', f'https://github.com/{expected}.git',
               f'git@github.com:{expected}', f'git@github.com:{expected}.git'}
    # Only the registered folder's own root, under its own name. Every other way into the repository is refused.
    if (linked(cwd) or here != folder or top != here
            or remotes != ['origin'] or not urls or not set(urls) <= allowed):
        raise DisclosureError('private-repository-destination')
    try:
        result = subprocess.run(['gh', 'api', '--hostname', 'github.com', f'repos/{expected}', '--jq', '.private'],
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        raise DisclosureError('private-repository-unverified') from None
    if result.returncode or result.stdout.strip() != 'true':
        raise DisclosureError('private-repository-unverified')
    return True


def repository_root(cwd: Path) -> Path:
    """Git prints names from the top of the repository, so a scan has to run there."""
    top = git_bytes(cwd, ['rev-parse', '--show-toplevel'], missing=True).decode().rstrip('\n')
    if not top:
        return cwd
    # `core.worktree` can put the top outside the repository, where a scan would read another one or none.
    store = ['rev-parse', '--absolute-git-dir']
    if git_bytes(Path(top), store, missing=True) != git_bytes(cwd, store, missing=True):
        raise DisclosureError('ambiguous-git-directory')
    return Path(top)


def staged_blobs(root: Path) -> Iterator[tuple[str, bytes]]:
    """Each staged file's name and text. One listing and one read, however many files are staged."""
    listing = git_bytes(root, ['diff', '--cached', '--raw', '--no-abbrev', '--no-renames',
                               '--diff-filter=ACMRTUXB', '-z']).split(b'\0')
    files: list[tuple[str, bytes]] = []
    for metadata, raw_name in zip(listing[::2], listing[1::2]):
        _, mode, _, oid, _ = metadata.split()
        # A submodule adds only the commit it is on.
        if mode == b'160000':
            continue
        # A link's text is the path it leads to. A file still in conflict has another mode.
        if mode not in {b'100644', b'100755', b'120000'}:
            raise DisclosureError('unmerged-staged-file')
        files.append((raw_name.decode('utf-8', errors='strict'), oid))
    if not files:
        return
    with tempfile.TemporaryFile() as wanted:
        wanted.write(b''.join(oid + b'\n' for _, oid in files))
        wanted.seek(0)
        try:
            reader = subprocess.Popen([*GIT_READ, '-C', str(root), 'cat-file', '--batch'], stdin=wanted,
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            raise DisclosureError('git-scan-failed') from None
        with reader:
            try:
                for name, oid in files:
                    # Git answers `missing` for a file it cannot find, and nothing once it has ended.
                    header = re.fullmatch(re.escape(oid) + rb' blob (\d+)\n', reader.stdout.readline(128))
                    if not header:
                        raise DisclosureError('git-scan-incomplete')
                    size = int(header[1])
                    if size > MAX_BLOB:
                        raise DisclosureError('git-scan-limit')
                    content = reader.stdout.read(size)
                    # The line break after a file is missing when Git ended before it handed the whole file over.
                    if reader.stdout.read(1) != b'\n':
                        raise DisclosureError('git-scan-incomplete')
                    yield name, content
            finally:
                reader.kill()


def files_on_disk(root: Path, *, untracked: bool) -> Iterator[tuple[str, bytes]]:
    """Tracked files changed on disk and, with `untracked`, the new files a `git add` would take."""
    # `dirty` keeps Git from walking each submodule's files. It still lists a submodule that moved to another
    # commit, and a plain file that now stands where one was.
    listings = [['--no-optional-locks', 'diff-files', '--name-only', '--diff-filter=ACMRTUXB',
                 '--ignore-submodules=dirty', '-z']]
    if untracked:
        listings.append(['ls-files', '--others', '--exclude-standard', '-z'])
    deadline = time.monotonic() + HEAD_SCAN_SECONDS
    total = 0
    for listing in listings:
        for raw_name in git_bytes(root, listing).split(b'\0'):
            if not raw_name:
                continue
            name = raw_name.decode('utf-8', errors='strict')
            path = root / name
            try:
                mode = path.lstat().st_mode
                # Git records only the commit a submodule or nested repository is on, so a folder is not read.
                if stat.S_ISDIR(mode):
                    continue
                if stat.S_ISLNK(mode):
                    content = os.fsencode(os.readlink(path))
                elif stat.S_ISREG(mode):
                    with path.open('rb') as source:
                        content = source.read(MAX_BLOB + 1)
                else:
                    raise DisclosureError('nonregular-file')
            except OSError:
                raise DisclosureError('git-scan-failed') from None
            total += len(content)
            if len(content) > MAX_BLOB or total > MAX_HEAD_BYTES:
                raise DisclosureError('git-scan-limit')
            if time.monotonic() >= deadline:
                raise DisclosureError('git-scan-time-limit')
            yield name, content


def refuse_fresh(index: DisclosureIndex, cwd: Path, root: Path, contents: Iterable[tuple[str, bytes]]) -> None:
    """Refuse private text a commit run in `cwd` would add. Text the last commit already holds is not new."""
    private_destination = verified_private_repository(index, cwd)
    scanner = DisclosureIndex(root=index.root) if private_destination else index
    baseline: set[tuple[str, str]] | None = None
    for name, content in contents:
        found = scanner.matches(content)
        if not found:
            continue
        if private_destination:
            raise DisclosureError(sorted(found)[0][0])
        previous = git_bytes(root, ['show', f'HEAD:{name}'], missing=True)
        fresh = found - index.matches(previous)
        if fresh:
            if baseline is None:
                baseline = head_matches(index, root)
            fresh -= baseline
        if fresh:
            raise DisclosureError(sorted(fresh)[0][0])


def staged(index: DisclosureIndex, cwd: Path) -> None:
    root = repository_root(cwd)
    refuse_fresh(index, cwd, root, staged_blobs(root))


def unstaged(index: DisclosureIndex, cwd: Path, *, untracked: bool) -> None:
    """Check files as they are on disk, for a commit that takes more than what is staged."""
    root = repository_root(cwd)
    try:
        refuse_fresh(index, cwd, root, files_on_disk(root, untracked=untracked))
    except DisclosureError as error:
        # The category tells `denial` to name the form that takes only what is staged.
        raise DisclosureError(f'unstaged-{error.category}') from None


# `git commit` words that put no file in the commit: flags, and options that take the next word as their value.
COMMIT_FLAGS = {'--amend', '--no-edit', '-e', '--edit', '-q', '--quiet', '-v', '--verbose', '-s', '--signoff',
                '--no-signoff', '-n', '--no-verify', '--verify', '--allow-empty', '--allow-empty-message',
                '--reset-author', '--dry-run', '--status', '--no-status', '-S', '--gpg-sign', '--no-gpg-sign'}
COMMIT_VALUES = {'-m', '--message', '-F', '--file', '-C', '--reuse-message', '-c', '--reedit-message', '--fixup',
                 '--squash', '--author', '--date', '--cleanup', '--trailer', '-t', '--template'}


# The rest of a word that starts with `-S` names a key, so `-S` is no part of a run of short flags.
SHORT_FLAGS = ''.join(flag[1] for flag in COMMIT_FLAGS - {'-S'} if len(flag) == 2)


def index_only(arguments: list[str]) -> bool:
    """Whether a `git commit` takes only what is staged. A word this does not know may name or stage a file."""
    words = iter(arguments)
    for word in words:
        option, equals, _ = word.partition('=')
        if len(word) > 2 and word[0] == '-' and word[1] != '-':
            # Short flags written as one word. The last may take the rest of the word, or the next word, as its value.
            rest = word[1:].lstrip(SHORT_FLAGS)
            if rest and '-' + rest[0] not in COMMIT_VALUES:
                return False
            if len(rest) == 1:
                next(words, None)
        elif word in COMMIT_VALUES:
            next(words, None)
        elif word not in COMMIT_FLAGS and not (equals and option.startswith('--')
                                               and option in COMMIT_VALUES | {'--gpg-sign'}):
            return False
    return True


# What a command is given to read as its input also has a name on disk.
GIVEN_INPUT = re.compile('-|/+(?:dev|proc)/.*')
MESSAGE_FILE = re.compile(r'--fil?e?(?:=(?P<long>.*))?|-(?!-)[A-Za-z]*?F(?P<short>.*)', re.DOTALL)


def message_files(arguments: list[str]) -> Iterator[str]:
    """The files a `git commit` reads its message from, as the call names them."""
    words = iter(arguments)
    for word in words:
        named = MESSAGE_FILE.fullmatch(word)
        if named:
            yield named['long'] or named['short'] or next(words, '')


# Going on after a stop, each of these commits what is staged.
STOPPED = {'merge', 'rebase', 'cherry-pick', 'revert', 'am'}
# Git takes a long option cut short while no other starts the same way, so `--con` is the least of `--continue`.
CUT_SHORT = '(?:t(?:i(?:n(?:ue?)?)?)?)?'
GOES_ON = re.compile(rf'--con{CUT_SHORT}|--resolved')


def finishes(arguments: list[str]) -> bool:
    return arguments[:1] != [] and arguments[0] in STOPPED and any(GOES_ON.fullmatch(word) for word in arguments[1:])


def forced_add(arguments: list[str]) -> bool:
    """Whether a `git add` takes files Git ignores, which the files-on-disk listing leaves out."""
    if arguments[:1] not in (['add'], ['stage']):
        return False
    options = arguments[1:arguments.index('--')] if '--' in arguments else arguments[1:]
    return any(re.fullmatch(r'-[A-Za-z]*f[A-Za-z]*|--f(?:o(?:r(?:ce?)?)?)?', word) is not None for word in options)


# What a shell drops from inside a word: quotes, backslashes, and the `$` or backquotes of a part that comes to
# nothing. A NUL stands where a line ends in a backslash: a shell joins the two lines there, except in a comment.
INSIDE = r'''[\0\\'"$`]*'''


def holding(word: str) -> str:
    return INSIDE.join(word)


# Written against one of these it is a part of a path or an address, as in `~/git/notes` and `git@example.com`.
GIT_WORD = re.compile(rf"\b{holding('git')}\b(?![/@+:])")
COMMIT_OR_PUSH = re.compile(rf"\b(?:{holding('commit')}|{holding('push')})\b")
SEND_WORD = re.compile(rf"{COMMIT_OR_PUSH.pattern}"
                       rf"|(?<![\w-])(?:{holding('--con')}{CUT_SHORT}|{holding('--resolved')})(?![\w-])")


def names_a_send(text: str, word: re.Pattern[str] = SEND_WORD) -> bool:
    """Whether a line of the text holds the word git and, after it, commit, push or an option that goes on after a stop."""
    # Two searches for each line. One pattern for both starts over at every `git` on a long line.
    for line in text.split('\n'):
        found = GIT_WORD.search(line)
        if found and word.search(line, found.end()):
            return True
    return False


def holds_a_send(text: str) -> bool:
    """Whether the text holds a commit or a push, with a line that ends in a backslash read as one with the next."""
    return names_a_send(text.replace('\\\n', '\0'))


# Programs that print, read or send off what they are given, and run none of it.
PRINTS = SAYS | (READS.keys() - {'sed', 'sort'}) | {
    'false', 'test', '[', 'jq', 'sleep', 'date', 'basename', 'dirname', 'stat', 'diff', 'cmp', 'comm', 'nl', 'rev', 'seq'}
PRINTS_OF_GIT = {'blame', 'diff', 'grep', 'help', 'log', 'shortlog', 'show'}
# Git takes what it gives these for names, options and messages, and runs none of it.
NAMES_OF_GIT = {'add', 'am', 'apply', 'branch', 'checkout', 'cherry-pick', 'clean', 'describe', 'fetch', 'init', 'ls-files', 'merge', 'merge-base', 'mv',
                'notes', 'pull', 'rebase', 'remote', 'reset', 'restore', 'rev-list', 'rev-parse', 'revert', 'rm', 'show-ref', 'stage', 'stash', 'status',
                'switch', 'tag', 'worktree'}
# Except after one of these options.
RUNS_OF_GIT = {'fetch': re.compile('--upl'), 'grep': re.compile('-[A-Za-z]*O|--o'), 'pull': re.compile('--upl'),
               'rebase': re.compile('-[A-Za-z]*x|--ex')}
PRINTS_OF_GH = {'api', 'issue', 'pr', 'release', 'repo', 'run', 'search', 'workflow'}
# These run nothing either, but what they write another command can run.
KEEPS = {'chmod', 'cp', 'mkdir', 'mv', 'rm', 'tee', 'touch'}
# A shell reads or runs what follows one of these in a way that is not followed here.
NOT_FOLLOWED = {'alias', 'case', 'coproc', 'eval', 'foreach', 'function', 'repeat', 'select', 'trap'}
SETS_VARIABLES = {'declare', 'export', 'float', 'for', 'getopts', 'integer', 'let', 'local', 'mapfile', 'printf', 'read', 'readarray',
                  'readonly', 'typeset', 'unset'}
# Variables that take Git or a `cd` somewhere else or run a program for a message, and the ones that only spare Git a question or
# name an author.
LEADS_ELSEWHERE = re.compile(rf"(?<![\w${{])(?:{holding('GIT_')}|(?:HOME|CDPATH|cdpath|PWD|XDG_CONFIG_HOME|EDITOR|VISUAL)\b)")
PLAIN_VARIABLE = re.compile(r'(?:(?:GIT_(?:SEQUENCE_)?)?EDITOR|VISUAL)=(?:true|:)|GIT_(?:PAGER=(?:cat)?|TERMINAL_PROMPT=[01]'
                            r'|(?:AUTHOR|COMMITTER)_(?:NAME|EMAIL|DATE)=.*)', re.DOTALL)
# A file with one of these in its path is one Git may run.
HOOK = re.compile('hook|husky', re.IGNORECASE)
# It stands for a word only the shell can know.
UNKNOWN_WORD = '\0'


class Send(NamedTuple):
    """A commit, a push or a step that goes on after a stop, and what the call does before it."""
    folder: Path
    arguments: list[str]
    earlier: bool  # A command runs before it, which can stage files this check has not seen.
    forced: bool  # It may take files that Git ignores as things are now.
    several: bool  # A pattern in it can stand for any number of files.


def prints(words: list[str | None]) -> bool:
    """Whether a command runs none of what it is given."""
    program, first = words[0], words[1] if len(words) > 1 else None
    if program == 'gh':
        return first in PRINTS_OF_GH
    if program == 'rg':
        return not any(word is None or word.startswith('--pre') for word in words)
    if program == 'sed':
        return first == '-n' and len(words) > 2 and SOME_LINES.fullmatch(words[2] or '') is not None
    if program == 'sort':
        return None not in words and operands(words[1:], *READS['sort'][:2]) is not None
    return program in PRINTS and (program, first) != ('printf', '-v') and not works_out(words)


def names_git(program: str) -> bool:
    """Whether a program is Git under a name this check does not follow, such as `git.exe` or `git-commit`."""
    name = Path(program).name
    return name in {'git', 'git.exe'} or holds_a_send(name)


def git_runs_a_text(arguments: list[str]) -> bool:
    """Whether Git may run a command it is given here."""
    first = arguments[0] if arguments else ''
    if first in RUNS_OF_GIT and any(map(RUNS_OF_GIT[first].match, arguments[1:])):
        return True
    return first not in NAMES_OF_GIT | PRINTS_OF_GIT | {'commit', 'push'}


def runs_nothing(placed: Placed) -> bool:
    """Whether a command runs no text and no file that another command of the call could have made."""
    words = placed.words
    if words and words[0] in GIT:
        arguments = [word or UNKNOWN_WORD for word in words[1:]]
        git_directory(arguments, placed.folder)
        return not git_runs_a_text(arguments)
    return not words or words[0] == 'cd' or words[0] in KEEPS or prints(words)


MESSAGE_OPTION = re.compile(r'-[A-Za-z]*[mF]|--(?:m(?!er)|fi|tr)[a-z]*')


def unknown_message(arguments: list[str], written: list[str]) -> bool:
    """Whether a message, or a file it is in, is a word only the shell can know."""
    before = ['', *arguments]
    return any(word == UNKNOWN_WORD and (text.startswith('-') or MESSAGE_OPTION.fullmatch(option))
               for option, word, text in zip(before, arguments, written))


def hands_a_send(words: list[str | None], handed: str) -> bool:
    """Whether a program may be given a commit or a push to run."""
    return holds_a_send(handed) or not GIT.isdisjoint(words)


def misleads(command: Command) -> bool:
    """Whether a variable it sets takes Git or a `cd` somewhere else, or keeps a part of a commit or a push for later."""
    if any(LEADS_ELSEWHERE.match(name) and not PLAIN_VARIABLE.fullmatch(f'{name}={value}') for name, value in command.sets):
        return True
    return not command.words and (any(COMMIT_OR_PUSH.search(written) for written in command.beside)
                                  or any(GIT_WORD.search(value or '') for _, value in command.sets))


class Search:
    """Goes through the commands of a call and finds every commit and push. Refuses a call that may hold another."""

    def __init__(self, commands: list[Placed]) -> None:
        self.sends: list[Send] = []
        self.earlier = self.forced = self.branched = False
        self.known = not any(None in (*placed.words, *placed.command.files) for placed in commands)
        # A commit in a text is no command where nothing here can run the text or the file it is put in. Git runs hooks.
        files = [name for placed in commands for name in (*placed.command.files, *(placed.words if placed.words[:1] and placed.words[0] in KEEPS else ()))]
        self.shown = all(map(runs_nothing, commands)) and not any(name is None or HOOK.search(name) for name in files)
        # Another command can put together what several print.
        passed = ' '.join(text for placed in commands if placed.passes and placed.words and prints(placed.words)
                          for text in (*placed.written[1:], *placed.command.beside))
        if not self.shown and holds_a_send(passed.replace('\n', ' ')):
            raise DisclosureError('ambiguous-git-command')
        for placed in commands:
            self.look_at(placed)

    def look_at(self, placed: Placed) -> None:
        command, words, written = placed.command, placed.words, placed.written
        self.branched = placed.branched
        self.earlier = self.earlier or placed.branched
        if words[:1] == ['command'] and not GIT.isdisjoint(words[1:2]):
            words, written = words[1:], written[1:]
        if command.sets and (not words or words[0] == 'cd' or words[0] in GIT) and misleads(command):
            raise DisclosureError('ambiguous-git-directory')
        if words and words[0] in GIT:
            self.git(words[1:], written[1:], placed)
        elif words and words[0] not in CHANGES_FOLDER:
            self.program(words, written, placed)

    def git(self, words: list[str | None], written: list[str], placed: Placed) -> None:
        command, handed = placed.command, ' '.join([*written, *placed.command.beside])
        arguments = [UNKNOWN_WORD if word is None else word for word in words]
        target = git_directory(arguments, placed.folder)
        first, options = arguments[0] if arguments else '', words[:len(words) - len(arguments)]
        rest = list(zip(arguments, written[len(options):]))[1:]
        patterns = {text: names for word, text in rest if word == UNKNOWN_WORD
                    and (names := unquoted_pattern(text)) is not None and not MAY_BE_OPTION.match(names)}
        arguments[1:] = [patterns.get(text, word) for word, text in rest]
        unknown = UNKNOWN_WORD in arguments
        messages = list(message_files(arguments[1:])) if first in ('commit', 'merge', 'notes', 'tag') else []
        # Git reads such a message from what is piped or redirected into it. What a pipe holds can come from any command of
        # the call: a `cat` with no file passes on what the group or the shell around it was given.
        given = self.known if placed.piped else len(command.beside) > len(command.sets)
        if any(map(GIVEN_INPUT.fullmatch, messages)) and (not given or None in command.files):
            raise DisclosureError('ambiguous-git-command')
        if first in ('commit', 'push') or finishes(arguments):
            # What a push takes does not hang on its words. A registered private repository checks them itself.
            hidden_message = any(name and word.endswith(name) for name in messages for word in patterns.values())
            if None in options or (unknown and first != 'push') or hidden_message:
                raise DisclosureError('ambiguous-git-command')
            if not target.is_absolute():
                raise DisclosureError('ambiguous-git-directory')
            self.sends.append(Send(target, arguments, self.earlier, self.forced, any(map(SEVERAL.search, patterns.values()))))
            return
        if git_runs_a_text(arguments):
            # Git runs an alias, and `submodule foreach` and others run a command they are given.
            names_one = any(word in ('commit', 'push') or GOES_ON.fullmatch(word) for word in arguments[1:])
            runs = (names_one or COMMIT_OR_PUSH.search(first) is not None or hands_a_send(words, handed)
                    or (first == 'config' and 'alias.' in handed.lower()))
        else:
            runs = placed.passes and not self.shown and hands_a_send(words, handed)
        # A new repository takes files that the one around it ignores.
        forces = first == 'init' or forced_add(arguments)
        hidden = (first == UNKNOWN_WORD or (first in ('add', 'stage', *STOPPED) and unknown)
                  or (first in ('notes', 'tag') and unknown_message(arguments[1:], [text for _, text in rest])))
        if runs or hidden or (forces and self.branched):
            raise DisclosureError('ambiguous-git-command')
        self.forced = self.forced or forces
        self.earlier = True

    def program(self, words: list[str | None], written: list[str], placed: Placed) -> None:
        program, beside = words[0], placed.command.beside
        handed = ' '.join([*written[1:], *beside])
        # A setting such as `EDITOR=true` may stand in an `export` as it may before Git's name.
        settings = ' '.join([*(text for word, text in zip(words, written) if not PLAIN_VARIABLE.fullmatch(word or '')), *beside])
        if prints(words):
            refused = placed.passes and not self.shown and hands_a_send(words, handed)
        elif program in KEEPS:
            refused = not self.shown and hands_a_send(words, handed)
        else:
            refused = (program is None or '=' in program or program in NOT_FOLLOWED or names_git(program)
                       or not CHANGES_FOLDER.isdisjoint(words) or hands_a_send(words, handed)
                       or (program in SETS_VARIABLES and LEADS_ELSEWHERE.search(settings) is not None))
        if refused:
            raise DisclosureError('ambiguous-git-command')
        self.earlier = True


def staged_commands(index: DisclosureIndex, cwd: Path, texts: list[str]) -> None:
    checked: set[Path] = set()
    on_disk: set[tuple[Path, bool]] = set()
    for text in texts:
        if not holds_a_send(text):
            continue
        script = read_script(text)
        # The bash of a Mac looks for the end of a `$(cat <<'EOF' ... )` in its text, and may run what comes after it.
        if script is None or any(map(holds_a_send, script.in_words)):
            raise DisclosureError('ambiguous-git-command')
        for target, arguments, earlier, forced, several in Search(in_order(script, cwd)).sends:
            if arguments[0] != 'push' and forced:
                raise DisclosureError('ambiguous-git-command')
            if arguments[0] == 'commit':
                for name in message_files(arguments[1:]):
                    # Git reads the file in the folder it runs in, which `-C` sets apart from the call's own.
                    path = beside(name, target)
                    if name not in ('', '-') and path.exists():
                        index.scan_file(path.resolve())
            if arguments[0] == 'push' and str(target.resolve()) in index.private_github_repositories:
                positional = []
                for argument in arguments[1:]:
                    if argument.startswith('-'):
                        if argument not in {'-u', '--set-upstream', '--dry-run'}:
                            raise DisclosureError('private-repository-push-arguments')
                    else:
                        positional.append(argument)
                if positional and (positional[0] != 'origin' or any(
                        not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_./:+-]*', ref) or '://' in ref
                        for ref in positional[1:])):
                    raise DisclosureError('private-repository-push-arguments')
            if target not in checked:
                staged(index, target)
                checked.add(target)
            takes_more = arguments[0] != 'push' and (earlier or several or not (finishes(arguments) or index_only(arguments[1:])))
            if takes_more and (target, earlier) not in on_disk:
                unstaged(index, target, untracked=earlier)
                on_disk.add((target, earlier))


def as_one_line(payload: JsonValue) -> list[str]:
    """A command given as a list of words, written as the one line it runs as."""
    command = payload.get('command', payload.get('cmd')) if isinstance(payload, dict) else None
    if not isinstance(command, list):
        return []
    # A word that holds a commit of its own is a script or a message, read as its own text. Only its place is kept.
    return [shlex.join('x' if names_a_send(word) else word for word in command if isinstance(word, str))]


SHELL_TOOLS = {'bash', 'exec_command', 'shell_command', 'exec', 'js', 'run_code', 'run', 'monitor', 'shell', 'local_shell'}


def commit_texts(tool_name: str, tool_input: JsonValue, texts: list[str]) -> list[str]:
    """What the commit check reads: every text of a shell tool's call, and a list of words as its one line."""
    if called(tool_name) not in SHELL_TOOLS:
        return []
    # Claude Code shows a command's description to the user and runs none of it.
    if tool_name in {'Bash', 'Monitor'} and isinstance(tool_input, dict) and 'description' in tool_input:
        texts = decoded_strings({key: value for key, value in tool_input.items() if key != 'description'})
    return texts + as_one_line(tool_input)


def sends(tool_name: str, tool_input: JsonValue) -> bool:
    """Whether the commit check reads the call. A call whose text cannot be read counts: the guard refuses it."""
    try:
        return any(holds_a_send(text) for text in commit_texts(tool_name, tool_input, decoded_strings(tool_input)))
    except (DisclosureError, OSError, UnicodeError, ValueError, RecursionError):
        return True


def check_file(path: Path, index: DisclosureIndex, scanner: DisclosureIndex) -> None:
    """Refuse a private path and what the scanner finds in the file."""
    if withheld(path, index):
        raise DisclosureError('private-path-egress')
    path = path.resolve()
    if path.is_dir():
        return
    # The platform's exact null device cannot contain an attachment.
    # Do not exempt other devices, FIFOs or sockets.
    if path == Path(os.devnull) and stat.S_ISCHR(path.stat().st_mode):
        return
    scanner.scan_file(path)


def soonest(paths: Iterable[Path], index: DisclosureIndex) -> Iterator[Path]:
    """Private files first, which are refused by name, then the rest by size. Claude Code cuts a slow hook off and runs
    the call, so a file too large to read in time must not keep the ones beside it from their check."""
    others: list[Path] = []
    for path in paths:
        if withheld(path, index):
            yield path
        else:
            others.append(path)
    yield from sorted(others, key=lambda path: path.stat().st_size if path.exists() else 0)


def check_opened(index: DisclosureIndex, credentials: DisclosureIndex, texts: list[str], opened: list[list[Path]]) -> None:
    """Check a call that only works here, as each of its commands run alone."""
    # Private files are opened where they lie. A command that names one beside a file of another kind is refused.
    others = [files for files in opened if not all(private(path, index) for path in files)]
    for text in texts:
        (index if others or not any(opened) else credentials).scan(text)
    for path in soonest({path for files in others for path in files}, index):
        if path.exists() or withheld(path, index):
            check_file(path, index, credentials)


def guard(index: DisclosureIndex, cwd: Path, tool_name: str, tool_input: JsonValue) -> str:
    private_places.cache_clear()
    try:
        if isinstance(tool_input, dict) and isinstance(tool_input.get('workdir'), str):
            cwd = path_at(tool_input['workdir'], cwd)
        cwd = cwd.absolute()
        texts = decoded_strings(tool_input)
        credentials = DisclosureIndex(root=index.root)
        script = shell_script(tool_name, tool_input)
        # Empty also for a command that cannot be read for certain.
        commands = in_order(read_script(script), cwd)
        if private_operation(index, cwd, tool_name, tool_input, commands):
            for text in texts:
                credentials.scan(text)
            return ''
        opened = files_opened(index, cwd, commands, tool_name, tool_input)
        if opened is not None:
            check_opened(index, credentials, texts, opened)
        else:
            for text in texts:
                index.scan(text)
            edited = local_file_target(cwd, tool_name, tool_input, changing=True)
            local = local_files(cwd, tool_name, tool_input, lone_words(commands))
            # Claude Code hands a task to another agent on this computer, whose own calls are checked. It attaches no file.
            task = tool_name in {'Agent', 'Task'}
            for path in soonest(references(texts, commands, script, cwd, index), index):
                # A write or edit sends only its own text, so a file that text names is not attached.
                if (task or edited not in (None, path)) and not withheld(path, index):
                    continue
                if task and private(path, index):
                    continue
                # The text of the call is checked in full above. A file it only opens here keeps the credential check.
                check_file(path, index, credentials if path in local else index)
        staged_commands(index, cwd, commit_texts(tool_name, tool_input, texts))
        return ''
    except DisclosureError as error:
        return denial(error.category)
    except (OSError, UnicodeError, ValueError, RecursionError):
        return denial('tool-validation')
