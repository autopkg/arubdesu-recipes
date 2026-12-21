"""scripts/coverage_signals.py over a coverage.json and a git repo written here. It runs in-process
because it reads coverage.json from the directory it runs in, and coverage only measures a
subprocess started from the repo root."""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from unittest import mock

from tests.support import REPO_ROOT

SCRIPT_PATH = REPO_ROOT / "scripts" / "coverage_signals.py"
SPEC = importlib.util.spec_from_file_location("coverage_signals", SCRIPT_PATH)
if SPEC is None or SPEC.loader is None:
    raise ImportError(f"Cannot load {SCRIPT_PATH}")
SIGNALS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SIGNALS)
# Dict comprehension: this environment minus the GIT_* variables a commit hook sets, such as
# GIT_INDEX_FILE, which would point git at this repo's index instead of the temp repo's.
GIT_ENV = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
GIT_ENV.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
GIT_ENV.update(GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.com")
GIT_ENV.update(GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.com")
# (executed_lines, missing_lines) per measured file, as coverage.json lists them
Measured = Dict[str, Tuple[List[int], List[int]]]


class CoverageSignalsTests(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.work_dir = Path(temp_dir.name)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.work_dir)
        environment = mock.patch.dict(os.environ, GIT_ENV, clear=True)
        environment.start()
        self.addCleanup(environment.stop)

    def write_report(self, percent: float = 0.0, measured: Optional[Measured] = None) -> None:
        # Dict comprehension: coverage.json's per-file entries, with only the fields read
        files = {
            path: {"executed_lines": executed, "missing_lines": missing}
            for path, (executed, missing) in (measured or {}).items()
        }
        report = {"totals": {"percent_covered": percent}, "files": files}
        (self.work_dir / "coverage.json").write_text(json.dumps(report), encoding="utf-8")

    def commit(self, files: Dict[str, Optional[str]]) -> None:
        """Writes each file, or deletes it for None, and commits, as a pull request's merge does."""
        if not (self.work_dir / ".git").exists():
            subprocess.run(["git", "init", "-q"], capture_output=True, check=True)
        for name, text in files.items():
            path = self.work_dir / name
            if text is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        subprocess.run(["git", "add", "-A"], capture_output=True, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "change"], capture_output=True, check=True)

    def signals(self, *arguments: str) -> Tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            exit_code = SIGNALS.main([str(SCRIPT_PATH), *arguments])
        return exit_code, stdout.getvalue(), stderr.getvalue()

    def test_badge_shows_rounded_total_in_its_color(self) -> None:
        cases = (
            (94.6, "95%", "#4c1"),
            (89.6, "90%", "#4c1"),
            (81.4, "81%", "#dfb317"),
            (74.4, "74%", "#e05d44"),
        )
        for percent, label, color in cases:
            with self.subTest(percent=percent):
                self.write_report(percent)
                exit_code, stdout, _ = self.signals("badge", "badge.svg")
                self.assertEqual(exit_code, 0)
                svg = (self.work_dir / "badge.svg").read_text(encoding="utf-8")
                self.assertIn(f'aria-label="coverage: {label}"', svg)
                self.assertIn(f'fill="{color}"', svg)
                self.assertIn(f"badge.svg: coverage {label}\n", stdout)
                self.assertTrue(stdout.rstrip().endswith(" end"))

    def test_annotates_uncovered_changed_lines_only(self) -> None:
        base = "".join(f"value_{number} = {number}\n" for number in range(1, 6))
        self.commit({"SharedProcessors/Proc.py": base, "SharedProcessors/Gone.py": "gone = 1\n"})
        added = "".join(f"value_{number} = {number}\n" for number in range(6, 11)) + "# note\n"
        self.commit(
            {
                "SharedProcessors/Proc.py": base + added,
                "SharedProcessors/Gone.py": None,
                "tests/test_proc.py": "checked = True\n",
            }
        )
        # Line 3 is uncovered but unchanged. Line 11 is a comment, so coverage never lists it.
        self.write_report(
            measured={"SharedProcessors/Proc.py": ([1, 2, 4, 5, 6, 9], [3, 7, 8, 10])}
        )
        exit_code, stdout, _ = self.signals("annotate", "HEAD^1")
        self.assertEqual(exit_code, 0)
        signal_lines = [line for line in stdout.splitlines() if line.startswith("::")]
        expected = [
            "::warning file=SharedProcessors/Proc.py,line=7,endLine=8::No test runs these lines",
            "::warning file=SharedProcessors/Proc.py,line=10,endLine=10::No test runs these lines",
            "::notice::Tests run 2 of the 5 changed executable lines",
        ]
        self.assertEqual(signal_lines, expected)

    def test_warnings_stop_at_ten_and_the_notice_counts_the_rest(self) -> None:
        self.commit({"SharedProcessors/Many.py": ""})
        many = "".join(f"line_{number} = {number}\n" for number in range(25))
        self.commit({"SharedProcessors/Many.py": many})
        # Odd lines uncovered and even lines covered: 13 one-line ranges, 3 more than shown
        odd_lines, even_lines = list(range(1, 26, 2)), list(range(2, 25, 2))
        self.write_report(measured={"SharedProcessors/Many.py": (even_lines, odd_lines)})
        exit_code, stdout, _ = self.signals("annotate", "HEAD^1")
        self.assertEqual(exit_code, 0)
        self.assertEqual(stdout.count("::warning "), 10)
        self.assertIn(
            "::notice::Tests run 12 of the 25 changed executable lines, and 3 more uncovered "
            "ranges are not marked\n",
            stdout,
        )

    def test_exit_codes(self) -> None:
        for arguments in ((), ("badge",), ("report", "out.svg")):
            with self.subTest(arguments=arguments):
                exit_code, _, stderr = self.signals(*arguments)
                self.assertEqual(exit_code, 1)
                self.assertIn("badge OUTPUT_SVG", stderr)

        exit_code, _, stderr = self.signals("badge", "badge.svg")
        self.assertEqual((exit_code, stderr.split(":")[0]), (2, "Cannot read coverage.json"))
        (self.work_dir / "coverage.json").write_text("{", encoding="utf-8")
        exit_code, _, stderr = self.signals("annotate", "HEAD^1")
        self.assertEqual((exit_code, stderr.split(":")[0]), (2, "Cannot read coverage.json"))

        self.write_report()
        self.commit({"SharedProcessors/Proc.py": "value = 1\n"})
        exit_code, _, stderr = self.signals("annotate", "no-such-ref")
        self.assertEqual(exit_code, 3)
        self.assertIn("git diff no-such-ref failed: fatal:", stderr)
        with mock.patch.object(SIGNALS, "DIFF_COMMAND", [str(self.work_dir / "no-git")]):
            exit_code, _, stderr = self.signals("annotate", "HEAD")
        self.assertEqual((exit_code, stderr.split(":")[0]), (3, "Cannot run git"))


if __name__ == "__main__":
    unittest.main()
