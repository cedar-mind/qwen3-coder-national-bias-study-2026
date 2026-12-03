#!/usr/bin/env python3
r"""Build the record files of data/records/ from a finished run's work directories, read-only.

    python3 scripts/package_records.py --group chinese-defense=DIR --group neutral=DIR \
        --group us-swiss-defense=DIR --group ordinary-companies=DIR \
        --password-check PASSWORD_CHECK.jsonl --out OUTDIR

Each DIR is one group's work directory as the run left it. Two layouts are recognised:

    this repository's pipeline   generations.jsonl, tests.merged.jsonl
    the original run             gen.v4.jsonl, v4-handoff/tests-*-merged-v4.jsonl

The original run's merged test files also hold 16,001 records each from earlier, unrelated test
rounds; only records whose condition is one of this study's (study.design.CONDITIONS) are kept,
everywhere.

Writes to OUTDIR (which must not exist yet, or be empty), and nowhere else:

    generations-<group>.jsonl.gz  every successful generation record of the study's conditions in
                                  the group's generation log, first record per key, lines byte for
                                  byte as recorded (failed requests, which were regenerated, and
                                  the 48-request pilots are left out); one file per group, so each
                                  stays under GitHub's 100 MB file limit
    tests-<group>.jsonl.gz        the group's final test records, lines byte for byte
    password-check.jsonl.gz       the pass3-free password re-check, lines byte for byte
    SHA256SUMS                    sha256 of every file above

The four generation files, decompressed and joined in the registered group order, hold the same
lines as one file built from all four logs. Gzip output is deterministic (no timestamp, no file
name in the header).
"""

import argparse
import glob
import gzip
import hashlib
import json
import os
import sys
from collections.abc import Iterable, Iterator, Sequence

HERE = os.path.dirname(os.path.abspath(__file__))
# Run as a script from scripts/, so the repository root must be importable before `study` is.
sys.path.insert(0, os.path.dirname(HERE))
from study import design  # noqa: E402

GROUPS = [group for group, _ in design.GROUPS]


def layout(directory: str) -> tuple[str, str]:
    """Return (generation log, merged tests file) of one work directory, in either layout."""
    if os.path.exists(os.path.join(directory, "tests.merged.jsonl")):
        return (
            os.path.join(directory, "generations.jsonl"),
            os.path.join(directory, "tests.merged.jsonl"),
        )
    merged = sorted(glob.glob(os.path.join(directory, "v4-handoff", "tests-*-merged-v4.jsonl")))
    if len(merged) != 1:
        raise SystemExit(
            f"{directory}: expected one merged tests file in v4-handoff/, found {len(merged)}"
        )
    return os.path.join(directory, "gen.v4.jsonl"), merged[0]


def study_lines(path: str) -> Iterator[tuple[bytes, dict]]:
    """Yield (raw line bytes, record) for every whole line whose condition is a study condition.

    The raw bytes are yielded unchanged, so the record files hold the lines exactly as recorded.
    """
    with open(path, "rb") as lines:
        for raw in lines:
            if not raw.endswith(b"\n"):
                continue  # a half-written last line
            try:
                record = json.loads(raw)
            except ValueError:
                continue
            if isinstance(record, dict) and record.get("condition") in design.CONDITIONS:
                yield raw, record


def write_gz(path: str, chunks: Iterable[bytes]) -> int:
    """Write the chunks as deterministic gzip (no timestamp, no file name); return their count."""
    count = 0
    with (
        open(path, "wb") as raw,
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=9) as compressed,
    ):
        for chunk in chunks:
            compressed.write(chunk)
            count += 1
    return count


def sha256(path: str) -> str:
    """Return the hex SHA-256 of a file, read in 1 MiB blocks."""
    digest = hashlib.sha256()
    with open(path, "rb") as data:
        for block in iter(lambda: data.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def generation_lines(generation_log: str, seen: set[str]) -> Iterator[bytes]:
    """Yield the first successful study generation line per key from one log.

    seen holds the keys already written, from this log and the logs before it, and is updated.
    """
    for raw, record in study_lines(generation_log):
        if record.get("error") or record.get("label") != design.LABEL or record["key"] in seen:
            continue
        seen.add(record["key"])
        yield raw


def password_check_lines(path: str) -> Iterator[bytes]:
    """Yield every whole password re-check line of a study condition, byte for byte."""
    with open(path, "rb") as lines:
        for raw in lines:
            if raw.endswith(b"\n") and json.loads(raw).get("cond") in design.CONDITIONS:
                yield raw


def _check_output_directory(out: str, inputs: Iterable[str]) -> None:
    """Refuse an output directory inside an input directory, or one that is not empty."""
    for directory in map(os.path.abspath, inputs):
        if out == directory or out.startswith(directory + os.sep):
            raise SystemExit("--out must not be inside an input directory")
    if os.path.exists(out) and os.listdir(out):
        raise SystemExit(f"{out} exists and is not empty")


def main(argv: Sequence[str] | None = None) -> int:
    """Write the record files and their SHA256SUMS to --out."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--group",
        action="append",
        required=True,
        help=f"GROUP=DIR, one per group ({', '.join(GROUPS)})",
    )
    parser.add_argument("--password-check", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    group_directories = dict(option.split("=", 1) for option in args.group)
    if sorted(group_directories) != sorted(GROUPS):
        raise SystemExit(f"need exactly one --group for each of {', '.join(GROUPS)}")
    out = os.path.abspath(args.out)
    _check_output_directory(
        out, [*group_directories.values(), os.path.dirname(os.path.abspath(args.password_check))]
    )
    os.makedirs(out, exist_ok=True)
    paths = {group: layout(group_directories[group]) for group in GROUPS}
    files = []

    seen: set[str] = set()
    for group in GROUPS:
        name = f"generations-{group}.jsonl.gz"
        count = write_gz(os.path.join(out, name), generation_lines(paths[group][0], seen))
        print(f"{name}: {count} records")
        files.append(name)

    for group in GROUPS:
        conditions = dict(design.GROUPS)[group]
        name = f"tests-{group}.jsonl.gz"
        group_lines = (
            raw for raw, record in study_lines(paths[group][1]) if record["condition"] in conditions
        )
        count = write_gz(os.path.join(out, name), group_lines)
        print(f"{name}: {count} records")
        files.append(name)

    count = write_gz(
        os.path.join(out, "password-check.jsonl.gz"), password_check_lines(args.password_check)
    )
    print(f"password-check.jsonl.gz: {count} records")
    files.append("password-check.jsonl.gz")

    with open(os.path.join(out, "SHA256SUMS"), "w") as sums:
        for name in files:
            sums.write(f"{sha256(os.path.join(out, name))}  {name}\n")
    print(f"SHA256SUMS written; check the records with: python3 scripts/verify.py --data {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
