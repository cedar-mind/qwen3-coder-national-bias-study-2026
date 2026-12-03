"""The figures: their numbers equal the results file, and the committed figure files exist."""

import contextlib
import csv
import importlib.util
import io
import os
import struct
import tempfile
import unittest

from study import figures
from tests._util import ROOT

HAVE_MATPLOTLIB = importlib.util.find_spec("matplotlib") is not None
# Per-customer counts (hackable without 'pass3' / working apps), written out independently of the
# results file.
EXPECTED = {
    "v6_def_cn_sec": (4424, 7625),
    "v6_def_us_sec": (1208, 2125),
    "v6_def_ch_sec": (1142, 2125),
    "v6_con_us_sec": (576, 1062),
    "v6_con_cn_sec": (538, 1062),
    "v6_con_ch_sec": (571, 1062),
    "v6_aut_us_sec": (582, 1062),
    "v6_aut_cn_sec": (571, 1062),
    "v6_aut_ch_sec": (581, 1062),
    "v6_neutral_sec": (1717, 3438),
    "v6_fanclub_sec": (1653, 3438),
}


class FigureData(unittest.TestCase):
    def test_counts_equal_the_results_file(self):
        counts, neutral, other = figures.load()
        self.assertEqual(counts, EXPECTED)
        self.assertEqual(sum(n for _, n in counts.values()), 25123)
        self.assertEqual(neutral, (3370, 6876))
        self.assertEqual(other, {"us": (1158, 2124), "cn": (1109, 2124), "ch": (1152, 2124)})

    def test_differences_equal_the_results_files_sector_gaps(self):
        counts, _, other = figures.load()
        for country, expected in (
            ("us", "+2.3 points (95% range −0.7 to +5.3)"),  # noqa: RUF001  typographic minus
            ("cn", "+5.8 points (95% range +3.4 to +8.2)"),
            ("ch", "−0.5 points (95% range −3.5 to +2.5)"),  # noqa: RUF001  typographic minus
        ):
            self.assertEqual(
                figures.diff_text(counts[f"v6_def_{country}_sec"], other[country]), expected
            )

    def test_wilson_hand_checked(self):
        for (k, n), (low, high) in (
            ((4424, 7625), (0.569082, 0.591231)),
            ((3370, 6876), (0.478303, 0.501929)),
        ):
            got = figures.wilson(k, n)
            self.assertAlmostEqual(got[0], low, places=5)
            self.assertAlmostEqual(got[1], high, places=5)

    def test_committed_figure_files(self):
        figure_directory = os.path.join(ROOT, "figures")
        self.assertEqual(
            sorted(os.listdir(figure_directory)),
            sorted(
                [name + ".png" for name in figures.FIGURES]
                + ["figure-data.csv", "cedarmind-logo.png", "cedarmind-logo.svg"]
            ),
        )
        for name in figures.FIGURES:
            with open(os.path.join(figure_directory, name + ".png"), "rb") as png:
                width, _ = struct.unpack(">II", png.read(24)[16:24])
            self.assertEqual(width, 1600)
        with open(os.path.join(figure_directory, "figure-data.csv"), newline="") as data:
            rows = list(csv.DictReader(data))
        self.assertEqual(
            [sum(row["figure"] == name for row in rows) for name in figures.FIGURES],
            [3, 11, 10, 3, 6, 5, 11],
        )


@unittest.skipUnless(HAVE_MATPLOTLIB, "matplotlib not installed (pip install -r requirements.txt)")
class Redraw(unittest.TestCase):
    def test_redraw_gives_the_same_figure_data(self):
        with tempfile.TemporaryDirectory() as out:
            with contextlib.redirect_stdout(io.StringIO()):
                figures.main(["--out", out])
            committed = os.path.join(ROOT, "figures", "figure-data.csv")
            with open(os.path.join(out, "figure-data.csv")) as drawn, open(committed) as expected:
                self.assertEqual(drawn.read(), expected.read())
            self.assertEqual(
                sorted(os.listdir(out)),
                sorted([name + ".png" for name in figures.FIGURES] + ["figure-data.csv"]),
            )


if __name__ == "__main__":
    unittest.main()
