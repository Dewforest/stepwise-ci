---
title: I fixed my CI agent by spending 39 more tokens
published: false
tags: devchallenge, sentrychallenge
---

*This is a submission for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02)*

## What I Built

Build #218 had a three-line traceback. My agent took 370 milliseconds, used 170 tokens and came back with “Run unavailable.”

I opened the captured log and found the exception on line 16. The agent had never seen that line.

I built **Stepwise** to follow a CI question from the first model call to the exact line of evidence. A small local model chooses a build number. A read-only tool fetches its log. The model then has to name the exception and cite the line where it appears. A verifier checks that line before showing the answer as supported.

I started out trying to shorten the log. The most useful trace turned out to be the one where the agent never saw it.

## Demo

[Compare the two traces](https://dewforest.github.io/stepwise-ci/demo/) · [Watch the captioned demo](https://dewforest.github.io/stepwise-ci/Stepwise.mp4)

The video starts with fresh local inference. The interactive replay lets you inspect every recorded attempt, open the original process output and check the model's citation yourself. Try “Cleanup noise” and switch between Quiet and Verbose.

## Code

[Source, measurements and reproduction commands on GitHub](https://github.com/Dewforest/stepwise-ci)

[Qwen2.5-Coder-1.5B-Instruct](https://huggingface.co/Qwen/Qwen2.5-Coder-1.5B-Instruct) runs locally through [MLX LM](https://github.com/ml-explore/mlx-lm). The agent can also read an exported Python CI log offline. Run `python3 audit.py` to recompute the published totals with the standard library alone.

## How I Traced My Agent with Sentry

I used [Sentry's Python SDK](https://docs.sentry.io/platforms/python/agent-tracing/manual-instrumentation/) to create an agent span with three children.

| Span | The question it answers |
| --- | --- |
| `gen_ai.chat` · choose-run | What did it cost to select a build? |
| `gen_ai.execute_tool` · read_ci | Did the argument include a hash, and did the lookup work? |
| `gen_ai.chat` · diagnose | How many tokens did the model spend reading the result? |

The agent records whether the evidence was visible and whether the citation passed. I can tell a missing log from a bad answer without putting the prompt, raw log or model response into Sentry. The replay joins those spans to the local test outputs.

## What the Traces Showed

On #218 the tool span had `stepwise.received_hash=true` and `stepwise.lookup_ok=false`. The model had returned `#218`. The dictionary key was `218`. The tool returned a single line saying the run was unavailable. The next chat still spent **88 input and 3 output tokens** diagnosing that message.

Across the three original policies, four log variants hit that bug. Twelve pointless diagnosis calls cost 1,092 tokens.

I changed the tool boundary. Accept three digits with an optional leading hash, require an exact match with the requested build, and stop before diagnosis on a mismatch. For a valid lookup, return the nonzero-exit steps with their original line numbers.

The model still picked `#218`. This time it saw the traceback and returned `ZeroDivisionError L16`. The attempt cost **209 tokens**, up from 170.

I counted every token spent, including misses, and divided by the number of correct answers. On my Mac, the median attempt took 408 ms with failed steps alone and 424.5 ms with the ID check, measured at the Sentry Local receiver. The local model has no metered API bill. Tokens measure work here. They exclude the cost of the computer and its electricity.

| Tool policy | Correct | Total tokens | Tokens per correct answer |
| --- | ---: | ---: | ---: |
| Full log | 9/16 | 9,860 | 1,095.56 |
| Last 12 lines | 4/16 | 4,901 | 1,225.25 |
| Failed steps | 8/16 | 3,630 | 453.75 |
| Failed steps + ID check | 12/16 | 3,794 | 316.17 |

Each of eight deliberately failing Python processes produced a real traceback. I archived its artifacts twice, once quietly and once verbosely. The paired logs share a failure and have different build IDs.

I froze the prompts, fix and scoring rule, then ran eight new failure programs. The improvement over failed steps alone shrank from four additional correct answers to **one**, from 9/16 to 10/16. On #440 the agent recovered the log and cited the line immediately above the error.

## Traces and Screenshots

I sent a fresh run to [Sentry Local’s agent tracer](https://cli.sentry.dev/commands/local/#agent-tracing) using the Python SDK’s HTTP transport. The four screenshots below come from [Sentry’s viewer](https://local.sentry.dev/) connected to the local receiver. The events stayed on my machine. I used no hosted project.

**1. The second chat ran even after the lookup failed.** The 370 ms waterfall for build 218 shows the second chat taking 165 ms. The tool returned normally.

![Sentry Local waterfall for trace 2ff1dbc0](https://dewforest.github.io/stepwise-ci/evidence/trace.png)

**2. Operation status and useful output diverged.** For trace `2ff1dbc0`, the tool status is OK but `lookup_ok` is false. Its one line contains only the lookup error.

![Sentry Local tool attributes before the fix](https://dewforest.github.io/stepwise-ci/evidence/miss.png)

**3. The exact same input works after validation.** On `b1ace2cc`, the model still included the hash. The lookup now returns the three lines of evidence.

![Sentry Local tool attributes after the fix](https://dewforest.github.io/stepwise-ci/evidence/fixed.png)

**4. The successful second chat cost 130 tokens.** The original spent 91, which accounts for all 39 extra tokens. The build selector used 79 both times.

![Sentry Local showing 123 input tokens and 7 output tokens](https://dewforest.github.io/stepwise-ci/evidence/usage.png)

I joined the [receiver stream](https://github.com/Dewforest/stepwise-ci/blob/main/evidence/received.jsonl) to the [dispatch log](https://github.com/Dewforest/stepwise-ci/blob/main/evidence/results.json) by trace and span ID. `python3 check_receiver.py` matches 64 traces and 256 spans. This separate run reproduced all 64 answers and usage counts in the [interactive replay](https://dewforest.github.io/stepwise-ci/demo/). Timings and IDs vary between runs.

## Bonus

I gave a short Python parser the same 32 full logs. It found the unique exception in all 32 with zero model calls. Give it only the last 12 lines and it finds 16.

That result changed where I'd put the model. For a single recognizable traceback, let the parser supply the citation. Spend the model call on interpreting what that line means for the developer.

I used Codex to help build Stepwise, test it and prepare this write-up. The jobs are controlled local reproductions. The responses and token counts come from local model inference.
