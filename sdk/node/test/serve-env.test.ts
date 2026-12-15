// serve({ inheritEnv: false, env, licenseFallback: false }): what an embedding application keeps in its own
// environment (API keys, another user's licence) does not reach the browser serve() starts.
//
// Hermetic: the browser process is a stand-in that records the environment it was given, and the "engine" is a
// small file. Mirrors sdk/python/tests/test_serve_env.py.
import { describe, it, expect, vi, beforeEach, afterEach, afterAll } from "vitest";
import { createServer, type Server as HttpServer } from "node:http";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const stub = vi.hoisted(() => ({
  // PROFILE_DIR is read once, at import: point it somewhere empty before the SDK loads.
  savedProfileDir: ((prev) => { process.env.CLEARCOTE_PROFILE_DIR = `${process.cwd()}/.no-saved-profiles`; return prev; })(process.env.CLEARCOTE_PROFILE_DIR),
  spawns: [] as Array<{ args: string[]; env: Record<string, string | undefined> | undefined }>,
}));

vi.mock("node:child_process", async (importOriginal) => {
  const actual = await importOriginal<typeof import("node:child_process")>();
  const { EventEmitter } = await import("node:events");
  return {
    ...actual,
    spawn: (_cmd: string, args: string[], options?: { env?: Record<string, string | undefined> }) => {
      stub.spawns.push({ args, env: options?.env });
      const p = new EventEmitter() as EventEmitter & Record<string, unknown>;
      p.exitCode = null;
      p.killed = false;
      p.pid = 4242;
      p.kill = () => { p.killed = true; return true; };
      queueMicrotask(() => p.emit("spawn"));
      return p;
    },
  };
});

import * as P from "../src/personaenv.js";
import { resetSeenWarnings } from "../src/warnings.js";
import { browserEnv, isBrowserEnvName } from "../src/childenv.js";
import { acquireLease } from "../src/license.js";
import { serve } from "../src/index.js";

const SECRET = "sk-test-not-for-the-browser";
const ENV_KEYS = ["HOME", "USERPROFILE", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "OPENAI_API_KEY",
  "CLEARCOTE_NO_WARN", "CLEARCOTE_LICENSE_KEY", "CLEARCOTE_OFFLINE_KEY", "CLEARCOTE_RUN_TOKEN",
  "CLEARCOTE_RUN_TOKEN_FILE", "CLEARCOTE_BINARY", "CLEARCOTE_BROWSER_VERSION", "CLEARCOTE_CLOUD", "CLEARCOTE_DOCKER",
  P.OPT_OUT_ENV, P.ENV_VAR] as const;
let savedEnv: Record<string, string | undefined>;
let root: string;
let cdp: { port: number; close: () => Promise<void> };

afterAll(() => {
  if (stub.savedProfileDir === undefined) delete process.env.CLEARCOTE_PROFILE_DIR;
  else process.env.CLEARCOTE_PROFILE_DIR = stub.savedProfileDir;
});

async function fakeCdpEndpoint(): Promise<{ port: number; close: () => Promise<void> }> {
  const server: HttpServer = createServer((_req, res) => {
    res.setHeader("content-type", "application/json");
    res.end("{}");
  });
  await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
  const addr = server.address();
  const port = typeof addr === "object" && addr ? addr.port : 0;
  return { port, close: () => new Promise<void>((r) => server.close(() => r())) };
}

beforeEach(async () => {
  savedEnv = Object.fromEntries(ENV_KEYS.map((k) => [k, process.env[k]]));
  root = mkdtempSync(join(tmpdir(), "cc-serveenv-"));
  const temp = join(root, "temp");
  const home = join(root, "home");
  for (const d of [temp, home]) mkdirSync(d);
  Object.assign(process.env, { HOME: home, USERPROFILE: home, TEMP: temp, TMP: temp, TMPDIR: temp,
    LANG: "en_US.UTF-8", LC_ALL: "en_US.UTF-8", OPENAI_API_KEY: SECRET });
  for (const k of ["CLEARCOTE_NO_WARN", "CLEARCOTE_LICENSE_KEY", "CLEARCOTE_OFFLINE_KEY", "CLEARCOTE_RUN_TOKEN",
    "CLEARCOTE_RUN_TOKEN_FILE", "CLEARCOTE_BINARY", "CLEARCOTE_BROWSER_VERSION", "CLEARCOTE_CLOUD", "CLEARCOTE_DOCKER",
    P.OPT_OUT_ENV, P.ENV_VAR]) delete process.env[k];
  stub.spawns.length = 0;
  resetSeenWarnings();
  vi.spyOn(process.stderr, "write").mockImplementation((() => true) as never);
  cdp = await fakeCdpEndpoint();
});

afterEach(async () => {
  await cdp.close();
  vi.restoreAllMocks();
  resetSeenWarnings();
  for (const k of ENV_KEYS) {
    if (savedEnv[k] === undefined) delete process.env[k];
    else process.env[k] = savedEnv[k];
  }
  rmSync(root, { recursive: true, force: true, maxRetries: 5 });
});

function fakeEngine(): string {
  const dir = join(root, "engine");
  mkdirSync(dir, { recursive: true });
  const p = join(dir, "chrome");
  writeFileSync(p, Buffer.from("\x7fELF\0--remote-debugging-port\0", "latin1"));
  return p;
}

async function served(options: Record<string, unknown> = {}): Promise<Record<string, string | undefined>> {
  const srv = await serve({ port: cdp.port, executablePath: fakeEngine(), headless: false, quiet: true,
    userDataDir: join(root, "udd"), ...options } as never);
  await srv.close();
  return stub.spawns.at(-1)!.env!;
}

function keyEverywhere(): void {
  process.env.CLEARCOTE_LICENSE_KEY = "cc_lic_from_the_environment";
  const dir = join(process.env.HOME!, ".clearcote");
  mkdirSync(dir, { recursive: true });
  writeFileSync(join(dir, "license.key"), "cc_lic_from_the_file");
}

describe("serve() inheritEnv / env", () => {
  it("inherits the whole environment by default", async () => {
    expect((await served()).OPENAI_API_KEY).toBe(SECRET);
  });

  it("inheritEnv: false passes only what a browser needs", async () => {
    const env = await served({ inheritEnv: false });
    expect(env.OPENAI_API_KEY).toBeUndefined();
    expect(env.LANG).toBe("en_US.UTF-8");
    expect(env.LC_ALL).toBe("en_US.UTF-8");
    expect(Object.keys(env).every((k) => isBrowserEnvName(k) || k.startsWith("CLEARCOTE_"))).toBe(true);
  });

  it("adds the caller's env last", async () => {
    const env = await served({ inheritEnv: false, env: { HTTPS_PROXY: "http://proxy:3128", LANG: "de_DE.UTF-8" } });
    expect(env.HTTPS_PROXY).toBe("http://proxy:3128");
    expect(env.LANG).toBe("de_DE.UTF-8");
    expect(env.OPENAI_API_KEY).toBeUndefined();
  });

  it.each([{ inheritEnv: "no" }, { inheritEnv: 0 }, { env: ["A=1"] }, { licenseFallback: "no" }])(
    "refuses %o before anything starts", async (bad) => {
      await expect(served(bad)).rejects.toThrow(TypeError);
      expect(stub.spawns).toHaveLength(0);
    });

  it("matches Windows names without case", () => {
    expect(browserEnv({ SystemRoot: "C:\\Windows", Path: "C:\\bin", AWS_SECRET_ACCESS_KEY: "x",
      XDG_RUNTIME_DIR: "/run/user/1000", MESA_LOADER_DRIVER_OVERRIDE: "llvmpipe" })).toEqual({
      SystemRoot: "C:\\Windows", Path: "C:\\bin", XDG_RUNTIME_DIR: "/run/user/1000", MESA_LOADER_DRIVER_OVERRIDE: "llvmpipe" });
  });
});

describe("licenseFallback: false", () => {
  it("acquireLease ignores the environment and the file", async () => {
    keyEverywhere();
    expect(await acquireLease({ licenseFallback: false, quiet: true })).toBeNull();
  });

  it("acquireLease ignores an offline key in the environment", async () => {
    process.env.CLEARCOTE_OFFLINE_KEY = join(root, "no-such-offline.key");  // reading it would throw
    expect(await acquireLease({ licenseFallback: false, quiet: true })).toBeNull();
  });

  it("serve drops an inherited run token and takes no lease", async () => {
    keyEverywhere();
    process.env.CLEARCOTE_RUN_TOKEN = "a-token-from-another-launch";
    const env = await served({ licenseFallback: false });
    expect(env.CLEARCOTE_RUN_TOKEN).toBeUndefined();
    expect(env.OPENAI_API_KEY).toBe(SECRET);  // licenseFallback alone leaves the rest of the environment
  });

  it("serve keeps an inherited run token by default", async () => {
    process.env.CLEARCOTE_RUN_TOKEN = "a-token-from-another-launch";
    expect((await served()).CLEARCOTE_RUN_TOKEN).toBe("a-token-from-another-launch");
  });
});
