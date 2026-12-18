import { useEffect, useRef, useState } from "react";
import { isAbortError } from "../lib/http.ts";

export type AsyncState<T> =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "ready"; data: T }
  | { status: "error"; error: string };

export interface UseAsyncOptions {
  /** Optional debounce delay in milliseconds before starting the request. */
  delayMs?: number;
  /** Increment to refetch in the background while keeping ready data mounted. */
  refreshKey?: number;
}

function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/** Fetch `load` whenever `key` or `refreshKey` changes (null = idle), aborting stale requests. */
export function useAsync<T>(
  key: string | null,
  load: (signal: AbortSignal) => Promise<T>,
  options?: UseAsyncOptions,
): AsyncState<T> {
  const delayMs = options?.delayMs ?? 0;
  const refreshKey = options?.refreshKey ?? 0;
  const [state, setState] = useState<AsyncState<T>>({ status: "idle" });
  const prevKeyRef = useRef<string | null>(null);

  // biome-ignore lint/correctness/useExhaustiveDependencies: `key` and `refreshKey` determine `load`.
  useEffect(() => {
    const keyChanged = prevKeyRef.current !== key;
    prevKeyRef.current = key;

    if (key === null) {
      setState({ status: "idle" });
      return;
    }

    const controller = new AbortController();
    if (keyChanged) {
      setState({ status: "loading" });
    } else {
      setState((prev) => (prev.status === "ready" ? prev : { status: "loading" }));
    }

    const run = () => {
      load(controller.signal).then(
        (data) => {
          if (!controller.signal.aborted) setState({ status: "ready", data });
        },
        (err: unknown) => {
          if (!controller.signal.aborted && !isAbortError(err)) {
            setState({ status: "error", error: errorMessage(err) });
          }
        },
      );
    };

    if (delayMs > 0) {
      const timer = setTimeout(run, delayMs);
      return () => {
        clearTimeout(timer);
        controller.abort();
      };
    }

    run();
    return () => {
      controller.abort();
    };
  }, [key, refreshKey]);

  return state;
}
