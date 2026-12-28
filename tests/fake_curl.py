"""A curl stand-in for tests, run through the shim tests/support.py writes for CURL_PATH.

It answers from the JSON routes file named by FAKE_CURL_ROUTES, appends one JSON line per request
to FAKE_CURL_LOG, and exits as curl does: 22 for an HTTP status of 400 or more under --fail, and a
route's own exit code to stand in for a network failure. An unrouted URL answers 404.

Conditional requests follow swscan.apple.com: a route with last_modified answers a request whose
-H If-Modified-Since is not older with 304, and -H If-None-Match, logged, never causes one.
--write-out prints %{http_code} after the body, and --data is logged as the request's body.
With --compressed, a body the route sends with Content-Encoding gzip or x-gzip is written decoded,
as curl does."""

import email.utils
import gzip
import json
import os
import sys
from typing import Any, Dict, List, Optional

# curl options whose value this program ignores; any other argument starting with - is a flag.
VALUE_OPTIONS = {
    "-A",
    "--user-agent",
    "-b",
    "--cookie",
    "-c",
    "--cookie-jar",
    "--cacert",
    "--capath",
    "--connect-timeout",
    "-d",
    "--data",
    "-e",
    "--referer",
    "-m",
    "--max-time",
    "--max-redirs",
    "-r",
    "--range",
    "--retry",
    "-u",
    "--user",
    "-x",
    "--proxy",
}
REASONS = {200: "OK", 304: "Not Modified", 403: "Forbidden", 404: "Not Found", 500: "Server Error"}


def main() -> int:
    request: Dict[str, Any] = {
        "url": "",
        "method": "GET",
        "headers": [],
        "output": "",
        "if_modified_since": None,
        "if_none_match": None,
        "speed_time": None,
        "data": None,
    }
    header_dump, fail, head_only, compressed = "", False, False, False
    write_out = ""
    arguments: List[str] = sys.argv[1:]
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        # Options with a value consume the next argument too.
        following = arguments[index + 1] if index + 1 < len(arguments) else ""
        if argument == "--url":
            request["url"], index = following, index + 1
        elif argument in ("-d", "--data"):
            request["data"], index = following, index + 1
        elif argument == "--speed-time":
            request["speed_time"], index = following, index + 1
        elif argument in ("-o", "--output"):
            request["output"], index = following, index + 1
        elif argument in ("-D", "--dump-header"):
            header_dump, index = following, index + 1
        elif argument in ("-X", "--request"):
            request["method"], index = following, index + 1
        elif argument in ("-H", "--header"):
            request["headers"].append(following)
            name, _, value = following.partition(":")
            if name.strip().lower() == "if-modified-since":
                request["if_modified_since"] = email.utils.parsedate_to_datetime(
                    value.strip()
                ).timestamp()
            elif name.strip().lower() == "if-none-match":
                request["if_none_match"] = value.strip()
            index += 1
        elif argument in ("-w", "--write-out"):
            write_out, index = following, index + 1
        elif argument in VALUE_OPTIONS:
            index += 1
        elif argument in ("-f", "--fail"):
            fail = True
        elif argument == "--compressed":
            compressed = True
        elif argument in ("-I", "--head"):
            head_only, request["method"] = True, "HEAD"
        elif not argument.startswith("-"):
            request["url"] = argument
        index += 1
    with open(os.environ["FAKE_CURL_LOG"], "a", encoding="utf-8") as log_file:
        log_file.write(json.dumps(request) + "\n")
    with open(os.environ["FAKE_CURL_ROUTES"], encoding="utf-8") as routes_file:
        route = json.load(routes_file).get(request["url"], {"status": 404})
    if route.get("exit_code"):
        sys.stderr.write(f"curl: ({route['exit_code']}) {route.get('message', 'fake failure')}\n")
        return int(route["exit_code"])
    status = int(route.get("status", 200))
    headers: Dict[str, str] = dict(route.get("headers", {}))
    last_modified: Optional[float] = route.get("last_modified")
    if last_modified is not None:
        headers["Last-Modified"] = email.utils.formatdate(last_modified, usegmt=True)
        modified_since = request["if_modified_since"]
        if status == 200 and modified_since is not None and modified_since >= last_modified:
            status = 304
    header_lines = [f"HTTP/1.1 {status} {REASONS.get(status, 'Status')}"]
    # One "Name: value" line per header.
    header_lines += [f"{name}: {value}" for name, value in headers.items()]
    header_text = "\r\n".join(header_lines) + "\r\n\r\n"
    if header_dump == "-":
        sys.stdout.write(header_text)
        sys.stdout.flush()
    elif header_dump:
        with open(header_dump, "w", encoding="utf-8") as header_file:
            header_file.write(header_text)
    if fail and status >= 400:
        sys.stderr.write(f"curl: (22) The requested URL returned error: {status}\n")
        return 22
    body = b""
    if route.get("body_path") and not head_only:
        with open(route["body_path"], "rb") as body_file:
            body = body_file.read()
    if compressed and headers.get("Content-Encoding") in ("gzip", "x-gzip"):
        body = gzip.decompress(body)
    # curl writes no file for a 304; write_output False stands in for one that wrote nothing.
    if request["output"] and status != 304 and route.get("write_output", True):
        with open(request["output"], "wb") as output_file:
            output_file.write(body)
    elif not request["output"] and route.get("write_output", True):
        sys.stdout.buffer.write(body)
    sys.stdout.buffer.write(write_out.replace("%{http_code}", str(status)).encode())
    return 0


if __name__ == "__main__":
    sys.exit(main())
