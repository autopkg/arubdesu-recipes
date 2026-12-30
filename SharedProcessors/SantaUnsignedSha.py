#!/usr/local/autopkg/python
# -*- coding: utf-8 -*-
#
# Copyright 2016 Allister Banks, mostly stolen from Hannes Juutilainen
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
"""See docstring for SantaUnsignedSha class"""

import hashlib
import os
from pathlib import Path
from stat import S_IXGRP, S_IXOTH, S_IXUSR
from typing import Dict, List

# pyright: reportMissingImports=false
from autopkglib import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    ProcessorError,
)
from autopkglib.DmgMounter import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    DmgMounter,
)

__all__ = ["SantaUnsignedSha"]


class SantaUnsignedSha(DmgMounter):
    """Hashes binaries with SHA-256 and outputs one Santa BINARY ALLOWLIST rule for each, in the
    keys Santa's static rules, rule imports and sync servers read: identifier, policy and
    rule_type. A path can point inside a .dmg, which is mounted once and always unmounted. Each
    binary must be executable and not empty. Pkg payloads must be expanded first."""

    input_variables = {
        "input_paths": {
            "required": True,
            "description": "Paths to the binaries to hash, as a list. A path can point inside "
            "a .dmg.",
        },
    }
    output_variables = {
        "santa_rules": {
            "description": "A list of dictionaries, one per input path in order: identifier "
            "(the SHA-256), policy ALLOWLIST and rule_type BINARY.",
        },
    }

    description = __doc__

    def main(self) -> None:
        input_paths = self.env["input_paths"]
        if not isinstance(input_paths, list) or not input_paths:
            raise ProcessorError("input_paths must be a list of one or more paths")
        mounted: List[str] = []
        rules: List[Dict[str, str]] = []
        try:
            for input_path in input_paths:
                dmg_path, dmg, dmg_source_path = self.parsePathForDMG(input_path)
                binary = Path(input_path)
                if dmg:
                    if dmg_path not in mounted:
                        self.mount(dmg_path)
                        mounted.append(dmg_path)
                    binary = Path(self.mounts[dmg_path]) / dmg_source_path
                    if not inside_mount(str(binary), self.mounts[dmg_path]):
                        raise ProcessorError(
                            f"{input_path} resolves outside the mounted disk image"
                        )
                sha = binary_sha(binary)
                self.output(f"{input_path}: {sha}")
                rules.append({"identifier": sha, "policy": "ALLOWLIST", "rule_type": "BINARY"})
        finally:
            for dmg_path in mounted:
                self.unmount(dmg_path)
        self.env["santa_rules"] = rules


def inside_mount(path: str, mount_point: str) -> bool:
    """Whether path, with symlinks resolved, is mount_point or under it. A disk image can hold
    a symlink to a file on the Mac running AutoPkg, which would otherwise be read instead."""
    real_path = os.path.realpath(path)
    real_mount = os.path.realpath(mount_point)
    return os.path.commonpath([real_mount, real_path]) == real_mount


def binary_sha(binary: Path) -> str:
    """SHA-256 of an executable, non-empty file."""
    try:
        status = binary.stat()
        if status.st_size == 0 or not status.st_mode & (S_IXUSR | S_IXGRP | S_IXOTH):
            raise ProcessorError(f"{binary} is empty or not executable")
        with binary.open("rb") as binary_file:
            return hashlib.file_digest(binary_file, "sha256").hexdigest()
    except OSError as error:
        raise ProcessorError(f"Cannot hash {binary}: {error}") from error


if __name__ == "__main__":
    PROCESSOR = SantaUnsignedSha()
    PROCESSOR.execute_shell()
