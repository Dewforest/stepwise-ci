# Stepwise · 追踪 CI Agent 为什么漏掉报错行

[交互回放](demo/index.html) · [视频](Stepwise.mp4) · [English](README.md)

新版在临时目录中实际执行 16 个有意触发失败的 Python 程序。每个程序跑两种归档方式，保留相同的故障和不同的构建号。4 种工具策略共产生 128 条本地 Sentry SDK 追踪。点击对照表可查看原始日志、模型回答和对应的 token 用量。

**#218** 的模型输出带了井号，工具查不到构建。第二次推理仍花了 91 个 token。校验器允许一个可选的井号，检查三位数字是否精确匹配当前构建，并在校验失败时停止。修复后单次成本从 170 增至 209 个 token，模型正确返回了 `ZeroDivisionError L16`。

- 发现集的失败步骤策略答对 8/16，加上 ID 校验后答对 12/16。每个正确答案平均消耗从 453.75 降到 316.17 个 token。
- 固定提示词、修复和评分规则后，用 8 个新故障复测。正确数从 9/16 增至 10/16，每个正确答案平均消耗从 370.89 降到 354.70 个 token。#440 找到了日志，模型却报错了行号。
- 直接把 32 份完整日志给简单的 Python 解析器，它能找到全部唯一异常行。只保留最后 12 行时，能找到其中 16 份。异常格式稳定时，优先由解析器定位证据。

运行 `python3 audit.py` 可复核所有新样本的 token 汇总和解析器对照，无需模型。用下方步骤安装依赖与权重后，在项目目录运行以下命令。

```bash
.venv/bin/python trace_ci.py --suite process --output rerun-process
.venv/bin/python trace_ci.py --suite holdout --output rerun-holdout
.venv/bin/python trace_ci.py --log build.log
```

原始文本按单个失败步骤处理。按退出码过滤请使用 [JSON 导入格式](README.md#try-your-own-python-ci-log-locally)。私有日志仅在本地处理，禁止与 `--send` 同用。离线回放来自 SDK 内存传输。如需向已授权的专用 Sentry 项目复跑，请按 [Sentry 核验说明](README.md#inspect-the-sentry-traces) 操作，使用新一轮追踪 ID 检查实际接收情况。

## 独立接收核验

第二次执行发现集时，SDK 通过 HTTP 向 Sentry Local 发送了 64 条追踪。官方浏览器界面从本机读取到 256 个 AI 节点。构建 218 的 [调用时间线](evidence/trace.png)、[修复前](evidence/miss.png)、[修复后](evidence/fixed.png) 和 [第二次推理用量](evidence/usage.png) 均截自官方页面。运行 `python3 check_receiver.py` 可离线对照两份记录，复跑方法见 [英文说明](README.md#independent-sentry-local-receiver)。本次未使用 Sentry 云端项目。

## 早期合成日志实验

[旧版离线回放](demo/synthetic.html) 和 [旧版视频](demo/synthetic.mp4) 保留 6 个合成构建的 54 条实测记录。以下结果单独统计。

在同一台 Apple M4 Pro 上，用本地 Qwen2.5-Coder-1.5B-Instruct 诊断 6 个合成的 CI 故障。每种策略各跑 3 轮，按构建和轮次轮换测试顺序。正确要求包括选择正确构建、看到真实错误 ID、答对分类及 ID。每次正确诊断成本将失败时消耗的 Token 一起计入。

| 工具交给模型的内容 | 总 Token | 正确次数 | 每次正确诊断的 Token | 中位耗时 |
|---|---:|---:|---:|---:|
| 全量构建日志 | 19,923 | 12/18 | 1,660.25 | 737.0 ms |
| 最后 12 行 | 5,931 | 3/18 | 1,977 | 380.2 ms |
| 非零退出码步骤 | 3,915 | 15/18 | 261 | 391.3 ms |

仅保留失败步骤，较全量日志少用了 **80.3%** 的 Token。直接截尾虽然少用了 70.2%，每次正确诊断的 Token 却多了 **19.1%**。四个用例专门设置了长清理阶段，结论适用于这组测试。重复轮次可检查稳定性，独立构建只有 6 个。未测机器折旧与电费。

建议先在回放里看三例。

- **#692** 的打包过程磁盘空间不足。最后 12 行只有清理操作，模型回答超时。按步骤读取只需 4 行，模型答对。
- **#825** 的全量输入保留了错误，模型却只给类别。过滤后它同时给出诊断 ID。
- **#416** 保留了断言错误 E82，但过滤后模型仍答成超时 E83。页面区分证据可见和答案正确。

## 在本机复跑合成实验

实测环境为 Apple Silicon、macOS 27.3、Python 3.12、MLX。命令从本目录执行。用 [uv](https://docs.astral.sh/uv/) 建立独立环境。若已有对应模型缓存，安装后直接跑测试与推理。

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python test_stepwise.py -v
.venv/bin/python trace_ci.py --rounds 3 --output rerun
```

缺少权重时，单独运行下面的命令从公开模型仓库下载约 3 GB，然后重试推理。正式运行使用本地缓存，模型版本固定。

```bash
.venv/bin/hf download Qwen/Qwen2.5-Coder-1.5B-Instruct \
  --revision 2e1fd397ee46e1388853d2af2c993145b0f1098a \
  model.safetensors config.json generation_config.json tokenizer.json \
  tokenizer_config.json vocab.json merges.txt
```

打开新生成的 `rerun/index.html`。运行不会覆盖已有结果，再跑请选新的空输出目录。默认一轮，参数 `--rounds 3` 复现正式规模。模型加载和一次预热排除在计时之外，硬件及并发负载会影响耗时。

## 可核查的材料

- [ci.py](ci.py) 包含 6 条开发样本、另外 6 条测量样本和冻结后的两个提示。终端工具仅从合成构建表中读取给定 ID，筛选依据是退出码。
- [model.py](model.py) 通过 MLX 本地贪心解码，直接使用模型报告的输入与生成 Token。
- [trace_ci.py](trace_ci.py) 为每次尝试记录 1 个 Agent、2 个模型和 1 个工具 span。统计只汇总模型 span。默认使用内存传输，核对 SDK 发出前的事件和最终封装中的 4 个 span。
- [demo/results.json](demo/results.json) 保存正式运行的输出、合成日志、计时与 SDK 字段摘录。可按 trace ID 在回放和该文件之间核对。
- [test_stepwise.py](test_stepwise.py) 验证测试集隔离、失败步骤筛选、离线捕获、误选构建、零命中分母、发送开关和随附数据一致性。
