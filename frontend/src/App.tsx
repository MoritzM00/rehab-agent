import { type ReactElement, useCallback, useRef, useState } from "react";
import { Composer } from "./components/Composer.tsx";
import { MessageList } from "./components/MessageList.tsx";
import { Topbar } from "./components/Topbar.tsx";
import { useChatApp } from "./hooks/useChatApp.ts";
import { useTheme } from "./hooks/useTheme.ts";

export function App(): ReactElement {
  const { theme, toggleTheme } = useTheme();
  const [composerValue, setComposerValue] = useState("");
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const messagesContainerRef = useRef<HTMLElement>(null);

  const focusComposer = useCallback(() => {
    inputRef.current?.focus();
  }, []);

  const chat = useChatApp(focusComposer);

  const handleSelectStarter = useCallback(
    (prompt: string) => {
      if (chat.streaming) return;
      setComposerValue(prompt);
      inputRef.current?.focus();
    },
    [chat.streaming],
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
        />

        <Composer
          inputRef={inputRef}
          value={composerValue}
          onChange={setComposerValue}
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
    </div>
  );
}
