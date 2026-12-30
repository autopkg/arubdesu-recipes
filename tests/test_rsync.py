"""Rsync runs the real /usr/bin/rsync over temp trees; a stub stands in only to produce a warning
on stderr with exit status 0, which a real copy cannot be made to do on demand."""

import contextlib
import io
import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

# pyright: reportMissingImports=false
from autopkglib import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    ProcessorError,
)

from tests.support import (
    load_processor,
    run_processor,
    run_standalone,
    stub_invocations,
    write_stub_binary,
)

PROCESSOR_PATH = "SharedProcessors/Rsync.py"
PROCESSOR_CLASS = load_processor(PROCESSOR_PATH)
# AppleGit.pkg's own rules: git from bin, all of libexec/git-core and share/git-core, Git's man
# pages, nothing else. -m drops directories the rules leave empty.
APPLE_GIT_ARGUMENTS = [
    "-a",
    "-m",
    "--include=/bin/",
    "--include=/bin/git",
    "--include=/bin/git-*",
    "--include=/libexec/",
    "--include=/libexec/git-core/***",
    "--include=/share/",
    "--include=/share/git-core/***",
    "--include=/share/man/",
    "--include=/share/man/man*/",
    "--include=/share/man/man*/git*",
    "--exclude=*",
]
# A slice of the Command Line Tools' usr/, as (relative path, mode).
TOOLCHAIN_FILES = [
    ("bin/git", 0o755),
    ("bin/git-shell", 0o755),
    ("bin/clang", 0o755),
    ("libexec/git-core/git-remote-https", 0o755),
    ("libexec/git-core/mergetools/vimdiff", 0o644),
    ("share/git-core/templates/description", 0o644),
    ("share/man/man1/git.1", 0o644),
    ("share/man/man1/clang.1", 0o644),
    ("lib/libclang.dylib", 0o644),
]


class RsyncTests(unittest.TestCase):
    def setUp(self) -> None:
        work_dir = Path(tempfile.mkdtemp(prefix="rsync-"))
        self.addCleanup(shutil.rmtree, work_dir, ignore_errors=True)
        self.source = work_dir / "usr"
        self.destination = work_dir / "pkgroot"
        for relative_path, mode in TOOLCHAIN_FILES:
            target = self.source / relative_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f"{relative_path}\n", encoding="utf-8")
            os.chmod(target, mode)
        os.symlink("git", self.source / "bin" / "git-receive-pack")

    def copy(self, **inputs: Any) -> Dict[str, Any]:
        env: Dict[str, Any] = {
            "source_path": f"{self.source}/",
            "destination_path": f"{self.destination}/",
            **inputs,
        }
        return run_processor(PROCESSOR_CLASS, env)

    def copied_paths(self) -> List[str]:
        # Every file, link and directory under the destination, relative to it.
        return sorted(
            str(path.relative_to(self.destination)) for path in self.destination.rglob("*")
        )

    def test_apple_git_rules(self) -> None:
        self.copy(rsync_arguments=APPLE_GIT_ARGUMENTS)
        expected = [
            "bin",
            "bin/git",
            "bin/git-receive-pack",
            "bin/git-shell",
            "libexec",
            "libexec/git-core",
            "libexec/git-core/git-remote-https",
            "libexec/git-core/mergetools",
            "libexec/git-core/mergetools/vimdiff",
            "share",
            "share/git-core",
            "share/git-core/templates",
            "share/git-core/templates/description",
            "share/man",
            "share/man/man1",
            "share/man/man1/git.1",
        ]
        copied = self.copied_paths()
        self.assertEqual(copied, expected)
        link = self.destination / "bin" / "git-receive-pack"
        self.assertTrue(link.is_symlink())
        link_target = os.readlink(link)
        self.assertEqual(link_target, "git")
        git_stat = (self.destination / "bin" / "git").stat()
        page_stat = (self.destination / "share" / "man" / "man1" / "git.1").stat()
        self.assertEqual(stat.S_IMODE(git_stat.st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(page_stat.st_mode), 0o644)

    def test_single_file_without_arguments(self) -> None:
        source_file = self.source / "share" / "man" / "man1" / "git.1"
        destination_file = self.destination.parent / "git.1"
        self.copy(source_path=str(source_file), destination_path=str(destination_file))
        copied_text = destination_file.read_text(encoding="utf-8")
        self.assertEqual(copied_text, "share/man/man1/git.1\n")

    def test_string_arguments_rejected(self) -> None:
        for bad_arguments in ("-a", {"-a": True}):
            with self.subTest(bad_arguments=bad_arguments):
                with self.assertRaisesRegex(ProcessorError, "rsync_arguments must be a list"):
                    self.copy(rsync_arguments=bad_arguments)
        self.assertFalse(self.destination.exists())

    def test_empty_rsync_path_uses_the_default(self) -> None:
        # An override with an empty rsync_path should not try to run "".
        self.copy(rsync_path="", rsync_arguments=["-a"])
        self.assertIn("bin/git", self.copied_paths())

    def test_nonzero_exit_raises_with_stderr(self) -> None:
        missing = self.source / "absent"
        with self.assertRaisesRegex(ProcessorError, r"rsync exited \d+: .*absent"):
            self.copy(source_path=str(missing), rsync_arguments=["-a"])

    def test_missing_binary_raises(self) -> None:
        missing_binary = str(self.destination.parent / "no-rsync")
        with self.assertRaisesRegex(ProcessorError, f"Running {missing_binary} failed: "):
            self.copy(rsync_path=missing_binary)

    def test_warning_with_exit_zero_is_not_failure(self) -> None:
        warning = "rsync warning: some files vanished before they could be transferred"
        stub = write_stub_binary(self, "rsync", stdout="sent 10 bytes\n", stderr=f"{warning}\n")
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            self.copy(rsync_path=stub.path, rsync_arguments=["-a", "--delete"], verbose=1)
        printed_text = printed.getvalue()
        self.assertIn(f"Rsync: {warning}", printed_text)
        self.assertIn("Rsync: sent 10 bytes", printed_text)
        invocations = stub_invocations(stub)
        expected_argv = ["-a", "--delete", f"{self.source}/", f"{self.destination}/"]
        self.assertEqual(invocations, [expected_argv])

    def test_required_inputs(self) -> None:
        for missing in ("source_path", "destination_path"):
            with self.subTest(missing=missing):
                env = {"source_path": str(self.source), "destination_path": str(self.destination)}
                del env[missing]
                with self.assertRaisesRegex(ProcessorError, f"Rsync requires {missing}"):
                    run_processor(PROCESSOR_CLASS, env)


class RsyncStandaloneTests(unittest.TestCase):
    """Run standalone it exits 0, or 10 on any ProcessorError."""

    def test_exit_codes(self) -> None:
        work_dir = Path(tempfile.mkdtemp(prefix="rsync-standalone-"))
        self.addCleanup(shutil.rmtree, work_dir, ignore_errors=True)
        source_file = work_dir / "source.txt"
        source_file.write_text("copied\n", encoding="utf-8")
        destination_file = work_dir / "destination.txt"
        arguments = [f"source_path={source_file}", f"destination_path={destination_file}"]
        copied = run_standalone(self, PROCESSOR_PATH, arguments)
        self.assertEqual(copied.returncode, 0, copied.stderr)
        self.assertTrue(destination_file.is_file())
        arguments = [f"source_path={work_dir}/absent", f"destination_path={destination_file}"]
        failed = run_standalone(self, PROCESSOR_PATH, arguments)
        self.assertEqual(failed.returncode, 10)
        self.assertIn(b"rsync exited", failed.stderr)


if __name__ == "__main__":
    unittest.main()
