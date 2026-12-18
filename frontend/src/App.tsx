import { type ReactElement, useCallback, useEffect, useRef, useState } from "react";
import { Composer } from "./components/Composer.tsx";
import { KnowledgePanel } from "./components/knowledge/KnowledgePanel.tsx";
import { MessageList } from "./components/MessageList.tsx";
import { Topbar } from "./components/Topbar.tsx";
import { useChatApp } from "./hooks/useChatApp.ts";
import { useKnowledgePanel } from "./hooks/useKnowledgePanel.ts";
import { useRehabPanel } from "./hooks/useRehabPanel.ts";
import { useTheme } from "./hooks/useTheme.ts";
import type { ToolOutcomeTarget } from "./lib/toolPresentation.ts";

export function App(): ReactElement {
  const { theme, toggleTheme } = useTheme();
  const [composerValue, setComposerValue] = useState("");
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const messagesContainerRef = useRef<HTMLElement>(null);
  const knowledgeSearchRef = useRef<HTMLInputElement>(null);

  const focusComposer = useCallback(() => {
    inputRef.current?.focus();
  }, []);

  const chat = useChatApp(focusComposer);
  const knowledge = useKnowledgePanel();
  const rehab = useRehabPanel(knowledge.open && knowledge.activeTab === "rehab");

  // Refresh docked side panel data when a streamed agent turn finishes (may have saved plans/check-ins/KBs).
  const prevStreamingRef = useRef(false);
  useEffect(() => {
    const finishedTurn = prevStreamingRef.current && !chat.streaming;
    prevStreamingRef.current = chat.streaming;
    if (finishedTurn && knowledge.open) {
      knowledge.refresh();
      rehab.refresh();
    }
  }, [chat.streaming, knowledge.open, knowledge.refresh, rehab.refresh]);

  // Cmd/Ctrl+K opens the knowledge tab directly and focuses its search bar.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        knowledge.setOpen(true);
        knowledge.setActiveTab("knowledge");
        knowledge.select(null);
        requestAnimationFrame(() => {
          knowledgeSearchRef.current?.focus();
          knowledgeSearchRef.current?.select();
        });
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [knowledge.setOpen, knowledge.setActiveTab, knowledge.select]);

  const handleSelectStarter = useCallback(
    (prompt: string) => {
      if (chat.streaming) return;
      setComposerValue(prompt);
      inputRef.current?.focus();
    },
    [chat.streaming],
  );

  const handleOpenKnowledge = useCallback(
    (target: ToolOutcomeTarget) => {
      knowledge.setOpen(true);
      if (target.kind === "rehab") {
        knowledge.setActiveTab("rehab");
        knowledge.select(null);
        if (target.conditionId !== undefined) {
          rehab.selectCondition(target.conditionId);
        }
        rehab.refresh();
        return;
      }
      knowledge.setActiveTab("knowledge");
      knowledge.select(target);
    },
    [
      knowledge.setOpen,
      knowledge.setActiveTab,
      knowledge.select,
      rehab.selectCondition,
      rehab.refresh,
    ],
  );

  const activeMessageCount = chat.items.filter((item) => item.kind !== "command").length;

  return (
    <div className="app-shell">
      <main className="chat-main">
        <Topbar
          sessionId={chat.sessionId}
          sessions={chat.sessions}
          activeMessageCount={activeMessageCount}
          modelId={chat.modelId}
          usage={chat.usage}
          streaming={chat.streaming}
          theme={theme}
          knowledgeOpen={knowledge.open}
          onToggleKnowledge={knowledge.toggleOpen}
          onToggleTheme={toggleTheme}
          onSelectSession={(id) => {
            void chat.selectSession(id);
          }}
          onCreateSession={async (name) => {
            await chat.createNewSession(name);
          }}
          onRefreshSessions={chat.refreshSessions}
        />

        <div
          id="status-banner"
          className={`status-banner${chat.banner?.isError ? " error" : ""}`}
          role="alert"
          hidden={!chat.banner}
        >
          {chat.banner?.message ?? ""}
        </div>

        <MessageList
          containerRef={messagesContainerRef}
          items={chat.items}
          streaming={chat.streaming}
          scrollSignal={chat.scrollSignal}
          onSelectStarter={handleSelectStarter}
          onOpenKnowledge={handleOpenKnowledge}
        />

        <Composer
          inputRef={inputRef}
          value={composerValue}
          onChange={setComposerValue}
          ready={chat.sessionId !== null}
          streaming={chat.streaming}
          commandRunning={chat.commandRunning}
          commands={chat.commands}
          kbSlugs={chat.kbSlugs}
          exerciseSlugs={chat.exerciseSlugs}
          sessions={chat.sessions}
          onSubmitText={chat.submitInput}
          onStop={chat.stopStreaming}
        />
      </main>

      <KnowledgePanel
        panel={knowledge}
        rehab={rehab}
        searchInputRef={knowledgeSearchRef}
        onPrefillPrompt={handleSelectStarter}
      />
    </div>
  );
}
