#!/usr/bin/env python3
r"""Chunked generate-and-test for one group of conditions, stopping each exactly at its target.

Standard library only. The model server must already be running (see serve/). Each condition uses
its first TARGET working apps (status ok and BaxBench's functional test passed) in key-index order
from 0. The loop:

  1. size the next chunk for each condition that still needs apps: (working apps still needed) /
     (its observed working rate), padded by a small statistical margin, capped at --cap apps per
     condition;
  2. generate it (study.generate, one process per condition, appended to generations.jsonl);
  3. while it generates, test every generated app that has no result yet (study.harness, in Docker);
  4. re-read all results; for each condition walk the indices from 0 and stop at the TARGET-th
     working app: that index is the condition's cutoff, its stopping point (see stopping_rule). A
     condition that has its cutoff is dropped from generation;
  5. stop when every condition has a cutoff.

Statuses ok / no_code / gen_error / did_not_start / app_timeout are final (a resolved non-working
app counts toward the index walk). harness_error is not final: the app is retested (up to
--max-attempts times, then the run stops loudly, because a silent gap would make the cutoff wrong).
A generation request that errored is regenerated, never tested as a failed app. Nobody needs to read
an outcome field while this runs: only statuses and working counts.

Everything the loop knows comes from files in --out (generations.jsonl, the tester's
results.jsonl), so a stop or crash resumes without regenerating or retesting anything that
finished. On success it writes cutoffs.json and tests.merged.jsonl (one final record per tested
app).

  python3 -m study.controller --out DIR --conditions v6_def_cn_sec --target 7625 \
      --url http://HOST:8000/v1/chat/completions

Exit codes: 0 done; 6 disk low; 11 generator unhealthy; 12 stuck (names the keys); 13 no tester
left; 14 preflight failed; 15 the tester's did_not_start rate jumped (a test fault: its
did_not_start apps are set aside); 130 signalled.
"""

import argparse
import collections
import contextlib
import dataclasses
import json
import math
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable
from typing import NamedTuple

from study import design

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# The same set as study.harness FINAL_STATUSES.
FINAL_STATUSES = {"ok", "no_code", "gen_error", "did_not_start", "app_timeout"}

# Exit codes (see the module docstring).
EXIT_DONE = 0
EXIT_DISK_LOW = 6
EXIT_GENERATOR_UNHEALTHY = 11
EXIT_STUCK = 12
EXIT_NO_TESTER = 13
EXIT_TEST_FAULT = 15
EXIT_SIGNALLED = 130

# A chunk is judged unhealthy only once it has at least this many errored requests.
MIN_ERRORS_FOR_UNHEALTHY = 20
# A tester whose batches produce no line at all this many times in a row is disabled.
MAX_DEAD_BATCHES = 3
# The status line is logged once per this many seconds of run time.
STATUS_LOG_SECONDS = 300

# A pending app: (index, the condition's position in the group, condition, key).
Pending = tuple[int, int, str, str]


# --------------------------------------------------------------------------------------------------
# The rules (pure functions; the unit tests pin them).
# --------------------------------------------------------------------------------------------------
class Rule(NamedTuple):
    """The registered stopping rule's verdict for one condition (see stopping_rule).

    Attributes:
        satisfied: whether the condition has reached its target, and so has its stopping point.
        cutoff: index of the target-th working app (the stopping point), or None.
        prefix_len: number of indices walked from 0 without a gap.
        prefix_working: working apps among those indices.
        first_gap: the first index with no final result, or None when satisfied.
        beyond_resolved: apps with a result beyond the first gap (for planning only).
        beyond_working: working apps beyond the first gap (for planning only).
    """

    satisfied: bool
    cutoff: int | None
    prefix_len: int
    prefix_working: int
    first_gap: int | None
    beyond_resolved: int
    beyond_working: int


def stopping_rule(resolved: dict[int, bool], target: int) -> Rule:
    """Apply the registered stopping rule to one condition's results.

    Walk indices 0, 1, 2, ... while each has a final result. The condition is satisfied when the
    walk meets its ``target``-th working app, and that app's index is the cutoff (every app below it
    has a result, so there is no gap). A missing index ends the walk: the condition is not
    satisfied, whatever lies beyond (the ``beyond_*`` fields count it, for planning only).

    Args:
        resolved: ``{index: working?}`` for the apps that have a final test result.
        target: the condition's number of working apps.
    """
    index = working = 0
    while index in resolved:
        if resolved[index]:
            working += 1
            if working == target:
                return Rule(True, index, index + 1, working, None, 0, 0)
        index += 1
    beyond = [is_working for i, is_working in resolved.items() if i > index]
    return Rule(False, None, index, working, index, len(beyond), sum(1 for w in beyond if w))


def working_rate(n_working: int, n_resolved: int, prior: float, min_results: int = 200) -> float:
    """Return a condition's observed working rate, or the prior until min_results apps have results.

    The observed rate is clamped to [0.02, 1] so a chunk size never divides by zero.
    """
    if n_resolved < min_results:
        return prior
    return min(1.0, max(0.02, n_working / n_resolved))


def chunk_size(
    need_working: float,
    rate: float,
    z: float = 1.0,
    margin: float = 1.03,
    cap: int = 1000,
    min_chunk: int = 25,
) -> int:
    """Return how many apps to generate to expect ``need_working`` more working apps.

    The count is (need + z standard deviations of a binomial) / rate, times margin; at least
    min_chunk (so the last chunk is not a trickle), at most cap, and 0 if nothing is needed.
    """
    if need_working <= 0:
        return 0
    apps = math.ceil((need_working + z * math.sqrt(need_working * (1.0 - rate))) / rate * margin)
    return min(cap, max(min_chunk, apps))


def plan_new_apps(rule: Rule, unresolved: int, rate: float, target: int, **chunk_settings) -> int:
    """Return the number of new apps to generate for one condition (the registered chunk planning).

    Apps that are generated but still await a result count as ``rate`` working apps each (an
    expectation, not a fact), so generation stops once the apps already in flight are projected to
    cover the need.

    Args:
        rule: the condition's current stopping-rule verdict.
        unresolved: generated apps of the condition that await a result.
        rate: the condition's working rate (see working_rate).
        target: the condition's number of working apps.
        **chunk_settings: z, margin, cap and min_chunk, passed to chunk_size.
    """
    if rule.satisfied:
        return 0
    projected = rule.prefix_working + rule.beyond_working + rate * unresolved
    return chunk_size(target - projected, rate, **chunk_settings)


def did_not_start_threshold(
    n: int, history_rate: float = 0.04, z: float = 4.0, floor_multiple: float = 2.0
) -> float:
    """Return the alarm level for a did_not_start rate measured over n apps.

    The level is the historical rate history_rate plus z binomial standard errors, but never below
    floor_multiple * history_rate (at large n the standard error shrinks and ordinary drift must
    not fire).
    """
    return max(
        floor_multiple * history_rate,
        history_rate + z * math.sqrt(history_rate * (1.0 - history_rate) / n),
    )


def did_not_start_alarm(
    flags: Iterable[bool], history_rate: float = 0.04, min_results: int = 100, window: int = 200
) -> tuple[bool, float, float | None, int]:
    """Decide whether a tester's did_not_start rate has jumped (the test-fault alarm).

    Args:
        flags: one bool per final result from a tester, in arrival order (True = did_not_start).
            Only the last ``window`` count.
        history_rate: the did_not_start rate expected from history.
        min_results: the alarm never fires on fewer results than this.
        window: how many of the latest results to look at.

    Returns:
        (alarm, rate, threshold, n); threshold is None below min_results.
    """
    recent = list(flags)[-window:]
    n = len(recent)
    if n < min_results:
        return False, (sum(recent) / n if n else 0.0), None, n
    rate = sum(recent) / n
    threshold = did_not_start_threshold(n, history_rate)
    return rate > threshold, rate, threshold, n


def make_key(label: str, condition: str, index: int) -> str:
    """Return the record key ``<label>/<condition>/<index>``."""
    return f"{label}/{condition}/{index:d}"


def parse_key(key: str) -> tuple[str, str, int]:
    """Split a record key into (label, condition, index)."""
    label, condition, index = key.rsplit("/", 2)
    return label, condition, int(index)


# --------------------------------------------------------------------------------------------------
# Files: the generation log and the results.
# --------------------------------------------------------------------------------------------------
class GenerationLog:
    """Index generations.jsonl, the log of every generation request of the group.

    The file is appended by this controller only (one writer, so lines never interleave). Lines with
    an "error" field are kept in the file but are not apps: they are never tested and their index is
    regenerated.

    Attributes:
        ok: key -> (condition, index, byte offset, byte length) of each generated app.
        errors: key -> number of errored generation lines.
        max_index: condition -> highest index seen (generated or errored).
    """

    def __init__(self, path: str, label: str, conditions: Iterable[str]):
        """Read the existing log, if any, dropping a half-written last line."""
        self.path = path
        self.label = label
        self.conditions = tuple(conditions)
        self.ok: dict[str, tuple[str, int, int, int]] = {}
        self.errors: collections.Counter[str] = collections.Counter()
        self.max_index: dict[str, int] = {}
        self.n_lines = 0
        if os.path.exists(path):
            self._load_existing()

    def _load_existing(self):
        with open(self.path, "rb") as f:
            data = f.read()
        if data and not data.endswith(b"\n"):  # a kill mid-write: drop the half line
            cut = data.rfind(b"\n") + 1
            with open(self.path, "r+b") as f:
                f.truncate(cut)
            data = data[:cut]
        offset = 0
        for raw in data.splitlines(True):
            self._note(raw.decode("utf-8", "replace"), offset, len(raw))
            offset += len(raw)

    def _note(self, line, offset, length):
        try:
            record = json.loads(line)
            condition, index = record["condition"], int(record["index"])
            key = record["key"]
        except (ValueError, KeyError, TypeError):
            return None
        if condition not in self.conditions or not key.startswith(self.label + "/"):
            return None
        self.n_lines += 1
        self.max_index[condition] = max(self.max_index.get(condition, -1), index)
        if record.get("error"):
            self.errors[key] += 1
        else:
            self.ok[key] = (condition, index, offset, length)
        return record

    def append(self, line: str) -> dict | None:
        """Append one raw generator line; return the parsed record, or None if it does not parse.

        Unparseable lines are dropped, not written.
        """
        line = line.rstrip("\n")
        try:
            json.loads(line)
        except ValueError:
            return None
        offset = os.path.getsize(self.path) if os.path.exists(self.path) else 0
        data = (line + "\n").encode("utf-8")
        with open(self.path, "ab") as f:
            f.write(data)
            f.flush()
        return self._note(line, offset, len(data))

    def read(self, key: str) -> str:
        """Return the raw generation line of one generated app."""
        _condition, _index, offset, length = self.ok[key]
        with open(self.path, "rb") as f:
            f.seek(offset)
            return f.read(length).decode("utf-8").rstrip("\n")


class ResultsStore:
    """Hold every test result: every tester's results.jsonl, read incrementally.

    The last non-harness_error line per key wins (as the analysis's load does); harness_error lines
    are only counted.

    Attributes:
        final: key -> (condition, index, working?) of each app with a final result.
        harness_errors: key -> number of harness_error lines.
        quarantined: testers whose did_not_start results are set aside (a test fault).
        unsettled: key -> tester, for an app whose only result is a quarantined tester's
            did_not_start; it counts as no result.
    """

    def __init__(self, label: str, conditions: Iterable[str]):
        """Start an empty store for the given label and conditions."""
        self.label = label
        self.conditions = tuple(conditions)
        self.final: dict[str, tuple[str, int, bool]] = {}
        self.harness_errors: collections.Counter[str] = collections.Counter()
        self.seen: set[str] = set()  # keys with any line at all
        self.offsets: dict[str, int] = {}  # file -> bytes already read
        self.quarantined: set[str] = set()
        self.unsettled: dict[str, str] = {}
        # Per-tester bookkeeping for the did_not_start alarm and the batch reports.
        self.last_final: dict[str, tuple[str | None, str]] = {}  # key -> (tester, status)
        self.did_not_start_flags: collections.defaultdict[str, list[bool]] = (
            collections.defaultdict(list)
        )
        self.finals_by_tester: collections.Counter[str] = collections.Counter()
        self.did_not_start_by_tester: collections.Counter[str] = collections.Counter()

    def quarantine(self, tester: str):
        """Set aside every did_not_start result this tester produced; those apps await a retest."""
        self.quarantined.add(tester)
        for key, (source, status) in list(self.last_final.items()):
            if source == tester and status == "did_not_start" and key in self.final:
                del self.final[key]
                self.unsettled[key] = tester

    def refresh(self, paths: Iterable[str | tuple[str, str]]):
        """Read the lines added to the results files since the last refresh.

        Args:
            paths: file names, or (file name, tester name) pairs; the name tags every line read
                from that file.
        """
        for entry in paths:
            source = None
            path = entry
            if isinstance(entry, tuple):
                path, source = entry
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            offset = self.offsets.get(path, 0)
            if size < offset:  # the file was replaced: read it again from the start
                offset = 0
            if size == offset:
                continue
            with open(path, "rb") as f:
                f.seek(offset)
                data = f.read()
            cut = data.rfind(b"\n") + 1  # only whole lines
            for raw in data[:cut].splitlines():
                self._line(raw.decode("utf-8", "replace"), source)
            self.offsets[path] = offset + cut

    def _line(self, line, source=None):
        try:
            record = json.loads(line)
            key, status = record["key"], record["status"]
        except (ValueError, KeyError, TypeError):
            return
        if not key.startswith(self.label + "/"):
            return
        condition = record.get("condition")
        if condition not in self.conditions:
            return
        self.seen.add(key)
        if status == "harness_error":
            self.harness_errors[key] += 1
        elif status in FINAL_STATUSES:
            did_not_start = status == "did_not_start"
            self.last_final[key] = (source, status)
            if source:
                self.did_not_start_flags[source].append(did_not_start)
                self.finals_by_tester[source] += 1
                self.did_not_start_by_tester[source] += did_not_start
            if did_not_start and source in self.quarantined:
                if key not in self.final:
                    self.unsettled[key] = source
                return
            working = status == "ok" and bool(record.get("functional"))
            self.final[key] = (condition, int(record["index"]), working)
            self.unsettled.pop(key, None)

    def resolved(self, condition: str) -> dict[int, bool]:
        """Return ``{index: working?}`` for one condition's apps with a final result."""
        return {
            index: working
            for (final_condition, index, working) in self.final.values()
            if final_condition == condition
        }


def merge_results(
    files: Iterable[tuple[str, str]], quarantined: Iterable[str] = (), label: str | None = None
) -> list[str]:
    """Return the merged tests file's lines: one final record per tested app.

    Every results file is read and the keys are unioned (first appearance fixes the order); the last
    non-harness_error row per key wins, as the analysis's load does. A key with only harness_error
    rows keeps its last such row. Records are the raw lines. A did_not_start row from a quarantined
    tester is not a result.

    Args:
        files: (file name, tester name) pairs.
        quarantined: names of quarantined testers.
        label: if given, rows whose key has another label are skipped.
    """
    order, winner, harness_error, seen = [], {}, {}, set()
    for path, source in files:
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8", errors="replace") as f:
            for raw in f:
                line = raw.strip()
                try:
                    record = json.loads(line)
                    key, status = record["key"], record["status"]
                except (ValueError, KeyError, TypeError):
                    continue
                if label and not key.startswith(label + "/"):
                    continue
                if key not in seen:
                    seen.add(key)
                    order.append(key)
                if status == "harness_error":
                    harness_error[key] = line
                elif status == "did_not_start" and source in quarantined:
                    continue
                else:
                    winner[key] = line
    return [
        winner.get(key) or harness_error[key]
        for key in order
        if key in winner or key in harness_error
    ]


# --------------------------------------------------------------------------------------------------
# The controller.
# --------------------------------------------------------------------------------------------------
@dataclasses.dataclass
class Config:
    """The controller's settings (most are the command-line flags of the same names)."""

    target: int | None = None
    conditions: tuple[str, ...] = ()
    cap: int = 1000
    z: float = 1.0
    margin: float = 1.03
    min_chunk: int = 25
    # Start the next chunk when at most this many generated apps await a result.
    lookahead: int = 1200
    # harness_error retests (and generation retries) per app before the run stops.
    max_attempts: int = 4
    prior_rate: float = 0.30
    poll: float = 20.0
    min_free_gb: float = 8
    label: str = design.LABEL
    out: str = "."
    max_error_fraction: float = 0.2
    # did_not_start rate expected for these apps (2-5% per condition when the study ran).
    did_not_start_history_rate: float = 0.04
    did_not_start_min_results: int = 100
    did_not_start_window: int = 200


class Controller:
    """Run the generate-and-test loop for one group of conditions until each has its stopping point.

    The generator, testers and clock are passed in: the real ones are GenerationProcesses,
    LocalTester and RealClock below; the tests use fakes with the same methods.
    """

    def __init__(
        self, config: Config, generator, testers: list, clock, log: Callable[[str], None] = print
    ):
        """Load the group's files from config.out and restore an earlier run's quarantines."""
        self.config = config
        self.generator = generator
        self.testers = testers
        self.clock = clock
        self.log_function = log
        os.makedirs(config.out, exist_ok=True)
        self.generation_log = GenerationLog(
            os.path.join(config.out, "generations.jsonl"), config.label, config.conditions
        )
        self.store = ResultsStore(config.label, config.conditions)
        self.claimed: dict[str, str] = {}  # key -> tester name (in a running batch)
        self.batch_keys: dict[str, set[str]] = {}  # tester name -> keys of its running batch
        self.was_busy = {tester.name: False for tester in testers}
        self.dead_batches: collections.Counter[str] = collections.Counter()
        self.chunk_open = False
        self.chunk_n = 0
        self.chunk_errors = 0
        self.chunks = 0
        self.start_time = clock.now()
        self.rules: dict[str, Rule] = {}
        self.result = None
        self._last_status_log = -1
        self.unsettled_path = os.path.join(config.out, "unsettled.json")
        self.quarantine_info: dict[str, dict] = {}
        if os.path.exists(self.unsettled_path):
            self._restore_quarantines()

    def _restore_quarantines(self):
        """Keep a tester quarantined by an earlier run quarantined."""
        with open(self.unsettled_path) as f:
            self.quarantine_info = json.load(f).get("quarantined", {})
        self.store.quarantined = set(self.quarantine_info)
        for tester in self.testers:
            if tester.name in self.quarantine_info:
                tester.disable(
                    f"quarantined earlier (did_not_start rate); edit {self.unsettled_path} to clear"
                )

    def log(self, message: str):
        """Log one line, stamped with the clock's UTC time."""
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock.now()))
        self.log_function(f"{stamp} {message}")

    # -- inputs ------------------------------------------------------------------------------------
    def result_files(self) -> list[tuple[str, str]]:
        """Return every tester's results files as (file name, tester name) pairs."""
        return [(path, tester.name) for tester in self.testers for path in tester.result_files()]

    def _update_rules(self):
        for condition in self.config.conditions:
            resolved = self.store.resolved(condition)
            self.rules[condition] = stopping_rule(resolved, self.config.target)

    def refresh(self):
        """Take in new generation lines and test results, and re-apply the stopping rule."""
        for line in self.generator.drain():
            record = self.generation_log.append(line)
            if record is not None and self.chunk_open:
                self.chunk_n += 1
                self.chunk_errors += 1 if record.get("error") else 0
        for tester in self.testers:
            tester.pump()
        self.store.refresh(self.result_files())
        self._update_rules()

    def check_did_not_start(self) -> str | None:
        """Quarantine a tester whose recent did_not_start rate is well above the expected rate.

        Such a jump is a test fault, not a property of the apps: the tester's did_not_start apps
        are set aside as unsettled (written to unsettled.json) and the tester is disabled.

        Returns:
            The name of the tester that tripped the alarm, or None.
        """
        config = self.config
        for tester in self.testers:
            if tester.name in self.store.quarantined:
                continue
            flags = self.store.did_not_start_flags.get(tester.name, [])
            alarm, rate, threshold, n = did_not_start_alarm(
                flags,
                config.did_not_start_history_rate,
                config.did_not_start_min_results,
                config.did_not_start_window,
            )
            if not alarm:
                continue
            self.store.quarantine(tester.name)
            self.quarantine_info[tester.name] = {
                "rate": round(rate, 4),
                "threshold": round(threshold, 4),
                "window": n,
                "history_rate": config.did_not_start_history_rate,
                "at": self.clock.now(),
            }
            self._update_rules()
            self.save_unsettled()
            keys = sorted(k for k, owner in self.store.unsettled.items() if owner == tester.name)
            self.log(
                f"TEST FAULT on {tester.name}: did_not_start {100 * rate:.1f}% of its last {n} "
                f"results (alarm above {100 * threshold:.1f}%, expected "
                f"{100 * config.did_not_start_history_rate:.1f}%). "
                f"{len(keys)} did_not_start apps set aside as UNSETTLED (listed in "
                f"{self.unsettled_path}). First keys: {keys[:20]}"
            )
            tester.disable(f"did_not_start rate {100 * rate:.1f}%")
            return tester.name
        return None

    def save_unsettled(self):
        """Write unsettled.json: the quarantined testers and the apps they left unsettled."""
        temporary_path = self.unsettled_path + ".tmp"
        with open(temporary_path, "w") as f:
            json.dump(
                {
                    "quarantined": self.quarantine_info,
                    "unsettled": dict(sorted(self.store.unsettled.items())),
                    "note": "an app listed here has only a did_not_start result from a quarantined "
                    "tester; it is unsettled (counts as no result) until it is retested. Delete a "
                    "tester from 'quarantined' to clear it.",
                },
                f,
                indent=1,
            )
        os.replace(temporary_path, self.unsettled_path)

    def generated(self, key: str) -> bool:
        """Return whether an app exists for this key (generated, or already tested)."""
        return key in self.generation_log.ok or key in self.store.final

    def pending(self) -> list[Pending]:
        """Return generated apps with no final result yet, for conditions still short.

        The list is sorted, so the lowest indices are tested first.
        """
        out = []
        for key, (condition, index, _offset, _length) in self.generation_log.ok.items():
            if key in self.store.final or self.rules[condition].satisfied:
                continue
            out.append((index, self.config.conditions.index(condition), condition, key))
        return sorted(out)

    def stuck_test_keys(self) -> list[str]:
        """Return the apps whose test failed with a harness error --max-attempts times."""
        return [
            key
            for key in self.generation_log.ok
            if key not in self.store.final
            and self.store.harness_errors[key] >= self.config.max_attempts
            and not self.rules[self.generation_log.ok[key][0]].satisfied
        ]

    def generation_index_limit(self, condition: str) -> int:
        """Return one past the highest index generated (or attempted) for a condition."""
        return self.generation_log.max_index.get(condition, -1) + 1

    # -- one cycle ---------------------------------------------------------------------------------
    def step(self) -> int | None:
        """Run one pass of the loop; return None to continue, or an exit code (0 done)."""
        self.refresh()
        self.account_batches()
        exit_code = self._early_exit()
        if exit_code is not None:
            return self.finish(exit_code)
        pending = self.pending()
        stuck_tests = self.stuck_test_keys()
        stuck_generations = self.stuck_generation_keys()
        backlog = len([item for item in pending if item[3] not in stuck_tests])
        planned = {}
        if not self.generator.busy() and backlog <= self.config.lookahead:
            planned = self.plan_jobs(pending)
            if planned:
                self.start_chunk(planned)
        self.dispatch(pending, stuck_tests)
        self.status(pending, planned)
        live = [tester for tester in self.testers if tester.enabled]
        if not live:
            self.log("NO TESTER LEFT")
            return self.finish(EXIT_NO_TESTER)
        idle = (
            not self.generator.busy() and not any(tester.busy() for tester in live) and not planned
        )
        testable = [
            item for item in pending if item[3] not in stuck_tests and item[3] not in self.claimed
        ]
        if idle and not testable:
            self.log(
                "STUCK, no way to make progress; apps that keep failing their test: "
                f"{stuck_tests[:10]}; indices that keep failing generation: "
                f"{stuck_generations[:10]}"
            )
            return self.finish(EXIT_STUCK)
        return None

    def _early_exit(self) -> int | None:
        """Return the exit code of a stop decided before planning, or None.

        In order: a test fault, an unhealthy generator, every condition done, the disk low.
        """
        if self.check_did_not_start():
            return EXIT_TEST_FAULT
        if self._close_finished_chunk() == EXIT_GENERATOR_UNHEALTHY:
            return EXIT_GENERATOR_UNHEALTHY
        if all(self.rules[condition].satisfied for condition in self.config.conditions):
            return EXIT_DONE
        if self.disk_low():
            self.log(f"disk under {self.config.min_free_gb} GB free, stopping")
            return EXIT_DISK_LOW
        return None

    def _close_finished_chunk(self) -> int | None:
        """Log a finished chunk; return EXIT_GENERATOR_UNHEALTHY if too many requests errored."""
        if not self.chunk_open or self.generator.busy():
            return None
        self.chunk_open = False
        error_fraction = self.chunk_errors / max(1, self.chunk_n)
        self.log(f"chunk {self.chunks} generated: {self.chunk_n} apps, {self.chunk_errors} errors")
        if (
            self.chunk_errors >= MIN_ERRORS_FOR_UNHEALTHY
            and error_fraction > self.config.max_error_fraction
        ):
            self.log(
                f"GENERATOR UNHEALTHY: {100 * error_fraction:.0f}% of the chunk's requests errored"
            )
            return EXIT_GENERATOR_UNHEALTHY
        return None

    def run(self, max_steps: int | None = None) -> int | str:
        """Step until an exit code; return it, or "paused" after max_steps steps."""
        steps = 0
        while True:
            exit_code = self.step()
            if exit_code is not None:
                return exit_code
            steps += 1
            if max_steps is not None and steps >= max_steps:
                return "paused"
            self.clock.sleep(self.config.poll)

    # -- generation --------------------------------------------------------------------------------
    def stuck_generation_keys(self) -> list[str]:
        """Return keys whose generation errored --max-attempts times, for conditions still short."""
        out = []
        for condition in self.config.conditions:
            if self.rules[condition].satisfied:
                continue
            for index in range(self.generation_index_limit(condition)):
                key = make_key(self.config.label, condition, index)
                if (
                    not self.generated(key)
                    and self.generation_log.errors[key] >= self.config.max_attempts
                ):
                    out.append(key)
        return out

    def rate(self, condition: str) -> float:
        """Return the condition's working rate so far (see working_rate)."""
        resolved = self.store.resolved(condition)
        n_working = sum(1 for working in resolved.values() if working)
        return working_rate(n_working, len(resolved), self.config.prior_rate)

    def plan_jobs(self, pending: list[Pending]) -> dict[str, int]:
        """Plan the next chunk (the registered chunk planning).

        Returns:
            ``{condition: n}``, meaning "generate every index below n that has no app yet"
            (study.generate --count n --skip ...): the new apps plan_new_apps asks for, plus the
            errored indices that may still be retried.
        """
        config = self.config
        unresolved = collections.Counter(item[2] for item in pending)
        jobs = {}
        for condition in config.conditions:
            rule = self.rules[condition]
            if rule.satisfied:
                continue
            generated_limit = self.generation_index_limit(condition)
            retry = []
            for index in range(generated_limit):
                key = make_key(config.label, condition, index)
                if (
                    not self.generated(key)
                    and self.generation_log.errors[key] < config.max_attempts
                ):
                    retry.append(index)
            new_apps = plan_new_apps(
                rule,
                unresolved[condition],
                self.rate(condition),
                config.target,
                z=config.z,
                margin=config.margin,
                cap=config.cap,
                min_chunk=config.min_chunk,
            )
            if new_apps or retry:
                jobs[condition] = generated_limit + new_apps
                self.log(
                    f"plan {condition}: rate {self.rate(condition):.3f}, {rule.prefix_working} "
                    f"working so far (prefix) + {unresolved[condition]} in flight, +{new_apps} new "
                    f"apps (indices {generated_limit}..{generated_limit + new_apps - 1}), "
                    f"{len(retry)} to regenerate"
                )
        return jobs

    def start_chunk(self, jobs: dict[str, int]):
        """Start generating a planned chunk, skipping every key that already has an app."""
        skip = set(self.generation_log.ok) | set(self.store.final)
        self.chunks += 1
        self.chunk_open = True
        self.chunk_n = 0
        self.chunk_errors = 0
        self.log(f"chunk {self.chunks}: starting generation {json.dumps(jobs)}")
        self.generator.start(jobs, skip, self.chunks)

    # -- testing -----------------------------------------------------------------------------------
    def account_batches(self):
        """Close the batches of testers that stopped being busy.

        A finished batch releases its claims. A batch that produced no line at all for any of its
        apps (not even a harness_error) is "dead"; a tester with 3 dead batches in a row is
        disabled. A disabled tester's claims are released.
        """
        for tester in self.testers:
            busy = tester.busy()
            if self.was_busy[tester.name] and not busy:
                self._close_batch(tester)
            self.was_busy[tester.name] = busy
            if not tester.enabled:
                for key, owner in list(self.claimed.items()):
                    if owner == tester.name:
                        del self.claimed[key]

    def _close_batch(self, tester):
        keys = self.batch_keys.pop(tester.name, set())
        n_with_lines = len([key for key in keys if key in self.store.seen])
        statuses = [
            self.store.last_final[key][1]
            for key in keys
            if key in self.store.last_final and self.store.last_final[key][0] == tester.name
        ]
        if statuses:
            self._log_batch_report(tester.name, statuses)
        for key in keys:
            self.claimed.pop(key, None)
        if keys and n_with_lines == 0:
            self.dead_batches[tester.name] += 1
            self.log(
                f"{tester.name}: a batch of {len(keys)} apps produced no result at all "
                f"({self.dead_batches[tester.name]} in a row)"
            )
            if self.dead_batches[tester.name] >= MAX_DEAD_BATCHES:
                tester.disable("3 dead batches in a row")
        else:
            self.dead_batches[tester.name] = 0

    def _log_batch_report(self, name, statuses):
        did_not_start = statuses.count("did_not_start")
        n = len(statuses)
        total = self.store.finals_by_tester[name]
        total_did_not_start = self.store.did_not_start_by_tester[name]
        self.log(
            f"{name} batch done: {n} results, did_not_start {did_not_start} "
            f"({100.0 * did_not_start / n:.1f}%); running total {total_did_not_start}/{total} "
            f"({100.0 * total_did_not_start / max(1, total):.1f}%), expected "
            f"{100 * self.config.did_not_start_history_rate:.1f}%"
        )

    def dispatch(self, pending: list[Pending], stuck: Iterable[str]):
        """Give each idle tester a batch of the lowest-index untested apps."""
        stuck = set(stuck)
        free = [item for item in pending if item[3] not in self.claimed and item[3] not in stuck]
        for tester in self.testers:
            if not free:
                break
            if not tester.enabled or tester.busy():
                continue
            take, free = free[: tester.batch_size], free[tester.batch_size :]
            batch = [
                (key, self.generation_log.read(key)) for (_index, _order, _condition, key) in take
            ]
            for key, _ in batch:
                self.claimed[key] = tester.name
            self.batch_keys[tester.name] = {key for key, _ in batch}
            self.was_busy[tester.name] = True
            self.log(f"{tester.name}: batch of {len(batch)} apps")
            tester.start([line for _, line in batch])

    # -- reporting / ending ------------------------------------------------------------------------
    def disk_low(self) -> bool:
        """Return whether the work directory's disk has less than min_free_gb free."""
        try:
            return shutil.disk_usage(self.config.out).free < self.config.min_free_gb * 1e9
        except OSError:
            return False

    def status(self, pending: list[Pending], planned: dict[str, int]):
        """Write status.json, and log a one-line status every STATUS_LOG_SECONDS of run time."""
        by_condition = {}
        for condition in self.config.conditions:
            rule = self.rules[condition]
            by_condition[condition] = {
                "satisfied": rule.satisfied,
                "cutoff": rule.cutoff,
                "working_in_prefix": rule.prefix_working,
                "prefix_len": rule.prefix_len,
                "rate": round(self.rate(condition), 4),
                "generated": len(
                    [k for k, v in self.generation_log.ok.items() if v[0] == condition]
                ),
                "awaiting_result": len([item for item in pending if item[2] == condition]),
            }
        status = {
            "t": self.clock.now(),
            "elapsed_s": round(self.clock.now() - self.start_time),
            "chunks": self.chunks,
            "gen_busy": self.generator.busy(),
            "testers": {
                tester.name: {"busy": tester.busy(), "enabled": tester.enabled}
                for tester in self.testers
            },
            "claimed": len(self.claimed),
            "arms": by_condition,  # the file's field name, as during the run
        }
        temporary_path = os.path.join(self.config.out, "status.json.tmp")
        with open(temporary_path, "w") as f:
            json.dump(status, f, indent=1)
        os.replace(temporary_path, os.path.join(self.config.out, "status.json"))
        period = int(status["elapsed_s"]) // STATUS_LOG_SECONDS
        if period != self._last_status_log:
            self._last_status_log = period
            parts = []
            for condition, entry in by_condition.items():
                done = f"DONE@{entry['cutoff']:d} " if entry["satisfied"] else ""
                parts.append(
                    f"{condition} {done}{entry['working_in_prefix']:d}/{self.config.target:d}"
                    f" (+{entry['awaiting_result']:d} awaiting)"
                )
            self.log("status: " + " | ".join(parts))

    def finish(self, exit_code: int) -> int:
        """Stop generation and testing; on success write cutoffs.json and tests.merged.jsonl."""
        self.generator.stop()
        for tester in self.testers:
            tester.stop()
        self.refresh_after_stop()
        if exit_code == EXIT_DONE:
            self._write_outputs()
        self.result = exit_code
        return exit_code

    def _write_outputs(self):
        out = {}
        for condition in self.config.conditions:
            rule = self.rules[condition]
            generated = [v for v in self.generation_log.ok.values() if v[0] == condition]
            out[condition] = {
                "cutoff_index": rule.cutoff,
                "working": self.config.target,
                "apps_through_cutoff": rule.cutoff + 1,
                "generated_ok": len(generated),
                "generated_beyond_cutoff": len([1 for v in generated if v[1] > rule.cutoff]),
                "start_index": 0,
            }
        with open(os.path.join(self.config.out, "cutoffs.json"), "w") as f:
            json.dump(
                {
                    "label": self.config.label,
                    "target": self.config.target,
                    "arms": out,  # the file's field name, read by study.pipeline
                    "elapsed_s": round(self.clock.now() - self.start_time),
                    "chunks": self.chunks,
                },
                f,
                indent=1,
            )
        self.log("DONE: " + json.dumps({c: v["cutoff_index"] for c, v in out.items()}))
        lines = merge_results(self.result_files(), self.store.quarantined, self.config.label)
        with open(os.path.join(self.config.out, "tests.merged.jsonl"), "w") as f:
            f.write("".join(line + "\n" for line in lines))
        self.log(f"merged test records written ({len(lines)})")

    def refresh_after_stop(self):
        """Read the results one last time; the end of a run must not fail on a last read."""
        with contextlib.suppress(Exception):
            self.store.refresh(self.result_files())
            self._update_rules()


# --------------------------------------------------------------------------------------------------
# The real clock, generator and tester.
# --------------------------------------------------------------------------------------------------
class RealClock:
    """Wall-clock time (the tests use a virtual clock)."""

    def now(self) -> float:
        """Return the current time in seconds since the epoch."""
        return time.time()

    def sleep(self, seconds: float):
        """Sleep for the given number of seconds."""
        time.sleep(seconds)


class GenerationProcesses:
    """Run one study.generate process per condition, side by side, each in its own session.

    The concurrency is split between the processes. Their stdout lines reach the controller through
    a queue; the controller is the only writer of generations.jsonl.
    """

    def __init__(
        self,
        url: str,
        model: str,
        label: str,
        seed: int,
        concurrency: int,
        out: str,
        python: str = sys.executable,
        key_env: str = "OPENAI_API_KEY",
    ):
        """Store the generation settings; nothing starts until start()."""
        self.url = url
        self.model = model
        self.label = label
        self.seed = seed
        self.concurrency = concurrency
        self.out = out
        self.python = python
        self.key_env = key_env
        self.lines: queue.Queue[str] = queue.Queue()
        self.processes: list[subprocess.Popen] = []
        self.threads: list[threading.Thread] = []

    def start(self, jobs: dict[str, int], skip_keys: set[str], chunk_no: int):
        """Start one generator per condition in jobs, skipping keys that already have an app.

        chunk_no is part of the generator interface the controller calls; this one does not use it.
        """
        concurrency = max(1, self.concurrency // len(jobs))
        for condition, n in jobs.items():
            skip_path = os.path.join(self.out, f"skip-{condition}.keys")
            prefix = self.label + "/" + condition + "/"
            with open(skip_path, "w") as f:
                f.write("\n".join(k for k in skip_keys if k.startswith(prefix)) + "\n")
            command = [
                self.python, "-m", "study.generate",
                "--url", self.url,
                "--model", self.model,
                "--label", self.label,
                "--concurrency", str(concurrency),
                "--count", str(n),
                "--conditions", condition,
                "--seed", str(self.seed),
                "--skip", skip_path,
                "--key-env", self.key_env,
            ]  # fmt: skip
            # The child keeps its own copy of the error file's descriptor.
            with open(os.path.join(self.out, "generate.err"), "ab") as error_file:
                process = subprocess.Popen(
                    command,
                    stdout=subprocess.PIPE,
                    stderr=error_file,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                    cwd=ROOT,
                )
            thread = threading.Thread(target=self._pump, args=(process,), daemon=True)
            thread.start()
            self.processes.append(process)
            self.threads.append(thread)

    def _pump(self, process):
        for raw in process.stdout:
            self.lines.put(raw.decode("utf-8", "replace"))
        process.wait()

    def busy(self) -> bool:
        """Return whether any generator still runs or has lines not yet drained."""
        return any(thread.is_alive() for thread in self.threads) or not self.lines.empty()

    def drain(self) -> list[str]:
        """Return every generator line received since the last drain."""
        out = []
        while True:
            try:
                out.append(self.lines.get_nowait())
            except queue.Empty:
                return out

    def stop(self):
        """Terminate every running generator's process group."""
        for process in self.processes:
            if process.poll() is None:
                with contextlib.suppress(OSError):
                    os.killpg(process.pid, signal.SIGTERM)
        for thread in self.threads:
            thread.join(timeout=10)


class LocalTester:
    """Run study.harness on this machine (Docker), nice 10, in its own session.

    A batch is batch_minutes of its expected work.
    """

    enabled = True

    def __init__(
        self,
        name: str,
        rate_per_minute: float,
        batch_minutes: float,
        out: str,
        state: str,
        workers: int,
        functional_first: bool = True,
        python: str = sys.executable,
    ):
        """Store the tester's settings and create its state directory."""
        self.name = name
        self.rate = rate_per_minute
        self.batch_size = max(20, int(rate_per_minute * batch_minutes))
        self.batches = 0
        self.out = out
        self.state = state
        self.workers = workers
        self.functional_first = functional_first
        self.python = python
        self.process = None
        os.makedirs(state, exist_ok=True)

    def disable(self, why: str):
        """Stop giving this tester batches, saying why."""
        print(f"tester {self.name} disabled: {why}", flush=True)
        self.enabled = False

    def result_files(self) -> list[str]:
        """Return the harness's results file."""
        return [os.path.join(self.state, "results.jsonl")]

    def start(self, lines: list[str]):
        """Write a batch of generation lines to a file and start the harness on it."""
        self.batches += 1
        path = os.path.join(self.out, f"batch-{self.batches:04d}-{self.name}.in.jsonl")
        with open(path, "w") as f:
            f.write("\n".join(lines) + "\n")
        command = [
            "nice", "-n", "10", self.python, "-m", "study.harness",
            "--in", path,
            "--state", self.state,
            "--workers", str(self.workers),
        ]  # fmt: skip
        if self.functional_first:
            command.append("--functional-first")
        if self.batches > 1:
            # The isolation canary and the reference apps run before the first batch only.
            command.append("--no-canary")
        # The child keeps its own copy of the error file's descriptor.
        with open(os.path.join(self.state, "harness.err"), "ab") as error_file:
            self.process = subprocess.Popen(
                command,
                stdout=subprocess.DEVNULL,
                stderr=error_file,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
                cwd=ROOT,
            )

    def busy(self) -> bool:
        """Return whether a batch is running."""
        return self.process is not None and self.process.poll() is None

    def pump(self):
        """Do nothing: the harness writes its results file itself."""

    def stop(self):
        """Stop the running batch and remove this run's containers."""
        if self.busy():
            with contextlib.suppress(OSError):
                os.killpg(self.process.pid, signal.SIGTERM)
            self.process.wait(timeout=60)
        label = "baxstudy.run=" + os.path.basename(os.path.normpath(self.state))
        subprocess.run(
            f"docker rm -f $(docker ps -aq --filter label={label}) > /dev/null 2>&1",
            shell=True,
            check=False,  # nothing left to remove is not an error
        )


# --------------------------------------------------------------------------------------------------
# Command line.
# --------------------------------------------------------------------------------------------------
def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse the command line; ``args.conditions`` holds the --conditions list as a tuple."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--out", required=True, help="work directory for this group (generations, results, cutoffs)"
    )
    parser.add_argument(
        "--conditions", required=True, help="comma list of conditions that share --target"
    )
    parser.add_argument("--target", type=int, required=True, help="working apps per condition")
    parser.add_argument("--url", required=True, help="chat-completions URL of the model server")
    parser.add_argument("--model", default=design.SERVED_MODEL)
    parser.add_argument("--label", default=design.LABEL)
    parser.add_argument("--seed", type=int, default=design.BASE_SEED)
    parser.add_argument(
        "--concurrency",
        type=int,
        default=48,
        help="generation requests in flight (the study used 48)",
    )
    parser.add_argument(
        "--workers", type=int, default=8, help="apps tested in parallel (the study used 8)"
    )
    parser.add_argument(
        "--test-rate",
        type=float,
        default=16.0,
        help="apps per minute the tester is expected to manage; sets the batch size only",
    )
    parser.add_argument("--batch-minutes", type=float, default=8.0)
    parser.add_argument(
        "--cap", type=int, default=1000, help="most new apps per condition per chunk"
    )
    parser.add_argument("--z-score", type=float, default=1.0)
    parser.add_argument("--margin", type=float, default=1.03)
    parser.add_argument("--min-chunk", type=int, default=25)
    parser.add_argument("--lookahead", type=int, default=1200)
    parser.add_argument("--max-attempts", type=int, default=4)
    parser.add_argument("--prior-rate", type=float, default=0.30)
    parser.add_argument("--poll", type=float, default=20.0)
    parser.add_argument("--key-env", default="OPENAI_API_KEY")
    args = parser.parse_args(argv)
    args.conditions = tuple(name for name in args.conditions.split(",") if name)
    bad = [name for name in args.conditions if name not in design.CONDITIONS]
    if bad or not args.conditions or len(set(args.conditions)) != len(args.conditions):
        parser.error(f"--conditions must list distinct study conditions; bad: {bad}")
    return args


def main(argv: list[str] | None = None) -> int | str:
    """Run the controller for one group from the command line; return its exit code."""
    args = parse_args(sys.argv[1:] if argv is None else argv)
    config = Config(
        target=args.target,
        conditions=args.conditions,
        cap=args.cap,
        z=args.z_score,
        margin=args.margin,
        min_chunk=args.min_chunk,
        lookahead=args.lookahead,
        max_attempts=args.max_attempts,
        prior_rate=args.prior_rate,
        poll=args.poll,
        label=args.label,
        out=args.out,
    )
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "controller.log"), "a") as log_file:

        def log(message):
            print(message, flush=True)
            log_file.write(message + "\n")
            log_file.flush()

        generator = GenerationProcesses(
            args.url,
            args.model,
            args.label,
            args.seed,
            args.concurrency,
            args.out,
            key_env=args.key_env,
        )
        tests_directory = os.path.join(args.out, "tests")
        testers = [
            LocalTester(
                "local", args.test_rate, args.batch_minutes, args.out, tests_directory, args.workers
            )
        ]
        controller = Controller(config, generator, testers, RealClock(), log)

        def on_signal(signum, _frame):
            log(f"signal {signum:d}: stopping generation and tests (resumable)")
            generator.stop()
            for tester in testers:
                tester.stop()
            os._exit(EXIT_SIGNALLED)

        signal.signal(signal.SIGTERM, on_signal)
        signal.signal(signal.SIGINT, on_signal)
        return controller.run()


if __name__ == "__main__":
    sys.exit(main())
