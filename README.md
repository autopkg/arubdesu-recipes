# arubdesu-recipes

[![Coverage](https://raw.githubusercontent.com/autopkg/arubdesu-recipes/badges/coverage.svg)](https://github.com/autopkg/arubdesu-recipes/actions/workflows/tests.yml)

Recipes for <http://autopkg.github.io/autopkg/>

Every recipe for an app the vendor builds per architecture downloads the Apple silicon (arm64) build unless an override sets its architecture input (`ARCH`, `arch`, `ARCHITECTURE` or `platform`, named in each download recipe's description). Package recipes put the architecture in the package filename, and Munki recipes set `supported_architectures`, except the deprecated Synergy recipe.

## Map

### Shared processors

`SharedProcessors/` is exposed to recipes by the stub recipe `com.github.arubdesu.shared`, so any recipe in any repo can call one as `com.github.arubdesu.shared/<ProcessorName>`.

| Processor | Answers |
| --- | --- |
| `GitHubLatestStableProvider` | the newest stable release *or tag* of any GitHub project |
| `TerraformLockAuditor` | which provider pins across many repos are behind the Terraform registry |
| `PreCommitPinAuditor` | which hook `rev:` pins across many repos are behind upstream |
| `AppleSoftwareUpdateCatalogProvider` | the highest version of a package, such as a macOS installer, in Apple's software update catalog |
| `AppleSoftwareUpdateProductDownloader` | every package of a software update product, or only the one a recipe uses, and its .dist, checked against the catalog |
| `AppleSoftwareUpdateProductBuilder` | that product rebuilt from Apple's .dist, after each component's signature is checked |
| `Rsync` | a copy of selected paths with rsync's include and exclude rules, keeping symlinks and modes |
| `AppleSimulatorRuntimeProvider` | the newest simulator runtime for a platform in Apple's index, with its download checked against Apple's signed Pallas answer |
| `AppleSimulatorRuntimeUnpacker` | that runtime's archive decrypted and unpacked to its signed disk image |
| `AppleIPSWProvider` | the IPSW Apple currently signs for a device model, with its SHA-1 |
| `CosignVerifier` | whether a downloaded release asset carries the project's Sigstore signature, read with cosign, or without cosign, matches the release's checksums file |
| `SantaCertSha` | whether an app's signature is valid (`codesign --verify --deep --strict`) and its leaf signing certificate has the expected SHA-256, read with santactl |
| `SantaUnsignedSha` | Santa BINARY ALLOWLIST rules from the SHA-256 of binaries, including ones inside a .dmg |

`GitHubLatestStableProvider` answers "what is the latest stable version" for one project. The two auditors answer "is what I already pin still current" across a whole directory of repos, and write a JSON report rather than downloading anything. The catalog provider, the product downloader and builder, `Rsync`, and the simulator runtime and IPSW processors serve `Apple/`; see [Apple catalog packages](#apple-catalog-packages).

#### Shared helpers are copied, and a hook keeps the copies equal

`PreCommitPinAuditor` and `GitHubLatestStableProvider` both carry `PRERELEASE_MARKER` and `VERSION_IN_TAG`, six processors carry their own `truthy` (the two auditors, `GitHubLatestStableProvider`, `AppleSoftwareUpdateCatalogProvider`, `AppleSoftwareUpdateProductDownloader` and `SantaCertSha`), and the two auditors share `as_list`, `publish_report`, their exit codes and their directory-walk settings. That duplication cannot be removed the obvious way. AutoPkg loads a processor with `importlib.util.spec_from_file_location` and **never puts the containing directory on `sys.path`** (`autopkglib/__init__.py`, `_load_processor_from_file`), so a shared processor that imports a sibling module raises `ImportError`, which AutoPkg turns into `AutoPackagerLoadError`. Copying is the only portable way to share a helper here.

That makes undetected drift the real risk, so `scripts/check_duplicated_constants.py` runs as a local pre-commit hook and fails when any module-level constant or function defined in more than one shared processor disagrees. It compares parsed syntax trees with docstrings stripped, so reformatting and per-file prose pass while a changed regex or a changed comparison does not. A constant is compared by its value whether or not it has a type annotation, so annotating one copy is not drift.

#### Why not GitHubReleasesInfoProvider

AutoPkg's own `GitHubReleasesInfoProvider` is close, and its `sort_by_highest_tag_names` already makes the highest version win. Three things stop it working for pins, each verified against the live GitHub API and still true in AutoPkg 3.0.0:

1. **It cannot do a version-only lookup.** `select_asset()` skips any release that carries no assets, and hook repos publish source-only releases: `homebysix/pre-commit-macadmin`, `astral-sh/ruff-pre-commit` and `antonbabenko/pre-commit-terraform` have no assets on any release. Asked for one, the processor walks the entire release history and then raises `No releases found for repo ... on page 3`. A pin audit needs a version and no file, which is why `asset_regex` is optional here and `url` stays unset without it.
2. **It has no `/tags` fallback.** `pre-commit/mirrors-mypy`, `shellcheck-py/shellcheck-py` and `DavidAnson/markdownlint-cli2` publish tags and no Releases, and the core processor fails with `curl: (56) ... 404`. Those pins need checking as much as any other.
3. **It trusts GitHub's `prerelease` flag alone.** `pycqa/isort` published `9.0.0b5` with the flag set to *false*, and that release does carry assets, so the core processor with `sort_by_highest_tag_names` set selects the beta and reports `9.0.0b5`. Here, tag shape is checked alongside the flag, catching both `v1.0.0-rc1` and the separator-less `9.0.0b5` without mistaking variant suffixes such as `-alpine` or `-arm64` for prereleases.

### If these land upstream, delete code here

`GitHubLatestStableProvider` exists to work around the three gaps above, not to be a permanent fork of core behavior. The intent is to send them upstream and remove the local version if they are accepted:

| Local behavior | Core change that retires it |
| --- | --- |
| optional `asset_regex`, with `url` unset without it | make asset selection optional, so a release with no assets can still yield a version |
| `/tags` fallback | an `allow_tags_fallback` input on the core processor |
| tag-shape prerelease test | check tag shape alongside the `prerelease` flag |

If all three land, `GitHubLatestStableProvider` becomes a thin shim over the core processor and should be deleted. `PreCommitPinAuditor` carries its own copy of the same tag logic and would lose it too.

`Rsync` here is a copy of `com.github.nmcspadden.shared/Rsync` from autopkg/nmcspadden-recipes, listed on AutoPkg's Noteworthy Processors page. Upstream's copy raises `NameError` on AutoPkg 3's Python, because it tests `isinstance(rsync_args, basestring)`, and it treats any stderr output as failure while ignoring rsync's exit status. This copy refuses `rsync_arguments` that are not a list (a `-k` override passes a string), uses `/usr/bin/rsync` when `rsync_path` is empty, and checks the exit status. `AppleGit.pkg` calls this copy until the fix is merged; then delete it and point the recipe at the nmcspadden identifier.

`TerraformLockAuditor` is not an upstream candidate: the registry protocol is Terraform-specific and belongs in a recipe repo, not in core. It asks the registry rather than GitHub because the registry is what `terraform init` consults; a GitHub tag can name a version the registry never published, which no `init` will install.

### Apple catalog packages

`Apple/` finds packages in Apple's software update catalog: macOS installers, the Command Line Tools component package, and from that, Apple's Git with its keychain credential helper, packaged without the rest of the Command Line Tools (`AppleGit`), Safari for older macOS lines, Pro Video Formats, and Final Cut Pro and Motion content. It also downloads simulator runtimes and IPSWs from Apple's other feeds. `Apple/README.md` covers the catalog, the processor's control flow and its origin in macadmins/sofa, and each recipe.

### OpenVox agent

`OpenVox/` downloads, imports into Munki or installs the OpenVox agent, the community fork of Puppet, and replaces the deprecated `Puppetlabs/PuppetEnterpriseAgent` recipes. [OpenVox/README.md](OpenVox/README.md) covers the inputs, each recipe's control flow and what was tested.

### The two audit recipes

`TerraformLockAudit.audit` and `PreCommitPinAudit.audit` download nothing and install nothing. Their output is a JSON report, written by default into each recipe's own AutoPkg cache directory.

The split exists so that whatever consumes the answer does not need the network or a token. These recipes use both, on whatever schedule you run them; whatever reads the report, such as a status light, a dashboard or a pre-commit hook, reads a local file and uses neither.

Both search `~/Documents/GitHub` by default, which is where GitHub Desktop clones repositories. To search elsewhere, set `LOCK_SEARCH_ROOTS` or `CONFIG_SEARCH_ROOTS` in an override.

Control flow, the same for both:

1. Walk each root in `LOCK_SEARCH_ROOTS` / `CONFIG_SEARCH_ROOTS` to `MAX_DEPTH` levels, skipping `.git`, `node_modules`, `.terraform`, caches and vendored trees. Both accept a comma-separated string rather than an array, because AutoPkg substitutes `%VARIABLES%` only inside strings: an array in `Input` could not be overridden, and `autopkg run -k` could not set one at all.
2. Parse each file. The lock file is machine-generated, so three regexes (provider block, version line, constraints line) read it without an HCL parser; configs go through PyYAML, which AutoPkg's Python ships.
3. Resolve each distinct upstream **once**, however many files pin it. 22 configs sharing 9 hook repos is 9 lookups, which is what keeps a fleet-wide audit inside an hourly rate limit.
4. Classify every pin, write the report, and set output variables including a one-line summary.

Statuses are deliberately more than two, because the remediation differs per status and a report that collapses them is one nobody can act on.

| Status | Terraform | Pre-commit | What closes it |
| --- | --- | --- | --- |
| `current` | yes | yes | nothing |
| `stale` | yes | yes | a bump inside the line the constraint already permits |
| `constrained` | yes | — | edit the constraint; the line has something newer, but the lock's `constraints` forbid it (the constraints recorded at the lock's last `terraform init`) |
| `major_behind` | yes | — | a migration: edit the constraint, read a changelog |
| `ahead` | yes | yes | usually nothing; a fork, a yank, or a typo to check |
| `frozen_sha` | — | yes | `autoupdate --freeze`, since a SHA cannot be version-compared |
| `local` | — | yes | nothing; an inline hook has no upstream |
| `unchecked_host` | yes | yes | nothing; a private registry publishes no public latest (pre-commit: any repo not on github.com, whose HTTPS, `ssh://` (port 22 named or not, and port 443 through `ssh.github.com`) and `git@github.com:` URLs are all looked up) |
| `ignored` | yes | yes | nothing; you named it in `IGNORE_*` |
| `malformed_source` | yes | — | fix the source address in the lock |
| `unparsable_pin` | yes | — | fix the provider block; it has no `version =` line |
| `no_stable_release` | yes | — | nothing yet; upstream has published only prereleases |
| `error` | yes | yes | retry, or read the recorded lookup failure; a Terraform pin whose `constraints` cannot be read is also `error`, with the reason, and counts in `terraform_constraint_errors` rather than `terraform_lookup_errors` |

**A Terraform pin is `stale` only when its lock's `constraints` permit the newer version.** The auditor reads each lock's `constraints` string by Terraform's rules: comma-separated terms that must all hold, `=`, `!=`, `>`, `>=`, `<`, `<=` and `~>`, a bare version meaning `=`, and an empty string permitting everything. `~>` lets only its right-most segment grow, so `~> 5.0` allows 5.x from 5.0 and `~> 5.0.1` allows 5.0.x from 5.0.1. A prerelease candidate matches only a `=` term naming it exactly; a stable candidate compares against a prerelease bound normally, so `5.1.0` passes `!= 5.1.0-beta1` and `> 5.1.0-beta1`. The highest permitted version in the pin's line decides `stale`; a newer version in the line that only an edited constraint would allow, such as `5.100.0` under `= 5.0.0`, is `constrained`. The lock holds the constraints from its last `terraform init`, not the current configuration's: if the configuration was edited since, for example from `= 3.6.0` to `~> 3.6`, `terraform init -upgrade` can take a bump the auditor still calls `constrained` until the lock is written again.

**What counts as a "line" is a string prefix, not parsed semver**, and two conventions get different answers. A CalVer provider reports a new line every calendar year. A version with no dot in it has no line at all and so can never be `major_behind`. `0.x` needs special handling: semver reserves breaking changes for the major *except* below 1.0, where the minor carries them, so `major_line_prefix` treats a `0.x` pin's line as `0.x`, and `0.9.0 → 0.10.0` is `major_behind` rather than a routine bump. A `0.0.x` pin has no line at all, because `0.0.x` promises nothing between releases, so every newer release is `major_behind`.

The four statuses that mean "cannot be compared" are kept apart on purpose. Only `unchecked_host` is an absence of information about a real pin; `malformed_source` and `unparsable_pin` are defects in the input, and `no_stable_release` is a fact about upstream.

`FAIL_ON_STALE` defaults to false so an audit reports without interrupting a chain. `major_behind` and `constrained` never raise, even when it is true.

Leaving `REPORT_PATH` empty means the recipe's own cache directory. Do not put the cache-dir variable in `Input`: `Input` values are substituted before that key exists, so it would resolve to a literal directory of that name. The processors reject a `report_path` still containing a `%` for exactly that reason.

The report is replaced whole or not at all. Each auditor writes a temporary file beside the destination and renames it over the old report, so a program reading it on its own schedule sees the previous report or the new one, never part of either. The file is mode `0644`, because it holds nothing secret and exists to be read by other programs.

### Pre-commit hook `.version` recipes

`PreCommit/` also holds five `.version` recipes. Each resolves one hook repo's newest stable tag with `GitHubLatestStableProvider` and stops: no download, no package, no report. The output is `%tag%`, which is exactly what a `rev:` pins, plus `%version%` with the prefix removed.

| Recipe | Repo | Resolved through |
| --- | --- | --- |
| `RuffPreCommit.version` | `astral-sh/ruff-pre-commit` | Releases |
| `PreCommitHooks.version` | `pre-commit/pre-commit-hooks` | Releases |
| `MirrorsMypy.version` | `pre-commit/mirrors-mypy` | tags |
| `ShellcheckPy.version` | `shellcheck-py/shellcheck-py` | tags |
| `BlackPreCommitMirror.version` | `psf/black-pre-commit-mirror` | tags |

Three of the five publish **no Releases at all**, which is why the tags fallback exists and why `GitHubReleasesInfoProvider` cannot answer for them. Two carry tag shapes worth testing against: `shellcheck-py` publishes rebuild tags such as `v0.11.0.1-1`, whose `-1` suffix must not read as a prerelease, with a version four components deep; `black-pre-commit-mirror` tags without a leading `v`, such as `26.5.1`.

Use these to check one dependency. Use `PreCommitPinAudit.audit` to check every pin under your roots at once.

### Error handling and exit codes

Inside an AutoPkg run, every processor here signals failure the way AutoPkg understands: `ProcessorError`, which stops the run at the processor that raised it. No processor here sets an exit code during a normal `autopkg run`, and there are no Slack notifications; the run's own output is the record.

Among the processors, exit codes exist only for the two auditors, which are the only processors worth running standalone; every other processor exits 10 on any `ProcessorError` when run standalone. `Apple/README.md` has the failure map for the `Apple/` recipes. The auditors' codes are numbered in the order the control flow can first encounter them, and are identical between `PreCommitPinAuditor` and `TerraformLockAuditor`:

| Code | Condition |
| --- | --- |
| 1 | an argument could not be parsed: not `key=value`, a count that is not a whole number, or `max_depth` below 0 or `releases_per_page` below 1 |
| 2 | nothing to audit: no config or lock file under the roots, or an explicitly named one does not exist |
| 3 | the report could not be written, including a `report_path` that still holds a `%VARIABLE%` |
| 4 | stale pins found while `FAIL_ON_STALE` is set; the report is written first |

Any other `ProcessorError` exits 10, AutoPkg's own code for a failed standalone processor. Upstream lookups have no code because they never stop a run. Each auditor's `__main__` runs `execute_shell`'s steps itself rather than calling it, because `execute_shell` catches `ProcessorError` and exits 10 before any mapping could see the error.

To run a processor standalone, pass inputs as `key=value` arguments. `execute_shell` does not read environment variables, so `github_repo` set in the environment does nothing and the run fails with `requires github_repo`. AutoPkg's Python needs `PYTHONPATH` to find `autopkglib`:

```sh
PYTHONPATH=/Library/AutoPkg /usr/local/autopkg/python SharedProcessors/GitHubLatestStableProvider.py github_repo=pre-commit/mirrors-mypy
```

It prints the output plist to stdout. `GitHubLatestStableProvider` uses AutoPkg's `execute_shell` unchanged, so it exits 0 on success and 10 on any `ProcessorError`. Progress messages from `self.output()` print only at verbosity 1 or above; pass `verbose=1` to see them, or read the output plist.

Conditions that deliberately do **not** stop a run:

- One repo or provider whose lookup fails is recorded as `error` on that entry; the audit finishes and reports the rest. A single rate-limited call should not discard 100 good answers.
- A provider on a private registry host is `unchecked_host`. The public registry has no opinion about it, and an absence of information is not a stale pin. A malformed source address, a version-less provider block and a provider with no stable release ever published each get their own status, and none of them stop the run either.
- A pin `ahead` of everything published does not stop the run. It is normally a fork or a republish, and it is reported rather than treated as failure. When the pin and the newest tag carry the same version, they are ordered as the newest tag was chosen: a prerelease (a tag matching the prerelease pattern, such as `-rc.9`) is below a release, and then the text after the version is compared as a version, so a rebuild suffix (`-1`, `.post1`) is above the bare release; `v1.0.0` is `ahead` of `v1.0.0-rc.1`, `v0.11.0.1-2` is `ahead` of `v0.11.0.1-1`, and `v0.11.0.1` is `stale` against `v0.11.0.1-1`. Equal suffixes in different tags are `stale`.
- `major_behind` never stops the run, even under `FAIL_ON_STALE`. A major upgrade is a migration to schedule, not a failure to stop for.
- `constrained` never stops the run, even under `FAIL_ON_STALE`. The constraint recorded in the lock forbids the bump, so the fix is a deliberate constraint edit (or, if the configuration already changed, a `terraform init -upgrade` that rewrites the lock).
- A config that will not parse, or that pre-commit itself would refuse (top level not a mapping, `repos` missing or not a list), is recorded with its parse error and skipped. A `repos` entry that is not a mapping or has no `repo` is named in the config's parse error (`repos entry 4 is not a mapping`), and the config's other entries are still audited. A repo URL's `user:password@` is removed before the URL is classified or written to the report.

`TerraformLockAuditor` first reads `https://<registry_host>/.well-known/terraform.json`, once per run, for the `providers.v1` base, as `terraform init` does: `/v1/providers/` on registry.terraform.io and registry.opentofu.org, `/api/registry/v1/providers/` on Terraform Enterprise and HCP Terraform. It then reads `<base><namespace>/<name>/versions` for each provider. When discovery fails, every looked-up provider gets that failure as its `error`, and discovery is not retried.

`URLGetter`'s curl carries no `--fail`, so an HTTP 404 arrives as a successful call whose body is an error object. `TerraformLockAuditor` checks for a registry `errors` key explicitly; without that, a missing provider reads as a successful response that merely lists no versions.

`GitHubSession` can report a status of `None`. `_call_api_once` records a status only when curl reported one other than `000`, so a network-level failure gives `None` rather than a number. Both GitHub-backed processors treat anything but `200`, or `404` where an empty answer is valid, as a failure, so `None` is handled. `call_api` also retries a failed GET without the token after a `401`, which keeps a run going on an expired token but drops it to GitHub's limit of 60 unauthenticated requests per hour; the only sign is a warning in the run's output.

### Tests

`tests/` is a standard-library `unittest` suite for every processor and script. `run-tests.sh` runs it with AutoPkg's own Python and autopkglib, so each processor is tested by the interpreter and library that run it in a real `autopkg run`. The only package it adds is coverage.py. autopkglib is imported unchanged: the tests check what the processors here produce, never core AutoPkg's code.

The suite runs in a venv built from AutoPkg's Python framework, with `--system-site-packages` so autopkglib's own dependencies resolve. Create it once, from the repo root:

```sh
/Library/AutoPkg/Python3/Python.framework/Versions/3.11/bin/python3.11 -m venv --clear --system-site-packages ~/Documents/apkgvenv
```

```sh
~/Documents/apkgvenv/bin/python -m pip install -r dev-requirements.txt
```

Build it from the framework's `bin/python3.11`, not from the `/usr/local/autopkg/python` symlink. A venv built through the symlink records `/usr/local/autopkg` as its home, cannot find `lib-dynload`, and fails on its first C extension, so `ensurepip` exits 1 for want of `_posixsubprocess`.

Then run `./run-tests.sh`. Extra arguments go to `unittest discover`, for example `./run-tests.sh -k safari -v` (`-k` is case-sensitive), and run the tests in one process. Control flow:

1. Check that AutoPkg's Python (`AUTOPKG_PYTHON`, default `/usr/local/autopkg/python`) and autopkglib (`AUTOPKGLIB_DIR`, default `/Library/AutoPkg`) exist.
2. Check that the venv (`AUTOPKG_VENV`, default `~/Documents/apkgvenv`) exists and imports coverage. If not, print the two commands above, with the framework path worked out from AutoPkg's Python.
3. Check that the venv runs the same Python version as AutoPkg. An AutoPkg upgrade that replaces its Python framework changes AutoPkg's version and leaves the venv behind. If they differ, print the command that recreates the venv.
4. Print a UTC start time, delete earlier coverage data, and set `PYTHONPATH` to autopkglib's folder. With no arguments, list every test class the way `unittest discover` finds them, and run each class as its own `coverage run -m unittest <class>` process, `TEST_JOBS` at a time (default: the number of CPUs), each writing its own coverage file. Discovery's own stdout goes to stderr, so a module that prints on import, as AutoPkg 3.0.0's `MunkiSetDefaultCatalog` does where pyobjc is missing, cannot add a bogus class name, and a module that fails to import stops the run with exit 5 and its import error. Print the total tests and expected failures, and the output of any class that failed. A class counts as failed when its process exits nonzero or its log has no `Ran` line, and each is printed once. A class whose `coverage` process is killed is recorded by the worker's `|| echo`, and later classes still run. When a worker's own shell is killed or cannot start, `xargs` exits nonzero and starts no more classes; those classes have no `Ran` line, so they are printed as failed, "(never started)", and the run exits 5. While the classes run, with a terminal attached and `CI` unset, a line written straight to the terminal counts finished classes once a second and estimates the time left from the pace so far, then clears itself; pre-commit shows a hook's own output only after the hook ends, so this is the only progress a commit shows. On 2026-12-29 this took the suite from 152 s to 24 s on a 12-core Mac. With arguments, run `coverage run -m unittest discover --start-directory tests --top-level-directory .` with them, in one process, and exit 5 when it fails or runs no test, as a mistyped `-k` filter does: unittest on Python 3.11 exits 0 for that.
5. Combine the coverage data, which includes processors that tests run as programs, because `.coveragerc` sets `patch = subprocess`. Print the report with missing lines and branches, then a UTC end time.

| Code | Condition |
| --- | --- |
| 1 | AutoPkg's Python or autopkglib is missing |
| 2 | the venv is missing or has no coverage.py |
| 3 | the venv's Python version differs from AutoPkg's |
| 4 | `mktemp` could not create the run's temporary log file or folder, for example because `TMPDIR` names a missing folder, or a filtered run could not write its log |
| 5 | a test failed or raised an error, or a filtered run matched no test, so no coverage report is printed |
| 6 | coverage.py could not produce its report, for example because no data was recorded |

How the tests work:

- `tests/support.py` loads each processor with `importlib.util.spec_from_file_location`, as AutoPkg does, so a processor that imports a sibling file fails in its test as it would in a run. Tests call `process()`, which applies input defaults and required-input checks as a recipe step does.
- HTTP goes through each processor's real `URLGetter` and `GitHubSession` code. The tests set `CURL_PATH` to a shim that runs `tests/fake_curl.py` with `python -I -S`, which answers each URL from a fixture, answers any other URL with a 404, and logs every request. `-I -S` skips site-packages, so coverage.py, which `.coveragerc` starts in every Python subprocess, is not started in each fake request: on 2026-12-29 that cut the Apple software update catalog tests from 90 s to 37 s. It also follows curl on the options the Apple processors use: `If-Modified-Since` and `If-None-Match` headers, with a route's `last_modified` answering a request that is not older with 304 and an ETag never causing one, as at swscan.apple.com; `--dump-header`, `--write-out %{http_code}` and `--speed-time`, which it logs; and `--compressed`, which decodes a body sent with `Content-Encoding: x-gzip`. Tests check which URLs a processor requested as well as its outputs. No test uses the network.
- `GitHubSession` reads the `GITHUB_TOKEN` preference or `~/.autopkg_gh_token` when it is created, so every test that creates one patches `autopkglib.github.get_github_token` to return nothing, and no test reads a real credential.
- `run_standalone` runs a processor file as a program, so the auditors' exit codes in the table above are tested end to end. It runs from the repo root, because `.coveragerc`'s source folders are relative and a subprocess started elsewhere is not measured. Tests pass every path argument, `report_path` included, so nothing is written into the repo, and `block_token=True` for any processor that calls the GitHub API. Tests read the plist such a run prints with `standalone_plist`, which first removes a warning core AutoPkg prints to stdout where pyobjc is missing, as on Linux: `autopkglib/MunkiSetDefaultCatalog.py` reports its failed `Foundation` import with `log()`, where its sibling processors use `log_err()`.
- External binaries are stand-ins from `write_stub_binary`, which log their arguments and print canned output. A processor that hardcodes a path, such as `/usr/local/bin/santactl`, gets its `subprocess` calls sent to the stand-in by `redirect_hardcoded_binary`, and `patch_dmg_mounts` replaces DmgMounter's mount and unmount, so no test runs those tools or mounts a disk image. `Rsync`'s tests run the real `/usr/bin/rsync`. On macOS the product builder's tests run the real `pkgbuild`, `productbuild` and `pkgutil`. Elsewhere its components are placeholder files, and the 3 tests that need those tools are skipped, so CI on Linux runs the 3 that stop before the signature check. The Apple software update builder and pkg recipe tests are the exception: they run Apple's own `pkgbuild`, `productbuild` and `pkgutil`, so they are skipped off macOS, including in the Ubuntu CI jobs.
- Each processor's tests are in `tests/test_<processor_snake_case>.py` and its fixtures in `tests/fixtures/<processor_snake_case>/`. Fixtures are trimmed copies of real responses, such as 25 products from Apple's software update catalog and their English `.dist` files, that keep every value a processor reads. Each is under 100 KB, the repo's large-file limit, and uses example.com or corp.example.com for any host that is not a public vendor's.
- A test that exposes a bug in a processor is written for the correct behavior, marked `@unittest.expectedFailure`, and starts with a `# Defect:` comment naming the bug. The fix makes that test pass, which unittest counts as a failure, so the fix removes the decorator.
- `tests/test_expected_failures.py` fails when an expected failure has no `# Defect:` comment or is not listed in its `DECIDED` table with what the defect means for the processor, and when an entry names a test that is gone or no longer marked. S3BucketStuffer, which could never run, sat behind expected failures that nobody had decided on.
- `tests/test_recipe_preflight.py` runs AutoPkg's own preflight, `AutoPackager.verify`, on every recipe git tracks, as `autopkg run` does before its first step: each `ParentRecipe` resolves, each processor loads, and each required argument is set. It does not check that a `%variable%` is ever set. Recipes whose parent or shared processor is in n8felton-recipes or dataJAR-recipes are checked with those repos on the search path: `PREFLIGHT_RECIPE_REPOS` (folders joined with `:`), which CI sets to checkouts pinned by SHA, or else `~/Library/AutoPkg/RecipeRepos`. Without them those recipes are skipped on a Mac and fail in CI.
- `scripts/dead_code.py`, a port of downtimer's checker, fails on Python that nothing runs, or that only its tests run. It reads the source and runs none of it: a program is a processor (AutoPkg loads the class named like the file and reads `main`, `input_variables`, `output_variables` and `description`), a script, or an auditor run standalone, and everything those reach is live. A name kept on purpose goes in its `KEPT` table with the reason. It runs as the `dead-code` pre-commit hook over the whole tree, and `tests/test_dead_code.py` runs it on this repo.

Coverage is reported, never enforced. `.coveragerc` sets no `fail_under`, so a contribution is never failed for missing tests or lower coverage. CI turns it into a warning on each changed line no test runs, and the badge at the top of this README.

The repo's `processor-tests` pre-commit hook runs `run-tests.sh` when a commit changes any `.py` or `.recipe` file, anything under `tests/`, `run-tests.sh`, `.coveragerc` or `dev-requirements.txt`, and fails the commit on any exit code above. pre-commit sets aside unstaged edits to tracked files first, so the tests see the commit's version of each file. pre-commit.ci skips the hook, because it runs on Linux with no AutoPkg. To commit without the test setup, set `SKIP=processor-tests`.

The other pre-commit hooks, in `.pre-commit-config.yaml` order: homebysix's recipe and plist checks; pre-commit-hooks' file checks, with `end-of-file-fixer` and `trailing-whitespace` skipping `tests/fixtures/`, whose files are vendors' bytes as served; ruff check and format (`ruff.toml`); flake8 with bugbear (`.flake8`); markdownlint-cli2 (`.markdownlint-cli2.yaml`) on the installed Node; mypy and ty from the active venv; the duplicated-constants and dead-code checks. The linters use the same versions as the maintainer's other repos, so one `~/.cache/pre-commit` serves them all. pre-commit.ci runs every hook on every push and pull request except those that need a local tool: markdownlint-cli2, mypy, ty and `processor-tests`.

`.github/workflows/tests.yml` runs the suite on `ubuntu-latest` on every push to master and every pull request, under Python 3.11, which AutoPkg 3.0.0 bundles, and 3.12, which its release notes plan for 3.1.0. Linux works because autopkglib imports without pyobjc, and core AutoPkg runs its own tests on Ubuntu as well as macOS. The workflow checks out AutoPkg 3.0.0's source for autopkglib, installs the requirements file core AutoPkg's own CI uses, `.github/workflows/requirements.txt`, which installs pyobjc only on macOS, and `dev-requirements.txt` into a venv, and runs `run-tests.sh` with the three variables pointed at them. Then, in the 3.11 job only:

- On a pull request, it writes `coverage.json` and runs `scripts/coverage_signals.py annotate HEAD^1`. A pull request run checks out a merge commit whose first parent is the branch it merges into, so the diff is exactly the pull request's change. The warnings show on the changed lines in the pull request's diff and in the run's annotations. They need no write access, so they also work for pull requests from forks.
- On a push to master, it writes `coverage.svg` with `scripts/coverage_signals.py badge` and uploads it. The `badge` job then replaces the `badges` branch with one commit holding that file, which the badge at the top of this README shows. It is the only job with `contents: write`, and it runs no code from the repo. A newer push cancels a badge job that is still running, so the branch shows the latest master.

Every action is pinned to a commit SHA, and neither checkout keeps its token in `.git/config`.

`scripts/coverage_signals.py` needs only the standard library and the `coverage.json` that `coverage json` writes. Control flow:

1. Check that the arguments are `badge OUTPUT_SVG` or `annotate BASE_REF`.
2. Print a UTC start time and read `coverage.json` from the current folder.
3. For `badge`, round the total percentage, color it green from 90%, yellow from 75% and red below that, and write the SVG.
4. For `annotate`, run `git diff --unified=0 BASE_REF -- '*.py'` and collect each file's added and changed line numbers. For each file coverage measured, keep the changed lines no test ran, merge consecutive ones into ranges, and print a `::warning` workflow command for each of the first 10 ranges, which is the most GitHub shows for one step. Then print a `::notice` that says how many of the changed executable lines the tests ran, and how many ranges were not marked. Changed lines that coverage does not measure, such as tests, recipes and comments, are not counted.
5. Print a UTC end time.

| Code | Condition |
| --- | --- |
| 1 | the arguments are not `badge OUTPUT_SVG` or `annotate BASE_REF` |
| 2 | `coverage.json` is missing or is not JSON |
| 3 | `git diff` failed, for example because BASE_REF does not exist, or git could not run |

## FAQ

### Why does Microsoft have an update available, but your recipe (doesn't see it yet|fails)?

Sorry, but Microsoft is often faster to provide direct download links than to fix or update the products feed(s). So far, we've had

1. improperly signed packages,
2. no signature at all,
3. broken xml in the feed,
4. xml that points to a valid URL... which 404's,
5. days which turn into weeks which turn into months where they don't update the feed at all.

We usually just have to wait. You can help confirm this symptom by doing the following:

1. Visiting the update feed URL (it's in the URLProvider processor, e.g. [for Lync](http://www.microsoft.com/mac/autoupdate/0409UCCP14.xml))
2. If it's still showing the old URL, we just have to wait, but if you're going above and beyond you can continue:
3. Download the new version and install (or unpack the payload from the pkg if you're savvy)
4. Run 'Check for Updates' from the Help menu while doing a packet capture with a tool like [CharlesProxy](http://www.charlesproxy.com)
5. If there's a new update feed, then yes, my recipe is indeed behind the times and needs updating.
   - If not... let's enjoy the wait together!
