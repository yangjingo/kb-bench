# KB-Bench CLI 使用指南

在评测站点的 `/submit` 获取 wheel。下文的 `WHEEL_URL` 可以是可访问的下载地址，也可以是本地 wheel 文件路径。所有命令调用同一个 Python 模块。

```sh
uvx --from "WHEEL_URL" python -m bench_cli.cli --version
uvx --from "WHEEL_URL" python -m bench_cli.cli --help
```

在 `/submit` 点击「复制给 Agent」，将指令粘贴到 Harness。指令包含当前站点、[KB-BENCH-SUBMIT.md](../website/frontend/public/KB-BENCH-SUBMIT.md) 和 wheel 的下载地址。先确认站点并在运行环境中配置对应令牌，再由 Agent 下载指南和工具。如果 `uvx` 报 `unexpected header`，从当前提交页重新下载 wheel，检查响应能作为 ZIP 打开。

## 服务和数据

- `KB_SITE_API` 是管理员提供的站点根网址，CLI 自行选择 API 路径。每次更换环境时都核对地址。
- `KB_API_TOKEN` 由管理员签发，并通过进程环境注入。计划、提交和查分分别需要对应的 `eval:run`、`submission:write` 和 `eval:read` 权限。显式 `--api` 和 `--token` 优先。令牌只用于签发它的站点。
- 公开冻结集可直接列出和下载。CLI 检查文件长度和 SHA-256 后才发布到目标目录。隐藏集作答输入由受控运行分题交付。
- `list` 提供数据集 ID、摘要和支持的 Profile。旧服务未返回 `combinations` 时，查看 `profile_hint`，再用 `doctor -d DATASET_ID --profile PROFILE` 或评测预览核对。全量 Demo950 使用 `full`。

```sh
uvx --from "WHEEL_URL" python -m bench_cli.cli doctor
uvx --from "WHEEL_URL" python -m bench_cli.cli list
uvx --from "WHEEL_URL" python -m bench_cli.cli list --detail demo950@demo950
uvx --from "WHEEL_URL" python -m bench_cli.cli download -d demo950@demo950 --dir ./dataset
```

检查 `doctor` 的 `evaluation_api` 和 `token_valid`，再用带数据集和 Profile 的体检或 `eval` 预览确认计划授权。令牌缺失时，请用户向管理员申请并注入运行环境。受限数据读取另需授权。

## 预览并执行

先从当前会话核对精确模型 ID、供应商、Harness 名称和实际版本，再连同执行方式、数据集和 Profile 一起请用户确认。`doctor` 的 `harness.version` 只探测本机 Pi。其他 Harness 使用自身的版本命令或应用信息，并按下方「提交已有答卷」生成计划。预览与确认配置有差异时，先重新确认。

本地 Pi 从 `VERIFY_LM_BASE_URL` 和 `VERIFY_LM_API_KEY` 读取 OpenAI 兼容网关。用 `--gateway-url` 将已确认地址的摘要写入配置，执行时会校验。榜单显示名可用 `--model-name` 设置，实际模型 ID 记录在 `model.snapshot`。

```sh
uvx --from "WHEEL_URL" python -m bench_cli.cli init-agent --model "MODEL_ID" --provider "PROVIDER" --gateway-url "GATEWAY_URL"
uvx --from "WHEEL_URL" python -m bench_cli.cli doctor -c agent.yaml -d demo950@demo950 --profile full
uvx --from "WHEEL_URL" python -m bench_cli.cli eval -c agent.yaml -d demo950@demo950 --profile full
uvx --from "WHEEL_URL" python -m bench_cli.cli eval -c agent.yaml -d demo950@demo950 --profile full --execute --out-dir ./bundle
```

核对 `evaluation_target`、数据集摘要、Profile 和预期 Trial 数。默认 `eval` 只预览，`--execute` 执行并提交。使用 `--repeat N` 和可选的 `--seed S` 时，预览和执行填写相同参数。需要显式进度时使用 `--progress`，静默用 `--quiet`。

托管运行在预览及执行时加 `--remote`，使用已登记的配置，省略 `--out-dir`。认证或隐藏评测的部署条件见 [服务部署](../docker/README.md)。

## 提交已有答卷

先以实际的执行配置生成外部计划。答卷 `results.jsonl` 每行对应一个计划 Trial，保留失败记录。

```json
{"task_id":"TASK_ID","repeat_index":1,"execution_attempt":1,"status":"completed","output":{"answer":"B","citations":[]}}
```

```sh
uvx --from "WHEEL_URL" python -m bench_cli.cli eval -c agent.yaml -d demo950@demo950 --profile full --plan-file plan.json
uvx --from "WHEEL_URL" python -m bench_cli.cli bundle results.jsonl --plan plan.json --out-dir ./bundle
uvx --from "WHEEL_URL" python -m bench_cli.cli eval --bundle ./bundle
uvx --from "WHEEL_URL" python -m bench_cli.cli eval --bundle ./bundle --execute
```

`bundle` 生成 `manifest.json`、`config.json` 和逐题答卷。第一次 `eval --bundle` 本地校验，带 `--execute` 时打包上传并等待服务器评分。上传失败可用原目录补交，CLI 按计划 ID 和 manifest 摘要复用默认幂等键。清单的 `content_digest` 用于按作答内容比较证据。

### 执行轨迹

本地 Pi 记录实际传入的提示词、可见回复和观测到的时间。外部运行器可生成模板，填入实际执行数据后随答卷打包。

```sh
uvx --from "WHEEL_URL" python -m bench_cli.cli bundle --trace-template trace.jsonl
uvx --from "WHEEL_URL" python -m bench_cli.cli bundle results.jsonl --plan plan.json --out-dir ./bundle --traces trace.jsonl
```

每行绑定 `task_id`、`repeat_index` 和 `execution_attempt`。每个步骤记录 ISO 8601 起止时间、状态及 `inputs`、`outputs`。未观测的值填 `null`。CLI 校验 Trial 关联和步骤时间，并将 Trace 文件摘要写入清单。

## 提交 Terminal-v2 产物

管理员同步 `terminal-v2@pilot-1` 后，配置站点和具备 `eval:run`、`submission:write`、`eval:read` 的令牌。用实际 Model 和 Harness 填写 AgentConfig。下载并解压题包，跟随 `public/instruction.md` 生成 `reconciliation.json`。

```sh
uvx --from "WHEEL_URL" python -m bench_cli.cli download -d terminal-v2@pilot-1 --dir ./terminal-pack
uvx --from "WHEEL_URL" python -m bench_cli.cli eval -d terminal-v2@pilot-1 -p full -c agent.yaml --plan-file ./terminal-plan.json
uvx --from "WHEEL_URL" python -m bench_cli.cli bundle ./output/reconciliation.json --plan ./terminal-plan.json --out-dir ./terminal-bundle
uvx --from "WHEEL_URL" python -m bench_cli.cli eval --bundle ./terminal-bundle --execute
uvx --from "WHEEL_URL" python -m bench_cli.cli leaderboard --dataset terminal-v2@pilot-1 --profile full --top 10
```

CLI 将原始产物和摘要一起提交，服务端按冻结的参考 JSON 判分。管理员可在「待审核」下载 ZIP 查验。审核通过后，公开成绩可在「评测集与示例」选中该版本并点「查看该版本榜单」，或用 CLI 查阅。

## 评分和审核

```sh
uvx --from "WHEEL_URL" python -m bench_cli.cli submission SUBMISSION_ID --wait
uvx --from "WHEEL_URL" python -m bench_cli.cli submission SUBMISSION_ID --section score
uvx --from "WHEEL_URL" python -m bench_cli.cli submission SUBMISSION_ID --section review
uvx --from "WHEEL_URL" python -m bench_cli.cli submission SUBMISSION_ID --format md
uvx --from "WHEEL_URL" python -m bench_cli.cli leaderboard --dataset demo950@demo950 --profile full --top 10
```

- `status: scored` 且有 `assessment_set_id` 表示评分完成。用 `summary.coverage` 核对覆盖率。执行失败和答案错误分别报告。
- `review_status: verified` 且 `reviewed_set_id` 对应该评分集合时，公开提交具备入榜条件。用同一个 `submission_id` 继续追踪。
- 使用托管 Evaluation ID 时可加 `--section score --failed-only` 筛选失败 Trial，或以 `--section trace --task TASK_ID` 读取授权轨迹。外部答卷的客户端 Trace 由管理员在 MLflow 查看。评分完成后，`--section score --show-answers` 需要独立的 `answers:read` 授权。
- 总耗时使用累计 Trial 耗时。缺少用量或计时时按字段覆盖率显示。分组榜单的 `--top` 分别返回每组前 N。
- 管理员在 [MLflow](website.md#mlflow-评分与追踪) 使用原生 Compare。机器门禁见下文。

## 自动化与错误处理

CLI 默认输出 UTF-8 JSON。全局选项可放在子命令前后，`--pretty` 缩进，`--ascii` 转义非 ASCII 字符。默认结果包含 `ok`，失败时读取 `error.code`、`error.retryable`、`hint` 和 `details`。等待超时后，用 `details` 返回的 Submission ID 或 Evaluation ID 继续查询。

| 退出码 | 含义 |
|---|---|
| 0 | 成功 |
| 2 / 3 / 4 | 参数或格式错误 / 鉴权失败 / 资源不存在 |
| 5 / 6 / 7 | 不兼容或冲突 / 等待超时 / 服务或 I/O 错误 |
| 8 / 9 | 等待发现运行失败或已取消 / 显式回归门禁失败 |

同一令牌最多受理 10 次新提交。收到 `SUBMISSION_TOKEN_LIMIT_REACHED` 时，申请同一身份的新令牌并复用已有证据。收到 `429` 时按 `error.details.retry_after_seconds` 重试同一操作。

发布方可在冻结时声明回归任务及阈值。先用完成评分且覆盖完整的受控评测作为基线，再执行固定该基线的候选。

```sh
uvx --from "WHEEL_URL" python -m bench_cli.cli eval -c agent.yaml -d DATASET_ID --profile regression --remote --baseline BASE_EVAL_ID --execute
uvx --from "WHEEL_URL" python -m bench_cli.cli --experimental compare CANDIDATE_EVAL_ID --fail-on-regression
```

基线绑定原评分版本。门禁通过返回 0，下降量超过冻结阈值返回 9，覆盖不足、规则不兼容或比较未绑定时返回 5。`--experimental --help` 列出试验接口。

## 构建和分发 wheel

在仓库根执行 `uv build --wheel --out-dir website/frontend/public/downloads`，再构建前端。提交页按构建时目录内的 wheel 提供下载。部署验收包含从实际站点下载 wheel 并用 `uvx` 执行 `--version`。

离线环境需在 wheelhouse 同时准备 CLI wheel 和与目标 Python、操作系统相容的 PyYAML wheel。

```sh
uvx --offline --no-index --find-links ./wheelhouse --from "WHEEL_PATH" python -m bench_cli.cli --version
```
