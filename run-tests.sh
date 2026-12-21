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
"${VENV_PYTHON}" -m coverage run -m unittest discover \
    --start-directory tests --top-level-directory . "$@" || exit 4
"${VENV_PYTHON}" -m coverage combine --quiet
"${VENV_PYTHON}" -m coverage report
COVERAGE_STATUS=$?
echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) end"
[ "${COVERAGE_STATUS}" -eq 0 ] || exit 5
