"""GitHubLatestStableProvider through the real GitHubSession, with GitHub's API answered by the
fake curl from tables of releases and tags."""

import contextlib
import io
import json
import os
import unittest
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

PROCESSOR_PATH = "SharedProcessors/GitHubLatestStableProvider.py"
PROCESSOR_CLASS = load_processor(PROCESSOR_PATH)
REPO = "example-org/example-tool"
RELEASES_URL = f"https://api.github.com/repos/{REPO}/releases?per_page=50"
TAGS_URL = f"https://api.github.com/repos/{REPO}/tags?per_page=50"
RELEASES_FIXTURE = FIXTURES_DIR / "github_latest_stable_provider" / "releases_with_assets.json"
ASSET_DOWNLOAD_ROOT = f"https://github.com/{REPO}/releases/download"


def release(tag: str, prerelease: bool = False, draft: bool = False) -> Dict[str, Any]:
    """One /releases entry, without assets."""
    return {"tag_name": tag, "prerelease": prerelease, "draft": draft, "assets": []}


def route_json(fake: FakeCurl, url: str, payload: Any, status: int = 200) -> None:
    body = json.dumps(payload)
    add_route(fake, url, body, status=status)


def route_tags(fake: FakeCurl, *names: str) -> None:
    """Answers /tags with names, in the order given."""
    # One {"name": tag} object per tag, the shape GitHub's /tags returns.
    payload = [{"name": name} for name in names]
    route_json(fake, TAGS_URL, payload)


# (case, /releases payload, winning tag, version). Tag shape is checked alongside GitHub's flag.
RELEASE_SHAPE_CASES: List[Tuple[str, List[Dict[str, Any]], str, str]] = [
    ("9.0.0b5 flagged stable is a beta", [release("9.0.0b5"), release("8.0.1")], "8.0.1", "8.0.1"),
    ("-rc1 is a prerelease", [release("v1.0.0-rc1"), release("v0.9.0")], "v0.9.0", "0.9.0"),
    ("flag alone", [release("v2.0.0", prerelease=True), release("v1.9.0")], "v1.9.0", "1.9.0"),
    (
        "-alpine is a variant",
        [release("v2.1.0-alpine"), release("v2.0.0")],
        "v2.1.0-alpine",
        "2.1.0",
    ),
    ("-arm64 is a variant", [release("v3.1.0-arm64"), release("v3.0.0")], "v3.1.0-arm64", "3.1.0"),
    ("-amd64 is a variant", [release("v3.2.0-amd64"), release("v3.0.0")], "v3.2.0-amd64", "3.2.0"),
    ("-apple is a variant", [release("v3.3.0-apple"), release("v3.0.0")], "v3.3.0-apple", "3.3.0"),
    ("-bookworm", [release("v3.4.0-bookworm"), release("v3.0.0")], "v3.4.0-bookworm", "3.4.0"),
    (
        "-build2 is a variant",
        [release("v3.5.0-build2"), release("v3.0.0")],
        "v3.5.0-build2",
        "3.5.0",
    ),
    (
        "-prefix is not -pre",
        [release("v4.0.0-prefix"), release("v3.9.0")],
        "v4.0.0-prefix",
        "4.0.0",
    ),
    ("-beta.2", [release("v2.0.0-beta.2"), release("v1.8.0")], "v1.8.0", "1.8.0"),
    (".dev3", [release("v1.1.0.dev3"), release("v1.0.0")], "v1.0.0", "1.0.0"),
    ("_alpha", [release("v1.0.0_alpha"), release("v0.8.0")], "v0.8.0", "0.8.0"),
    ("-preview1", [release("v3.0.0-preview1"), release("v2.9.0")], "v2.9.0", "2.9.0"),
    ("-next.1", [release("v5.0.0-next.1"), release("v4.4.0")], "v4.4.0", "4.4.0"),
    ("26.5.1 has no v", [release("26.5.1"), release("26.4.0")], "26.5.1", "26.5.1"),
    (
        "highest wins over a later backport",
        [release("v5.4.3"), release("v6.0.0"), release("v5.4.2")],
        "v6.0.0",
        "6.0.0",
    ),
    ("drafts are skipped", [release("v7.0.0", draft=True), release("v6.9.0")], "v6.9.0", "6.9.0"),
    ("no number in tag", [release("nightly"), release("v1.2.3")], "v1.2.3", "1.2.3"),
]

# (case, /tags names, winning tag, version) for repos that publish tags and no Releases.
TAG_SHAPE_CASES: List[Tuple[str, List[str], str, str]] = [
    (
        "v0.11.0.1-1 rebuild is stable and wins the tie",
        ["v0.11.0.1", "v0.11.0.1-1", "v0.10.0.1"],
        "v0.11.0.1-1",
        "0.11.0.1",
    ),
    ("mirror tags have no v", ["26.4.0", "26.5.1", "26.5.0"], "26.5.1", "26.5.1"),
    ("rc right after a digit", ["v1.20.0rc1", "v1.19.1"], "v1.19.1", "1.19.1"),
]


class GitHubLatestStableProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = start_fake_curl(self)
        block_github_token(self)
        self.env: Dict[str, Any] = {"github_repo": REPO, "CURL_PATH": self.fake.curl_path}

    def resolve(self, **inputs: Any) -> Dict[str, Any]:
        env = {**self.env, **inputs}
        return run_processor(PROCESSOR_CLASS, env)

    def test_release_tag_shapes(self) -> None:
        for case, releases, expected_tag, expected_version in RELEASE_SHAPE_CASES:
            with self.subTest(case):
                route_json(self.fake, RELEASES_URL, releases)
                result = self.resolve()
                self.assertEqual(result["tag"], expected_tag)
                self.assertEqual(result["version"], expected_version)
                self.assertEqual(result["latest_stable_source"], "releases")

    def test_tag_shapes_when_no_releases(self) -> None:
        route_json(self.fake, RELEASES_URL, [])
        for case, tags, expected_tag, expected_version in TAG_SHAPE_CASES:
            with self.subTest(case):
                route_tags(self.fake, *tags)
                result = self.resolve()
                self.assertEqual(result["tag"], expected_tag)
                self.assertEqual(result["version"], expected_version)
                self.assertEqual(result["latest_stable_source"], "tags")
                self.assertEqual(result["published_at"], "")

    def test_releases_404_falls_back_to_tags(self) -> None:
        route_json(self.fake, RELEASES_URL, {"message": "Not Found"}, status=404)
        route_tags(self.fake, "v1.4.0", "v1.3.2")
        # An override left empty, as an unset %VARIABLE% substitutes, means the default: on.
        result = self.resolve(allow_tags_fallback="")
        urls = requested_urls(self.fake)
        self.assertEqual((result["tag"], result["latest_stable_source"]), ("v1.4.0", "tags"))
        self.assertEqual(urls, [RELEASES_URL, TAGS_URL])

    def test_releases_answer_without_asking_for_tags(self) -> None:
        add_route(self.fake, RELEASES_URL, RELEASES_FIXTURE)
        result = self.resolve()
        self.assertEqual((result["tag"], result["version"]), ("v2.0.1", "2.0.1"))
        urls = requested_urls(self.fake)
        self.assertEqual(result["published_at"], "2026-11-02T09:30:00Z")
        self.assertEqual(urls, [RELEASES_URL])

    def test_tags_fallback_off_raises(self) -> None:
        route_json(self.fake, RELEASES_URL, [])
        for setting in (False, "false", "no"):
            with self.subTest(setting=setting):
                with self.assertRaisesRegex(
                    ProcessorError, "publishes no Releases and allow_tags_fallback is off"
                ):
                    self.resolve(allow_tags_fallback=setting)
        urls = requested_urls(self.fake)
        self.assertNotIn(TAGS_URL, urls)

    def test_neither_releases_nor_tags_raises(self) -> None:
        route_json(self.fake, RELEASES_URL, [])
        route_json(self.fake, TAGS_URL, [])
        with self.assertRaisesRegex(ProcessorError, f"{REPO} has neither Releases nor tags"):
            self.resolve()

    def test_github_error_status_raises(self) -> None:
        for status in (403, 500):
            with self.subTest(status=status):
                route_json(self.fake, RELEASES_URL, {"message": "rate limited"}, status=status)
                expected = f"GitHub returned {status} for /repos/{REPO}/releases\\?per_page=50"
                with self.assertRaisesRegex(ProcessorError, expected):
                    self.resolve()

    def test_network_failure_raises(self) -> None:
        add_route(self.fake, RELEASES_URL, exit_code=6)
        with self.assertRaisesRegex(ProcessorError, r"\(6\)"):
            self.resolve()

    def test_include_prereleases(self) -> None:
        releases = [release("9.0.0b5"), release("8.0.1")]
        route_json(self.fake, RELEASES_URL, releases)
        result = self.resolve(include_prereleases="true")
        self.assertEqual(result["tag"], "9.0.0b5")

    def test_version_prefix_holds_one_line(self) -> None:
        releases = [release("v7.0.0"), release("v6.5.2"), release("v6.4.0")]
        route_json(self.fake, RELEASES_URL, releases)
        result = self.resolve(version_prefix="6.")
        self.assertEqual((result["tag"], result["version"]), ("v6.5.2", "6.5.2"))

    def test_tag_regex_selects_one_product(self) -> None:
        releases = [release("sdk/v3.0.0"), release("cli/v2.0.0"), release("cli/v1.9.0")]
        route_json(self.fake, RELEASES_URL, releases)
        result = self.resolve(tag_regex="^cli/v")
        self.assertEqual((result["tag"], result["version"]), ("cli/v2.0.0", "2.0.0"))

    def test_invalid_tag_regex_raises_processor_error(self) -> None:
        releases = [release("v1.0.0")]
        route_json(self.fake, RELEASES_URL, releases)
        with self.assertRaisesRegex(ProcessorError, "Invalid tag_regex: "):
            self.resolve(tag_regex="(")

    def test_nothing_survives_filtering(self) -> None:
        releases = [release("v2.0.0-rc1"), release("v1.0.0", prerelease=True)]
        route_json(self.fake, RELEASES_URL, releases)
        expected = (
            f"No stable version of {REPO} survived filtering "
            r"\(prereleases excluded, prefix '', tag_regex ''\)"
        )
        with self.assertRaisesRegex(ProcessorError, expected):
            self.resolve()
        with self.assertRaisesRegex(ProcessorError, "prereleases included, prefix '9.'"):
            self.resolve(include_prereleases=True, version_prefix="9.")

    def test_asset_regex_sets_download_outputs(self) -> None:
        add_route(self.fake, RELEASES_URL, RELEASES_FIXTURE)
        result = self.resolve(asset_regex=r"darwin_arm64\.tar\.gz$")
        filename = "example-tool_2.0.1_darwin_arm64.tar.gz"
        self.assertEqual(result["asset_filename"], filename)
        self.assertEqual(result["url"], f"{ASSET_DOWNLOAD_ROOT}/v2.0.1/{filename}")
        api_asset = f"https://api.github.com/repos/{REPO}/releases/assets/2002"
        self.assertEqual(result["asset_url"], api_asset)

    def test_no_matching_asset_lists_assets_present(self) -> None:
        add_route(self.fake, RELEASES_URL, RELEASES_FIXTURE)
        expected = (
            f"No asset of {REPO} v2.0.1 matched 'windows'. Assets present: "
            "example-tool_2.0.1_checksums.txt, example-tool_2.0.1_darwin_amd64.tar.gz"
        )
        with self.assertRaisesRegex(ProcessorError, expected):
            self.resolve(asset_regex="windows")

    def test_invalid_asset_regex_raises(self) -> None:
        add_route(self.fake, RELEASES_URL, RELEASES_FIXTURE)
        with self.assertRaisesRegex(ProcessorError, "Invalid asset_regex: "):
            self.resolve(asset_regex="(")

    def test_asset_less_release_with_asset_regex_raises(self) -> None:
        releases = [release("v1.25.1")]
        route_json(self.fake, RELEASES_URL, releases)
        expected = f"{REPO} v1.25.1 has no release assets, so asset_regex 'pkg' cannot match"
        with self.assertRaisesRegex(ProcessorError, expected):
            self.resolve(asset_regex="pkg")

    def test_tag_only_project_with_asset_regex_raises(self) -> None:
        route_json(self.fake, RELEASES_URL, [])
        route_tags(self.fake, "v1.0.0")
        with self.assertRaisesRegex(ProcessorError, "Tag-only projects have nothing to download"):
            self.resolve(asset_regex="pkg")

    def test_asset_less_release_version_only(self) -> None:
        releases = [release("v1.25.1")]
        route_json(self.fake, RELEASES_URL, releases)
        # Values an earlier recipe step left behind must not survive a version-only lookup.
        stale_outputs = {
            "url": "https://example.com/old.pkg",
            "asset_url": "x",
            "asset_filename": "y",
        }
        result = self.resolve(**stale_outputs)
        self.assertEqual((result["tag"], result["version"]), ("v1.25.1", "1.25.1"))
        for unset in ("url", "asset_url", "asset_filename"):
            self.assertNotIn(unset, result)

    def test_per_page_and_enterprise_base_url(self) -> None:
        api_base = "https://github.corp.example.com/api/v3"
        releases_url = f"{api_base}/repos/{REPO}/releases?per_page=7"
        releases = [release("v1.0.0")]
        route_json(self.fake, releases_url, releases)
        result = self.resolve(GITHUB_URL=api_base, releases_per_page="7")
        urls = requested_urls(self.fake)
        self.assertEqual(result["tag"], "v1.0.0")
        self.assertEqual(urls, [releases_url])

    def test_bad_per_page_is_a_processor_error(self) -> None:
        with self.assertRaisesRegex(ProcessorError, "releases_per_page must be a whole number"):
            self.resolve(releases_per_page="abc")
        for not_whole in (3.5, True, False, 0, "0", -5):
            with self.subTest(releases_per_page=not_whole):
                with self.assertRaisesRegex(ProcessorError, "must be a whole number"):
                    self.resolve(releases_per_page=not_whole)

    def test_tied_versions_warn_and_take_highest_tag(self) -> None:
        route_json(self.fake, RELEASES_URL, [])
        route_tags(self.fake, "v0.11.0.1-1", "v0.11.0.1")
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            result = self.resolve(verbose=1)
        printed_text = printed.getvalue()
        warning = (
            "WARNING: 2 tags carry version 0.11.0.1 (v0.11.0.1, v0.11.0.1-1); took v0.11.0.1-1"
        )
        self.assertEqual(result["tag"], "v0.11.0.1-1")
        self.assertIn(warning, printed_text)

    def test_release_beats_its_own_prerelease(self) -> None:
        # Both tags carry version 1.0.0; the -rc1 tag sorts higher as a string.
        route_json(self.fake, RELEASES_URL, [release("v1.0.0"), release("v1.0.0-rc1", True)])
        result = self.resolve(include_prereleases="true")
        self.assertEqual(result["tag"], "v1.0.0")

    def test_rc10_beats_rc9(self) -> None:
        releases = [release("v2.0.0-rc.9", True), release("v2.0.0-rc.10", True)]
        route_json(self.fake, RELEASES_URL, releases)
        result = self.resolve(include_prereleases="true")
        self.assertEqual(result["tag"], "v2.0.0-rc.10")

    def test_rc10_beats_rc2_when_prefixes_differ(self) -> None:
        # Whole tags would rank "v..." above "1..."; only the suffixes may decide.
        releases = [release("v1.2.3-rc.2", True), release("1.2.3-rc.10", True)]
        route_json(self.fake, RELEASES_URL, releases)
        result = self.resolve(include_prereleases="true")
        self.assertEqual(result["tag"], "1.2.3-rc.10")

    def test_suffix_decides_between_equal_versions(self) -> None:
        # 1.0 and 1.0.0 compare equal; whole-tag comparison would put "-" above the extra 0.
        releases = [release("v1.0.0-rc.10", True), release("v1.0-rc.9", True)]
        route_json(self.fake, RELEASES_URL, releases)
        result = self.resolve(include_prereleases="true")
        self.assertEqual(result["tag"], "v1.0.0-rc.10")

    def test_missing_github_repo_raises(self) -> None:
        with self.assertRaisesRegex(
            ProcessorError, "GitHubLatestStableProvider requires github_repo"
        ):
            run_processor(PROCESSOR_CLASS, {"CURL_PATH": self.fake.curl_path})


class GitHubLatestStableProviderStandaloneTests(unittest.TestCase):
    """README: run standalone it prints the output plist and exits 0, or exits 10."""

    def setUp(self) -> None:
        self.fake = start_fake_curl(self)

    def test_prints_output_plist(self) -> None:
        route_json(self.fake, RELEASES_URL, [])
        route_tags(self.fake, "26.5.1", "26.5.0")
        arguments = [f"github_repo={REPO}", f"CURL_PATH={self.fake.curl_path}"]
        completed = run_standalone(self, PROCESSOR_PATH, arguments, block_token=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        output = standalone_plist(completed)
        self.assertEqual((output["tag"], output["version"]), ("26.5.1", "26.5.1"))
        self.assertEqual(output["latest_stable_source"], "tags")

    def test_processor_error_exits_10(self) -> None:
        releases = [release("v1.0.0-rc1")]
        route_json(self.fake, RELEASES_URL, releases)
        arguments = [f"github_repo={REPO}", f"CURL_PATH={self.fake.curl_path}"]
        completed = run_standalone(self, PROCESSOR_PATH, arguments, block_token=True)
        self.assertEqual(completed.returncode, 10)
        self.assertIn(b"survived filtering", completed.stderr)

    def test_environment_variables_are_not_inputs(self) -> None:
        with mock.patch.dict(os.environ, {"github_repo": REPO}):
            completed = run_standalone(self, PROCESSOR_PATH, [], block_token=True)
        self.assertEqual(completed.returncode, 10)
        urls = requested_urls(self.fake)
        self.assertIn(b"requires github_repo", completed.stderr)
        self.assertEqual(urls, [])


if __name__ == "__main__":
    unittest.main()
