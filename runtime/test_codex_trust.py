"""The two things that Glow Up writes in Codex's own settings, and that it leaves the rest of the file alone."""

import tempfile
import tomllib
import unittest
from pathlib import Path

from codex_trust import save_trust, trust_keys, with_hooks_on, with_trust
from context_store import Project


class CodexTrustTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / 'main checkout'
        self.repo.mkdir()
        self.config = self.root / '.codex/config.toml'

    def project(self, *roots: Path, store: Path | None = None) -> Project:
        return Project({'slug': 'example', 'roots': [str(root) for root in roots], 'common_dirs': [str(store)] if store else []}, self.root)

    def decision(self, text: str, key: Path) -> str | None:
        return tomllib.loads(text).get('projects', {}).get(str(key), {}).get('trust_level')

    def test_a_project_is_looked_up_by_its_folders_and_their_main_checkout(self) -> None:
        worktree, loose, store = self.root / 'worktree', self.root / 'no repository', self.repo / '.git'
        self.assertEqual(trust_keys([self.project(self.repo, store=store)]), [str(self.repo)])
        self.assertEqual(trust_keys([self.project(worktree, store=store)]), [str(worktree), str(self.repo)])
        self.assertEqual(trust_keys([self.project(loose)]), [str(loose)])
        self.assertEqual(trust_keys([self.project(self.repo, store=self.root / 'bare.git')]), [str(self.repo)])

    def test_one_decision_is_appended_and_the_rest_of_the_file_is_untouched(self) -> None:
        original = '# Keep this comment.\nmodel = "native"\n\n[features]\nhooks = true\n'
        text, added, skipped = with_trust(original, [str(self.repo)])
        self.assertEqual((added, skipped), ([str(self.repo)], []))
        self.assertTrue(text.startswith(original))
        self.assertEqual(self.decision(text, self.repo), 'trusted')
        self.assertEqual(with_trust(text, [str(self.repo)]), (text, [], []))

    def test_a_saved_decision_is_never_changed(self) -> None:
        other = self.root / 'other'
        original = f'[projects."{self.repo}"]\ntrust_level = "untrusted"\n\n[projects."{other}"]\ntrust_level = "trusted"\n'
        self.assertEqual(with_trust(original, [str(self.repo), str(other)]), (original, [], []))

    def test_an_entry_without_a_decision_gains_one_in_place(self) -> None:
        original = f'[projects."{self.repo}"]\nnote = "mine"\n\n[features]\nhooks = true\n'
        text, added, _ = with_trust(original, [str(self.repo)])
        self.assertEqual(added, [str(self.repo)])
        saved = tomllib.loads(text)
        self.assertEqual(saved['projects'][str(self.repo)], {'trust_level': 'trusted', 'note': 'mine'})
        self.assertEqual(saved['features'], {'hooks': True})

    def test_a_layout_it_cannot_extend_is_reported_and_left_alone(self) -> None:
        for original in ('projects = { "/elsewhere" = { trust_level = "trusted" } }\n', 'this is = = no TOML\n'):
            self.assertEqual(with_trust(original, [str(self.repo)]), (original, [], [str(self.repo)]))
            self.config.parent.mkdir(exist_ok=True)
            self.config.write_text(original)
            [told] = save_trust(self.config, self.project(self.repo))
            self.assertIn('was not saved', told)
            self.assertEqual(self.config.read_text(), original)

    def test_quotes_and_backslashes_in_a_path_survive(self) -> None:
        odd = self.root / 'a "quoted" \\ folder'
        self.assertEqual(self.decision(with_trust('', [str(odd)])[0], odd), 'trusted')

    def test_saving_writes_once_and_says_what_it_did(self) -> None:
        project = self.project(self.repo, store=self.repo / '.git')
        [told] = save_trust(self.config, project)
        self.assertIn(str(self.repo), told)
        self.assertEqual(self.decision(self.config.read_text(), self.repo), 'trusted')
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        written = self.config.stat().st_mtime_ns
        self.assertEqual(save_trust(self.config, project), [])
        self.assertEqual(self.config.stat().st_mtime_ns, written)

    def test_hooks_are_switched_on_unless_the_user_turned_them_off(self) -> None:
        for original in ('', 'model = "x"\n', '[features]\nother = true\n', 'model = "x"\n\n[features]\n'):
            with self.subTest(original=original):
                text, on = with_hooks_on(original)
                self.assertTrue(on)
                before, after = tomllib.loads(original), tomllib.loads(text)
                self.assertEqual(after, {**before, 'features': {**before.get('features', {}), 'hooks': True}})
                self.assertEqual(with_hooks_on(text), (text, True))
        for original in ('[features]\nhooks = false\nother = true\n', 'features = { hooks = false }\n', 'no = = TOML\n'):
            self.assertEqual(with_hooks_on(original), (original, False))


if __name__ == '__main__':
    unittest.main()
