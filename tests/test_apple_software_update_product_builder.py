"""AppleSoftwareUpdateProductBuilder with real pkgbuild and productbuild: component packages are
built here, payload-free and unsigned, and the product is expanded afterwards to see what it
holds. Elsewhere, as in CI on Linux, the components are placeholder files, and only the tests that
stop before the signature check and productbuild run.

Off macOS the builder uses autopkglib.applefmt.product (autopkg/autopkg#1100), which AutoPkg 3.0.0
lacks: tests stand in for it, and NotMacRealApplefmtTests runs the real one when AUTOPKGLIB_PR1100
names the Code folder of an AutoPkg checkout that has it."""

import os
import subprocess
import sys
import tempfile
import types
import unittest
import xml.etree.ElementTree as ElementTree
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

import autopkglib  # ty: ignore[import-not-found]  # pylint: disable=import-error

# pyright: reportMissingImports=false
from autopkglib import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    ProcessorError,
)

from tests.support import load_processor, run_processor

BUILDER = load_processor("SharedProcessors/AppleSoftwareUpdateProductBuilder.py")
BUILDER_GLOBALS = BUILDER.main.__globals__
APPLEFMT_CODE = os.environ.get("AUTOPKGLIB_PR1100", "")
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


def stand_in_applefmt(calls: List[Any], error: Any = None) -> Dict[str, types.ModuleType]:
    """sys.modules entries for an autopkglib.applefmt whose build_product_archive records its
    arguments and writes the output, or raises error."""
    product = types.ModuleType("autopkglib.applefmt.product")
    xar = types.ModuleType("autopkglib.applefmt.xar")
    # vars() rather than attribute assignment, which type checkers refuse on a ModuleType.
    vars(product)["ProductError"] = type("ProductError", (Exception,), {})
    vars(xar)["XarError"] = type("XarError", (Exception,), {})

    def build_product_archive(dist_path: str, component_paths: List[str], output: str) -> None:
        calls.append((dist_path, component_paths, output))
        if error:
            raise error(product, xar)
        Path(output).write_bytes(b"product archive")

    vars(product)["build_product_archive"] = build_product_archive
    applefmt = types.ModuleType("autopkglib.applefmt")
    vars(applefmt).update(product=product, xar=xar)
    return {
        "autopkglib.applefmt": applefmt,
        "autopkglib.applefmt.product": product,
        "autopkglib.applefmt.xar": xar,
    }


class NotMacTests(ProductBuilderTests):
    """The Linux branch, with is_mac patched to False and placeholder components, since the
    stand-in never reads them."""

    def setUp(self) -> None:
        super().setUp()
        mac_patch = mock.patch.dict(BUILDER_GLOBALS, {"is_mac": lambda: False})
        mac_patch.start()
        self.addCleanup(mac_patch.stop)

    # The inherited macOS-only tests do not apply here.
    test_builds_product_holding_every_component = None  # type: ignore[assignment]
    test_unsigned_component_fails_the_signature_check = None  # type: ignore[assignment]
    test_productbuild_failure = None  # type: ignore[assignment]

    def test_builds_with_applefmt(self) -> None:
        calls: List[Any] = []
        with mock.patch.dict(sys.modules, stand_in_applefmt(calls)):
            env = self.run_builder(DISABLE_CODE_SIGNATURE_VERIFICATION=True)
        pkg_path = self.temp_path / "Example-1.0.pkg"
        self.assertEqual(env["pkg_path"], str(pkg_path))
        self.assertEqual(pkg_path.read_bytes(), b"product archive")
        components = [str(self.product_dir / name) for name in COMPONENTS]
        self.assertEqual(calls, [(str(self.dist_path), components, f"{pkg_path}.building")])
        self.assertFalse((self.temp_path / "Example-1.0.pkg.building").exists())

    def test_build_errors_are_processor_errors(self) -> None:
        errors = {
            "ProductError": lambda product, xar: product.ProductError("no root"),
            "XarError": lambda product, xar: xar.XarError("damaged"),
            "OSError": lambda product, xar: OSError("disk full"),
        }
        for case, error in errors.items():
            with self.subTest(case=case):
                with mock.patch.dict(sys.modules, stand_in_applefmt([], error)):
                    with self.assertRaisesRegex(ProcessorError, "Building the product failed"):
                        self.run_builder(DISABLE_CODE_SIGNATURE_VERIFICATION=True)
                self.assertFalse((self.temp_path / "Example-1.0.pkg").exists())

    def test_autopkg_without_applefmt(self) -> None:
        # None in sys.modules makes the import raise ImportError, as on AutoPkg 3.0.0.
        with mock.patch.dict(sys.modules, {"autopkglib.applefmt": None}):
            with self.assertRaisesRegex(ProcessorError, "no autopkglib.applefmt.product"):
                self.run_builder(DISABLE_CODE_SIGNATURE_VERIFICATION=True)
        self.assertFalse((self.temp_path / "Example-1.0.pkg").exists())


@unittest.skipUnless(ON_MACOS and APPLEFMT_CODE, "needs macOS and AUTOPKGLIB_PR1100")
class NotMacRealApplefmtTests(ProductBuilderTests):
    """The Linux branch with the real autopkglib.applefmt from AUTOPKGLIB_PR1100, added to the
    loaded autopkglib's package path, compared with productbuild's product."""

    test_builds_product_holding_every_component = None  # type: ignore[assignment]
    test_unsigned_component_fails_the_signature_check = None  # type: ignore[assignment]
    test_productbuild_failure = None  # type: ignore[assignment]

    def test_matches_productbuild(self) -> None:
        mac_env = self.run_builder(DISABLE_CODE_SIGNATURE_VERIFICATION=True, pkgname="mac")
        package_path = [*autopkglib.__path__, f"{APPLEFMT_CODE}/autopkglib"]
        with (
            mock.patch.object(autopkglib, "__path__", package_path),
            mock.patch.dict(sys.modules),
            mock.patch.dict(BUILDER_GLOBALS, {"is_mac": lambda: False}),
        ):
            linux_env = self.run_builder(DISABLE_CODE_SIGNATURE_VERIFICATION=True, pkgname="linux")
        expanded = {}
        for name, env in (("mac", mac_env), ("linux", linux_env)):
            check = subprocess.run(
                ["/usr/sbin/pkgutil", "--check-signature", env["pkg_path"]],
                capture_output=True,
                check=False,
                text=True,
            )
            self.assertIn("no signature", check.stdout)
            expanded[name] = self.temp_path / f"{name}-expanded"
            subprocess.run(
                ["/usr/sbin/pkgutil", "--expand", env["pkg_path"], str(expanded[name])], check=True
            )
        # Members of each expanded product, by relative path.
        members = {
            name: sorted(str(path.relative_to(root)) for path in root.rglob("*"))
            for name, root in expanded.items()
        }
        self.assertEqual(members["linux"], members["mac"])
        # The same XML; productbuild and lxml differ only in quote style and indentation.
        distributions = {
            name: ElementTree.canonicalize(from_file=str(root / "Distribution"), strip_text=True)
            for name, root in expanded.items()
        }
        self.assertEqual(distributions["linux"], distributions["mac"])


if __name__ == "__main__":
    unittest.main()
