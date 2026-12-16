import { memo, useEffect, useMemo, useRef, useState } from "react";
import { Collapsible } from "@base-ui/react/collapsible";
import type { Phase, ToolCall as Call } from "@/hooks/use-playground-chat";
import {
  CheckIcon, ChevronDownIcon, CircleStopIcon, CopyIcon, FileTextIcon, GlobeIcon,
  PencilIcon, PlugIcon, SquareTerminalIcon, ToolIcon, WebSearchIcon,
} from "@/lib/chatcn-icons";

function iconFor(name: string) {
  const n = name.toLowerCase();
  if (/search|query|lookup/.test(n) && /web|internet|google|bing/.test(n)) return <WebSearchIcon />;
  if (/fetch|browse|url|http/.test(n)) return <GlobeIcon />;
  if (/bash|shell|command|terminal|exec|run/.test(n)) return <SquareTerminalIcon />;
  if (/edit|write|patch|replace|create/.test(n)) return <PencilIcon />;
  if (/read|open|view|cat|file/.test(n)) return <FileTextIcon />;
  if (/search|grep|glob|find/.test(n)) return <WebSearchIcon />;
  if (/mcp|connector|plugin/.test(n)) return <PlugIcon />;
  return <ToolIcon />;
}

function detailFrom(input: unknown) {
  if (!input || typeof input !== "object") return;
  for (const key of ["path", "file", "filePath", "query", "command", "cmd", "url", "pattern", "name"]) {
    const value = (input as Record<string, unknown>)[key];
    if (typeof value === "string" && value) return value;
  }
}

function duration(ms: number, running: boolean) {
  if (ms < 1000) return running ? "Running" : `${Math.max(1, Math.round(ms))}\u00a0ms`;
  if (!running && ms < 10000) return `${(ms / 1000).toFixed(1)}\u00a0s`;
  const seconds = running ? Math.floor(ms / 1000) : Math.round(ms / 1000);
  if (ms < 60000) return `${seconds}\u00a0s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}\u00a0m ${seconds % 60}\u00a0s`;
  const hours = Math.floor(seconds / 3600);
  if (hours < 24) return `${hours}\u00a0h ${Math.floor(seconds / 60) % 60}\u00a0m`;
  return `${Math.floor(hours / 24)}\u00a0d ${hours % 24}\u00a0h`;
}

function Timer({ running }: { running: boolean }) {
  const started = useRef(running ? performance.now() : null);
  const [ms, setMs] = useState(0);
  useEffect(() => {
    const start = started.current;
    if (start === null) return;
    const update = () => setMs(performance.now() - start);
    if (!running) return update();
    const id = setInterval(update, 1000);
    return () => clearInterval(id);
  }, [running]);
  return (
    <span aria-live="polite">
      {started.current === null ? "Done" : duration(ms, running)}
    </span>
  );
}

function Spinner() {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true" data-slot="spinner">
      <circle cx="8" cy="8" r="6.25" strokeOpacity="0.2" />
      <path d="M8 1.75A6.25 6.25 0 0 1 14.25 8" strokeLinecap="round" />
    </svg>
  );
}

// 只处理 JSON.stringify 生成的 JSON。复制和展示共用同一份文本，所有值由 React 转义。
function highlight(json: string) {
  return json.split(/("(?:\\.|[^"\\])*":?|true|false|-?\d+(?:\.\d+)?(?:e[+-]?\d+)?)/g).map((token, i) => {
    if (i % 2 === 0) return token;
    const type = token.endsWith(":") ? "key" : token.startsWith('"') ? "string" : "number";
    return <span key={i} data-json={type}>{token}</span>;
  });
}

function CopyButton({ label, text }: { label: string; text: string }) {
  const [copies, setCopies] = useState(0);
  useEffect(() => {
    if (!copies) return;
    const id = setTimeout(() => setCopies(0), 1500);
    return () => clearTimeout(id);
  }, [copies]);

  function copy() {
    navigator.clipboard?.writeText(text).then(() => setCopies(n => n + 1)).catch(() => {});
  }

  return (
    <button type="button" data-slot="button" data-variant="ghost" onClick={copy}
      aria-label={copies ? "Copied" : `Copy ${label.toLowerCase()}`}>
      {copies ? <CheckIcon /> : <CopyIcon />}
      <span aria-live="polite" className="pg-sr">{copies ? "Copied" : ""}</span>
    </button>
  );
}

const CodeSection = memo(function CodeSection({ label, value }: { label: string; value: unknown }) {
  const pre = useRef<HTMLPreElement>(null);
  const raw = typeof value === "string";
  const text = useMemo(() => raw ? value : JSON.stringify(value, null, 2), [raw, value]);
  useEffect(() => {
    const el = pre.current!;
    const observer = new ResizeObserver(() => {
      if (el.scrollHeight > el.clientHeight || el.scrollWidth > el.clientWidth) el.tabIndex = 0;
      else el.removeAttribute("tabindex");
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [text]);

  return (
    <section data-slot="tool-call-section">
      <div><h4>{label}</h4><CopyButton label={label} text={text} /></div>
      <pre data-slot="tool-call-code" ref={pre}>
        <code data-json={raw ? undefined : "root"}>{raw ? text : highlight(text)}</code>
      </pre>
    </section>
  );
});

export const ToolCall = memo(function ToolCall({ call, phase }: { call: Call; phase: Phase }) {
  const { name, input, output } = call;
  const state = output !== undefined ? "output-available"
    : phase === "streaming" ? "input-available" : phase === "stopped" ? "cancelled" : "no-output";
  const running = state === "input-available";
  const words = name.replace(/^tool-/, "").replace(/[_-]+/g, " ").trim();
  const detail = detailFrom(input);
  return (
    <Collapsible.Root data-slot="tool-call" data-tool-state={state} data-variant="inline">
      <Collapsible.Trigger>
        <span data-slot="tool-call-status">
          {running ? <Spinner /> : state === "cancelled" ? <CircleStopIcon /> : iconFor(name)}
        </span>
        <span className="pg-tool-name">
          <span>{words.charAt(0).toUpperCase() + words.slice(1)}</span>
          {detail && <span>{detail}</span>}
        </span>
        {state === "cancelled" || state === "no-output"
          ? <span aria-live="polite">{state === "cancelled" ? "已停止" : "未返回结果"}</span>
          : <Timer running={running} />}
        <ChevronDownIcon aria-hidden="true" />
      </Collapsible.Trigger>
      <Collapsible.Panel className="pg-panel">
        <div className="pg-tool-body">
          {input != null && <CodeSection label="Input" value={input} />}
          {output !== undefined && <CodeSection label="Output" value={output} />}
        </div>
      </Collapsible.Panel>
    </Collapsible.Root>
  );
});
