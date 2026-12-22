import { useEffect, useState } from "react";
import type { UsageReport } from "../types/acp";
import { formatDuration } from "../utils/toolSummary";

/** Share of a budget at which the meter warns. */
export const BUDGET_WARNING = 0.8;

interface RunMeterProps {
  report: UsageReport | null;
  running: boolean;
  onSwitchModel: (model: string) => void;
}

export function formatTokens(count: number): string {
  if (count >= 1_000_000) {
    return `${(count / 1_000_000).toFixed(count >= 10_000_000 ? 0 : 1)}M`;
  }
  if (count >= 1_000) {
    return `${(count / 1_000).toFixed(count >= 10_000 ? 0 : 1)}k`;
  }
  return String(count);
}

export function formatCost(usd: number): string {
  return usd >= 1 ? `$${usd.toFixed(2)}` : `$${usd.toFixed(usd >= 0.01 ? 3 : 4)}`;
}

interface Budget {
  label: string;
  share: number;
}

/** The budget closest to its limit, or null when the turn has no limits. */
export function tightestBudget(report: UsageReport, elapsedSeconds: number): Budget | null {
  const { usage } = report;
  const budgets: Budget[] = [];
  if (usage.maxTokens) budgets.push({ label: "token", share: usage.budgetTokens / usage.maxTokens });
  if (usage.maxCostUsd) budgets.push({ label: "cost", share: usage.costUsd / usage.maxCostUsd });
  if (usage.maxDurationSeconds) {
    budgets.push({ label: "time", share: elapsedSeconds / usage.maxDurationSeconds });
  }
  return budgets.reduce<Budget | null>((top, b) => (!top || b.share > top.share ? b : top), null);
}

/**
 * Whether the meter says something now: a turn is using the budgets, or the
 * last one came close to a limit. A finished turn's cost is on its receipt.
 */
export function meterMatters(report: UsageReport, running: boolean): boolean {
  if (running) return true;
  const { usage } = report;
  const budget = tightestBudget(report, usage.elapsedSeconds);
  const context = usage.contextWindow ? usage.contextTokens / usage.contextWindow : 0;
  return context >= BUDGET_WARNING || (budget?.share ?? 0) >= BUDGET_WARNING;
}

function Gauge({ label, share, children }: { label: string; share: number | null; children: string }) {
  const pct = share === null ? null : Math.min(100, Math.round(share * 100));
  const level = pct === null ? "" : pct >= 100 ? " over" : pct >= BUDGET_WARNING * 100 ? " warn" : "";
  return (
    <span className={`meter-item${level}`} title={pct === null ? undefined : `${pct}% of the ${label} limit`}>
      <span className="meter-label">{label}</span> {children}
      {pct !== null ? (
        <span
          className="meter-bar"
          role="meter"
          aria-label={`${label} used`}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={pct}
        >
          <span style={{ width: `${pct}%` }} />
        </span>
      ) : null}
    </span>
  );
}

/**
 * Usage of the current turn against its limits: context fill, tokens, cost
 * and elapsed time. Past 80 percent of any budget it warns, and offers the
 * cheapest configured model for the next turns.
 */
export function RunMeter({ report, running, onSwitchModel }: RunMeterProps) {
  const [receivedAt, setReceivedAt] = useState(() => Date.now());
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const stamp = Date.now();
    setReceivedAt(stamp);
    setNow(stamp);
  }, [report]);

  useEffect(() => {
    if (!running) {
      return undefined;
    }
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [running]);

  if (!report) {
    return null;
  }
  const { usage } = report;
  // Between reports the clock keeps going while the turn runs.
  const elapsed = usage.elapsedSeconds + (running ? Math.max(0, now - receivedAt) / 1000 : 0);
  const budget = tightestBudget(report, elapsed);
  const cheaper = report.cheaperModels[0];

  return (
    <div className="run-meter" aria-label="Turn usage">
      <div className="run-meter-row">
        <Gauge label="context" share={usage.contextWindow ? usage.contextTokens / usage.contextWindow : null}>
          {usage.contextWindow
            ? `${formatTokens(usage.contextTokens)} / ${formatTokens(usage.contextWindow)}`
            : formatTokens(usage.contextTokens)}
        </Gauge>
        <Gauge label="tokens" share={usage.maxTokens ? usage.budgetTokens / usage.maxTokens : null}>
          {usage.maxTokens
            ? `${formatTokens(usage.budgetTokens)} / ${formatTokens(usage.maxTokens)}`
            : formatTokens(usage.totalTokens)}
        </Gauge>
        <Gauge label="cost" share={usage.maxCostUsd ? usage.costUsd / usage.maxCostUsd : null}>
          {usage.maxCostUsd ? `${formatCost(usage.costUsd)} / ${formatCost(usage.maxCostUsd)}` : formatCost(usage.costUsd)}
        </Gauge>
        <Gauge label="time" share={usage.maxDurationSeconds ? elapsed / usage.maxDurationSeconds : null}>
          {usage.maxDurationSeconds
            ? `${formatDuration(elapsed * 1000)} / ${formatDuration(usage.maxDurationSeconds * 1000)}`
            : formatDuration(elapsed * 1000)}
        </Gauge>
      </div>
      {budget && budget.share >= BUDGET_WARNING ? (
        <div className="run-meter-warning" role="status">
          <span>
            This turn used {Math.min(999, Math.round(budget.share * 100))}% of its {budget.label} budget
            {usage.model ? ` on ${usage.model}` : ""}.
          </span>
          {cheaper ? (
            <button type="button" className="btn-secondary" onClick={() => onSwitchModel(cheaper.value)}>
              Use {cheaper.name} next
            </button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
