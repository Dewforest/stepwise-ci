# Stepwise · Where did the traceback go?

A local AI agent reads a failing Python build and cites the exception. In one trace the model picked `#218`, the lookup expected `218`, and a second model call spent **91 tokens reading “Run unavailable.”** Stepwise makes that failure reproducible.

[Explore all 128 traces](https://dewforest.github.io/stepwise-ci/demo/) · [Watch the demo](https://dewforest.github.io/stepwise-ci/Stepwise.mp4) · [中文说明](README.zh-CN.md) · [MIT](LICENSE)

[![Stepwise comparing the raw and checked IDs for build 218](preview.jpg)](https://dewforest.github.io/stepwise-ci/demo/)

[Sentry Local evidence](evidence/) · [Before and after with screenshots](DEV-DRAFT.md#traces-and-screenshots)

## Start with the evidence

Open [demo/index.html](demo/index.html) locally to inspect the recorded tool calls, exception lines and Sentry SDK span trees. The file includes the data and works offline. Try these comparisons.

- **#218** shows the exact same model output before and after tool argument validation. The fix spends 39 more tokens and produces a verifiable answer.
- **#211** loses the error to ZIP archive messages. Toggle Quiet to see the same failure with a shorter cleanup and a different build ID.
- **#212** gets the line right with the full log. The shorter view still contains the exception, yet the model cites L01.
- **#440**, in the held-out set, recovers the log and still fails the citation check by one line.

Recompute both scorecards from the chat spans, including every failed attempt. Python 3.10+ is enough for this command.

```bash
python3 audit.py
```

## What changed

The first model call chooses a build ID. A read-only tool selects the log. A second model call returns a class and an original line number, such as `ZeroDivisionError L16`. The verifier checks the actual source line. A separate grader also checks the build and expected exception. Only the grader reads the expected answer.

The three original policies pass the model's argument to a literal lookup. All continue to diagnosis on a miss. The revised policy accepts three ASCII digits with an optional leading `#`, checks that the build matches the request and stops on a mismatch. It passes only nonzero-exit steps to diagnosis. The filtered lines keep their original numbers.

| Policy | Discovery correct | Tokens | Tokens per correct | Held-out correct | Tokens | Tokens per correct |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Full log | 9/16 | 9,860 | 1,095.56 | 6/16 | 9,768 | 1,628.00 |
| Last 12 lines | 4/16 | 4,901 | 1,225.25 | 5/16 | 5,079 | 1,015.80 |
| Failed steps | 8/16 | 3,630 | 453.75 | 9/16 | 3,338 | 370.89 |
| Failed steps + ID check | **12/16** | 3,794 | **316.17** | **10/16** | 3,547 | **354.70** |

The revised tool recovered four missed lookups per original policy in discovery. Those misses had triggered 12 unnecessary diagnosis calls totaling 1,092 tokens. With eight new failure programs, the gain over failed steps alone shrank to one correct answer.

**Control.** Given the log directly, a simple parser finds the unique exception in all 32 full logs and 16 of 32 tails, with zero model calls. Use a parser for this extraction task when the format is reliable. The agent experiment measures what can go wrong once a model chooses a tool argument and cites the result.

**Scope.** [runner.py](runner.py) executes 16 deliberately failing Python programs in isolated temporary workspaces. Each failure is paired with two real archive runs. These are controlled local jobs. Each set has eight distinct failures, 16 log variants and four policies. Paired variants share the same traceback. IDs vary with verbosity, so the toggle can also change the first model response. The holdout ran after the prompt, scorer and fix were set. Token counts come from local MLX inference. Agent times exclude loading and warm-up. No metered inference fees were incurred.

- [Discovery process output](process/builds.json) and [recorded attempts](process/results.json)
- [Held-out process output](holdout/builds.json) and [recorded attempts](holdout/results.json)
- [Earlier synthetic benchmark](demo/synthetic.html), [54 recorded attempts](demo/results.json) and [original video](demo/synthetic.mp4)

## Reproduce the run

The measured machine used Apple Silicon, Python 3.12.15 and MLX. For a lightweight test run on another platform, install only `sentry-sdk==2.78.0` and run `python3 test_stepwise.py -v`. Tests exercise real Python subprocesses, the SDK with an in-memory transport, boundary cases and all released results without loading a model.

For inference on an Apple Silicon Mac, start in the repository root with [uv](https://docs.astral.sh/uv/). The separate download fetches about 3 GB from the public model repository. Skip it if the pinned revision is cached.

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python test_stepwise.py -v
.venv/bin/hf download Qwen/Qwen2.5-Coder-1.5B-Instruct \
  --revision 2e1fd397ee46e1388853d2af2c993145b0f1098a \
  model.safetensors config.json generation_config.json tokenizer.json \
  tokenizer_config.json vocab.json merges.txt
.venv/bin/python trace_ci.py --suite process --output rerun-process
.venv/bin/python trace_ci.py --suite holdout --output rerun-holdout
```

Each run writes an offline `index.html`, measured `results.json` and the original `builds.json`. Choose an empty output directory. The earlier synthetic experiment remains available via `--suite synthetic --rounds 3`. [model.py](model.py) fixes the revision and uses greedy decoding. Interpreter, hardware and model library changes can affect tracebacks, timing or model choices.

## Try your own Python CI log locally

```bash
.venv/bin/python trace_ci.py --log build.log
.venv/bin/python trace_ci.py --log build.json --view failed
```

Plain UTF-8 text counts as one failed step. For step-aware filtering, export a JSON object in this format.

```json
{"steps":[{"name":"prepare","exit_code":0,"lines":["ready"]},{"name":"build","exit_code":1,"lines":["ValueError: bad version"]}]}
```

Accepted views are `full`, `tail` and `failed`. Use logs up to 1 MB with a selected prompt up to 24,000 characters. Imported content is data. The CLI processes it locally, rejects `--send`, creates no report and prints the cited line only after verification. A verified citation confirms the text on that line. Root-cause analysis remains a separate task.

## Inspect the Sentry traces

[trace_ci.py](trace_ci.py) manually instruments a `stepwise.triage` transaction. Each `gen_ai.invoke_agent` contains a build-selection `gen_ai.chat`, a `gen_ai.execute_tool` and, when permitted, a diagnosis `gen_ai.chat`. Input and output tokens are counted only on chat spans.

The bundled replays use the Sentry Python SDK's **in-memory transport**. The harness matches outgoing span IDs and token counts against the SDK event before saving a projection alongside local outputs. A local trace ID identifies a recorded attempt. Viewing the replay sends no telemetry.

### Independent Sentry Local receiver

For the screenshots we repeated all 64 discovery attempts through a second process, the [official Sentry Local CLI](https://cli.sentry.dev/commands/local/). Its [browser UI](https://local.sentry.dev/) reads events from the local receiver. The [dispatch log](evidence/results.json) and [receiver output](evidence/received.jsonl) were captured together. Run `python3 check_receiver.py` to verify each span ID, operation, recorded field and usage count. For example, the build 218 lookup switches from [one error line](evidence/miss.png) to [three diagnostic lines](evidence/fixed.png).

To replicate this local run after setting up the model, start a receiver in one terminal in the repository root. Reserve the loopback port exclusively for this benchmark.

```bash
mkdir capture
npx --yes sentry@4.9.0 local serve --port 18969 --max-envelopes 400 --json --attributes > capture/received.jsonl
```

In a second terminal, run the benchmark in an empty directory and join the two files.

```bash
SENTRY_DSN=http://stepwise@localhost:18969/1 .venv/bin/python trace_ci.py --suite process --send --output capture/run
cp capture/run/results.json capture/results.json
python3 check_receiver.py capture
```

Visit [the local receiver](http://localhost:18969/) while it is running. Select Traces and filter by the fresh trace ID from the terminal. The viewer uses the local receiver on this machine. Press Ctrl+C in the receiver terminal when finished.

### Optional hosted project

To send a fresh, 64-attempt discovery run to a dedicated project, provide its `SENTRY_DSN` privately in the process environment, then run this command once.

```bash
.venv/bin/python trace_ci.py --suite process --send --output sentry-run
```

Only explicit `--send` enables the SDK's network transport. Benchmark telemetry includes model, agent and tool names, fixture IDs, flags, line counts, token counts, timing, random identifiers and standard SDK metadata. The harness excludes prompts, answers, raw tool text and CI logs. Each run gets fresh trace IDs. The command records an upload attempt. Confirm actual receipt in your Sentry project.

1. Locate the `#218 failed` and `#218 checked` IDs printed by the CLI. Search for each in the project's trace explorer using the run's time range.
2. Expand the agent, tool and both chat spans. Compare `stepwise.received_hash`, `stepwise.lookup_ok`, `stepwise.returned_lines` and the diagnosis input and output counts.
3. Capture the two waterfalls with build, policy and usage visible. Crop account and organization details. Keep the trace IDs paired with this exact run's `results.json`. Local SDK views and hosted project screenshots have separate provenance.

## Credits

[Qwen2.5-Coder-1.5B-Instruct](https://huggingface.co/Qwen/Qwen2.5-Coder-1.5B-Instruct) runs via [MLX LM](https://github.com/ml-explore/mlx-lm). Instrumentation follows [Sentry's manual Python agent tracing guide](https://docs.sentry.io/platforms/python/agent-tracing/manual-instrumentation/). Playwright and FFmpeg captured the silent, captioned demo. Codex assisted with implementation, tests and writing. Model weights and third-party dependencies retain their own licenses.
