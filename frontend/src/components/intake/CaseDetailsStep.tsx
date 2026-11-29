/**
 * New case step 1: client entity, fiscal year end (month/year popover), reporting currency
 * (listbox popover) and an optional engagement reference.
 */
import { Calendar, Check, ChevronDown, ChevronLeft, ChevronRight, ChevronUp } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { ImportedCase } from "../../state/caseIntake";
import { focusSelected, moveFocusInList, usePopover } from "./usePopover";

export type CaseDetailsValue = Pick<ImportedCase, "client" | "fye" | "currency" | "refNo">;

export const CURRENCIES = [
  ["USD", "US dollar"],
  ["EUR", "Euro"],
  ["GBP", "Pound sterling"],
  ["CHF", "Swiss franc"],
] as const;

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const YEAR_SPAN = { before: 7, count: 12 } as const;

/** Returns the last calendar day of a month as an ISO date. */
function monthEnd(year: number, monthIndex: number): string {
  const day = new Date(year, monthIndex + 1, 0).getDate();
  return `${year}-${String(monthIndex + 1).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
}

/** Formats an ISO fiscal year end as "31 December 2025". */
function fyeLabel(fye: string): string {
  const [year, month, day] = fye.split("-").map(Number);
  const monthName = new Date(year, month - 1, 1).toLocaleDateString("en-GB", { month: "long" });
  return `${day} ${monthName} ${year}`;
}

/** Month grid with a year-range mode; choosing a month sets the fiscal year end to its last day. */
function FiscalYearSelect({ value, onChange }: { value: string; onChange: (fye: string) => void }) {
  const popover = usePopover<HTMLDivElement>();
  const [selectedYear, selectedMonth] = value.split("-").map(Number);
  const [year, setYear] = useState(selectedYear);
  const [mode, setMode] = useState<"month" | "year">("month");
  const grid = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (popover.open) focusSelected(grid.current);
  }, [popover.open, mode]);

  /** Opens on the selected year in month mode. */
  function toggle() {
    if (!popover.open) {
      setYear(selectedYear);
      setMode("month");
    }
    popover.toggle();
  }

  const step = mode === "year" ? YEAR_SPAN.count : 1;
  const firstYear = year - YEAR_SPAN.before;
  return (
    <div className="nc-field nc-pop-root" ref={popover.rootRef}>
      <span className="nc-label" id="nc-fye-label">Fiscal year end</span>
      <button type="button" ref={popover.triggerRef} className="nc-select" data-open={popover.open}
        aria-haspopup="dialog" aria-expanded={popover.open} aria-labelledby="nc-fye-label nc-fye-value" onClick={toggle}>
        <Calendar size={15} className="nc-select-icon" aria-hidden="true" />
        <span className="nc-select-value" id="nc-fye-value">{fyeLabel(value)}</span>
        <ChevronDown size={14} className="nc-select-chevron" aria-hidden="true" />
      </button>
      {popover.open && (
        <div className="nc-popover nc-fye-popover" role="dialog" aria-label="Choose fiscal year end">
          <div className="nc-fye-head">
            <button type="button" className="nc-fye-nav" aria-label={mode === "year" ? "Earlier years" : "Previous year"}
              onClick={() => setYear((current) => current - step)}><ChevronLeft size={16} aria-hidden="true" /></button>
            <button type="button" className="nc-fye-mode nc-mono" data-on={mode === "year"} aria-expanded={mode === "year"}
              aria-label={mode === "year" ? "Back to months" : "Choose a year"}
              onClick={() => setMode((current) => current === "year" ? "month" : "year")}>
              {mode === "year" ? `${firstYear} – ${firstYear + YEAR_SPAN.count - 1}` : year}
              {mode === "year" ? <ChevronUp size={13} aria-hidden="true" /> : <ChevronDown size={13} aria-hidden="true" />}
            </button>
            <button type="button" className="nc-fye-nav" aria-label={mode === "year" ? "Later years" : "Next year"}
              onClick={() => setYear((current) => current + step)}><ChevronRight size={16} aria-hidden="true" /></button>
          </div>
          <div className="nc-fye-grid" ref={grid} onKeyDown={(event) => moveFocusInList(event, 4)}>
            {mode === "month"
              ? MONTHS.map((label, index) => {
                  const on = year === selectedYear && index === selectedMonth - 1;
                  return (
                    <button type="button" key={label} data-item data-selected={on} aria-pressed={on} className="nc-fye-cell"
                      aria-label={`${new Date(year, index, 1).toLocaleDateString("en-GB", { month: "long" })} ${year}`}
                      onClick={() => {
                        onChange(monthEnd(year, index));
                        popover.setOpen(false);
                        popover.triggerRef.current?.focus();
                      }}>{label}</button>
                  );
                })
              : Array.from({ length: YEAR_SPAN.count }, (_, index) => {
                  const option = firstYear + index;
                  const on = option === selectedYear;
                  return (
                    <button type="button" key={option} data-item data-selected={on} aria-pressed={on} className="nc-fye-cell nc-mono"
                      onClick={() => { setYear(option); setMode("month"); }}>{option}</button>
                  );
                })}
          </div>
        </div>
      )}
    </div>
  );
}

/** Currency listbox: mono code, name and a check on the selected row. */
function CurrencySelect({ value, onChange }: { value: string; onChange: (code: string) => void }) {
  const popover = usePopover<HTMLDivElement>();
  const list = useRef<HTMLDivElement>(null);
  const name = CURRENCIES.find(([code]) => code === value)?.[1] ?? "";

  useEffect(() => {
    if (popover.open) focusSelected(list.current);
  }, [popover.open]);

  return (
    <div className="nc-field nc-pop-root" ref={popover.rootRef}>
      <span className="nc-label" id="nc-currency-label">Reporting currency</span>
      <button type="button" ref={popover.triggerRef} className="nc-select" data-open={popover.open}
        aria-haspopup="listbox" aria-expanded={popover.open} aria-labelledby="nc-currency-label nc-currency-value"
        onClick={popover.toggle}
        onKeyDown={(event) => {
          if (event.key === "ArrowDown" && !popover.open) {
            event.preventDefault();
            popover.setOpen(true);
          }
        }}>
        <span className="nc-mono nc-currency-code">{value}</span>
        <span className="nc-select-value nc-select-name" id="nc-currency-value">{name}</span>
        {popover.open ? <ChevronUp size={14} className="nc-select-chevron" aria-hidden="true" />
          : <ChevronDown size={14} className="nc-select-chevron" aria-hidden="true" />}
      </button>
      {popover.open && (
        <div className="nc-popover nc-currency-popover" role="listbox" aria-labelledby="nc-currency-label" ref={list}
          onKeyDown={(event) => moveFocusInList(event)}>
          {CURRENCIES.map(([code, label]) => {
            const on = code === value;
            return (
              <button type="button" role="option" aria-selected={on} key={code} data-item data-selected={on} className="nc-option"
                onClick={() => {
                  onChange(code);
                  popover.setOpen(false);
                  popover.triggerRef.current?.focus();
                }}>
                <span className="nc-mono nc-option-code">{code}</span>
                <span className="nc-option-name">{label}</span>
                {on ? <Check size={14} aria-hidden="true" /> : <span className="nc-option-check" aria-hidden="true" />}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

/** Renders the engagement form; submitting it advances to the Evidence step. */
export function CaseDetailsStep({ details, onChange, onContinue }: {
  details: CaseDetailsValue;
  onChange: (next: CaseDetailsValue) => void;
  onContinue: () => void;
}) {
  return (
    <section className="nc-details nc-enter">
      <div className="nc-heading">
        <h1 id="new-case-title" tabIndex={-1}>Start a new case</h1>
        <p>Name the engagement. You'll add the ledger, corporate records and supporting documents next.</p>
      </div>
      <form className="nc-card nc-form" id="nc-details-form" onSubmit={(event) => {
        event.preventDefault();
        onContinue();
      }}>
        <label className="nc-field">
          <span className="nc-label">Client entity</span>
          <input className="nc-input" placeholder="e.g. Anron Manufacturing, Inc." value={details.client} maxLength={160} required
            onChange={(event) => onChange({ ...details, client: event.currentTarget.value })} />
        </label>
        <div className="nc-form-grid">
          <FiscalYearSelect value={details.fye} onChange={(fye) => onChange({ ...details, fye })} />
          <CurrencySelect value={details.currency} onChange={(currency) => onChange({ ...details, currency })} />
        </div>
        <label className="nc-field">
          <span className="nc-label">Engagement reference <span className="nc-optional">optional</span></span>
          <input className="nc-input nc-mono" placeholder="e.g. ENG-2026-014" value={details.refNo} maxLength={128}
            onChange={(event) => onChange({ ...details, refNo: event.currentTarget.value })} />
        </label>
      </form>
    </section>
  );
}
