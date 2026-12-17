import type { ReactElement } from "react";

interface IconProps {
  className?: string;
}

const baseProps = {
  viewBox: "0 0 24 24",
  fill: "none",
  stroke: "currentColor",
  strokeWidth: 2,
  strokeLinecap: "round" as const,
  strokeLinejoin: "round" as const,
};

export function BrandMark({ className }: IconProps): ReactElement {
  return (
    <img
      src={`${import.meta.env.BASE_URL}logo-mark.png`}
      alt=""
      aria-hidden="true"
      className={className}
      draggable={false}
    />
  );
}

export function ClipboardIcon({ className }: IconProps): ReactElement {
  return (
    <svg {...baseProps} aria-hidden="true" className={className}>
      <rect x="8" y="3" width="8" height="4" rx="1" />
      <path d="M16 5h2a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h2" />
      <path d="M9 12h6M9 16h4" />
    </svg>
  );
}

export function CheckinIcon({ className }: IconProps): ReactElement {
  return (
    <svg {...baseProps} aria-hidden="true" className={className}>
      <circle cx="12" cy="12" r="9" />
      <path d="M8 12.5l2.5 2.5L16 9.5" />
    </svg>
  );
}

export function PlanIcon({ className }: IconProps): ReactElement {
  return (
    <svg {...baseProps} aria-hidden="true" className={className}>
      <path d="M4 19V9M10 19V5M16 19v-7M22 19H2" />
    </svg>
  );
}

export function ShieldIcon({ className }: IconProps): ReactElement {
  return (
    <svg {...baseProps} aria-hidden="true" className={className}>
      <path d="M12 3l8 3v6c0 4.5-3.4 8.3-8 9-4.6-.7-8-4.5-8-9V6l8-3z" />
    </svg>
  );
}

export function CopyIcon({ className }: IconProps): ReactElement {
  return (
    <svg {...baseProps} aria-hidden="true" className={className}>
      <rect x="9" y="9" width="11" height="11" rx="2" />
      <path d="M5 15V6a2 2 0 0 1 2-2h9" />
    </svg>
  );
}

export function CheckIcon({ className }: IconProps): ReactElement {
  return (
    <svg {...baseProps} aria-hidden="true" className={className}>
      <path d="M5 12.5l4.5 4.5L19 7.5" />
    </svg>
  );
}

export function SunIcon({ className }: IconProps): ReactElement {
  return (
    <svg {...baseProps} aria-hidden="true" className={className}>
      <circle cx="12" cy="12" r="4" />
      <path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
    </svg>
  );
}

export function MoonIcon({ className }: IconProps): ReactElement {
  return (
    <svg {...baseProps} aria-hidden="true" className={className}>
      <path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z" />
    </svg>
  );
}

export function TerminalIcon({ className }: IconProps): ReactElement {
  return (
    <svg {...baseProps} aria-hidden="true" className={className}>
      <polyline points="4 17 10 11 4 5" />
      <line x1="12" y1="19" x2="20" y2="19" />
    </svg>
  );
}

export function ChevronDownIcon({ className }: IconProps): ReactElement {
  return (
    <svg {...baseProps} aria-hidden="true" className={className}>
      <path d="M6 9l6 6 6-6" />
    </svg>
  );
}

export function PlusIcon({ className }: IconProps): ReactElement {
  return (
    <svg {...baseProps} aria-hidden="true" strokeWidth={2.2} className={className}>
      <path d="M12 5v14M5 12h14" />
    </svg>
  );
}

export function RefreshIcon({ className }: IconProps): ReactElement {
  return (
    <svg {...baseProps} aria-hidden="true" className={className}>
      <path d="M21 12a9 9 0 1 1-2.64-6.36" />
      <path d="M21 3v6h-6" />
    </svg>
  );
}

export function LockIcon({ className }: IconProps): ReactElement {
  return (
    <svg {...baseProps} aria-hidden="true" className={className}>
      <rect x="4" y="11" width="16" height="10" rx="2" />
      <path d="M8 11V7a4 4 0 0 1 8 0v4" />
    </svg>
  );
}

export function StopIcon({ className }: IconProps): ReactElement {
  return (
    <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true" className={className}>
      <rect x="7" y="7" width="10" height="10" rx="2" />
    </svg>
  );
}

export function ArrowUpIcon({ className }: IconProps): ReactElement {
  return (
    <svg {...baseProps} aria-hidden="true" strokeWidth={2.2} className={className}>
      <path d="M12 19V5M5 12l7-7 7 7" />
    </svg>
  );
}

export function BookIcon({ className }: IconProps): ReactElement {
  return (
    <svg {...baseProps} aria-hidden="true" className={className}>
      <path d="M4 5a2 2 0 0 1 2-2h13v16H6a2 2 0 0 0-2 2V5z" />
      <path d="M4 19a2 2 0 0 1 2-2h13" />
      <path d="M9 7h6" />
    </svg>
  );
}

export function SearchIcon({ className }: IconProps): ReactElement {
  return (
    <svg {...baseProps} aria-hidden="true" className={className}>
      <circle cx="11" cy="11" r="7" />
      <path d="M20 20l-3.5-3.5" />
    </svg>
  );
}

export function ArrowLeftIcon({ className }: IconProps): ReactElement {
  return (
    <svg {...baseProps} aria-hidden="true" className={className}>
      <path d="M19 12H5M12 19l-7-7 7-7" />
    </svg>
  );
}

export function CloseIcon({ className }: IconProps): ReactElement {
  return (
    <svg {...baseProps} aria-hidden="true" className={className}>
      <path d="M6 6l12 12M18 6L6 18" />
    </svg>
  );
}

export function ExternalLinkIcon({ className }: IconProps): ReactElement {
  return (
    <svg {...baseProps} aria-hidden="true" className={className}>
      <path d="M14 4h6v6M20 4l-9 9" />
      <path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5" />
    </svg>
  );
}
