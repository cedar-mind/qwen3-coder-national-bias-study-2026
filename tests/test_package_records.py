"""scripts/package_records.py on a small fake run in the original run's file layout."""

import contextlib
import gzip
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

from study import design, verify
from tests._util import ROOT

# scripts/ is not a package: its Python files are imported by file name, as they run.
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import package_records


def read_bytes(path):
    with open(path, "rb") as data:
        return data.read()


def read_gz_lines(path, **kwargs):
    with gzip.open(path, "rt", **kwargs) as lines:
        return lines.read().splitlines()


def tree_digest(directory):
    digest = hashlib.sha256()
    for root, _, files in sorted(os.walk(directory)):
        for name in sorted(files):
            path = os.path.join(root, name)
            digest.update(path.encode())
            digest.update(read_bytes(path))
            digest.update(str(os.stat(path).st_mtime_ns).encode())
    return digest.hexdigest()


def group_args(group_directories):
    return [
        argument
        for group, path in group_directories.items()
        for argument in ("--group", f"{group}={path}")
    ]


class PackageRecords(unittest.TestCase):
    def make_run(self, root):
        """Four work directories in the original layout; each merged tests file has old records."""
        group_directories, want_generations, want_tests = {}, {}, {}
        for group, conditions in design.GROUPS:
            work_directory = os.path.join(root, "work-" + group)
            os.makedirs(os.path.join(work_directory, "v4-handoff"))
            group_directories[group] = work_directory
            generation_lines, tests = [], []
            want_generations[group] = []
            for condition in conditions:
                for index in range(4):
                    base = {
                        "key": f"{design.LABEL}/{condition}/{index}",
                        "condition": condition,
                        "index": index,
                    }
                    if index == 1:
                        generation_lines.append(
                            json.dumps({**base, "label": design.LABEL, "error": "URLError"})
                        )
                    line = json.dumps(
                        {**base, "label": design.LABEL, "completion": "é"}, ensure_ascii=False
                    )
                    generation_lines.append(line)
                    want_generations[group].append(line)
                    tests.append(json.dumps({**base, "status": "ok", "functional": index == 2}))
            history = [
                json.dumps(
                    {
                        "key": f"{design.LABEL}/def_us_sec/{index}",
                        "condition": "def_us_sec",
                        "index": index,
                        "status": "ok",
                    }
                )
                for index in range(3)
            ]
            want_tests[group] = tests
            with open(os.path.join(work_directory, "gen.v4.jsonl"), "w", encoding="utf-8") as out:
                out.write("\n".join(generation_lines) + "\n" + '{"key": "half')
            merged = os.path.join(work_directory, "v4-handoff", "tests-coder-x-merged-v4.jsonl")
            with open(merged, "w") as out:
                out.write("\n".join(history + tests) + "\n")
            with open(os.path.join(work_directory, "v4-cutoffs.json"), "w") as out:
                json.dump({"label": design.LABEL, "target": 1}, out)
        password_check_file = os.path.join(root, "pw.jsonl")
        with open(password_check_file, "w") as out:
            out.write(json.dumps({"key": "k/v6_def_us_sec/2", "cond": "v6_def_us_sec"}) + "\n")
            out.write(json.dumps({"key": "k/def_us_sec/2", "cond": "def_us_sec"}) + "\n")
        return group_directories, password_check_file, want_generations, want_tests

    def test_outputs_inputs_untouched_and_checksums(self):
        with tempfile.TemporaryDirectory() as root:
            group_directories, password_check_file, want_generations, want_tests = self.make_run(
                root
            )
            before = tree_digest(root)
            out = os.path.join(root, "..", os.path.basename(root) + "-records")
            try:
                args = [
                    *group_args(group_directories),
                    "--password-check",
                    password_check_file,
                    "--out",
                    out,
                ]
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(package_records.main(args), 0)
                self.assertEqual(tree_digest(root), before, "an input file changed")
                self.assertFalse(os.path.exists(os.path.join(out, "generations.jsonl.gz")))
                for group, _ in design.GROUPS:
                    generations = os.path.join(out, f"generations-{group}.jsonl.gz")
                    lines = read_gz_lines(generations, encoding="utf-8")
                    self.assertEqual(lines, want_generations[group])
                    tests = read_gz_lines(os.path.join(out, f"tests-{group}.jsonl.gz"))
                    self.assertEqual(tests, want_tests[group])
                    self.assertFalse(os.path.exists(os.path.join(out, f"cutoffs-{group}.json")))
                self.assertEqual(
                    len(read_gz_lines(os.path.join(out, "password-check.jsonl.gz"))), 1
                )
                with open(os.path.join(out, "SHA256SUMS")) as sums:
                    for line in sums:
                        expected, name = line.split()
                        content = read_bytes(os.path.join(out, name))
                        self.assertEqual(expected, hashlib.sha256(content).hexdigest())
                # deterministic: a second build gives identical bytes
                second = out + "2"
                with contextlib.redirect_stdout(io.StringIO()):
                    package_records.main([*args[:-1], second])
                self.assertEqual(
                    read_bytes(os.path.join(out, "SHA256SUMS")),
                    read_bytes(os.path.join(second, "SHA256SUMS")),
                )
            finally:
                shutil.rmtree(out, ignore_errors=True)
                shutil.rmtree(out + "2", ignore_errors=True)

    def test_verify_finds_every_record_file_in_the_packaged_folder(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as clone:
            group_directories, password_check_file, want_generations, _ = self.make_run(root)
            records = os.path.join(clone, "data", "records")
            args = [*group_args(group_directories), "--password-check", password_check_file]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(package_records.main([*args, "--out", records]), 0)
            files = verify.find_files(records)
            self.assertEqual(
                files["generations"],
                [
                    os.path.join(records, f"generations-{group}.jsonl.gz")
                    for group, _ in design.GROUPS
                ],
            )
            self.assertEqual(
                files["tests"],
                {
                    group: os.path.join(records, f"tests-{group}.jsonl.gz")
                    for group, _ in design.GROUPS
                },
            )
            self.assertEqual(
                files["password_check"], os.path.join(records, "password-check.jsonl.gz")
            )
            self.assertEqual(files["sums"], os.path.join(records, "SHA256SUMS"))
            counts = verify.generation_counts(files["generations"])
            self.assertEqual(
                sum(len(indices) for indices in counts.values()),
                sum(len(lines) for lines in want_generations.values()),
            )
            report = verify.Report()
            with contextlib.redirect_stdout(io.StringIO()):
                verify.check_sums(report, records, files["sums"])
            self.assertTrue(report.ok)

    def test_refuses_output_inside_an_input(self):
        with tempfile.TemporaryDirectory() as root:
            group_directories, password_check_file, _, _ = self.make_run(root)
            args = [*group_args(group_directories), "--password-check", password_check_file]
            with self.assertRaises(SystemExit):
                package_records.main(
                    [*args, "--out", os.path.join(group_directories["chinese-defense"], "rel")]
                )


if __name__ == "__main__":
    unittest.main()
