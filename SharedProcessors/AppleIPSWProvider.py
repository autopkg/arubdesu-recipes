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
# Reads the Mac feed munki/macadmin-scripts' getmacosipsws.py reads (Apache-2.0).

"""See docstring for AppleIPSWProvider class"""

import os
import plistlib
import re
from typing import Any, Dict, Iterator, Tuple
from urllib.parse import urlparse
from xml.parsers.expat import ExpatError

# pyright: reportMissingImports=false
from autopkglib import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    APLooseVersion,
    ProcessorError,
)
from autopkglib.URLGetter import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    URLGetter,
)

__all__ = ["AppleIPSWProvider"]

# Apple's list of the Mac restore images (IPSWs) it currently signs, by model. Despite the .xml
# name it is a plist.
MAC_FEED_URL = "https://mesu.apple.com/assets/macos/com_apple_macOSIPSW/com_apple_macOSIPSW.xml"
# iTunes' version feed, which lists the iPhone, iPad and iPod restore images the same way.
ITUNES_FEED_URL = (
    "https://itunes.apple.com/WebObjects/MZStore.woa/wa/"
    "com.apple.jingle.appserver.client.MZITunesClientCheck/version"
)
# Model identifiers the Mac feed lists: Mac16,1, MacBookPro18,3, Macmini9,1, iMac21,2 and
# VirtualMac2,1. Any other model, such as iPad13,8, is read from iTunes' feed.
MAC_MODEL_PREFIXES = ("Mac", "iMac", "VirtualMac")
# An IPSW the feeds no longer list is taken only from Apple's CDN, named as Apple names them:
# UniversalMac_26.6.2_25G83_Restore.ipsw or iPad_Pro_Spring_2021_27.3.1_24C101_Restore.ipsw.
IPSW_HOST = "updates.cdn-apple.com"
# Lazy prefix, which can hold dots (iPhone_4.7_15.8.8_19H422_Restore.ipsw), then version and
# build, such as 26.6.2 and 25G83 or the beta build 25A5279m.
IPSW_NAME = re.compile(
    r"^[\w,.]+?_(?P<version>\d+(?:\.\d+)+)_(?P<build>\d+[A-Z]\d+[a-z]?)_Restore\.ipsw$"
)


def restores(feed: Dict[str, Any]) -> Iterator[Tuple[str, Dict[str, Any]]]:
    """(model, Restore dict) for every model and build in the feed's newest section. The Mac feed
    has one section, "1"; iTunes' feed, which lists iPhones and iPads, numbers them up to "17".
    Each build sits under its model, except "Unknown", which nests a "Universal" entry."""
    by_version = feed.get("MobileDeviceSoftwareVersionsByVersion", {})
    # The highest numbered section.
    numbered = [key for key in by_version if str(key).isdigit()]
    versions = by_version[max(numbered, key=int)] if numbered else {}
    for model, builds in versions.get("MobileDeviceSoftwareVersions", {}).items():
        for entry in builds.values() if isinstance(builds, dict) else []:
            if not isinstance(entry, dict):
                continue
            # A plain build's entry holds Restore; "Unknown"'s holds Universal, which holds it.
            restore = entry.get("Restore") or entry.get("Universal", {}).get("Restore")
            if isinstance(restore, dict) and restore.get("FirmwareURL"):
                yield model, restore


class AppleIPSWProvider(URLGetter):
    """Finds the restore image (IPSW) Apple currently signs for a Mac, iPhone or iPad, from
    Apple's own feeds: the Mac feed munki/macadmin-scripts' getmacosipsws.py reads, or iTunes'
    version feed for any model that is not a Mac, such as iPad13,8.

    Each feed lists the current release for each model, so neither has older releases. The
    highest version wins. When a new device ships with its own build of that version, the build
    more models list wins, so a build for one model is not chosen; set model to get the build
    for a particular device. For an older release, set ipsw_url to its URL on Apple's CDN; the
    version and build then come from its file name, and no feed gives a SHA-1 for it."""

    description = __doc__
    input_variables = {
        "model": {
            "required": False,
            "default": "",
            "description": (
                "A model identifier, such as Mac17,2 or iPad13,8. Empty means any Mac."
            ),
        },
        "feed_url": {
            "required": False,
            "default": "",
            "description": (
                "URL of the feed to read. Empty means Apple's Mac feed for a Mac model or no "
                "model, and iTunes' version feed for any other model."
            ),
        },
        "ipsw_url": {
            "required": False,
            "default": "",
            "description": (
                f"An IPSW's https URL on {IPSW_HOST}, for a release the feeds no longer list. "
                "Set, no feed is read and model and feed_url are ignored."
            ),
        },
    }
    output_variables = {
        "url": {"description": "The IPSW's URL."},
        "filename": {
            "description": "Its file name, such as UniversalMac_27.3.1_26C91_Restore.ipsw."
        },
        "version": {"description": "The OS version, such as 27.3.1."},
        "build": {"description": "The OS build, such as 26C91 or 24C101."},
        "sha1": {"description": "SHA-1 of the IPSW, in hex, from the feed. Empty for ipsw_url."},
    }

    def main(self) -> None:
        ipsw_url = str(self.env.get("ipsw_url") or "")
        if ipsw_url:
            parsed_url = urlparse(ipsw_url)
            filename = os.path.basename(parsed_url.path)
            name_match = IPSW_NAME.match(filename)
            if parsed_url.scheme != "https" or parsed_url.hostname != IPSW_HOST or not name_match:
                raise ProcessorError(
                    f"ipsw_url must be an https URL on {IPSW_HOST} ending in a name such as "
                    f"UniversalMac_26.6.2_25G83_Restore.ipsw: {ipsw_url}"
                )
            self.env.update(
                {"url": ipsw_url, "filename": filename, "sha1": "", **name_match.groupdict()}
            )
            self.output(
                f"{self.env['version']} ({self.env['build']}) from ipsw_url; no feed lists it, "
                f"so there is no SHA-1 to check: {ipsw_url}"
            )
            return
        model = str(self.env.get("model") or "")
        feed_url = str(self.env.get("feed_url") or "")
        if not feed_url:
            mac = not model or model.startswith(MAC_MODEL_PREFIXES)
            feed_url = MAC_FEED_URL if mac else ITUNES_FEED_URL
        curl_cmd = self.prepare_curl_cmd()
        curl_cmd.append("--fail")
        self.add_curl_common_opts(curl_cmd)
        curl_cmd.append(feed_url)
        feed_bytes = self.download_with_curl(curl_cmd, text=False)
        try:
            feed = plistlib.loads(feed_bytes)
        except (ExpatError, plistlib.InvalidFileException, ValueError) as feed_error:
            raise ProcessorError(f"Cannot read {feed_url}: {feed_error}") from feed_error
        if not isinstance(feed, dict):
            raise ProcessorError(f"{feed_url} is not a dictionary")
        # Each distinct image, by URL, with the models that list it. Its SHA-1 comes from any
        # model's entry: the feed's VirtualMac2,1 entry lists the image without one.
        images: Dict[str, Dict[str, Any]] = {}
        sha1_by_url: Dict[str, str] = {}
        for listed_model, restore in restores(feed):
            if restore.get("FirmwareSHA1"):
                sha1_by_url[restore["FirmwareURL"]] = str(restore["FirmwareSHA1"]).lower()
            if model and listed_model != model:
                continue
            image = images.setdefault(restore["FirmwareURL"], {"restore": restore, "models": set()})
            image["models"].add(listed_model)
        if not images:
            raise ProcessorError(f"{feed_url} lists no IPSW for model '{model}'.")
        # Highest version, then the image the most models list.
        winner = max(
            images.values(),
            key=lambda image: (
                APLooseVersion(str(image["restore"].get("ProductVersion", "0"))),
                len(image["models"]),
            ),
        )
        restore = winner["restore"]
        url = restore["FirmwareURL"]
        if not sha1_by_url.get(url):
            raise ProcessorError(f"{feed_url} gives no SHA-1 for {url}, so it cannot be verified.")
        self.env.update(
            {
                "url": url,
                "filename": os.path.basename(urlparse(url).path),
                "version": str(restore.get("ProductVersion", "")),
                "build": str(restore.get("BuildVersion", "")),
                "sha1": sha1_by_url[url],
            }
        )
        model_count = len(winner["models"])
        self.output(
            f"{self.env['version']} ({self.env['build']}) for {model_count} "
            f"model{'' if model_count == 1 else 's'}: {url}"
        )


if __name__ == "__main__":
    PROCESSOR = AppleIPSWProvider()
    PROCESSOR.execute_shell()
