import { memo } from "react";
import { Conversation, ConversationContent } from "@/components/ui/chatcn/conversation";
import { Message, MessageContent } from "@/components/ui/chatcn/message";
import { MessageError } from "@/components/ui/chatcn/message-error";
import { MessageParts } from "@/components/ui/chatcn/message-parts";
import { ScrollToBottom } from "@/components/ui/chatcn/scroll-to-bottom";
import { StreamingText } from "@/components/ui/chatcn/streaming-text";
import type { ChatcnMessage } from "@/lib/chatcn-types";

export interface Turn {
  id: string;
  role: "user" | "assistant";
  question?: string;
  answer?: ChatcnMessage;
  note?: string;
}

const ConversationTurn = memo(function ConversationTurn({ turn, streaming }: { turn: Turn; streaming: boolean }) {
  return (
    <Message from={turn.role} state={streaming ? "streaming" : "done"}>
      <MessageContent>
        {turn.question}
        {turn.note && <div className="pg-note" role="status">{turn.note}</div>}
        {!!turn.answer?.parts.length && (
          <MessageParts message={turn.answer} streaming={streaming} thinkingLabel="思考中"
            renderText={(text, context) => (
              <StreamingText text={text} streaming={context.streaming} caret={context.streaming} />
            )} />
        )}
      </MessageContent>
    </Message>
  );
});

export default function PlaygroundConversation({ turns, streaming, error, retry }: {
  turns: Turn[];
  streaming: boolean;
  error: string;
  retry: () => void;
}) {
  return (
    <Conversation className="min-h-0 flex-1">
      <ConversationContent className="mx-auto w-full max-w-[820px] px-5 py-6">
        {turns.map((turn, index) => (
          <ConversationTurn key={turn.id} turn={turn} streaming={streaming && index === turns.length - 1} />
        ))}
        {error && <MessageError title="请求失败" description={error} onRetry={retry} />}
      </ConversationContent>
      <ScrollToBottom />
    </Conversation>
  );
}
