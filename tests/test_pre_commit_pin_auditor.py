"""PreCommitPinAuditor over temp trees of pre-commit configs, with GitHub answered by the fake curl
through the real GitHubSession. Results are the JSON report, the output variables, the errors it
raises and its standalone exit codes."""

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
from unittest import mock

# pyright: reportMissingImports=false
from autopkglib import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    ProcessorError,
)

from tests.support import (
    FIXTURES_DIR,
    FakeCurl,
    add_route,
    block_github_token,
    load_processor,
    requested_urls,
    run_processor,
    run_standalone,
    standalone_plist,
    start_fake_curl,
)

PROCESSOR_PATH = "SharedProcessors/PreCommitPinAuditor.py"
PROCESSOR_CLASS = load_processor(PROCESSOR_PATH)
CONFIG_NAME = ".pre-commit-config.yaml"
FIXTURE_DIR = FIXTURES_DIR / "pre_commit_pin_auditor"
SERVICE_A = FIXTURE_DIR / "service-a.pre-commit-config.yaml"
SERVICE_B = FIXTURE_DIR / "service-b.pre-commit-config.yaml"
API = "https://api.github.com/repos"
FROZEN_SHA = "0123456789abcdef0123456789abcdef01234567"
GENERATED_UTC = r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$"


def releases_url(name: str, per_page: int = 50) -> str:
    return f"{API}/example-org/{name}/releases?per_page={per_page}"


def tags_url(name: str, per_page: int = 50) -> str:
    return f"{API}/example-org/{name}/tags?per_page={per_page}"


def route_json(fake: FakeCurl, url: str, payload: Any, status: int = 200) -> None:
    body = json.dumps(payload)
    add_route(fake, url, body, status=status)


def route_endpoint(
    fake: FakeCurl, endpoint: str, name: str, payload: Any, status: int = 200
) -> None:
    """Answers example-org/name's "releases" or "tags" endpoint at the default page size."""
    url = f"{API}/example-org/{name}/{endpoint}?per_page=50"
    route_json(fake, url, payload, status)


def route_releases(fake: FakeCurl, name: str, *tags: str) -> None:
    """Answers /releases for example-org/name with one stable release per tag."""
    # One /releases object per tag, none flagged prerelease or draft.
    payload = [{"tag_name": tag, "prerelease": False, "draft": False} for tag in tags]
    route_endpoint(fake, "releases", name, payload)


def route_tags_only(fake: FakeCurl, name: str, *tags: str) -> None:
    """A repo with no Releases: /releases 404s and /tags answers."""
    route_endpoint(fake, "releases", name, {"message": "Not Found"}, status=404)
    # One {"name": tag} object per tag, the shape GitHub's /tags returns.
    payload = [{"name": tag} for tag in tags]
    route_endpoint(fake, "tags", name, payload)


def route_fixture_upstreams(fake: FakeCurl) -> None:
    """Upstream answers for every repo the two fixture configs pin."""
    route_releases(fake, "current-hooks", "v2.0.0", "v1.9.0")
    route_tags_only(fake, "stale-hooks", "v1.2.0", "v1.1.0", "v1.0.0")
    route_releases(fake, "ahead-hooks", "v1.2.0")
    route_releases(fake, "frozen-hooks", "v3.0.0")
    route_endpoint(fake, "releases", "broken-hooks", {"message": "Server Error"}, status=500)
    route_endpoint(fake, "releases", "rebuild-hooks", [])
    route_endpoint(fake, "tags", "rebuild-hooks", [{"name": "v0.11.0.1"}, {"name": "v0.11.0.1-1"}])
    beta_releases = [
        {"tag_name": "9.0.0b5", "prerelease": False, "draft": False},
        {"tag_name": "8.0.1", "prerelease": False, "draft": False},
    ]
    route_endpoint(fake, "releases", "beta-hooks", beta_releases)
    route_tags_only(fake, "mirror-hooks", "26.5.1", "26.4.0")


def make_tree(test_case: unittest.TestCase, files: Dict[str, str]) -> Path:
    """A temp directory, removed after the test, holding each relative path with its text."""
    root = Path(tempfile.mkdtemp(prefix="precommit-tree-"))
    test_case.addCleanup(shutil.rmtree, root, ignore_errors=True)
    for relative_path, text in files.items():
        target = root / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return root


def read_report(report_path: Path) -> Dict[str, Any]:
    report_text = report_path.read_text(encoding="utf-8")
    return json.loads(report_text)


def pins_by_location(report: Dict[str, Any]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Every pin in the report, keyed by (its config's directory name, repo URL)."""
    indexed: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for config in report["configs"]:
        directory_name = Path(config["path"]).parent.name
        for pin in config["pins"]:
            indexed[(directory_name, pin["repo"])] = pin
    return indexed


def statuses_by_location(report: Dict[str, Any]) -> Dict[Tuple[str, str], str]:
    indexed = pins_by_location(report)
    # (directory, repo URL) -> status, for one assertEqual over a whole report.
    return {location: pin["status"] for location, pin in indexed.items()}


class PreCommitPinAuditorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = start_fake_curl(self)
        block_github_token(self)
        output_dir = Path(tempfile.mkdtemp(prefix="precommit-report-"))
        self.addCleanup(shutil.rmtree, output_dir, ignore_errors=True)
        self.output_dir = output_dir
        self.report_path = output_dir / "report.json"
        service_a_text = SERVICE_A.read_text(encoding="utf-8")
        service_b_text = SERVICE_B.read_text(encoding="utf-8")
        self.fixture_files = {
            f"service-a/{CONFIG_NAME}": service_a_text,
            f"service-b/{CONFIG_NAME}": service_b_text,
        }

    def audit(self, **inputs: Any) -> Dict[str, Any]:
        env = {
            "CURL_PATH": self.fake.curl_path,
            "report_path": str(self.report_path),
            **inputs,
        }
        return run_processor(PROCESSOR_CLASS, env)

    def audit_one_config(self, config_text: str, **inputs: Any) -> Dict[str, Any]:
        """Audits a single config and returns its report."""
        root = make_tree(self, {CONFIG_NAME: config_text})
        self.audit(config_search_roots=str(root), **inputs)
        return read_report(self.report_path)

    def test_every_status_across_two_configs(self) -> None:
        route_fixture_upstreams(self.fake)
        root = make_tree(self, self.fixture_files)
        result = self.audit(
            config_search_roots=str(root), ignore_repos="example-org/held-back-hooks"
        )
        report = read_report(self.report_path)
        expected_statuses = {
            ("service-a", "https://github.com/example-org/current-hooks"): "current",
            ("service-a", "https://github.com/example-org/stale-hooks"): "stale",
            ("service-a", "https://github.com/example-org/ahead-hooks.git"): "ahead",
            ("service-a", "https://github.com/example-org/frozen-hooks"): "frozen_sha",
            (
                "service-a",
                "https://gitlab.corp.example.com/platform/internal-hooks",
            ): "unchecked_host",
            ("service-a", "local"): "local",
            ("service-a", "meta"): "local",
            ("service-a", "https://github.com/example-org/held-back-hooks"): "ignored",
            ("service-a", "https://github.com/example-org/broken-hooks"): "error",
            ("service-b", "https://github.com/example-org/current-hooks/"): "stale",
            ("service-b", "https://github.com/example-org/stale-hooks"): "current",
            ("service-b", "https://github.com/example-org/rebuild-hooks"): "stale",
            ("service-b", "https://github.com/example-org/beta-hooks"): "current",
            ("service-b", "http://www.github.com/example-org/mirror-hooks"): "current",
        }
        statuses = statuses_by_location(report)
        self.assertEqual(statuses, expected_statuses)
        expected_totals = {
            "configs": 2,
            "pins": 14,
            "repos": 8,
            "stale": 3,
            "current": 4,
            "ahead": 1,
            "errors": 1,
            "skipped": 5,
        }
        self.assertEqual(report["totals"], expected_totals)
        summary = "3 stale of 14 pins across 2 configs (8 repos, 1 lookup errors)"
        self.assertEqual(result["precommit_summary"], summary)
        self.assertEqual(result["precommit_report_path"], str(self.report_path))
        self.assertEqual(result["precommit_configs_scanned"], 2)
        self.assertEqual(result["precommit_repos_checked"], 8)
        self.assertEqual(result["precommit_pins_total"], 14)
        self.assertEqual(result["precommit_stale_pins"], 3)
        self.assertEqual(result["precommit_lookup_errors"], 1)

    def test_lookup_errors_count_repos_not_pins(self) -> None:
        # Three configs pin one repo whose lookup fails, and another repo, pinned only by a frozen
        # SHA, fails too: two repos, however many pins.
        missing = (
            "repos:\n  - repo: https://github.com/example-org/missing-hooks\n    rev: v1.0.0\n"
        )
        frozen = (
            "repos:\n  - repo: https://github.com/example-org/missing-frozen\n"
            f"    rev: {FROZEN_SHA}\n"
        )
        files = {
            f"one/{CONFIG_NAME}": missing,
            f"two/{CONFIG_NAME}": missing,
            f"four/{CONFIG_NAME}": missing,
            f"three/{CONFIG_NAME}": frozen,
        }
        root = make_tree(self, files)
        result = self.audit(config_search_roots=str(root))
        report = read_report(self.report_path)
        self.assertEqual(report["totals"]["errors"], 2)
        self.assertEqual(result["precommit_lookup_errors"], 2)
        self.assertTrue(result["precommit_summary"].endswith("(2 repos, 2 lookup errors)"))

    def test_pin_details_recorded(self) -> None:
        route_fixture_upstreams(self.fake)
        root = make_tree(self, self.fixture_files)
        self.audit(config_search_roots=str(root), ignore_repos=["example-org/held-back-hooks"])
        report = read_report(self.report_path)
        pins = pins_by_location(report)
        stale = pins[("service-a", "https://github.com/example-org/stale-hooks")]
        self.assertEqual(stale["github_repo"], "example-org/stale-hooks")
        self.assertEqual((stale["latest_tag"], stale["latest_version"]), ("v1.2.0", "1.2.0"))
        self.assertEqual(stale["lookup_source"], "tags")
        current = pins[("service-a", "https://github.com/example-org/current-hooks")]
        self.assertEqual(current["hooks"], ["trailing-whitespace", "end-of-file-fixer"])
        self.assertEqual(current["lookup_source"], "releases")
        # service-b's fifth entry is a string: named, while its other entries are still audited.
        parse_errors = {
            Path(config["path"]).parent.name: config["parse_error"] for config in report["configs"]
        }
        self.assertEqual(parse_errors["service-b"], "repos entry 4 is not a mapping")
        self.assertIn(("service-b", "https://github.com/example-org/rebuild-hooks"), pins)
        local = pins[("service-a", "local")]
        self.assertEqual(
            (local["rev"], local["github_repo"], local["hooks"]), ("", "", ["unit-tests"])
        )
        frozen = pins[("service-a", "https://github.com/example-org/frozen-hooks")]
        self.assertEqual(frozen["rev"], FROZEN_SHA)
        broken = pins[("service-a", "https://github.com/example-org/broken-hooks")]
        self.assertEqual(
            broken["error"], "GitHub returned 500 for example-org/broken-hooks releases"
        )
        rebuild = pins[("service-b", "https://github.com/example-org/rebuild-hooks")]
        self.assertEqual(rebuild["latest_tag"], "v0.11.0.1-1")
        beta = pins[("service-b", "https://github.com/example-org/beta-hooks")]
        self.assertEqual(beta["latest_tag"], "8.0.1")
        mirror = pins[("service-b", "http://www.github.com/example-org/mirror-hooks")]
        self.assertEqual(mirror["hooks"], ["format"])
        held_back = report["repos"]["example-org/held-back-hooks"]
        self.assertEqual(held_back["source"], "ignored")

    def test_each_repo_looked_up_once(self) -> None:
        route_fixture_upstreams(self.fake)
        root = make_tree(self, self.fixture_files)
        self.audit(config_search_roots=str(root), ignore_repos="example-org/held-back-hooks")
        urls = requested_urls(self.fake)
        shared_urls = [
            releases_url("current-hooks"),
            releases_url("stale-hooks"),
            tags_url("stale-hooks"),
        ]
        # current-hooks and stale-hooks are pinned in both configs: one request per endpoint.
        request_counts = [urls.count(url) for url in shared_urls]
        self.assertEqual(request_counts, [1, 1, 1])
        # An ignored repo is recorded but never asked about.
        held_back_urls = [url for url in urls if "held-back-hooks" in url]
        self.assertEqual(held_back_urls, [])
        # Inline and non-GitHub repos have no upstream to ask.
        other_hosts = [url for url in urls if "internal-hooks" in url or "/local/" in url]
        self.assertEqual(other_hosts, [])

    def test_report_document_and_mode(self) -> None:
        route_fixture_upstreams(self.fake)
        root = make_tree(self, self.fixture_files)
        # A restrictive umask must not leak into the report, which other programs read.
        previous_umask = os.umask(0o077)
        self.addCleanup(os.umask, previous_umask)
        self.audit(config_search_roots=str(root))
        report_stat = self.report_path.stat()
        report_mode = stat.S_IMODE(report_stat.st_mode)
        self.assertEqual(report_mode, 0o644)
        report = read_report(self.report_path)
        self.assertEqual(report["schema"], 1)
        self.assertEqual(report["generator"], "com.github.arubdesu.shared/PreCommitPinAuditor")
        self.assertRegex(report["generated_utc"], GENERATED_UTC)
        self.assertEqual(report["roots"], [str(root)])
        self.assertEqual(report["config_count"], 2)
        # list comprehension: the path of every config in report order
        config_paths = [config["path"] for config in report["configs"]]
        expected_paths = [
            str(root / "service-a" / CONFIG_NAME),
            str(root / "service-b" / CONFIG_NAME),
        ]
        self.assertEqual(config_paths, expected_paths)
        leftovers = list(self.output_dir.glob("*.tmp.*"))
        self.assertEqual(leftovers, [])

    def test_tag_shapes(self) -> None:
        # (case, /releases payload, pinned rev, expected latest tag, expected status)
        cases: List[Tuple[str, List[Dict[str, Any]], str, str, str]] = [
            (
                "9.0.0b5 flagged stable is a beta",
                [{"tag_name": "9.0.0b5"}, {"tag_name": "8.0.1"}],
                "8.0.1",
                "8.0.1",
                "current",
            ),
            (
                "-rc1 is a prerelease",
                [{"tag_name": "v1.0.0-rc1"}, {"tag_name": "v0.9.0"}],
                "v0.9.0",
                "v0.9.0",
                "current",
            ),
            (
                "flagged prerelease",
                [{"tag_name": "v2.0.0", "prerelease": True}, {"tag_name": "v1.9.0"}],
                "v1.9.0",
                "v1.9.0",
                "current",
            ),
            (
                "-alpine is a variant",
                [{"tag_name": "v2.1.0-alpine"}, {"tag_name": "v2.0.0"}],
                "v2.0.0",
                "v2.1.0-alpine",
                "stale",
            ),
            (
                "-arm64 is a variant",
                [{"tag_name": "v3.1.0-arm64"}, {"tag_name": "v3.0.0"}],
                "v3.0.0",
                "v3.1.0-arm64",
                "stale",
            ),
            (
                "drafts are skipped",
                [{"tag_name": "v5.0.0", "draft": True}, {"tag_name": "v4.0.0"}],
                "v4.0.0",
                "v4.0.0",
                "current",
            ),
            (
                "26.5.1 has no v",
                [{"tag_name": "26.5.1"}, {"tag_name": "26.4.0"}],
                "26.4.0",
                "26.5.1",
                "stale",
            ),
            (
                "rebuild tag current when pinned exactly",
                [{"tag_name": "v0.11.0.1"}, {"tag_name": "v0.11.0.1-1"}],
                "v0.11.0.1-1",
                "v0.11.0.1-1",
                "current",
            ),
            (
                "same version, other tag string, is stale",
                [{"tag_name": "v0.11.0.1-1"}, {"tag_name": "v0.11.0.1"}],
                "v0.11.0.1",
                "v0.11.0.1-1",
                "stale",
            ),
            (
                "a branch rev cannot be compared, so is stale",
                [{"tag_name": "v1.0.0"}],
                "main",
                "v1.0.0",
                "stale",
            ),
            (
                "a tag with no number is skipped",
                [{"tag_name": "nightly"}, {"tag_name": "v1.0.0"}],
                "v1.0.0",
                "v1.0.0",
                "current",
            ),
            (
                "ahead of everything published",
                [{"tag_name": "v1.0.0"}],
                "v1.1.0",
                "v1.0.0",
                "ahead",
            ),
        ]
        for case, releases, rev, expected_tag, expected_status in cases:
            with self.subTest(case):
                route_endpoint(self.fake, "releases", "shape-hooks", releases)
                config_text = (
                    "repos:\n"
                    "  - repo: https://github.com/example-org/shape-hooks\n"
                    f"    rev: '{rev}'\n"
                    "    hooks:\n"
                    "      - id: check\n"
                )
                report = self.audit_one_config(config_text)
                pin = report["configs"][0]["pins"][0]
                self.assertEqual(pin["latest_tag"], expected_tag)
                self.assertEqual(pin["status"], expected_status)

    def test_include_prereleases(self) -> None:
        releases = [{"tag_name": "9.0.0b5"}, {"tag_name": "8.0.1"}]
        route_endpoint(self.fake, "releases", "beta-hooks", releases)
        config_text = (
            "repos:\n  - repo: https://github.com/example-org/beta-hooks\n    rev: '8.0.1'\n"
        )
        report = self.audit_one_config(config_text, include_prereleases="yes")
        pin = report["configs"][0]["pins"][0]
        self.assertEqual((pin["latest_tag"], pin["status"]), ("9.0.0b5", "stale"))

    def test_release_beats_its_own_prerelease(self) -> None:
        releases = [
            {"tag_name": "v1.0.0-rc1", "prerelease": True},
            {"tag_name": "v1.0.0", "prerelease": False},
        ]
        route_endpoint(self.fake, "releases", "rc-hooks", releases)
        config_text = (
            "repos:\n  - repo: https://github.com/example-org/rc-hooks\n    rev: 'v1.0.0'\n"
        )
        report = self.audit_one_config(config_text, include_prereleases="yes")
        pin = report["configs"][0]["pins"][0]
        self.assertEqual((pin["latest_tag"], pin["status"]), ("v1.0.0", "current"))

    def test_rc10_beats_rc9(self) -> None:
        releases = [
            {"tag_name": "v2.0.0-rc.9", "prerelease": True},
            {"tag_name": "v2.0.0-rc.10", "prerelease": True},
        ]
        route_endpoint(self.fake, "releases", "rc-order", releases)
        config_text = (
            "repos:\n  - repo: https://github.com/example-org/rc-order\n    rev: 'v2.0.0-rc.9'\n"
        )
        report = self.audit_one_config(config_text, include_prereleases="yes")
        pin = report["configs"][0]["pins"][0]
        self.assertEqual(pin["latest_tag"], "v2.0.0-rc.10")

    def test_rc10_beats_rc2_when_prefixes_differ(self) -> None:
        releases = [
            {"tag_name": "v1.2.3-rc.2", "prerelease": True},
            {"tag_name": "1.2.3-rc.10", "prerelease": True},
        ]
        route_endpoint(self.fake, "releases", "rc-prefix", releases)
        config_text = (
            "repos:\n  - repo: https://github.com/example-org/rc-prefix\n    rev: '1.2.3-rc.10'\n"
        )
        report = self.audit_one_config(config_text, include_prereleases="yes")
        pin = report["configs"][0]["pins"][0]
        self.assertEqual((pin["latest_tag"], pin["status"]), ("1.2.3-rc.10", "current"))

    def test_github_flagged_prerelease_pin_is_stale(self) -> None:
        # Gitleaks flagged v8.15.1-test3 as a prerelease; its spelling alone looks like a rebuild.
        releases = [
            {"tag_name": "v8.15.1", "prerelease": False},
            {"tag_name": "v8.15.1-test3", "prerelease": True},
        ]
        route_endpoint(self.fake, "releases", "flagged-hooks", releases)
        config_text = (
            "repos:\n  - repo: https://github.com/example-org/flagged-hooks\n"
            "    rev: v8.15.1-test3\n"
        )
        pin = self.audit_one_config(config_text)["configs"][0]["pins"][0]
        self.assertEqual((pin["latest_tag"], pin["status"]), ("v8.15.1", "stale"))

    def test_same_version_pins_ordered_by_suffix(self) -> None:
        # (pinned rev, upstream's newest tag, status): the bare versions are equal in each.
        cases = [
            ("v0.11.0.1-2", "v0.11.0.1-1", "ahead"),
            ("v0.11.0.1", "v0.11.0.1-1", "stale"),
            ("v1.0.0-rc.10", "v1.0.0-rc.9", "ahead"),
            ("v1.0.0", "v1.0.0-rc.1", "ahead"),
            ("v1.0.0-rc.1", "v1.0.0", "stale"),
            # highest_stable_tag ranks .post1 above the bare release, so the pin is behind it.
            ("v1.0.0", "v1.0.0.post1", "stale"),
            ("v1.0.0.post1", "v1.0.0", "ahead"),
        ]
        for index, (pinned, newest, expected) in enumerate(cases):
            with self.subTest(pinned=pinned, newest=newest):
                name = f"suffix-{index}"
                releases = [{"tag_name": newest, "prerelease": "rc" in newest}]
                route_endpoint(self.fake, "releases", name, releases)
                config_text = (
                    f"repos:\n  - repo: https://github.com/example-org/{name}\n"
                    f"    rev: '{pinned}'\n"
                )
                report = self.audit_one_config(config_text, include_prereleases="yes")
                pin = report["configs"][0]["pins"][0]
                self.assertEqual((pin["latest_tag"], pin["status"]), (newest, expected))

    def test_report_omits_url_credentials(self) -> None:
        config_text = (
            "repos:\n  - repo: https://ci-user:placeholder-token@git.example.com/team/hooks\n"
            "    rev: v1.0.0\n"
        )
        report = self.audit_one_config(config_text)
        pin = report["configs"][0]["pins"][0]
        self.assertEqual(pin["repo"], "https://git.example.com/team/hooks")
        self.assertNotIn("placeholder-token", self.report_path.read_text(encoding="utf-8"))

    def test_github_url_with_credentials_is_still_looked_up(self) -> None:
        route_endpoint(
            self.fake, "releases", "cred-hooks", [{"tag_name": "v1.1.0", "prerelease": False}]
        )
        config_text = (
            "repos:\n"
            "  - repo: https://ci-user:placeholder-token@github.com/example-org/cred-hooks\n"
            "    rev: v1.0.0\n"
        )
        pin = self.audit_one_config(config_text)["configs"][0]["pins"][0]
        self.assertEqual((pin["github_repo"], pin["status"]), ("example-org/cred-hooks", "stale"))

    def test_credential_stripping_keeps_authority_and_survives_bad_urls(self) -> None:
        # urlsplit dropped IPv6 brackets when rebuilding the host, and raised on "[" unmatched.
        cases = [
            ("ssh://git@[2001:db8::1]:2222/team/hooks", "ssh://[2001:db8::1]:2222/team/hooks"),
            ("https://user:p@ss@git.example.com/hooks", "https://git.example.com/hooks"),
            ("https://[git.example.com/hooks", "https://[git.example.com/hooks"),
            ("https://token@[git.example.com/hooks", "https://[git.example.com/hooks"),
        ]
        for repo_url, expected in cases:
            with self.subTest(repo_url=repo_url):
                config_text = f"repos:\n  - repo: '{repo_url}'\n    rev: v1.0.0\n"
                report = self.audit_one_config(config_text)
                self.assertEqual(report["configs"][0]["pins"][0]["repo"], expected)

    def test_repo_url_shapes(self) -> None:
        # (repo URL, owner/repo it resolves to, or "" for a host this cannot look up)
        cases = [
            ("https://github.com/example-org/url-hooks", "example-org/url-hooks"),
            ("https://github.com/example-org/url-hooks.git", "example-org/url-hooks"),
            ("https://github.com/example-org/url-hooks/", "example-org/url-hooks"),
            ("http://www.github.com/example-org/url-hooks", "example-org/url-hooks"),
            ("git@github.com:example-org/url-hooks.git", "example-org/url-hooks"),
            ("ssh://git@github.com/example-org/url-hooks.git", "example-org/url-hooks"),
            ("ssh://git@ssh.github.com:443/example-org/url-hooks.git", "example-org/url-hooks"),
            ("ssh://git@github.com:22/example-org/url-hooks.git", "example-org/url-hooks"),
            ("ssh://git@github.com:2222/example-org/url-hooks.git", ""),
            ("git@gitlab.example.com:example-org/url-hooks", ""),
            ("https://github.com/example-org", ""),
            ("https://gitlab.example.com/example-org/url-hooks", ""),
        ]
        route_releases(self.fake, "url-hooks", "v1.0.0")
        for repo_url, expected_repo in cases:
            with self.subTest(repo_url):
                config_text = f"repos:\n  - repo: {repo_url}\n    rev: v1.0.0\n"
                report = self.audit_one_config(config_text)
                pin = report["configs"][0]["pins"][0]
                expected_status = "current" if expected_repo else "unchecked_host"
                self.assertEqual(pin["github_repo"], expected_repo)
                self.assertEqual(pin["status"], expected_status)

    def test_lookup_failures_are_recorded_not_raised(self) -> None:
        name = "failing-hooks"
        all_prereleases = [{"tag_name": "v2.0.0-rc1"}, {"tag_name": "v1.0.0", "prerelease": True}]
        all_drafts = [{"tag_name": "v1.0.0", "draft": True}]
        # (case, /releases answer as (payload, status), /tags answer, expected error text)
        cases: List[Tuple[str, Tuple[Any, int], Tuple[Any, int], str]] = [
            ("releases 500", ({}, 500), ([], 200), f"GitHub returned 500 for example-org/{name}"),
            ("tags 404", ({}, 404), ({}, 404), f"GitHub returned 404 for example-org/{name} tags"),
            ("nothing published", ([], 200), ([], 200), f"example-org/{name} has neither"),
            ("drafts only, no tags", (all_drafts, 200), ([], 200), "has neither releases nor tags"),
            ("prereleases only", (all_prereleases, 200), ([], 200), "no stable tag among 2"),
        ]
        config_text = f"repos:\n  - repo: https://github.com/example-org/{name}\n    rev: v1.0.0\n"
        for case, (releases, releases_status), (tags, tags_status), expected in cases:
            with self.subTest(case):
                route_endpoint(self.fake, "releases", name, releases, status=releases_status)
                route_endpoint(self.fake, "tags", name, tags, status=tags_status)
                report = self.audit_one_config(config_text)
                pin = report["configs"][0]["pins"][0]
                self.assertEqual(pin["status"], "error")
                self.assertIn(expected, pin["error"])
                self.assertEqual(report["totals"]["errors"], 1)
                self.assertIn(expected, report["repos"][f"example-org/{name}"]["error"])

    def test_network_failure_is_recorded(self) -> None:
        offline_url = releases_url("offline-hooks")
        add_route(self.fake, offline_url, exit_code=6)
        config_text = (
            "repos:\n  - repo: https://github.com/example-org/offline-hooks\n    rev: v1\n"
        )
        report = self.audit_one_config(config_text)
        pin = report["configs"][0]["pins"][0]
        self.assertEqual(pin["status"], "error")
        self.assertIn("(6)", pin["error"])

    def test_drafts_fall_back_to_tags(self) -> None:
        route_endpoint(
            self.fake, "releases", "draft-hooks", [{"tag_name": "v9.0.0", "draft": True}]
        )
        route_endpoint(self.fake, "tags", "draft-hooks", [{"name": "v1.1.0"}, {"name": "v1.0.0"}])
        config_text = (
            "repos:\n  - repo: https://github.com/example-org/draft-hooks\n    rev: v1.0.0\n"
        )
        report = self.audit_one_config(config_text)
        pin = report["configs"][0]["pins"][0]
        self.assertEqual((pin["latest_tag"], pin["lookup_source"]), ("v1.1.0", "tags"))

    def test_unparsable_configs_recorded_and_skipped(self) -> None:
        route_releases(self.fake, "good-hooks", "v1.0.0")
        good_config = (
            "repos:\n  - repo: https://github.com/example-org/good-hooks\n    rev: v1.0.0\n"
        )
        files = {
            f"broken-yaml/{CONFIG_NAME}": "repos: [unclosed\n",
            f"top-level-list/{CONFIG_NAME}": "- repo: local\n",
            f"no-repos/{CONFIG_NAME}": "default_stages: [pre-commit]\n",
            f"repos-null/{CONFIG_NAME}": "repos:\n",
            f"entry-scalar/{CONFIG_NAME}": "repos: [true]\n",
            f"entry-no-repo/{CONFIG_NAME}": "repos:\n  - hooks: []\n",
            f"repos-scalar/{CONFIG_NAME}": "repos: 1\n",
            f"repos-mapping/{CONFIG_NAME}": "repos: {}\n",
            f"hooks-scalar/{CONFIG_NAME}": "repos:\n  - repo: local\n    hooks: 1\n",
            f"unreadable/{CONFIG_NAME}": good_config,
            f"good/{CONFIG_NAME}": good_config,
        }
        root = make_tree(self, files)
        unreadable = root / "unreadable" / CONFIG_NAME
        os.chmod(unreadable, 0)
        result = self.audit(config_search_roots=str(root))
        report = read_report(self.report_path)
        # Config directory name -> its recorded parse error.
        parse_errors = {
            Path(config["path"]).parent.name: config["parse_error"] for config in report["configs"]
        }
        self.assertTrue(parse_errors["broken-yaml"])
        self.assertEqual(parse_errors["top-level-list"], "top level is not a mapping")
        self.assertEqual(parse_errors["no-repos"], "repos is missing")
        self.assertEqual(parse_errors["repos-null"], "repos is not a list")
        self.assertEqual(parse_errors["entry-scalar"], "repos entry 0 is not a mapping")
        self.assertEqual(parse_errors["entry-no-repo"], "repos entry 0 has no repo")
        self.assertEqual(parse_errors["repos-scalar"], "repos is not a list")
        self.assertEqual(parse_errors["repos-mapping"], "repos is not a list")
        self.assertEqual(parse_errors["hooks-scalar"], "")
        self.assertIn("Permission denied", parse_errors["unreadable"])
        self.assertEqual(parse_errors["good"], "")
        self.assertEqual(result["precommit_configs_scanned"], 11)
        self.assertEqual(result["precommit_pins_total"], 2)

    def test_explicit_config_paths(self) -> None:
        route_releases(self.fake, "good-hooks", "v1.0.0")
        good_config = (
            "repos:\n  - repo: https://github.com/example-org/good-hooks\n    rev: v1.0.0\n"
        )
        root = make_tree(self, {"one.yaml": good_config, f"walked/{CONFIG_NAME}": good_config})
        explicit = str(root / "one.yaml")
        for config_paths in (explicit, [explicit], f" {explicit} ,"):
            with self.subTest(config_paths=config_paths):
                result = self.audit(config_paths=config_paths, config_search_roots=str(root))
                report = read_report(self.report_path)
                self.assertEqual(result["precommit_configs_scanned"], 1)
                self.assertEqual(report["configs"][0]["path"], explicit)

    def test_config_paths_expand_home(self) -> None:
        route_releases(self.fake, "good-hooks", "v1.0.0")
        good_config = (
            "repos:\n  - repo: https://github.com/example-org/good-hooks\n    rev: v1.0.0\n"
        )
        home = make_tree(self, {"repo/config.yaml": good_config})
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            result = self.audit(config_paths="~/repo/config.yaml", report_path="~/out/report.json")
        expected_report = home / "out" / "report.json"
        self.assertEqual(result["precommit_report_path"], str(expected_report))
        self.assertTrue(expected_report.is_file())

    def test_missing_explicit_config_raises(self) -> None:
        missing = str(self.output_dir / "absent.yaml")
        expected = f"config_paths entries do not exist: {re.escape(missing)}"
        with self.assertRaisesRegex(ProcessorError, expected):
            self.audit(config_paths=missing)
        self.assertFalse(self.report_path.exists())

    def test_nothing_to_audit_raises(self) -> None:
        empty_root = make_tree(self, {"README.md": "no configs here\n"})
        missing_root = str(empty_root / "not-a-directory")
        roots = f"{empty_root},{missing_root}"
        with self.assertRaisesRegex(ProcessorError, f"No {CONFIG_NAME} found"):
            self.audit(config_search_roots=roots)

    def test_walk_depth_and_pruning(self) -> None:
        config_text = "repos:\n  - repo: local\n    hooks:\n      - id: noop\n"
        found_dirs = ["", "depth1", "depth1/depth2"]
        skipped_dirs = [
            "depth1/depth2/depth3",
            "node_modules",
            ".git",
            ".venv",
            "build",
            "site-packages",
            "Example.app",
            "depth1/.terraform",
        ]
        # Every directory gets the same config; only the walk decides which are read.
        files = {f"{directory}/{CONFIG_NAME}".lstrip("/"): config_text for directory in found_dirs}
        files.update({f"{directory}/{CONFIG_NAME}": config_text for directory in skipped_dirs})
        root = make_tree(self, files)
        for root_spelling in (str(root), f"{root}/"):
            with self.subTest(root_spelling=root_spelling):
                self.audit(config_search_roots=root_spelling, max_depth="2")
                report = read_report(self.report_path)
                # Config path relative to the root, "." for the root itself.
                relative_dirs = sorted(
                    str(Path(config["path"]).parent.relative_to(root))
                    for config in report["configs"]
                )
                self.assertEqual(relative_dirs, [".", "depth1", "depth1/depth2"])

    def test_bad_counts_raise(self) -> None:
        root = make_tree(self, {CONFIG_NAME: "repos: []\n"})
        # (input, values it refuses, message start); 0 is a valid max_depth, the root only.
        cases = [
            (
                "max_depth",
                ("two", 3.5, True, "-5"),
                "max_depth must be a whole number of 0 or more",
            ),
            (
                "releases_per_page",
                ("many", 3.5, True, 0, "-5"),
                "releases_per_page must be a whole number of 1 or more",
            ),
        ]
        for name, bad_values, message in cases:
            for bad_value in bad_values:
                with self.subTest(name=name, bad_value=bad_value):
                    with self.assertRaisesRegex(ProcessorError, message):
                        self.audit(config_search_roots=str(root), **{name: bad_value})

    def test_releases_per_page_reaches_the_api(self) -> None:
        payload = [{"tag_name": "v1.0.0"}]
        paged_url = releases_url("paged-hooks", per_page=7)
        route_json(self.fake, paged_url, payload)
        config_text = (
            "repos:\n  - repo: https://github.com/example-org/paged-hooks\n    rev: v1.0.0\n"
        )
        report = self.audit_one_config(config_text, releases_per_page="7")
        urls = requested_urls(self.fake)
        self.assertEqual(urls, [paged_url])
        self.assertEqual(report["configs"][0]["pins"][0]["status"], "current")

    def test_fail_on_stale(self) -> None:
        route_releases(self.fake, "stale-hooks", "v1.2.0")
        stale_config = (
            "repos:\n  - repo: https://github.com/example-org/stale-hooks\n    rev: v1.0.0\n"
        )
        root = make_tree(self, {CONFIG_NAME: stale_config})
        for setting in (True, "true", "YES", "1", "on"):
            with self.subTest(setting=setting):
                self.report_path.unlink(missing_ok=True)
                with self.assertRaisesRegex(ProcessorError, "1 stale of 1 pins across 1 configs"):
                    self.audit(config_search_roots=str(root), fail_on_stale=setting)
                # The report is written before the run stops.
                report = read_report(self.report_path)
                self.assertEqual(report["totals"]["stale"], 1)
        for setting in (False, "false", "", "off"):
            with self.subTest(setting=setting):
                result = self.audit(config_search_roots=str(root), fail_on_stale=setting)
                self.assertEqual(result["precommit_stale_pins"], 1)

    def test_fail_on_stale_without_stale_pins(self) -> None:
        route_releases(self.fake, "current-hooks", "v2.0.0")
        config_text = (
            "repos:\n  - repo: https://github.com/example-org/current-hooks\n    rev: v2.0.0\n"
        )
        root = make_tree(self, {CONFIG_NAME: config_text})
        result = self.audit(config_search_roots=str(root), fail_on_stale=True)
        self.assertEqual(result["precommit_stale_pins"], 0)

    def test_report_defaults_to_recipe_cache_dir(self) -> None:
        root = make_tree(self, {CONFIG_NAME: "repos: []\n"})
        cache_dir = self.output_dir / "cache" / "com.example.audit"
        result = self.audit(
            config_search_roots=str(root), report_path="", RECIPE_CACHE_DIR=str(cache_dir)
        )
        expected = cache_dir / "pre-commit-pin-report.json"
        self.assertEqual(result["precommit_report_path"], str(expected))
        self.assertTrue(expected.is_file())

    def test_unsubstituted_report_path_raises(self) -> None:
        root = make_tree(self, {CONFIG_NAME: "repos: []\n"})
        with self.assertRaisesRegex(ProcessorError, "report_path still holds an unsubstituted"):
            self.audit(config_search_roots=str(root), report_path="%RECIPE_CACHE_DIR%/r.json")

    def test_unwritable_report_raises_and_keeps_previous(self) -> None:
        root = make_tree(self, {CONFIG_NAME: "repos: []\n"})
        self.audit(config_search_roots=str(root))
        previous_text = self.report_path.read_text(encoding="utf-8")
        os.chmod(self.output_dir, stat.S_IRUSR | stat.S_IXUSR)
        self.addCleanup(os.chmod, self.output_dir, stat.S_IRWXU)
        expected = f"could not write {re.escape(str(self.report_path))}"
        with self.assertRaisesRegex(ProcessorError, expected):
            self.audit(config_search_roots=str(root))
        current_text = self.report_path.read_text(encoding="utf-8")
        self.assertEqual(current_text, previous_text)

    def test_report_path_that_is_a_directory_raises_without_leftovers(self) -> None:
        root = make_tree(self, {CONFIG_NAME: "repos: []\n"})
        directory_target = self.output_dir / "occupied"
        directory_target.mkdir()
        expected = f"could not write {re.escape(str(directory_target))}"
        with self.assertRaisesRegex(ProcessorError, expected):
            self.audit(config_search_roots=str(root), report_path=str(directory_target))
        leftovers = list(self.output_dir.glob("*.tmp.*"))
        self.assertEqual(leftovers, [])


class PreCommitPinAuditorStandaloneTests(unittest.TestCase):
    """README's exit-code map: 1 bad arguments, 2 nothing to audit, 3 report not written, 4 stale
    under fail_on_stale. Each run is a separate program, with no GitHub token."""

    def setUp(self) -> None:
        self.fake = start_fake_curl(self)
        route_releases(self.fake, "stale-hooks", "v1.2.0")
        stale_config = (
            "repos:\n  - repo: https://github.com/example-org/stale-hooks\n    rev: v1.0.0\n"
        )
        self.root = make_tree(self, {f"repo/{CONFIG_NAME}": stale_config})
        self.config_path = self.root / "repo" / CONFIG_NAME
        self.report_path = self.root / "report.json"

    def run_auditor(self, arguments: List[str], stdin_data: Any = None) -> Any:
        return run_standalone(self, PROCESSOR_PATH, arguments, stdin_data, block_token=True)

    def test_exit_codes(self) -> None:
        report_argument = f"report_path={self.report_path}"
        curl_argument = f"CURL_PATH={self.fake.curl_path}"
        roots_argument = f"config_search_roots={self.root}"
        # (case, arguments, exit code, text expected on stderr)
        cases: List[Tuple[str, List[str], int, bytes]] = [
            ("not key=value", ["config_search_roots"], 1, b"Illegal argument"),
            ("max_depth", [roots_argument, "max_depth=deep", report_argument], 1, b"max_depth"),
            (
                "releases_per_page",
                [roots_argument, "releases_per_page=x", report_argument, curl_argument],
                1,
                b"releases_per_page",
            ),
            ("missing path", [f"config_paths={self.root}/absent.yaml"], 2, b"do not exist"),
            ("empty root", [f"config_search_roots={self.root}/absent"], 2, b"found"),
            (
                "unsubstituted report path",
                [roots_argument, "report_path=%RECIPE_CACHE_DIR%/r.json", curl_argument],
                3,
                b"unsubstituted",
            ),
            (
                "stale under fail_on_stale",
                [roots_argument, report_argument, curl_argument, "fail_on_stale=true"],
                4,
                b"1 stale of 1 pins",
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
            f"config_paths={self.config_path}",
            f"report_path={self.report_path}",
            f"CURL_PATH={self.fake.curl_path}",
        ]
        completed = self.run_auditor(arguments)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        output = standalone_plist(completed)
        self.assertEqual(
            output["precommit_summary"],
            "1 stale of 1 pins across 1 configs (1 repos, 0 lookup errors)",
        )
        self.assertEqual(output["precommit_report_path"], str(self.report_path))

    def test_input_plist_on_stdin(self) -> None:
        inputs = {
            "config_paths": [str(self.config_path)],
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
        completed = self.run_auditor(["-h"])
        self.assertEqual(completed.returncode, 0)
        self.assertIn(b"PreCommitPinAuditor:", completed.stdout)
        self.assertFalse(self.report_path.exists())


if __name__ == "__main__":
    unittest.main()
