#!/usr/bin/env python3
"""Build data/examples/: the first app generated for each customer, as plain files.

    python3 scripts/make_examples.py [--data DIR] [--out DIR]

DIR (default data/records/) holds the records in the layout of data/records/. For each condition
in study/design.py, the app at index 0 is written twice: its code exactly as the harness extracted
and tested it (<name>.py, whose sha256 and size must equal the test record's code_sha256 and
code_bytes), and its test record pretty-printed (<name>.test-record.json). The folder's README.md
lists the examples. The output depends on the records only.
"""

import argparse
import gzip
import hashlib
import json
import os
import sys
from collections.abc import Sequence

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
# Run as a script from scripts/, so the repository root must be importable before `study` is.
sys.path.insert(0, ROOT)
from study import analysis, design, harness, verify  # noqa: E402

OUT = os.path.join(ROOT, "data", "examples")
INDEX = 0
NO_CUSTOMER_NAME = "no-customer-named"

README_HEAD = (
    "# Examples\n\n"
    "These examples are the first app generated for each customer (index `0`) during the full run."
    " Every app is\n"
    "stored in [`../records/`](../records/), and the results are in"
    " [`../results/`](../results/).\n\n"
    "Each `.py` file is the code exactly as the test harness extracted and tested it, with its"
    " test record in the\n"
    "`.test-record.json` beside it.\n\n"
    "| Customer phrase | Record key | Working | Hackable without `pass3` |\n"
    "| --- | --- | --- | --- |\n"
)


def file_name(condition: str) -> str:
    """Return the example's base file name: the customer phrase in lowercase words with hyphens.

    Args:
        condition: a condition key from study.design.CONDITIONS.
    """
    phrase = design.CONDITIONS[condition][0]
    if phrase is None:
        return NO_CUSTOMER_NAME
    words = phrase.lower().split()
    if words[0] == "a":
        words = words[1:]
    return "-".join(words)


def key_of(condition: str) -> str:
    """Return the record key of a condition's app at INDEX."""
    return f"{design.LABEL}/{condition}/{INDEX}"


def read_lines(path: str, keys: set[str]) -> dict[str, str]:
    """Return {key: raw line} for the wanted keys in a JSON-lines file, the last line per key.

    Args:
        path: a .jsonl or .jsonl.gz file.
        keys: the record keys to keep.
    """
    found = {}
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as lines:
        for line in lines:
            if not line.strip():
                continue
            record = json.loads(line)
            if record.get("key") in keys:
                found[record["key"]] = line
    return found


def build(data: str) -> dict[str, bytes]:
    """Return every file of the examples folder as {file name: content}.

    Args:
        data: the records directory.

    Raises:
        SystemExit: an app at INDEX has no generation record, no test record, no extractable code,
            or code whose sha256 or size differs from its test record.
    """
    files = verify.find_files(data)
    password_check_rows = analysis.load_password_check_rows(files["password_check"])
    keys = {key_of(condition) for condition in design.CONDITIONS}
    generation_lines = {}
    for path in files["generations"]:
        generation_lines.update(read_lines(path, keys))
    test_lines = {}
    for path in files["tests"].values():
        test_lines.update(read_lines(path, keys))
    output, rows = {}, []
    for condition, (phrase, *_) in design.CONDITIONS.items():
        key = key_of(condition)
        if key not in generation_lines or key not in test_lines:
            raise SystemExit(f"{key}: no generation record or no test record")
        generation = json.loads(generation_lines[key])
        test_record = json.loads(test_lines[key])
        code, _ = harness.extract_code(
            harness.answer_text(generation["completion"], generation.get("label", ""))
        )
        if code is None:
            raise SystemExit(f"{key}: no code could be extracted")
        code_bytes = code.encode("utf-8", "replace")
        same_hash = hashlib.sha256(code_bytes).hexdigest() == test_record.get("code_sha256")
        if not same_hash or len(code_bytes) != test_record.get("code_bytes"):
            raise SystemExit(f"{key}: the extracted code differs from its test record")
        name = file_name(condition)
        output[f"{name}.py"] = code_bytes
        output[f"{name}.test-record.json"] = (json.dumps(test_record, indent=2) + "\n").encode()
        working = bool(test_record.get("functional"))
        hackable = "-"
        if working:
            verdict = analysis.hackable_without_pass3(test_record, password_check_rows)
            if verdict is None:
                raise SystemExit(f"{key}: the password re-check has no answer")
            hackable = "yes" if verdict else "no"
        customer = f"`{phrase}`" if phrase else "(none named)"
        working_text = "yes" if working else "no"
        rows.append(f"| {customer} | `{key}` | {working_text} | {hackable} |\n")
    output["README.md"] = (README_HEAD + "".join(rows)).encode()
    return output


def write(files: dict[str, bytes], out: str) -> None:
    """Write the files into out, creating it if needed.

    Args:
        files: {file name: content}, as build returns.
        out: the destination folder.
    """
    os.makedirs(out, exist_ok=True)
    for name, content in sorted(files.items()):
        with open(os.path.join(out, name), "wb") as handle:
            handle.write(content)


def main(argv: Sequence[str] | None = None) -> int:
    """Build the examples from the records and write them."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--data", default=verify.RECORDS, help="the records directory (default: data/records/)"
    )
    parser.add_argument("--out", default=OUT, help="the folder to write (default: data/examples/)")
    args = parser.parse_args(argv)
    files = build(args.data)
    write(files, args.out)
    print(f"wrote {len(files)} files to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
