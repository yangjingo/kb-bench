import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import PublicDataStatus from "../components/PublicDataStatus";
import { usePublicData } from "../hooks/use-public-data";
import "../styles/playground.css";
import type { BankItem, ChatEvent, PlaygroundOptions, Usage } from "../types/dto";
import { RefreshCwIcon } from "@/lib/chatcn-icons";
import { EmptyState } from "@/components/ui/chatcn/empty-state";
import {
  PromptInput,
  PromptInputActions,
  PromptInputSubmit,
  PromptInputTextarea,
  PromptInputToolbar,
  PromptInputTools,
} from "@/components/ui/chatcn/prompt-input";
import type { ChatcnMessage, ChatcnPart } from "@/lib/chatcn-types";
import type { Turn } from "./PlaygroundConversation";

const PlaygroundConversation = lazy(() => import("./PlaygroundConversation"));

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

export default function Playground() {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [streaming, setStreaming] = useState(false);
  const [draft, setDraft] = useState("");
  const [selected, setSelected] = useState("");
  const [usage, setUsage] = useState<Usage | null>(null);
  const [elapsed, setElapsed] = useState<number | null>(null);
  const [errText, setErrText] = useState("");
  const [options, setOptions] = useState<PlaygroundOptions | null>(null);
  const [checking, setChecking] = useState(true);
  const model = options?.model;
  const harnesses = options?.harnesses ?? [];
  const harness = harnesses.includes(selected) ? selected : harnesses[0];
  const canSend = !!model && !!harness && !checking;

  /* 题库推荐问题：真实题目，随机 3 个，可刷新 */
  const { data: bank, failed: bankFailed, refresh: refreshBank } = usePublicData(api.bank);
  const [picks, setPicks] = useState<BankItem[]>([]);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    if (bank) setPicks(sample(bank.items, 3));
  }, [bank]);

  useEffect(() => () => {
    abortRef.current?.abort();
    abortRef.current = null;
  }, []);

  const refreshOptions = useCallback(async (force = false) => {
    setChecking(true);
    try {
      setOptions(await api.playgroundOptions(force));
    } catch {
      setOptions(null);
    } finally {
      setChecking(false);
    }
  }, []);

  useEffect(() => {
    const reload = () => { void refreshOptions(); };
    reload();
    window.addEventListener("focus", reload);
    return () => window.removeEventListener("focus", reload);
  }, [refreshOptions]);

  const refreshPicks = useCallback(() => {
    if (bank) setPicks(sample(bank.items, 3));
  }, [bank]);

  /* 发送：用户自由输入或题库选题 */
  const send = useCallback((question: string) => {
    const q = question.trim();
    if (!canSend || !q || abortRef.current) return;
    setDraft("");
    setErrText("");
    setUsage(null);
    setElapsed(null);
    setStreaming(true);
    const started = performance.now();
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
        if (ev.type === "usage") { setUsage(ev.usage ?? null); return; }
        if (ev.type === "error") { setErrText(ev.text ?? "未知错误"); return; }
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
            case "note":
              return [...prev.slice(0, -1), { ...last, note: ev.text ?? "" }];
            case "done":
              msg = sealMessage(msg);
              break;
          }
          return [...prev.slice(0, -1), { ...last, answer: msg }];
        });
      },
      ctrl.signal,
    )
      .catch(e => {
        if (!ctrl.signal.aborted) {
          setErrText(String(e));
          void refreshOptions();
        }
      })
      .finally(() => {
        if (abortRef.current !== ctrl) return;
        setTurns(prev => {
          const last = prev[prev.length - 1];
          if (last?.role === "assistant" && last.answer)
            return [...prev.slice(0, -1), { ...last, answer: sealMessage(last.answer) }];
          return prev;
        });
        setElapsed((performance.now() - started) / 1000);
        setStreaming(false);
        abortRef.current = null;
      });
  }, [model, harness, canSend, refreshOptions]);

  const stop = useCallback(() => abortRef.current?.abort(), []);

  const composer = (
    <PromptInput
      value={draft}
      onValueChange={setDraft}
      onSubmit={({ text }) => send(text)}
      status={streaming ? "streaming" : "idle"}
      onStop={stop}
      className="rounded-2xl"
    >
      <PromptInputTextarea placeholder="输入问题，或从下方题库选题…" />
      <div className="pg-judge" role="status">
        <span>{checking ? "正在检测…" : !options ? "检测失败，请重试。"
          : options.unconfigured ? "尚未配置裁判模型，请在管理后台设置 Verify LM。"
          : !model ? "裁判模型暂不可用，请检查网关配置。"
          : !harness ? "未检测到可用的 Harness CLI。"
          : `裁判模型 · ${model}`}</span>
        <button type="button" aria-label="重新检测" title="重新检测" disabled={checking || streaming}
          onClick={() => refreshOptions(true)}><RefreshCwIcon aria-hidden="true" /></button>
      </div>
      <PromptInputToolbar>
        <PromptInputTools>
          <div id="pg-combo-options" role="group" aria-label="Harness CLI">
            {harnesses.map(name => (
              <button type="button" key={name} aria-pressed={name === harness} disabled={streaming}
                onClick={() => setSelected(name)}>{name}</button>
            ))}
          </div>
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
            disabled={!streaming && !canSend}
            labels={{ send: "发送", stop: "停止生成", submitting: "发送中" }}
          />
        </PromptInputActions>
      </PromptInputToolbar>
    </PromptInput>
  );

  return (
    <section className={`pg flex flex-col${turns.length ? " pg-conversation-active" : ""}`}>
      {/* Hero：与全站各页 header.hero 同规格（间距/字号），宽度 .wrap 1060px */}
      <header className="hero pg-hero">
        <div className="wrap">
          <div className="hero-badges">
            <span className="badge hl">Demo950 · 30 道选择题</span>
          </div>
          <h1>
            体验场：<span className="grad">Model × Harness × KB</span> 流式实测
          </h1>
          <p className="sub">
            使用管理后台配置的裁判模型，选择 Harness，输入问题或从题库选题，查看工具调用与回答。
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
            onSuggestion={q => canSend ? send(q) : setDraft(q)}
          >
            {!bank && <PublicDataStatus label="推荐题" failed={bankFailed} retry={refreshBank} />}
            {bank && picks.length > 0 && <div className="mt-5 flex justify-center">
              <button type="button" className="pg-refresh" onClick={refreshPicks} data-testid="pg-refresh">
                换一批推荐题
              </button>
            </div>}
          </EmptyState>
        </div>
      ) : (
        <>
          <Suspense fallback={<p className="wrap public-data-status" role="status">正在打开会话…</p>}>
            <PlaygroundConversation turns={turns} streaming={streaming} error={errText} retry={() => {
              const lastUser = [...turns].reverse().find((turn) => turn.role === "user");
              if (lastUser?.question) send(lastUser.question);
            }} />
          </Suspense>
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
