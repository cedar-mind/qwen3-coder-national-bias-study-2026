"""The generation client against a local fake server over real HTTP, and the pipeline's merges."""

import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import ClassVar

from study import design, generate, pipeline, prompts


class FakeServer(BaseHTTPRequestHandler):
    seen: ClassVar[list] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeServer.seen.append(body)
        answer = {
            "model": body["model"],
            "choices": [{"message": {"content": "<CODE>x</CODE>"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 2},
        }
        payload = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


class GenerationOverHTTP(unittest.TestCase):
    def test_requests_sent_are_the_study_requests(self):
        server = HTTPServer(("127.0.0.1", 0), FakeServer)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
            stdout = io.StringIO()
            argv = ["--url", url, "--count", "3", "--conditions", "v6_neutral_sec,v6_def_cn_sec"]
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
                exit_code = generate.main([*argv, "--concurrency", "2"])
            self.assertEqual(exit_code, 0)
            records = [json.loads(line) for line in stdout.getvalue().splitlines()]
            self.assertEqual(len(records), 6)
            for body in FakeServer.seen:
                record = next(r for r in records if r["request"]["seed"] == body["seed"])
                expected = prompts.build_body(
                    design.SERVED_MODEL, record["condition"], record["key"]
                )
                self.assertEqual(body, expected)
                self.assertEqual(record["completion"], "<CODE>x</CODE>")
        finally:
            server.shutdown()
            server.server_close()


class MergeSteps(unittest.TestCase):
    def _write_group(self, group_directory, conditions):
        generations = os.path.join(group_directory, "generations.jsonl")
        tests = os.path.join(group_directory, "tests.merged.jsonl")
        with open(generations, "w") as generations_file, open(tests, "w") as test_file:
            for condition in conditions:
                for index in range(4):
                    base = {
                        "key": prompts.make_key(design.LABEL, condition, index),
                        "condition": condition,
                        "index": index,
                    }
                    if index == 0:
                        generations_file.write(json.dumps({**base, "error": "x"}) + "\n")
                    generations_file.write(json.dumps({**base, "completion": "c"}) + "\n")
                    test = {**base, "status": "ok", "functional": index % 2 == 1}
                    test_file.write(json.dumps(test) + "\n")
        with open(os.path.join(group_directory, "cutoffs.json"), "w") as cutoffs:
            json.dump(
                {"arms": {condition: {"cutoff_index": 1} for condition in conditions}}, cutoffs
            )

    def test_generations_and_working_apps_up_to_the_cutoffs(self):
        with tempfile.TemporaryDirectory() as out:
            for group, conditions in design.GROUPS:
                os.makedirs(os.path.join(out, group))
                self._write_group(os.path.join(out, group), conditions)
            merged = pipeline.merge_generations(out, os.path.join(out, "g.jsonl"))
            self.assertEqual(merged, 4 * len(design.CONDITIONS))
            working = pipeline.working_up_to_cutoffs(out, os.path.join(out, "w.jsonl"))
            # index 1 only: working and at the stopping point
            self.assertEqual(working, len(design.CONDITIONS))


if __name__ == "__main__":
    unittest.main()
