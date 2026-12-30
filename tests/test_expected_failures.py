"""Every @unittest.expectedFailure is a decision, not a place to leave a bug.

S3BucketStuffer could never run (main() read an undefined name), and its tests recorded that as
expected failures for years without anyone deciding whether the processor was still usable. So
each expected failure must open with a `# Defect:` comment naming the bug and be listed in
DECIDED with what it means for the processor; a new one fails until it is listed, and an entry
whose test is gone or no longer marked fails too."""

import ast
import unittest
from typing import Dict

from tests.support import REPO_ROOT

MAU_TESTS = "tests/test_mau_url_and_update_info_provider.py"
# {"tests/file.py:test_name": what the defect means for the processor, and why it stays}
DECIDED = {
    f"{MAU_TESTS}:test_non_hex_os_string_raises_processor_error": (
        "MSMAU is deprecated (DeprecationWarning is its first step) and will be removed; the "
        "provider still raises, only not as ProcessorError"
    ),
    f"{MAU_TESTS}:test_feed_that_is_not_a_plist_raises_processor_error": (
        "MSMAU is deprecated and will be removed; a broken feed still stops the run"
    ),
}
DEFECT_COMMENT = "# Defect:"


def marked_tests() -> Dict[str, str]:
    """{"tests/file.py:test_name": its first comment} for each expected failure."""
    found = {}
    for path in sorted((REPO_ROOT / "tests").glob("test_*.py")):
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines()
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            # A generator expression over the decorators, as `unittest.expectedFailure` or bare.
            if any(
                ast.unparse(decorator).endswith("expectedFailure")
                for decorator in node.decorator_list
            ):
                # The lines between the def and the body's first statement hold its comments.
                # node.lineno is the def line, 1-based, so the slice starts on the line after it.
                after_def, before_body = node.lineno, node.body[0].lineno - 1
                between = lines[after_def:before_body]
                comments = [line.strip() for line in between if line.strip().startswith("#")]
                comment_line = comments[0] if comments else ""
                found[f"{path.relative_to(REPO_ROOT)}:{node.name}"] = comment_line
    return found


class ExpectedFailures(unittest.TestCase):
    def test_each_is_named_and_decided(self) -> None:
        marked = marked_tests()
        for name, comment_line in marked.items():
            with self.subTest(test=name):
                self.assertTrue(
                    comment_line.startswith(DEFECT_COMMENT), f"no {DEFECT_COMMENT} comment"
                )
                self.assertIn(
                    name, DECIDED, "add it to DECIDED with what it means for the processor"
                )
        self.assertEqual(set(DECIDED) - set(marked), set(), "DECIDED names a test not marked")


if __name__ == "__main__":
    unittest.main()
