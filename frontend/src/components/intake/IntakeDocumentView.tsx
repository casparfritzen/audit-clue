/** Extracted document fields and bank transactions with links to cited originals. */
import { Download, ExternalLink, FileText } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { describeError } from "../../api/client";
import {
  DOCUMENT_TYPE_LABEL,
  getIntakeDocument,
  intakeMediaLabel,
  intakeSourceUrl,
  INTAKE_TRANSACTION_KEYS,
  isStructuredIntakeMedia,
  type IntakeCitation,
  type IntakeDocument,
  type IntakeField,
} from "../../api/intake";
import { failed, loading, ready, type Loadable } from "../../state/loadable";
import { formatCount, formatDateTime, humanizeCode } from "../../utils/format";
import { Button } from "../ui/Button";
import { StateMessage } from "../ui/StateMessage";
import { IntakeReviewForm } from "./IntakeReviewForm";

const FIELD_LABELS: Readonly<Record<string, string>> = {
  invoice_number: "Invoice number",
  supplier_name: "Supplier",
  invoice_date: "Invoice date",
  due_date: "Due date",
  account_reference: "Account reference",
  statement_start: "Statement start",
  statement_end: "Statement end",
  opening_balance_minor: "Opening balance",
  closing_balance_minor: "Closing balance",
};
interface SourceLinks {
  document: IntakeDocument;
  selectedPage: number | undefined;
  onSelectPage: (page: number) => void;
}

/** Builds a currency formatter only when the extraction provides a currency code. */
function currencyFormatter(fields: IntakeField[]): Intl.NumberFormat | null {
  const value = fields.find((field) => field.key === "currency")?.value;
  return typeof value === "string" && /^[a-z]{3}$/i.test(value)
    ? new Intl.NumberFormat("en", { style: "currency", currency: value, currencyDisplay: "code" })
    : null;
}

/** Shows a legible field label without exposing the wire suffix for minor units. */
function fieldLabel(key: string): string {
  return FIELD_LABELS[key] ?? humanizeCode(key.replace(/_minor$/, ""));
}

/** Formats the API's integer amounts using the currency's minor-unit precision. */
function displayValue(value: IntakeField["value"], currency: Intl.NumberFormat | null): string {
  if (value === null) return "Not extracted";
  if (typeof value === "string") return value;
  if (!currency) return `${formatCount(value)} minor units`;
  return currency.format(value / 10 ** (currency.resolvedOptions().maximumFractionDigits ?? 2));
}

/** Downloads a cited structured original or opens the cited page in another tab. */
function Citation({ source, citation, quote }: { source: SourceLinks; citation: IntakeCitation; quote?: boolean }) {
  const exact = citation.verification === "exact_value";
  const page = exact ? undefined : citation.page;
  const label = exact ? citation.locator : `Page ${citation.page}`;
  const status = exact ? "Exact value" : citation.verification === "text_match" ? "Quote found" : "Visual review";
  const Icon = exact ? Download : ExternalLink;
  return (
    <div className="min-w-0">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-[11.5px]">
        <a
          href={intakeSourceUrl(source.document, page)}
          download={exact ? source.document.filename : undefined}
          target={exact ? undefined : "_blank"}
          rel={exact ? undefined : "noopener noreferrer"}
          title={quote ? (exact ? "Download the original file" : "Open the original page in a new tab") : citation.text}
          aria-label={exact ? `${label}, download original` : undefined}
          aria-description={quote ? undefined : citation.text}
          onClick={page === undefined ? undefined : () => source.onSelectPage(page)}
          aria-current={page !== undefined && source.selectedPage === page ? "location" : undefined}
          className="inline-flex min-w-0 items-center gap-1 font-medium text-ink"
        >
          <span className="wrap-anywhere">{label}</span>
          <Icon size={10} className="shrink-0" aria-hidden="true" />
        </a>
        <span className={citation.verification === "visual_review" ? "text-warn" : "text-ok"}>{status}</span>
      </div>
      {quote ? (
        <blockquote className={`m-0 mt-1 border-l border-line-strong pl-2 text-[12px] text-ink-2 wrap-anywhere ${exact ? "whitespace-pre-wrap" : ""}`}>
          {citation.text}
        </blockquote>
      ) : null}
    </div>
  );
}

/** Lists extracted fields and their source text in a readable definition list. */
function ExtractedFields({ source, currency }: { source: SourceLinks; currency: Intl.NumberFormat | null }) {
  return (
    <section aria-labelledby="intake-fields-title">
      <h3 id="intake-fields-title" className="m-0 border-b border-line-soft px-4 py-2.5 text-[13px] font-semibold">
        Extracted fields
      </h3>
      {source.document.fields.length === 0 ? (
        <StateMessage kind="empty" title="No fields extracted" />
      ) : (
        <dl className="m-0 divide-y divide-line-soft">
          {source.document.fields.map((field) => (
            <div key={field.key} className="grid gap-1 px-4 py-2.5 sm:grid-cols-[minmax(95px,0.62fr)_minmax(0,1fr)] sm:gap-3">
              <dt className="text-[12px] text-ink-2">{fieldLabel(field.key)}</dt>
              <dd className="m-0 min-w-0">
                <p className={`m-0 text-[13px] wrap-anywhere ${field.value === null ? "text-ink-3" : "font-medium"}`}>
                  {displayValue(field.value, currency)}
                </p>
                {field.citation ? <Citation source={source} citation={field.citation} quote /> : null}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </section>
  );
}

/** Aligns bank transaction fields in a table while retaining every field's source link. */
function Transactions({ source, currency }: { source: SourceLinks; currency: Intl.NumberFormat | null }) {
  const { transactions } = source.document;
  return (
    <section aria-labelledby="intake-transactions-title" className="border-t border-line-soft">
      <h3 id="intake-transactions-title" className="m-0 border-b border-line-soft px-4 py-2.5 text-[13px] font-semibold">
        Transactions <span className="ml-1 font-normal text-ink-2">{formatCount(transactions.length)}</span>
      </h3>
      {transactions.length === 0 ? (
        <StateMessage kind="empty" title="No transactions extracted" />
      ) : (
        <div className="overflow-x-auto" tabIndex={0} role="region" aria-label="Extracted bank transactions">
          <table className="w-full min-w-[490px] border-collapse text-left text-[12px]">
            <thead className="bg-surface-subtle">
              <tr>
                {INTAKE_TRANSACTION_KEYS.map((key) => (
                  <th key={key} scope="col" className="border-b border-line-soft px-3 py-2 font-medium text-ink-2">{fieldLabel(key)}</th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-line-soft">
              {transactions.map((transaction, index) => (
                <tr key={index} className="align-top">
                  {INTAKE_TRANSACTION_KEYS.map((key) => {
                    const field = transaction.fields.find((item) => item.key === key);
                    return (
                      <td key={key} className="min-w-[80px] px-3 py-2.5 wrap-anywhere">
                        <div className={field?.value != null ? "font-medium" : "text-ink-3"}>
                          {displayValue(field?.value ?? null, currency)}
                        </div>
                        {field?.citation ? <Citation source={source} citation={field.citation} /> : null}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

/** Loads a selected document and updates its detail with the exact persisted review response. */
export function IntakeDocumentView({
  documentId,
  selectedPage,
  onSelectPage,
  onReviewUpdate,
  autoFocus = true,
}: {
  documentId: string;
  selectedPage: number | undefined;
  onSelectPage: (page: number) => void;
  onReviewUpdate?: () => void;
  autoFocus?: boolean;
}) {
  const [detail, setDetail] = useState<Loadable<IntakeDocument>>(() => loading());
  const [attempt, setAttempt] = useState(0);
  const heading = useRef<HTMLHeadingElement | null>(null);
  const hasDocument = detail.data !== null;

  useEffect(() => {
    let current = true;
    setDetail(loading());
    getIntakeDocument(documentId).then(
      (document) => { if (current) setDetail(ready(document)); },
      (error: unknown) => { if (current) setDetail(failed(describeError(error))); },
    );
    return () => { current = false; };
  }, [documentId, attempt]);

  useEffect(() => {
    if (hasDocument && autoFocus) heading.current?.focus();
  }, [autoFocus, hasDocument]);

  if (detail.status === "error") {
    return (
      <StateMessage
        kind="error"
        title="Couldn’t open the document"
        detail={detail.error ?? undefined}
        action={<Button onClick={() => setAttempt((version) => version + 1)}>Retry</Button>}
        className="min-h-70 rounded-[10px] border border-card-border bg-paper"
      />
    );
  }
  if (!detail.data) {
    return <StateMessage kind="loading" title="Loading document…" className="min-h-70 rounded-[10px] border border-card-border bg-paper" />;
  }

  const document = detail.data;
  const page = selectedPage !== undefined && selectedPage <= document.page_count ? selectedPage : undefined;
  const source = { document, selectedPage: page, onSelectPage };
  const currency = currencyFormatter(document.fields);
  const structured = isStructuredIntakeMedia(document.media_type);
  const SourceIcon = structured ? Download : ExternalLink;
  const sourceLabel = structured ? "Download original" : page === undefined ? "Open original" : `Open original · page ${page}`;

  return (
    <div className="grid min-w-0 items-start gap-3 xl:grid-cols-[minmax(0,1fr)_minmax(260px,0.58fr)]">
      <article aria-labelledby="intake-document-title" className="min-w-0 rounded-[10px] border border-card-border bg-paper">
        <header className="flex flex-wrap items-start justify-between gap-3 border-b border-line-soft px-4 py-3.5">
          <div className="flex min-w-0 items-start gap-2.5">
            <FileText size={18} className="mt-0.5 shrink-0 text-ink-3" aria-hidden="true" />
            <div className="min-w-0">
              <h2 id="intake-document-title" ref={heading} tabIndex={-1} className="m-0 text-[16px] font-semibold leading-snug wrap-anywhere">{document.filename}</h2>
              <p className="m-0 mt-0.5 text-[11.5px] text-ink-2">
                {DOCUMENT_TYPE_LABEL[document.document_type]} · {intakeMediaLabel(document.media_type)} ·{" "}
                {structured ? null : `${document.page_count} ${document.page_count === 1 ? "page" : "pages"} · `}
                <time dateTime={document.created_at}>{formatDateTime(document.created_at)}</time>
              </p>
              <p className="m-0 mt-0.5 font-mono text-[11px] text-ink-2 wrap-anywhere">{document.model_version}</p>
            </div>
          </div>
          <a
            href={intakeSourceUrl(document, page)}
            download={structured ? document.filename : undefined}
            target={structured ? undefined : "_blank"}
            rel={structured ? undefined : "noopener noreferrer"}
            className="inline-flex min-h-8 items-center gap-1.5 rounded-[6px] border border-line-strong px-2 text-[12px] font-medium no-underline! hover:bg-hover"
          >
            {sourceLabel}
            <SourceIcon size={12} aria-hidden="true" />
          </a>
        </header>
        <ExtractedFields source={source} currency={currency} />
        {document.document_type === "bank_statement" ? <Transactions source={source} currency={currency} /> : null}
      </article>
      <IntakeReviewForm
        document={document}
        onUpdate={(latest) => {
          setDetail(ready(latest));
          onReviewUpdate?.();
        }}
      />
    </div>
  );
}
