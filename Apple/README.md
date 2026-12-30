# Packages from Apple's software update catalog

These recipes find packages in Apple's public software update catalog: the macOS installer (`InstallAssistant.pkg`), the Command Line Tools component package (`CLTools_Executables.pkg`), Safari for older macOS (`Safari<version><Codename>Auto.pkg`), and the Pro Video Formats and Final Cut Pro and Motion supplemental content products. From the Command Line Tools package, `AppleGit` packages Apple's own Git, with its keychain credential helper, so a Mac gets Git without the rest of the Command Line Tools.

| Recipe | Identifier | What it does |
| --- | --- | --- |
| `MacOSInstallAssistant.download` | `com.github.autopkg.arubdesu-recipes.macosinstallassistant.download` | downloads the highest-versioned macOS installer package and verifies its signature |
| `AppleIPSW.download` | `com.github.autopkg.arubdesu-recipes.appleipsw.download` | downloads the IPSW Apple currently signs for `MODEL`, or the newest macOS IPSW when `MODEL` is empty |
| `AppleSimulatorRuntime.download`, `.pkg`, `.munki`, `.install` | `com.github.autopkg.arubdesu-recipes.applesimulatorruntime.download`, `.applesimulatorruntime.pkg`, `.munki.applesimulatorruntime`, `.install.applesimulatorruntime` | downloads, checks and unpacks the newest simulator runtime for `PLATFORM`; packages it with a postinstall that adds it to Xcode; imports that into Munki as an `update_for` Xcode, or installs it on the build Mac |
| `MacOSInstallAssistant.munki` | `com.github.autopkg.arubdesu-recipes.munki.macosinstallassistant` | imports it into Munki |
| `MacOSInstallAssistant.install` | `com.github.autopkg.arubdesu-recipes.install.macosinstallassistant` | installs it on the build Mac |
| `AppleCLTools.download` | `com.github.autopkg.arubdesu-recipes.applecltools.download` | downloads every component package of the highest-versioned Command Line Tools product, and its .dist |
| `AppleCLTools.pkg` | `com.github.autopkg.arubdesu-recipes.applecltools.pkg` | verifies each component and rebuilds the product from Apple's .dist |
| `AppleCLTools.munki` | `com.github.autopkg.arubdesu-recipes.munki.applecltools` | imports the product into Munki with the .dist's macOS range and architectures |
| `AppleCLTools.install` | `com.github.autopkg.arubdesu-recipes.install.applecltools` | installs it on the build Mac |
| `AppleGit.pkg` | `com.github.autopkg.arubdesu-recipes.applegit.pkg` | builds a package of Apple's Git from the Command Line Tools, at `/opt/apple-git` |
| `AppleGit.munki` | `com.github.autopkg.arubdesu-recipes.munki.applegit` | imports it into Munki |
| `AppleGit.install` | `com.github.autopkg.arubdesu-recipes.install.applegit` | installs it on the build Mac |
| `AppleSafari.download` | `com.github.autopkg.arubdesu-recipes.applesafari.download` | finds and downloads the highest Safari for one older macOS line, and its .dist; `--check` reports a new one |
| `AppleProVideoFormats.download`, `.pkg`, `.munki`, `.install` | `com.github.autopkg.arubdesu-recipes.appleprovideoformats.download`, `.appleprovideoformats.pkg`, `.munki.appleprovideoformats`, `.install.appleprovideoformats` | downloads, rebuilds, imports or installs Pro Video Formats |
| `AppleFinalCutProContent.download`, `.pkg`, `.munki`, `.install` | `com.github.autopkg.arubdesu-recipes.applefinalcutprocontent.download`, `.applefinalcutprocontent.pkg`, `.munki.applefinalcutprocontent`, `.install.applefinalcutprocontent` | downloads, rebuilds, imports or installs Final Cut Pro Supplemental Content |
| `AppleMotionContent.download`, `.pkg`, `.munki`, `.install` | `com.github.autopkg.arubdesu-recipes.applemotioncontent.download`, `.applemotioncontent.pkg`, `.munki.applemotioncontent`, `.install.applemotioncontent` | downloads, rebuilds, imports or installs Motion Supplemental Content |

## The catalog

Every download recipe that reads the catalog takes `CATALOG_URL`, which defaults to the merged catalog for macOS 27:

```text
https://swscan.apple.com/content/catalogs/others/index-27-26-15-14-13-12-10.16-10.15-10.14-10.13-10.12-10.11-10.10-10.9-mountainlion-lion-snowleopard-leopard.merged-1.sucatalog.gz
```

On 2026-10-22 it listed 21 macOS installers and 12 Command Line Tools products, the newest being Command Line Tools for Xcode 27.0 (product `082-83364`, posted 2026-09-09). The macOS 15 catalog listed the same 21 installers, but its newest Command Line Tools product was posted on 2025-05-28.

`AppleSoftwareUpdateCatalogProvider` fetches the catalog itself from `catalog_url` into `downloads/software-update-catalog.sucatalog.gz` in the recipe's cache. Beside it, `software-update-catalog.sucatalog.gz.info.plist` holds the URL the copy came from and the server's `ETag` and `Last-Modified`. When the cached copy came from the same URL, curl sends them back as `If-None-Match` and `If-Modified-Since`, so an unchanged catalog comes back as a 304 and is not downloaded again. swscan.apple.com answers a matching `If-None-Match` with a full 200, and only `If-Modified-Since` gets a 304 from it (checked 2026-12-17). When `CATALOG_URL` changes, the first run downloads the new catalog in full: the cached copy's time sent to another catalog URL can get a 304 for a catalog that was never downloaded (checked 2026-12-18 with a cached macOS 15 catalog's time sent to the macOS 27 catalog). The headers are sent as `-H` rather than with curl's `-z`, because `-z` also discards a 200 whose `Last-Modified` is not newer than the cached file. It used to be a `URLDownloader` step, but then `download_changed` was true whenever Apple changed any product in the catalog, which is most weeks, and a `--check` reported the Command Line Tools as new each time.

## `AppleSoftwareUpdateCatalogProvider`

The processor is ported from [`legacy-files/process_uma.py`](https://github.com/macadmins/sofa/blob/12305e6249dac1c4a26554127f8c1ed440a06a20/legacy-files/process_uma.py#L1-L5) in macadmins/sofa (commit `12305e6`, 2025-09-20), which finds macOS installers for the SOFA feed. That code is by Alex Ferrer Alequin (Arequ), with error handling by Allister Banks (arubdesu), and is Apache-2.0 like this repo; the port is credited in the processor's header. It generalizes the original from `InstallAssistant.pkg` to any package and fixes two bugs, which are also worth sending back to sofa:

- [`sort_installers`](https://github.com/macadmins/sofa/blob/12305e6249dac1c4a26554127f8c1ed440a06a20/legacy-files/process_uma.py#L129-L133) sorts version strings as text, so `26.9` sorts above `26.10`. The port compares with AutoPkg's `APLooseVersion`.
- [`get_metadata`](https://github.com/macadmins/sofa/blob/12305e6249dac1c4a26554127f8c1ed440a06a20/legacy-files/process_uma.py#L91-L102) prints a failed `.dist` download and then parses `dist_data`, which was never assigned on that path, so the next line raises `UnboundLocalError`. The port raises `ProcessorError` with the URL.

Control flow:

1. Download the catalog from `catalog_url` with curl `--fail` and `--speed-time 30`, as `URLDownloader` uses, into a temporary name. Leave out the `--compressed` that `URLGetter` adds: swscan sends the catalog with `Content-Encoding: x-gzip`, and curl would store about 7 MB of decoded XML under the `.gz` name. Send `If-None-Match` and `If-Modified-Since` from the info plist only when the cached copy is there, is not empty, and the info plist names the same URL. A download replaces the cached copy and the info plist only when it reads as a catalog, a plist whose `Products` is a dictionary, so a failed or bad response leaves the last good copy. On a 304 read the cached copy, and if it cannot be read, download it again without either header. Or read `catalog_path`, a catalog already on disk. Either is gzip-compressed or plain, and exactly one is set.
2. Select every product with a package whose URL file name is `package_filename`, or matches `package_regex` as a whole. Exactly one of the two is set.
3. Fetch each product's English `.dist` with curl `--fail` and `--speed-time 30`. A failed fetch stops the run. When a `.dist`'s script declares the function its `<installation-check>` or `<volume-check>` names more than once, the last declaration is the one read, as in JavaScript. Only the first `<installation-check>` and `<volume-check>` elements are read; no `.dist` in the catalog has more than one.
4. Read the title from `<title>`. A key such as the Command Line Tools' `SU_TITLE` is resolved through the `.dist`'s `<strings language="English">` table.
5. Read the version and build from the `<auxinfo>` dictionary's `VERSION` and `BUILD` keys, which installer `.dist` files carry. With `pkg_ref_id` set, read the version from that `pkg-ref` instead, matching either its `id` or its `packageIdentifier`, because older Command Line Tools `.dist` files use the short id `CLTools_Executables`. Without `pkg_ref_id` and without an `<auxinfo>` version, use the `.dist`'s `SU_VERS`, which is how Safari products are versioned. A product whose `.dist` names no version is skipped with a message.
6. Drop betas, products whose title or `SU_VERS` has the word "beta", unless `include_betas` is true; each is logged. The release catalog still lists some: `042-32697`, "Command Line Tools beta 7 for Xcode", posted 2023-08-22. Then keep products whose version starts with `major_version`, when set, and whose title contains `title_contains`, when set.
7. Choose the highest `APLooseVersion`. In a tie the build whose .dist allows the most Macs wins, then the newer post date. Apple posts installer builds for a few new Mac models at the general build's version minutes after it: on 2026-11-09 macOS 27.2.1 `142-52990` (26B131) listed more than 30 device IDs, then `142-54833` (26B8132) listed four and `142-52625` (26B7131) two. The count is the number of quoted IDs in the `.dist`'s `var supportedBoardIDs = [...]` and `var supportedDeviceIDs = [...]` lists, and a `.dist` without either list allows every Mac. A fleet with one of those new models needs the device-specific build, which this recipe does not import. Post date alone is wrong for products with several macOS lines: on 2026-10-22 the newest-posted installer, posted after macOS 27.0.1, was macOS Sequoia 15.8.1. With `choose_by` set to `post_date`, choose the most recently posted instead, for products with one line whose versions do not order releases.
8. With `report_new_selection` true, compare the choice's product key and version with `apple_software_update_selection.plist` in the recipe's cache, which `AppleSoftwareUpdateProductDownloader` writes to a temporary name and renames once every package it downloads matches the catalog. When they differ, or there is no readable record, set `apple_software_update_catalog_provider_summary_result` with the title, version and product key, which AutoPkg prints as the new items of the run.

| Input | Meaning |
| --- | --- |
| `catalog_url` | the catalog to download, `%CATALOG_URL%` in the download recipes |
| `catalog_path` | instead of `catalog_url`, a catalog already on disk |
| `report_new_selection` | report the chosen product only when it differs from the last one downloaded; every download recipe sets it except `MacOSInstallAssistant.download`, whose package `URLDownloader` reports a change itself |
| `package_filename` | `InstallAssistant.pkg` or `CLTools_Executables.pkg` |
| `package_regex` | instead of `package_filename`, a regular expression the whole file name must match, e.g. `CLTools_Executables(_Universal)?\.pkg` |
| `major_version` | first version component to keep, e.g. `26`; empty keeps all |
| `title_contains` | text the resolved title must contain |
| `apple_silicon_from_major` | when the chosen .dist has no `hostArchitectures` and the version's first component is this or higher, `additional_pkginfo` gets `supported_architectures` `['arm64']`; `MacOSInstallAssistant.download` sets `27`, since the macOS 27.3.1 installer's .dist has no `hostArchitectures` and its payload runs only on Apple silicon |
| `pkg_ref_id` | take the version from this `pkg-ref` instead of `<auxinfo>` |
| `include_betas` | also consider betas; false by default |
| `choose_by` | `version` (the default) or `post_date`; the Final Cut Pro and Motion content recipes use `post_date` |
| `require_os_range` | fail unless the chosen product has both a macOS minimum and maximum; `AppleSafari.download` sets it |

Outputs: `apple_software_update_catalog_provider_summary_result` (with `report_new_selection`, when the product is new), `url`, `package_filename` (the file name that matched, which the product downloader is given), `version`, `display_version` (the `.dist`'s `SU_VERS`, the short version Software Update shows, such as `27.3` where `version` is `27.3.0.0.1796019205`; `version` when there is no `SU_VERS`), `build` (empty when `pkg_ref_id` supplied the version), `title`, `product_key`, `post_date`, `package_size`, `dist_url`, `minimum_os_version` (the `min` of the .dist's `<allowed-os-versions>`), `maximum_os_version` (its exclusive `before` turned into an inclusive bound for Munki: 28.0 becomes 27.99, 15.4 becomes 15.3.99; a .dist without `<allowed-os-versions>`, such as Safari's, gives both bounds through the functions its `<installation-check>` and `<volume-check>` name, and only their comparisons of `system.version.ProductVersion`, or of a variable set from `my.target.systemVersion`, against a literal are read: `compareVersions(system.version.ProductVersion, '26.4') < 0` is a minimum of 26.4, `... '26.9') > 0` a maximum of 26.9, and a bound with more than one value is left empty), `host_architectures` (the .dist's `hostArchitectures`, comma separated; Command Line Tools .dist files carry it, installer .dist files do not), `product_packages` (every package in the product, with its URL, size and digest), and `additional_pkginfo` (those bounds and architectures as Munki pkginfo keys, for `MunkiPkginfoMerger`).

On the 2026-10-22 catalog it chose Command Line Tools for Xcode 27.0, version `27.0.0.0.1788430756`, for macOS 26.6 or later on `arm64`; macOS 27 Golden Gate 27.0.1 (`26A434`) with no `major_version`; and macOS Tahoe 26.7.1 (`25G241`), installable from macOS 10.15, with `major_version` set to `26`.

## `MacOSInstallAssistant`

`MacOSInstallAssistant.download`:

1. `AppleSoftwareUpdateCatalogProvider` fetches the catalog and finds `InstallAssistant.pkg`, limited to `MAJOR_VERSION` when it is set. With `apple_silicon_from_major` `27`, a macOS 27 or later choice gets `supported_architectures` `['arm64']`, so Munki does not offer Intel Macs an installer they cannot run.
2. `URLDownloader` saves `InstallAssistant-<version>-<build>.pkg`, 15-18 GB. Its `download_changed` is what a `--check` reports, so this recipe does not set `report_new_selection`.
3. `EndOfCheckPhase`.
4. `CodeSignatureVerifier` checks the package against Apple's Software Update chain: Software Update, Apple Software Update Certification Authority, Apple Root CA. Confirm that chain on the first real download; no installer package has been downloaded with this recipe yet.

Installing the package puts `/Applications/Install macOS <name>.app` in place. It does not upgrade macOS; the installer application, or its `startosinstall`, does that. `MacOSInstallAssistant.munki` runs, in order:

1. `MunkiPkginfoMerger` with the provider's `additional_pkginfo`: the .dist's `minimum_os_version`, and `maximum_os_version` and `supported_architectures` when the .dist sets them; `supported_architectures` is `['arm64']` for macOS 27 and later (see step 1 above).
2. `MunkiPkginfoMerger` with `version` set to the macOS version, `display_name` (`Install <title>`) and a description that names the version and build. These are merged here rather than written in the `pkginfo` Input, because AutoPkg substitutes Input before any processor has run: in the Input they were imported as the literal text `%version%`.
3. `MunkiImporter`, with `unattended_install` false.

The mergers run after the Input is applied, so an override's `pkginfo` cannot change `display_name`, `description`, `version` or the .dist's bounds; the other keys, such as `category` and `catalogs`, come from the override as usual. A pkginfo imported by the earlier recipe keeps the literal `%version%`, `%title%`, `%build%` and `%minimum_os_version%` in its `version`, `display_name`, `description` and `minimum_os_version`, and `MunkiImporter` skips a package already in the repo. Remove that pkginfo and its installer package from the repo once, then run the recipe again to import the installer with the values filled in.

Munki decides whether the installer is present from its package receipt, so it does not notice when the application has been removed after the install. An `installs` item for the application would not work: Apple reuses the application's version across macOS releases. In the 2026-12-18 catalog, macOS 15.8.2 (`142-50013`, package 24.7.232) and 15.8.3 (`142-54123`, 24.7.241) both carry `Install macOS Sequoia.app` 20.8.12, and five macOS 27.1 installer builds carry 22.1.01. `MunkiImporter` matches a new package to an existing item by its `installs` applications, so it would skip importing the newer installer, and Munki would count the older application as the newer installer.

Give each macOS line its own Munki override, setting both `MAJOR_VERSION` (for example `26`) and `NAME` (for example `MacOSInstallAssistant26`). Munki treats items with the same name as versions of one thing, so one shared name would replace the Tahoe installer with the macOS 27 installer.

`MacOSInstallAssistant.install` runs `Installer` on `%pathname%`.

## `AppleCLTools`

These recipes install what Software Update installs for the Command Line Tools: every component package of the product, under Apple's own .dist. They replace a Munki `nopkg` item whose script sets `/tmp/.com.apple.dt.CommandLineTools.installondemand.in-progress` and runs `softwareupdate -i` on the last Command Line Tools label `softwareupdate -l` lists.

The product in the catalog is nine component packages for 27.0, and the .dist puts all of them in its one choice, `su`, so they install together:

| Component | Size | Contents |
| --- | --- | --- |
| `CLTools_Executables.pkg` | 350.5 MB | the tools: clang, git, make and the rest |
| `CLTools_macOSNMOS_SDK.pkg`, `CLTools_macOSLMOS_SDK.pkg` | 70.6 MB, 61.6 MB | the macOS SDKs |
| `CLTools_SwiftBackDeploy.pkg` | 49.1 MB | Swift back-deployment libraries |
| `CLTools_macOS_SDK.pkg` and four `CLTools_macOS_DevSDK_Remove_*.pkg` | under 0.1 MB each | the `MacOSX.sdk` links and removal of older SDKs |

`AppleCLTools.download`:

1. `AppleSoftwareUpdateCatalogProvider` fetches the catalog and finds the highest-versioned product carrying `CLTools_Executables.pkg` or `CLTools_Executables_Universal.pkg` (`package_regex` `CLTools_Executables(_Universal)?\.pkg`; the Intel-capable 26.5 and 26.6 lines use the second name, every other line the first), with `pkg_ref_id` set to `com.apple.pkg.CLTools_Executables`, `title_contains` set to `Command Line Tools`, `major_version` set to `MAJOR_VERSION` when it is not empty, and `report_new_selection` true.
2. `EndOfCheckPhase`. A `--check` stops here with the provider's `version` set and no package downloaded. It reports the product as new only when the product key or version differs from the last full download's, so it is quiet when Apple changes other products in the catalog, and it reports again when the recipe's cache is cleared. A full run goes on to the download and its size and digest checks.
3. `AppleSoftwareUpdateProductDownloader` downloads every package the product lists, and its English .dist as `product.dist`, into `downloads/products/<product key>/`. It first stops if `package_filename` is not one of the product's packages, before it makes or prunes any folder, so a refused selection keeps the earlier product and its record, and a same-named file already in the folder never becomes `pathname` unverified. Each package is fetched with curl `--fail` and `--speed-time 30` into a temporary name. Each package's size must match the catalog's `Size`, and the SHA-1 of its compressed xar table of contents must match `Digest`; that table of contents holds the checksum of every file in the package and is what Apple's signature covers. (`Digest` is not the SHA-1 of the whole file; the 27.0 `CLTools_Executables.pkg` confirmed this.) A package already present with the right size and digest is not downloaded again. Files the product no longer lists, and other products' folders, are removed from this default folder; a `download_dir` given as input is never pruned. Before it removes another product's folder it removes the selection record, so a download that then fails leaves no record naming a product that is no longer on disk, and a check reports that product if the catalog returns to it. It sets `pathname` to the tools package the provider matched, which `AppleGit` uses. With `DOWNLOAD_EXECUTABLES_ONLY` true, passed as `only_package_filename`, that is the only package downloaded: `AppleGit.pkg` sets it, because it unpacks nothing else and the other eight components were 181.5 MB of the 531.9 MB fetched for 27.0. `AppleCLTools.pkg` leaves it false, since `AppleSoftwareUpdateProductBuilder` needs every component. Each recipe has its own cache folder, so the next `AppleGit` run removes the components an earlier full download left there. Once every package it fetched matches the catalog, it records the product key and version for the provider's `report_new_selection`; an `AppleGit` run records it after its one package, since that is all that recipe downloads.

`AppleCLTools.pkg` runs `AppleSoftwareUpdateProductBuilder`:

1. Every package the .dist's `pkg-ref` elements name must be present.
2. Each one's installer signature is checked by core `CodeSignatureVerifier`'s own package check against `Software Update`, `Apple Software Update Certification Authority`, `Apple Root CA`. Confirm that chain on the first real run, since these are the component packages from the catalog.
3. `productbuild --distribution product.dist --package-path <product folder>` writes `AppleCLTools-<version>.pkg`. The result keeps Apple's architecture check, its macOS range and its choice; the product itself is unsigned. An existing package of the same name is kept.

A test with placeholder components carrying the 27.0 .dist's package names and identifiers built a product containing all nine, and `productbuild` reported "Supported OS versions: [Min: 26.6, Before: 28.0]". The `su` choice is visible only during an upgrade or while the install-on-demand flag file exists, but `installer -showChoicesXML` on the built product reported it hidden and still selected and enabled on this Mac, which has neither. So installing the product needs no flag file.

`AppleCLTools.munki` runs `MunkiPkginfoMerger` with the provider's `additional_pkginfo`, a second `MunkiPkginfoMerger` with `version` set to `display_version` (`27.3`), then `MunkiImporter` on `%pkg_path%`. The description is in the `pkginfo` Input, so an override can change it; `version` and the .dist's `minimum_os_version`, `maximum_os_version` and `supported_architectures` are merged after the Input, so an override's `pkginfo` cannot change those. Items imported before this change carry the pkg-ref version (`27.3.0.0.1796019205`), which Munki sorts above the same release's short version, so such an item stays the newest until the next release is imported; nothing needs migrating. The pkginfo gets `minimum_os_version`, `maximum_os_version` and `supported_architectures` from the .dist, and receipts for all nine components, which are the receipts a Software Update install leaves. `AppleCLTools.install` runs `Installer` on `%pkg_path%`.

To match `softwareupdate` across a fleet, make one override per Command Line Tools line, each with its own `MAJOR_VERSION` and the same `NAME`; Munki installs the highest version whose macOS range and architectures fit each Mac. On the 2026-12-17 catalog:

| `MAJOR_VERSION` | Version | macOS | Architectures | Packages |
| --- | --- | --- | --- | --- |
| empty or `27` | 27.3.0.0.1796019205 | 26.6 to 27.99 | `arm64` | 9 |
| `26` | 26.6.0.0.1781586589 | 26.2 to 26.99 | `x86_64`, `arm64` | 9, tools in `CLTools_Executables_Universal.pkg` |
| `16` | 16.4.0.0.1.1747106510 | 15.3 to 15.99 | `x86_64`, `arm64` | 9 |
| `15` | 15.3.0.0.1.1708646388 | 14.0 to 15.3.99 | `x86_64`, `arm64` | 5 |

All four were built and imported into one Munki repo on macOS 27.3 under AutoPkg 3.0.0, with versions `27.3`, `26.6`, `16.4` and `15.3`. The `26` line's `clang` is universal (`lipo -archs`: `x86_64 arm64`), so Intel Macs get working tools from it; no Intel Mac installed it. On macOS Sequoia 15.6.1, Munki 7.4.2 chose `16.4` from the four, installed all 9 receipts, and the next run saw it installed; `clang` (`clang-1700.0.13.5`) compiled and ran a test program. On a fresh macOS 27.3 Mac it chose `27.3`, and the installed tree matched the one Apple's Command Line Tools for Xcode 27.3 DMG installs, path for path and SHA-1 for SHA-1.

The `26` line is the only one for Intel Macs on macOS 26, since 27.x is `arm64` only, and the only one for macOS 26.2 to 26.5. No line covers macOS 26.0 and 26.1, so `softwareupdate` finds no Command Line Tools there either. Setting `NAME` to an existing item's name, such as `XcodeCLITools`, makes these pkginfos newer versions of it; a `nopkg` version left in the catalog stays the item on any macOS no line covers.

## `AppleGit`

Apple's Git, as the Command Line Tools ship it, runs without the rest of them. Checked with the Command Line Tools for Xcode 27.0 (`27.0.0.0.1788430756`, Git 2.54.0, Apple Git-157):

- Its 10 Mach-O files (`git`, `git-shell`, and eight helpers in `libexec/git-core`, `git-credential-osxkeychain` among them) are signed by Apple with `com.apple.*` identifiers and link only `/usr/lib` and `/System`. They are `arm64` only, with a minimum of macOS 14.0.
- It is built to find its helpers, its `share/git-core/gitconfig` and its templates relative to its own location. A copy moved to another folder reported that folder's `libexec/git-core` as its exec path, read that folder's gitconfig, and ran `git ls-remote` over HTTPS.
- Its `share/git-core/gitconfig` sets `credential.helper = osxkeychain` and `init.defaultBranch = main`, so the keychain helper works with no other configuration. Credential helpers serve HTTPS remotes and `git send-email`'s SMTP login, which [calls `Git::credential`](https://github.com/git/git/blob/b0b304c10a65882a8e36abbb694603648a78edfd/git-send-email.perl#L1482-L1489); SSH remotes use macOS's `/usr/bin/ssh`, which keeps keys in the keychain with `UseKeychain` and `ssh-add --apple-use-keychain`.

What it includes:

- `git send-email` is its only Perl command. It runs on macOS's own `/usr/bin/perl` 5.34.1 with Git's modules in `share/git-core/perl`; macOS's Perl has every module it uses except the optional `Email::Valid`.
- `git request-pull`, `git subtree`, `git submodule` and `git mergetool` are `/bin/sh` scripts.
- There is no `git svn`, no CVS commands, no `git archimport` and no `git instaweb`.
- `git p4` is a Python script for `/usr/bin/python3`, a shim that asks to install the Command Line Tools; it is not usable without them.

`AppleGit.pkg`, with `AppleCLTools.download` as its parent:

1. `CodeSignatureVerifier` checks the downloaded package against Apple's Software Update chain: Software Update, Apple Software Update Certification Authority, Apple Root CA. The three binary checks in step 3 cover only those files, and the package also holds the `git-core` helpers and templates that are copied. Confirmed on 2026-12-30 with `CLTools_Executables.pkg` signed 2026-11-30, in a macOS 27 VM.

2. `FlatPkgUnpacker` expands the component package into `unpack/`, and `PkgPayloadUnpacker` extracts its payload into `payload/`. `PkgPayloadUnpacker` tries `ditto` and then `aa`; confirm on the first real run that one of them reads this payload.

3. `CodeSignatureVerifier`, three times, checks `bin/git`, `libexec/git-core/git-remote-http` and `libexec/git-core/git-credential-osxkeychain` in the payload against `identifier "com.apple.<name>" and anchor apple`, before anything is copied into the pkgroot. `AppleCLTools.download` checks the package's size and the SHA-1 of its table of contents, which lists every file's checksum, against Apple's catalog; step 1 checks the package's own signature.

4. `PkgRootCreator` creates `opt`, `opt/apple-git`, `private`, `private/etc`, `private/etc/manpaths.d`, `private/etc/paths.d` `usr`, `usr/local` and `usr/local/bin` at 0755, which is what macOS has. Installer keeps the mode and owner of a folder that already exists — measured on macOS 27.2 with a probe package declaring `0775 root:admin` over existing `0755 root:wheel` folders, which stayed `0755 root:wheel` — but creates a missing one as the package declares, so `0775 root:admin` would have made a new `/usr/local/bin`, first in the default `PATH`, writable by every admin without a password.

5. `Rsync` copies, from `payload/Library/Developer/CommandLineTools/usr/` into `opt/apple-git/`, exactly: `bin/git` and the four `bin/git-*` commands, all of `libexec/git-core` and `share/git-core`, and the `git*` pages in `share/man/man*/`. It runs `/usr/bin/rsync -a -m` with include rules for those paths and `--exclude=*` for everything else, so symlinks such as `libexec/git-core/git -> ../../bin/git`, modes and times are kept, and folders left empty are dropped.

6. `FileCreator` writes `/private/etc/paths.d/apple-git`, holding `/opt/apple-git/bin`, and `/private/etc/manpaths.d/apple-git`, holding `/opt/apple-git/share/man`.

   The `paths.d` entry is the one that makes `man git` work. With `MANPATH` unset, the default, `path_helper` ignores `/etc/manpaths.d` (its man page: "The MANPATH environment variable will not be modified unless it is already set"), and `man` builds its search path from `PATH`, taking `share/man` beside each `bin` folder. `path_helper` appends `/opt/apple-git/bin` after `/usr/bin`, where Apple's shims already shadow all five commands in it, so `PATH` lookups don't change. The `manpaths.d` entry covers people who set `MANPATH`. Seen on a test VM on 2026-10-23: `man -w git` failed in a new login shell with only the `manpaths.d` entry.

7. `FileCreator`, five times, writes a two-line wrapper at mode 0755 for each of `/usr/local/bin/git`, `git-receive-pack`, `git-shell`, `git-upload-archive` and `git-upload-pack`: `#!/bin/sh` then `exec /opt/apple-git/bin/<name> "$@"`. `/usr/bin` holds Apple's shims for exactly those five, which ask to install the Command Line Tools, and `/usr/local/bin` comes first in the default `PATH`.

   These are wrappers rather than symlinks because of how Git finds its own files. On macOS, Git takes its own path from `_NSGetExecutablePath`, which returns the path it was started by without resolving symlinks (`exec-cmd.c` in Git's source; on Linux it resolves the path instead). Started through a `/usr/local/bin/git` symlink, Git treats `/usr/local` as its prefix and looks there for its helpers, templates and system gitconfig. HTTPS clones then fail with `warning: templates not found in /usr/local/share/git-core/templates` and `git: 'remote-https' is not a git command`, and the keychain credential helper setting is never read. Seen on a test VM on 2026-10-23, and reproduced against the built pkgroot. `exec` starts the real file in `/opt/apple-git/bin`, so Git finds everything beside it.

8. `PkgCreator` builds `AppleGit-<CLT_ARCH>-<version>.pkg`, identifier `com.github.arubdesu.apple-git`, version the Command Line Tools package version, with `opt`, `private` and `usr` root:wheel, keeping modes. There are no scripts.

9. `PathDeleter` removes `unpack/` and `payload/`, the expanded component and its extracted payload (the 27.3 component's `Payload` alone is 354 MB). The next run makes them again from the downloaded package.

A dry run from the installed Command Line Tools 27.0 measured 28.9 MB of files and a 12.9 MB package. No file is modified, so the package supports exactly the architectures Apple built; `CLT_ARCH` and `MINIMUM_OS_VERSION` are set by hand from `lipo -archs` and the binary's `LC_BUILD_VERSION`. `CLT_ARCH` is one word, because it goes into the package filename and is the only entry in Munki's `supported_architectures`. When `lipo -archs` reports two architectures, as for the universal `26` line (`x86_64 arm64`), set `CLT_ARCH` to `universal`, and in the `AppleGit.munki` override replace the pkginfo's `supported_architectures` entry with two: `x86_64` and `arm64`. A value with a space in it, such as `x86_64 arm64`, matches no Mac, so Munki never offers the item.

`AppleGit.munki` runs `MunkiImporter`; the pkginfo sets `supported_architectures` to `CLT_ARCH` and `minimum_os_version` to `MINIMUM_OS_VERSION`. `AppleGit.install` runs `Installer` on `%pkg_path%`.

HTTPS with Apple's Git goes through `/usr/lib/libcurl.4.dylib`, whose default backend is LibreSSL reading `/etc/ssl/cert.pem`, a bundle file macOS ships, not the keychain trust store.

### Open question: redistribution

Whether Apple's license allows deploying Apple's Git across a fleet without the rest of the Command Line Tools is unresolved. The license in the Command Line Tools 27.0 `.dist` allows "only as many internal use copies of the Developer Software as reasonably necessary to use the Developer Software as permitted under this License" and distribution of "such copies only to your employees whose job duties require them to so use the Developer Software". Settle that before deploying `AppleGit` beyond testing.

## `AppleSafari`

Apple ships Safari for the macOS versions before the current one through the catalog, one product per Safari release and macOS line, each a single component package named after the version and the macOS codename. The provider takes the highest version for the line, so Sequoia gets 27.3 although the catalog still lists 26.6.1 for it. On 2026-12-17:

| `SAFARI_MACOS` | Product | Safari | macOS range | `CFBundleVersion` | `softwareupdate` label |
| --- | --- | --- | --- | --- | --- |
| `Tahoe` (default) | `142-36201` | 27.3 | 26.4 to 26.9 | `21626.1.17.18.2` | `Safari27.3TahoeAuto-27.3` |
| `Sequoia` | `142-43846` | 27.3 | 15.4 to 15.9 | `20626.1.17.18.2` | `Safari27.3SequoiaAuto-27.3` |
| `Sonoma` | `140-79456` | 26.6.1 | 14.6 to 14.9 | `19624.5.1.18.3` | `Safari26.6.1SonomaAuto-26.6.1` |
| `Ventura` | `093-01291` | 18.6 | 13.4 to 13.9 | `18621.3.11.19.1` | `Safari18.6VenturaAuto-18.6` |

`AppleSafari.download`:

1. `AppleSoftwareUpdateCatalogProvider` fetches the catalog and finds the highest Safari carrying a package matching `Safari[0-9.]+%SAFARI_MACOS%Auto\.pkg`, with `title_contains` `Safari` (the package pattern is what leaves out Safari Technology Preview, whose packages are `SafariAutoPackage.pkg` and `SafariTechPreviewPackage.pkg`), `require_os_range` true, so a product whose .dist gives no range stops the run, and `report_new_selection` true, so `--check` reports a new Safari for the line. Its version is the .dist's `SU_VERS`, such as `27.3`, and its range comes from the .dist's `InstallationCheck()` and `VolumeCheck()`, since it has no `<allowed-os-versions>`.
2. `EndOfCheckPhase`.
3. `AppleSoftwareUpdateProductDownloader` downloads the package and the .dist.

There is no `.pkg`, `.munki` or `.install` recipe, because a package built from these cannot install on a Mac with System Integrity Protection on. The component's payload goes to `/Library/Apple/Safari` (a cryptex disk image that the postinstall grafts with `cryptegraft`; `/Applications/Safari.app` is a symbolic link into `/System/Cryptexes/App`), and `/Library/Apple` is SIP-restricted, so only an Apple-signed package may write there. Tested on macOS Sequoia 15.6.1 with SIP on:

- The product rebuilt with `AppleSoftwareUpdateProductBuilder`, which is unsigned, fails in `shove` moving its files into `/Library/Apple` ("An unexpected error occurred while moving files to the final destination"), through `installer` and through Munki alike. The Command Line Tools and Pro Video Formats install to unrestricted folders, so their rebuilt products work.
- The Apple-signed component on its own is refused because its `PackageInfo` sets `requires-distribution-check="true"` (`PKInstallErrorDomain` 109, "requires additional components and cannot be installed independently").
- Apple's .dist beside the component, or a package holding only the Distribution with the component outside it, finds no software to install.
- `softwareupdate --install Safari27.3SequoiaAuto-27.3` installed it in 8 seconds. The label is the package name without `.pkg`, a hyphen and `SU_VERS`; the other labels in the table follow that pattern but were not checked.

So the way to deploy these is Software Update itself, for example a Munki `nopkg` item whose `postinstall_script` runs `softwareupdate --install` with that label, with an `installs` item for `/Applications/Safari.app` compared on `CFBundleVersion` (after the install above, Munki saw such an item as installed). The short version cannot be the check: Safari 27.3 for Tahoe and for Sequoia both have `CFBundleShortVersionString` 27.3. The `CFBundleVersion` is in the downloaded package: expand it, extract its payload, and read `System/Applications/Safari.app/Contents/Info.plist` from the disk image in `Library/Apple/Safari/Cryptex/`, which `Versioner` can read through. The image is named after the release (`142-28919-025.dmg` for Safari 27.3 for Sequoia), so find it by pattern, for example with `FileFinder` and `Library/Apple/Safari/Cryptex/*.dmg`. AutoPkg's `MunkiImporter` imports only packages, so such an item needs its own processor or a pkginfo kept by hand.

Older lines are in the catalog too. `Monterey` (17.6, `062-47822`, 12.5 to 12.9) and `BigSur` (16.6.1, `042-27539`, 11.6 to 11.9) download, and carry a plain `Applications/Safari.app` rather than a cryptex image. `Catalina`, `Mojave` and `HighSierra` (15.6.1, 14.1.2 and 13.1.2) stop at the provider: their checks give two different minimums (`10.15` and `10.15.7` for Catalina), so with `require_os_range` the run ends rather than guess, and their .dist names `i386` as the host architecture.

## Pro Video Formats, Final Cut Pro and Motion content

Three more products Software Update offers to Macs with Apple's pro applications:

| Recipe | Product on 2026-12-17 | Packages | Version | macOS |
| --- | --- | --- | --- | --- |
| `AppleProVideoFormats` | `093-49976`, Pro Video Formats 3.2 | `ProVideoFormats.pkg` and `MXFPlugIns.pkg`, about 9 MB | `3.2.1.1790272536` | 11.0.1 or later |
| `AppleFinalCutProContent` | `047-27208`, Final Cut Pro X Supplemental Content | `FCPContent.pkg`, about 640 MB | `1.0.0.0.1.1769503355` | any |
| `AppleMotionContent` | `047-27207`, Motion Supplemental Content | `MotionContent.pkg`, about 1.1 GB | `1.0.0.0.1.1769503355` | any |

Each follows the `AppleCLTools` pattern: the provider matches the package by name with `report_new_selection` true, the downloader fetches every package and the .dist, `AppleSoftwareUpdateProductBuilder` rebuilds the product from Apple's .dist after checking each component's signature, and the munki recipe imports it in the `Video` category with `unattended_install` true and the .dist's macOS range, if it gives one, and architectures. As with `AppleCLTools.munki`, the description comes from the `pkginfo` Input and an override can change it, while `version` and the .dist's range and architectures are merged after it. The version is the `pkg-ref` version (`pkg_ref_id` `ProVideoFormats`, `FCPContent` and `MotionContent`), not `SU_VERS`: the current content products' `SU_VERS` is 1.0, and the 2019 Motion product's is 1.1, so it does not order releases.

The content recipes choose by post date (`choose_by` `post_date`), because their versions do not order releases: the catalog still lists Motion Supplemental Content `041-98116`, posted 2019-10-23 with `hostArchitectures` `i386`, whose version `1.1.0.0.1.1191509119` is higher than the current `047-27207`'s `1.0.0.0.1.1769503355`. By version, the recipe imported the 2019 product. A Mac that still has the 2019 content's receipt will look to Munki as if it had a newer version than the current item; a Mac without either gets the current one.

The Pro Video Formats .dist keeps its own logic in the built product: each of its two packages has an `active` condition (`canHasOtherCodecs`, `canHasProResRAWCodec`, `canHasMXFPlugins`) that guards against a downgrade: it is false when the Mac already has a newer `AppleAVCIntraCodec.bundle` (above 2.3.2.0), `AppleProResRAWCodec.bundle` (above 1.15.0.0) or `AppleMXFImport.bundle` (above 1.25.0.0), and the installer then leaves that package out. A package left out writes no receipt, and the Munki item checks both receipts. A newer Pro Video Formats install writes newer receipts, which Munki counts as installed, so this matters only on a Mac whose newer bundle came from somewhere else; there Munki offers the item on every run. `installs` items for the three bundles would not avoid that, since a bundle the installer left out can still be missing or older, and `MunkiImporter` would match a new release whose three bundles kept their versions to the existing item and skip importing it. The .dist's `<must-close>` names `com.apple.Compressor` and `com.apple.CompressorApp` for `MXFPlugIns.pkg`, and `installer` does not enforce it, so the pkginfo Input sets `blocking_applications` to `Compressor`. Munki matches that against the executable name of every running application, and then against `Compressor.app`, so an unattended install waits while Compressor is open; that the second edition's executable is also named Compressor has not been checked. The content products install only where their application is. Their `InstallationCheck()` passes any command-line install, but `VolumeCheck()` looks for the application by bundle identifier (`com.apple.FinalCut` or `com.apple.FinalCutApp` at 9.9 or later for the Final Cut Pro content, `com.apple.motionapp` or `com.apple.motionappApp` at 4.9 or later for Motion's). On a macOS 15.6.1 Mac without them, `installer` stops with "Cannot install on volume / because it is disabled", and Munki tries again on every run. In an override, set `update_for` to the Munki name of the application, so Munki installs the content when it processes that application's item from a manifest. Do not also list the content in `managed_installs`, which processes it on every Mac whether or not the application is there.

Tested on macOS Sequoia 15.6.1 through Munki 7.4.2: Pro Video Formats 3.2 installed its codec bundles, such as `AppleProResRAWCodec.bundle` and `DNXDecoder.bundle`, in `/Library/Video/Professional Video Workflow Plug-Ins`, and both receipts, and the next run saw it installed. `blocking_applications` has not yet been tested through Munki on a Mac.

## Simulator runtimes and IPSWs

These come from other Apple feeds rather than the software update catalog. IPSWs have a download recipe. Simulator runtimes have download, pkg, munki and install recipes, one override per platform. IPSWs have no install recipe: an IPSW restores a device or makes a VM, and does not install on the build Mac.

None of these recipes delete an older build from the recipe's cache, as no recipe or processor in the autopkg organization prunes old downloads. Each new runtime build adds its archive and, with the pkg recipe, its package, each about the size of the archive (9.0 GB for iOS 27.3); the unpacker replaces the one unpacked asset in each recipe cache. Each new IPSW adds its file (25.7 GB for macOS 27.3.1), so the cache grows until the admin deletes old builds.

### `AppleSimulatorRuntimeProvider`

Finds the newest simulator runtime for one platform, `platform` `iOS` (the default), `tvOS`, `watchOS` or `visionOS`, and gets its download URL from Apple's asset service. No Apple ID is used. Control flow:

1. Download Xcode's runtime index, `https://devimages-cdn.apple.com/downloads/xcode/simulators/index2.dvtdownloadableindex`, the list Xcode's Settings > Components reads. It is a binary plist whose `downloadables` list has one entry per runtime build. On 2026-12-23 it had 451.
2. Keep the platform's entries whose `downloadMethod` is `mobileAsset`: since iOS 18 every runtime is one, and 337 of the 451 were. Older runtimes are left out: 72 `.dmg` images on `download.developer.apple.com` need an Apple ID, and 42 are `.pkg` simulators from before iOS 16.
3. Drop prereleases unless `include_betas` is set. The index names them beta or Release Candidate (`iOS 27.3 beta 2 Simulator Runtime`), and lists beta builds under `sdkToSeedMappings`. Either marks a prerelease.
4. With `version` set, keep entries whose version is that or starts with it and a dot: `27` keeps 27.3, and `27.2` keeps 27.2 but not 27.20. A three-part version also keeps the two-part spelling: `27.3.0` keeps 27.3.
5. Choose the highest version. Stop unless its version and build are in Apple's form, two or three numbers with dots such as `27.3` (every version in the index on 2026-12-29 had two or three), and digits, a capital letter, digits and an optional lowercase letter such as `24C64`, since the index is not signed and both go into file names and the package's root scripts. Two release builds can share one: iOS 27.2 has 24B91016s and 24B8117. In the index's `sdkToSimulatorMappings`, both iOS 27.2 SDKs map to 24B91016s, while only the later device SDK 24B8118 maps to 24B8117, so the build more SDK builds map to wins. A remaining tie goes to the build listed last. With `include_betas`, a release wins over a prerelease of the same version, and among prereleases the one listed last wins, whatever SDK builds map to them. Versions are compared in three parts, so `27.3.0` is the same version as `27.3`. A build that any entry lists as a release counts as a release, and takes its name from its last release entry.
6. POST to Pallas, `https://gdmf.apple.com/v2/assets`, with the macOS generic `AssetAudience` (`02d8e57e-dd1c-4090-aa50-b4ed2aef0062`), the platform's asset type (`com.apple.MobileAsset.iOSSimulatorRuntime`, `appleTVOSSimulatorRuntime`, `watchOSSimulatorRuntime` or `xrOSSimulatorRuntime`) and `RequestedBuild`. Pallas answers with a JSON Web Token, ES256-signed by the first certificate in its header's `x5c` chain: `Pallas ECDH SIGN PROD`, issued by `Apple System Integration CA 4`, issued by `Apple Root CA - G3`.
7. Check the token before reading it, with macOS's `/usr/bin/openssl`, since AutoPkg's Python has no crypto library. `openssl verify` checks the `x5c` chain against `SharedProcessors/AppleRootCA-G3.pem` alone, a copy of Apple's root from `https://www.apple.com/certificateauthority/` (SHA-256 `63:34:3A:BF:B8:9A:6A:03:EB:B5:7E:9B:3F:5F:A7:BE:7C:4F:5C:75:6F:30:17:B3:A8:C4:88:C3:65:3E:91:79`), not the system trust store. LibreSSL 3.3.6's `openssl verify` reports a chain that ends at an untrusted root as `error 20 at 1 depth lookup:unable to get local issuer certificate`, then still prints `OK` and exits 0, so any `error` line also fails the check. Then `openssl x509 -subject -issuer -nameopt RFC2253`, whose names are compared part by part because LibreSSL lists the parts in the opposite order to OpenSSL, must show the leaf certificate as `Pallas ECDH SIGN PROD` (O=Apple Inc.), issued by `Apple System Integration CA 4`, as on 2026-12-29 (valid to 2027-11-30): Apple Root CA - G3 also issues certificates to third parties, such as Apple Worldwide Developer Relations G6's Swift package signing ones, so a chain to the root alone proves too little. Then `openssl dgst -sha256 -verify` checks the signature over the header and payload with the leaf certificate's public key. Pallas sends the signature DER-encoded; a 64-byte signature, as the JSON Web Signature standard defines ES256, is converted to DER first. Any failure stops the run. The archive itself is encrypted but not signed (Apple Encrypted Archive profile 1, `hkdf_sha256_aesctr_hmac__symmetric__none`), so this signature, which covers the archive's SHA-256, is what ties the download to Apple.
8. Take the asset whose `Build` is the chosen build and whose `AssetType` is the platform's. Stop when its signed `SimulatorVersion` is missing or differs from the index's version; every asset Pallas listed on 2026-12-29, iOS 18.0 to 27.x on all four platforms, had one. It gives `url` (`__BaseURL` plus `__RelativePath`, an encrypted Apple Archive `.aar` on `updates.cdn-apple.com`), `sha256` and `sha1` (Pallas's base64 `_Measurement-SHA256` and `_Measurement`, as hex; anything but 32 and 20 bytes of strict base64 stops the run, since an empty `sha256` would make `SHA256Checksum` compare the file with nothing; on 2026-12-29 Pallas gave no SHA-256 for iOS 18.0 to 18.3.1, tvOS 18.0 to 18.2, watchOS 11.0 to 11.2 and visionOS 2.0 to 2.3, so those stop here), `download_size`, `archive_decryption_key`, which `aea decrypt` takes, and `architectures` and `additional_pkginfo` from the signed `Architectures` only. Anything in it but `arm64` and `x86_64` stops the run. `additional_pkginfo` is `supported_architectures` with that list, or empty when Pallas gives none, as for every 18.x runtime (where the index gives none either). `filename` is `<platform>_<version>_<build>.aar`, such as `iOS_27.3_24C64.aar`.
9. Set `package_version`, which tells builds of one version apart for packages and Munki: the version padded to three parts, then which of the index's builds of that version this is, counting each build once from 1, in the same order step 5 chooses by: prereleases by where each is last listed, then releases by SDK count and then where each is last listed. So the chosen build always has the highest number. iOS 27.2's eight builds, from beta 1 to its two releases, are 27.2.0.1 to 27.2.0.8, with 24B8117 at `.7` and 24B91016s, which step 5 chooses, at `.8`; and iOS 27.3's 24C64 is 27.3.0.3 after its two betas in Apple's index on 2026-12-29. A release always sorts above its own betas and RCs. Neither Apple's build strings nor the index's own `version` field can do that: Munki's comparison puts beta `24C5037i` above release `24C64`, and the index gives 27.2 beta 4 `27.2.0.4` but its RC and both releases `27.2.0.0`. The index has no publish dates. Prereleases are counted whatever `include_betas` says, so the number never changes with it. The number each build gets is kept in `package-versions.json` in the recipe cache, by platform and version, so a later change to the index never gives a different build a number Munki already has: one more SDK mapping for 24B8117 would make it win over 24B91016s with the same `.8`, and MunkiImporter, which matches an item by receipt id and version, would skip it as already imported. A build that already has a number keeps it while it is the highest-numbered build of its version. A build seen for the first time, or a winner that another build has since outnumbered, gets one higher than any so far (and never less than its place in the order above). A run holds a lock on `package-versions.json.lock` from reading the file to replacing it, so two runs at once, such as a scheduled run and a `--check`, never give two builds one number or drop each other's. Each write goes to a file of its own and is then renamed; a failed write deletes it and stops the run. An unreadable file, or a number that is not a whole number above 0, stops the run; deleting it starts numbering from the index again, which can repeat a number already imported. On 2026-12-29 this ordered every prerelease below every release in all 60 platform and version groups of Apple's index, including iOS 26.2, which lists its RC after its release and every build twice.

On 2026-12-23 the newest runtimes were iOS 27.3 (24C64, 9.0 GB), tvOS 27.3 (24K310), watchOS 27.3 (24S308, 3.96 GB) and visionOS 27.3 (24N310).

### `AppleSimulatorRuntimeUnpacker`

Turns the encrypted archive `AppleSimulatorRuntimeProvider` found into the runtime disk image that `xcrun simctl runtime add` and `xcodebuild -importPlatform` take, and checks the image's code signature. It runs macOS's own `/usr/bin/aea`, `/usr/bin/aa` and `/usr/bin/codesign`. Control flow:

1. Read `unpacked-from.json` in `destination_path` (default `unpacked` in the recipe's cache). When it names this archive with the same size, modification time and inode, and the image it names exists, skip to step 6.
2. Otherwise empty `destination_path` and write the marker `.AppleSimulatorRuntimeUnpacker` in it, then decrypt the archive with `aea decrypt -key-value base64:<archive_decryption_key>` to `decrypted.aa` there. A `destination_path` given as input that holds files but neither `unpacked-from.json` nor the marker, or holds anything besides those two, `unpacked`, `empty` and `decrypted.aa`, stops with ProcessorError and is left as it is, so a run killed mid-unpack can be retried and a folder of yours is never emptied.
3. Unpack it with `aa patch -i decrypted.aa -src <empty folder> -dst unpacked`, the way MobileAsset unpacks an asset. Pallas's archives are asset archives, which `aa extract` reads as empty: on 2026-12-23 it wrote no files from watchOS 27.3's and still exited 0. Only when `aa patch` refuses the archive, as it does a plain Apple Archive, is `aa extract` used instead.
4. Delete `decrypted.aa`, also when a step fails. The unpacked asset holds `AssetData/Restore/<part number>.dmg`, such as `141-82800-074.dmg`, beside `Firmware/` and the cryptex's manifests. Stop unless there is exactly one `.dmg`. 18.x-era runtimes differ: tvOS 18.0 (22J356) and 18.4 (22L254), measured on 2026-12-29, hold only `AssetData/<part number>.dmg`, an image that is not code-signed and holds `Restore/<part number>.dmg`, signed by Apple, with its `Firmware/` and manifests. The unpacker stops on that layout and says so. On this stop, on any other count of images than one, and when `aa` fails partway, it deletes what it unpacked and keeps the archive. Which of the two images `simctl runtime add` takes is not measured.
5. Write `unpacked-from.json`.
6. `codesign --verify -R=<requirement> <image>`, with `requirement` `anchor apple` by default. Runtime images are signed by macOS Software Signing, issued by Apple Code Signing Certification Authority, issued by Apple Root CA. This runs on every run, a reused image too. When it fails, delete `unpacked-from.json`, so the next run unpacks the archive again instead of reusing that image.
7. With `image_copy_path` set, put the image there too, replacing what is there: `cp -c`, an APFS clone that takes no space, or a plain copy where the volume cannot clone. A plain copy that fails, as when the volume fills, is deleted and stops the run.
8. Set `runtime_image_path`, `runtime_image_name`, and `unpack_changed`, true when this run unpacked.

Disk use peaks at about three times the archive while `decrypted.aa` exists: iOS 27.3's archive is 9.0 GB. After that the archive and the unpacked asset stay in the cache, about twice the archive.

### `AppleSimulatorRuntime.download`

Set `PLATFORM` to `iOS` (the default), `tvOS`, `watchOS` or `visionOS`, and `NAME` to match, such as `watchOSSimulatorRuntime`, in one override per platform. `VERSION`, empty by default, limits it to one version, such as `27` or `27.2`. It needs [n8felton-recipes](https://github.com/autopkg/n8felton-recipes) for `SHA256Checksum`. Control flow:

1. `AppleSimulatorRuntimeProvider`, as above.
2. `EndOfCheckPhase`: `autopkg run --check` stops here and downloads nothing.
3. `URLDownloader` downloads `url` to `filename`, such as `iOS_27.3_24C64.aar`, or makes a conditional request when it was downloaded before.
4. `com.github.n8felton.shared/SHA256Checksum` checks the archive against Pallas's `sha256`. Pallas's answer is signed (provider step 7), so the checksum is Apple's.
5. `AppleSimulatorRuntimeUnpacker` decrypts, unpacks and checks the image, as above.

### `AppleSimulatorRuntime.pkg`

Each platform's package has its own receipt: its identifier is `PKG_ID_PREFIX` (default `com.github.arubdesu.simulator-runtime`), a dot and `PLATFORM`, such as `com.github.arubdesu.simulator-runtime.watchOS`. Control flow, after the download recipe's:

1. `PkgRootCreator` makes an empty `scripts` folder in the recipe's cache, and `FileCreator` writes the postinstall below into it, mode 0755. The postinstall is part of the recipe rather than a file beside it: autopkgserver runs `pkgbuild` as root, and on 2026-12-28 a build that pointed `pkgbuild` at a scripts folder in a checkout under `~/Documents` failed with *Cannot write package … Operation not permitted*, while `pkgbuild` run as the user built the same 3.9 GB package, and so did autopkgserver once the postinstall came from the cache. An override's own folder has no scripts folder either.
2. `PkgRootCreator` makes `pkgroot` with `/private/tmp/SimulatorRuntimes`. `/private` and `/private/tmp` are in the payload with macOS's own owner and modes, root:wheel 0755 and 1777, so installing cannot change them.
3. `AppleSimulatorRuntimeUnpacker` again, which reuses the unpacked image, checks its signature again, and clones it into that folder as `<PLATFORM>_<version>_<build>.dmg`.
4. `PkgCreator` builds `<NAME>-<version>-<build>.pkg`, version `package_version`, so MunkiImporter does not mistake a second build of one version for the first, with that postinstall and `pkgbuild --large-payload --min-os-version 12.0`. `pkgbuild` refuses a file of 8 GiB or more without `--large-payload`, and iOS 27.3's archive alone is 8.99 GB; a large-payload package installs on macOS 12 or later only.

The image is staged in `/private/tmp` because CoreSimulator manages its own storage: `simctl runtime add` stages, verifies and mounts an image and records it in `/Library/Developer/CoreSimulator/Images/images.plist`, so the payload cannot put the image there itself, and `simctl` needs a path to read it from. A payload's paths are fixed when it is built, so Installer's per-install folder, `$INSTALLER_TEMP`, is open only to scripts. macOS empties `/private/tmp` at startup.

The postinstall needs Xcode on the Mac, selected with `xcode-select`. `FileCreator` writes this build's image path into it, `$3/private/tmp/SimulatorRuntimes/<PLATFORM>_<version>_<build>.dmg`. It:

1. Stops with exit 1 when `xcrun --find simctl` finds no `simctl`, which is the case when only the Command Line Tools are selected.
2. Runs `xcodebuild -runFirstLaunch` when `xcodebuild -checkFirstLaunchStatus` says Xcode's first-launch setup, which installs CoreSimulator, is still needed. Exit 2 when it fails.
3. When `xcrun simctl runtime list` already shows this build as `(Ready)`, deletes the image and the empty `SimulatorRuntimes` folder and exits 0. Without this check, installing the package again fails: on 2026-12-29 `simctl` registered the second copy as `Unusable - Duplicate of <UUID>` (SimDiskImageErrorDomain code 5) and the postinstall exited 3. That entry and a second Inbox copy stayed until the next restart.
4. Runs `xcrun simctl runtime add --move` on the image, which moves it to `/Library/Developer/CoreSimulator/Images/<UUID>.dmg` and records it there. Exit 3 when it fails.

Measured on 2026-12-28 and 2026-12-29 in macOS 27.3.1 VMs with Xcode 27.3 and watchOS 27.3 (a 3.9 GB image):

- The move took no extra space. But `simctl` refuses with *SimDiskImageError 14, "Cannot copy the image because the disk is almost full"* below a free-space threshold that is not measured: one install passed with about 6 GB free after staging, while three on another clone of the same 50 GB base failed with 7.3 to 10.4 GB free after staging (simdiskimaged logged `freespace: 10373627904` before refusing, 2.6 times the image). On a 100 GB base with 61 GB free, the install, first launch included, passed in 81 s.
- Every `simctl runtime add`, including a failed one, also leaves a full-size copy in `/Library/Developer/CoreSimulator/Cryptex/Images/Inbox`. A restart alone does not remove it: CoreSimulator deletes it about a minute after the next `simctl` call starts its service. A failed install's staged image is deleted by the postinstall, but that copy stays until then.
- Xcode's first-launch setup, when the postinstall ran it, took about 25 s and about 0.3 GB.

Every exit after a failure deletes the image and the empty `SimulatorRuntimes` folder first, so a failed install leaves none of the package's files behind; only simctl's own Inbox copy, above, stays until CoreSimulator removes it. Installing the package again retries, and Munki retries by itself, since its installcheck still finds the runtime missing.

| Exit | Postinstall condition |
| --- | --- |
| 1 | no Xcode selected: `xcrun` finds no `simctl` |
| 2 | `xcodebuild -runFirstLaunch` failed |
| 3 | `simctl runtime add` failed |

### `AppleSimulatorRuntime.munki`

Imports the package with `update_for` set to `XCODE_MUNKI_NAME` (default `Xcode`), so Munki installs the runtime on every Mac that gets that Xcode item. A first `MunkiPkginfoMerger` adds the provider's `additional_pkginfo`, so `supported_architectures` is `arm64` for every 27.x runtime and some 26.x ones, and Munki skips it on an Intel Mac. An Intel Mac gets a runtime only when the catalog also has one for `x86_64`, such as a 26.x runtime imported by a second override with `VERSION` set to `26`. The pkginfo's `version`, `display_name`, `installcheck_script` and `uninstall_script` are set by a second `MunkiPkginfoMerger` at run time, since AutoPkg substitutes Input before `%build%` exists:

- `minimum_os_version` is `12.0`, in the `pkginfo` Input so an override can raise it: the package uses pkgbuild's large payload format, which needs macOS 12.
- `version` is the provider's `package_version`, so each build of a version is its own Munki item and the newest release sorts highest.
- `display_name` is Apple's name for the build and the build, such as `iOS 27.3 beta 2 Simulator Runtime (24C5049d)`, so admins who set `include_betas` can tell betas, RCs and releases apart.
- `installcheck_script` exits 1, which tells Munki not to install, when `xcrun simctl runtime list` lists this build as `(Ready)`, the same check the postinstall makes. A runtime Xcode downloaded itself counts too, so Munki does not install it again, while an `Unusable` entry for the build does not stop an install.
- `uninstall_script` runs `xcrun simctl runtime delete <build>`; simctl accepts a build there.

### `AppleSimulatorRuntime.install`

Runs `Installer` on `%pkg_path%`, after the pkg recipe's steps, so the postinstall above adds the runtime to the build Mac's selected Xcode, with the same needs and exit codes. When the build is already `(Ready)`, the postinstall deletes the staged image and exits 0. AutoPkg's `Installer` skips the install when the pkg recipe built no new package.

Tested on 2026-12-30 in a macOS 27.3.1 (26C91) Tart VM with AutoPkg 3.0.0 and Xcode 27.3, first launch not yet run, with `-k PLATFORM=watchOS -k NAME=watchOSSimulatorRuntime`: from an empty cache, the run downloaded, unpacked and packaged watchOS 27.3 (24S308) and installed it in 4 minutes; the postinstall ran Xcode's first launch, `simctl` listed the runtime `(Ready)`, the receipt `com.github.arubdesu.simulator-runtime.watchOS` was 27.3.0.3, and `/private/tmp/SimulatorRuntimes` was gone. A second run printed `Installer: Skipping installation: no new package.`

### `AppleIPSWProvider`

Finds the restore image (IPSW) Apple currently signs for a Mac, iPhone or iPad, from Apple's own feeds. Each feed is a plist that lists only the current release for each model, so older releases cannot be fetched from them; `ipsw_url` names one of those instead. Control flow:

1. With `ipsw_url` set, read no feed. Stop unless it is an `https` URL on `updates.cdn-apple.com` whose file name is in Apple's form, a prefix, the version, the build and `_Restore.ipsw`, such as `UniversalMac_26.6.2_25G83_Restore.ipsw`, `iPad_Pro_Spring_2021_27.3.1_24C101_Restore.ipsw` or `iPhone_4.7_15.8.8_19H422_Restore.ipsw`. Set `url` to it, `filename` to its file name, `version` and `build` from that name, and `sha1` to empty, since no feed lists it, and end. `model` and `feed_url` are ignored.
2. Choose the feed. With `feed_url` set, read that. Otherwise read the Mac feed, `https://mesu.apple.com/assets/macos/com_apple_macOSIPSW/com_apple_macOSIPSW.xml`, when `model` is empty or starts with `Mac`, `iMac` or `VirtualMac`. That is the feed [munki/macadmin-scripts](https://github.com/munki/macadmin-scripts)' `getmacosipsws.py` reads. For any other model, such as `iPad13,8`, read iTunes' version feed, `https://itunes.apple.com/WebObjects/MZStore.woa/wa/com.apple.jingle.appserver.client.MZITunesClientCheck/version` (6.4 MB).
3. Read the newest numbered section of `MobileDeviceSoftwareVersionsByVersion`: the Mac feed has only `1`, while iTunes' feed numbers its sections up to `17`. Each section's `MobileDeviceSoftwareVersions` holds one dictionary per model, each with one entry per build. The `Unknown` model's entry nests its `Restore` one level deeper, under `Universal`.
4. Collect each image's SHA-1 (`FirmwareSHA1`) from every model that lists it. On 2026-12-23 the Mac feed listed `VirtualMac2,1` first, with no SHA-1, while the other 65 entries for the same image had one.
5. With `model` set, keep only that model's entries.
6. Choose the highest `ProductVersion`. When a new device ships with its own build of that version, the image more models list wins, so a build for one model is not chosen unless `model` names it.
7. Set `url`, `filename`, `version`, `build` and `sha1`. If no model gives the image a SHA-1, stop, since the download could not be verified.

On 2026-12-23 the Mac feed gave macOS 27.3.1 (26C91), `UniversalMac_27.3.1_26C91_Restore.ipsw`, 25.7 GB. For the M1 iPad Pro (`iPad13,4` and `iPad13,8`), iTunes' feed gave iPadOS 27.3.1 (24C101), `iPad_Pro_Spring_2021_27.3.1_24C101_Restore.ipsw`.

Neither feed nor the `.ipsw` file is signed. The device checks each firmware image against a signature Apple's signing server makes for that device at restore, so a changed IPSW fails at restore, not at download. Before that, the only checks are TLS to the feed and its SHA-1; for `ipsw_url`, TLS to `updates.cdn-apple.com` only. The iTunes feed gives older devices' IPSWs as `http://updates-http.cdn-apple.com` URLs, 247 of them on 2026-12-29, such as tvOS 8.4.3 for `AppleTV3,2`, so for those the SHA-1 from the feed is the only check on the download.

### `AppleIPSW.download`

Set `MODEL` to a model identifier, such as `iPad13,8`. To download a release Apple's feeds no longer list, such as the last macOS 26 for a test VM, set `IPSW_URL` to its URL on `updates.cdn-apple.com`, for example with `autopkg run -k IPSW_URL=<url> AppleIPSW.download`. [ipsw.me](https://ipsw.me) lists those URLs. Control flow:

1. `AppleIPSWProvider` with `model` set to `MODEL` and `ipsw_url` to `IPSW_URL` finds the IPSW, as above.
2. `EndOfCheckPhase`: `autopkg run --check` stops here, so a check downloads nothing and logs the IPSW's version, build and URL. AutoPkg's `URLDownloader` has no mode that skips the download, and a check that ran it would download 10-26 GB for each new IPSW.
3. `URLDownloader` downloads `url` to `filename` in the recipe's cache, or makes a conditional request when that file was downloaded before, so an unchanged IPSW is not downloaded again.
4. n8felton's `SHA1Checksum` hashes the IPSW, downloaded or cached, and stops the run when it differs from the feed's `sha1`. With `IPSW_URL`, `sha1` is empty, so it only computes the hash. It hashes the whole file on every run, tens of seconds for a 25 GB IPSW. Needs `autopkg repo-add n8felton-recipes`.

## Checks

```sh
pkgutil --pkg-info com.github.arubdesu.apple-git
command -v git && git --version && git --exec-path
git config --show-origin credential.helper
man -w git
```

`git --exec-path` should print `/opt/apple-git/libexec/git-core`, and `git config --show-origin` should name `/opt/apple-git/share/git-core/gitconfig`. `man -w git` needs a new login shell, because `path_helper` reads `/etc/paths.d` at login.

## Failure map

Every processor stops a run with `ProcessorError`; run standalone, `execute_shell` exits 10. The rows follow the control flow.

| Step | Condition |
| --- | --- |
| `AppleSoftwareUpdateCatalogProvider` | the catalog does not download, or curl reports success without writing it |
| | both or neither of `catalog_url` and `catalog_path` are set |
| | a download is not a readable plist, gzip-compressed or plain, with a `Products` dictionary; the cached copy stays in place |
| | after a 304, the cached copy cannot be read and neither can one download without `If-None-Match` and `If-Modified-Since`, or that download is answered with a 304 |
| | a `.dist` fails to download or is not XML |
| | both or neither of `package_filename` and `package_regex` are set, or `package_regex` is not a valid regular expression |
| | no product carries `package_filename` (or a match for `package_regex`) with a version, `major_version` and `title_contains` that match |
| | `require_os_range` is set and the chosen product's .dist gives no macOS minimum or maximum |
| | `apple_silicon_from_major` is set and is not a whole number |
| `URLDownloader` (package), `AppleSoftwareUpdateProductDownloader` | `package_filename` is not one of the product's packages, a package or the .dist does not download, or a package's size or table-of-contents digest differs from the catalog |
| `CodeSignatureVerifier` (package) | the package's signing chain is not Software Update, Apple Software Update Certification Authority, Apple Root CA |
| `FlatPkgUnpacker`, `PkgPayloadUnpacker` | the package or its payload does not expand |
| `CodeSignatureVerifier` (`git`, `git-remote-http`, keychain helper) | an extracted binary is missing or fails Apple's requirement |
| `Rsync` | rsync exits nonzero, for example because the payload layout changed |
| `FileCreator` | a `/usr/local/bin` wrapper, the paths entry or the manpaths entry cannot be written |
| `AppleSoftwareUpdateProductBuilder` | the .dist cannot be read or names a package that is missing, a component fails its signature check, or `productbuild` fails |
| `PkgCreator` | autopkgserver rejects the request |
| `AppleSimulatorRuntimeProvider` | `platform` is not iOS, tvOS, watchOS or visionOS |
| | the runtime index does not download, is not a plist, or has no `downloadables` list |
| | no runtime from Pallas matches the platform, `version` and `include_betas` |
| | Pallas's answer is not a readable token, is not ES256 with an `x5c` chain, its chain does not lead to Apple Root CA - G3 or has expired, its signing certificate is not `Pallas ECDH SIGN PROD` issued by `Apple System Integration CA 4`, or its signature does not verify |
| | the index's version or build is not in Apple's form |
| | Pallas's asset gives architectures other than `arm64` and `x86_64`, or not as a list |
| | Pallas's answer lists no asset for the chosen build, or the asset has no `https` URL with a host, a size that is not a whole number, no 32-byte SHA-256 and 20-byte SHA-1, or no `SimulatorVersion` or one that is not the index's version |
| `SHA256Checksum` (runtime) | the archive's SHA-256 is not Pallas's |
| `AppleSimulatorRuntimeUnpacker` | neither `destination_path` nor `RECIPE_CACHE_DIR` is set |
| | the archive cannot be read |
| | `destination_path` is a file or a symlink, `archive_path` is inside it, or a folder given as input holds files this processor did not write (step 2) |
| | `aea decrypt` fails, such as with a wrong key |
| | `aa patch` and then `aa extract` both fail |
| | the unpacked asset holds an `AssetData/*.dmg` and no `AssetData/Restore/*.dmg`, as 18.x-era runtimes do |
| | the unpacked asset holds no `AssetData/Restore/*.dmg`, or more than one |
| | the image does not satisfy `requirement`; the next run unpacks the archive again |
| `AppleIPSWProvider` | `ipsw_url` is not `https`, not on `updates.cdn-apple.com`, or its file name has no version and build |
| | the feed does not download or is not a plist dictionary |
| | the feed lists no IPSW, or none for `model` |
| | no model gives the chosen image a SHA-1 |
| `SHA1Checksum` (IPSW) | the IPSW's SHA-1 is not the feed's |

A product whose `.dist` names no version only logs a message.
