/* 体验场：全部由 21st.dev / chatcn.dev 组件组装
 *  - EmptyState + Suggestions（@educalvolpz ai-suggestions 同源）
 *  - Conversation / Message / MessageParts（@aadixc0de message-parts 同源）
 *  - StreamingText（streaming-text 同源，经 renderText 接入）
 *  - PromptInput（ai-chat composer 同源）
 *  - ScrollToBottom / MessageError / ToolCall / ThinkingIndicator（随 message-parts 依赖）
 */
import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { api } from "../api/client";
import type { BankItem, ChatEvent, ProbeMatrix, Usage } from "../types/dto";
import { cn } from "@/lib/utils";
import {
  ChevronDownIcon,
  ModelIcon,
  ToolIcon,
} from "@/lib/chatcn-icons";
import { EmptyState } from "@/components/ui/chatcn/empty-state";
import {
  Conversation,
  ConversationContent,
} from "@/components/ui/chatcn/conversation";
import { Message, MessageContent } from "@/components/ui/chatcn/message";
import { MessageParts } from "@/components/ui/chatcn/message-parts";
import { StreamingText } from "@/components/ui/chatcn/streaming-text";
import { MessageError } from "@/components/ui/chatcn/message-error";
import { ScrollToBottom } from "@/components/ui/chatcn/scroll-to-bottom";
import {
  PromptInput,
  PromptInputActions,
  PromptInputButton,
  PromptInputSubmit,
  PromptInputTextarea,
  PromptInputToolbar,
  PromptInputTools,
} from "@/components/ui/chatcn/prompt-input";
import type { ChatcnMessage, ChatcnPart } from "@/lib/chatcn-types";

const MODELS = [
  { key: "dsv41", label: "DS41 FLASH" },
  { key: "glm51", label: "GLM5.3 FLASH" },
  { key: "qwen4", label: "Qwen4 MAX" },
  { key: "minimax", label: "MiniMax M3.1 Flash" },
  { key: "kimi", label: "Kimi K3.1 Pro" },
];

const HARNESSES = ["PI", "OpenCode", "DSH", "AICO", "AIDO", "AIDA", "Claude Code"];

/* ------------------------------------------------------------------ */
/* 流事件 → chatcn parts 累积                                          */
/* ------------------------------------------------------------------ */

const emptyMessage = (id: string): ChatcnMessage => ({
  id,
  role: "assistant",
  parts: [],
});

/** reasoning / text 与最后一个同类 part 合并；tool 追加。 */
function mergePart(msg: ChatcnMessage, part: ChatcnPart): ChatcnMessage {
  const parts = [...msg.parts];
  if (part.type === "reasoning" || part.type === "text") {
    const last = parts[parts.length - 1];
    if (last && last.type === part.type) {
      parts[parts.length - 1] = {
        ...last,
        text: (last as { text: string }).text + part.text,
        state: "streaming",
      } as ChatcnPart;
      return { ...msg, parts };
    }
    parts.push(part);
    return { ...msg, parts };
  }
  parts.push(part);
  return { ...msg, parts };
}

/** 将一条消息内所有流式 part 收口为 done。 */
function sealMessage(msg: ChatcnMessage): ChatcnMessage {
  return {
    ...msg,
    parts: msg.parts.map(p => {
      if (p.type === "reasoning" || p.type === "text") return { ...p, state: "done" as const };
      return p;
    }),
  };
}

/* ------------------------------------------------------------------ */

interface Turn {
  id: string;
  role: "user" | "assistant";
  question?: string;
  answer?: ChatcnMessage;
  note?: string;
}

export default function Playground() {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [streaming, setStreaming] = useState(false);
  const [model, setModel] = useState("dsv41");
  const [harness, setHarness] = useState("PI");
  const [usage, setUsage] = useState<Usage | null>(null);
  const [elapsed, setElapsed] = useState<number | null>(null);
  const [errText, setErrText] = useState("");
  const [probe, setProbe] = useState<ProbeMatrix | null>(null);
  const [probing, setProbing] = useState(false);

  /* 题库推荐问题：真实题目，随机 3 个，可刷新 */
  const [pool, setPool] = useState<BankItem[]>([]);
  const [picks, setPicks] = useState<BankItem[]>([]);
  const abortRef = useRef<AbortController | null>(null);
  const startRef = useRef(0);

  useEffect(() => {
    api.bank().then(b => {
      setPool(b.items);
      setPicks(sample(b.items, 3));
    }).catch(() => { /* 题库不可用时不阻塞页面 */ });
    api.probe().then(setProbe).catch(() => { /* 探测失败不阻塞 */ });
  }, []);

  const reprobe = useCallback(() => {
    setProbing(true);
    api.probe(true).then(setProbe).catch(() => {}).finally(() => setProbing(false));
  }, []);

  const refreshPicks = useCallback(() => setPicks(sample(pool, 3)), [pool]);

  /* 发送：用户自由输入或题库选题 */
  const send = useCallback((question: string) => {
    const q = question.trim();
    if (!q || streaming) return;
    setErrText("");
    setUsage(null);
    setElapsed(null);
    setStreaming(true);
    startRef.current = performance.now();
    const uid = `u${Date.now()}`;
    const aid = `a${Date.now()}`;
    setTurns(prev => [
      ...prev,
      { id: uid, role: "user", question: q },
      { id: aid, role: "assistant", answer: emptyMessage(aid) },
    ]);

    const ctrl = new AbortController();
    abortRef.current = ctrl;
    api.chatStream(
      { question: q, model, harness },
      (ev: ChatEvent) => {
        setTurns(prev => {
          const last = prev[prev.length - 1];
          if (!last || last.role !== "assistant" || !last.answer) return prev;
          let msg = last.answer;
          switch (ev.type) {
            case "thinking":
              msg = mergePart(msg, { type: "reasoning", text: ev.text ?? "", state: "streaming" });
              break;
            case "content":
              msg = mergePart(msg, { type: "text", text: ev.text ?? "", state: "streaming" });
              break;
            case "tool_calls":
              for (const tc of ev.tool_calls ?? []) {
                let input: unknown = tc.function?.arguments ?? "";
                try { input = JSON.parse(tc.function?.arguments ?? "{}"); } catch { /* 保持原文 */ }
                msg = mergePart(msg, {
                  type: `tool-${tc.function?.name ?? "tool"}`,
                  toolCallId: `call_${msg.parts.length}`,
                  state: "input-available",
                  input,
                });
              }
              break;
            case "tool_result": {
              // 按名称回填最后一个未产出结果的同名工具
              const parts = [...msg.parts];
              for (let i = parts.length - 1; i >= 0; i--) {
                const p = parts[i];
                if (p.type.startsWith("tool-") && (p as { output?: unknown }).output === undefined) {
                  parts[i] = { ...p, state: "output-available", output: ev.result ?? "" };
                  break;
                }
              }
              msg = { ...msg, parts };
              break;
            }
            case "usage":
              setUsage(ev.usage ?? null);
              break;
            case "note":
              setTurns(prev => {
                const last = prev[prev.length - 1];
                if (!last) return prev;
                return [...prev.slice(0, -1), { ...last, note: ev.text ?? "" }];
              });
              break;
            case "error":
              setErrText(ev.text ?? "未知错误");
              break;
            case "done":
              msg = sealMessage(msg);
              break;
          }
          return [...prev.slice(0, -1), { ...last, answer: msg }];
        });
      },
      ctrl.signal,
    )
      .then(() => {
        setTurns(prev => {
          const last = prev[prev.length - 1];
          if (last?.role === "assistant" && last.answer)
            return [...prev.slice(0, -1), { ...last, answer: sealMessage(last.answer) }];
          return prev;
        });
      })
      .catch(e => {
        if (!ctrl.signal.aborted) setErrText(String(e));
      })
      .finally(() => {
        setElapsed((performance.now() - startRef.current) / 1000);
        setStreaming(false);
        abortRef.current = null;
      });
  }, [model, harness, streaming]);

  const stop = useCallback(() => abortRef.current?.abort(), []);

  const composer = (
    <PromptInput
      onSubmit={({ text }) => send(text)}
      status={streaming ? "streaming" : "idle"}
      onStop={stop}
      className="rounded-2xl"
    >
      <PromptInputTextarea placeholder="输入问题，或从下方题库选题…" />
      <PromptInputToolbar>
        <PromptInputTools>
          <ComboPicker
            model={model}
            harness={harness}
            onModel={setModel}
            onHarness={setHarness}
            streaming={streaming}
            probe={probe}
            probing={probing}
            onProbe={reprobe}
          />
          {(usage || elapsed !== null) && (
            <div className="pg-stats" data-testid="pg-stats">
              {usage?.total_tokens != null && <span>上下文 {usage.total_tokens.toLocaleString()} tok</span>}
              {usage?.prompt_tokens != null && <span>输入 {usage.prompt_tokens.toLocaleString()}</span>}
              {usage?.completion_tokens != null && <span>输出 {usage.completion_tokens.toLocaleString()}</span>}
              {elapsed !== null && <span>耗时 {elapsed.toFixed(1)} s</span>}
            </div>
          )}
        </PromptInputTools>
        <PromptInputActions>
          <PromptInputSubmit
            size="lg"
            labels={{ send: "发送", stop: "停止生成", submitting: "发送中" }}
          />
        </PromptInputActions>
      </PromptInputToolbar>
    </PromptInput>
  );

  return (
    <section className="pg flex h-[calc(100vh-62px)] flex-col">
      {/* Hero：与全站各页 header.hero 同规格（间距/字号），宽度 .wrap 1060px */}
      <header className="hero" style={{ padding: "64px 0 40px" }}>
        <div className="wrap">
          <div className="hero-badges">
            <span className="badge hl">流式 Thinking · Tool · Content</span>
            <span className="badge">KB：950 基础知识选择题 · 30 题 Demo</span>
            <span className="badge">题库随机抽样 · 可换一批</span>
            <span className="badge">耗时与上下文消耗统计</span>
          </div>
          <h1 style={{ fontSize: 40 }}>
            体验场：<span className="grad">Model × Harness × KB</span> 流式实测
          </h1>
          <p className="sub">
            选择「被测模型 × 检索框架 × 知识库」组合，输入问题或从题库抽样，流式观察思考过程、工具调用与最终回答。
          </p>
        </div>
      </header>

      {/* 会话区：空状态 → 首屏；有消息 → 会话 */}
      {turns.length === 0 && !errText ? (
        <div className="flex min-h-0 flex-1 flex-col">
          <EmptyState
            title="输入问题，或从题库选题开始"
            composer={composer}
            suggestions={picks.map(p => ({ label: p.q, prompt: p.q }))}
            onSuggestion={q => send(q)}
          >
            <div className="mt-5 flex justify-center">
              <button className="pg-refresh" onClick={refreshPicks} data-testid="pg-refresh">
                换一批推荐题
              </button>
            </div>
          </EmptyState>
        </div>
      ) : (
        <>
          <Conversation className="min-h-0 flex-1">
            <ConversationContent className="mx-auto w-full max-w-[820px] px-5 py-6">
              {turns.map(t =>
                t.role === "user" ? (
                  <Message key={t.id} from="user" state="done">
                    <MessageContent>{t.question}</MessageContent>
                  </Message>
                ) : (
                  <Message key={t.id} from="assistant" state={streaming ? "streaming" : "done"}>
                    <MessageContent>
                      {t.note && (
                        <div className="pg-note" role="status">{t.note}</div>
                      )}
                      {t.answer && t.answer.parts.length > 0 && (
                        <MessageParts
                          message={t.answer}
                          streaming={streaming}
                          thinkingLabel="思考中"
                          renderText={(text, ctx) => (
                            <StreamingText
                              text={text}
                              streaming={ctx.streaming}
                              caret={ctx.streaming}
                            />
                          )}
                        />
                      )}
                    </MessageContent>
                  </Message>
                ),
              )}
              {errText && (
                <MessageError
                  title="请求失败"
                  description={errText}
                  onRetry={() => {
                    const lastUser = [...turns].reverse().find(t => t.role === "user");
                    setErrText("");
                    if (lastUser?.question) send(lastUser.question);
                  }}
                />
              )}
            </ConversationContent>
            <ScrollToBottom />
          </Conversation>
          <div className="pg-composer">{composer}</div>
        </>
      )}
    </section>
  );
}

/* ------------------------------------------------------------------ */
/* 局部小组件                                                          */
/* ------------------------------------------------------------------ */

function sample<T>(arr: T[], n: number): T[] {
  const copy = [...arr];
  for (let i = copy.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [copy[i], copy[j]] = [copy[j], copy[i]];
  }
  return copy.slice(0, n);
}

/** 组合选择：composer 工具栏内的下拉（Chatbot Arena 式 Model picker） */
function ComboPicker({
  model,
  harness,
  onModel,
  onHarness,
  streaming,
  probe,
  probing,
  onProbe,
}: {
  model: string;
  harness: string;
  onModel: (k: string) => void;
  onHarness: (h: string) => void;
  /** 发送/运行中：按钮变主色，与发送按钮状态一致 */
  streaming?: boolean;
  probe?: ProbeMatrix | null;
  probing?: boolean;
  onProbe?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDoc = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, [open]);

  const modelLabel = MODELS.find(m => m.key === model)?.label ?? model;
  return (
    <div className="pg-combo" ref={ref}>
      <PromptInputButton
        tooltip="切换 Model × Harness 组合"
        className={cn("pg-combo-btn", streaming && "on")}
        data-testid="pg-combo"
        onClick={() => setOpen(v => !v)}
      >
        <ModelIcon className="pg-combo-ic" />
        {modelLabel}
        <span className="pg-combo-div" aria-hidden="true" />
        <ToolIcon className="pg-combo-ic" />
        {harness}
        <ChevronDownIcon className="pg-combo-ic pg-combo-caret" />
      </PromptInputButton>
      {open && (
        <div className="pg-combo-panel" data-testid="pg-combo-panel">
          <div className="pg-combo-head">
            <span>
              {probe
                ? `探测于 ${probe.checked_at.replace("T", " ")}（缓存 ${probe.ttl}s）`
                : "探测中…"}
            </span>
            <button type="button" className="pg-combo-reprobe" onClick={onProbe} disabled={probing}>
              {probing ? "探测中…" : "重新探测"}
            </button>
          </div>
          <div className="pg-combo-sec">
            <span className="pg-combo-label">
              <ModelIcon className="pg-combo-label-ic" />
              Model
            </span>
            <div className="pg-chips">
              {MODELS.map(m => (
                <Chip
                  key={m.key}
                  active={model === m.key}
                  onClick={() => onModel(m.key)}
                  state={probe?.models[m.key]?.ok ? "ok" : probe?.models[m.key] ? "bad" : "unknown"}
                  hint={probe?.models[m.key]?.ok ? "模型可达" : probe?.models[m.key]?.error || "模型不可达"}
                >
                  {m.label}
                </Chip>
              ))}
            </div>
          </div>
          <div className="pg-combo-sec">
            <span className="pg-combo-label">
              <ToolIcon className="pg-combo-label-ic" />
              Harness
            </span>
            <div className="pg-chips">
              {HARNESSES.map(h => (
                <Chip
                  key={h}
                  active={harness === h}
                  onClick={() => onHarness(h)}
                  state={
                    probe?.harnesses[h]?.mode === "cli"
                      ? "ok"
                      : "unknown"
                  }
                  hint={
                    probe?.harnesses[h]?.mode === "cli"
                      ? `CLI 已安装：${probe.harnesses[h].version || "未知版本"}`
                      : "CLI 未安装 · API 直连模式"
                  }
                >
                  {h}
                </Chip>
              ))}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function Chip({
  active,
  onClick,
  children,
  state,
  hint,
}: {
  active: boolean;
  onClick: () => void;
  children: ReactNode;
  state?: "ok" | "bad" | "unknown";
  hint?: string;
}) {
  return (
    <button type="button" className={cn("pg-chip", active && "on")} onClick={onClick} title={hint}>
      {state && <span className={cn("pg-dot", state)} aria-hidden="true" />}
      <span>{children}</span>
    </button>
  );
}
