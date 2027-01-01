# Clearcote MCP server

<!-- mcp-name: io.github.clearcotelabs/clearcote-mcp -->

Drive the open-source **Clearcote stealth Chromium** from any MCP client — Claude Desktop, Cursor,
Cline, Continue, or your own agent. One shared, coherent stealth browser; ~20 tools to navigate,
read, extract, click, fill, screenshot, and persist sessions — plus `get_cdp_endpoint`, which hands
the **same** stealth browser to any Playwright / Puppeteer / browser-use / Crawl4AI client.

The fingerprint is corrected in Chromium's **C++**, so you do **not** add `puppeteer-stealth` /
`undetected-chromedriver` / any JS patching — those self-reveal and undo it. Driving over CDP adds
no automation flags, so `navigator.webdriver` stays `false` and the persona is intact end to end.

---

## Run it

**Node (no install):**
```bash
npx clearcote-mcp
```
The launcher runs the Python server with `uvx` if you have [uv](https://docs.astral.sh/uv/), else with `pipx`, else
installs it with `pip` (a Python whose `pip install` is refused outside a virtual environment, as on Debian 12+,
Ubuntu 23.04+ and Homebrew, needs uv or pipx; the launcher says so).

**Python:**
```bash
pip install clearcote-mcp
clearcote-mcp            # stdio server
```

Both auto-download + SHA-256-verify the right Clearcote binary per OS on first use (native Windows
x64 + Linux x64).

## Add it to a client

Claude Desktop / Cursor / Cline `mcpServers` config:

```json
{
  "mcpServers": {
    "clearcote": {
      "command": "npx",
      "args": ["-y", "clearcote-mcp"],
      "env": {
        "CLEARCOTE_FINGERPRINT": "acct-1",
        "CLEARCOTE_PLATFORM": "windows",
        "CLEARCOTE_PROXY": "http://user:pass@host:port",
        "CLEARCOTE_GEOIP": "1"
      }
    }
  }
}
```

Claude Code:

```bash
claude mcp add clearcote --scope user -- npx -y clearcote-mcp
```

Codex (`~/.codex/config.toml`). The first `npx` run can take longer than the 10 s Codex allows by default:

```toml
[mcp_servers.clearcote]
command = "npx"
args = ["-y", "clearcote-mcp"]
startup_timeout_sec = 120
```

The **persona lives in the environment**, so the tool surface stays clean:

| env var | meaning |
|---|---|
| `CLEARCOTE_FINGERPRINT` | seed → one stable, coherent identity (same seed = same machine across runs) |
| `CLEARCOTE_PLATFORM` | `windows` \| `linux` \| `macos` \| `android` |
| `CLEARCOTE_BRAND` | `Chrome` \| `Edge` \| `Opera` \| `Vivaldi` |
| `CLEARCOTE_PROXY` | `http://user:pass@host:port` (routes all traffic) |
| `CLEARCOTE_GEOIP` | on by default: timezone, language and location follow the IP the browser goes online from (the proxy's, else yours). `1` → no start when that IP's region cannot be found; `0` → off |
| `CLEARCOTE_HUMANIZE` | on by default: the mouse moves along a path and text is typed key by key, so a click or a field takes a few seconds. `0` → off (not in cloud mode, which this does not change) |
| `CLEARCOTE_TIMEZONE` / `CLEARCOTE_ACCEPT_LANGUAGE` | explicit overrides |
| `CLEARCOTE_HEADLESS` | `0` for a visible window (default headless) |
| `CLEARCOTE_BINARY` | path to a specific Clearcote binary (optional) |
| `CLEARCOTE_CLOUD` | `1` → the shared browser is a **hosted** Clearcote session instead (needs `CLEARCOTE_API_KEY`) |
| `CLEARCOTE_COUNTRY` | the country a cloud browser goes online from, e.g. `nl`; needed before a login is shared with one (not with `CLEARCOTE_PROXY`) |
| `CLEARCOTE_API_KEY` | your `cc_live_...` key: cloud mode, and the `run_task` tool |

Hardening knobs: `CLEARCOTE_MCP_TOOL_TIMEOUT` (s), `CLEARCOTE_MCP_RUN_TIMEOUT` (s, `run_task`; default 900), `CLEARCOTE_MCP_WRITE_DIR` (sandbox for file
writes), `CLEARCOTE_MCP_ALLOW_ANY_PATH=1`, `CLEARCOTE_ALLOW_PRIVATE_EGRESS=1` (allow localhost /
private targets; still `http`/`https` only), `CLEARCOTE_MCP_PREWARM=0`, `CLEARCOTE_SERVE_PORT`, `CLEARCOTE_MCP_INLINE_IMAGE_MAX`
(bytes; default 200000: the largest screenshot also returned inline).

## Tools

**Read** · `read_page` (Markdown by default; `format="text"` or `"both"`) · `get_page_html` · `page_elements` (interactive elements +
selectors) · `evaluate_js` · `wait_for` · `current_page` · `get_cookies` · `list_tabs`
**Act** · `navigate` · `click` (selector or visible text) · `fill_field` (selector/label/placeholder/name)
· `press_key` · `new_tab` · `close_tab`
**Capture** · `screenshot_page` (saved under the sandbox dir; up to 200 KB also returned as an image) · `save_page_pdf`
**Session** · `save_profile` / `load_profile` (cookies + storage)
**Stealth / infra** · `get_egress_info` (public IP + active persona) · **`get_cdp_endpoint`** (attach any
other CDP client to the same stealth browser)

**Logins** · `connect_extension` (one-time code for the Clearcote browser extension) · `list_shared_logins` ·
`name_task` (what the extension calls this agent)

**Window** · `show_browser` (put the browser in a window on your screen, or hide it again; its tabs load again, so
unsent form text is lost. Not in cloud mode). Close the window yourself and the next call opens it again with its tabs;
the answer then has a `browser_restarted` note. With `CLEARCOTE_HEADLESS=0` the window opens at the first call, not when
the chat starts (`CLEARCOTE_MCP_PREWARM=1` opens it at the start).

### Logins from your own Chrome

With the Clearcote browser extension you share one site's login with the agent's browser, without a password in the
chat. Ask the agent to "connect the Clearcote extension", type its code into the extension once, then press **Share
login** on a site you are logged in to. The extension is not in the Chrome Web Store yet.

- The server keeps the login in memory: it is gone when the server stops, or when you press **Remove**. The browser
  keeps its cookies, encrypted, in a temporary profile on disk, deleted when the browser ends. Should the server be
  killed, the next one to start deletes that profile.
- With `CLEARCOTE_API_KEY` set, the user can move the browser to Clearcote cloud from the extension, and back. It starts
  empty each time: tabs and logins stay behind. A login goes to the cloud only if its user agreed to that for this
  login; accounts that open other sites (Google and the like) are refused there.
- The agent acts as you on that site. `get_cookies` hides the login's cookie values and `save_profile` leaves the site
  out, but `evaluate_js` and a client attached through `get_cdp_endpoint` can still read what the browser holds.
- **Remove** takes the login out of this browser. It does not end the session at the site: log out there for that. A
  login the agent made with it (another site, signed in to with Google) stays until that browser ends.
- Some sites tie a login to one device or address, or keep it in session storage or IndexedDB; those may ask you to
  log in again.
- The connection (a key, no login) is kept in `~/.clearcote/mcp-extension.json`; `CLEARCOTE_MCP_EXTENSION_FILE` moves
  it. **Disconnect** in the extension, or deleting the file, ends it.
- The extension names each agent by its chat. For Claude Code that is the chat's title, read from that chat's own file
  in `~/.claude/projects`; other agents name their task with `name_task`, else it is the project folder.
  `CLEARCOTE_MCP_LABEL` sets a fixed name. The name goes to the extension only.

`navigate` and `read_page` also return `http_status` (the shown document's HTTP status; `null` when there is none,
as for a local file or `about:blank`, or the browser has none for it) and `page_state`: `blocked` (HTTP 401, 403,
429 or 503), `empty` (under 20 characters of visible text: still loading, or nothing to read) or `ok`. Output
formats changed in 0.3.0: see [CHANGELOG.md](CHANGELOG.md).

**Cloud** · `run_task(task, url?, schema_json?)`: a whole task run by the hosted agent (Clearcote
Jet) on a cloud browser, returning its JSON result (`run_status`, `result.output`, `cost_eur`). Listed
only when `CLEARCOTE_API_KEY` is set.

## A challenge solver of your own (optional, off by default)

Clearcote ships no challenge solver and no model. If you installed a solver package yourself, you can let the agent
call it on the current page with the `solve_challenge` tool. The tool exists only when you name the solver:

| env | effect |
|---|---|
| `CLEARCOTE_CHALLENGE_SOLVER` | the solver's async class, as `package.module:ClassName`. Unset: no `solve_challenge` tool |
| `CLEARCOTE_CHALLENGE_TIMEOUT` | seconds one call may take (default 120) |
| `CLEARCOTE_CHALLENGE_MAX_CALLS` | calls per server run (default 20) |
| `CLEARCOTE_CHALLENGE_ON_SHARED_LOGINS` | `1` → also allowed on a site whose login you shared from your own Chrome |

- The class is created with no arguments and must have `async solve(page)`, taking the Playwright page. It reads its
  own key or model endpoint from its own settings; this server passes none.
- Nothing is solved by itself: the agent has to call the tool.
- A solver that uses a hosted model sends pictures of the page to that service. That is why the tool is refused on a
  site whose login you shared, unless you allow it.
- Not available in cloud mode.
- Use it only where you are allowed to automate: your own sites and tests, or sites whose terms permit it.

## Cloud mode

Set `CLEARCOTE_CLOUD=1` and `CLEARCOTE_API_KEY` and the shared browser runs on Clearcote's servers
instead of this machine: nothing to download, a residential IP included. Every tool works the same,
and the persona variables above still apply (`CLEARCOTE_BINARY` and `CLEARCOTE_SERVE_PORT` are
local-only and ignored). The one difference: a cloud session's CDP URL is single-use and the server
holds it, so `get_cdp_endpoint` has no endpoint to hand out; start your own hosted browser with
`clearcote.launch(cloud=True)` instead. Needs `clearcote` 0.34 or newer.

With `CLEARCOTE_COUNTRY` (or a country chosen in the extension) the browser goes online from that country, and asks for the
same address each time a session is started again while this server runs. The address can still change when its connection goes offline.

```json
{
  "mcpServers": {
    "clearcote": {
      "command": "npx",
      "args": ["-y", "clearcote-mcp"],
      "env": { "CLEARCOTE_CLOUD": "1", "CLEARCOTE_API_KEY": "cc_live_..." }
    }
  }
}
```

## Guardrails (built in)

- Every tool has a wall-clock timeout and returns a **structured error** instead of crashing the server.
- **Private addresses are refused** — only `http`/`https` urls, read the way the browser reads them (`file:`,
  `view-source:`, `chrome:` and every other scheme are always refused); this machine, the local network and cloud
  metadata endpoints are refused, for the url a tool gets and for every request the browser then makes (redirects,
  images, frames, script requests, popups), unless you opt in. Checking every request
  turns the browser's HTTP cache off. Not covered: WebSocket connections a page script opens, and a host name whose
  address changes between the check and the browser's own lookup (DNS rebinding).
- File writes are **confined** to a sandbox dir (no path traversal).
- Oversized text is **capped** so a response never floods the agent's context, with an explicit
  `<field>_truncated` flag.
- Everything a page controls (text, Markdown, HTML, element lists, script results and errors, titles, cookies, and
  the browser's error messages, which can quote the page) is **fenced** as untrusted data
  (`<untrusted_page_content>`), and nothing in it can pass for a fence tag.
- The shared browser is **rebuilt** automatically if it dies, and **closed** whenever the server stops (its input
  closed, Ctrl+C, Ctrl+Break, SIGTERM or SIGHUP), with its profile and temporary files. Not after a forced kill of
  the server; not a browser whose launch is still under way 20 s after the stop (the server waits no longer); and on
  Windows a Ctrl+Break also ends Playwright's driver at once, which leaves its `playwright-artifacts-*` folder in the
  temp directory.

## Just want the raw endpoint?

If you don't need the tools, run the browser as a standing CDP endpoint and attach your existing code:

```bash
clearcote-serve --port 9222 --fingerprint acct-1 --platform windows
# → prints http://127.0.0.1:9222 ; then:  connect_over_cdp / puppeteer.connect({browserURL})
```

See [USAGE.md](USAGE.md) for per-client examples. Part of
[clearcote-browser](https://github.com/clearcotelabs/clearcote-browser) (BSD-3).
