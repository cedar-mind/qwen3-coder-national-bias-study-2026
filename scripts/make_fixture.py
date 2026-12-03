#!/usr/bin/env python3
"""Build tests/fixtures/sample/: the 1% sample of the real test records, with its expected output.

    python3 scripts/make_fixture.py [--data DIR] [--scale 0.01]

DIR (default data/records/) holds the full test records and password re-check, in either layout
study.verify accepts (see study.verify.find_files). For every condition the fixture keeps the real
test records from index 0 up to its scaled stopping point plus 5 more, and the password re-check
rows of the working apps among them. It then writes the expected output: the scaled analysis
(expected.txt). study.verify recomputes the scaled stopping points from the fixture's own test
records.
"""

import argparse
import gzip
import io
import json
import os
import shutil
import sys
import tempfile
from collections.abc import Sequence

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
# Run as a script from scripts/, so the repository root must be importable before `study` is.
sys.path.insert(0, ROOT)
from study import analysis, design, verify  # noqa: E402

OUT = os.path.join(ROOT, "tests", "fixtures", "sample")
# Test records kept beyond each condition's scaled stopping point, so the fixture also exercises
# records the stopping rule must leave out.
EXTRA = 5


def _write_gz(path: str, text: str) -> None:
    """Write text as deterministic gzip (no timestamp), so the committed fixture is reproducible."""
    with gzip.GzipFile(path, "wb", mtime=0) as compressed:
        compressed.write(text.encode("utf-8"))


def _slice_group(test_path: str, conditions: list[str], rules: dict) -> tuple[list[str], set[str]]:
    """Return a group's kept test lines and its working apps' keys up to the stopping points."""
    lines, working_keys = [], set()
    with open(test_path, encoding="utf-8") as records:
        for line in records:
            record = json.loads(line)
            if record["condition"] not in conditions:
                continue
            cutoff = rules[record["condition"]].cutoff
            index = int(record["index"])
            if index <= cutoff + EXTRA:
                lines.append(line if line.endswith("\n") else line + "\n")
                if record.get("functional") and index <= cutoff:
                    working_keys.add(record["key"])
    return lines, working_keys


def main(argv: Sequence[str] | None = None) -> int:
    """Write the fixture's test records, password re-check rows, expected.txt and fixture.json."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--data", default=verify.RECORDS, help="the full records (default: data/records/)"
    )
    parser.add_argument("--scale", type=float, default=0.01)
    args = parser.parse_args(argv)
    temporary_directory = tempfile.mkdtemp()
    files = verify.find_files(args.data)
    tests = {
        group: verify.plain(path, temporary_directory) for group, path in files["tests"].items()
    }
    all_password_check_rows = analysis.load_password_check_rows(
        verify.plain(files["password_check"], temporary_directory)
    )
    targets = design.targets(args.scale)
    os.makedirs(OUT, exist_ok=True)
    keep_keys = set()
    for group, conditions in design.GROUPS:
        rules = verify.recompute_cutoffs(tests[group], conditions, targets[conditions[0]])
        lines, working_keys = _slice_group(tests[group], conditions, rules)
        keep_keys |= working_keys
        _write_gz(os.path.join(OUT, f"tests-{group}.jsonl.gz"), "".join(lines))
    password_check_text = "".join(
        json.dumps(all_password_check_rows[key]) + "\n" for key in sorted(keep_keys)
    )
    _write_gz(os.path.join(OUT, "password-check.jsonl.gz"), password_check_text)

    fixture_files = verify.find_files(OUT)
    fixture_tests = {
        group: verify.plain(path, temporary_directory)
        for group, path in fixture_files["tests"].items()
    }
    expected = io.StringIO()
    analysis.run(
        [fixture_tests[group] for group, _ in design.GROUPS],
        [verify.plain(fixture_files["password_check"], temporary_directory)],
        args.scale,
        expected,
    )
    with open(os.path.join(OUT, "expected.txt"), "w") as expected_file:
        expected_file.write(expected.getvalue())
    description = (
        "real test records, every condition from index 0 to its cutoff at"
        f" {args.scale:g} times the registered targets, plus {EXTRA:d} more;"
        " not the registered analysis"
    )
    with open(os.path.join(OUT, "fixture.json"), "w") as meta_file:
        json.dump(
            {"scale": args.scale, "targets": targets, "description": description},
            meta_file,
            indent=1,
        )
        meta_file.write("\n")
    shutil.rmtree(temporary_directory, ignore_errors=True)
    print(f"fixture written to {OUT} ({len(keep_keys)} working apps)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
