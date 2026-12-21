"""MAUURLandUpdateInfoProvider through the real URLGetter, with Microsoft's AutoUpdate feed served
by the fake curl from a fixture, or from a feed built here with the OS values under test."""

import json
import plistlib
import unittest
from typing import Any, Dict, List, Tuple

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
    standalone_plist,
    start_fake_curl,
)

PROCESSOR_PATH = "MSMAU/MAUURLandUpdateInfoProvider.py"
PROCESSOR_CLASS = load_processor(PROCESSOR_PATH)
FEED_FIXTURE = FIXTURES_DIR / "mau_url_and_update_info_provider" / "0409MSau04.xml"
FEED_ROOT = "https://officecdn-microsoft-com.akamaized.net/pr/C1297A47-86C4-4C1F-97FA-950631F94777"
DEFAULT_FEED_URL = f"{FEED_ROOT}/MacAutoupdate/0409MSau04.xml"
MAU_USER_AGENT = "User-Agent: Microsoft%20AutoUpdate/3.4 CFNetwork/760.2.6 Darwin/15.4.0 (x86_64)"
PACKAGE_NAME = "Microsoft_AutoUpdate_4.81.26120100_Updater.pkg"


def feed_item(min_os: Any = 0, max_os: Any = 0) -> Dict[str, Any]:
    """One feed entry with the given OS values and no UpdateBaseSearchPath."""
    return {
        "Location": "https://officecdn.example.com/pr/mau/Example_Updater.pkg",
        "Payload": "Example_Updater.pkg",
        "Title": "Microsoft AutoUpdate 4.81",
        "Short Description": "Example.",
        "Update Version": "4.81.26120100",
        "Min OS": min_os,
        "Max OS": max_os,
    }


class MAUURLandUpdateInfoProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = start_fake_curl(self)
        self.env: Dict[str, Any] = {"CURL_PATH": self.fake.curl_path}

    def provide(self, **inputs: Any) -> Dict[str, Any]:
        env = {**self.env, **inputs}
        return run_processor(PROCESSOR_CLASS, env)

    def route_feed(self, *items: Dict[str, Any]) -> None:
        feed = plistlib.dumps(list(items))
        add_route(self.fake, DEFAULT_FEED_URL, feed)

    def test_newest_item_outputs(self) -> None:
        add_route(self.fake, DEFAULT_FEED_URL, FEED_FIXTURE)
        result = self.provide()
        package_url = f"https://officecdn.example.com/pr/mau/{PACKAGE_NAME}"
        self.assertEqual(result["url"], package_url)
        self.assertEqual(result["pkg_name"], PACKAGE_NAME)
        self.assertEqual(result["version"], "4.81.26120100")
        self.assertEqual(result["display_name"], "Microsoft AutoUpdate 4.81")
        app_path = "/Library/Application Support/Microsoft/MAU2.0/Microsoft AutoUpdate.app"
        expected_pkginfo = {
            "description": "<html>Fixes and performance improvements.</html>",
            "display_name": "Microsoft AutoUpdate 4.81",
            "version": "4.81.26120100",
            "minimum_os_version": "10.5.8",
            "installs": [
                {
                    "CFBundleShortVersionString": "4.81.26120100",
                    "CFBundleVersion": "4.81.26120100",
                    "path": f"{app_path}/Contents/Info.plist",
                    "type": "bundle",
                    "version_comparison_key": "CFBundleShortVersionString",
                }
            ],
            "name": "Microsoft Auto Update",
        }
        self.assertEqual(result["additional_pkginfo"], expected_pkginfo)

    def test_sends_mau_user_agent(self) -> None:
        add_route(self.fake, DEFAULT_FEED_URL, FEED_FIXTURE)
        self.provide()
        log_text = self.fake.log_path.read_text(encoding="utf-8")
        request = json.loads(log_text)
        self.assertIn(MAU_USER_AGENT, request["headers"])

    def test_culture_code_and_base_url(self) -> None:
        french_feed = f"{FEED_ROOT}/MacAutoupdate/040CMSau04.xml"
        custom_feed = "https://mirror.corp.example.com/mau/feed.xml"
        add_route(self.fake, french_feed, FEED_FIXTURE)
        add_route(self.fake, custom_feed, FEED_FIXTURE)
        self.provide(culture_code="040C")
        self.provide(base_url=custom_feed, culture_code="040C")
        urls = requested_urls(self.fake)
        self.assertEqual(urls, [french_feed, custom_feed])

    def test_munki_update_name_and_default_app_path(self) -> None:
        item = feed_item()
        self.route_feed(item)
        result = self.provide(munki_update_name="MicrosoftAutoUpdate")
        pkginfo = result["additional_pkginfo"]
        self.assertEqual(pkginfo["name"], "MicrosoftAutoUpdate")
        default_path = "/Library/Application Support/Microsoft/MAU2.0/Contents/Info.plist"
        self.assertEqual(pkginfo["installs"][0]["path"], default_path)
        self.assertNotIn("minimum_os_version", pkginfo)
        self.assertNotIn("maximum_os_version", pkginfo)

    def test_os_version_encodings(self) -> None:
        # (case, Min OS, Max OS, minimum_os_version, maximum_os_version; "" means unset)
        cases: List[Tuple[str, Any, Any, str, str]] = [
            ("integer", 4184, 0, "10.5.8", ""),
            ("hex string", "0x1058", "0x10E3", "10.5.8", "10.14.3"),
            ("hex minor above 9", "0x10F", 0, "10.15.0", ""),
            ("single digit", "0x1", 0, "1.0.0", ""),
            ("two digits", "0x11", "0x10", "11.0.0", "10.0.0"),
        ]
        for case, min_os, max_os, expected_min, expected_max in cases:
            with self.subTest(case):
                item = feed_item(min_os, max_os)
                self.route_feed(item)
                result = self.provide()
                pkginfo = result["additional_pkginfo"]
                minimum = pkginfo.get("minimum_os_version", "")
                maximum = pkginfo.get("maximum_os_version", "")
                self.assertEqual((minimum, maximum), (expected_min, expected_max))

    def test_bad_hex_os_value_raises(self) -> None:
        item = feed_item(min_os="0xZZ")
        self.route_feed(item)
        with self.assertRaisesRegex(ProcessorError, "Unexpected value in version: 0xZZ"):
            self.provide()

    @unittest.expectedFailure
    def test_non_hex_os_string_raises_processor_error(self) -> None:
        # Defect: a string without 0x never sets version_str, so UnboundLocalError escapes
        # where the function's own "Unexpected value" ProcessorError was meant to.
        item = feed_item(min_os="10.15")
        self.route_feed(item)
        with self.assertRaisesRegex(ProcessorError, "Unexpected value in version: 10.15"):
            self.provide()

    def test_download_failure_raises(self) -> None:
        add_route(self.fake, DEFAULT_FEED_URL, exit_code=6)
        with self.assertRaisesRegex(ProcessorError, f"Can't download {DEFAULT_FEED_URL}"):
            self.provide()

    @unittest.expectedFailure
    def test_feed_that_is_not_a_plist_raises_processor_error(self) -> None:
        # Defect: the feed is parsed outside any try, so README's "broken xml in the feed"
        # escapes as plistlib's own exception rather than a ProcessorError.
        add_route(self.fake, DEFAULT_FEED_URL, "<html>Service Unavailable</html>")
        with self.assertRaises(ProcessorError):
            self.provide()


class MAUURLandUpdateInfoProviderStandaloneTests(unittest.TestCase):
    """Run standalone it prints the output plist and exits 0, or exits 10 on a ProcessorError."""

    def test_exit_codes(self) -> None:
        fake = start_fake_curl(self)
        add_route(fake, DEFAULT_FEED_URL, FEED_FIXTURE)
        provided = run_standalone(self, PROCESSOR_PATH, [f"CURL_PATH={fake.curl_path}"])
        self.assertEqual(provided.returncode, 0, provided.stderr)
        output = standalone_plist(provided)
        self.assertEqual(output["version"], "4.81.26120100")
        offline_feed = "https://mirror.corp.example.com/offline.xml"
        add_route(fake, offline_feed, exit_code=6)
        arguments = [f"CURL_PATH={fake.curl_path}", f"base_url={offline_feed}"]
        offline = run_standalone(self, PROCESSOR_PATH, arguments)
        self.assertEqual(offline.returncode, 10)
        self.assertIn(b"Can't download", offline.stderr)


if __name__ == "__main__":
    unittest.main()
