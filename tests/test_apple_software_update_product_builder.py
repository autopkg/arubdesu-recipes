"""AppleSoftwareUpdateProductBuilder with real pkgbuild and productbuild: component packages are
built here, payload-free and unsigned, and the product is expanded afterwards to see what it
holds. Elsewhere, as in CI on Linux, the components are placeholder files, and only the tests that
stop before the signature check and productbuild run."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict

# pyright: reportMissingImports=false
from autopkglib import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    ProcessorError,
)

from tests.support import load_processor, run_processor

BUILDER = load_processor("SharedProcessors/AppleSoftwareUpdateProductBuilder.py")
ON_MACOS = sys.platform == "darwin"
NEEDS_MACOS = "pkgbuild, productbuild and pkgutil exist only on macOS"
COMPONENTS = ("Alpha.pkg", "Beta.pkg")
PRODUCT_DIST = """<?xml version="1.0" encoding="utf-8"?>
<installer-gui-script minSpecVersion="2">
    <options customize="never"/>
    <choices-outline><line choice="su"/></choices-outline>
    <choice id="su" title="Example">
        <pkg-ref id="com.example.pkg.Alpha"/>
        <pkg-ref id="com.example.pkg.Beta"/>
    </choice>
    <pkg-ref id="com.example.pkg.Alpha" version="1.0">Alpha.pkg</pkg-ref>
    <pkg-ref id="com.example.pkg.Beta" version="1.0">Beta.pkg</pkg-ref>
</installer-gui-script>
"""


class ProductBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.temp_path = Path(temp_dir.name)
        self.product_dir = self.temp_path / "product"
        self.product_dir.mkdir()
        for component in COMPONENTS:
            identifier = f"com.example.pkg.{Path(component).stem}"
            build_cmd = ["/usr/bin/pkgbuild", "--nopayload", "--identifier", identifier]
            build_cmd += ["--version", "1.0", str(self.product_dir / component)]
            if ON_MACOS:
                subprocess.run(build_cmd, capture_output=True, check=True)
            else:
                (self.product_dir / component).write_bytes(b"placeholder component")
        self.dist_path = self.product_dir / "product.dist"
        self.dist_path.write_text(PRODUCT_DIST, encoding="utf-8")

    def run_builder(self, **inputs: Any) -> Dict[str, Any]:
        env = {
            "product_dir": str(self.product_dir),
            "product_dist_path": str(self.dist_path),
            "pkgname": "Example-1.0",
            "RECIPE_CACHE_DIR": str(self.temp_path),
            "version": "1.0",
            "verbose": 0,
        }
        return run_processor(BUILDER, {**env, **inputs})

    @unittest.skipUnless(ON_MACOS, NEEDS_MACOS)
    def test_builds_product_holding_every_component(self) -> None:
        env = self.run_builder(DISABLE_CODE_SIGNATURE_VERIFICATION=True)
        pkg_path = self.temp_path / "Example-1.0.pkg"
        self.assertEqual(env["pkg_path"], str(pkg_path))
        self.assertEqual(
            env["pkg_creator_summary_result"]["data"], {"version": "1.0", "pkg_path": str(pkg_path)}
        )
        expanded = self.temp_path / "expanded"
        subprocess.run(["/usr/sbin/pkgutil", "--expand", str(pkg_path), str(expanded)], check=True)
        # What the expanded product holds, by name.
        self.assertEqual(
            sorted(path.name for path in expanded.iterdir()),
            ["Alpha.pkg", "Beta.pkg", "Distribution"],
        )
        self.assertFalse((self.temp_path / "Example-1.0.pkg.building").exists())
        self.assertIs(env["new_package_request"], True)

    @unittest.skipUnless(ON_MACOS, NEEDS_MACOS)
    def test_unsigned_component_fails_the_signature_check(self) -> None:
        with self.assertRaises(ProcessorError):
            self.run_builder()
        self.assertFalse((self.temp_path / "Example-1.0.pkg").exists())

    def test_existing_product_is_kept(self) -> None:
        pkg_path = self.temp_path / "Example-1.0.pkg"
        pkg_path.write_bytes(b"built earlier")
        env = self.run_builder()
        self.assertEqual(env["pkg_path"], str(pkg_path))
        self.assertEqual(pkg_path.read_bytes(), b"built earlier")
        self.assertIs(env["new_package_request"], False)

    def test_no_folder_to_build_in_is_a_processor_error(self) -> None:
        with self.assertRaisesRegex(ProcessorError, "pkgdir or RECIPE_CACHE_DIR must be set"):
            self.run_builder(RECIPE_CACHE_DIR="", DISABLE_CODE_SIGNATURE_VERIFICATION=True)

    def test_stops_with_processor_error(self) -> None:
        cases = {
            "component missing": (
                PRODUCT_DIST.replace("Beta.pkg</pkg-ref>", "Missing.pkg</pkg-ref>"),
                r"names packages not in .*\['Missing.pkg'\]",
            ),
            "no package named": (
                "<installer-gui-script><pkg-ref id='a'/></installer-gui-script>",
                "names no packages",
            ),
            "not XML": ("<installer-gui-script>", "Cannot read"),
        }
        for case, (dist_text, message) in cases.items():
            with self.subTest(case=case):
                self.dist_path.write_text(dist_text, encoding="utf-8")
                with self.assertRaisesRegex(ProcessorError, message):
                    self.run_builder(DISABLE_CODE_SIGNATURE_VERIFICATION=True)
                self.assertFalse((self.temp_path / "Example-1.0.pkg.building").exists())

    @unittest.skipUnless(ON_MACOS, NEEDS_MACOS)
    def test_productbuild_failure(self) -> None:
        missing_dir = self.temp_path / "missing"
        with self.assertRaisesRegex(ProcessorError, "productbuild failed"):
            self.run_builder(DISABLE_CODE_SIGNATURE_VERIFICATION=True, pkgdir=str(missing_dir))
        self.assertFalse(missing_dir.exists())


if __name__ == "__main__":
    unittest.main()
