import type { ReactNode } from "react";
import { useChatcnStickToBottom } from "@/hooks/use-chatcn-stick-to-bottom";
import { ArrowDownIcon } from "@/lib/chatcn-icons";

export function Conversation({ children }: { children: ReactNode }) {
  const { scrollRef, contentRef, spacerRef, isAtBottom, isFar, unread, scrollToBottom } = useChatcnStickToBottom();
  const visible = isFar || (!isAtBottom && unread > 0);
  const label = unread ? `${unread} new ${unread === 1 ? "message" : "messages"}, scroll to latest` : "Scroll to latest";

  return (
    <div data-slot="conversation" data-at-bottom={isAtBottom ? "" : undefined}>
      <div ref={scrollRef} data-slot="conversation-viewport" role="log" aria-label="Conversation"
        aria-live="off" tabIndex={0}>
        <div ref={contentRef} data-slot="conversation-content">{children}</div>
        <div ref={spacerRef} data-slot="conversation-spacer" aria-hidden="true" />
      </div>
      <button type="button" data-slot="scroll-to-bottom" data-visible={visible ? "" : undefined}
        aria-label={label} aria-hidden={!visible || undefined} tabIndex={visible ? 0 : -1}
        onClick={scrollToBottom}>
        <ArrowDownIcon aria-hidden="true" />
        <span aria-hidden="true" data-slot="scroll-to-bottom-count" data-open={unread ? "" : undefined}>
          <span>{unread > 99 ? "99+" : unread} new</span>
        </span>
      </button>
    </div>
  );
}
