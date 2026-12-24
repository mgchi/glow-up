"""The check counts a run only when every test in it ran and passed."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / 'scripts/unit-tests'
PASSES = 'import os\nimport unittest\n\n\nclass MadeUp(unittest.TestCase):\n    def test_made_up(self):\n        pass\n'


class UnitTestsScriptTests(unittest.TestCase):
    def run_tests(self, *sources: str) -> tuple[int, str]:
        """The script's exit code for a folder of these test files, and the last line it prints."""
        with tempfile.TemporaryDirectory() as folder:
            for number, source in enumerate(sources):
                Path(folder, f'test_made_up_{number}.py').write_text(source)
            done = subprocess.run([sys.executable, str(SCRIPT), folder], capture_output=True, text=True, check=False)
            return done.returncode, (done.stdout or done.stderr).strip().splitlines()[-1]

    def test_a_run_passes_when_every_test_ran_and_passed(self) -> None:
        self.assertEqual(self.run_tests(PASSES, PASSES), (0, 'Passed: 2 tests in 2 files.'))
        for ending in ('self.fail()', 'raise SystemExit(0)', 'raise KeyboardInterrupt'):
            self.assertEqual(self.run_tests(PASSES, PASSES.replace('pass', ending)), (1, 'Failed: test_made_up_1.py.'))
        # A folder with no test in it gives nothing to pass.
        self.assertEqual(self.run_tests(), (1, 'Failed: there are no tests here.'))
        self.assertEqual(self.run_tests('import os\n'), (1, 'Failed: test_made_up_0.py.'))

    def test_a_run_that_a_test_ends_early_fails_whatever_its_exit_code(self) -> None:
        # Exit code 0 is what a timer a test left running gives when it ends the process during a later test.
        for code in (0, 3):
            with self.subTest(code=code):
                self.assertEqual(self.run_tests(PASSES.replace('pass', f'os._exit({code})'), PASSES), (1, 'Failed: test_made_up_0.py.'))

    def test_a_folder_that_names_packages_gets_them(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, 'requirements.txt').write_text('')
            Path(folder, 'test_made_up.py').write_text(PASSES.replace('pass', 'self.assertNotEqual(os.environ.get("VIRTUAL_ENV"), "")'))
            done = subprocess.run([sys.executable, str(SCRIPT), folder], capture_output=True, text=True, check=False)
            self.assertEqual((done.returncode, done.stdout), (0, 'Passed: 1 tests in 1 files.\n'), done.stderr)


if __name__ == '__main__':
    unittest.main()
