/** Validates XLSX expansion and worksheet size before handing the archive to the reader. */
const MAX_ARCHIVE_BYTES = 4 * 1024 * 1024;
const MAX_EXPANDED_BYTES = 8 * 1024 * 1024;
const MAX_MEMBER_BYTES = 512 * 1024 - 1;
const MAX_ARCHIVE_MEMBERS = 128;
const MAX_ROWS = 20_000;
const MAX_COLUMNS = 128;
const MAX_SHEET_CELLS = 250_000;

interface ArchiveMember {
  path: string;
  method: number;
  offset: number;
  compressed: number;
  expanded: number;
}

/** Checks classic ZIP member bounds and uses the same directory the XLSX reader consumes. */
function workbookMembers(bytes: ArrayBuffer): ArchiveMember[] {
  const view = new DataView(bytes);
  const end = bytes.byteLength - 22;
  if (end < 20 || view.getUint32(end, true) !== 0x06054b50 ||
      view.getUint16(end + 20, true) !== 0 || view.getUint32(end + 4, true) !== 0 ||
      view.getUint32(end - 20, true) === 0x07064b50) {
    throw new Error("Unsupported XLSX archive structure");
  }

  const count = view.getUint16(end + 8, true);
  const directory = view.getUint32(end + 16, true);
  if (!count || count > MAX_ARCHIVE_MEMBERS || count !== view.getUint16(end + 10, true) ||
      directory + view.getUint32(end + 12, true) !== end) {
    throw new Error("Invalid XLSX central directory");
  }

  const parser = new TextDecoder("utf-8", { fatal: true });
  const items: ArchiveMember[] = [];
  const paths = new Set<string>();
  let cursor = directory;
  let total = 0;
  for (let index = 0; index < count; index += 1) {
    if (cursor + 46 > end || view.getUint32(cursor, true) !== 0x02014b50) throw new Error("Invalid XLSX member");
    const method = view.getUint16(cursor + 10, true);
    const compressed = view.getUint32(cursor + 20, true);
    const expanded = view.getUint32(cursor + 24, true);
    const pathBytes = view.getUint16(cursor + 28, true);
    const extraBytes = view.getUint16(cursor + 30, true);
    const commentBytes = view.getUint16(cursor + 32, true);
    const local = view.getUint32(cursor + 42, true);
    const next = cursor + 46 + pathBytes + extraBytes + commentBytes;
    total += expanded;
    if (next > end || local + 30 > directory || view.getUint32(local, true) !== 0x04034b50 ||
        view.getUint16(cursor + 8, true) & 1 || view.getUint16(local + 8, true) !== method ||
        (method !== 0 && method !== 8)) throw new Error("Invalid or encrypted XLSX member");
    if (expanded > MAX_MEMBER_BYTES || total > MAX_EXPANDED_BYTES) throw new Error("Workbook exceeds local extraction limits · export as CSV");
    const path = parser.decode(new Uint8Array(bytes, cursor + 46, pathBytes));
    const localPathBytes = view.getUint16(local + 26, true);
    const offset = local + 30 + localPathBytes + view.getUint16(local + 28, true);
    if (offset + compressed > directory || localPathBytes !== pathBytes ||
        parser.decode(new Uint8Array(bytes, local + 30, localPathBytes)) !== path ||
        (method === 0 && compressed !== expanded) || (method === 8 && expanded === 0) ||
        !/^[a-z\d_./[\]-]+$/i.test(path) || path.startsWith("/") ||
        path.split("/").some((part) => part === ".." || part === "__proto__") || paths.has(path)) {
      throw new Error("Invalid XLSX member bounds");
    }
    items.push({ path, method, offset, compressed, expanded });
    paths.add(path);
    cursor = next;
  }

  if (cursor !== end || !paths.has("[Content_Types].xml")) throw new Error("XLSX workbook structure was not found");
  const sorted = items.sort((left, right) => left.offset - right.offset);
  if (sorted.some((member, index) => index > 0 && sorted[index - 1].offset + sorted[index - 1].compressed > member.offset)) {
    throw new Error("XLSX members overlap");
  }
  return items;
}

/** Confirms actual expanded bytes never exceed the declared ZIP member size. */
async function expandMember(bytes: ArrayBuffer, member: ArchiveMember): Promise<Uint8Array> {
  const compressed = new Uint8Array(bytes, member.offset, member.compressed);
  if (member.method === 0) return compressed;
  const reader = new Blob([compressed]).stream().pipeThrough(new DecompressionStream("deflate-raw")).getReader();
  const unpacked = new Uint8Array(member.expanded);
  let offset = 0;

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      if (offset + value.length > unpacked.length) throw new Error("XLSX expanded size does not match its directory");
      unpacked.set(value, offset);
      offset += value.length;
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
  if (offset !== unpacked.length) throw new Error("XLSX member is incomplete");
  return unpacked;
}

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
  const members = workbookMembers(bytes);
  const decoder = new TextDecoder("utf-8", { fatal: true });
  for (const member of members) {
    const data = await expandMember(bytes, member);
    if (/\.(xml|rels)$/i.test(member.path)) checkWorksheetExtent(decoder.decode(data));
  }
  const { readSheet } = await import("read-excel-file/browser");
  return readSheet(bytes, 1, { parseNumber: (source) => source });
}
