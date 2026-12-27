"""Read the published runs with only the Python standard library."""
from collections import Counter
import json
from pathlib import Path
import re

from ci import Step
from runner import log_view

HERE = Path(__file__).resolve().parent


def unique_exception(log):
    """A simple control for unambiguous, single-exception Python jobs."""
    hits = re.findall(r"^(L[0-9]+) (?:\w+\.)*(\w+(?:Error|Exception)):", log, re.M)
    if len(hits) == 1:
        line, kind = hits[0]
        return f"{kind} {line}"


def inspect_run(directory):
    records = json.loads((directory / "builds.json").read_text())["builds"]
    results = json.loads((directory / "results.json").read_text())
    count = len(records)
    print(f"\n{directory.name}  |  {count} logs  |  {len(results['runs'])} trace records")
    for policy in ("full", "tail", "failed"):
        correct = 0
        for build in records:
            log = log_view([Step(**step) for step in build["steps"]], policy)
            correct += unique_exception(log) == build["expected"]
        print(f"Local parser / {policy:7}   {correct:>2}/{count}   0 model tokens")
    spent, wins, attempts = Counter(), Counter(), Counter()
    wasted = miss_calls = 0
    for row in results["runs"]:
        policy = row["policy"]
        attempts[policy] += 1
        wins[policy] += row["correct"]
        calls = [s["data"] for s in row["spans"] if s["op"] == "gen_ai.chat"]
        tool, = (s["data"] for s in row["spans"] if s["op"] == "gen_ai.execute_tool")
        for call in calls:
            cost = call["gen_ai.usage.input_tokens"] + call["gen_ai.usage.output_tokens"]
            if cost != call["gen_ai.usage.total_tokens"]:
                raise ValueError(f"Inconsistent token fields in {row['trace']}")
            spent[policy] += cost
            if not tool["stepwise.lookup_ok"] and call["stepwise.phase"] == "diagnose":
                wasted += cost
                miss_calls += 1
    for key, total in spent.items():
        per = round(total / wins[key], 2) if wins[key] else None
        published = results["summary"][key]
        if (wins[key], attempts[key], total, per) != tuple(
            published[k] for k in ("correct", "tasks", "tokens", "per_success")
        ):
            raise ValueError(f"Summary differs from spans for {key}")
        print(f"Agent / {key:14}   {wins[key]:>2}/{attempts[key]}   {total:>5} tokens   {per} per correct answer")
    print(f"After unsuccessful lookups   {miss_calls} diagnosis calls   {wasted} tokens")


if __name__ == "__main__":
    for suite in ("process", "holdout"):
        inspect_run(HERE / suite)
