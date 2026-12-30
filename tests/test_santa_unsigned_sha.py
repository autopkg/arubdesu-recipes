"""SantaUnsignedSha hashes binaries written into temp directories, with disk image mounting
replaced by temp directories so hdiutil never runs. Expected digests are precomputed with
`shasum -a 256` rather than recomputed here."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

# pyright: reportMissingImports=false
from autopkglib import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    ProcessorError,
)

from tests.support import load_processor, patch_dmg_mounts, run_processor, run_standalone

PROCESSOR_PATH = "SharedProcessors/SantaUnsignedSha.py"
PROCESSOR_CLASS = load_processor(PROCESSOR_PATH)
TOOL_ONE = b"#!/bin/sh\necho one\n"
TOOL_ONE_SHA = "f5dd87fa1cf3d592ff0ba84641abfe39bacecaad5e003c74aa181ccb54c2cc9a"
TOOL_TWO = b"#!/bin/sh\necho two\n"
TOOL_TWO_SHA = "51d5cad9e6f349ce2489603af84fbc2b83222a0b8bd10f212332964f7c8c3f21"
INSIDE_TOOL = b"#!/bin/sh\necho inside\n"
INSIDE_TOOL_SHA = "b50e6089b09a85b70cc2d9a69f4ab25439dfbda699b64cb41d593ac9bd4c4772"


def rule_shas(result: Dict[str, Any]) -> List[str]:
    """The identifiers of the rules, in order."""
    return [rule["identifier"] for rule in result["santa_rules"]]


class SantaUnsignedShaTests(unittest.TestCase):
    def setUp(self) -> None:
        work_dir = Path(tempfile.mkdtemp(prefix="santa-unsigned-"))
        self.addCleanup(shutil.rmtree, work_dir, ignore_errors=True)
        self.work_dir = work_dir
        self.tool_one = self.write_binary("bin/tool-one", TOOL_ONE, 0o755)
        self.tool_two = self.write_binary("bin/tool-two", TOOL_TWO, 0o755)
        self.dmg_path = str(work_dir / "Tools.dmg")
        self.mount_point = work_dir / "mount"
        self.write_binary("mount/bin/inside", INSIDE_TOOL, 0o755)
        self.write_binary("mount/bin/inside-two", TOOL_TWO, 0o755)

    def write_binary(self, relative_path: str, content: bytes, mode: int) -> Path:
        target = self.work_dir / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        os.chmod(target, mode)
        return target

    def hash_paths(self, input_paths: Any) -> Dict[str, Any]:
        return run_processor(PROCESSOR_CLASS, {"input_paths": input_paths})

    def mount_events(self) -> List[Any]:
        return patch_dmg_mounts(self, PROCESSOR_CLASS, {self.dmg_path: str(self.mount_point)})

    def test_local_binaries(self) -> None:
        result = self.hash_paths([str(self.tool_one), str(self.tool_two)])
        self.assertEqual(
            result["santa_rules"],
            [
                {"identifier": TOOL_ONE_SHA, "policy": "ALLOWLIST", "rule_type": "BINARY"},
                {"identifier": TOOL_TWO_SHA, "policy": "ALLOWLIST", "rule_type": "BINARY"},
            ],
        )
        self.assertNotIn("preinstall_script", result)

    def test_binary_inside_disk_image(self) -> None:
        events = self.mount_events()
        result = self.hash_paths([f"{self.dmg_path}/bin/inside"])
        self.assertEqual(rule_shas(result), [INSIDE_TOOL_SHA])
        self.assertEqual(events, [("mount", self.dmg_path), ("unmount", self.dmg_path)])

    def test_symlink_out_of_disk_image_raises(self) -> None:
        # A link in the image to a binary on the Mac running AutoPkg must not become a rule.
        events = self.mount_events()
        os.symlink(self.tool_one, self.mount_point / "bin" / "escape")
        with self.assertRaisesRegex(ProcessorError, "resolves outside the mounted disk image"):
            self.hash_paths([f"{self.dmg_path}/bin/escape"])
        self.assertEqual(events, [("mount", self.dmg_path), ("unmount", self.dmg_path)])

    def test_local_path_then_disk_image(self) -> None:
        events = self.mount_events()
        result = self.hash_paths([str(self.tool_one), f"{self.dmg_path}/bin/inside"])
        self.assertEqual(rule_shas(result), [TOOL_ONE_SHA, INSIDE_TOOL_SHA])
        self.assertEqual(events, [("mount", self.dmg_path), ("unmount", self.dmg_path)])

    def test_disk_image_then_local_path(self) -> None:
        events = self.mount_events()
        result = self.hash_paths([f"{self.dmg_path}/bin/inside", str(self.tool_one)])
        self.assertEqual(rule_shas(result), [INSIDE_TOOL_SHA, TOOL_ONE_SHA])
        self.assertEqual(events, [("mount", self.dmg_path), ("unmount", self.dmg_path)])

    def test_two_binaries_in_one_disk_image_mount_it_once(self) -> None:
        events = self.mount_events()
        result = self.hash_paths([f"{self.dmg_path}/bin/inside", f"{self.dmg_path}/bin/inside-two"])
        self.assertEqual(rule_shas(result), [INSIDE_TOOL_SHA, TOOL_TWO_SHA])
        self.assertEqual(events, [("mount", self.dmg_path), ("unmount", self.dmg_path)])

    def test_unreadable_binary_raises(self) -> None:
        unreadable = self.write_binary("bin/unreadable", TOOL_ONE, 0o311)
        with self.assertRaisesRegex(ProcessorError, "Cannot hash .*unreadable"):
            self.hash_paths([str(unreadable)])

    def test_missing_binary_raises(self) -> None:
        with self.assertRaisesRegex(ProcessorError, "Cannot hash .*missing"):
            self.hash_paths([str(self.work_dir / "bin/missing")])

    def test_empty_binary_raises(self) -> None:
        empty = self.write_binary("bin/empty", b"", 0o755)
        with self.assertRaisesRegex(ProcessorError, "empty or not executable"):
            self.hash_paths([str(empty)])

    def test_non_executable_binary_raises(self) -> None:
        not_executable = self.write_binary("bin/data", TOOL_ONE, 0o644)
        with self.assertRaisesRegex(ProcessorError, "empty or not executable"):
            self.hash_paths([str(not_executable)])

    def test_disk_image_unmounted_after_error(self) -> None:
        events = self.mount_events()
        self.write_binary("mount/bin/unreadable", TOOL_ONE, 0o311)
        with self.assertRaisesRegex(ProcessorError, "Cannot hash .*unreadable"):
            self.hash_paths([f"{self.dmg_path}/bin/unreadable"])
        self.assertEqual(events, [("mount", self.dmg_path), ("unmount", self.dmg_path)])

    def test_empty_or_string_input_paths_raise(self) -> None:
        # A plist integer or dict is not a list either; a dict would iterate its keys.
        empty_or_string: List[Any] = [[], str(self.tool_one), 123, {str(self.tool_one): True}]
        for input_paths in empty_or_string:
            with self.subTest(input_paths=input_paths):
                with self.assertRaisesRegex(ProcessorError, "must be a list of one or more"):
                    self.hash_paths(input_paths)

    def test_required_inputs(self) -> None:
        with self.assertRaisesRegex(ProcessorError, "SantaUnsignedSha requires input_paths"):
            run_processor(PROCESSOR_CLASS, {})


class SantaUnsignedShaStandaloneTests(unittest.TestCase):
    """Run standalone it exits 10 on any ProcessorError. A key=value argument is a string, which
    the processor refuses, so a standalone success is not reachable."""

    def test_missing_input_exits_10(self) -> None:
        completed = run_standalone(self, PROCESSOR_PATH, ["verbose=0"])
        self.assertEqual(completed.returncode, 10)
        self.assertIn(b"requires input_paths", completed.stderr)

    def test_string_input_exits_10(self) -> None:
        completed = run_standalone(self, PROCESSOR_PATH, ["input_paths=/bin/sh", "verbose=0"])
        self.assertEqual(completed.returncode, 10)
        self.assertIn(b"must be a list", completed.stderr)


if __name__ == "__main__":
    unittest.main()
