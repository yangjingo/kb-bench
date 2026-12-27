import { Component, memo, useEffect, useRef, useState, type ReactNode } from "react";
import { Collapsible } from "@base-ui/react/collapsible";
import type { Part, Phase } from "@/hooks/use-playground-chat";
import { ChevronRightIcon } from "@/lib/chatcn-icons";
import { ToolCall } from "./tool-call";

class PartBoundary extends Component<{ type: string; children: ReactNode }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() {
    return this.state.failed
      ? <p data-slot="message-part-fallback">Unsupported part: {this.props.type}</p>
      : this.props.children;
  }
}

function Caret({ text }: { text: string }) {
  const [idle, setIdle] = useState(false);
  useEffect(() => {
    setIdle(false);
    const id = setTimeout(() => setIdle(true), 600);
    return () => clearTimeout(id);
  }, [text]);
  return <span aria-hidden="true" data-slot="streaming-caret" data-caret-state={idle ? "waiting" : "streaming"} />;
}

function StreamingText({ text, live }: { text: string; live: boolean }) {
  const [announcement, setAnnouncement] = useState("");
  const wasLive = useRef(live);
  useEffect(() => {
    // 只朗读完成的段落，避免每个 token 打断读屏。
    if (live || !wasLive.current) return;
    setAnnouncement(text.trim());
    const id = setTimeout(() => setAnnouncement(""), 6000);
    return () => clearTimeout(id);
  }, [live, text]);

  if (!live && !text) return null;
  return (
    <div data-slot="streaming-text" data-streaming={live ? "" : undefined} aria-busy={live || undefined}>
      {text}{live && <Caret text={text} />}
      <span aria-live="polite" aria-atomic="true" className="pg-sr">{announcement}</span>
    </div>
  );
}

function Reasoning({ text, live }: { text: string; live: boolean }) {
  const started = useRef(live ? performance.now() : null);
  const [seconds, setSeconds] = useState<number>();
  useEffect(() => {
    if (!live && started.current !== null) {
      setSeconds(Math.max(1, Math.round((performance.now() - started.current) / 1000)));
    }
  }, [live]);

  return (
    <Collapsible.Root data-slot="message-reasoning">
      <Collapsible.Trigger>
        {live ? <span data-slot="shimmer-text">Thinking</span>
          : <span>{seconds ? `Thought for ${seconds}\u00a0s` : "Thought"}</span>}
        <ChevronRightIcon aria-hidden="true" />
      </Collapsible.Trigger>
      <Collapsible.Panel className="pg-panel">
        <p>{text}{live && <Caret text={text} />}</p>
      </Collapsible.Panel>
    </Collapsible.Root>
  );
}

function ThinkingIndicator({ waiting }: { waiting: boolean }) {
  const [since, setSince] = useState(0);
  useEffect(() => {
    if (waiting === !!since) return;
    const delay = waiting ? 300 : Math.max(0, 400 - (performance.now() - since));
    const id = setTimeout(() => setSince(waiting ? performance.now() : 0), delay);
    return () => clearTimeout(id);
  }, [waiting, since]);
  return (
    <div role="status" data-slot="thinking-indicator" data-variant="label"
      data-visible={since ? "" : undefined} className={since ? undefined : "pg-sr"}>
      {!!since && <span data-slot="shimmer-text">思考中</span>}
    </div>
  );
}

const MessagePart = memo(function MessagePart({ part, phase }: { part: Part; phase: Phase }) {
  const live = phase === "streaming";
  if (part.type === "thinking") return <Reasoning text={part.text} live={live} />;
  if (part.type === "content") return <StreamingText text={part.text} live={live} />;
  return (
    <div data-slot="message-tool-group">
      {part.calls.map((call, i) => <ToolCall key={i} call={call} phase={phase} />)}
    </div>
  );
});

export function MessageParts({ parts, phase }: { parts: Part[]; phase: Phase }) {
  const last = parts.at(-1);
  const waiting = phase === "streaming" && last?.type === "tools" && last.calls.at(-1)?.output !== undefined;
  return (
    <div data-slot="message-parts">
      {parts.map((part, i) => (
        <PartBoundary key={i} type={part.type}>
          <MessagePart part={part} phase={part.type === "content" && part !== last ? "done" : phase} />
        </PartBoundary>
      ))}
      <ThinkingIndicator waiting={waiting} />
    </div>
  );
}
