"""Asks another model a question, in a session of its own that has no tools and keeps nothing."""

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from context_store import Problem, Project, Settings
from credentials import redact

# Change a default here, and nowhere else.
DEFAULTS = {'claude': {'model': 'claude-fable-5-2', 'effort': 'max'}, 'codex': {'model': 'gpt-6.3-astra', 'effort': 'max'}}
NAMES = {'claude': 'Claude', 'codex': 'Codex'}
EFFORTS = ('low', 'medium', 'high', 'xhigh', 'max')
MODEL = re.compile(r'[\w./:-]{1,128}')
TIMEOUT = 480
LONGEST = 400_000
# Starts a client with the question in the file `$0`, and ends it with all it started once the command that asked is gone: it would go on as
# a paid call. Standard input is a pipe from that command, which closes even when the command is killed.
KEEPER = '''exec 3<&0
"$@" <"$0" 3<&- &
client=$!
(read -r _ <&3; kill -9 0) &
wait $client'''
# What Codex could act with, or tell the model about this computer.
CODEX_FEATURES = ('shell_tool', 'unified_exec', 'shell_snapshot', 'code_mode_host', 'code_mode', 'multi_agent', 'multi_agent_v2', 'apps', 'plugins',
                  'remote_plugin', 'hooks', 'browser_use', 'browser_use_external', 'computer_use', 'in_app_browser', 'in_app_local_automation',
                  'image_generation', 'view_image', 'goals', 'sleep_tool', 'skill_search', 'skill_mcp_dependency_install', 'memories', 'tool_suggest',
                  'daemon_auto_start')


def choice(settings: Settings, project: Project | None, name: str, given: dict[str, str | None]) -> dict[str, str]:
    """The model and effort for one call: what the call says, then the project's choice, the settings and the default."""
    chosen = dict(DEFAULTS[name])
    saved = settings.raw.get('ask')
    for source in (saved.get(name) if isinstance(saved, dict) else None, (project.overrides if project else {}).get(name), given):
        if isinstance(source, dict):
            # Earlier releases wrote `toolkit-default` for a value that follows the default.
            chosen.update((key, source[key]) for key in ('model', 'effort') if source.get(key) not in (None, '', 'toolkit-default'))
    if not isinstance(chosen['model'], str) or not MODEL.fullmatch(chosen['model']) or chosen['effort'] not in EFFORTS:
        raise Problem(f'The model or effort for {NAMES[name]} is not one it can take. Efforts are {", ".join(EFFORTS)}. See glow-up config show.')
    return chosen


def arguments(name: str, model: str, effort: str, answer: Path) -> list[str]:
    if name == 'claude':
        return ['claude', '-p', '--no-session-persistence', '--model', model, '--effort', effort, '--safe-mode', '--tools', '',
                '--strict-mcp-config', '--mcp-config', '{"mcpServers": {}}', '--output-format', 'json']
    settings = (f'model_reasoning_effort={json.dumps(effort)}', 'approval_policy="never"', 'web_search="disabled"', 'mcp_servers={}', 'project_doc_max_bytes=0')
    return ['codex', 'exec', '--ignore-user-config', '--skip-git-repo-check', '--ephemeral', '--sandbox', 'read-only', '--model', model,
            '--output-last-message', str(answer), *(word for setting in settings for word in ('-c', setting)),
            *(word for feature in CODEX_FEATURES for word in ('--disable', feature)), '-']


def told(name: str, output: str, answer: Path) -> tuple[str, str]:
    """The answer a client gave, or what it says went wrong. Each is empty when there is none."""
    if name == 'codex':
        return (answer.read_text(encoding='utf-8').strip() if answer.is_file() else ''), ''
    try:
        events = json.loads(output)
    except ValueError:
        return '', ''
    result = next((event for event in reversed(events) if event.get('type') == 'result'), {}) if isinstance(events, list) else events
    text = result['result'].strip() if isinstance(result.get('result'), str) else ''
    return ('', text) if result.get('is_error') else (text, '')


def start(name: str, model: str, effort: str, folder: Path) -> subprocess.Popen[bytes] | None:
    """Give a client the question. It runs in an empty folder, so that it finds no instructions and no files of a project."""
    environment = {key: value for key, value in os.environ.items() if key not in ('CLAUDECODE', 'CLAUDE_CODE_ENTRYPOINT', 'CLAUDE_CODE_SSE_PORT')}
    environment['AGENT_CONTEXT_WORKER'] = '1'
    if not shutil.which(name):
        return None
    (folder / name).mkdir()
    with (folder / f'{name}.out').open('wb') as output, (folder / f'{name}.err').open('wb') as errors:
        return subprocess.Popen(['/bin/sh', '-c', KEEPER, str(folder / 'question'), *arguments(name, model, effort, folder / f'{name}.answer')],
                                cwd=folder / name, env=environment, stdin=subprocess.PIPE, stdout=output, stderr=errors, start_new_session=True)


def reply(name: str, process: subprocess.Popen[bytes] | None, folder: Path, timeout: float) -> tuple[bool, str]:
    """What a client answered, or why there is no answer."""
    if process is None:
        return False, f'The `{name}` command could not start. Install {NAMES[name]} and sign in to it first.'
    if process.returncode is None:
        return False, f'No answer within {timeout:g} seconds. Set a longer --timeout or a lower --effort.'
    output, errors = ((folder / f'{name}.{part}').read_text(encoding='utf-8', errors='replace') for part in ('out', 'err'))
    text, wrong = told(name, output, folder / f'{name}.answer')
    if text and not process.returncode:
        return True, text
    reason = redact(wrong or errors.strip() or output.strip())[-600:]
    return False, f'{NAMES[name]} gave no answer (exit code {process.returncode}).' + (f' It said: {reason}' if reason else '')


def ask(chosen: dict[str, dict[str, str]], question: str, timeout: float, say: Callable[[str, str], None]) -> bool:
    """Ask each client at the same time and tell each reply as soon as it is there. Whether one of them is an answer."""
    # A signal only leaves a note, so none can come between the start of a client and the record of it. One that `nohup` or a shell has this
    # command ignore stays ignored.
    stopped: list[int] = []
    before = {number: signal.signal(number, lambda number, _: stopped.append(number)) for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
              if signal.getsignal(number) != signal.SIG_IGN}
    started: dict[str, subprocess.Popen[bytes] | None] = {}
    answered = False
    try:
        with tempfile.TemporaryDirectory(prefix='glow-up-ask-') as base:
            folder = Path(base)
            (folder / 'question').write_text(question, encoding='utf-8')
            try:
                for name, model in chosen.items():
                    started[name] = start(name, **model, folder=folder)
                waiting, until = dict(started), time.monotonic() + timeout
                while waiting and not stopped:
                    for name, process in list(waiting.items()):
                        if process is None or process.poll() is not None or time.monotonic() > until:
                            good, text = reply(name, waiting.pop(name), folder, timeout)
                            say(name, text)
                            answered |= good
                    time.sleep(0.05)
                if stopped:
                    raise KeyboardInterrupt
                return answered
            finally:
                for process in filter(None, started.values()):
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.killpg(process.pid, signal.SIGKILL)
                    process.communicate()
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def opinions(settings: Settings, folder: Path, who: str, question: str, given: dict[str, str | None], timeout: float | None,
             say: Callable[[str], None]) -> bool:
    """Tell each answer as text. Whether there is one at all."""
    question = question.strip()
    if not question:
        raise Problem('Put the question on standard input, or name a file with --file.')
    if len(question) > LONGEST:
        raise Problem(f'Keep the question under {LONGEST:,} characters.')
    from guard import Guard, Refusal
    guard = Guard(settings, folder)
    try:
        guard.scan(question, 'The question')
    except Refusal as refusal:
        raise Problem(f'Glow Up did not send this. {refusal}') from None
    project = settings.project_at(folder)
    names = list(DEFAULTS) if who == 'both' else [who]
    chosen = {name: choice(settings, project, name, given) for name in names}
    saved = settings.raw.get('ask')
    limit = timeout or (saved.get('timeout') if isinstance(saved, dict) else None) or TIMEOUT
    return ask(chosen, question, limit, lambda name, text: say(f'## {NAMES[name]} ({chosen[name]["model"]}, {chosen[name]["effort"]} effort)\n\n{text}\n'))
