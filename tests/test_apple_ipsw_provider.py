"""AppleIPSWProvider against four models from Apple's Mac IPSW feed and the M1 iPad Pro's entries
from iTunes' version feed, both of 2026-12-23, served by the fake curl. The Mac feed lists
VirtualMac2,1 first, without a SHA-1."""

import copy
import plistlib
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict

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
    start_fake_curl,
)

PROCESSOR = load_processor("SharedProcessors/AppleIPSWProvider.py")
FIXTURES = FIXTURES_DIR / "apple_ipsw_provider"
FEED_PATH = FIXTURES / "com_apple_macOSIPSW.xml"
FEED: Dict[str, Any] = plistlib.loads(FEED_PATH.read_bytes())
FEED_URL = "https://mesu.apple.com/assets/macos/com_apple_macOSIPSW/com_apple_macOSIPSW.xml"
CURRENT_URL = (
    "https://updates.cdn-apple.com/2026FallFCS/b4fd2908-58c9-4027-b19b-0a631089ba22/"
    "UniversalMac_27.3.1_26C91_Restore.ipsw"
)
CURRENT_SHA1 = "5069a448777fa91c545c0175efa9fae459804ea1"
# Sections "16" and "17" of iTunes' feed, holding only the M1 iPad Pro (iPad13,4 and iPad13,8).
ITUNES_PATH = FIXTURES / "itunes_version_ipad_pro_m1.plist"
ITUNES_URL = (
    "https://itunes.apple.com/WebObjects/MZStore.woa/wa/"
    "com.apple.jingle.appserver.client.MZITunesClientCheck/version"
)
IPAD_FILENAME = "iPad_Pro_Spring_2021_27.3.1_24C101_Restore.ipsw"
IPAD_SHA1 = "a03fea1bf3d5514353b73e635d64f9aab6576578"
# 26.6.2, which Apple's Mac feed no longer lists, as ipsw.me listed it on 2026-12-28.
OLDER_URL = (
    "https://updates.cdn-apple.com/2026SummerFCS/fullrestores/140-75212/"
    "A2A24B94-1FC1-45A3-93F7-C51B02AF1F4D/UniversalMac_26.6.2_25G83_Restore.ipsw"
)


def models(feed: Dict[str, Any]) -> Dict[str, Any]:
    return feed["MobileDeviceSoftwareVersionsByVersion"]["1"]["MobileDeviceSoftwareVersions"]


class IPSWProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = start_fake_curl(self)
        add_route(self.fake, FEED_URL, FEED_PATH)
        add_route(self.fake, ITUNES_URL, ITUNES_PATH)
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.temp_path = Path(temp_dir.name)

    def run_provider(
        self, feed: Any = None, feed_route: str = FEED_URL, **inputs: Any
    ) -> Dict[str, Any]:
        """Run with inputs, after serving feed, bytes or a plist value, at feed_route if given."""
        if feed is not None:
            feed_path = self.temp_path / "feed.xml"
            feed_path.write_bytes(feed if isinstance(feed, bytes) else plistlib.dumps(feed))
            add_route(self.fake, feed_route, feed_path)
        return run_processor(PROCESSOR, {"CURL_PATH": self.fake.curl_path, "verbose": 0, **inputs})

    def test_current_ipsw(self) -> None:
        env = self.run_provider()
        self.assertEqual(
            (env["url"], env["filename"], env["version"], env["build"], env["sha1"]),
            (
                CURRENT_URL,
                "UniversalMac_27.3.1_26C91_Restore.ipsw",
                "27.3.1",
                "26C91",
                CURRENT_SHA1,
            ),
        )

    def test_sha1_comes_from_another_model(self) -> None:
        self.assertNotIn("FirmwareSHA1", models(FEED)["VirtualMac2,1"]["26C91"]["Restore"])
        self.assertEqual(self.run_provider(model="VirtualMac2,1")["sha1"], CURRENT_SHA1)

    def test_newer_version_then_more_models(self) -> None:
        feed = copy.deepcopy(FEED)
        listed = models(feed)
        # One model gets its own build of the same version: the shared build still wins.
        own_build = copy.deepcopy(listed["Mac17,2"]["26C91"])
        own_build["Restore"].update(
            {
                "BuildVersion": "26C8092",
                "FirmwareURL": "https://example.com/Own.ipsw",
                "FirmwareSHA1": "ab" * 20,
            }
        )
        listed["Mac17,2"] = {"26C8092": own_build}
        self.assertEqual(self.run_provider(feed)["build"], "26C91")
        self.assertEqual(self.run_provider(feed, model="Mac17,2")["build"], "26C8092")
        # A higher version wins even when fewer models list it.
        own_build["Restore"]["ProductVersion"] = "27.4"
        self.assertEqual(self.run_provider(feed)["version"], "27.4")

    def test_ipad_from_the_itunes_feed(self) -> None:
        # iTunes' feed numbers its sections; only the newest, "17", is read. An older section's
        # entry is given a higher version to show it is ignored.
        itunes = plistlib.loads(ITUNES_PATH.read_bytes())
        sections = itunes["MobileDeviceSoftwareVersionsByVersion"]
        older = copy.deepcopy(sections["17"]["MobileDeviceSoftwareVersions"]["iPad13,4"])
        for entry in older.values():
            restore = entry.get("Restore") or entry.get("Universal", {}).get("Restore")
            if restore:
                restore["ProductVersion"] = "99.0"
        sections["16"]["MobileDeviceSoftwareVersions"]["iPad13,4"] = older
        env = self.run_provider(itunes, feed_route=ITUNES_URL, model="iPad13,4")
        self.assertEqual(
            (env["filename"], env["version"], env["build"], env["sha1"]),
            (IPAD_FILENAME, "27.3.1", "24C101", IPAD_SHA1),
        )

    def test_feed_follows_the_model(self) -> None:
        cases = {
            "": FEED_URL,
            "Mac17,2": FEED_URL,
            "iMac21,2": FEED_URL,
            "VirtualMac2,1": FEED_URL,
            "iPad13,8": ITUNES_URL,
        }
        for model, feed_url in cases.items():
            with self.subTest(model=model):
                self.fake.log_path.write_text("", encoding="utf-8")
                env = self.run_provider(model=model)
                self.assertEqual(requested_urls(self.fake), [feed_url])
                if feed_url == ITUNES_URL:
                    self.assertEqual((env["filename"], env["sha1"]), (IPAD_FILENAME, IPAD_SHA1))
        # feed_url, when set, is read whatever the model: iTunes' feed lists no Mac.
        self.fake.log_path.write_text("", encoding="utf-8")
        with self.assertRaisesRegex(ProcessorError, "lists no IPSW for model 'Mac17,2'"):
            self.run_provider(model="Mac17,2", feed_url=ITUNES_URL)
        self.assertEqual(requested_urls(self.fake), [ITUNES_URL])

    def test_ipsw_url_skips_the_feeds(self) -> None:
        cases = {
            OLDER_URL: ("UniversalMac_26.6.2_25G83_Restore.ipsw", "26.6.2", "25G83"),
            OLDER_URL.replace("UniversalMac_26.6.2_25G83", "iPhone15,2_18.0_22A3354"): (
                "iPhone15,2_18.0_22A3354_Restore.ipsw",
                "18.0",
                "22A3354",
            ),
            # A dot in the prefix, as in Apple's iTunes feed.
            OLDER_URL.replace("UniversalMac_26.6.2_25G83", "iPhone_4.7_15.8.8_19H422"): (
                "iPhone_4.7_15.8.8_19H422_Restore.ipsw",
                "15.8.8",
                "19H422",
            ),
        }
        for ipsw_url, expected in cases.items():
            with self.subTest(ipsw_url=ipsw_url):
                env = self.run_provider(ipsw_url=ipsw_url, model="iPad13,8")
                self.assertEqual(
                    (env["url"], env["filename"], env["version"], env["build"], env["sha1"]),
                    (ipsw_url, *expected, ""),
                )
        self.assertEqual(requested_urls(self.fake), [])
        for bad_url in (
            OLDER_URL.replace("https:", "http:"),
            OLDER_URL.replace("updates.cdn-apple.com", "updates.cdn-apple.com.example.net"),
            OLDER_URL.replace("_Restore.ipsw", ".ipsw"),
        ):
            with self.subTest(bad_url=bad_url):
                with self.assertRaisesRegex(ProcessorError, "ipsw_url must be an https URL"):
                    self.run_provider(ipsw_url=bad_url)

    def test_stops_with_processor_error(self) -> None:
        with self.assertRaisesRegex(ProcessorError, "lists no IPSW for model 'Mac99,1'"):
            self.run_provider(model="Mac99,1")
        feed = copy.deepcopy(FEED)
        for builds in models(feed).values():
            for entry in builds.values():
                restore = entry.get("Restore") or entry.get("Universal", {}).get("Restore")
                restore.pop("FirmwareSHA1", None)
        with self.assertRaisesRegex(ProcessorError, "gives no SHA-1"):
            self.run_provider(feed)
        with self.assertRaisesRegex(ProcessorError, "Cannot read"):
            self.run_provider(b"<html>maintenance</html>")
        with self.assertRaisesRegex(ProcessorError, "is not a dictionary"):
            self.run_provider(plistlib.dumps(["not", "a", "feed"]))


if __name__ == "__main__":
    unittest.main()
