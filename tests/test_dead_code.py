"""scripts/dead_code.py names what no program reaches, and stays silent about what one may."""

import importlib.util
import pathlib
import shutil
import tempfile
import unittest
from typing import Dict, List, Mapping, Optional

from tests.support import run_standalone

SCRIPT_PATH = "scripts/dead_code.py"
SPEC = importlib.util.spec_from_file_location("dead_code", SCRIPT_PATH)
assert SPEC and SPEC.loader
dead_code = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dead_code)

RUNS = 'if __name__ == "__main__":\n    main()\n'
# A shared processor as AutoPkg sees one: a class named like its file, on a base from autopkglib.
PROCESSOR = (
    "from autopkglib import Processor\n"
    '__all__ = ["Example"]\n'
    "LIMIT = 3\n"
    "def helper():\n    return LIMIT\n"
    "def forgotten():\n    return 1\n"
    "class Example(Processor):\n"
    '    """Docstring."""\n'
    "    description = __doc__\n"
    "    input_variables = {}\n"
    "    output_variables = {}\n"
    "    def main(self):\n        helper()\n"
    "    def unused_method(self):\n        pass\n"
)


class DeadCode(unittest.TestCase):
    def found(
        self, files: Mapping[str, str], kept: Optional[Mapping[str, str]] = None
    ) -> List[str]:
        root = pathlib.Path(tempfile.mkdtemp(prefix="arubdesu-dead-code-"))
        self.addCleanup(shutil.rmtree, root)
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return [problem.text for problem in dead_code.problems(root, kept or {})]

    def test_a_processor_is_reached_through_its_class(self) -> None:
        # AutoPkg loads the class named like the file and calls main(); Processor, a base from
        # outside this repository, may call any method, so only the module function is named.
        self.assertEqual(
            self.found({"SharedProcessors/Example.py": PROCESSOR}),
            ["function forgotten: nothing uses it"],
        )

    def test_a_class_not_named_like_its_file_is_not_loaded_by_autopkg(self) -> None:
        renamed = PROCESSOR.replace("class Example", "class Other")
        self.assertIn(
            "class Other: nothing uses it", self.found({"SharedProcessors/Example.py": renamed})
        )

    def test_a_function_only_a_test_calls_is_named_as_that(self) -> None:
        files = {
            "scripts/one.py": "def measured():\n    return 1\ndef main():\n    pass\n" + RUNS,
            "tests/test_one.py": "import one\n\ndef test():\n    assert one.measured()\n",
        }
        self.assertEqual(self.found(files), ["function measured: only the tests use it"])

    def test_a_local_of_the_same_name_is_not_a_use(self) -> None:
        text = "row = 1\ndef main():\n    row = 2\n    return row\n" + RUNS
        self.assertEqual(self.found({"scripts/one.py": text}), ["constant row: nothing uses it"])
        read = "row = 1\ndef main():\n    return row\n" + RUNS
        self.assertEqual(self.found({"scripts/one.py": read}), [])

    def test_every_way_another_module_reaches_a_name_is_followed(self) -> None:
        reached: Dict[str, str] = {
            "an alias": "import two as other\nother.asked()\n",
            "an import inside a function": "def main():\n    from two import asked\n    asked()\n"
            + RUNS,
            "a re-export": "import three\nthree.asked()\n",
        }
        for way, text in reached.items():
            with self.subTest(way=way):
                files = {
                    "scripts/one.py": text,
                    "scripts/two.py": "def asked():\n    return 1\n",
                    "scripts/three.py": "from two import asked\n",
                }
                self.assertEqual(self.found(files), [])

    def test_record_fields_read_by_unpacking_are_not_named(self) -> None:
        text = (
            "from typing import NamedTuple, TypedDict\n"
            "class Row(TypedDict):\n    unread: str\nclass Answer(NamedTuple):\n    unread: str\n"
            "def main(row: Row):\n    first, = Answer('x')\n    return first\n" + RUNS
        )
        self.assertEqual(self.found({"scripts/one.py": text}), [])

    def test_a_kept_name_is_excused_until_the_entry_is_stale(self) -> None:
        kept = {"scripts/one.py:KEY": "a reason"}
        self.assertEqual(self.found({"scripts/one.py": "KEY = 1\n"}, kept), [])
        stale = ["KEPT has scripts/one.py:KEY, which is used now or no longer exists"]
        self.assertEqual(self.found({"scripts/one.py": "KEY = 1\nprint(KEY)\n"}, kept), stale)
        self.assertEqual(self.found({"scripts/one.py": ""}, kept), stale)

    def test_this_repository_has_none(self) -> None:
        completed = run_standalone(self, SCRIPT_PATH, [])
        self.assertEqual(completed.returncode, 0, completed.stdout)


if __name__ == "__main__":
    unittest.main()
