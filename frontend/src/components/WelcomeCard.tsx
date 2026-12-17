import type { ReactElement } from "react";
import { BrandMark, CheckinIcon, ClipboardIcon, PlanIcon, ShieldIcon } from "./Icons.tsx";

interface StarterPrompt {
  icon: "clipboard" | "checkin" | "plan";
  title: string;
  prompt: string;
}

export const STARTER_PROMPTS: readonly StarterPrompt[] = [
  {
    icon: "clipboard",
    title: "Review my context",
    prompt: "Review my saved rehab context, precautions, and current plan.",
  },
  {
    icon: "checkin",
    title: "Log a check-in",
    prompt: "I want to log a workout check-in with my pain levels today.",
  },
  {
    icon: "plan",
    title: "Build a plan",
    prompt:
      "Help me build an evidence-based 2-pillar rehab plan for my doctor-diagnosed condition.",
  },
];

function renderStarterIcon(kind: StarterPrompt["icon"]): ReactElement {
  switch (kind) {
    case "clipboard":
      return <ClipboardIcon />;
    case "checkin":
      return <CheckinIcon />;
    case "plan":
      return <PlanIcon />;
  }
}

interface WelcomeCardProps {
  onSelectStarter: (prompt: string) => void;
}

export function WelcomeCard({ onSelectStarter }: WelcomeCardProps): ReactElement {
  return (
    <div className="welcome-card">
      <div className="welcome-mark">
        <BrandMark />
      </div>
      <h2>How’s your recovery going?</h2>
      <p>
        Track doctor-diagnosed conditions, review evidence-backed rehab plans, and log check-ins.
        Everything stays on this machine and syncs live with the CLI.
      </p>
      <div className="disclaimer-pill">
        <ShieldIcon />
        <span>
          Non-diagnostic educational support · Always follow your clinician&apos;s precautions
        </span>
      </div>
      <div className="starter-grid">
        {STARTER_PROMPTS.map((starter) => (
          <button
            key={starter.title}
            type="button"
            className="starter-btn"
            onClick={() => onSelectStarter(starter.prompt)}
          >
            <span className="starter-icon">{renderStarterIcon(starter.icon)}</span>
            <span className="starter-title">{starter.title}</span>
            <span>{starter.prompt}</span>
          </button>
        ))}
      </div>
    </div>
  );
}
