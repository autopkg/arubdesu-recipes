"""Helpers every test module uses: load a processor the way AutoPkg does, run it the way a recipe
step does, and serve its curl requests from fixtures so the processor's real URLGetter code runs
with no network."""

import importlib.util
import json
import os
import plistlib
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Tuple, Union
from unittest import mock

# pyright: reportMissingImports=false
TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
FIXTURES_DIR = TESTS_DIR / "fixtures"
FAKE_CURL_PROGRAM = TESTS_DIR / "fake_curl.py"
# run_standalone's program prefix for processors that create a GitHubSession: the same block as
# block_github_token, then the processor file runs as __main__ with its own path as argv[0].
STANDALONE_WITHOUT_TOKEN = """\
import runpy
import sys

import autopkglib.github


def no_github_token(token_path=None):
    return None


autopkglib.github.get_github_token = no_github_token
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
# autopkglib/MunkiSetDefaultCatalog.py prints this warning with log(), so to stdout, where its
# sibling processors use log_err(). Without pyobjc, as on Linux, every processor run as a program
# then prints it after its output plist, because print() flushes after plistlib's direct write.
CORE_FOUNDATION_WARNING = re.compile(rb"^WARNING: Failed 'from Foundation import .*\n", re.M)


def load_processor(relative_path: str) -> Any:
    """The processor class in relative_path, imported with spec_from_file_location exactly as
    autopkglib's _load_processor_from_file does, so a processor that imports a sibling file fails
    here as it would in a run. AutoPkg names the class for the file."""
    processor_path = REPO_ROOT / relative_path
    spec = importlib.util.spec_from_file_location(processor_path.stem, processor_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {processor_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module, processor_path.stem)


def run_processor(processor_class: Any, env: Dict[str, Any]) -> Dict[str, Any]:
    """process() applies input defaults and enforces required inputs before main(), as in a run."""
    processor = processor_class(dict(env))
    return processor.process()


class FakeCurl(NamedTuple):
    curl_path: str
    routes_path: Path
    log_path: Path
    bodies_dir: Path


def start_fake_curl(test_case: unittest.TestCase) -> FakeCurl:
    """A curl binary to pass as CURL_PATH, removed when test_case finishes. Add answers with
    add_route; read what the processor asked for with requested_urls."""
    temp_dir = Path(tempfile.mkdtemp(prefix="fake-curl-"))
    test_case.addCleanup(shutil.rmtree, temp_dir, ignore_errors=True)
    fake = FakeCurl(
        curl_path=str(temp_dir / "curl"),
        routes_path=temp_dir / "routes.json",
        log_path=temp_dir / "requests.jsonl",
        bodies_dir=temp_dir / "bodies",
    )
    fake.bodies_dir.mkdir()
    fake.routes_path.write_text("{}", encoding="utf-8")
    fake.log_path.touch()
    # A shell shim, because CURL_PATH cannot carry arguments and the program has to run under this
    # interpreter rather than whatever python3 is first in PATH.
    shim = f'#!/bin/sh\nexec "{sys.executable}" -I -S "{FAKE_CURL_PROGRAM}" "$@"\n'
    Path(fake.curl_path).write_text(shim, encoding="utf-8")
    os.chmod(fake.curl_path, stat.S_IRWXU)
    environ_patch = mock.patch.dict(
        os.environ,
        {"FAKE_CURL_ROUTES": str(fake.routes_path), "FAKE_CURL_LOG": str(fake.log_path)},
    )
    environ_patch.start()
    test_case.addCleanup(environ_patch.stop)
    return fake


def add_route(
    fake: FakeCurl,
    url: str,
    body: Union[bytes, str, Path] = b"",
    status: int = 200,
    headers: Optional[Dict[str, str]] = None,
    exit_code: int = 0,
    last_modified: Optional[float] = None,
    write_output: bool = True,
) -> None:
    """Answer url with body, which may be a fixture Path; a nonzero exit_code fails like curl.
    last_modified, seconds since the epoch, is sent as Last-Modified and answers a request whose
    If-Modified-Since is not older with 304. write_output False succeeds without writing -o."""
    routes = json.loads(fake.routes_path.read_text(encoding="utf-8"))
    route: Dict[str, Any] = {
        "status": status,
        "headers": headers or {},
        "exit_code": exit_code,
        "write_output": write_output,
    }
    if last_modified is not None:
        route["last_modified"] = last_modified
    if isinstance(body, Path):
        route["body_path"] = str(body)
    else:
        # Numbered by bodies already written, not by routes: re-routing a URL adds no route, and
        # the next body would overwrite the file an earlier route still reads.
        existing_bodies = list(fake.bodies_dir.iterdir())
        body_path = fake.bodies_dir / f"{len(existing_bodies)}.body"
        body_path.write_bytes(body.encode("utf-8") if isinstance(body, str) else body)
        route["body_path"] = str(body_path)
    routes[url] = route
    fake.routes_path.write_text(json.dumps(routes), encoding="utf-8")


def block_github_token(test_case: unittest.TestCase) -> None:
    """GitHubSession() reads the GITHUB_TOKEN preference or ~/.autopkg_gh_token when created;
    tests never touch a real credential."""
    token_patch = mock.patch("autopkglib.github.get_github_token", return_value=None)
    token_patch.start()
    test_case.addCleanup(token_patch.stop)


def requested_urls(fake: FakeCurl) -> List[str]:
    """Every URL the processor asked for, in order."""
    log_lines = fake.log_path.read_text(encoding="utf-8").splitlines()
    # One JSON object per request.
    return [json.loads(line)["url"] for line in log_lines if line]


def logged_requests(fake: FakeCurl) -> List[Dict[str, Any]]:
    """Every request the processor made, in order: url, method, headers, output, and the
    if_modified_since time and if_none_match ETag a conditional request sent, else None."""
    log_lines = fake.log_path.read_text(encoding="utf-8").splitlines()
    # One JSON object per request.
    return [json.loads(line) for line in log_lines if line]


def run_standalone(
    test_case: unittest.TestCase,
    relative_path: str,
    arguments: List[str],
    stdin_data: Optional[bytes] = None,
    block_token: bool = False,
) -> "subprocess.CompletedProcess[bytes]":
    """Runs relative_path as a program from the repo root, inheriting this process's environment,
    so run-tests.sh's PYTHONPATH and the fake curl's routes carry over. The repo root because
    .coveragerc's source directories are relative, and a subprocess started anywhere else is not
    measured; so pass every path an argument names, report_path included, or a processor writes
    its default into the repo. stdin is empty unless stdin_data is given. block_token is for
    processors that create a GitHubSession, which would otherwise read a real token."""
    program = str(REPO_ROOT / relative_path)
    interpreter = [sys.executable]
    if block_token:
        interpreter = [sys.executable, "-c", STANDALONE_WITHOUT_TOKEN]
    command = [*interpreter, program, *arguments]
    environment = dict(os.environ)
    if stdin_data is None:
        return subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            cwd=REPO_ROOT,
            env=environment,
        )
    return subprocess.run(
        command, input=stdin_data, capture_output=True, check=False, cwd=REPO_ROOT, env=environment
    )


def standalone_plist(completed: "subprocess.CompletedProcess[bytes]") -> Dict[str, Any]:
    """The output plist a processor run as a program printed, minus core's stray warning."""
    plist_bytes = CORE_FOUNDATION_WARNING.sub(b"", completed.stdout)
    return plistlib.loads(plist_bytes)


class StubBinary(NamedTuple):
    path: str
    log_path: Path


def write_stub_binary(
    test_case: unittest.TestCase,
    name: str,
    stdout: str = "",
    stderr: str = "",
    exit_code: int = 0,
    exit_codes_by_first_argument: Optional[Dict[str, int]] = None,
) -> StubBinary:
    """A #!/bin/sh stand-in for an external binary such as cosign, in its own temp dir removed
    when test_case finishes. Each run appends its argv to the log stub_invocations reads, prints
    the canned output and exits exit_code, or the code named for its first argument. It uses only
    builtins and absolute paths, so it still runs when a test empties PATH."""
    stub_dir = Path(tempfile.mkdtemp(prefix=f"stub-{name}-"))
    test_case.addCleanup(shutil.rmtree, stub_dir, ignore_errors=True)
    stub = StubBinary(path=str(stub_dir / name), log_path=stub_dir / "invocations.log")
    stdout_path = stub_dir / "stdout"
    stderr_path = stub_dir / "stderr"
    stdout_path.write_text(stdout, encoding="utf-8")
    stderr_path.write_text(stderr, encoding="utf-8")
    quoted_log = shlex.quote(str(stub.log_path))
    quoted_stdout = shlex.quote(str(stdout_path))
    quoted_stderr = shlex.quote(str(stderr_path))
    first_argument_codes = exit_codes_by_first_argument or {}
    # One shell case arm per first argument, e.g. "s3api) status=255 ;;" for aws s3api.
    case_arms = "".join(
        f"  {shlex.quote(argument)}) status={code} ;;\n"
        for argument, code in first_argument_codes.items()
    )
    script = (
        "#!/bin/sh\n"
        f"printf '%s\\037' \"$@\" >> {quoted_log}\n"
        f"printf '\\n' >> {quoted_log}\n"
        f"/bin/cat {quoted_stdout}\n"
        f"/bin/cat {quoted_stderr} >&2\n"
        f"status={exit_code}\n"
        f'case "$1" in\n{case_arms}esac\n'
        'exit "$status"\n'
    )
    Path(stub.path).write_text(script, encoding="utf-8")
    os.chmod(stub.path, stat.S_IRWXU)
    return stub


def stub_invocations(stub: StubBinary) -> List[List[str]]:
    """The argv of every run of stub, in order, without the program name."""
    if not stub.log_path.exists():
        return []
    log_lines = stub.log_path.read_text(encoding="utf-8").splitlines()
    # Each argument ends in the 0x1f separator, so the last piece of every line is empty.
    return [line.split("\x1f")[:-1] for line in log_lines]


def redirect_hardcoded_binary(
    test_case: unittest.TestCase, processor_class: Any, hardcoded_path: str, stub: StubBinary
) -> None:
    """For a processor that runs a binary at a fixed path with no input to change it, such as
    /usr/local/bin/santactl, replaces subprocess in that processor's module only, so a command
    naming hardcoded_path runs stub instead and the real binary can never run."""
    module_globals = processor_class.main.__globals__
    real_subprocess = module_globals["subprocess"]

    def check_output(command: List[str], *args: Any, **kwargs: Any) -> Any:
        redirected = list(command)
        if redirected and redirected[0] == hardcoded_path:
            redirected[0] = stub.path
        return real_subprocess.check_output(redirected, *args, **kwargs)

    stand_in = types.SimpleNamespace(
        CalledProcessError=real_subprocess.CalledProcessError, check_output=check_output
    )
    globals_patch = mock.patch.dict(module_globals, {"subprocess": stand_in})
    globals_patch.start()
    test_case.addCleanup(globals_patch.stop)


def patch_dmg_mounts(
    test_case: unittest.TestCase, processor_class: Any, mount_points: Dict[str, str]
) -> List[Tuple[str, str]]:
    """Replaces DmgMounter's mount and unmount on processor_class so hdiutil never runs: mounting
    a dmg path in mount_points returns its directory. Both keep core's rules that a dmg mounts
    once and unmounts only while mounted. Returns the ("mount" or "unmount", dmg path) events."""
    # Imported here so this module loads without autopkglib, as the fake curl does.
    from autopkglib import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
        ProcessorError,
    )

    events: List[Tuple[str, str]] = []

    def fake_mount(processor: Any, pathname: str) -> str:
        if pathname in processor.mounts:
            raise ProcessorError(f"{pathname} is already mounted")
        events.append(("mount", pathname))
        processor.mounts[pathname] = mount_points[pathname]
        return mount_points[pathname]

    def fake_unmount(processor: Any, pathname: str) -> None:
        if pathname not in processor.mounts:
            raise ProcessorError(f"{pathname} is not mounted")
        events.append(("unmount", pathname))
        del processor.mounts[pathname]

    mount_patch = mock.patch.object(processor_class, "mount", fake_mount)
    unmount_patch = mock.patch.object(processor_class, "unmount", fake_unmount)
    mount_patch.start()
    unmount_patch.start()
    test_case.addCleanup(mount_patch.stop)
    test_case.addCleanup(unmount_patch.stop)
    return events
