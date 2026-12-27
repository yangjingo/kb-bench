import { useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import type { ChatEvent, ChatToolCall, Usage } from "../types/dto";

export type ToolCall = { name: string; input: unknown; output?: string };
export type Part =
  | { type: "thinking"; text: string }
  | { type: "content"; text: string }
  | { type: "tools"; calls: ToolCall[] };
export type Phase = "streaming" | "done" | "stopped";
type Stats = { usage?: Usage; elapsed?: number };
type Answer = { note: string; parts: Part[]; phase: Phase; stats?: Stats };

// 每轮回答独立订阅。会话懒加载期间到达的内容也能从第一份快照读到。
function createTurn(question: string) {
  let answer: Answer = { note: "", parts: [], phase: "streaming" };
  const listeners = new Set<() => void>();
  return {
    question,
    read: () => answer,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    update(next: Answer) {
      answer = next;
      listeners.forEach(listener => listener());
    },
  };
}

export type Turn = ReturnType<typeof createTurn>;

function parseCall({ function: fn }: ChatToolCall): ToolCall {
  const name = fn?.name ?? "tool";
  const raw = fn?.arguments ?? "{}";
  try {
    return { name, input: JSON.parse(raw) };
  } catch {
    return { name, input: raw };
  }
}

// SSE 没有调用 ID，沿用原有的回填顺序。只替换有变动的分组和调用。
function finishCall(parts: Part[], result: string) {
  for (let i = parts.length - 1; i >= 0; i--) {
    const group = parts[i];
    if (group.type !== "tools") continue;
    const calls = group.calls;
    for (let j = calls.length - 1; j >= 0; j--) {
      if (calls[j].output !== undefined) continue;
      const updated = calls.slice();
      updated[j] = { ...calls[j], output: result };
      parts[i] = { type: "tools", calls: updated };
      return;
    }
  }
}

export function usePlaygroundChat(refreshOptions: () => void) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [error, setError] = useState("");
  const [streaming, setStreaming] = useState(false);
  const active = useRef<AbortController | null>(null);

  useEffect(() => () => {
    const request = active.current;
    active.current = null;
    request?.abort();
  }, []);

  async function send(question: string, model: string, harness: string) {
    if (active.current) return;
    const controller = new AbortController();
    active.current = controller;
    const started = performance.now();
    setError("");
    setStreaming(true);
    const turn = createTurn(question);
    setTurns(history => [...history, turn]);

    // parts 为本次请求私有，交给 React 的快照及其子项不再修改。
    const parts: Part[] = [];
    let note = "";
    let stats: Stats | undefined;
    let frame = 0;
    function publish(phase: Phase = "streaming") {
      if (frame) cancelAnimationFrame(frame);
      frame = 0;
      if (active.current !== controller) return;
      if (phase !== "streaming") {
        active.current = null;
        stats = { ...stats, elapsed: (performance.now() - started) / 1000 };
        setStreaming(false);
      }
      turn.update({ note, parts: parts.slice(), phase, stats });
    }
    controller.signal.addEventListener("abort", () => publish("stopped"));

    function receive(event: ChatEvent) {
      if (active.current !== controller) return;
      const last = parts.at(-1);
      switch (event.type) {
        case "content":
        case "thinking":
          if (last?.type === event.type) {
            // 首段立即显示，后续连续文本每帧只提交一次。
            parts[parts.length - 1] = { ...last, text: last.text + (event.text ?? "") };
            frame ||= requestAnimationFrame(() => publish());
            return;
          }
          parts.push({ type: event.type, text: event.text ?? "" });
          break;
        case "tool_calls": {
          const calls = event.tool_calls?.map(parseCall);
          if (!calls?.length) return;
          if (last?.type === "tools") {
            parts[parts.length - 1] = { type: "tools", calls: [...last.calls, ...calls] };
          } else {
            parts.push({ type: "tools", calls });
          }
          break;
        }
        case "tool_result":
          finishCall(parts, event.result ?? "");
          break;
        case "note":
          note = event.text ?? "";
          break;
        case "usage":
          // Pi 可能每个片段都带累计用量，和正文一起更新。
          stats = event.usage ? { usage: event.usage } : undefined;
          frame ||= requestAnimationFrame(() => publish());
          return;
        case "error":
          setError(event.text ?? "未知错误");
          break;
        case "done":
          publish("done");
          return;
      }
      publish();
    }

    try {
      await api.chatStream({ question, model, harness }, receive, controller.signal);
    } catch (e) {
      if (active.current === controller) {
        setError(String(e));
        refreshOptions();
      }
    } finally {
      publish("done");
    }
  }

  return { turns, error, streaming, send, stop: () => active.current?.abort() };
}
