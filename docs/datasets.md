# KB-Bench 评测集制作模板

**状态 · 讨论稿**

拿到公开题包的 Harness 应当能独立确定任务目标、可用输入和应交产物。发布者还需要说明平台如何判分，以及哪些执行条件会影响成绩的可比性。选择题、检索题和终端题共用版本、题目和评分记录的基本结构，各自声明交付格式和验收条件。

## 1. 每个数据集版本必备什么

| 内容 | 最小要求 | 用途 |
| --- | --- | --- |
| 冻结清单 | 清单版本 `schema_version`、`track@version`、来源修订 `source_revision`、可见范围、题数、发布文件的相对路径、字节数和 SHA-256 | 绑定下载、计划、答卷和历史成绩。公开清单引用冻结版本摘要。收录第三方题目时记录上游版本和许可。 |
| 作答说明 | 评测目标、允许的输入和工具、如何作答、如何交付。建议统一使用 `instruction.md`。 | Harness 只看题包就能执行，通用 CLI 命令继续由提交指南维护。 |
| 题目清单 | 每题有稳定的 `id`、题干 `question`、难度 `difficulty` 和题型 `question_type`。文本题还声明 `format`。 | 关联 Trial，并生成版本详情中的难度、题型分布和示例题。 |
| 交付约定和示例 | 明确提交形态、必填字段、类型或文件路径。每种不同的交付形态至少给一条可校验的示例。 | Harness 能组装有效答卷。示例使用合成值。 |
| 评分定义 | 指明评分器及版本、如何取得参考数据、成功和失败的条件。 | 服务端可对同一提交复算。标准答案、私有证据和测试用例保存在评分侧。 |

同一版本的共性写在数据集说明里。只有单题的输入、输出或执行条件不同时，才增加题目级说明。`question_type` 用于描述考察能力，`format` 用于表达单选、多选等作答格式，交付约定负责说明答案如何提交。三者各有用途。

模型、Harness 版本、重复轮次、并发和预算由评测计划固定。题集声明会影响正确性的任务约束，例如是否必须使用指定语料、是否依赖某个运行环境。 [技术规格](spec.md#3-评测对象与计划身份)

## 2. 随题型补充哪些内容

| 类型 | 参评者需要拿到 | 交付 | 评分侧需要冻结 |
| --- | --- | --- | --- |
| 单选和多选 | 题干、稳定的选项标签及文字、`single` 或 `multi` | 现行 `results.jsonl` 中的 `output.answer`。说明单选交一个标签，多选交完整标签集合，并分别给例子。 | 正确标签及匹配规则，明确多选的漏选、错选和重复项如何处理。 |
| 简答、布尔、数值 | 题干和答案类型。数值题同时写明单位、舍入与容差口径。 | `output.answer`。示例给出布尔、文本或数值的实际 JSON 类型。 | 标准答案、允许别名、归一化或单位换算与比较规则。 |
| 结构化答案 | 题干和结构约束，包括字段类型、必填项、数组顺序是否有意义。 | `output.answer` 中的 JSON 对象或集合，附示例。 | 结构 Schema 与实际值的判定规则。结构有效和内容正确分别检查。 |
| 知识检索 | 题干、语料快照或受控访问方式、可用引用 ID 和使用范围。 | `output.answer`；需要证据的题提交 `output.citations`，并给出引用示例。 | 冻结语料摘要、有效证据映射及引用要求。答案和引用各自记录判定。 |
| 终端文件题 | 任务说明、输入文件、工具与环境约束、输出相对路径、文件格式和内容规则。 | 题目声明的最终文件。单题试点只交所需产物。 | 输入和产物约定、独立 Verifier 版本、参考结果或测试样例，以及评分环境。 |

检索与文件交付可以组合。比如要从冻结知识库生成报告时，沿用文件交付约定，再在报告 Schema 中加入引用字段。代码交付或环境状态题若需要**运行用户产物**才能判分，还要冻结运行镜像、命令、超时和资源，交给隔离的 Verifier 执行。它们可以在文件题之后单独设计。

## 3. 如何制作模板

同一个模板从题目编写者的视角组织。发布时生成公开题包和评分侧记录。冻结清单中的文件条目由发布工具根据实际文件生成，编写者填写版本元信息、题面和约定。

```text
datasets/<题包目录名>/
├── manifest.json                  # 入库清单，由发布流程生成
├── public/
│   ├── instruction.md             # 共享的作答和交付约定
│   ├── evalset.jsonl              # 题目索引和公开输入
│   ├── examples/                  # 合成提交示例，按交付形态组织
│   └── tasks/<task_id>/           # 按需提供任务说明、输入、输出 Schema
└── private/
    └── grading.jsonl             # 答卷式题集的参考答案和评分规则
```

这是**目标结构**。包根的入库清单供后端使用。公开下载时，服务端另行生成只列出公开文件的清单。目前后台可导入含 `golden` 和 `rules` 的 JSONL，服务端生成仅含作答输入的公开视图。终端题的题包下载和文件提交接口仍需接入。私有目录只供发布者和评分服务使用。

### 作答说明模板

```markdown
# <数据集名称> · <track>@<version>

## 要完成什么
说明评测目标，以及每题要求完成的动作。

## 可用输入
列出下载文件、题目输入或知识快照。需要特定工具、运行环境或联网时写明约束。

## 怎样作答和提交
说明按哪个 ID 对齐作答、输出字段或文件路径、是否必须引用证据。
链接一条最小有效示例。不同题目有不同要求时，链接该题说明。

## 如何判分
说明公开的通过条件、缺交或格式错误如何处理，以及评测者可以看到哪些结果。
```

### 问答和检索模板

下面两行可按当前后台格式导入测试草稿，均为合成样例。选择题的 `options` 使用标签到文本的映射，`golden.answer` 保存标签数组。导入时的 `golden` 和 `rules` 留在服务端。

```jsonl
{"id":"example-single","difficulty":"L1","question_type":"fact","format":"single","question":"一天有多少小时？","options":{"A":"12","B":"24","C":"48"},"golden":{"answer":["B"]},"rules":{"kind":"exact_match"}}
{"id":"example-multi","difficulty":"L1","question_type":"fact","format":"multi","question":"以下哪些是偶数？","options":{"A":"2","B":"3","C":"4"},"golden":{"answer":["A","C"]},"rules":{"kind":"set_match"}}
```

对应的外部答卷仍使用现有 `results.jsonl`。说明文档可把选项标签写法列为明确示例，裁判沿用版本原有的受理规则。检索题用同一记录形态，在 `citations` 填写题集规定的引用 ID。

```jsonl
{"task_id":"example-single","repeat_index":1,"execution_attempt":1,"status":"completed","output":{"answer":"B","citations":[]}}
{"task_id":"example-multi","repeat_index":1,"execution_attempt":1,"status":"completed","output":{"answer":"A, C","citations":[]}}
```

[现有 Harness 提交指南](../website/frontend/public/KB-BENCH-SUBMIT.md) · [CLI 打包说明](cli.md)

### 终端文件题模板

先覆盖单题、单文件。题面说明如何生成文件，机器可读约定让 CLI 找到文件并检查基本结构。以下是约定示例，字段名有待定稿。

```json
{
  "task_id": "stock-ledger-replay",
  "kind": "artifact",
  "output": {
    "path": "output/reconciliation.json",
    "media_type": "application/json",
    "schema": "reconciliation.schema.json"
  }
}
```

输出路径从任务工作目录解析，Schema 路径从交付约定所在目录解析。`instruction.md` 说明文件字段和排序要求，公开示例展示有效结构。Schema 约束字段和类型，独立 Verifier 检查实际数据和业务规则。接入提交服务后，记录文件摘要与 Verifier 版本。执行来源由受控运行另行证明。 [Terminal-v2 单题产物包](#terminal-v2-单题产物包)

## 4. 冻结前怎么验收

1. 以新 Harness 的视角只看公开题包，确认能找到题目、输入、作答说明、提交约定和一个可用的示例。
2. 核对题目 ID 唯一、题型与规则相符、输入和引用可读取，示例能通过对应的格式校验。隐藏题目的题干与参考数据按现有可见性规则交付。
3. 用参考输出、错误输出和缺失输出验收同一版本的 Verifier。检索题加一例答案正确但引用不合格；终端题加一例结构合法但结果错误。
4. 冻结版本并核对下载摘要。题干、必需输入、强制作答要求或评分口径变化时发布新版本，已有计划继续引用原冻结版本。

## 5. 数据集管理模块与部署目录

建议把数据集管理作为现有后端里的独立模块。模块负责扫描、校验、入库、版本登记、公开目录和下载。评测计划、评分和榜单通过版本 ID 和冻结摘要引用已登记的数据。现有 `datasets_api.py` 与 `dataset_service.py` 已经有登记和发布接口，目录导入可以复用同一校验与入库流程。

| 位置 | 管理的内容 |
| --- | --- |
| 代码仓库 | 模板文档、校验与导入逻辑、后台和公开页面。 |
| 宿主机 `datasets/<题包目录名>/` | 发布方维护的完整版本包。Compose 把仓库根目录的 `datasets/` 只读挂载到 `/app/datasets`。该目录已加入 `.gitignore` 和 `.dockerignore`。 |
| 部署数据卷 | 评测服务实际使用的冻结题目和评分记录。计划、提交与历史成绩继续引用这些快照，源目录移除同样可以查历史。 |

### 运行中同步

1. 按固定模板准备完整题包，放在 `datasets/demo950/`、`datasets/terminal2.0/` 等一级目录。`track` 和 `version` 从包根清单读取。文件齐备后再放到扫描路径下。
2. 以 `local` 租户管理员登录，在「评测集」点「同步目录」。后端发现一级目录下的 `manifest.json`，校验文件摘要、JSONL、题数和评分配置。每个答卷式题包在一次事务中登记并发布，目录内其它有效题包可以独立导入。
3. 同版本、同摘要跳过。同版本内容变化时使用新版本号。目录移除后，已登记的冻结版本仍可用，退役由管理员显式操作。
4. 同步结果在后台显示。公开页刷新后从现有 API 读取新版本。部署支持目录同步的版本与挂载后，日常导入无需重启服务。本机直接运行后端时，默认读取仓库根的 `datasets/`，可用 `KB_DATASET_ROOT` 指定别的路径。

### 目录清单字段

- 根 `manifest.json` 使用 `schema_version: dataset_directory/v1`，声明 `track`、`version`、`source_revision`、`visibility`、`task_count` 和 `files`。`task_count` 是 `ACCEPTED` 题数。`submission_kind` 默认为 `answer`，`artifact` 题包会在同步结果里标为待接入。
- `files` 每项包含相对路径 `path`、字节数 `size` 和 SHA-256 `sha256`，至少列出 `public/evalset.jsonl`、`public/instruction.md`、`public/examples/` 中的示例和 `private/grading.jsonl`。
- `public/evalset.jsonl` 使用现有题目字段。`private/grading.jsonl` 每行含 `id`、`golden`、`rules`，两份 JSONL 按 `id` 一一对应。导入后，公开下载继续提供 `evalset.jsonl`；说明和示例在目录同步时校验摘要，完整题包下载仍待接入。
- 对外发布第三方题集时，可在根清单填写 `attribution`，包含 `credit`、`source_url`、`license`、`license_url` 和 `changes`。详情页和 CLI 下载清单会保留这些信息。

### GPQA Diamond 题包示例

使用官方归档中的 `dataset/gpqa_diamond.csv`，记录归档的固定提交和文件 SHA-256。当前 `gpqa@diamond-public` 是 195 道题的改编子集。题目 ID 沿用 `Record ID`，学科和子领域分别来自 `High-level domain` 与 `Subdomain`。公开前核对来源、许可和发布条件。 [GPQA 官方仓库](https://github.com/idavidrein/gpqa) · [GPQA 数据卡](https://huggingface.co/datasets/Idavidrein/gpqa)

1. 将 `Question` 写到 `public/evalset.jsonl`。把正确答案和三个干扰项用可复现的顺序排列，再标记为 `A` 到 `D`。每题使用 `format: single`、`question_type: single`。本地版本统一标记 `difficulty: L5`。
2. 将正确选项的新字母写到 `private/grading.jsonl`。`golden.answer` 使用单元素数组，评分规则使用 `exact_match`。检查每题的答案字母存在于对应选项中。
3. 在 `public/instruction.md` 写清作答约定、出处、许可和改动。将合成答卷放进 `public/examples/results.jsonl`，其中 `output.answer` 也使用单元素数组。可在 `private/source.json` 留存具体归档路径、摘要和筛选记录。
4. 在根 `manifest.json` 填 `track: gpqa`、`version: diamond-public`、`visibility: public`、`submission_kind: answer`、准确题数、`source_revision` 和 `attribution`。对清单列出的文件按实际字节计算 `size` 和 SHA-256，每次修改文件后重新生成清单。冻结后更新内容使用新版本号。

以下两行分别写入题目和评分文件，示例使用合成题。

```jsonl
{"id":"example-001","question":"Which planet is closest to the Sun?","difficulty":"L5","question_type":"single","format":"single","options":{"A":"Earth","B":"Mercury","C":"Mars","D":"Venus"}}
{"id":"example-001","golden":{"answer":["B"]},"rules":{"kind":"exact_match"}}
```

把整个题包上传到部署主机的仓库根目录 `datasets/gpqa-diamond-public/`，保持 `manifest.json` 直接位于这个目录下。传输时可以先放进点号开头的临时目录，所有文件齐备后再重命名。然后在管理后台选择「评测集 → 同步目录」。浏览器里的「导入 JSONL」是向草稿导入题目和评分的入口，目录同步负责接收完整题包。

### Demo950 的迁移方式

迁移时把 `demo950@demo950` 的包放入 `datasets/demo950/`，并保留原版本 ID、题目顺序、公开 JSONL 和冻结摘要。这一步属于内置包迁移，与通用目录同步分开。验证目录导入能复现原冻结记录后，把 demo950 登记和体验场题库读取都接到数据集模块，再移出已跟踪的种子题库。忽略规则只管后续未跟踪的文件，已经提交的 Git 历史需单独处理。

### Terminal-v2 单题产物包

本地试点 `terminal-v2@pilot-1` 放在 `datasets/terminal2.0/`。它沿用五件套目录，根清单声明 `submission_kind: artifact`，题数为 1。题目 ID 为 `stock-ledger-replay`，交付文件为 `output/reconciliation.json`。

- `public/instruction.md` 连接作答说明、输入、交付约定和合成示例。任务级的 `submission.json` 记录输出路径、类型、Schema 和文件大小上限。
- `public/evalset.jsonl` 记录题目 ID、题干、难度、题型和输出 Schema。`public/tasks/` 提供输入和环境描述，`public/examples/reconciliation.json` 只展示结构。
- `private/grading.jsonl` 按相同题目 ID 绑定独立 Verifier 和参考实现。判分器核对实际产物，通过记 1，失败记 0。

给 Harness 分发时，使用本地生成的 `datasets/terminal2.0-public.zip`。ZIP 包含公开文件与只引用公开文件的清单。评测者保管完整题包，可用独立 Verifier 验收产物。当前管理后台同步只接受答卷式题包，Terminal-v2 的产物上传和榜单接入仍待实现。

## 6. 现有数据怎么补

`demo950@demo950` 的 CLI 下载目录已有 `manifest.json` 和 `evalset.jsonl`。题目标注单选或多选，下载内容里没有独立作答说明或 `output_schema`，现有答卷约定在公共提交指南。可先在同一下载页面加可单独获取的说明和单选、多选示例，解释已经支持的流程。现行 CLI 下载对题集清单只接受 `evalset.jsonl`，原冻结版本继续使用这个清单。日后如果强制改变答案表示，再另发新版本。

`terminal-v2` 试点已整理为单题、单文件题包。下一步接入最终产物的上传和服务端验收。

## 7. 待讨论的取舍

- **说明如何发布。** 默认让 Harness 同时拿到题集和作答说明；先以独立附件兼容现有下载，还是为新发行版本提供可校验的完整题包。
- **交付约定如何放置。** 建议一版提供一个共享约定，只有任务需要不同的产物或格式时再允许覆盖。讨论是否首版就支持同一题集混合多种交付形态。
- **示例保留到什么程度。** 建议任何交付形态至少有一个合成的最小示例；遇到跨字段约束时附一个失败例子。公开试题展示仍由评测集页面从该版本生成。
