#!/bin/bash
# Runs every test under tests/ with coverage, using AutoPkg's own Python and autopkglib, so the
# processors are tested by the interpreter and library that run them in a real autopkg run.
#
# AUTOPKG_VENV is a venv built from the framework interpreter behind AUTOPKG_PYTHON, with
# --system-site-packages so autopkglib's own dependencies resolve, plus dev-requirements.txt.
# CI sets all three variables to its own Python and an AutoPkg source checkout. Extra arguments
# go to `unittest discover`, e.g. `-k Catalog` or `-v`.
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AUTOPKG_PYTHON="${AUTOPKG_PYTHON:-/usr/local/autopkg/python}"
AUTOPKGLIB_DIR="${AUTOPKGLIB_DIR:-/Library/AutoPkg}"
VENV_DIR="${AUTOPKG_VENV:-${HOME}/Documents/apkgvenv}"
VENV_PYTHON="${VENV_DIR}/bin/python"

if [ ! -x "${AUTOPKG_PYTHON}" ] || [ ! -f "${AUTOPKGLIB_DIR}/autopkglib/__init__.py" ]; then
    echo "AutoPkg's Python (${AUTOPKG_PYTHON}) or autopkglib (${AUTOPKGLIB_DIR}) is missing." >&2
    exit 1
fi

# The framework's own bin/pythonX.Y: a venv built through the /usr/local/autopkg/python symlink
# records that folder as home, cannot find lib-dynload, and fails on its first C extension.
FRAMEWORK_PYTHON="$("${AUTOPKG_PYTHON}" -c \
    'import sys; print(f"{sys.base_prefix}/bin/python{sys.version_info[0]}.{sys.version_info[1]}")')"
if [ ! -x "${VENV_PYTHON}" ] || ! "${VENV_PYTHON}" -c "import coverage" 2>/dev/null; then
    echo "No coverage in ${VENV_DIR}. Create it from the repo root with:" >&2
    echo "  ${FRAMEWORK_PYTHON} -m venv --clear --system-site-packages ${VENV_DIR}" >&2
    echo "  ${VENV_PYTHON} -m pip install -r dev-requirements.txt" >&2
    exit 2
fi

# AutoPkg replacing its Python framework leaves the venv on the old version, or broken.
AUTOPKG_VERSION="$("${AUTOPKG_PYTHON}" -c 'import platform; print(platform.python_version())')"
VENV_VERSION="$("${VENV_PYTHON}" -c 'import platform; print(platform.python_version())')"
if [ "${AUTOPKG_VERSION}" != "${VENV_VERSION}" ]; then
    echo "${VENV_DIR} runs Python ${VENV_VERSION}; AutoPkg runs ${AUTOPKG_VERSION}. Recreate it:" >&2
    echo "  ${FRAMEWORK_PYTHON} -m venv --clear --system-site-packages ${VENV_DIR}" >&2
    exit 3
fi

cd "${REPO_ROOT}" || exit 1
export PYTHONPATH="${AUTOPKGLIB_DIR}"
echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) start: Python ${VENV_VERSION}, autopkglib in ${AUTOPKGLIB_DIR}"
rm -f .coverage .coverage.*
if [ "$#" -gt 0 ]; then
    # unittest on Python 3.11 exits 0 when a filter matches nothing, so the run is checked for it.
    FILTERED_LOG="$(mktemp)" || exit 4
    trap 'rm -f "${FILTERED_LOG}"' EXIT
    "${VENV_PYTHON}" -m coverage run -m unittest discover \
        --start-directory tests --top-level-directory . "$@" 2>&1 | tee "${FILTERED_LOG}"
    PIPE_STATUSES=("${PIPESTATUS[@]}")
    # tee failing to write the log would leave nothing for the 'Ran 0 tests' check below.
    [ "${PIPE_STATUSES[1]}" -eq 0 ] || exit 4
    [ "${PIPE_STATUSES[0]}" -eq 0 ] || exit 5
    if grep -q '^Ran 0 tests' "${FILTERED_LOG}"; then
        echo "No test matched: $*" >&2
        exit 5
    fi
else
    # With no arguments, each test class runs in its own process, TEST_JOBS at a time, each
    # writing its own coverage file (.coveragerc sets parallel). A class's output is printed only
    # when it fails.
    LOG_DIR="$(mktemp -d)" || exit 4
    PROGRESS_PID=""
    trap '[ -z "${PROGRESS_PID}" ] || kill "${PROGRESS_PID}" 2>/dev/null; rm -rf "${LOG_DIR}"' EXIT
    TEST_JOBS="${TEST_JOBS:-$(getconf _NPROCESSORS_ONLN)}"
    "${VENV_PYTHON}" -c '
import contextlib, sys, unittest
def walk(suite):
    for test in suite:
        yield from walk(test) if isinstance(test, unittest.TestSuite) else [test]
# Imports print to stdout during discovery (AutoPkg 3.0.0 warns there where pyobjc is missing,
# as on Linux), so only the class names go to stdout.
with contextlib.redirect_stdout(sys.stderr):
    suite = unittest.defaultTestLoader.discover("tests", top_level_dir=".")
# A module that fails to import would otherwise run as a class named after the module, whose log
# shows an AttributeError rather than the import error.
if unittest.defaultTestLoader.errors:
    sys.exit("\n".join(unittest.defaultTestLoader.errors))
# Every test class, by dotted name, found the way unittest discover finds tests.
classes = {test.id().rsplit(".", 1)[0] for test in walk(suite)}
print("\n".join(sorted(classes)))' >"${LOG_DIR}/classes" || exit 5
    export VENV_PYTHON LOG_DIR
    # xargs exits nonzero, and may stop starting classes, when a worker is killed or cannot start,
    # which leaves no "failed" line; the "Ran" check below then names every class that did not run.
    XARGS_STATUS=0
    # pre-commit shows a hook's output only after it ends, so with a terminal attached, and not
    # in CI, a line on the terminal itself counts finished classes once a second and estimates
    # the time left from the pace so far.
    if [ -z "${CI:-}" ] && { : >/dev/tty; } 2>/dev/null; then
        (
            total="$(wc -l <"${LOG_DIR}/classes")"
            start="$(date +%s)"
            while :; do
                finished="$(cat "${LOG_DIR}/done" 2>/dev/null | wc -l)"
                elapsed=$(($(date +%s) - start))
                left="estimating"
                [ "${finished}" -eq 0 ] \
                    || left="about $((elapsed * (total - finished) / finished)) s left"
                printf '\r\033[K%d of %d test classes, %d s, %s' \
                    "${finished}" "${total}" "${elapsed}" "${left}" >/dev/tty
                sleep 1
            done
        ) &
        PROGRESS_PID=$!
    fi
    xargs -P "${TEST_JOBS}" -n 1 sh -c '"${VENV_PYTHON}" -m coverage run -m unittest "$1" \
        >"${LOG_DIR}/$1.log" 2>&1 || echo "$1" >>"${LOG_DIR}/failed"
        echo "$1" >>"${LOG_DIR}/done"' sh <"${LOG_DIR}/classes" || XARGS_STATUS=$?
    if [ -n "${PROGRESS_PID}" ]; then
        kill "${PROGRESS_PID}" 2>/dev/null
        wait "${PROGRESS_PID}" 2>/dev/null
        PROGRESS_PID=""
        printf '\r\033[K' >/dev/tty
    fi
    # A class whose log has no "Ran" line never finished, whatever its exit status.
    while read -r test_class; do
        grep -q '^Ran ' "${LOG_DIR}/${test_class}.log" 2>/dev/null \
            || echo "${test_class}" >>"${LOG_DIR}/failed"
    done <"${LOG_DIR}/classes"
    awk '/^Ran /{tests += $2} /expected failures=/{match($0, /expected failures=[0-9]+/);
        expected += substr($0, RSTART + 18, RLENGTH - 18)}
        END {printf "Ran %d tests, %d expected failures\n", tests, expected}' "${LOG_DIR}"/*.log
    echo "$(wc -l <"${LOG_DIR}/classes" | tr -d ' ') test classes, ${TEST_JOBS} at a time"
    if [ -s "${LOG_DIR}/failed" ]; then
        # A class can be listed twice: by its worker and by the "Ran" check.
        sort -u "${LOG_DIR}/failed" | while read -r failed_class; do
            echo "FAILED: ${failed_class}"
            cat "${LOG_DIR}/${failed_class}.log" 2>/dev/null || echo "(never started)"
        done
        exit 5
    fi
    if [ "${XARGS_STATUS}" -ne 0 ]; then
        echo "xargs exited ${XARGS_STATUS}, though every test class finished" >&2
        exit 5
    fi
fi
"${VENV_PYTHON}" -m coverage combine --quiet
"${VENV_PYTHON}" -m coverage report
COVERAGE_STATUS=$?
echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) end"
[ "${COVERAGE_STATUS}" -eq 0 ] || exit 6
