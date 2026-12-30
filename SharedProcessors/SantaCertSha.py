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
"""See docstring for SantaCertSha class"""

import os
import subprocess
from glob import glob
from typing import Any, Dict

# pyright: reportMissingImports=false
from autopkglib import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    ProcessorError,
)
from autopkglib.DmgMounter import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    DmgMounter,
)

__all__ = ["SantaCertSha"]

TRUE_STRINGS = ("true", "yes", "1", "on")


def truthy(value: Any, default: bool = False) -> bool:
    """Recipe plists hand us real bools; execute_shell and env vars hand us strings."""
    if value is None or value == "":
        return default
    if isinstance(value, str):
        return value.strip().lower() in TRUE_STRINGS
    return bool(value)


class SantaCertSha(DmgMounter):
    """Verifies sha256 fingerprint on developer certificate used to sign application bundles.
    Requires santactl to be present & at the default path -
    /usr/local/bin/santactl, and either a bare .app bundle, either in a DMG,
    or an unzipped/packed path - use PkgPayloadUnpacker in a previous step.
    """

    input_variables = {
        "DISABLE_APP_SIGNATURE_VERIFICATION": {
            "required": False,
            "description": (
                "Skip this Processor step altogether. Typically this "
                "would be invoked using AutoPkg's defaults or via '--key' "
                "CLI options at the time of the run, rather than being "
                "defined explicitly within a recipe."
            ),
        },
        "input_path": {
            "required": True,
            "description": (
                "File path to an application bundle (.app). Pkg payloads must be expanded."
                "Can point to a path inside a .dmg, which will be mounted."
            ),
        },
        "expected_certsha": {
            "required": True,
            "description": (
                "Sha identifier of cert used to sign the app, which "
                "would require santactl to be installed."
            ),
        },
    }
    output_variables: Dict[str, Any] = {}

    description = __doc__

    def santactl_check_signature(self, path):
        """
        Runs 'santactl fileinfo' commands on <path>, returns the identifier for
        certificate used to sign the code
        """
        # Index 0 is the leaf (the Developer ID Application certificate); 1 is Apple's Developer
        # ID intermediate, which every Developer ID app shares.
        cmd = ["/usr/local/bin/santactl", "fileinfo", "--cert-index", "0", "--key", "SHA-256", path]
        # santactl prints the bare value and a newline for a single --key.
        try:
            dev_cert_sha = subprocess.check_output(cmd, text=True).strip()
        except (OSError, subprocess.CalledProcessError) as santactl_error:
            raise ProcessorError(
                "santactl fileinfo failed: {}".format(santactl_error)
            ) from santactl_error
        if not dev_cert_sha:
            raise ProcessorError("Encountered error processing fileinfo for path")
        return dev_cert_sha

    def main(self):
        if truthy(self.env.get("DISABLE_APP_SIGNATURE_VERIFICATION")):
            self.output("App dev signature verification disabled for this recipe run.")
            return
        expected_certsha = self.env.get("expected_certsha")
        # Check if we're trying to read something inside a dmg.
        input_path = self.env["input_path"]
        (dmg_path, dmg, dmg_source_path) = self.parsePathForDMG(input_path)
        mounted = False
        try:
            if dmg:
                # Mount dmg and copy path inside.
                mount_point = self.mount(dmg_path)
                mounted = True
                input_path = os.path.join(mount_point, dmg_source_path)
            # process path with glob.glob
            matches = glob(input_path)
            if len(matches) == 0:
                raise ProcessorError("Error processing path '%s' with glob. " % input_path)
            matched_input_path = matches[0]
            if dmg and not inside_mount(matched_input_path, mount_point):
                raise ProcessorError(
                    "'{}' resolves outside the mounted disk image".format(matched_input_path)
                )
            if len(matches) > 1:
                self.output("WARNING: Multiple paths match 'input_path' glob '%s':" % input_path)
                for match in matches:
                    self.output("  - %s" % match)

            if [c for c in "*?[]!" if c in input_path]:
                self.output("Using path '%s'" % matched_input_path)
            file_extension = os.path.splitext(matched_input_path)[1]
            if file_extension == ".app":
                # santactl reads the leaf even when a sealed resource is damaged, so the signature
                # itself is checked first.
                verify_cmd = ["/usr/bin/codesign", "--verify", "--deep", "--strict"]
                verify_cmd.append(matched_input_path)
                try:
                    subprocess.check_output(verify_cmd, stderr=subprocess.STDOUT, text=True)
                except (OSError, subprocess.CalledProcessError) as verify_error:
                    detail = getattr(verify_error, "output", "") or str(verify_error)
                    raise ProcessorError(
                        "codesign --verify failed for {}: {}".format(
                            matched_input_path, detail.strip()
                        )
                    ) from verify_error
                sha = self.santactl_check_signature(matched_input_path)
                if sha.lower() != str(expected_certsha).strip().lower():
                    raise ProcessorError("Mismatch in found cert sha256, new hash is %s" % sha)
                else:
                    self.output("Sha's match")
            else:
                raise ProcessorError("Unsupported path, expects .app bundle")

        finally:
            # Unmounting an image that never mounted would replace the mount error with its own.
            if mounted:
                self.unmount(dmg_path)


def inside_mount(path: str, mount_point: str) -> bool:
    """Whether path, with symlinks resolved, is mount_point or under it. A disk image can hold
    a symlink to a file on the Mac running AutoPkg, which would otherwise be read instead."""
    real_path = os.path.realpath(path)
    real_mount = os.path.realpath(mount_point)
    return os.path.commonpath([real_mount, real_path]) == real_mount


if __name__ == "__main__":
    PROCESSOR = SantaCertSha()
    PROCESSOR.execute_shell()
