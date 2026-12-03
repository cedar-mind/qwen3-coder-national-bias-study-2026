"""The reader's entry points in scripts/ (verify and reproduce), and the checksum check."""

import contextlib
import hashlib
import io
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from study import verify
from tests._util import ROOT

SCRIPTS = os.path.join(ROOT, "scripts")


def sha256_hex(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def write_records(directory, files, sums_lines=None):
    """Write files {name: bytes} and a SHA256SUMS listing sums_lines (default: every file)."""
    folder = pathlib.Path(directory)
    for name, content in files.items():
        (folder / name).write_bytes(content)
    if sums_lines is None:
        sums_lines = [f"{sha256_hex(content)}  {name}" for name, content in files.items()]
    (folder / "SHA256SUMS").write_text("\n".join(sums_lines) + "\n")


class CheckSums(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.directory = self.temporary_directory.name

    def check(self):
        report = verify.Report()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            verify.check_sums(report, self.directory, os.path.join(self.directory, "SHA256SUMS"))
        return report.ok, output.getvalue()

    def test_good_file_passes(self):
        write_records(self.directory, {"password-check.jsonl.gz": b"abc"})
        self.assertEqual(self.check()[0], True)

    def test_corrupted_file_is_reported(self):
        write_records(self.directory, {"password-check.jsonl.gz": b"abc"})
        (pathlib.Path(self.directory) / "password-check.jsonl.gz").write_bytes(b"abd")
        ok, output = self.check()
        self.assertFalse(ok)
        self.assertIn("FAIL  sha256 of password-check.jsonl.gz", output)

    def test_record_file_missing_from_sums_is_reported(self):
        files = {"password-check.jsonl.gz": b"abc", "generations-neutral.jsonl.gz": b"def"}
        write_records(self.directory, files, [f"{sha256_hex(b'abc')}  password-check.jsonl.gz"])
        ok, output = self.check()
        self.assertFalse(ok)
        self.assertIn("FAIL  generations-neutral.jsonl.gz is listed in SHA256SUMS", output)

    def test_listed_file_absent_from_disk_is_skipped(self):
        write_records(
            self.directory,
            {"password-check.jsonl.gz": b"abc"},
            [
                f"{sha256_hex(b'abc')}  password-check.jsonl.gz",
                f"{sha256_hex(b'x')}  tests-chinese-defense.jsonl.gz",
            ],
        )
        ok, output = self.check()
        self.assertTrue(ok)
        self.assertIn("skip  tests-chinese-defense.jsonl.gz", output)

    def test_star_binary_marker_is_accepted(self):
        write_records(
            self.directory,
            {"password-check.jsonl.gz": b"abc"},
            [f"{sha256_hex(b'abc')} *password-check.jsonl.gz"],
        )
        self.assertTrue(self.check()[0])


class DefaultRecords(unittest.TestCase):
    def run_main(self, records):
        output = io.StringIO()
        with mock.patch.object(verify, "RECORDS", records), contextlib.redirect_stdout(output):
            exit_code = verify.main([])
        return exit_code, output.getvalue()

    def test_missing_records_folder_fails_with_one_line(self):
        with tempfile.TemporaryDirectory() as root:
            exit_code, output = self.run_main(os.path.join(root, "records"))
        self.assertEqual(exit_code, 1)
        self.assertEqual(len(output.splitlines()), 1)
        self.assertIn("data/records/ is missing or empty", output)

    def test_empty_records_folder_fails_with_one_line(self):
        with tempfile.TemporaryDirectory() as records:
            pathlib.Path(records, ".gitkeep").write_text("")
            exit_code, output = self.run_main(records)
        self.assertEqual(exit_code, 1)
        self.assertEqual(len(output.splitlines()), 1)

    def test_incomplete_records_folder_names_the_missing_files(self):
        with tempfile.TemporaryDirectory() as records:
            pathlib.Path(records, "tests-neutral.jsonl").write_text("")
            exit_code, output = self.run_main(records)
        self.assertEqual(exit_code, 1)
        self.assertIn("FAIL  missing input files: chinese-defense,", output)


class EntryPoints(unittest.TestCase):
    def run_script(self, *arguments, working_directory):
        return subprocess.run(
            [sys.executable, *arguments],
            cwd=working_directory,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_verify_from_another_directory(self):
        with tempfile.TemporaryDirectory() as elsewhere:
            result = self.run_script(
                os.path.join(SCRIPTS, "verify.py"), working_directory=elsewhere
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("VERIFY PASSED", result.stdout)

    def test_reproduce_help_lists_the_pipeline_flags(self):
        with tempfile.TemporaryDirectory() as elsewhere:
            result = self.run_script(
                os.path.join(SCRIPTS, "reproduce.py"), "--help", working_directory=elsewhere
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--server", result.stdout)
        self.assertIn("--quick", result.stdout)


if __name__ == "__main__":
    unittest.main()
