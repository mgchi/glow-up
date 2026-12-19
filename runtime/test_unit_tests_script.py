"""The check's test step counts a run only when every test in it ran and passed."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).parent.parent / "scripts/unit-tests"
PASSES = "import os\nimport unittest\n\n\nclass MadeUp(unittest.TestCase):\n    def test_made_up(self):\n        pass\n"


class UnitTestsScriptTests(unittest.TestCase):
    def run_tests(self, *sources: str) -> tuple[int, bool]:
        """The script's exit code for a folder of these test files, and whether it left its file."""
        with tempfile.TemporaryDirectory() as temporary:
            folder, passed = Path(temporary) / "tests", Path(temporary) / "passed"
            folder.mkdir()
            for number, source in enumerate(sources):
                (folder / f"test_made_up_{number}.py").write_text(source)
            done = subprocess.run([sys.executable, "-B", str(SCRIPT), str(folder), str(passed)], capture_output=True, check=False)
            return done.returncode, passed.exists()

    def test_a_run_leaves_its_file_when_every_test_ran_and_passed(self) -> None:
        self.assertEqual(self.run_tests(PASSES, PASSES), (0, True))
        self.assertEqual(self.run_tests(PASSES, PASSES.replace("pass\n", "self.fail()\n")), (1, False))
        self.assertEqual(self.run_tests(PASSES, PASSES.replace("pass\n", "raise SystemExit(0)\n")), (1, False))
        # A folder with no test in it gives nothing to pass.
        self.assertEqual(self.run_tests(), (1, False))

    def test_a_run_that_a_test_ends_early_leaves_no_file_whatever_its_exit_code(self) -> None:
        # Exit code 0 is what a timer a test left running gives when it ends the process during a later test.
        for code in (0, 3):
            with self.subTest(code=code):
                self.assertEqual(self.run_tests(PASSES.replace("pass\n", f"os._exit({code})\n"), PASSES), (code, False))


if __name__ == "__main__":
    unittest.main()
