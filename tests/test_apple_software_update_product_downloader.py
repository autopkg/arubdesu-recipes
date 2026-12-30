"""AppleSoftwareUpdateProductDownloader, with packages built here in xar's layout so the catalog's
Digest, the SHA-1 of a package's compressed table of contents, can be checked for real."""

import hashlib
import plistlib
import struct
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# pyright: reportMissingImports=false
from autopkglib import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    ProcessorError,
)

from tests.support import (
    add_route,
    load_processor,
    logged_requests,
    requested_urls,
    run_processor,
    run_standalone,
    start_fake_curl,
)

DOWNLOADER_PATH = "SharedProcessors/AppleSoftwareUpdateProductDownloader.py"
DOWNLOADER = load_processor(DOWNLOADER_PATH)
PRODUCT_KEY = "000-00002"
VERSION = "27.3.0.0.1796019205"
BASE_URL = f"https://swcdn.apple.com/content/downloads/{PRODUCT_KEY}"
DIST_URL = f"https://swdist.apple.com/content/downloads/{PRODUCT_KEY}.English.dist"
SELECTION_RECORD = "apple_software_update_selection.plist"
# magic, header size, version, compressed and uncompressed table-of-contents lengths, checksum
# algorithm: xar's 28-byte header.
XAR_HEADER = struct.Struct(">4sHHQQI")


def xar_bytes(table_of_contents: bytes, payload: bytes) -> bytes:
    header = XAR_HEADER.pack(b"xar!", XAR_HEADER.size, 1, len(table_of_contents), 0, 1)
    return header + table_of_contents + payload


def toc_digest(package_bytes: bytes) -> str:
    """The catalog's Digest for a flat package: SHA-1 of its compressed table of contents."""
    _, header_size, _, toc_length, _, _ = XAR_HEADER.unpack(package_bytes[: XAR_HEADER.size])
    toc_end = header_size + toc_length
    table_of_contents = package_bytes[header_size:toc_end]
    return hashlib.sha1(table_of_contents, usedforsecurity=False).hexdigest().upper()


def catalog_entry(url: str, package_bytes: bytes) -> Dict[str, Any]:
    """What AppleSoftwareUpdateCatalogProvider puts in product_packages for one package."""
    return {
        "url": url,
        "filename": url.rsplit("/", 1)[1],
        "size": len(package_bytes),
        "digest": toc_digest(package_bytes),
    }


class ProductDownloaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = start_fake_curl(self)
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.cache_dir = Path(temp_dir.name)
        self.product_dir = self.cache_dir / "downloads" / "products" / PRODUCT_KEY
        self.packages: List[Dict[str, Any]] = []
        self.package_bytes: Dict[str, bytes] = {}
        for filename in ("Main.pkg", "Extra.pkg"):
            package_bytes = xar_bytes(f"<toc>{filename}</toc>".encode(), b"payload " * 32)
            self.packages.append(catalog_entry(f"{BASE_URL}/{filename}", package_bytes))
            self.package_bytes[filename] = package_bytes
            add_route(self.fake, f"{BASE_URL}/{filename}", package_bytes)
        add_route(self.fake, DIST_URL, "<installer-gui-script/>")

    def run_downloader(
        self, inputs: Optional[Dict[str, Any]] = None, /, **keyword_inputs: Any
    ) -> Dict[str, Any]:
        env = {
            "product_packages": self.packages,
            "product_key": PRODUCT_KEY,
            "version": VERSION,
            "dist_url": DIST_URL,
            "package_filename": "Main.pkg",
            "RECIPE_CACHE_DIR": str(self.cache_dir),
            "CURL_PATH": self.fake.curl_path,
            "verbose": 0,
        }
        return run_processor(DOWNLOADER, {**env, **(inputs or {}), **keyword_inputs})

    def record(self) -> Any:
        return plistlib.loads((self.cache_dir / SELECTION_RECORD).read_bytes())

    def test_downloads_every_package_and_the_dist(self) -> None:
        env = self.run_downloader()
        # Every download gives up after 30 stalled seconds, as URLDownloader's do.
        self.assertEqual({request["speed_time"] for request in logged_requests(self.fake)}, {"30"})
        self.assertEqual(env["product_dir"], str(self.product_dir))
        self.assertEqual(env["pathname"], str(self.product_dir / "Main.pkg"))
        self.assertEqual(env["product_dist_path"], str(self.product_dir / "product.dist"))
        self.assertTrue(env["download_changed"])
        # The product folder's files, by name.
        self.assertEqual(
            sorted(path.name for path in self.product_dir.iterdir()),
            ["Extra.pkg", "Main.pkg", "product.dist"],
        )
        self.assertEqual(
            (self.product_dir / "Extra.pkg").read_bytes(), self.package_bytes["Extra.pkg"]
        )
        self.assertEqual(
            (self.product_dir / "product.dist").read_text(encoding="utf-8"),
            "<installer-gui-script/>",
        )

    def test_records_the_product_key_and_version(self) -> None:
        self.assertFalse((self.cache_dir / SELECTION_RECORD).exists())
        self.run_downloader()
        self.assertEqual(self.record(), {"product_key": PRODUCT_KEY, "version": VERSION})
        # A later product replaces the record.
        self.run_downloader(version="27.4")
        self.assertEqual(self.record(), {"product_key": PRODUCT_KEY, "version": "27.4"})
        # Written aside and renamed, so nothing is left under the temporary name.
        self.assertEqual(
            sorted(path.name for path in self.cache_dir.glob(f"{SELECTION_RECORD}*")),
            [SELECTION_RECORD],
        )

    def test_one_package_download_records_too(self) -> None:
        self.run_downloader(only_package_filename="True")
        self.assertEqual(self.record(), {"product_key": PRODUCT_KEY, "version": VERSION})

    def test_failed_download_leaves_the_record_alone(self) -> None:
        self.run_downloader()
        failures: Dict[str, Tuple[Dict[str, Any], str]] = {
            "digest mismatch": (
                {"product_packages": [{**self.packages[0], "digest": "0" * 40}]},
                "does not match",
            ),
            "dist missing": ({"dist_url": f"{DIST_URL}.missing"}, "returned error: 404"),
            "package missing from the product": (
                {"package_filename": "Absent.pkg"},
                "The product has no Absent.pkg",
            ),
        }
        for case, (inputs, message) in failures.items():
            with self.subTest(case=case):
                with self.assertRaisesRegex(ProcessorError, message):
                    self.run_downloader(inputs, version="99.0")
                self.assertEqual(self.record(), {"product_key": PRODUCT_KEY, "version": VERSION})

    def test_removing_an_earlier_product_removes_its_record(self) -> None:
        self.run_downloader()
        # Another product whose package download fails after the earlier product is removed.
        missing = {**self.packages[0], "url": f"{BASE_URL}/missing/Main.pkg"}
        with self.assertRaisesRegex(ProcessorError, "returned error: 404"):
            self.run_downloader(product_key="000-00003", product_packages=[missing])
        self.assertFalse(self.product_dir.exists())
        self.assertFalse((self.cache_dir / SELECTION_RECORD).exists())

    def test_refused_selection_keeps_the_earlier_product(self) -> None:
        self.run_downloader()
        other_package = {**self.packages[0], "filename": "Other.pkg"}
        with self.assertRaisesRegex(ProcessorError, "The product has no Main.pkg"):
            self.run_downloader(product_key="000-00004", product_packages=[other_package])
        self.assertTrue((self.product_dir / "Main.pkg").is_file())
        self.assertEqual(self.record(), {"product_key": PRODUCT_KEY, "version": VERSION})
        self.assertFalse((self.product_dir.parent / "000-00004").exists())

    def test_version_is_required(self) -> None:
        env = {
            "product_packages": self.packages,
            "product_key": PRODUCT_KEY,
            "dist_url": DIST_URL,
            "package_filename": "Main.pkg",
            "RECIPE_CACHE_DIR": str(self.cache_dir),
            "CURL_PATH": self.fake.curl_path,
        }
        with self.assertRaisesRegex(ProcessorError, "requires version"):
            run_processor(DOWNLOADER, env)
        self.assertEqual(requested_urls(self.fake), [])

    def test_matching_packages_are_not_downloaded_again(self) -> None:
        self.run_downloader()
        first_run_requests = len(requested_urls(self.fake))
        env = self.run_downloader()
        self.assertFalse(env["download_changed"])
        # Only the .dist is fetched on the second run.
        self.assertEqual(requested_urls(self.fake)[first_run_requests:], [DIST_URL])

    def test_damaged_package_is_downloaded_again(self) -> None:
        self.run_downloader()
        (self.product_dir / "Main.pkg").write_bytes(b"x" * self.packages[0]["size"])
        first_run_requests = len(requested_urls(self.fake))
        env = self.run_downloader()
        self.assertTrue(env["download_changed"])
        self.assertEqual(
            requested_urls(self.fake)[first_run_requests:], [f"{BASE_URL}/Main.pkg", DIST_URL]
        )
        self.assertEqual(
            (self.product_dir / "Main.pkg").read_bytes(), self.package_bytes["Main.pkg"]
        )

    def test_removes_stale_files_and_other_products(self) -> None:
        products_dir = self.cache_dir / "downloads" / "products"
        (products_dir / "000-00001").mkdir(parents=True)
        self.product_dir.mkdir()
        (self.product_dir / "Dropped.pkg").write_bytes(b"old")
        (self.product_dir / "Main.pkg.download").write_bytes(b"interrupted")
        env = self.run_downloader()
        # The product folders left, and the files in this product's.
        self.assertEqual([path.name for path in products_dir.iterdir()], [PRODUCT_KEY])
        self.assertEqual(
            sorted(path.name for path in Path(env["product_dir"]).iterdir()),
            ["Extra.pkg", "Main.pkg", "product.dist"],
        )

    def test_given_download_dir_keeps_other_folders(self) -> None:
        shared_dir = self.cache_dir / "shared"
        (shared_dir / "Unrelated").mkdir(parents=True)
        # A package another recipe sharing this folder downloaded into the same product.
        (shared_dir / PRODUCT_KEY).mkdir()
        (shared_dir / PRODUCT_KEY / "Other.pkg").write_bytes(b"kept")
        env = self.run_downloader(download_dir=str(shared_dir), only_package_filename="True")
        self.assertEqual((shared_dir / PRODUCT_KEY / "Other.pkg").read_bytes(), b"kept")
        # Folders left in the given download_dir.
        self.assertEqual(
            sorted(path.name for path in shared_dir.iterdir()), [PRODUCT_KEY, "Unrelated"]
        )
        self.assertEqual(env["product_dir"], str(shared_dir / PRODUCT_KEY))

    def test_package_not_in_catalog_is_refused_before_download(self) -> None:
        # A same-named file left in a given download_dir by an earlier product is not verified.
        shared_dir = self.cache_dir / "shared"
        (shared_dir / PRODUCT_KEY).mkdir(parents=True)
        (shared_dir / PRODUCT_KEY / "Old.pkg").write_bytes(b"unverified")
        with self.assertRaisesRegex(ProcessorError, "The product has no Old.pkg"):
            self.run_downloader(download_dir=str(shared_dir), package_filename="Old.pkg")
        self.assertEqual(
            sorted(path.name for path in (shared_dir / PRODUCT_KEY).iterdir()), ["Old.pkg"]
        )

    def test_only_package_filename(self) -> None:
        # AutoPkg substitutes a recipe's <true/> as "True" and <false/> as "".
        for only_value, expected in (("True", ["Main.pkg"]), ("", ["Extra.pkg", "Main.pkg"])):
            with self.subTest(only_package_filename=only_value):
                env = self.run_downloader(only_package_filename=only_value)
                # Package files left in the product folder, the .dist aside.
                packages = sorted(
                    path.name
                    for path in Path(env["product_dir"]).iterdir()
                    if path.suffix == ".pkg"
                )
                self.assertEqual(packages, expected)

    def test_catalog_mismatches_stop_the_run(self) -> None:
        main_entry = self.packages[0]
        cases = {
            "size": {**main_entry, "size": main_entry["size"] + 1},
            "digest": {**main_entry, "digest": "0" * 40},
        }
        for case, entry in cases.items():
            with (
                self.subTest(case=case),
                self.assertRaisesRegex(
                    ProcessorError, "Main.pkg does not match the catalog's size"
                ),
            ):
                self.run_downloader(product_packages=[entry, self.packages[1]])
            self.assertEqual(list(self.product_dir.glob("*.download")), [])

    def test_no_digest_checks_size_only(self) -> None:
        not_xar = b"not a xar archive"
        add_route(self.fake, f"{BASE_URL}/Plain.pkg", not_xar)
        entry = {"url": f"{BASE_URL}/Plain.pkg", "filename": "Plain.pkg", "size": len(not_xar)}
        env = self.run_downloader(
            product_packages=[{**entry, "digest": ""}], package_filename="Plain.pkg"
        )
        self.assertEqual(Path(env["pathname"]).read_bytes(), not_xar)
        with self.assertRaisesRegex(ProcessorError, "does not match"):
            self.run_downloader(
                product_packages=[{**entry, "digest": "ab" * 20}], package_filename="Plain.pkg"
            )

    def test_failed_download_leaves_no_partial_file(self) -> None:
        add_route(self.fake, f"{BASE_URL}/Extra.pkg", status=404)
        with self.assertRaisesRegex(ProcessorError, "returned error: 404"):
            self.run_downloader()
        # Nothing named *.download survives the failure.
        self.assertEqual([path.name for path in self.product_dir.glob("*.download")], [])

    def test_missing_inputs_stop_the_run(self) -> None:
        cases: Dict[str, Tuple[Dict[str, Any], str]] = {
            "empty product": ({"product_packages": []}, "product_packages is empty"),
            "no such package, only that one wanted": (
                {"package_filename": "Absent.pkg", "only_package_filename": True},
                "The product has no Absent.pkg",
            ),
            "no such package": (
                {"package_filename": "Absent.pkg"},
                "The product has no Absent.pkg",
            ),
        }
        for case, (inputs, message) in cases.items():
            with self.subTest(case=case), self.assertRaisesRegex(ProcessorError, message):
                self.run_downloader(inputs)

    def test_download_dir_without_recipe_cache_dir(self) -> None:
        # No selection record is written without RECIPE_CACHE_DIR, so a standalone run with
        # download_dir downloads and exits 0.
        input_plist = {
            "product_packages": self.packages,
            "product_key": PRODUCT_KEY,
            "version": VERSION,
            "dist_url": DIST_URL,
            "package_filename": "Main.pkg",
            "download_dir": str(self.cache_dir / "products"),
            "CURL_PATH": self.fake.curl_path,
        }
        completed = run_standalone(
            self, DOWNLOADER_PATH, [], stdin_data=plistlib.dumps(input_plist)
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        product_dir = self.cache_dir / "products" / PRODUCT_KEY
        self.assertTrue((product_dir / "Main.pkg").is_file())
        self.assertEqual(list(self.cache_dir.rglob("apple_software_update_selection.plist")), [])


if __name__ == "__main__":
    unittest.main()
