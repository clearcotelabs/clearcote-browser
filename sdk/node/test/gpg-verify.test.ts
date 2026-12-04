// auto_update's GPG check (2026-12-04): publishing v0.1.0-pre.26 (a Linux arm64 prerelease that re-ships the
// x64 and Windows archives) moved every autoUpdate install onto the signature check for the first time, and it
// failed on every Windows host with Git for Windows' gpg on PATH: `gpg --import` exits 2 on a throwaway
// --homedir ("can't connect to the agent") although the key is imported. Uses the real pre.26
// SHA256SUMS.txt + .asc + key from sdk/testdata/gpg_pre26; the gpg tests run only where gpg is on PATH.
import { afterEach, describe, expect, it, vi } from "vitest";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { gpgVerifyAsync, resolveLatest, validsigBy, type ResolvedRelease } from "../src/download.js";
import { platformRelease } from "../src/release.js";

const DATA = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "testdata", "gpg_pre26");
const FPR = "CA96F185F96A693AEDB3AC1FCB00D851B7A86B0F";
const BASE = "https://example.invalid/pre26/";
const hasGpg = (() => {
  try {
    return spawnSync("gpg", ["--version"], { stdio: "ignore" }).status === 0;
  } catch {
    return false;
  }
})();
const read = (n: string) => readFileSync(path.join(DATA, n), "utf8");

function serve(files: Record<string, string>): void {
  vi.stubGlobal("fetch", async (url: string) => {
    const body = files[String(url)];
    return body === undefined ? new Response("nope", { status: 404 }) : new Response(body, { status: 200 });
  });
}

const rel = { ascUrl: BASE + "SHA256SUMS.txt.asc", keyUrl: BASE + "clearcote-signing-key.asc" } as ResolvedRelease;

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("validsigBy", () => {
  const line = `[GNUPG:] VALIDSIG ${FPR} 2026-12-04 1796379208 0 4 0 22 8 00 ${FPR}`;
  it("matches the pinned key as signer or primary, any case", () => {
    expect(validsigBy(`[GNUPG:] GOODSIG CB00D851B7A86B0F x\r\n${line}\r\n`, FPR)).toBe(true);
    expect(validsigBy(line.replace(FPR, "AA".repeat(20)), FPR)).toBe(true);
    expect(validsigBy(line.replace(FPR, FPR.toLowerCase()), FPR)).toBe(true);
  });
  it("rejects other keys and bad signatures", () => {
    const other = "BB".repeat(20);
    expect(validsigBy(`[GNUPG:] VALIDSIG ${other} 2026-12-04 1 0 4 0 22 8 00 ${other}`, FPR)).toBe(false);
    expect(validsigBy("[GNUPG:] BADSIG CB00D851B7A86B0F clearcoat release signing", FPR)).toBe(false);
    expect(validsigBy("", FPR)).toBe(false);
  });
});

// Git for Windows' gpg spends ~6 s per run retrying the agent, so these get a long timeout.
describe.skipIf(!hasGpg)("gpgVerifyAsync with the real pre.26 files", { timeout: 60_000 }, () => {
  const files = {
    [BASE + "SHA256SUMS.txt.asc"]: read("SHA256SUMS.txt.asc"),
    [BASE + "clearcote-signing-key.asc"]: read("clearcote-signing-key.asc"),
  };
  const withTmp = async (fn: (tmp: string) => Promise<void>) => {
    const tmp = mkdtempSync(path.join(os.tmpdir(), "cc-gpgtest-"));
    try {
      await fn(tmp);
    } finally {
      rmSync(tmp, { recursive: true, force: true });
    }
  };

  it("verifies", async () => {
    serve(files);
    await withTmp(async (tmp) => expect(await gpgVerifyAsync(rel, read("SHA256SUMS.txt"), tmp, true)).toBe("ok"));
  });

  it("fails on a tampered SHA256SUMS.txt", async () => {
    serve(files);
    const body = read("SHA256SUMS.txt");
    const tampered = body.replace(body.slice(0, 64), "0".repeat(64));
    await withTmp(async (tmp) => expect(await gpgVerifyAsync(rel, tampered, tmp, true)).toBe("failed"));
  });
});

describe("resolveLatest", () => {
  it("skips prereleases", async () => {
    const pin = platformRelease();
    if (!pin) return;
    const asset = `clearcote-151.0.7922.108-${pin.assetGlob}.tar.xz`;
    const sums = `${"a".repeat(64)}  ${asset}\n${"b".repeat(64)}  ${pin.sumsBinary ?? pin.binary}\n`;
    const mk = (tag: string, published: string, prerelease: boolean) => ({
      tag_name: tag,
      published_at: published,
      draft: false,
      prerelease,
      assets: [
        { name: asset, browser_download_url: `${BASE}${tag}/${asset}`, size: 1 },
        { name: "SHA256SUMS.txt", browser_download_url: `${BASE}${tag}/SHA256SUMS.txt` },
      ],
    });
    const listing = [mk("v0.1.0-pre.26", "2026-12-04T10:33:45Z", true), mk("v0.1.0-pre.25", "2026-10-28T13:42:05Z", false)];
    vi.stubGlobal("fetch", async (url: string) =>
      String(url).includes("api.github.com") ? new Response(JSON.stringify(listing)) : new Response(sums),
    );
    const got = await resolveLatest(true);
    expect(got?.tag).toBe("v0.1.0-pre.25");
  });
});
