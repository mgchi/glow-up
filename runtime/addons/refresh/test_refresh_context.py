"""Checks for source coverage, publication recovery, and context retention."""

import concurrent.futures
import contextlib
import datetime as dt
import io
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from addons.refresh.refresh_context import (
    FOLDERS, ROOT_FILES, AgentFailure, AgentResult, Document, GithubSnapshot, Permissions, PermissionSettings,
    RefreshState, Snapshot, SourceHealth, SourceManifest, SourceStatus, Transaction,
    allowed_document, apply_snapshot, connections, digest, github_history, github_snapshot, local_references,
    faults, main, publish, recover, refresh, retain_meetings, run_agent, save_model, staged_digest,
    settings_for_stage, snapshot, validate_stage,
)
from addons.refresh.refresh_health import receipts, summarize
from addons.refresh.refresh_settings import RefreshSettings
from context_store import Settings, Store, atomic_text, lock
from passages import Passages
from session_text import parts


class RefreshTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root = self.base / "context"
        self.stage = self.base / "stage"
        self.tools = self.base / "tools"
        self.tools.mkdir()
        fake_home = self.base / "client"
        self.enterContext(patch("addons.refresh.refresh_context.Path.home", return_value=fake_home))
        servers = ["slack", "linear-server", "notion", "granola"]
        atomic_text(fake_home / ".claude.json", json.dumps({"mcpServers": {s: {} for s in servers}}))
        save_model(self.tools / "settings.json", PermissionSettings(permissions=Permissions(
            allow=[f"mcp__{s}__read" for s in servers], deny=["Bash"])))
        self.before = Snapshot(documents=[
            Document(path="brief.md", text="# Brief\nOld brief\n"),
            Document(path="people.md", text="# People\n"),
            Document(path="decisions.md", text="# Decisions\n"),
            Document(path="inbox.md", text="# Inbox\nOriginal note\n"),
            Document(path="sources.md", text="# Pinned sources\nVerified sources\n## Discovered\n"),
        ])
        apply_snapshot(self.root, self.before, set())
        apply_snapshot(self.stage, self.before, set())
        self.manifest = SourceManifest(run_id="test", sources=[
            SourceStatus(source=name, status="empty")
            for name in ("slack", "linear", "notion", "granola", "github")
        ])
        save_model(self.stage / "source-status.json", self.manifest)

    def settings(self, root: Path, checkout: Path | None = None, entry: dict[str, str] | None = None, **refresh: object) -> Settings:
        """A settings file with the project `example`, unless it gets neither a checkout nor an entry, and with these refresh settings."""
        projects = [{"slug": "example", **({"roots": [str(checkout)]} if checkout else {}), **(entry or {})}] if checkout or entry else []
        path = self.base / "settings.json"
        atomic_text(path, json.dumps({"context_root": str(root), "projects": projects, "refresh": refresh}))
        return Settings(path)

    def session(self, settings: Settings, folder: Path) -> str:
        """What a session that starts in a folder is told."""
        return "\n".join(parts(settings, Store(settings), folder, "glow-up"))

    def updated(self) -> Snapshot:
        return Snapshot(documents=[item.model_copy(update={"text": item.text.replace("Old brief", "New brief").replace("Original note", "Processed note")})
                                   for item in self.before.documents])

    def journal(self, root: Path | None = None) -> Transaction:
        after = self.updated()
        inbox = next(item for item in after.documents if item.path == "inbox.md")
        inbox.text = f"<!-- agent-context-refresh:{digest('test')} -->\n" + inbox.text
        transaction = Transaction(run_id="test", before=self.before, after=after)
        save_model((root or self.root) / "local/refresh/pending.json", transaction)
        return transaction

    def test_publish_preserves_concurrent_append_and_saves_rollback_snapshot(self) -> None:
        with (self.root / "inbox.md").open("a") as handle:
            handle.write("Concurrent note\n")
        publish(self.root, self.before, self.updated(), "test")
        self.assertIn("Processed note\nConcurrent note\n", (self.root / "inbox.md").read_text())
        self.assertIn("New brief", (self.root / "brief.md").read_text())
        saved = Snapshot.model_validate_json((self.root / "local/refresh/last-valid.json").read_text())
        self.assertIn("Concurrent note", next(item.text for item in saved.documents if item.path == "inbox.md"))
        self.assertFalse((self.root / "local/refresh/pending.json").exists())
        publish(self.root, snapshot(self.root), snapshot(self.root), "second")
        self.assertEqual((self.root / "inbox.md").read_text().count("<!-- agent-context-refresh:"), 1)

    def test_non_append_inbox_or_digest_edit_prevents_publication(self) -> None:
        for name in ("inbox.md", "brief.md"):
            with self.subTest(name=name):
                apply_snapshot(self.root, self.before, set())
                atomic_text(self.root / name, "A concurrent edit\n")
                with self.assertRaises(ValueError):
                    publish(self.root, self.before, self.updated(), "test")
                self.assertEqual((self.root / name).read_text(), "A concurrent edit\n")
                self.assertFalse((self.root / "local/refresh/pending.json").exists())

    def test_partial_publication_rolls_back(self) -> None:
        calls = 0

        def interrupted(root: Path, value: Snapshot, managed: set[str]) -> None:
            nonlocal calls
            calls += 1
            if calls == 1:
                atomic_text(root / "brief.md", "# Brief\nNew brief\n")
                raise OSError("interrupted")
            apply_snapshot(root, value, managed)

        with patch("addons.refresh.refresh_context.apply_snapshot", side_effect=interrupted):
            with self.assertRaisesRegex(OSError, "interrupted"):
                publish(self.root, self.before, self.updated(), "test")
        self.assertEqual(snapshot(self.root), self.before)
        self.assertFalse((self.root / "local/refresh/pending.json").exists())

    def test_failed_rollback_retains_journal_for_later_recovery(self) -> None:
        with patch("addons.refresh.refresh_context.apply_snapshot", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                publish(self.root, self.before, self.updated(), "test")
        self.assertTrue((self.root / "local/refresh/pending.json").exists())
        self.assertTrue(recover(self.root))
        self.assertEqual(snapshot(self.root), self.before)
        self.assertFalse(recover(self.root))

    def test_crash_recovery_preserves_appends_before_and_after_inbox_rewrite(self) -> None:
        for applied in (False, True):
            with self.subTest(applied=applied):
                apply_snapshot(self.root, self.before, set())
                transaction = self.journal()
                if applied:
                    apply_snapshot(self.root, transaction.after, set())
                with (self.root / "inbox.md").open("a") as handle:
                    handle.write("Late note\n")
                recover(self.root)
                self.assertEqual((self.root / "inbox.md").read_text(), "# Inbox\nOriginal note\nLate note\n")
                self.assertEqual((self.root / "brief.md").read_text(), "# Brief\nOld brief\n")

    def test_recovery_retains_journal_when_human_changed_interrupted_snapshot(self) -> None:
        self.journal()
        atomic_text(self.root / "brief.md", "Keep this human edit\n")
        with self.assertRaisesRegex(ValueError, "concurrent edit"):
            recover(self.root)
        self.assertTrue((self.root / "local/refresh/pending.json").exists())
        self.assertEqual((self.root / "brief.md").read_text(), "Keep this human edit\n")

    def test_recovery_reads_back_the_files_of_two_digests(self) -> None:
        self.before.documents.append(Document(path="projects/old.md", text="x" * 900))
        apply_snapshot(self.root, self.before, set())
        transaction = self.journal()
        transaction.after.documents[-1] = Document(path="projects/new.md", text="y" * 900)
        save_model(self.root / "local/refresh/pending.json", transaction)
        # Stopped halfway, the publication wrote its files and took none out.
        apply_snapshot(self.root, transaction.after, set())
        with patch("addons.refresh.refresh_context.MAX_BYTES", 1800):
            self.assertTrue(recover(self.root))
            self.assertEqual(snapshot(self.root), self.before)

    def test_marker_disambiguates_common_inbox_prefix(self) -> None:
        self.before.documents[3].text = "# Inbox\n"
        apply_snapshot(self.root, self.before, set())
        transaction = self.journal()
        transaction.after.documents[3].text += "Generated note\n"
        save_model(self.root / "local/refresh/pending.json", transaction)
        apply_snapshot(self.root, transaction.after, set())
        with (self.root / "inbox.md").open("a") as handle:
            handle.write("Concurrent note\n")
        recover(self.root)
        self.assertEqual((self.root / "inbox.md").read_text(), "# Inbox\nConcurrent note\n")

    def test_complete_manifest_is_required_and_empty_sources_are_valid(self) -> None:
        self.assertEqual(validate_stage(self.stage, self.before, "test"), self.before)
        for bad in ("partial", "unavailable", "error"):
            value = self.manifest.model_copy(deep=True)
            value.sources[0] = SourceStatus(source="slack", status=bad)
            save_model(self.stage / "source-status.json", value)
            self.assertEqual(validate_stage(self.stage, self.before, "test"), self.before)
        value.sources[0] = SourceStatus(source="slack", status="empty")
        save_model(self.stage / "source-status.json", value)
        self.assertEqual(validate_stage(self.stage, self.before, "test"), self.before)
        with self.assertRaisesRegex(ValueError, "requested sources"):
            validate_stage(self.stage, self.before, "wrong-run")
        value.sources[0] = value.sources[1]
        save_model(self.stage / "source-status.json", value)
        with self.assertRaises(ValueError):
            validate_stage(self.stage, self.before, "test")

    def test_restricted_paths_symlinks_and_pinned_sources(self) -> None:
        for name in ("../outside.md", "projects/../../outside.md", "local/personal.md", "projects/sub/page.md", ".env"):
            self.assertFalse(allowed_document(name))
            with self.assertRaises(ValueError):
                apply_snapshot(self.stage, Snapshot(documents=[Document(path=name, text="text")]), set())
        outside = self.base / "outside.md"
        outside.write_text("Keep me")
        (self.stage / "unexpected.md").symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "symlinks"):
            validate_stage(self.stage, self.before, "test")
        (self.stage / "unexpected.md").unlink()
        atomic_text(self.stage / "sources.md", "Changed pinned source\n## Discovered\n")
        with self.assertRaisesRegex(ValueError, "Pinned source"):
            validate_stage(self.stage, self.before, "test")
        self.assertEqual(outside.read_text(), "Keep me")

    def test_size_limits_and_secret_patterns(self) -> None:
        for text in ("line\n" * 81, "x" * 24001, "ghp_" + "x" * 30):
            atomic_text(self.stage / "brief.md", text)
            with self.assertRaises(ValueError):
                validate_stage(self.stage, self.before, "test")

    def test_transitive_relative_and_absolute_references_retain_old_meetings(self) -> None:
        value = Snapshot(documents=[
            Document(path="brief.md", text="[Plan](projects/plan.md)"),
            Document(path="projects/plan.md", text="[Meeting](../meetings/2020-01-01-a.md#decision)"),
            Document(path="meetings/2020-01-01-a.md", text=f"[Previous](<{Path.home()}/context/meetings/2019-01-01-b.md>)"),
            Document(path="meetings/2019-01-01-b.md", text="Accepted decision"),
            Document(path="meetings/2020-02-01-unused.md", text="Obsolete meeting"),
        ])
        result = retain_meetings(value, dt.date(2026, 10, 13))
        self.assertEqual([item.path for item in result.documents], [item.path for item in value.documents[:4]])
        self.assertEqual(local_references(Document(path="brief.md", text="[x]: ~/context/people.md\n[Remote](https://example.com/x.md)")), {"people.md"})
        atomic_text(self.stage / "projects/plan.md", "[Missing](../meetings/missing.md)")
        with self.assertRaisesRegex(ValueError, "Broken digest reference"):
            validate_stage(self.stage, self.before, "test")

    def test_recent_meetings_are_capped_and_referenced_overflow_is_rejected(self) -> None:
        today = dt.date(2026, 10, 13)
        meetings = [Document(path=f"meetings/2026-10-13-{index:03d}.md", text="Recent meeting") for index in range(165)]
        brief = Document(path="brief.md", text="Current brief")
        result = retain_meetings(Snapshot(documents=[brief, *meetings]), today)
        self.assertEqual(len(result.documents), 161)
        linked = Document(path="brief.md", text="\n".join(f"[Meeting]({item.path})" for item in meetings))
        after = retain_meetings(Snapshot(documents=[linked, *meetings]), today)
        self.assertEqual([(fault.path, fault.issue) for fault in faults(Snapshot(documents=[brief]), after, None, RefreshSettings()) if fault.path == "meetings"],
                         [("meetings", "size-limit")])

    def test_open_inventory_is_paged_independently_and_detects_one_extra(self) -> None:
        opened = [{"number": n, "author": {"login": "Reader"}, "reviewRequests": [{"login": "reader"}]} for n in range(120)]
        def gh(args, **kwargs):
            rows = opened if "open" in args else []
            return subprocess.CompletedProcess(args, 0, json.dumps(rows), "")
        with patch("addons.refresh.refresh_context.command", side_effect=gh) as command:
            result = github_snapshot(1000, "example/project", "reader", until=2000, inventory_limit=120)
            self.assertEqual(len(result.mine), 120)
            self.assertEqual(len(result.review_requested), 120)
            self.assertIn("121", command.call_args_list[0].args[0])
            with self.assertRaisesRegex(ValueError, "inventory exceeds"):
                github_snapshot(1000, "example/project", "reader", until=2000, inventory_limit=119)

    def test_history_splits_full_search_and_deduplicates(self) -> None:
        pages = [[{"number": i} for i in range(1000)], [{"number": 1}], [{"number": 1}, {"number": 2}]]
        with patch("addons.refresh.refresh_context.github_rows", side_effect=pages) as rows:
            self.assertEqual(github_history("example/repo", "reader", 20, 29, merged=True), [{"number": 1}, {"number": 2}])
            self.assertIn("merged:1970-01-01T00:00:20Z..1970-01-01T00:00:24Z", rows.call_args_list[1].args[0])
            self.assertIn("merged:1970-01-01T00:00:25Z..1970-01-01T00:00:29Z", rows.call_args_list[2].args[0])
        with patch("addons.refresh.refresh_context.github_rows", return_value=pages[0]):
            with self.assertRaisesRegex(ValueError, "collection budget"):
                github_history("example/repo", "reader", 20, 20, merged=False)

    def test_incremental_window_uses_previous_start_with_overlap_and_keeps_failed_state(self) -> None:
        started = time.time() - 7200
        previous = RefreshState(run_id="previous", status="succeeded", completed=started + 1200,
                                started=started, since=started - 3600, mode="incremental")
        save_model(self.root / "local/refresh/success.json", previous)
        atomic_text(self.tools / "prompt.md", "Refresh these files.")
        github = GithubSnapshot(mine=[], review_requested=[], involving_user=[], merged_in_window=[], other_open=[])
        with patch("addons.refresh.refresh_context.github_snapshot", return_value=github), patch("addons.refresh.refresh_context.run_agent", side_effect=ValueError("provider unavailable")) as agent:
            with self.assertRaisesRegex(ValueError, "provider unavailable"):
                refresh(self.root, self.tools, False)
        latest = RefreshState.model_validate_json((self.root / "local/refresh/latest.json").read_text())
        self.assertAlmostEqual(latest.since, started - 3600)
        self.assertEqual(latest.status, "failed")
        self.assertEqual(agent.call_args.args[3:5], (10, 2400))
        self.assertEqual(RefreshState.model_validate_json((self.root / "local/refresh/success.json").read_text()), previous)
        self.assertEqual(snapshot(self.root), self.before)

    def test_permissions_are_limited_to_stage_and_read_only_source_allowlist(self) -> None:
        source = PermissionSettings(permissions=Permissions(allow=["Read", "Bash", "mcp__slack__slack_search"], deny=["Bash"]))
        permissions = settings_for_stage(source, self.stage).permissions
        self.assertIn(f"Read(/{self.stage}/**)", permissions.allow)
        self.assertIn(f"Write(/{self.stage}/**)", permissions.allow)
        self.assertIn(f"Edit(/{self.stage}/**)", permissions.allow)
        self.assertNotIn("Bash", permissions.allow)
        self.assertEqual(permissions.deny, ["Bash", f"Write(/{self.stage}/sources.md)", f"Edit(/{self.stage}/sources.md)"])

    def test_discovery_updates_preserve_pinned_bytes_and_support_legacy_sources(self) -> None:
        original = next(item for item in self.before.documents if item.path == "sources.md")
        for old in ("# Pinned sources\nChecked link\n## Discovered\nOld link", "# Sources without a final newline"):
            original.text = old
            apply_snapshot(self.stage, self.before, set())
            atomic_text(self.stage / ".cache/discovered.md", "A dated, verified public link.\n")
            after = validate_stage(self.stage, self.before, "test")
            result = next(item.text for item in after.documents if item.path == "sources.md")
            self.assertTrue(result.startswith(old.partition("## Discovered")[0]))
            self.assertIn("## Discovered\nA dated", result)
            atomic_text(self.stage / "sources.md", "Edited the protected section.")
            with self.assertRaisesRegex(ValueError, "Pinned source"):
                staged_digest(self.stage, self.before)

    def test_validation_failure_reaches_briefing_alongside_missing_connector(self) -> None:
        checkout = self.base / "checkout"
        checkout.mkdir()
        settings = self.settings(self.base / "store", checkout, enabled=True, project="example")
        root = settings.project("example").notes
        atomic_text(self.tools / "prompt.md", "Keep a concise digest.")
        config = RefreshSettings(sources={"notion": {"mcp_server": "missing"}})
        def invalid(stage, tools, prompt, *args, **kwargs):
            self.assertNotIn("\nnotion: ", prompt)
            atomic_text(stage / "source-status.json", '{"private_field":"synthetic diagnostic"}')
            return AgentResult(subtype="success", is_error=False)
        github = GithubSnapshot(mine=[], review_requested=[], involving_user=[], merged_in_window=[], other_open=[])
        with patch("addons.refresh.refresh_context.github_snapshot", return_value=github), patch("addons.refresh.refresh_context.run_agent", side_effect=invalid):
            with self.assertRaisesRegex(ValueError, "manifest is malformed"):
                refresh(root, self.tools, False, config=config)
        latest, _ = receipts(root / "local/refresh")
        self.assertEqual(latest["issue"], "manifest-format")
        self.assertNotIn("private_field", json.dumps(latest))
        told = self.session(settings, checkout)
        self.assertIn("notion unavailable", told)
        self.assertIn("manifest is malformed", told)
        self.assertNotIn("private_field", told)

    def test_agent_failure_payloads_never_count_as_success(self) -> None:
        fake_home = self.base / "home"
        fake_home.mkdir()
        atomic_text(fake_home / ".claude.json", json.dumps({"mcpServers": {name: {} for name in ("slack", "linear-server", "notion", "granola")}}))
        save_model(self.tools / "settings.json", PermissionSettings(permissions=Permissions(allow=[], deny=[])))
        stdout, stderr = self.base / "out.json", self.base / "err.txt"
        for rc, subtype, error in ((1, "success", False), (0, "error_max_budget_usd", True), (0, "success", True)):
            def launch(args: list[str], **kwargs: object) -> Mock:
                stdout.write_text(AgentResult(subtype=subtype, is_error=error, total_cost_usd=2.5).model_dump_json())
                return Mock(wait=Mock(return_value=rc))

            with (
                self.subTest(rc=rc, subtype=subtype, error=error),
                patch("addons.refresh.refresh_context.Path.home", return_value=fake_home),
                patch("addons.refresh.refresh_context.shutil.which", return_value="/fake/bin/claude"),
                patch("addons.refresh.refresh_context.agents", return_value="{}"),
                patch("addons.refresh.refresh_context.subprocess.Popen", side_effect=launch),
            ):
                with self.assertRaisesRegex(ValueError, "Refresh agent failed") as raised:
                    run_agent(self.stage, self.tools, "prompt", 10, 30, stdout, stderr)
                self.assertEqual(raised.exception.cost, 2.5)

    def test_shared_read_lock_blocks_partial_digest_and_pending_recovery_hides_it(self) -> None:
        checkout = self.base / "checkout"
        checkout.mkdir()
        settings = self.settings(self.root, checkout, enabled=True, project="example")
        project = settings.project("example").notes
        atomic_text(self.root / "local/personal.md", "Keep answers concise.")
        atomic_text(project / "context.md", "Example project kernel.")
        atomic_text(project / "brief.md", "INCOMPLETE PUBLISHED DIGEST")
        entered = threading.Event()

        def read() -> str:
            entered.set()
            return self.session(settings, checkout)

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            with lock(project / "local/publish.lock"):
                future = pool.submit(read)
                self.assertTrue(entered.wait(1))
                self.assertFalse(future.done())
                self.journal(project)
            packet = future.result(timeout=3)
        self.assertNotIn("INCOMPLETE PUBLISHED DIGEST", packet)
        self.assertIn("Keep answers concise.", packet)
        self.assertIn("Example project kernel.", packet)
        self.assertIn("interrupted", packet.lower())

    def test_disabled_refresh_needs_no_project(self) -> None:
        settings = self.settings(self.root)
        with patch("sys.argv", ["refresh-context", "--settings", str(settings.path)]), patch("addons.refresh.refresh_context.refresh") as run:
            self.assertEqual(main(), 0)
        run.assert_not_called()

    def test_three_week_backlog_and_reconnection_keep_separate_source_cursors(self) -> None:
        now = 1800000000
        week = 7 * 86400
        start = now - 3 * week
        previous = RefreshState(run_id="old", status="succeeded", started=start, completed=start+10, since=start-3600, mode="incremental")
        save_model(self.root / "local/refresh/success.json", previous)
        config = RefreshSettings(sources={name: {"enabled": False} for name in ("granola", "linear", "slack")})
        atomic_text(self.tools / "prompt.md", "Custom project.")
        github = GithubSnapshot(mine=[], review_requested=[], involving_user=[], merged_in_window=[], other_open=[])
        responses = iter(["needs-sign-in", "empty", "empty", "empty"])
        def gather(stage, tools, prompt, *args, **kwargs):
            run_id = prompt.split("Run ID: ")[1].splitlines()[0]
            save_model(stage / "source-status.json", SourceManifest(run_id=run_id, sources=[
                SourceStatus(source="github", status="empty"), SourceStatus(source="notion", status=next(responses))]))
            return AgentResult(subtype="success", is_error=False)
        with patch("addons.refresh.refresh_context.time.time", return_value=now), patch("addons.refresh.refresh_context.github_snapshot", return_value=github), \
                patch("addons.refresh.refresh_context.run_agent", side_effect=gather):
            for days_github, days_notion in ((7, 0), (14, 7), (21, 14), (21, 21)):
                refresh(self.root, self.tools, False, config=config)
                state = RefreshState.model_validate_json((self.root / "local/refresh/published.json").read_text())
                self.assertEqual(state.sources["github"].through, start + days_github * 86400)
                self.assertEqual(state.sources["notion"].through, start + days_notion * 86400)
                self.assertEqual(state.status, "succeeded" if days_notion == 21 else "partial")
                self.assertEqual(state.sources["slack"].status, "disabled")

    def trim_fixture(self, repaired: str) -> tuple[list[str], RefreshSettings]:
        now = 1800000000
        save_model(self.root / "local/refresh/success.json", RefreshState(
            run_id="old", status="succeeded", started=now - 3600, completed=now - 3590, since=now - 7200, mode="incremental"))
        atomic_text(self.root / "decisions.md", "# Decisions\n" + "Earlier decision.\n" * 139)
        atomic_text(self.tools / "prompt.md", "Custom project.")
        prompts: list[str] = []
        self.budgets: list[float] = []
        def agent(stage, tools, prompt, budget, *args, **kwargs):
            prompts.append(prompt)
            self.budgets.append(budget)
            if len(prompts) == 1:
                run_id = prompt.split("Run ID: ")[1].splitlines()[0]
                save_model(stage / "source-status.json", SourceManifest(run_id=run_id, sources=[SourceStatus(source="github", status="empty")]))
                atomic_text(stage / "decisions.md", "# Decisions\n" + "Added decision.\n" * 170)
            else:
                atomic_text(stage / "decisions.md", repaired)
            return AgentResult(subtype="success", is_error=False, total_cost_usd=1)
        github = GithubSnapshot(mine=[], review_requested=[], involving_user=[], merged_in_window=[], other_open=[])
        for target, value in (("addons.refresh.refresh_context.time.time", now), ("addons.refresh.refresh_context.github_snapshot", github)):
            self.enterContext(patch(target, return_value=value))
        self.enterContext(patch("addons.refresh.refresh_context.run_agent", side_effect=agent))
        return prompts, RefreshSettings(sources={name: {"enabled": False} for name in ("granola", "linear", "notion", "slack")})

    def test_oversize_digest_file_gets_one_trim_pass_and_publishes(self) -> None:
        prompts, config = self.trim_fixture("# Decisions\nKept decision.\n")
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            refresh(self.root, self.tools, False, config=config)
        self.assertEqual((len(prompts), self.budgets), (2, [config.incremental_budget_usd, config.incremental_budget_usd - 1]))
        self.assertIn("cost=$2.00", printed.getvalue())
        self.assertNotIn("decisions.md: 140 of 150 lines", prompts[0])
        self.assertIn("decisions.md: 171 of 150 lines", prompts[1])
        self.assertIn("about four fifths of both caps and no further", prompts[1])
        self.assertIn("oldest entries first", prompts[1])
        self.assertNotIn("brief.md", prompts[1])
        self.assertEqual((self.root / "decisions.md").read_text(), "# Decisions\nKept decision.\n")
        state = RefreshState.model_validate_json((self.root / "local/refresh/published.json").read_text())
        self.assertEqual(state.status, "succeeded")

    def test_trim_pass_runs_once_and_a_still_oversize_file_reports_the_size_limit(self) -> None:
        prompts, config = self.trim_fixture("# Decisions\n" + "Added decision.\n" * 170)
        with self.assertRaises(ValueError), contextlib.redirect_stdout(io.StringIO()) as printed:
            refresh(self.root, self.tools, False, config=config)
        self.assertEqual(len(prompts), 2)
        self.assertIn("exceeds a size limit. Consolidate the digest. Files: decisions.md.", printed.getvalue())
        state = RefreshState.model_validate_json((self.root / "local/refresh/latest.json").read_text())
        self.assertEqual((state.status, state.issue), ("failed", "size-limit"))
        self.assertEqual((self.root / "decisions.md").read_text(), "# Decisions\n" + "Earlier decision.\n" * 139)

    def test_no_second_pass_runs_once_the_budget_is_spent(self) -> None:
        prompts, config = self.trim_fixture("# Decisions\nKept decision.\n")
        config.incremental_budget_usd = 1
        with self.assertRaisesRegex(ValueError, "size limit"):
            refresh(self.root, self.tools, False, config=config)
        self.assertEqual(len(prompts), 1)
        self.assertEqual((self.root / "decisions.md").read_text(), "# Decisions\n" + "Earlier decision.\n" * 139)

    # The day of the first run below. The clock that run_with patches also tells which day it is.
    TODAY = dt.date.fromtimestamp(1800000000)

    def run_with(self, statuses: dict[str, str], *passes: dict[str, str], now: float = 1800000000, not_set_up: str = "",
                 stops: Exception | None = None, **settings: int) -> RefreshState:
        """One refresh whose model reports these statuses and writes these files, in one pass or two. Like the real one, it cannot delete a file."""
        off = {"github", "granola", "linear", "notion", "slack"} - statuses.keys() - {not_set_up}
        config = RefreshSettings(**{"bootstrap_days": 7, **settings}, sources={name: {"enabled": False} for name in off})
        atomic_text(self.tools / "prompt.md", "Custom project.")
        self.prompts: list[str] = []

        def gather(stage: Path, tools: Path, prompt: str, *args: object, **kwargs: object) -> AgentResult:
            self.prompts.append(prompt)
            if len(self.prompts) == 1:
                self.found = (stage / ".cache/discovered.md").read_text()
                run_id = prompt.split("Run ID: ")[1].splitlines()[0]
                save_model(stage / "source-status.json", SourceManifest(run_id=run_id, sources=[
                    SourceStatus(source=name, status=status) for name, status in statuses.items()]))
            for name, text in passes[len(self.prompts) - 1].items() if len(self.prompts) <= len(passes) else ():
                atomic_text(stage / name, text)
            if stops and len(self.prompts) == 2:
                raise stops
            return AgentResult(subtype="success", is_error=False)

        github = GithubSnapshot(mine=[], review_requested=[], involving_user=[], merged_in_window=[], other_open=[])
        with patch("addons.refresh.refresh_context.time.time", return_value=now), patch("addons.refresh.refresh_context.github_snapshot", return_value=github), \
                patch("addons.refresh.refresh_context.run_agent", side_effect=gather):
            refresh(self.root, self.tools, False, config=config)
        return RefreshState.model_validate_json(self.text("local/refresh/latest.json"))

    def text(self, name: str) -> str:
        return (self.root / name).read_text()

    def test_the_guard_knows_the_words_of_every_file_a_refresh_writes(self) -> None:
        names = [*ROOT_FILES, *(f"{folder}/github.md" for folder in FOLDERS)]
        texts = {name: " ".join(f"note{place}word{number}" for number in range(30)) for place, name in enumerate(names)}
        for name, text in texts.items():
            atomic_text(self.root / name, text)
        index = Passages(self.settings(self.root))
        self.addCleanup(index.connection.close)
        self.assertTrue(index.update(time.monotonic() + 60))
        for name, text in texts.items():
            with self.subTest(name=name):
                self.assertEqual(set(index.found(text).values()), {name})

    def test_a_source_that_is_not_read_leaves_the_digest_to_the_others(self) -> None:
        first, day = 1800000000, 86400
        self.assertEqual(self.run_with({"github": "empty", "notion": "empty"}, {
            "projects/plan.md": "# Plan\n", "decisions.md": "# Decisions\nShip on Friday.\n"}, now=first).status, "succeeded")
        emptied = {"projects/plan.md": "", "decisions.md": "", "inbox.md": ""}
        for status in ("unavailable", "needs-sign-in", "truncated", "failed", "partial", "error"):
            with self.subTest(status=status):
                outcome = {"partial": "truncated", "error": "failed"}.get(status, status)
                atomic_text(self.root / "brief.md", "# Brief\nFirst.\n")
                state = self.run_with({"github": "ok", "notion": status}, {
                    "brief.md": "# Brief\nSecond.\n", "source-updates/github.md": "A dated release.",
                    "source-updates/notion.md": "Not verified.", **emptied}, now=first + day)
                self.assertEqual((state.status, state.sources["notion"].status, state.sources["notion"].through), ("partial", outcome, first))
                self.assertEqual(self.text("brief.md"), "# Brief\nSecond.\n")
                self.assertIn("A dated release.", self.text("source-updates/github.md"))
                self.assertFalse((self.root / "source-updates/notion.md").exists())
                # Notion may still need the topic and the decisions the model emptied. The inbox is there to be emptied.
                self.assertEqual((self.text("projects/plan.md"), self.text("decisions.md")), ("# Plan\n", "# Decisions\nShip on Friday.\n"))
                self.assertNotIn("Original note", self.text("inbox.md"))
                self.assertEqual(RefreshState.model_validate_json(self.text("local/refresh/success.json")).started, first)
        state = self.run_with({"github": "empty", "notion": "empty"}, emptied, now=first + 2 * day)
        self.assertEqual(state.status, "succeeded")
        self.assertFalse((self.root / "projects/plan.md").exists())
        self.assertEqual(self.text("decisions.md"), "# Decisions\nShip on Friday.\n")

    def test_meetings_leave_by_age_and_count_while_a_source_is_away(self) -> None:
        first, hour = 1800000000, 3600
        today = self.TODAY
        atomic_text(self.root / "meetings/2020-01-02-nothing-links-here.md", "Old")
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            self.run_with({"github": "empty", "notion": "empty"}, {
                "projects/start.md": "[Kickoff](../meetings/2020-01-01-kickoff.md)", "meetings/2020-01-01-kickoff.md": "Kickoff"}, now=first)
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual([path.name for path in (self.root / "meetings").iterdir()], ["2020-01-01-kickoff.md"])
        self.assertIn("Files that left: meetings/2020-01-02-nothing-links-here.md\n", printed.getvalue())
        # Some of the user's own notes have names that start with no date.
        own = {"meetings/1on1-dana.md", "meetings/2019-plan.md", "meetings/standup.md"}
        for name in own:
            atomic_text(self.root / name, "The user's own notes.")
        # The digest may hold 12 files here, and each run adds three meetings to it.
        with patch("addons.refresh.refresh_context.MAX_FILES", 14):
            for number in range(1, 11):
                met = {f"meetings/{today - dt.timedelta(days=20 - number)}-{part}.md": "A meeting." for part in "abc"}
                state = self.run_with({"github": "empty", "notion": "unavailable"}, met, now=first + number * hour, meeting_count=6)
                self.assertEqual(state.status, "partial")
                self.assertIn("out 90 days after the date in its name unless another digest file links to it, and keeps at most 6, the newest first", self.prompts[0])
                kept = {str(path.relative_to(self.root)) for path in (self.root / "meetings").iterdir()}
                # There is room for two more, and the newest take it.
                self.assertEqual(kept, own | {"meetings/2020-01-01-kickoff.md", *sorted(met)[1:]})
            back = self.run_with({"github": "empty", "notion": "empty"}, {"projects/start.md": "No link any more."}, now=first + 11 * hour, meeting_count=6)
        self.assertEqual(back.status, "succeeded")
        self.assertFalse((self.root / "meetings/2020-01-01-kickoff.md").exists())
        self.assertLess(own, {str(path.relative_to(self.root)) for path in (self.root / "meetings").iterdir()})
        self.run_with({"github": "empty", "notion": "unavailable"}, {}, now=first + 12 * hour, meeting_days=9)
        self.assertIn("out 9 days after the date in its name unless another digest file links to it, and keeps at most 160", self.prompts[0])
        self.assertEqual({str(path.relative_to(self.root)) for path in (self.root / "meetings").iterdir()}, own)

    def test_a_recent_meeting_keeps_the_older_ones_it_links_to(self) -> None:
        recent, old = f"meetings/{dt.date.today()}-review.md", "meetings/2020-01-01-kickoff.md"
        value = Snapshot(documents=[Document(path="brief.md", text="A brief."), Document(path=old, text="Kickoff"),
                                    Document(path=recent, text="[Kickoff](2020-01-01-kickoff.md) and [gone](gone.md)")])
        for count, kept in ((2, {"brief.md", old, recent}), (1, {"brief.md"})):
            self.assertEqual({item.path for item in retain_meetings(value, count=count).documents}, kept)

    def test_a_source_that_gives_only_a_part_at_first_holds_topics_back(self) -> None:
        first, day = 1800000000, 86400
        for number, status in enumerate(("truncated", "truncated", "failed", "needs-sign-in")):
            state = self.run_with({"github": "empty", "slack": status}, {"projects/plan.md": "" if number else "# Plan\n"}, now=first + number * day)
            # Slack was read to where its first days begin, which the next run asks for again.
            self.assertEqual((state.status, state.sources["slack"].through), ("partial", first - 7 * day))
            # What Slack gave went into this file, and Slack has not given the rest.
            self.assertEqual(self.text("projects/plan.md"), "# Plan\n")
            self.assertEqual("Sources not up to date in this run: slack." in self.prompts[0], number > 0)

    def test_a_source_that_was_never_set_up_holds_nothing_back(self) -> None:
        shutil.rmtree(self.root)
        atomic_text(Path.home() / ".claude.json", json.dumps({"mcpServers": {"slack": {}}}))
        state = self.run_with({"github": "empty", "slack": "ok"}, {
            "source-updates/slack.md": "A dated thread.", "source-updates/notion.md": "x" * 24001,
            "brief.md": "# Brief\nWhat Slack says.\n", "projects/plan.md": "# Plan\n"}, not_set_up="notion")
        self.assertEqual((state.status, state.sources["notion"].status), ("succeeded", "unavailable"))
        self.assertEqual(self.text("brief.md"), "# Brief\nWhat Slack says.\n")
        self.assertNotIn("Sources not up to date", self.prompts[0])
        self.assertFalse((self.root / "source-updates/notion.md").exists())
        success = RefreshState.model_validate_json(self.text("local/refresh/success.json"))
        self.assertIn("notion unavailable", summarize(state.model_dump(), success.model_dump(), 1800000000, 26))
        self.assertIn("last full success", summarize(state.model_dump(), success.model_dump(), 1800000000 + 27 * 3600, 26))
        self.run_with({"github": "empty", "slack": "empty"}, {"projects/plan.md": ""}, now=1800090000, not_set_up="notion")
        self.assertFalse((self.root / "projects/plan.md").exists())

    def test_a_source_that_never_gave_a_thing_holds_nothing_back(self) -> None:
        for number, status in enumerate(("unavailable", "needs-sign-in", "failed")):
            state = self.run_with({"github": "empty", "granola": status}, {}, now=1800000000 + number * 86400)
            self.assertEqual((state.status, state.sources["granola"].status, state.sources["granola"].through), ("succeeded", status, 0))

    def test_a_run_that_read_no_source_changes_nothing(self) -> None:
        before = snapshot(self.root)
        for statuses in ({"github": "unavailable"}, {"github": "failed", "notion": "needs-sign-in"}):
            with self.subTest(statuses=statuses):
                with self.assertRaisesRegex(ValueError, "No enabled source completed collection"):
                    self.run_with(statuses, {"brief.md": "# Brief\nNothing was read.\n"})
                self.assertEqual(snapshot(self.root), before)
                state = RefreshState.model_validate_json(self.text("local/refresh/latest.json"))
                self.assertEqual((state.status, state.reason, state.sources["github"].status), ("failed", "source", statuses["github"]))

    def test_a_run_publishes_all_of_its_files_or_none(self) -> None:
        self.run_with({"github": "ok", "notion": "empty"}, {"source-updates/github.md": "First release.", "decisions.md": "# Decisions\nShip on Friday.\n"})
        before = snapshot(self.root)
        # The decision moves into a file that breaks a rule. Published without it, the digest would lose the decision.
        moved = {"source-updates/github.md": "Second release.", "decisions.md": "# Decisions\n"}
        broken = {"projects/big.md": "Ship on Friday.\n" * 151, "projects/key.md": "Ship on Friday. ghp_" + "x" * 30, "projects/link.md": "[Ship on Friday](gone.md)"}
        for name, text in broken.items():
            for statuses in ({"github": "ok", "notion": "empty"}, {"github": "ok", "notion": "unavailable"}):
                with self.subTest(name=name, statuses=statuses):
                    with self.assertRaises(ValueError), contextlib.redirect_stdout(io.StringIO()) as printed:
                        self.run_with(statuses, {**moved, name: text}, now=1800090000)
                    self.assertIn(f"Files: {name}.", printed.getvalue())
                    self.assertEqual(snapshot(self.root), before)
                    state = RefreshState.model_validate_json(self.text("local/refresh/latest.json"))
                    # The next run reads the same days again.
                    self.assertEqual((state.status, state.sources["github"].through), ("failed", 1800000000))
        with self.assertRaisesRegex(ValueError, "Broken digest reference"), contextlib.redirect_stdout(io.StringIO()) as printed:
            self.run_with({"github": "empty", "notion": "empty"}, {"people.md": "A line.\n" * 151},
                          {"people.md": "A line.\n", "brief.md": "[Gone](projects/gone.md)"}, now=1800090000)
        self.assertIn("Files: brief.md.", printed.getvalue())
        self.assertEqual(snapshot(self.root), before)

    def test_a_stage_without_a_core_file_is_not_published(self) -> None:
        for name in ("brief.md", "people.md", "decisions.md", "inbox.md", "sources.md"):
            with self.subTest(name=name):
                held = (self.stage / name).read_text()
                (self.stage / name).unlink()
                with self.assertRaisesRegex(ValueError, "missing a core digest file"):
                    validate_stage(self.stage, self.before, "test")
                atomic_text(self.stage / name, held)

    def test_the_model_gets_one_pass_to_mend_what_breaks_a_rule(self) -> None:
        self.run_with({"github": "empty"}, {f"projects/{number:02d}.md": "A project." for number in range(40)})
        first = {"people.md": "# People\nDana leads the launch.\nReads @/etc/hosts here\nLee joined.\n", "brief.md": "# Brief\n[The plan](projects/plan.md)\n", "projects/new.md": "New.",
                 "source-updates/github.md": "Merged: Import the export API from @/lib/export", ".cache/discovered.md": "A source.\n" * 201}
        second = {"people.md": "# People\nReads the hosts file\n", "brief.md": "# Brief\nThe plan\n", "projects/new.md": "", "projects/00.md": "A project. New.",
                  "source-updates/github.md": "Merged: Import the export API from its own folder", ".cache/discovered.md": "A source.\n"}
        state = self.run_with({"github": "ok"}, first, second, now=1800090000)
        self.assertEqual((state.status, len(self.prompts)), ("succeeded", 2))
        for told in ("people.md: line 3 reads as a credential or a file import", "brief.md: links to projects/plan.md, which is not there",
                     "projects: 41 files, where 40 is the most", "source-updates/github.md: line 1 reads as", ".cache/discovered.md: 201 of 200 lines"):
            self.assertIn("\n" + told, self.prompts[1])
        self.assertEqual((self.text("people.md"), self.text("projects/00.md")), ("# People\nReads the hosts file\n", "A project. New."))
        self.assertEqual(self.text("sources.md"), "# Pinned sources\nVerified sources\n## Discovered\nA source.\n")
        self.assertFalse((self.root / "projects/new.md").exists())
        # Added below what is there, a line is named by its place in the file as the model finds it.
        note, sources = self.text("source-updates/github.md"), self.text("sources.md").replace("## Discovered\n", "## Discovered\n\n")
        self.assertTrue(note.startswith("> Source coverage through"))
        atomic_text(self.root / "sources.md", sources)
        self.run_with({"github": "empty"}, {}, now=1800100000)
        found = self.found
        self.assertEqual((found, self.text("sources.md")), ("A source.\n", sources))
        self.run_with({"github": "ok"}, {"source-updates/github.md": note + "\nSee @/docs/setup\n", ".cache/discovered.md": found + "See @/docs/setup\n"},
                      {"source-updates/github.md": note, ".cache/discovered.md": found}, now=1800180000)
        for told in ("source-updates/github.md: line 4 reads as", ".cache/discovered.md: line 2 reads as"):
            self.assertIn("\n" + told, self.prompts[1])

    def test_a_second_pass_that_stops_early_publishes_nothing(self) -> None:
        self.run_with({"github": "empty"}, {f"projects/{number:02d}.md": "A project." for number in range(40)})
        before = snapshot(self.root)
        for stops in (ValueError("Refresh agent failed: exit=1, subtype=error_max_budget_usd"), subprocess.TimeoutExpired("claude", 2400)):
            # It emptied the new file and ended before the text was in another one, so no rule is broken any more.
            with self.subTest(stops=stops), self.assertRaisesRegex(ValueError, "size limit"), contextlib.redirect_stdout(io.StringIO()) as printed:
                self.run_with({"github": "empty"}, {"projects/new.md": "New."}, {"projects/new.md": ""}, now=1800090000, stops=stops)
            self.assertEqual((len(self.prompts), snapshot(self.root)), (2, before))
            self.assertIn("failed during validation", printed.getvalue())
            self.assertIn("Files: projects.", printed.getvalue())
            self.assertEqual(RefreshState.model_validate_json(self.text("local/refresh/latest.json")).sources["github"].through, 1800000000)

    def test_a_source_with_news_and_no_note_is_read_again(self) -> None:
        self.run_with({"github": "empty", "slack": "ok"}, {"source-updates/slack.md": "First thread."})
        for note in ("", " \n"):
            with self.subTest(note=note):
                # Another pass has not seen what the source said, so it could only make the note up.
                state = self.run_with({"github": "empty", "slack": "ok"}, {"source-updates/slack.md": note, "brief.md": "# Brief\nNew.\n"}, now=1800090000)
                self.assertEqual((state.status, state.sources["slack"].status, state.sources["slack"].through, len(self.prompts)),
                                 ("partial", "truncated", 1800000000, 1))
                self.assertEqual(self.text("brief.md"), "# Brief\nNew.\n")
                self.assertIn("First thread.", self.text("source-updates/slack.md"))

    def test_one_pass_is_told_every_rule_that_is_broken(self) -> None:
        today = self.TODAY
        met = {f"meetings/{today}-{number}.md": "A meeting." for number in range(5)}
        linked = "# Brief\n" + "\n".join(f"[Meeting]({name})" for name in met)
        state = self.run_with({"github": "empty"}, {**met, "brief.md": linked, "people.md": "A line.\n" * 151},
                              {"brief.md": "\n".join(linked.split("\n")[:4]), "people.md": "A line.\n" * 120}, meeting_count=3)
        self.assertEqual((state.status, len(self.prompts)), ("succeeded", 2))
        self.assertIn("\nmeetings: 5 files, where 3 is the most. Turn the links to the 2 oldest into plain text", self.prompts[1])
        self.assertIn("\npeople.md: 151 of 150 lines", self.prompts[1])
        self.assertEqual(len(list((self.root / "meetings").iterdir())), 3)

    def test_a_new_note_that_would_leave_at_once_gets_a_pass(self) -> None:
        year = self.TODAY.year
        wrong, right = f"meetings/{year - 1}-01-14-pricing.md", f"meetings/{self.TODAY}-pricing.md"
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            state = self.run_with({"github": "empty"}, {wrong: "The price is 5."}, {wrong: "", right: "The price is 5."})
        self.assertNotIn("Files that left", printed.getvalue())
        self.assertIn("The runner takes a meeting's file out 90 days after the date in its name unless another digest file links to it, and keeps at most 160",
                      self.prompts[0])
        self.assertIn(f"\n{wrong}: its name starts with a date over 90 days ago and no file links to it", self.prompts[1])
        self.assertEqual((state.status, self.text(right), (self.root / wrong).exists()), ("succeeded", "The price is 5.", False))
        # A pass that does not help costs the run nothing but the note, which the log names.
        for number, second in enumerate(({}, {wrong: "", "people.md": "A line.\n" * 151}, {"brief.md": "[Gone](projects/gone.md)"}, {"source-updates/github.md": ""}), 1):
            with self.subTest(second=second), contextlib.redirect_stdout(io.StringIO()) as printed:
                state = self.run_with({"github": "ok"}, {wrong: "The price is 6.", "decisions.md": f"Decision {number}.", "source-updates/github.md": "News."},
                                      second, now=1800000000 + number * 3600)
                self.assertEqual((state.status, len(self.prompts), self.text("decisions.md")), ("succeeded", 2, f"Decision {number}."))
                self.assertEqual((self.text("people.md"), self.text("brief.md")), ("# People\n", "# Brief\nOld brief\n"))
                self.assertTrue(self.text("source-updates/github.md").endswith("News."))
                self.assertIn(f"Files that left: {wrong}\n", printed.getvalue())
        for stops, cost in ((ValueError("The model stopped."), 0), (OSError("No program."), 0), (subprocess.TimeoutExpired("claude", 1), 0), (AgentFailure("Over budget.", 8), 8)):
            with self.subTest(stops=stops), contextlib.redirect_stdout(io.StringIO()) as printed:
                state = self.run_with({"github": "empty"}, {wrong: "The price is 7.", "decisions.md": f"{stops}"}, {"decisions.md": "Half"},
                                      now=1800090000, stops=stops)
                self.assertEqual((state.status, len(self.prompts), self.text("decisions.md")), ("succeeded", 2, f"{stops}"))
                self.assertIn(f"cost=${cost}.00", printed.getvalue())
        atomic_text(self.stage / wrong, "The price is 5.")
        self.assertEqual({item.path for item in validate_stage(self.stage, self.before, "test").documents}, {item.path for item in self.before.documents})

    def test_a_new_note_that_older_ones_leave_no_room_gets_a_pass(self) -> None:
        today = self.TODAY
        met = [f"meetings/{today - dt.timedelta(days=days)}-review.md" for days in range(5)]
        linked = {"decisions.md": "\n".join(f"[Review]({name})" for name in met[2:]), **dict.fromkeys(met[2:], "A review.")}
        self.assertEqual(self.run_with({"github": "empty"}, linked, meeting_count=3).status, "succeeded")
        fewer = "\n".join([*(f"[Review]({name})" for name in met[2:4]), "The first review set the price."])
        state = self.run_with({"github": "empty"}, dict.fromkeys(met[:2], "A review."), {"decisions.md": fewer}, now=1800003600, meeting_count=3)
        for name in met[:2]:
            self.assertIn(f"\n{name}: older meetings leave no room for it, so it would leave the digest now. Turn the link to the oldest", self.prompts[1])
        # One link gave way, so the newest of the two has a place.
        self.assertEqual((state.status, len(self.prompts)), ("succeeded", 2))
        self.assertEqual({str(path.relative_to(self.root)) for path in (self.root / "meetings").iterdir()}, {met[0], *met[2:4]})

    def test_a_new_note_that_the_users_own_leave_no_room_costs_no_pass(self) -> None:
        # The model cannot make room here: none of these is a dated meeting that a link holds.
        own = {"meetings/1on1-dana.md": "Mine.", "meetings/1on1-lee.md": "Mine.", "projects/2020-01-01-launch.md": "Mine."}
        for name, text in own.items():
            atomic_text(self.root / name, text)
        new = f"meetings/{self.TODAY}-review.md"
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            state = self.run_with({"github": "empty"}, {new: "A review."}, meeting_count=2)
        self.assertEqual((state.status, len(self.prompts)), ("succeeded", 1))
        self.assertIn(f"Files that left: {new}\n", printed.getvalue())
        self.assertEqual({name: self.text(name) for name in own}, own)

    def test_a_source_that_is_read_late_gives_notes_past_their_days(self) -> None:
        notes = [f"meetings/{self.TODAY - dt.timedelta(days=days)}-review.md" for days in (123, 121, 114)]
        start = "meetings/2020-01-02-start.md"
        read = {**dict.fromkeys([*notes, start], "A meeting."), "brief.md": f"[Start]({start})", "source-updates/github.md": "News."}
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            state = self.run_with({"github": "ok"}, read, bootstrap_days=120)
        # Only the first is from before the days that were read.
        self.assertIn(f"\n{notes[0]}: its name starts with a date over 90 days ago", self.prompts[1])
        self.assertNotIn(notes[1], self.prompts[1])
        self.assertIn(f"Files that left: {', '.join(notes)}\n", printed.getvalue())
        self.assertEqual((state.status, list((self.root / "meetings").glob("*"))), ("partial", [self.root / start]))
        # The next run reads the days that follow, and the last note is still from a day near them.
        self.run_with({"github": "ok"}, {notes[2]: "A meeting.", "source-updates/github.md": "More news."}, now=1800003600)
        self.assertEqual(len(self.prompts), 1)

    def test_only_a_source_that_was_read_explains_an_old_note(self) -> None:
        name = f"meetings/{self.TODAY - dt.timedelta(days=100)}-review.md"
        for notion, passes in (("unavailable", 2), ("empty", 2), ("truncated", 1)):
            with self.subTest(notion=notion):
                # Notion's days go back further than those of the source with news. Read in part, it may have given the note.
                atomic_text(self.root / "local/refresh/latest.json", RefreshState(
                    run_id="earlier", status="failed", completed=1, since=1, mode="incremental",
                    sources={"notion": SourceHealth(since=1800000000 - 200 * 86400), "github": SourceHealth(since=1800000000 - 86400)}).model_dump_json())
                self.run_with({"github": "ok", "notion": notion}, {name: "A meeting.", "source-updates/github.md": "News."})
                self.assertEqual(len(self.prompts), passes)
                self.assertEqual([prompt.count(f"\n{name}: its name starts with a date over 90 days ago") for prompt in self.prompts[1:]], [1] * (passes - 1))

    def test_a_digest_that_is_nearly_full_keeps_the_newest_meetings(self) -> None:
        today = self.TODAY
        own = {f"projects/{number:02d}.md": "x" * 100 for number in range(45)}
        for name, text in own.items():
            atomic_text(self.root / name, text)
        met = [f"meetings/{today - dt.timedelta(days=9 * number)}.md" for number in range(9)]
        for limits, fit in (({"MAX_FILES": 55}, 5), ({"MAX_BYTES": 6200, "SPARE_BYTES": 1000}, 4)):
            with self.subTest(limits=limits), patch.multiple("addons.refresh.refresh_context", **limits):
                size = "y" * (100 if "MAX_BYTES" in limits else 1)
                state = self.run_with({"github": "empty"}, {name: size for name in met}, now=1800000000 + fit)
                self.assertEqual((state.status, len(self.prompts)), ("succeeded", 1))
                kept = sorted((str(path.relative_to(self.root)) for path in (self.root / "meetings").iterdir()), reverse=True)
                self.assertEqual(kept, met[:len(kept)])
                self.assertEqual(len(kept), fit)
        self.assertEqual({name: self.text(name) for name in own}, own)
        linked = {"brief.md": "\n".join(f"[Meeting]({name})" for name in met[:7]), **{name: "y" for name in met}}
        with patch("addons.refresh.refresh_context.MAX_FILES", 55), self.assertRaisesRegex(ValueError, "size limit"):
            self.run_with({"github": "empty"}, linked, now=1800000100)
        self.assertIn("\nmeetings: 7 files, where 5 is the most. Turn the links to the 2 oldest into plain text", self.prompts[1])

    def test_a_link_the_model_may_not_change_stops_no_run(self) -> None:
        pinned = "# Pinned sources\n[The plan](projects/plan.md)\n## Discovered\n"
        atomic_text(self.root / "sources.md", pinned)
        note = {"source-updates/notion.md": "[The plan](../projects/plan.md)"}
        self.run_with({"github": "empty", "notion": "ok"}, {"projects/plan.md": "# Plan\n", "brief.md": "# Brief\n[The plan](projects/plan.md)\n", **note})
        # The brief is the model's to change, and so is the list of sources it found.
        for file in ({}, {"brief.md": "# Brief\n", ".cache/discovered.md": "[The plan](projects/plan.md)\n"}):
            with self.subTest(file=file), self.assertRaisesRegex(ValueError, "Broken digest reference"):
                self.run_with({"github": "empty", "notion": "empty"}, {"projects/plan.md": "", **file}, now=1800090000)
            self.assertIn("\n.cache/discovered.md: links to projects/plan.md" if file else "\nbrief.md: links to projects/plan.md", self.prompts[1])
        # So is the note of a source with news.
        with self.assertRaisesRegex(ValueError, "Broken digest reference"):
            self.run_with({"github": "ok", "notion": "empty"}, {"source-updates/github.md": "[The plan](../projects/other.md)"}, now=1800090000)
        self.assertIn("\nsource-updates/github.md: links to projects/other.md", self.prompts[1])
        state = self.run_with({"github": "empty", "notion": "empty"}, {"projects/plan.md": "", "brief.md": "# Brief\n"}, now=1800090000)
        self.assertEqual((state.status, len(self.prompts)), ("succeeded", 1))
        self.assertEqual((self.text("sources.md"), (self.root / "projects/plan.md").exists()), (pinned, False))

    def test_a_source_with_nothing_new_keeps_the_note_it_has(self) -> None:
        self.run_with({"github": "ok"}, {"source-updates/github.md": "First release."})
        earlier = self.text("source-updates/github.md")
        for note in ("", "Rewritten without a search result.", "x" * 24001):
            with self.subTest(note=note[:40]):
                self.assertEqual(self.run_with({"github": "empty"}, {"source-updates/github.md": note}, now=1800090000).status, "succeeded")
                self.assertEqual(self.text("source-updates/github.md"), earlier)
        for held in (earlier, " \n"):
            atomic_text(self.root / "source-updates/github.md", held)
            with self.subTest(held=held[:40]), self.assertRaisesRegex(ValueError, "No enabled source completed collection"):
                self.run_with({"github": "ok"}, {"source-updates/github.md": " \n"}, now=1800090000)
        # The second pass is told to shorten a note, and one it emptied is lost.
        for note in ("", held):
            with self.subTest(note=note), self.assertRaisesRegex(ValueError, "required evidence note"):
                self.run_with({"github": "ok"}, {"source-updates/github.md": "A line.\n" * 151}, {"source-updates/github.md": note}, now=1800090000)

    def test_the_date_the_runner_adds_does_not_count_against_a_cap(self) -> None:
        note = "line\n" * 150
        for now in (1800000000, 1800090000, 1800180000):
            self.assertEqual(self.run_with({"github": "ok"}, {"source-updates/github.md": note}, now=now).status, "succeeded")
            self.assertEqual((len(self.text("source-updates/github.md").splitlines()), len(self.prompts)), (152, 1))
            self.assertNotIn("over a cap before this run", self.prompts[0])
            # Next time the model changes a line and leaves the date where it is.
            note = self.text("source-updates/github.md").replace("line\n", "next\n", 1)

    def test_what_the_user_wrote_neither_stops_a_run_nor_costs_a_pass(self) -> None:
        own = {"projects/own.md": "A line of the user's own.\n" * 200, "projects/paths.md": "Our code is in @/components\n",
               "projects/links.md": "[Gone](gone.md) and https://[your-domain]/setup and [here](https://[your-domain]/setup)\n"}
        pinned = "# Pinned sources\n" + "A source.\n" * 250 + "## Discovered\n"
        for name, text in {**own, "sources.md": pinned}.items():
            atomic_text(self.root / name, text)
        state = self.run_with({"github": "empty"}, {"brief.md": "# Brief\nNew.\n", ".cache/discovered.md": "Found.\n",
                                                    "projects/links.md": own["projects/links.md"] + "One more line.\n",
                                                    "people.md": "# People\nMoved: \n" + own["projects/paths.md"]})
        self.assertEqual((state.status, len(self.prompts)), ("succeeded", 1))
        self.assertEqual((self.text("brief.md"), self.text("sources.md")), ("# Brief\nNew.\n", pinned + "Found.\n"))
        self.assertEqual((self.text("projects/own.md"), self.text("projects/paths.md")), (own["projects/own.md"], own["projects/paths.md"]))
        self.assertIn("One more line.", self.text("projects/links.md"))
        # A line of the model's own beside it is told apart.
        with self.assertRaisesRegex(ValueError, "failed the content checks"):
            self.run_with({"github": "empty"}, {"projects/paths.md": own["projects/paths.md"] + "Theirs is in @/lib\n"}, now=1800090000)
        self.assertIn("\nprojects/paths.md: line 2 reads as a credential or a file import", self.prompts[1])

    def test_what_was_over_a_cap_stays_up_to_date_and_grows_no_more(self) -> None:
        people, today = "A line of the user's own.\n" * 200, self.TODAY
        met = {f"meetings/{today - dt.timedelta(days=number)}-own.md": "A note." for number in range(5)}
        own = {"people.md": people + "\n".join(f"[Note]({name})" for name in met), **met, "inbox.md": "An entry.\n" * 301,
               "projects/large.md": "x" * 100_001, **{f"projects/{number:02d}.md": "A project." for number in range(45)}}
        for name, text in own.items():
            atomic_text(self.root / name, text)
        shorter = own["people.md"].partition("\n")[2]
        changed = {"people.md": shorter, "projects/00.md": "A project. New.", "projects/large.md": "y" * 100_001}
        state = self.run_with({"github": "empty"}, changed, meeting_count=3)
        self.assertEqual((state.status, len(self.prompts)), ("succeeded", 1))
        self.assertIn("over a cap before this run, and the user may have made them so: people.md, projects/large.md, projects. Cut nothing there only to reach the cap. "
                      "Keep them up to date and no larger", self.prompts[0])
        self.assertEqual({name: self.text(name) for name in own if name != "inbox.md"}, {**{name: text for name, text in own.items() if name != "inbox.md"}, **changed})
        more = {"people.md": shorter + "\nNew.\n", "projects/new.md": "A project."}
        state = self.run_with({"github": "empty"}, more, {"people.md": shorter, "projects/new.md": "", "projects/00.md": "A project. New. New."},
                              now=1800090000, meeting_count=3)
        self.assertEqual((state.status, len(self.prompts)), ("succeeded", 2))
        # The second pass is a new session, so it is told which lines the first one wrote.
        self.assertRegex(self.prompts[1], r"\npeople.md: 205 lines and \d+ bytes, where it held 204 and \d+ before this run and may hold no more. "
                         r"Move text that this run wrote, such as line 205, to another file\n")
        self.assertIn("\nprojects: 47 files, where 46 is the most", self.prompts[1])
        self.assertEqual(self.text("people.md"), shorter)

    def test_a_file_the_user_left_blank_is_not_one_the_model_retired(self) -> None:
        for name, text in (("projects/later.md", ""), ("customers/later.md", "\n"), ("projects/plan.md", "# Plan\n")):
            atomic_text(self.root / name, text)
        atomic_text(self.root / "people.md", "")
        self.assertEqual(self.run_with({"github": "empty"}, {"projects/plan.md": ""}).status, "succeeded")
        self.assertEqual((self.text("projects/later.md"), self.text("customers/later.md"), self.text("people.md")), ("", "\n", ""))
        self.assertFalse((self.root / "projects/plan.md").exists())

    def test_a_full_folder_takes_a_new_topic_only_when_others_leave(self) -> None:
        held = {f"{folder}/{number:02d}.md": "A topic." for folder, most in (("projects", 40), ("customers", 60)) for number in range(most)}
        self.run_with({"github": "empty", "notion": "empty"}, held)
        merged = {"projects/00.md": "", "projects/01.md": "", "projects/both.md": "Two projects in one."}
        # No file leaves while a source is missing, so the merged file has no place yet.
        with self.assertRaisesRegex(ValueError, "size limit"):
            self.run_with({"github": "empty", "notion": "unavailable"}, merged, now=1800090000)
        self.assertEqual({item.path for item in snapshot(self.root).documents if "/" in item.path}, held.keys())
        self.assertNotIn("over a cap before this run", self.prompts[0])
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            self.assertEqual(self.run_with({"github": "empty", "notion": "empty"}, merged, now=1800180000).status, "succeeded")
        self.assertIn("Files that left: projects/00.md, projects/01.md\n", printed.getvalue())
        self.assertEqual((self.text("projects/both.md"), len(list((self.root / "projects").glob("*.md")))), ("Two projects in one.", 39))

    def test_a_user_with_more_topics_than_the_most_can_still_merge_them(self) -> None:
        for number in range(45):
            atomic_text(self.root / f"projects/{number:02d}.md", "A topic.")
        self.assertEqual(self.run_with({"github": "empty"}, {}).status, "succeeded")
        merged = {"projects/00.md": "", "projects/01.md": "", "projects/both.md": "Two projects in one."}
        self.assertEqual(self.run_with({"github": "empty"}, merged, now=1800090000).status, "succeeded")
        self.assertEqual(len(list((self.root / "projects").glob("*.md"))), 44)

    def test_a_digest_the_next_run_could_not_read_back_is_not_published(self) -> None:
        self.run_with({"github": "empty", "notion": "empty"}, {"projects/large.md": "x" * 900})
        before = snapshot(self.root)
        swapped = {"projects/large.md": "", "projects/next.md": "y" * 900}
        with patch("addons.refresh.refresh_context.MAX_BYTES", 1800):
            with contextlib.redirect_stdout(io.StringIO()) as printed, self.assertRaisesRegex(ValueError, "size limit"):
                self.run_with({"github": "empty", "notion": "unavailable"}, swapped, now=1800090000)
            self.assertRegex(printed.getvalue(), r"exceeds a size limit\. .* Files: 7 with \d+ bytes in all\.")
            self.assertEqual(RefreshState.model_validate_json(self.text("local/refresh/latest.json")).issue, "size-limit")
            self.assertEqual(snapshot(self.root), before)
            self.assertEqual(self.run_with({"github": "empty", "notion": "empty"}, swapped, now=1800090000).status, "succeeded")
        # What the user added may take it to twice the most.
        with patch("addons.refresh.refresh_context.MAX_BYTES", 900):
            self.assertGreater(sum(len(item.text) for item in snapshot(self.root).documents), 900)
        with patch("addons.refresh.refresh_context.MAX_BYTES", 450), self.assertRaisesRegex(ValueError, "size limit"):
            snapshot(self.root)

    def test_a_digest_over_the_most_makes_room_for_itself(self) -> None:
        old = [f"meetings/{self.TODAY - dt.timedelta(days=days)}-own.md" for days in range(300)]
        for text in ("A note.", "x" * 7000):
            with self.subTest(size=len(text)), contextlib.redirect_stdout(io.StringIO()) as printed:
                for name in old:
                    atomic_text(self.root / name, text)
                self.assertEqual(self.run_with({"github": "empty"}, {}).status, "succeeded")
                self.assertEqual({str(path.relative_to(self.root)) for path in (self.root / "meetings").iterdir()}, set(old[:91]))
                # Each one that left has its name in the log.
                self.assertIn(f"Files that left: {', '.join(sorted(old[91:]))}\n", printed.getvalue())
        for number in range(300):
            atomic_text(self.root / f"projects/{number}.md", "A project.")
        with contextlib.redirect_stdout(io.StringIO()) as printed, self.assertRaisesRegex(ValueError, "size limit"):
            self.run_with({"github": "empty"}, {}, now=1800003600)
        self.assertRegex(printed.getvalue(), r"exceeds a size limit\. .* Files: 305 with \d+ bytes in all\.")

    def test_a_schedule_as_long_as_the_window_keeps_up(self) -> None:
        now, week = 1800000000, 7 * 86400
        for late in (0, -40, 40, 3000, -3000, 0):
            now += week + late
            state = self.run_with({"github": "empty"}, {}, now=now)
            self.assertEqual((state.status, state.sources["github"].through), ("succeeded", now))
        # Two weeks away is still read a week at a time.
        state = self.run_with({"github": "empty"}, {}, now=now + 2 * week)
        self.assertEqual((state.status, state.sources["github"].through), ("partial", now + week))
        self.assertIn("Sources not up to date in this run: github.", self.prompts[0])
        self.assertEqual(self.run_with({"github": "empty"}, {}, now=now + 2 * week).status, "succeeded")
        self.assertNotIn("Sources not up to date", self.prompts[0])

    def test_a_partial_run_names_the_source_and_the_last_complete_one(self) -> None:
        now = time.time()
        success = RefreshState(run_id="first", status="succeeded", started=now - 90000, completed=now - 89000, since=0, mode="incremental")
        source = SourceHealth(status="unavailable", last_success=now - 90000, through=now - 90000)
        partial = RefreshState(run_id="second", status="partial", started=now - 60, completed=now, since=0, mode="incremental", sources={"linear": source})
        warning = summarize(partial.model_dump(), success.model_dump(), now, 26)
        self.assertIn("linear unavailable", warning)
        self.assertIn("still offers the tools you allow", warning)
        self.assertIn(f"last complete refresh {dt.datetime.fromtimestamp(now - 89000, dt.timezone.utc).date()}", warning)

    def test_connection_selection_excludes_disabled_and_unconfigured_tools(self) -> None:
        config = RefreshSettings(sources={"notion": {"mcp_server": "notes"}, "slack": {"enabled": False}})
        atomic_text(Path.home() / ".claude.json", json.dumps({"mcpServers": {"notes": {}, "slack": {}, "extra": {}}}))
        save_model(self.tools / "settings.json", PermissionSettings(permissions=Permissions(
            allow=["mcp__notes__get", "mcp__slack__read", "mcp__extra__read"], deny=["Bash"])))
        result = connections(self.tools, config)
        self.assertEqual(result.servers, {"notion": "notes"})
        self.assertEqual(result.mcp.mcpServers, {"notes": {}})
        self.assertEqual(result.permissions.permissions.allow, ["mcp__notes__get"])
        config.permissions = {"allow": ["mcp__notes__list"], "deny": ["Bash"]}
        self.assertEqual(connections(self.tools, config).permissions.permissions.allow, ["mcp__notes__list"])

    def test_committed_receipt_finishes_crash_recovery_without_rolling_back_notes(self) -> None:
        transaction = self.journal()
        transaction.commits_coverage = True
        apply_snapshot(self.root, transaction.after, set())
        save_model(self.root / "local/refresh/pending.json", transaction)
        save_model(self.root / "local/refresh/published.json", RefreshState(
            run_id="test", status="partial", completed=100, since=10, mode="incremental"))
        self.assertTrue(recover(self.root))
        self.assertEqual(snapshot(self.root), transaction.after)

    def test_expired_source_surfaces_in_next_project_session(self) -> None:
        checkout = self.base / "checkout"
        checkout.mkdir()
        settings = self.settings(self.base / "store", checkout, enabled=True, project="example")
        root = settings.project("example").notes
        apply_snapshot(root, self.before, set())
        previous = RefreshState(run_id="last", status="succeeded", started=time.time()-5000,
                                completed=time.time()-4500, since=0, mode="bootstrap")
        save_model(root / "local/refresh/success.json", previous)
        atomic_text(self.tools / "prompt.md", "Custom local scope.")

        atomic_text(root / "source-updates/notion.md", "Verified last week: previous note.")
        def expired(stage, tools, prompt, *args, **kwargs):
            self.assertIn("source-status.json", prompt)
            manifest = self.manifest.model_copy(deep=True)
            manifest.run_id = prompt.split("Run ID: ")[1].splitlines()[0]
            manifest.sources[2] = SourceStatus(source="notion", status="needs-sign-in", detail="private diagnostic")
            manifest.sources[-1] = SourceStatus(source="github", status="ok")
            atomic_text(stage / "source-updates/github.md", "New dated public release.")
            atomic_text(stage / "source-updates/notion.md", "Discard this failed source rewrite.")
            atomic_text(stage / "brief.md", "# Brief\nOld brief\nNew from the others.\n")
            save_model(stage / "source-status.json", manifest)
            return AgentResult(subtype="success", is_error=False)

        github = GithubSnapshot(mine=[], review_requested=[], involving_user=[], merged_in_window=[], other_open=[])
        with patch("addons.refresh.refresh_context.github_snapshot", return_value=github), patch("addons.refresh.refresh_context.run_agent", side_effect=expired):
            refresh(root, self.tools, False)
        self.assertEqual((root / "brief.md").read_text(), "# Brief\nOld brief\nNew from the others.\n")
        self.assertIn("previous note", (root / "source-updates/notion.md").read_text())
        self.assertIn("New dated public release", self.session(settings, checkout))
        self.assertIn("> Source coverage through", (root / "source-updates/github.md").read_text())
        latest, _ = receipts(root / "local/refresh")
        self.assertEqual(latest["sources"]["notion"]["status"], "needs-sign-in")
        self.assertGreater(latest["sources"]["notion"]["last_success"], 0)
        self.assertNotIn("private diagnostic", json.dumps(latest))
        self.assertIn("sign in to the connector", self.session(settings, checkout))
        self.assertNotIn("sign in to the connector", self.session(settings, self.base))

    def test_enabled_refresh_requires_registered_project(self) -> None:
        for target in (None, "unregistered"):
            with self.subTest(target=target):
                settings = self.settings(self.root, enabled=True, project=target)
                with patch("sys.argv", ["refresh-context", "--settings", str(settings.path)]), patch("addons.refresh.refresh_context.refresh") as run:
                    self.assertEqual(main(), 1)
                run.assert_not_called()

    def test_refresh_publishes_into_the_project_context_dir(self) -> None:
        settings = self.settings(self.root, entry={"context_dir": str(self.root)}, enabled=True, project="example", resource_root=str(self.tools))
        with patch("sys.argv", ["refresh-context", "--settings", str(settings.path)]), patch("addons.refresh.refresh_context.refresh") as run:
            self.assertEqual(main(), 0)
        self.assertEqual(run.call_args.args[0], self.root)

    def test_stage_validation_requires_registered_project_when_refresh_disabled(self) -> None:
        for target in (None, "unregistered"):
            with self.subTest(target=target):
                settings = self.settings(self.root, project=target)
                with patch("sys.argv", ["refresh-context", "--settings", str(settings.path), "--validate-stage", str(self.stage)]), patch("addons.refresh.refresh_context.validate_stage") as validate:
                    self.assertEqual(main(), 1)
                validate.assert_not_called()


if __name__ == "__main__":
    unittest.main()
