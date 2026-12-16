import { type ReactElement, useEffect, useRef } from "react";
import type { SlashMatch } from "../lib/slash.ts";

interface SlashMenuProps {
  matches: readonly SlashMatch[];
  selectedIndex: number;
  visible: boolean;
  onSelect: (item: SlashMatch) => void;
}

export function SlashMenu({
  matches,
  selectedIndex,
  visible,
  onSelect,
}: SlashMenuProps): ReactElement {
  const activeBtnRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    const activeItem = matches[selectedIndex];
    if (
      visible &&
      activeItem &&
      activeBtnRef.current &&
      typeof activeBtnRef.current.scrollIntoView === "function"
    ) {
      activeBtnRef.current.scrollIntoView({ block: "nearest" });
    }
  }, [visible, selectedIndex, matches]);

  return (
    <div
      id="slash-menu"
      className="slash-menu"
      role="listbox"
      aria-label="Slash commands"
      hidden={!visible || matches.length === 0}
    >
      {visible
        ? matches.map((item, idx) => {
            const isActive = idx === selectedIndex;
            return (
              <button
                key={item.insertText}
                ref={isActive ? activeBtnRef : null}
                type="button"
                id={`slash-option-${idx}`}
                className={`slash-item${isActive ? " active" : ""}`}
                role="option"
                aria-selected={isActive}
                onMouseDown={(e) => {
                  // Prevent textarea blur before selection executes.
                  e.preventDefault();
                }}
                onClick={() => onSelect(item)}
              >
                <span className="slash-item-left">
                  <span className="slash-cmd">{item.label}</span>
                  {item.argHint ? <span className="slash-args">{item.argHint}</span> : null}
                </span>
                <span className="slash-desc">{item.description}</span>
              </button>
            );
          })
        : null}
    </div>
  );
}
