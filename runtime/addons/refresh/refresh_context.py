"""Stage, validate, and publish a registered project's private digest."""

import argparse
import contextlib
import datetime as dt
import hashlib
import json
import os
import posixpath
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Literal
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, JsonValue

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from addons.refresh.refresh_health import STAGE_MESSAGES, Outcome, Reason, SourceName, StageIssue
from addons.refresh.refresh_settings import SOURCES, RefreshSettings
from context_store import Problem, Settings, atomic_text, installed_home, lock
from credentials import redact

ROOT_FILES = ("brief.md", "people.md", "decisions.md", "inbox.md", "sources.md")
FOLDERS = ("projects", "customers", "meetings", "source-updates")
MAX_BYTES = 2_000_000
MAX_FILES = 280
MAX_FILE_BYTES = 24_000
# Kept free of meetings for what is added to the inbox while a run works.
SPARE_BYTES = 50_000
MEETING_DAYS = 90
MEETING_COUNT = 160
# The most topic files a digest holds.
TOPIC_FILES = {"projects": 40, "customers": 60}
# Where the model writes the list of sources it found. The rest of sources.md is the user's.
DISCOVERED = ".cache/discovered.md"
NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*\.md$")
DATED = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
INBOX_MARKER = re.compile(r"(?m)^<!-- agent-context-refresh:[a-f0-9]{64} -->\n?")
SOURCE_STAMP = re.compile(r"^> Source coverage through [0-9TZ:-]+ \(checked [0-9TZ:-]+\)\.\n\n")


class SourceHealth(BaseModel):
    status: Outcome = "unknown"
    last_success: float = Field(default=0, ge=0, le=253402300799)
    through: float = Field(default=0, ge=0, le=253402300799)
    since: float = Field(default=0, ge=0, le=253402300799)


class RefreshState(BaseModel):
    run_id: str
    status: Literal["succeeded", "partial", "failed"]
    completed: float
    started: float = 0
    since: float
    mode: str
    detail: str = ""  # Older receipts may contain detail. Never copy this to a session.
    reason: Reason = "unknown"
    issue: StageIssue | None = None
    sources: dict[SourceName, SourceHealth] = Field(default_factory=dict)


class Permissions(BaseModel):
    allow: list[str]
    deny: list[str]
    defaultMode: str = "dontAsk"


class Document(BaseModel):
    path: str
    text: str


class Snapshot(BaseModel):
    documents: list[Document]


class SourceStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: SourceName
    status: Literal["ok", "empty", "partial", "unavailable", "error", "needs-sign-in", "truncated", "failed"]
    detail: str = Field(default="", max_length=600)


class SourceManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: str
    sources: list[SourceStatus]


class AgentResult(BaseModel):
    subtype: str
    is_error: bool
    total_cost_usd: float = 0


class Transaction(BaseModel):
    run_id: str
    before: Snapshot
    after: Snapshot
    commits_coverage: bool = False


class SourceFailure(ValueError):
    def __init__(self, outcomes: dict[SourceName, Outcome], message: str):
        super().__init__(message)
        self.outcomes = outcomes


class AgentFailure(ValueError):
    def __init__(self, message: str, cost: float):
        super().__init__(message)
        self.cost = cost


class StageFailure(ValueError):
    def __init__(self, issue: StageIssue, files: str = ""):
        super().__init__(STAGE_MESSAGES[issue])
        self.issue = issue
        self.files = files  # For the run's own log. A receipt and a session get the issue alone.


class Fault(BaseModel):
    """A rule that a staged file breaks, worded for the model that wrote the file."""
    path: str
    issue: StageIssue
    detail: str
    stops: bool = True  # Whether a run may not publish while it stands.


class PermissionSettings(BaseModel):
    permissions: Permissions


class MCPConfig(BaseModel):
    mcpServers: dict[str, JsonValue] = Field(default_factory=dict)


class AgentSpec(BaseModel):
    description: str
    prompt: str
    tools: list[str]
    model: str = "sonnet"


class GithubSnapshot(BaseModel):
    mine: list[JsonValue]
    review_requested: list[JsonValue]
    involving_user: list[JsonValue]
    merged_in_window: list[JsonValue]
    other_open: list[JsonValue]


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def linked_path(path: Path) -> bool:
    """Whether a symlink stands anywhere in a path, other than the ones of macOS itself."""
    aliases = {Path("/tmp"): Path("/private/tmp"), Path("/var"): Path("/private/var"), Path("/etc"): Path("/private/etc")}
    return any(part.is_symlink() and aliases.get(part) != part.resolve() for part in (path, *path.parents))


def save_model(path: Path, value: BaseModel) -> None:
    atomic_text(path, value.model_dump_json(indent=2) + "\n")


def allowed_document(relative: str) -> bool:
    parts = Path(relative).parts
    if parts and parts[0] == "source-updates":
        return len(parts) == 2 and parts[1] in {name + ".md" for name in SOURCES}
    return relative in ROOT_FILES or (len(parts) == 2 and parts[0] in FOLDERS and bool(NAME.fullmatch(parts[1])))


def check_budget(sizes: list[int], times: int) -> None:
    if sum(sizes) > times * MAX_BYTES or len(sizes) > times * MAX_FILES:
        raise StageFailure("size-limit", f"{len(sizes)} with {sum(sizes)} bytes in all")


def snapshot(root: Path, times: int = 2) -> Snapshot:
    """The digest in a folder. The user may have added to it, so more is read than a run publishes, and old notes can make room."""
    documents: list[Document] = []
    paths = [root / name for name in ROOT_FILES]
    for folder in FOLDERS:
        if linked_path(root / folder):
            raise ValueError("Digest folders must be real directories.")
        paths.extend(sorted((root / folder).glob("*.md")))
    sizes: list[int] = []
    for path in paths:
        if linked_path(path):
            raise ValueError("Digest files must be regular files.")
        if not path.exists():
            continue
        relative = str(path.relative_to(root))
        if not allowed_document(relative) or not path.is_file():
            raise ValueError(f"Unsupported digest file: {relative}")
        sizes.append(path.stat().st_size)
        check_budget(sizes, times)
        documents.append(Document(path=relative, text=path.read_text(encoding="utf-8")))
    return Snapshot(documents=documents)


def apply_snapshot(root: Path, value: Snapshot, managed: set[str]) -> None:
    contents = {item.path: item.text for item in value.documents}
    if any(not allowed_document(name) for name in managed | contents.keys()):
        raise ValueError("Snapshot contains an unsupported path.")
    for name in sorted(managed | contents.keys()):
        path = root / name
        if linked_path(path):
            raise ValueError("Refusing to publish through a symlink.")
        if name in contents:
            if not path.is_file() or path.read_bytes() != contents[name].encode():
                atomic_text(path, contents[name])
        else:
            path.unlink(missing_ok=True)


def stage_manifest(stage: Path, run_id: str, expected: set[str]) -> SourceManifest:
    for path in stage.rglob("*"):
        relative = str(path.relative_to(stage))
        if linked_path(path):
            raise StageFailure("unexpected-path")
        if path.is_dir() and relative in (*FOLDERS, ".cache"):
            continue
        if path.is_file() and (allowed_document(relative) or relative in {".cache/github.json", ".cache/discovered.md", "source-status.json"}):
            continue
        raise StageFailure("unexpected-path")
    status_path = stage / "source-status.json"
    if not status_path.is_file():
        raise StageFailure("manifest-missing")
    if status_path.stat().st_size > 8000:
        raise StageFailure("size-limit")
    try:
        manifest = SourceManifest.model_validate_json(status_path.read_text())
    except ValueError:
        raise StageFailure("manifest-format") from None
    if manifest.run_id != run_id or len(manifest.sources) != len(expected) or {item.source for item in manifest.sources} != expected:
        raise StageFailure("manifest-coverage")
    return manifest


def staged_digest(stage: Path, before: Snapshot) -> Snapshot:
    # New meetings stand beside the old ones until those are pruned.
    value = snapshot(stage, times=3)
    original = next((item.text for item in before.documents if item.path == "sources.md"), "")
    sources = next((item for item in value.documents if item.path == "sources.md"), None)
    if sources is None or set(ROOT_FILES) - {item.path for item in value.documents}:
        raise StageFailure("core-file-missing")
    prefix, marker, discovered = original.partition("## Discovered")
    proposal = stage / DISCOVERED
    if not proposal.exists():
        current, new_marker, _ = sources.text.partition("## Discovered")
        if not marker and new_marker and prefix and not prefix.endswith("\n"):
            prefix += "\n"
        if original and prefix != current:
            raise StageFailure("pinned-sources")
        return value
    if sources.text != original:
        raise StageFailure("pinned-sources")
    content = proposal.read_text(encoding="utf-8")
    if content != discovered.lstrip("\n"):
        if not marker and prefix and not prefix.endswith("\n"):
            prefix += "\n"
        sources.text = prefix + "## Discovered\n" + content.lstrip("\n")
    return value


def line_limit(path: str) -> int:
    return {"brief.md": 80, "sources.md": 200, "inbox.md": 300}.get(path, 150)


def unsafe(text: str) -> bool:
    """Whether a text holds what reads as a credential, or as a file for Claude Code to import."""
    return redact(text) != text or bool(re.search(r"(?:^|\s)@[/~.]", text)) or "\x00" in text


def dead_links(value: Snapshot, context_root: Path | None) -> set[tuple[str, str]]:
    names = {item.path for item in value.documents}
    return {(item.path, name) for item in value.documents for name in local_references(item, context_root) - names
            if allowed_document(name)}


def without_pinned(value: Snapshot) -> Snapshot:
    """A digest without the part of sources.md that is the user's, which the model may not change."""
    return Snapshot(documents=[Document(path=item.path, text=item.text.partition("## Discovered")[2].lstrip("\n"))
                               if item.path == "sources.md" else item for item in value.documents])


def measure(text: str) -> tuple[int, int]:
    """The lines and bytes of a file. The date the runner puts on a note counts against no cap."""
    text = SOURCE_STAMP.sub("", text, count=1)
    return len(text.splitlines()), len(text.encode())


def over_cap(path: str, text: str) -> bool:
    lines, size = measure(text)
    return lines > line_limit(path) or size > MAX_FILE_BYTES


def made_larger(before: Snapshot) -> list[str]:
    """The files and folders over a cap before a run. No run makes one so, so the user did. The inbox is there to be emptied."""
    texts = {item.path: item.text for item in without_pinned(before).documents}
    files = [DISCOVERED if path == "sources.md" else path for path, text in texts.items() if path != "inbox.md" and over_cap(path, text)]
    return files + [folder for folder, most in TOPIC_FILES.items() if sum(path.startswith(folder + "/") for path in texts) > most]


def faults(before: Snapshot, after: Snapshot, context_root: Path | None, config: RefreshSettings) -> list[Fault]:
    """Each rule broken by what the model changed. What it left alone is the user's, or was checked before."""
    before, after = without_pinned(before), without_pinned(after)
    old, new = ({item.path: item.text for item in value.documents} for value in (before, after))
    held = {line for text in old.values() for line in text.splitlines()}
    found: list[Fault] = []
    for path, text in new.items():
        name = DISCOVERED if path == "sources.md" else path
        written = [(number, row) for number, row in enumerate(text.splitlines(), 1) if row not in held]
        (lines, size), (earlier_lines, earlier_size) = measure(text), measure(old.get(path, ""))
        if lines > max(line_limit(path), earlier_lines) or size > max(MAX_FILE_BYTES, earlier_size):
            detail = f"{lines} of {line_limit(path)} lines, {size} of {MAX_FILE_BYTES} bytes"
            if over_cap(path, old.get(path, "")):
                places = ", ".join(str(number) for number, _ in written[:40])
                detail = (f"{lines} lines and {size} bytes, where it held {earlier_lines} and {earlier_size} before this run and may hold no more. "
                          "Move text that this run " + (f"wrote, such as line {places}," if places else "put there") + " to another file")
            found.append(Fault(path=name, issue="size-limit", detail=detail))
        if unsafe("\n".join(row for _, row in written)):
            places = [str(number) for number, row in written if unsafe(row)][:20]
            found.append(Fault(path=name, issue="unsafe-content",
                               detail=("line " + ", ".join(places) if places else "a passage") + " reads as a credential or a file import"))
    room = MAX_FILES - sum(not path.startswith("meetings/") for path in new)
    for folder, most in (*TOPIC_FILES.items(), ("meetings", min(config.meeting_count, room))):
        count, earlier = (sum(path.startswith(folder + "/") for path in paths) for paths in (new, old))
        most = max(most, earlier)
        if count > most:
            detail = f"{count} files, where {most} is the most"
            if folder == "meetings":
                # The ones that no file links to are gone already.
                detail += f". Turn the links to the {count - most} oldest into plain text that says what matters"
            found.append(Fault(path=folder, issue="size-limit", detail=detail))
    for path, name in sorted(dead_links(after, context_root) - dead_links(before, context_root)):
        # Only the note of a source with news is the model's to change.
        if not path.startswith("source-updates/") or new[path] != old.get(path):
            found.append(Fault(path=DISCOVERED if path == "sources.md" else path, issue="broken-reference",
                               detail=f"links to {name}, which is not there"))
    return found


def source_outcomes(manifest: SourceManifest, stage: Path) -> dict[SourceName, Outcome]:
    """What came of each source. One that had news and left no note was not read in full."""
    outcomes = {item.source: {"error": "failed", "partial": "truncated"}.get(item.status, item.status) for item in manifest.sources}
    for name, outcome in outcomes.items():
        note = stage / f"source-updates/{name}.md"
        if outcome == "ok" and not (note.exists() and note.read_text(encoding="utf-8").strip()):
            outcomes[name] = "truncated"
    return outcomes


def validate_stage(stage: Path, before: Snapshot, run_id: str, context_root: Path | None = None,
                   *, config: RefreshSettings | None = None) -> Snapshot:
    config = config or RefreshSettings()
    outcomes = source_outcomes(stage_manifest(stage, run_id, config.enabled_sources()), stage)
    if not {"ok", "empty"} & set(outcomes.values()):
        raise ValueError("No enabled source completed collection.")
    after, broken, _ = assemble_digest(initial_digest(before), staged_digest(stage, before), outcomes, set(outcomes.values()) <= {"ok", "empty"}, context_root, config)
    for fault in broken:
        if fault.stops:
            raise StageFailure(fault.issue, fault.path)
    return after


def local_references(document: Document, context_root: Path | None = None) -> set[str]:
    targets = re.findall(r"\]\(\s*(<[^>]+>|[^\s)]+)", document.text)
    targets.extend(re.findall(r"(?m)^\s{0,3}\[[^\]]+\]:\s*(<[^>]+>|\S+)", document.text))
    references: set[str] = set()
    for target in targets:
        try:
            url = urlsplit(target.strip("<>"))
        except ValueError:
            continue  # A placeholder such as https://[your-domain]/.
        if url.scheme or url.netloc:
            continue
        path = unquote(url.path)
        if not path.endswith(".md"):
            continue
        root = context_root or Path.home() / "context"
        prefixes = [str(root) + "/"]
        if root.is_relative_to(Path.home()):
            prefixes.append("~/" + str(root.relative_to(Path.home())) + "/")
        for prefix in prefixes:
            if path.startswith(prefix):
                path = "~/context/" + path.removeprefix(prefix)
                break
        rooted = path.startswith(("~/context/", "/"))
        if path.startswith("~/context/"):
            path = path.removeprefix("~/context/")
        if rooted or path.lstrip("/").startswith(tuple(folder + "/" for folder in FOLDERS)):
            resolved = posixpath.normpath(path.lstrip("/"))
        else:
            resolved = posixpath.normpath(posixpath.join(posixpath.dirname(document.path), path))
        references.add(resolved)
    return references


def reference_closure(roots: set[str], references: dict[str, set[str]]) -> set[str]:
    visited: set[str] = set()
    pending = list(roots)
    while pending:
        name = pending.pop()
        if name in visited:
            continue
        visited.add(name)
        pending.extend(references.get(name, set()) - visited)
    return visited


def too_old(path: str, days: int, today: dt.date | None = None) -> bool:
    """Whether a meeting's name starts with a date over `days` ago. One that starts with no date tells nothing of its age."""
    cutoff = ((today or dt.date.today()) - dt.timedelta(days=days)).isoformat()
    return bool(DATED.match(Path(path).name)) and Path(path).name[:10] < cutoff


def retain_meetings(value: Snapshot, today: dt.date | None = None, *, context_root: Path | None = None,
                    days: int = MEETING_DAYS, count: int = MEETING_COUNT) -> Snapshot:
    """The digest with each meeting that it links to, and the newest of the others that there is room for."""
    references = {item.path: local_references(item, context_root) for item in value.documents}
    sizes = {item.path: len(item.text.encode()) for item in value.documents}
    meetings = {name for name in sizes if name.startswith("meetings/")}
    keep = reference_closure(references.keys() - meetings, references)
    dated = {name for name in meetings if DATED.match(Path(name).name)}
    for name in [*sorted(meetings - dated), *sorted(dated, reverse=True)]:
        candidate = (keep | reference_closure({name}, references)) & sizes.keys()
        if (not too_old(name, days, today) and len(candidate & meetings) <= count and len(candidate) <= MAX_FILES
                and sum(sizes[path] for path in candidate) <= MAX_BYTES - SPARE_BYTES):
            keep = candidate
    return Snapshot(documents=[item for item in value.documents if item.path in keep])


def merge_inbox(before: str, staged: str, current: str) -> str:
    if not current.startswith(before):
        raise ValueError("Inbox changed beyond an append; refresh will retry later.")
    suffix = current[len(before):]
    separator = "\n" if suffix and staged and not staged.endswith("\n") else ""
    return staged + separator + suffix


def recover(root: Path) -> bool:
    path = root / "local/refresh/pending.json"
    if not path.exists():
        return False
    transaction = Transaction.model_validate_json(path.read_text())
    published = root / "local/refresh/published.json"
    if transaction.commits_coverage and published.exists():
        commit = RefreshState.model_validate_json(published.read_text())
        if commit.run_id == transaction.run_id:
            path.unlink()
            return True
    # Stopped halfway, a publication leaves files of both digests.
    current = {item.path: item.text for item in snapshot(root, times=3).documents}
    before = {item.path: item.text for item in transaction.before.documents}
    after = {item.path: item.text for item in transaction.after.documents}
    restored: list[Document] = []
    for name in before.keys() | after.keys():
        actual = current.get(name)
        if name == "inbox.md" and actual is not None:
            expected = after.get(name, "") if actual.startswith(after.get(name, "")) else before.get(name, "")
            before[name] = merge_inbox(expected, before.get(name, ""), actual)
        elif actual not in (before.get(name), after.get(name)):
            raise ValueError(f"Interrupted refresh has a concurrent edit in {name}; recovery snapshot retained.")
        if name in before:
            restored.append(Document(path=name, text=before[name]))
    apply_snapshot(root, Snapshot(documents=restored), before.keys() | after.keys())
    path.unlink()
    return True


def publish(root: Path, before: Snapshot, staged: Snapshot, run_id: str, receipt: RefreshState | None = None) -> None:
    with lock(root / "local/publish.lock"):
        recover(root)
        current = snapshot(root)
        old = {item.path: item.text for item in before.documents}
        live = {item.path: item.text for item in current.documents}
        if {name: text for name, text in live.items() if name != "inbox.md"} != {name: text for name, text in old.items() if name != "inbox.md"}:
            raise ValueError("Context changed during refresh; keeping those edits.")
        documents = [item.model_copy() for item in staged.documents]
        inbox = next(item for item in documents if item.path == "inbox.md")
        inbox.text = merge_inbox(old.get("inbox.md", ""), inbox.text, live.get("inbox.md", ""))
        # A unique prefix distinguishes an applied inbox rewrite during recovery.
        inbox.text = f"<!-- agent-context-refresh:{digest(run_id)} -->\n" + INBOX_MARKER.sub("", inbox.text)
        check_budget([len(item.text.encode()) for item in documents], 1)
        after = Snapshot(documents=documents)
        names = {item.path for item in after.documents} | live.keys()
        transaction = Transaction(run_id=run_id, before=current, after=after, commits_coverage=receipt is not None)
        pending = root / "local/refresh/pending.json"
        save_model(root / "local/refresh/last-valid.json", current)
        save_model(pending, transaction)
        try:
            apply_snapshot(root, after, names)
            if receipt is not None:
                save_model(root / "local/refresh/published.json", receipt)
            pending.unlink()
        except BaseException:
            recover(root)
            raise


def command(args: list[str], *, cwd: Path | None = None, check: bool = True,
            env: dict[str, str] | None = None, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout, check=False)
    if check and result.returncode:
        raise ValueError(f"Source command failed (exit {result.returncode}).")
    return result


def utc_stamp(seconds: float) -> str:
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def github_rows(args: list[str], limit: int) -> list[dict]:
    result = command(["gh", *args, "--limit", str(limit)], check=False)
    if result.returncode:
        diagnostic = result.stderr.lower()
        auth = any(token in diagnostic for token in ("http 401", "bad credentials", "gh auth login", "not logged"))
        raise SourceFailure({"github": "needs-sign-in" if auth else "unavailable"}, "GitHub request failed.")
    rows = json.loads(result.stdout)
    if not isinstance(rows, list) or any(not isinstance(row, dict) or not isinstance(row.get("number"), int) for row in rows):
        raise ValueError("GitHub returned an invalid snapshot.")
    return rows


def github_history(repo: str, user: str, start: int, end: int, *, merged: bool) -> list[dict]:
    # Search endpoints stop at 1,000 items. Bisect full windows, including
    # the one-second boundary case, and bound work even on very busy repos.
    pending = [(start, end)]
    records = {}
    for _ in range(63):
        lower, upper = pending.pop()
        interval = f"{utc_stamp(lower)}..{utc_stamp(upper)}"
        if merged:
            query = ["pr", "list", "-R", repo, "--state", "merged", "--search", f"merged:{interval}",
                     "--json", "number,title,url,author,mergedAt"]
        else:
            query = ["search", "prs", "--repo", repo, "--involves", user, "--updated", interval,
                     "--json", "number,title,url,author,state,updatedAt"]
        page = github_rows(query, 1000)
        if len(page) < 1000:
            records.update((row["number"], row) for row in page)
        elif lower < upper:
            middle = (lower + upper) // 2
            pending.extend([(middle + 1, upper), (lower, middle)])
        else:
            break
        if len(records) > 10000:
            break
        if not pending:
            return list(records.values())
    raise SourceFailure({"github": "truncated"}, "GitHub history exceeds one collection budget.")


def github_snapshot(since: float, repo: str, user: str, *, until: float, inventory_limit: int) -> GithubSnapshot:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) or not re.fullmatch(r"[A-Za-z0-9-]+", user):
        raise SourceFailure({"github": "unavailable"}, "Configure the GitHub repository and user.")
    # gh pages this unfiltered inventory. Request one extra to distinguish
    # an exact fit from incomplete coverage, independently of the history window.
    opened = github_rows(["pr", "list", "-R", repo, "--state", "open", "--json",
                          "number,title,url,author,isDraft,reviewDecision,reviewRequests,updatedAt"], inventory_limit + 1)
    if len(opened) > inventory_limit:
        raise SourceFailure({"github": "truncated"}, "GitHub open inventory exceeds the configured limit.")
    mine = [row for row in opened if (row.get("author") or {}).get("login", "").casefold() == user.casefold()]
    requested = [row for row in opened if any(r.get("login", "").casefold() == user.casefold() for r in row.get("reviewRequests", []))]
    return GithubSnapshot(mine=mine, review_requested=requested, other_open=opened,
                          involving_user=github_history(repo, user, int(since), int(until), merged=False),
                          merged_in_window=github_history(repo, user, int(since), int(until), merged=True))


def agents(tools_root: Path, permissions: Permissions, servers: dict[SourceName, str], model: str) -> str:
    common = (tools_root / "agents/common.md").read_text()
    specs: dict[str, AgentSpec] = {}
    for name, server in servers.items():
        specs[f"{name}-gatherer"] = AgentSpec(
            description=f"Read {name} for dated, linked facts and report source coverage.", model=model,
            prompt=common + "\n" + (tools_root / f"agents/{name}.md").read_text(),
            tools=[tool for tool in permissions.allow if tool.startswith(f"mcp__{server}__")],
        )
    return json.dumps({name: item.model_dump() for name, item in specs.items()})


def settings_for_stage(source: PermissionSettings, stage: Path) -> PermissionSettings:
    permissions = source.permissions.model_copy(deep=True)
    permissions.allow = [rule for rule in permissions.allow if rule.startswith("mcp__")]
    permissions.allow.extend([f"Read(/{stage}/**)", f"Write(/{stage}/**)", f"Edit(/{stage}/**)", "Agent", "TodoWrite"])
    permissions.deny.extend([f"Write(/{stage}/sources.md)", f"Edit(/{stage}/sources.md)"])
    return PermissionSettings(permissions=permissions)


class Connections(BaseModel):
    permissions: PermissionSettings
    servers: dict[SourceName, str]
    mcp: MCPConfig


def connections(tools_root: Path, config: RefreshSettings) -> Connections:
    path = tools_root / "settings.json"
    permissions = PermissionSettings(permissions=Permissions(allow=[], deny=[]))
    if config.permissions is not None:
        permissions = PermissionSettings.model_validate({"permissions": config.permissions}).model_copy(deep=True)
    elif path.exists():
        permissions = PermissionSettings.model_validate_json(path.read_text())
    wanted = config.servers()
    configured = MCPConfig()
    if wanted:
        try:
            configured = MCPConfig.model_validate_json((Path.home() / ".claude.json").read_text())
        except (OSError, ValueError):
            pass  # Each affected source will be marked unavailable.
    available = {name: server for name, server in wanted.items() if server in configured.mcpServers
                 and any(tool.startswith(f"mcp__{server}__") for tool in permissions.permissions.allow)}
    prefixes = tuple(f"mcp__{server}__" for server in available.values())
    permissions.permissions.allow = [rule for rule in permissions.permissions.allow if rule.startswith(prefixes)]
    return Connections(permissions=permissions, servers=available,
                       mcp=MCPConfig(mcpServers={server: configured.mcpServers[server] for server in available.values()}))


def run_agent(stage: Path, tools_root: Path, prompt: str, budget: float, timeout: int,
              stdout_path: Path, stderr_path: Path, *, active: Connections | None = None, model: str = "sonnet") -> AgentResult:
    active = active or connections(tools_root, RefreshSettings())
    with tempfile.TemporaryDirectory(prefix="config-", dir=tools_root) as configuration:
        config_root = Path(configuration)
        save_model(config_root / "settings.json", settings_for_stage(active.permissions, stage))
        save_model(config_root / "mcp.json", active.mcp)
        env = dict(os.environ)
        for key in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT"):
            env.pop(key, None)
        env["AGENT_CONTEXT_WORKER"] = "1"
        executable = shutil.which("claude")
        if executable is None:
            candidate = Path.home() / ".local/bin/claude"
            executable = str(candidate) if candidate.is_file() and os.access(candidate, os.X_OK) else None
        if executable is None:
            raise ValueError("Install and sign in to Claude Code before enabling refresh.")
        args = [executable, "-p", prompt, "--no-session-persistence", "--restricted", "--strict-mcp-config", "--mcp-config", str(config_root / "mcp.json"),
                "--tools", "Read,Write,Edit,Glob,Grep,Agent,TodoWrite", "--settings", str(config_root / "settings.json"), "--agents", agents(tools_root, active.permissions.permissions, active.servers, model),
                "--permission-mode", "dontAsk", "--model", model, "--max-budget-usd", str(budget), "--output-format", "json"]
        with stdout_path.open("w") as stdout, stderr_path.open("w") as stderr:
            os.chmod(stdout_path, 0o600)
            os.chmod(stderr_path, 0o600)
            process = subprocess.Popen(args, cwd=stage, env=env, stdout=stdout, stderr=stderr, start_new_session=True)
            try:
                rc = process.wait(timeout=timeout)
            except BaseException:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)
                raise
    result = AgentResult.model_validate_json(stdout_path.read_text())
    if rc or result.is_error or result.subtype != "success":
        raise AgentFailure(f"Refresh agent failed: exit={rc}, subtype={result.subtype}", result.total_cost_usd)
    return result


def prune_logs(tools_root: Path) -> None:
    threshold = time.time() - 30 * 86400
    for path in (tools_root / "logs").glob("20*"):
        if path.is_file() and not linked_path(path) and path.stat().st_mtime < threshold:
            path.unlink()
    for directory in (tools_root / "staging", tools_root):
        pattern = "staging-*" if directory.name == "staging" else "config-*"
        for path in directory.glob(pattern):
            if path.is_dir() and not linked_path(path) and path.stat().st_mtime < time.time() - 86400:
                shutil.rmtree(path)


def prior_receipt(root: Path, name: str) -> RefreshState | None:
    path = root / "local/refresh" / name
    return RefreshState.model_validate_json(path.read_text()) if path.exists() else None


def source_windows(config: RefreshSettings, now: float, previous: RefreshState | None,
                   attempt: RefreshState | None, legacy: float, bootstrap: bool) -> tuple[dict, dict]:
    sources = {}
    windows = {}
    limit = config.max_window_days * 86400
    for name in sorted(SOURCES):
        old = previous.sources.get(name) if previous else None
        if old is None:
            old = SourceHealth(through=legacy, last_success=previous.completed if previous and legacy else 0)
        # A never-successful source retains the first missed interval across retries.
        first = (attempt.sources.get(name) if attempt else None)
        start = old.through or old.since or (first.since if first else 0) or now - config.bootstrap_days * 86400
        if old.through and now - start < limit:
            start -= 3600
        if bootstrap and (previous is None or previous.status == "succeeded"):
            start = min(start, now - config.bootstrap_days * 86400)
        start = max(0, min(start, now))
        sources[name] = old.model_copy(update={"status": "disabled", "since": start})
        if name in config.enabled_sources():
            sources[name].status = "unknown"
            # On a schedule as long as the limit each run would end just short of now, so a rest of under a day is read too.
            windows[name] = (start, now if now - start < limit + 86400 else start + limit)
    return sources, windows


def mend_prompt(stage: Path, run_id: str, broken: list[Fault]) -> str:
    return (f"Run ID: {run_id}\nStaging directory: {stage}\nThese staged digest files break a rule, so nothing is published yet:\n"
            + "\n".join(f"{fault.path}: {fault.detail}" for fault in broken)
            + "\nWhere a line above says what to do, do that. Shorten each other file that is over a cap to about four fifths of both caps and no further. "
            "Condense the oldest entries first and merge repeated items; leave recent entries as they are and keep dates and source links. "
            "With too many files in projects or customers, move the text of a new file into an older one, empty the new one and take out or change the links to it. "
            "Reword each line that reads as a credential or a file import, so that it says the same without that text. "
            "For a link to a file that is not there, write the file or turn the link into plain text. "
            "Leave every other file unchanged.")


def refresh_prompt(stage: Path, tools: Path, run_id: str, mode: str, now: float, available: set[str], windows: dict,
                   behind: list[str], larger: list[str], config: RefreshSettings) -> str:
    schedule = "\n".join(f"{name}: {utc_stamp(windows[name][0])} through {utc_stamp(windows[name][1])}"
                         for name in sorted(available))
    example = {"run_id": run_id, "sources": [{"source": name, "status": "empty"} for name in sorted(available)]}
    return (f"Now: {utc_stamp(now)}\nMode: {mode}\nRun ID: {run_id}\nStaging directory: {stage}\n"
            + (tools / "prompt.md").read_text()
            + "\nRequired runner contract takes precedence over older template output instructions. "
            "Collect only these sources, each for its own inclusive UTC interval:\n" + schedule
            + "\nUse the supplied .cache/github.json for GitHub when present. Open PRs are a current inventory. "
            "Write source-status.json with this run_id and a sources array of exactly the listed source names. "
            "Each entry has source and status (ok, empty, needs-sign-in, unavailable, truncated, failed). "
            "Empty means a successful complete search with no changes. Mark incomplete searches truncated. "
            "For every ok source write source-updates/<source>.md, a concise rolling note with dated, linked "
            "facts and earlier still-relevant evidence from its staged note. Merge overlap by source link. "
            "Keep these notes self-contained and use external source links. Preserve previous fact dates. "
            "The runner adds the source coverage timestamp. It drops a change to the note of any other source. "
            f"Keep sources.md read-only. Place discovered-source section updates in {DISCOVERED}. "
            "The runner combines that section with the protected original source definitions. "
            "Update the combined digest from verified information in brief.md, people.md, decisions.md, inbox.md, "
            "or individual Markdown files under projects, customers, and meetings. "
            "The source notes may hold facts that the digest does not have yet. "
            "Name each file with letters, digits, dots, dashes and underscores, start the name of a meeting's file with its date "
            "(YYYY-MM-DD), and link only to digest files that exist. "
            f"Keep brief.md within {line_limit('brief.md')} lines, inbox.md within {line_limit('inbox.md')}, "
            f"{DISCOVERED} within {line_limit('sources.md')}, every other file within {line_limit('')}, each file within {MAX_FILE_BYTES} bytes, "
            f"and the whole digest within {MAX_FILES} files and {MAX_BYTES - SPARE_BYTES} bytes. "
            f"Keep at most {' and '.join(f'{most} files in {folder}' for folder, most in TOPIC_FILES.items())}. To retire one, empty it and take out the links to it. "
            + (f"These were over a cap before this run, and the user may have made them so: {', '.join(larger)}. "
               "Cut nothing there only to reach the cap. Keep them up to date and no larger than they are, and put what does not fit in other files. " if larger else "")
            + f"The runner takes a meeting's file out {config.meeting_days} days after the date in its name unless another digest file links to it, "
            f"and keeps at most {config.meeting_count}, the newest first. When digest files would link to more, turn the link to the oldest into plain text that says what matters, one for each file you add. "
            "When a source cannot be read in full, keep what the digest already says from it, with its dates, and update the rest. "
            "No project or customer file leaves the digest in such a run, so merge none."
            + (f" Sources not up to date in this run: {', '.join(behind)}." if behind else "")
            + "\nManifest structure (replace the example statuses with observed outcomes): " + json.dumps(example))


def initial_digest(before: Snapshot) -> Snapshot:
    existing = {item.path for item in before.documents}
    missing = [Document(path=name, text="# Sources\n\n## Discovered\n" if name == "sources.md" else f"# {Path(name).stem.title()}\n")
               for name in ROOT_FILES if name not in existing]
    return Snapshot(documents=[*before.documents, *missing])


def assemble_digest(before: Snapshot, staged: Snapshot, outcomes: dict[SourceName, Outcome], complete: bool, root: Path | None,
                    config: RefreshSettings, *, windows: dict | None = None, checked_at: float = 0) -> tuple[Snapshot, list[Fault], list[str]]:
    """The digest as the model left it, the rules it breaks and the files that left. Until every source is read to date, no topic file leaves."""
    read = {f"source-updates/{name}.md": name for name, outcome in outcomes.items() if outcome == "ok"}
    # A core file stays, and so does the note of a source that has no news or was not read.
    docs = {item.path: item for item in before.documents if item.path not in read
            and (not complete or item.path in ROOT_FILES or item.path.startswith("source-updates/"))}
    earlier = {item.path: item.text for item in before.documents}
    for item in staged.documents:
        if item.path.startswith("source-updates/") and item.path not in read:
            continue
        # The model has no way to delete a file, so a topic file it emptied is one it retires. The inbox is there to be emptied.
        if item.text.strip() or item.path == "inbox.md" or (item.path not in read and item.text == earlier.get(item.path)):
            docs[item.path] = item
    for path in read:
        if path not in docs:
            raise StageFailure("source-note-missing", path)
    # A meeting's age hangs on no source. Pruned only once every source is read, a digest would fill up while one is away.
    after = retain_meetings(Snapshot(documents=list(docs.values())), context_root=root, days=config.meeting_days, count=config.meeting_count)
    staying = {item.path for item in after.documents}
    # A source read late gives meetings that are past their days already, with a day on either side for the time zone.
    oldest = max([config.meeting_days, *(int((checked_at - windows[name][0]) // 86400) + 2 for name, outcome in outcomes.items()
                                         if windows and outcome in {"ok", "truncated"})])
    dated = [Path(path).name for path in staying if path.startswith("meetings/") and DATED.match(Path(path).name)]
    lost: list[Fault] = []
    for path in sorted(docs.keys() - staying):
        # What the model just wrote is worth one pass to give it a place. With none the note leaves, and the run goes on.
        if docs[path].text == earlier.get(path):
            continue
        if too_old(path, oldest):
            detail = (f"its name starts with a date over {config.meeting_days} days ago and no file links to it, so it would leave the digest now. "
                      "Link to it, write it again under the right date, or move its text to another file, and empty what you replace")
        elif not too_old(path, config.meeting_days) and any(name < Path(path).name for name in dated):
            detail = ("older meetings leave no room for it, so it would leave the digest now. Turn the link to the oldest of them "
                      "into plain text that says what matters, or move its text to another file and empty it")
        else:
            continue
        lost.append(Fault(path=path, issue="broken-reference", detail=detail, stops=False))
    broken = faults(before, after, root, config) + lost
    # The date goes on last, because a fault names a line by its number in the file the model wrote.
    stamps = {path: f"> Source coverage through {utc_stamp(windows[name][1])} (checked {utc_stamp(checked_at)}).\n\n" for path, name in read.items() if windows}
    documents = [Document(path=item.path, text=stamps[item.path] + SOURCE_STAMP.sub("", item.text, count=1)) if item.path in stamps else item
                 for item in after.documents]
    return Snapshot(documents=documents), broken, sorted((earlier.keys() | docs.keys()) - staying)


def refresh(root: Path, tools_root: Path, bootstrap: bool, *, config: RefreshSettings | None = None,
            github_repo: str = "", github_user: str = "") -> None:
    config = config or RefreshSettings(github_repo=github_repo, github_user=github_user)
    enabled = config.enabled_sources()
    if not enabled:
        print("Context refresh skipped: no sources enabled.")
        return
    logs = tools_root / "logs"
    with lock(root / "local/refresh/job.lock", blocking=False), lock(tools_root / "refresh.lock", blocking=False):
        started = time.time()
        with lock(root / "local/publish.lock"):
            recover(root)
            before = snapshot(root)
        previous = prior_receipt(root, "published.json") or prior_receipt(root, "success.json")
        attempt = prior_receipt(root, "latest.json")
        legacy = 0
        if previous and not previous.sources:
            legacy = previous.started or previous.since or max(0, previous.completed - 5400)
        elif not previous and not attempt and (root / ".git").exists():
            value = command(["git", "-C", str(root), "log", "-1", "--format=%ct", "--grep=^refresh:"], check=False).stdout.strip()
            legacy = max(0, float(value) - 5400) if value.isdigit() else 0
        sources, windows = source_windows(config, started, previous, attempt, legacy, bootstrap)
        mode = "bootstrap" if bootstrap or not (previous or legacy) else "incremental"
        budget, timeout = ((config.bootstrap_budget_usd, config.bootstrap_timeout) if mode == "bootstrap"
                           else (config.incremental_budget_usd, config.incremental_timeout))
        since = min(lower for lower, _ in windows.values())
        run_id = time.strftime("%Y-%m-%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]
        reason: Reason = "setup"
        latest = root / "local/refresh/latest.json"
        try:
            logs.mkdir(parents=True, exist_ok=True, mode=0o700)
            prune_logs(tools_root)
            active = connections(tools_root, config)
            available = set(active.servers)
            for name in enabled - available - {"github"}:
                sources[name].status = "unavailable"
            staging = tools_root / "staging"
            staging.mkdir(exist_ok=True, mode=0o700)
            with tempfile.TemporaryDirectory(prefix="staging-", dir=staging) as temporary:
                stage = Path(temporary)
                base = initial_digest(before)
                apply_snapshot(stage, base, set())
                original_sources = next(item.text for item in base.documents if item.path == "sources.md")
                atomic_text(stage / DISCOVERED, original_sources.partition("## Discovered")[2].lstrip("\n"))
                (stage / "source-updates").mkdir(exist_ok=True, mode=0o700)
                if "github" in enabled:
                    reason = "source"
                    try:
                        lower, upper = windows["github"]
                        github = github_snapshot(lower, config.github_repo, config.github_user, until=upper,
                                                 inventory_limit=config.github_inventory_limit)
                        save_model(stage / ".cache/github.json", github)
                        available.add("github")
                    except SourceFailure as error:
                        sources["github"].status = error.outcomes["github"]
                    except (OSError, ValueError, subprocess.SubprocessError):
                        sources["github"].status = "failed"
                if not available:
                    raise SourceFailure({}, "No enabled source is available.")
                behind = sorted(name for name in enabled if sources[name].through and (name not in available or windows[name][1] < started))
                prompt = refresh_prompt(stage, tools_root, run_id, mode, started, available, windows, behind, made_larger(base), config)
                reason = "agent"
                result = run_agent(stage, tools_root, prompt, budget, timeout, logs / f"{run_id}.json",
                                   logs / f"{run_id}.err", active=active, model=config.model)
                reason = "validation"
                manifest = stage_manifest(stage, run_id, available)
                outcomes = source_outcomes(manifest, stage)
                good = {name for name, outcome in outcomes.items() if outcome in {"ok", "empty"}}
                for name in outcomes.keys() - good:
                    sources[name].status = outcomes[name]
                if not good:
                    raise SourceFailure({}, "No enabled source completed collection.")
                committed = {name: source.model_copy() for name, source in sources.items()}
                for name in good:
                    committed[name] = SourceHealth(status=outcomes[name], last_success=started,
                                                   through=windows[name][1], since=windows[name][0])
                for name in outcomes.keys() - good:
                    # It gave a part, so the digest may hold some of what it says. Its days are read again from the first.
                    if outcomes[name] == "truncated" and not committed[name].through:
                        committed[name].through = windows[name][0]
                # The digest holds nothing from a source that never gave a thing, so one that is not set up holds nothing back.
                complete = all(committed[name].through >= started for name in enabled if committed[name].through)

                def proposed() -> tuple[Snapshot, list[Fault], list[str]]:
                    return assemble_digest(base, staged_digest(stage, base), outcomes, complete, root, config,
                                           windows=windows, checked_at=started)

                after, broken, left = proposed()
                stopping = [fault for fault in broken if fault.stops]
                if broken and result.total_cost_usd < budget:
                    # A model cannot measure the files it writes, so one bounded pass mends them.
                    try:
                        mended = run_agent(stage, tools_root, mend_prompt(stage, run_id, broken), budget - result.total_cost_usd,
                                           timeout, logs / f"{run_id}-mend.json", logs / f"{run_id}-mend.err",
                                           active=active, model=config.model)
                        result.total_cost_usd += mended.total_cost_usd
                        second = proposed()
                    except (OSError, ValueError, subprocess.SubprocessError) as error:
                        # It may have stopped between taking text out of one file and putting it in another.
                        if stopping and isinstance(error, StageFailure):
                            raise
                        if isinstance(error, AgentFailure):
                            result.total_cost_usd += error.cost
                    else:
                        still = [fault for fault in second[1] if fault.stops]
                        # What could be published before the pass still can be.
                        if stopping or not still:
                            (after, broken, left), stopping = second, still
                if stopping:
                    # The model may have moved text from one file to another, so all of its files are published or none.
                    raise StageFailure(stopping[0].issue, ", ".join(sorted({fault.path for fault in stopping})))
                state = RefreshState(run_id=run_id, status="succeeded" if complete else "partial", started=started,
                                     completed=time.time(), since=since, mode=mode, sources=committed)
                reason = "publication"
                publish(root, before, after, run_id, receipt=state)
            if complete:
                save_model(root / "local/refresh/success.json", state)
            save_model(latest, state)
            print(f"Context refresh {state.status}: {run_id}, cost=${result.total_cost_usd:.2f}"
                  + (f". Files that left: {', '.join(left)}" if left else ""))
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            if isinstance(error, SourceFailure):
                reason = "source"
            elif isinstance(error, subprocess.TimeoutExpired):
                reason = "timeout"
            state = RefreshState(run_id=run_id, status="failed", started=started, completed=time.time(), since=since,
                                 mode=mode, reason=reason, issue=error.issue if isinstance(error, StageFailure) else None, sources=sources)
            save_model(latest, state)
            details = ", ".join(f"{name} {item.status}" for name, item in sources.items()
                                if item.status not in {"unknown", "disabled"})
            messages = [f"Context refresh failed during {reason}."]
            if details:
                messages.append(f"Source status: {details}.")
            if isinstance(error, StageFailure):
                messages.append(STAGE_MESSAGES[error.issue] + (f" Files: {error.files}." if error.files else ""))
            print(" ".join([*messages, "Check glow-up status for the refresh project."]))
            raise


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bootstrap", action="store_true")
    parser.add_argument("--validate-stage", type=Path)
    parser.add_argument("--run-id", default="validation")
    parser.add_argument("--settings", type=Path, default=Path.home() / ".config/agent-context/settings.json")
    args = parser.parse_args()
    started = time.time()
    root = None
    try:
        settings = Settings(args.settings)
        config = RefreshSettings(**settings.raw.get("refresh") or {})
        if not args.validate_stage and not config.enabled:
            print("Context refresh is disabled; configure sources before enabling it.")
            return 0
        project = settings.project(config.project)
        if project is None:
            raise Problem("Set refresh.project to a registered project first.")
        root = project.notes.resolve()
        if args.validate_stage:
            validate_stage(args.validate_stage, snapshot(root), args.run_id, root, config=config)
        else:
            tools_root = config.folder(installed_home()).resolve()
            if not tools_root.is_dir():
                raise Problem(f"The refresh folder {tools_root} is not there. Run glow-up config set refresh.enabled true to make it.")
            refresh(root, tools_root, args.bootstrap, config=config)
    except BlockingIOError:
        print("Context refresh skipped: another refresh is active.")
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        if root is not None and not args.validate_stage:
            # Setup can fail before a staging directory or provider exists.
            try:
                with lock(root / "local/refresh/job.lock", blocking=False):
                    latest = prior_receipt(root, "latest.json")
                    if latest is None or latest.started < started:
                        save_model(root / "local/refresh/latest.json", RefreshState(run_id=uuid.uuid4().hex,
                                   status="failed", started=started, completed=time.time(), since=0, mode="setup",
                                   reason="setup", sources=latest.sources if latest else {}))
            except (OSError, ValueError):
                pass
        # Another error can quote what the run read.
        print("Refresh could not complete. " + (str(error) if isinstance(error, Problem) else "Check glow-up status for the refresh project."))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
