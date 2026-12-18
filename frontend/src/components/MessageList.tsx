import { type ReactElement, type RefObject, useCallback, useEffect, useRef } from "react";
import type { ToolOutcomeTarget } from "../lib/toolPresentation.ts";
import type { TimelineItem } from "../types/api.ts";
import { MessageRow } from "./MessageRow.tsx";
import { WelcomeCard } from "./WelcomeCard.tsx";

const NEAR_BOTTOM_PX = 96;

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
  const isNearBottomRef = useRef(true);

  const handleScroll = useCallback(() => {
    const el = containerRef.current;
    if (!el) return;
    isNearBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM_PX;
  }, [containerRef]);

  useEffect(() => {
    const el = containerRef.current;
    if (!el || scrollSignal.seq === 0) return;
    if (scrollSignal.force || isNearBottomRef.current) {
      if (typeof el.scrollTo === "function") {
        el.scrollTo({ top: el.scrollHeight, behavior: "instant" });
      } else {
        el.scrollTop = el.scrollHeight;
      }
      isNearBottomRef.current = true;
    }
  }, [containerRef, scrollSignal]);

  return (
    <section
      ref={containerRef}
      id="messages-container"
      className="messages-container"
      aria-busy={streaming}
      onScroll={handleScroll}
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
