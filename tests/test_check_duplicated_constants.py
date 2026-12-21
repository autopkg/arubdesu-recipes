"""scripts/check_duplicated_constants.py run as the pre-commit hook runs it, over temp copies of
small processor files and over this repo's own SharedProcessors."""

import re
import shutil
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import Any, Dict, List

from tests.support import run_standalone

SCRIPT_PATH = "scripts/check_duplicated_constants.py"
# Dedented once here, so an override may add lines at any indentation.
SHARED_HELPERS = textwrap.dedent(
    '''
    """Module docstring."""
    import re

    __all__ = ["{name}"]
    PATTERN = re.compile(r"(?:alpha|beta)\\d*", re.I)
    TRUE_STRINGS = ("true", "yes")


    def truthy(value, default=False):
        """{docstring}"""
        # {comment}
        if value is None or value == "":
            return default
        return str(value).strip().lower() in TRUE_STRINGS


    class {name}:
        description = "{name} does its own thing."
'''
)


class CheckDuplicatedConstantsTests(unittest.TestCase):
    def setUp(self) -> None:
        work_dir = Path(tempfile.mkdtemp(prefix="duplicated-constants-"))
        self.addCleanup(shutil.rmtree, work_dir, ignore_errors=True)
        self.work_dir = work_dir

    def write(self, name: str, source: str) -> str:
        path = self.work_dir / name
        dedented = textwrap.dedent(source)
        path.write_text(dedented, encoding="utf-8")
        return str(path)

    def write_pair(self, **overrides: Any) -> List[str]:
        """FirstProcessor.py and SecondProcessor.py from SHARED_HELPERS; overrides change only
        the second file's text, e.g. PATTERN's regex."""
        first_values: Dict[str, str] = {"docstring": "First.", "comment": "first"}
        first_source = SHARED_HELPERS.format(name="FirstProcessor", **first_values)
        second_values = {"docstring": "Second, worded differently.", "comment": "second"}
        second_source = SHARED_HELPERS.format(name="SecondProcessor", **second_values)
        for old_text, new_text in overrides.values():
            second_source = second_source.replace(old_text, new_text)
        first_path = self.write("FirstProcessor.py", first_source)
        second_path = self.write("SecondProcessor.py", second_source)
        return [first_path, second_path]

    def check(self, paths: List[str]) -> Any:
        return run_standalone(self, SCRIPT_PATH, paths)

    def test_this_repo_has_no_drift(self) -> None:
        completed = self.check([])
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertRegex(
            completed.stdout, rb"^\d+ file\(s\), \d+ duplicated symbol\(s\), no drift\n$"
        )

    def test_prose_and_formatting_differences_pass(self) -> None:
        reformatted = ('("true", "yes")', '(\n    "true",\n    "yes",\n)')
        paths = self.write_pair(reformatted=reformatted)
        completed = self.check(paths)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        # PATTERN, TRUE_STRINGS and truthy are duplicated; __all__ and description are exempt.
        self.assertEqual(completed.stdout, b"2 file(s), 3 duplicated symbol(s), no drift\n")

    def test_changed_regex_is_drift(self) -> None:
        changed = ("(?:alpha|beta)", "(?:alpha|beta|rc)")
        paths = self.write_pair(changed=changed)
        completed = self.check(paths)
        self.assertEqual(completed.returncode, 1)
        expected = b"DRIFT: PATTERN differs across FirstProcessor.py, SecondProcessor.py\n"
        self.assertTrue(completed.stderr.startswith(expected), completed.stderr)
        self.assertIn(b"must stay identical, or be renamed", completed.stderr)

    def test_changed_function_body_is_drift(self) -> None:
        changed = ("return default", "return not default")
        paths = self.write_pair(changed=changed)
        completed = self.check(paths)
        self.assertEqual(completed.returncode, 1)
        self.assertIn(b"DRIFT: truthy differs across", completed.stderr)
        self.assertNotIn(b"DRIFT: PATTERN", completed.stderr)

    def test_every_drifted_symbol_listed_in_order(self) -> None:
        regex = ("(?:alpha|beta)", "(?:alpha)")
        strings = ('("true", "yes")', '("true", "on")')
        paths = self.write_pair(regex=regex, strings=strings)
        completed = self.check(paths)
        self.assertEqual(completed.returncode, 1)
        drift_lines = re.findall(rb"^DRIFT: (\w+)", completed.stderr, re.M)
        self.assertEqual(drift_lines, [b"PATTERN", b"TRUE_STRINGS"])

    def test_chained_assignment_compares_each_name(self) -> None:
        first = self.write("First.py", "LOW = HIGH = 1\n")
        second = self.write("Second.py", "LOW = HIGH = 2\n")
        completed = self.check([first, second])
        drift_lines = re.findall(rb"^DRIFT: (\w+)", completed.stderr, re.M)
        self.assertEqual((completed.returncode, drift_lines), (1, [b"HIGH", b"LOW"]))

    def test_exempt_names_may_differ(self) -> None:
        first = self.write(
            "First.py", '__all__ = ["First"]\n\n\ndef description():\n    return 1\n'
        )
        second = self.write(
            "Second.py", '__all__ = ["Second"]\n\n\ndef description():\n    return 2\n'
        )
        completed = self.check([first, second])
        self.assertEqual(completed.returncode, 0)
        self.assertEqual(completed.stdout, b"2 file(s), 0 duplicated symbol(s), no drift\n")

    def test_symbol_in_one_file_is_not_duplicated(self) -> None:
        first = self.write("First.py", "ONLY_HERE = 1\n")
        second = self.write("Second.py", "ONLY_THERE = 2\n")
        completed = self.check([first, second])
        self.assertEqual(completed.returncode, 0)
        self.assertEqual(completed.stdout, b"2 file(s), 0 duplicated symbol(s), no drift\n")

    def test_unreadable_input_exits_2(self) -> None:
        good = self.write("Good.py", "VALUE = 1\n")
        broken = self.write("Broken.py", "VALUE = (\n")
        missing = str(self.work_dir / "Absent.py")
        for bad_path in (broken, missing):
            with self.subTest(bad_path=Path(bad_path).name):
                completed = self.check([good, bad_path])
                self.assertEqual(completed.returncode, 2)
                self.assertIn(b"could not parse", completed.stderr)

    def test_annotated_constant_drift(self) -> None:
        first = self.write("First.py", "REPORT_MODE: int = 0o644\n")
        second = self.write("Second.py", "REPORT_MODE: int = 0o600\n")
        completed = self.check([first, second])
        self.assertEqual(completed.returncode, 1)
        self.assertIn(b"DRIFT: REPORT_MODE differs across First.py, Second.py", completed.stderr)

    def test_annotation_alone_is_not_drift(self) -> None:
        # Only values are compared: annotating one copy, or declaring a bare annotation that
        # assigns nothing, leaves the copies in agreement.
        first = self.write("First.py", "REPORT_MODE: int = 0o644\nLIMIT: int\n")
        second = self.write("Second.py", "REPORT_MODE = 0o644\nLIMIT = 5\n")
        completed = self.check([first, second])
        self.assertEqual(completed.returncode, 0, completed.stderr)


if __name__ == "__main__":
    unittest.main()
