#!/usr/local/autopkg/python
# -*- coding: utf-8 -*-
#
# Copyright 2026 Allister Banks
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Ported from legacy-files/process_uma.py in macadmins/sofa (Apache-2.0), whose catalog and
# .dist parsing is by Alex Ferrer Alequin (Arequ) with error handling by Allister Banks
# (arubdesu), at commit 12305e6249dac1c4a26554127f8c1ed440a06a20 (2025-09-20).

"""See docstring for AppleSoftwareUpdateCatalogProvider class"""

import gzip
import os
import plistlib
import re
import xml.etree.ElementTree as ElementTree
import zlib
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse
from xml.parsers.expat import ExpatError

# pyright: reportMissingImports=false
from autopkglib import (  # ty: ignore[unresolved-import]  # pylint: disable=import-error
    APLooseVersion,
    ProcessorError,
)
from autopkglib.URLGetter import (  # ty: ignore[unresolved-import]  # pylint: disable=import-error
    URLGetter,
)

__all__ = ["AppleSoftwareUpdateCatalogProvider"]

GZIP_MAGIC = b"\x1f\x8b"
# catalog_url downloads into RECIPE_CACHE_DIR/downloads under this name, with its ETag beside it.
CATALOG_FILENAME = "software-update-catalog.sucatalog.gz"
# In RECIPE_CACHE_DIR: the product key and version AppleSoftwareUpdateProductDownloader last downloaded.
SELECTION_RECORD_FILENAME = "apple_software_update_selection.plist"
# A .dist's <strings language="English"> block holds .strings lines: "SU_TITLE" = "Command ...";
STRINGS_LINE = re.compile(r'"(?P<key>[^"]+)"\s*=\s*"(?P<value>[^"]*)";')
# The release catalog still carries old betas, e.g. 042-32697 "Command Line Tools beta 7 for Xcode".
BETA_WORD = re.compile(r"\bbeta\b", re.IGNORECASE)
# autopkg's %VAR% substitution hands a recipe's <true/> over as "True" and <false/> as "".
TRUE_STRINGS = ("true", "yes", "1", "on")
# In a .dist's checks, compareVersions(system.version.ProductVersion, '26.4') < 0 rejects macOS
# below 26.4 and ... '26.9') > 0 rejects macOS above 26.9. Safari .dist files gate on these in
# InstallationCheck() and VolumeCheck() instead of <allowed-os-versions>.
OS_COMPARISON = re.compile(
    r"compareVersions\(\s*(?P<subject>[\w.]+)\.ProductVersion\s*,\s*'(?P<bound>[0-9.]+)'\s*\)"
    r"\s*(?P<operator>[<>])\s*0"
)
# VolumeCheck() reads the target's version into a variable: var v = (my.target.systemVersion || ...
SYSTEM_VERSION_VARIABLE = re.compile(r"var\s+(?P<name>\w+)\s*=\s*\(?\s*my\.target\.systemVersion\b")


def truthy(value: Any, default: bool = False) -> bool:
    """Recipe plists hand us real bools; execute_shell and env vars hand us strings."""
    if value is None or value == "":
        return default
    if isinstance(value, str):
        return value.strip().lower() in TRUE_STRINGS
    return bool(value)


def dist_strings(dist_root: ElementTree.Element) -> Dict[str, str]:
    """The English localization table, which CLT titles such as SU_TITLE resolve through."""
    for strings in dist_root.iter("strings"):
        if strings.get("language") == "English":
            return {
                match["key"]: match["value"] for match in STRINGS_LINE.finditer(strings.text or "")
            }
    return {}


def auxinfo_values(dist_root: ElementTree.Element) -> Dict[str, Any]:
    """The <auxinfo> plist dict, where installer .dist files keep BUILD and VERSION."""
    auxinfo_dict = dist_root.find("auxinfo/dict")
    if auxinfo_dict is None:
        return {}
    plist_bytes = b"<plist>" + ElementTree.tostring(auxinfo_dict) + b"</plist>"
    try:
        return plistlib.loads(plist_bytes)
    except plistlib.InvalidFileException:
        return {}


def pkg_ref_version(dist_root: ElementTree.Element, pkg_ref_id: str) -> str:
    """The version of the pkg-ref whose id or packageIdentifier is pkg_ref_id.

    The choice's pkg-ref carries packageIdentifier and no version; a second pkg-ref with the same
    id carries the version. Older CLT .dist files use a short id, CLTools_Executables, so both
    attributes are matched."""
    # Every id the requested identifier goes by in this .dist.
    ref_ids = {
        pkg_ref.get("id")
        for pkg_ref in dist_root.iter("pkg-ref")
        if pkg_ref_id in (pkg_ref.get("id"), pkg_ref.get("packageIdentifier"))
    }
    for pkg_ref in dist_root.iter("pkg-ref"):
        if pkg_ref.get("id") in ref_ids and pkg_ref.get("version"):
            return pkg_ref.get("version", "")
    return ""


def dist_minimum_os(dist_root: ElementTree.Element) -> str:
    """The min attribute of the first os-version in <volume-check><allowed-os-versions>."""
    os_version = dist_root.find("volume-check/allowed-os-versions/os-version")
    return os_version.get("min", "") if os_version is not None else ""


def dist_maximum_os(dist_root: ElementTree.Element) -> str:
    """The exclusive before= bound turned into an inclusive maximum: 28.0 -> 27.99."""
    os_version = dist_root.find("volume-check/allowed-os-versions/os-version")
    before = os_version.get("before", "") if os_version is not None else ""
    parts = [int(part) for part in before.split(".") if part.isdigit()]
    if not parts:
        return ""
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    parts[-1] -= 1
    return ".".join(str(part) for part in parts) + ".99"


def script_function_body(script: str, name: str) -> str:
    """The text between the braces of JavaScript function name, or empty when it isn't there."""
    match = re.search(r"function\s+" + re.escape(name) + r"\s*\([^)]*\)\s*\{", script)
    if not match:
        return ""
    depth, start = 1, match.end()
    for index in range(start, len(script)):
        if script[index] == "{":
            depth += 1
        elif script[index] == "}":
            depth -= 1
            if not depth:
                return script[start:index]
    return ""


def dist_script_os_bounds(
    dist_root: ElementTree.Element, log: Optional[Callable[[str], None]] = None
) -> Tuple[str, str]:
    """The macOS minimum and inclusive maximum the .dist's installation and volume checks
    enforce, for .dist files without <allowed-os-versions>, such as Safari's.

    Only comparisons of system.version.ProductVersion, or of a variable assigned from
    my.target.systemVersion, against a literal are read; other checks are left alone. A bound
    the checks give more than one value for is left empty."""
    script = "\n".join(element.text or "" for element in dist_root.iter("script"))
    names = [
        (element.get("script") or "").split("(")[0].strip()
        for element in (dist_root.find("installation-check"), dist_root.find("volume-check"))
        if element is not None
    ]
    minimums: Set[str] = set()
    maximums: Set[str] = set()
    for name in filter(None, names):
        body = script_function_body(script, name)
        subjects = {"system.version"} | {
            match["name"] for match in SYSTEM_VERSION_VARIABLE.finditer(body)
        }
        for match in OS_COMPARISON.finditer(body):
            if match["subject"] in subjects:
                (minimums if match["operator"] == "<" else maximums).add(match["bound"])
    bounds = []
    for kind, values in (("minimum", minimums), ("maximum", maximums)):
        if len(values) > 1 and log:
            log(f"The .dist's checks give more than one macOS {kind}: {sorted(values)}")
        bounds.append(values.pop() if len(values) == 1 else "")
    return bounds[0], bounds[1]


def dist_host_architectures(dist_root: ElementTree.Element) -> str:
    """The <options hostArchitectures> attribute; Command Line Tools .dist files carry it."""
    options = dist_root.find("options")
    return options.get("hostArchitectures", "") if options is not None else ""


class AppleSoftwareUpdateCatalogProvider(URLGetter):
    """Finds the highest version of a package in an Apple software update catalog, such as a
    macOS installer (InstallAssistant.pkg) or the Command Line Tools (CLTools_Executables.pkg).

    Each product carrying package_filename, or a package whose name matches package_regex, has
    its English .dist fetched for a title, version and build. The version comes from the .dist's
    <auxinfo> BUILD and VERSION keys, or from the pkg-ref named by pkg_ref_id. The winner is the
    highest version, not the newest post date: Apple posts updates for older macOS lines after
    newer ones, so the most recently posted installer is often not the newest macOS.

    A pattern is for products whose package name varies: the Intel-capable Command Line Tools 26.x lines ship CLTools_Executables_Universal.pkg where the others ship CLTools_Executables.pkg. Without pkg_ref_id or an <auxinfo> version, the version is the .dist's SU_VERS, as for Safari. choose_by post_date picks the most recently posted product instead of the highest version, for products with one line whose versions do not order releases.

    The provider fetches the catalog from catalog_url itself, keeping it and its ETag in RECIPE_CACHE_DIR/downloads so an unchanged catalog is not downloaded again; catalog_path reads a catalog already on disk instead. With report_new_selection set, it reports the chosen product only when its product key and version differ from what AppleSoftwareUpdateProductDownloader last recorded, so autopkg run --check stays quiet when Apple changes the catalog without a new product."""

    description = __doc__
    input_variables = {
        "catalog_url": {
            "required": False,
            "default": "",
            "description": (
                "URL of the catalog to download, e.g. %CATALOG_URL%. Set this or catalog_path, "
                "not both."
            ),
        },
        "catalog_path": {
            "required": False,
            "default": "",
            "description": (
                "Path to a catalog already on disk, gzip-compressed or plain. Set this or "
                "catalog_url, not both."
            ),
        },
        "report_new_selection": {
            "required": False,
            "default": False,
            "description": (
                "Set apple_software_update_catalog_provider_summary_result when the chosen "
                "product's key and version differ from what AppleSoftwareUpdateProductDownloader "
                "last recorded in RECIPE_CACHE_DIR, so autopkg run --check reports only a new "
                "product."
            ),
        },
        "package_filename": {
            "required": False,
            "default": "",
            "description": (
                "Package file name to look for, e.g. InstallAssistant.pkg. Set this or "
                "package_regex, not both."
            ),
        },
        "package_regex": {
            "required": False,
            "default": "",
            "description": (
                "Regular expression the package's whole file name must match, e.g. "
                "CLTools_Executables(_Universal)?\\.pkg, for products whose package name varies. "
                "Set this or package_filename, not both."
            ),
        },
        "major_version": {
            "required": False,
            "default": "",
            "description": (
                "Only consider versions whose first component is this, e.g. 26. Empty means any."
            ),
        },
        "title_contains": {
            "required": False,
            "default": "",
            "description": "Only consider products whose resolved title contains this text.",
        },
        "require_os_range": {
            "required": False,
            "default": False,
            "description": (
                "Fail unless the chosen product's .dist gives both a macOS minimum and maximum, "
                "for products such as Safari that must never reach the wrong macOS."
            ),
        },
        "include_betas": {
            "required": False,
            "default": False,
            "description": (
                "Also consider products whose title or SU_VERS says beta. The release catalog "
                "still lists some, so they are skipped by default."
            ),
        },
        "choose_by": {
            "required": False,
            "default": "version",
            "description": (
                "version picks the highest version, the newer post date breaking a tie; post_date "
                "picks the most recently posted, for products with one line whose versions do not "
                "order releases, such as the Motion content, whose 2019 product's pkg-ref version "
                "sorts above the current one's."
            ),
        },
        "pkg_ref_id": {
            "required": False,
            "default": "",
            "description": (
                "Take version from the pkg-ref whose id or packageIdentifier is this, e.g. "
                "com.apple.pkg.CLTools_Executables, instead of <auxinfo>."
            ),
        },
    }
    output_variables = {
        "apple_software_update_catalog_provider_summary_result": {
            "description": "The chosen product, when report_new_selection is set and it is new."
        },
        "url": {"description": "URL of the package."},
        "package_filename": {
            "description": "File name of the package that matched, for the product downloader."
        },
        "version": {
            "description": (
                "Version of the chosen product: the pkg-ref's with pkg_ref_id, else <auxinfo>'s "
                "VERSION, else the .dist's SU_VERS."
            )
        },
        "display_version": {
            "description": (
                "The .dist's SU_VERS, the short version Software Update shows (27.3 for "
                "version 27.3.0.0.1796019205); version when the .dist has none."
            )
        },
        "build": {"description": "Build from <auxinfo>; empty when pkg_ref_id supplied version."},
        "title": {"description": "Product title, with localized keys resolved."},
        "product_key": {"description": "Catalog product key, e.g. 082-83364."},
        "post_date": {"description": "When Apple posted the product, ISO 8601."},
        "package_size": {"description": "Package size in bytes, from the catalog."},
        "dist_url": {"description": "URL of the English .dist that supplied the metadata."},
        "minimum_os_version": {
            "description": (
                "The .dist's lowest allowed macOS version, from <allowed-os-versions>, or from "
                "its installation and volume checks when it has none."
            )
        },
        "host_architectures": {
            "description": (
                "The .dist's hostArchitectures, e.g. 'arm64', comma separated; empty when the "
                ".dist does not restrict architectures."
            )
        },
        "maximum_os_version": {
            "description": (
                "The highest macOS version below the .dist's exclusive 'before' bound, in a form "
                "Munki compares inclusively: before 28.0 becomes 27.99, before 15.4 becomes "
                "15.3.99. Without <allowed-os-versions>, the highest version the .dist's checks "
                "accept, e.g. 26.9 for Safari for Tahoe. Empty when the .dist sets no upper bound."
            )
        },
        "product_packages": {
            "description": (
                "Every package in the chosen product, each a dict of url, filename, size and "
                "digest, for AppleSoftwareUpdateProductDownloader."
            )
        },
        "additional_pkginfo": {
            "description": (
                "minimum_os_version, maximum_os_version and supported_architectures from the "
                ".dist, whichever it sets, for MunkiPkginfoMerger."
            )
        },
    }

    def main(self) -> None:
        package_filename = self.env.get("package_filename") or ""
        package_regex = self.env.get("package_regex") or ""
        if bool(package_filename) == bool(package_regex):
            raise ProcessorError("Set exactly one of package_filename and package_regex.")
        choose_by = self.env.get("choose_by") or "version"
        if choose_by not in ("version", "post_date"):
            raise ProcessorError(f"choose_by is '{choose_by}'; it must be version or post_date.")
        # What the log and errors call the package being looked for.
        wanted = package_filename or f"a package matching {package_regex}"
        pattern = re.compile(package_regex or re.escape(package_filename))
        catalog_url = self.env.get("catalog_url") or ""
        catalog_path = self.env.get("catalog_path") or ""
        if bool(catalog_url) == bool(catalog_path):
            raise ProcessorError("Set exactly one of catalog_url and catalog_path.")
        catalog = (
            self.fetch_catalog(catalog_url) if catalog_url else self.read_catalog(catalog_path)
        )
        products = catalog.get("Products", {})
        candidates: List[Dict[str, Any]] = []
        for product_key, product in products.items():
            # The first package in the product whose URL file name matches, if any.
            package = next(
                (
                    entry
                    for entry in product.get("Packages", [])
                    if pattern.fullmatch(os.path.basename(urlparse(entry.get("URL", "")).path))
                ),
                None,
            )
            dist_url = product.get("Distributions", {}).get("English")
            if package is None or not dist_url:
                continue
            candidate = self.describe(product_key, product, package, dist_url)
            if candidate:
                candidates.append(candidate)
        self.output(f"{len(candidates)} products in the catalog carry {wanted}")
        if not truthy(self.env.get("include_betas")):
            for candidate in candidates:
                if candidate["beta"]:
                    self.output(
                        f"Skipping {candidate['product_key']}, a beta: {candidate['title']}"
                    )
            candidates = [candidate for candidate in candidates if not candidate["beta"]]
        major_version = str(self.env.get("major_version") or "")
        title_contains = self.env.get("title_contains") or ""
        # Keep only the products that pass both optional filters.
        eligible = [
            candidate
            for candidate in candidates
            if (not major_version or candidate["version"].split(".")[0] == major_version)
            and title_contains in candidate["title"]
        ]
        if not eligible:
            raise ProcessorError(
                f"No product carries {wanted} with major_version '{major_version}' "
                f"and a title containing '{title_contains}'."
            )
        if choose_by == "post_date":
            winner = max(eligible, key=lambda candidate: candidate["post_date"])
        else:
            # Highest version first; the newer post date wins a tie.
            winner = max(
                eligible,
                key=lambda candidate: (
                    APLooseVersion(candidate["version"]),
                    candidate["post_date"],
                ),
            )
        winner.pop("beta")
        if truthy(self.env.get("require_os_range")) and not (
            winner["minimum_os_version"] and winner["maximum_os_version"]
        ):
            raise ProcessorError(
                f"{winner['title']} ({winner['product_key']}) has no macOS range in its .dist, "
                f"and require_os_range is set: minimum '{winner['minimum_os_version']}', "
                f"maximum '{winner['maximum_os_version']}'."
            )
        self.env.update(winner)
        # Munki pkginfo keys for whichever bounds the .dist sets.
        gating: Dict[str, Any] = {
            key: winner[key] for key in ("minimum_os_version", "maximum_os_version") if winner[key]
        }
        if winner["host_architectures"]:
            gating["supported_architectures"] = winner["host_architectures"].split(",")
        self.env["additional_pkginfo"] = gating
        if truthy(self.env.get("report_new_selection")):
            self.report_if_new(winner)
        self.output(
            f"{winner['title']} {winner['version']} {winner['build']} ({winner['product_key']}, "
            f"posted {winner['post_date']}, macOS {winner['minimum_os_version']} or later, "
            f"architectures '{winner['host_architectures']}'): {winner['url']}"
        )

    def report_if_new(self, winner: Dict[str, Any]) -> None:
        """Sets the summary result unless the downloader's record names this key and version."""
        record_path = os.path.join(self.env["RECIPE_CACHE_DIR"], SELECTION_RECORD_FILENAME)
        try:
            with open(record_path, "rb") as record_file:
                record = plistlib.load(record_file)
        except (OSError, plistlib.InvalidFileException, ValueError):
            record = {}
        selection = {key: winner[key] for key in ("product_key", "version")}
        if isinstance(record, dict) and all(record.get(key) == selection[key] for key in selection):
            self.output(f"{winner['product_key']} {winner['version']} is already downloaded")
            return
        self.env["apple_software_update_catalog_provider_summary_result"] = {
            "summary_text": "The following new software update products were found:",
            "report_fields": ["title", "version", "product_key"],
            "data": {key: winner[key] for key in ("title", "version", "product_key")},
        }

    def fetch_catalog(self, catalog_url: str) -> Dict[str, Any]:
        """
        Downloads the catalog into RECIPE_CACHE_DIR/downloads and reads it. When the cached copy is there, curl sends its saved ETag and its time as If-Modified-Since, as URLDownloader does: swscan.apple.com answers a matching If-None-Match with a full 200 and honors only If-Modified-Since.

        On a 304 the cached copy is read; if that fails, it is fetched again without either. A download goes to a temporary name and replaces the cached copy only once curl finishes, so an interrupted run leaves the last good catalog.
        """
        downloads = os.path.join(self.env["RECIPE_CACHE_DIR"], "downloads")
        os.makedirs(downloads, exist_ok=True)
        path = os.path.join(downloads, CATALOG_FILENAME)
        etag_path = f"{path}.etag"
        cached = os.path.isfile(path) and os.path.getsize(path) > 0
        if self.fetch_catalog_file(catalog_url, path, etag_path, cached):
            return self.read_catalog(path)
        self.output(f"{catalog_url} is unchanged; using {path}")
        try:
            return self.read_catalog(path)
        except ProcessorError as cached_error:
            self.output(f"{cached_error}; downloading it again")
        self.fetch_catalog_file(catalog_url, path, etag_path, False)
        return self.read_catalog(path)

    def fetch_catalog_file(self, url: str, path: str, etag_path: str, cached: bool) -> bool:
        """True when curl downloaded the catalog into path, False on a 304."""
        temporary, temporary_etag = f"{path}.download", f"{etag_path}.download"
        curl_cmd = self.prepare_curl_cmd()
        curl_cmd.append("--fail")
        self.add_curl_common_opts(curl_cmd)
        if cached:
            if os.path.isfile(etag_path):
                curl_cmd.extend(["--etag-compare", etag_path])
            curl_cmd.extend(["-z", path])
        # --remote-time gives the file the server's Last-Modified, which -z sends back next run.
        curl_cmd.extend(["--remote-time", "--etag-save", temporary_etag])
        curl_cmd.extend(["--write-out", "%{http_code}", url, "-o", temporary])
        self.output(f"Downloading {url}")
        try:
            status = str(self.download_with_curl(curl_cmd, text=True)).strip()
            if status == "304":
                return False
            if not os.path.isfile(temporary):
                raise ProcessorError(f"curl reported HTTP {status} for {url} but wrote nothing.")
            os.replace(temporary, path)
            # A server that sends no ETag leaves an empty file; drop the old one rather than compare against it.
            if os.path.isfile(temporary_etag) and os.path.getsize(temporary_etag):
                os.replace(temporary_etag, etag_path)
            elif os.path.exists(etag_path):
                os.unlink(etag_path)
            return True
        finally:
            for leftover in (temporary, temporary_etag):
                if os.path.exists(leftover):
                    os.unlink(leftover)

    def read_catalog(self, catalog_path: str) -> Dict[str, Any]:
        try:
            with open(catalog_path, "rb") as catalog_file:
                catalog_bytes = catalog_file.read()
            if catalog_bytes.startswith(GZIP_MAGIC):
                catalog_bytes = gzip.decompress(catalog_bytes)
            return plistlib.loads(catalog_bytes)
        # A truncated or corrupt copy raises EOFError or zlib.error from gzip and ExpatError from plistlib.
        except (
            OSError,
            EOFError,
            zlib.error,
            ExpatError,
            plistlib.InvalidFileException,
            ValueError,
        ) as catalog_error:
            raise ProcessorError(
                f"Cannot read catalog {catalog_path}: {catalog_error}"
            ) from catalog_error

    def describe(
        self, product_key: str, product: Dict[str, Any], package: Dict[str, Any], dist_url: str
    ) -> Optional[Dict[str, Any]]:
        """Output values for one product, or None when its .dist names no version."""
        curl_cmd = self.prepare_curl_cmd()
        curl_cmd.append("--fail")
        self.add_curl_common_opts(curl_cmd)
        curl_cmd.append(dist_url)
        dist_text = self.download_with_curl(curl_cmd, text=True)
        try:
            dist_root = ElementTree.fromstring(dist_text)
        except ElementTree.ParseError as parse_error:
            raise ProcessorError(f"Cannot parse {dist_url}: {parse_error}") from parse_error
        title_element = dist_root.find("title")
        title_key = (title_element.text or "").strip() if title_element is not None else ""
        strings = dist_strings(dist_root)
        title = strings.get(title_key, title_key)
        pkg_ref_id = self.env.get("pkg_ref_id") or ""
        if pkg_ref_id:
            version, build = pkg_ref_version(dist_root, pkg_ref_id), ""
        else:
            auxinfo = auxinfo_values(dist_root)
            version, build = str(auxinfo.get("VERSION", "")), str(auxinfo.get("BUILD", ""))
            # Safari's .dist files have no <auxinfo> and no useful pkg-ref version; their
            # SU_VERS is the Safari version.
            version = version or strings.get("SU_VERS", "")
        if not version:
            self.output(f"Skipping {product_key}: {dist_url} names no version")
            return None
        post_date = product.get("PostDate")
        if dist_root.find("volume-check/allowed-os-versions/os-version") is not None:
            minimum_os, maximum_os = dist_minimum_os(dist_root), dist_maximum_os(dist_root)
        else:
            minimum_os, maximum_os = dist_script_os_bounds(dist_root, self.output)
        return {
            "url": package["URL"],
            "package_filename": os.path.basename(urlparse(package["URL"]).path),
            "version": version,
            # SU_VERS is the version Software Update shows, 27.3 where the pkg-ref says
            # 27.3.0.0.1796019205.
            "display_version": strings.get("SU_VERS") or version,
            "build": build,
            "title": title,
            "product_key": product_key,
            "beta": bool(BETA_WORD.search(title) or BETA_WORD.search(strings.get("SU_VERS", ""))),
            "post_date": post_date.isoformat() if post_date else "",
            "package_size": int(package.get("Size", 0)),
            "dist_url": dist_url,
            "minimum_os_version": minimum_os,
            "maximum_os_version": maximum_os,
            "host_architectures": dist_host_architectures(dist_root),
            # One dict of plain values per package, which an AutoPkg env can carry.
            "product_packages": [
                {
                    "url": entry["URL"],
                    "filename": os.path.basename(urlparse(entry["URL"]).path),
                    "size": int(entry.get("Size", 0)),
                    "digest": entry.get("Digest", ""),
                }
                for entry in product.get("Packages", [])
            ],
        }


if __name__ == "__main__":
    PROCESSOR = AppleSoftwareUpdateCatalogProvider()
    PROCESSOR.execute_shell()
