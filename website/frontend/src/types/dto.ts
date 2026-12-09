/* 与后端 schemas.py / seed JSON 契约对齐的 DTO */

export interface LeaderboardEntry {
  id: string;
  model: string;
  harness: string;
  type: string; // baseline | mock | real
  verified: boolean;
  status?: string; // verified | pending | rejected
  date: string;
  evalset: string;
  config: string;
  overall: number;
  retrieval_hit: number;
  by_difficulty: Record<string, number>;
  by_type: Record<string, number>;
  injection_rate: number;
  refuse_rate: number;
  avg_steps: number;
  note: string;
}

export interface RosterEntry {
  name: string;
  kind: string;
  status: string;
  note: string;
}

export interface Leaderboard {
  evalset_version: string;
  evalset_note: string;
  updated_at: string;
  source: string;
  planned_roster: { note: string; entries: RosterEntry[] };
  entries: LeaderboardEntry[];
}

export interface SubDomain {
  name: string;
  cn: string;
  count: number;
}

export interface Difficulty {
  level: string;
  name: string;
  def: string;
  count: number;
}

export interface QuestionType {
  code: string;
  name: string;
  count: number;
  level: string;
  desc: string;
}

export interface SchemaField {
  field: string;
  desc: string;
}

export interface KnowledgeDomain {
  id: string;
  name: string;
  status: string;
  version: string;
  questions: number;
  atoms: number;
  sha256: string;
  note: string;
}

export interface ExampleItem {
  id: string;
  level: string;
  type: string;
  domain: string;
  q: string;
  a: string;
  evidence: string;
}

export interface Evalsets {
  knowledge_domains: KnowledgeDomain[];
  sub_domains: SubDomain[];
  difficulty: Difficulty[];
  types: QuestionType[];
  schema_fields: SchemaField[];
  examples: ExampleItem[];
}

export interface MlflowRun {
  run_id: string;
  name: string;
  model: string;
  harness: string;
  evalset_version: string;
  status: string;
  overall: number | null;
  n_pass: number | null;
  n_items: number;
  start_time: number;
  ui_url: string;
}

export interface MlflowInfo {
  ui_url: string;
  tracking_uri: string;
  experiment: string;
}

export interface MlflowRuns extends MlflowInfo {
  runs: MlflowRun[];
}


export interface BankItem {
  id: string;
  level: string;
  type: string;
  domain: string;
  q: string;
}

export interface Bank {
  count: number;
  items: BankItem[];
}

export interface SampleAnswer {
  text: string;
  pass: boolean;
  judge: string;
  latency_s: number;
  error?: boolean;
  usage?: Usage | null;
}

export interface SampleItem {
  id: string;
  level: string;
  type: string;
  domain: string;
  q: string;
  ref: string;
  evidence: string;
  answers: Record<string, SampleAnswer>;
}

export interface SampleResponse {
  count: number;
  summary: Record<string, string>;
  stats?: Record<string, { pass: string; tokens: number; avg_latency_s: number }>;
  model_labels: Record<string, string>;
  items: SampleItem[];
}

export interface ComboAnswer {
  question: {
    id: string;
    level: string;
    type: string;
    domain: string;
    q: string;
    ref: string;
    evidence: string;
  };
  model: string;
  model_label: string;
  harness: string;
  text: string;
  latency_s: number;
  error?: string;
  pass: boolean;
  judge: string;
  usage?: Usage | null;
}

export interface ArenaAnswer {
  combo: string; // 模型 key（dsv41 | glm51 | qwen4 | minimax | kimi），揭晓时显示
  text: string;
  latency_s: number;
  pass: boolean;
  judge: string;
  error?: boolean;
  usage?: Usage | null;
}

export interface ArenaRound {
  question: { id: string; level: string; type: string; q: string; ref: string };
  a: ArenaAnswer;
  b: ArenaAnswer;
}

export interface FaqData {
  faqs: { q: string; a: string }[];
}

export interface ChangelogEntry {
  date: string;
  tag: string;
  title: string;
  items: string[];
}

export interface Changelog {
  entries: ChangelogEntry[];
}

export type Vote = "a" | "b" | "tie" | "bad";

export interface Tally {
  a: number;
  b: number;
  tie: number;
  bad: number;
}

export interface ChatToolCall {
  function?: { name?: string; arguments?: string };
}

export interface ChatToolResult {
  name?: string;
  result?: string;
}

export interface ChatEvent {
  type: "thinking" | "content" | "tool_calls" | "tool_result" | "usage" | "done" | "error" | "note";
  text?: string;
  tool_calls?: ChatToolCall[];
  name?: string;
  result?: string;
  usage?: Usage;
}

/* 可达性探测矩阵（/playground/probe） */
export interface ModelProbe {
  ok: boolean;
  latency_ms: number | null;
  model_listed?: boolean | null;
  error?: string;
}

export interface HarnessProbe {
  mode: "cli" | "api";
  installed: boolean;
  version: string;
  latency_ms: number | null;
}

export interface ComboProbe {
  ok: boolean;
  mode: "cli" | "api";
  harness_installed: boolean;
}

export interface ProbeMatrix {
  models: Record<string, ModelProbe>;
  harnesses: Record<string, HarnessProbe>;
  combos: Record<string, ComboProbe>;
  checked_at: string;
  ttl: number;
}

export interface Usage {
  prompt_tokens?: number;
  completion_tokens?: number;
  total_tokens?: number;
  estimated?: boolean;
}

// SampleAnswer 也携带 usage（在下方追加）

export interface SampleAnswerUsageExt {
  usage?: Usage | null;
}
