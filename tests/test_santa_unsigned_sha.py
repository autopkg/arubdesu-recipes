"""SantaUnsignedSha hashes binaries written into temp directories, with disk image mounting
replaced by temp directories so hdiutil never runs. Expected digests are precomputed with
`shasum -a 256` rather than recomputed here."""

import os
import re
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


def sha_lines(script: str) -> List[str]:
    """The digests the preinstall script adds rules for, in order."""
    # The last word of each line that adds a rule by --sha256.
    return [line.split()[-1] for line in script.splitlines() if " --sha256 " in line]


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

    def hash_paths(self, input_paths: List[str]) -> Dict[str, Any]:
        return run_processor(PROCESSOR_CLASS, {"input_paths": input_paths})

    def test_local_binaries(self) -> None:
        result = self.hash_paths([str(self.tool_one), str(self.tool_two)])
        script = result["preinstall_script"]
        self.assertTrue(script.startswith("#!/bin/bash\n"))
        self.assertTrue(script.endswith("\nexit 0"))
        hashed = sha_lines(script)
        self.assertEqual(hashed, [TOOL_ONE_SHA, TOOL_TWO_SHA])
        rule_line = rf"^/usr/local/bin/santactl rule --\w+ --sha256 {TOOL_ONE_SHA}$"
        rule_pattern = re.compile(rule_line, re.M)
        self.assertRegex(script, rule_pattern)

    def test_binary_inside_disk_image(self) -> None:
        events = patch_dmg_mounts(self, PROCESSOR_CLASS, {self.dmg_path: str(self.mount_point)})
        result = self.hash_paths([f"{self.dmg_path}/bin/inside"])
        hashed = sha_lines(result["preinstall_script"])
        self.assertEqual(hashed, [INSIDE_TOOL_SHA])
        self.assertEqual(events, [("mount", self.dmg_path), ("unmount", self.dmg_path)])

    def test_local_path_then_disk_image(self) -> None:
        events = patch_dmg_mounts(self, PROCESSOR_CLASS, {self.dmg_path: str(self.mount_point)})
        result = self.hash_paths([str(self.tool_one), f"{self.dmg_path}/bin/inside"])
        hashed = sha_lines(result["preinstall_script"])
        self.assertEqual(hashed, [TOOL_ONE_SHA, INSIDE_TOOL_SHA])
        self.assertEqual(events, [("mount", self.dmg_path), ("unmount", self.dmg_path)])

    def test_unreadable_binary_raises(self) -> None:
        unreadable = self.write_binary("bin/unreadable", TOOL_ONE, 0o311)
        with self.assertRaisesRegex(ProcessorError, "Encoutered error .* getting sha256 from path"):
            self.hash_paths([str(unreadable)])

    def test_unreadable_binary_in_disk_image_raises(self) -> None:
        events = patch_dmg_mounts(self, PROCESSOR_CLASS, {self.dmg_path: str(self.mount_point)})
        self.write_binary("mount/bin/unreadable", TOOL_ONE, 0o311)
        with self.assertRaisesRegex(ProcessorError, "Error processing path .*unreadable"):
            self.hash_paths([f"{self.dmg_path}/bin/unreadable"])
        self.assertEqual(events[0], ("mount", self.dmg_path))

    def test_required_inputs(self) -> None:
        with self.assertRaisesRegex(ProcessorError, "SantaUnsignedSha requires input_paths"):
            run_processor(PROCESSOR_CLASS, {})

    @unittest.expectedFailure
    def test_empty_input_paths_raises_processor_error(self) -> None:
        # Defect: with no paths the loop never binds `dmg`, so `if dmg:` raises UnboundLocalError
        # before main's own "Could not build list" ProcessorError.
        with self.assertRaisesRegex(
            ProcessorError, "Could not build list of binary shas from input"
        ):
            self.hash_paths([])

    # Defect, in both tests below: check_and_hash returns False for these, main appends it anyway,
    # and gen_preinstall's str + False raises TypeError before main's own ProcessorError. They are
    # separate tests because an expected failure stops at its first failing subtest.
    @unittest.expectedFailure
    def test_empty_binary_raises_processor_error(self) -> None:
        empty = self.write_binary("bin/empty", b"", 0o755)
        with self.assertRaisesRegex(ProcessorError, "Could not build list of binary shas"):
            self.hash_paths([str(empty)])

    @unittest.expectedFailure
    def test_non_executable_binary_raises_processor_error(self) -> None:
        not_executable = self.write_binary("bin/data", TOOL_ONE, 0o644)
        with self.assertRaisesRegex(ProcessorError, "Could not build list of binary shas"):
            self.hash_paths([str(not_executable)])

    @unittest.expectedFailure
    def test_two_binaries_in_one_disk_image(self) -> None:
        # Defect: main mounts once per path, which core refuses for an already-mounted image, and
        # hashes every image path with the last path's dmg_source_path.
        patch_dmg_mounts(self, PROCESSOR_CLASS, {self.dmg_path: str(self.mount_point)})
        result = self.hash_paths([f"{self.dmg_path}/bin/inside", f"{self.dmg_path}/bin/inside-two"])
        hashed = sha_lines(result["preinstall_script"])
        self.assertEqual(hashed, [INSIDE_TOOL_SHA, TOOL_TWO_SHA])

    @unittest.expectedFailure
    def test_disk_image_then_local_path_unmounts(self) -> None:
        # Defect: after the loop, dmg_source_path and dmg describe the last path, so the image
        # path is hashed as the mount point itself and the image is never unmounted.
        events = patch_dmg_mounts(self, PROCESSOR_CLASS, {self.dmg_path: str(self.mount_point)})
        result = self.hash_paths([f"{self.dmg_path}/bin/inside", str(self.tool_one)])
        hashed = sha_lines(result["preinstall_script"])
        self.assertEqual(sorted(hashed), sorted([INSIDE_TOOL_SHA, TOOL_ONE_SHA]))
        self.assertEqual(events, [("mount", self.dmg_path), ("unmount", self.dmg_path)])

    @unittest.expectedFailure
    def test_disk_image_unmounted_after_error(self) -> None:
        # Defect: nothing in main unmounts in a finally, so a failed hash leaves the image mounted.
        events = patch_dmg_mounts(self, PROCESSOR_CLASS, {self.dmg_path: str(self.mount_point)})
        self.write_binary("mount/bin/unreadable", TOOL_ONE, 0o311)
        with self.assertRaises(ProcessorError):
            self.hash_paths([f"{self.dmg_path}/bin/unreadable"])
        self.assertEqual(events, [("mount", self.dmg_path), ("unmount", self.dmg_path)])


class SantaUnsignedShaStandaloneTests(unittest.TestCase):
    """Run standalone it exits 10 on any ProcessorError. A key=value argument is a string, which
    this processor iterates character by character, so a standalone success is not reachable."""

    def test_missing_input_exits_10(self) -> None:
        completed = run_standalone(self, PROCESSOR_PATH, ["verbose=0"])
        self.assertEqual(completed.returncode, 10)
        self.assertIn(b"requires input_paths", completed.stderr)


if __name__ == "__main__":
    unittest.main()
