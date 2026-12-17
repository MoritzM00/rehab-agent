import type { ReactElement } from "react";
import { formatNumber } from "../lib/format.ts";
import type { UsageSummary, UsageTurn } from "../types/api.ts";
import { CloseIcon } from "./Icons.tsx";

const LARGE_CONTEXT_THRESHOLD = 60_000;
const SPARKLINE_WIDTH = 280;
const SPARKLINE_HEIGHT = 64;
const SPARKLINE_PAD_X = 4;
const SPARKLINE_PAD_TOP = 6;
const SPARKLINE_PAD_BOTTOM = 4;

interface UsagePopoverProps {
  open: boolean;
  usage: UsageSummary | null;
  onClose: () => void;
}

interface NormalizedTurn {
  key: string;
  turnNumber: number;
  timestamp: string;
  cycles: number | null;
  inputTokens: number;
  outputTokens: number;
  contextSize: number | null;
}

interface ContextPoint {
  key: string;
  turnNumber: number;
  contextSize: number;
}

function normalizeTurns(turns: readonly UsageTurn[]): NormalizedTurn[] {
  return turns.map((t, index) => {
    const turnNumber = typeof t.turn === "number" ? t.turn : index + 1;
    const timestamp = typeof t.timestamp === "string" ? t.timestamp : "";
    const cycles = typeof t.cycles === "number" && Number.isFinite(t.cycles) ? t.cycles : null;
    const contextSize =
      typeof t.context_size === "number" && Number.isFinite(t.context_size) ? t.context_size : null;
    return {
      key: `${turnNumber}-${timestamp}-${t.input_tokens}-${t.output_tokens}-${contextSize ?? "none"}`,
      turnNumber,
      timestamp,
      cycles,
      inputTokens: t.input_tokens ?? 0,
      outputTokens: t.output_tokens ?? 0,
      contextSize,
    };
  });
}

function ContextSparkline({ points }: { points: readonly ContextPoint[] }): ReactElement | null {
  const firstPoint = points[0];
  const lastPoint = points[points.length - 1];
  if (!firstPoint || !lastPoint) return null;

  const plotW = SPARKLINE_WIDTH - SPARKLINE_PAD_X * 2;
  const plotH = SPARKLINE_HEIGHT - SPARKLINE_PAD_TOP - SPARKLINE_PAD_BOTTOM;
  const maxCtx = Math.max(...points.map((p) => p.contextSize), 1);
  const slotW = plotW / points.length;
  const gap = Math.min(4, Math.max(1.5, slotW * 0.22));
  const barW = Math.max(3, Math.min(28, slotW - gap));

  const sparklineLabel = `Context size across ${points.length} turns, from ${formatNumber(firstPoint.contextSize)} to ${formatNumber(lastPoint.contextSize)} tokens (peak ${formatNumber(maxCtx)})`;

  return (
    <section className="usage-section" aria-label="Context growth across turns">
      <div className="usage-section-header">
        <span>Context growth</span>
        <span className="usage-section-meta">peak {formatNumber(maxCtx)}</span>
      </div>
      <div className="usage-sparkline-wrap">
        <svg
          className="usage-sparkline-svg"
          viewBox={`0 0 ${SPARKLINE_WIDTH} ${SPARKLINE_HEIGHT}`}
          role="img"
          aria-label={sparklineLabel}
        >
          <title>{sparklineLabel}</title>
          <line
            x1={SPARKLINE_PAD_X}
            y1={SPARKLINE_HEIGHT - SPARKLINE_PAD_BOTTOM}
            x2={SPARKLINE_WIDTH - SPARKLINE_PAD_X}
            y2={SPARKLINE_HEIGHT - SPARKLINE_PAD_BOTTOM}
            className="usage-sparkline-axis"
          />
          {points.map((point, index) => {
            const rawHeight = (point.contextSize / maxCtx) * plotH;
            const barH = Math.max(4, Math.round(rawHeight));
            const x = SPARKLINE_PAD_X + index * slotW + (slotW - barW) / 2;
            const y = SPARKLINE_PAD_TOP + (plotH - barH);
            const isLatest = index === points.length - 1;
            const barTitle = `Turn #${point.turnNumber}: ${formatNumber(point.contextSize)} context tokens`;
            return (
              <rect
                key={point.key}
                x={Number(x.toFixed(2))}
                y={y}
                width={Number(barW.toFixed(2))}
                height={barH}
                rx={3}
                className={`usage-sparkline-bar${isLatest ? " is-latest" : ""}`}
              >
                <title>{barTitle}</title>
              </rect>
            );
          })}
        </svg>
        <div className="usage-sparkline-labels" aria-hidden="true">
          <span>#{firstPoint.turnNumber}</span>
          <span>#{lastPoint.turnNumber}</span>
        </div>
      </div>
    </section>
  );
}

export function UsagePopover({ open, usage, onClose }: UsagePopoverProps): ReactElement {
  const totals = usage?.totals;
  const turns = normalizeTurns(Array.isArray(usage?.turns) ? usage.turns : []);

  const inputTokens = totals?.input_tokens ?? 0;
  const outputTokens = totals?.output_tokens ?? 0;
  const totalTokens = totals?.total_tokens ?? inputTokens + outputTokens;
  const latestContext = totals?.latest_context_size ?? null;
  const turnCount = totals?.turn_count ?? turns.length;
  const subagentTokens = totals?.subagent_tokens ?? 0;
  const cacheReadTokens = totals?.cache_read_tokens ?? 0;
  const cacheWriteTokens = totals?.cache_write_tokens ?? 0;

  const showCycles = turns.some((t) => t.cycles !== null);
  const totalCycles = turns.reduce((sum, t) => sum + (t.cycles ?? 0), 0);

  const cachePct =
    cacheReadTokens > 0 && inputTokens > 0
      ? Math.min(100, Math.round((cacheReadTokens / inputTokens) * 100))
      : null;

  const hasSubagent = subagentTokens > 0;
  const coachTokens = Math.max(0, totalTokens - subagentTokens);
  const splitTotal = coachTokens + subagentTokens;
  const coachPct = splitTotal > 0 ? Math.round((coachTokens / splitTotal) * 100) : 0;
  const researcherPct = splitTotal > 0 ? 100 - coachPct : 0;

  const contextPoints: ContextPoint[] = turns
    .filter((t): t is NormalizedTurn & { contextSize: number } => t.contextSize !== null)
    .map((t) => ({
      key: t.key,
      turnNumber: t.turnNumber,
      contextSize: t.contextSize,
    }));

  const isLargeContext = latestContext !== null && latestContext >= LARGE_CONTEXT_THRESHOLD;

  return (
    <div
      id="usage-popover"
      className="usage-popover"
      role="dialog"
      aria-label="Usage and context inspector"
      hidden={!open}
    >
      <div className="usage-popover-header">
        <span className="usage-popover-title">Usage &amp; Context</span>
        <button
          type="button"
          className="icon-btn small"
          aria-label="Close usage inspector"
          onClick={onClose}
        >
          <CloseIcon />
        </button>
      </div>

      <div className="usage-popover-body">
        <div className="usage-metrics-grid">
          <div className="usage-metric-card">
            <span className="usage-metric-label">Total tokens</span>
            <span className="usage-metric-value">{formatNumber(totalTokens)}</span>
            <span className="usage-metric-sub">
              {formatNumber(inputTokens)} in · {formatNumber(outputTokens)} out
            </span>
          </div>

          <div className="usage-metric-card">
            <span className="usage-metric-label">Latest context</span>
            <span className={`usage-metric-value${isLargeContext ? " is-warn" : ""}`}>
              {latestContext !== null ? formatNumber(latestContext) : "—"}
            </span>
            <span className="usage-metric-sub">
              {latestContext !== null ? "context window" : "no window data"}
            </span>
          </div>

          <div className="usage-metric-card">
            <span className="usage-metric-label">Turns</span>
            <span className="usage-metric-value">{formatNumber(turnCount)}</span>
            <span className="usage-metric-sub">
              {showCycles
                ? `${formatNumber(totalCycles)} ${totalCycles === 1 ? "cycle" : "cycles"}`
                : turnCount === 1
                  ? "session turn"
                  : "session turns"}
            </span>
          </div>

          <div
            className="usage-metric-card"
            title={
              cacheWriteTokens > 0
                ? `Cache writes: ${formatNumber(cacheWriteTokens)} tokens`
                : undefined
            }
          >
            <span className="usage-metric-label">Prompt cache</span>
            <span className={`usage-metric-value${cacheReadTokens > 0 ? " is-ok" : ""}`}>
              {cacheReadTokens > 0 ? formatNumber(cacheReadTokens) : "—"}
            </span>
            <span className="usage-metric-sub">
              {cacheReadTokens > 0
                ? cachePct !== null
                  ? `${cachePct}% of input`
                  : "cached reads"
                : "no cache hits"}
            </span>
          </div>
        </div>

        {hasSubagent ? (
          <section className="usage-section" aria-label="Coach vs Researcher token split">
            <div className="usage-section-header">
              <span>Agent split</span>
            </div>
            <div
              className="usage-split-bar"
              role="img"
              aria-label={`Coach ${formatNumber(coachTokens)} tokens (${coachPct}%), Researcher ${formatNumber(subagentTokens)} tokens (${researcherPct}%)`}
            >
              {coachPct > 0 ? (
                <span className="usage-split-seg coach" style={{ width: `${coachPct}%` }} />
              ) : null}
              {researcherPct > 0 ? (
                <span
                  className="usage-split-seg researcher"
                  style={{ width: `${researcherPct}%` }}
                />
              ) : null}
            </div>
            <div className="usage-split-legend">
              <div className="usage-split-item">
                <span className="usage-split-dot coach" aria-hidden="true" />
                <span className="usage-split-name">Coach</span>
                <span className="usage-split-val">
                  {formatNumber(coachTokens)} ({coachPct}%)
                </span>
              </div>
              <div className="usage-split-item">
                <span className="usage-split-dot researcher" aria-hidden="true" />
                <span className="usage-split-name">Researcher</span>
                <span className="usage-split-val">
                  {formatNumber(subagentTokens)} ({researcherPct}%)
                </span>
              </div>
            </div>
          </section>
        ) : null}

        {contextPoints.length >= 2 ? <ContextSparkline points={contextPoints} /> : null}

        {isLargeContext ? (
          <p className="usage-context-tip" role="note">
            Tip: run <code>/new</code> to reset context size.
          </p>
        ) : null}

        <section className="usage-section" aria-label="Per-turn token breakdown">
          <div className="usage-section-header">
            <span>Per-turn breakdown</span>
            {turns.length > 0 ? (
              <span className="usage-section-meta">
                {turns.length} {turns.length === 1 ? "turn" : "turns"}
              </span>
            ) : null}
          </div>

          {turns.length === 0 ? (
            <div className="usage-turns-empty">No turns recorded yet.</div>
          ) : (
            <div className="usage-turns-scroll">
              <table className="usage-turns-table">
                <thead>
                  <tr>
                    <th scope="col">Turn</th>
                    {showCycles ? (
                      <th scope="col" className="num">
                        Cycles
                      </th>
                    ) : null}
                    <th scope="col" className="num">
                      In / Out
                    </th>
                    <th scope="col" className="num">
                      Context
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {turns.map((turn) => (
                    <tr key={turn.key}>
                      <td className="turn-col" title={turn.timestamp || undefined}>
                        #{turn.turnNumber}
                      </td>
                      {showCycles ? (
                        <td className="num">
                          {turn.cycles !== null ? formatNumber(turn.cycles) : "—"}
                        </td>
                      ) : null}
                      <td className="num">
                        {formatNumber(turn.inputTokens)} / {formatNumber(turn.outputTokens)}
                      </td>
                      <td className="num">
                        {turn.contextSize !== null ? formatNumber(turn.contextSize) : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
