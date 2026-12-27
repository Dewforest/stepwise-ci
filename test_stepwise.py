import json
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from audit import unique_exception
from ci import CASES, PILOT, POLICIES, Step, read_ci
from runner import HOLDOUT, JOBS, import_log, log_view, parse_ref, run_jobs, verified
from trace_ci import attach_trace, assert_delivery, configure, main, run_case, summarize


class StepwiseTests(unittest.TestCase):
    def test_study_inputs(self):
        self.assertFalse({c.run for c in CASES} & {c.run for c in PILOT})
        for case in CASES:
            full = read_ci(case.run, "full")
            self.assertIn(case.diagnostic, full)
            self.assertIn(case.diagnostic, read_ci(case.run, "failed"))
            self.assertEqual(read_ci(case.run, "tail").splitlines(), full.splitlines()[-12:])
            self.assertEqual(case.diagnostic in read_ci(case.run, "tail"), case.cleanup <= 8)

    def test_synthetic_tool_does_not_open_files(self):
        self.assertEqual(read_ci("../README.md", "failed"), "Run unavailable")
        with self.assertRaises(ValueError):
            read_ci(CASES[0].run, "other")

    def test_sdk_offline(self):
        case = CASES[0]
        with patch("socket.socket.connect", side_effect=AssertionError("Network access")):
            events, capture = configure()
            def script(prompt):
                return (case.run, 21, 2) if "three digits" in prompt else (case.expected, 67, 3)
            for i, policy in enumerate(POLICIES):
                row = attach_trace(run_case(case, policy, script), events[i])
                assert_delivery(row, capture.span_batches[i])
                self.assertEqual(row["input"], 88)
                self.assertEqual(row["output"], 5)
                self.assertEqual(row["correct"], policy != "tail")
                self.assertEqual([s["op"] for s in row["spans"]], [
                    "gen_ai.invoke_agent", "gen_ai.chat", "gen_ai.execute_tool", "gen_ai.chat",
                ])
                agent, *children = row["spans"]
                self.assertTrue(all(s["parent_span_id"] == agent["span_id"] for s in children))
                self.assertNotIn("test group passed", json.dumps(capture.span_batches[i]))

    def test_wrong_build_cannot_score(self):
        case = CASES[0]
        configure()
        row = run_case(case, "full", lambda p: (CASES[1].run if "three digits" in p else case.expected, 5, 2))
        self.assertFalse(row["correct"])

    def test_no_division_by_zero(self):
        rows = [dict(policy=p, input=7, output=2, ms=20, correct=False) for p in POLICIES]
        self.assertIsNone(summarize(rows)["tail"]["per_success"])
        rows.append(dict(policy="tail", input=5, output=4, ms=40, correct=True))
        self.assertEqual(summarize(rows)["tail"]["per_success"], 18)

    def test_missing_dsn(self):
        with patch.dict("os.environ", {"SENTRY_DSN": ""}):
            with self.assertRaisesRegex(ValueError, "SENTRY_DSN"):
                configure(True)

    def test_released_data(self):
        data = json.loads((Path(__file__).parent / "demo/results.json").read_text())
        rows = data["runs"]
        self.assertEqual(len(rows), len(CASES) * len(POLICIES) * data["rounds"])
        self.assertEqual(len(rows), len({r["trace"] for r in rows}))
        self.assertEqual(len(rows), len({(r["policy"], r["round"], r["build"]) for r in rows}))
        for row in rows:
            chats = [s["data"] for s in row["spans"] if s["op"] == "gen_ai.chat"]
            self.assertEqual(sum(s["gen_ai.usage.total_tokens"] for s in chats), row["input"] + row["output"])
            self.assertEqual(row["log"], read_ci(row["picked"], row["policy"]))
            case = next(c for c in CASES if c.run == row["build"])
            self.assertEqual(row["correct"], row["answer"].casefold() == case.expected.casefold()
                             and row["picked"] == row["build"] and case.diagnostic in row["log"])
        self.assertEqual(summarize(rows), data["summary"])


class ProcessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.builds = run_jobs(JOBS[4:5], first=218)

    def test_paired_subprocesses(self):
        a, b = self.builds
        self.assertEqual(a.steps[:2], b.steps[:2])
        self.assertEqual([s.exit_code for s in a.steps], [0, 1, 0])
        self.assertEqual(a.expected, b.expected)
        self.assertTrue(verified(a.expected, log_view(a.steps, "tail")))
        self.assertFalse(verified(b.expected, log_view(b.steps, "tail")))
        self.assertTrue(verified(b.expected, log_view(b.steps, "failed")))
        self.assertEqual(log_view(a.steps, "failed"), log_view(b.steps, "failed"))

    def test_exact_build_id(self):
        for arg in ("#218", "218"):
            self.assertEqual(parse_ref(arg), "218")
        for arg in ("##218", "x218", " 218", "#218 219", "0218", "２１８", "218\n"):
            self.assertIsNone(parse_ref(arg))

    def test_reject_wrong_build_before_diagnosis(self):
        case = self.builds[0]
        events, capture = configure()
        for i, picked in enumerate(("#219", "bad")):
            answers = iter([(picked, 11, 2)])
            row = run_case(case, "checked", lambda p: next(answers), {}, "process")
            attach_trace(row, events[i])
            assert_delivery(row, capture.span_batches[i])
            self.assertFalse(row["correct"])
            self.assertFalse(row["verified"])
            self.assertEqual(len(row["spans"]), 3)
            self.assertEqual(row["input"] + row["output"], 13)

    def test_remote_fields_exclude_prompts_logs_and_responses(self):
        case = self.builds[0]
        replies = iter([("#218", 15, 3), (case.expected, 40, 7)])
        events, capture = configure()
        row = run_case(case, "checked", lambda p: next(replies), {case.run: case}, "process")
        self.assertTrue(row["correct"])
        assert_delivery(attach_trace(row, events[0]), capture.span_batches[0])
        raw = json.dumps(capture.span_batches)
        for forbidden in ("ZeroDivisionError", "#218", "three digits", "division by zero", "Traceback"):
            self.assertNotIn(forbidden, raw)
        tool = next(s for s in row["spans"] if s["op"] == "gen_ai.execute_tool")
        self.assertTrue(tool["data"]["stepwise.received_hash"])
        self.assertTrue(tool["data"]["stepwise.lookup_ok"])

    def test_citation_checks_class_and_original_line(self):
        log = "L21 json.decoder.JSONDecodeError: malformed\nL22 context KeyError: example"
        self.assertTrue(verified("JSONDecodeError L21", log))
        self.assertTrue(verified("json.decoder.JSONDecodeError L21", log))
        for answer in ("KeyError L22", "JSONDecodeError L22", "JSONDecodeError L02",
                       "my.JSONDecodeError L21", "Error L21", "JSONDecodeError L21 confirmed"):
            self.assertFalse(verified(answer, log))

    def test_parser_control_requires_one_unambiguous_exception(self):
        self.assertIsNone(unique_exception("L12 all good"))
        self.assertIsNone(unique_exception("L12 KeyError: one\nL13 ValueError: two"))
        self.assertEqual(unique_exception("L12 json.decoder.JSONDecodeError: bad"), "JSONDecodeError L12")

    def test_offline_import(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "build.log"
            source.write_text("prepare\nValueError: bad\n")
            self.assertEqual(log_view(import_log(source), "failed"), "L01 prepare\nL02 ValueError: bad")
            source = Path(tmp) / "build.json"
            steps = [{"name": "prepare", "lines": ["ok"], "exit_code": 0},
                     {"name": "test", "lines": ["ValueError: bad"], "exit_code": 1}]
            source.write_text(json.dumps({"steps": steps}))
            self.assertEqual(log_view(import_log(source), "failed"), "L02 ValueError: bad")
            steps[1]["lines"] = ["one\ntwo"]
            source.write_text(json.dumps({"steps": steps}))
            with self.assertRaises(ValueError):
                import_log(source)

    def test_refuse_sending_private_log_even_if_dsn_set(self):
        with patch("sys.argv", ["trace_ci.py", "--log", "private.txt", "--send"]), \
             patch.dict("os.environ", {"SENTRY_DSN": "https://local@offline.invalid/1"}), \
             redirect_stderr(StringIO()) as stream, self.assertRaises(SystemExit):
            main()
        self.assertIn("offline only", stream.getvalue())

    def test_regrade_every_recorded_attempt(self):
        self.assertFalse({j[2] for j in JOBS} & {j[2] for j in HOLDOUT})
        trace_ids = set()
        for suite in ("process", "holdout"):
            root = Path(__file__).parent / suite
            data = json.loads((root / "results.json").read_text())
            builds = {b["run"]: b for b in json.loads((root / "builds.json").read_text())["builds"]}
            self.assertEqual(len(builds), 16)
            self.assertEqual(summarize(data["runs"]), data["summary"])
            self.assertEqual(len(set((r["policy"], r["build"]) for r in data["runs"])), 64)
            for row in data["runs"]:
                self.assertNotIn(row["trace"], trace_ids)
                trace_ids.add(row["trace"])
                case = builds[row["build"]]
                steps = [Step(**s) for s in case["steps"]]
                policy = row["policy"]
                picked = parse_ref(row["picked"]) if policy == "checked" else row["picked"]
                hit = picked == case["run"]
                view = "failed" if policy == "checked" else policy
                log = log_view(steps, view) if hit else "Run unavailable"
                self.assertEqual(log, row["log"])
                self.assertEqual(case["expected"], row["expected"])
                self.assertTrue(verified(case["expected"], log_view(steps, "full")))
                self.assertEqual(row["evidence"], verified(case["expected"], log))
                self.assertEqual(row["verified"], verified(row["answer"], log))
                self.assertEqual(row["correct"], row["verified"] and
                                 row["answer"].rsplit(".", 1)[-1] == case["expected"])
                chats = [s["data"] for s in row["spans"] if s["op"] == "gen_ai.chat"]
                self.assertEqual(sum(s["gen_ai.usage.input_tokens"] for s in chats), row["input"])
                self.assertEqual(sum(s["gen_ai.usage.output_tokens"] for s in chats), row["output"])
        self.assertEqual(len(trace_ids), 128)


if __name__ == "__main__":
    unittest.main()
