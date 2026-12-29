"""AppleSimulatorRuntimeProvider against a trimmed copy of Xcode's runtime index from 2026-12-23
and real Pallas answers for three of its builds, served by the fake curl."""

import base64
import calendar
import copy
import json
import plistlib
import subprocess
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
    FIXTURES_DIR,
    REPO_ROOT,
    add_route,
    load_processor,
    logged_requests,
    run_processor,
    start_fake_curl,
)

PROCESSOR = load_processor("SharedProcessors/AppleSimulatorRuntimeProvider.py")
FIXTURES = FIXTURES_DIR / "apple_simulator_runtime_provider"
INDEX_PATH = FIXTURES / "index2.dvtdownloadableindex"
INDEX: Dict[str, Any] = plistlib.loads(INDEX_PATH.read_bytes())
INDEX_URL = "https://devimages-cdn.apple.com/downloads/xcode/simulators/index2.dvtdownloadableindex"
PALLAS_URL = "https://gdmf.apple.com/v2/assets"
OPENSSL = "/usr/bin/openssl"
# The fixtures' Pallas certificate is valid from 2026-11-04 to 2027-11-30; check it on the day the
# fixtures were saved, so the tests keep passing after it expires.
FIXTURE_TIME = calendar.timegm((2026, 12, 23, 0, 0, 0))
# The processor module's globals, where the tests swap the root and the verification time.
PROCESSOR_GLOBALS = PROCESSOR.main.__globals__
# Extensions openssl x509 -req gives the test root and leaf; LibreSSL's openssl.cnf has none.
TEST_EXTENSIONS = """[ca]
basicConstraints = critical, CA:true
keyUsage = critical, keyCertSign, cRLSign
[leaf]
basicConstraints = critical, CA:false
keyUsage = critical, digitalSignature
"""


def pallas_assets(build: str) -> Dict[str, Any]:
    """The first asset in the fixture Pallas answer for build."""
    payload_segment = (FIXTURES / f"pallas-{build}.jwt").read_text(encoding="utf-8").split(".")[1]
    payload = json.loads(
        base64.urlsafe_b64decode(payload_segment + "=" * (-len(payload_segment) % 4))
    )
    return payload["Assets"][0]


def jwt_segment(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def openssl(*arguments: str, data: bytes = b"") -> bytes:
    return subprocess.run([OPENSSL, *arguments], input=data, capture_output=True, check=True).stdout


def der_base64(pem_path: Path) -> str:
    """A PEM certificate as x5c lists it: base64 DER."""
    return base64.b64encode(openssl("x509", "-outform", "DER", "-in", str(pem_path))).decode()


def make_test_ca(work_path: Path) -> None:
    """A P-256 test root (root.pem) and a leaf it issued (leaf.pem, leaf.key), as Pallas's chain
    is shaped, minus the intermediate."""
    (work_path / "extensions.cnf").write_text(TEST_EXTENSIONS)
    for name, subject in (("root", "/CN=Test Root"), ("leaf", "/CN=Test Pallas")):
        key = work_path / f"{name}.key"
        openssl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(key))
        csr = work_path / f"{name}.csr"
        openssl("req", "-new", "-key", str(key), "-subj", subject, "-out", str(csr))
        # The root signs itself; the leaf is signed by the root, as serial 2.
        signer = ["-signkey", str(key), "-extensions", "ca"]
        if name == "leaf":
            signer = ["-CA", str(work_path / "root.pem"), "-CAkey", str(work_path / "root.key")]
            signer.extend(["-set_serial", "2", "-extensions", "leaf"])
        x509_cmd = ["x509", "-req", "-in", str(csr), "-days", "3650", "-sha256", *signer]
        x509_cmd.extend(["-extfile", str(work_path / "extensions.cnf")])
        openssl(*x509_cmd, "-out", str(work_path / f"{name}.pem"))


def sign_token(work_path: Path, payload: Dict[str, Any], raw_signature: bool = False) -> str:
    """payload as a Pallas answer signed by the test leaf. With raw_signature, the signature is
    r and s as JWS defines ES256, rather than the DER SEQUENCE Pallas sends."""
    header = {"alg": "ES256", "x5c": [der_base64(work_path / "leaf.pem")]}
    signed_text = f"{jwt_segment(json.dumps(header).encode())}."
    signed_text += jwt_segment(json.dumps(payload).encode())
    leaf_key = str(work_path / "leaf.key")
    signature = openssl("dgst", "-sha256", "-sign", leaf_key, data=signed_text.encode())
    if raw_signature:
        # The DER SEQUENCE's two INTEGERs, each padded or trimmed to 32 bytes.
        integers: List[bytes] = []
        position = 2
        while position < len(signature):
            start = position + 2
            end = start + signature[position + 1]
            integers.append(signature[start:end][-32:].rjust(32, b"\0"))
            position = end
        signature = b"".join(integers)
    return f"{signed_text}.{jwt_segment(signature)}"


class SimulatorRuntimeProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = start_fake_curl(self)
        add_route(self.fake, INDEX_URL, INDEX_PATH)
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.temp_path = Path(temp_dir.name)
        time_patch = mock.patch.dict(PROCESSOR_GLOBALS, {"VERIFY_AT": FIXTURE_TIME})
        time_patch.start()
        self.addCleanup(time_patch.stop)

    def use_test_ca(self) -> None:
        """Makes the test root the only trusted one, for answers sign_token signs."""
        make_test_ca(self.temp_path)
        root_patch = mock.patch.dict(
            PROCESSOR_GLOBALS, {"APPLE_ROOT_CA_G3": self.temp_path / "root.pem", "VERIFY_AT": None}
        )
        root_patch.start()
        self.addCleanup(root_patch.stop)

    def route_token(self, token: str) -> None:
        token_path = self.temp_path / "token.jwt"
        token_path.write_text(token, encoding="utf-8")
        add_route(self.fake, PALLAS_URL, token_path)

    def run_default(self) -> Dict[str, Any]:
        return run_processor(PROCESSOR, {"CURL_PATH": self.fake.curl_path, "verbose": 0})

    def run_provider(self, pallas_build: str, **inputs: Any) -> Dict[str, Any]:
        add_route(self.fake, PALLAS_URL, FIXTURES / f"pallas-{pallas_build}.jwt")
        env = {"CURL_PATH": self.fake.curl_path, "verbose": 0}
        return run_processor(PROCESSOR, {**env, **inputs})

    def route_index(self, index: Dict[str, Any]) -> str:
        """Serve a changed copy of the index at its own URL, and return that URL."""
        index_path = self.temp_path / "changed.dvtdownloadableindex"
        index_path.write_bytes(plistlib.dumps(index, fmt=plistlib.PlistFormat.FMT_BINARY))
        index_url = "https://example.com/changed.dvtdownloadableindex"
        add_route(self.fake, index_url, index_path)
        return index_url

    def pallas_request(self) -> Dict[str, Any]:
        posts = [request for request in logged_requests(self.fake) if request["url"] == PALLAS_URL]
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["method"], "POST")
        self.assertIn("Content-Type: application/json", posts[0]["headers"])
        return json.loads(posts[0]["data"])

    def test_newest_ios_runtime(self) -> None:
        env = self.run_provider("24C64")
        asset = pallas_assets("24C64")
        self.assertEqual(
            (env["version"], env["build"], env["runtime_name"], env["filename"]),
            ("27.3", "24C64", "iOS 27.3 Simulator Runtime", "iOS_27.3_24C64.aar"),
        )
        self.assertEqual(env["url"], asset["__BaseURL"] + asset["__RelativePath"])
        self.assertTrue(env["url"].endswith(".aar"))
        self.assertEqual(env["sha256"], base64.b64decode(asset["_Measurement-SHA256"]).hex())
        self.assertEqual(env["sha1"], base64.b64decode(asset["_Measurement"]).hex())
        self.assertEqual(len(env["sha256"]), 64)
        self.assertEqual(env["download_size"], asset["_DownloadSize"])
        self.assertEqual(env["archive_decryption_key"], asset["ArchiveDecryptionKey"])
        self.assertEqual(env["architectures"], "arm64")
        self.assertEqual(
            self.pallas_request(),
            {
                "ClientVersion": 2,
                "AssetAudience": "02d8e57e-dd1c-4090-aa50-b4ed2aef0062",
                "AssetType": "com.apple.MobileAsset.iOSSimulatorRuntime",
                "RequestedBuild": "24C64",
            },
        )

    def test_tvos_uses_pallas_apple_tvos_asset_type(self) -> None:
        env = self.run_provider("24K310", platform="tvOS")
        self.assertEqual((env["build"], env["filename"]), ("24K310", "tvOS_27.3_24K310.aar"))
        self.assertEqual(
            self.pallas_request()["AssetType"], "com.apple.MobileAsset.appleTVOSSimulatorRuntime"
        )

    def test_build_more_sdks_map_to_wins_a_version_tie(self) -> None:
        # iOS 27.2: 24B91016s serves both 27.2 SDKs, 24B8117 only the device SDK 24B8118, and
        # 24B114 is the Release Candidate.
        env = self.run_provider("24B91016s", version="27.2")
        self.assertEqual(env["build"], "24B91016s")
        # The same with 24B8117 listed after it, so index order alone would pick 24B8117.
        index = copy.deepcopy(INDEX)
        index["downloadables"].sort(
            key=lambda runtime: runtime["simulatorVersion"]["buildUpdate"] == "24B8117"
        )
        env = self.run_provider("24B91016s", version="27.2", index_url=self.route_index(index))
        self.assertEqual(env["build"], "24B91016s")

    def test_version_matches_whole_components(self) -> None:
        with self.assertRaisesRegex(
            ProcessorError, "no iOS runtime from Pallas with version '27.2.1'"
        ):
            self.run_provider("24C64", version="27.2.1")
        with self.assertRaisesRegex(ProcessorError, "version '2'"):
            self.run_provider("24C64", version="2")
        self.assertEqual(self.run_provider("24C64", version="27")["build"], "24C64")

    def test_prereleases_need_include_betas(self) -> None:
        # The beta 2 and a seed build given a higher version than the release.
        index = copy.deepcopy(INDEX)
        for runtime in index["downloadables"]:
            if runtime["simulatorVersion"]["buildUpdate"] == "24C5049d":
                runtime["simulatorVersion"]["version"] = "27.4"
        index_url = self.route_index(index)
        self.assertEqual(self.run_provider("24C64", index_url=index_url)["build"], "24C64")
        with self.assertRaisesRegex(ProcessorError, "lists no .* asset for build 24C5049d"):
            self.run_provider("24C64", index_url=index_url, include_betas="True")
        # Named like a release but listed under sdkToSeedMappings.
        for runtime in index["downloadables"]:
            if runtime["simulatorVersion"]["buildUpdate"] == "24C5049d":
                runtime["name"] = "iOS 27.4 Simulator Runtime"
        self.assertEqual(
            self.run_provider("24C64", index_url=self.route_index(index))["build"], "24C64"
        )

    def test_apple_id_and_package_runtimes_are_skipped(self) -> None:
        # watchOS 10.5 is an Apple ID-gated .dmg, and iOS 15.5 an old .pkg simulator.
        with self.assertRaisesRegex(ProcessorError, "no watchOS runtime"):
            self.run_provider("24C64", platform="watchOS", version="10.5")
        with self.assertRaisesRegex(ProcessorError, "no iOS runtime"):
            self.run_provider("24C64", version="15.5")

    def test_stops_with_processor_error(self) -> None:
        with self.assertRaisesRegex(ProcessorError, "platform must be one of"):
            self.run_provider("24C64", platform="macOS")
        # Pallas answering for another build than the one asked for.
        with self.assertRaisesRegex(ProcessorError, "lists no .* asset for build 24C64"):
            self.run_provider("24K310")
        add_route(self.fake, PALLAS_URL, b"not a token")
        with self.assertRaisesRegex(ProcessorError, "Cannot read Pallas's answer"):
            run_processor(PROCESSOR, {"CURL_PATH": self.fake.curl_path, "verbose": 0})
        add_route(self.fake, INDEX_URL, b"<html>maintenance</html>")
        with self.assertRaisesRegex(ProcessorError, "Cannot read"):
            self.run_provider("24C64")
        add_route(self.fake, INDEX_URL, plistlib.dumps({"downloadables": "none"}))
        with self.assertRaisesRegex(ProcessorError, "has no downloadables list"):
            self.run_provider("24C64")

    def test_asset_without_checksum_or_url(self) -> None:
        self.use_test_ca()
        asset = pallas_assets("24C64")
        for missing, message in (
            ("_Measurement-SHA256", "no usable checksum"),
            ("__BaseURL", "has no __BaseURL"),
        ):
            with self.subTest(missing=missing):
                changed = {key: value for key, value in asset.items() if key != missing}
                self.route_token(sign_token(self.temp_path, {"Assets": [changed]}))
                with self.assertRaisesRegex(ProcessorError, message):
                    self.run_default()

    def test_answer_signed_by_the_trusted_root_is_read(self) -> None:
        self.use_test_ca()
        payload = {"Assets": [pallas_assets("24C64")]}
        for raw_signature in (False, True):
            with self.subTest(raw_signature=raw_signature):
                self.route_token(sign_token(self.temp_path, payload, raw_signature))
                self.assertEqual(self.run_default()["build"], "24C64")

    def test_unsigned_or_changed_answer_stops(self) -> None:
        token = (FIXTURES / "pallas-24C64.jwt").read_text(encoding="utf-8").strip()
        header_segment, payload_segment, signature_segment = token.split(".")
        payload = json.loads(base64.urlsafe_b64decode(payload_segment + "=="))
        payload["Assets"][0]["__BaseURL"] = "https://example.com/"
        changed_payload = jwt_segment(json.dumps(payload).encode())
        header = json.loads(base64.urlsafe_b64decode(header_segment + "=="))
        no_chain = jwt_segment(json.dumps({"alg": "ES256"}).encode())
        hmac_header = jwt_segment(json.dumps({**header, "alg": "HS256"}).encode())
        for case, changed_token, message in (
            ("payload", f"{header_segment}.{changed_payload}.{signature_segment}", "not verify"),
            ("no x5c", f"{no_chain}.{payload_segment}.{signature_segment}", "x5c chain"),
            ("HS256", f"{hmac_header}.{payload_segment}.{signature_segment}", "not ES256"),
            ("expired", token, "does not chain"),
        ):
            with self.subTest(case=case):
                self.route_token(changed_token)
                verify_at = (
                    FIXTURE_TIME if case != "expired" else calendar.timegm((2028, 1, 1, 0, 0, 0))
                )
                with mock.patch.dict(PROCESSOR_GLOBALS, {"VERIFY_AT": verify_at}):
                    with self.assertRaisesRegex(ProcessorError, message):
                        self.run_default()

    def test_chain_to_another_root_stops(self) -> None:
        self.use_test_ca()
        # Apple's real answer, while only the test root is trusted.
        self.route_token((FIXTURES / "pallas-24C64.jwt").read_text(encoding="utf-8"))
        with self.assertRaisesRegex(ProcessorError, "does not chain to Apple Root CA - G3"):
            self.run_default()
        # The test leaf's answer, with only Apple's root trusted.
        PROCESSOR_GLOBALS["APPLE_ROOT_CA_G3"] = REPO_ROOT / "SharedProcessors/AppleRootCA-G3.pem"
        self.route_token(sign_token(self.temp_path, {"Assets": [pallas_assets("24C64")]}))
        with self.assertRaisesRegex(ProcessorError, "does not chain to Apple Root CA - G3"):
            self.run_default()

    def test_der_integer(self) -> None:
        # Tested directly, since a signature's random integers set the top bit only some runs.
        der_integer = PROCESSOR_GLOBALS["der_integer"]
        self.assertEqual(der_integer(b"\0\0\x7f"), b"\x02\x01\x7f")
        self.assertEqual(der_integer(b"\0\x80"), b"\x02\x02\0\x80")
        self.assertEqual(der_integer(b"\0\0"), b"\x02\x01\0")


if __name__ == "__main__":
    unittest.main()
