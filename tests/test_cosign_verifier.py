"""CosignVerifier with cosign replaced by a stub binary that records its argv, and the bundle and
checksums manifest served by the fake curl."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Tuple
from unittest import mock

# pyright: reportMissingImports=false
from autopkglib import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    ProcessorError,
)

from tests.support import (
    FIXTURES_DIR,
    add_route,
    load_processor,
    requested_urls,
    run_processor,
    run_standalone,
    start_fake_curl,
    stub_invocations,
    write_stub_binary,
)

PROCESSOR_PATH = "SharedProcessors/CosignVerifier.py"
PROCESSOR_CLASS = load_processor(PROCESSOR_PATH)
FIXTURE_DIR = FIXTURES_DIR / "cosign_verifier"
ARTIFACT_FIXTURE = FIXTURE_DIR / "artifact.bin"
BUNDLE_FIXTURE = FIXTURE_DIR / "artifact.bin.sigstore.json"
CHECKSUMS_FIXTURE = FIXTURE_DIR / "checksums.txt"
SHA512_FIXTURE = FIXTURE_DIR / "checksums-sha512.txt"
RELEASE_URL = "https://github.com/example-org/example-tool/releases/download/v1.2.3"
ASSET_NAME = "example-tool_1.2.3_darwin_arm64.tar.gz"
ARTIFACT_URL = f"{RELEASE_URL}/{ASSET_NAME}"
CHECKSUMS_URL = f"{RELEASE_URL}/example-tool_1.2.3_checksums.txt"
IDENTITY = (
    "https://github.com/example-org/example-tool/.github/workflows/release.yml@refs/tags/v1.2.3"
)
IDENTITY_REGEXP = r"^https://github\.com/example-org/example-tool/\.github/workflows/release\.yml@"
ISSUER = "https://token.actions.githubusercontent.com"


class CosignVerifierTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = start_fake_curl(self)
        work_dir = Path(tempfile.mkdtemp(prefix="cosign-"))
        self.addCleanup(shutil.rmtree, work_dir, ignore_errors=True)
        self.work_dir = work_dir
        # A copy, because the processor writes the fetched bundle beside the artifact.
        self.artifact = work_dir / ASSET_NAME
        shutil.copyfile(ARTIFACT_FIXTURE, self.artifact)
        self.bundle = work_dir / "local.sigstore.json"
        shutil.copyfile(BUNDLE_FIXTURE, self.bundle)
        self.cosign = write_stub_binary(self, "cosign", stderr="Verified OK\n")
        self.cosign_env: Dict[str, Any] = {
            "CURL_PATH": self.fake.curl_path,
            "artifact_path": str(self.artifact),
            "cosign_path": self.cosign.path,
            "certificate_identity": IDENTITY,
            "certificate_oidc_issuer": ISSUER,
        }

    def verify(self, **inputs: Any) -> Dict[str, Any]:
        env = {**self.cosign_env, **inputs}
        return run_processor(PROCESSOR_CLASS, env)

    def without_cosign(self) -> Dict[str, Any]:
        """Inputs for a computer with no cosign: none on PATH or at either fallback path."""
        empty_path = self.work_dir / "empty-path"
        empty_path.mkdir(exist_ok=True)
        path_patch = mock.patch.dict(os.environ, {"PATH": str(empty_path)})
        path_patch.start()
        self.addCleanup(path_patch.stop)
        absent = [str(self.work_dir / "absent" / "cosign")]
        fallback_patch = mock.patch.dict(
            PROCESSOR_CLASS.main.__globals__, {"COSIGN_FALLBACK_PATHS": absent}
        )
        fallback_patch.start()
        self.addCleanup(fallback_patch.stop)
        # The cosign inputs minus cosign_path, plus what the checksum fallback needs.
        env = {key: value for key, value in self.cosign_env.items() if key != "cosign_path"}
        env.update({"checksums_url": CHECKSUMS_URL, "asset_filename": ASSET_NAME})
        return env

    def test_verifies_with_local_bundle(self) -> None:
        self.verify(bundle_path=str(self.bundle))
        expected_argv = [
            "verify-blob",
            "--bundle",
            str(self.bundle),
            "--certificate-identity",
            IDENTITY,
            "--certificate-oidc-issuer",
            ISSUER,
            str(self.artifact),
        ]
        invocations = stub_invocations(self.cosign)
        self.assertEqual(invocations, [expected_argv])

    def test_identity_regexp_wins_and_extra_args_precede_artifact(self) -> None:
        self.verify(
            bundle_path=str(self.bundle),
            certificate_identity_regexp=IDENTITY_REGEXP,
            extra_cosign_args=["--offline"],
        )
        invocations = stub_invocations(self.cosign)
        argv = invocations[0]
        self.assertEqual(argv[3:5], ["--certificate-identity-regexp", IDENTITY_REGEXP])
        self.assertNotIn("--certificate-identity", argv)
        self.assertEqual(argv[-2:], ["--offline", str(self.artifact)])

    def test_extra_args_string_is_refused_and_none_adds_nothing(self) -> None:
        # autopkg run -k extra_cosign_args=--offline passes a string, not an array.
        with self.assertRaisesRegex(ProcessorError, "extra_cosign_args must be an array"):
            self.verify(bundle_path=str(self.bundle), extra_cosign_args="--offline")
        self.verify(bundle_path=str(self.bundle), extra_cosign_args=None)
        self.assertEqual(stub_invocations(self.cosign)[-1][-1], str(self.artifact))

    def test_fetches_bundle_from_bundle_url(self) -> None:
        bundle_url = f"{ARTIFACT_URL}.sigstore.json"
        add_route(self.fake, bundle_url, BUNDLE_FIXTURE)
        self.verify(bundle_url=bundle_url)
        fetched = Path(f"{self.artifact}.sigstore.json")
        fetched_bytes = fetched.read_bytes()
        fixture_bytes = BUNDLE_FIXTURE.read_bytes()
        self.assertEqual(fetched_bytes, fixture_bytes)
        invocations = stub_invocations(self.cosign)
        self.assertEqual(invocations[0][:3], ["verify-blob", "--bundle", str(fetched)])
        urls = requested_urls(self.fake)
        self.assertEqual(urls, [bundle_url])

    def test_bundle_url_defaults_to_artifact_url(self) -> None:
        add_route(self.fake, f"{ARTIFACT_URL}.sigstore.json", BUNDLE_FIXTURE)
        self.verify(url=ARTIFACT_URL)
        urls = requested_urls(self.fake)
        self.assertEqual(urls, [f"{ARTIFACT_URL}.sigstore.json"])

    def test_pathname_is_the_default_artifact(self) -> None:
        # dict comprehension: cosign_env minus artifact_path, so pathname is the only source
        env = {key: value for key, value in self.cosign_env.items() if key != "artifact_path"}
        run_processor(
            PROCESSOR_CLASS,
            {**env, "pathname": str(self.artifact), "bundle_path": str(self.bundle)},
        )
        invocations = stub_invocations(self.cosign)
        self.assertEqual(invocations[0][-1], str(self.artifact))

    def test_cosign_found_on_path(self) -> None:
        stub_dir = Path(self.cosign.path).parent
        # dict comprehension: cosign_env minus cosign_path, so lookup falls through to PATH
        env = {key: value for key, value in self.cosign_env.items() if key != "cosign_path"}
        with mock.patch.dict(os.environ, {"PATH": str(stub_dir)}):
            run_processor(PROCESSOR_CLASS, {**env, "bundle_path": str(self.bundle)})
        invocations = stub_invocations(self.cosign)
        self.assertEqual(len(invocations), 1)

    def test_cosign_found_at_fallback_path(self) -> None:
        env = self.without_cosign()
        fallback = [str(self.work_dir / "absent" / "cosign"), self.cosign.path]
        with mock.patch.dict(PROCESSOR_CLASS.main.__globals__, {"COSIGN_FALLBACK_PATHS": fallback}):
            run_processor(PROCESSOR_CLASS, {**env, "bundle_path": str(self.bundle)})
        invocations = stub_invocations(self.cosign)
        self.assertEqual(len(invocations), 1)

    def test_cosign_failure_raises_with_its_message(self) -> None:
        # (case, stub stdout, stub stderr, exit code, expected message tail)
        cases: List[Tuple[str, str, str, int, str]] = [
            ("stderr", "", "Error: none of the expected identities matched\n", 1, "Error: none of"),
            ("stdout when stderr is empty", "bad bundle\n", "", 2, "bad bundle"),
        ]
        for case, stdout, stderr, exit_code, expected_tail in cases:
            with self.subTest(case):
                failing = write_stub_binary(self, "cosign", stdout, stderr, exit_code)
                expected = f"cosign verification failed for .*{ASSET_NAME} \\(exit {exit_code}\\): "
                with self.assertRaisesRegex(ProcessorError, expected + expected_tail):
                    self.verify(cosign_path=failing.path, bundle_path=str(self.bundle))

    def test_cosign_that_cannot_run_is_a_processor_error(self) -> None:
        not_executable = self.work_dir / "cosign-not-executable"
        not_executable.write_text("#!/bin/sh\n", encoding="utf-8")
        not_executable.chmod(0o644)
        with self.assertRaisesRegex(ProcessorError, "Running .*cosign-not-executable failed: "):
            self.verify(bundle_path=str(self.bundle), cosign_path=str(not_executable))

    def test_input_errors(self) -> None:
        missing_artifact = str(self.work_dir / "absent.tar.gz")
        no_identity = {"certificate_identity": "", "certificate_identity_regexp": ""}
        # (case, inputs over the cosign defaults, expected message)
        cases: List[Tuple[str, Dict[str, Any], str]] = [
            (
                "artifact missing",
                {"artifact_path": missing_artifact},
                "Artifact to verify does not exist",
            ),
            (
                "no artifact at all",
                {"artifact_path": ""},
                "Artifact to verify does not exist: None",
            ),
            (
                "cosign_path missing",
                {"cosign_path": "/nonexistent/cosign"},
                "cosign_path does not exist",
            ),
            ("no identity", no_identity, "Set certificate_identity or certificate_identity_regexp"),
            ("no issuer", {"certificate_oidc_issuer": ""}, "certificate_oidc_issuer is required"),
            (
                "bundle_path missing",
                {"bundle_path": "/nonexistent/b.json"},
                "bundle_path does not exist",
            ),
            ("no bundle source", {}, "No bundle_path, bundle_url, or %url% to locate the bundle"),
        ]
        for case, inputs, expected in cases:
            with self.subTest(case):
                with self.assertRaisesRegex(ProcessorError, expected):
                    self.verify(**inputs)
        invocations = stub_invocations(self.cosign)
        self.assertEqual(invocations, [])

    def test_missing_cosign_is_fatal_by_default(self) -> None:
        env = self.without_cosign()
        for setting in (None, True, "true", "yes"):
            with self.subTest(setting=setting):
                inputs = dict(env)
                if setting is not None:
                    inputs["require_cosign"] = setting
                with self.assertRaisesRegex(ProcessorError, "cosign not found on PATH or in "):
                    run_processor(PROCESSOR_CLASS, inputs)
        urls = requested_urls(self.fake)
        self.assertEqual(urls, [])

    def test_checksum_fallback_when_cosign_is_optional(self) -> None:
        env = self.without_cosign()
        add_route(self.fake, CHECKSUMS_URL, CHECKSUMS_FIXTURE)
        for setting in (False, "false", "No", " 0 "):
            with self.subTest(setting=setting):
                run_processor(PROCESSOR_CLASS, {**env, "require_cosign": setting})
        urls = requested_urls(self.fake)
        self.assertEqual(urls, [CHECKSUMS_URL] * 4)

    def test_checksum_fallback_variants(self) -> None:
        env = {**self.without_cosign(), "require_cosign": False}
        sha512_url = f"{RELEASE_URL}/sha512.txt"
        add_route(self.fake, CHECKSUMS_URL, CHECKSUMS_FIXTURE)
        add_route(self.fake, sha512_url, SHA512_FIXTURE)
        # (case, inputs over the fallback defaults)
        cases: List[Tuple[str, Dict[str, Any]]] = [
            (
                "binary-mode marker and upper-case hex",
                {"asset_filename": "example-tool_1.2.3_binary-mode.tar.gz"},
            ),
            ("SHA512", {"checksums_url": sha512_url, "algorithm": "SHA512"}),
            ("empty algorithm means the default", {"algorithm": ""}),
        ]
        for case, inputs in cases:
            with self.subTest(case):
                run_processor(PROCESSOR_CLASS, {**env, **inputs})

    def test_checksum_fallback_failures(self) -> None:
        env = {**self.without_cosign(), "require_cosign": False}
        add_route(self.fake, CHECKSUMS_URL, CHECKSUMS_FIXTURE)
        amd64 = "example-tool_1.2.3_darwin_amd64.tar.gz"
        # (case, inputs over the fallback defaults, expected message)
        cases: List[Tuple[str, Dict[str, Any], str]] = [
            ("mismatch", {"asset_filename": amd64}, "Checksum mismatch for .* expected 1111"),
            ("not listed", {"asset_filename": "example-tool_9.9.9.zip"}, "No checksum line for"),
            ("no manifest", {"checksums_url": ""}, "no checksum fallback configured"),
            ("no asset name", {"asset_filename": ""}, "no checksum fallback configured"),
            ("unknown algorithm", {"algorithm": "sha999"}, "Unsupported checksum algorithm"),
            ("variable-length algorithm", {"algorithm": "shake_128"}, "no fixed digest size"),
            ("unfetchable manifest", {"checksums_url": f"{RELEASE_URL}/x.txt"}, "No checksum line"),
        ]
        for case, inputs, expected in cases:
            with self.subTest(case):
                with self.assertRaisesRegex(ProcessorError, expected):
                    run_processor(PROCESSOR_CLASS, {**env, **inputs})


class CosignVerifierStandaloneTests(unittest.TestCase):
    """Run standalone it exits 0, or 10 on any ProcessorError."""

    def test_exit_codes(self) -> None:
        work_dir = Path(tempfile.mkdtemp(prefix="cosign-standalone-"))
        self.addCleanup(shutil.rmtree, work_dir, ignore_errors=True)
        artifact = work_dir / ASSET_NAME
        shutil.copyfile(ARTIFACT_FIXTURE, artifact)
        cosign = write_stub_binary(self, "cosign", stderr="Verified OK\n")
        arguments = [
            f"artifact_path={artifact}",
            f"cosign_path={cosign.path}",
            f"bundle_path={BUNDLE_FIXTURE}",
            f"certificate_identity={IDENTITY}",
            f"certificate_oidc_issuer={ISSUER}",
        ]
        verified = run_standalone(self, PROCESSOR_PATH, arguments)
        self.assertEqual(verified.returncode, 0, verified.stderr)
        missing = run_standalone(self, PROCESSOR_PATH, [f"artifact_path={work_dir}/absent"])
        self.assertEqual(missing.returncode, 10)
        self.assertIn(b"Artifact to verify does not exist", missing.stderr)


if __name__ == "__main__":
    unittest.main()
