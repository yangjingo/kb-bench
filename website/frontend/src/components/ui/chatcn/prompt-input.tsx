import { useEffect, useLayoutEffect, useRef, type KeyboardEvent, type ReactNode } from "react";
import { ArrowUpIcon } from "@/lib/chatcn-icons";

interface PromptProps {
  value: string;
  onValueChange: (value: string) => void;
  onSubmit: (question: string) => void;
  streaming: boolean;
  disabled: boolean;
  onStop: () => void;
  status: ReactNode;
  children: ReactNode;
}

function showEdges(box: HTMLTextAreaElement) {
  box.toggleAttribute("data-fade-top", box.scrollTop > 1);
  box.toggleAttribute("data-fade-bottom", box.scrollTop + box.clientHeight < box.scrollHeight - 1);
}

function resize(box: HTMLTextAreaElement) {
  if (!CSS.supports("field-sizing", "content")) {
    const top = box.scrollTop;
    box.style.height = "auto";
    box.style.height = `${box.scrollHeight + box.offsetHeight - box.clientHeight}px`;
    box.scrollTop = top;
  }
  showEdges(box);
}

export function PromptInput({ value, onValueChange, onSubmit, streaming, disabled, onStop, status, children }: PromptProps) {
  const ref = useRef<HTMLTextAreaElement>(null);
  const composing = useRef(false);
  const compositionEnd = useRef<number>();
  const empty = !streaming && !value.trim();
  const state = streaming ? "streaming" : "idle";

  useLayoutEffect(() => { resize(ref.current!); }, [value]);
  useEffect(() => {
    const box = ref.current!;
    let width = box.offsetWidth;
    const observer = new ResizeObserver(() => {
      if (box.offsetWidth !== width) {
        width = box.offsetWidth;
        resize(box);
      } else {
        showEdges(box);
      }
    });
    observer.observe(box);
    return () => {
      observer.disconnect();
      clearTimeout(compositionEnd.current);
    };
  }, []);

  function submit() {
    if (!streaming && !disabled && !empty && !composing.current) onSubmit(value);
  }

  function onKeyDown(e: KeyboardEvent<HTMLFormElement>) {
    if (composing.current || e.nativeEvent.isComposing || e.keyCode === 229) return;
    if (e.key === "Escape" && streaming) {
      e.preventDefault();
      onStop();
    }
    if (e.target !== ref.current || e.key !== "Enter" || e.shiftKey || e.altKey) return;
    if (!e.metaKey && !e.ctrlKey && matchMedia("(pointer: coarse)").matches) return;
    e.preventDefault();
    submit();
  }

  return (
    <form data-slot="prompt-input" data-variant="default" data-prompt-state={state}
      onSubmit={e => { e.preventDefault(); submit(); }}
      onKeyDown={onKeyDown}
      onPointerDown={e => {
        if (e.button === 0 && !(e.target as Element).closest("button,textarea,a")) {
          e.preventDefault();
          ref.current?.focus();
        }
      }}>
      <textarea ref={ref} data-slot="prompt-input-textarea" rows={1} name="message" aria-label="Message"
        autoComplete="off" placeholder="输入问题，或从下方题库选题…" value={value}
        onChange={e => onValueChange(e.target.value)} onScroll={e => showEdges(e.currentTarget)}
        onCompositionStart={() => {
          clearTimeout(compositionEnd.current);
          composing.current = true;
        }}
        onCompositionEnd={() => {
          // Safari 可能先结束组词，再分发用于确认候选词的 Enter。
          compositionEnd.current = window.setTimeout(() => { composing.current = false; }, 0);
        }} />
      {status}
      <div data-slot="prompt-input-toolbar">
        <div data-slot="prompt-input-tools">{children}</div>
        <div data-slot="prompt-input-actions">
          <button data-slot="send-button" data-send-state={state} data-empty={empty ? "" : undefined}
            type={streaming ? "button" : "submit"} disabled={!streaming && disabled}
            aria-disabled={empty || undefined} aria-label={streaming ? "停止生成" : "发送"}
            aria-keyshortcuts={streaming ? "Escape" : "Enter"}
            onClick={streaming ? e => { e.preventDefault(); onStop(); } : undefined}>
            {streaming ? <span aria-hidden="true" /> : <ArrowUpIcon aria-hidden="true" strokeWidth={2} />}
          </button>
        </div>
      </div>
      <span aria-live="polite" className="pg-sr">{streaming && "Generating. Press Escape to stop."}</span>
    </form>
  );
}
