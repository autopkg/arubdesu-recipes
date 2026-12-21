"""S3BucketStuffer with aws replaced by a stub. check() runs a hardcoded /usr/local/bin/aws, so
that path is redirected to the stub inside this processor's module only: the real aws, and any
credentials it would find, can never run. main() raises NameError on its fourth line, so check()
is also called directly to cover the part of the code a run never reaches."""

import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Tuple

# pyright: reportMissingImports=false
from autopkglib import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    ProcessorError,
)

from tests.support import (
    load_processor,
    redirect_hardcoded_binary,
    run_processor,
    run_standalone,
    stub_invocations,
    write_stub_binary,
)

PROCESSOR_PATH = "SharedProcessors/S3BucketStuffer.py"
PROCESSOR_CLASS = load_processor(PROCESSOR_PATH)
AWS = "/usr/local/bin/aws"
BUCKET = "example-bucket"
PACKAGE_NAME = "Example-1.0.pkg"
HEAD_OBJECT_FOUND = '{"ContentLength": 4, "ETag": "\\"0f00\\""}\n'
# aws exits 255 for head-object on an absent key, which check() reads as clear to upload.
ABSENT = {"s3api": 255, "s3": 0}


class S3BucketStufferTests(unittest.TestCase):
    def setUp(self) -> None:
        work_dir = Path(tempfile.mkdtemp(prefix="s3-stuffer-"))
        self.addCleanup(shutil.rmtree, work_dir, ignore_errors=True)
        self.package = work_dir / PACKAGE_NAME
        self.package.write_bytes(b"xar!")

    def stub_aws(self, **stub_options: Any) -> Any:
        """A stub aws that every run of /usr/local/bin/aws from this processor reaches."""
        stub = write_stub_binary(self, "aws", **stub_options)
        redirect_hardcoded_binary(self, PROCESSOR_CLASS, AWS, stub)
        return stub

    def stuff(self, **inputs: Any) -> Dict[str, Any]:
        env = {"bucket": BUCKET, "pathname": str(self.package), "s3pubReadAcl": False, **inputs}
        return run_processor(PROCESSOR_CLASS, env)

    def head_object_argv(self, key: str) -> List[str]:
        return ["s3api", "head-object", "--bucket", BUCKET, "--key", key]

    def test_requires_bucket(self) -> None:
        with self.assertRaisesRegex(ProcessorError, "S3BucketStuffer requires bucket"):
            run_processor(PROCESSOR_CLASS, {"pathname": str(self.package)})

    def test_check_reads_head_object(self) -> None:
        # (case, stub options, check() result)
        cases: List[Tuple[str, Dict[str, Any], bool]] = [
            ("object present", {"stdout": HEAD_OBJECT_FOUND}, False),
            ("object absent", {"exit_code": 255}, True),
        ]
        for case, stub_options, expected in cases:
            with self.subTest(case):
                stub = self.stub_aws(**stub_options)
                processor = PROCESSOR_CLASS({"verbose": 0})
                clear_to_upload = processor.check(BUCKET, PACKAGE_NAME)
                self.assertIs(clear_to_upload, expected)
                invocations = stub_invocations(stub)
                expected_check = self.head_object_argv(PACKAGE_NAME)
                self.assertEqual(invocations, [expected_check])

    def test_check_with_no_answer_raises(self) -> None:
        self.stub_aws()
        processor = PROCESSOR_CLASS({"verbose": 0})
        with self.assertRaisesRegex(ProcessorError, "Some other error occurred during check"):
            processor.check(BUCKET, PACKAGE_NAME)

    @unittest.expectedFailure
    def test_check_failure_other_than_absent_raises(self) -> None:
        # Defect: a head-object exit other than 255 falls out of the except clause and check()
        # returns None, so main skips the upload with no error.
        self.stub_aws(exit_code=254)
        processor = PROCESSOR_CLASS({"verbose": 0})
        with self.assertRaises(ProcessorError):
            processor.check(BUCKET, PACKAGE_NAME)

    @unittest.expectedFailure
    def test_uploads_absent_package(self) -> None:
        # Defect: main reads a bare `pathname` (NameError) instead of self.env["pathname"], and
        # its `aws s3 cp` names only the destination, never the local package.
        stub = self.stub_aws(exit_codes_by_first_argument=ABSENT)
        self.stuff()
        upload_argv = ["s3", "cp", str(self.package), f"s3://{BUCKET}/{PACKAGE_NAME}"]
        invocations = stub_invocations(stub)
        expected_check = self.head_object_argv(PACKAGE_NAME)
        self.assertEqual(invocations, [expected_check, upload_argv])

    @unittest.expectedFailure
    def test_upload_with_public_read_acl(self) -> None:
        # Defect: the NameError above, then the acl flag on an upload that names no source.
        stub = self.stub_aws(exit_codes_by_first_argument=ABSENT)
        self.stuff(s3pubReadAcl=True)
        invocations = stub_invocations(stub)
        self.assertEqual(invocations[-1][-2:], ["--acl", "public-read"])
        self.assertIn(str(self.package), invocations[-1])

    @unittest.expectedFailure
    def test_present_package_is_not_uploaded(self) -> None:
        # Defect: the NameError above stops main before check() runs.
        stub = self.stub_aws(stdout=HEAD_OBJECT_FOUND)
        self.stuff()
        invocations = stub_invocations(stub)
        expected_check = self.head_object_argv(PACKAGE_NAME)
        self.assertEqual(invocations, [expected_check])

    @unittest.expectedFailure
    def test_awscli_input_is_used(self) -> None:
        # Defect: check() always runs /usr/local/bin/aws, and main leaves `aws` unassigned when
        # awscli is set, so the input can only end in UnboundLocalError.
        hardcoded = self.stub_aws(exit_codes_by_first_argument=ABSENT)
        chosen = write_stub_binary(self, "aws", exit_codes_by_first_argument=ABSENT)
        self.stuff(awscli=chosen.path)
        hardcoded_runs = stub_invocations(hardcoded)
        chosen_runs = stub_invocations(chosen)
        self.assertEqual(hardcoded_runs, [])
        self.assertEqual(len(chosen_runs), 2)

    @unittest.expectedFailure
    def test_prefix_used_for_check_and_upload(self) -> None:
        # Defect: check() looks for the bare file name while the upload goes under prefix, so a
        # package already present under the prefix is uploaded again.
        stub = self.stub_aws(exit_codes_by_first_argument=ABSENT)
        self.stuff(prefix="pkgs/")
        invocations = stub_invocations(stub)
        expected_check = self.head_object_argv(f"pkgs/{PACKAGE_NAME}")
        self.assertEqual(invocations[0], expected_check)
        self.assertEqual(invocations[1][-1], f"s3://{BUCKET}/pkgs/{PACKAGE_NAME}")


class S3BucketStufferStandaloneTests(unittest.TestCase):
    @unittest.expectedFailure
    def test_processor_error_exits_10(self) -> None:
        # Defect: the file has no `if __name__ == "__main__"` block, so it exits 0 doing nothing,
        # where README says every processor exits 10 on a ProcessorError run standalone.
        completed = run_standalone(self, PROCESSOR_PATH, ["prefix=pkgs/"])
        self.assertEqual(completed.returncode, 10)


if __name__ == "__main__":
    unittest.main()
