import {
  type KeyboardEvent,
  type PointerEvent,
  type RefObject,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";

export const MIN_PANEL_WIDTH = 300;
export const MAX_PANEL_WIDTH = 960;
export const MIN_CHAT_WIDTH = 360;
const KEYBOARD_STEP = 24;
const KEYBOARD_STEP_LARGE = 64;

export function getMaxPanelWidth(viewportWidth: number): number {
  if (!Number.isFinite(viewportWidth) || viewportWidth <= 0) {
    return MAX_PANEL_WIDTH;
  }
  return Math.max(
    MIN_PANEL_WIDTH,
    Math.min(MAX_PANEL_WIDTH, Math.floor(viewportWidth - MIN_CHAT_WIDTH)),
  );
}

export function clampPanelWidth(width: number, viewportWidth: number): number {
  const maxWidth = getMaxPanelWidth(viewportWidth);
  return Math.min(maxWidth, Math.max(MIN_PANEL_WIDTH, Math.round(width)));
}

function getDefaultPanelWidth(viewportWidth: number): number {
  const responsive = Math.min(480, Math.max(380, viewportWidth * 0.32));
  return clampPanelWidth(responsive, viewportWidth);
}

function readStoredWidth(storageKey: string): number | null {
  try {
    const raw = localStorage.getItem(storageKey);
    if (!raw) return null;
    const parsed = Number(raw);
    if (!Number.isFinite(parsed) || parsed <= 0) return null;
    return Math.min(MAX_PANEL_WIDTH, Math.max(MIN_PANEL_WIDTH, Math.round(parsed)));
  } catch {
    return null;
  }
}

function writeStoredWidth(storageKey: string, width: number | null): void {
  try {
    if (width === null) {
      localStorage.removeItem(storageKey);
    } else {
      localStorage.setItem(storageKey, String(width));
    }
  } catch {
    // Ignore storage quota / privacy mode errors.
  }
}

interface DragState {
  startX: number;
  startWidth: number;
  latestWidth: number;
  moved: boolean;
}

export interface ResizablePanelResult {
  width: number | null;
  effectiveWidth: number;
  maxWidth: number;
  resizing: boolean;
  resetWidth: () => void;
  handlePointerDown: (event: PointerEvent<HTMLElement>) => void;
  handleKeyDown: (event: KeyboardEvent<HTMLElement>) => void;
}

/**
 * Manage drag and keyboard resizing for a right-docked side panel,
 * persisting custom widths in localStorage.
 */
export function useResizablePanel(
  panelRef: RefObject<HTMLElement | null>,
  storageKey: string,
  enabled = true,
): ResizablePanelResult {
  const [width, setWidth] = useState<number | null>(() => readStoredWidth(storageKey));
  const [resizing, setResizing] = useState(false);
  const [viewportWidth, setViewportWidth] = useState(() => window.innerWidth);
  const dragRef = useRef<DragState | null>(null);

  useEffect(() => {
    const onResize = () => setViewportWidth(window.innerWidth);
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);

  const measureCurrentWidth = useCallback((): number => {
    const measured = panelRef.current?.getBoundingClientRect().width ?? 0;
    if (measured > 0) return Math.round(measured);
    if (width !== null) return clampPanelWidth(width, window.innerWidth);
    return getDefaultPanelWidth(window.innerWidth);
  }, [panelRef, width]);

  const resetWidth = useCallback(() => {
    setWidth(null);
    writeStoredWidth(storageKey, null);
  }, [storageKey]);

  useEffect(() => {
    if (!enabled) {
      setResizing(false);
    }
  }, [enabled]);

  useEffect(() => {
    if (!resizing || !enabled) return;
    document.body.classList.add("kp-resizing");

    const onPointerMove = (event: globalThis.PointerEvent) => {
      const drag = dragRef.current;
      if (!drag) return;
      const next = clampPanelWidth(
        drag.startWidth + (drag.startX - event.clientX),
        window.innerWidth,
      );
      drag.moved = true;
      drag.latestWidth = next;
      setWidth(next);
    };

    const finishDrag = () => {
      const drag = dragRef.current;
      dragRef.current = null;
      setResizing(false);
      if (drag?.moved) {
        writeStoredWidth(storageKey, drag.latestWidth);
      }
    };

    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", finishDrag);
    window.addEventListener("pointercancel", finishDrag);
    return () => {
      document.body.classList.remove("kp-resizing");
      window.removeEventListener("pointermove", onPointerMove);
      window.removeEventListener("pointerup", finishDrag);
      window.removeEventListener("pointercancel", finishDrag);
      dragRef.current = null;
    };
  }, [enabled, resizing, storageKey]);

  const handlePointerDown = useCallback(
    (event: PointerEvent<HTMLElement>) => {
      if (event.button !== 0) return;
      event.preventDefault();
      const startWidth = measureCurrentWidth();
      dragRef.current = {
        startX: event.clientX,
        startWidth,
        latestWidth: startWidth,
        moved: false,
      };
      setResizing(true);
    },
    [measureCurrentWidth],
  );

  const handleKeyDown = useCallback(
    (event: KeyboardEvent<HTMLElement>) => {
      if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
        event.preventDefault();
        const step = event.shiftKey ? KEYBOARD_STEP_LARGE : KEYBOARD_STEP;
        const delta = event.key === "ArrowLeft" ? step : -step;
        const next = clampPanelWidth(measureCurrentWidth() + delta, window.innerWidth);
        setWidth(next);
        writeStoredWidth(storageKey, next);
      } else if (event.key === "Home") {
        event.preventDefault();
        resetWidth();
      }
    },
    [measureCurrentWidth, resetWidth, storageKey],
  );

  const maxWidth = getMaxPanelWidth(viewportWidth);
  const effectiveWidth =
    width !== null ? clampPanelWidth(width, viewportWidth) : getDefaultPanelWidth(viewportWidth);

  return {
    width,
    effectiveWidth,
    maxWidth,
    resizing,
    resetWidth,
    handlePointerDown,
    handleKeyDown,
  };
}
