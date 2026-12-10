# WeKnora 接入与排障

`src/kb/weknora.py` 将 WeKnora 的知识库目录、检索和问答封装为 BaseKB 接口。选择部署方提供的 URL、访问密钥和知识库 ID。

| 环境变量 | 用途 |
|---|---|
| `WEKNORA_BASE_URL` | 部署方提供的服务根地址 |
| `WEKNORA_API_KEY` | 通过安全运行环境提供的访问密钥 |
| `WEKNORA_AUTH_HEADER` | 默认 `X-API-Key`，按部署配置设置 |
| `WEKNORA_KB_ID` | 默认目标知识库 |

MCP 是可选工具，依赖通过 `uv sync --extra synthesis` 安装。默认使用 stdio。工具清单用于核对客户端发现结果。

```sh
uv run python -m kb.mcp_server --list-tools
uv run python -m kb.mcp_server
uv run python -m kb.mcp_server --transport streamable-http --host 127.0.0.1 --port 8765
```

## 7.2 错误速查表

| 现象 | 检查项 |
|---|---|
| 401 | 核对密钥、鉴权头名称和目标服务 |
| 403 | 核对知识库可见性、密钥范围和调用权限 |
| 404 | 核对服务根地址和路由，MCP 客户端应指向包装服务 |
| 400 | 核对请求 JSON，知识问答使用 `query` 字段 |
| 超时或连通失败 | 从运行环境检查 DNS、代理、TLS 和目标服务状态 |

正式评分使用冻结的评测输入与服务端 Verifier。受控知识检索的接入见 [Harness 指南](harness.md#可提交评测)。
