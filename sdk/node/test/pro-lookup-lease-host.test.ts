// The PRO build lookup asks the licence lease server first and the site when the lease server gives no answer
// of its own (2026-12-04: the site's host answered a customer's VPS with a challenge page, and a launch on a
// machine with no build installed failed). The kept answer stays keyed on the site's URL, so answers kept by
// earlier SDKs still count. Two local servers stand in for the two hosts; HOME and the cache are temp dirs.
import { describe, it, expect, afterEach, vi } from "vitest";
import { createHash } from "node:crypto";
import { existsSync, rmSync } from "node:fs";
import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import path from "node:path";
import { BINARY, TAG, fakeArchive, pinTestReleaseKey, signedAnswer } from "./helpers/fake-build.js";
import { tempDir } from "./helpers/temp.js";

const proPlatform = process.platform === "win32" || process.platform === "linux";
const ENV_KEYS = ["HOME", "USERPROFILE", "LOCALAPPDATA", "CLEARCOTE_LICENSE_API", "CLEARCOTE_LEASE_API", "CLEARCOTE_RELEASE_CHANNEL"] as const;
const savedEnv = Object.fromEntries(ENV_KEYS.map((k) => [k, process.env[k]]));
const servers: Server[] = [];

afterEach(async () => {
  vi.restoreAllMocks();
  for (const s of servers.splice(0)) {
    s.closeAllConnections();
    await new Promise((r) => s.close(r));
  }
  for (const [k, v] of Object.entries(savedEnv)) {
    if (v === undefined) delete process.env[k];
    else process.env[k] = v;
  }
});

/** A fresh download.ts + license.ts (a new process), with the two default hosts pointed at `lease` and `site`. */
async function setup(lease: string, site: string) {
  const home = tempDir("cc-prolease-");
  process.env.HOME = home;
  process.env.USERPROFILE = home;
  process.env.LOCALAPPDATA = home;
  for (const k of ["CLEARCOTE_LICENSE_API", "CLEARCOTE_LEASE_API", "CLEARCOTE_RELEASE_CHANNEL"]) delete process.env[k];
  vi.resetModules();
  const dl = await import("../src/download.js");
  const lic = await import("../src/license.js");
  Object.assign(lic.leaseDefaults, { primary: lease, fallback: site });
  await pinTestReleaseKey();
  return { home, cache: tempDir("cc-prolease-cache-"), dl };
}

type Mode = "ok" | "challenge" | "503" | "401";

/** One host: the download route (in `mode`) and the archive it names. */
async function host(mode: Mode = "ok") {
  const archive = fakeArchive();
  const codeSha = createHash("sha256").update(Buffer.alloc(64, "x")).digest("hex");
  const state = { mode, metaHits: 0, archiveHits: 0 };
  let base = "";
  const srv = createServer((req, res) => {
    const url = req.url ?? "";
    if (url.startsWith("/api/v1/download/pro")) {
      state.metaHits++;
      if (state.mode === "challenge") {
        res.writeHead(403, { "content-type": "text/html", "x-vercel-mitigated": "challenge" }).end("<html>Vercel Security Checkpoint</html>");
      } else if (state.mode === "503") {
        res.writeHead(503, { "content-type": "application/json" }).end('{"error":"not served here"}');
      } else if (state.mode === "401") {
        res.writeHead(401, { "content-type": "application/json" }).end('{"error":"Invalid license key."}');
      } else {
        res.writeHead(200, { "content-type": "application/json" }).end(JSON.stringify(signedAnswer({
          tag: TAG, version: "0.0.0", url: `${base}/a.zip`, sha256: createHash("sha256").update(archive).digest("hex"),
          exe_sha256: codeSha, chrome_dll_sha256: codeSha, asset: "fake.zip", archive: "zip", binary: BINARY, size: archive.length,
        })));
      }
      return;
    }
    if (url.endsWith(".zip")) {
      state.archiveHits++;
      res.writeHead(200, { "content-type": "application/zip", "content-length": String(archive.length) }).end(archive);
      return;
    }
    res.writeHead(404).end();
  });
  servers.push(srv);
  await new Promise<void>((r) => srv.listen(0, "127.0.0.1", r));
  base = `http://127.0.0.1:${(srv.address() as AddressInfo).port}`;
  return { base, state };
}

/** A base nothing listens on: connection refused. */
async function deadBase() {
  const srv = createServer();
  await new Promise<void>((r) => srv.listen(0, "127.0.0.1", r));
  const port = (srv.address() as AddressInfo).port;
  await new Promise((r) => srv.close(r));
  return `http://127.0.0.1:${port}`;
}

const KEY = "cc_lic_lease";

describe.skipIf(!proPlatform)("PRO build lookup: lease server first, the site as fallback", () => {
  it("the lease server answers: the site is not asked", async () => {
    const lease = await host();
    const site = await host();
    const { dl, cache } = await setup(lease.base, site.base);
    const exe = await dl.proEnsureBinary(KEY, { cacheDir: cache, quiet: true });
    expect(existsSync(exe)).toBe(true);
    expect([lease.state.metaHits, lease.state.archiveHits, site.state.metaHits, site.state.archiveHits]).toEqual([1, 1, 0, 0]);
  });

  for (const trouble of ["challenge", "503", "401", "refused"] as const) {
    it(`no usable answer from the lease server (${trouble}): the site answers`, async () => {
      const lease = await host(trouble === "refused" ? "ok" : trouble);
      const site = await host();
      const { dl, cache } = await setup(trouble === "refused" ? await deadBase() : lease.base, site.base);
      const exe = await dl.proEnsureBinary(KEY, { cacheDir: cache, quiet: true });
      expect(existsSync(exe)).toBe(true);
      expect([site.state.metaHits, site.state.archiveHits, lease.state.archiveHits]).toEqual([1, 1, 0]);
    });
  }

  it("a verdict from both hosts is thrown", async () => {
    const lease = await host("401");
    const site = await host("401");
    const { dl, cache } = await setup(lease.base, site.base);
    await expect(dl.proEnsureBinary(KEY, { cacheDir: cache, quiet: true })).rejects.toThrow(/not authorized/);
  });

  it("both down and nothing installed: the error names both hosts", async () => {
    const lease = await host("challenge");
    const site = await host("challenge");
    const { dl, cache } = await setup(lease.base, site.base);
    const err = await dl.proEnsureBinary(KEY, { cacheDir: cache, quiet: true }).catch((e: Error) => e);
    expect(String(err)).toContain(lease.base);
    expect(String(err)).toContain(site.base);
    expect(String(err)).toContain("no earlier answer names an installed build");
  });

  it("the kept answer is keyed on the site's URL and launches the installed build when both are down", async () => {
    const lease = await host();
    const site = await host();
    const { dl, cache, home } = await setup(lease.base, site.base);
    await dl.proEnsureBinary(KEY, { cacheDir: cache, quiet: true });
    const url = dl.proDownloadUrl(site.base, process.platform === "win32" ? "windows" : "linux", undefined, "stable");
    const id = createHash("sha256").update(`${KEY}\n${url}`).digest("hex").slice(0, 16);
    expect(existsSync(path.join(home, ".clearcote", `pro-meta-${id}.json`))).toBe(true);
    lease.state.mode = site.state.mode = "challenge";
    vi.spyOn(Date, "now").mockReturnValue(Date.now() + 3_600_000); // past the 10-15 min TTL, within the 7 days
    vi.spyOn(process.stderr, "write").mockImplementation(() => true);
    expect(existsSync(await dl.proEnsureBinary(KEY, { cacheDir: cache, quiet: true }))).toBe(true);
  });

  for (const how of ["apiBase", "CLEARCOTE_LICENSE_API", "CLEARCOTE_LEASE_API"] as const) {
    it(`a base set explicitly (${how}) is asked alone`, async () => {
      const lease = await host();
      const site = await host();
      const mine = await host();
      const { dl, cache } = await setup(lease.base, site.base);
      const opts: { cacheDir: string; quiet: boolean; apiBase?: string } = { cacheDir: cache, quiet: true };
      if (how === "apiBase") opts.apiBase = mine.base;
      else process.env[how] = mine.base;
      expect(existsSync(await dl.proEnsureBinary(KEY, opts))).toBe(true);
      mine.state.mode = "challenge";
      rmSync(cache, { recursive: true, force: true });
      vi.spyOn(Date, "now").mockReturnValue(Date.now() + 3_600_000);
      await expect(dl.proEnsureBinary(KEY, opts)).rejects.toThrow(/build lookup/);
      expect([mine.state.metaHits, lease.state.metaHits, site.state.metaHits]).toEqual([2, 0, 0]);
    });
  }
});
