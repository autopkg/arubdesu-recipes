"""The fake curl answers autopkglib's own curl calls the way real curl would, so every processor
test built on it exercises the processor's real URLGetter and GitHubSession code."""

import json
import os
import tempfile
import unittest

# pyright: reportMissingImports=false
import autopkglib.github  # ty: ignore[import-not-found]  # pylint: disable=import-error
from autopkglib import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    ProcessorError,
)
from autopkglib.URLGetter import (  # ty: ignore[import-not-found]  # pylint: disable=import-error
    URLGetter,
)

from tests.support import add_route, block_github_token, requested_urls, start_fake_curl

URL = "https://example.com/file.txt"


class FakeCurlTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = start_fake_curl(self)
        self.getter = URLGetter({"CURL_PATH": self.fake.curl_path, "verbose": 0})

    def test_body_to_stdout_and_to_output_file(self) -> None:
        add_route(self.fake, URL, "hello")
        self.assertEqual(self.getter.download(URL, text=True), "hello")
        with tempfile.TemporaryDirectory() as temp_dir:
            output_path = os.path.join(temp_dir, "out.txt")
            curl_cmd = self.getter.prepare_curl_cmd() + ["--fail", URL, "-o", output_path]
            self.getter.download_with_curl(curl_cmd)
            with open(output_path, encoding="utf-8") as output_file:
                self.assertEqual(output_file.read(), "hello")
        self.assertEqual(requested_urls(self.fake), [URL, URL])

    def test_fail_on_unrouted_url_raises_like_curl(self) -> None:
        curl_cmd = self.getter.prepare_curl_cmd() + ["--fail", URL]
        with self.assertRaisesRegex(ProcessorError, "returned error: 404"):
            self.getter.download_with_curl(curl_cmd)

    def test_network_failure_exit_code(self) -> None:
        add_route(self.fake, URL, exit_code=6)
        with self.assertRaisesRegex(ProcessorError, r"\(6\)"):
            self.getter.download(URL)

    def test_github_session_reads_status_and_json(self) -> None:
        api_url = "https://api.github.com/repos/example/project/releases"
        add_route(self.fake, api_url, json.dumps([{"tag_name": "v1.0.0"}]))
        block_github_token(self)
        session = autopkglib.github.GitHubSession(curl_path=self.fake.curl_path)
        self.assertIsNone(session.token)
        releases, status = session.call_api("/repos/example/project/releases")
        self.assertEqual((releases, status), ([{"tag_name": "v1.0.0"}], 200))


if __name__ == "__main__":
    unittest.main()
