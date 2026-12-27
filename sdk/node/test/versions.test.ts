// Version selector: launch({version:"150"}) resolves against the public catalog, VALIDATING that the
// build exists (and is reachable for its tier) BEFORE downloading — so a bad request fails fast with a
// helpful message instead of getting stuck. Hermetic: the catalog fetch is mocked, no real network.

import { describe, it, expect, vi, afterEach, beforeEach } from "vitest";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { resolveVersion } from "../src/download.js";
import { CATALOG_FALLBACK, PLATFORMS, hostArch, type Catalog } from "../src/release.js";
import { executablePath } from "../src/index.js";
import { tempDir } from "./helpers/temp.js";

/** A real (empty) file: the SDK refuses a caller-named binary that does not exist. */
function fakeBinary(): string {
  const exe = join(tempDir("cc-exe-"), "chrome");
  writeFileSync(exe, "");
  return exe;
}

const CATALOG = {
  schema: 1,
  builds: [
    {
      major: 149, version: "149.0.7827.114", tier: "free", tag: "v0.1.0-pre.22",
      platforms: {
        windows: { asset: "cc-149-win.zip", url: "https://x/cc-149-win.zip", sha256: "a".repeat(64), archive: "zip", binary: "chrome.exe" },
        linux: { asset: "cc-149-linux.tar.xz", url: "https://x/cc-149-linux.tar.xz", sha256: "b".repeat(64), archive: "tar.xz", binary: "chrome" },
      },
    },
    {
      major: 150, version: "150.0.7871.115", tier: "pro", tag: "pro-150.0.7871.115",
      platforms: { windows: { archive: "zip", binary: "chrome.exe" }, linux: { archive: "tar.xz", binary: "chrome" } },
    },
  ],
};

// fetchCatalog keeps its answer in ~/.clearcote/catalog.json and reads it back first: on a machine that has
// used the SDK, the real catalog answered these tests instead of the mock, and the mock overwrote that file.
// Each test gets a home of its own (HOME on POSIX, USERPROFILE on Windows: what os.homedir() reads).
const realHome = { HOME: process.env.HOME, USERPROFILE: process.env.USERPROFILE };
beforeEach(() => {
  const home = tempDir("cc-home-");
  process.env.HOME = home;
  process.env.USERPROFILE = home;
});
afterEach(() => {
  for (const [k, v] of Object.entries(realHome)) {
    if (v === undefined) delete process.env[k];
    else process.env[k] = v;
  }
});

const realFetch = globalThis.fetch;
function mockCatalog() {
  globalThis.fetch = vi.fn(async () => new Response(JSON.stringify(CATALOG), { status: 200 })) as unknown as typeof fetch;
}

describe("resolveVersion (validate-first, tier-aware)", () => {
  afterEach(() => {
    globalThis.fetch = realFetch;
  });

  it("resolves a FREE major without a license", async () => {
    mockCatalog();
    const plan = await resolveVersion("149", false);
    expect(plan.kind).toBe("free");
    if (plan.kind === "free") {
      expect(plan.rel.version).toBe("149.0.7827.114");
      expect(plan.rel.url).toBeTruthy();
      expect(plan.rel.sha256).toBeTruthy();
    }
  });

  it("resolves an exact free version", async () => {
    mockCatalog();
    const plan = await resolveVersion("149.0.7827.114", false);
    expect(plan.kind === "free" && plan.rel.version).toBe("149.0.7827.114");
  });

  it("errors clearly when a PRO version is requested without a license (no silent downgrade)", async () => {
    mockCatalog();
    await expect(resolveVersion("150", false)).rejects.toThrow(/PRO build.*license/s);
  });

  it("routes a PRO version to the licensed route when a license is present", async () => {
    mockCatalog();
    const plan = await resolveVersion("150", true);
    expect(plan).toEqual({ kind: "pro", version: "150.0.7871.115" });
  });

  it("lists what's available when the version doesn't exist", async () => {
    mockCatalog();
    await expect(resolveVersion("151", true)).rejects.toThrow(/No Clearcote build matches version '151'.*Available/s);
  });

  it("'latest' resolves to the newest ACCESSIBLE build", async () => {
    mockCatalog();
    const noLic = await resolveVersion("latest", false); // newest free = 149
    expect(noLic.kind === "free" && noLic.rel.version).toBe("149.0.7827.114");
    const lic = await resolveVersion("latest", true); // newest overall = pro 150
    expect(lic).toEqual({ kind: "pro", version: "150.0.7871.115" });
  });

  it("bundled fallback lists only downloadable builds (149 free; 150 not advertised until live)", () => {
    const byVer = Object.fromEntries(CATALOG_FALLBACK.builds.map((b) => [b.version, b]));
    expect(byVer["149.0.7827.114"].tier).toBe("free");
    expect(byVer["149.0.7827.114"].platforms.linux?.url).toBeTruthy();
    // 150 PRO is NOT advertised until its binary is live (else a licensed version="150" would 404).
    expect(byVer["150.0.7871.115"]).toBeUndefined();
    // every listed build must actually be downloadable (have a url per platform).
    for (const b of CATALOG_FALLBACK.builds) {
      for (const p of Object.values(b.platforms)) expect(p?.url).toBeTruthy();
    }
  });
});

describe("backwards compatibility: version must not change existing precedence", () => {
  it("an explicit executablePath wins over a version selector", async () => {
    const exe = fakeBinary();
    expect(await executablePath({ executablePath: exe, version: "150" })).toBe(exe);
  });

  it("CLEARCOTE_BINARY wins over a version selector (legacy env path unaffected)", async () => {
    const OLD = process.env.CLEARCOTE_BINARY;
    const exe = fakeBinary();
    process.env.CLEARCOTE_BINARY = exe;
    try {
      expect(await executablePath({ version: "150" })).toBe(exe);
    } finally {
      if (OLD === undefined) delete process.env.CLEARCOTE_BINARY;
      else process.env.CLEARCOTE_BINARY = OLD;
    }
  });
});

describe("resolveVersion on a Linux arm64 host", () => {
  let platformDesc: PropertyDescriptor;
  beforeEach(() => {
    platformDesc = Object.getOwnPropertyDescriptor(process, "platform")!;
    Object.defineProperty(process, "platform", { ...platformDesc, value: "linux" });
    vi.spyOn(hostArch, "get").mockReturnValue("arm64");
  });
  afterEach(() => {
    Object.defineProperty(process, "platform", platformDesc);
    vi.restoreAllMocks();
    globalThis.fetch = realFetch;
  });

  it("takes the free build from its linux-arm64 entry and that entry's own tag", async () => {
    const plan = await resolveVersion("151", false, true, CATALOG_FALLBACK);
    const arm = PLATFORMS["linux-arm64"];
    expect(plan.kind).toBe("free");
    if (plan.kind !== "free") return;
    expect([plan.rel.asset, plan.rel.sha256, plan.rel.exeSha256, plan.rel.tag, plan.rel.assetGlob]).toEqual([
      arm.asset, arm.sha256, arm.exeSha256, arm.tag, "linux-arm64",
    ]);
  });

  it("never falls back to an x64 build", async () => {
    mockCatalog(); // no linux-arm64 entry
    await expect(resolveVersion("149", false)).rejects.toThrow(/for linux-arm64/);
  });

  it("looks PRO builds up under the unchanged linux key", async () => {
    mockCatalog();
    expect(await resolveVersion("150", true)).toEqual({ kind: "pro", version: "150.0.7871.115" });
  });
});

describe("a major with both a PRO build and this SDK's pinned open build (158)", () => {
  let platformDesc: PropertyDescriptor;
  const pin = PLATFORMS.linux;
  const major = Number(pin.version.split(".")[0]);
  const cat: Catalog = {
    schema: 1,
    builds: [
      { major: 149, version: "149.0.7827.114", tier: "free", tag: "v0.1.0-pre.22", platforms: { linux: { asset: "a", url: "https://x/a", sha256: "0".repeat(64), archive: "tar.xz", binary: "chrome" } } },
      { major, version: `${major}.0.1.1`, tier: "pro", tag: "pro-x", platforms: { linux: { archive: "tar.xz", binary: "chrome" } } },
    ],
  };
  beforeEach(() => {
    platformDesc = Object.getOwnPropertyDescriptor(process, "platform")!;
    Object.defineProperty(process, "platform", { ...platformDesc, value: "linux" });
    vi.spyOn(hostArch, "get").mockReturnValue("x64");
  });
  afterEach(() => {
    Object.defineProperty(process, "platform", platformDesc);
    vi.restoreAllMocks();
  });

  it("without a key, the major, the exact version and latest are the pinned open build", async () => {
    for (const sel of [String(major), pin.version, "latest"]) {
      const plan = await resolveVersion(sel, false, true, cat);
      expect(plan.kind).toBe("free");
      if (plan.kind !== "free") return;
      expect([plan.rel.tag, plan.rel.url, plan.rel.sha256, plan.rel.exeSha256]).toEqual([pin.tag, pin.url, pin.sha256, pin.exeSha256]);
    }
  });

  it("with a key it stays the PRO build", async () => {
    for (const sel of [String(major), "latest"]) {
      expect(await resolveVersion(sel, true, true, cat)).toEqual({ kind: "pro", version: `${major}.0.1.1` });
    }
  });
});
