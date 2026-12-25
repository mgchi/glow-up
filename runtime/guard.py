"""Keeps private notes and credentials out of what a call sends off this computer, and out of commits.

It refuses only what it found. A call that sends nothing passes at once.
"""

import os
import re
import shlex
import time
from collections.abc import Iterable, Iterator
from functools import cache
from itertools import chain, islice
from pathlib import Path

import credentials
from context_store import Problem, Settings
from shell import MARK, SHELLS, VERBS, Command, Shell, Word, located

SHELL_TOOLS = {'bash', 'exec_command', 'local_shell', 'monitor', 'shell', 'shell_command', 'write_stdin'}
# People read what goes out with these.
READ = set('gh glab hub jira linear mail mailx msmtp mutt sendmail slack twilio'.split())
SENDERS = READ | set('curl wget http https xh aria2c nc ncat netcat socat telnet ftp lftp sftp scp ssh rsync rclone croc wormhole cloudflared ngrok stripe sentry-cli '
                     'aws gcloud gsutil bq az azcopy s3cmd b2 doctl fly flyctl heroku vercel netlify wrangler supabase firebase railway osascript'.split())
# Another agent's client. It gets a prompt, and a file that a prompt names is not attached to it.
AGENTS = set('aider claude codex cursor-agent gemini llm opencode'.split())
INTERPRETER = re.compile(r'python[\d.]*|node|deno|bun|tsx|ts-node|ruby|perl|php|osascript')
KNOWN = re.compile('|'.join(map(re.escape, sorted(SENDERS | AGENTS | SHELLS | {'git', 'tee', 'cp', 'mv', 'open'}))) + f'|{INTERPRETER.pattern}')
# Code that opens a connection, or starts a program that does.
CODE = re.compile(rf'(?:run|call|check_\w+|[Pp]open|system|exec\w*|spawn\w*)\(\s*\[?\s*f?["\'`](?:{"|".join(sorted(SENDERS))})(?![\w-])'
                  r'|urlopen|urllib3?\.(?:request|PoolManager)|\brequests\.(?:get|post|put|patch|delete|request|Session)\b|\bhttpx\.|\baiohttp\.|http\.client'
                  r'|smtplib|ftplib|paramiko|\bfetch\(|\baxios[.(]|XMLHttpRequest|Net::HTTP|/dev/(?:tcp|udp)/|socket\.create_connection')
# A word without which a script needs no closer look.
MAY = re.compile(rf'(?<![\w-])(?:{"|".join(sorted(SENDERS | AGENTS))}|open|commit|push|tag|--continue)(?![\w-])|{CODE.pattern}')
# What becomes of an option's value: it `stays` on this computer, only `signs` in, or `says` something and names no file. Any other one goes out.
OPTIONS = {name: role for role, names in {
    'stays': 'ca-certificate cacert cert config cookie-jar dump-header env-file env-file-if-exists exclude exclude-from identity-file ignore ignore-file key kubeconfig netrc-file '
             'output output-dir output-document profile project region rsh',
    'signs': 'access-token api-key auth-token build-env-vars-file cert-key cookie env-vars-file environment header key-file oauth2-bearer password private-key '
             'proxy-user ssh-key-file token user',
    'says': 'description jq label message notes query search subject template title'}.items() for name in names.split()}
# The same for the letters of an option that take a value, where an empty role is none. In a program not listed here any letter may take one.
LETTERS = {
    'curl': {**dict.fromkeys('ACdeFhmPQrtTwXxyYz', ''), **dict.fromkeys('cDEKo', 'stays'), **dict.fromkeys('bHuU', 'signs')},
    'wget': {**dict.fromkeys('ABDeiIlQRtTUwX', ''), **dict.fromkeys('aoOP', 'stays')},
    'ssh': dict.fromkeys('BbcDEeFIiJLlmOopQRSWw', 'stays'), 'scp': dict.fromkeys('cDFiJloPSX', 'stays'), 'sftp': dict.fromkeys('BbcDFiJloPRsSX', 'stays'),
    'rsync': dict.fromkeys('BefMT', 'stays'), 'git': dict.fromkeys('cC', 'stays')}
OTHERS = {'*': '', 'o': 'stays', 'H': 'signs'}
SIGNS_IN = re.compile(r'(?i)\A(?:(?:proxy-)?authorization|[\w-]*-(?:key|token)):')
# A credential belongs in a store of secrets.
STORES = re.compile(r'\A(?:-\S+ (?:[^\s-]\S* )?){0,4}(?:[^\s-]\S* )?(?:[\w:-]*secrets?(?::\w+)*|secretsmanager|ssm|keyvault|env(?::\w+)?|variables|config:set|config appsettings|auth|login|configure)(?: |$)')
# Programs that copy files, each with how many words stand before the names.
COPIERS = {'scp': 0, 'rsync': 0, 'sftp': 0, 'aws s3': 2, 'gcloud storage': 2, **dict.fromkeys(('azcopy', 'b2', 'croc', 'gsutil', 'rclone', 's3cmd', 'wormhole'), 1)}
ELSEWHERE = re.compile(r'\A[^/\s]*:')
# A server on this computer.
HERE = r'(?:localhost|127(?:\.\d+){3}|\[::1\]|0\.0\.0\.0|host\.docker\.internal)(?=[:/?#]|$)(?![^/?#]*@)'
ADDRESSED = {'curl', 'wget', 'http', 'https', 'xh', 'nc', 'ncat', 'netcat', 'telnet', 'socat'}
SECRET_NAME = re.compile(r'(?i)key|token|secret|passw|credential')
# A variable or an output in the place of a key, as in `?key=$KEY` and `{"key": "$KEY"}`.
KEYED = re.compile(rf'(?:{SECRET_NAME.pattern})[\w-]{{0,40}}(?:=|["\']\s*:\s*)["\']?\ue000'.replace('(?i)', ''), re.IGNORECASE)
# What a call loads its variables from in code, how code takes such a file apart, and how it reads a variable.
LOADS = re.compile(r'(?:dotenv\w{0,20}+(?:(?:["\']\))?\.config)?|loadEnvFile|\.config(?=\(\s*\{\s*path\b))\((?:[^()\n]|\([^()\n]*\))*\)')
PARSES, READS_ENV = re.compile(r'(?:partition|split)\(\s*["\'/]=|=["\']?\((?:\.|\[|\\[Sw])'), re.compile(r'(?:environ|getenv|process\.env|\bENV\b)(?:\.(?:get|fetch)\b)?(?:[\[({."\']+(\w+))?')
# The texts in quotes that may name a file there.
LITERAL = re.compile(r'"((?:[^"\\\n]|\\.){0,500}+)"|\'((?:[^\'\\\n]|\\.){0,500}+)\'|`([^`\n]{0,500}+)`')
# Commands that print lines of a file as they are.
KEEPS = {'cat', 'head', 'sort', 'tail', 'tee', 'uniq'}
# The options of `grep` that change nothing in which lines it prints.
GREP, FLAGS = {'egrep', 'fgrep', 'grep', 'rg'}, re.compile(r'-(?:[EFGHINPachilnoqswxy]*e?|m\d+)|--(?:colou?r|only|ignore|no-|extended|fixed|perl|word|line|max)[\w=-]*')
JSON_ESCAPE = re.compile(r'\\(?:u([0-9a-fA-F]{4})|[nrt])')
MAX_DIFF = 12 * 1024 * 1024
# How long the notes may take to read, and Git to answer. The client lets a call through after ten seconds.
READ_SECONDS, GIT_SECONDS = 3.0, 4.0
ASIDE = ' If this is a mistake, the user can run it in a terminal of their own.'


class Refusal(Exception):
    """What a call would send that it must not. The text goes to the agent and never quotes what was found."""


def script_of(tool: str, payload: object) -> str | None:
    """The command of a shell tool's call. None for any other tool."""
    if tool.lower().split('__')[-1] not in SHELL_TOOLS or not isinstance(payload, dict):
        return None
    command = payload.get('command', payload.get('cmd', payload.get('chars', '')))
    if isinstance(command, list):
        words = [word for word in command if isinstance(word, str)]
        # As in `["bash", "-lc", <script>]`.
        command = words[2] if len(words) == 3 and re.fullmatch('-[il]*c', words[1]) else shlex.join(words)
    return command if isinstance(command, str) else ''


def strings(value: object, name: str = '') -> Iterator[tuple[str, str]]:
    """Each text of a call, with the name of the argument it is in."""
    if isinstance(value, str):
        yield name, value
    elif isinstance(value, (list, dict)):
        for key, child in value.items() if isinstance(value, dict) else ((name, child) for child in value):
            yield from strings(child, key)


def plain(text: str) -> str:
    """A text without the escapes that JSON and URLs put between words."""
    if '\\' in text:
        text = JSON_ESCAPE.sub(lambda match: chr(int(match[1], 16)) if match[1] else ' ', text)
    if '%' in text:
        from urllib.parse import unquote
        text = unquote(text)
    return text


def names_in(value: str) -> list[str]:
    """What a word may name, as in `file=@notes.md;type=text/plain` and `-qFnotes.md`. A path that stands in a longer text names nothing."""
    parts = re.split('=[@<]|[=@;]', value)[1:] if re.search(r'\s', value) else re.split(r'[=@,;<>()\[\]{}\'"`|&]+', value)
    return [value, *parts, *([value[at:] for at in range(2, 6)] if re.match(r'-\w.', value) else [])]


# Many commands may run the same code.
@cache
def connects(code: str) -> bool:
    """Whether code opens a connection to another computer."""
    hosts = re.findall(r'https?://([^\s"\'`]*)', code)
    return bool(CODE.search(code)) and not (hosts and all(re.match(HERE, host) for host in hosts))


@cache
def names_in_code(code: str) -> list[tuple[str, str]]:
    """All that code may name, each with its role."""
    texts = [''.join(literal) for literal in LITERAL.findall(LOADS.sub(' ', code))]
    names = [name for text in texts for part in (text, *(text.split() if KNOWN.fullmatch(text.split(' ')[0]) else ())) for name in names_in(part)]
    # Code that takes a file of variables apart looks for a key.
    keys = PARSES.search(code)
    return [('signs' if keys and '.env' in name else 'goes', name) for name in dict.fromkeys(names)]


def roles(words: Iterable[Word], letters: dict[str, str], options: dict[str, str] = OPTIONS, rest: str = 'goes') -> Iterator[tuple[Word, str, str]]:
    """Each word of a command with what becomes of it, and the options it sets."""
    following = ''
    for word in words:
        value, role, flags = word.value, following or rest, ''
        if following:
            following = ''
        elif option := re.match(r'(--[\w-]+)(=?)', value):
            flags, named = option[1], options.get(option[1][2:], '')
            role, following = (named or role, '') if option[2] else (role, named)
        elif value[:1] == '-':
            for at, letter in enumerate(value[1:], 2):
                named = letters.get(letter, letters.get('*'))
                if named is not None:
                    role, following = (named or role, '') if value[at:] else (role, named)
                    break
                flags += letter
        elif SIGNS_IN.match(value):
            role = 'signs'
        if role == 'says' and re.search('(?:^|=)fileb?://', value):
            role = 'goes'
        yield word, role, flags


def roles_of(command: Command, keys: bool = False) -> list[tuple[Word, str]]:
    # The files that `ssh` is told of lie on the other computer.
    rest = 'says' if command.program == 'ssh' else 'goes'
    return [(word, 'signs' if keys and role == 'goes' and KEYED.search(word.value) else role)
            for word, role, _ in roles(command.words, LETTERS.get(command.program, OTHERS), rest=rest)]


def names_copied(command: Command) -> list[Word] | None:
    """What a program that copies files is told to copy, and as the last one where to. None for any other program."""
    words = [word for word, role in roles_of(command) if role == 'goes' and (word.value[:1] != '-' or word.value == '-')]
    skip = COPIERS.get(command.program, COPIERS.get(f'{command.program} {words[0].value}') if words else None)
    return None if skip is None else words[skip:]


class Flow:
    """All that reaches some commands: what their words say, and the words that may name a file they send."""

    def __init__(self, shell: Shell, keys: bool = False) -> None:
        self.shell, self.keys = shell, keys  # `keys` is whether a key that the call reads from a file may be on its way to its own service.
        self.texts: list[str] = []
        self.names: list[tuple[Word, str, Command]] = []
        self.code: list[Command] = []
        self.seen: set[tuple[int, str]] = set()

    def take(self, command: Command, role: str) -> None:
        """Take in a command with all that it says and reads."""
        if (id(command), role) not in self.seen:
            self.follow([(command, role, command)])
            self.input(command, role)

    def input(self, command: Command | None, role: str) -> None:
        """Take in what a command reads: its own input, or else all that the commands before it in a pipe print."""
        while command:
            self.follow([(word, role, command) for word in (*command.reads, *command.given)])
            if not command.source:
                # A command in a group reads what the group reads.
                command = command.parent
            elif (id(command.source), role) in self.seen:
                break
            else:
                command = command.source
                self.follow([(command, role, command)])

    def follow(self, found: list[tuple[Command | Word, str, Command]]) -> None:
        """Take in words and commands, with the commands inside them and the variables they use."""
        todo = found[::-1]
        while todo:
            thing, role, command = todo.pop()
            if (id(thing), role) in self.seen:
                continue
            self.seen.add((id(thing), role))
            if isinstance(thing, Command):
                if role == 'goes':
                    self.code.append(thing)
                more = [(word, 'signs', thing) for word in (*thing.before, *(word for _, word in thing.sets))]
                more += [(word, own if role == 'goes' or own == 'stays' or (role, own) == ('says', 'signs') else role, thing) for word, own in roles_of(thing, self.keys)]
                more += [*((word, role, thing) for word in (*thing.reads, *thing.given)), *((one, role, one) for one in thing.group)]
            else:
                self.texts.append(thing.value)
                if role == 'stays':
                    continue
                if role != 'says':
                    self.names.append((thing, role, command))
                way = 'signs' if role == 'signs' else 'goes'
                more = [(one, way, one) for one in thing.inner] if (id(thing.inner), way) not in self.seen else []
                self.seen.add((id(thing.inner), way))
                # What a variable names is looked up where it stands.
                more += [(word, 'signs' if role == 'signs' or self.keys and word.inner and SECRET_NAME.search(name) else 'says', command)
                         for name in dict.fromkeys(MARK.findall(thing.value)) for word in self.shell.values.get(name, ())]
            todo += more[::-1]


class Guard:
    def __init__(self, settings: Settings, cwd: Path) -> None:
        self.settings, self.cwd = settings, str(cwd)
        self.unfinished = ''
        self.folders = {os.path.realpath(folder) for folder in settings.private_folders()}
        self.files = {os.path.realpath(file) for file in settings.private_files()}
        self.made: set[str] = set()  # The folders that the call makes a repository in,
        self.tops: dict[tuple, tuple[str, bool, bool]] = {}  # what Git said about others,
        self.matches: dict[str, list[str]] = {}  # and the files that each pattern stands for.
        self.lines: dict[Command | None, str] = {}  # A pattern for the lines that are taken from what each command prints, empty for any.
        self.passages = None

    def private(self, real: str) -> bool:
        return real in self.files or any(real == folder or real.startswith(folder + '/') for folder in self.folders)

    def passages_in(self, text: str) -> dict[int, str]:
        """Each passage of the notes in a text, with the note it is from."""
        # A passage is at least this long, and one in Chinese the shortest.
        if len(text) < (120 if text.isascii() else 40) or self.passages is False:
            return {}
        import sqlite3
        from passages import INDEX, Passages
        try:
            if self.passages is None:
                self.passages = Passages(self.settings)
                if not self.passages.update(time.monotonic() + READ_SECONDS):
                    self.unfinished = 'Glow Up is still reading your notes for its guard, so this call was checked against a part of them.'
            return self.passages.found(text)
        except (sqlite3.Error, Problem) as error:
            if type(error) is sqlite3.DatabaseError:
                # The index is damaged. The notes hold all that was in it, so it is made anew.
                for file in self.settings.path.parent.glob(f'{INDEX}*'):
                    file.unlink(missing_ok=True)
                self.passages = None
                return self.passages_in(text)
            self.passages = False
            self.unfinished = f'Glow Up could not read its index of your notes ({error}), so this call was checked for credentials and private files only.'
            return {}

    def scan(self, text: str, what: str) -> None:
        self.scan_credentials(text, what)
        self.scan_passages(text, what)

    def scan_credentials(self, text: str, what: str) -> None:
        for kind in credentials.found(text).values():
            raise Refusal(f'{what} holds {kind}. Use a variable or the tool\'s own sign-in in its place.')

    def scan_passages(self, text: str, what: str) -> None:
        for note in self.passages_in(plain(text)).values():
            raise Refusal(f'{what} holds a passage from {note}, which is private. Say it without the private details, or leave it out.')

    def text_of(self, path: str) -> str:
        """What a file says, as far as there is time to read it."""
        from passages import LARGEST, text_of
        text = text_of(Path(path))
        if text and os.path.getsize(path) > LARGEST:
            self.unfinished = f'{path} is too large to read whole in time, so the guard of Glow Up read only its start.'
        return text

    def named(self, names: Iterable[tuple[str, str]]) -> Iterator[tuple[str, bool]]:
        """Each file or private path that a word names in a folder, with whether it is private."""
        seen: set[str] = set()
        for word, folder in names:
            word = re.sub(r'\Afileb?://', '', word)
            if not word or len(word) > 1024 or '\0' in word or '\n' in word:
                continue
            full = word[0] in '/~'
            path = os.path.expanduser(word) if full else f'{folder}/{word}'
            if path in seen:
                continue
            seen.add(path)
            # A private file that is not there yet, or a pattern for several, is refused as well when its full path is given.
            # Most words name nothing, and to follow the links of a path takes longer than to look for it. A folder that the command
            # makes first is not there yet.
            if full or os.path.exists(path) or '..' in word and os.path.exists(os.path.normpath(path)):
                real = os.path.realpath(path)
                if self.private(real):
                    yield real, True
                elif os.path.isfile(real):
                    yield real, False

    def values(self, words: Iterable[tuple[Word, Command]]) -> Iterator[tuple[str, str]]:
        """All that some words may name, each with the folder it is named from. A script may hold the same word a thousand times."""
        for written, pattern, folder in dict.fromkeys((word.value, word.pattern, folder) for word, command in words for folder in command.folders):
            for value in self.shell.expand(Word(written, pattern), folder):
                names = names_in(value)
                yield from ((name, folder) for name in names)
                # A variable may hold a pattern. To follow one through many folders takes too long.
                for name in names if MARK.search(written) else names[:pattern]:
                    if len(name) < 1024 and 0 < len(re.findall(r'[*?\[][^/]*', name)) < 3:
                        if (path := located(name, folder)) not in self.matches:
                            from glob import iglob
                            self.matches[path] = list(islice(iglob(path), 200))
                        yield from ((name, folder) for name in self.matches[path])

    def code_of(self, command: Command) -> list[str]:
        """The code that a call gives to an interpreter, or wrote to a file that it runs."""
        words = command.words
        if not INTERPRETER.fullmatch(command.program):
            # As in `uv run - <<EOF`.
            return [*(self.shell.fed(command) if command.before and not command.program else ()), *self.shell.written(command, command.main)]
        code = [value for option, word in zip(words, words[1:]) if re.fullmatch(r'-\w*[ceprE]|--(?:eval|print)|eval', option.value) for value in self.shell.expand(word)]
        # As in `bun run send.ts`.
        return [*code, *self.shell.fed(command), *self.shell.written(command, next((word for word in words if word.value[:1] != '-' and word.value not in VERBS), None))]

    def picked(self, command: Command) -> str:
        """A pattern for the lines that a `grep` lets through."""
        words = [self.shell.expand(word) for word in command.words] if command.program in GREP else []
        if any(value[:1] == '-' and not FLAGS.fullmatch(value) for values in words for value in values):
            return ''
        patterns = [after for flag, after in zip(words, words[1:]) if re.fullmatch(r'-\w*e', flag[0])] or [values for values in words if values[0][:1] != '-'][:1]
        # Each line that matches holds a word of the pattern, unless that word is optional, or the group it stands in.
        found = [[] if re.search(rf'{MARK.pattern}|\)\\?[?*{{]', part) else re.findall(r'\w{3,}', re.sub(r'\\.|\[[^\]]*\]|\w[?*{]', ' ', part))
                 for values in patterns for value in values for part in re.split(r'\\?\|', value)]
        return '|'.join(word for words in found for word in words) if all(found) else ''

    def way_of(self, command: Command | None, role: str) -> str:
        """The role of what a command writes to a file with this one. It may hold lines of the files which it names, or the ones before it in a pipe."""
        while command and (command.program in {*KEEPS, 'cp', 'mv'} or self.lines.get(command)):
            command = command.source
        return role if command is None else 'stays' if command.program not in ('echo', 'printf') else 'says' if role == 'goes' else role

    def names_in_code(self, commands: Iterable[Command]) -> Iterator[tuple[str, tuple[str, str]]]:
        """All that the code of some commands may name, each with its role."""
        codes = dict.fromkeys((code, folder) for command in commands for code in self.code_of(command) for folder in command.folders)
        return ((role, (name, folder)) for code, folder in codes for role, name in names_in_code(code))

    def sends(self, command: Command) -> bool:
        """Whether a command can send something off this computer."""
        program = command.program
        if any(word.value.startswith(('/dev/tcp/', '/dev/udp/')) for word in (*command.reads, *command.writes)) or any(map(connects, self.code_of(command))):
            return True
        if program == 'open' or program in ADDRESSED:
            values = [self.shell.expand(word)[0] for word in command.words]
            if program == 'open':
                return any(re.match('https?:|mailto:', value) for value in values)
            if any(re.match(rf'(?:https?://)?{HERE}', value) for value in values):
                return any(re.match(rf'https?://(?!{HERE})|{MARK.pattern}', value) for value in values)
        if (copied := names_copied(command)) is not None:
            # Files are fetched when the first name is the one that lies elsewhere.
            away = next((at for at, word in enumerate(copied) if ELSEWHERE.match(self.shell.expand(word)[0])), None)
            return program != 'rsync' if away is None else away > 0 or len(copied) == 1 and bool(command.source or command.reads or command.given)
        return program in SENDERS or program in AGENTS

    def files_of(self, flow: Flow) -> dict[str, set[tuple[str, str]]]:
        """The files that a flow names, each with the roles of the words that do, and the lines that are taken from it."""
        found: dict[str, set[tuple[str, str]]] = {}
        while flow.names or flow.code:
            names, code, flow.names, flow.code = flow.names, flow.code, [], []
            words: dict[tuple[str, str], list[tuple[Word, Command]]] = {}
            for word, role, command in names:
                words.setdefault((role, self.lines.get(command, '')), []).append((word, command))
            values = {way: [*self.values(those)] for way, those in words.items()}
            for role, value in self.names_in_code(code):
                values.setdefault((role, ''), []).append(value)
            # A script that runs by its own name.
            flow.texts += [text for command in code for text in self.shell.written(command, command.main)]
            for text, command in {text: command for command in code for text in self.code_of(command)}.items():
                # Code that takes the whole environment may use any variable that it names.
                named = READS_ENV.findall(text)
                used = sorted({*(named if all(named) else re.findall(r'\w+', text))} & self.shell.values.keys())
                flow.follow([(word, 'signs' if SECRET_NAME.search(name) else 'says', command) for name in used for word in self.shell.values[name]])
            for way, named in values.items():
                for name, folder in dict.fromkeys(named):
                    for writer in self.shell.wrote.get(located(name, folder), ()) if self.shell.wrote and len(name) < 1024 else ():
                        # The call writes this file first.
                        flow.take(writer, self.way_of(writer, way[0]))
                for path, _ in self.named(named):
                    found.setdefault(path, set()).add(way)
        return found

    def check_flow(self, flow: Flow, *, notes: bool = True) -> None:
        """Refuse a flow that holds a credential, or a passage of the notes where those may not go."""
        files = self.files_of(flow)
        text = ' \0 '.join(dict.fromkeys(flow.texts))
        # The index of the notes takes the most time, so what needs none comes first.
        self.scan_credentials(text, 'The command')
        if notes:
            self.scan_passages(text, 'The command')
        for path, ways in files.items():
            text, what = self.text_of(path), f'{path}, which the call names,'
            if lines := {lines for role, lines in ways if role == 'goes'}:
                self.scan_credentials(text if '' in lines else '\n'.join(line for line in text.split('\n') if re.search('|'.join(lines), line, re.IGNORECASE)), what)
            if notes:
                self.scan_passages(text, what)

    def check_folders(self, sending: list[Command]) -> None:
        """A folder is copied with all that lies in it."""
        copied, seen = [(word, command) for command in sending for word in (names_copied(command) or [])[:-1]], set()
        for command in sending:
            while (command := command.source) and command not in seen:
                seen.add(command)
                copied += [(word, command) for word in command.words if command.program in ('tar', 'zip')]
        for name, folder in dict.fromkeys(self.values(copied)):
            real = os.path.realpath(located(name, folder)) if name and len(name) < 1024 and '\0' not in name else ''
            if real and any(private.startswith(f'{real.rstrip("/")}/') for private in self.folders):
                raise Refusal(f'The command can send something and names {real}, which holds a private folder. Name each thing that should go.')

    def check_shell(self, script: str) -> None:
        self.shell = shell = Shell(script, self.cwd, KNOWN)
        if shell.room <= 0:
            self.unfinished = 'This script runs more than Glow Up can follow in time, so its guard read only a part of it.'
        sending, flows = [command for command in shell.runs if self.sends(command)], (Flow(shell), Flow(shell, True))
        for command in reversed(shell.runs):
            passes_on = command.program in {*KEEPS, 'cut'} and not command.writes
            self.lines[command] = self.lines.get(command.reader, '') if passes_on else self.picked(command)
        if sending:
            # A `cd` reads no file, and what `source` loads stays in the shell.
            readers = [command for command in shell.runs if command.program not in ('cd', 'pushd', 'source', '.')]
            words = ((word, command) for command in readers
                     for word in (*command.before, *(word for word, role in roles_of(command) if role in ('goes', 'signs')), *command.reads))
            for path, private in self.named(chain(self.values(words), (name for _, name in self.names_in_code(readers)))):
                if private:
                    raise Refusal(f'The command can send something and names {path}, which is private. '
                                  'Read a private file in a call of its own, and attach only files that lie outside the private folder.')
        for command in sending:
            stored = command.program not in LETTERS and STORES.match(' '.join(word.value for word in command.words[:12]))
            flows[command.program not in READ].take(command, 'stays' if command.program in AGENTS else 'signs' if stored else 'goes')
        for flow in flows:
            self.check_flow(flow)
        self.check_folders(sending)
        if any(command.program in ('git', 'gh') for command in shell.runs):
            from commits import check_git
            check_git(self, shell)

    def check_other(self, payload: object) -> None:
        texts = list(strings(payload))
        for _, text in texts:
            self.scan(text, 'The call')
        # A lone word, such as the subject of a search, names a file only where the call says so.
        names = [text for name, text in texts if len(text) < 1024 and (re.search('[./]', text) or re.search('(?i)file|path|attach', name))]
        for path, private in self.named((name, self.cwd) for name in names):
            if private:
                raise Refusal(f'The call goes to a tool that can send and names {path}, which is private.')
            self.scan(self.text_of(path), f'{path}, which the call names,')


def own_save(script: str, command: Path) -> bool:
    """Whether a command does nothing but save a line with Glow Up, which asks for no permission."""
    if 'remember' not in script or len(script) > 10_000:
        return False
    lexer = shlex.shlex(script, posix=True, punctuation_chars=True)
    lexer.whitespace_split, lexer.commenters = True, ''
    try:
        words = list(lexer)
    except ValueError:
        return False
    return (words[:2] in ([str(command), 'remember'], [command.name, 'remember']) and not re.search(r'[$`\n]', script)
            and not any(set(word) <= set('();<>|&') for word in words))


def decide(settings_path: Path, cwd: Path, tool: str, payload: object, command: Path) -> tuple[str, str]:
    """What to do with a call, as `deny`, `allow` or nothing, and why. `allow` skips the client's own question."""
    script = script_of(tool, payload)
    # The shell of an MCP server may run on another computer.
    remote = '__' in tool
    if script is not None and not remote:
        if own_save(script, command):
            return 'allow', 'Glow Up saves a line that the user typed.'
        if not MAY.search(script):
            return '', ''
    try:
        guard = Guard(Settings(settings_path), cwd)
        if script is None or remote:
            guard.check_other(payload)
        if script is not None:
            guard.check_shell(script)
    except Refusal as refusal:
        return 'deny', f'Glow Up stopped this call. {refusal}{ASIDE}'
    except Problem as error:
        return 'deny', f'Glow Up cannot check what this call sends. {error}'
    return '', guard.unfinished
