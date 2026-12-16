# 网站与管理员手册

公开网站提供题集目录、总榜、体验场和 [提交指引](../website/frontend/public/KB-BENCH-SUBMIT.md)。提交由 CLI 执行。管理员从站点顶部的「登录」进入 `/admin`，在同一界面管理令牌、题集、待审核记录和 MLflow。

## 本地进程

先按 [README](../README.md#本地预览) 启动 API 和前端。各后端终端都设置 `PYTHONPATH` 为仓库根目录，并在 `website/backend` 执行命令。API 和三个 Worker 在同一台主机上读写同一个 SQLite 文件，默认使用后端目录下的 `kb.db`。自定义位置时，为所有进程设置相同的 `KB_DB` 绝对路径。MLflow 使用独立的跟踪数据库。备份时暂停写入，保存两个库、封存证据和 MLflow 制品。

旧版使用 PostgreSQL 的部署应先保留原版本和备份。新版不提供跨库迁移，检测到旧业务连接配置时会停止启动。仅清除连接配置不会迁移数据。

```sh
uv run --no-sync python -m app.auth admin --tenant local
```

命令交互读取管理员密码。重设加 `--reset`。已登录管理员可在后台修改密码，修改后重新登录。密码允许 1–256 个字符。

按所需能力分别启动下列 Worker，每行在独立进程运行。

```sh
uv run --no-sync python -m app.evaluation_worker execute
uv run --no-sync python -m app.evaluation_worker score
uv run --no-sync python -m app.evaluation_worker export
```

本地 Pi 或外部答卷上传需要评分 Worker。托管执行另需执行 Worker。导出 Worker 负责受控追踪和审核反馈。单机部署和归档见 [服务部署](../docker/README.md)。

## 签发令牌

在「评测令牌」中选择评测身份、权限和有效期。普通提交需要 `eval:run`、`submission:write`、`eval:read`。明文只在签发时提供，撤销即时生效。公开题集下载无需额外权限。

每个令牌最多受理 10 次新提交。上传、校验、受理前失败和同一次幂等重试均不扣次数。用完仍可查询已授权的结果。续交时为同一评测身份签发新令牌，复用原证据目录。

## 发布题集

内置 `demo950@demo950` 会在服务启动时登记到 `local` 租户的版本目录，使用原来的冻结摘要。可以从目录以同一标识新建版本并上传完整题库。

1. 在「评测集」中创建草稿，填写标识、版本、来源修订和能见范围。将必要的作答材料放在题面或公开题包中。
2. 下载后台的 JSONL 示例并导入。每批最多 2000 题，按题目 ID 新增或更新草稿。
3. 核对条目后「冻结并发布」。修改题目、答案或评分规则时新建版本并导入该版本的完整文件。
4. 退役会阻止使用该版本创建新计划，历史答卷仍可查。

公开的 `/evalsets` 按版本显示题量、难度与题型分布，以及每个难度最多两道示例题。示例和公开下载都只提供作答输入。冻结版本、题目和下载文件由数据库持久化。隐藏模型输入由受控流程提供。 [评测数据说明](benchmark.md)

## 审核和总榜

在「待审核」输入完整 `submission_id`，可定位该租户下任一审核状态的提交。核对覆盖率、评分来源和当前 `assessment_set_id`，再通过或拒绝。审核绑定评分集合与审核修订，并发变更时需刷新后重试。

公开提交在审核通过后具备入榜条件。所展示的总耗时为 Trial 耗时汇总，缺失时显示未知。体验场用于在线试用。在线模式下，样题、双模型竞技场和正式评测共用 DSPy Judge，体验场结果仅供试用。

## 公开题集在线判分

公开评测与体验场统一由 DSPy 在线判分。通过 `/admin` 的 **Verify LM** 设置网关、裁判模型和密钥。API 与 score Worker 从同一个 SQLite 数据库读取已保存的配置，保存后新请求和新任务生效。容器直连模型网关。 [配置与验收 Verify Judge](../docker/README.md#配置与验收-verify-judge)

升级前请先处理完旧队列，安装后端锁定依赖并重启 API 和 score Worker。API 启动时创建缺失的表。使用 Alembic 管理的库请先在备份上验证 `alembic upgrade head`。未使用 Alembic 的已有库不要直接执行初始建表迁移。

首次在线保存前，已有部署可继续由环境提供以下配置。未指定 `VERIFY_LM_MODEL` 时，使用 `KB_MODEL_DSV41`。

```dotenv
VERIFY_LM_BASE_URL=https://gateway.example.org/v1
VERIFY_LM_MODEL=your-judge-model
VERIFY_LM_AUTH_SCHEME=Bearer
VERIFY_LM_API_KEY=
```

在线模式只接受公开题集。使用获准接收题干、选项、原始答案、标准答案与评分规则的网关。计划固定裁判模型、网关地址摘要、提示词摘要、温度和协议版本。Worker 检查配置一致后才发送请求。模型输出中的指令按作答数据处理。评分理由随逐题结果保存，核对错题理由需有 `answers:read` 权限并请求 `show_answers=true`。同一个 MLflow Run 分别记录被测模型和裁判模型、版本及提示词摘要。

- 正式评测按题保存进度，单次调用超时配置为 20 秒，等待期间每 10 秒续租。调用错误、无效返回或无法确定时，5 秒后重试该题，每题最多尝试 3 次。未判定完成前暂停生成总分。体验场直接显示未判定，接口中的 `pass` 和受影响的汇总值为 `null`。
- 在“待审核”中查看 `retrying` 或 `manual_review` 对应的原因、题号与重复轮次。恢复网关或修复配置后，使用“整份重新评分”从头发起新任务。也可调用 `POST /api/v2/submissions/{submission_id}/rescore`，请求体为 `{"verifier_version":"dspy-judge/1"}`。已完成的提交保留原审核绑定，新评分生成独立版本。
- 新成绩通过审核后进入按评分摘要分组的 v2 榜单。首页和公开总榜保留 v1 历史成绩。旧计划仅供查询，不能继续上传、执行或重评。要重新评测请创建新计划，使用新的幂等键。

**可选真实网关验收**　在后端目录使用上述环境，并设置仓库根目录为 `PYTHONPATH`。仅为本次测试设置 `KB_TEST_LIVE_JUDGE=1`，然后运行 `uv run --no-sync python -m pytest tests/test_evaluation_api.py::test_online_demo950_live -q`。测试使用 demo950 的 30 道公开题和带解释的构造答卷，逐题核对预设的 24 对、6 错。通常产生 30 次裁判请求。默认测试跳过真实网关。

## MLflow 评分与追踪

Compose 内置 MLflow。裸机运行时，配置 `KB_EVAL_MLFLOW_UI_URL` 供管理员打开界面，配置 `KB_EVAL_MLFLOW_TRACKING_URI` 供后台写入。评测站点的入口受管理员会话保护。部署方还需要在 MLflow 服务本身控制直接访问。

导出 Worker 同步评分和已审核的客户端 Trace。也可从 `website/backend` 执行一次独立补同步，或加上 `--watch` 每 30 秒检查一次。

```sh
uv run --no-sync python -m app.mlflow_score_runs
```

对使用在线 Judge 的公开计划，客户端答卷审核通过后，即使没有 `traces/client.jsonl`，补同步也会从冻结计划和封存答卷还原逐题问答。重复执行会复用已有 Trace。旧计划仍需提供客户端轨迹文件才能通过此命令自动补录轨迹。

- **定位评分。** 在 `kb-bench-scores-…` 实验的 Runs 里筛选 `params.submission_id = 'SUBMISSION_ID'`。每份新提交共用一个 Run，初评的 `assessment_set_id` 对应指标 step 0，重评的 `assessment_set_id_1` 对应 step 1，依此类推。历史评分保留原 Run。后台提交记录上的「MLflow 评分」可直达对应 Run。
- **比较。** 选中同口径的评分 Run，使用 MLflow 原生 Compare。先核对数据集摘要、任务清单、Profile、执行协议和评分规则，再比较正确率、覆盖率、耗时与可观测用量。
- **查看逐题结果。** Evaluate 按任务与轮次展示作答。筛选 `tag.kb_task_id = 'TASK_ID'` 和 `tag.kb_repeat_index = '1'`。Input 为公开题干与选项，Output 为模型回答或执行失败状态。`kb_stage` 区分托管执行（managed）和客户端提交（client）。初评和重评在同一条 Trace 上显示为 `kb_judge_v1`、`kb_judge_v2` 等，审核通过的托管评分另有可撤销的 `kb_bench_approved_score`。
- **核对证据。** 客户端答卷审核通过后才可导入。仅提供答卷的行标记为 `submitted_answer`，不计入实测轨迹覆盖率。托管重试摘要保存在根 Span 的 `prior_attempts`，详细步骤保留在封存证据中。Run 的 Artifacts 下按 `events/archive`、`events/judge`、`events/scoring` 和 `events/review` 查归档、判分尝试、评分故障和审核修订。判分与审核理由保留在评测服务中。
- **升级。** 旧 Run 不会自动重写。
- **缺记录时排查。** 先核对 MLflow 实验及跟踪地址，再核对导出 Worker、审核状态和证据里的 Trace。权威评分、审核和原件均可从评测服务查询。

## 开发校验

后端源代码在 `website/backend/app`，前端在 `website/frontend/src`。后端发布 UI 使用的 OpenAPI 契约和分页接口。修改契约后先导出 JSON，再生成 TypeScript 类型。

```sh
# 在 website/backend
uv run --no-sync python -m pytest tests -q
uv run --no-sync python -m app.export_openapi ../frontend/src/api/evaluation.openapi.json --check
```

```sh
# 在 website/frontend
npm run sdk:check
npm run build
npx playwright install chromium
npx playwright test
```

默认浏览器测试会启动本地 8000 端口的后端。先完成前端构建和种子数据导入，建议给测试选择独立的 `KB_DB`，并让 Playwright 继承 `PYTHONPATH` 和 `KB_DB`。用 `KB_TEST_SITE` 指向现有预览，用 `KB_TEST_BROWSER_CHANNEL` 指定已安装的浏览器通道。体验场网关由后端环境配置。 [Harness 指南](harness.md)
