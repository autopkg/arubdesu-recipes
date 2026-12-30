"""AppleSoftwareUpdateCatalogProvider against a trimmed copy of Apple's merged macOS 27 catalog from
2026-12-18 and the real English .dist files of the products in it, trimmed of license and
description text. The catalog fetch runs against the fake curl, which answers If-Modified-Since
with 304 and ignores If-None-Match, as swscan.apple.com does."""

import copy
import email.utils
import gzip
import os
import plistlib
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from unittest import mock

# pyright: reportMissingImports=false
from autopkglib import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    ProcessorError,
)

from tests.support import (
    FIXTURES_DIR,
    FakeCurl,
    add_route,
    load_processor,
    logged_requests,
    requested_urls,
    run_processor,
    run_standalone,
    standalone_plist,
    start_fake_curl,
)

PROVIDER_PATH = "SharedProcessors/AppleSoftwareUpdateCatalogProvider.py"
PROVIDER = load_processor(PROVIDER_PATH)
CATALOG_FIXTURES = FIXTURES_DIR / "apple_software_update"
CATALOG_PATH = CATALOG_FIXTURES / "catalog.plist"
CATALOG: Dict[str, Any] = plistlib.loads(CATALOG_PATH.read_bytes())
CATALOG_URL = (
    "https://swscan.apple.com/content/catalogs/others/index-27-26-15-14-13-12-10.16-10.15-10.14-"
    "10.13-10.12-10.11-10.10-10.9-mountainlion-lion-snowleopard-leopard.merged-1.sucatalog.gz"
)
OTHER_CATALOG_URL = (
    "https://swscan.apple.com/content/catalogs/others/index-15-14-13-12-10.16-10.15-10.14-"
    "10.13-10.12-10.11-10.10-10.9-mountainlion-lion-snowleopard-leopard.merged-1.sucatalog.gz"
)
# 2026-12-18 03:45:02 UTC, the merged catalog's Last-Modified when the fixture was taken.
CATALOG_LAST_MODIFIED = 1797565502.0
CATALOG_ETAG = '"FF1A425BED549FD724D05CB26741277A"'
CACHED_CATALOG = Path("downloads") / "software-update-catalog.sucatalog.gz"
SELECTION_RECORD = "apple_software_update_selection.plist"
CLT_INPUTS = {
    "package_regex": r"CLTools_Executables(_Universal)?\.pkg",
    "pkg_ref_id": "com.apple.pkg.CLTools_Executables",
    "title_contains": "Command Line Tools",
}
# A .dist with neither <auxinfo>, a matching pkg-ref nor SU_VERS: it names no version.
VERSIONLESS_DIST = """<?xml version="1.0" encoding="utf-8"?>
<installer-gui-script minSpecVersion="2">
    <title>SU_TITLE</title>
    <choice id="su"><pkg-ref id="Example"/></choice>
    <pkg-ref id="Example">Example.pkg</pkg-ref>
    <localization><strings language="English">"SU_TITLE" = "Example";
</strings></localization>
</installer-gui-script>
"""


def english_dist_url(product_key: str) -> str:
    return CATALOG["Products"][product_key]["Distributions"]["English"]


def dist_fixture(product_key: str) -> Path:
    return CATALOG_FIXTURES / "dists" / f"{product_key}.English.dist"


def route_dists(fake: FakeCurl) -> None:
    """Every fixture product's English .dist, at its real URL."""
    for product_key in CATALOG["Products"]:
        add_route(fake, english_dist_url(product_key), dist_fixture(product_key))


def catalog_with(products: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """The fixture catalog holding only products, each a product dict."""
    trimmed = copy.deepcopy(CATALOG)
    trimmed["Products"] = products
    return trimmed


class CatalogProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = start_fake_curl(self)
        route_dists(self.fake)
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.cache_dir = Path(temp_dir.name)

    def run_provider(
        self, inputs: Optional[Dict[str, Any]] = None, /, **keyword_inputs: Any
    ) -> Dict[str, Any]:
        env = {
            "catalog_path": str(CATALOG_PATH),
            "RECIPE_CACHE_DIR": str(self.cache_dir),
            "CURL_PATH": self.fake.curl_path,
            "verbose": 0,
        }
        return run_processor(PROVIDER, {**env, **(inputs or {}), **keyword_inputs})

    def write_catalog(self, catalog: Dict[str, Any]) -> str:
        catalog_path = self.cache_dir / "test-catalog.plist"
        catalog_path.write_bytes(plistlib.dumps(catalog))
        return str(catalog_path)

    def test_apple_silicon_from_major_limits_only_that_line(self) -> None:
        # The macOS 27 installer's .dist has no hostArchitectures; its payload is arm64 only.
        env = self.run_provider(
            package_filename="InstallAssistant.pkg", apple_silicon_from_major="27"
        )
        self.assertEqual(
            env["additional_pkginfo"],
            {"minimum_os_version": "11.0", "supported_architectures": ["arm64"]},
        )
        env = self.run_provider(
            package_filename="InstallAssistant.pkg",
            apple_silicon_from_major="27",
            major_version="26",
        )
        self.assertEqual(env["version"].split(".")[0], "26")
        self.assertNotIn("supported_architectures", env["additional_pkginfo"])
        # A value that is not a whole number is refused, not ignored, and a padded one is read.
        for not_whole in ("27.0", "twenty"):
            with self.subTest(apple_silicon_from_major=not_whole):
                with self.assertRaisesRegex(ProcessorError, "must be a whole number"):
                    self.run_provider(
                        package_filename="InstallAssistant.pkg", apple_silicon_from_major=not_whole
                    )
        env = self.run_provider(
            package_filename="InstallAssistant.pkg", apple_silicon_from_major=" 27 "
        )
        self.assertEqual(env["additional_pkginfo"]["supported_architectures"], ["arm64"])

    def test_installer_is_highest_version_not_newest_post(self) -> None:
        env = self.run_provider(package_filename="InstallAssistant.pkg")
        # Tahoe 26.7.4 and Sequoia 15.8.4 were posted minutes after 27.3 and still lose.
        self.assertEqual(
            (env["title"], env["version"], env["build"], env["product_key"]),
            ("macOS 27 Golden Gate", "27.3", "26C62", "142-81311"),
        )
        self.assertEqual(env["package_filename"], "InstallAssistant.pkg")
        # Installer .dist files have no SU_VERS, so display_version is version.
        self.assertEqual(env["display_version"], "27.3")
        self.assertEqual(env["additional_pkginfo"], {"minimum_os_version": "11.0"})
        self.assertEqual((env["maximum_os_version"], env["host_architectures"]), ("", ""))
        self.assertEqual(env["post_date"], "2026-12-14T18:20:46")
        self.assertEqual(env["dist_url"], english_dist_url("142-81311"))
        # The product's installer package entry in the catalog.
        installer = next(
            package
            for package in CATALOG["Products"]["142-81311"]["Packages"]
            if package["URL"].endswith("/InstallAssistant.pkg")
        )
        self.assertEqual((env["url"], env["package_size"]), (installer["URL"], installer["Size"]))
        self.assertNotIn("apple_software_update_catalog_provider_summary_result", env)

    def test_installer_major_version(self) -> None:
        expected = {"26": ("26.7.4", "25G429", "10.15"), "15": ("15.8.4", "24H326", "10.13")}
        for major_version, (version, build, minimum_os) in expected.items():
            with self.subTest(major_version=major_version):
                env = self.run_provider(
                    package_filename="InstallAssistant.pkg", major_version=major_version
                )
                self.assertEqual(
                    (env["version"], env["build"], env["minimum_os_version"]),
                    (version, build, minimum_os),
                )

    def test_equal_versions_newer_post_date_wins(self) -> None:
        sequoia = CATALOG["Products"]["142-73801"]
        reposted = copy.deepcopy(sequoia)
        reposted["PostDate"] = sequoia["PostDate"].replace(year=2027)
        reposted["Distributions"]["English"] = "https://swdist.apple.com/reposted.English.dist"
        add_route(self.fake, reposted["Distributions"]["English"], dist_fixture("142-73801"))
        for order in (("142-73801", "000-00001"), ("000-00001", "142-73801")):
            with self.subTest(order=order):
                # The same two products in either catalog order.
                products = {key: sequoia if key == "142-73801" else reposted for key in order}
                env = self.run_provider(
                    catalog_path=self.write_catalog(catalog_with(products)),
                    package_filename="InstallAssistant.pkg",
                )
                self.assertEqual(env["product_key"], "000-00001")

    def test_equal_versions_build_for_more_macs_wins(self) -> None:
        # As with 27.2.1: 142-52990 for every supported Mac, then 142-52625, the same version
        # for two models, posted 4 minutes later.
        general = CATALOG["Products"]["142-81311"]
        device_specific = copy.deepcopy(general)
        device_specific["PostDate"] = general["PostDate"].replace(year=2027)
        device_specific["Distributions"]["English"] = "https://swdist.apple.com/device.English.dist"
        general_dist = dist_fixture("142-81311").read_text(encoding="utf-8")
        device_dist = self.cache_dir / "device.English.dist"
        # The general .dist with its supportedDeviceIDs list cut down to two models.
        device_dist.write_text(
            re.sub(
                r"var supportedDeviceIDs = \[[^\]]*\]",
                "var supportedDeviceIDs = ['J833ctAP', 'J804AP']",
                general_dist,
            ),
            encoding="utf-8",
        )
        add_route(self.fake, device_specific["Distributions"]["English"], device_dist)
        products = {"142-81311": general, "000-00002": device_specific}
        env = self.run_provider(
            catalog_path=self.write_catalog(catalog_with(products)),
            package_filename="InstallAssistant.pkg",
        )
        self.assertEqual(env["product_key"], "142-81311")
        self.assertNotIn("supported_hardware", env)

    def test_command_line_tools_newest_line(self) -> None:
        env = self.run_provider(CLT_INPUTS)
        self.assertEqual(
            (env["title"], env["version"], env["display_version"], env["build"]),
            ("Command Line Tools for Xcode 27.3", "27.3.0.0.1796019205", "27.3", ""),
        )
        self.assertEqual(
            (env["product_key"], env["package_filename"]), ("142-28105", "CLTools_Executables.pkg")
        )
        self.assertEqual(
            env["additional_pkginfo"],
            {
                "minimum_os_version": "26.6",
                "maximum_os_version": "27.99",
                "supported_architectures": ["arm64"],
            },
        )
        catalog_packages = CATALOG["Products"]["142-28105"]["Packages"]
        # What the downloader is handed for every package in the product.
        expected_packages = [
            {
                "url": package["URL"],
                "filename": package["URL"].rsplit("/", 1)[1],
                "size": package["Size"],
                "digest": package["Digest"],
            }
            for package in catalog_packages
        ]
        self.assertEqual(env["product_packages"], expected_packages)
        self.assertEqual(len(expected_packages), 9)

    def test_command_line_tools_lines(self) -> None:
        # The README's table of lines on the 2026-12-17 catalog.
        expected = {
            "27": ("27.3.0.0.1796019205", "27.3", "26.6", "27.99", "arm64", 9),
            "26": ("26.6.0.0.1781586589", "26.6", "26.2", "26.99", "x86_64,arm64", 9),
            "16": ("16.4.0.0.1.1747106510", "16.4", "15.3", "15.99", "x86_64,arm64", 9),
            "15": ("15.3.0.0.1.1708646388", "15.3", "14.0", "15.3.99", "x86_64,arm64", 5),
        }
        for major_version, outputs in expected.items():
            with self.subTest(major_version=major_version):
                env = self.run_provider(CLT_INPUTS, major_version=major_version)
                self.assertEqual(
                    (
                        env["version"],
                        env["display_version"],
                        env["minimum_os_version"],
                        env["maximum_os_version"],
                        env["host_architectures"],
                        len(env["product_packages"]),
                    ),
                    outputs,
                )

    def test_universal_tools_package_for_the_26_line(self) -> None:
        env = self.run_provider(CLT_INPUTS, major_version="26")
        self.assertEqual(
            (env["product_key"], env["package_filename"]),
            ("140-17812", "CLTools_Executables_Universal.pkg"),
        )
        self.assertTrue(env["url"].endswith("/CLTools_Executables_Universal.pkg"))
        # The product's package names, without CLTools_Executables.pkg.
        filenames = {package["filename"] for package in env["product_packages"]}
        self.assertIn("CLTools_Executables_Universal.pkg", filenames)
        self.assertNotIn("CLTools_Executables.pkg", filenames)
        self.assertEqual(env["additional_pkginfo"]["supported_architectures"], ["x86_64", "arm64"])

    def test_package_filename_is_an_exact_match(self) -> None:
        inputs = {**CLT_INPUTS, "package_regex": ""}
        with self.assertRaisesRegex(ProcessorError, "No product carries CLTools_Executables.pkg"):
            self.run_provider(
                inputs, package_filename="CLTools_Executables.pkg", major_version="26"
            )
        with self.assertRaisesRegex(ProcessorError, "No product carries CLTools_Executables "):
            self.run_provider(inputs, package_filename="CLTools_Executables")

    def test_package_regex_must_match_the_whole_name(self) -> None:
        for pattern in ("CLTools_Executables", r"Executables\.pkg", "LTools_Executables.pkg"):
            with self.subTest(pattern=pattern):
                message = re.escape(f"a package matching {pattern} ")
                with self.assertRaisesRegex(ProcessorError, message):
                    self.run_provider(CLT_INPUTS, package_regex=pattern)
        # No .dist is fetched for a product without a matching package.
        self.assertEqual(requested_urls(self.fake), [])

    def test_betas_are_skipped_unless_include_betas(self) -> None:
        with self.assertRaisesRegex(ProcessorError, "a title containing 'beta 7'"):
            self.run_provider(CLT_INPUTS, title_contains="beta 7")
        # AutoPkg hands a recipe's <true/> over as "True".
        for include_betas in (True, "True", "yes"):
            with self.subTest(include_betas=include_betas):
                env = self.run_provider(
                    CLT_INPUTS, title_contains="beta 7", include_betas=include_betas
                )
                self.assertEqual(
                    (env["product_key"], env["title"], env["version"]),
                    ("042-32697", "Command Line Tools beta 7 for Xcode", "15.0.0.0.1.1692336968"),
                )
                self.assertNotIn("beta", env)
        self.assertEqual(
            self.run_provider(CLT_INPUTS, major_version="15")["product_key"], "052-59890"
        )

    def test_beta_in_su_vers_is_skipped(self) -> None:
        dist_text = dist_fixture("052-59890").read_text(encoding="utf-8")
        beta_dist = dist_text.replace('"SU_VERS" = "15.3";', '"SU_VERS" = "15.3 beta 2";')
        add_route(self.fake, english_dist_url("052-59890"), beta_dist)
        # The two 15.x products in the fixture are now both betas.
        with self.assertRaisesRegex(ProcessorError, "major_version '15'"):
            self.run_provider(CLT_INPUTS, major_version="15")
        env = self.run_provider(CLT_INPUTS, major_version="15", include_betas=True)
        self.assertEqual(env["product_key"], "052-59890")

    def test_safari_per_macos_line(self) -> None:
        # The README's table, plus the older lines its text names.
        expected = {
            "Tahoe": ("142-36201", "27.3", "26.4", "26.9"),
            "Sequoia": ("142-43846", "27.3", "15.4", "15.9"),
            "Sonoma": ("140-79456", "26.6.1", "14.6", "14.9"),
            "Ventura": ("093-01291", "18.6", "13.4", "13.9"),
            "Monterey": ("062-47822", "17.6", "12.5", "12.9"),
            "BigSur": ("042-27539", "16.6.1", "11.6", "11.9"),
        }
        for line, (product_key, version, minimum_os, maximum_os) in expected.items():
            with self.subTest(line=line):
                env = self.run_provider(
                    package_regex=rf"Safari[0-9.]+{line}Auto\.pkg",
                    title_contains="Safari",
                    require_os_range=True,
                )
                self.assertEqual(
                    (
                        env["product_key"],
                        env["version"],
                        env["display_version"],
                        env["minimum_os_version"],
                        env["maximum_os_version"],
                    ),
                    (product_key, version, version, minimum_os, maximum_os),
                )
                self.assertEqual(env["package_filename"], f"Safari{version}{line}Auto.pkg")
                self.assertEqual((env["title"], env["build"]), ("Safari", ""))
                self.assertEqual(
                    env["additional_pkginfo"],
                    {
                        "minimum_os_version": minimum_os,
                        "maximum_os_version": maximum_os,
                        "supported_architectures": ["x86_64", "arm64"],
                    },
                )

    def test_two_script_minimums_leave_the_bound_empty(self) -> None:
        inputs = {"package_regex": r"Safari[0-9.]+CatalinaAuto\.pkg", "title_contains": "Safari"}
        env = self.run_provider(inputs)
        # InstallationCheck says 10.15 and 10.15.7.
        self.assertEqual((env["minimum_os_version"], env["maximum_os_version"]), ("", "10.15.9"))
        self.assertEqual(env["additional_pkginfo"]["maximum_os_version"], "10.15.9")
        self.assertNotIn("minimum_os_version", env["additional_pkginfo"])
        with self.assertRaisesRegex(
            ProcessorError,
            r"Safari \(012-57329\) has no macOS range in its \.dist, and require_os_range is "
            r"set: minimum '', maximum '10.15.9'",
        ):
            self.run_provider(inputs, require_os_range="True")

    def test_script_bounds(self) -> None:
        tahoe = dist_fixture("142-36201").read_text(encoding="utf-8")
        volume_check = tahoe.index("function VolumeCheck")
        after_script = tahoe.split("</script>", 1)[1]
        cases = {
            # VolumeCheck disagrees with InstallationCheck on the maximum.
            "conflicting maximum": (
                tahoe[:volume_check] + tahoe[volume_check:].replace("'26.9'", "'26.8'", 1),
                ("26.4", ""),
            ),
            # A variable set from my.target.systemVersion is read without the parentheses too.
            "plain variable": (
                tahoe.replace("var myTargetSystemVersion = (my.target", "var target = my.target")
                .replace("myTargetSystemVersion.ProductVersion", "target.ProductVersion")
                .replace("'26.4') &lt; 0", "'26.5') &lt; 0")
                .replace(
                    "system.compareVersions(system.version.ProductVersion, '26.5')",
                    "system.compareVersions(system.version.ProductVersion, '26.4')",
                ),
                ("", "26.9"),
            ),
            # A direct comparison of my.target.systemVersion, as in Motion content 041-98116.
            "target version compared directly": (
                tahoe.replace("system.version.ProductVersion", "plist.ProductVersion").replace(
                    "myTargetSystemVersion.ProductVersion", "my.target.systemVersion.ProductVersion"
                ),
                ("26.4", "26.9"),
            ),
            # An earlier declaration of the same function is replaced by the later one.
            "redeclared function": (
                tahoe.replace(
                    "function InstallationCheck",
                    "function InstallationCheck(prefix) {\n"
                    "\tif (system.compareVersions(system.version.ProductVersion, '20.1') &lt; 0) "
                    "{ return false; }\n}\nfunction InstallationCheck",
                    1,
                ),
                ("26.4", "26.9"),
            ),
            # A check naming a function the script does not define gives no bounds.
            "missing function": (
                tahoe.replace('script="InstallationCheck()"', 'script="Missing()"'),
                ("26.4", "26.9"),
            ),
            # An unclosed function gives no bounds either.
            "unclosed function": (
                tahoe[:volume_check] + "function VolumeCheck(prefix) {\n</script>" + after_script,
                ("26.4", "26.9"),
            ),
            # Comparisons of anything but the macOS version are not bounds.
            "other subjects": (
                tahoe.replace("system.version.ProductVersion", "plist.ProductVersion").replace(
                    "myTargetSystemVersion.ProductVersion", "plist.ProductVersion"
                ),
                ("", ""),
            ),
        }
        for case, (dist_text, bounds) in cases.items():
            with self.subTest(case=case):
                add_route(self.fake, english_dist_url("142-36201"), dist_text)
                env = self.run_provider(
                    package_regex=r"Safari[0-9.]+TahoeAuto\.pkg", title_contains="Safari"
                )
                self.assertEqual((env["minimum_os_version"], env["maximum_os_version"]), bounds)

    def test_pro_video_formats(self) -> None:
        inputs = {"package_regex": r"ProVideoFormats\.pkg", "pkg_ref_id": "ProVideoFormats"}
        env = self.run_provider(inputs)
        self.assertEqual(
            (env["product_key"], env["title"], env["version"], env["display_version"]),
            ("093-49976", "Pro Video Formats", "3.2.1.1790272536", "3.2"),
        )
        self.assertEqual(
            env["additional_pkginfo"],
            {"minimum_os_version": "11.0.1", "supported_architectures": ["x86_64", "arm64"]},
        )
        # The two packages the product lists.
        filenames = [package["filename"] for package in env["product_packages"]]
        self.assertEqual(sorted(filenames), ["MXFPlugIns.pkg", "ProVideoFormats.pkg"])
        # Without pkg_ref_id, the .dist has no <auxinfo>, so SU_VERS is the version.
        env = self.run_provider(package_regex=r"ProVideoFormats\.pkg")
        self.assertEqual((env["version"], env["display_version"]), ("3.2", "3.2"))

    def test_content_products_choose_by_post_date(self) -> None:
        motion = {"package_regex": r"MotionContent\.pkg", "pkg_ref_id": "MotionContent"}
        env = self.run_provider(motion, choose_by="post_date")
        self.assertEqual(
            (env["product_key"], env["version"], env["post_date"]),
            ("047-27207", "1.0.0.0.1.1769503355", "2026-01-28T23:16:17"),
        )
        self.assertEqual(
            env["additional_pkginfo"], {"supported_architectures": ["x86_64", "arm64"]}
        )
        # By version, the 2019 i386 product wins, which is why the recipe chooses by post date.
        env = self.run_provider(motion)
        self.assertEqual(
            (env["product_key"], env["version"], env["host_architectures"]),
            ("041-98116", "1.1.0.0.1.1191509119", "i386"),
        )
        env = self.run_provider(
            package_regex=r"FCPContent\.pkg", pkg_ref_id="FCPContent", choose_by="post_date"
        )
        self.assertEqual(
            (env["product_key"], env["title"], env["version"], env["display_version"]),
            ("047-27208", "Final Cut Pro X Supplemental Content", "1.0.0.0.1.1769503355", "1.0"),
        )
        self.assertEqual((env["minimum_os_version"], env["maximum_os_version"]), ("", ""))

    def test_pkg_ref_id_not_in_the_dist_names_no_version(self) -> None:
        with self.assertRaisesRegex(ProcessorError, "No product carries a package matching"):
            self.run_provider(CLT_INPUTS, pkg_ref_id="com.apple.pkg.CLTools_Missing")

    def test_dist_without_a_version_is_skipped(self) -> None:
        dist_url = "https://swdist.apple.com/content/downloads/000-00001.English.dist"
        add_route(self.fake, dist_url, VERSIONLESS_DIST)
        package = {"URL": "https://swcdn.apple.com/content/downloads/Example.pkg", "Size": 1}
        product = {"Packages": [package], "Distributions": {"English": dist_url}}
        catalog_path = self.write_catalog(catalog_with({"000-00001": product}))
        with self.assertRaisesRegex(ProcessorError, "No product carries Example.pkg"):
            self.run_provider(catalog_path=catalog_path, package_filename="Example.pkg")
        self.assertEqual(requested_urls(self.fake), [dist_url])

    def test_product_without_post_date_or_english_dist(self) -> None:
        dist_url = "https://swdist.apple.com/content/downloads/000-00002.English.dist"
        add_route(self.fake, dist_url, dist_fixture("052-59890"))
        package = {"URL": "https://swcdn.apple.com/content/downloads/CLTools_Executables.pkg"}
        products = {
            "000-00002": {"Packages": [package], "Distributions": {"English": dist_url}},
            # Only a French .dist: skipped without a download.
            "000-00003": {"Packages": [package], "Distributions": {"French": dist_url + ".fr"}},
        }
        env = self.run_provider(CLT_INPUTS, catalog_path=self.write_catalog(catalog_with(products)))
        self.assertEqual((env["product_key"], env["post_date"]), ("000-00002", ""))
        self.assertEqual(env["package_size"], 0)
        self.assertEqual(requested_urls(self.fake), [dist_url])

    def test_gzip_catalog_path(self) -> None:
        gzip_path = self.cache_dir / "catalog.sucatalog.gz"
        gzip_path.write_bytes(gzip.compress(CATALOG_PATH.read_bytes()))
        env = self.run_provider(
            catalog_path=str(gzip_path), package_filename="InstallAssistant.pkg"
        )
        self.assertEqual(env["product_key"], "142-81311")

    def test_without_recipe_cache_dir(self) -> None:
        # Run standalone: catalog_url has nowhere to cache the catalog, and report_new_selection
        # has no record to compare with, so the choice reads as new.
        with self.assertRaisesRegex(ProcessorError, "catalog_url needs RECIPE_CACHE_DIR"):
            self.run_provider(
                package_filename="InstallAssistant.pkg",
                catalog_path="",
                catalog_url=CATALOG_URL,
                RECIPE_CACHE_DIR="",
            )
        env = self.run_provider(
            package_filename="InstallAssistant.pkg", report_new_selection=True, RECIPE_CACHE_DIR=""
        )
        self.assertIn("apple_software_update_catalog_provider_summary_result", env)

    def test_stops_with_processor_error(self) -> None:
        truncated_path = self.cache_dir / "truncated.sucatalog.gz"
        truncated_path.write_bytes(gzip.compress(CATALOG_PATH.read_bytes())[:1000])
        not_plist_path = self.cache_dir / "not-a-plist"
        not_plist_path.write_bytes(b"\x00\x01 not a plist")
        cases: Dict[str, Tuple[Dict[str, Any], str]] = {
            "both package inputs": (
                {"package_filename": "a.pkg", "package_regex": "a.*"},
                "Set exactly one of package_filename and package_regex",
            ),
            "no package input": ({}, "Set exactly one of package_filename and package_regex"),
            "unknown choose_by": (
                {"package_filename": "a.pkg", "choose_by": "date"},
                "choose_by is 'date'; it must be version or post_date",
            ),
            "both catalog inputs": (
                {"package_filename": "a.pkg", "catalog_url": CATALOG_URL},
                "Set exactly one of catalog_url and catalog_path",
            ),
            "no catalog input": (
                {"package_filename": "a.pkg", "catalog_path": ""},
                "Set exactly one of catalog_url and catalog_path",
            ),
            "missing catalog": (
                {"catalog_path": "/nonexistent/catalog.plist", "package_filename": "a.pkg"},
                "Cannot read catalog /nonexistent/catalog.plist",
            ),
            "catalog not a plist": (
                {"catalog_path": str(not_plist_path), "package_filename": "a.pkg"},
                "Cannot read catalog",
            ),
            "catalog truncated": (
                {"catalog_path": str(truncated_path), "package_filename": "a.pkg"},
                "Cannot read catalog",
            ),
            "no product with a matching major version": (
                {"package_filename": "InstallAssistant.pkg", "major_version": "9"},
                "No product carries InstallAssistant.pkg with major_version '9' and a title "
                "containing ''",
            ),
        }
        for case, (inputs, message) in cases.items():
            with self.subTest(case=case), self.assertRaisesRegex(ProcessorError, message):
                self.run_provider(inputs)

    def test_xml_that_is_not_a_plist_is_not_a_catalog(self) -> None:
        with self.assertRaisesRegex(ProcessorError, "Cannot read catalog"):
            self.run_provider(catalog_path=str(dist_fixture("142-36201")), package_filename="a")

    def test_dist_download_and_parse_failures(self) -> None:
        tahoe_dist = english_dist_url("142-36201")
        inputs = {"package_regex": r"Safari[0-9.]+TahoeAuto\.pkg"}
        with self.subTest(case="404"):
            add_route(self.fake, tahoe_dist, status=404)
            with self.assertRaisesRegex(ProcessorError, "returned error: 404"):
                self.run_provider(inputs)
        with self.subTest(case="not XML"):
            add_route(self.fake, tahoe_dist, "<")
            with self.assertRaisesRegex(ProcessorError, f"Cannot parse {tahoe_dist}"):
                self.run_provider(inputs)

    def test_standalone_run(self) -> None:
        arguments = [
            f"catalog_path={CATALOG_PATH}",
            f"CURL_PATH={self.fake.curl_path}",
            f"RECIPE_CACHE_DIR={self.cache_dir}",
            r"package_regex=ProVideoFormats\.pkg",
            "pkg_ref_id=ProVideoFormats",
        ]
        completed = run_standalone(self, PROVIDER_PATH, arguments)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        output = standalone_plist(completed)
        self.assertEqual(
            (output["version"], output["display_version"]), ("3.2.1.1790272536", "3.2")
        )
        completed = run_standalone(self, PROVIDER_PATH, [*arguments[:3], "package_filename=a.pkg"])
        self.assertEqual(completed.returncode, 10)
        self.assertIn(b"ProcessorError: No product carries a.pkg", completed.stderr)

    def test_invalid_package_regex_is_a_processor_error(self) -> None:
        # The README's failure map: every processor stops with ProcessorError, exit 10 standalone.
        arguments = [f"catalog_path={CATALOG_PATH}", "package_regex=Safari("]
        completed = run_standalone(self, PROVIDER_PATH, arguments)
        self.assertEqual(completed.returncode, 10, completed.stderr)


class ReportNewSelectionTests(unittest.TestCase):
    """report_new_selection against the record AppleSoftwareUpdateProductDownloader writes."""

    def setUp(self) -> None:
        self.fake = start_fake_curl(self)
        route_dists(self.fake)
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.cache_dir = Path(temp_dir.name)

    def run_provider(self, **inputs: Any) -> Dict[str, Any]:
        env = {
            **CLT_INPUTS,
            "catalog_path": str(CATALOG_PATH),
            "major_version": "26",
            "RECIPE_CACHE_DIR": str(self.cache_dir),
            "CURL_PATH": self.fake.curl_path,
            "verbose": 0,
        }
        return run_processor(PROVIDER, {**env, **inputs})

    def write_record(self, record: Any) -> None:
        (self.cache_dir / SELECTION_RECORD).write_bytes(plistlib.dumps(record))

    def test_reported_without_a_record(self) -> None:
        env = self.run_provider(report_new_selection=True)
        self.assertEqual(
            env["apple_software_update_catalog_provider_summary_result"],
            {
                "summary_text": "The following new software update products were found:",
                "report_fields": ["title", "version", "product_key"],
                "data": {
                    "title": "Command Line Tools for Xcode 26.6",
                    "version": "26.6.0.0.1781586589",
                    "product_key": "140-17812",
                },
            },
        )

    def test_quiet_when_the_record_names_the_choice(self) -> None:
        self.write_record({"product_key": "140-17812", "version": "26.6.0.0.1781586589"})
        env = self.run_provider(report_new_selection="True")
        self.assertNotIn("apple_software_update_catalog_provider_summary_result", env)
        self.assertEqual(env["product_key"], "140-17812")

    def test_reported_when_the_record_differs(self) -> None:
        records: Dict[str, Any] = {
            "older version": {"product_key": "140-17812", "version": "26.6.0.0.1"},
            "other product": {"product_key": "047-91568", "version": "26.6.0.0.1781586589"},
            "not a dict": ["140-17812", "26.6.0.0.1781586589"],
            "empty": {},
        }
        for case, record in records.items():
            with self.subTest(case=case):
                self.write_record(record)
                env = self.run_provider(report_new_selection=True)
                self.assertIn("apple_software_update_catalog_provider_summary_result", env)
        record_bytes = plistlib.dumps(
            {"product_key": "140-17812", "version": "26.6.0.0.1781586589"}
        )
        # An interrupted write: plistlib raises ExpatError on the cut-off XML.
        damaged = {
            "not a plist": b"not a plist",
            "a date plistlib cannot parse": record_bytes.replace(
                b"</dict>", b"<key>when</key><date>broken</date></dict>"
            ),
            "truncated": record_bytes[: len(record_bytes) // 2],
        }
        for case, damaged_bytes in damaged.items():
            with self.subTest(case=case):
                (self.cache_dir / SELECTION_RECORD).write_bytes(damaged_bytes)
                env = self.run_provider(report_new_selection=True)
                self.assertIn("apple_software_update_catalog_provider_summary_result", env)

    def test_earlier_summary_is_cleared_when_nothing_is_new(self) -> None:
        self.write_record({"product_key": "140-17812", "version": "26.6.0.0.1781586589"})
        earlier: Dict[str, Any] = {
            "apple_software_update_catalog_provider_summary_result": {"data": {}}
        }
        for report_new_selection in (True, False):
            with self.subTest(report_new_selection=report_new_selection):
                env = self.run_provider(report_new_selection=report_new_selection, **earlier)
                self.assertNotIn("apple_software_update_catalog_provider_summary_result", env)

    def test_not_reported_without_report_new_selection(self) -> None:
        # AutoPkg hands a recipe's <false/> over as "".
        for report_new_selection in (False, "", "False"):
            with self.subTest(report_new_selection=report_new_selection):
                env = self.run_provider(report_new_selection=report_new_selection)
                self.assertNotIn("apple_software_update_catalog_provider_summary_result", env)


def http_date(timestamp: float = CATALOG_LAST_MODIFIED) -> str:
    # The Last-Modified header fake_curl sends for a route's last_modified.
    return email.utils.formatdate(timestamp, usegmt=True)


class CatalogFetchTests(unittest.TestCase):
    """catalog_url: the download into RECIPE_CACHE_DIR/downloads, the 304 reuse and the refetch."""

    def setUp(self) -> None:
        self.fake = start_fake_curl(self)
        route_dists(self.fake)
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.cache_dir = Path(temp_dir.name)
        self.cached = self.cache_dir / CACHED_CATALOG
        self.info = self.cache_dir / f"{CACHED_CATALOG}.info.plist"
        self.catalog_gzip = gzip.compress(CATALOG_PATH.read_bytes())
        self.route_catalog(self.catalog_gzip, CATALOG_LAST_MODIFIED)

    def route_catalog(
        self,
        body: bytes,
        last_modified: float,
        url: str = CATALOG_URL,
        etag: Optional[str] = CATALOG_ETAG,
        **route: Any,
    ) -> None:
        headers = {"ETag": etag} if etag else {}
        if body.startswith(b"\x1f\x8b"):
            # swscan.apple.com sends the gzip catalog with Content-Encoding: x-gzip.
            headers["Content-Encoding"] = "x-gzip"
        add_route(self.fake, url, body, headers=headers, last_modified=last_modified, **route)

    def run_provider(self, catalog_url: str = CATALOG_URL) -> Dict[str, Any]:
        env = {
            "catalog_url": catalog_url,
            "package_filename": "InstallAssistant.pkg",
            "RECIPE_CACHE_DIR": str(self.cache_dir),
            "CURL_PATH": self.fake.curl_path,
            "verbose": 0,
        }
        return run_processor(PROVIDER, env)

    def catalog_requests(self, url: str = CATALOG_URL) -> List[Dict[str, Any]]:
        # The requests for the catalog, leaving out the .dist downloads.
        return [request for request in logged_requests(self.fake) if request["url"] == url]

    def leftovers(self) -> List[str]:
        # Temporary files left in the downloads folder.
        downloads = self.cached.parent
        return sorted(
            path.name for path in downloads.iterdir() if path.suffix in (".download", ".headers")
        )

    def cached_info(self) -> Dict[str, Any]:
        return plistlib.loads(self.info.read_bytes())

    def test_first_fetch_saves_catalog_url_etag_and_time(self) -> None:
        env = self.run_provider()
        self.assertEqual(env["product_key"], "142-81311")
        # The catalog and every .dist give up after 30 stalled seconds, as URLDownloader does.
        self.assertEqual({request["speed_time"] for request in logged_requests(self.fake)}, {"30"})
        requests = self.catalog_requests()
        self.assertEqual(len(requests), 1)
        self.assertEqual(
            (requests[0]["if_modified_since"], requests[0]["if_none_match"]), (None, None)
        )
        # Stored as sent, not decoded by curl --compressed into XML under the .gz name.
        self.assertEqual(self.cached.read_bytes(), self.catalog_gzip)
        self.assertEqual(
            self.cached_info(),
            {"url": CATALOG_URL, "etag": CATALOG_ETAG, "last_modified": http_date()},
        )
        self.assertEqual(self.leftovers(), [])

    def test_unchanged_catalog_is_reused_after_304(self) -> None:
        self.run_provider()
        env = self.run_provider()
        self.assertEqual(env["product_key"], "142-81311")
        requests = self.catalog_requests()
        self.assertEqual(len(requests), 2)
        self.assertEqual(
            (requests[1]["if_modified_since"], requests[1]["if_none_match"]),
            (CATALOG_LAST_MODIFIED, CATALOG_ETAG),
        )
        self.assertEqual(self.cached.read_bytes(), self.catalog_gzip)
        self.assertEqual(self.cached_info()["etag"], CATALOG_ETAG)
        self.assertEqual(self.leftovers(), [])

    def test_changed_catalog_replaces_the_cached_copy(self) -> None:
        self.run_provider()
        sequoia_only = catalog_with({"142-73801": CATALOG["Products"]["142-73801"]})
        changed_body = plistlib.dumps(sequoia_only)
        self.route_catalog(changed_body, CATALOG_LAST_MODIFIED + 3600, etag='"changed"')
        env = self.run_provider()
        self.assertEqual(env["product_key"], "142-73801")
        self.assertEqual(self.cached.read_bytes(), changed_body)
        self.assertEqual(
            self.cached_info(),
            {
                "url": CATALOG_URL,
                "etag": '"changed"',
                "last_modified": http_date(CATALOG_LAST_MODIFIED + 3600),
            },
        )

    def test_unreadable_cached_copy_is_fetched_again_without_headers(self) -> None:
        cases = {
            "truncated gzip": self.catalog_gzip[: len(self.catalog_gzip) // 2],
            "corrupt gzip": self.catalog_gzip[:20] + b"\0" * 64,
            "truncated plist": CATALOG_PATH.read_bytes()[:500],
            "not a plist": b"<html>captive portal</html>",
            "XML but not a plist": b'<?xml version="1.0"?><Error><Code>AccessDenied</Code></Error>',
            "a plist that is not a catalog": plistlib.dumps({"Error": "AccessDenied"}),
            "a date plistlib cannot parse": CATALOG_PATH.read_bytes().replace(
                b"<date>", b"<date>broken", 1
            ),
        }
        for case, cached_bytes in cases.items():
            with self.subTest(case=case):
                self.run_provider()
                self.cached.write_bytes(cached_bytes)
                requests_before = len(self.catalog_requests())
                env = self.run_provider()
                self.assertEqual(env["product_key"], "142-81311")
                conditional, refetch = self.catalog_requests()[requests_before:]
                self.assertEqual(conditional["if_modified_since"], CATALOG_LAST_MODIFIED)
                self.assertEqual(
                    (refetch["if_modified_since"], refetch["if_none_match"]), (None, None)
                )
                self.assertEqual(self.cached.read_bytes(), self.catalog_gzip)
                self.assertEqual(self.leftovers(), [])

    def test_missing_cache_or_info_is_not_sent_as_a_condition(self) -> None:
        damage: Dict[str, Callable[[], Any]] = {
            "empty catalog": lambda: self.cached.write_bytes(b""),
            "missing catalog": self.cached.unlink,
            "missing info": self.info.unlink,
            "info not a plist": lambda: self.info.write_bytes(b"not a plist"),
            "info not a dict": lambda: self.info.write_bytes(plistlib.dumps([CATALOG_URL])),
            "info with a date plistlib cannot parse": lambda: self.info.write_bytes(
                self.info.read_bytes().replace(b"</dict>", b"<key>when</key><date>x</date></dict>")
            ),
        }
        for case, damage_cache in damage.items():
            with self.subTest(case=case):
                self.run_provider()
                damage_cache()
                self.run_provider()
                last = self.catalog_requests()[-1]
                self.assertEqual((last["if_modified_since"], last["if_none_match"]), (None, None))
                self.assertEqual(self.cached.read_bytes(), self.catalog_gzip)
                self.assertEqual(self.cached_info()["url"], CATALOG_URL)

    def test_failed_download_keeps_the_cached_copy(self) -> None:
        self.run_provider()
        failures: Dict[str, Dict[str, Any]] = {
            "HTTP 500": {"status": 500},
            "connection reset": {"exit_code": 56},
        }
        for case, route in failures.items():
            with self.subTest(case=case):
                self.route_catalog(b"partial", CATALOG_LAST_MODIFIED + 60, **route)
                with self.assertRaises(ProcessorError):
                    self.run_provider()
                self.assertEqual(self.cached.read_bytes(), self.catalog_gzip)
                self.assertEqual(self.cached_info()["etag"], CATALOG_ETAG)
                self.assertEqual(self.leftovers(), [])

    def test_response_that_is_not_a_catalog_keeps_the_cached_copy(self) -> None:
        self.run_provider()
        bodies = {
            "captive portal": b"<html>captive portal</html>",
            "XML error": b'<?xml version="1.0"?><Error><Code>AccessDenied</Code></Error>',
            "plist without Products": plistlib.dumps({"Error": "AccessDenied"}),
        }
        for case, body in bodies.items():
            with self.subTest(case=case):
                self.route_catalog(body, CATALOG_LAST_MODIFIED + 60, etag='"bad"')
                with self.assertRaisesRegex(ProcessorError, "Cannot read catalog"):
                    self.run_provider()
                self.assertEqual(self.cached.read_bytes(), self.catalog_gzip)
                self.assertEqual(self.cached_info()["etag"], CATALOG_ETAG)
                self.assertEqual(self.leftovers(), [])

    def test_success_without_a_file_stops_the_run(self) -> None:
        self.route_catalog(self.catalog_gzip, CATALOG_LAST_MODIFIED, write_output=False)
        with self.assertRaisesRegex(
            ProcessorError, f"curl reported HTTP 200 for {re.escape(CATALOG_URL)} but wrote nothing"
        ):
            self.run_provider()
        self.assertFalse(self.cached.exists())
        self.assertFalse(self.info.exists())

    def test_refetch_that_fails_stops_the_run(self) -> None:
        self.run_provider()
        self.cached.write_bytes(b"corrupt")
        # The 304 is answered, and the unconditional download that follows gets a bad catalog.
        self.route_catalog(b"still corrupt", CATALOG_LAST_MODIFIED)
        with self.assertRaisesRegex(ProcessorError, "Cannot read catalog"):
            self.run_provider()
        self.assertEqual(len(self.catalog_requests()), 3)
        self.assertEqual(self.cached.read_bytes(), b"corrupt")
        self.assertEqual(self.leftovers(), [])

    def test_304_to_an_unconditional_request_stops_the_run(self) -> None:
        self.run_provider()
        self.cached.write_bytes(b"corrupt")
        self.route_catalog(b"", CATALOG_LAST_MODIFIED, status=304)
        with self.assertRaisesRegex(ProcessorError, "answered 304 to a request without conditions"):
            self.run_provider()

    def test_304_for_another_url_does_not_read_the_cached_catalog(self) -> None:
        self.run_provider()
        self.route_catalog(b"", CATALOG_LAST_MODIFIED, url=OTHER_CATALOG_URL, status=304)
        with self.assertRaisesRegex(ProcessorError, "answered 304 to a request without conditions"):
            self.run_provider(OTHER_CATALOG_URL)
        self.assertEqual(len(self.catalog_requests(OTHER_CATALOG_URL)), 1)

    def test_catalog_without_an_etag_drops_the_old_one(self) -> None:
        self.run_provider()
        self.route_catalog(self.catalog_gzip, CATALOG_LAST_MODIFIED + 60, etag=None)
        self.run_provider()
        self.assertEqual(self.cached_info()["etag"], "")
        last = self.catalog_requests()[-1]
        self.assertEqual(last["if_none_match"], CATALOG_ETAG)
        self.run_provider()
        last = self.catalog_requests()[-1]
        self.assertEqual(
            (last["if_modified_since"], last["if_none_match"]), (CATALOG_LAST_MODIFIED + 60, None)
        )

    def test_changing_catalog_url_reads_the_new_catalog(self) -> None:
        # A new URL whose Last-Modified is older than the cached copy's would get a 304 if the
        # cached copy's time were sent. Checked against swscan.apple.com on 2026-12-18: index-27
        # with a cached index-15 copy's time answered 304.
        sequoia_only = catalog_with({"142-73801": CATALOG["Products"]["142-73801"]})
        self.route_catalog(
            plistlib.dumps(sequoia_only), CATALOG_LAST_MODIFIED + 126, url=OTHER_CATALOG_URL
        )
        self.assertEqual(self.run_provider(OTHER_CATALOG_URL)["product_key"], "142-73801")
        # The macOS 27 catalog was modified two minutes before the macOS 15 one, as on 2026-12-18.
        self.assertEqual(self.run_provider(CATALOG_URL)["product_key"], "142-81311")
        last = self.catalog_requests()[-1]
        self.assertEqual((last["if_modified_since"], last["if_none_match"]), (None, None))
        self.assertEqual(self.cached_info()["url"], CATALOG_URL)

    def test_interrupted_replacement_leaves_no_validators_from_another_url(self) -> None:
        sequoia_only = catalog_with({"142-73801": CATALOG["Products"]["142-73801"]})
        self.route_catalog(
            plistlib.dumps(sequoia_only), CATALOG_LAST_MODIFIED + 126, url=OTHER_CATALOG_URL
        )
        self.run_provider()
        real_replace = os.replace

        def replace_catalog_only(source: str, destination: str) -> None:
            # Stops the run between the catalog's rename and the info's.
            if destination.endswith(".info.plist"):
                raise KeyboardInterrupt
            real_replace(source, destination)

        with mock.patch("os.replace", replace_catalog_only), self.assertRaises(KeyboardInterrupt):
            self.run_provider(OTHER_CATALOG_URL)
        self.assertFalse(self.info.exists())
        self.assertEqual(self.run_provider(CATALOG_URL)["product_key"], "142-81311")
        last = self.catalog_requests()[-1]
        self.assertEqual((last["if_modified_since"], last["if_none_match"]), (None, None))


if __name__ == "__main__":
    unittest.main()
