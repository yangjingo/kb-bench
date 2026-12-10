# KB-Bench 评测与提交

## 1. 确认输入

| 输入 | 从哪里取得 |
|---|---|
| `KB_SITE_API` | 管理员发放的评测服务根网址，须从当前执行环境可达。设为 CLI 运行环境变量。 |
| `KB_API_TOKEN` | 用户通过执行环境注入的评测令牌，只发给签发它的服务。普通提交需要 `eval:run`、`submission:write`、`eval:read`。 |
| `WHEEL_URL` | 提交页提供的 wheel 下载地址，也可使用已下载的 wheel 文件路径。 |
| `DATASET_ID`、`PROFILE` | 从 `list` 的 `data.combinations` 选择冻结数据集和评测口径。公开数据集无需单独申请授权。 |
| 模型和运行方式 | 用户确认的精确 `MODEL_ID`（含版本或快照）、供应商 `PROVIDER`、运行方式，以及 Harness 的名称和实际版本。 |

缺少输入时，先请用户补齐。在本次评测专用目录执行命令，保存证据和回执，凭据留在运行环境。
执行阶段只使用冻结计划的作答输入，评分后再核对错题。

创建计划前，把候选配置发给用户确认。环境变量、已有 `agent.yaml` 和当前会话的默认模型仅作为候选。
本地 Pi 可用 `doctor` 的 `harness.version` 或 `pi --version` 确定实际版本。托管运行从管理员登记的 AgentConfig 核对 `harness.revision`，外部答卷使用实际生成答卷的 Harness 版本。
如果用户已明确给出完整配置，核对一致后可直接使用。检测不到版本或实际配置与预期不一致时，等用户确认后再创建计划。

> 本次拟用 `<供应商>/<精确模型 ID>`，以 `<运行方式>` 运行，Harness 为 `<名称> <实际版本>`。请确认这组配置。

## 2. 核对 CLI、授权和数据

先在运行环境中设置 `KB_SITE_API` 和 `KB_API_TOKEN`。所有命令都用同一份 wheel，将示例中的大写占位符换成实际值。使用 Python 3.10+ 和 uv。

```sh
uvx --from "WHEEL_URL" python -m bench_cli.cli --version
uvx --from "WHEEL_URL" python -m bench_cli.cli doctor
uvx --from "WHEEL_URL" python -m bench_cli.cli list
uvx --from "WHEEL_URL" python -m bench_cli.cli download -d "DATASET_ID" --dir ./dataset
```

- `--version` 应为 `0.2.3` 或之后的版本。wheel 地址无法访问时，请用户提供本地文件或可访问地址。
- 确认 `doctor` 的 `evaluation_api` 和 `token_valid` 均为 `true`。从 `list` 的 `data.combinations` 核对 dataset、digest 和 Profile。若服务未发布目录，按 `profile_hint` 用预览确认。
- 下载文件只含作答输入。保留下载回执中的 `dataset_digest`，并与计划摘要核对。

## 3. 预览并执行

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
本地运行会保存答卷和实际观测到的 Trace，校验并提交，然后等待评分。托管运行在预览和执行命令中都加
`--remote`，省略 `--out-dir`，使用管理员登记的 AgentConfig。

### 外部答卷

按冻结计划运行外部 Harness。每个 Trial 在 `results.jsonl` 中占一行，含 `task_id`、
`repeat_index`、`execution_attempt`、`status` 和可用的 `output`。保留失败 Trial。
有外部 Trace 时先生成模板，用实际采集的起止时间、状态、输入和输出填充，再在打包命令里加入 `--traces trace.jsonl`。
未观测到的输入或输出填 `null`。

```sh
uvx --from "WHEEL_URL" python -m bench_cli.cli eval -c agent.yaml -d "DATASET_ID" --profile "PROFILE" --plan-file plan.json
uvx --from "WHEEL_URL" python -m bench_cli.cli bundle --trace-template trace.jsonl
uvx --from "WHEEL_URL" python -m bench_cli.cli bundle results.jsonl --plan plan.json --out-dir ./bundle
uvx --from "WHEEL_URL" python -m bench_cli.cli eval --bundle ./bundle --execute
```

## 4. 续接和汇报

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
