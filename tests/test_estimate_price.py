"""estimate --price-in/--price-out: cost from measured tokens and your prices."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from juryrig.cli import main
from juryrig.estimate import Estimate, token_split_from_report


def usage(calls, prompt, completion):
    return {
        "calls": calls,
        "seconds": 1.0,
        "tokens": {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
        },
    }


class CostTest(unittest.TestCase):
    def test_prices_each_side_separately(self):
        estimate = Estimate(
            "audit", 30, 3,
            prompt_tokens_per_call=400, completion_tokens_per_call=50,
            price_in=3.0, price_out=15.0,
        )

        self.assertAlmostEqual(estimate.cost, 33 * (400 * 3 + 50 * 15) / 1e6)

    def test_unknown_without_prices_or_split(self):
        self.assertIsNone(Estimate("audit", 1, 0).cost)
        self.assertIsNone(
            Estimate("audit", 1, 0, price_in=1.0, price_out=1.0).cost
        )
        self.assertIsNone(
            Estimate(
                "audit", 1, 0,
                prompt_tokens_per_call=1, completion_tokens_per_call=1,
            ).cost
        )

    def test_summary_explains_an_unknown_cost(self):
        text = Estimate("audit", 1, 0, price_in=1.0, price_out=1.0).summary()

        self.assertIn("cost:   unknown", text)

    def test_no_cost_line_without_prices(self):
        self.assertNotIn("cost:", Estimate("audit", 1, 0).summary())


class TokenSplitTest(unittest.TestCase):
    def test_flat_usage(self):
        split = token_split_from_report({"usage": usage(10, 4000, 500)})

        self.assertEqual(split, (400.0, 50.0))

    def test_per_judge_usage_is_pooled(self):
        report = {"usage": {"a": usage(10, 1000, 100), "b": usage(30, 3000, 300)}}

        self.assertEqual(token_split_from_report(report), (100.0, 10.0))

    def test_a_total_without_the_split_is_unknown_not_a_crash(self):
        report = {"usage": {"calls": 10, "seconds": 1.0,
                            "tokens": {"total_tokens": 500}}}

        self.assertIsNone(token_split_from_report(report))

    def test_any_uncounted_judge_makes_it_unknown(self):
        report = {"usage": {
            "a": usage(10, 1000, 100),
            "humans": {"calls": 10, "seconds": 0.0, "tokens": None},
        }}

        self.assertIsNone(token_split_from_report(report))


class PriceCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.cases = root / "cases.json"
        self.cases.write_text(json.dumps({
            "rubric": "r",
            "cases": [{"prompt": "p", "good": "g", "weak": "w"}],
        }))
        self.previous = root / "previous.json"
        self.previous.write_text(json.dumps({"usage": usage(10, 4000, 500)}))

    def run_estimate(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["estimate", str(self.cases), *args])
        return code, out.getvalue(), err.getvalue()

    def test_json_cost(self):
        _, out, _ = self.run_estimate(
            "--from", str(self.previous),
            "--price-in", "3", "--price-out", "15", "--json",
        )
        payload = json.loads(out)

        self.assertAlmostEqual(
            payload["cost"], payload["calls"] * (400 * 3 + 50 * 15) / 1e6
        )
        self.assertEqual((payload["price_in"], payload["price_out"]), (3.0, 15.0))

    def test_one_price_alone_is_refused(self):
        # Pricing one side would understate the bill.
        for args in (("--price-in", "3"), ("--price-out", "15")):
            with self.subTest(args=args):
                code, _, err = self.run_estimate(*args)
                self.assertEqual(code, 2)
                self.assertIn("both", err)

    def test_negative_or_infinite_prices_are_refused(self):
        for price in ("-1", "inf", "nan"):
            with self.subTest(price=price):
                code, _, _ = self.run_estimate(
                    "--price-in", price, "--price-out", "1"
                )
                self.assertEqual(code, 2)

    def test_prices_without_from_say_the_cost_is_unknown(self):
        code, out, _ = self.run_estimate("--price-in", "3", "--price-out", "15")

        self.assertEqual(code, 0)
        self.assertIn("cost:   unknown", out)


if __name__ == "__main__":
    unittest.main()
