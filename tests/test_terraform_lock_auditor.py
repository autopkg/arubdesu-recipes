"""TerraformLockAuditor over temp trees of lock files, with the provider registry answered by the
fake curl through the real URLGetter. Results are the JSON report, the output variables, the
errors it raises and its standalone exit codes."""

import json
import os
import plistlib
import re
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Tuple

# pyright: reportMissingImports=false
from autopkglib import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    ProcessorError,
)

from tests.support import (
    FIXTURES_DIR,
    FakeCurl,
    add_route,
    load_processor,
    requested_urls,
    run_processor,
    run_standalone,
    standalone_plist,
    start_fake_curl,
)

PROCESSOR_PATH = "SharedProcessors/TerraformLockAuditor.py"
PROCESSOR_CLASS = load_processor(PROCESSOR_PATH)
LOCK_NAME = ".terraform.lock.hcl"
FIXTURE_DIR = FIXTURES_DIR / "terraform_lock_auditor"
SERVICE_A = FIXTURE_DIR / "service-a.terraform.lock.hcl"
SERVICE_B = FIXTURE_DIR / "service-b.terraform.lock.hcl"
AWS_VERSIONS = FIXTURE_DIR / "registry-hashicorp-aws.json"
REGISTRY = "registry.terraform.io"
PRIVATE_HOST = "terraform.corp.example.com"
GENERATED_UTC = r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$"


def versions_url(namespace: str, name: str, host: str = REGISTRY) -> str:
    return f"https://{host}/v1/providers/{namespace}/{name}"


def route_json(fake: FakeCurl, url: str, payload: Any) -> None:
    body = json.dumps(payload)
    add_route(fake, url, body)


def route_versions(fake: FakeCurl, namespace: str, name: str, *versions: str) -> None:
    """Answers the registry's versions endpoint for one provider."""
    payload: Dict[str, Any] = {
        "source": f"https://github.com/{namespace}/terraform-provider-{name}",
        "versions": list(versions),
    }
    url = versions_url(namespace, name)
    route_json(fake, url, payload)


def route_fixture_registry(fake: FakeCurl) -> None:
    """Registry answers for every provider the two fixture locks pin."""
    aws_url = versions_url("hashicorp", "aws")
    add_route(fake, aws_url, AWS_VERSIONS)
    route_versions(fake, "hashicorp", "random", "3.5.1", "3.6.0")
    route_versions(fake, "hashicorp", "null", "2.1.2", "3.2.0")
    route_versions(fake, "hashicorp", "local", "2.4.0", "2.5.1")
    route_versions(fake, "example-org", "zero", "0.9.0", "0.10.0")
    route_versions(fake, "example-org", "versionless", "1.0.0")
    route_versions(fake, "example-org", "betaonly", "1.0.0-beta1", "1.0.0-beta2")
    missing_url = versions_url("example-org", "missing")
    route_json(fake, missing_url, {"errors": ["Not Found"]})


def lock_text(*providers: Tuple[str, str]) -> str:
    """A lock file with one provider block per (source, version); an empty version is omitted."""
    blocks = []
    for source, version in providers:
        version_line = f'  version = "{version}"\n' if version else ""
        blocks.append(f'provider "{source}" {{\n{version_line}  hashes = []\n}}\n')
    return "\n".join(blocks)


def make_tree(test_case: unittest.TestCase, files: Dict[str, str]) -> Path:
    """A temp directory, removed after the test, holding each relative path with its text."""
    root = Path(tempfile.mkdtemp(prefix="terraform-tree-"))
    test_case.addCleanup(shutil.rmtree, root, ignore_errors=True)
    for relative_path, text in files.items():
        target = root / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return root


def read_report(report_path: Path) -> Dict[str, Any]:
    report_text = report_path.read_text(encoding="utf-8")
    return json.loads(report_text)


def statuses_by_location(report: Dict[str, Any]) -> Dict[Tuple[str, str], str]:
    """Every pin's status, keyed by (its lock's directory name, provider source)."""
    statuses: Dict[Tuple[str, str], str] = {}
    for lock in report["locks"]:
        directory_name = Path(lock["path"]).parent.name
        for pin in lock["pins"]:
            statuses[(directory_name, pin["source"])] = pin["status"]
    return statuses


class TerraformLockAuditorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = start_fake_curl(self)
        output_dir = Path(tempfile.mkdtemp(prefix="terraform-report-"))
        self.addCleanup(shutil.rmtree, output_dir, ignore_errors=True)
        self.output_dir = output_dir
        self.report_path = output_dir / "report.json"
        service_a_text = SERVICE_A.read_text(encoding="utf-8")
        service_b_text = SERVICE_B.read_text(encoding="utf-8")
        self.fixture_files = {
            f"service-a/{LOCK_NAME}": service_a_text,
            f"service-b/{LOCK_NAME}": service_b_text,
        }

    def audit(self, **inputs: Any) -> Dict[str, Any]:
        env = {
            "CURL_PATH": self.fake.curl_path,
            "report_path": str(self.report_path),
            **inputs,
        }
        return run_processor(PROCESSOR_CLASS, env)

    def audit_fixtures(self) -> Dict[str, Any]:
        route_fixture_registry(self.fake)
        root = make_tree(self, self.fixture_files)
        return self.audit(lock_search_roots=str(root), ignore_providers=f"{REGISTRY}/hashicorp/tls")

    def audit_one_lock(self, text: str, **inputs: Any) -> Dict[str, Any]:
        """Audits a single lock file and returns its only pin."""
        root = make_tree(self, {LOCK_NAME: text})
        self.audit(lock_search_roots=str(root), **inputs)
        report = read_report(self.report_path)
        return report["locks"][0]["pins"][0]

    def test_every_status_across_two_locks(self) -> None:
        result = self.audit_fixtures()
        report = read_report(self.report_path)
        expected_statuses = {
            ("service-a", f"{REGISTRY}/hashicorp/aws"): "stale",
            ("service-a", f"{REGISTRY}/hashicorp/random"): "current",
            ("service-a", f"{REGISTRY}/hashicorp/null"): "major_behind",
            ("service-a", f"{REGISTRY}/hashicorp/local"): "ahead",
            ("service-a", f"{REGISTRY}/example-org/zero"): "major_behind",
            ("service-a", f"{PRIVATE_HOST}/platform/internal"): "unchecked_host",
            ("service-a", f"{REGISTRY}/hashicorp/tls"): "ignored",
            ("service-a", f"{REGISTRY}/hashicorp"): "malformed_source",
            ("service-a", f"{REGISTRY}/example-org/versionless"): "unparsable_pin",
            ("service-a", f"{REGISTRY}/example-org/betaonly"): "no_stable_release",
            ("service-a", f"{REGISTRY}/example-org/missing"): "error",
            ("service-b", f"{REGISTRY}/hashicorp/aws"): "stale",
            ("service-b", f"{REGISTRY}/example-org/zero"): "current",
        }
        statuses = statuses_by_location(report)
        self.assertEqual(statuses, expected_statuses)
        totals = report["totals"]
        # Every count except providers, which test_providers_checked_counts_lookups covers.
        counts = {key: value for key, value in totals.items() if key != "providers"}
        expected_counts = {
            "locks": 2,
            "pins": 13,
            "current": 2,
            "stale": 2,
            "major_behind": 2,
            "ahead": 1,
            "errors": 1,
            "skipped": 5,
        }
        self.assertEqual(counts, expected_counts)
        self.assertEqual(result["terraform_report_path"], str(self.report_path))
        self.assertEqual(result["terraform_locks_scanned"], 2)
        self.assertEqual(result["terraform_pins_total"], 13)
        self.assertEqual(result["terraform_stale_pins"], 2)
        self.assertEqual(result["terraform_major_behind_pins"], 2)
        self.assertEqual(result["terraform_ahead_pins"], 1)
        self.assertEqual(result["terraform_lookup_errors"], 1)
        summary = result["terraform_summary"]
        self.assertTrue(
            summary.startswith("2 stale, 2 a major behind, of 13 pins across 2 locks (")
        )
        self.assertTrue(summary.endswith(" providers, 1 lookup errors)"))

    def test_pin_details_recorded(self) -> None:
        self.audit_fixtures()
        report = read_report(self.report_path)
        service_a_pins = report["locks"][0]["pins"]
        # Provider source -> its pin, for service-a's lock.
        pins = {pin["source"]: pin for pin in service_a_pins}
        aws = pins[f"{REGISTRY}/hashicorp/aws"]
        self.assertEqual(aws["host"], REGISTRY)
        self.assertEqual(aws["version"], "5.40.0")
        self.assertEqual(aws["constraints"], "~> 5.0")
        self.assertEqual((aws["latest_stable"], aws["latest_in_major"]), ("6.2.0", "5.90.0"))
        missing = pins[f"{REGISTRY}/example-org/missing"]
        missing_url = versions_url("example-org", "missing")
        self.assertEqual(missing["error"], f"registry says Not Found for {missing_url}")
        local = pins[f"{REGISTRY}/hashicorp/local"]
        self.assertEqual(local["constraints"], "")
        versionless = pins[f"{REGISTRY}/example-org/versionless"]
        self.assertEqual(versionless["version"], "")
        internal = pins[f"{PRIVATE_HOST}/platform/internal"]
        self.assertEqual(internal["host"], PRIVATE_HOST)
        providers = report["providers"]
        self.assertEqual(providers[f"{REGISTRY}/hashicorp/tls"]["skip_reason"], "ignored")
        self.assertEqual(providers[f"{REGISTRY}/hashicorp"]["skip_reason"], "malformed_source")
        aws_source = providers[f"{REGISTRY}/hashicorp/aws"]["upstream_source"]
        self.assertEqual(aws_source, "https://github.com/hashicorp/terraform-provider-aws")

    def test_each_provider_looked_up_once(self) -> None:
        self.audit_fixtures()
        urls = requested_urls(self.fake)
        expected = [
            versions_url("hashicorp", "aws"),
            versions_url("hashicorp", "random"),
            versions_url("hashicorp", "null"),
            versions_url("hashicorp", "local"),
            versions_url("example-org", "zero"),
            versions_url("example-org", "versionless"),
            versions_url("example-org", "betaonly"),
            versions_url("example-org", "missing"),
        ]
        self.assertEqual(urls, expected)

    def test_spread_across_locks(self) -> None:
        self.audit_fixtures()
        report = read_report(self.report_path)
        aws = report["providers"][f"{REGISTRY}/hashicorp/aws"]
        self.assertEqual(aws["pinned_versions"], ["5.40.0", "6.0.0"])
        self.assertEqual(aws["pinned_major_lines"], ["5", "6"])
        self.assertEqual(aws["published_version_count"], 6)
        self.assertNotIn("versions", aws)
        zero = report["providers"][f"{REGISTRY}/example-org/zero"]
        self.assertEqual(zero["pinned_versions"], ["0.9.0", "0.10.0"])
        self.assertEqual(zero["pinned_major_lines"], ["0.9", "0.10"])
        versionless = report["providers"][f"{REGISTRY}/example-org/versionless"]
        self.assertEqual(versionless["pinned_major_lines"], ["unknown"])
        internal = report["providers"][f"{PRIVATE_HOST}/platform/internal"]
        self.assertEqual(internal["published_version_count"], 0)

    def test_release_lines(self) -> None:
        # (case, pinned, published versions, status, latest_in_major)
        cases: List[Tuple[str, str, List[str], str, str]] = [
            ("bump inside the major", "5.40.0", ["5.40.0", "5.90.0"], "stale", "5.90.0"),
            ("newest of an old major", "2.1.2", ["2.1.2", "3.2.0"], "major_behind", "2.1.2"),
            ("0.x minor is its line", "0.9.0", ["0.9.0", "0.9.5", "0.10.0"], "stale", "0.9.5"),
            ("0.9 to 0.10 is a major", "0.9.5", ["0.9.5", "0.10.0"], "major_behind", "0.9.5"),
            ("0.0.x has no line", "0.0.3", ["0.0.3", "0.0.4"], "major_behind", ""),
            (
                "CalVer year is a line",
                "2025.1.0",
                ["2025.1.0", "2025.6.0", "2026.1.0"],
                "stale",
                "2025.6.0",
            ),
            (
                "CalVer newest of a year",
                "2025.6.0",
                ["2025.6.0", "2026.1.0"],
                "major_behind",
                "2025.6.0",
            ),
            ("no dot, never major_behind", "7", ["7", "8"], "stale", "8"),
            ("ahead of the registry", "6.5.0", ["6.4.0"], "ahead", "6.4.0"),
            ("current", "3.6.0", ["3.5.0", "3.6.0"], "current", "3.6.0"),
            ("prerelease is not a candidate", "3.6.0", ["3.6.0", "3.7.0-rc1"], "current", "3.6.0"),
        ]
        source = f"{REGISTRY}/example-org/lines"
        for case, pinned, published, expected_status, expected_in_major in cases:
            with self.subTest(case):
                route_versions(self.fake, "example-org", "lines", *published)
                text = lock_text((source, pinned))
                pin = self.audit_one_lock(text)
                self.assertEqual(pin["status"], expected_status)
                self.assertEqual(pin["latest_in_major"], expected_in_major)

    def test_include_prereleases(self) -> None:
        route_versions(self.fake, "example-org", "betaonly", "1.0.0-beta1", "1.0.0-beta2")
        text = lock_text((f"{REGISTRY}/example-org/betaonly", "1.0.0-beta1"))
        pin = self.audit_one_lock(text, include_prereleases="true")
        self.assertEqual((pin["status"], pin["latest_stable"]), ("stale", "1.0.0-beta2"))

    def test_lookup_failures_are_recorded_not_raised(self) -> None:
        url = versions_url("example-org", "failing")
        # (case, registry body, curl exit code, expected error text)
        cases: List[Tuple[str, str, int, str]] = [
            ("errors object", '{"errors": ["Not Found"]}', 0, f"registry says Not Found for {url}"),
            ("not JSON", "<html>bad gateway</html>", 0, f"non-JSON from {url}"),
            ("not an object", '["1.0.0"]', 0, f"non-object from {url}"),
            ("network failure", "", 6, f"{url}: "),
        ]
        text = lock_text((f"{REGISTRY}/example-org/failing", "1.0.0"))
        for case, body, exit_code, expected in cases:
            with self.subTest(case):
                add_route(self.fake, url, body, exit_code=exit_code)
                pin = self.audit_one_lock(text)
                self.assertEqual(pin["status"], "error")
                self.assertTrue(pin["error"].startswith(expected), pin["error"])

    def test_registry_host_override(self) -> None:
        opentofu = "registry.opentofu.org"
        payload = {"versions": ["5.40.0", "5.41.0"]}
        opentofu_url = versions_url("hashicorp", "aws", host=opentofu)
        route_json(self.fake, opentofu_url, payload)
        text = lock_text(
            (f"{opentofu}/hashicorp/aws", "5.40.0"), (f"{REGISTRY}/hashicorp/random", "3.6.0")
        )
        root = make_tree(self, {LOCK_NAME: text})
        self.audit(lock_search_roots=str(root), registry_host=opentofu)
        report = read_report(self.report_path)
        statuses = statuses_by_location(report)
        tree_name = root.name
        expected = {
            (tree_name, f"{opentofu}/hashicorp/aws"): "stale",
            (tree_name, f"{REGISTRY}/hashicorp/random"): "unchecked_host",
        }
        self.assertEqual(statuses, expected)
        self.assertEqual(report["registry_host"], opentofu)

    def test_ignored_private_provider_reads_ignored(self) -> None:
        # ignore_providers' own documented example is a private host, so `ignored` has to win
        # over `unchecked_host`.
        source = f"{PRIVATE_HOST}/platform/internal"
        text = lock_text((source, "1.0.0"))
        pin = self.audit_one_lock(text, ignore_providers=source)
        self.assertEqual(pin["status"], "ignored")

    def test_malformed_private_source_reads_malformed(self) -> None:
        # A two-part source on a private host is malformed, matching its provider entry.
        text = lock_text((f"{PRIVATE_HOST}/internal", "1.0.0"))
        pin = self.audit_one_lock(text)
        self.assertEqual(pin["status"], "malformed_source")

    def test_providers_checked_counts_lookups(self) -> None:
        # Providers looked up, the failed lookup included; ignored, malformed and private-host
        # providers are left out, as PreCommitPinAuditor leaves out ignored repos.
        result = self.audit_fixtures()
        self.assertEqual(result["terraform_providers_checked"], 8)
        self.assertIn("(8 providers, 1 lookup errors)", result["terraform_summary"])

    def test_empty_and_unreadable_locks(self) -> None:
        route_versions(self.fake, "hashicorp", "random", "3.6.0")
        modules_only = '# This file is maintained automatically by "terraform init".\n'
        good_lock = lock_text((f"{REGISTRY}/hashicorp/random", "3.6.0"))
        files = {
            f"modules-only/{LOCK_NAME}": modules_only,
            f"unreadable/{LOCK_NAME}": good_lock,
            f"good/{LOCK_NAME}": good_lock,
        }
        root = make_tree(self, files)
        os.chmod(root / "unreadable" / LOCK_NAME, 0)
        result = self.audit(lock_search_roots=str(root))
        report = read_report(self.report_path)
        # Lock directory name -> (its pin count, its parse error).
        recorded = {
            Path(lock["path"]).parent.name: (len(lock["pins"]), lock["parse_error"])
            for lock in report["locks"]
        }
        self.assertEqual(recorded["modules-only"], (0, ""))
        self.assertEqual(recorded["good"], (1, ""))
        self.assertEqual(recorded["unreadable"][0], 0)
        self.assertIn("Permission denied", recorded["unreadable"][1])
        self.assertEqual(result["terraform_locks_scanned"], 3)

    def test_explicit_lock_paths(self) -> None:
        route_versions(self.fake, "hashicorp", "random", "3.6.0")
        good_lock = lock_text((f"{REGISTRY}/hashicorp/random", "3.6.0"))
        root = make_tree(self, {"one.hcl": good_lock, f"walked/{LOCK_NAME}": good_lock})
        explicit = str(root / "one.hcl")
        for lock_paths in (explicit, [explicit]):
            with self.subTest(lock_paths=lock_paths):
                result = self.audit(lock_paths=lock_paths, lock_search_roots=str(root))
                report = read_report(self.report_path)
                self.assertEqual(result["terraform_locks_scanned"], 1)
                self.assertEqual(report["locks"][0]["path"], explicit)

    def test_missing_explicit_lock_raises(self) -> None:
        missing = str(self.output_dir / "absent.hcl")
        expected = f"lock_paths entries do not exist: {re.escape(missing)}"
        with self.assertRaisesRegex(ProcessorError, expected):
            self.audit(lock_paths=missing)
        self.assertFalse(self.report_path.exists())

    def test_nothing_to_audit_raises(self) -> None:
        empty_root = make_tree(self, {"main.tf": "terraform {}\n"})
        roots = [str(empty_root), str(empty_root / "absent")]
        with self.assertRaisesRegex(ProcessorError, f"No {re.escape(LOCK_NAME)} found"):
            self.audit(lock_search_roots=roots)

    def test_walk_depth_and_pruning(self) -> None:
        empty_lock = "# no providers\n"
        found_dirs = ["", "depth1", "depth1/depth2"]
        skipped_dirs = [
            "depth1/depth2/depth3",
            ".terraform",
            "node_modules",
            ".git",
            "dist",
            "Example.app",
            "depth1/.venv",
        ]
        all_dirs = found_dirs + skipped_dirs
        # Every directory gets a lock; only the walk decides which are read.
        files = {f"{directory}/{LOCK_NAME}".lstrip("/"): empty_lock for directory in all_dirs}
        root = make_tree(self, files)
        for root_spelling in (str(root), f"{root}/"):
            with self.subTest(root_spelling=root_spelling):
                self.audit(lock_search_roots=root_spelling, max_depth=2)
                report = read_report(self.report_path)
                # Lock path relative to the root, "." for the root itself.
                relative_dirs = sorted(
                    str(Path(lock["path"]).parent.relative_to(root)) for lock in report["locks"]
                )
                self.assertEqual(relative_dirs, [".", "depth1", "depth1/depth2"])

    def test_bad_max_depth_raises(self) -> None:
        root = make_tree(self, {LOCK_NAME: "# no providers\n"})
        with self.assertRaisesRegex(ProcessorError, "max_depth must be a whole number, got 'deep'"):
            self.audit(lock_search_roots=str(root), max_depth="deep")

    def test_fail_on_stale(self) -> None:
        route_versions(self.fake, "hashicorp", "aws", "5.40.0", "5.90.0", "6.2.0")
        root = make_tree(self, {LOCK_NAME: lock_text((f"{REGISTRY}/hashicorp/aws", "5.40.0"))})
        for setting in (True, "true", "yes"):
            with self.subTest(setting=setting):
                self.report_path.unlink(missing_ok=True)
                with self.assertRaisesRegex(ProcessorError, "1 stale, 0 a major behind, of 1 pins"):
                    self.audit(lock_search_roots=str(root), fail_on_stale=setting)
                report = read_report(self.report_path)
                self.assertEqual(report["totals"]["stale"], 1)
        # An empty override, as an unset %VARIABLE% substitutes, means the default: off.
        for setting in ("false", ""):
            with self.subTest(setting=setting):
                result = self.audit(lock_search_roots=str(root), fail_on_stale=setting)
                self.assertEqual(result["terraform_stale_pins"], 1)

    def test_major_behind_never_fails_the_run(self) -> None:
        route_versions(self.fake, "hashicorp", "null", "2.1.2", "3.2.0")
        root = make_tree(self, {LOCK_NAME: lock_text((f"{REGISTRY}/hashicorp/null", "2.1.2"))})
        result = self.audit(lock_search_roots=str(root), fail_on_stale=True)
        self.assertEqual(result["terraform_major_behind_pins"], 1)
        self.assertEqual(result["terraform_stale_pins"], 0)

    def test_report_document_and_mode(self) -> None:
        root = make_tree(self, {LOCK_NAME: "# no providers\n"})
        # A restrictive umask must not leak into the report, which other programs read.
        previous_umask = os.umask(0o077)
        self.addCleanup(os.umask, previous_umask)
        self.audit(lock_search_roots=str(root))
        report_stat = self.report_path.stat()
        report_mode = stat.S_IMODE(report_stat.st_mode)
        self.assertEqual(report_mode, 0o644)
        report = read_report(self.report_path)
        self.assertEqual(report["schema"], 1)
        self.assertEqual(report["generator"], "com.github.arubdesu.shared/TerraformLockAuditor")
        self.assertRegex(report["generated_utc"], GENERATED_UTC)
        self.assertEqual(report["registry_host"], REGISTRY)
        self.assertEqual(report["roots"], [str(root)])
        self.assertEqual(report["lock_count"], 1)
        leftovers = list(self.output_dir.glob("*.tmp.*"))
        self.assertEqual(leftovers, [])

    def test_report_defaults_to_recipe_cache_dir(self) -> None:
        root = make_tree(self, {LOCK_NAME: "# no providers\n"})
        cache_dir = self.output_dir / "cache" / "com.example.audit"
        result = self.audit(
            lock_search_roots=str(root), report_path="", RECIPE_CACHE_DIR=str(cache_dir)
        )
        expected = cache_dir / "terraform-lock-report.json"
        self.assertEqual(result["terraform_report_path"], str(expected))
        self.assertTrue(expected.is_file())

    def test_unsubstituted_report_path_raises(self) -> None:
        root = make_tree(self, {LOCK_NAME: "# no providers\n"})
        with self.assertRaisesRegex(ProcessorError, "report_path still holds an unsubstituted"):
            self.audit(lock_search_roots=str(root), report_path="%RECIPE_CACHE_DIR%/r.json")

    def test_unwritable_report_raises_and_keeps_previous(self) -> None:
        root = make_tree(self, {LOCK_NAME: "# no providers\n"})
        self.audit(lock_search_roots=str(root))
        previous_text = self.report_path.read_text(encoding="utf-8")
        os.chmod(self.output_dir, stat.S_IRUSR | stat.S_IXUSR)
        self.addCleanup(os.chmod, self.output_dir, stat.S_IRWXU)
        expected = f"could not write {re.escape(str(self.report_path))}"
        with self.assertRaisesRegex(ProcessorError, expected):
            self.audit(lock_search_roots=str(root))
        current_text = self.report_path.read_text(encoding="utf-8")
        self.assertEqual(current_text, previous_text)

    def test_report_path_that_is_a_directory_raises_without_leftovers(self) -> None:
        root = make_tree(self, {LOCK_NAME: "# no providers\n"})
        directory_target = self.output_dir / "occupied"
        directory_target.mkdir()
        expected = f"could not write {re.escape(str(directory_target))}"
        with self.assertRaisesRegex(ProcessorError, expected):
            self.audit(lock_search_roots=str(root), report_path=str(directory_target))
        leftovers = list(self.output_dir.glob("*.tmp.*"))
        self.assertEqual(leftovers, [])


class TerraformLockAuditorStandaloneTests(unittest.TestCase):
    """README's exit-code map: 1 bad arguments, 2 nothing to audit, 3 report not written, 4 stale
    under fail_on_stale. Each run is a separate program."""

    def setUp(self) -> None:
        self.fake = start_fake_curl(self)
        route_versions(self.fake, "hashicorp", "aws", "5.40.0", "5.90.0")
        stale_lock = lock_text((f"{REGISTRY}/hashicorp/aws", "5.40.0"))
        self.root = make_tree(self, {f"stack/{LOCK_NAME}": stale_lock})
        self.lock_path = self.root / "stack" / LOCK_NAME
        self.report_path = self.root / "report.json"

    def run_auditor(self, arguments: List[str], stdin_data: Any = None) -> Any:
        return run_standalone(self, PROCESSOR_PATH, arguments, stdin_data)

    def test_exit_codes(self) -> None:
        report_argument = f"report_path={self.report_path}"
        curl_argument = f"CURL_PATH={self.fake.curl_path}"
        roots_argument = f"lock_search_roots={self.root}"
        # (case, arguments, exit code, text expected on stderr)
        cases: List[Tuple[str, List[str], int, bytes]] = [
            ("not key=value", ["lock_search_roots"], 1, b"Illegal argument"),
            ("max_depth", [roots_argument, "max_depth=1.5", report_argument], 1, b"max_depth"),
            ("missing path", [f"lock_paths={self.root}/absent.hcl"], 2, b"do not exist"),
            ("empty root", [f"lock_search_roots={self.root}/absent"], 2, b"found"),
            (
                "unsubstituted report path",
                [roots_argument, "report_path=%RECIPE_CACHE_DIR%/r.json", curl_argument],
                3,
                b"unsubstituted",
            ),
            (
                "stale under fail_on_stale",
                [roots_argument, report_argument, curl_argument, "fail_on_stale=1"],
                4,
                b"1 stale, 0 a major behind",
            ),
        ]
        for case, arguments, expected_code, expected_text in cases:
            with self.subTest(case):
                completed = self.run_auditor(arguments)
                self.assertEqual(completed.returncode, expected_code, completed.stderr)
                self.assertIn(expected_text, completed.stderr)
        stale_report = read_report(self.report_path)
        self.assertEqual(stale_report["totals"]["stale"], 1)

    def test_success_prints_output_plist(self) -> None:
        arguments = [
            f"lock_paths={self.lock_path}",
            f"report_path={self.report_path}",
            f"CURL_PATH={self.fake.curl_path}",
        ]
        completed = self.run_auditor(arguments)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        output = standalone_plist(completed)
        self.assertEqual(output["terraform_report_path"], str(self.report_path))
        self.assertEqual(output["terraform_stale_pins"], 1)

    def test_input_plist_on_stdin(self) -> None:
        inputs = {
            "lock_paths": [str(self.lock_path)],
            "report_path": str(self.report_path),
            "CURL_PATH": self.fake.curl_path,
        }
        input_plist = plistlib.dumps(inputs)
        completed = self.run_auditor([], input_plist)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue(self.report_path.is_file())
        unreadable = self.run_auditor([], b"not a plist")
        self.assertEqual(unreadable.returncode, 1)

    def test_help(self) -> None:
        completed = self.run_auditor(["--help"])
        self.assertEqual(completed.returncode, 0)
        self.assertIn(b"TerraformLockAuditor:", completed.stdout)
        self.assertFalse(self.report_path.exists())


if __name__ == "__main__":
    unittest.main()
