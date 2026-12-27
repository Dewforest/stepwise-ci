"""Stepwise CI triage. Default transport records SDK envelopes in memory."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from statistics import median
from time import perf_counter
from uuid import uuid4

import sentry_sdk
from sentry_sdk.transport import Transport

from ci import CASES, POLICIES, diagnose_prompt, pick_prompt, read_ci
from model import LocalModel, MODEL, REVISION
from runner import HOLDOUT, Build, diagnose, import_log, log_view, parse_ref, run_jobs, save_capture, verified

AGENT = "Stepwise CI"
LOCAL_DSN = "https://local@offline.invalid/1"
HERE = Path(__file__).resolve().parent
SAFE_ATTRS = frozenset({
    "gen_ai.operation.name", "gen_ai.provider.name", "gen_ai.request.model",
    "gen_ai.response.model", "gen_ai.agent.name", "gen_ai.conversation.id",
    "gen_ai.tool.name", "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens",
    "gen_ai.usage.total_tokens", "stepwise.phase", "stepwise.view",
    "stepwise.returned_lines", "stepwise.correct", "stepwise.has_evidence",
    "stepwise.build", "stepwise.suite",
    "stepwise.received_hash", "stepwise.lookup_ok", "stepwise.verified",
})


class LocalCapture(Transport):
    def __init__(self):
        super().__init__()
        self.span_batches = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            if item.headers["type"] == "span":
                self.span_batches.append(item.payload.json["items"])


def configure(send=False):
    capture = LocalCapture()
    events = []
    dsn = os.environ.get("SENTRY_DSN") if send else LOCAL_DSN
    if not dsn:
        raise ValueError("Set SENTRY_DSN for --send, or omit --send for local mode.")

    def restrict_fields(event, hint):
        # Keep all text and raw logs in the replay. Only fixed metadata leaves the process.
        event = {k: v for k, v in event.items() if k in {
            "type", "transaction", "transaction_info", "contexts", "tags", "timestamp",
            "start_timestamp", "spans", "event_id", "release", "environment", "sdk", "platform",
        }}
        event["tags"] = {k: v for k, v in event["tags"].items()
                         if k in ("stepwise.policy", "stepwise.build", "stepwise.correct", "stepwise.suite")}
        ctx = event["contexts"]["trace"]
        event["contexts"] = {"trace": {k: v for k, v in ctx.items() if k != "data"}}
        for span in event["spans"]:
            span["data"] = {k: v for k, v in span["data"].items() if k in SAFE_ATTRS}
        # The SDK splits AI spans into their own envelope item after this hook.
        events.append(event.copy())
        return event

    sentry_sdk.init(
        dsn=dsn, transport=None if send else capture, traces_sample_rate=1.0,
        default_integrations=False, auto_enabling_integrations=False, spotlight=False,
        send_client_reports=False, release="stepwise@2.0", server_name="stepwise",
        environment="demo" if send else "offline", before_send_transaction=restrict_fields,
        before_send=lambda event, hint: None,
    )
    return events, capture


@contextmanager
def operation(kind, name, session):
    with sentry_sdk.start_span(op=f"gen_ai.{kind}", name=f"{kind} {name}") as span:
        span.set_data("gen_ai.operation.name", kind)
        span.set_data("gen_ai.agent.name", AGENT)
        span.set_data("gen_ai.conversation.id", session)
        yield span


def chat(model, prompt, phase, session):
    with operation("chat", MODEL, session) as span:
        span.set_data("gen_ai.provider.name", "mlx")
        span.set_data("gen_ai.request.model", MODEL)
        span.set_data("stepwise.phase", phase)
        text, input_count, output_count = model(prompt)
        span.set_data("gen_ai.response.model", MODEL)
        span.set_data("gen_ai.usage.input_tokens", input_count)
        span.set_data("gen_ai.usage.output_tokens", output_count)
        span.set_data("gen_ai.usage.total_tokens", input_count + output_count)
        return text


def run_case(case, policy, model, builds=None, suite="synthetic"):
    session = uuid4().hex
    with sentry_sdk.start_transaction(op="task", name="stepwise.triage") as transaction:
        transaction.set_tag("stepwise.suite", suite)
        transaction.set_tag("stepwise.policy", policy)
        transaction.set_tag("stepwise.build", case.run)
        with operation("invoke_agent", AGENT, session) as agent:
            start = perf_counter()
            question = pick_prompt(case)
            agent.set_data("stepwise.build", case.run)
            agent.set_data("stepwise.suite", suite)
            picked = chat(model, question, "choose-run", session)
            with operation("execute_tool", "read_ci", session) as tool:
                tool.set_data("gen_ai.tool.name", "read_ci")
                run = parse_ref(picked) if policy == "checked" or suite == "file" else picked
                if builds is None:
                    log = read_ci(run, policy)
                else:
                    view = "failed" if policy == "checked" else policy
                    log = log_view(builds[run].steps, view) if run == case.run else "Run unavailable"
                tool.set_data("stepwise.received_hash", picked.startswith("#"))
                tool.set_data("stepwise.lookup_ok", run == case.run)
                tool.set_data("stepwise.returned_lines", len(log.splitlines()))
                tool.set_data("stepwise.view", policy)
            prompt = diagnose_prompt(log) if builds is None else diagnose(log)
            if len(prompt) > 24_000:
                raise ValueError("Trim this view below 24,000 characters before inference")
            # Only historical baselines keep going when lookup fails.
            blocked = (policy == "checked" or suite == "file") and run != case.run
            answer = "Needs review" if blocked else chat(model, prompt, "diagnose", session)
            elapsed = (perf_counter() - start) * 1000
            # Ground truth enters the evaluation only after the agent returns.
            if builds is None:
                cited = case.diagnostic.split()[0] in log.split()
                accepted = None
                correct = run == case.run and cited and answer.casefold() == case.expected.casefold()
            else:
                accepted = run == case.run and verified(answer, log)
                cited = verified(case.expected, log) if case.expected else None
                correct = accepted and answer.rsplit(".", 1)[-1] == case.expected if case.expected else None
                agent.set_data("stepwise.verified", accepted)
            agent.set_data("stepwise.correct", correct)
            agent.set_data("stepwise.has_evidence", cited)
            agent.set_data("stepwise.view", policy)
            transaction.set_tag("stepwise.correct", str(correct).lower())
            trace_id = transaction.trace_id
    return {"build": case.run, "title": case.title, "policy": policy, "picked": picked, "resolved": run,
            "archive": case.cleanup, "verified": accepted,
            "answer": answer, "expected": case.expected, "correct": correct, "log": log,
            "evidence": cited, "ms": round(elapsed, 2), "trace": trace_id}


def attach_trace(observation, event):
    if event["contexts"]["trace"]["trace_id"] != observation["trace"]:
        raise ValueError("Mismatched transaction")
    spans = []
    for span in event["spans"]:
        data = {k: v for k, v in span["data"].items() if k.startswith(("gen_ai.", "stepwise."))}
        spans.append({k: span[k] for k in ("op", "span_id", "parent_span_id", "start_timestamp", "timestamp")}
                     | {"data": data})
    calls = [s["data"] for s in spans if s["op"] == "gen_ai.chat"]
    if len(calls) not in (1, 2):
        raise ValueError("Missing model usage spans")
    observation["spans"] = spans
    observation["input"] = sum(s["gen_ai.usage.input_tokens"] for s in calls)
    observation["output"] = sum(s["gen_ai.usage.output_tokens"] for s in calls)
    return observation


def assert_delivery(row, batch):
    """Verify the local SDK's outgoing spans against the pre-send snapshot."""
    spans = {s["span_id"]: s for s in row["spans"]}
    if len(batch) != len(spans) or len(spans) not in (3, 4):
        raise ValueError("Expected agent, one or two model calls, and a tool")
    for item in batch:
        span = spans[item["span_id"]]
        attrs = item["attributes"]
        if item["trace_id"] != row["trace"] or attrs["sentry.op"]["value"] != span["op"]:
            raise ValueError("Incorrect outgoing span identity")
        for key, value in span["data"].items():
            if key.startswith("gen_ai.usage.") and attrs[key]["value"] != value:
                raise ValueError("Incorrect outgoing Sentry token usage")


def summarize(rows):
    summaries = {}
    for policy in (POLICIES + ("checked",) if any(r["policy"] == "checked" for r in rows) else POLICIES):
        group = [row for row in rows if row["policy"] == policy]
        wins = sum(row["correct"] for row in group)
        tokens = sum(row["input"] + row["output"] for row in group)
        summaries[policy] = {
            "tokens": tokens, "correct": wins, "tasks": len(group),
            "per_success": round(tokens / wins, 2) if wins else None,
            "median_ms": round(median(row["ms"] for row in group), 1),
        }
    return summaries


def write_replay(path, datasets):
    if datasets[0]["suite"] == "synthetic":
        template = (HERE / "viewer.html.in").read_text()
        text = template.replace("__RESULTS_JSON__", json.dumps(datasets[0]).replace("<", r"\u003c"))
    else:
        template = (HERE / "lab.html.in").read_text()
        text = template.replace("__STUDIES__", json.dumps(datasets).replace("<", r"\u003c"))
    path.write_text(text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--send", action="store_true", help="Send new benchmark spans to SENTRY_DSN")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--suite", choices=("synthetic", "process", "holdout"), default="synthetic")
    source.add_argument("--log", type=Path, help="Read your own plain-text log or per-step JSON offline")
    parser.add_argument("--view", choices=POLICIES, help="For --log only. Defaults to failed steps")
    parser.add_argument("--rounds", type=int, choices=range(1, 11), default=1)
    parser.add_argument("--output", type=Path, default=Path("run"))
    args = parser.parse_args()
    if args.log:
        if args.send:
            parser.error("Private log analysis is offline only")
        imported = Build("100", "Read the CI output", "import", import_log(args.log))
        configure()
        result = run_case(imported, args.view or "failed", LocalModel(), {"100": imported}, "file")
        if not result["verified"]:
            print("Needs review:", repr(result["answer"]))
            return
        print("Verified citation:", result["answer"])
        ref = result["answer"].split()[1]
        cited = next(line for line in result["log"].splitlines() if line.startswith(ref + " "))
        print(cited if cited.isprintable() else repr(cited))
        return
    if args.view:
        parser.error("--view requires --log")
    if args.output.exists() and any(args.output.iterdir()):
        parser.error("Use an empty --output directory. Captured evidence is preserved.")
    args.output.mkdir(parents=True, exist_ok=True)
    builds = None
    cases = CASES
    policies = POLICIES
    if args.suite != "synthetic":
        cases = run_jobs() if args.suite == "process" else run_jobs(HOLDOUT, first=430)
        policies = POLICIES + ("checked",)
        save_capture(cases, args.output / "builds.json")
        builds = {c.run: c for c in cases}
    events, capture = configure(args.send)
    model = LocalModel()
    model("Reply with the word ready.")  # Discard warm-up, including Metal compilation.
    rows = []
    for trial in range(args.rounds):
        for idx, case in enumerate(cases):
            offset = (trial + idx) % len(policies)
            for policy in policies[offset:] + policies[:offset]:
                result = run_case(case, policy, model, builds, args.suite)
                if len(events) != len(rows) + 1:
                    raise RuntimeError("Sentry SDK did not capture one transaction for this run")
                row = attach_trace(result, events[-1])
                if not args.send:
                    assert_delivery(row, capture.span_batches[-1])
                row["round"] = trial + 1
                rows.append(row)
                print(f'#{case.run} {policy:6s} {row["answer"]!r} | {row["input"] + row["output"]} tokens '
                      f'| {row["ms"]:.0f} ms | {"PASS" if row["correct"] else "MISS"} | {row["trace"]}', flush=True)
    sentry_sdk.flush(timeout=15)
    data = {
        "created": datetime.now(timezone.utc).isoformat(), "model": MODEL, "revision": REVISION,
        "suite": args.suite,
        "transport": "remote attempt" if args.send else "local capture", "rounds": args.rounds,
        "summary": summarize(rows), "runs": rows,
    }
    json_text = json.dumps(data, indent=2, ensure_ascii=False)
    (args.output / "results.json").write_text(json_text + "\n")
    if builds:
        data["builds"] = json.loads((args.output / "builds.json").read_text())["builds"]
    write_replay(args.output / "index.html", [data])
    print(json.dumps(data["summary"], indent=2))


if __name__ == "__main__":
    main()
