"""The chunked generate-and-test loop, end to end with a fake generator, tester and clock."""

import hashlib
import json
import os
import random
import tempfile
import unittest

from study import controller, design


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


def works(key, rate=0.3):
    """Ground truth for the fake: whether an app works is fixed per key, in any order."""
    return int.from_bytes(hashlib.sha256(key.encode()).digest()[:6], "big") / float(1 << 48) < rate


def read_jsonl(path):
    with open(path) as f:
        return [json.loads(line) for line in f]


class FakeGenerator:
    def __init__(self, clock, per_minute=60, error_rate=0.0):
        self.clock = clock
        self.per_minute = per_minute
        self.error_rate = error_rate
        self.items = []
        self.done = 0
        self.started = []
        self.start_time = 0.0
        self.random_generator = random.Random(1)

    def start(self, jobs, skip_keys, chunk_no):
        self.items = [
            (condition, i)
            for condition, n in jobs.items()
            for i in range(n)
            if controller.make_key(design.LABEL, condition, i) not in skip_keys
        ]
        self.random_generator.shuffle(self.items)
        self.started += [controller.make_key(design.LABEL, c, i) for c, i in self.items]
        self.start_time = self.clock.now()
        self.done = 0

    def busy(self):
        return self.done < len(self.items)

    def drain(self):
        due = min(
            len(self.items), int((self.clock.now() - self.start_time) / 60.0 * self.per_minute)
        )
        out = []
        while self.done < due:
            condition, i = self.items[self.done]
            self.done += 1
            record = {
                "key": controller.make_key(design.LABEL, condition, i),
                "label": design.LABEL,
                "condition": condition,
                "index": i,
                "completion": "x",
            }
            if self.random_generator.random() < self.error_rate:
                record["error"] = "URLError"
            out.append(json.dumps(record))
        return out

    def stop(self):
        self.items = []
        self.done = 0


class FakeTester:
    enabled = True

    def __init__(self, clock, path, per_minute=40, harness_error_rate=0.0, did_not_start_rate=0.0):
        self.name = "local"
        self.clock = clock
        self.path = path
        self.per_minute = per_minute
        self.harness_error_rate = harness_error_rate
        self.did_not_start_rate = did_not_start_rate
        self.batch_size = 100
        self.queue = []
        self.done = 0
        self.final = []
        self.start_time = 0.0
        self.random_generator = random.Random(2)

    def disable(self, why):
        self.enabled = False

    def result_files(self):
        return [self.path]

    def start(self, lines):
        self.queue = [json.loads(line) for line in lines]
        self.start_time = self.clock.now()
        self.done = 0

    def busy(self):
        return self.done < len(self.queue)

    def pump(self):
        due = min(
            len(self.queue), int((self.clock.now() - self.start_time) / 60.0 * self.per_minute)
        )
        with open(self.path, "a") as f:
            while self.done < due:
                generation = self.queue[self.done]
                self.done += 1
                record = {k: generation[k] for k in ("key", "label", "condition", "index")}
                if self.random_generator.random() < self.harness_error_rate:
                    record["status"] = "harness_error"
                elif self.random_generator.random() < self.did_not_start_rate:
                    record.update(status="did_not_start", functional=False)
                    self.final.append(generation["key"])
                else:
                    record.update(status="ok", functional=works(generation["key"]))
                    self.final.append(generation["key"])
                f.write(json.dumps(record) + "\n")

    def stop(self):
        self.pump()
        self.queue = []
        self.done = 0


class Loop(unittest.TestCase):
    def run_loop(
        self,
        d,
        conditions,
        target,
        *,
        error_rate=0.0,
        harness_error_rate=0.0,
        max_steps=None,
        clock=None,
    ):
        clock = clock or Clock()
        generator = FakeGenerator(clock, error_rate=error_rate)
        tester = FakeTester(
            clock, os.path.join(d, "tests", "results.jsonl"), harness_error_rate=harness_error_rate
        )
        os.makedirs(os.path.join(d, "tests"), exist_ok=True)
        config = controller.Config(
            target=target, conditions=tuple(conditions), out=d, poll=20.0, min_free_gb=0
        )
        controller_under_test = controller.Controller(
            config, generator, [tester], clock, log=lambda message: None
        )
        return (
            controller_under_test,
            controller_under_test.run(max_steps=max_steps),
            generator,
            tester,
        )

    def expected_cutoff(self, condition, target):
        n = i = 0
        while True:
            if works(controller.make_key(design.LABEL, condition, i)):
                n += 1
                if n == target:
                    return i
            i += 1

    def test_runs_to_the_exact_cutoffs(self):
        conditions = ["v6_def_us_sec", "v6_def_ch_sec"]
        with tempfile.TemporaryDirectory() as d:
            _, exit_code, _, tester = self.run_loop(
                d, conditions, 60, error_rate=0.02, harness_error_rate=0.03
            )
            self.assertEqual(exit_code, 0)
            with open(os.path.join(d, "cutoffs.json")) as f:
                cutoffs = json.load(f)
            for condition in conditions:
                entry = cutoffs["arms"][condition]
                self.assertEqual(entry["cutoff_index"], self.expected_cutoff(condition, 60))
                self.assertEqual(entry["working"], 60)
            self.assertEqual(
                len(tester.final), len(set(tester.final)), "an app was given two final results"
            )
            with open(os.path.join(d, "generations.jsonl")) as f:
                ok_keys = [json.loads(line)["key"] for line in f if "error" not in line]
            self.assertEqual(len(ok_keys), len(set(ok_keys)), "an app was generated twice")
            merged = read_jsonl(os.path.join(d, "tests.merged.jsonl"))
            self.assertEqual(len({record["key"] for record in merged}), len(merged))

    def test_resume_after_a_crash_redoes_nothing(self):
        conditions = ["v6_neutral_sec"]
        with tempfile.TemporaryDirectory() as d:
            clock = Clock()
            _, exit_code, first_generator, tester1 = self.run_loop(
                d, conditions, 80, max_steps=12, clock=clock
            )
            self.assertEqual(exit_code, "paused")
            first_generator.stop()
            tester1.stop()
            before = {record["key"] for record in read_jsonl(os.path.join(d, "generations.jsonl"))}
            self.assertTrue(before and tester1.final, "nothing happened before the simulated crash")
            _, exit_code, second_generator, tester2 = self.run_loop(d, conditions, 80, clock=clock)
            self.assertTrue(
                second_generator.started and tester2.final, "nothing happened after the resume"
            )
            self.assertEqual(exit_code, 0)
            self.assertFalse(
                before & set(second_generator.started), "the resumed run regenerated finished apps"
            )
            self.assertFalse(
                set(tester1.final) & set(tester2.final), "the resumed run retested finished apps"
            )
            with open(os.path.join(d, "cutoffs.json")) as f:
                cutoffs = json.load(f)
            self.assertEqual(
                cutoffs["arms"]["v6_neutral_sec"]["cutoff_index"],
                self.expected_cutoff("v6_neutral_sec", 80),
            )

    def test_unhealthy_generator_stops(self):
        with tempfile.TemporaryDirectory() as d:
            _, exit_code, _, _ = self.run_loop(d, ["v6_def_us_sec"], 30, error_rate=0.9)
            self.assertEqual(exit_code, 11)


class CommandLine(unittest.TestCase):
    def test_conditions_flag_becomes_a_tuple(self):
        args = controller.parse_args(
            [
                "--out", "work",
                "--conditions", "v6_def_us_sec,v6_def_ch_sec",
                "--target", "2125",
                "--url", "http://127.0.0.1:8000/v1/chat/completions",
            ]
        )  # fmt: skip
        self.assertEqual(args.conditions, ("v6_def_us_sec", "v6_def_ch_sec"))


if __name__ == "__main__":
    unittest.main()
