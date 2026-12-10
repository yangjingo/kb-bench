---
name: kb-bench-cli
description: 使用 kb-bench 查找和下载冻结评测集、规划评测、提交证据和查询评分。
---

# KB-Bench CLI

执行步骤与命令见 [AGENTS.md](../../../website/frontend/public/AGENTS.md)。部署站点也提供 `/AGENTS.md` 与 `/submit`。

1. 获取 CLI wheel、评测服务根网址和评测令牌。地址设为 `KB_SITE_API`，令牌通过 `KB_API_TOKEN` 注入。wheel 使用 `uvx --from "WHEEL_URL" python -m bench_cli.cli` 启动。
2. 先用 `doctor` 和 `list` 查看服务、数据集和 Profile。公开数据集可直接下载。创建计划前，请用户确认精确模型 ID、供应商、运行方式、Harness 名称和实际版本。
3. 预览后评测或上传外部答卷。保留失败 Trial 及证据，使用 `submission` 跟踪评分与审核。

参数、续接和错误处理见 [CLI 使用指南](../../cli.md)。
