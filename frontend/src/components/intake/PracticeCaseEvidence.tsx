/** Practice ledger candidates and their verified links into the two synthetic source PDFs. */
import { ExternalLink } from "lucide-react";
import type { ReactNode } from "react";
import { DOCUMENT_TYPE_LABEL, intakeSourceUrl } from "../../api/intake";
import type { PracticeMatch, PracticeReading, PracticeSnapshot } from "../../api/practiceCase";
import { formatUsd } from "../../utils/format";

/** Uses the original intake source, optionally opening its exact evidence page. */
function practiceSourceUrl(match: PracticeMatch, page?: number): string {
  return intakeSourceUrl({ document_id: match.document_id, media_type: "application/pdf" }, page);
}

/** Displays the source, ledger keys and the PDF citation for each matched value. */
function MatchCard({ match, selection }: { match: PracticeMatch; selection?: ReactNode }) {
  const label = DOCUMENT_TYPE_LABEL[match.document_type];
  const ledgerFields = [
    ["Reference", match.reference],
    ["Posting date", match.posted_on],
    ["Amount", `${formatUsd(match.amount_minor / 100)} ${match.currency}`],
    ["Entry number", match.entry_number],
    ["Line ID", match.line_id],
  ];
  return (
    <article aria-labelledby={`practice-match-${match.document_type}`} className="min-w-0 rounded-[10px] border border-card-border bg-paper">
      <header className="grid gap-1 border-b border-line-soft px-4 py-3">
        <h3 id={`practice-match-${match.document_type}`} className="m-0 text-[16px] font-semibold">{label}</h3>
        <p className="m-0 text-xs text-ink-2 wrap-anywhere">{match.filename}</p>
        <a href={practiceSourceUrl(match)} target="_blank" rel="noopener noreferrer" className="inline-flex w-fit items-center gap-1 text-xs font-medium">
          Open original {label.toLowerCase()} PDF
          <ExternalLink size={12} aria-hidden="true" />
        </a>
      </header>
      <dl className="m-0 grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-2 border-b border-line-soft px-4 py-3">
        {ledgerFields.map(([name, value]) => (
          <div key={name} className="contents">
            <dt className="text-xs text-ink-2">{name}</dt>
            <dd className="m-0 font-mono text-xs font-medium wrap-anywhere">{value}</dd>
          </div>
        ))}
      </dl>
      <div className="px-4 py-3">
        <h4 className="m-0 text-xs font-semibold">Verified PDF evidence</h4>
        <ul className="m-0 mt-2 grid list-none gap-2 p-0">
          {match.evidence.map((evidence) => (
            <li key={evidence.label} className="grid min-w-0 gap-0.5">
              <a
                href={practiceSourceUrl(match, evidence.page)}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex w-fit items-center gap-1 text-xs font-medium"
              >
                {evidence.label} · page {evidence.page}
                <span className="sr-only"> of the {label.toLowerCase()}</span>
                <ExternalLink size={11} aria-hidden="true" />
              </a>
              <blockquote className="m-0 border-l border-line-strong pl-2 text-xs text-ink-2 wrap-anywhere">
                {evidence.text}
              </blockquote>
            </li>
          ))}
        </ul>
      </div>
      {selection && <div className="border-t border-line-soft px-4 py-2">{selection}</div>}
    </article>
  );
}

/** Puts both independently matched documents next to one another. */
export function PracticeMatchGrid({
  matches,
  renderSelection,
}: {
  matches: PracticeSnapshot["matches"];
  renderSelection?: (match: PracticeMatch) => ReactNode;
}) {
  return (
    <div className="grid min-w-0 items-stretch gap-3 sm:grid-cols-2">
      {matches.map((match) => <MatchCard key={match.match_id} match={match} selection={renderSelection?.(match)} />)}
    </div>
  );
}

/** Displays the saved Neon conclusion and links each quote to its validated source page. */
export function PracticeNeonReading({
  reading,
  matches,
}: {
  reading: PracticeReading;
  matches: PracticeSnapshot["matches"];
}) {
  return (
    <section aria-labelledby="practice-reading-heading" className="rounded-[10px] border border-card-border bg-paper p-4">
      <header className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 id="practice-reading-heading" className="m-0 text-[16px] font-semibold">Neon findings</h3>
        <p className="m-0 font-mono text-xs text-ink-2 wrap-anywhere">{reading.model_version}</p>
      </header>
      <p className={`m-0 mt-2 text-sm font-semibold ${reading.conclusion === "reconciled" ? "text-ok" : "text-warn"}`}>
        {reading.conclusion === "reconciled" ? "Reconciled" : "Needs review"}
      </p>
      <p className="m-0 mt-1 text-sm whitespace-pre-wrap wrap-anywhere">{reading.summary}</p>
      <ul className="m-0 mt-3 grid list-none gap-2 border-t border-line-soft pt-3 pl-0">
        {reading.citations.map((citation, index) => {
          const match = matches.find((candidate) => candidate.match_id === citation.match_id);
          const evidence = match?.evidence.find((candidate) => candidate.text === citation.text);
          if (!match || !evidence) return null;
          return (
            <li key={`${citation.match_id}-${index}`} className="min-w-0">
              <a
                href={practiceSourceUrl(match, evidence.page)}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex w-fit items-center gap-1 text-xs font-medium"
              >
                {DOCUMENT_TYPE_LABEL[match.document_type]} · page {evidence.page}
                <ExternalLink size={11} aria-hidden="true" />
              </a>
              <blockquote className="m-0 mt-0.5 border-l border-line-strong pl-2 text-xs text-ink-2 wrap-anywhere">
                {citation.text}
              </blockquote>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
