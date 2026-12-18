import { type KeyboardEvent, type ReactElement, useMemo, useState } from "react";
import type { CheckinRecord } from "../../types/rehab.ts";
import { formatFullDate, formatShortDate } from "./formatDate.ts";

const SVG_WIDTH = 360;
const SVG_HEIGHT = 176;
const PLOT_LEFT = 30;
const PLOT_RIGHT = 346;
const PLOT_TOP = 14;
const PLOT_BOTTOM = 146;
const PLOT_WIDTH = PLOT_RIGHT - PLOT_LEFT;
const PLOT_HEIGHT = PLOT_BOTTOM - PLOT_TOP;

const Y_TICKS = [0, 3, 5, 10] as const;

interface PlotPoint {
  x: number;
  y: number;
  checkin: CheckinRecord;
}

function yForPain(pain: number): number {
  const clamped = Math.max(0, Math.min(10, pain));
  return PLOT_BOTTOM - (clamped / 10) * PLOT_HEIGHT;
}

function xForIndex(index: number, total: number): number {
  if (total <= 1) {
    return PLOT_LEFT + PLOT_WIDTH / 2;
  }
  return PLOT_LEFT + (index / (total - 1)) * PLOT_WIDTH;
}

function buildLinePath(points: readonly PlotPoint[]): string {
  if (points.length < 2) return "";
  return points
    .map((pt, idx) => `${idx === 0 ? "M" : "L"} ${pt.x.toFixed(1)} ${pt.y.toFixed(1)}`)
    .join(" ");
}

function diamondPoints(cx: number, cy: number, radius: number): string {
  return [
    `${cx.toFixed(1)},${(cy - radius).toFixed(1)}`,
    `${(cx + radius).toFixed(1)},${cy.toFixed(1)}`,
    `${cx.toFixed(1)},${(cy + radius).toFixed(1)}`,
    `${(cx - radius).toFixed(1)},${cy.toFixed(1)}`,
  ].join(" ");
}

function formatScore(score: number | null): string {
  return score !== null ? `${score}/10` : "—";
}

interface PainTrendChartProps {
  checkins: readonly CheckinRecord[];
}

export function PainTrendChart({ checkins }: PainTrendChartProps): ReactElement {
  const [selectedId, setSelectedId] = useState<number | null>(null);

  // API returns newest-first; chart plots chronologically oldest-left -> newest-right.
  const chronological = useMemo(() => [...checkins].reverse(), [checkins]);

  const activeCheckin = useMemo(() => {
    if (chronological.length === 0) return null;
    if (selectedId !== null) {
      const found = chronological.find((item) => item.id === selectedId);
      if (found) return found;
    }
    return chronological[chronological.length - 1];
  }, [chronological, selectedId]);

  const duringPoints = useMemo<PlotPoint[]>(() => {
    const total = chronological.length;
    const pts: PlotPoint[] = [];
    for (let i = 0; i < total; i += 1) {
      const c = chronological[i];
      if (c && c.pain_during !== null) {
        pts.push({ x: xForIndex(i, total), y: yForPain(c.pain_during), checkin: c });
      }
    }
    return pts;
  }, [chronological]);

  const pain24hPoints = useMemo<PlotPoint[]>(() => {
    const total = chronological.length;
    const pts: PlotPoint[] = [];
    for (let i = 0; i < total; i += 1) {
      const c = chronological[i];
      if (c && c.pain_24h !== null) {
        pts.push({ x: xForIndex(i, total), y: yForPain(c.pain_24h), checkin: c });
      }
    }
    return pts;
  }, [chronological]);

  if (chronological.length === 0) {
    return (
      <section className="rehab-card" aria-label="Pain trend">
        <div className="rehab-card-head">
          <h3 className="rehab-section-heading">Pain Trend</h3>
        </div>
        <p className="rehab-empty-note">No check-ins logged yet.</p>
      </section>
    );
  }

  const duringPath = buildLinePath(duringPoints);
  const pain24hPath = buildLinePath(pain24hPoints);
  const thresholdY = yForPain(3);
  const total = chronological.length;
  const activeIndex = activeCheckin
    ? chronological.findIndex((item) => item.id === activeCheckin.id)
    : total - 1;
  const activeX = activeIndex >= 0 ? xForIndex(activeIndex, total) : null;

  const xLabelIndices: number[] =
    total === 1 ? [0] : total === 2 ? [0, 1] : [0, Math.floor((total - 1) / 2), total - 1];

  const handlePointKeyDown = (event: KeyboardEvent<SVGGElement>, id: number) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      setSelectedId(id);
    }
  };

  return (
    <section className="rehab-card" aria-label="Pain trend">
      <div className="rehab-card-head">
        <h3 className="rehab-section-heading">Pain Trend</h3>
        <div className="rehab-legend" aria-hidden="true">
          <span className="rehab-legend-item">
            <span className="rehab-legend-swatch during" />
            During
          </span>
          <span className="rehab-legend-item">
            <span className="rehab-legend-swatch after" />
            24h after
          </span>
        </div>
      </div>

      <div className="rehab-chart-wrap">
        <svg
          className="rehab-chart-svg"
          viewBox={`0 0 ${SVG_WIDTH} ${SVG_HEIGHT}`}
          role="img"
          aria-label={`Pain trend chart across ${total} check-in${total === 1 ? "" : "s"}`}
        >
          {/* Acceptable load zone (0-3/10) */}
          <rect
            x={PLOT_LEFT}
            y={thresholdY}
            width={PLOT_WIDTH}
            height={PLOT_BOTTOM - thresholdY}
            className="rehab-chart-safe-zone"
          />

          {/* Horizontal Y gridlines & tick labels */}
          {Y_TICKS.map((tick) => {
            const y = yForPain(tick);
            const isThreshold = tick === 3;
            return (
              <g key={tick}>
                <line
                  x1={PLOT_LEFT}
                  y1={y}
                  x2={PLOT_RIGHT}
                  y2={y}
                  className={isThreshold ? "rehab-chart-threshold" : "rehab-chart-grid"}
                />
                <text
                  x={PLOT_LEFT - 6}
                  y={y + 3.5}
                  textAnchor="end"
                  className={
                    isThreshold ? "rehab-chart-tick rehab-chart-tick-safe" : "rehab-chart-tick"
                  }
                >
                  {tick}
                </text>
              </g>
            );
          })}

          <text
            x={PLOT_RIGHT - 2}
            y={thresholdY - 4}
            textAnchor="end"
            className="rehab-chart-zone-label"
          >
            3/10 acceptable load
          </text>

          {/* Active check-in guide line */}
          {activeX !== null ? (
            <line
              x1={activeX}
              y1={PLOT_TOP}
              x2={activeX}
              y2={PLOT_BOTTOM}
              className="rehab-chart-active-guide"
            />
          ) : null}

          {/* Series paths */}
          {duringPath ? <path d={duringPath} className="rehab-line-during" /> : null}
          {pain24hPath ? <path d={pain24hPath} className="rehab-line-24h" /> : null}

          {/* Interactive check-in columns + plotted markers */}
          {chronological.map((checkin, idx) => {
            const cx = xForIndex(idx, total);
            const isSelected = activeCheckin?.id === checkin.id;
            const dateLabel = formatShortDate(checkin.created_at);
            const ariaText = `${dateLabel}: pain during ${formatScore(checkin.pain_during)}, 24h pain ${formatScore(checkin.pain_24h)}`;
            const hitWidth = total > 1 ? Math.min(36, PLOT_WIDTH / (total - 1)) : 36;

            return (
              // biome-ignore lint/a11y/useSemanticElements: interactive SVG data point inside inline chart
              <g
                key={checkin.id}
                role="button"
                tabIndex={0}
                aria-label={ariaText}
                aria-pressed={isSelected}
                className={`rehab-chart-point-group${isSelected ? " active" : ""}`}
                onClick={() => setSelectedId(checkin.id)}
                onMouseEnter={() => setSelectedId(checkin.id)}
                onFocus={() => setSelectedId(checkin.id)}
                onKeyDown={(e) => handlePointKeyDown(e, checkin.id)}
              >
                <rect
                  x={cx - hitWidth / 2}
                  y={PLOT_TOP}
                  width={hitWidth}
                  height={PLOT_HEIGHT}
                  fill="transparent"
                />
                {checkin.pain_during !== null ? (
                  <circle
                    cx={cx}
                    cy={yForPain(checkin.pain_during)}
                    r={isSelected ? 5.5 : 4}
                    className="rehab-point-during"
                  />
                ) : null}
                {checkin.pain_24h !== null ? (
                  <polygon
                    points={diamondPoints(cx, yForPain(checkin.pain_24h), isSelected ? 5.8 : 4.4)}
                    className="rehab-point-24h"
                  />
                ) : null}
              </g>
            );
          })}

          {/* X-axis date ticks */}
          {xLabelIndices.map((idx) => {
            const item = chronological[idx];
            if (!item) return null;
            const x = xForIndex(idx, total);
            const anchor =
              total === 1 ? "middle" : idx === 0 ? "start" : idx === total - 1 ? "end" : "middle";
            return (
              <text
                key={`x-${item.id}`}
                x={x}
                y={SVG_HEIGHT - 8}
                textAnchor={anchor}
                className="rehab-chart-tick"
              >
                {formatShortDate(item.created_at)}
              </text>
            );
          })}
        </svg>
      </div>

      {activeCheckin ? (
        <div className="rehab-checkin-detail" aria-live="polite">
          <div className="rehab-checkin-detail-head">
            <span className="rehab-checkin-date">{formatFullDate(activeCheckin.created_at)}</span>
            <div className="rehab-checkin-scores">
              <span className="rehab-score-chip during">
                During: {formatScore(activeCheckin.pain_during)}
              </span>
              <span className="rehab-score-chip after">
                24h: {formatScore(activeCheckin.pain_24h)}
              </span>
            </div>
          </div>
          {activeCheckin.completed_summary ? (
            <p className="rehab-checkin-line">
              <strong>Completed:</strong> {activeCheckin.completed_summary}
            </p>
          ) : null}
          {activeCheckin.aggravating_factors ? (
            <p className="rehab-checkin-line">
              <strong>Aggravating:</strong> {activeCheckin.aggravating_factors}
            </p>
          ) : null}
          {activeCheckin.notes ? (
            <p className="rehab-checkin-line">
              <strong>Notes:</strong> {activeCheckin.notes}
            </p>
          ) : null}
        </div>
      ) : null}

      <ul className="rehab-checkin-list" aria-label="Recent check-ins">
        {checkins.map((item) => {
          const isSelected = activeCheckin?.id === item.id;
          return (
            <li key={item.id}>
              <button
                type="button"
                className={`rehab-checkin-row${isSelected ? " active" : ""}`}
                aria-pressed={isSelected}
                onClick={() => setSelectedId(item.id)}
              >
                <span className="rehab-checkin-row-date">{formatShortDate(item.created_at)}</span>
                <span className="rehab-checkin-row-summary">
                  {item.completed_summary || item.notes || "Check-in logged"}
                </span>
                <span className="rehab-checkin-row-nums">
                  {formatScore(item.pain_during)} · {formatScore(item.pain_24h)}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
