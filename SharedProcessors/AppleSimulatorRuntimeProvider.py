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
import fcntl
import json
import plistlib
import re
import subprocess
import tempfile
import textwrap
import urllib.parse
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Set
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
# Pallas's signing certificate and its issuer, in RFC 2253 form. Apple Root CA - G3 also issues
# certificates to third parties, such as Apple Worldwide Developer Relations G6's Swift package
# signing ones, so a chain to it alone proves too little.
PALLAS_SIGNER = "CN=Pallas ECDH SIGN PROD,O=Apple Inc.,C=US"
PALLAS_ISSUER = (
    "CN=Apple System Integration CA 4,OU=Apple Certification Authority,O=Apple Inc.,C=US"
)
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
# A runtime's version and build as Apple writes them, such as 27.3 and 24C64 or 24B91016s. On
# 2026-12-29 every version in the index had two or three parts (437 and 14).
VERSION_FORMAT = re.compile(r"\d+(?:\.\d+){1,2}")
BUILD_FORMAT = re.compile(r"\d+[A-Z]\d+[a-z]?")
# The architectures Munki's supported_architectures takes.
HOST_ARCHITECTURES = {"arm64", "x86_64"}
# In the recipe cache: the number package_version gave each build, by platform and version.
NUMBERS_NAME = "package-versions.json"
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
        "RECIPE_CACHE_DIR": {
            "required": False,
            "description": (
                f"Where {NUMBERS_NAME} keeps the number package_version gave each build. AutoPkg "
                "sets it; without it, numbers come from the index alone."
            ),
        },
    }
    output_variables = {
        "url": {"description": "The runtime's encrypted Apple Archive (.aar)."},
        "filename": {"description": "A file name for it, such as iOS_27.3_24C64.aar."},
        "version": {"description": "The runtime's version, such as 27.3."},
        "build": {"description": "The runtime's build, such as 24C64."},
        "runtime_name": {"description": "The index's name, such as iOS 27.3 Simulator Runtime."},
        "package_version": {
            "description": (
                "A version for packages and Munki that tells builds of one version apart: the "
                "version padded to three parts, then which of the index's builds of that version "
                "this is, counting each build once from 1 in the order the provider chooses by: "
                "prereleases by last place in the index, then releases by SDK count and last "
                "place, so its choice is the highest. "
                "iOS 27.2's "
                "eight builds are 27.2.0.1 to 27.2.0.8; its releases 24B8117 and 24B91016s are "
                "27.2.0.7 and 27.2.0.8."
            )
        },
        "sha256": {"description": "SHA-256 of the archive, in hex."},
        "sha1": {"description": "SHA-1 of the archive, in hex."},
        "download_size": {"description": "Size of the archive in bytes."},
        "archive_decryption_key": {"description": "The archive's key, base64, for aea decrypt."},
        "architectures": {
            "description": "Comma-separated host architectures from Pallas, such as arm64."
        },
        "additional_pkginfo": {
            "description": (
                "supported_architectures from Pallas, for MunkiPkginfoMerger; empty when Pallas "
                "gives none, as for 18.x runtimes."
            )
        },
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
            # A three-part version matches either spelling, such as 27.3.0 matching 27.3.
            if version_prefix and not (
                runtime_version == version_prefix
                or runtime_version.startswith(f"{version_prefix}.")
                or (
                    version_prefix.count(".") == 2
                    and three_parts(runtime_version) == version_prefix
                )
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
        # The highest version, in three parts, so 27.3 and 27.3.0 are one version.
        three_part_version = three_parts(
            max(
                (runtime["simulatorVersion"]["version"] for runtime in candidates),
                key=APLooseVersion,
            )
        )
        # Every build of that version, also prereleases include_betas leaves out, so its number
        # never changes with include_betas: its last place in the index, and whether any of its
        # entries is a release.
        last_place: Dict[str, int] = {}
        release_builds: Set[str] = set()
        for place, runtime in enumerate(index.get("downloadables", [])):
            simulator_version = runtime.get("simulatorVersion", {})
            listed_build = simulator_version.get("buildUpdate")
            if (
                runtime.get("platform") != index_platform
                or runtime.get("downloadMethod") != "mobileAsset"
                or three_parts(str(simulator_version.get("version"))) != three_part_version
                or not listed_build
            ):
                continue
            last_place[listed_build] = place
            if not PRERELEASE_NAME.search(runtime.get("name", "")) and (
                listed_build not in seed_builds
            ):
                release_builds.add(listed_build)
        # One order for choosing and for package_version, oldest first: prereleases by their last
        # place in the index (the index can list an RC after its release, as iOS 26.2 lists 23C52
        # after 23C54, and a build twice), then releases by how many SDK builds map to them, then
        # their last place. The chosen build is the last that include_betas allows.
        ordered_builds = sorted(
            last_place,
            key=lambda listed_build: (
                listed_build in release_builds,
                sdk_counts.get(listed_build, 0) if listed_build in release_builds else 0,
                last_place[listed_build],
            ),
        )
        allowed_builds = {
            runtime["simulatorVersion"]["buildUpdate"]
            for runtime in candidates
            if three_parts(runtime["simulatorVersion"]["version"]) == three_part_version
        }
        build = [listed_build for listed_build in ordered_builds if listed_build in allowed_builds][
            -1
        ]
        # Its last entry, and for a release its last release entry if one is a candidate, for the
        # name Munki shows.
        build_entries = [
            runtime for runtime in candidates if runtime["simulatorVersion"]["buildUpdate"] == build
        ]
        release_entries = [
            runtime
            for runtime in build_entries
            if not PRERELEASE_NAME.search(runtime.get("name", ""))
        ]
        winner = (
            release_entries if build in release_builds and release_entries else build_entries
        )[-1]
        runtime_version = winner["simulatorVersion"]["version"]
        sequence = ordered_builds.index(build) + 1
        # Both go into file names and the package's root scripts, so anything else stops the run.
        if not VERSION_FORMAT.fullmatch(runtime_version) or not BUILD_FORMAT.fullmatch(build):
            raise ProcessorError(
                f"Xcode's index gives an unexpected version {runtime_version!r} or build {build!r}"
            )
        asset = self.pallas_asset(asset_type, build)
        # The index is not signed and Pallas's answer is, so a version they differ on stops the run.
        # Every asset Pallas listed on 2026-12-29, iOS 18.0 to 27.x, had SimulatorVersion.
        signed_version = asset.get("SimulatorVersion")
        # Compared in three parts, as the index's spellings are, so 27.3 equals 27.3.0.
        if not isinstance(signed_version, str) or three_parts(signed_version) != three_parts(
            runtime_version
        ):
            raise ProcessorError(
                f"Xcode's index gives version {runtime_version} for {build}, but Pallas's signed "
                f"answer gives {signed_version}"
            )
        try:
            sha256_bytes = base64.b64decode(asset["_Measurement-SHA256"], validate=True)
            sha1_bytes = base64.b64decode(asset["_Measurement"], validate=True)
        except (KeyError, TypeError, binascii.Error) as measurement_error:
            raise ProcessorError(
                f"Pallas gave no usable checksum for {build}: {measurement_error}"
            ) from measurement_error
        # An empty digest would make SHA256Checksum compute a hash and compare it with nothing.
        if len(sha256_bytes) != 32 or len(sha1_bytes) != 20:
            raise ProcessorError(
                f"Pallas gave a {len(sha256_bytes)}-byte SHA-256 and a {len(sha1_bytes)}-byte "
                f"SHA-1 for {build}, not 32 and 20"
            )
        sha256 = sha256_bytes.hex()
        sha1 = sha1_bytes.hex()
        base_url, relative_path = asset["__BaseURL"], asset["__RelativePath"]
        if not isinstance(base_url, str) or not isinstance(relative_path, str):
            raise ProcessorError(f"Pallas gives no URL as text for {build}")
        url = base_url + relative_path
        try:
            url_host = urllib.parse.urlsplit(url).hostname
        except ValueError:
            url_host = None
        if not url_host or not url.startswith("https://"):
            raise ProcessorError(f"Pallas gives {url!r} for {build}, not an https URL")
        download_size = asset.get("_DownloadSize", 0)
        # bool is an int to Python, and a size is a whole number of bytes.
        if (
            not isinstance(download_size, int)
            or isinstance(download_size, bool)
            or (download_size < 0)
        ):
            raise ProcessorError(f"Pallas gives no usable size for {build}: {download_size!r}")
        # Only from the signed asset, as Munki gates the install on it. Pallas gives none for
        # 18.x runtimes, nor does the index, so those get no supported_architectures.
        architectures = asset.get("Architectures", [])
        if not isinstance(architectures, list) or not all(
            isinstance(architecture, str) and architecture in HOST_ARCHITECTURES
            for architecture in architectures
        ):
            raise ProcessorError(
                f"Pallas gives architectures {architectures!r} for {build}, not a list of "
                f"{' and '.join(sorted(HOST_ARCHITECTURES))}"
            )
        cache_dir = str(self.env.get("RECIPE_CACHE_DIR") or "")
        if cache_dir:
            sequence = self.kept_number(
                Path(cache_dir) / NUMBERS_NAME, f"{platform} {three_part_version}", build, sequence
            )
        self.env.update(
            {
                "url": url,
                "package_version": f"{three_part_version}.{sequence}",
                "filename": f"{platform}_{runtime_version}_{build}.aar",
                "version": runtime_version,
                "build": build,
                "runtime_name": winner.get("name", ""),
                "sha256": sha256,
                "sha1": sha1,
                "download_size": download_size,
                "archive_decryption_key": asset.get("ArchiveDecryptionKey", ""),
                "architectures": ",".join(architectures),
                "additional_pkginfo": (
                    {"supported_architectures": architectures} if architectures else {}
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
        if not isinstance(header, dict) or not isinstance(payload, dict):
            raise ProcessorError(f"Cannot read Pallas's answer for {build}: not JSON objects")
        self.check_signature(header, f"{header_segment}.{payload_segment}", signature, build)
        # The assets Pallas returned for this exact build.
        listed = payload.get("Assets")
        assets = [
            entry
            for entry in (listed if isinstance(listed, list) else [])
            if isinstance(entry, dict)
            and entry.get("Build") == build
            and entry.get("AssetType") == asset_type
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
        chain, that chain leads to APPLE_ROOT_CA_G3 alone, and that certificate is PALLAS_SIGNER
        issued by PALLAS_ISSUER, through /usr/bin/openssl."""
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
            names_cmd = [OPENSSL, "x509", "-noout", "-subject", "-issuer", "-nameopt", "RFC2253"]
            names_cmd.extend(["-in", str(work_path / "leaf.pem")])
            names = subprocess.run(names_cmd, capture_output=True, text=True, check=True).stdout
            leaf_names = certificate_names(names)
            if (leaf_names.get("subject"), leaf_names.get("issuer")) != (
                name_parts(PALLAS_SIGNER),
                name_parts(PALLAS_ISSUER),
            ):
                raise ProcessorError(
                    f"Pallas's answer for {build} is signed by {names.strip()!r}, not by Apple's "
                    "Pallas certificate"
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

    def kept_number(self, numbers_path: Path, version_key: str, build: str, sequence: int) -> int:
        """The number build keeps across runs, so a change to the index (an SDK mapping that makes
        another release win, a build removed) never gives a different build a number Munki
        already has. A build seen for the first time, or a winner that is no longer the highest
        numbered, gets one higher than any so far, and never less than sequence."""
        # Locked from the read to the rename, so two runs at once, such as a scheduled run and a
        # --check, never give two builds one number or drop each other's.
        try:
            lock_file = open(numbers_path.with_name(f"{NUMBERS_NAME}.lock"), "a", encoding="utf-8")
        except OSError as lock_error:
            raise ProcessorError(f"Cannot lock {numbers_path}: {lock_error}") from lock_error
        with lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            try:
                numbers = (
                    json.loads(numbers_path.read_text(encoding="utf-8"))
                    if numbers_path.exists()
                    else {}
                )
            except (OSError, ValueError) as numbers_error:
                raise ProcessorError(
                    f"Cannot read {numbers_path}: {numbers_error}"
                ) from numbers_error
            given = numbers.setdefault(version_key, {}) if isinstance(numbers, dict) else None
            # bool is an int to Python; numbers start at 1.
            if not isinstance(given, dict) or not all(
                isinstance(number, int) and not isinstance(number, bool) and number > 0
                for number in given.values()
            ):
                raise ProcessorError(
                    f"{numbers_path} is not a map of platform and version to build numbers"
                )
            highest = max(given.values(), default=0)
            number = given.get(build)
            if number is None or number < highest:
                number = max(sequence, highest + 1)
                given[build] = number
                # Written whole to a file of its own and then renamed, so a stopped run never
                # leaves half a file.
                partial_path: Optional[Path] = None
                try:
                    with tempfile.NamedTemporaryFile(
                        "w",
                        dir=numbers_path.parent,
                        prefix=f"{NUMBERS_NAME}.",
                        delete=False,
                        encoding="utf-8",
                    ) as partial_file:
                        partial_path = Path(partial_file.name)
                        partial_file.write(json.dumps(numbers, indent=2) + "\n")
                    partial_path.replace(numbers_path)
                except OSError as write_error:
                    if partial_path is not None:
                        partial_path.unlink(missing_ok=True)
                    raise ProcessorError(
                        f"Cannot write {numbers_path}: {write_error}"
                    ) from write_error
        return number


def certificate_names(openssl_output: str) -> Dict[str, FrozenSet[str]]:
    """subject and issuer from openssl x509 -subject -issuer -nameopt RFC2253, each as the set
    of its parts. LibreSSL prints "subject= C=US,O=Apple Inc.,CN=...", OpenSSL
    "subject=CN=...,O=Apple Inc.,C=US", so the order of the parts is not compared."""
    names: Dict[str, FrozenSet[str]] = {}
    for line in openssl_output.splitlines():
        label, _, name = line.partition("=")
        names[label.strip()] = name_parts(name)
    return names


def name_parts(name: str) -> FrozenSet[str]:
    """The parts of an RFC 2253 name, split at commas that are not escaped."""
    return frozenset(part.strip() for part in re.split(r"(?<!\\),", name.strip()) if part)


def three_parts(version: str) -> str:
    """version padded to three parts, such as 27.3.0; VERSION_FORMAT allows no more."""
    version_parts = version.split(".")
    return ".".join(version_parts + ["0"] * (3 - len(version_parts)))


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
