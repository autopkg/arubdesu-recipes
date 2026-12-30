# OpenVox agent

[OpenVox](https://voxpupuli.org/openvox/) is the community fork of Puppet, maintained by Vox Pupuli. Puppet stopped publishing public macOS agent builds after 8.10.0 (2024-10-22, none for macOS 15 or later), so the `Puppetlabs/PuppetEnterpriseAgent` recipes are deprecated in favor of these.

| Recipe | Identifier | Does |
| --- | --- | --- |
| `OpenVoxAgent.download` | `com.github.autopkg.arubdesu-recipes.download.OpenVoxAgent` | downloads the newest stable agent disk image for `MAJOR_VERSION` and `ARCH` and checks its package's signature |
| `OpenVoxAgent.munki` | `com.github.autopkg.arubdesu-recipes.munki.OpenVoxAgent` | imports it into Munki, limited to `ARCH` Macs on macOS 13 or later |
| `OpenVoxAgent.install` | `com.github.autopkg.arubdesu-recipes.install.OpenVoxAgent` | installs it on the build Mac |

Inputs:

- `MAJOR_VERSION`: `9` (the default), `8`, or a later major such as `10` once Vox Pupuli publishes it. Each major is in its own folder, `downloads.voxpupuli.org/mac/openvox<MAJOR_VERSION>/`, and both 8 and 9 were still updated on 2026-11-19 (8.34.0 and 9.5.0). A new major needs no recipe change if Vox Pupuli keeps that folder and file naming; run it in a VM first. For Munki, give each major its own `NAME`, such as `OpenVoxAgent8`: all majors share the receipt `org.voxpupuli.openvox-agent`, so under one name Munki would upgrade the Macs meant to stay on the older major.
- `MINIMUM_OS_VERSION` (`OpenVoxAgent.munki`): `13.0`, the `ruby` binary's `minos` in both 8.34.0 and 9.5.0. Raise it in a major's override when its `ruby` needs a newer macOS.
- `ARCH`: `arm64` (the default) or `x86_64`. Each disk image holds one architecture. For Munki, give each architecture its own override; both import under the one `OpenVoxAgent` name, and `supported_architectures` sends each Mac the right one.

## `OpenVoxAgent.download`

1. `GitHubLatestStableProvider` reads `OpenVoxProject/openvox`'s releases and outputs the highest stable `version` starting with `MAJOR_VERSION.`. It drops prereleases by GitHub's flag and by tag shape. The disk image's version is the `openvox` release's version, such as `9.5.0`.
2. `URLDownloader` downloads `openvox-agent-<version>-1.macos.all.<ARCH>.dmg` from that folder. The `-1` is the package revision; every image in both folders on 2026-12-30 is `-1`. The release is tagged on GitHub before the images are uploaded (9.5.0: tagged 03:14 UTC, image 04:15 UTC on 2026-11-19), so a run in between stops with a 404 from `URLDownloader`; the next run after the upload succeeds.
3. `EndOfCheckPhase`. As with any `URLDownloader` recipe, `--check` has already downloaded the image, so an install recipe run after a check finds no new download and skips installing.
4. `CodeSignatureVerifier` checks `openvox-agent-*-installer.pkg` inside the image: signed with `Developer ID Installer: Overlook InfraTech, Inc. (7952TDBYDV)` and notarized. The image also holds `Uninstall OpenVox Agent.app`, which no recipe uses.

## `OpenVoxAgent.munki`

`MunkiImporter` on the disk image, into `support/OpenVox` (`MUNKI_REPO_SUBDIR`), `testing` catalog. Munki installs the package from the image and checks the receipt `org.voxpupuli.openvox-agent` at the release's version. The pkginfo sets:

- `supported_architectures` to `ARCH`.
- `minimum_os_version` to `MINIMUM_OS_VERSION`, `13.0`: the `ruby` binary's `LC_BUILD_VERSION` has `minos 13.0` in 8.34.0 and 9.5.0, both architectures of 8.34.0 included. The disk images are named `macos.all`, one build for every supported macOS, unlike Puppet's per-version folders, so there is no `maximum_os_version`.
- `unattended_install`.

## `OpenVoxAgent.install`

`Installer` on `%pathname%/openvox-agent-*-installer.pkg`; AutoPkg's `Installer` mounts the image and finds the package by that pattern. It skips the install when `URLDownloader` found no new download.

## Tested

In a macOS 27.3.1 (26C91) Tart VM on Apple silicon, 2026-12-30, with AutoPkg 3.0.0 and Munki 7.4.3, OpenVox 9.5.0 and 8.34.0:

| Case | Result |
| --- | --- |
| `OpenVoxAgent.install`, fresh cache | pass: signature checked, receipt `org.voxpupuli.openvox-agent` 9.5.0, `/opt/puppetlabs/bin/puppet --version` prints `9.5.0` |
| `OpenVoxAgent.install` again | pass: `Installer: Skipping installation: no new download.` |
| `OpenVoxAgent.munki`, `ARCH` `arm64` then `x86_64` | pass: two pkginfos, `supported_architectures` `arm64` and `x86_64`, `minimum_os_version` `13.0`, receipt `org.voxpupuli.openvox-agent` |
| `OpenVoxAgent.download`, `MAJOR_VERSION` `8` | pass: `GitHubLatestStableProvider` chose 8.34.0 (12 releases rejected by prefix), image downloaded from `openvox8/`, package signature and authority chain valid |
| `OpenVoxAgent.munki`, `MAJOR_VERSION` `8`, `NAME` `OpenVoxAgent8`, `ARCH` `arm64` then `x86_64` | pass: two `OpenVoxAgent8` 8.34.0 pkginfos, `supported_architectures` `arm64` and `x86_64` |
| Munki client, manifest `managed_installs` `OpenVoxAgent8`, with `OpenVoxAgent` 9.5.0 also in the `testing` catalog | pass: `managedsoftwareupdate` installed `OpenVoxAgent8-8.34.0` (the arm64 item; receipt 8.34.0, `puppet --version` 8.34.0, arm64 `ruby`); the next `--checkonly` offered nothing, so 9.5.0 was not offered to this Mac |
| Munki client, manifest changed to `OpenVoxAgent` | pass: upgraded to 9.5.0 (receipt 9.5.0, `puppet --version` 9.5.0); the next `--checkonly` offered nothing |

The Munki client runs used a local repo at `file:///Users/admin/munkirepo` with munkitools 7.4.3.5906. Not tested: a Munki client install on an Intel Mac (the x86_64 items were imported, not installed), `OpenVoxAgent.install` with `MAJOR_VERSION` `8`, and any major after 9, which does not exist yet.
