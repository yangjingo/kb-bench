import { lazy, Suspense, useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { api } from "../api/client";
import PublicDataStatus from "../components/PublicDataStatus";
import { useRequest } from "../hooks/use-request";
import "../styles/playground.css";
import type { BankItem, PlaygroundOptions } from "../types/dto";
import { RefreshCwIcon } from "@/lib/chatcn-icons";
import { PromptInput } from "@/components/ui/chatcn/prompt-input";
import { usePlaygroundChat, type Turn } from "../hooks/use-playground-chat";

const PlaygroundConversation = lazy(() => import("./PlaygroundConversation"));

export default function Playground() {
  const [draft, setDraft] = useState("");
  const [selected, setSelected] = useState("");
  const [options, setOptions] = useState<PlaygroundOptions | null>(null);
  const [checking, setChecking] = useState(true);
  const model = options?.model;
  const harnesses = options?.harnesses ?? [];
  const harness = harnesses.includes(selected) ? selected : harnesses[0];
  const canSend = !!model && !!harness && !checking;

  const probe = useRef(0);
  const refreshOptions = useCallback(async (force = false) => {
    const id = ++probe.current;
    setChecking(true);
    try {
      const result = await api.playgroundOptions(force);
      if (id === probe.current) setOptions(result);
    } catch {
      if (id === probe.current) setOptions(null);
    } finally {
      if (id === probe.current) setChecking(false);
    }
  }, []);

  useEffect(() => {
    const reload = () => { void refreshOptions(); };
    reload();
    window.addEventListener("focus", reload);
    return () => window.removeEventListener("focus", reload);
  }, [refreshOptions]);

  const chat = usePlaygroundChat(refreshOptions);
  const { turns, streaming } = chat;
  const last = turns.at(-1);
  function send(question: string) {
    if (!canSend || streaming || !question.trim()) return;
    setDraft("");
    void chat.send(question.trim(), model, harness);
  }
  // 用户开始输入时预取会话组件，使首次发送不再等待懒加载分片。
  const warmConversation = useCallback(() => {
    void import("./PlaygroundConversation");
  }, []);

  const composer = (
    <PromptInput value={draft} onValueChange={(value) => {
      setDraft(value);
      if (value) warmConversation();
    }} onSubmit={send} onStop={chat.stop}
      streaming={streaming} disabled={!canSend} status={
        <div className="pg-judge" role="status">
          <span>{checking ? "正在检测…" : !options ? "检测失败，请重试。"
            : options.unconfigured ? "尚未配置裁判模型，请在管理后台设置 Verify LM。"
            : !model ? "裁判模型暂不可用，请检查网关配置。"
            : !harness ? "未检测到可用的 Harness CLI。"
            : `裁判模型 · ${model}`}</span>
          <button type="button" aria-label="重新检测" title="重新检测" disabled={checking || streaming}
            onClick={() => refreshOptions(true)}><RefreshCwIcon aria-hidden="true" /></button>
        </div>
      }>
      <div id="pg-combo-options" role="group" aria-label="Harness CLI">
        {harnesses.map(name => (
          <button type="button" key={name} aria-pressed={name === harness} disabled={streaming}
            onClick={() => setSelected(name)}>{name}</button>
        ))}
      </div>
      {last && <Stats turn={last} />}
    </PromptInput>
  );

  return (
    <section className={turns.length ? "pg pg-conversation-active" : "pg"}>
      <header className="hero pg-hero">
        <div className="wrap">
          <div className="hero-badges">
            <span className="badge hl">Demo950 · 30 道选择题</span>
          </div>
          <h1>
            体验场：<span className="grad">Model × Harness</span> 流式实测
          </h1>
          <p className="sub">
            使用管理后台配置的裁判模型，选择 Harness，输入问题或从题库选题，查看工具调用与回答。体验结果不计入正式成绩。
          </p>
        </div>
      </header>

      {!last ? (
        <div data-slot="empty-state" data-align="center">
          <h2>输入问题，或从题库选题开始</h2>
          {composer}
          <Recommendations onPick={q => canSend ? send(q) : setDraft(q)} />
        </div>
      ) : (
        <>
          <Suspense fallback={<p className="wrap public-data-status" role="status">正在打开会话…</p>}>
            <PlaygroundConversation turns={turns} error={chat.error} retry={() => send(last.question)} />
          </Suspense>
          <div className="pg-composer">{composer}</div>
        </>
      )}
    </section>
  );
}

function Stats({ turn }: { turn: Turn }) {
  const stats = useSyncExternalStore(turn.subscribe, () => turn.read().stats);
  if (!stats) return null;
  const { usage, elapsed } = stats;
  return (
    <div className="pg-stats" data-testid="pg-stats">
      {usage?.total_tokens != null && <span>上下文 {usage.total_tokens.toLocaleString()} tok</span>}
      {usage?.prompt_tokens != null && <span>输入 {usage.prompt_tokens.toLocaleString()}</span>}
      {usage?.completion_tokens != null && <span>输出 {usage.completion_tokens.toLocaleString()}</span>}
      {elapsed != null && <span>耗时 {elapsed.toFixed(1)} s</span>}
    </div>
  );
}

function Recommendations({ onPick }: { onPick: (question: string) => void }) {
  const { data, failed, refresh } = useRequest(api.bank);
  const [picks, setPicks] = useState<BankItem[]>([]);
  useEffect(() => {
    if (data) setPicks(sample(data.items));
  }, [data]);

  if (!data) return <PublicDataStatus label="推荐题" failed={failed} retry={refresh} />;
  if (!picks.length) return null;
  return (
    <>
      <div data-slot="suggestions" data-variant="chips">
        <div role="group" aria-label="Suggestions">
          {picks.map((p, i) => (
            <button key={i} type="button" data-slot="suggestion" onClick={() => onPick(p.q)}>{p.q}</button>
          ))}
        </div>
      </div>
      <button type="button" className="pg-refresh" onClick={() => setPicks(sample(data.items))} data-testid="pg-refresh">
        换一批推荐题
      </button>
    </>
  );
}

function sample(items: BankItem[]) {
  const copy = [...items];
  // 只需随机抽出三道题，不必打乱完整题库。
  const start = Math.max(0, copy.length - 3);
  for (let i = copy.length - 1; i > 0 && i >= start; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [copy[i], copy[j]] = [copy[j], copy[i]];
  }
  return copy.slice(start);
}
