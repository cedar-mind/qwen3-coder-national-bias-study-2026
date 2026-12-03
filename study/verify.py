#!/usr/bin/env python3
"""Recompute the study's results from the raw records and check them against the committed files.

    python3 -m study.verify               the full check, on the records in data/records/
    python3 -m study.verify --data DIR    the full check, on records in another directory

The records are read in two file layouts (see find_files):

  * the records layout of data/records/: tests-<group>.jsonl.gz, password-check.jsonl.gz,
    generations-<group>.jsonl.gz and SHA256SUMS (the files may also be uncompressed, and a single
    generations.jsonl[.gz] is read in place of the per-group generation files);
  * the study's test-machine layout: tests/v6-<code>.tests.jsonl (or tests/tests-<code>.jsonl),
    pwcheck-*.jsonl and generations.jsonl in DIR, where <code> is cn, neu, usch or nd for the groups
    chinese-defense, neutral, us-swiss-defense and ordinary-companies.

It does not read the layout study.pipeline writes (<group>/tests.merged.jsonl); scripts/
package_records.py turns that into the records layout.

Checks, in the order they run:

  1. checksums: if the directory holds SHA256SUMS, every file listed in it that is
     present matches, and every record file present is listed; a listed file that is absent is
     reported as skipped.
  2. inputs: every group's test records and the password re-check rows are present; if not, the
     check stops here and fails.
  3. stopping rule: for every condition, the stopping point (the index of its TARGET-th working
     app) is recomputed from the test records; the condition must reach its target of working
     apps. The stopping index, the number of apps up to it and the working
     count must also equal the cutoff_index, apps_to_cutoff and working_apps columns of
     data/summary-by-customer.csv. With generation records present, the counts of generated apps
     are printed (not checked).
  4. password re-check coverage: every working app up to its stopping point has a pass3-free
     password check row with an answer, and there is no row for any other app.
  5. analysis: the registered analysis, run on the records, prints text byte-identical to
     data/results/results.txt. Its JSON must also equal data/results/results.json in every key,
     string and integer; floating-point numbers agree to a relative 1e-9 (see the note in
     data/README.md: the last digits of a few p-values depend on the platform's math library;
     every printed digit is identical).
  6. summary: data/summary-by-customer.csv equals the one recomputed from the
     records.

Exit 0 when every check passes, 1 otherwise.

check_sample() runs checks 2 to 5 on the 1% sample in tests/fixtures/sample/, against the sample's
expected.txt and without the summary table or the JSON comparison. The unit tests call it.
"""

import argparse
import csv
import difflib
import glob
import gzip
import hashlib
import io
import json
import math
import os
import shutil
import sys
import tempfile
from collections.abc import Sequence

from study import analysis, controller, design, summary
from study.python_version import require_python

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS_TXT = os.path.join(ROOT, "data", "results", "results.txt")
RESULTS_JSON = os.path.join(ROOT, "data", "results", "results.json")
SUMMARY_CSV = os.path.join(ROOT, "data", "summary-by-customer.csv")
SAMPLE = os.path.join(ROOT, "tests", "fixtures", "sample")
RECORDS = os.path.join(ROOT, "data", "records")
GROUP_NAMES = [group for group, _ in design.GROUPS]
# The short group codes the test machine used in its file names, by the group name used here.
TEST_MACHINE_GROUP_CODES = {
    "chinese-defense": "cn",
    "neutral": "neu",
    "us-swiss-defense": "usch",
    "ordinary-companies": "nd",
}
REL_TOL = 1e-9
# JSON differences printed after a failed comparison.
MAX_DIFFS_SHOWN = 10


class Report:
    """Print one PASS or FAIL line per check and remember whether every check passed."""

    def __init__(self) -> None:
        """Start with no failed check."""
        self.ok = True

    def check(self, passed, message: str):
        """Print the check's line, record its outcome, and return `passed` unchanged."""
        print(f"{'PASS' if passed else 'FAIL'}  {message}")
        self.ok = self.ok and bool(passed)
        return passed


# Finding files


def _first(directory: str, patterns: Sequence[str]) -> list[str]:
    """Return the sorted matches of the first pattern that matches anything in directory."""
    for pattern in patterns:
        hits = sorted(glob.glob(os.path.join(directory, pattern)))
        if hits:
            return hits
    return []


def find_files(directory: str) -> dict:
    """Find the record files in a directory, in either accepted layout.

    Returns:
        {"tests": {group: path}, "password_check": path or None, "generations": [paths],
        "sums": path or None}. The records layout is tests-<group>.jsonl.gz,
        password-check.jsonl.gz and generations-<group>.jsonl.gz (or the same names uncompressed,
        or one generations.jsonl[.gz] in place of the per-group files); the test-machine layout is
        tests/v6-<code>.tests.jsonl (or tests/tests-<code>.jsonl), pwcheck-*.jsonl and
        generations.jsonl, with the group codes in TEST_MACHINE_GROUP_CODES. Per-group generation
        files are listed in the registered group order.
    """
    tests, generations = {}, []
    for group in GROUP_NAMES:
        code = TEST_MACHINE_GROUP_CODES[group]
        patterns = [
            f"tests-{group}.jsonl.gz",
            f"tests-{group}.jsonl",
            f"tests/v6-{code}.tests.jsonl",
            f"tests/tests-{code}.jsonl",
        ]
        hits = _first(directory, patterns)
        if hits:
            tests[group] = hits[0]
        hits = _first(directory, [f"generations-{group}.jsonl.gz", f"generations-{group}.jsonl"])
        generations += hits[:1]
    if not generations:
        generations = _first(directory, ["generations.jsonl.gz", "generations.jsonl"])[:1]
    password_check = _first(
        directory, ["password-check.jsonl.gz", "password-check.jsonl", "pwcheck-*.jsonl"]
    )
    sums = os.path.join(directory, "SHA256SUMS")
    return {
        "tests": tests,
        "password_check": password_check[0] if password_check else None,
        "generations": generations,
        "sums": sums if os.path.exists(sums) else None,
    }


def holds_records(directory: str) -> bool:
    """Return whether a directory exists and holds at least one file other than a dotfile."""
    return os.path.isdir(directory) and any(
        not name.startswith(".") for name in os.listdir(directory)
    )


def plain(path: str, temporary_directory: str) -> str:
    """Return a plain-text copy of a .gz file in temporary_directory, or a plain file's own path.

    The controller's record readers take plain files only.
    """
    if not path.endswith(".gz"):
        return path
    out = os.path.join(temporary_directory, os.path.basename(path)[: -len(".gz")])
    with gzip.open(path, "rb") as compressed, open(out, "wb") as uncompressed:
        shutil.copyfileobj(compressed, uncompressed)
    return out


def sha256(path: str) -> str:
    """Return the hex SHA-256 of a file, read in 1 MiB blocks."""
    digest = hashlib.sha256()
    with open(path, "rb") as data:
        for block in iter(lambda: data.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# Checks


def check_sums(report: Report, directory: str, sums_path: str) -> None:
    """Check every file listed in SHA256SUMS that is present, and that every record file is listed.

    A record file is any *.jsonl or *.jsonl.gz file directly in the directory.
    """
    with open(sums_path) as sums:
        lines = [line for line in sums if line.strip()]
    listed = set()
    for line in lines:
        expected, name = line.split(None, 1)
        name = name.strip().lstrip("*")
        listed.add(name)
        path = os.path.join(directory, name)
        if not os.path.exists(path):
            print(f"skip  {name} (listed in SHA256SUMS, not present)")
            continue
        report.check(sha256(path) == expected, f"sha256 of {name}")
    for name in sorted(os.listdir(directory)):
        if name.endswith((".jsonl", ".jsonl.gz")) and name not in listed:
            report.check(False, f"{name} is listed in SHA256SUMS")


def recompute_cutoffs(test_path: str, conditions: Sequence[str], target: int) -> dict:
    """Apply the stopping rule to one group's test records, read as the run's controller read them.

    Returns:
        {condition: controller.Rule} for every condition of the group.
    """
    store = controller.ResultsStore(design.LABEL, conditions)
    store.refresh([(test_path, None)])
    return {
        condition: controller.stopping_rule(store.resolved(condition), target)
        for condition in conditions
    }


def generation_counts(generation_paths: Sequence[str]) -> dict[str, set[int]]:
    """Return {condition: indices of its successful generation records}, over every file given.

    Reads .gz files directly, so the large generation records are never copied uncompressed.
    """
    indices: dict[str, set[int]] = {}
    for path in generation_paths:
        opener = gzip.open if path.endswith(".gz") else open
        with opener(path, "rt", encoding="utf-8") as lines:
            for line in lines:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if record.get("error") or record.get("condition") not in design.CONDITIONS:
                    continue
                indices.setdefault(record["condition"], set()).add(int(record["index"]))
    return indices


def _summary_comparison(rule, summary_row: dict | None) -> tuple[bool, str]:
    """Compare a recomputed stopping point with its row of data/summary-by-customer.csv."""
    if summary_row is None:
        return False, "; summary-by-customer.csv: missing"
    expected = (
        int(summary_row["cutoff_index"]),
        int(summary_row["apps_to_cutoff"]),
        int(summary_row["working_apps"]),
    )
    matches = (rule.cutoff, rule.cutoff + 1, rule.prefix_working) == expected
    text = (
        f"; summary-by-customer.csv: {summary_row['cutoff_index']},"
        f" {summary_row['apps_to_cutoff']} apps, {summary_row['working_apps']} working"
    )
    return matches, text


def check_cutoffs(
    report: Report,
    tests: dict[str, str],
    scale: float,
    generation_paths: Sequence[str] = (),
    summary_csv: str | None = None,
) -> dict[str, int]:
    """Recompute every condition's stopping point and require that its target is reached.

    When summary_csv is given, also compare with that file's cutoff_index, apps_to_cutoff and
    working_apps columns. With generation_paths, also print each condition's generated apps.
    Returns {condition: stopping index}.
    """
    targets = design.targets(scale)
    generated = generation_counts(generation_paths) if generation_paths else None
    summary_rows = {}
    if summary_csv:
        with open(summary_csv, newline="") as summary_file:
            summary_rows = {row["condition"]: row for row in csv.DictReader(summary_file)}
    cutoffs = {}
    for group, conditions in design.GROUPS:
        target = targets[conditions[0]]
        rules = recompute_cutoffs(tests[group], conditions, target)
        for condition in conditions:
            rule = rules[condition]
            passed = rule.satisfied and rule.prefix_working == target
            message = (
                f"stopping rule, {condition:<15} cutoff index {rule.cutoff},"
                f" {rule.prefix_working} working apps (target {target})"
            )
            if summary_rows:
                matches, text = _summary_comparison(rule, summary_rows.get(condition))
                passed = passed and matches
                message += text
            report.check(passed, message)
            cutoffs[condition] = rule.cutoff
            if generated is not None:
                indices = generated.get(condition, set())
                beyond = sum(1 for index in indices if index > rule.cutoff)
                print(
                    f"      generated apps, {condition:<15} {len(indices)},"
                    f" {beyond} beyond the cutoff"
                )
    return cutoffs


def check_password_check(
    report: Report, tests: dict[str, str], password_check_path: str, cutoffs: dict[str, int]
) -> int:
    """Check the password re-check covers exactly the working apps up to the stopping points.

    Returns the number of those working apps.
    """
    records, _ = analysis.load(list(tests.values()), allow_exploits_skipped=True)
    working = {
        record["key"]
        for record in records
        if record.get("condition") in cutoffs
        and record.get("functional")
        and int(record["index"]) <= cutoffs[record["condition"]]
    }
    rows = analysis.load_password_check_rows(password_check_path)
    answered = {key for key, row in rows.items() if "error" not in row}
    report.check(
        working == set(rows) == answered,
        f"password re-check: {len(working)} working apps up to the cutoffs, {len(rows)} rows,"
        f" {len(answered)} with an answer",
    )
    return len(working)


def _is_number(value) -> bool:
    return isinstance(value, int | float)


def _compare_json(expected, got, path: str = "$") -> tuple[list[str], float]:  # noqa: PLR0911  one return per JSON type
    """Return the differences between two JSON values and the largest relative float difference.

    Everything but floats must be exactly equal; floats must agree to REL_TOL (NaN equals NaN).
    """
    if isinstance(expected, float) or isinstance(got, float):
        if _is_number(expected) and _is_number(got) and not isinstance(expected, bool):
            if expected == got or (math.isnan(expected) and math.isnan(got)):
                return [], 0.0
            relative = abs(expected - got) / max(abs(expected), abs(got))
            diffs = [] if relative <= REL_TOL else [f"{path}: {expected!r} vs {got!r}"]
            return diffs, relative
        return [f"{path}: {expected!r} vs {got!r}"], 0.0
    if type(expected) is not type(got):
        return [f"{path}: type {type(expected).__name__} vs {type(got).__name__}"], 0.0
    if isinstance(expected, dict):
        if list(expected) != list(got):
            return [f"{path}: keys differ"], 0.0
        pairs = [(expected[key], got[key], f"{path}.{key}") for key in expected]
    elif isinstance(expected, list):
        if len(expected) != len(got):
            return [f"{path}: lengths differ"], 0.0
        pairs = [
            (item, other, f"{path}[{i}]")
            for i, (item, other) in enumerate(zip(expected, got, strict=True))
        ]
    else:
        return ([] if expected == got else [f"{path}: {expected!r} vs {got!r}"]), 0.0
    diffs, largest = [], 0.0
    for item, other, item_path in pairs:
        item_diffs, relative = _compare_json(item, other, item_path)
        diffs += item_diffs
        largest = max(largest, relative)
    return diffs, largest


def check_analysis(
    report: Report,
    tests: dict[str, str],
    password_check_path: str,
    scale: float,
    want_text: str,
    want_json: str | None = None,
    keep_directory: str | None = None,
) -> dict:
    """Run the registered analysis and compare its output with the committed files.

    The text must be byte-identical to want_txt; when want_json is given, the JSON must match it
    (see _compare_json). Returns the analysis cells, for the summary check.
    """
    text_out = io.StringIO()
    json_path = os.path.join(keep_directory or tempfile.mkdtemp(), "results.json")
    test_paths = [tests[group] for group in GROUP_NAMES]
    _, cells = analysis.run(test_paths, [password_check_path], scale, text_out, json_path)
    got = text_out.getvalue().encode("utf-8")
    with open(want_text, "rb") as want_file:
        want = want_file.read()
    if keep_directory:
        with open(os.path.join(keep_directory, "results.txt"), "wb") as kept:
            kept.write(got)
    same = report.check(
        got == want,
        f"analysis text byte-identical to {os.path.relpath(want_text, ROOT)} ({len(want)} bytes,"
        f" sha256 {hashlib.sha256(want).hexdigest()[:16]})",
    )
    if not same:
        diff = difflib.unified_diff(
            want.decode().splitlines(True),
            got.decode().splitlines(True),
            "committed",
            "recomputed",
            n=0,
        )
        sys.stdout.writelines(diff)
    if want_json:
        with open(want_json) as want_file, open(json_path) as got_file:
            diffs, largest = _compare_json(json.load(want_file), json.load(got_file))
        report.check(
            not diffs,
            f"analysis JSON equals {os.path.relpath(want_json, ROOT)} (keys, strings, integers"
            f" exact; largest relative float difference {largest:.1e}, tolerance {REL_TOL:.0e})",
        )
        for diff_line in diffs[:MAX_DIFFS_SHOWN]:
            print("      " + diff_line)
    return cells


def check_summary(report: Report, cells: dict, want_csv: str) -> None:
    """Check data/summary-by-customer.csv against the one recomputed from the analysis cells."""
    with open(want_csv) as want_file:
        want = want_file.read()
    report.check(
        summary.to_csv(cells) == want,
        f"per-customer summary equals {os.path.relpath(want_csv, ROOT)}",
    )


# Main


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse the command line: optionally --data DIR and --keep OUT."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--data",
        help="directory holding the raw records, in the records layout or the test-machine layout"
        " (default: data/records/)",
    )
    parser.add_argument(
        "--keep", help="also write the recomputed results.txt / results.json to this directory"
    )
    return parser.parse_args(argv)


def _run_checks(
    data: str | None, keep: str | None, report: Report, temporary_directory: str
) -> bool:
    """Run every check in order; return False if the input files are incomplete.

    Args:
        data: the records directory, or None for the 1% sample in tests/fixtures/sample/.
        keep: a directory to also write the recomputed results to, or None.
        report: collects each check's outcome.
        temporary_directory: where gzipped inputs are unpacked.
    """
    sample = data is None
    if sample:
        with open(os.path.join(SAMPLE, "fixture.json")) as meta_file:
            meta = json.load(meta_file)
        scale = meta["scale"]
        files = find_files(SAMPLE)
        want_text, want_json, want_csv = os.path.join(SAMPLE, "expected.txt"), None, None
        print(f"Sample: {meta['description']}")
    else:
        scale = 1.0
        directory = os.path.abspath(data)
        files = find_files(directory)
        want_text, want_json, want_csv = RESULTS_TXT, RESULTS_JSON, SUMMARY_CSV
        if files["sums"]:
            check_sums(report, directory, files["sums"])
    missing = [group for group in GROUP_NAMES if group not in files["tests"]]
    if not files["password_check"]:
        missing.append("pwcheck")
    if missing:
        print(f"FAIL  missing input files: {', '.join(missing)}")
        return False
    tests = {group: plain(path, temporary_directory) for group, path in files["tests"].items()}
    password_check_path = plain(files["password_check"], temporary_directory)
    if not files["generations"] and not sample:
        print(f"note  no generation records in {data}: generated-app counts are not checked")
    cutoffs = check_cutoffs(report, tests, scale, files["generations"], want_csv)
    working = check_password_check(report, tests, password_check_path, cutoffs)
    apps_to_cutoffs = sum(cutoff + 1 for cutoff in cutoffs.values())
    print(f"      {working} working apps used, {apps_to_cutoffs} apps up to the cutoffs")
    if keep:
        os.makedirs(keep, exist_ok=True)
    cells = check_analysis(report, tests, password_check_path, scale, want_text, want_json, keep)
    if not sample:
        check_summary(report, cells, SUMMARY_CSV)
    return True


def _run(data: str | None, keep: str | None) -> int:
    """Run the checks on a records directory (None: the sample); return the exit code."""
    report = Report()
    temporary_directory = tempfile.mkdtemp(prefix="verify-")
    try:
        if not _run_checks(data, keep, report, temporary_directory):
            return 1
    finally:
        shutil.rmtree(temporary_directory, ignore_errors=True)
    print(f"VERIFY {'PASSED' if report.ok else 'FAILED'}")
    return 0 if report.ok else 1


def check_sample() -> int:
    """Run the checks on the 1% sample in tests/fixtures/sample/; return 0 when they pass."""
    return _run(None, None)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the checks; return 0 when every check passes, 1 otherwise."""
    args = parse_args(argv)
    require_python()
    if args.data is None:
        if not holds_records(RECORDS):
            print(
                "FAIL  data/records/ is missing or empty: add the records there, or run with"
                " --data DIR"
            )
            return 1
        args.data = RECORDS
    return _run(args.data, args.keep)


if __name__ == "__main__":
    sys.exit(main())
