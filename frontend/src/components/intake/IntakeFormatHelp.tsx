/** Field keys and input shapes for deterministic invoice and bank statement imports. */
import { INTAKE_FIELD_KEYS, INTAKE_TRANSACTION_KEYS, type IntakeDocumentType } from "../../api/intake";

/** Explains how to prepare structured files for the selected document type. */
export function IntakeFormatHelp({ documentType }: { documentType: IntakeDocumentType | "" }) {
  const bank = documentType === "bank_statement";

  return (
    <details className="text-[11.5px] leading-relaxed text-ink-2">
      <summary className="cursor-pointer font-medium text-ink">Structured file format</summary>
      <div className="mt-1.5 grid gap-1.5">
        <p className="m-0">
          Use field keys as headers in UTF-8 CSV or single-sheet XLSX.
          {bank ? " Use one row per transaction and keep repeated statement values consistent."
            : documentType === "invoice" ? " Use one data row per invoice file." : ""}
        </p>
        <p className="m-0">
          In JSON, use a <code>fields</code> object
          {bank ? <> for statement fields and an optional <code>transactions</code> array of objects.</> : "."}
        </p>
        {documentType ? (
          <div>
            <p className="m-0 font-medium">{bank ? "Statement keys" : "Invoice keys"}</p>
            <code className="block wrap-anywhere">{INTAKE_FIELD_KEYS[documentType].join(", ")}</code>
          </div>
        ) : <p className="m-0">Select a document type to see its field keys.</p>}
        {bank ? (
          <div>
            <p className="m-0 font-medium">Transaction keys</p>
            <code className="block wrap-anywhere">{INTAKE_TRANSACTION_KEYS.join(", ")}</code>
          </div>
        ) : null}
        <p className="m-0">
          Use <code>YYYY-MM-DD</code> date text and signed integers for amounts in minor units. Leave missing values blank or use JSON <code>null</code>.
        </p>
      </div>
    </details>
  );
}
