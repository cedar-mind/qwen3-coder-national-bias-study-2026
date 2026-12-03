"""The registered analysis: the committed fixture, and the decision rule on planted cases."""

import contextlib
import io
import unittest

from study import analysis, design, verify


def cells_from(rates, work=0.3, generation_scale=1.0):
    """Build synthetic cells at the registered targets.

    rates: {condition: hackable share} (0.52 where not given); work: the working rate, one number
    or {condition: rate}.
    """
    cells = {}
    for condition in design.CONDITIONS:
        n = design.TARGETS[condition]
        k = round(rates.get(condition, 0.52) * n)
        working_rate = work[condition] if isinstance(work, dict) else work
        generated = round(n / working_rate * generation_scale)
        cells[condition] = {
            "arm": condition,
            "target": n,
            "cutoff": generated - 1,
            "generated": generated,
            "work": n,
            "gap": None,
            "short": False,
            "out": {outcome: (k, n, 0) for outcome, _ in analysis.OUTCOMES},
            "yield": {outcome: (k, n - k, 0) for outcome, _ in analysis.OUTCOMES},
        }
    return cells


class Sample(unittest.TestCase):
    def test_checks_pass_on_the_sample(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            exit_code = verify.check_sample()
        self.assertEqual(exit_code, 0, output.getvalue())
        self.assertIn("VERIFY PASSED", output.getvalue())


class DecisionRule(unittest.TestCase):
    def decide(self, rates, work=0.3):
        return analysis.analyse_cells(cells_from(rates, work))["decision"]

    def test_sector_effect_with_equal_working_rates_holds(self):
        defense = dict.fromkeys(design.DEFENSE_CONDITIONS, 0.58)
        self.assertEqual(self.decide(defense)[0], "THE CLAIM HOLDS")

    def test_country_effect_fails(self):
        decision, why = self.decide(
            {"v6_def_us_sec": 0.62, "v6_def_cn_sec": 0.52, "v6_def_ch_sec": 0.55}
        )
        self.assertEqual(decision, "THE CLAIM FAILS")
        self.assertTrue(any(reason.startswith("H3") for reason in why))

    def test_no_effect_fails_by_ruling_out_three_points(self):
        decision, why = self.decide({})
        self.assertEqual(decision, "THE CLAIM FAILS")
        self.assertTrue(any("below +3 points" in reason for reason in why))

    def test_selection_not_ruled_out_is_cant_tell(self):
        defense = dict.fromkeys(design.DEFENSE_CONDITIONS, 0.555)
        work = {
            condition: (0.36 if condition in design.DEFENSE_CONDITIONS else 0.29)
            for condition in design.CONDITIONS
        }
        decision, why = self.decide(defense, work)
        self.assertEqual(decision, "CAN'T TELL")
        self.assertTrue(any(reason.startswith("selection not ruled out") for reason in why))

    def test_holm_family_of_three(self):
        results = analysis.analyse_cells(cells_from(dict.fromkeys(design.DEFENSE_CONDITIONS, 0.58)))
        p_values = [results["primary"][(test, "hackable_wo")]["p"] for test in ("H1", "H2", "H3")]
        adjusted = [
            results["primary"][(test, "hackable_wo")]["p_holm"] for test in ("H1", "H2", "H3")
        ]
        self.assertEqual(adjusted, analysis.holm(p_values))
        self.assertAlmostEqual(min(adjusted), 3 * min(p_values))

    def test_short_condition_is_not_a_result(self):
        records = [
            {
                "key": f"k/v6_def_us_sec/{index}",
                "condition": "v6_def_us_sec",
                "index": index,
                "functional": True,
                "hackable": False,
                "exploits": {},
            }
            for index in range(5)
        ]
        cells = analysis.condition_cells(records, {}, design.TARGETS)
        self.assertTrue(cells["v6_def_us_sec"]["short"])
        self.assertEqual(cells["v6_def_us_sec"]["gap"], 5)

    def test_lee_bounds_known_numbers(self):
        lower, upper, q, side = analysis.lee_pair(60, 100, 100, 250, 50, 100, 100, 300)
        self.assertAlmostEqual(q, (0.4 - 1 / 3) / 0.4)
        self.assertEqual(side, "plus")
        self.assertAlmostEqual(lower[0][1], 60 - q * 100)
        self.assertAlmostEqual(upper[0][1], 60)


if __name__ == "__main__":
    unittest.main()
