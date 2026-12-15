/**
 * The environment serve() gives the browser it starts (mirrors sdk/python/clearcote/_childenv.py).
 *
 * By default the browser inherits this process's whole environment, as any child process does. An
 * application that embeds the SDK (an AI agent, a CI job) may hold API keys and other credentials in
 * its environment that a browser has no use for, so `serve({ inheritEnv: false })` passes only the
 * variables a browser needs to run: system paths, the user's home and temp folders, display, locale
 * and font settings. The SDK's own variables (run token, fonts, persona) are added after this, and a
 * caller's `env` on top of that, so nothing the browser needs from the SDK is lost.
 */

type Env = Record<string, string | undefined>;

/** Variables a browser needs, by exact name (compared case-insensitively: Windows names are). */
export const BROWSER_ENV_NAMES: ReadonlySet<string> = new Set([
  // every OS
  "PATH", "HOME", "USER", "LOGNAME", "TMPDIR", "TMP", "TEMP", "TZ", "LANG", "LANGUAGE",
  // Linux: display, session bus, fonts, Chromium's sandbox helper, bundled libraries
  "DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "FONTCONFIG_FILE",
  "FONTCONFIG_PATH", "CHROME_DEVEL_SANDBOX", "LD_LIBRARY_PATH",
  // macOS
  "__CF_USER_TEXT_ENCODING",
  // Windows: without SystemRoot a process cannot even open a socket
  "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "USERPROFILE", "USERNAME", "USERDOMAIN",
  "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "ALLUSERSPROFILE", "PUBLIC",
  "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)",
  "COMMONPROGRAMW6432", "COMPUTERNAME", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
  "PROCESSOR_IDENTIFIER", "OS",
]);

/** Variables a browser needs, by prefix: locale categories, XDG folders, Mesa / GL driver settings. */
export const BROWSER_ENV_PREFIXES: readonly string[] = ["LC_", "XDG_", "MESA_", "LIBGL_", "__GLX_"];

/** A run token in the parent's environment is a licence: the engine and the persona step both read it. */
export const RUN_TOKEN_NAMES: readonly string[] = ["CLEARCOTE_RUN_TOKEN", "CLEARCOTE_RUN_TOKEN_FILE"];

export function isBrowserEnvName(name: string): boolean {
  const upper = name.toUpperCase();
  return BROWSER_ENV_NAMES.has(upper) || BROWSER_ENV_PREFIXES.some((p) => upper.startsWith(p));
}

/** The part of `environ` (default `process.env`) a browser needs; everything else is left out. */
export function browserEnv(environ: Env = process.env): Env {
  const out: Env = {};
  for (const [k, v] of Object.entries(environ)) if (v !== undefined && isBrowserEnvName(k)) out[k] = v;
  return out;
}

/** Throw on a bad `inheritEnv` / `env` / `licenseFallback` before a lease or a temp folder exists. */
export function checkEnvOptions(inheritEnv: unknown, env: unknown, licenseFallback: unknown): void {
  if (typeof inheritEnv !== "boolean") throw new TypeError("clearcote serve: inheritEnv must be true or false");
  if (typeof licenseFallback !== "boolean") throw new TypeError("clearcote serve: licenseFallback must be true or false");
  if (env === undefined) return;
  if (env === null || typeof env !== "object" || Array.isArray(env)
      || !Object.values(env).every((v) => typeof v === "string" || typeof v === "number" || typeof v === "boolean")) {
    throw new TypeError("clearcote serve: env must be an object of string values");
  }
}

/**
 * The environment serve() starts from, before the SDK adds its own variables.
 *
 * `inheritEnv`   true: all of `environ`. false: only {@link browserEnv}.
 * `env`          the caller's own variables, added last (they win).
 * `keepRunToken` false drops a run token inherited from `environ` (`licenseFallback: false`): the
 *                browser then runs on the licence the caller passed, or on none.
 */
export function serveBaseEnv(
  inheritEnv = true,
  env?: Record<string, string | number | boolean>,
  keepRunToken = true,
  environ: Env = process.env,
): Env {
  const base: Env = inheritEnv ? { ...environ } : browserEnv(environ);
  if (!keepRunToken) {
    for (const name of Object.keys(base)) if (RUN_TOKEN_NAMES.includes(name.toUpperCase())) delete base[name];
  }
  if (env) for (const [k, v] of Object.entries(env)) base[k] = String(v);
  return base;
}
