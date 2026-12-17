import { type ReactElement, type RefObject, useEffect } from "react";
import type { ToolOutcomeTarget } from "../lib/toolPresentation.ts";
import type { TimelineItem } from "../types/api.ts";
import { MessageRow } from "./MessageRow.tsx";
import { WelcomeCard } from "./WelcomeCard.tsx";

interface MessageListProps {
  containerRef: RefObject<HTMLElement | null>;
  items: readonly TimelineItem[];
  streaming: boolean;
  scrollSignal: { seq: number; force: boolean };
  onSelectStarter: (prompt: string) => void;
  onOpenKnowledge?: (target: ToolOutcomeTarget) => void;
}

export function MessageList({
  containerRef,
  items,
  streaming,
  scrollSignal,
  onSelectStarter,
  onOpenKnowledge,
}: MessageListProps): ReactElement {
  useEffect(() => {
    const el = containerRef.current;
    if (!el || scrollSignal.seq === 0) return;
    const isNearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 96;
    if (scrollSignal.force || isNearBottom) {
      el.scrollTop = el.scrollHeight;
    }
  }, [containerRef, scrollSignal]);

  return (
    <section
      ref={containerRef}
      id="messages-container"
      className="messages-container"
      aria-busy={streaming}
    >
      <div id="messages-inner" className="messages-inner">
        {items.length === 0 ? (
          <WelcomeCard onSelectStarter={onSelectStarter} />
        ) : (
          items.map((item) => (
            <MessageRow key={item.id} item={item} onOpenKnowledge={onOpenKnowledge} />
          ))
        )}
      </div>
    </section>
  );
}
