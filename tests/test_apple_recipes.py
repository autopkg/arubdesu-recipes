"""The Apple recipes run step by step the way AutoPkg runs them: Input merged from the top parent
down and substituted once, then each step's processor given its Arguments through inject() and run
with process(), the shared processors from SharedProcessors and core's by name. The catalog and
.dist files are the fixtures, and package downloads are small stand-ins whose size and digest the
served catalog lists. MunkiImporter, Installer and signature checks of real Apple packages are
not run; the pkginfo they would get is checked instead."""

import copy
import functools
import gzip
import os
import plistlib
import re
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ElementTree
from pathlib import Path
from typing import Any, Dict, Iterable, List, NamedTuple, Optional
from unittest import mock

# pyright: reportMissingImports=false
from autopkglib import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    ProcessorError,
    get_processor,
    update_data,
)

from tests.support import (
    REPO_ROOT,
    add_route,
    load_processor,
    logged_requests,
    requested_urls,
    start_fake_curl,
)
from tests.test_apple_ipsw_provider import (
    CURRENT_URL,
    FEED_PATH,
    FEED_URL,
    IPAD_FILENAME,
    ITUNES_PATH,
    ITUNES_URL,
)
from tests.test_apple_simulator_runtime_provider import (
    FIXTURE_TIME,
    INDEX_PATH,
    INDEX_URL,
    PALLAS_URL,
    pallas_assets,
)
from tests.test_apple_simulator_runtime_provider import FIXTURES as RUNTIME_FIXTURES
from tests.test_apple_simulator_runtime_unpacker import archive_text, install_stand_ins
from tests.test_apple_software_update_catalog_provider import (
    CATALOG,
    CATALOG_LAST_MODIFIED,
    CATALOG_URL,
    SELECTION_RECORD,
    dist_fixture,
    english_dist_url,
    route_dists,
)
from tests.test_apple_software_update_product_downloader import toc_digest, xar_bytes

RECIPES_DIR = REPO_ROOT / "Apple"
SHARED_PREFIX = "com.github.arubdesu.shared/"
# Shared processors from other recipe repos, which a run of these tests cannot load.
EXTERNAL_PREFIXES = ("com.github.n8felton.shared/",)
SUMMARY_KEY = "apple_software_update_catalog_provider_summary_result"
ON_MACOS = sys.platform == "darwin"
NEEDS_MACOS = "pkgbuild, productbuild and pkgutil exist only on macOS"
# AutoPkg's %KEY% reference, left in a value only when nothing substituted it.
VARIABLE = re.compile(r"%\w+%")
# Steps that need a Munki repo, root, or Apple's own signed packages.
NOT_RUN = ("MunkiImporter", "Installer", "CodeSignatureVerifier")
CLT_DESCRIPTION = (
    "Apple's Command Line Tools for Xcode: clang, git, make, the macOS SDKs and the other "
    "developer tools in /Library/Developer/CommandLineTools, built from the same component "
    "packages and install logic softwareupdate uses. If you use Xcode, these tools are also "
    "embedded within the Xcode IDE."
)


class RecipeRun(NamedTuple):
    env: Dict[str, Any]
    summaries: Dict[str, Any]
    steps: List[str]


def recipe(name: str) -> Dict[str, Any]:
    return plistlib.loads((RECIPES_DIR / f"{name}.recipe").read_bytes())


def recipes_by_identifier() -> Dict[str, Dict[str, Any]]:
    # Every recipe in Apple/, parsed.
    recipe_plists = [recipe(path.stem) for path in RECIPES_DIR.glob("*.recipe")]
    # The same, keyed by Identifier.
    return {recipe_plist["Identifier"]: recipe_plist for recipe_plist in recipe_plists}


def recipe_chain(name: str) -> List[Dict[str, Any]]:
    """The recipe and its parents, top parent first, as AutoPkg's load_recipe walks them."""
    by_identifier = recipes_by_identifier()
    chain = [recipe(name)]
    while "ParentRecipe" in chain[0]:
        chain.insert(0, by_identifier[chain[0]["ParentRecipe"]])
    return chain


# Cached, so a test can patch a shared processor's module globals for the steps that use it.
@functools.cache
def processor_class(processor_name: str) -> Any:
    if processor_name.startswith(SHARED_PREFIX):
        stem = processor_name.removeprefix(SHARED_PREFIX)
        return load_processor(f"SharedProcessors/{stem}.py")
    return get_processor(processor_name)


def run_recipe(
    name: str,
    base_env: Dict[str, Any],
    overrides: Optional[Dict[str, Any]] = None,
    check: bool = False,
    skip: Iterable[str] = NOT_RUN,
) -> RecipeRun:
    """Runs name's chain as autopkg run does, or as autopkg run --check does with check, which
    stops after EndOfCheckPhase. Steps named in skip are passed over. Summary results are
    gathered from each step's outputs, as autopkg gathers them for its report."""
    chain = recipe_chain(name)
    inputs: Dict[str, Any] = {}
    for recipe_plist in chain:
        inputs.update(copy.deepcopy(recipe_plist.get("Input", {})))
    env: Dict[str, Any] = {**base_env, **inputs, **copy.deepcopy(overrides or {})}
    # AutoPackager.process_cli_overrides substitutes every value from the others once.
    for key, value in list(env.items()):
        update_data(env, key, value)
    summaries: Dict[str, Any] = {}
    steps: List[str] = []
    # Parents' steps first, as load_recipe concatenates them.
    process = [step for recipe_plist in chain for step in recipe_plist["Process"]]
    for step in process:
        short_name = step["Processor"].rsplit("/", 1)[-1]
        if short_name in skip:
            continue
        processor = processor_class(step["Processor"])(env)
        processor.inject(step.get("Arguments", {}))
        env = processor.process()
        steps.append(short_name)
        for key in processor.output_variables:
            if key.endswith("_summary_result") and env.get(key):
                summaries[key] = env[key]
        if check and short_name == "EndOfCheckPhase":
            break
    return RecipeRun(env, summaries, steps)


def package_identifiers(dist_path: Path) -> Dict[str, str]:
    """File name to packageIdentifier for each pkg-ref in a .dist that names a file."""
    dist_root = ElementTree.parse(dist_path).getroot()
    # pkg-ref elements with text name a package file.
    return {
        (pkg_ref.text or "").strip(): pkg_ref.get("packageIdentifier") or pkg_ref.get("id") or ""
        for pkg_ref in dist_root.iter("pkg-ref")
        if (pkg_ref.text or "").strip()
    }


class RecipeTestCase(unittest.TestCase):
    """Serves the fixture catalog at CATALOG_URL and every .dist; serve_product adds packages."""

    def setUp(self) -> None:
        self.fake = start_fake_curl(self)
        route_dists(self.fake)
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.temp_path = Path(temp_dir.name)
        self.catalog: Dict[str, Any] = copy.deepcopy(CATALOG)
        self.catalog_time = CATALOG_LAST_MODIFIED - 3600
        self.serve_catalog()

    def serve_catalog(self) -> None:
        """Serves self.catalog, an hour newer than the last one served, as Apple's changes are."""
        self.catalog_time += 3600
        body = gzip.compress(plistlib.dumps(self.catalog))
        add_route(self.fake, CATALOG_URL, body, last_modified=self.catalog_time)

    def serve_product(
        self, product_key: str, package_bytes: Optional[Dict[str, bytes]] = None
    ) -> None:
        """Small stand-ins for the product's packages, listed in the served catalog with their
        own size and digest; package_bytes gives some by file name."""
        for package in self.catalog["Products"][product_key]["Packages"]:
            filename = package["URL"].rsplit("/", 1)[1]
            body = (package_bytes or {}).get(filename) or xar_bytes(
                f"<toc>{filename}</toc>".encode(), b"payload"
            )
            package["Size"], package["Digest"] = len(body), toc_digest(body)
            add_route(self.fake, package["URL"], body)
        self.serve_catalog()

    def base_env(self, cache_name: str) -> Dict[str, Any]:
        cache_dir = self.temp_path / cache_name
        cache_dir.mkdir(exist_ok=True)
        return {
            "RECIPE_CACHE_DIR": str(cache_dir),
            "CACHE_DIR": str(self.temp_path),
            "CURL_PATH": self.fake.curl_path,
            "verbose": 0,
        }

    def check(self, name: str, **overrides: Any) -> RecipeRun:
        return run_recipe(name, self.base_env(name), overrides, check=True)


class AppleRecipeTests(RecipeTestCase):
    def test_recipes_load_and_resolve(self) -> None:
        by_identifier = recipes_by_identifier()
        self.assertEqual(len(by_identifier), len(list(RECIPES_DIR.glob("*.recipe"))))
        for path in sorted(RECIPES_DIR.glob("*.recipe")):
            with self.subTest(recipe=path.stem):
                recipe_plist = recipe(path.stem)
                if "ParentRecipe" in recipe_plist:
                    self.assertIn(recipe_plist["ParentRecipe"], by_identifier)
                for step in recipe_plist["Process"]:
                    if step["Processor"].startswith(EXTERNAL_PREFIXES):
                        continue
                    self.assertTrue(processor_class(step["Processor"]))

    def test_report_new_selection_in_every_catalog_download_recipe(self) -> None:
        # README: every download recipe sets it except MacOSInstallAssistant.download.
        for path in sorted(RECIPES_DIR.glob("*.download.recipe")):
            # The recipe's catalog provider step, if it has one.
            provider_steps = [
                step
                for step in recipe(path.stem)["Process"]
                if step["Processor"].endswith("/AppleSoftwareUpdateCatalogProvider")
            ]
            if not provider_steps:
                continue
            with self.subTest(recipe=path.stem):
                arguments = provider_steps[0]["Arguments"]
                expected = path.stem != "MacOSInstallAssistant.download"
                self.assertIs(arguments.get("report_new_selection", False), expected)
                self.assertEqual(arguments["catalog_url"], "%CATALOG_URL%")
                self.assertEqual(recipe(path.stem)["Input"]["CATALOG_URL"], CATALOG_URL)

    def test_download_recipes_choose_the_expected_product(self) -> None:
        cases = {
            ("AppleCLTools.download", ""): (
                "142-28105",
                "27.3.0.0.1796019205",
                "CLTools_Executables.pkg",
            ),
            ("AppleCLTools.download", "26"): (
                "140-17812",
                "26.6.0.0.1781586589",
                "CLTools_Executables_Universal.pkg",
            ),
            ("AppleCLTools.download", "16"): (
                "082-41241",
                "16.4.0.0.1.1747106510",
                "CLTools_Executables.pkg",
            ),
            ("AppleCLTools.download", "15"): (
                "052-59890",
                "15.3.0.0.1.1708646388",
                "CLTools_Executables.pkg",
            ),
            ("AppleSafari.download", "Tahoe"): ("142-36201", "27.3", "Safari27.3TahoeAuto.pkg"),
            ("AppleSafari.download", "Sequoia"): ("142-43846", "27.3", "Safari27.3SequoiaAuto.pkg"),
            ("AppleSafari.download", "Sonoma"): (
                "140-79456",
                "26.6.1",
                "Safari26.6.1SonomaAuto.pkg",
            ),
            ("AppleSafari.download", "Ventura"): ("093-01291", "18.6", "Safari18.6VenturaAuto.pkg"),
            ("AppleProVideoFormats.download", ""): (
                "093-49976",
                "3.2.1.1790272536",
                "ProVideoFormats.pkg",
            ),
            ("AppleFinalCutProContent.download", ""): (
                "047-27208",
                "1.0.0.0.1.1769503355",
                "FCPContent.pkg",
            ),
            ("AppleMotionContent.download", ""): (
                "047-27207",
                "1.0.0.0.1.1769503355",
                "MotionContent.pkg",
            ),
        }
        for (name, line), expected in cases.items():
            with self.subTest(recipe=name, line=line):
                overrides = {}
                if name == "AppleCLTools.download":
                    overrides["MAJOR_VERSION"] = line
                if name == "AppleSafari.download":
                    overrides["SAFARI_MACOS"] = line
                run = self.check(name, **overrides)
                self.assertEqual(
                    (run.env["product_key"], run.env["version"], run.env["package_filename"]),
                    expected,
                )
                self.assertEqual(
                    run.steps, ["AppleSoftwareUpdateCatalogProvider", "EndOfCheckPhase"]
                )

    def test_safari_line_without_a_macos_range_stops(self) -> None:
        with self.assertRaisesRegex(ProcessorError, r"Safari \(012-57329\) has no macOS range"):
            self.check("AppleSafari.download", SAFARI_MACOS="Catalina")

    def test_check_reports_only_a_new_product(self) -> None:
        name = "AppleCLTools.download"
        base_env = self.base_env(name)
        overrides = {"MAJOR_VERSION": "26"}
        first_check = run_recipe(name, base_env, overrides, check=True)
        self.assertEqual(
            first_check.summaries[SUMMARY_KEY]["data"],
            {
                "title": "Command Line Tools for Xcode 26.6",
                "version": "26.6.0.0.1781586589",
                "product_key": "140-17812",
            },
        )
        self.assertFalse((self.temp_path / name / "downloads" / "products").exists())
        self.assertFalse((self.temp_path / name / SELECTION_RECORD).exists())
        self.serve_product("140-17812")
        full_run = run_recipe(name, base_env, overrides)
        self.assertIn(SUMMARY_KEY, full_run.summaries)
        self.assertEqual(
            plistlib.loads((self.temp_path / name / SELECTION_RECORD).read_bytes()),
            {"product_key": "140-17812", "version": "26.6.0.0.1781586589"},
        )
        self.assertEqual(run_recipe(name, base_env, overrides, check=True).summaries, {})
        # Apple changes another product: the catalog is downloaded again, and nothing is new.
        cached_time = self.catalog_time
        del self.catalog["Products"]["142-36201"]
        self.serve_catalog()
        quiet_check = run_recipe(name, base_env, overrides, check=True)
        self.assertEqual(quiet_check.summaries, {})
        # The catalog requests, leaving out the .dist downloads.
        catalog_requests = [
            request for request in logged_requests(self.fake) if request["url"] == CATALOG_URL
        ]
        self.assertEqual(catalog_requests[-1]["if_modified_since"], cached_time)
        cached_catalog = (
            self.temp_path / name / "downloads" / "software-update-catalog.sucatalog.gz"
        )
        self.assertNotIn(
            "142-36201", plistlib.loads(gzip.decompress(cached_catalog.read_bytes()))["Products"]
        )
        # Apple posts a newer 26.x product: reported.
        newer = copy.deepcopy(self.catalog["Products"]["140-17812"])
        newer["Distributions"]["English"] = "https://swdist.apple.com/content/downloads/newer.dist"
        newer_dist = dist_fixture("140-17812").read_text(encoding="utf-8")
        newer_dist = newer_dist.replace("26.6.0.0.1781586589", "26.7.0.0.1790000000")
        add_route(self.fake, newer["Distributions"]["English"], newer_dist)
        self.catalog["Products"]["000-00026"] = newer
        self.serve_catalog()
        new_check = run_recipe(name, base_env, overrides, check=True)
        self.assertEqual(new_check.summaries[SUMMARY_KEY]["data"]["version"], "26.7.0.0.1790000000")

    def test_executables_only_download(self) -> None:
        self.serve_product("140-17812")
        name = "AppleCLTools.download"
        run = run_recipe(
            name, self.base_env(name), {"MAJOR_VERSION": "26", "DOWNLOAD_EXECUTABLES_ONLY": True}
        )
        product_dir = self.temp_path / name / "downloads" / "products" / "140-17812"
        self.assertEqual(
            run.env["pathname"], str(product_dir / "CLTools_Executables_Universal.pkg")
        )
        # The product folder's files, by name.
        self.assertEqual(
            sorted(path.name for path in product_dir.iterdir()),
            ["CLTools_Executables_Universal.pkg", "product.dist"],
        )
        # The package downloads: only the tools package.
        package_urls = [url for url in requested_urls(self.fake) if url.endswith(".pkg")]
        self.assertEqual(len(package_urls), 1)
        self.assertTrue(package_urls[0].endswith("/CLTools_Executables_Universal.pkg"))

    def test_full_downloads(self) -> None:
        cases = {
            "AppleCLTools.download": ("142-28105", {}, 9),
            "AppleSafari.download": ("142-43846", {"SAFARI_MACOS": "Sequoia"}, 1),
            "AppleProVideoFormats.download": ("093-49976", {}, 2),
            "AppleMotionContent.download": ("047-27207", {}, 1),
        }
        for name, (product_key, overrides, package_count) in cases.items():
            with self.subTest(recipe=name):
                self.serve_product(product_key)
                run = run_recipe(name, self.base_env(name), overrides)
                product_dir = Path(run.env["product_dir"])
                self.assertEqual(product_dir.name, product_key)
                # The packages downloaded, the .dist aside.
                packages = [path for path in product_dir.iterdir() if path.suffix == ".pkg"]
                self.assertEqual(len(packages), package_count)
                self.assertEqual(
                    Path(run.env["product_dist_path"]).read_bytes(),
                    dist_fixture(product_key).read_bytes(),
                )
                self.assertTrue(run.env["download_changed"])

    def test_macos_installer_download_reports_through_url_downloader(self) -> None:
        # The Tahoe product's installer package.
        installer = next(
            package
            for package in CATALOG["Products"]["142-74223"]["Packages"]
            if package["URL"].endswith("/InstallAssistant.pkg")
        )
        add_route(self.fake, installer["URL"], b"installer")
        run = self.check("MacOSInstallAssistant.download", MAJOR_VERSION="26")
        self.assertEqual(Path(run.env["pathname"]).name, "InstallAssistant-26.7.4-25G429.pkg")
        self.assertNotIn(SUMMARY_KEY, run.summaries)
        self.assertIn("url_downloader_summary_result", run.summaries)
        self.assertEqual(
            run.steps, ["AppleSoftwareUpdateCatalogProvider", "URLDownloader", "EndOfCheckPhase"]
        )

    def test_ipsw_download_follows_the_model(self) -> None:
        add_route(self.fake, FEED_URL, FEED_PATH.read_bytes())
        add_route(self.fake, ITUNES_URL, ITUNES_PATH.read_bytes())
        # Each file's URL ends in its file name.
        ipad_url = next(url for url in self.ipsw_urls() if url.endswith(IPAD_FILENAME))
        for model, url in (("", CURRENT_URL), ("iPad13,8", ipad_url)):
            with self.subTest(model=model):
                add_route(self.fake, url, b"ipsw")
                # A check finds the IPSW and stops before downloading it.
                run = self.check("AppleIPSW.download", MODEL=model)
                self.assertEqual(run.env["url"], url)
                self.assertNotIn(url, requested_urls(self.fake))
                self.assertEqual(run.steps, ["AppleIPSWProvider", "EndOfCheckPhase"])
                # A full run downloads it.
                cache_name = f"AppleIPSW.download-{model}"
                # n8felton's SHA1Checksum is not in this repo, so the run stops before it; the
                # recipe passes it the feed's sha1.
                run = run_recipe(
                    "AppleIPSW.download",
                    self.base_env(cache_name),
                    {"MODEL": model},
                    skip=("SHA1Checksum",),
                )
                self.assertEqual(Path(run.env["pathname"]).name, url.rsplit("/", 1)[1])
                self.assertIn("url_downloader_summary_result", run.summaries)
                self.assertEqual(
                    run.steps, ["AppleIPSWProvider", "EndOfCheckPhase", "URLDownloader"]
                )
                self.assertRegex(run.env["sha1"], "^[0-9a-f]{40}$")
        checksum = recipe("AppleIPSW.download")["Process"][-1]
        self.assertEqual(checksum["Processor"], "com.github.n8felton.shared/SHA1Checksum")
        self.assertEqual(checksum["Arguments"]["sha1checksum"], "%sha1%")

    def test_simulator_runtime_recipes(self) -> None:
        add_route(self.fake, INDEX_URL, INDEX_PATH)
        add_route(self.fake, PALLAS_URL, RUNTIME_FIXTURES / "pallas-24C64.jwt")
        provider = processor_class(f"{SHARED_PREFIX}AppleSimulatorRuntimeProvider")
        time_patch = mock.patch.dict(provider.main.__globals__, {"VERIFY_AT": FIXTURE_TIME})
        time_patch.start()
        self.addCleanup(time_patch.stop)
        asset = pallas_assets("24C64")
        unpacker = processor_class(f"{SHARED_PREFIX}AppleSimulatorRuntimeUnpacker")
        logs = install_stand_ins(
            self, unpacker, self.temp_path / "tools", asset["ArchiveDecryptionKey"]
        )
        archive_url = asset["__BaseURL"] + asset["__RelativePath"]
        image = "AssetData/Restore/141-0.dmg"
        add_route(self.fake, archive_url, archive_text("ASSET", {image: "signed"}).encode())
        # A check finds the runtime and stops before downloading it.
        run = self.check("AppleSimulatorRuntime.download")
        self.assertEqual((run.env["url"], run.env["build"]), (archive_url, "24C64"))
        self.assertNotIn(archive_url, requested_urls(self.fake))
        self.assertEqual(run.steps, ["AppleSimulatorRuntimeProvider", "EndOfCheckPhase"])
        # The pkg recipe downloads, unpacks and clones the image into its package root. The
        # Pallas fixture's SHA-256 is the real archive's, so the n8felton checksum step, which
        # these tests cannot load anyway, is not run.
        skip = (*NOT_RUN, "SHA256Checksum", "PkgCreator")
        base_env = self.base_env("AppleSimulatorRuntime.pkg")
        run = run_recipe("AppleSimulatorRuntime.pkg", base_env, skip=skip)
        self.assertEqual(
            run.steps,
            [
                "AppleSimulatorRuntimeProvider",
                "EndOfCheckPhase",
                "URLDownloader",
                "AppleSimulatorRuntimeUnpacker",
                "PkgRootCreator",
                "FileCreator",
                "PkgRootCreator",
                "AppleSimulatorRuntimeUnpacker",
            ],
        )
        pkgroot = Path(run.env["pkgroot"])
        staged = pkgroot / "private/tmp/SimulatorRuntimes/iOS_27.3_24C64.dmg"
        self.assertEqual(staged.read_text(encoding="utf-8"), "signed")
        # /private/tmp keeps macOS's own mode, sticky and world-writable, in the payload.
        self.assertEqual((pkgroot / "private/tmp").stat().st_mode & 0o7777, 0o1777)
        self.assertEqual(len(Path(logs["aea"]).read_text().splitlines()), 1)
        # The postinstall is written into the cache, executable, and parses as zsh.
        postinstall = Path(base_env["RECIPE_CACHE_DIR"]) / "scripts" / "postinstall"
        self.assertEqual(postinstall.stat().st_mode & 0o777, 0o755)
        postinstall_text = postinstall.read_text(encoding="utf-8")
        self.assertNotIn("%", postinstall_text)
        self.assertIn(
            'IMAGE="$3/private/tmp/SimulatorRuntimes/iOS_27.3_24C64.dmg"', postinstall_text
        )
        self.assertIn(r"grep -Eq '\(24C64\) - [0-9A-F-]+ \(Ready\)'", postinstall_text)
        if Path("/bin/zsh").exists():
            subprocess.run(["/bin/zsh", "-n", str(postinstall)], check=True)
        # Each platform's package gets its own receipt, and an iOS image over 8 GiB needs the
        # large payload format.
        pkg_request = recipe("AppleSimulatorRuntime.pkg")["Process"][-1]["Arguments"]["pkg_request"]
        self.assertEqual(pkg_request["id"], "%PKG_ID_PREFIX%.%PLATFORM%")
        self.assertEqual(
            pkg_request["pkgbuild_args"], ["--large-payload", "--min-os-version", "12.0"]
        )
        # The munki recipe's pkginfo, from a run that skips the download, the build and the
        # import; %build% in its scripts is the runtime's.
        munki_skip = (
            *skip,
            "URLDownloader",
            "AppleSimulatorRuntimeUnpacker",
            "PkgRootCreator",
            "FileCreator",
        )
        base_env = self.base_env("AppleSimulatorRuntime.munki")
        add_route(self.fake, PALLAS_URL, RUNTIME_FIXTURES / "pallas-24C64.jwt")
        pkginfo = run_recipe("AppleSimulatorRuntime.munki", base_env, skip=munki_skip).env[
            "pkginfo"
        ]
        self.assertEqual(
            {key: pkginfo[key] for key in ("name", "display_name", "version", "update_for")},
            {
                "name": "iOSSimulatorRuntime",
                "display_name": "iOS 27.3 Simulator Runtime (24C64)",
                # 24C64 is the index's second iOS 27.3 build, after beta 2.
                "version": "27.3.0.2",
                "update_for": ["Xcode"],
            },
        )
        self.assertIn(
            r"grep -Eq '\(24C64\) - [0-9A-F-]+ \(Ready\)' && exit 1", pkginfo["installcheck_script"]
        )
        # Munki gates on the signed architectures, so no architecture text reaches the script.
        self.assertEqual(pkginfo["supported_architectures"], ["arm64"])
        # pkgbuild's large payload format needs macOS 12.
        self.assertEqual(pkginfo["minimum_os_version"], "12.0")
        self.assertNotIn("arm64", pkginfo["installcheck_script"])
        self.assertIn("simctl runtime delete 24C64\n", pkginfo["uninstall_script"])
        self.assertEqual(
            (pkginfo["uninstallable"], pkginfo["uninstall_method"]), (True, "uninstall_script")
        )
        # A platform override names the item and the display name.
        add_route(self.fake, PALLAS_URL, RUNTIME_FIXTURES / "pallas-24K310.jwt")
        pkginfo = run_recipe(
            "AppleSimulatorRuntime.munki",
            base_env,
            {"NAME": "tvOSSimulatorRuntime", "PLATFORM": "tvOS"},
            skip=munki_skip,
        ).env["pkginfo"]
        self.assertEqual(
            (pkginfo["name"], pkginfo["display_name"]),
            ("tvOSSimulatorRuntime", "tvOS 27.3 Simulator Runtime (24K310)"),
        )
        self.assertIn("simctl runtime delete 24K310\n", pkginfo["uninstall_script"])
        # Strings still holding a %KEY% reference: none.
        strings = [value for value in pkginfo.values() if isinstance(value, str)]
        self.assertEqual([text for text in strings if VARIABLE.search(text)], [])

    @staticmethod
    def ipsw_urls() -> List[str]:
        """Every FirmwareURL in the iTunes fixture."""
        feed = plistlib.loads(ITUNES_PATH.read_bytes())
        return re.findall(r"https://\S+?\.ipsw", repr(feed))


class MunkiPkginfoTests(unittest.TestCase):
    """The pkginfo each munki recipe hands MunkiImporter, from a run that skips the download, the
    build and the import, which do not change it."""

    def setUp(self) -> None:
        self.fake = start_fake_curl(self)
        route_dists(self.fake)
        add_route(
            self.fake,
            CATALOG_URL,
            gzip.compress(plistlib.dumps(CATALOG)),
            last_modified=CATALOG_LAST_MODIFIED,
        )
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.temp_path = Path(temp_dir.name)

    def pkginfo(self, name: str, **overrides: Any) -> Dict[str, Any]:
        base_env = {
            "RECIPE_CACHE_DIR": str(self.temp_path),
            "CURL_PATH": self.fake.curl_path,
            "verbose": 0,
        }
        downloads_and_build = (
            "URLDownloader",
            "AppleSoftwareUpdateProductDownloader",
            "AppleSoftwareUpdateProductBuilder",
        )
        skip = (*NOT_RUN, *downloads_and_build)
        return run_recipe(name, base_env, overrides, skip=skip).env["pkginfo"]

    def test_command_line_tools(self) -> None:
        self.assertEqual(
            self.pkginfo("AppleCLTools.munki"),
            {
                "catalogs": ["testing"],
                "category": "Development",
                "description": CLT_DESCRIPTION,
                "developer": "Apple Inc.",
                "display_name": "Xcode Command Line Tools",
                "maximum_os_version": "27.99",
                "minimum_os_version": "26.6",
                "name": "AppleCLTools",
                "supported_architectures": ["arm64"],
                "unattended_install": True,
                "version": "27.3",
            },
        )

    def test_command_line_tools_lines(self) -> None:
        expected = {
            "26": ("26.6", "26.2", "26.99", ["x86_64", "arm64"]),
            "16": ("16.4", "15.3", "15.99", ["x86_64", "arm64"]),
            "15": ("15.3", "14.0", "15.3.99", ["x86_64", "arm64"]),
        }
        for major_version, outputs in expected.items():
            with self.subTest(major_version=major_version):
                pkginfo = self.pkginfo(
                    "AppleCLTools.munki", MAJOR_VERSION=major_version, NAME="XcodeCLITools"
                )
                self.assertEqual(
                    (
                        pkginfo["version"],
                        pkginfo["minimum_os_version"],
                        pkginfo["maximum_os_version"],
                        pkginfo["supported_architectures"],
                    ),
                    outputs,
                )
                self.assertEqual(pkginfo["name"], "XcodeCLITools")

    def test_override_changes_description_but_not_version_or_range(self) -> None:
        override_pkginfo = {
            **recipe("AppleCLTools.munki")["Input"]["pkginfo"],
            "description": "Our build of the tools.",
            "version": "1.0",
            "minimum_os_version": "10.0",
        }
        pkginfo = self.pkginfo("AppleCLTools.munki", pkginfo=override_pkginfo)
        self.assertEqual(pkginfo["description"], "Our build of the tools.")
        self.assertEqual((pkginfo["version"], pkginfo["minimum_os_version"]), ("27.3", "26.6"))

    def test_pro_video_formats_and_content(self) -> None:
        cases = {
            "AppleProVideoFormats.munki": (
                "3.2.1.1790272536",
                {"minimum_os_version": "11.0.1"},
                "Pro Video Formats",
            ),
            "AppleFinalCutProContent.munki": (
                "1.0.0.0.1.1769503355",
                {},
                "Final Cut Pro Supplemental Content",
            ),
            "AppleMotionContent.munki": ("1.0.0.0.1.1769503355", {}, "Motion Supplemental Content"),
        }
        for name, (version, bounds, display_name) in cases.items():
            with self.subTest(recipe=name):
                pkginfo = self.pkginfo(name)
                self.assertEqual(pkginfo["version"], version)
                self.assertEqual(pkginfo["display_name"], display_name)
                self.assertEqual(pkginfo["supported_architectures"], ["x86_64", "arm64"])
                # The pkginfo's macOS bounds, whichever are set.
                pkginfo_bounds = {
                    key: pkginfo[key]
                    for key in ("minimum_os_version", "maximum_os_version")
                    if key in pkginfo
                }
                self.assertEqual(pkginfo_bounds, bounds)
                self.assertEqual(
                    (pkginfo["category"], pkginfo["unattended_install"]), ("Video", True)
                )
                self.assertEqual(
                    pkginfo["description"], recipe(name)["Input"]["pkginfo"]["description"]
                )

    def test_pro_video_formats_blocking_application(self) -> None:
        pkginfo = self.pkginfo("AppleProVideoFormats.munki")
        # The executable name, which both Compressor editions' bundles run.
        self.assertEqual(pkginfo["blocking_applications"], ["Compressor"])

    def test_installer_bounds_from_the_dist_are_merged(self) -> None:
        # A maximum in the installer's .dist reaches the pkginfo through the provider's
        # additional_pkginfo, which the explicit merger used to replace.
        golden_gate = dist_fixture("142-81311").read_text(encoding="utf-8")
        bounded = golden_gate.replace(
            '<os-version min="11.0"/>', '<os-version min="11.0" before="28.0"/>'
        )
        add_route(self.fake, english_dist_url("142-81311"), bounded)
        pkginfo = self.pkginfo("MacOSInstallAssistant.munki")
        self.assertEqual(
            (pkginfo["minimum_os_version"], pkginfo["maximum_os_version"]), ("11.0", "27.99")
        )

    def test_macos_installer(self) -> None:
        pkginfo = self.pkginfo("MacOSInstallAssistant.munki")
        # The three keys the merger fills in from the provider, besides the description.
        self.assertEqual(
            {key: pkginfo[key] for key in ("display_name", "version", "minimum_os_version")},
            {
                "display_name": "Install macOS 27 Golden Gate",
                "version": "27.3",
                "minimum_os_version": "11.0",
            },
        )
        self.assertIn("(macOS 27.3, build 26C62)", pkginfo["description"])
        self.assertIs(pkginfo["unattended_install"], False)
        self.assertNotIn("maximum_os_version", pkginfo)
        pkginfo = self.pkginfo(
            "MacOSInstallAssistant.munki", MAJOR_VERSION="26", NAME="MacOSInstallAssistant26"
        )
        self.assertEqual(
            (pkginfo["name"], pkginfo["display_name"], pkginfo["minimum_os_version"]),
            ("MacOSInstallAssistant26", "Install macOS Tahoe", "10.15"),
        )

    def test_no_value_is_left_as_a_literal_variable(self) -> None:
        for path in sorted(RECIPES_DIR.glob("*.munki.recipe")):
            # AppleGit's chain unpacks the real tools package, and its pkginfo is all Input.
            # AppleSimulatorRuntime.munki reads other feeds; test_simulator_runtime_recipes
            # checks its pkginfo.
            if path.stem in ("AppleGit.munki", "AppleSimulatorRuntime.munki"):
                continue
            with self.subTest(recipe=path.stem):
                pkginfo = self.pkginfo(path.stem)
                # Every string in the pkginfo, list items included.
                strings = [
                    value
                    for values in pkginfo.values()
                    for value in (values if isinstance(values, list) else [values])
                    if isinstance(value, str)
                ]
                # Strings still holding a %KEY% reference: none.
                self.assertEqual([text for text in strings if VARIABLE.search(text)], [])


@unittest.skipUnless(ON_MACOS, NEEDS_MACOS)
class ProductBuildTests(RecipeTestCase):
    """The pkg recipes end to end: catalog, download and productbuild with Apple's .dist, from
    payload-free component packages carrying the .dist's file names and identifiers. They are
    unsigned, so the signature check is disabled; ProductBuilderTests covers it."""

    def build(self, name: str, product_key: str, **overrides: Any) -> RecipeRun:
        components = self.temp_path / "components"
        components.mkdir(exist_ok=True)
        package_bytes: Dict[str, bytes] = {}
        for filename, identifier in package_identifiers(dist_fixture(product_key)).items():
            component = components / filename
            build_cmd = ["/usr/bin/pkgbuild", "--nopayload", "--identifier", identifier]
            build_cmd += ["--version", "1.0", str(component)]
            subprocess.run(build_cmd, capture_output=True, check=True)
            package_bytes[filename] = component.read_bytes()
        self.serve_product(product_key, package_bytes)
        overrides = {**overrides, "DISABLE_CODE_SIGNATURE_VERIFICATION": True}
        return run_recipe(name, self.base_env(name), overrides)

    def expanded_names(self, pkg_path: str) -> List[str]:
        expanded = self.temp_path / "expanded"
        subprocess.run(["/usr/sbin/pkgutil", "--expand", pkg_path, str(expanded)], check=True)
        return sorted(os.listdir(expanded))

    def test_pro_video_formats_product(self) -> None:
        run = self.build("AppleProVideoFormats.pkg", "093-49976")
        self.assertEqual(
            Path(run.env["pkg_path"]).name, "AppleProVideoFormats-3.2.1.1790272536.pkg"
        )
        self.assertEqual(
            self.expanded_names(run.env["pkg_path"]),
            ["Distribution", "MXFPlugIns.pkg", "ProVideoFormats.pkg"],
        )

    def test_command_line_tools_26_product(self) -> None:
        run = self.build("AppleCLTools.pkg", "140-17812", MAJOR_VERSION="26")
        self.assertEqual(Path(run.env["pkg_path"]).name, "AppleCLTools-26.6.0.0.1781586589.pkg")
        names = self.expanded_names(run.env["pkg_path"])
        self.assertEqual(len(names), 10)
        self.assertIn("CLTools_Executables_Universal.pkg", names)
        self.assertEqual(
            run.env["pkg_creator_summary_result"]["data"]["version"], "26.6.0.0.1781586589"
        )


if __name__ == "__main__":
    unittest.main()
