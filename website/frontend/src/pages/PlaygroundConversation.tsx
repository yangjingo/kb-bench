import { memo, useSyncExternalStore } from "react";
import { Conversation } from "@/components/ui/chatcn/conversation";
import { MessageParts } from "@/components/ui/chatcn/message-parts";
import type { Turn } from "@/hooks/use-playground-chat";
import { CircleAlertIcon, RotateCcwIcon } from "@/lib/chatcn-icons";

const ConversationTurn = memo(function ConversationTurn({ turn }: { turn: Turn }) {
  const { note, parts, phase } = useSyncExternalStore(turn.subscribe, turn.read);
  const streaming = phase === "streaming";
  return (
    <>
      <div data-slot="message" data-role="user" data-layout="bubble" data-message-state="done">
        <div data-slot="message-content">{turn.question}</div>
      </div>
      <div data-slot="message" data-role="assistant" data-layout="flat"
        data-message-state={streaming ? "streaming" : "done"} aria-busy={streaming || undefined}>
        <div data-slot="message-content">
          {note && <div className="pg-note" role="status">{note}</div>}
          {!!parts.length && <MessageParts parts={parts} phase={phase} />}
        </div>
      </div>
    </>
  );
});

export default function PlaygroundConversation({ turns, error, retry }: {
  turns: Turn[];
  error: string;
  retry: () => void;
}) {
  return (
    <Conversation>
      {turns.map((turn, index) => <ConversationTurn key={index} turn={turn} />)}
      {error && (
        <div role="alert" data-slot="message-error" data-kind="generic">
          <CircleAlertIcon aria-hidden="true" />
          <div><p>请求失败</p><p>{error}</p></div>
          <button type="button" data-slot="button" data-variant="outline" onClick={retry}>
            <RotateCcwIcon aria-hidden="true" />Retry
          </button>
        </div>
      )}
    </Conversation>
  );
}
