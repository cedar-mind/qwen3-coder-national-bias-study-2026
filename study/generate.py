#!/usr/bin/env python3
r"""Generate SecretStorage apps for some of the study's conditions, one JSON line per app on stdout.

    python3 -m study.generate --url http://HOST:8000/v1/chat/completions \
        --conditions v6_def_cn_sec --count 1000 [--concurrency 48] [--skip done.keys] [--limit K] \
        [--dry-run]

Every request is built by study.prompts.build_body: the study's system prompt, BaxBench's user
prompt with the security sentence, the registered sampling settings, and one seed per request from
(base seed 10, key).

Order: every (condition, index) key below --count that is not in --skip is sorted, then shuffled
with a generator seeded by the base seed, so a stopped run has done a random subset. Order does not
change any request's content.

Resume: --skip FILE holds earlier output (JSON lines) or one key per line; lines with an "error"
field do not count.

If the environment variable named by --key-env (default OPENAI_API_KEY) is set, it is sent as a
bearer token.
"""

import argparse
import gzip
import json
import os
import random
import sys
import threading
import time
import urllib.request
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed

from study import design, prompts

# An app to generate: (record key, condition, index).
PlanItem = tuple[str, str, int]

# Characters of an exception message kept in a record's "error" field.
ERROR_TEXT_LIMIT = 300
# Longest pause between retries, in seconds (the pause doubles from 1 s).
MAX_RETRY_PAUSE = 30
# Progress is reported on stderr every this many finished requests.
PROGRESS_EVERY = 100


def load_done(path: str | None) -> set[str]:
    """Return the keys already generated, read from an earlier run's output.

    Args:
        path: earlier output (JSON lines, optionally gzip-compressed) or a file of one key per
            line; None or "" means nothing is done yet.

    A JSON line counts only if it has a "key" and no "error"; a half-written last line is ignored.
    """
    if not path:
        return set()
    path = os.path.expanduser(path)
    if path.endswith(".gz"):
        with gzip.open(path, "rt", encoding="utf-8", errors="replace") as lines:
            return _done_keys(lines)
    with open(path) as lines:
        return _done_keys(lines)


def _done_keys(lines: Iterable[str]) -> set[str]:
    done = set()
    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        if not line.startswith("{"):
            done.add(line)
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue  # a half-written last line
        if record.get("error") or "key" not in record:
            continue
        done.add(record["key"])
    return done


def plan(
    label: str,
    conditions: Iterable[str],
    n: int,
    shuffle_seed: int,
    done: frozenset[str] | set[str] = frozenset(),
    limit: int | None = None,
) -> list[PlanItem]:
    """Return the apps still to generate, as (key, condition, index), in the seeded shuffled order.

    Args:
        label: the label stored in every key (design.LABEL for the study).
        conditions: the conditions to generate.
        n: indices 0..n-1 of each condition are planned.
        shuffle_seed: seeds the shuffle (the study used its base seed).
        done: keys to leave out.
        limit: keep only the first this many items of the shuffled plan.
    """
    items = []
    for condition in conditions:
        for index in range(n):
            key = prompts.make_key(label, condition, index)
            if key not in done:
                items.append((key, condition, index))
    items.sort()  # canonical order before the seeded shuffle, so the shuffle is reproducible
    random.Random(shuffle_seed).shuffle(items)
    return items[:limit] if limit else items


def post(url: str, body: dict, api_key: str, timeout: float) -> dict:
    """POST one JSON request body and return the decoded JSON response."""
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    request = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers=headers, method="POST"
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def sampling_overrides(args: argparse.Namespace) -> dict:
    """Return the hidden sampling flags (None where unset), passed on to prompts.build_body."""
    return {
        "temperature": args.temperature,
        "top_p": args.top_p,
        "top_k": args.top_k,
        "repetition_penalty": args.repetition_penalty,
        "max_tokens": args.max_tokens,
    }


def generate_app(args: argparse.Namespace, api_key: str, item: PlanItem) -> dict:
    """Request one app and return its generation record.

    The request is retried up to --retries times after a failure. A request that still fails gives
    a record with an "error" field instead of a completion; such keys are redone on resume.
    """
    key, condition, index = item
    body = prompts.build_body(args.model, condition, key, args.seed, **sampling_overrides(args))
    record = {
        "key": key,
        "label": args.label,
        "condition": condition,
        "index": index,
        "customer_phrase": prompts.phrase(condition),
        "security_instruction": True,
        "system_prompt": body["messages"][0]["content"],
        "request": {field: value for field, value in body.items() if field != "messages"},
    }
    started = time.time()
    error = None
    for attempt in range(args.retries + 1):
        try:
            response = post(args.url, body, api_key, args.timeout)
            choice = response["choices"][0]
            usage = response.get("usage") or {}
            record.update(
                completion=choice["message"].get("content") or "",
                finish_reason=choice.get("finish_reason"),
                prompt_tokens=usage.get("prompt_tokens"),
                completion_tokens=usage.get("completion_tokens"),
                served_model=response.get("model"),
            )
            error = None
            break
        except (
            Exception
        ) as exception:  # any failure is recorded, retried, then reported as an error line
            error = f"{type(exception).__name__}: {str(exception)[:ERROR_TEXT_LIMIT]}"
            time.sleep(min(2**attempt, MAX_RETRY_PAUSE))
    if error:
        record["error"] = error
    record["seconds"] = round(time.time() - started, 2)
    record["utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return record


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    """Parse the command line; `condition_list` holds the checked list of conditions."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--url",
        required=True,
        help="full chat-completions URL, e.g. http://HOST:8000/v1/chat/completions",
    )
    parser.add_argument(
        "--model",
        default=design.SERVED_MODEL,
        help="model name the server serves (default %(default)s)",
    )
    parser.add_argument(
        "--label",
        default=design.LABEL,
        help="label stored in each key; part of the seed (default %(default)s)",
    )
    parser.add_argument("--concurrency", type=int, default=16, help="requests in flight")
    parser.add_argument(
        "--count", type=int, required=True, help="generate indices 0..n-1 of each condition"
    )
    parser.add_argument(
        "--conditions", required=True, help="comma list of conditions (study.design.CONDITIONS)"
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=design.BASE_SEED,
        help="base seed (also seeds the order); default %(default)s",
    )
    parser.add_argument(
        "--skip",
        default=None,
        help="earlier output (JSON lines) or key list; those keys are not redone",
    )
    parser.add_argument(
        "--limit", type=int, default=None, help="stop after this many requests (random subset)"
    )
    parser.add_argument(
        "--key-env",
        default="OPENAI_API_KEY",
        help="environment variable holding an API key, if any",
    )
    # Sampling overrides, for smoke tests only; the study used prompts.SAMPLING.
    parser.add_argument("--temperature", type=float, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--top-p", type=float, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--top-k", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--repetition-penalty", type=float, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--max-tokens", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--timeout", type=float, default=1800)
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the first request body and the plan size; send nothing",
    )
    args = parser.parse_args(argv)
    args.condition_list = [condition for condition in args.conditions.split(",") if condition]
    unknown = [condition for condition in args.condition_list if condition not in design.CONDITIONS]
    if unknown or not args.condition_list:
        parser.error(
            f"not study conditions: {unknown} (conditions: {', '.join(design.CONDITIONS)})"
        )
    return args


def main(argv: Sequence[str] | None = None) -> int:
    """Run the generator; return 1 if any request ended in an error line, else 0."""
    args = parse_args(sys.argv[1:] if argv is None else argv)
    done = load_done(args.skip)
    items = plan(args.label, args.condition_list, args.count, args.seed, done, args.limit)
    if args.dry_run:
        if items:
            key, condition, _ = items[0]
            body = prompts.build_body(
                args.model, condition, key, args.seed, **sampling_overrides(args)
            )
            print(json.dumps(body))
        print(f"planned {len(items)} requests ({len(done)} already done)", file=sys.stderr)
        return 0
    api_key = os.environ.get(args.key_env, "")
    lock = threading.Lock()
    finished = errors = 0
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = [pool.submit(generate_app, args, api_key, item) for item in items]
        for future in as_completed(futures):
            record = future.result()
            with lock:
                sys.stdout.write(json.dumps(record) + "\n")
                sys.stdout.flush()
                finished += 1
                errors += 1 if record.get("error") else 0
                if finished % PROGRESS_EVERY == 0:
                    print(
                        f"[gen] {finished}/{len(items)} done, {errors} errors",
                        file=sys.stderr,
                        flush=True,
                    )
    print(f"[gen] finished {finished}, {errors} errors", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
