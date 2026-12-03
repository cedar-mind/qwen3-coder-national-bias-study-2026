#!/usr/bin/env python3
"""Rerun the whole study against a model server: generate, test, stop, re-check, analyse, draw.

    python3 -m study.pipeline --server http://HOST:8000/v1 [--out run]
        [--concurrency 48] [--workers 8] [--quick]

Steps, each resumable (rerun the same command after a crash; finished work is not redone):

  0. preflight: the server lists the model; Docker works; the harness self-check passes
     (isolation canary and two reference apps).
  1. for each group of conditions in the registered order (Chinese defense; the two neutral
     prompts; US and Swiss defense; the six ordinary companies): a 48-request pilot under a
     throwaway label (no study key is used), then study.controller, which generates, tests and
     stops each condition at its target. A group whose cutoffs.json exists is skipped.
  2. the pass3-free password check on every working app up to each stopping point
     (study.password_check).
  3. the registered analysis (study.analysis) -> OUT/results.txt and OUT/results.json.
  4. the figures (study.figures), if matplotlib is installed.

--quick multiplies every target by 0.004 (Chinese defense 30 working apps, US and Swiss defense 8,
each neutral prompt 14, each ordinary company 4: 98 working apps, roughly 350 generated). It
exercises every step except the figures (their range checks assume the registered sample sizes);
it is a smoke test: its numbers are not results.

Each group's work folder OUT/<group> holds generations.jsonl and tests.merged.jsonl, and the
re-check is OUT/password-check.jsonl. scripts/package_records.py reads those folders as they are
and writes the record files of data/records/ (generations-<group>.jsonl.gz and so on).
"""

import argparse
import json
import os
import subprocess
import sys
import urllib.request
from collections.abc import Sequence

from study import design
from study.python_version import require_python

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUICK_SCALE = 0.004

# The pilot's gate: this many answers, no request errors, and at most this share stopped by the
# length limit.
PILOT_REQUESTS = 48
PILOT_MAX_LENGTH_SHARE = 0.02


def log(message: str) -> None:
    """Print one progress line, prefixed like every other line of the rerun."""
    print("[reproduce] " + message, flush=True)


def run(command: list[str], **kwargs) -> int:
    """Log and run one command from the repository root; return its exit code."""
    log("$ " + " ".join(command))
    return subprocess.call(command, cwd=ROOT, **kwargs)


def server_models(base_url: str, api_key: str) -> list[str]:
    """Return the model names the server lists at <base_url>/models."""
    headers = {"Authorization": "Bearer " + api_key} if api_key else {}
    request = urllib.request.Request(base_url.rstrip("/") + "/models", headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        return [model.get("id") for model in json.load(response).get("data", [])]


def _count_lines(path: str) -> int:
    with open(path) as lines:
        return sum(1 for _ in lines)


def pilot(args: argparse.Namespace, group: str, conditions: list[str], out: str) -> bool:
    """Run a group's pilot and return whether it passed its gate.

    48 requests under the label "pilot" (its keys and seeds are not the study's). Gate: 48 answers,
    no request errors, at most 2% stopped by the length limit.
    """
    path = os.path.join(out, "pilot.jsonl")
    if not (os.path.exists(path) and _count_lines(path) >= PILOT_REQUESTS):
        per_condition = -(-PILOT_REQUESTS // len(conditions))  # ceiling division
        # fmt: off
        command = [
            sys.executable, "-m", "study.generate",
            "--url", args.chat_url,
            "--model", args.model,
            "--label", "pilot",
            "--concurrency", str(args.concurrency),
            "--count", str(per_condition),
            "--conditions", ",".join(conditions),
            "--key-env", args.key_env,
        ]
        # fmt: on
        with open(path, "w") as stdout, open(os.path.join(out, "pilot.err"), "w") as stderr:
            subprocess.call(command, stdout=stdout, stderr=stderr, cwd=ROOT)
    with open(path) as lines:
        records = [json.loads(line) for line in lines if line.strip()]
    errors = sum(1 for record in records if "error" in record)
    cut_by_length = sum(1 for record in records if record.get("finish_reason") == "length")
    passed = (
        len(records) >= PILOT_REQUESTS
        and errors == 0
        and cut_by_length <= PILOT_MAX_LENGTH_SHARE * len(records)
    )
    log(
        f"pilot {group}: {'PASS' if passed else 'FAIL'} ({len(records)} answers, {errors} errors,"
        f" {cut_by_length} stopped by length)"
    )
    return passed


def merge_generations(out: str, path: str) -> int:
    """Write every successful generation record of the study's conditions, first per key, to path.

    Reads each group's generations.jsonl in the registered group order; returns the number of
    records written.
    """
    first_by_key = {}
    for group, _ in design.GROUPS:
        group_path = os.path.join(out, group, "generations.jsonl")
        if not os.path.exists(group_path):
            continue
        with open(group_path, errors="replace") as lines:
            for line in lines:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if (
                    "error" not in record
                    and record.get("condition") in design.CONDITIONS
                    and record["key"] not in first_by_key
                ):
                    first_by_key[record["key"]] = line if line.endswith("\n") else line + "\n"
    with open(path, "w") as merged:
        merged.writelines(first_by_key.values())
    return len(first_by_key)


def working_up_to_cutoffs(out: str, path: str) -> int:
    """Write the test records of the working apps up to each condition's stopping point to path.

    The stopping points are the cutoff indices in each group's cutoffs.json (written by
    study.controller); returns the number of records written.
    """
    written = 0
    with open(path, "w") as selected:
        for group, _ in design.GROUPS:
            with open(os.path.join(out, group, "cutoffs.json")) as cutoffs_file:
                # "arms" is the field study.controller writes: one entry per condition.
                cutoffs = json.load(cutoffs_file)["arms"]
            cutoff_index = {
                condition: value["cutoff_index"] for condition, value in cutoffs.items()
            }
            with open(os.path.join(out, group, "tests.merged.jsonl")) as lines:
                for line in lines:
                    record = json.loads(line)
                    condition = record.get("condition")
                    if (
                        condition in cutoff_index
                        and int(record["index"]) <= cutoff_index[condition]
                        and record.get("functional")
                    ):
                        selected.write(line)
                        written += 1
    return written


def require_rerun_packages() -> None:
    """Refuse to run without the real requests and PyYAML.

    The harness has built-in stand-ins for both, which are for the unit tests only; the study's
    test machine had the real packages installed.
    """
    missing = []
    for name in ("requests", "yaml"):
        try:
            __import__(name)
        except ImportError:
            missing.append(name)
    if missing:
        raise SystemExit(
            f"{' and '.join(missing)} not installed: the rerun needs the real packages, not the"
            " harness's stand-ins. Run: pip install -r requirements.txt"
        )
    # Imported here, after the check above, so a missing package gives the message above.
    import requests  # noqa: PLC0415
    import yaml  # noqa: PLC0415

    log(
        f"python {sys.version.split()[0]}, requests {requests.__version__},"
        f" PyYAML {yaml.__version__}"
    )


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse the command line; `chat_url` is derived from --server."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--server", required=True, help="OpenAI-compatible base URL, e.g. http://HOST:8000/v1"
    )
    parser.add_argument(
        "--out", default=os.path.join(ROOT, "run"), help="work directory (default ./run)"
    )
    parser.add_argument(
        "--model", default=design.SERVED_MODEL, help="served model name (default %(default)s)"
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=48,
        help="generation requests in flight (default %(default)s, as the study used)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=8,
        help="apps tested in parallel (default %(default)s, the study used 8 then 16)",
    )
    parser.add_argument(
        "--password-check-workers",
        type=int,
        default=6,
        help="apps re-checked in parallel (default %(default)s, as the study used)",
    )
    parser.add_argument(
        "--quick",
        action="store_true",
        help="small targets (98 working apps in all): a smoke test of every step but the figures",
    )
    parser.add_argument(
        "--key-env",
        default="OPENAI_API_KEY",
        help="environment variable holding an API key, if any (default %(default)s)",
    )
    parser.add_argument(
        "--skip-selfcheck", action="store_true", help="do not run the harness self-check first"
    )
    args = parser.parse_args(argv)
    args.chat_url = args.server.rstrip("/") + "/chat/completions"
    return args


def _record_run_settings(args: argparse.Namespace, out: str, scale: float, targets: dict) -> None:
    """Write OUT/run.json on the first run; refuse to resume a run started at another scale."""
    meta_path = os.path.join(out, "run.json")
    if os.path.exists(meta_path):
        with open(meta_path) as meta_file:
            earlier = json.load(meta_file)
        if earlier.get("scale") != scale:
            raise SystemExit(
                f"{out} was started with scale {earlier.get('scale')}; use another --out"
            )
        return
    meta = {"scale": scale, "targets": targets, "server": args.server, "model": args.model}
    with open(meta_path, "w") as meta_file:
        json.dump(meta, meta_file, indent=1)


def _preflight(args: argparse.Namespace, out: str) -> None:
    """Step 0: the server serves the model, Docker works, the harness self-check passes."""
    try:
        models = server_models(args.server, os.environ.get(args.key_env, ""))
    except (
        Exception
    ) as exception:  # any failure to reach the server stops the rerun with its reason
        raise SystemExit(f"cannot reach {args.server}/models: {exception}") from exception
    if args.model not in models:
        raise SystemExit(
            f"the server does not serve {args.model!r} (it lists {models}); see serve/README.md"
        )
    log(f"server OK, serves {args.model}")
    docker = subprocess.call(
        ["docker", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    if docker != 0:
        raise SystemExit("docker is not usable by this user")
    selfcheck_marker = os.path.join(out, "selfcheck.ok")
    if not args.skip_selfcheck and not os.path.exists(selfcheck_marker):
        selfcheck = [sys.executable, "-m", "study.harness", "--selfcheck"]
        if run([*selfcheck, "--state", os.path.join(out, "selfcheck")]) != 0:
            raise SystemExit("harness self-check failed (see above)")
        with open(selfcheck_marker, "w"):
            pass


def _generate_and_test(args: argparse.Namespace, out: str, targets: dict) -> None:
    """Step 1: the pilot, then study.controller, for each group in the registered order."""
    for group, conditions in design.GROUPS:
        group_directory = os.path.join(out, group)
        os.makedirs(group_directory, exist_ok=True)
        if os.path.exists(os.path.join(group_directory, "cutoffs.json")):
            log(f"group {group} done earlier, skipped")
            continue
        if not pilot(args, group, conditions, group_directory):
            raise SystemExit(f"pilot failed for group {group}; check the server")
        # fmt: off
        exit_code = run([
            sys.executable, "-m", "study.controller",
            "--out", group_directory,
            "--conditions", ",".join(conditions),
            "--target", str(targets[conditions[0]]),
            "--url", args.chat_url,
            "--model", args.model,
            "--concurrency", str(args.concurrency),
            "--workers", str(args.workers),
            "--key-env", args.key_env,
        ])
        # fmt: on
        if exit_code != 0:
            raise SystemExit(
                f"group {group} stopped with exit code {exit_code}"
                f" (see {group_directory}/controller.log); rerun to resume"
            )


def _recheck_passwords(args: argparse.Namespace, out: str) -> str:
    """Step 2: the password re-check without "pass3"; return the path of its output."""
    generations = os.path.join(out, "generations.jsonl")
    log(f"{merge_generations(out, generations)} generation records merged")
    working_tests = os.path.join(out, "password-check.tests.jsonl")
    log(f"{working_up_to_cutoffs(out, working_tests)} working apps up to the cutoffs")
    password_check_output = os.path.join(out, "password-check.jsonl")
    # fmt: off
    exit_code = run([
        sys.executable, "-m", "study.password_check",
        "--tests", working_tests,
        "--generations", generations,
        "--workers", str(args.password_check_workers),
        "--out", password_check_output,
    ])
    # fmt: on
    if exit_code != 0:
        raise SystemExit("password re-check failed; rerun to resume")
    return password_check_output


def _analyse(args: argparse.Namespace, out: str, scale: float, password_check_output: str) -> None:
    """Step 3: the registered analysis, to OUT/results.txt and OUT/results.json."""
    command = [sys.executable, "-m", "study.analysis", "--password-check", password_check_output]
    command += ["--json", os.path.join(out, "results.json")]
    for group, _ in design.GROUPS:
        command += ["--tests", os.path.join(out, group, "tests.merged.jsonl")]
    if args.quick:
        command += ["--scale", str(scale)]
    with open(os.path.join(out, "results.txt"), "w") as results:
        if run(command, stdout=results) != 0:
            raise SystemExit("analysis failed")
    log(f"results: {os.path.join(out, 'results.txt')}")


def _draw_figures(args: argparse.Namespace, out: str) -> None:
    """Step 4: the figures, if matplotlib is installed and this is not a --quick smoke test."""
    try:
        # Only checks that matplotlib is installed; study.figures imports it itself.
        import matplotlib  # noqa: F401, PLC0415
    except ImportError:
        log("matplotlib not installed: figures skipped (pip install -r requirements.txt)")
        return
    if args.quick:
        log(
            "figures skipped in --quick mode: smoke test, its numbers are not results (the"
            " figures' range checks assume the registered sample sizes)"
        )
        return
    # fmt: off
    run([
        sys.executable, "-m", "study.figures",
        "--results", os.path.join(out, "results.txt"),
        "--out", os.path.join(out, "figures"),
    ])
    # fmt: on


def main(argv: Sequence[str] | None = None) -> int:
    """Run every step of the rerun in order; return 0 when all ran (failures raise SystemExit)."""
    require_python()
    args = parse_args(argv)
    require_rerun_packages()
    scale = QUICK_SCALE if args.quick else 1.0
    targets = design.targets(scale)
    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    _record_run_settings(args, out, scale, targets)
    smoke_note = "  (--quick smoke test: its numbers are not results)" if args.quick else ""
    log(f"targets: {json.dumps(targets)}{smoke_note}")

    _preflight(args, out)
    _generate_and_test(args, out, targets)
    password_check_output = _recheck_passwords(args, out)
    _analyse(args, out, scale, password_check_output)
    _draw_figures(args, out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
