"""What Glow Up does when a client calls one of its hooks. A tool call waits for this, so it loads only what an event needs."""

import json
import os
import re
import signal
import sys
import time
from pathlib import Path

# The client's own tools that send nothing, or only to another agent of the user. A shell command is looked at more closely, and every other tool may send.
LOCAL = {'Agent', 'AskUserQuestion', 'BashOutput', 'CronCreate', 'CronDelete', 'CronList', 'Edit', 'EnterPlanMode', 'EnterWorktree',
         'ExitPlanMode', 'ExitWorktree', 'Glob', 'Grep', 'KillBash', 'KillShell', 'LS', 'LSP', 'ListAgents', 'ListMcpResourcesTool',
         'MultiEdit', 'NotebookEdit', 'NotebookRead', 'Read', 'ReportFindings', 'ScheduleWakeup', 'SendMessage', 'Skill', 'StructuredOutput',
         'Task', 'TaskCreate', 'TaskGet', 'TaskList', 'TaskOutput', 'TaskStop', 'TaskUpdate', 'TeamCreate', 'TeamDelete', 'TodoRead',
         'TodoWrite', 'ToolSearch', 'Workflow', 'Write', 'apply_patch', 'close_agent', 'list_dir', 'read_file', 'request_user_input',
         'resume_agent', 'send_input', 'spawn_agent', 'update_plan', 'view_image', 'wait'}
# The client lets a call through when a hook takes ten seconds.
SECONDS = 7.0
# A client reports a finished background task as a prompt that nobody typed.
NOTICE = re.compile(r'\s*(?:<task-notification>.*?</task-notification>\s*)++', re.DOTALL)


class OutOfTime(Exception):
    pass


def cli() -> Path:
    from context_store import installed_home
    return installed_home() / '.local/bin/glow-up'


def said(event: str, **fields: str) -> dict:
    return {'hookSpecificOutput': {'hookEventName': event, **fields}}


def before_tool(settings_path: Path, event: dict, folder: Path, client: str, started: float) -> dict | None:
    tool = event.get('tool_name') or ''
    if tool in LOCAL:
        return None
    from guard import decide

    def late(*_: object) -> None:
        raise OutOfTime

    before = signal.signal(signal.SIGALRM, late)
    signal.setitimer(signal.ITIMER_REAL, max(0.1, SECONDS - (time.monotonic() - started)))
    try:
        verdict, reason = decide(settings_path, folder, tool, event.get('tool_input'), cli())
    except OutOfTime:
        verdict, reason = '', 'Glow Up ran out of time before it had checked all of this call.'
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)
    if verdict == 'allow' and client != 'claude':
        # Codex takes this answer for a failure of the hook, and asks the user as its own settings say.
        return None
    if verdict:
        return said('PreToolUse', permissionDecision=verdict, permissionDecisionReason=reason)
    return {'systemMessage': reason} if reason else None


def at_start(settings_path: Path, event: dict, folder: Path, client: str) -> dict | None:
    from context_store import Settings, Store
    from session_text import parts, scopes
    settings = Settings(settings_path)
    store = Store(settings)
    store.mark(f'seen:{client}')
    first, rest = parts(settings, store, folder, str(cli()))
    if rest:
        store.mark(f'rest:{event.get("session_id")}')
    told = list(settings.warnings)
    if event.get('source') == 'startup' and not settings.excludes(folder):
        project = settings.project_at(folder)
        if count := len(store.lines(*scopes(project))):
            told.append(f'Glow Up: {count} saved line{"s" * (count > 1)}' + (f' for {project.slug}.' if project else '.'))
    return {**(said('SessionStart', additionalContext=first) if first else {}), **({'systemMessage': '\n'.join(told)} if told else {})}


def at_prompt(settings_path: Path, event: dict, folder: Path) -> dict | None:
    prompt = event.get('prompt') or ''
    if NOTICE.fullmatch(prompt):
        return None
    from context_store import Settings, Store
    settings = Settings(settings_path)
    store = Store(settings)
    if prompt.strip() and not settings.excludes(folder):
        store.record_prompt(prompt)
    if not store.take_mark(f'rest:{event.get("session_id")}'):
        return None
    from session_text import parts
    rest = parts(settings, store, folder, str(cli()))[1]
    return said('UserPromptSubmit', additionalContext=rest) if rest else None


def answer(settings_path: Path, client: str, event: dict, started: float) -> dict | None:
    name, folder, handoff = event.get('hook_event_name'), Path(event.get('cwd') or os.getcwd()), None
    if client == 'claude' and os.environ.get('CONDUCTOR_WORKSPACE_ID') and not event.get('agent_id'):
        # A subagent's turns do not count against the chat's cap, so only the main agent hands off.
        from addons.conductor import turn_handoff
        handoff = turn_handoff.answer(settings_path, event, bool(NOTICE.fullmatch(event.get('prompt') or '')))
    if name == 'PreToolUse':
        guarded = before_tool(settings_path, event, folder, client, started)
        # What the guard found comes first: a call that is only put off may be made again.
        refused = (guarded or {}).get('hookSpecificOutput', {}).get('permissionDecision') == 'deny'
        return guarded if refused else handoff or guarded
    if handoff or os.environ.get('AGENT_CONTEXT_WORKER') == '1':
        return handoff
    if name == 'SessionStart':
        return at_start(settings_path, event, folder, client)
    return at_prompt(settings_path, event, folder) if name == 'UserPromptSubmit' else None


def main(settings_path: Path, arguments: list[str]) -> int:
    started = time.monotonic()
    client = arguments[1] if arguments[:1] == ['--client'] and len(arguments) > 1 else ''
    try:
        reply = answer(settings_path, client, json.load(sys.stdin), started)
    except Exception as error:
        # Nothing here may stop a session. The person is told what to fix.
        reply = {'systemMessage': f'Glow Up could not do its part here. {error or type(error).__name__} glow-up status shows what to fix.'}
    if reply:
        print(json.dumps(reply), flush=True)
    return 0
