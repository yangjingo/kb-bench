# Harness 接入指南

本文说明 KB-Bench 如何接入不同的 Harness（coding-agent CLI / 检索框架），评测与网站共用同一套执行架构。

## 1. 设计原则

- **单一出口**：Harness 全部实现集中在仓库级 `src/harness/`；`website/backend` 与 `benchmark` 评测只是消费者，不感知执行细节。
- **统一事件契约**：任何 harness 产出同一种 `ChatEvent` 流，网站 SSE 与评测聚合器零改动接入新 harness。
- **子进程隔离**：CLI harness 以子进程运行（`shell=False` 列表参数、显式 utf-8、超时 kill），崩溃不影响宿主。
- **诚实状态**：探测如实区分 真实 CLI / API 直连 / API 预留 / 不可达，不假装成功；CLI 未装绝不以假体冒充。

## 2. 架构分层

```text
Composer（网站单输入框）        benchmark 矩阵评测（run_eval）
        │ POST /playground/chat            │ 直接调用
        ▼                                   ▼
website/backend/services/harness_client.py（薄客户端：sys.path 注入 + 网关配置组装）
        ▼
src/harness/（统一出口）
  ├─ registry.py        harness 注册表：键 → CLI 命令模板、环境覆盖、四级解析
  ├─ cli_runner.py      子进程执行器：stdout 行 → ChatEvent，超时 kill
  ├─ provider_config.py 零 auth 网关注入（PI models.json / opencode.json）
  ├─ probe.py           三层探测：Model API / Harness CLI / 组合矩阵（TTL 60s）
  ├─ paths.py           仓库根定位 + XDG 目录修复 + 网关 env 注入
└─ dsh-volc.patch.yml  DSH 火山端点补丁（真实配置，非 stub）
        ▼
ChatEvent 流 → SSE（网站）/ 聚合器（评测）
```

## 3. 统一事件契约（ChatEvent）

| type | 含义 | 网站渲染 |
|---|---|---|
| `note` | 调用说明（CLI 来源 / 降级提示） | 提示条 |
| `thinking` | 模型推理文本（流式累积） | reasoning part |
| `tool_calls` | 工具调用（name + arguments） | tool part |
| `tool_result` | 工具执行结果 | tool part 回填 |
| `content` | 最终回答文本（流式累积） | text part（StreamingText） |
| `usage` | tokens / 耗时统计 | composer 底部统计 |
| `error` | 失败（保留已完成内容） | MessageError（可重试） |
| `done` | 结束标记 | 收口 part 状态 |

## 4. CLI 解析链（三级）

`registry.resolve_harness(key)` 按序解析，首个命中即返回：

1. **环境变量覆盖**：`KB_HARNESS_<KEY>_CMD`（如 `KB_HARNESS_DSH_CMD=D:\tools\dsh.exe`）
2. **系统 PATH**：`shutil.which(cli)`
3. **项目 npm 依赖**：`website/frontend/node_modules`（平台包真身优先于 `.bin` shim）

三级均未命中 → 诚实降级 API 直连（HARNESS_PRESETS），不冒充真实 CLI；
预留 harness（AICO/AIDO/AIDA）恒为 API 模式。（打桩机制已移除，2026-12-09）

## 5. 零 auth 模型注入（免 /login）

OpenAI 兼容网关（.env 的 `VERIFY_LM_BASE_URL` / `VERIFY_LM_API_KEY`）通过 provider 配置注入，凭据用环境变量插值、不落明文：

| Harness | 配置文件（自动生成） | 调用模板 |
|---|---|---|
| PI | `.pi-agent/models.json`（`PI_CODING_AGENT_DIR` 重定向；baseUrl 直写、apiKey `${ENV}` 插值） | `pi -p "<q>" --model volc/<short-id>` |
| OpenCode | `opencode.json`（仓库根；`{env:VAR}` 插值） | `opencode run -m volc/<short-id> "<q>"` |
| Claude Code | —（官方端点默认值已内置，仅缺 `ANTHROPIC_AUTH_TOKEN`＝方舟控制台 API Key） | `claude -p "<q>"` |
| DSH | 环境变量 `DEEPSEEK_API_KEY`（headless profile 官方约定） | `dsh --profile headless "<q>"` |

短名规则：网关 model_id 取末段（`volcengine/deepseek-v4.1-flash` → `deepseek-v4.1-flash`）。

### 5.1 环境变量启动（registry 声明式凭据）

`registry.HARNESS_META` 为每个 harness 声明「所需环境变量 + 默认值 + .env 填写指引」。CLI 启动时自动执行：

1. `apply_env_defaults`：把带默认值的变量补进进程环境（如 CC 的 `ANTHROPIC_BASE_URL` 默认官方端点）
2. `required_env_status`：校验必需凭据（如 DSH 的 `DEEPSEEK_API_KEY`、CC 的 `ANTHROPIC_AUTH_TOKEN`）
3. 缺失时直接产出精确引导 error（事件流可见），例如：

```text
Claude Code 缺少环境变量 ANTHROPIC_AUTH_TOKEN：方舟控制台 API Key
(ark.volcengine.com/region:cn-beijing/apikey)；注意 apigateway 网关 key 不通用。
请在仓库 .env 中添加一行：ANTHROPIC_AUTH_TOKEN=<值>
```

**凭据生效流程**：`.env` 填写 → 重启后端（uvicorn，.env 于进程启动时读取）→ 网站选择该 harness 即真实推理。凭据经 `CREDENTIAL_ENV_KEYS` 白名单透传给子进程，不落明文、不入库（.env 在 .gitignore）。

## 6. 当前 Harness 状态矩阵

| Harness | CLI 来源 | mode | 实测 |
|---|---|---|---|
| OpenCode | 项目依赖 `opencode-ai@1.19.6` + 平台包 | cli | ✅ 零 auth 真实回答 |
| Claude Code | 项目依赖 `@anthropic-ai/claude-code@2.1.337` | cli | ✅ 真实启动（登录/Anthropic 网关后出答） |
| PI | 全局 `@earendil-works/pi-coding-agent`（`npm i -g --ignore-scripts`） | cli | ✅ 零 auth 真实回答 |
| DSH | 全局 `@deepseek-ai/dsh` | cli | ✅ headless 真实调用（.env 填 `DEEPSEEK_API_KEY` 即出真实回答） |
| AICO / AIDO / AIDA | 未提供 | api 预留 | — |

> 注册清单快照：`src/harness/manifest.json`（原 `benchmark/harness/` 迁入；解析顺序
> `KB_HARNESS_<KEY>_CMD` 环境变量 → 系统 PATH → 项目 npm node_modules）。
> 运行时生成物不入库：`opencode.json`（provider_config 幂等生成）、`.dsh-home/`、`.pi-agent/`、`.xdg/`。

探测状态点（网站组合面板）：🟢 真实 CLI / ⚪ API 直连·未知 / 🔴 不可达。

## 7. 新增一个 Harness

**CLI 型（推荐）**：
1. `registry.py` 的 `HARNESS_CLI` 加键值（CLI 名），`CLI_TEMPLATE` 加 argv 模板（`{cli}`/`{q}`/`{model}` 占位）
2. 需要模型凭据时在 `provider_config.py` 补对应 CLI 的配置生成（OpenAI 兼容优先）
3. `llm.HARNESS_PRESETS` 加 system prompt 预设（API 降级模式用）
4. 前端 `HARNESSES` 数组加显示名——探测/解析/渲染全自动

**API 型**：加入 `HARNESS_RESERVED`，实现 llm 侧适配器即可。

## 8. 探测

- `GET /api/v1/playground/probe?force=1`：模型网关 `/models` 连通性 + CLI `--version` + 组合矩阵
- TTL 60s 缓存；前端组合面板显示探测时间并可一键重探
- 网关不可达 / CLI 未装均如实呈现，评测前可据此过滤组合

## 9. 评测接入

矩阵评测复用同一出口（与网站同构，保证"评测即网站所见"）：

```python
from src.harness import cli_stream, resolve_harness

mode, path = resolve_harness("OpenCode")
for ev in cli_stream("OpenCode", question, model_id="deepseek-v4.1-flash"):
    if ev["type"] == "content":
        buffer.append(ev["text"])
```

判定沿用 `llm.judge`（数值精确匹配 + 关键词覆盖），usage 记入聚合报告。

## 10. 测试

```bash
cd website/backend && .venv/Scripts/python -m pytest tests -q   # 24 passed
cd website/frontend && npx playwright test                       # 21 passed（webServer 自动拉起后端）
```

覆盖：三级解析 / TTL / 模板与环境覆盖 / chat SSE note 事件 / probe 契约 / MLflow 提交 run。

## 11. TODO

- [ ] Claude Code：接入 Anthropic 协议网关（`ANTHROPIC_BASE_URL`）实现零 auth
- [x] PI 接入 `--mode json`（token 级 thinking/text/toolcall deltas）；OpenCode 接入 `--format json`（事件级 + 真实 tokens）；Claude 接入 `stream-json`（assistant/tool_use/tool_result/result）；DSH `--json` 宽容解析
- [ ] OpenCode token 级流式需改走 `opencode serve` HTTP SSE（当前 run --format json 为事件级）
- [ ] 评测矩阵批量跑 CLI harness 的并发与配额控制
