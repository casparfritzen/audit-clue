/** Reference for the workbench's single-key navigation. */
import { X } from "lucide-react";
import { useEffect, useRef } from "react";

const SHORTCUTS = [
  ["/", "Search schemes"],
  ["j / k", "Move between schemes"],
  ["1–9", "Open a check"],
  ["[ / ]", "Switch exhibits"],
  ["c / e", "Switch to Checks or Entries"],
  ["f", "Widen or restore exhibit"],
  ["v", "Open Evidence"],
  ["d", "Switch theme"],
  ["?", "Show shortcuts"],
  ["Esc", "Close the active panel"],
];

/** Opens a keyboard-accessible modal and restores focus on close. */
export function KeyboardShortcuts({ onClose }: { onClose: () => void }) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    dialog.showModal();
    return () => dialog.close();
  }, []);

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby="workbench-shortcuts-title"
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      className="m-auto w-[min(420px,calc(100%-32px))] rounded-xl border border-card-border bg-paper p-5 text-ink shadow-[0_10px_30px_var(--color-shadow-pop)] backdrop:bg-backdrop/40"
    >
      <header className="mb-3 flex items-center justify-between gap-2">
        <h2 id="workbench-shortcuts-title" className="font-serif text-[25px]">Keyboard shortcuts</h2>
        <button type="button" aria-label="Close shortcuts" onClick={onClose} className="cursor-pointer rounded-md p-1.5 hover:bg-hover">
          <X size={16} aria-hidden="true" />
        </button>
      </header>
      <dl className="divide-y divide-line">
        {SHORTCUTS.map(([key, label]) => (
          <div key={key} className="flex items-center justify-between py-1.5 text-[13px]">
            <dt>{label}</dt>
            <dd><kbd className="rounded border border-line-strong px-1.5 py-0.5 font-mono text-[11px] text-ink-3">{key}</kbd></dd>
          </div>
        ))}
      </dl>
    </dialog>
  );
}
