/**
 * Reads classic (non-ZIP64, unencrypted) ZIP archives in the browser with hard size bounds.
 * Used by the XLSX reader and by case intake, which expands a records bundle such as
 * `records.zip` into its member files before each one is validated and extracted.
 */

export interface ArchiveMember {
  path: string;
  method: number;
  offset: number;
  compressed: number;
  expanded: number;
}

export interface ArchiveLimits {
  /** Names the archive kind in error messages, for example "XLSX" or "ZIP". */
  label: string;
  maxMembers: number;
  maxMemberBytes: number;
  maxExpandedBytes: number;
  /** Message shown when a member or the total expanded size exceeds its limit. */
  limitMessage: string;
}

/** Checks every central-directory entry against its local header and the given bounds. */
export function archiveMembers(bytes: ArrayBuffer, limits: ArchiveLimits): ArchiveMember[] {
  const { label } = limits;
  const view = new DataView(bytes);
  const end = bytes.byteLength - 22;
  if (end < 20 || view.getUint32(end, true) !== 0x06054b50 ||
      view.getUint16(end + 20, true) !== 0 || view.getUint32(end + 4, true) !== 0 ||
      view.getUint32(end - 20, true) === 0x07064b50) {
    throw new Error(`Unsupported ${label} archive structure`);
  }

  const count = view.getUint16(end + 8, true);
  const directory = view.getUint32(end + 16, true);
  if (!count || count !== view.getUint16(end + 10, true) || directory + view.getUint32(end + 12, true) !== end) {
    throw new Error(`Invalid ${label} central directory`);
  }
  if (count > limits.maxMembers) throw new Error(limits.limitMessage);

  const parser = new TextDecoder("utf-8", { fatal: true });
  const items: ArchiveMember[] = [];
  const paths = new Set<string>();
  let cursor = directory;
  let total = 0;
  for (let index = 0; index < count; index += 1) {
    if (cursor + 46 > end || view.getUint32(cursor, true) !== 0x02014b50) throw new Error(`Invalid ${label} member`);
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
        (method !== 0 && method !== 8)) throw new Error(`Invalid or encrypted ${label} member`);
    if (expanded > limits.maxMemberBytes || total > limits.maxExpandedBytes) throw new Error(limits.limitMessage);
    const path = parser.decode(new Uint8Array(bytes, cursor + 46, pathBytes));
    const localPathBytes = view.getUint16(local + 26, true);
    const offset = local + 30 + localPathBytes + view.getUint16(local + 28, true);
    if (offset + compressed > directory || localPathBytes !== pathBytes ||
        parser.decode(new Uint8Array(bytes, local + 30, localPathBytes)) !== path ||
        (method === 0 && compressed !== expanded) || (method === 8 && expanded === 0) ||
        !/^[a-z\d_./[\]-]+$/i.test(path) || path.startsWith("/") ||
        path.split("/").some((part) => part === ".." || part === "__proto__") || paths.has(path)) {
      throw new Error(`Invalid ${label} member bounds`);
    }
    items.push({ path, method, offset, compressed, expanded });
    paths.add(path);
    cursor = next;
  }

  if (cursor !== end) throw new Error(`Invalid ${label} central directory`);
  const sorted = [...items].sort((left, right) => left.offset - right.offset);
  if (sorted.some((member, index) => index > 0 && sorted[index - 1].offset + sorted[index - 1].compressed > member.offset)) {
    throw new Error(`${label} members overlap`);
  }
  return items;
}

/** Expands one member and confirms the actual size equals the declared directory size. */
export async function expandArchiveMember(bytes: ArrayBuffer, member: ArchiveMember, label: string): Promise<Uint8Array<ArrayBuffer>> {
  const compressed = new Uint8Array(bytes, member.offset, member.compressed);
  if (member.method === 0) return compressed;
  const reader = new Blob([compressed]).stream().pipeThrough(new DecompressionStream("deflate-raw")).getReader();
  const unpacked = new Uint8Array(member.expanded);
  let offset = 0;

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      if (offset + value.length > unpacked.length) throw new Error(`${label} expanded size does not match its directory`);
      unpacked.set(value, offset);
      offset += value.length;
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
  if (offset !== unpacked.length) throw new Error(`${label} member is incomplete`);
  return unpacked;
}
