/**
 * Reads the embedded text layer of a PDF in the browser with pdf.js, for case intake.
 * Nothing is uploaded. Scanned PDFs without a text layer return empty text, and the
 * caller keeps them as source only. Page and character limits bound CPU and memory.
 */
import { getDocument, GlobalWorkerOptions } from "pdfjs-dist";
import type { TextItem } from "pdfjs-dist/types/src/display/api";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";

const MAX_PAGES = 200;
const MAX_TEXT_CHARS = 512 * 1024;

GlobalWorkerOptions.workerSrc = workerUrl;

export interface PdfText {
  text: string;
  pages: number;
  pagesRead: number;
  truncated: boolean;
}

/** Joins one page's text runs, keeping the line breaks pdf.js reports. */
function pageText(items: readonly unknown[]): string {
  let text = "";
  for (const item of items) {
    if (typeof item !== "object" || item === null || !("str" in item)) continue;
    const { str, hasEOL } = item as TextItem;
    text += str + (hasEOL ? "\n" : "");
  }
  return text.replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
}

/** Extracts text page by page until the page or character limit is reached. */
export async function readPdfText(file: File): Promise<PdfText> {
  const task = getDocument({
    data: new Uint8Array(await file.arrayBuffer()),
    disableFontFace: true,
    enableXfa: false,
    stopAtErrors: false,
    useWorkerFetch: false,
  });
  try {
    const pdf = await task.promise;
    const limit = Math.min(pdf.numPages, MAX_PAGES);
    const parts: string[] = [];
    let length = 0;
    let pagesRead = 0;
    for (let number = 1; number <= limit && length < MAX_TEXT_CHARS; number += 1) {
      const page = await pdf.getPage(number);
      const text = pageText((await page.getTextContent()).items);
      page.cleanup();
      pagesRead = number;
      if (!text) continue;
      parts.push(text);
      length += text.length + 2;
    }
    const joined = parts.join("\n\n");
    return {
      text: joined.slice(0, MAX_TEXT_CHARS),
      pages: pdf.numPages,
      pagesRead,
      truncated: pagesRead < pdf.numPages || joined.length > MAX_TEXT_CHARS,
    };
  } finally {
    await task.destroy();
  }
}
