/** Validates XLSX expansion and worksheet size before handing the archive to the reader. */
import { archiveMembers, expandArchiveMember, type ArchiveLimits } from "./zipArchive";

const MAX_ARCHIVE_BYTES = 4 * 1024 * 1024;
const MAX_EXPANDED_BYTES = 8 * 1024 * 1024;
const MAX_MEMBER_BYTES = 512 * 1024 - 1;
const MAX_ARCHIVE_MEMBERS = 128;
const MAX_ROWS = 20_000;
const MAX_COLUMNS = 128;
const MAX_SHEET_CELLS = 250_000;

const LIMITS: ArchiveLimits = {
  label: "XLSX",
  maxMembers: MAX_ARCHIVE_MEMBERS,
  maxMemberBytes: MAX_MEMBER_BYTES,
  maxExpandedBytes: MAX_EXPANDED_BYTES,
  limitMessage: "Workbook exceeds local extraction limits · export as CSV",
};

/** Checks worksheet coordinates as well as XML format before dense rows can be allocated. */
function checkWorksheetExtent(xml: string) {
  if (/<!\s*(DOCTYPE|ENTITY)\b/i.test(xml) || xml.includes("\0")) throw new Error("Unsupported workbook XML");
  if (!/<(?:[\w.-]+:)?worksheet[\s>]/.test(xml)) return;
  const document = new DOMParser().parseFromString(xml, "application/xml");
  if (document.querySelector("parsererror")) throw new Error("Could not read worksheet XML");

  let maxRows = 0;
  let maxColumns = 0;

  /** Includes a cell in the maximum dense rectangle the worksheet parser may allocate. */
  function addAddress(reference: string) {
    const matches = /^([A-Z]{1,3})([1-9][0-9]{0,6})$/.exec(reference);
    if (!matches) throw new Error("Unsupported worksheet cell address");
    const column = Array.from(matches[1]).reduce((value, letter) => 26 * value + letter.charCodeAt(0) - 64, 0);
    maxRows = Math.max(maxRows, Number(matches[2]));
    maxColumns = Math.max(maxColumns, column);
  }

  for (const dimension of document.getElementsByTagNameNS("*", "dimension")) {
    for (const reference of (dimension.getAttribute("ref") ?? "").split(":")) addAddress(reference);
  }
  for (const cell of document.getElementsByTagNameNS("*", "c")) addAddress(cell.getAttribute("r") ?? "");
  if (maxRows > MAX_ROWS || maxColumns > MAX_COLUMNS || maxRows * maxColumns > MAX_SHEET_CELLS) {
    throw new Error("Worksheet exceeds local row or column limits · export as CSV");
  }
}

/** Reads only the first worksheet and leaves formulas as Excel's recorded values. */
export async function readWorkbook(file: File) {
  if (file.size > MAX_ARCHIVE_BYTES) throw new Error("Workbook exceeds the 4 MB extraction limit · export as CSV");
  const bytes = await file.arrayBuffer();
  const members = archiveMembers(bytes, LIMITS);
  if (!members.some(({ path }) => path === "[Content_Types].xml")) throw new Error("XLSX workbook structure was not found");
  const decoder = new TextDecoder("utf-8", { fatal: true });
  for (const member of members) {
    const data = await expandArchiveMember(bytes, member, "XLSX");
    if (/\.(xml|rels)$/i.test(member.path)) checkWorksheetExtent(decoder.decode(data));
  }
  const { readSheet } = await import("read-excel-file/browser");
  return readSheet(bytes, 1, { parseNumber: (source) => source });
}
