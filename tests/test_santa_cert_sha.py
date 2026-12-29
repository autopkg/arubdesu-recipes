"""SantaCertSha with santactl replaced by a stub, and disk image mounting replaced by temp
directories, so neither the real santactl nor hdiutil ever runs. The stub prints what santactl's
fileinfo prints for a single --key: the bare value and a newline (SNTCommandFileInfo's singleKey
branch)."""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

# pyright: reportMissingImports=false
from autopkglib import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    ProcessorError,
)

from tests.support import (
    load_processor,
    patch_dmg_mounts,
    redirect_hardcoded_binary,
    run_processor,
    run_standalone,
    stub_invocations,
    write_stub_binary,
)

PROCESSOR_PATH = "SharedProcessors/SantaCertSha.py"
PROCESSOR_CLASS = load_processor(PROCESSOR_PATH)
SANTACTL = "/usr/local/bin/santactl"
LEAF_SHA = "7ae80b9ab38af0c63a9a81765f434d9a7cd8f720eb6037ef303de39d779bc258"
OTHER_SHA = "0f1e2d3c4b5a69788796a5b4c3d2e1f00f1e2d3c4b5a69788796a5b4c3d2e1f0"


class SantaCertShaTests(unittest.TestCase):
    def setUp(self) -> None:
        work_dir = Path(tempfile.mkdtemp(prefix="santa-cert-"))
        self.addCleanup(shutil.rmtree, work_dir, ignore_errors=True)
        self.work_dir = work_dir
        self.app = work_dir / "Example.app"
        (self.app / "Contents" / "MacOS").mkdir(parents=True)
        self.santactl = write_stub_binary(self, "santactl", stdout=f"{LEAF_SHA}\n")
        redirect_hardcoded_binary(self, PROCESSOR_CLASS, SANTACTL, self.santactl)
        # The stub stands in for santactl, so the macOS guard is passed on Linux too.
        mac_patch = mock.patch.dict(PROCESSOR_CLASS.main.__globals__, {"is_mac": lambda: True})
        mac_patch.start()
        self.addCleanup(mac_patch.stop)

    def check(self, **inputs: Any) -> Dict[str, Any]:
        env = {"input_path": str(self.app), "expected_certsha": LEAF_SHA, **inputs}
        return run_processor(PROCESSOR_CLASS, env)

    def fileinfo_argv(self, app_path: Path) -> List[str]:
        return ["fileinfo", "--cert-index", "1", "--key", "SHA-256", str(app_path)]

    @unittest.expectedFailure
    def test_matching_cert_sha_passes(self) -> None:
        # Defect: santactl_check_signature compares check_output's bytes with a str, and slices
        # five characters off a value santactl prints bare, so no sha can ever match.
        self.check()

    def test_mismatched_cert_sha_raises(self) -> None:
        with self.assertRaisesRegex(ProcessorError, "Mismatch in found cert sha256"):
            self.check(expected_certsha=OTHER_SHA)
        invocations = stub_invocations(self.santactl)
        expected_argv = self.fileinfo_argv(self.app)
        self.assertEqual(invocations, [expected_argv])

    @unittest.expectedFailure
    def test_mismatch_message_names_the_found_sha(self) -> None:
        # Defect: the mismatch message slices the found sha a second time and prints bytes.
        with self.assertRaisesRegex(ProcessorError, f"new hash is {LEAF_SHA}$"):
            self.check(expected_certsha=OTHER_SHA)

    def test_empty_fileinfo_raises(self) -> None:
        silent = write_stub_binary(self, "santactl")
        redirect_hardcoded_binary(self, PROCESSOR_CLASS, SANTACTL, silent)
        with self.assertRaisesRegex(
            ProcessorError, "Encoutered error processing fileinfo for path"
        ):
            self.check()

    def test_disabled_skips_santactl(self) -> None:
        self.check(DISABLE_APP_SIGNATURE_VERIFICATION=True, input_path="/nonexistent/X.app")
        invocations = stub_invocations(self.santactl)
        self.assertEqual(invocations, [])

    def test_unsupported_and_unmatched_paths(self) -> None:
        package = self.work_dir / "Example.pkg"
        package.write_bytes(b"xar!")
        # (case, input_path, expected message)
        cases = [
            ("not an app bundle", str(package), "Unsupported path, expects .app bundle"),
            ("glob matches nothing", str(self.work_dir / "Absent*.app"), "Error processing path"),
        ]
        for case, input_path, expected in cases:
            with self.subTest(case):
                with self.assertRaisesRegex(ProcessorError, expected):
                    self.check(input_path=input_path)
        invocations = stub_invocations(self.santactl)
        self.assertEqual(invocations, [])

    def test_glob_checks_one_of_several_matches(self) -> None:
        second_app = self.work_dir / "Example Helper.app"
        second_app.mkdir()
        with self.assertRaisesRegex(ProcessorError, "Mismatch"):
            self.check(input_path=str(self.work_dir / "Example*.app"), expected_certsha=OTHER_SHA)
        invocations = stub_invocations(self.santactl)
        self.assertEqual(len(invocations), 1)
        self.assertIn(invocations[0][-1], (str(self.app), str(second_app)))

    def test_app_inside_disk_image(self) -> None:
        mount_point = self.work_dir / "mount"
        (mount_point / "Example.app").mkdir(parents=True)
        dmg_path = str(self.work_dir / "Example.dmg")
        events = patch_dmg_mounts(self, PROCESSOR_CLASS, {dmg_path: str(mount_point)})
        with self.assertRaisesRegex(ProcessorError, "Mismatch"):
            self.check(input_path=f"{dmg_path}/Example.app", expected_certsha=OTHER_SHA)
        invocations = stub_invocations(self.santactl)
        expected_argv = self.fileinfo_argv(mount_point / "Example.app")
        self.assertEqual(invocations, [expected_argv])
        self.assertEqual(events, [("mount", dmg_path), ("unmount", dmg_path)])

    def test_disk_image_unmounted_when_path_is_missing(self) -> None:
        mount_point = self.work_dir / "mount"
        mount_point.mkdir()
        dmg_path = str(self.work_dir / "Example.dmg")
        events = patch_dmg_mounts(self, PROCESSOR_CLASS, {dmg_path: str(mount_point)})
        with self.assertRaisesRegex(ProcessorError, "Error processing path"):
            self.check(input_path=f"{dmg_path}/Example.app")
        self.assertEqual(events, [("mount", dmg_path), ("unmount", dmg_path)])

    def test_off_macos(self) -> None:
        with mock.patch.dict(PROCESSOR_CLASS.main.__globals__, {"is_mac": lambda: False}):
            with self.assertRaisesRegex(ProcessorError, "SantaCertSha needs macOS"):
                self.check()
            # Verification turned off still returns before the guard.
            self.check(DISABLE_APP_SIGNATURE_VERIFICATION=True)
        self.assertEqual(stub_invocations(self.santactl), [])

    def test_required_inputs(self) -> None:
        with self.assertRaisesRegex(ProcessorError, "SantaCertSha requires expected_certsha"):
            run_processor(PROCESSOR_CLASS, {"input_path": str(self.app)})


class SantaCertShaStandaloneTests(unittest.TestCase):
    """Run standalone it exits 0, or 10 on any ProcessorError. Neither run reaches santactl."""

    def test_exit_codes(self) -> None:
        work_dir = Path(tempfile.mkdtemp(prefix="santa-cert-standalone-"))
        self.addCleanup(shutil.rmtree, work_dir, ignore_errors=True)
        package = work_dir / "Example.pkg"
        package.write_bytes(b"xar!")
        arguments = [f"input_path={package}", f"expected_certsha={LEAF_SHA}"]
        unsupported = run_standalone(self, PROCESSOR_PATH, arguments)
        self.assertEqual(unsupported.returncode, 10)
        # Off macOS the guard stops the run first, with the same exit code.
        expected = b"Unsupported path" if sys.platform == "darwin" else b"SantaCertSha needs macOS"
        self.assertIn(expected, unsupported.stderr)
        disabled = run_standalone(
            self, PROCESSOR_PATH, [*arguments, "DISABLE_APP_SIGNATURE_VERIFICATION=1"]
        )
        self.assertEqual(disabled.returncode, 0, disabled.stderr)


if __name__ == "__main__":
    unittest.main()
