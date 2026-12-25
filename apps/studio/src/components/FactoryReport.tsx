import { useEffect, useState } from "react";
import type { FactoryReportResponse } from "../types/workspace";

interface FactoryReportProps {
  load: () => Promise<FactoryReportResponse>;
}

const usd = (amount: number) => `$${amount.toFixed(2)}`;

function waited(minutes: number): string {
  return minutes < 60 ? `${Math.round(minutes)} min` : `${(minutes / 60).toFixed(1)} h`;
}

function monthName(month: string): string {
  const [year, number] = month.split("-").map(Number);
  return new Date(year, number - 1, 1).toLocaleDateString(undefined, { month: "long", year: "numeric" });
}

/** This month's factory metrics: what verified changes cost and what they asked of you. */
export function FactoryReport({ load }: FactoryReportProps) {
  const [report, setReport] = useState<FactoryReportResponse | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    load().then(
      (answer) => {
        if (!cancelled) setReport(answer);
      },
      () => {
        if (!cancelled) setFailed(true);
      },
    );
    return () => {
      cancelled = true;
    };
  }, [load]);

  const rollbacks = report?.rollbacks.length ?? 0;
  return (
    <section className="git-card-section" aria-label="This month">
      <h3>{report ? monthName(report.month) : "This month"}</h3>
      {failed ? <p role="status">Could not read this month's numbers.</p> : null}
      {!report && !failed ? <p role="status">Counting…</p> : null}
      {report ? (
        <dl className="git-card-facts">
          <dt>Verified changes</dt>
          <dd>
            {report.verified}
            {report.unverified ? `, ${report.unverified} not verified` : ""}
            {report.failed ? `, ${report.failed} failed` : ""}
          </dd>
          <dt>Model cost</dt>
          <dd>
            {usd(report.cost_usd)}
            {report.cost_per_verified_change_usd === null
              ? ""
              : `, ${usd(report.cost_per_verified_change_usd)} per verified change`}
          </dd>
          <dt>Asked you</dt>
          <dd>
            {report.interruptions} time{report.interruptions === 1 ? "" : "s"}
            {report.answered ? `, waited ${waited(report.waiting_minutes)} in all` : ""}
            {report.still_waiting ? `, ${report.still_waiting} still waiting` : ""}
          </dd>
          <dt>Rollbacks</dt>
          <dd>{rollbacks}</dd>
        </dl>
      ) : null}
      {report?.notes.map((note) => (
        <p key={note} className="git-card-note">
          {note}
        </p>
      ))}
    </section>
  );
}
