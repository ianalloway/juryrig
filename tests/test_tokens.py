"""Token accounting: what the provider reported, or an honest "unknown"."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from juryrig import MockJudge, metered
from juryrig.cli import format_usage_table, main
from juryrig.http_judge import HttpJudge
from juryrig.metering import TokenCounting, TokenTally, TokenUsage
from juryrig.providers import AnthropicJudge, OpenAIJudge, _record_tokens

RUBRIC = "Answer must mention photosynthesis chlorophyll sunlight energy"
SCORE = '{"score": 0.8, "reasoning": "fine"}'


def anthropic_payload(content: str, usage: dict | None) -> dict:
    body: dict = {"content": [{"type": "text", "text": content}]}
    if usage is not None:
        body["usage"] = usage
    return body


def openai_payload(content: str, usage: dict | None) -> dict:
    body: dict = {"choices": [{"message": {"content": content}}]}
    if usage is not None:
        body["usage"] = usage
    return body


class TokenUsageTest(unittest.TestCase):
    def test_total_and_arithmetic(self):
        a = TokenUsage(prompt_tokens=10, completion_tokens=5)
        b = TokenUsage(prompt_tokens=1, completion_tokens=2)

        self.assertEqual(a.total_tokens, 15)
        self.assertEqual(a + b, TokenUsage(prompt_tokens=11, completion_tokens=7))
        self.assertEqual(a - b, TokenUsage(prompt_tokens=9, completion_tokens=3))

    def test_subtraction_clamps_at_zero(self):
        # A judge whose counter was reset under the wrapper should read as
        # "nothing measured", never as a negative bill.
        small = TokenUsage(prompt_tokens=1, completion_tokens=1)
        big = TokenUsage(prompt_tokens=9, completion_tokens=9)

        self.assertEqual(small - big, TokenUsage())

    def test_rejects_bad_counts(self):
        for kwargs in (
            {"prompt_tokens": -1},
            {"completion_tokens": -1},
            {"prompt_tokens": 1.5},
            {"prompt_tokens": True},
            {"completion_tokens": "10"},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    TokenUsage(**kwargs)

    def test_tally_is_cumulative(self):
        tally = TokenTally()
        tally.add(3, 4)
        tally.add(1, 1)

        self.assertEqual(
            tally.usage(), TokenUsage(prompt_tokens=4, completion_tokens=5)
        )


class _CountingJudge:
    """A judge that reports tokens, so the wrapper has something to read."""

    name = "counting"

    def __init__(self) -> None:
        self._tokens = TokenTally()

    def token_usage(self) -> TokenUsage:
        return self._tokens.usage()

    def judge(self, *, prompt: str, response: str, rubric: str):
        self._tokens.add(7, 3)
        return MockJudge().judge(prompt=prompt, response=response, rubric=rubric)


class MeteredTokensTest(unittest.TestCase):
    def test_judge_without_token_usage_reports_none(self):
        # None, not zero: nobody counted, so the bill is unknown. A consumer
        # that summed this as 0 would call a paid run free.
        judge = metered(MockJudge())
        judge.judge(prompt="p", response="r", rubric=RUBRIC)

        self.assertIsNone(judge.usage().tokens)
        self.assertIn("tokens=unknown", judge.usage().summary())
        self.assertEqual(judge.usage().tokens_per_call, 0.0)
        self.assertIsNone(judge.usage().projected_tokens(100))

    def test_counting_judge_is_recognised_by_protocol(self):
        self.assertIsInstance(_CountingJudge(), TokenCounting)
        self.assertNotIsInstance(MockJudge(), TokenCounting)

    def test_tokens_are_summed_across_calls(self):
        judge = metered(_CountingJudge())
        for _ in range(3):
            judge.judge(prompt="p", response="r", rubric=RUBRIC)

        usage = judge.usage()
        self.assertEqual(
            usage.tokens, TokenUsage(prompt_tokens=21, completion_tokens=9)
        )
        self.assertEqual(usage.tokens_per_call, 10.0)
        self.assertEqual(usage.projected_tokens(10), 100.0)
        self.assertIn("tokens=30", usage.summary())

    def test_earlier_use_is_not_billed_to_this_audit(self):
        inner = _CountingJudge()
        inner.judge(prompt="p", response="r", rubric=RUBRIC)  # before wrapping

        judge = metered(inner)
        judge.judge(prompt="p", response="r", rubric=RUBRIC)

        # 10 tokens, not 20: the baseline taken at wrap time is subtracted.
        self.assertEqual(judge.usage().tokens.total_tokens, 10)

    def test_projected_tokens_rejects_negative(self):
        with self.assertRaises(ValueError):
            metered(_CountingJudge()).usage().projected_tokens(-1)


class RecordTokensTest(unittest.TestCase):
    def test_malformed_usage_blocks_are_skipped_not_raised(self):
        # Bookkeeping must never break a working judge.
        for usage in (
            None,
            {},
            "nope",
            {"prompt_tokens": 1},
            {"prompt_tokens": "1", "completion_tokens": 2},
            {"prompt_tokens": 1.5, "completion_tokens": 2},
            {"prompt_tokens": -1, "completion_tokens": 2},
            {"prompt_tokens": True, "completion_tokens": 2},
        ):
            with self.subTest(usage=usage):
                tally = TokenTally()
                body = {"usage": usage} if usage is not None else {}
                _record_tokens(tally, body, "prompt_tokens", "completion_tokens")
                self.assertEqual(tally.usage(), TokenUsage())

    def test_well_formed_usage_is_recorded(self):
        tally = TokenTally()
        _record_tokens(
            tally,
            {"usage": {"prompt_tokens": 11, "completion_tokens": 4}},
            "prompt_tokens",
            "completion_tokens",
        )

        self.assertEqual(tally.usage().total_tokens, 15)


class ProviderTokensTest(unittest.TestCase):
    def test_anthropic_counts_judge_and_compare(self):
        judge = AnthropicJudge()
        replies = [
            anthropic_payload(SCORE, {"input_tokens": 100, "output_tokens": 20}),
            anthropic_payload(
                '{"winner": "A"}', {"input_tokens": 200, "output_tokens": 10}
            ),
        ]
        with mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "k"}):
            with mock.patch("juryrig.providers._http_json", side_effect=replies):
                judge.judge(prompt="p", response="r", rubric=RUBRIC)
                judge.compare(prompt="p", a="x", b="y", rubric=RUBRIC)

        self.assertEqual(
            judge.token_usage(),
            TokenUsage(prompt_tokens=300, completion_tokens=30),
        )

    def test_openai_counts_judge_and_compare(self):
        judge = OpenAIJudge()
        replies = [
            openai_payload(SCORE, {"prompt_tokens": 50, "completion_tokens": 5}),
            openai_payload(
                '{"winner": "B"}', {"prompt_tokens": 60, "completion_tokens": 6}
            ),
        ]
        with mock.patch.dict("os.environ", {"OPENAI_API_KEY": "k"}):
            with mock.patch("juryrig.providers._http_json", side_effect=replies):
                judge.judge(prompt="p", response="r", rubric=RUBRIC)
                judge.compare(prompt="p", a="x", b="y", rubric=RUBRIC)

        self.assertEqual(
            judge.token_usage(),
            TokenUsage(prompt_tokens=110, completion_tokens=11),
        )

    def test_http_judge_without_a_usage_block_stays_zero(self):
        # Local servers often omit `usage`. The call still works; only the
        # token column goes unfilled.
        judge = HttpJudge(url="http://127.0.0.1:1/v1/chat/completions", model="m")
        with mock.patch(
            "juryrig.http_judge._http_json",
            return_value=openai_payload(SCORE, None),
        ):
            judge.judge(prompt="p", response="r", rubric=RUBRIC)

        self.assertEqual(judge.token_usage(), TokenUsage())

    def test_metered_provider_reports_the_tokens(self):
        judge = metered(AnthropicJudge())
        with mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "k"}):
            with mock.patch(
                "juryrig.providers._http_json",
                return_value=anthropic_payload(
                    SCORE, {"input_tokens": 9, "output_tokens": 1}
                ),
            ):
                judge.judge(prompt="p", response="r", rubric=RUBRIC)

        usage = judge.usage()
        self.assertEqual(usage.calls, 1)
        self.assertEqual(usage.tokens.total_tokens, 10)


class CliTokenReportingTest(unittest.TestCase):
    """The CLI runs MockJudge, which reports no tokens — so it must say so."""

    CASE_FILE = {
        "rubric": RUBRIC,
        "cases": [
            {
                "prompt": "How do plants make food?",
                "good": "photosynthesis chlorophyll sunlight energy",
                "weak": "Plants eat soil.",
            }
        ],
    }

    def run_cli(self, *args):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cases.json"
            path.write_text(json.dumps(self.CASE_FILE))
            out = io.StringIO()
            with redirect_stdout(out):
                code = main([*args, str(path)])
            return code, out.getvalue()

    def test_audit_json_reports_tokens_null(self):
        _, out = self.run_cli("--json")
        usage = json.loads(out)["usage"]

        self.assertIn("tokens", usage)
        self.assertIsNone(usage["tokens"])

    def test_agree_table_marks_unknown_tokens_with_a_question_mark(self):
        _, out = self.run_cli("agree", "--seeds", "0,1")

        self.assertIn("tokens", out)
        self.assertIn("?", out)

    def test_agree_json_reports_tokens_per_judge(self):
        _, out = self.run_cli("agree", "--seeds", "0,1", "--names", "a,b", "--json")
        usage = json.loads(out)["usage"]

        self.assertEqual(sorted(usage), ["a", "b"])
        for entry in usage.values():
            self.assertIsNone(entry["tokens"])

    def test_table_shows_a_total_when_the_judge_counts(self):
        table = format_usage_table(
            {
                "counts": {
                    "calls": 2,
                    "seconds": 1.0,
                    "seconds_per_call": 0.5,
                    "tokens": {
                        "prompt_tokens": 10,
                        "completion_tokens": 5,
                        "total_tokens": 15,
                    },
                },
                "silent": {
                    "calls": 1,
                    "seconds": 0.1,
                    "seconds_per_call": 0.1,
                    "tokens": None,
                },
            }
        )

        self.assertIn("15", table)
        self.assertIn("?", table)


if __name__ == "__main__":
    unittest.main()
