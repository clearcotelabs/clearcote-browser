// Unpacking the Linux `.tar.xz` browser archive without the system `xz` (./src/untarxz.ts), and the
// download path's fallback to it when `tar` fails (unpackTarXz in ./src/download.ts).
import { existsSync, lstatSync, mkdtempSync, readFileSync, readlinkSync, rmSync, statSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, describe, expect, it, vi } from "vitest";
import { extractTarXz, safeTarget } from "../src/untarxz.js";
import { tarXzRunner, unpackTarXz } from "../src/download.js";

// Shared with the .NET tests: made with Python's tarfile (PAX and GNU formats, xz with its default CRC64 check).
const DATA = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "testdata", "untarxz");
const LONG = "browser/locales/" + "very-long-directory-name-".repeat(5) + "nested/resource-file.pak";
const posix = process.platform !== "win32"; // modes and symlinks need a POSIX filesystem

const dirs: string[] = [];
function tmp(): string {
  const d = mkdtempSync(path.join(os.tmpdir(), "cc-untarxz-"));
  dirs.push(d);
  return d;
}
afterEach(() => {
  for (const d of dirs.splice(0)) rmSync(d, { recursive: true, force: true });
  vi.restoreAllMocks();
});

function expectFiles(dest: string): void {
  expect(readFileSync(path.join(dest, "browser/chrome"), "utf8")).toBe("#!/bin/sh\necho clearcote\n");
  const pak = readFileSync(path.join(dest, "browser/resources.pak"));
  expect(pak.length).toBe(70000);
  expect(pak[69999]).toBe((69999 * 7) % 251);
  expect(readFileSync(path.join(dest, "browser/empty.txt")).length).toBe(0);
  expect(readFileSync(path.join(dest, LONG), "utf8")).toBe("long name ok\n");
  if (posix) {
    expect(statSync(path.join(dest, "browser/chrome")).mode & 0o777).toBe(0o755);
    expect(statSync(path.join(dest, "browser/resources.pak")).mode & 0o777).toBe(0o644);
  }
}

describe("extractTarXz", () => {
  it("unpacks files, long names and modes", async () => {
    const dest = tmp();
    await extractTarXz(path.join(DATA, "plain.tar.xz"), dest);
    expectFiles(dest);
  });

  it.runIf(posix).each(["pax", "gnu"])("unpacks a %s archive with symlinks and hard links", async (format) => {
    const dest = tmp();
    await extractTarXz(path.join(DATA, `${format}.tar.xz`), dest);
    expectFiles(dest);
    expect(lstatSync(path.join(dest, "browser/latest")).isSymbolicLink()).toBe(true);
    expect(readlinkSync(path.join(dest, "browser/latest"))).toBe("chrome");
    expect(statSync(path.join(dest, "browser/chrome-hard")).ino).toBe(statSync(path.join(dest, "browser/chrome")).ino);
  });

  it("refuses an entry that climbs out of the target folder", async () => {
    const parent = tmp();
    const dest = path.join(parent, "out");
    await expect(extractTarXz(path.join(DATA, "escape.tar.xz"), dest)).rejects.toThrow(/outside the target folder/);
    expect(existsSync(path.join(parent, "escape.txt"))).toBe(false);
  });

  it("refuses a file that is not xz", async () => {
    const dest = tmp();
    await expect(extractTarXz(fileURLToPath(import.meta.url), dest)).rejects.toThrow();
  });
});

describe("safeTarget", () => {
  it("keeps names inside the folder", () => {
    const root = path.resolve("/srv/x");
    expect(safeTarget(root, "./browser/chrome")).toBe(path.join(root, "browser", "chrome"));
    expect(safeTarget(root, "./")).toBe(root); // real release archives start with this entry
  });
  it.each(["/etc/passwd", "../up", "a/../../up", "C:/Windows/x", ""])("refuses %j", (name) => {
    expect(() => safeTarget(path.resolve("/srv/x"), name)).toThrow(/outside the target folder/);
  });
});

describe("unpackTarXz", () => {
  it("falls back to the in-process decoder when the system tar has no xz", async () => {
    const dest = tmp();
    const run = vi.spyOn(tarXzRunner, "run").mockRejectedValue(
      Object.assign(new Error("Command failed: tar -xf x.tar.xz"), {
        stderr: "tar (child): xz: Cannot exec: No such file or directory\ntar: Error is not recoverable: exiting now\n",
      }),
    );
    const err = vi.spyOn(process.stderr, "write").mockImplementation(() => true);
    await unpackTarXz(path.join(DATA, "plain.tar.xz"), dest);
    expect(run).toHaveBeenCalledOnce();
    expectFiles(dest);
    expect(err.mock.calls.map((c) => String(c[0])).join("")).toMatch(/xz: Cannot exec.*unpacking it in-process/);
  });

  it("uses the system tar when it works", async () => {
    const dest = tmp();
    const run = vi.spyOn(tarXzRunner, "run").mockResolvedValue(undefined);
    await unpackTarXz(path.join(DATA, "plain.tar.xz"), dest, true);
    expect(run).toHaveBeenCalledOnce();
    expect(existsSync(path.join(dest, "browser"))).toBe(false); // the stub wrote nothing, and no fallback ran
  });

  it("names xz-utils when the fallback fails too", async () => {
    const dest = tmp();
    vi.spyOn(tarXzRunner, "run").mockRejectedValue(new Error("tar: not found"));
    await expect(unpackTarXz(fileURLToPath(import.meta.url), dest, true)).rejects.toThrow(/xz-utils/);
  });
});
