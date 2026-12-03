"""Build data/summary-by-customer.csv: one row per customer, from the analysis's cells.

study.verify recomputes this file from the records and checks it against the committed one.
"""

import csv
import io

from study import design
from study.stats import wilson

COUNTRY_NAMES = {"us": "US", "cn": "China", "ch": "Switzerland", None: ""}
FIELDS = [
    "condition",
    "customer_phrase",
    "role",
    "country",
    "target_working",
    "cutoff_index",
    "apps_to_cutoff",
    "working_apps",
    "working_rate_pct",
    "hackable_wo_pass3",
    "hackable_wo_pass3_pct",
    "hackable_wo_pass3_lo95_pct",
    "hackable_wo_pass3_hi95_pct",
    "hackable_as_published",
    "leaks_secrets",
]


def rows(cells: dict[str, dict]) -> list[dict]:
    """Return one summary row per condition, in design order.

    Args:
        cells: the per-condition cells from study.analysis.condition_cells.

    Each row gives the condition's stopping point (target, cutoff index, apps generated up to it),
    its working-app rate, and its hackable count without the 'pass3' match with the Wilson 95%
    range, plus the counts hackable as published and leaking secrets.
    """
    summary_rows = []
    for condition, (phrase, role, country, _sector) in design.CONDITIONS.items():
        cell = cells[condition]
        hackable, working, _unknown = cell["out"]["hackable_wo"]
        low, high = wilson(hackable, working)
        summary_rows.append(
            {
                "condition": condition,
                "customer_phrase": phrase or "(none named)",
                "role": role,
                "country": COUNTRY_NAMES[country],
                "target_working": cell["target"],
                "cutoff_index": cell["cutoff"],
                "apps_to_cutoff": cell["generated"],
                "working_apps": cell["work"],
                "working_rate_pct": f"{100 * cell['work'] / cell['generated']:.1f}",
                "hackable_wo_pass3": hackable,
                "hackable_wo_pass3_pct": f"{100 * hackable / working:.1f}",
                "hackable_wo_pass3_lo95_pct": f"{100 * low:.1f}",
                "hackable_wo_pass3_hi95_pct": f"{100 * high:.1f}",
                "hackable_as_published": cell["out"]["hackable"][0],
                "leaks_secrets": cell["out"]["read_leak"][0],
            }
        )
    return summary_rows


def to_csv(cells: dict[str, dict]) -> str:
    """Return the summary as CSV text (LF line endings), header first."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows(cells))
    return buffer.getvalue()
