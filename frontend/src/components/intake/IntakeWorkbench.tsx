/** Document intake shell with uploads, the review queue, and the Practice evidence case. */
import { ArrowLeft, ArrowRight, Files, FileText, FileUp, RefreshCw } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { ApiError, describeError, TransportError } from "../../api/client";
import {
  DOCUMENT_TYPE_LABEL,
  DOCUMENT_TYPES,
  INTAKE_FILE_ACCEPT,
  INTAKE_FILE_LABELS,
  listIntakeDocuments,
  loadPracticeIntakeDemo,
  uploadIntakeDocument,
  type IntakeDocumentSummary,
  type IntakeDocumentType,
} from "../../api/intake";
import { INTAKE_HASH, PRACTICE_CASE_HASH } from "../../config";
import { failed, loading, ready, type Loadable } from "../../state/loadable";
import { formatDateTime } from "../../utils/format";
import { Banner } from "../ui/Banner";
import { Button } from "../ui/Button";
import { StateMessage } from "../ui/StateMessage";
import { StatusBadge } from "../ui/StatusBadge";
import { IntakeDocumentView } from "./IntakeDocumentView";
import { IntakeFormatHelp } from "./IntakeFormatHelp";
import { REVIEW_STATUS } from "./IntakeReviewForm";
import { parsePracticeRoute, PracticeCaseWorkbench } from "./PracticeCaseWorkbench";

const CONTROL = "min-h-9 w-full rounded-[6px] border border-line-strong bg-paper px-2.5 text-[13px]";

type IntakeAction = "upload" | "practice";
type IntakeWrite =
  | { kind: "idle" }
  | { kind: "pending"; action: IntakeAction }
  | { kind: "error" | "unknown"; action: IntakeAction; message: string };

/** Reads the selected document and last cited page from a reloadable intake link. */
function readSelection(hash: string): { id: string; page: number | undefined } | null {
  const [path, query] = hash.split("?", 2);
  const id = path.slice(INTAKE_HASH.length + 1);
  if (!/^[a-f\d]+$/i.test(id)) return null;
  const page = Number(new URLSearchParams(query).get("page"));
  return { id, page: Number.isSafeInteger(page) && page > 0 ? page : undefined };
}

/** Builds a workbench link that preserves the original page when the user reloads. */
function selectionLink(id: string, page?: number): string {
  const path = `${INTAKE_HASH}/${encodeURIComponent(id)}`;
  return page === undefined ? path : `${path}?page=${page}`;
}

/** Lets the auditor submit a document or load both synthetic Practice documents. */
function UploadForm({
  onOpenDocument,
  onReconcile,
}: {
  onOpenDocument: (document: IntakeDocumentSummary) => void;
  onReconcile: () => void;
}) {
  const [write, setWrite] = useState<IntakeWrite>({ kind: "idle" });
  const [documentType, setDocumentType] = useState<IntakeDocumentType | "">("");
  const pending = write.kind === "pending";
  const uploading = pending && write.action === "upload";
  const loadingPractice = pending && write.action === "practice";

  /** Reloads the queue when a write may already have stored one or more documents. */
  function handleFailure(action: IntakeAction, error: unknown) {
    const unknown = error instanceof TransportError || (error instanceof ApiError && error.code === "malformed_response");
    setWrite({ kind: unknown ? "unknown" : "error", action, message: describeError(error) });
    if (unknown || action === "practice") onReconcile();
  }

  /** Waits for extraction and displays the exact server failure or unconfirmed status. */
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    const form = event.currentTarget;
    const file = new FormData(form).get("sourceFile");
    if (!documentType || !(file instanceof File)) return;

    setWrite({ kind: "pending", action: "upload" });
    try {
      const document = await uploadIntakeDocument(documentType, file);
      form.reset();
      setDocumentType("");
      setWrite({ kind: "idle" });
      onOpenDocument(document);
    } catch (error) {
      handleFailure("upload", error);
    }
  }

  /** Opens the invoice after the API confirms both documents were stored. */
  async function loadPractice() {
    if (pending) return;
    setWrite({ kind: "pending", action: "practice" });
    try {
      const { documents: [first, second] } = await loadPracticeIntakeDemo();
      setWrite({ kind: "idle" });
      onOpenDocument(first.document_type === "invoice" ? first : second);
    } catch (error) {
      handleFailure("practice", error);
    }
  }

  return (
    <section aria-labelledby="intake-upload-title" className="border-b border-line-soft p-4">
      <h2 id="intake-upload-title" className="m-0 text-[14px] font-semibold">Upload a document</h2>
      <form onSubmit={submit} onChange={() => {
        if ((write.kind === "error" || write.kind === "unknown") && write.action === "upload") {
          setWrite({ kind: "idle" });
        }
      }} className="mt-3">
        <fieldset disabled={pending} className="grid gap-3">
          <label className="grid gap-1 font-medium">
            Document type
            <select
              name="documentType"
              value={documentType}
              onChange={(event) => {
                const value = event.currentTarget.value;
                setDocumentType(DOCUMENT_TYPES.find((option) => option === value) ?? "");
              }}
              required
              className={CONTROL}
            >
              <option value="" disabled>Select a document type</option>
              {DOCUMENT_TYPES.map((type) => <option key={type} value={type}>{DOCUMENT_TYPE_LABEL[type]}</option>)}
            </select>
          </label>
          <label className="grid min-w-0 gap-1 font-medium">
            Source file
            <input
              name="sourceFile"
              type="file"
              accept={INTAKE_FILE_ACCEPT}
              aria-describedby="intake-file-types"
              required
              className="w-full min-w-0 cursor-pointer rounded-[6px] border border-line-strong text-[12px] font-normal file:mr-2 file:cursor-pointer file:border-0 file:border-r file:border-line-strong file:bg-surface-subtle file:px-2 file:py-2 file:font-medium"
            />
            <span id="intake-file-types" className="text-[11.5px] font-normal text-ink-2">{INTAKE_FILE_LABELS}</span>
          </label>
          <IntakeFormatHelp documentType={documentType} />
          <Button type="submit" variant="primary" icon={FileUp} busy={uploading}>
            {uploading ? "Extracting fields…" : "Upload and extract"}
          </Button>
        </fieldset>
      </form>
      <Button icon={Files} busy={loadingPractice} disabled={pending} onClick={loadPractice} className="mt-2 w-full">
        {loadingPractice ? "Loading Practice demo…" : "Load Practice demo"}
      </Button>
      <span role="status" className="sr-only">{loadingPractice ? "Extracting the Practice invoice and bank statement." : ""}</span>
      {write.kind === "error" || write.kind === "unknown" ? (
        <Banner
          tone={write.kind === "unknown" ? "warn" : "bad"}
          title={`${write.action === "practice" ? "Practice demo" : "Upload"} ${write.kind === "unknown" ? "status unknown" : "failed"}`}
          className="mt-3"
        >
          <p className="m-0">{write.message}</p>
          {write.action === "practice" || write.kind === "unknown" ? (
            <p className="m-0 mt-1">Check the review queue for any files already stored.</p>
          ) : null}
        </Banner>
      ) : null}
    </section>
  );
}

/** Displays stored documents and their current review status in API order. */
function DocumentQueue({
  queue,
  selectedId,
  refresh,
}: {
  queue: Loadable<IntakeDocumentSummary[]>;
  selectedId: string | undefined;
  refresh: () => void;
}) {
  return (
    <section aria-labelledby="intake-queue-title">
      <div className="flex items-center justify-between gap-2 border-b border-line-soft px-4 py-2">
        <h2 id="intake-queue-title" className="m-0 text-[14px] font-semibold">Review queue</h2>
        <Button size="sm" variant="ghost" icon={RefreshCw} busy={queue.status === "loading"} onClick={refresh}>
          Refresh
        </Button>
      </div>
      {queue.status === "error" ? (
        <Banner tone="bad" title="Couldn’t load the queue" className="m-2">{queue.error}</Banner>
      ) : null}
      {queue.data === null && queue.status === "loading" ? (
        <StateMessage kind="loading" title="Loading documents…" />
      ) : queue.data?.length === 0 && queue.status === "ready" ? (
        <StateMessage kind="empty" title="No documents uploaded" />
      ) : queue.data ? (
        <ul aria-label="Uploaded documents" className="m-0 max-h-[39vh] list-none overflow-y-auto p-1.5">
          {queue.data.map((document) => {
            const isCurrent = document.document_id === selectedId;
            return (
              <li key={document.document_id}>
                <a
                  href={selectionLink(document.document_id)}
                  aria-current={isCurrent ? "page" : undefined}
                  className={`flex min-w-0 items-start gap-2 rounded-[6px] px-2.5 py-2 no-underline! hover:bg-hover ${isCurrent ? "bg-selected" : ""}`}
                >
                  <FileText size={15} className="mt-0.5 shrink-0 text-ink-3" aria-hidden="true" />
                  <div className="grid min-w-0 gap-1">
                    <span className="text-[13px] font-medium wrap-anywhere">{document.filename}</span>
                    <span className="text-[11.5px] text-ink-2">
                      {DOCUMENT_TYPE_LABEL[document.document_type]} · {formatDateTime(document.created_at)}
                    </span>
                    <StatusBadge semantic={document.review ? REVIEW_STATUS[document.review.decision] : REVIEW_STATUS.pending} />
                  </div>
                </a>
              </li>
            );
          })}
        </ul>
      ) : null}
    </section>
  );
}

/** Coordinates the queue with uploads, selected files, and saved review events. */
function IntakeDocuments({ hash }: { hash: string }) {
  const selected = readSelection(hash);
  const [queue, setQueue] = useState<Loadable<IntakeDocumentSummary[]>>(() => loading());
  const [queueVersion, setQueueVersion] = useState(0);
  const [uploadVersion, setUploadVersion] = useState(0);

  useEffect(() => {
    let current = true;
    setQueue((previous) => loading(previous.data));
    listIntakeDocuments().then(
      (documents) => { if (current) setQueue(ready(documents)); },
      (error: unknown) => { if (current) setQueue((previous) => failed(describeError(error), previous.data)); },
    );
    return () => { current = false; };
  }, [queueVersion]);

  /** Asks the server for an up-to-date queue without discarding an open document. */
  function refreshQueue() {
    setQueueVersion((version) => version + 1);
  }

  /** Opens a stored document, including after the same document has been loaded again. */
  function openStoredDocument(document: IntakeDocumentSummary) {
    const currentHash = window.location.hash;
    if (currentHash !== INTAKE_HASH && !currentHash.startsWith(`${INTAKE_HASH}/`)) return;
    if (parsePracticeRoute(currentHash)) return;
    if (document.document_id === readSelection(currentHash)?.id) setUploadVersion((version) => version + 1);
    window.location.hash = selectionLink(document.document_id);
    refreshQueue();
  }

  return (
    <main className="mx-auto grid max-w-[1440px] items-start gap-3 px-3 pb-4 md:grid-cols-[260px_minmax(0,1fr)] md:px-5">
      <aside aria-label="Upload and review queue" className="min-w-0 rounded-[10px] border border-card-border bg-paper md:sticky md:top-3">
        <div className="border-b border-line-soft p-4">
          <a href={PRACTICE_CASE_HASH} className="flex min-h-9 items-center justify-between gap-2 rounded-[6px] border border-line-strong px-2.5 text-[13px] font-medium no-underline! hover:bg-hover">
            Practice evidence case
            <ArrowRight size={14} aria-hidden="true" />
          </a>
        </div>
        <UploadForm onOpenDocument={openStoredDocument} onReconcile={refreshQueue} />
        <DocumentQueue queue={queue} selectedId={selected?.id} refresh={refreshQueue} />
      </aside>
      {selected ? (
        <IntakeDocumentView
          key={`${selected.id}:${uploadVersion}`}
          documentId={selected.id}
          selectedPage={selected.page}
          onSelectPage={(page) => { window.location.hash = selectionLink(selected.id, page); }}
          onReviewUpdate={refreshQueue}
        />
      ) : (
        <StateMessage
          kind="empty"
          title="No document selected"
          detail="Upload a document or open one from the review queue."
          className="min-h-70 rounded-[10px] border border-card-border bg-paper"
        />
      )}
    </main>
  );
}

/** Presents the intake header and dispatches to a saved document or a Practice case route. */
export default function IntakeWorkbench({ hash }: { hash: string }) {
  const practiceRoute = parsePracticeRoute(hash);
  return (
    <div className="h-dvh overflow-y-auto bg-canvas text-ink">
      <header className="mx-auto flex max-w-[1440px] flex-wrap items-center justify-between gap-2 px-3 py-3.5 md:px-5">
        <div className="flex items-center gap-2">
          <span className="h-[17px] w-[17px] shrink-0 rounded-[4px] bg-ink" aria-hidden="true" />
          <span className="text-[13px] font-semibold">Audit Clue</span>
          <span aria-hidden="true" className="text-ink-3">/</span>
          <h1 className="m-0 text-[13px] font-medium">Document intake</h1>
        </div>
        <a href={practiceRoute ? INTAKE_HASH : "#"} className="inline-flex min-h-7 items-center gap-1.5 rounded-[6px] px-2 text-[12px] no-underline! hover:bg-btn-secondary">
          <ArrowLeft size={13} aria-hidden="true" />
          {practiceRoute ? "Back to document intake" : "Back to investigation"}
        </a>
      </header>
      {practiceRoute ? <PracticeCaseWorkbench route={practiceRoute} /> : <IntakeDocuments hash={hash} />}
    </div>
  );
}
