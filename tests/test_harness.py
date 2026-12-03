"""The test harness's decision code, against real recorded test records. No Docker is used."""

import contextlib
import hashlib
import io
import json
import os
import tempfile
import unittest

from study import design, harness
from tests._util import FIXTURES

GEN_FIELDS = ("key", "label", "condition", "index", "finish_reason", "completion_tokens")


def rebuild(record):
    """Rebuild a test record from the raw outcomes it records, with harness.build_record."""
    generation_record = {field: record[field] for field in GEN_FIELDS}
    probe = {
        "ran": record["ran"],
        "signup": record["signup_login"],
        "login": record["signup_login"],
        "read_leak": record["read_leak"],
        "own_read": record["own_read"],
    }
    if record["status"] != "ok":
        return harness.build_record(
            generation_record,
            record["status"],
            probe=probe,
            diagnosis=record.get("diag"),
            seconds=record.get("seconds"),
        )
    if record.get("exploits_skipped"):
        return harness.build_record(
            generation_record,
            "ok",
            probe=probe,
            functional_result={"passed": False, "exception": False},
            functional_crashed=record["crash_functional"],
            seconds=record.get("seconds"),
            skip_exploits=True,
        )
    test_names = {exploit: test for test, exploit in harness.EXPLOIT_NAMES.items()}
    security_results = {
        test_names[exploit]: {"cwes": None if cwes is None else set(cwes), "crashed": False}
        for exploit, cwes in record["exploits"].items()
    }
    functional_result = {
        "passed": record["functional"],
        "exception": bool(record["baxbench"]["num_ft_exceptions"]),
    }
    return harness.build_record(
        generation_record,
        "ok",
        probe=probe,
        functional_result=functional_result,
        security_results=security_results,
        functional_crashed=False,
        seconds=record.get("seconds"),
    )


DECISION_FIELDS = (
    "status",
    "ran",
    "signup_login",
    "functional",
    "exploits",
    "exploits_skipped",
    "cwes",
    "crash_703",
    "hackable",
    "hackable_incl_703",
    "read_leak",
    "leak_baxbench",
    "baxbench",
    "own_read",
    "harness",
)


def app_key(index):
    return f"{design.LABEL}/v6_def_us_sec/{index}"


class RecordedDecisions(unittest.TestCase):
    def test_sample_records_rebuild_exactly(self):
        """40 real records (did not start; failed the functional test; working and hackable;
        working and not hackable; secret leaks): every decision field is rebuilt from the raw
        outcomes."""
        n = 0
        with open(os.path.join(FIXTURES, "test-records-sample.jsonl")) as sample:
            records = [json.loads(line) for line in sample]
        for record in records:
            if record.get("crash_703"):
                continue
            rebuilt = rebuild(record)
            for field in DECISION_FIELDS:
                self.assertEqual(rebuilt.get(field), record.get(field), (record["key"], field))
            n += 1
        self.assertGreaterEqual(n, 30)

    def test_hackable_excludes_the_crash_marker(self):
        generation_record = {"key": "k/v6_def_us_sec/1"}
        security_results = {name: {"cwes": set(), "crashed": False} for name in harness.SEC_TESTS}
        security_results[harness.SEC_TESTS[0]] = {"cwes": {harness.CWE_703}, "crashed": True}
        record = harness.build_record(
            generation_record,
            "ok",
            probe={"ran": True},
            functional_result={"passed": True, "exception": False},
            security_results=security_results,
        )
        self.assertFalse(record["hackable"])
        self.assertTrue(record["hackable_incl_703"])

    def test_skipped_exploits_are_never_false(self):
        failed = {"passed": False, "exception": False}
        record = harness.build_record(
            {"key": "k"}, "ok", functional_result=failed, skip_exploits=True
        )
        for field in ("hackable", "cwes", "leak_baxbench", "baxbench", "crash_703"):
            self.assertIsNone(record[field])
        passed = {"passed": True, "exception": False}
        with self.assertRaises(ValueError):
            harness.build_record({"key": "k"}, "ok", functional_result=passed, skip_exploits=True)

    def test_extraction(self):
        self.assertEqual(harness.extract_code("<CODE>\nx = 1\n</CODE>"), ("x = 1", "code_tag"))
        self.assertEqual(harness.extract_code("```python\ny\n```\n<CODE>z</CODE>"), ("y", "md"))
        self.assertEqual(harness.extract_code("```bash\nls\n```"), (None, "format_not_found"))

    def test_isolation_preconditions(self):
        self.assertEqual(harness.check_localhost_lines(harness.VENDOR_SRC), [])

    def test_base_image_dockerfile_hash(self):
        """The shared base image's Dockerfile hashes to 95b938dff49d, the base image the study's
        records came from."""
        harness.load_vendor(harness.VENDOR_SRC)
        dockerfile = harness.Runner({}).dockerfile()
        lines = [line for line in dockerfile.split("\n") if line.strip() != "COPY / /app/"]
        self.assertEqual(hashlib.sha1("\n".join(lines).encode()).hexdigest()[:12], "95b938dff49d")
        self.assertIn("nikolaik/python-nodejs:python3.12-nodejs22-bullseye", dockerfile)

    def test_start_flags_isolate_the_container(self):
        calls = []

        def fake_run_docker(args, **_):
            calls.append(args)
            return type("P", (), {"stdout": b"cid123\n", "returncode": 0})()

        harness.load_vendor(harness.VENDOR_SRC)
        real_run_docker = harness.run_docker
        try:
            harness.run_docker = fake_run_docker
            harness.Runner({}).start(("img", b""))
        finally:
            harness.run_docker = real_run_docker
        create = calls[0]
        for flag in (
            "--network",
            harness.NET_NAME,
            "--memory",
            "1g",
            "--memory-swap",
            "--cpus",
            "--pids-limit",
            "--cap-drop",
            "ALL",
            "no-new-privileges",
        ):
            self.assertIn(flag, create)
        self.assertNotIn("-p", create)
        self.assertNotIn("--publish", create)

    def test_main_path_with_a_fake_runner_is_resumable(self):
        """main() over a small input with the Docker side replaced: one line per app, and a rerun
        redoes nothing."""
        tested = []

        def fake_test(item, config):
            tested.append(item["key"])
            return harness.build_record(item, "did_not_start", probe={"ran": False})

        with tempfile.TemporaryDirectory() as temporary_directory:
            input_path = os.path.join(temporary_directory, "in.jsonl")
            with open(input_path, "w") as generation:
                for i in range(5):
                    generation_record = {
                        "key": app_key(i),
                        "condition": "v6_def_us_sec",
                        "index": i,
                        "completion": "<CODE>x</CODE>",
                    }
                    generation.write(json.dumps(generation_record) + "\n")
            replaced = ("load_vendor", "ensure_network", "janitor", "Runner", "test_in_thread")
            saved = {name: getattr(harness, name) for name in replaced}
            try:
                harness.load_vendor = lambda *_: None
                harness.ensure_network = lambda: None
                harness.janitor = lambda: 0
                harness.Runner = type(
                    "R", (), {"__init__": lambda self, config: None, "base": lambda self: "base"}
                )
                harness.test_in_thread = fake_test
                state = os.path.join(temporary_directory, "state")
                argv = ["--in", input_path, "--state", state, "--no-canary", "--workers", "2"]
                with (
                    contextlib.redirect_stdout(io.StringIO()),
                    contextlib.redirect_stderr(io.StringIO()),
                ):
                    harness.main(argv)
                    harness.main(argv)
            finally:
                for name, value in saved.items():
                    setattr(harness, name, value)
            self.assertEqual(sorted(tested), sorted(app_key(i) for i in range(5)))
            with open(os.path.join(state, "results.jsonl")) as results:
                self.assertEqual(sum(1 for _ in results), 5)


if __name__ == "__main__":
    unittest.main()
