# Downtimer

Recipes for [Downtimer](https://github.com/arubdesu/downtimer), a menubar app that says whether a Mac is current. Each build is a notarized disk image with `Downtimer.app` at its root, so there is no pkg recipe: the munki recipe imports the disk image, and the install recipe copies the app out of it. Neither reads the image's link to `/Applications`, which the next release's image drops. From the next release, each build also has a signed, notarized, Apple-silicon-only installer package, `releases/<version>/<build>/Downtimer-<version>-<build>.pkg`; these recipes keep using the disk image, which stays published.

| Recipe | Identifier | What it does |
| --- | --- | --- |
| `Downtimer.download` | `com.github.arubdesu.download.Downtimer` | reads the update feed for the check, then downloads the build the release pointer names, checks it against GitHub's SHA-256 for the same file, and checks the app's signature |
| `Downtimer.munki` | `com.github.arubdesu.munki.Downtimer` | imports it into Munki, versioned by its build stamp |
| `Downtimer.install` | `com.github.arubdesu.install.Downtimer` | copies `Downtimer.app` to `/Applications` |

The download recipe needs `SHA256Checksum` from n8felton-recipes: `autopkg repo-add n8felton-recipes`.

## Where a build is published

Each build is published in three places. On 2026-12-26 all three held the same bytes for 0.1.0 (20261226.0149):

- **Its own URL:** `https://upd8s.downtimer.jp.net/releases/<version>/<build>/Downtimer-<version>-<build>.dmg`, where `<build>` is the UTC build stamp `YYYYMMDD.HHMM`. A file at this URL never changes.
- **The latest copy:** `https://upd8s.downtimer.jp.net/Downtimer.dmg`, the newest disk image under one name, which each release replaces.
- **GitHub:** the release tagged `v<version>-<build>` on `arubdesu/downtimer`, with the disk image and zip attached. GitHub lists each attachment's SHA-256 as its `digest`.

The release pointer, `https://upd8s.downtimer.jp.net/releases/latest.json`, names the newest build's own URLs, such as `{"version": "0.1.0", "build": "20261226.0149", "zip": "/releases/0.1.0/20261226.0149/Downtimer-0.1.0-20261226.0149.zip", "dmg": "/releases/0.1.0/20261226.0149/Downtimer-0.1.0-20261226.0149.dmg"}`. A build released without a disk image (`--no-dmg`) leaves the pointer with no `dmg`, and the download recipe stops at step 3, which finds no `dmg` in the pointer, until a build with one is released.

## `Downtimer.download`

1. `SparkleUpdateInfoProvider` reads `FEED_URL`, `https://upd8s.downtimer.jp.net/index.xml`, the update feed Downtimer's own updater reads. It picks the item with the highest `sparkle:version`, the build stamp, and prints that build, its `sparkle:shortVersionString`, such as `0.1.0 (21b1e812)`, and its zip's URL. It downloads only the feed.
2. `EndOfCheckPhase`: `autopkg run --check` stops here, so a check downloads no disk image. AutoPkg's `URLDownloader` has no mode that skips the download, and a check that ran it would download the disk image of every new build. A check therefore reports the feed's newest build in its log, not as a new download.
3. `URLTextSearcher` reads `POINTER_URL` and takes `dmg_path`, `version` and `build` from its `dmg` path, replacing the feed's `version`. The feed names each build's zip, which Munki cannot import, while the pointer names its disk image. The build's own URL is used rather than the latest copy, so the file name carries the version and build, and a later release cannot change a file under the same name. `tools/release.sh` uploads the pointer before the feed, so for the length of a release the pointer can name a build the feed does not list yet. Up to the release of 2026-12-26 it also made the GitHub release last, so a run during a release could stop at step 5; from the next release, the GitHub release and its assets come before the pointer, and the feed last.
4. `URLDownloader` downloads `DOWNLOAD_BASE_URL` plus `dmg_path` as `Downtimer-<version>-<build>.dmg`. A build already downloaded is not downloaded again.
5. `URLTextSearcher` reads GitHub's release for the tag `v<version>-<build>` from `https://api.github.com/repos/<GITHUB_REPO>/releases/tags/…`, and takes the `digest` of the attachment named `Downtimer-<version>-<build>.dmg`. The run stops when GitHub has no release with that tag (the 404 answer has no match), or the release has no such disk image or no SHA-256 for it; the match stays within that attachment's entry, ending at its `browser_download_url`. This is the check that the pointer and GitHub agree. The request is anonymous, which GitHub allows 60 times an hour for each address.
6. n8felton's `SHA256Checksum` compares the downloaded disk image with that digest and stops the run on a mismatch.
7. `CodeSignatureVerifier` checks `Downtimer.app` inside the disk image, nested code included, against the app's designated requirement: identifier `com.github.arubdesu.downtimer`, signed with a Developer ID Application certificate for team `4H5SXJ6NRT`.

## `Downtimer.munki`

1. The download recipe's steps.
2. `MunkiPkginfoMerger` sets the pkginfo's `version` to the build stamp, such as `20261226.0149`. `CFBundleShortVersionString` holds the commit, such as `0.1.0 (21b1e812)`, so it cannot order two builds of one version; the build stamp is `CFBundleVersion`, which only increases. This is a step rather than a key in the `pkginfo` Input, because AutoPkg fills in `%…%` references in Input once, before the download recipe has set `build`.
3. `MunkiImporter` imports the disk image into `apps/Downtimer`. `makepkginfo` makes the `installs` item for `/Applications/Downtimer.app` and the item to copy. The recipe's `pkginfo` and the merged version replace what `makepkginfo` read from the app, and the recipe sets:
   - `version_comparison_key` `CFBundleVersion` on the `installs` item, so Munki compares an installed copy by its build stamp.
   - `supported_architectures` `arm64`, since every Mach-O in the app is arm64 only.
   - `catalogs` `testing` and `unattended_install` true. Munki does not install unattended while the app is running.

Downtimer has its own updater, which reads `https://upd8s.downtimer.jp.net/index.xml`. On a copy Munki installed, owned by root in `/Applications`, it stays idle without reading the feed, and About Downtimer and the Resolutions window's title bar say why: for a standard user, that the copy is not writable by that user; for an admin on a Mac that Munki, Jamf, a forced profile key or MDM enrollment manages, that the copy is owned by root and the Mac is managed. No profile is needed for that. To turn the updater off everywhere, a profile sets `UpdatesDisabled` to true in the `com.github.arubdesu.downtimer` domain; Downtimer reads it through CFPreferences, so a forced value wins.

Each user's LaunchAgents are registered when that user first opens the app, and there is no install script, so a copy Munki installs runs no check until each user opens it once. When a user has also installed a copy into `~/Applications` (the installer package's "Install for me only"), the copy opened last owns that user's agents, and since Munki opens nothing, that stays the `~/Applications` copy.

A bad build is normally fixed by a newer build stamp, which the next run imports like any other. When a build is pulled instead, the pointer names an earlier one, and the next run imports that earlier build as a new item if Munki doesn't already have it. The pulled build stays on Macs that have it, and its pkginfo stays in the repo, where its higher version keeps it the one clients install, until you remove it.

The munki recipe keeps the disk image rather than the installer package published beside it from the next release. The disk image is signed with the same Developer ID Application identity and a timestamp, notarized and stapled, and step 7 of the download recipe checks the app inside it, so the package's Installer signature adds no check. Its macOS 13 and Apple silicon requirements are already in the pkginfo, from `LSMinimumSystemVersion` and `supported_architectures`.

## `Downtimer.install`

1. The download recipe's steps.
2. `InstallFromDMG` copies `Downtimer.app` from the disk image to `/Applications`.

Downtimer registers each user's LaunchAgents when that user first opens it, so no check runs for a user until they open the app once after it is installed.

## Failure map

Every failure is a `ProcessorError` that stops the run at the step named.

| Step | Stops when |
| --- | --- |
| `SparkleUpdateInfoProvider` | `FEED_URL` does not answer, or lists no item with an enclosure |
| `URLTextSearcher` (pointer) | `POINTER_URL` does not answer, or names no `dmg` |
| `URLDownloader` | the build's own URL does not answer |
| `URLTextSearcher` (GitHub) | GitHub has no release tagged `v<version>-<build>`, the release has no `Downtimer-<version>-<build>.dmg` with a SHA-256 digest, or the anonymous rate limit is spent |
| `SHA256Checksum` | the downloaded disk image differs from GitHub's |
| `CodeSignatureVerifier` | the app's signature is invalid or is not Downtimer's Developer ID |
| `MunkiImporter` | the disk image has no `installs` item with `CFBundleVersion` |
