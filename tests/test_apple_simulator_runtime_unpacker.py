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
            ["unpacked", "unpacked-from.json"],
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
        self.assertEqual(list((self.cache_path / "unpacked").iterdir()), [])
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
        self.assertEqual(sorted(path.name for path in (self.cache_path / "unpacked").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
