#!/usr/local/autopkg/python
# -*- coding: utf-8 -*-
#
# Copyright 2026 Allister Banks
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""See docstring for AppleSimulatorRuntimeUnpacker class"""

import json
import shutil
import subprocess
from pathlib import Path
from typing import List

# pyright: reportMissingImports=false
from autopkglib import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    Processor,
    ProcessorError,
)

__all__ = ["AppleSimulatorRuntimeUnpacker"]

# macOS's own tools; tests point these at stand-ins.
AEA = "/usr/bin/aea"
AA = "/usr/bin/aa"
CODESIGN = "/usr/bin/codesign"
CP = "/bin/cp"
# Written in destination_path: the archive's size, modification time and inode, and the image
# unpacked from it, so a later run with the same archive does not unpack it again.
RECORD_NAME = "unpacked-from.json"
# Written in destination_path before unpacking starts, so a run stopped before the record
# exists still marks the folder as this processor's and the next run can empty it.
OWNER_MARKER_NAME = ".AppleSimulatorRuntimeUnpacker"
# Everything this processor writes in destination_path; anything else there is the caller's.
OWN_ENTRIES = {RECORD_NAME, OWNER_MARKER_NAME, "unpacked", "empty", "decrypted.aa"}
# The image's place in the unpacked asset, beside Firmware/ and the cryptex's manifests.
IMAGE_GLOB = "AssetData/Restore/*.dmg"
# Where 18.x-era runtimes (tvOS 18.0 and 18.4 measured) put an unsigned image that holds the
# signed one, which this processor does not handle.
NESTED_IMAGE_GLOB = "AssetData/*.dmg"


class AppleSimulatorRuntimeUnpacker(Processor):
    """Decrypts a simulator runtime's encrypted Apple Archive (.aar) with its key, unpacks it, and
    checks the runtime disk image inside against a code signing requirement, anchor apple by
    default. The image is what xcrun simctl runtime add and xcodebuild -importPlatform take. With
    image_copy_path set, the image is also cloned there, such as into a package root.

    Pallas's archives are asset archives, which aa extract reads as empty; aa patch, MobileAsset's
    own extractor, unpacks them, and aa extract is used only when aa patch refuses the archive.
    The decrypted archive is deleted after unpacking. The unpacked asset is kept and reused while
    the archive is unchanged, so peak disk use is about three times the archive's size, once."""

    description = __doc__
    input_variables = {
        "archive_path": {"required": True, "description": "Path of the encrypted .aar."},
        "archive_decryption_key": {
            "required": True,
            "description": "The archive's key, base64, as AppleSimulatorRuntimeProvider outputs.",
        },
        "destination_path": {
            "required": False,
            "description": (
                "Folder to unpack into, emptied before each unpack. Default: unpacked in the "
                "recipe's cache. A folder given here must be new, empty, or one this processor "
                "unpacked into before."
            ),
        },
        "requirement": {
            "required": False,
            "default": "anchor apple",
            "description": "Code signing requirement the runtime image must satisfy.",
        },
        "image_copy_path": {
            "required": False,
            "description": (
                "Also put the checked image at this path, such as in a package root: an APFS "
                "clone, which takes no space, where the volume allows, otherwise a copy."
            ),
        },
    }
    output_variables = {
        "runtime_image_path": {"description": "Path of the runtime disk image."},
        "runtime_image_name": {"description": "Its file name, such as 141-82800-074.dmg."},
        "unpack_changed": {"description": "True when this run unpacked the archive."},
    }

    def main(self) -> None:
        archive_path = Path(self.env["archive_path"])
        key = str(self.env["archive_decryption_key"])
        cache_dir = self.env.get("RECIPE_CACHE_DIR")
        if not self.env.get("destination_path") and not cache_dir:
            raise ProcessorError("destination_path or RECIPE_CACHE_DIR must be set.")
        destination = Path(self.env.get("destination_path") or Path(cache_dir) / "unpacked")
        requirement = str(self.env.get("requirement") or "anchor apple")
        if archive_path.resolve().is_relative_to(destination.resolve()):
            # Emptying the destination would delete the archive before it is read.
            raise ProcessorError(f"archive_path {archive_path} is inside {destination}.")
        try:
            archive_stat = archive_path.stat()
        except OSError as stat_error:
            raise ProcessorError(f"Cannot read {archive_path}: {stat_error}") from stat_error
        identity = {
            "archive": str(archive_path),
            "size": archive_stat.st_size,
            "mtime_ns": archive_stat.st_mtime_ns,
            "inode": archive_stat.st_ino,
        }
        record_path = destination / RECORD_NAME
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            record = {}
        if not isinstance(record, dict):
            record = {}
        image_path = destination / str(record.get("image", "")) if record.get("image") else None
        unpack_changed = not (
            isinstance(record, dict)
            and record.get("identity") == identity
            and image_path is not None
            and image_path.is_file()
        )
        if unpack_changed:
            # The default folder is this processor's own. A destination_path given as input is
            # emptied only when it is new or empty, or holds this processor's record or marker and
            # nothing it does not write, so the archive or a file of the caller's is never deleted.
            if destination.is_symlink() or (destination.exists() and not destination.is_dir()):
                raise ProcessorError(f"destination_path {destination} is not a folder.")
            if self.env.get("destination_path") and destination.is_dir():
                owned = record_path.is_file() or (destination / OWNER_MARKER_NAME).is_file()
                entries = {entry.name for entry in destination.iterdir()}
                if entries and (not owned or entries - OWN_ENTRIES):
                    raise ProcessorError(
                        f"destination_path {destination} holds files this processor did not "
                        "write; give it a new or empty folder."
                    )
            shutil.rmtree(destination, ignore_errors=True)
            destination.mkdir(parents=True)
            (destination / OWNER_MARKER_NAME).touch()
            decrypted_path = destination / "decrypted.aa"
            try:
                self.run_tool(
                    [
                        AEA,
                        "decrypt",
                        "-i",
                        str(archive_path),
                        "-o",
                        str(decrypted_path),
                        "-key-value",
                        f"base64:{key}",
                    ],
                    f"aea decrypt could not decrypt {archive_path}",
                )
                self.unpack(decrypted_path, destination)
            except ProcessorError:
                # A partial unpack is not kept in the cache; the archive stays for a retry.
                shutil.rmtree(destination / "unpacked", ignore_errors=True)
                shutil.rmtree(destination / "empty", ignore_errors=True)
                raise
            finally:
                decrypted_path.unlink(missing_ok=True)
            # Sorted, so a second image would be reported the same way each run.
            images = sorted((destination / "unpacked").glob(IMAGE_GLOB))
            nested = sorted((destination / "unpacked").glob(NESTED_IMAGE_GLOB))
            if len(images) != 1:
                # Unusable, so it is not kept in the cache; the archive stays for a retry.
                shutil.rmtree(destination / "unpacked", ignore_errors=True)
            if not images and nested:
                raise ProcessorError(
                    f"{archive_path} holds {nested[0].name}, an unsigned image with the runtime "
                    "image inside, as 18.x-era runtimes do; only the layout measured for 27.x "
                    f"runtimes, {IMAGE_GLOB}, is supported."
                )
            if len(images) != 1:
                found = ", ".join(image.name for image in images) or "none"
                raise ProcessorError(
                    f"{archive_path} should hold one {IMAGE_GLOB}, but has {found}."
                )
            image_path = images[0]
            record = {"identity": identity, "image": str(image_path.relative_to(destination))}
            try:
                record_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
            except OSError as record_error:
                # As when the volume fills: neither the unpack nor half a record is kept.
                record_path.unlink(missing_ok=True)
                shutil.rmtree(destination / "unpacked", ignore_errors=True)
                raise ProcessorError(f"Cannot write {record_path}: {record_error}") from (
                    record_error
                )
        else:
            self.output(f"Reusing the image unpacked from this {archive_path.name}", 2)
        assert image_path is not None
        try:
            self.run_tool(
                [CODESIGN, "--verify", f"-R={requirement}", str(image_path)],
                f"{image_path.name} does not satisfy the requirement '{requirement}'",
            )
        except ProcessorError:
            # The next run unpacks the archive again rather than reusing this image, which is
            # deleted now so a stopped schedule does not keep gigabytes of it.
            record_path.unlink(missing_ok=True)
            shutil.rmtree(destination / "unpacked", ignore_errors=True)
            raise
        copy_path = str(self.env.get("image_copy_path") or "")
        if copy_path:
            Path(copy_path).parent.mkdir(parents=True, exist_ok=True)
            Path(copy_path).unlink(missing_ok=True)
            # cp -c clones; on a volume without clones it fails and a plain copy is made.
            clone = subprocess.run([CP, "-c", str(image_path), copy_path], capture_output=True)
            if clone.returncode != 0:
                try:
                    shutil.copyfile(image_path, copy_path)
                except OSError as copy_error:
                    # A partial copy, as when the volume fills, is not left in the package root.
                    Path(copy_path).unlink(missing_ok=True)
                    raise ProcessorError(
                        f"Cannot copy {image_path.name} to {copy_path}: {copy_error}"
                    ) from copy_error
            self.output(f"Put the image at {copy_path}", 2)
        self.env["runtime_image_path"] = str(image_path)
        self.env["runtime_image_name"] = image_path.name
        self.env["unpack_changed"] = unpack_changed
        self.output(f"{image_path} satisfies '{requirement}'")

    def unpack(self, decrypted_path: Path, destination: Path) -> None:
        """aa patch from an empty source, as MobileAsset does; aa extract if aa patch refuses."""
        empty_source = destination / "empty"
        unpacked = destination / "unpacked"
        empty_source.mkdir()
        unpacked.mkdir()
        patch = subprocess.run(
            [
                AA,
                "patch",
                "-i",
                str(decrypted_path),
                "-src",
                str(empty_source),
                "-dst",
                str(unpacked),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if patch.returncode != 0:
            self.output(
                f"aa patch refused the archive ({patch.stderr.strip()}); using aa extract", 2
            )
            shutil.rmtree(unpacked)
            unpacked.mkdir()
            self.run_tool(
                [AA, "extract", "-i", str(decrypted_path), "-d", str(unpacked)],
                f"aa could not unpack {decrypted_path}",
            )
        empty_source.rmdir()

    def run_tool(self, command: List[str], failure: str) -> None:
        """Runs command, and stops the run with failure and the tool's own error when it fails."""
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout).strip()
            raise ProcessorError(f"{failure}: {detail} (exit {completed.returncode})")


if __name__ == "__main__":
    PROCESSOR = AppleSimulatorRuntimeUnpacker()
    PROCESSOR.execute_shell()
