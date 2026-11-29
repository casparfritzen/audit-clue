/**
 * Popover behaviour shared by the new-case selects (fiscal year end, currency, file type):
 * one open popover at a time, closed by an outside press or Escape, with focus returned to its trigger.
 */
import { useCallback, useEffect, useRef, useState, type KeyboardEvent, type RefObject } from "react";

export interface Popover<T extends HTMLElement> {
  open: boolean;
  setOpen: (open: boolean) => void;
  toggle: () => void;
  /** Wraps the trigger and the popover body; presses inside it keep the popover open. */
  rootRef: RefObject<T | null>;
  /** The button that opens the popover; it regains focus when the popover closes by keyboard. */
  triggerRef: RefObject<HTMLButtonElement | null>;
}

/** Tracks one popover's open state and closes it on outside pointer presses or Escape. */
export function usePopover<T extends HTMLElement = HTMLDivElement>(): Popover<T> {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<T>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    /** Closes when a press lands outside the trigger and popover body. */
    function onPointerDown(event: PointerEvent) {
      if (event.target instanceof Node && rootRef.current?.contains(event.target)) return;
      setOpen(false);
    }
    /** Closes on Escape and returns focus to the trigger without closing the whole flow. */
    function onKeyDown(event: globalThis.KeyboardEvent) {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      setOpen(false);
      triggerRef.current?.focus();
    }
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown, true);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown, true);
    };
  }, [open]);

  const toggle = useCallback(() => setOpen((value) => !value), []);
  return { open, setOpen, toggle, rootRef, triggerRef };
}

/** Moves focus between a popover's enabled buttons with the arrow, Home and End keys. */
export function moveFocusInList(event: KeyboardEvent<HTMLElement>, columns = 1) {
  const steps: Record<string, number> = { ArrowDown: columns, ArrowUp: -columns, ArrowRight: 1, ArrowLeft: -1 };
  if (columns === 1) {
    delete steps.ArrowRight;
    delete steps.ArrowLeft;
  }
  const items = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>("button[data-item]:not(:disabled)"));
  if (!items.length) return;
  const current = items.indexOf(document.activeElement as HTMLButtonElement);
  let next: number | null = null;
  if (event.key in steps) next = current < 0 ? 0 : Math.min(items.length - 1, Math.max(0, current + steps[event.key]));
  else if (event.key === "Home") next = 0;
  else if (event.key === "End") next = items.length - 1;
  if (next === null) return;
  event.preventDefault();
  items[next].focus();
}

/** Focuses the selected item (or the first) once a popover has rendered. */
export function focusSelected(container: HTMLElement | null) {
  const target = container?.querySelector<HTMLButtonElement>("button[data-item][data-selected='true']")
    ?? container?.querySelector<HTMLButtonElement>("button[data-item]");
  target?.focus();
}
