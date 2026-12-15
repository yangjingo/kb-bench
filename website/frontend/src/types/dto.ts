/* 与后端 schemas.py / seed JSON 契约对齐的 DTO */

export interface LeaderboardEntry {
  id: string;
  model: string;
  harness: string;
  type: string;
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

export interface ChatToolCall {
  function?: { name?: string; arguments?: string };
}

export interface ChatEvent {
  type: "thinking" | "content" | "tool_calls" | "tool_result" | "usage" | "done" | "error" | "note";
  text?: string;
  tool_calls?: ChatToolCall[];
  name?: string;
  result?: string;
  usage?: Usage;
}

export interface PlaygroundOptions {
  model: string | null;
  harnesses: string[];
  unconfigured: boolean;
}

export interface Usage {
  prompt_tokens?: number;
  completion_tokens?: number;
  total_tokens?: number;
  estimated?: boolean;
}
