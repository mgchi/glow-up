"""What the last runs of the source refresh came to, as a session and `glow-up status` tell it. Standard library only."""

import datetime as dt
import json
import time
from pathlib import Path
from typing import Literal

from addons.refresh.refresh_settings import SOURCES, RefreshSettings

SourceName = Literal["github", "granola", "linear", "notion", "slack"]
Outcome = Literal["ok", "empty", "unavailable", "needs-sign-in", "truncated", "failed", "unknown", "disabled"]
Reason = Literal["source", "agent", "validation", "publication", "setup", "timeout", "unknown"]
StageIssue = Literal["manifest-missing", "manifest-format", "manifest-coverage", "unexpected-path", "pinned-sources",
                     "core-file-missing", "source-note-missing", "size-limit", "unsafe-content", "broken-reference"]
STAGE_MESSAGES = {
    "manifest-missing": "Staged output is missing source-status.json.",
    "manifest-format": "Source manifest is malformed. Check the required JSON fields.",
    "manifest-coverage": "Source manifest must cover this run and exactly the requested sources.",
    "unexpected-path": "Staged output contains an unexpected path or symlinks. Check the permitted output paths.",
    "pinned-sources": "Pinned source definitions changed. Preserve the text before the Discovered section.",
    "core-file-missing": "Staged context is missing a core digest file.",
    "source-note-missing": "A successful source is missing its required evidence note.",
    "size-limit": "Staged output exceeds a size limit. Consolidate the digest.",
    "unsafe-content": "Staged output failed the content checks. Review the staged output contract.",
    "broken-reference": "Broken digest reference. Check links in generated notes.",
}
ACTIONS = {
    "needs-sign-in": "sign in to the connector and retry",
    "unavailable": "check that the connector is set up and still offers the tools you allow, then retry",
    "truncated": "check the source result limit and retry",
    "failed": "check the source and retry",
}


def day(moment: float) -> str:
    return str(dt.datetime.fromtimestamp(moment, dt.timezone.utc).date()) if moment else "unknown"


def summarize(latest: dict | None, success: dict | None, now: float, stale_hours: float, enabled: set[str] | None = None) -> str:
    """What a session is told of the last run and the last full one. Empty when all is well. A receipt's own detail is never told."""
    enabled = set(SOURCES) if enabled is None else enabled
    last, attempt = (success or {}).get("completed", 0), latest or success or {}
    notices = []
    for name in sorted(enabled):
        # A run that failed before it looked at a source leaves what the last full one said.
        source = attempt.get("sources", {}).get(name) or (success or {}).get("sources", {}).get(name) or {"last_success": last}
        verified, through = source.get("last_success", 0), source.get("through", 0)
        if source.get("status") in ACTIONS:
            notices.append(f"{name} {source['status']}, last verified {day(verified)}, {ACTIONS[source['status']]}")
        elif source.get("status") in ("ok", "empty") and 0 < through < attempt.get("started", 0) - 1:
            notices.append(f"{name} catching up, covered through {day(through)}")
    if not enabled:
        return ""
    if not attempt:
        notices.append("no recorded attempt; check the refresh schedule")
    elif attempt["status"] == "failed" and (attempt.get("reason") != "source" or not notices):
        notices.append(STAGE_MESSAGES[attempt["issue"]].rstrip(".") if attempt.get("issue")
                       else f"last attempt failed ({attempt.get('reason', 'unknown')}); check the refresh job")
    elif attempt["status"] == "partial":
        notices.append(f"last complete refresh {day(last)}")
    if last and now - last > stale_hours * 3600:
        notices.append(f"last full success {(now - last) / 3600:.0f} hours ago")
    return "External refresh: " + "; ".join(notices) + "." if notices else ""


def receipts(folder: Path) -> tuple[dict | None, dict | None]:
    """The receipt of the last run, and of the last one that read every source to date."""
    latest, success, published = (json.loads(path.read_text()) if path.exists() else None
                                  for path in (folder / f"{name}.json" for name in ("latest", "success", "published")))
    # Stopped right after it published, a run leaves only this receipt.
    if published and (not latest or published.get("started", 0) >= latest.get("started", 0)):
        latest = published
    if published and published["status"] == "succeeded" and (not success or published.get("started", 0) >= success.get("started", 0)):
        success = published
    return latest, success


def notices(folder: Path, config: RefreshSettings) -> list[str]:
    """What to tell a session of the project that gets the digest. `folder` holds the receipts."""
    try:
        told = [summarize(*receipts(folder), time.time(), config.stale_after_hours, config.enabled_sources())]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        told = ["External refresh: health record unreadable. Check the refresh job."]
    if (folder / "pending.json").exists():
        told.append("Project digest publication was interrupted. Verify live sources until refresh recovery completes.")
    return [notice for notice in told if notice]


def report(folder: Path, config: RefreshSettings) -> str:
    """One line on the last runs for `glow-up status`."""
    try:
        latest, success = receipts(folder)
        shown = [f"{label} {time.strftime('%Y-%m-%d %H:%M', time.localtime(moment))}" for label, moment in
                 (("last run", (latest or {}).get("completed", 0)), ("last full success", (success or {}).get("completed", 0))) if moment]
        sources = [f"{name} {source.get('status', 'unknown')}" for name, source in sorted((latest or {}).get("sources", {}).items())
                   if name in config.enabled_sources()]
        return "Source refresh: " + (", ".join(shown) or "no run yet") + ("." + f" Sources: {', '.join(sources)}" if sources else "") + "."
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return "Source refresh: its record cannot be read."
