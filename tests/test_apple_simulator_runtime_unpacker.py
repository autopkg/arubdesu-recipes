"""AppleSimulatorRuntimeUnpacker with stand-ins for aea, aa, codesign and cp, so it runs on Linux
too. A test archive is text: its first line, ASSET or PLAIN, says whether the stand-in aa patch
accepts it, as aa patch accepts only MobileAsset's asset archives, and each later line is a
relative path and that file's content, which aa patch or aa extract writes."""

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

# pyright: reportMissingImports=false
from autopkglib import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    ProcessorError,
)

from tests.support import load_processor, run_processor

PROCESSOR = load_processor("SharedProcessors/AppleSimulatorRuntimeUnpacker.py")
KEY = "c2VjcmV0LWtleQ=="
IMAGE = "AssetData/Restore/141-82800-074.dmg"
OWNER_MARKER = ".AppleSimulatorRuntimeUnpacker"
# Each stand-in logs its arguments, one run per line, to the log beside it.
STAND_INS = {
    "aea": """
[ "$1" = decrypt ] || exit 64
[ "$7" = "base64:{key}" ] || {{ echo "bad key" >&2; exit 1; }}
/bin/cp "$3" "$5"
""",
    "aa": """
case "$1" in
patch) input="$3"; dst="$7"
    [ "$(/usr/bin/head -n 1 "$input")" = ASSET ] || {{ echo "missing manifest" >&2; exit 1; }} ;;
extract) input="$3"; dst="$5" ;;
*) exit 64 ;;
esac
/usr/bin/tail -n +2 "$input" | while IFS=: read -r relative content; do
    /bin/mkdir -p "$dst/$(/usr/bin/dirname "$relative")"
    printf '%s' "$content" > "$dst/$relative"
done
""",
    "codesign": """
/usr/bin/grep -q signed "$3" || {{ echo "$3: code object is not signed at all" >&2; exit 1; }}
""",
    "cp": """
[ "$1" = -c ] || exit 64
[ -n "$CLONE_FAILS" ] && {{ echo "clonefile failed: Cross-device link" >&2; exit 1; }}
/bin/cat "$2" > "$3"
""",
}


def install_stand_ins(
    test_case: unittest.TestCase, processor_class: Any, tools_path: Path, key: str = KEY
) -> Dict[str, Path]:
    """Writes the stand-ins into tools_path, with key the one the stand-in aea accepts, points
    processor_class's module at them until test_case ends, and returns each log path by name."""
    logs: Dict[str, Path] = {}
    tools = {}
    tools_path.mkdir(parents=True, exist_ok=True)
    for name, body in STAND_INS.items():
        tool_path = tools_path / name
        logs[name] = tool_path.with_suffix(".log")
        log_line = f'printf "%s\\n" "$*" >> "{logs[name]}"\n'
        tool_path.write_text("#!/bin/sh\n" + log_line + body.format(key=key), encoding="utf-8")
        tool_path.chmod(tool_path.stat().st_mode | stat.S_IXUSR)
        tools[name.upper()] = str(tool_path)
    globals_patch = mock.patch.dict(processor_class.main.__globals__, tools)
    globals_patch.start()
    test_case.addCleanup(globals_patch.stop)
    return logs


def archive_text(kind: str, files: Dict[str, str]) -> str:
    lines = [kind] + [f"{relative}:{content}" for relative, content in files.items()]
    return "\n".join(lines) + "\n"


class UnpackerTests(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.temp_path = Path(temp_dir.name)
        self.cache_path = self.temp_path / "cache"
        self.cache_path.mkdir()
        self.logs = install_stand_ins(self, PROCESSOR, self.temp_path / "tools")
        self.archive_path = self.write_archive("ASSET", {IMAGE: "signed image", "Firmware/a": "x"})

    def write_archive(self, kind: str, files: Dict[str, str]) -> Path:
        archive_path = self.cache_path / "downloads" / "watchOS_27.3_24S308.aar"
        archive_path.parent.mkdir(exist_ok=True)
        archive_path.write_text(archive_text(kind, files), encoding="utf-8")
        return archive_path

    def run_unpacker(self, **inputs: Any) -> Dict[str, Any]:
        env = {
            "RECIPE_CACHE_DIR": str(self.cache_path),
            "archive_path": str(self.archive_path),
            "archive_decryption_key": KEY,
            "verbose": 0,
            **inputs,
        }
        return run_processor(PROCESSOR, env)

    def runs(self, name: str) -> List[str]:
        log_path = self.logs[name]
        return log_path.read_text(encoding="utf-8").splitlines() if log_path.exists() else []

    def test_unpacks_and_checks_the_image(self) -> None:
        env = self.run_unpacker()
        image_path = self.cache_path / "unpacked" / "unpacked" / IMAGE
        self.assertEqual(
            (env["runtime_image_path"], env["runtime_image_name"], env["unpack_changed"]),
            (str(image_path), "141-82800-074.dmg", True),
        )
        self.assertEqual(self.runs("codesign"), [f"--verify -R=anchor apple {image_path}"])
        # The decrypted archive and the empty patch source are gone; the record is written.
        self.assertEqual(
            sorted(path.name for path in (self.cache_path / "unpacked").iterdir()),
            [OWNER_MARKER, "unpacked", "unpacked-from.json"],
        )
        record = json.loads((self.cache_path / "unpacked" / "unpacked-from.json").read_text())
        self.assertEqual(record["image"], f"unpacked/{IMAGE}")
        self.assertEqual(record["identity"]["size"], self.archive_path.stat().st_size)

    def test_unchanged_archive_is_reused_and_checked_again(self) -> None:
        self.run_unpacker()
        env = self.run_unpacker(requirement='anchor apple and identifier "141-82800-074"')
        self.assertFalse(env["unpack_changed"])
        self.assertEqual(len(self.runs("aea")), 1)
        self.assertEqual(len(self.runs("codesign")), 2)
        self.assertIn('-R=anchor apple and identifier "141-82800-074"', self.runs("codesign")[1])
        # A changed archive, or a missing image, is unpacked again.
        self.write_archive("ASSET", {IMAGE: "signed image, rebuilt"})
        self.assertTrue(self.run_unpacker()["unpack_changed"])
        Path(self.run_unpacker()["runtime_image_path"]).unlink()
        self.assertTrue(self.run_unpacker()["unpack_changed"])
        self.assertEqual(len(self.runs("aea")), 3)
        # A record that is JSON but not an object, such as null, is ignored.
        image_path = Path(self.run_unpacker()["runtime_image_path"])
        record_path = image_path.parents[3] / "unpacked-from.json"
        record_path.write_text("null", encoding="utf-8")
        self.assertTrue(self.run_unpacker()["unpack_changed"])

    def test_reused_image_that_fails_its_check_is_unpacked_again(self) -> None:
        image_path = Path(self.run_unpacker()["runtime_image_path"])
        image_path.write_text("ad hoc image", encoding="utf-8")
        with self.assertRaisesRegex(ProcessorError, "does not satisfy the requirement"):
            self.run_unpacker()
        # The record is gone, so the next run unpacks the unchanged archive again.
        self.assertFalse((image_path.parents[3] / "unpacked-from.json").exists())
        self.assertFalse(image_path.exists())
        self.assertTrue(self.run_unpacker()["unpack_changed"])
        self.assertEqual(len(self.runs("aea")), 2)

    def test_record_write_failure_keeps_nothing_unpacked(self) -> None:
        # The record is the only JSON the unpacker writes; this fails that write.
        full_volume = mock.Mock(
            loads=json.loads, dumps=mock.Mock(side_effect=OSError(28, "No space left on device"))
        )
        with mock.patch.dict(PROCESSOR.main.__globals__, {"json": full_volume}):
            with self.assertRaisesRegex(ProcessorError, "Cannot write .*No space left"):
                self.run_unpacker()
        # Only the marker that lets the next run empty the folder is left.
        self.assertEqual(
            [path.name for path in (self.cache_path / "unpacked").iterdir()], [OWNER_MARKER]
        )
        self.assertTrue(self.archive_path.exists())

    def test_plain_archive_falls_back_to_extract(self) -> None:
        self.archive_path = self.write_archive("PLAIN", {IMAGE: "signed image"})
        destination = self.temp_path / "elsewhere"
        env = self.run_unpacker(destination_path=str(destination))
        self.assertEqual(env["runtime_image_path"], str(destination / "unpacked" / IMAGE))
        self.assertEqual([run.split()[0] for run in self.runs("aa")], ["patch", "extract"])

    def test_image_copy_path_clones_or_copies(self) -> None:
        for clone_fails in ("", "1"):
            with self.subTest(clone_fails=clone_fails):
                copy_path = self.temp_path / f"pkgroot{clone_fails}" / "Library" / "image.dmg"
                with mock.patch.dict(os.environ, {"CLONE_FAILS": clone_fails}):
                    self.run_unpacker(image_copy_path=str(copy_path))
                    # A second run replaces the copy rather than failing on it.
                    self.run_unpacker(image_copy_path=str(copy_path))
                self.assertEqual(copy_path.read_text(encoding="utf-8"), "signed image")
        self.assertEqual(len(self.runs("cp")), 4)
        # A plain copy that fails partway leaves no partial image behind.
        copy_path = self.temp_path / "pkgroot-full" / "image.dmg"

        def fill_volume(source: Any, destination: Any) -> None:
            Path(destination).write_text("part", encoding="utf-8")
            raise OSError(28, "No space left on device")

        with (
            mock.patch.dict(os.environ, {"CLONE_FAILS": "1"}),
            mock.patch("shutil.copyfile", side_effect=fill_volume),
        ):
            with self.assertRaisesRegex(ProcessorError, "Cannot copy .*No space left"):
                self.run_unpacker(image_copy_path=str(copy_path))
        self.assertFalse(copy_path.exists())

    def test_given_destination_with_callers_files_is_kept(self) -> None:
        shared = self.cache_path / "shared"
        shared.mkdir()
        (shared / "notes.txt").write_text("the caller's", encoding="utf-8")
        with self.assertRaisesRegex(ProcessorError, "holds files this processor did not write"):
            self.run_unpacker(destination_path=str(shared))
        self.assertEqual((shared / "notes.txt").read_text(encoding="utf-8"), "the caller's")
        # A new folder works, and so does unpacking into it again after the archive changes.
        fresh = self.cache_path / "fresh"
        self.assertTrue(self.run_unpacker(destination_path=str(fresh))["unpack_changed"])
        self.write_archive("ASSET", {IMAGE: "signed image, rebuilt"})
        self.assertTrue(self.run_unpacker(destination_path=str(fresh))["unpack_changed"])
        # A file of the caller's added after an unpack is kept, record or not.
        (fresh / "notes.txt").write_text("the caller's", encoding="utf-8")
        self.write_archive("ASSET", {IMAGE: "signed image, rebuilt again"})
        with self.assertRaisesRegex(ProcessorError, "holds files this processor did not write"):
            self.run_unpacker(destination_path=str(fresh))
        self.assertEqual((fresh / "notes.txt").read_text(encoding="utf-8"), "the caller's")
        # An archive inside the destination is refused before emptying it would delete it.
        inside = fresh / "unpacked" / "runtime.aar"
        inside.write_bytes(self.archive_path.read_bytes())
        with self.assertRaisesRegex(ProcessorError, "is inside"):
            self.run_unpacker(destination_path=str(fresh), archive_path=str(inside))
        self.assertTrue(inside.is_file())
        # A symlink, even to a folder, is refused rather than followed or replaced.
        linked = self.cache_path / "linked"
        linked.symlink_to(self.cache_path / "empty-target")
        (self.cache_path / "empty-target").mkdir()
        with self.assertRaisesRegex(ProcessorError, "is not a folder"):
            self.run_unpacker(destination_path=str(linked))
        # A file where the folder should be is refused, not deleted.
        a_file = self.cache_path / "a-file"
        a_file.write_text("the caller's", encoding="utf-8")
        with self.assertRaisesRegex(ProcessorError, "is not a folder"):
            self.run_unpacker(destination_path=str(a_file))
        self.assertEqual(a_file.read_text(encoding="utf-8"), "the caller's")

    def test_given_destination_retried_after_an_interrupted_unpack(self) -> None:
        # A run killed mid-extract leaves partial files and no record; the next run retries.
        fresh = self.cache_path / "fresh"

        def killed_mid_extract(_archive: Path, destination: Path) -> None:
            (destination / "unpacked").mkdir()
            (destination / "unpacked" / "partial").write_text("half", encoding="utf-8")
            raise KeyboardInterrupt

        with mock.patch.object(PROCESSOR, "unpack", side_effect=killed_mid_extract):
            with self.assertRaises(KeyboardInterrupt):
                self.run_unpacker(destination_path=str(fresh))
        self.assertTrue((fresh / "unpacked" / "partial").is_file())
        self.assertTrue(self.run_unpacker(destination_path=str(fresh))["unpack_changed"])
        self.assertFalse((fresh / "unpacked" / "partial").exists())

    def test_no_folder_to_unpack_into_is_a_processor_error(self) -> None:
        with self.assertRaisesRegex(
            ProcessorError, "destination_path or RECIPE_CACHE_DIR must be set"
        ):
            self.run_unpacker(RECIPE_CACHE_DIR="")

    def test_stops_with_processor_error(self) -> None:
        cases = {
            "aea decrypt could not decrypt .*bad key \\(exit 1\\)": (
                {"archive_decryption_key": "d3Jvbmc="},
                {IMAGE: "signed image"},
            ),
            "should hold one AssetData/Restore/\\*.dmg, but has none": ({}, {"Firmware/a": "x"}),
            # tvOS 18.0 and 18.4's layout.
            "holds 090-42934-286.dmg, an unsigned image .* as 18.x-era runtimes do": (
                {},
                {"AssetData/090-42934-286.dmg": "unsigned outer image"},
            ),
            "but has 141-1.dmg, 141-2.dmg": (
                {},
                {"AssetData/Restore/141-1.dmg": "signed", "AssetData/Restore/141-2.dmg": "signed"},
            ),
            "141-82800-074.dmg does not satisfy the requirement 'anchor apple': .*not signed": (
                {},
                {IMAGE: "ad hoc image"},
            ),
        }
        for message, (inputs, files) in cases.items():
            with self.subTest(message=message):
                self.write_archive("ASSET", files)
                with self.assertRaisesRegex(ProcessorError, message):
                    self.run_unpacker(**inputs)
                self.assertFalse((self.cache_path / "unpacked" / "decrypted.aa").exists())
                self.assertFalse((self.cache_path / "unpacked" / "unpacked" / "AssetData").exists())
        with self.assertRaisesRegex(ProcessorError, "Cannot read .*missing.aar"):
            self.run_unpacker(archive_path=str(self.temp_path / "missing.aar"))
        # aa failing both ways stops the run.
        self.write_archive("PLAIN", {IMAGE: "signed image"})
        self.logs["aa"].parent.joinpath("aa").write_text(
            "#!/bin/sh\necho 'invalid stream' >&2\nexit 1\n", encoding="utf-8"
        )
        with self.assertRaisesRegex(ProcessorError, "aa could not unpack .*invalid stream"):
            self.run_unpacker()
        unpacked_names = sorted(path.name for path in (self.cache_path / "unpacked").iterdir())
        self.assertEqual(unpacked_names, [OWNER_MARKER])


if __name__ == "__main__":
    unittest.main()
