// Zip extraction for downloads (browser build, CRLSet, GeoIP, Widevine, connect runtime).
//
// Replaces extract-zip 2.0.1, whose yauzl 2.10 never finishes a large entry on Node 26: the read stream
// stops after the first file, nothing keeps the event loop alive, and the process exits 0 as if the
// install had worked, with no browser on disk. yauzl 3 reads through its own file handle and works on
// Node 20, 22, 24 and 26.
//
// Two guards on top of the library:
//   - every entry must land inside `dir` (no "../" or absolute names), and a symlink may not point out;
//   - a watchdog: an interval keeps the event loop alive while unpacking, and fails the extraction with a
//     clear error when no bytes arrive for `stallMs`, so a future library hang is an error, never a silent exit.
import { createWriteStream, mkdirSync, symlinkSync, chmodSync, rmSync } from "node:fs";
import path from "node:path";
import { Transform } from "node:stream";
import { pipeline } from "node:stream/promises";
import yauzl from "yauzl";

export interface UnzipOptions {
  /** Target directory. Created when missing. */
  dir: string;
  /** Fail when no data arrives for this long. Default 120 s. */
  stallMs?: number;
}

export class UnzipError extends Error {}

const S_IFMT = 0o170000;
const S_IFLNK = 0o120000;
const S_IFDIR = 0o040000;

function inside(root: string, rel: string): string {
  const name = rel.replace(/\\/g, "/");
  if (name.startsWith("/") || /^[A-Za-z]:/.test(name)) throw new UnzipError(`zip entry has an absolute path: ${rel}`);
  const out = path.resolve(root, name);
  const r = path.resolve(root);
  if (out !== r && !out.startsWith(r + path.sep)) throw new UnzipError(`zip entry points outside the target folder: ${rel}`);
  return out;
}

function openZip(file: string): Promise<yauzl.ZipFile> {
  return new Promise((res, rej) =>
    yauzl.open(file, { lazyEntries: true, autoClose: true, decodeStrings: true, validateEntrySizes: true }, (e, z) => (e || !z ? rej(e ?? new UnzipError("zip open failed")) : res(z))),
  );
}

function readStream(z: yauzl.ZipFile, en: yauzl.Entry): Promise<NodeJS.ReadableStream> {
  return new Promise((res, rej) => z.openReadStream(en, (e, s) => (e || !s ? rej(e ?? new UnzipError("zip read failed")) : res(s))));
}

async function readAll(s: NodeJS.ReadableStream): Promise<string> {
  const parts: Buffer[] = [];
  for await (const c of s as AsyncIterable<Buffer>) parts.push(Buffer.from(c));
  return Buffer.concat(parts).toString("utf8");
}

/** Unpack `file` into `opts.dir`. Resolves when every entry is written; rejects on any error or stall. */
export async function extractZip(file: string, opts: UnzipOptions): Promise<void> {
  const root = path.resolve(opts.dir);
  mkdirSync(root, { recursive: true });
  const stallMs = opts.stallMs ?? 120_000;
  const z = await openZip(file);
  let last = Date.now();
  let failStall: (e: Error) => void = () => {};
  const stalled = new Promise<never>((_, rej) => (failStall = rej));
  stalled.catch(() => {}); // handled through Promise.race below
  const timer = setInterval(() => {
    if (Date.now() - last > stallMs) failStall(new UnzipError(`unpacking ${path.basename(file)} stalled: no data for ${Math.round(stallMs / 1000)} s`));
  }, Math.min(5_000, stallMs));
  const work = (async () => {
    for (;;) {
      const en = await new Promise<yauzl.Entry | null>((res, rej) => {
        const onEntry = (e: yauzl.Entry) => { cleanup(); res(e); };
        const onEnd = () => { cleanup(); res(null); };
        const onErr = (e: Error) => { cleanup(); rej(e); };
        const cleanup = () => { z.off("entry", onEntry); z.off("end", onEnd); z.off("error", onErr); };
        z.on("entry", onEntry); z.on("end", onEnd); z.on("error", onErr);
        z.readEntry();
      });
      if (!en) return;
      last = Date.now();
      const dest = inside(root, en.fileName);
      const mode = (en.externalFileAttributes >>> 16) & 0xffff;
      const type = mode & S_IFMT;
      if (en.fileName.endsWith("/") || type === S_IFDIR) {
        mkdirSync(dest, { recursive: true });
        continue;
      }
      mkdirSync(path.dirname(dest), { recursive: true });
      const rs = await readStream(z, en);
      if (type === S_IFLNK && process.platform !== "win32") {
        const target = await readAll(rs);
        inside(root, path.relative(root, path.resolve(path.dirname(dest), target))); // must stay inside
        rmSync(dest, { force: true });
        symlinkSync(target, dest);
        continue;
      }
      await pipeline(
        rs,
        new Transform({ transform(chunk, _e, cb) { last = Date.now(); cb(null, chunk); } }),
        createWriteStream(dest),
      );
      const perm = mode & 0o777;
      if (perm && process.platform !== "win32") {
        try { chmodSync(dest, perm); } catch { /* best effort */ }
      }
    }
  })();
  try {
    await Promise.race([work, stalled]);
  } finally {
    clearInterval(timer);
    try { z.close(); } catch { /* already closed */ }
  }
}

/** Drop-in for `extract-zip`'s default export: `extract(file, { dir })`. */
export default function extract(file: string, opts: { dir: string }): Promise<void> {
  return extractZip(file, { dir: opts.dir });
}
