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

"""See docstring for AppleSimulatorRuntimeProvider class"""

import base64
import binascii
import json
import plistlib
import re
import subprocess
import tempfile
import textwrap
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
from xml.parsers.expat import ExpatError

# pyright: reportMissingImports=false
from autopkglib import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    APLooseVersion,
    ProcessorError,
)
from autopkglib.URLGetter import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    URLGetter,
)

__all__ = ["AppleSimulatorRuntimeProvider"]

# Xcode's list of simulator runtimes, the one Settings > Components reads.
INDEX_URL = "https://devimages-cdn.apple.com/downloads/xcode/simulators/index2.dvtdownloadableindex"
# Apple's asset service, which answers a runtime's build with its download URL, checksums and key.
PALLAS_URL = "https://gdmf.apple.com/v2/assets"
# Pallas signs its answer with a certificate that chains to this root, through Apple System
# Integration CA 4. Downloaded from https://www.apple.com/certificateauthority/; SHA-256:
# 63:34:3A:BF:B8:9A:6A:03:EB:B5:7E:9B:3F:5F:A7:BE:7C:4F:5C:75:6F:30:17:B3:A8:C4:88:C3:65:3E:91:79.
APPLE_ROOT_CA_G3 = Path(__file__).with_name("AppleRootCA-G3.pem")
OPENSSL = "/usr/bin/openssl"
# A problem openssl verify reports, such as "error 20 at 1 depth lookup:...".
VERIFY_ERROR = re.compile(r"^error \d+ at \d+ depth", re.MULTILINE)
# Seconds since the epoch at which certificates are checked; None means now. Tests set it.
VERIFY_AT: Optional[int] = None
# The macOS generic audience, under which Apple publishes simulator runtimes.
ASSET_AUDIENCE = "02d8e57e-dd1c-4090-aa50-b4ed2aef0062"
# platform input: (the index's platform, Pallas's asset type)
PLATFORMS = {
    "iOS": ("com.apple.platform.iphoneos", "com.apple.MobileAsset.iOSSimulatorRuntime"),
    "tvOS": ("com.apple.platform.appletvos", "com.apple.MobileAsset.appleTVOSSimulatorRuntime"),
    "watchOS": ("com.apple.platform.watchos", "com.apple.MobileAsset.watchOSSimulatorRuntime"),
    "visionOS": ("com.apple.platform.xros", "com.apple.MobileAsset.xrOSSimulatorRuntime"),
}
# The index names prerelease runtimes "iOS 27.3 beta 2 Simulator Runtime" and
# "iOS 27.2 Release Candidate Simulator Runtime".
PRERELEASE_NAME = re.compile(r"\b(beta|release candidate)\b", re.IGNORECASE)
# autopkg's %VAR% substitution hands a recipe's <true/> over as "True" and <false/> as "".
TRUE_STRINGS = ("true", "yes", "1", "on")


class AppleSimulatorRuntimeProvider(URLGetter):
    """Finds the newest simulator runtime for a platform in Xcode's runtime index, and asks Apple's
    asset service (Pallas) for its download URL, checksums and decryption key. Pallas's answer is
    trusted only when its signature checks out against Apple Root CA - G3.

    Only runtimes Xcode downloads through MobileAsset are considered: since iOS 18 that is every
    runtime, and Pallas serves them without an Apple ID. Older runtimes that need an Apple ID are
    left out. Prerelease runtimes are skipped unless include_betas is set: the index names them
    beta or Release Candidate, and lists their builds under sdkToSeedMappings.

    The highest version wins. When two release builds share a version, as iOS 27.2's 24B91016s
    and 24B8117 do, the one more SDK builds map to wins: Apple adds a build for new devices whose
    SDK maps to it alone."""

    description = __doc__
    input_variables = {
        "platform": {
            "required": False,
            "default": "iOS",
            "description": f"One of {', '.join(PLATFORMS)}.",
        },
        "version": {
            "required": False,
            "default": "",
            "description": (
                "Only consider runtimes whose version is this or starts with this and a dot, "
                "such as 27 or 27.2. Empty means the newest."
            ),
        },
        "include_betas": {
            "required": False,
            "default": False,
            "description": "Also consider beta and Release Candidate runtimes.",
        },
        "index_url": {
            "required": False,
            "default": INDEX_URL,
            "description": "URL of Xcode's simulator runtime index.",
        },
    }
    output_variables = {
        "url": {"description": "The runtime's encrypted Apple Archive (.aar)."},
        "filename": {"description": "A file name for it, such as iOS_27.3_24C64.aar."},
        "version": {"description": "The runtime's version, such as 27.3."},
        "build": {"description": "The runtime's build, such as 24C64."},
        "runtime_name": {"description": "The index's name, such as iOS 27.3 Simulator Runtime."},
        "sha256": {"description": "SHA-256 of the archive, in hex."},
        "sha1": {"description": "SHA-1 of the archive, in hex."},
        "download_size": {"description": "Size of the archive in bytes."},
        "archive_decryption_key": {"description": "The archive's key, base64, for aea decrypt."},
        "architectures": {"description": "Comma-separated host architectures, such as arm64."},
    }

    def main(self) -> None:
        platform = str(self.env.get("platform") or "iOS")
        if platform not in PLATFORMS:
            raise ProcessorError(f"platform must be one of {', '.join(PLATFORMS)}, not {platform}")
        index_platform, asset_type = PLATFORMS[platform]
        index = self.read_index(str(self.env.get("index_url") or INDEX_URL))
        include_betas = str(self.env.get("include_betas") or "").lower() in TRUE_STRINGS
        seed_builds = {entry.get("buildUpdate") for entry in index.get("sdkToSeedMappings", [])}
        version_prefix = str(self.env.get("version") or "")
        candidates: List[Dict[str, Any]] = []
        for runtime in index.get("downloadables", []):
            build = runtime.get("simulatorVersion", {}).get("buildUpdate", "")
            runtime_version = runtime.get("simulatorVersion", {}).get("version", "")
            if runtime.get("platform") != index_platform or not build or not runtime_version:
                continue
            if runtime.get("downloadMethod") != "mobileAsset":
                continue
            prerelease = bool(PRERELEASE_NAME.search(runtime.get("name", ""))) or (
                build in seed_builds
            )
            if prerelease and not include_betas:
                continue
            if version_prefix and not (
                runtime_version == version_prefix
                or runtime_version.startswith(f"{version_prefix}.")
            ):
                continue
            candidates.append(runtime)
        if not candidates:
            raise ProcessorError(
                f"Xcode's index lists no {platform} runtime from Pallas with version "
                f"'{version_prefix}' (include_betas: {include_betas})."
            )
        # How many SDK builds map to each simulator build.
        sdk_counts: Dict[str, int] = {}
        for mapping in index.get("sdkToSimulatorMappings", []):
            simulator_build = mapping.get("simulatorBuildUpdate", "")
            sdk_counts[simulator_build] = sdk_counts.get(simulator_build, 0) + 1
        # Highest version, then the build more SDK builds map to, then the later index entry.
        ranked = sorted(
            enumerate(candidates),
            key=lambda pair: (
                APLooseVersion(pair[1]["simulatorVersion"]["version"]),
                sdk_counts.get(pair[1]["simulatorVersion"]["buildUpdate"], 0),
                pair[0],
            ),
        )
        winner = ranked[-1][1]
        build = winner["simulatorVersion"]["buildUpdate"]
        runtime_version = winner["simulatorVersion"]["version"]
        asset = self.pallas_asset(asset_type, build)
        try:
            sha256 = base64.b64decode(asset["_Measurement-SHA256"]).hex()
            sha1 = base64.b64decode(asset["_Measurement"]).hex()
        except (KeyError, binascii.Error) as measurement_error:
            raise ProcessorError(
                f"Pallas gave no usable checksum for {build}: {measurement_error}"
            ) from measurement_error
        url = asset["__BaseURL"] + asset["__RelativePath"]
        self.env.update(
            {
                "url": url,
                "filename": f"{platform}_{runtime_version}_{build}.aar",
                "version": runtime_version,
                "build": build,
                "runtime_name": winner.get("name", ""),
                "sha256": sha256,
                "sha1": sha1,
                "download_size": int(asset.get("_DownloadSize", 0)),
                "archive_decryption_key": asset.get("ArchiveDecryptionKey", ""),
                "architectures": ",".join(
                    asset.get("Architectures") or winner.get("architectures") or []
                ),
            }
        )
        self.output(f"{winner.get('name')} ({build}): {url}")

    def read_index(self, index_url: str) -> Dict[str, Any]:
        curl_cmd = self.prepare_curl_cmd()
        curl_cmd.append("--fail")
        self.add_curl_common_opts(curl_cmd)
        curl_cmd.append(index_url)
        index_bytes = self.download_with_curl(curl_cmd, text=False)
        try:
            index = plistlib.loads(index_bytes)
        except (ExpatError, plistlib.InvalidFileException, ValueError) as index_error:
            raise ProcessorError(f"Cannot read {index_url}: {index_error}") from index_error
        if not isinstance(index, dict) or not isinstance(index.get("downloadables"), list):
            raise ProcessorError(f"{index_url} has no downloadables list")
        return index

    def pallas_asset(self, asset_type: str, build: str) -> Dict[str, Any]:
        """The asset Pallas lists for build. Pallas answers with a JSON Web Token whose payload
        holds the Assets list, read only after check_signature accepts the token."""
        request = {
            "ClientVersion": 2,
            "AssetAudience": ASSET_AUDIENCE,
            "AssetType": asset_type,
            "RequestedBuild": build,
        }
        curl_cmd = self.prepare_curl_cmd()
        curl_cmd.append("--fail")
        self.add_curl_common_opts(curl_cmd)
        self.add_curl_headers(curl_cmd, {"Content-Type": "application/json"})
        curl_cmd.extend(["--request", "POST", "--data", json.dumps(request), PALLAS_URL])
        token = str(self.download_with_curl(curl_cmd, text=True)).strip()
        try:
            header_segment, payload_segment, signature_segment = token.split(".")
            header = json.loads(base64url_bytes(header_segment))
            payload = json.loads(base64url_bytes(payload_segment))
            signature = base64url_bytes(signature_segment)
        except ValueError as token_error:
            raise ProcessorError(f"Cannot read Pallas's answer for {build}: {token_error}") from (
                token_error
            )
        self.check_signature(header, f"{header_segment}.{payload_segment}", signature, build)
        # The assets Pallas returned for this exact build.
        assets = [
            entry
            for entry in payload.get("Assets", [])
            if isinstance(entry, dict) and entry.get("Build") == build
        ]
        if not assets:
            raise ProcessorError(f"Pallas lists no {asset_type} asset for build {build}.")
        missing: Set[str] = {"__BaseURL", "__RelativePath"} - set(assets[0])
        if missing:
            raise ProcessorError(f"Pallas's asset for {build} has no {', '.join(sorted(missing))}")
        if len(assets) > 1:
            self.output(f"Pallas lists {len(assets)} assets for {build}; using the first")
        return assets[0]

    def check_signature(
        self, header: Dict[str, Any], signed_text: str, signature: bytes, build: str
    ) -> None:
        """Stops the run unless the token is ES256-signed by the first certificate in its x5c
        chain, and that chain leads to APPLE_ROOT_CA_G3 alone, through /usr/bin/openssl."""
        chain = header.get("x5c")
        if header.get("alg") != "ES256" or not isinstance(chain, list) or not chain:
            raise ProcessorError(f"Pallas's answer for {build} is not ES256 with an x5c chain")
        if len(signature) == 64:
            # JWS sends ES256 as r and s, 32 bytes each; openssl reads a DER SEQUENCE of them.
            integers = [der_integer(signature[:32]), der_integer(signature[32:])]
            body = b"".join(integers)
            signature = bytes([0x30, len(body)]) + body
        with tempfile.TemporaryDirectory() as work_dir:
            work_path = Path(work_dir)
            # Each x5c entry is a base64 DER certificate; openssl reads PEM.
            pems = [
                "-----BEGIN CERTIFICATE-----\n"
                + "\n".join(textwrap.wrap(cert, 64))
                + "\n-----END CERTIFICATE-----\n"
                for cert in map(str, chain)
            ]
            (work_path / "leaf.pem").write_text(pems[0])
            (work_path / "chain.pem").write_text("".join(pems[1:]))
            (work_path / "signed.txt").write_text(signed_text)
            (work_path / "signature.der").write_bytes(signature)
            verify_cmd = [OPENSSL, "verify", "-trusted", str(APPLE_ROOT_CA_G3)]
            if len(pems) > 1:
                verify_cmd.extend(["-untrusted", str(work_path / "chain.pem")])
            if VERIFY_AT is not None:
                verify_cmd.extend(["-attime", str(VERIFY_AT)])
            verify_cmd.append(str(work_path / "leaf.pem"))
            chain_check = subprocess.run(verify_cmd, capture_output=True, text=True, check=False)
            verify_output = (chain_check.stdout + chain_check.stderr).strip()
            # LibreSSL 3.3.6's openssl verify prints "error 20 at 1 depth lookup:unable to get
            # local issuer certificate" for an intermediate no trusted root issued, then still
            # prints OK and exits 0, so any error line fails the check too.
            if (
                chain_check.returncode != 0
                or VERIFY_ERROR.search(verify_output)
                or not chain_check.stdout.strip().endswith(": OK")
            ):
                raise ProcessorError(
                    f"Pallas's certificate for {build} does not chain to Apple Root CA - G3: "
                    f"{verify_output}"
                )
            key_cmd = [OPENSSL, "x509", "-noout", "-pubkey", "-in", str(work_path / "leaf.pem")]
            public_key = subprocess.run(key_cmd, capture_output=True, text=True, check=True).stdout
            (work_path / "key.pem").write_text(public_key)
            signature_cmd = [OPENSSL, "dgst", "-sha256", "-verify", str(work_path / "key.pem")]
            signature_cmd.extend(["-signature", str(work_path / "signature.der")])
            signature_cmd.append(str(work_path / "signed.txt"))
            signature_check = subprocess.run(
                signature_cmd, capture_output=True, text=True, check=False
            )
            if signature_check.returncode != 0:
                raise ProcessorError(f"Pallas's signature for {build} does not verify")
        self.output(f"Pallas's answer for {build} is signed by Apple", verbose_level=2)


def base64url_bytes(segment: str) -> bytes:
    """A JSON Web Token segment: base64url without padding."""
    return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))


def der_integer(value: bytes) -> bytes:
    """value as a DER INTEGER: leading zeros dropped, one added back when the top bit is set."""
    value = value.lstrip(b"\0") or b"\0"
    if value[0] & 0x80:
        value = b"\0" + value
    return bytes([0x02, len(value)]) + value


if __name__ == "__main__":
    PROCESSOR = AppleSimulatorRuntimeProvider()
    PROCESSOR.execute_shell()
