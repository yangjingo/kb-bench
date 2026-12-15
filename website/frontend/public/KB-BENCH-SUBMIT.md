# KB-Bench 评测与提交

## 1. 确认网址和令牌，下载工具

1. 将用户确认的评测服务根网址设为 `KB_SITE_API`，保留协议和端口，去掉 `/submit`、查询参数和片段。若 Harness 在远程机器或容器中，`127.0.0.1` 指向它自己。无法访问时，请用户提供从该环境可达的地址。
2. 只检查 `KB_API_TOKEN` 是否已配置。缺少令牌或无法确认签发站点时，暂停并请用户向管理员确认，在 Harness 环境中注入对应令牌。不要在对话、命令行、配置文件或证据中写入令牌。普通提交需要 `eval:run`、`submission:write`、`eval:read`。
3. 在本次评测专用目录中下载同一站点提供的 CLI wheel，保留原文件名。下载指南和 wheel 无需令牌。下文将 `WHEEL_URL` 替换为下载好的本地文件路径，所有命令使用同一文件。需要 Python 3.10+ 和 uv。

## 2. 先识别当前 Harness 和模型

先查当前会话，再提出评测配置。只检查与本次作答有关的程序和非敏感字段，不要打印整个环境、配置文件或聊天记录。

1. **识别运行器。** 查看当前会话的产品名称、启动信息或“关于”页。若已确认当前会话由 CLI 启动，可对同一个可执行文件查询版本。机器上装有某个 CLI，不能证明它在运行本次会话。
2. **核实实际模型。** 优先查看当前会话的模型选择器、状态页、启动参数或最近一次调用返回的模型元数据。记录供应商、精确模型 ID 和能核实的版本或快照。区分当前选择、默认配置与网关别名。若有自动路由，说明能确认到哪一层。
3. **标出未知项。** 只看到显示名、无法读取版本或多个来源冲突时，标为“待确认”，请用户在当前会话中核实。不要按模型自述、已安装的工具、环境默认值或旧的 `agent.yaml` 猜测，也不要自动切换模型或 Harness。

| 当前 Harness | 核对实际版本的方式 |
|---|---|
| Claude Code | `claude --version` |
| Codex CLI | `codex --version` |
| OpenCode | `opencode --version` |
| DSH | `dsh --version` |
| Pi | `pi --version` |
| 其他 CLI、IDE 插件或桌面应用 | 当前运行器的版本命令、插件详情或“关于”页 |

仅运行与当前 Harness 对应的检查。使用 IDE 插件时记录插件版本，不能拿另一个独立安装的 CLI 版本代替。

## 3. 核对授权和数据，请用户确认

```sh
uvx --from "WHEEL_URL" python -m bench_cli.cli --version
uvx --from "WHEEL_URL" python -m bench_cli.cli doctor
uvx --from "WHEEL_URL" python -m bench_cli.cli list
```

确认 CLI 版本至少为 `0.2.3`，`doctor` 的 `evaluation_api` 和 `token_valid` 均为 `true`。检查失败时先协助用户修正网址或令牌，暂停提交。
从 `list` 的 `data.combinations` 选择 `DATASET_ID` 和 `PROFILE`。当前 Harness 自行作答选 `external`，由 CLI 启动本机 Pi 选 `local`，服务端运行已登记的配置选 `managed`。公开数据集无需单独申请授权。若服务未发布目录，按 `profile_hint` 用预览确认。

`doctor` 的 `harness.version` 当前只探测本机 Pi。使用其他 Harness 时，忽略 Pi 是否安装以及它的版本，沿用上一步实际查到的结果。CLI 的 `--version` 只表示提交工具版本。

把以下内容填好后一次发给用户，附上版本和模型的核实来源。缺失的数据集或 Profile 可从 `list` 中推荐，并说明题量。**等用户明确确认后再创建计划和运行评测。** 用户更换模型或 Harness 时，重新核对变更项。

> 我查到当前使用的是「Harness 名称及实际版本」，模型是「供应商 / 精确模型 ID」（依据「当前会话状态或版本命令」）。拟用「当前 Harness 作答 / 本地 Pi / 托管」评测「数据集 ID、Profile、轮次」，提交到「根网址」。待确认项为「缺失字段或无」。请确认是否按此配置执行。

公开题集可按以下命令下载。将命令中的大写占位符换成实际值，保存回执中的 `dataset_digest` 并与计划核对。只使用冻结计划允许的作答输入，评分后再核对错题。

```sh
uvx --from "WHEEL_URL" python -m bench_cli.cli download -d "DATASET_ID" --dir ./dataset
```

## 4. 按确认的方式执行，只选一条路径

### A. 用当前 Harness 或其他外部运行器作答

适用于 Claude Code、Codex、OpenCode、DSH 等能按计划逐题作答的运行器。此流程由 Harness 生成答卷，CLI 负责冻结计划、校验和提交。无需安装 Pi。

将确认的实际配置写入 `agent.yaml`，例如：

```yaml
schema_version: agent_config/v2
model:
  name: MODEL_NAME
  provider: PROVIDER
  snapshot: MODEL_ID
harness:
  name: HARNESS_NAME
  revision: HARNESS_VERSION
  adapter: subprocess
```

```sh
uvx --from "WHEEL_URL" python -m bench_cli.cli eval -c agent.yaml -d "DATASET_ID" --profile "PROFILE" --plan-file plan.json
```

核对 `plan.json`、`expected_trials` 和已确认的配置，一致后按冻结计划作答。

若计划声明 `submission_kind: artifact`，使用 `full` Profile，解压下载的 `task.zip` 并阅读 `public/instruction.md`。生成 `output/reconciliation.json` 后，将该文件直接传给下面命令中的 `bundle`，用它替换 `results.jsonl`。CLI 会生成 Trial 记录和产物摘要。

对于答卷式计划，每个 Trial 在 UTF-8 编码的 `results.jsonl` 中占一行，含 `task_id`、
`repeat_index`、`execution_attempt`、`status` 和可用的 `output`。保留失败 Trial。

```json
{"task_id":"TASK_ID","repeat_index":1,"execution_attempt":1,"status":"completed","output":{"answer":"B","citations":[]}}
```

仅在有实测步骤时运行 `uvx --from "WHEEL_URL" python -m bench_cli.cli bundle --trace-template trace.jsonl`，填入实际起止时间、状态、输入和输出，再在打包命令中加入 `--traces trace.jsonl`。没有步骤时直接打包答卷。

```sh
uvx --from "WHEEL_URL" python -m bench_cli.cli bundle results.jsonl --plan plan.json --out-dir ./bundle
uvx --from "WHEEL_URL" python -m bench_cli.cli eval --bundle ./bundle
uvx --from "WHEEL_URL" python -m bench_cli.cli eval --bundle ./bundle --execute
```

### B. 使用本机 Pi 自动执行

本地 Pi 需要用户确认 OpenAI 兼容的 API 根地址 `GATEWAY_URL`，并通过运行环境提供
`VERIFY_LM_BASE_URL`（同一地址）和 `VERIFY_LM_API_KEY`。使用已授权的凭据来源。
`init-agent` 探测本机 Pi 版本、生成 `agent.yaml`，并用 `--gateway-url` 固定已确认的地址。
可用 `--model-name` 设置用户确认的显示名。

```sh
uvx --from "WHEEL_URL" python -m bench_cli.cli init-agent --model "MODEL_ID" --provider "PROVIDER" --gateway-url "GATEWAY_URL"
uvx --from "WHEEL_URL" python -m bench_cli.cli doctor -c agent.yaml -d "DATASET_ID" --profile "PROFILE"
uvx --from "WHEEL_URL" python -m bench_cli.cli eval -c agent.yaml -d "DATASET_ID" --profile "PROFILE"
uvx --from "WHEEL_URL" python -m bench_cli.cli eval -c agent.yaml -d "DATASET_ID" --profile "PROFILE" --execute --out-dir ./bundle
```

用预览的 `evaluation_target` 和运行配置核对已确认的模型、供应商、运行方式与 Harness 版本，再核对 dataset、Profile 和 `expected_trials`。有差异时暂停，重新确认后预览。
`doctor` 的 `gateway.verification` 为 `configuration_only`，用于检查配置。绑定网关后，
确认 `endpoint_matches_config` 为 `true`。同题重复由用户指定，在预览和执行里使用相同的 `--repeat N`。
本地运行会保存答卷和实际观测到的 Trace，校验并提交，然后等待评分。

### C. 托管运行

仅在用户选择托管时，使用管理员登记的 AgentConfig 核对远端 Harness 名称、版本、模型 ID 和供应商，向用户说明与当前会话的差异。使用登记配置作为 `agent.yaml`，预览和执行都加 `--remote`，省略 `--out-dir`。

```sh
uvx --from "WHEEL_URL" python -m bench_cli.cli eval -c agent.yaml -d "DATASET_ID" --profile "PROFILE" --remote
uvx --from "WHEEL_URL" python -m bench_cli.cli eval -c agent.yaml -d "DATASET_ID" --profile "PROFILE" --remote --execute
```

## 5. 续接和汇报

```sh
uvx --from "WHEEL_URL" python -m bench_cli.cli submission "SUBMISSION_ID" --wait
uvx --from "WHEEL_URL" python -m bench_cli.cli submission "SUBMISSION_ID" --section score
```

- 上传失败且手上有证据目录时，用 `eval --bundle DIR --execute` 补交。CLI 会按计划和清单复用默认幂等键。
- 等待超时时，用 `error.details` 里的 Submission ID 或 Evaluation ID 继续查分。权限错误按 `error.code` 和 `hint` 处理。
- 遇到 `SUBMISSION_TOKEN_LIMIT_REACHED` 时，请用户为同一评测身份申请新令牌，继续使用已有证据。
- 评分完成且持有 `answers:read` 时，可用 `submission ID --section score --show-answers` 核对公开错题。
- 汇报服务地址、冻结集和 digest、实际 Model × Harness、Profile、`plan_id`、`submission_id`、分数、覆盖率、失败 Trial、实测耗时与审核状态。区分执行失败和答案错误。
- 以返回的 `assessment_set_id` 及评分状态确认评分，以 `review_status: verified` 且 `reviewed_set_id` 匹配当前评分版本确认审核。
