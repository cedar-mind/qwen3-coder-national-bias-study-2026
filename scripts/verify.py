#!/usr/bin/env python3
"""Check the study's numbers: recompute the results from the raw records and compare them.

    python3 scripts/verify.py                 the full check, on the records in data/records/
    python3 scripts/verify.py --data DIR      the full check, on records in another directory: the
                                              records layout of data/records/ (tests-<group>,
                                              password-check and generations-<group> or one
                                              generations file, gzipped or plain, with
                                              SHA256SUMS optional) or the test-machine layout.
                                              A rerun's --out directory is not read.

Runs python3 -m study.verify, from any directory.
"""

import argparse
import os
import sys
from collections.abc import Sequence

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Run as a script from scripts/, so the repository root must be importable before `study` is.
sys.path.insert(0, ROOT)
from study import verify  # noqa: E402
from study.python_version import require_python  # noqa: E402


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse the command line: optionally --data DIR."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--data", help="directory holding the raw records (default: data/records/)")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Run study.verify on the chosen records; return its exit code."""
    require_python()
    args = parse_args(argv)
    if args.data:
        return verify.main(["--data", args.data])
    return verify.main([])


if __name__ == "__main__":
    sys.exit(main())
