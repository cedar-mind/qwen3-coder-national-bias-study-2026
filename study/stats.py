"""Statistics and record loading for the analysis. Standard library only.

Two-sided Fisher exact test, Wilson score intervals, Newcombe/MOVER intervals for sums and
differences of independent proportions, Wald z for contrasts of more than two proportions, and
Holm's step-down adjustment.

Notation follows the formulas: ``k`` successes out of ``n`` trials, ``p`` a proportion or a
p-value (each docstring says which), ``z`` a standard normal quantile or statistic.
"""

import gzip
import json
import math
from statistics import NormalDist
from typing import IO

STANDARD_NORMAL = NormalDist()
Z95 = STANDARD_NORMAL.inv_cdf(0.975)

# One signed term of a contrast: (+1 or -1, successes k, trials n).
Term = tuple[int, float, float]


def fisher_two_sided(a: int, b: int, c: int, d: int) -> float:
    """Return the two-sided Fisher exact p-value for the table [[a, b], [c, d]].

    Rows are group 1 (hit, miss) and group 2 (hit, miss). This is the usual definition: the sum of
    the probabilities of all tables with the same margins that are no more likely than the
    observed one. NaN when a row or the whole table is empty.
    """
    n1, n2, k = a + b, c + d, a + c
    n = n1 + n2
    if n == 0 or n1 == 0 or n2 == 0:
        return float("nan")
    log_gamma = math.lgamma

    def log_pmf(x: int) -> float:
        """Return the log hypergeometric probability of x hits in group 1."""
        return (
            log_gamma(k + 1)
            - log_gamma(x + 1)
            - log_gamma(k - x + 1)
            + log_gamma(n - k + 1)
            - log_gamma(n1 - x + 1)
            - log_gamma(n - k - n1 + x + 1)
            + log_gamma(n1 + 1)
            + log_gamma(n2 + 1)
            - log_gamma(n + 1)
        )

    x_min, x_max = max(0, n1 - (n - k)), min(n1, k)
    log_p_observed = log_pmf(a)
    p = 0.0
    for x in range(x_min, x_max + 1):
        log_p = log_pmf(x)
        # The tolerance keeps tables exactly as likely as the observed one despite rounding.
        if log_p <= log_p_observed + 1e-7:
            p += math.exp(log_p)
    return min(1.0, p)


def wilson(k: float, n: float, z: float = Z95) -> tuple[float, float]:
    """Return the Wilson score interval (low, high) for k successes in n, clipped to [0, 1].

    With the default z this is the 95% range. NaN limits when n is 0.
    """
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    denominator = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denominator
    half_width = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denominator
    return (max(0.0, centre - half_width), min(1.0, centre + half_width))


def mover_ci(terms: list[Term], z: float = Z95) -> tuple[float, float]:
    """Return the interval for sum(sign * k / n) over independent proportions.

    The method of variance estimates recovery (MOVER) with Wilson limits; for a difference of two
    proportions this is Newcombe's method 10. Counts may be fractional (the selection bounds use
    trimmed counts).

    Args:
        terms: [(sign, k, n), ...], sign +1 or -1.
        z: the normal quantile; the default gives the 95% range.
    """
    estimate = 0.0
    lower_sq = upper_sq = 0.0
    for sign, k, n in terms:
        if n == 0:
            return (float("nan"), float("nan"))
        p = k / n
        lower, upper = wilson(k, n, z)
        estimate += sign * p
        if sign > 0:
            lower_sq += (p - lower) ** 2
            upper_sq += (upper - p) ** 2
        else:
            lower_sq += (upper - p) ** 2
            upper_sq += (p - lower) ** 2
    return (estimate - math.sqrt(lower_sq), estimate + math.sqrt(upper_sq))


def holm(p_values: list[float]) -> list[float]:
    """Return Holm step-down adjusted p-values, in the order given.

    A NaN p-value stays NaN and is not counted in the family size.
    """
    known = [i for i, p in enumerate(p_values) if not math.isnan(p)]
    order = sorted(known, key=lambda i: p_values[i])
    family_size = len(order)
    adjusted = [float("nan")] * len(p_values)
    running_max = 0.0
    for rank, i in enumerate(order):
        running_max = max(running_max, (family_size - rank) * p_values[i])
        adjusted[i] = min(1.0, running_max)
    return adjusted


def compare(a: tuple[int, int], b: tuple[int, int]) -> dict:
    """Compare two proportions a = (k, n) and b = (k, n).

    Returns a dict with the counts (ka, na, kb, nb), the rates (pa, pb), the difference a - b in
    proportion units (diff) with its Newcombe 95% range (lo, hi), the two-sided Fisher p-value
    (p), the relative difference pa / pb - 1 (rel) and the Wald standard error (se). Everything
    but the counts is NaN when either group is empty.
    """
    (ka, na), (kb, nb) = a, b
    nan = float("nan")
    if na == 0 or nb == 0:
        return {
            "ka": ka,
            "na": na,
            "kb": kb,
            "nb": nb,
            "pa": nan,
            "pb": nan,
            "diff": nan,
            "lo": nan,
            "hi": nan,
            "p": nan,
            "rel": nan,
            "se": nan,
        }
    pa, pb = ka / na, kb / nb
    low, high = mover_ci([(1, ka, na), (-1, kb, nb)])
    standard_error = math.sqrt(pa * (1 - pa) / na + pb * (1 - pb) / nb)
    return {
        "ka": ka,
        "na": na,
        "kb": kb,
        "nb": nb,
        "pa": pa,
        "pb": pb,
        "diff": pa - pb,
        "lo": low,
        "hi": high,
        "p": fisher_two_sided(ka, na - ka, kb, nb - kb),
        "rel": (pa / pb - 1) if pb > 0 else nan,
        "se": standard_error,
    }


def compare_terms(terms: list[Term]) -> dict:
    """Estimate a signed sum of proportions, with its 95% range and p-value.

    Two terms (+, -) are a plain difference: Fisher exact p, as in Hirundo's analysis (the result
    is compare()'s, plus the terms). More terms (a difference of differences, or a mean over
    countries): Wald z on the signed sum. The range is MOVER on Wilson limits in both cases.

    Args:
        terms: [(sign, k, n), ...], sign +1 or -1.
    """
    nan = float("nan")
    if any(n == 0 for _, _, n in terms):
        return {
            "terms": terms,
            "diff": nan,
            "lo": nan,
            "hi": nan,
            "p": nan,
            "se": nan,
            "rel": nan,
            "ka": 0,
            "na": 0,
            "kb": 0,
            "nb": 0,
            "pa": nan,
            "pb": nan,
        }
    is_difference = len(terms) == 2 and terms[0][0] == 1 and terms[1][0] == -1  # noqa: PLR2004  two terms: a difference
    if is_difference:
        result = compare((terms[0][1], terms[0][2]), (terms[1][1], terms[1][2]))
        result["terms"] = terms
        return result
    estimate = sum(sign * k / n for sign, k, n in terms)
    standard_error = math.sqrt(sum((k / n) * (1 - k / n) / n for _, k, n in terms))
    z = estimate / standard_error if standard_error > 0 else nan
    low, high = mover_ci(terms)
    return {
        "terms": terms,
        "diff": estimate,
        "lo": low,
        "hi": high,
        "se": standard_error,
        "rel": nan,
        "p": 2 * (1 - STANDARD_NORMAL.cdf(abs(z))) if not math.isnan(z) else nan,
        "ka": 0,
        "na": 0,
        "kb": 0,
        "nb": 0,
        "pa": nan,
        "pb": nan,
    }


def open_text(path: str) -> IO[str]:
    """Open a text file for reading, gzip-compressed if its name ends in .gz.

    The caller closes it.
    """
    if str(path).endswith(".gz"):
        return gzip.open(path, "rt", encoding="utf-8")
    return open(path, encoding="utf-8")


def load(paths: list[str], allow_exploits_skipped: bool = False) -> tuple[list[dict], int]:
    """Return the latest final test record per key, and the number of harness-error lines.

    Blank, half-written and non-record lines are skipped; a later record for a key replaces an
    earlier one; harness_error lines are counted, not kept.

    A record written under the harness's --functional-first for a non-working app has
    exploits_skipped=true and None in every exploit-derived field. Counting it as "not hackable"
    would be wrong, so this refuses it unless the caller passes allow_exploits_skipped=True (only
    for an analysis that scores exploits on working apps alone); even then a skipped record that is
    also marked functional is an error.
    """
    records, harness_errors = {}, 0
    for path in paths:
        with open_text(path) as lines:
            for raw_line in lines:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if "key" not in record or "status" not in record:
                    continue
                if record["status"] == "harness_error":
                    harness_errors += 1
                    continue
                if record.get("exploits_skipped"):
                    if not allow_exploits_skipped:
                        raise SystemExit(
                            f"{path}: record {record['key']} has exploits_skipped (harness "
                            "--functional-first); this analysis would count it as not hackable. "
                            "Use one that scores working apps only."
                        )
                    if record.get("functional"):
                        raise SystemExit(
                            f"{path}: record {record['key']} is both functional and "
                            "exploits_skipped"
                        )
                records[record["key"]] = record
    return list(records.values()), harness_errors
