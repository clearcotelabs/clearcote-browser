/**
 * Unpack a `.tar.xz` archive without the system `xz` binary.
 *
 * WHY THIS EXISTS. The Linux browser ships as `.tar.xz`. GNU `tar -xf` hands `.xz` to an external `xz`
 * program, and slim images leave `xz-utils` out (Debian/Ubuntu `-slim`, OpenClaw's official Gateway image),
 * so `tar` dies with "xz: Cannot exec: No such file or directory" and the first launch fails. download.ts
 * still tries the system `tar` first (fast, native) and falls back to this module when it fails.
 *
 * Decompression is xz-decompress (MIT; a WebAssembly build of xz-embedded, which is public domain): pure
 * JS + WASM, no native addon, no install script. The tar reader below is ours, kept small on purpose: it
 * only ever reads our own release archives, which download.ts has already checked against their pinned
 * SHA-256. It still refuses an entry that would land outside the target folder.
 *
 * Handled: regular files (mode kept), directories, symlinks, hard links, GNU long names (`L`/`K`) and
 * PAX extended headers (`x`: path, linkpath, size). Global PAX headers (`g`) are skipped.
 */
import { createReadStream, linkSync, mkdirSync, symlinkSync } from "node:fs";
import { chmod, open, rm, type FileHandle } from "node:fs/promises";
import path from "node:path";
import { Readable } from "node:stream";
import type { ReadableStream as WebReadableStream } from "node:stream/web";

const BLOCK = 512;

type XzModule = { XzReadableStream: new (s: WebReadableStream<Uint8Array>) => WebReadableStream<Uint8Array> };

async function xzStream(archive: string): Promise<WebReadableStream<Uint8Array>> {
  // CommonJS (UMD) package: its export may arrive as the namespace or as `default`, depending on the loader.
  const mod = (await import("xz-decompress")) as unknown as XzModule & { default?: XzModule };
  const XzReadableStream = mod.XzReadableStream ?? mod.default?.XzReadableStream;
  if (!XzReadableStream) throw new Error("xz-decompress did not export XzReadableStream");
  return new XzReadableStream(Readable.toWeb(createReadStream(archive)) as WebReadableStream<Uint8Array>);
}

/** Read a NUL-terminated string field. */
function field(buf: Buffer, start: number, length: number): string {
  const raw = buf.subarray(start, start + length);
  const end = raw.indexOf(0);
  return raw.subarray(0, end < 0 ? raw.length : end).toString("utf8");
}

/** Read a numeric field: octal text, or GNU base-256 when the high bit of the first byte is set. */
function numeric(buf: Buffer, start: number, length: number): number {
  if (buf[start]! & 0x80) {
    let n = buf[start]! & 0x7f;
    for (let i = start + 1; i < start + length; i++) n = n * 256 + buf[i]!;
    return n;
  }
  const text = field(buf, start, length).trim();
  return text ? parseInt(text, 8) : 0;
}

/** Parse PAX "len key=value\n" records. */
function paxRecords(data: Buffer): Record<string, string> {
  const out: Record<string, string> = {};
  let at = 0;
  while (at < data.length) {
    const space = data.indexOf(0x20, at);
    if (space < 0) break;
    const len = parseInt(data.subarray(at, space).toString("utf8"), 10);
    if (!Number.isFinite(len) || len <= 0) break;
    const record = data.subarray(space + 1, at + len - 1).toString("utf8"); // drop the trailing \n
    const eq = record.indexOf("=");
    if (eq > 0) out[record.slice(0, eq)] = record.slice(eq + 1);
    at += len;
  }
  return out;
}

/** Resolve an entry name under `dest`, refusing absolute paths and anything that climbs out of it. */
export function safeTarget(dest: string, name: string): string {
  const clean = name.replace(/\\/g, "/").replace(/^(\.\/)+/, "");
  if (!clean && name.length) return path.resolve(dest); // "./": the archive's root, which is `dest` itself
  if (!clean || clean.startsWith("/") || /^[A-Za-z]:/.test(clean) || clean.split("/").includes("..")) {
    throw new Error(`refusing tar entry outside the target folder: ${JSON.stringify(name)}`);
  }
  const target = path.resolve(dest, clean);
  const root = path.resolve(dest);
  if (target !== root && !target.startsWith(root + path.sep)) {
    throw new Error(`refusing tar entry outside the target folder: ${JSON.stringify(name)}`);
  }
  return target;
}

/** Unpack an uncompressed tar stream into `dest` (which must exist). */
export async function untarStream(chunks: AsyncIterable<Uint8Array>, dest: string): Promise<void> {
  let pending: Buffer = Buffer.alloc(0);
  let header: Buffer | null = null; // the entry being read
  let remaining = 0; // body bytes still to come for that entry
  let padding = 0; // zero bytes after the body, up to the next 512 boundary
  let body: Buffer[] = []; // collected body of a metadata entry (L, K, x, g)
  let out: FileHandle | null = null;
  let outPath = "";
  let mode = 0;
  let longName: string | null = null;
  let longLink: string | null = null;
  let pax: Record<string, string> = {};
  let ended = false;
  const dirModes: Array<[string, number]> = [];

  const startEntry = async (h: Buffer): Promise<void> => {
    const type = String.fromCharCode(h[156]! || 0x30);
    const ustar = field(h, 257, 6) === "ustar";
    let name = field(h, 0, 100);
    if (ustar) {
      const prefix = field(h, 345, 155);
      if (prefix) name = `${prefix}/${name}`;
    }
    let size = numeric(h, 124, 12);
    if (pax.size !== undefined) size = Number(pax.size);
    if (["L", "K", "x", "g"].includes(type)) {
      header = h;
      remaining = size;
      padding = (BLOCK - (size % BLOCK)) % BLOCK;
      body = [];
      return;
    }
    name = longName ?? pax.path ?? name;
    const linkName = longLink ?? pax.linkpath ?? field(h, 157, 100);
    longName = longLink = null;
    pax = {};
    const target = safeTarget(dest, name);
    const entryMode = numeric(h, 100, 8) & 0o7777;
    if (type === "5") {
      mkdirSync(target, { recursive: true });
      dirModes.push([target, entryMode]);
    } else if (type === "2") {
      mkdirSync(path.dirname(target), { recursive: true });
      await rm(target, { force: true });
      symlinkSync(linkName, target);
    } else if (type === "1") {
      mkdirSync(path.dirname(target), { recursive: true });
      await rm(target, { force: true });
      linkSync(safeTarget(dest, linkName), target);
    } else if (type === "0" || type === "7") {
      mkdirSync(path.dirname(target), { recursive: true });
      await rm(target, { force: true });
      out = await open(target, "w", 0o600);
      outPath = target;
      mode = entryMode || 0o644;
    }
    // Other types (character/block devices, FIFOs) never appear in a browser build: their body is skipped.
    header = h;
    remaining = size;
    padding = (BLOCK - (size % BLOCK)) % BLOCK;
  };

  const finishEntry = async (): Promise<void> => {
    const h = header!;
    const type = String.fromCharCode(h[156]! || 0x30);
    if (type === "L" || type === "K") {
      const text = Buffer.concat(body).toString("utf8").replace(/\0+$/, "");
      if (type === "L") longName = text;
      else longLink = text;
    } else if (type === "x") {
      pax = paxRecords(Buffer.concat(body));
    }
    if (out) {
      await out.close();
      out = null;
      await chmod(outPath, mode);
    }
    header = null;
    body = [];
  };

  try {
    for await (const chunk of chunks) {
      pending = pending.length ? Buffer.concat([pending, Buffer.from(chunk)]) : Buffer.from(chunk);
      let at = 0;
      while (!ended) {
        if (header) {
          if (remaining > 0) {
            const take = Math.min(remaining, pending.length - at);
            if (take === 0) break;
            const part = pending.subarray(at, at + take);
            const handle = out as FileHandle | null; // set inside startEntry, which TS does not follow
            if (handle) await handle.write(part);
            else body.push(Buffer.from(part));
            remaining -= take;
            at += take;
            if (remaining > 0) break;
          }
          const skip = Math.min(padding, pending.length - at);
          padding -= skip;
          at += skip;
          if (padding > 0) break;
          await finishEntry();
          continue;
        }
        if (pending.length - at < BLOCK) break;
        const block = pending.subarray(at, at + BLOCK);
        at += BLOCK;
        if (block.every((b) => b === 0)) {
          ended = true; // the end-of-archive marker; whatever follows is padding
          break;
        }
        await startEntry(Buffer.from(block));
      }
      // After the end marker keep reading to the end of the xz stream (not `break`): the decoder then checks
      // the xz checksum, and xz-decompress 0.2.3 crashes when a finished stream is also cancelled.
      pending = ended ? Buffer.alloc(0) : pending.subarray(at);
    }
    if (header || remaining > 0) throw new Error("the tar archive ended in the middle of an entry");
  } finally {
    const handle = out as FileHandle | null;
    if (handle) await handle.close().catch(() => undefined);
  }
  // Directory modes last, deepest first, so a read-only directory does not block writing into it.
  for (const [dir, dirMode] of dirModes.reverse()) {
    if (dirMode) await chmod(dir, dirMode).catch(() => undefined);
  }
}

/** Unpack `archive` (a `.tar.xz`) into `dest` without the system `tar`/`xz`. */
export async function extractTarXz(archive: string, dest: string): Promise<void> {
  mkdirSync(dest, { recursive: true });
  await untarStream(chunksOf(await xzStream(archive)), dest);
}

/** Read a web stream; on an early exit (an error) cancel it, ignoring the decoder's own cleanup errors. */
async function* chunksOf(stream: WebReadableStream<Uint8Array>): AsyncGenerator<Uint8Array> {
  const reader = stream.getReader();
  let done = false;
  try {
    for (;;) {
      const next = await reader.read();
      if (next.done) {
        done = true;
        return;
      }
      yield next.value;
    }
  } finally {
    if (!done) await Promise.resolve().then(() => reader.cancel()).catch(() => undefined);
  }
}
