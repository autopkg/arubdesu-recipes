#!/usr/bin/env python3
"""Coverage signals for CI that need nothing beyond coverage.py, and never judge a contribution.

badge OUTPUT_SVG   writes the README badge from the total in coverage.json
annotate BASE_REF  prints a GitHub warning on each uncovered line range changed since BASE_REF,
                   then a notice with the changed-line total
Both read coverage.json, which `coverage json` writes in the current directory.
"""

import datetime
import json
import re
import subprocess
import sys
from typing import Dict, List, Set, Tuple

EXIT_USAGE = 1
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
COVERAGE_JSON = "coverage.json"
EXIT_NO_REPORT = 2
BADGE_COLORS = ((90, "#4c1"), (75, "#dfb317"), (0, "#e05d44"))
BADGE_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="104" height="20" role="img" \
aria-label="coverage: {percent}%"><clipPath id="r"><rect width="104" height="20" rx="3"/>\
</clipPath><g clip-path="url(#r)"><rect width="61" height="20" fill="#555"/><rect x="61" \
width="43" height="20" fill="{color}"/></g><g fill="#fff" text-anchor="middle" \
font-family="Verdana,Geneva,DejaVu Sans,sans-serif" font-size="11"><text x="30.5" y="14">\
coverage</text><text x="82.5" y="14">{percent}%</text></g></svg>
"""
# The prefixes are explicit because diff.noprefix and diff.mnemonicPrefix change them.
DIFF_COMMAND = ["git", "diff", "--unified=0", "--no-color", "--no-ext-diff"]
DIFF_COMMAND += ["--src-prefix=a/", "--dst-prefix=b/"]
HUNK_HEADER = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
EXIT_DIFF_FAILED = 3
# GitHub shows at most 10 warning annotations per step, so the notice counts the rest.
MAX_WARNINGS = 10


def main(argv: List[str]) -> int:
    if len(argv) != 3 or argv[1] not in ("badge", "annotate"):
        print(__doc__, file=sys.stderr)
        return EXIT_USAGE
    print(f"{datetime.datetime.now(datetime.timezone.utc):{STAMP_FORMAT}} start: {argv[1]}")
    try:
        with open(COVERAGE_JSON, encoding="utf-8") as report_file:
            report = json.load(report_file)
    except (OSError, ValueError) as read_error:
        print(f"Cannot read {COVERAGE_JSON}: {read_error}", file=sys.stderr)
        return EXIT_NO_REPORT

    if argv[1] == "badge":
        percent = round(report["totals"]["percent_covered"])
        # Generator: the first color whose floor the total reaches
        color = next(hex_color for floor, hex_color in BADGE_COLORS if percent >= floor)
        with open(argv[2], "w", encoding="utf-8") as badge_file:
            badge_file.write(BADGE_SVG.format(percent=percent, color=color))
        print(f"{argv[2]}: coverage {percent}%")
    else:
        try:
            changed = changed_lines(argv[2])
        except subprocess.CalledProcessError as diff_error:
            print(f"git diff {argv[2]} failed: {diff_error.stderr.strip()}", file=sys.stderr)
            return EXIT_DIFF_FAILED
        except OSError as diff_error:
            print(f"Cannot run git: {diff_error}", file=sys.stderr)
            return EXIT_DIFF_FAILED
        uncovered: List[Tuple[str, int, int]] = []
        changed_total = 0
        for path, lines in sorted(changed.items()):
            measured = report["files"].get(path)
            if measured is None:
                continue
            missing = lines & set(measured["missing_lines"])
            changed_total += len(lines & set(measured["executed_lines"])) + len(missing)
            # Generator: one (path, first, last) entry per run of consecutive uncovered lines
            uncovered.extend((path, first, last) for first, last in line_ranges(missing))
        for path, first, last in uncovered[:MAX_WARNINGS]:
            print(f"::warning file={path},line={first},endLine={last}::No test runs these lines")
        # Generator: the line count of every uncovered range
        missed = sum(last - first + 1 for _, first, last in uncovered)
        unshown = len(uncovered) - MAX_WARNINGS
        more = f", and {unshown} more uncovered ranges are not marked" if unshown > 0 else ""
        print(
            f"::notice::Tests run {changed_total - missed} of the {changed_total} changed "
            f"executable lines{more}"
        )
    print(f"{datetime.datetime.now(datetime.timezone.utc):{STAMP_FORMAT}} end")
    return 0


def changed_lines(base_ref: str) -> Dict[str, Set[int]]:
    """Line numbers each Python file adds or changes since base_ref."""
    diff = subprocess.run(
        [*DIFF_COMMAND, base_ref, "--", "*.py"], capture_output=True, text=True, check=True
    ).stdout
    changed: Dict[str, Set[int]] = {}
    path = ""
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else ""
        hunk = HUNK_HEADER.match(line)
        if hunk and path:
            start, count = int(hunk.group(1)), int(hunk.group(2) or 1)
            changed.setdefault(path, set()).update(range(start, start + count))
    return changed


def line_ranges(line_numbers: Set[int]) -> List[Tuple[int, int]]:
    """Consecutive line numbers merged into (first, last) pairs."""
    ranges: List[Tuple[int, int]] = []
    for number in sorted(line_numbers):
        if ranges and number == ranges[-1][1] + 1:
            ranges[-1] = (ranges[-1][0], number)
        else:
            ranges.append((number, number))
    return ranges


if __name__ == "__main__":
    sys.exit(main(sys.argv))
