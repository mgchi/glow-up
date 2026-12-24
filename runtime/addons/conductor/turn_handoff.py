"""Hand a long Conductor turn to a fresh one before Claude Code's turn cap ends it."""

import hashlib
import os
import re
import sqlite3
import subprocess
import time
from collections import namedtuple
from pathlib import Path

from context_store import Problem, Settings, Store

# A background task that finishes after its turn ended starts a new turn, and each turn has its own cap.
SLEEP = 60
MAX_HANDOFFS = 10
ARM = (f"run `sleep {SLEEP}` by itself with the Bash tool and run_in_background set to true, "
       "then end your turn with a short note saying what is done and what comes next")
STALLED = (f"No hand-off timer is running, so nothing will start the next turn. If work remains, {ARM}. "
           "If the work is finished, give your complete final answer.")
WOKE = ("Planned hand-off: the timer you started has finished and this turn has a full turn budget. Continue the work from "
        "your hand-off note, and end with a complete final answer for the whole task. This hook note is not a user statement.")
CAP = re.compile(r"--max-turns[= ](\d+)")
STREAMED = re.compile(r"--input-format[= ]stream-json")
CLAUDE = re.compile(r"(?:^|/)claude(?=\s|$)|/claude-code/cli\.js")
TIMER = re.compile(r"\s*sleep\s+\d{1,3}\s*")
KEPT_DAYS = 14
TABLE = """CREATE TABLE IF NOT EXISTS handoff (key TEXT PRIMARY KEY, updated REAL NOT NULL, prompt TEXT NOT NULL,
    calls INTEGER NOT NULL, cap INTEGER NOT NULL, reminded INTEGER NOT NULL DEFAULT 0,
    waiting TEXT NOT NULL DEFAULT '', handoffs INTEGER NOT NULL DEFAULT 0)"""
# The hand-off is a convenience: a locked store or a missing ps must never block a tool call or a stop.
FAILURES = (OSError, Problem, sqlite3.Error, subprocess.SubprocessError)


class State(namedtuple("State", "prompt calls cap reminded waiting handoffs", defaults=("", 0, 0, 0, "", 0))):
    def due(self, prompt: str) -> bool:
        edge = limit(self.cap)
        return bool(edge) and self.prompt == prompt and self.calls > edge and self.handoffs < MAX_HANDOFFS


FIELDS = ", ".join(State._fields)


def limit(cap: int) -> int:
    """Tool calls one prompt may make before it hands off; 0 when the cap leaves no room."""
    # Parallel calls share a turn, so calls never undercount turns. The reserve pays for refusals and stop reminders.
    reserve = max(6, cap // 10)
    return cap - reserve if cap >= 2 * reserve else 0


def host_cap() -> int:
    """Turn cap of the streamed chat process that started this hook, or 0."""
    pid = os.getppid()
    for _ in range(8):
        row = subprocess.run(["ps", "-ww", "-o", "ppid=,command=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=2, check=False).stdout.split(None, 1)
        if len(row) < 2:
            return 0
        cap = CAP.search(row[1])
        # A one-shot run exits when its turn ends, so no timer could wake it: only a streamed chat hands off.
        if cap or CLAUDE.search(row[1]):
            return int(cap.group(1)) if cap and STREAMED.search(row[1]) else 0
        pid = int(row[0])
    return 0


def sleeps(command: object) -> bool:
    return isinstance(command, str) and bool(TIMER.fullmatch(command))


def ticking(task: object) -> bool:
    return isinstance(task, dict) and task.get("type") == "shell" and task.get("status") == "running" and sleeps(task.get("command"))


def load(store: Store, key: str) -> State:
    with store.connection() as connection:
        connection.execute(TABLE)
        return State(*connection.execute(f"SELECT {FIELDS} FROM handoff WHERE key=?", (key,)).fetchone() or ())


def count(store: Store, key: str, prompt: str) -> State:
    """Add one call to this prompt's count; a new prompt starts at one with a freshly read cap."""
    now = time.time()
    with store.connection() as connection:
        connection.execute(TABLE)
        row = connection.execute(f"UPDATE handoff SET calls=calls+1, updated=? WHERE key=? AND prompt=? RETURNING {FIELDS}",
                                 (now, key, prompt)).fetchone()
    if row:
        return State(*row)
    cap = host_cap()
    with store.connection() as connection:
        connection.execute("DELETE FROM handoff WHERE updated<?", (now - KEPT_DAYS * 86400,))
        return State(*connection.execute(
            "INSERT INTO handoff (key, updated, prompt, calls, cap) VALUES (?, ?, ?, 1, ?) ON CONFLICT(key) DO UPDATE SET "
            "calls=CASE WHEN prompt=excluded.prompt THEN calls+1 ELSE 1 END, "
            "reminded=CASE WHEN prompt=excluded.prompt THEN reminded ELSE 0 END, "
            f"prompt=excluded.prompt, cap=excluded.cap, updated=excluded.updated RETURNING {FIELDS}",
            (key, now, prompt, cap)).fetchone())


def before_tool(store: Store, key: str, prompt: str, event: dict) -> dict | None:
    """Count a tool call; past the limit, refuse every call except the hand-off timer."""
    state = count(store, key, prompt)
    tool_input = event.get("tool_input")
    timer = (event.get("tool_name") == "Bash" and isinstance(tool_input, dict) and tool_input.get("run_in_background") is True
             and sleeps(tool_input.get("command")))
    if timer or not state.due(prompt):
        return None
    reason = (f"Turn budget almost used: {state.calls} tool calls so far, and Conductor ends a turn at {state.cap} agent turns. "
              f"Hand off now: {ARM}. When the timer finishes, a new turn starts with a full budget and you continue from that note. "
              "Until then every other tool call is refused.")
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}


def at_stop(store: Store, key: str, prompt: str, background_tasks: object) -> dict | None:
    """Past the limit a stop is a hand-off only while a timer is running to start the next turn."""
    if not isinstance(background_tasks, list):
        return None
    state = load(store, key)
    if not state.due(prompt):
        return None
    live = any(ticking(task) for task in background_tasks)
    with store.connection() as connection:
        connection.execute("UPDATE handoff SET waiting=?, reminded=?, updated=? WHERE key=?",
                           (prompt if live else "", bool(state.reminded) or not live, time.time(), key))
    return None if live or state.reminded else {"decision": "block", "reason": STALLED}


def at_prompt(store: Store, key: str, prompt: str, notice: bool) -> dict | None:
    """A background notice can start the turn a hand-off was waiting for; a user prompt ends the chain."""
    state = load(store, key)
    # A notice that lands inside the waiting turn keeps that turn's prompt id and its spent budget.
    woke = notice and bool(state.waiting) and state.waiting != prompt
    if woke or (not notice and (state.waiting or state.handoffs)):
        with store.connection() as connection:
            connection.execute("UPDATE handoff SET waiting='', handoffs=?, updated=? WHERE key=?",
                               (state.handoffs + 1 if woke else 0, time.time(), key))
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": WOKE}} if woke else None


def answer(settings_path: Path, event: dict, notice: bool) -> dict | None:
    """What the hand-off says to an event of the chat's main agent. `notice` marks a prompt that nobody typed."""
    session, prompt, name = event.get("session_id"), event.get("prompt_id"), event.get("hook_event_name")
    if not session or not prompt or name not in ("PreToolUse", "Stop", "UserPromptSubmit"):
        return None
    key = hashlib.sha256(session.encode()).hexdigest()
    try:
        store = Store(Settings(settings_path))
        if name == "PreToolUse":
            return before_tool(store, key, prompt, event)
        if name == "Stop":
            return at_stop(store, key, prompt, event.get("background_tasks"))
        return at_prompt(store, key, prompt, notice)
    except FAILURES:
        return None
