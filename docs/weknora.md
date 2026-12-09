# WeKnora（军团知识平台）API 调用文档

> 用途：被测知识库系统接入说明（评测线② e2e 的 SUT 候选）。
> 部署地址：https://weknora-test.service.huawei.com （前端页面 `/platform/creatChat`）
> 上游开源：Tencent/WeKnora（https://github.com/Tencent/WeKnora），REST API 统一挂载 `/api/v1` 前缀。
> 凭证管理：API Key 已存入 `.env`（`WEKNORA_API_KEY`，gitignore 保护），本文档不落明文 key。
>
> **目录**：[§1 连通性](#1-连通性验证状态) · [§2 鉴权](#2-鉴权方式按上游文档优先级) · [§3 通用约定](#3-通用约定) · [§4 评测接口](#4-评测核心接口) ·
> [§5 冒烟](#5-powershell-冒烟示例) · [§6 harness 集成](#6-与本仓库-harness-的集成设计) ·
> **[§7 MCP 内网常见错误](#7-通过-mcp-访问在线知识库内网常见错误)** · **[§8 MCP 封装](#8-mcp-封装weknora--本地-kb同一套工具契约)** ·
> [§8.5 内网 Qwen](#85-用内网-qwen-驱动本地-kbmcp-local_chat-换模型) · [§9 待办](#9-待办--阻塞项)

## 1. 连通性验证状态

| 时间 | 检查项 | 结果 |
|---|---|---|
| 2026-12-03（会话前段） | 前端 `/platform/creatChat` | ✅ 200（SPA，标题「军团知识平台」） |
| 2026-12-03（会话前段） | `/api/v1/*` 无凭证访问 | ⛔ 401（说明路由存在、仅缺鉴权） |
| 2026-12-03（会话后段） | DNS `weknora-test.service.huawei.com` | ⛔ 解析失败（同段内网 10.143.2.130 亦超时，判定为终端网络/VPN 状态问题，非服务下线） |
| **2026-12-03（探测复测）** | **DNS / TCP 443** | ✅ 解析 `100.102.191.161`，TCP 443 连通（nginx/1.18.0 Ubuntu） |
| **2026-12-03（探测复测）** | **TLS 握手** | ✅ TLSv1.2 `ECDHE-RSA-AES256-GCM-SHA384`；证书 CN=weknora-test.service.huawei.com（Huawei），校验通过 |
| **2026-12-03（探测复测）** | **`/api/v1/*` 无凭证** | ⛔ 401 `{"error":"Unauthorized: missing authentication"}` |
| **2026-12-03（探测复测）** | **`X-API-Key` 鉴权 + 知识库列表** | ✅ 200，返回 6 个知识库 |
| **2026-12-03（探测复测）** | **`Authorization: Bearer <key>`** | ⛔ 401 `invalid or expired token`（该部署只认 `X-API-Key`） |
| **2026-12-03（探测复测）** | **`/api/v1/knowledge-chat` SSE 端到端** | ✅ 17.0s，answer 509 字，references 19 条，session 创建/清理正常 |
| **2026-12-03（探测复测）** | **`/api/v1/knowledge-search`** | ✅ 200，top score 0.99 |

> 结论：**连接正常、鉴权可用、问答链路已跑通**。
>
> ⚠️ Windows 终端注意：PowerShell 7 / .NET 11 的 Schannel 对该站报 `安全包中没有可用的凭证`（SSL 失败）；
> 同一台机器上 Python (OpenSSL 3.5) 握手正常 —— 是终端侧 Schannel 栈问题，不是服务端问题。
> **本仓库 harness 用 Python urllib，不受影响。**

## 2. 鉴权方式（按上游文档优先级）

WeKnora 认证中间件按顺序尝试以下凭证，评测只需关注前两种：

| 方式 | 请求头 | 说明 |
|---|---|---|
| **API Key**（机器主体，本次持有） | `X-API-Key: <key>` | 空间级 key 绑定单一空间；评测所需 capability：`chat`（会话/问答）、`retrieve`（知识检索）。key 权限取决于创建时的授权范围 |
| JWT Bearer（Web 用户） | `Authorization: Bearer <token>` | `POST /api/v1/auth/login`（email+password）签发；备选方式 |
| Embed token | `Authorization: Embed <token>` | 仅匿名嵌入端，评测不适用 |

> 注：部分 WeKnora 版本 API Key 兼容 `Authorization: Bearer <key>`。**本部署实测不支持**（401 invalid or expired token），只能用 `X-API-Key`。

## 3. 通用约定

- 响应包装：`{"success": true, "data": {...}}`；列表类附加 `total/page/page_size`
- 错误格式：`{"success": false, "error": {"code": 1001, "message": "..."}}`
- 常见错误码：1001=401 未认证，1002=403 无权限/capability 不符，1003=404，1005=409 冲突
- 分页：`page`（默认 1）/`page_size`（默认 20，上限 100）
- 健康检查：**本部署无独立 `/health` 接口** —— `GET /health` 落到 SPA 返回 HTML（200），`GET /api/v1/health` 需鉴权（401）。
  真正的连通性探针用 `GET /api/v1/knowledge-bases`（带 `X-API-Key`）。

## 4. 评测核心接口

### 4.1 知识库列表 —— 确认目标库 id

```bash
curl -s "$BASE/api/v1/knowledge-bases" -H "X-API-Key: $WEKNORA_API_KEY"
# 响应 data[] 每项含 id / name / type；记下智算白皮书所在库 id，回填 .env 的 WEKNORA_KB_ID
```

### 4.2 创建会话

```bash
curl -s -X POST "$BASE/api/v1/sessions" \
  -H "X-API-Key: $WEKNORA_API_KEY" -H "Content-Type: application/json" \
  -d '{"title":"kb-bench-eval"}'
# 响应 201，data.id 即 session_id
```

### 4.3 知识库问答（SSE 流式）

```bash
curl -N -X POST "$BASE/api/v1/knowledge-chat/$SESSION_ID" \
  -H "X-API-Key: $WEKNORA_API_KEY" -H "Content-Type: application/json" \
  -d '{"query":"Atlas 850E 最大支持多少卡组网","stream":true,"knowledge_base_ids":["'"$WEKNORA_KB_ID"'"]}'
```

> ⚠️ **字段名：本部署用 `query`，不是上游的 `content`。** 传 `content` 返回
> `400 {"error":{"code":1000,"message":"Query content cannot be empty"}}`。
> `query_list` / `queries` / `messages` 等变体同样被拒（已验证）。`src/kb/weknora.py` 已按 `query` 修正。
> 不带 `knowledge_base_ids` 时使用空间默认库，同样返回 200 SSE。

SSE 事件流（`Content-Type: text/event-stream`，每帧 `event:message` + `data:` 为 JSON，`response_type` 区分）。
本部署实测事件序列：

| response_type | 含义 | 评测用途 |
|---|---|---|
| `agent_query` | 查询解析（`done:true`，content 为空） | 忽略 |
| `tool_call` / `tool_result` | Agent 工具调用与结果 | 可单独计检索轮次/延迟 |
| `references` | 检索引用 `knowledge_references[]`，每项含 `content`、`matched_content`、`knowledge_title`、`chunk_id`、`score`、`match_type`、`source_locators`（pdf 页码+bbox+quote / sheet 行列区间 / md 字符区间，quote 上限约 300 字） | **证据核验**：quote 可直接对接合成管线同款归一化证据核验（`synth.synthesis.modules`），与 knowledge 线同构 |
| `thinking` | 规划/思考增量 | 忽略（或单独计延迟） |
| `answer` | 回答增量（Markdown，内嵌 `<kb doc="..." chunk_id="..." kb_id="..." />` 引用标记；`done:true` 表示该类型结束） | 拼接为最终答案，**先剥 `<kb>` 标记**再走 metrics.py 评分（`consume_sse` 已处理） |
| `heartbeat` | 心跳，无 `response_type` 语义 | 忽略 |
| `complete` / `error` | 流终止标志（`done:true`） | 结束读取；error 取 message 归因 |

> 已校准：2026-12-03 实测「Atlas 850E 最大支持多少卡组网」→ 17.0s，answer 509 字，references 19 条。

### 4.4 纯检索（不生成回答，检索命中率指标用）

```bash
curl -s -X POST "$BASE/api/v1/knowledge-search" \
  -H "X-API-Key: $WEKNORA_API_KEY" -H "Content-Type: application/json" \
  -d '{"query":"Atlas 850E 192卡","knowledge_base_ids":["<kb_id>"]}'
```

### 4.5 会话清理（每题隔离用）

```bash
curl -s -X DELETE "$BASE/api/v1/sessions/$SESSION_ID/messages" -H "X-API-Key: $WEKNORA_API_KEY"
# 或整会话删除：DELETE /api/v1/sessions/$SESSION_ID
```

## 5. PowerShell 冒烟示例

```powershell
# 从 .env 读取（工作区根目录执行）
Get-Content .env | Where-Object { $_ -match '^WEKNORA_' } | ForEach-Object {
  $k,$v = $_ -split '=',2; [Environment]::SetEnvironmentVariable($k,$v,'Process')
}
$BASE = $env:WEKNORA_BASE_URL
$H    = @{ $env:WEKNORA_AUTH_HEADER = $env:WEKNORA_API_KEY }

# ① 鉴权 + 知识库列表（本部署无 /health，这一步即连通性探针）
$kbs = Invoke-RestMethod "$BASE/api/v1/knowledge-bases" -Headers $H
$kbs.data | Select-Object id, name, type
```

> ⚠️ 上例在 PowerShell 7 / .NET 11 上可能直接报 `The SSL connection could not be established ... 安全包中没有可用的凭证`（Schannel 终端问题，见 §1）。
> 同样命令改用 Python 或 `curl.exe -N` 可正常通过；**harness 侧走 Python urllib，无需处理**。

chat 接口为 SSE，PowerShell 读取建议 `curl.exe -N` 或 .NET `HttpWebRequest` 逐行解析 `data:` 帧。

## 6. 与本仓库 harness 的集成设计

```
src/kb/                               # 统一 KB 接入层（检索型 + QA 型一视同仁，harness 只引用本层）
├── base.py                           # BaseKB 协议：search/get（检索型）+ qa()（QA 型）
├── local_index.py                    # 本地文件 KB（原 harness/kb_index.py 迁入）
├── weknora.py                        # WeKnoraKB：sessions → knowledge-chat(SSE) → answer+references
└── mcp_server.py                     # MCP 服务端：把 weknora.py 的能力暴露成 MCP 工具（§8）
benchmark/e2e/versions/v0.1/          # 评测线②目录（README 已预留，与 knowledge 线同构）
src/harness/run_eval.py --sut weknora # 运行器 --sut 开关（agentic-rag | weknora）
```

- 评测集：直接复用 `benchmark/knowledge/versions/v0.1.1/evalset.jsonl`（47 题 ACCEPTED）
- 会话策略：**每题独立 session**（上下文零污染，结果可比）优先；跑通后再测「复用 session + 每题清空」的提速方案
- 指标：复用 `metrics.py`；新增检索命中率（references 与 atoms 原文匹配）可选
- 全程 MLflow Trace：每次 chat 记录 session_id、references 数、answer 长度、耗时

> 本链路（Python urllib 直连 `/api/v1`）**不走 MCP**；若改用 MCP 工具化的方式接入，见 [§8 MCP 封装](#8-mcp-封装src-kbmcp_serverpy)，
> 内网常见错误见 [§7](#7-通过-mcp-访问在线知识库内网常见错误)。

## 7. 通过 MCP 访问在线知识库：内网常见错误

> 场景：MCP Client（DSH `@deepseek-ai/dsh-mcp-client`、Claude Code/Codex 等）连接一个 **在线知识库**。
> 由于本部署 WeKnora 无原生 MCP 端点，实际连接对象通常是 [§8](#8-mcp-封装src-kbmcp_serverpy) 的自封服务（stdio 或 `http://<host>:8765/mcp`），
> 或其它网关/代理转发的 MCP 端点；本节错误对两种形态都适用。
> 本文档 §6 的 harness 走 Python urllib **直连，不经 MCP**。
> 本节所有环境实测项均来自 2026-12-03 的本终端复现（Win11 + 企业代理策略）。

### 7.1 先认清这张环境的坑（最容易连锁踩雷的三件事）

| 事实 | 后果 |
|---|---|
| 域名解析到 **`100.102.191.161`**（`100.64.0.0/10` CGNAT 段） | 很多 MCP 默认配置 / 沙箱 / 白名单**只认私网段**（10/172.16/192.168），`100.x` 被当公网拦截；或反被「禁公网」策略误伤 |
| 系统代理 `proxyuk.huawei.com:8080` 的 **NO_PROXY 白名单不含 `100.*`**（只列到 `100.7*`～`100.9*`、`100.10*`、`100.11*`、`100.120`～`100.126`） | 同一个 URL 在浏览器/curl 里通、在 Node/Go 的 MCP 客户端里不通，差异全在代理走不走 |
| 该站证书 **不在本机 Java/Go 默认信任链**（Node 走 Windows 证书存储才认） | `x509: certificate signed by unknown authority` / `unable to get local issuer certificate`，换语言换客户端就报错 |

### 7.2 错误速查表（按症状定位）

| 报错 / 症状 | 根因 | 处理 |
|---|---|---|
| `getaddrinfo ENOTFOUND weknora-test.service.huawei.com`<br>`no such host` / `server misbehaving` | 未连内网 VPN、DNS 未走到内网解析；或 MCP 进程用了沙箱内受限 DNS | 先 `nslookup`/`Resolve-DnsName` 确认解析到 `100.102.191.161`；确认 VPN 已连（**反例**：2026-12-03 早段就曾整段 DNS 解析失败） |
| `connect ETIMEDOUT 100.102.191.161:443`<br>`dial tcp ...: i/o timeout` | 走了代理：代理到 `100.x` 地址的 CONNECT **超时**（实测 `proxyuk.huawei.com:8080` → CONNECT `100.102.191.161:443` = TIMEOUT）；或防火墙拦 `100.64/10` | 把目标加进 `NO_PROXY`；或在 MCP 配置里显式设 `headers`/客户端参数绕过代理 |
| `getaddrinfo EAI_AGAIN` / 持续重连日志（500ms→30s 翻倍） | `100.x` 依赖内网链路，链路抖动时 MCP 客户端按指数退避重连，**工具还在但调用失败** | 客户端 `reconnect.maxAttempts`（DSH 默认 10 次）耗尽后工具会被摘除；链路恢复后需 reload 配置 |
| `unable to get local issuer certificate`<br>`SELF_SIGNED_CERT_IN_CHAIN` / `UNABLE_TO_GET_ISSUER_CERT_LOCALLY` | **本机证书链问题，不是服务端问题**。实测：Node 以 IP 直连 + SNI 时抛此错；同一地址不带 SNI 则正常 `401`（说明 TLS 本身没问题，是信任链判断） | Node 侧 `NODE_EXTRA_CA_CERTS=<内网根 CA>`；MCP 若用 Java/Go 实现需把 CA 导入对应 truststore；**禁止** 用 `NODE_TLS_REJECT_UNAUTHORIZED=0` 兜底（会把真实异常也吞掉） |
| `The SSL connection could not be established ... 安全包中没有可用的凭证` | **仅 PowerShell 7 / .NET 11 的 Schannel 栈**（见 §1）。用它写的 MCP server 或调试脚本必挂 | 换 Python/Node/`curl.exe` 实现，或改用 `OPENSSL`/其他 TLS 后端 |
| `certificate is valid for weknora-test.service.huawei.com, not 100.102.191.161`<br>`Hostname/IP does not match certificate's altnames` | MCP 配置里把 **IP 写成了 `url`** | `url` 必须写**域名**；若必须走 IP，则同时带 `servername`/`Host` 头，别指望证书认 IP |
| `Unexpected token < in JSON` / `Expected JSON-RPC response` / `failed to parse response` | `url` 指错，命中了 SPA 或 nginx 的 **纯文本 400**。实测：以明文 HTTP 打 443 端口，返回 `HTTP/1.1 400 Bad Request`（`Server: nginx/1.18.0`）——这是**非 MCP** 端点 | `url` 必须精确到 MCP 路径。**本部署没有原生 MCP 端点**（`/mcp` 带 key → 404，见 [§8](#8-mcp-封装src-kbmcp_serverpy)）：要么指向本仓库自封的 `http://<host>:8765/mcp`，要么直连 `/api/v1`（REST+SSE，与 MCP 协议不兼容） |
| `404 page not found`（带鉴权时） | **在 WeKnora 上找原生 MCP 端点**。实测 `/mcp`、`/api/v1/mcp`、`/api/v1/sse` 带 key 均 404；`/mcp/sse` 401 `invalid token` | 本部署不提供 MCP，改用 `src/kb/mcp_server.py` 封装（[§8](#8-mcp-封装src-kbmcp_serverpy)）或直接调 REST |
| 请求都返回 `401 {"error":"Unauthorized: missing authentication"}` | **把 WeKnora 的 `X-API-Key` 当成了 MCP 的鉴权**，或 MCP 的 `headers` 没生效 | 区分两层：MCP 端点自身可能需要 `Authorization`；若 MCP 服务再反向调用 `/api/v1`，则需带上 `X-API-Key`（**Bearer 在本部署无效**，见 §2） |
| `405 Method Not Allowed` / `406` / `415` | 老式 **SSE 传输**（`GET /sse`）去打 streamable-http 端点，或反了 | 传输方式要跟端点匹配；跨版本协商失败时客户端会回退旧协议，日志里能看到 |
| `tools/list` 返回空 / 模型看不到工具 | 服务端 MCP 端点连上了但**没暴露 tools capability**，或 `serverName` 冲突 | DSH 侧同名 `serverName` 会报「later one fails to load」；工具名形如 `mcp__<serverName>__<tool>`，先在日志确认注册数 |
| `no tools found` 但 `/api/v1/*` 一切正常 | MCP 端点与 REST 是**两套接口**：WeKnora 的 REST 可用 ≠ 有 MCP 端点（本部署实测**确实没有**） | 先确认 `url` 指向的是自封 MCP 服务（§8）而非 WeKnora 本身；§1 的探测只证明 REST/SSE 可用 |
| 离线/内网镜像：`npx -y @modelcontextprotocol/server-xxx` 卡住或 `ETIMEDOUT registry.npmjs.org` | stdio 型 MCP 启动时现拉包，内网 npm registry 不同步 | 预装到内网源或改为本地路径启动；`command` 写绝对路径 |
| stdio 型 MCP 里 `process.env.WEKNORA_API_KEY` 为 `undefined` | DSH 的 stdio 子进程**会剔除**名字含 `KEY|PASSWORD|SECRET|TOKEN` 的环境变量（含 `DSH_*`） | 在 MCP 配置的 `env` 里**显式**写入，不要让子进程继承 |

### 7.3 DSH 侧 `dsh-mcp-client` 的最小正确配置

```yaml
- id: mcp-weknora
  name: '@deepseek-ai/dsh-mcp-client'
  config:
    serverName: weknora              # 工具名 → mcp__weknora__<tool>；禁止重名
    transport: streamable-http       # 不是 sse，也不是 stdio
    url: https://weknora-test.service.huawei.com/mcp   # 域名，不要写 IP
    headers:
      X-API-Key: !!js '`${process.env.WEKNORA_API_KEY}`'   # 密钥走 !!js 引用，不落明文
    toolCallTimeoutMs: 60000         # knowledge-chat 单测 17s+，长文档场景可调到 120000
    startupTimeoutMs: 20000          # 内网链路慢时务必设上，否则启动期无限等待
    failOnStartupError: true         # 连不上时直接拒绝激活，避免「静默无工具」
    reconnect:
      maxAttempts: 10                # 默认值；内网抖动多可调大
```

> 实测注意：该站走代理会超时、走直连才通 → **确认 `NO_PROXY` 覆盖 `weknora-test.service.huawei.com` 与 `100.*`**，否则 MCP 客户端与 curl 表现会不一致。

### 7.4 5 分钟定位顺序（照做可区分「网络 / TLS / 代理 / 协议 / 鉴权」五类错误）

```powershell
# ① DNS —— 必须解析到 100.102.191.161
Resolve-DnsName weknora-test.service.huawei.com
# ② TCP —— TcpTestSucceeded=True
Test-NetConnection weknora-test.service.huawei.com -Port 443 -InformationLevel Quiet
# ③ TLS + 鉴权 —— 这条通了，说明不是网络/TLS 问题，问题在 MCP 层
.venv\Scripts\python.exe -c "import json,urllib.request,sys;from dotenv import load_dotenv;import os;load_dotenv();r=urllib.request.Request('https://weknora-test.service.huawei.com/api/v1/knowledge-bases',headers={'X-API-Key':os.environ['WEKNORA_API_KEY']});d=json.loads(urllib.request.urlopen(r,timeout=20).read());print(len(d['data']),'kbs OK')"
# ④ 代理对照 —— 直连通、带代理超时 = 代理/NO_PROXY 问题
$env:NO_PROXY='weknora-test.service.huawei.com,100.102.191.161'
# ⑤ MCP 层 —— 看客户端日志里是否有 /mcp 的 404/400/401，以及 tools/list 注册数
```

> ③ 通过而 ⑤ 失败：**几乎一定是** `url` 写错（IP/路径/协议）、headers 没生效，或证书信任链语言差异 —— 不是知识库本身的问题。

## 8. MCP 封装（WeKnora + 本地 KB，同一套工具契约）

> **为什么需要自己封**：2026-12-03 实测本部署 **没有原生 MCP 端点** ——
> `POST /mcp`（带 key）→ `404 page not found`；`/api/v1/mcp` → 404；`/mcp/sse` → 401 `invalid token`。
> 所以由本仓库做「KB → MCP」薄封装：**业务逻辑全部复用 `weknora.py` / `local_index.py`，不重写**。

### 8.0 一份工具定义，两个后端（本地 KB 与 WeKnora 同构）

| 文件 | 角色 |
|---|---|
| `src/kb/mcp_core.py` | **KB 无关**的工具定义与返回契约（`build_server(backend, ...)`）+ 错误映射 |
| `src/kb/mcp_server.py` | WeKnora 后端 → `weknora_*` 工具（stdio / streamable-http，端口 8765） |
| `src/kb/mcp_local.py` | 本地 KB 后端 → `local_*` 工具（stdio / streamable-http，端口 8766） |

两端工具**逐一同构**（仅前缀不同），入参 schema 完全一致（已用测试逐字段比对）：
`…_list_knowledge_bases` / `…_search` / `…_chat` / `…_list_documents` / `…_get_chunk` / `…_health`。
**客户端在本地与远程之间切换，只需换 serverName 与命令，业务调用代码不用动。**

概念映射：

| 概念 | 本地 KB（`local_*`） | WeKnora（`weknora_*`） |
|---|---|---|
| 库 | `knowledge/kb/<kb>/` 目录（`kb_id` = 目录名） | 空间内知识库（UUID） |
| 文档 | 白皮书章节（来自 `manifest.json`） | 入库文件（含 `parse_status`） |
| 检索 | bigram 确定性打分（可复现） | 关键词 + 向量 + rerank |
| 问答 | 检索片段 → `VERIFY_LM` 作答，证据不足输出 **INSUFFICIENT** | 服务端 Agent 端到端 SSE |
| 出处 | `{type:"md", chapter, chapter_title, section}` | pdf 页码+bbox / sheet 行列 / md 区间 |

### 8.1 工具清单（WeKnora 侧名形如 `mcp__weknora__<tool>`；本地为 `mcp__local__<tool>`）

| 工具（去前缀） | WeKnora 底层接口 | 本地 KB 底层实现 |
|---|---|---|
| `list_knowledge_bases` | `GET /api/v1/knowledge-bases` | 扫描 `knowledge/kb/*/chunks.jsonl` |
| `search` | `POST /api/v1/knowledge-search` | `KBIndex.search()`（bigram） |
| `chat` | `POST /sessions` → `POST /knowledge-chat/{sid}`（SSE） | `KBIndex.qa()`：检索 → LM 作答 |
| `list_documents` | `GET …/knowledge-bases/{id}/knowledge` | `manifest.json` 章节表 |
| `get_chunk` | 尝试 `…/chunks/{id}` 等 3 条路径 | `KBIndex.get()`（本地总是能取到） |
| `health` | `GET /api/v1/knowledge-bases`（本部署无 `/health`） | 校验 chunks.jsonl 与 `qa()` 所需模型 |

统一返回契约：成功 `{"ok": true, ...}`；失败 `{"ok": false, "error": {"http_status", "detail", "hint"}}`。
**永远不返回假成功** —— 客户端（含模型）能直接看到 401/403/404/超时的真实原因。

### 8.2 启动方式

```powershell
# WeKnora（stdio / HTTP）
uv run python -m kb.mcp_server
uv run python -m kb.mcp_server --transport streamable-http --port 8765

# 本地 KB（stdio / HTTP）
uv run python -m kb.mcp_local
uv run python -m kb.mcp_local --transport streamable-http --port 8766

# 自检：列可用库 / 列工具名，不启动服务
uv run python -m kb.mcp_local --list-kbs
uv run python -m kb.mcp_server --list-tools
```

# streamable-http（供网内其他客户端或网关调用；默认路径 /mcp）
uv run python -m kb.mcp_server --transport streamable-http --host 127.0.0.1 --port 8765

# 只打印工具名，不启动服务（配置校验用）
uv run python -m kb.mcp_server --list-tools
```

环境变量：

| 后端 | 必填 | 可选 |
|---|---|---|
| WeKnora | `WEKNORA_BASE_URL` / `WEKNORA_API_KEY` | `WEKNORA_AUTH_HEADER` / `WEKNORA_KB_ID`（默认库）/ `WEKNORA_MCP_TOP_K` / `WEKNORA_MCP_HOST` / `WEKNORA_MCP_PORT` |
| 本地 KB | 无（默认扫 `knowledge/kb/`） | `KB_MCP_ROOT` / `KB_MCP_KB`（默认库名）/ `KB_MCP_TOP_K` / `KB_MCP_HOST` / `KB_MCP_PORT`；`local_chat` 需 `VERIFY_LM_*` |

> ⚠️ **stdio 客户端必须显式传 key**：MCP stdio 子进程会剔除名字含 `KEY|PASSWORD|SECRET|TOKEN` 的环境变量（§7.2 最后一行），
> 所以 `.env` 要在子进程的 `cwd` 下能被 `dotenv` 读到，或在客户端 `env` 里显式写入 `WEKNORA_API_KEY`。

### 8.3 客户端配置示例

**DSH（`@deepseek-ai/dsh-mcp-client`，stdio）** —— 推荐，内网最稳（不经代理）：

```yaml
- id: mcp-weknora
  name: '@deepseek-ai/dsh-mcp-client'
  config:
    serverName: weknora                    # 工具名 → mcp__weknora__<tool>
    transport: stdio
    command: uv
    args: ['run', 'python', '-m', 'kb.mcp_server']
    cwd: C:\Users\<you>\Desktop\kb-bench-kit\src
    env:
      WEKNORA_API_KEY: !!js '`${process.env.WEKNORA_API_KEY}`'
      WEKNORA_KB_ID: ce2c035c-c934-4c52-a61c-dd316dde0b63
    startupTimeoutMs: 20000
    toolCallTimeoutMs: 120000              # chat 单次约 14–28s，留足余量
    failOnStartupError: true
```

**DSH（streamable-http，远程客户端）**：

```yaml
    transport: streamable-http
    url: http://<host>:8765/mcp             # 用域名/IP 均可；注意 NO_PROXY（§7.1）
```

**Claude Code / Codex 等（JSON 形式，等价）**：

```json
{
  "mcpServers": {
    "weknora": {
      "command": "uv",
      "args": ["run", "python", "-m", "kb.mcp_server"],
      "cwd": "C:/Users/<you>/Desktop/kb-bench-kit/src",
      "env": { "WEKNORA_KB_ID": "ce2c035c-c934-4c52-a61c-dd316dde0b63" }
    }
  }
}
```

**DSH 同时挂两个后端（本地 + 远程，工具并存不冲突）**：

```yaml
- id: mcp-weknora
  name: '@deepseek-ai/dsh-mcp-client'
  config:
    serverName: weknora
    transport: stdio
    command: uv
    args: ['run', 'python', '-m', 'kb.mcp_server']
    cwd: C:\Users\<you>\Desktop\kb-bench-kit\src
    toolCallTimeoutMs: 120000
    failOnStartupError: true

- id: mcp-local-kb
  name: '@deepseek-ai/dsh-mcp-client'
  config:
    serverName: local                      # 工具名 → mcp__local__<tool>
    transport: stdio
    command: uv
    args: ['run', 'python', '-m', 'kb.mcp_local']
    cwd: C:\Users\<you>\Desktop\kb-bench-kit\src
    env:
      KB_MCP_KB: zhisuan-wp-atlas850e-v5   # 默认库；不填则取 knowledge/kb 下第一个
    toolCallTimeoutMs: 120000              # 本地 chat 走 LLM，20–40s
```

### 8.4 已验证结论（2026-12-03，MCP SDK 2.3.0）

两套后端都跑了真实 `initialize → tools/list → tools/call`（进程内内存流，规避本机沙箱的命名管道限制）：

**WeKnora 后端**

| 检查 | 结果 |
|---|---|
| `initialize` | ✅ `serverInfo.name=weknora`，协议 `2025-11-25` |
| `tools/list` | ✅ 6 个工具，`chat` 暴露 `question/kb_id/max_references` |
| `health` | ✅ `auth=ok`，可见 6 个库，0.5s |
| `search` | ✅ 3 条命中，top_score≈0.99，每条带 `citations` |
| `chat` | ✅ 回答命中「768」，14–18s，19 条 references，`<kb>` 已剥离 |
| `list_documents` | ✅ 默认库 93 篇，状态全 completed |
| 错误路径 | ✅ 空 query 显式失败；错误 kb_id 回传 **403 / 1002 scope 不匹配** |

**本地 KB 后端**

| 检查 | 结果 |
|---|---|
| `tools/list` | ✅ 6 个工具，与 WeKnora **逐字段 schema 一致**（仅前缀不同） |
| `health` | ✅ `chunks=91`，`qa_lm_ready=true` |
| `list_knowledge_bases` | ✅ 1 个库：`zhisuan-wp-atlas850e-v5`（智算组网设计白皮书，6 章 91 块） |
| `search` | ✅ 3 条命中，带章节级 `citations`（`{type:md, chapter, chapter_title}`） |
| `list_documents` | ✅ 6 章（来自 `manifest.json`） |
| `get_chunk` | ✅ 取回原文（本地**总是**能取到，不像远程 404） |
| `chat` | ✅ 回答命中「768」，24–38s，5 条 evidence，带章节标注 |

> 本地 KB 的 `chat` 是**检索 + LLM 作答**，与 WeKnora 的服务端 Agent 不是同一实现，因此耗时和答案风格会有差异；
> 证据不足时本地后端输出 `INSUFFICIENT`（`insufficient: true`），便于和 WeKnora 一样做「诚实拒答」评测。

**封装时踩到的 3 个接口差异（已处理）**：

1. **`knowledge-search` 不认 `page_size`** —— query string 被忽略，服务端按 rerank 固定返回 9 条。
   → 工具在客户端侧截断 `max_results`，并回传 `requested` / `server_returned` / `note`，不假装是服务端分页。
2. **该接口 `data` 是裸数组**（无 `total`），但会带 `meta.rerank`（applied/outcome/top_score/candidate_count）→ 已透出作诊断。
3. **`sub_chunk_id` 是 JSON 字符串数组**（如 `'["uuid"]'`），不是单个 id → 原生 chunk id 一律取 `id`；
   同时 `weknora.py` 的 `consume_sse` 改为**优先使用服务端 references 的原生 `id`**（原为纯短哈希），
   这样 MCP 侧 `reference_ids` 可直接用于溯源；无 id 时才退化为 `wk:<sha1前12位>`。

## 8.5 用内网 Qwen 驱动本地 KB（MCP `local_chat` 换模型）

方案C 的内网 vLLM：`http://10.143.2.130:8088/v1`，模型 `YJ/Qwen3.8-27B`（OpenAI 兼容，无鉴权）。
`.env` 中该段为注释状态；`local_chat` 走 `VERIFY_LM_*`，因此切到 Qwen 只需换这 4 个变量。

### 8.5.1 连通性（2026-12-03 实测，全部通过）

| 检查 | 结果 |
|---|---|
| TCP `10.143.2.130:8088` | ✅ 0.02s（内网直连，不经代理） |
| `GET /v1/models` | ✅ 200，仅一个模型 `YJ/Qwen3.8-27B` |
| `POST /v1/chat/completions` | ✅ 200，2.2s，usage 正常 |
| 流式 SSE | ✅ 可用；`enable_thinking=false` 首字 0.24s，`true` 首字 20s |
| 3 路并发 | ✅ 0.5s 内完成（vLLM 连续批处理生效） |

### 8.5.2 ⚠️ 三个会踩的坑（都是实测，不是推测）

1. **经 dspy 调用时 `extra_body` 会炸** —— dspy 3.5 只要 LM 配置带 `extra_body`，路由就落到
   LiteLLM 引擎，而本环境**未安装 litellm**：`ImportError: litellm is required`。
   → 内网 vLLM 的 `*_EXTRA_BODY`（即 `.env` 方案C 里那行 `enable_thinking:false`）**在 dspy 通道下不可用**。
   已在 `synth/config.py::verify_lm` docstring 标注。绕开方式：不加 `extra_body`（即 thinking 保持开启）。
   （`engine="lm15"` 会把 `YJ` 误读成 provider 前缀而直接报错；`provider="openai"` 同样无法阻止 `extra_body` 回落 LiteLLM。）
2. **`reasoning_content` 不会返回** —— 无论 thinking 开或关，该 vLLM 的 `message.reasoning_content` 恒为空，
   思考被计入 `completion_tokens`（同一问题：关=3 tok，开=4695 tok）。**不能靠 reasoning 字段判断 thinking 是否生效。**
3. **关 thinking 并不会「更快答对」，反而更容易答错**（见下）。

### 8.5.3 实测质量矩阵（裸问，无检索；答案已知应为 风冷 / 768 / 96）

| enable_thinking | 冷却形态 | 最大组网卡数 | 单层超节点数 | 耗时 |
|---|---|---|---|---|
| `false` | ❌ 液冷 | ❌ 32 | ❌ 8 | 0.3–0.4s |
| `true` | ❌ 液冷 | ❌ 2048 | ❌ 8 | 3.7–62s（tok 581→8131） |

**Qwen3.8-27B 对 Atlas 850E 的先验知识是错的**（它默认这类超节点是液冷，而知识库里 850E 明确是**风冷**，950 才是液冷）。
但**只要给了知识库片段，它就能答对**：

| 场景 | 回答 |
|---|---|
| 裸问（thinking 关） | `液冷` ❌ |
| 裸问（thinking 开） | `液冷` ❌ / 卡数 `2048` ❌ |
| **带本地 KB 片段** | **`风冷`** ✅，并引用「850E 为风冷超节点」「风冷散热（30风扇+…）」 |

> 结论：这个模型**只能作为 RAG 后端使用**，不能单独作为事实来源或「盲答基线」；
> 它恰好也是评测里一个很好的反例 —— 说明 grounding 是必需的。

### 8.5.4 建议配置（`local_chat` 用 Qwen）

```dotenv
# .env —— 注释掉火山 SYNTH/VERIFY 那 5 行后启用；注意：不要设 *_EXTRA_BODY
VERIFY_LM_BASE_URL=http://10.143.2.130:8088/v1
VERIFY_LM_API_KEY=EMPTY
VERIFY_LM_MODEL=YJ/Qwen3.8-27B
VERIFY_LM_AUTH_SCHEME=Bearer
```

预期表现（基于上面矩阵）：带证据的问答可用且正确率高；单次 `local_chat` 因 thinking 开启会**明显变慢**
（几十秒级），若做 47 题全量评测，建议优先用火山渠道，或给 Qwen 单独配较长的 `toolCallTimeoutMs`。

## 9. 待办 / 阻塞项

- [x] 网络恢复后：`GET /api/v1/knowledge-bases` 冒烟 —— `X-API-Key` 可用（Bearer 不可用），key 有 chat + retrieve 能力
- [x] 回填 `.env` 的 `WEKNORA_KB_ID` → `ce2c035c-c934-4c52-a61c-dd316dde0b63`（智算集群硬件资料库，93 篇 / 全 completed）
- [x] 抓包确认 knowledge-chat 请求体：字段为 `query`（非 `content`），`consume_sse` 已适配
- [x] 实现 `src/kb/weknora.py` 适配器 + `run_eval.py --sut` 开关（离线单测 + 2026-12-03 真实 SSE 冒烟通过）
- [ ] 跑首个 e2e 基线：47 题 × WeKnora，产出 `benchmark/e2e/versions/v0.1/reports/`
- [ ] 其他可选库（未导入白皮书前的备选）：`A5集群集成套件`、`实验·推理性能调优文档与案例·1123`、`kb-all-prod`

### 已探测到的知识库（空间内 6 个，`GET /api/v1/knowledge-bases`）

| 名称 | id | 知识条目 |
|---|---|---|
| 跨入口去重验收·20261203 | `173aab32-b04c-4aae-b660-defd646413e3` | 5 |
| AI平台 | `d9ed4580-0c44-4df2-b80e-df60594d6e77` | 0 |
| A5集群集成套件 | `c22a375b-b948-4902-8013-c645c4219f7c` | 23 |
| **智算集群硬件资料库** | **`ce2c035c-c934-4c52-a61c-dd316dde0b63`** | **93** |
| 实验·推理性能调优文档与案例·1123 | `8eb28053-d430-4002-9eaf-fa08b48cd651` | 54499 |
| kb-all-prod | `47533ea3-a107-4490-b5ae-ca5766d94724` | 98523 |

> 注：`chunk_count` 字段在列表/详情接口里恒为 0（该部署未回填），以 knowledge 列表的 `total` 为准。
