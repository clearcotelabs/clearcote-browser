// The zip step every download uses (browser build, CRLSet, GeoIP, Widevine). extract-zip 2.0.1 stopped
// after the first large entry on Node 26 and the process then exited 0 with nothing unpacked.
import { describe, expect, it } from "vitest";
import { mkdtempSync, readFileSync, rmSync, writeFileSync, existsSync, readdirSync } from "node:fs";
import { randomBytes } from "node:crypto";
import { deflateRawSync, crc32 } from "node:zlib";
import os from "node:os";
import path from "node:path";
import extract, { extractZip, UnzipError } from "../src/unzip.js";

/** A minimal zip writer (deflate or store), enough to build test archives without another dependency. */
function makeZip(entries: Array<{ name: string; data?: Buffer; store?: boolean }>): Buffer {
  const local: Buffer[] = [];
  const central: Buffer[] = [];
  let off = 0;
  for (const e of entries) {
    const name = Buffer.from(e.name, "utf8");
    const raw = e.data ?? Buffer.alloc(0);
    const dir = e.name.endsWith("/");
    const method = dir || e.store ? 0 : 8;
    const body = method === 8 ? deflateRawSync(raw) : raw;
    const crc = crc32(raw) >>> 0;
    const lh = Buffer.alloc(30);
    lh.writeUInt32LE(0x04034b50, 0); lh.writeUInt16LE(20, 4); lh.writeUInt16LE(0x0800, 6); lh.writeUInt16LE(method, 8);
    lh.writeUInt32LE(crc, 14); lh.writeUInt32LE(body.length, 18); lh.writeUInt32LE(raw.length, 22); lh.writeUInt16LE(name.length, 26);
    const ch = Buffer.alloc(46);
    ch.writeUInt32LE(0x02014b50, 0); ch.writeUInt16LE(0x031e, 4); ch.writeUInt16LE(20, 6); ch.writeUInt16LE(0x0800, 8); ch.writeUInt16LE(method, 10);
    ch.writeUInt32LE(crc, 16); ch.writeUInt32LE(body.length, 20); ch.writeUInt32LE(raw.length, 24); ch.writeUInt16LE(name.length, 28);
    ch.writeUInt32LE(((dir ? 0o040755 : 0o100644) << 16) >>> 0, 38); ch.writeUInt32LE(off, 42);
    local.push(lh, name, body);
    central.push(ch, name);
    off += lh.length + name.length + body.length;
  }
  const cd = Buffer.concat(central);
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0); end.writeUInt16LE(entries.length, 8); end.writeUInt16LE(entries.length, 10);
  end.writeUInt32LE(cd.length, 12); end.writeUInt32LE(off, 16);
  return Buffer.concat([...local, cd, end]);
}

function tmp(): string {
  return mkdtempSync(path.join(os.tmpdir(), "cc-unzip-"));
}

describe("unzip", () => {
  it("unpacks several multi-megabyte entries and folders (the case extract-zip lost on Node 26)", async () => {
    const d = tmp();
    try {
      const big = [randomBytes(3_000_000), randomBytes(3_000_000), randomBytes(3_000_000)];
      const zip = path.join(d, "big.zip");
      writeFileSync(zip, makeZip([
        { name: "browser/" },
        { name: "browser/chrome.dll", data: big[0] },
        { name: "browser/locales/en-US.pak", data: big[1], store: true },
        { name: "browser/chrome.exe", data: big[2] },
        { name: "browser/small.txt", data: Buffer.from("x".repeat(50_000)) },
      ]));
      const out = path.join(d, "out");
      await extract(zip, { dir: out });
      expect(readFileSync(path.join(out, "browser/chrome.dll")).equals(big[0])).toBe(true);
      expect(readFileSync(path.join(out, "browser/locales/en-US.pak")).equals(big[1])).toBe(true);
      expect(readFileSync(path.join(out, "browser/chrome.exe")).equals(big[2])).toBe(true);
      expect(readFileSync(path.join(out, "browser/small.txt"), "utf8")).toHaveLength(50_000);
    } finally {
      rmSync(d, { recursive: true, force: true });
    }
  }, 60_000);

  it("refuses an entry that would land outside the target folder", async () => {
    const d = tmp();
    try {
      const zip = path.join(d, "evil.zip");
      writeFileSync(zip, makeZip([{ name: "ok.txt", data: Buffer.from("a") }, { name: "../escape.txt", data: Buffer.from("b") }]));
      await expect(extractZip(zip, { dir: path.join(d, "out") })).rejects.toThrow(/outside|invalid relative path/i);
      expect(existsSync(path.join(d, "escape.txt"))).toBe(false);
    } finally {
      rmSync(d, { recursive: true, force: true });
    }
  });

  it("rejects a damaged archive instead of finishing quietly", async () => {
    const d = tmp();
    try {
      const good = makeZip([{ name: "a.bin", data: randomBytes(200_000) }]);
      const zip = path.join(d, "cut.zip");
      writeFileSync(zip, good.subarray(0, good.length - 40)); // central directory cut off
      await expect(extractZip(zip, { dir: path.join(d, "out") })).rejects.toBeTruthy();
      expect(readdirSync(d)).toContain("cut.zip");
    } finally {
      rmSync(d, { recursive: true, force: true });
    }
  });

  it("exports an error type for callers", () => {
    expect(new UnzipError("x")).toBeInstanceOf(Error);
  });
});
