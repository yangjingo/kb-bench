# PRD：评测集动态构建方案（分层 × 分难度）

> 回答：如何把一份持续演进的白皮书，动态构建为零幻觉、可溯源、难度可分、领域可扩展的中文评测集。

## 1. 背景与目标

- 白皮书是"活"文档：多版本并存（V5 本体生成版 / V1.0 基线 / 950 V3.2 / V2 框架），后续持续适配新产品代际。
- 评测对象：智算组网领域知识型智能体（检索增强问答 / 报告生成 / 方案设计）。
- 核心诉求：**题目、标准答案、证据出处三元齐备**；零幻觉、可溯源、难度可分、领域可扩展。
- 首版仅覆盖「智算组网（通用）」单领域，框架预留机房初勘、交付计划、功率计算扩展接口。

## 2. 双轴分层

### 2.1 领域轴（domain × sub_domain）

| domain | sub_domain | 来源章节 | 状态 |
|---|---|---|---|
| zhisuan-networking | general-knowledge | §1–2 | 首版纳入 |
| zhisuan-networking | devices-parts | §3 | 首版纳入 |
| zhisuan-networking | selection-policy | §4 | 首版纳入 |
| zhisuan-networking | scenario-planting | §5.1–5.6 | 首版纳入 |
| zhisuan-networking | scale-out | §5.7–5.8 | 首版纳入 |
| zhisuan-networking | appendix | §6 | 首版纳入 |
| dc-survey / delivery-plan / power-calc | — | raw/02·03·05 | 预留 |

### 2.2 难度轴（自动定级：证据数 × 跳数 × 是否计算）

| 难度 | 定级依据 | 考察能力 | 示例 |
|---|---|---|---|
| L1 基础 | 证据 1 条，单跳，直接事实 | 事实定位 / 记忆 | 「计算样本面 Leaf 主选设备？」→ CE9865-4C |
| L2 进阶 | 同章 2–3 条证据，或表格查找+比较 | 表格理解 / 局部关联 | 「96 卡与 192 卡组网层级差异？」 |
| L3 挑战 | 跨章证据、≥1 步计算或多约束推理 | 多跳推理 / 计算 / 设计决策 | 「8×1024 超节点两级 Clos 集群间 Spine 至少几台？」 |

### 2.3 规划配额（终版 175 条）

| 子域 | L1 | L2 | L3 | 小计 |
|---|---|---|---|---|
| general-knowledge | 15 | 10 | 5 | 30 |
| devices-parts | 20 | 15 | 10 | 45 |
| selection-policy | 10 | 10 | 5 | 25 |
| scenario-planting | 10 | 15 | 20 | 45 |
| scale-out | 5 | 5 | 10 | 20 |
| appendix | 5 | 5 | 0 | 10 |
| **合计** | **65** | **60** | **50** | **175** |

候选按约 10 倍量合成，经质检漏斗收敛到终版。

## 3. 动态构建流水线（不切片，原子化）

```
① 原子化提取 → param/table/rule 三类原子（verbatim + SHA1，锚点不在原文即拒）
② 元数据标注 → domain / sub_domain / 章节溯源 / 可考性 / provisional
③ 问题合成   → DSPy 按 C1~C5 策略出题，强制绑定证据（无绑定直接废弃）
④ 质检漏斗   → 盲答交叉 → 逐 claim 裁判 → 确定性校验 → 分层人审
⑤ 版本管理   → version 绑定 + 升级 hash diff 失效检测
```

知识原子（替代切片）：参数原子=三元组（subject–predicate–object）；表格原子=整表结构化保留表头语义；规则原子=约束/原则类陈述。

## 4. 五种合成策略（C1~C5）

| 策略 | 生成方式 | 难度 | 示例 |
|---|---|---|---|
| C1 参数问答 | 单原子填槽 | L1 | 「单服务器提供多少个 800G UB 端口？」→ 32 |
| C2 表格反问 | 表原子 cell → 问 | L1–L2 | 「192 卡方案用什么组网层级？」→ 2 层 |
| C3 同表比较 | 两个 cell 对比 | L2 | 「96 卡与 192 卡组网层级差异？」 |
| C4 跨章多跳 | 2–3 原子 join | L3 | 「192 卡业务面 Leaf 主选设备及端口规格？」（§5.4×§4.1） |
| C5 计算合成 | 表原子+规则原子推理 | L3 | 「8 集群两级 Clos 集群间 Spine 至少几台？」（§5.7×8） |

## 5. 合成五原则（Prompt 铁律精要）

1. **证据先行**：先选证据原子再生成问题，禁止"先想问题再找依据"。
2. **LLM 只组织语言**：一切事实（型号/数值/数量）只能来自 verbatim 原文。
3. **跨模型去相关**：出题 / 盲答 / 裁判使用不同模型家族。
4. **口径显式化**：「推定」数据强制 provisional 标记并影响定级。
5. **版本绑定**：所有题目携带 version，升级自动 diff 失效项。

关键 DSPy Signature：`QuestionSynthesizer`（每事实须标注 atom_id）/ `BlindAnswerer`（仅见 evidence，不足必须输出 INSUFFICIENT）/ `ClaimVerifier`（仅三裁决 SUPPORTED/UNSUPPORTED/NOT_FOUND，任一非 SUPPORTED 整题拒绝）。

## 6. 六层反幻觉防线

| 层 | 防线 | 机制 | 性质 |
|---|---|---|---|
| ① | 提取层只抄写 | 值由代码从原文截取并 SHA1；锚点不在原文即拒 | 确定性 |
| ② | 出题约束 | DSPy Assertion 强制引用 atom_id；题目不得泄漏答案 | 约束 |
| ③ | 盲答交叉验证 | 跨家族模型仅见 evidence 独立作答；计算题代码复算 | 独立通道 |
| ④ | 逐 claim 裁判 | 拆最小 claim 逐条裁决 | LLM 裁决 |
| ⑤ | 确定性校验器 | 数值命中 / 答案泄漏 / 检索可命中 / provisional 降级 / 逐 hop 校验 | 零幻觉 |
| ⑥ | 分层人审 | L3 全审、L1 抽 5%；幻觉题回流为裁判 few-shot 反例 | 人工 |

**目标指标**：自动闸门后残留幻觉率 < 2%；人审抽样整体幻觉率 < 1%；100% 题目可溯源（SHA1 绑定）；版本升级失效题目秒级定位。

设计本质：LLM 只负责语言组织，事实链条由「verbatim 哈希 + 跨模型盲答 + 代码复算」三条独立通道背书。

## 7. 评测集字段规范

| 字段 | 说明 |
|---|---|
| id | 领域-难度-序号，如 `zn-l3-017` |
| domain / sub_domain | 见 §2.1 |
| difficulty | L1 / L2 / L3 |
| question_type | fact · lookup · compare · multi-hop · calculation · design |
| question / answer | 中文题面与含推理过程的参考答案 |
| evidence[] | section + verbatim claim + atom_id |
| metric | exact_match · number_match · f1 · llm_judge |
| version | 知识源版本（如 Atlas850E-V5） |
| review_status | auto / human_checked |

## 8. 新领域接入（动态扩展机制）

`raw/0x 领域资料` → 切分 kb → `extract_atoms.py` 原子化 → 新增策略配额 → 同一管线合成 → 同一六层防线质检。框架与 schema 不变，仅扩知识源与配额（对应 kb 服务 v3 多源方案）。
