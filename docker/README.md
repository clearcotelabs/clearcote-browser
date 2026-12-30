# clearcote — Docker

Run clearcote as a **CDP endpoint** that any Playwright / Puppeteer / browser-use / Crawl4AI /
Stagehand client attaches to over the Chrome DevTools Protocol — keep your automation code, swap
the browser.

## Pull & run

```bash
# the seccomp profile that lets Chrome run with its sandbox (it ships in the image; --tmpfs keeps
# docker from first copying the ~0.5 GB engine into a volume just to read this one file)
docker run --rm --tmpfs /opt/xdg-cache --entrypoint cat teamflatearth/clearcote /etc/clearcote/seccomp.json > clearcote-seccomp.json
docker run -d --rm -v clearcote-cache:/opt/xdg-cache --shm-size=1g -p 127.0.0.1:9222:9222 \
  --security-opt seccomp=clearcote-seccomp.json teamflatearth/clearcote
# CDP on http://localhost:9222
```

`-v clearcote-cache:/opt/xdg-cache` keeps the engine in a named volume. Keep it on every run: with a licence key,
a container started without it downloads the licensed engine (about 164 MB) again, and each of those downloads
counts against your key's download limit.

Without `--security-opt` the container still runs, with Chrome's sandbox off; see
[Chrome's sandbox](#chromes-sandbox).

In Windows PowerShell, `>` writes the file as UTF-16, which Docker cannot read as JSON. Copy the profile
out of the image instead (this works in any shell):

```bash
docker create --name cc-seccomp --tmpfs /opt/xdg-cache teamflatearth/clearcote
docker cp cc-seccomp:/etc/clearcote/seccomp.json clearcote-seccomp.json
docker rm cc-seccomp
```

```python
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://localhost:9222")
    page = browser.new_page(); page.goto("https://example.com"); print(page.title())
```

The image bakes in the signed clearcote Linux binary (SHA-256 verified), a base font set **and**
the Windows metric-clone fonts, and defaults to a coherent **native Linux** persona. The browser
runs **headful on a virtual X display (Xvfb) by default** — a real headed Chrome avoids the
headless-mode tells some detectors probe. Set `CC_HEADLESS=1` for the old pure-headless mode.

## Configure the persona (env vars)

| env | example | meaning |
|---|---|---|
| `CC_PLATFORM` | `windows` \| `linux` \| `macos` \| `android` | spoofed OS (default `linux`) |
| `CC_FINGERPRINT` | `user-7423` | seed → stable, unlinkable identity. Unset: a random seed per container, kept in the profile directory (printed at start); set but empty: no seed |
| `CC_BRAND` | `Edge` | brand (UA + UA-CH) |
| `CC_BRAND_VERSION` | `150.0.4078.65` | brand/version (drives TLS via `match-persona`) |
| `CC_ACCEPT_LANGUAGE` | `de-DE,de` | locale |
| `CC_TIMEZONE` | `Europe/Berlin` | IANA timezone |
| `CC_HARDWARE_CONCURRENCY` | `8` | `navigator.hardwareConcurrency` |
| `CC_GPU_VENDOR` / `CC_GPU_RENDERER` | `Google Inc. (NVIDIA)` / `ANGLE (NVIDIA …)` | WebGL strings |
| `CC_TLS_PROFILE` | `match-persona` | TLS ClientHello follows the claimed Chrome major |
| `CC_HEADLESS` | `1` | force pure-headless (default is **headful on Xvfb**) |
| `CC_SCREEN` | `1920x1080x24` | pin a screen size: sizes Xvfb and is also the screen, work area and window the persona claims, headed or headless. **Unset (the default since SDK 0.60), the seed's own display is used**: the entrypoint asks the engine for the persona's screen, work area and scale, creates the virtual display at exactly that size and pins nothing, so a seed is the same machine in the container as in a native launch |
| `CC_PIN_SCREEN` | `0` | neither: let the seed choose the claimed screen on the default `1920x1080` display (the two then disagree) |
| `CC_PORT` | `9222` | exposed CDP port |
| `CC_ALLOWED_HOSTS` | `browser.ns.svc.cluster.local` | extra host names clients may connect by, separated by commas — see [Connecting from another container](#connecting-from-another-container) |
| `CC_WIDEVINE` | `1` \| `0` | seed the Widevine CDM — **auto-on for every desktop persona** (`windows`, `linux`, `macos`; since SDK 0.60, Windows claims only before) |
| `CC_SHADER_DIALECT` | `hlsl` \| `0` | report ANGLE's translated shader as HLSL — **auto-on for `CC_PLATFORM=windows`** |
| `CLEARCOTE_LICENSE_KEY` | `cc_lic_...` | use the licensed engine instead of the bundled open one — see below |
| `CC_VERSION` | `<major>` \| `<exact build>` \| `r<N>` | with a **Pro** key: pin a major, an exact build or a revision (default: the newest your key allows). Free keys always get the latest build and are refused a pin |
| `CC_PROXY` | `http://user:pass@host:8080` \| `socks5://…` | send the browser's traffic through this proxy (http, https, socks4, socks5; the container refuses to start rather than go direct if it cannot apply it). A password is answered by the engine when it can (the licensed builds), otherwise by a relay on the container's own loopback. Pass it through `CC_SECRETS_FILE` to keep the password out of `docker inspect` |
| `CC_IDLE_EXIT_SECONDS` | `30` | images from `sdk-0.40.0`: stop once no CDP client has been connected for this long, counted from when the CDP endpoint first answers (default: never). Pair it with `--rm` so an abandoned container also disappears |
| `CC_SECRETS_FILE` | `/tmp/clearcote-secrets.json` | images from `sdk-0.40.0`: a JSON file holding `CLEARCOTE_LICENSE_KEY` and/or `CC_PROXY`, read once at start and deleted — see [Secrets](#secrets-and-docker-inspect) |
| `CLEARCOTE_FONT_DIRS` | `/fonts` | your own fonts, mounted into the container (e.g. a copy of a Windows machine's Fonts folder) — see [Fonts](#fonts) |
| `CLEARCOTE_FALLBACK_FONT_DIRS` | `/usr/local/share/clearcote/fonts` (set by the image) | fonts used only for characters nothing else covers — see [Fonts](#fonts) |
| `CC_WEBRTC_IP` | `203.0.113.7` \| `off` | the public address WebRTC reports. Unset: without `CC_PROXY`, the container's own, looked up at start (licensed engine only); behind `CC_PROXY`, none. `off`: none. See [Networking and WebRTC](#networking-and-webrtc) |
| `CC_EXTRA_ARGS` | `--lang=de` | extra Chrome switches, separated by spaces |
| `CC_PLATFORM_VERSION`, `CC_LOCATION`, `CC_WEBRTC_MDNS`, `CC_FINGERPRINT_PROFILE`, `CC_DEVICE_MEMORY`, `CC_COLOR_DEPTH`, `CC_MAX_TOUCH_POINTS`, `CC_STORAGE_QUOTA`, `CC_DEVICE_PIXEL_RATIO`, `CC_LIGHT_STEALTH`, `CC_DISABLE_GPU_FINGERPRINT`, `CC_FINGERPRINT_NOISE`, `CC_CANVAS_NOISE`, `CC_WEBGL_NOISE` (r70+), `CC_GPU_STRING_SPOOF`, `CC_FLAT_AREA_NOISE`, `CC_WEBGL_READ_MARGIN` (r57+), `CC_NOISE_PER_PROFILE` (r60+) | `CC_DEVICE_MEMORY=8` | the SDK `launch()` option of the same name in lower case (`CC_DEVICE_MEMORY=8` is `device_memory=8`); on/off options take `1` or `0`. See [Fingerprint options](../sdk/python/README.md#fingerprint-options) |

```bash
docker run -d --rm -v clearcote-cache:/opt/xdg-cache --shm-size=1g -p 127.0.0.1:9222:9222 \
  --security-opt seccomp=clearcote-seccomp.json \
  -e CC_PLATFORM=windows -e CC_FINGERPRINT=user-7423 -e CC_BRAND=Edge \
  teamflatearth/clearcote
```

### Windows persona on this Linux host

Two things switch on automatically when `CC_PLATFORM=windows`, because they are exactly the places
where running a Windows persona on a Linux host is readable as a contradiction:

* **Widevine CDM** — a build branded Google Chrome that claims Windows and carries no CDM is
  readable by any page.
* **Shader dialect** — the persona advertises a Direct3D renderer, but ANGLE's Vulkan backend
  answers `getTranslatedShaderSource()` with a SPIR-V dump, so the renderer string and the dialect
  beside it name two different graphics backends.

Neither applies to a Linux persona, so the default container is unchanged. Override either with
`CC_WIDEVINE=0` / `CC_SHADER_DIALECT=0`. Rendering is unaffected by the dialect setting — only the
debug-extension query changes — and engines older than **151 r15** ignore it. See
[/docs/shader-dialect](https://www.clearcotelabs.com/docs/shader-dialect).

### Fonts

The browser sees only the fonts the SDK points it at: the release's bundled Windows metric-compatible
clones, then the directories below. Nothing else under `/usr/share/fonts` reaches it, so a host font can
never change the widths a Windows persona reports.

* **Script fonts (built in).** The image puts colour emoji, CJK (WenQuanYi Zen Hei, IPA Gothic) and Noto
  fonts for the other scripts a Windows machine draws out of the box (Arabic, Armenian, Bengali, Cherokee,
  Devanagari, Ethiopic, Georgian, Gujarati, Gurmukhi, Kannada, Khmer, Lao, Malayalam, Myanmar, Sinhala,
  Tamil, Telugu, Thai, Tibetan, …) in `/usr/local/share/clearcote/fonts`, and `CLEARCOTE_FALLBACK_FONT_DIRS`
  lists it after the bundle. They are used only for characters the bundle cannot draw, so those characters
  render instead of showing as empty boxes. No Latin family is added.
* **Your own fonts.** Mount a directory of fonts, typically a copy of a Windows machine's
  `C:\Windows\Fonts`, and name it in `CLEARCOTE_FONT_DIRS`. It is listed ahead of the bundle. On an engine
  that lets a genuine face win over its lookalike (the licensed build from r32), every family it provides
  renders as itself, and Helvetica, Times, Courier and the CSS generics follow. Older engines keep drawing
  the lookalikes and use the directory only for characters nothing else covers. Only use fonts you are
  licensed to use.

```bash
docker run -d --rm -v clearcote-cache:/opt/xdg-cache --shm-size=1g -p 127.0.0.1:9222:9222 \
  --security-opt seccomp=clearcote-seccomp.json \
  -v /srv/windows-fonts:/fonts:ro -e CLEARCOTE_FONT_DIRS=/fonts \
  -e CC_PLATFORM=windows teamflatearth/clearcote
docker exec <container> clearcote info --quick   # which scripts render, which families are genuine
```

Inside the image `clearcote info` also says `Container       Docker (Clearcote image)` and prints the `CC_PLATFORM`, `CC_PLATFORM_VERSION` and `CC_HEADLESS` you set (no other variables). For a blocked-site report run `docker exec <container> clearcote info --proxy "<your proxy>"` and paste the output.

## Licensed engine (Free with GitHub or Pro)

The image bakes in the **open** engine. Set `CLEARCOTE_LICENSE_KEY` and the container resolves the
**licensed** engine instead (the newest build your key allows), downloading it once into the cache volume:

```bash
docker run -d --rm -v clearcote-cache:/opt/xdg-cache --shm-size=1g -p 127.0.0.1:9222:9222 \
  --security-opt seccomp=clearcote-seccomp.json \
  -e CLEARCOTE_LICENSE_KEY=cc_lic_... \
  teamflatearth/clearcote
```

- **Mount the cache volume.** Without it every new container downloads the engine again.
- **One licence seat per running container.** The container takes a seat when its browser starts,
  keeps it while the browser runs, and gives it back on `docker stop`. If the seat can't be taken
  (limit reached, key revoked, no network), the container exits with the reason instead of starting
  a browser that can't run.
- **Free keys** (sign in with GitHub at [clearcotelabs.com](https://clearcotelabs.com/pricing#free))
  run **one browser at a time** across all your containers: a second container exits with
  `The free tier runs one browser at a time` until the first is stopped. They need an image built
  from **SDK 0.30.0 or newer** (`sdk-0.40.0` for `CC_SECRETS_FILE` and `CC_IDLE_EXIT_SECONDS`, `sdk-0.41.0`
  for Chrome's sandbox) — `docker pull teamflatearth/clearcote` to refresh. An older image is
  refused outright on a free key, because the licensed browser expects the container to keep its
  licence current while it runs; that is also what stops a running free container within a couple of
  minutes if the key is revoked, checked in elsewhere, or over its limit.
- **Pro keys** have no cap on containers during the beta.
- The container needs outbound HTTPS to `clearcotelabs.com` for the licence.

## Networking and WebRTC

WebRTC tells a page this browser's public address in its ICE candidates. The engine reports `CC_WEBRTC_IP` as
that address. **When `CC_WEBRTC_IP` is unset and there is no `CC_PROXY`, the container looks up its own public
address at start** (images from serve protocol 4), the same way the SDKs' geoip does for a launch of their own. The
log says which address it used and where it came from:

```
[clearcote] WebRTC IP: 203.0.113.7 (this container's public address, looked up at start; set CC_WEBRTC_IP to choose it)
```

**Behind `CC_PROXY` it is left unset** (since `sdk-0.71.0`). The image has no UDP relay, so no packet leaves from the
proxy's exit: a server-reflexive candidate at the exit IP would be an address no STUN server ever saw, and sites that
run their own STUN servers prove such an address fake. With no address the browser gathers no candidates behind the
proxy, which is what Chrome itself shows under its `disable_non_proxied_udp` policy. An explicit `CC_WEBRTC_IP` behind
a proxy is still used, and the log warns about it.

Measured on Docker Desktop (Windows, WSL 2) with the licensed engine and a residential proxy (http and socks5),
gathering ICE candidates against two public STUN servers (Google's and Cloudflare's) and comparing them with the
address the same page's HTTP requests came from (before `sdk-0.71.0`, an unset address behind a proxy was the
looked-up exit, the second row):

| `CC_PROXY` | `CC_WEBRTC_IP` | candidates the page gets |
|---|---|---|
| unset | unset (looked up) | one server-reflexive candidate with this machine's public IP, and a `.local` host candidate |
| http or socks5 | unset (before `sdk-0.71.0`: looked up) | one server-reflexive candidate with the proxy's exit IP, the same address the page's HTTP requests came from, and a `.local` host candidate; none since `sdk-0.71.0` |
| any | an address | one server-reflexive candidate with that address, as given, and a `.local` host candidate |
| any | `off` | none |

- **Nothing leaks.** No candidate carried the container's own address (`172.17.x.x` on the default bridge) or,
  with a proxy, the real public IP of the machine running Docker. Local addresses only appear as `.local` names.
- **With a proxy**, the entrypoint also sets Chrome's `disable_non_proxied_udp` WebRTC policy and turns QUIC off,
  so no UDP leaves around the proxy. A server-reflexive candidate there would be the address given, not one a STUN
  server saw, which is why none is reported unless you set one.
- **`CC_WEBRTC_IP=off`** (or set but empty) skips the lookup and reports no address. The browser then reports no
  candidates at all, where a regular Chrome always reports at least a `.local` host candidate, and a page can
  notice that.
- **A rotating proxy.** The address is looked up once, at start. When the proxy hands out a new exit per
  connection or over time, the address goes stale and a page can see the mismatch: use a sticky session.
- **If the lookup fails** (no answer within `CLEARCOTE_GEOIP_TIMEOUT_SECONDS`, 10 s by default), the container
  logs a warning and starts without an address. `CLEARCOTE_GEOIP_ECHO_URL` names your own IP-echo endpoint, as
  for the SDKs.
- **The open engine** (no licence key) is not looked up for: without a proxy it never finishes ICE gathering with
  an address set. An explicit `CC_WEBRTC_IP` is still used.
- **Bridge or host networking: the same results.** With `--network host` there were two `.local` host
  candidates instead of one (one per network interface the browser saw). On Docker Desktop, `--network host`
  is the network of Docker's own virtual machine, not of your computer, unless host networking is turned on in
  Docker Desktop's settings; while it is off, `-p` does not apply and the CDP port cannot be reached from your
  computer.
- **The SDKs' Docker launch** (`launch()` on macOS, or `docker=True`) does its own geoip lookup before the
  container starts and passes the matching timezone, language and location, and without a proxy the address as
  `CC_WEBRTC_IP`. With `geoip=False`, or through a proxy, it passes `CC_WEBRTC_IP=off` to an image that would
  otherwise look it up.
- **SOCKS5 UDP relay.** The image has no variable of its own for it: `CC_EXTRA_ARGS=--socks5-udp` turns it on
  for a `socks5://` proxy. UDP is only relayed through a proxy given as an IP address, and only by a proxy
  that accepts UDP associations (many residential SOCKS5 plans refuse them). The entrypoint does not check
  either, and keeps HTTP/3 off. Through a proxy given as an IP address that refuses UDP associations, the page
  got no server-reflexive candidate and an ICE error (701) for each STUN server, while pages loaded normally;
  given by name, UDP was not relayed and the candidates were the ones above. The SDKs ask the proxy first and
  launch without the relay when it refuses; their Docker launch does not take the `socks5_udp` option.

## Connecting from another container

Containers on the same Docker network connect by service or container name: `http://clearcote:9222`. Names without a
dot and names under `.internal` (`host.docker.internal`) work as they are.

Any other name with a dot is refused with `Host header is specified and is not an IP address or localhost`. That is
Chrome's protection against web pages that point their own domain at your CDP port. If you connect by such a name
yourself, for example a Kubernetes service, list it in `CC_ALLOWED_HOSTS`. Only list names you control.

## Security

The CDP endpoint is **full browser control**. Publish it only to trusted networks — bind it
host-local with `-p 127.0.0.1:9222:9222`, or keep it on an internal Docker network. Never expose
`:9222` to the public internet.

### Chrome's sandbox

Chrome's Linux sandbox runs every renderer (the process that parses and runs a page) in user, PID and
network namespaces of its own, under a seccomp-bpf filter, so a page that compromises its renderer is
still confined to it. With `--no-sandbox` that renderer has everything the container's user has: its
files, its network and its other processes. (`--no-sandbox` also raises Chrome's "unsupported
command-line flag" warning bar, which the entrypoint then has to keep off the screen with another switch.)

Docker's default seccomp profile refuses the calls that create those namespaces. So the entrypoint
checks first: it makes the same calls Chrome's sandbox makes, and runs Chrome **with** its sandbox
when they work. When they do not, it runs Chrome with `--no-sandbox`, exactly as before, and logs one
line saying why and how to turn the sandbox on, for example:

```
[clearcote] sandbox: OFF, Chrome runs with --no-sandbox: clone(CLONE_NEWUSER) failed (Operation not permitted): the container's seccomp profile blocks the namespaces Chrome's sandbox needs (Docker's default profile does). To turn the sandbox on, start the container with --security-opt seccomp=<profile>; ...
```

With the profile it logs `[clearcote] sandbox: on (...)`, and the `serve-state` line carries
`"sandbox": true`.

**The profile.** [`seccomp.json`](seccomp.json) (also in the image at `/etc/clearcote/seccomp.json`)
is Docker's default profile as published in moby/profiles seccomp v0.2.3 (the one Docker 29.5 to 29.8
build in), unchanged, with two rules appended. Each carries a `"comment"` starting with `clearcote:`;
drop those two and you have that file again. It is not your daemon's own built-in default: passing it
replaces that default, whatever Docker version it came with, by v0.2.3's rules plus these two.

| addition | why Chrome needs it |
|---|---|
| `clone` with `CLONE_NEWUSER`, `CLONE_NEWPID`, `CLONE_NEWNET` (mask `0x0E020000` must be clear: mount, cgroup, UTS and IPC namespaces stay refused) | `clone(CLONE_NEWUSER)` checks that user namespaces work, `clone(CLONE_NEWUSER\|CLONE_NEWPID\|CLONE_NEWNET)` starts the zygote, `clone(CLONE_NEWPID)` starts each renderer |
| `unshare(CLONE_NEWUSER)`, that exact flag only | Chrome's check that a user without privileges can create a user namespace calls it inside the first one |

Nothing else is needed: the calls were measured on the engine this image ships (a profile that logs
instead of refusing showed exactly these two; with either rule removed Chrome aborts at start). Do
not use `--privileged`, `--cap-add SYS_ADMIN` or `seccomp=unconfined` instead: they also let the
sandbox run, but turn off far more of the container's protection.

**What the profile gives up.** With it, any process in the container, not only Chrome, can create a
user namespace with its own network namespace and hold `CAP_NET_ADMIN` inside it. That reaches kernel
networking code (netfilter and nf_tables among it) which Docker's default profile keeps out of reach,
and which has had privilege-escalation bugs. Chrome's renderers, where untrusted pages run, stay under
Chrome's own seccomp-bpf filter, which refuses these calls; the browser process and anything else that
runs in the container (`docker exec` included) does not. On balance it is still the better trade:
without the sandbox, a compromised renderer has everything the container's user has.

```bash
docker run -d --rm -v clearcote-cache:/opt/xdg-cache --shm-size=1g -p 127.0.0.1:9222:9222 \
  --security-opt seccomp=clearcote-seccomp.json teamflatearth/clearcote
```

```yaml
# docker compose
services:
  clearcote:
    image: teamflatearth/clearcote
    ports: ["127.0.0.1:9222:9222"]
    shm_size: "1gb"
    volumes: ["clearcote-cache:/opt/xdg-cache"]
    security_opt: ["seccomp=./clearcote-seccomp.json"]
volumes:
  clearcote-cache:
```

The SDKs' Docker launch (`launch()` on macOS, or `docker=True` / `CLEARCOTE_DOCKER=1` on any OS) passes the profile itself to an image that uses it (serve protocol 3), on a
Docker that runs on an x86_64 CPU. On another CPU (Docker Desktop on Apple silicon) the image runs
emulated, and the sandbox has not been tried under that emulation yet, so it stays off there. When
`docker info` does not say which CPU Docker runs on, it stays off too, with one warning.

The sandbox also needs:

- **the image's own user.** Chrome's sandbox does not run as root, so with `--user 0` the container
  falls back (and says so).
- **`CAP_SYS_CHROOT`**, which Docker grants by default; `--cap-drop ALL` removes it (add
  `--cap-add SYS_CHROOT` back).
- **a host that allows unprivileged user namespaces.** Most do. The log line names the setting when
  one refuses them: `kernel.unprivileged_userns_clone=0`, `user.max_user_namespaces=0`, or an AppArmor
  policy that restricts them (`kernel.apparmor_restrict_unprivileged_userns=1`).
- **an amd64 machine.** An emulator running the amd64 image on another CPU may refuse the namespace
  flags, or pass them and then not run a seccomp-bpf filter written for amd64. The entrypoint tries
  both before Chrome starts; the container then falls back and says so.

To turn the sandbox off on purpose, pass `CC_EXTRA_ARGS=--no-sandbox`. These in `CC_EXTRA_ARGS` turn
it off too, because Chrome cannot run its sandbox with them here: `--no-zygote`,
`--disable-namespace-sandbox` (this image has no setuid sandbox to fall back on),
`--renderer-cmd-prefix=` (Chrome then starts renderers itself, outside the sandbox's namespaces), and
`--canvas-bridge-url=` (the [canvas bridge](../docs/CANVAS-BRIDGE.md) opens its socket from the
renderer, which the sandbox does not allow).

### Secrets and `docker inspect`

Every variable passed with `-e` is part of the container's configuration: anyone who can run
`docker inspect` on it reads `CLEARCOTE_LICENSE_KEY`, and the password inside a `CC_PROXY` URL, in
plain text (as do `docker compose config` and most container dashboards). To keep them out of the
configuration, put them in a JSON file inside the container instead and point `CC_SECRETS_FILE` at it;
the entrypoint reads the file once and deletes it:

```bash
id=$(docker create --rm --shm-size=1g -p 127.0.0.1:9222:9222 --security-opt seccomp=clearcote-seccomp.json \
  -e CC_SECRETS_FILE=/tmp/clearcote-secrets.json \
  -v clearcote-cache:/opt/xdg-cache teamflatearth/clearcote)
# a file owned by the image's user (uid 10001), e.g. built with: tar --owner=10001 --group=10001 --mode=600
docker cp - "$id:/tmp" < clearcote-secrets.tar
docker start "$id"
```

The SDKs' Docker launch (`launch()` on macOS, where there is no native build, or `docker=True` anywhere)
does exactly that. Anyone with access to the Docker daemon can still read a running container's memory and files, so
treat daemon access as access to the key.

A secrets file keeps a proxy's password out of the configuration, not out of the process list: the licensed
engine logs in to the proxy itself, so its username and password are on the browser's command line
(`--proxy-auth` for an http or https proxy, `--socks5-credentials` for SOCKS5). Anyone who can list the
container's processes sees them: `docker top`, and `ps` on a Linux machine that runs the container. The open
engine keeps the password in the entrypoint's relay instead, off the command line.

## Notes

- Each image tag is built from one SDK release: `sdk-<version>` (e.g. `sdk-0.46.0`), `<browser>` (the
  open binary it bakes in, e.g. `0.1.0-pre.27`) and `latest`. Rebuild + verify this image yourself:
  `docker build -t clearcote .` — every layer is auditable.
- `--disable-dev-shm-usage` is set; the SDKs still pass `--shm-size=1g`, and the examples here do the same.
- The image carries the label `com.clearcotelabs.serve-protocol` (2: it takes `CC_SECRETS_FILE` and
  `CC_IDLE_EXIT_SECONDS`; 3: it also runs Chrome's sandbox when the container allows it; 4: it also looks up an unset `CC_WEBRTC_IP` and takes
  `CC_WEBRTC_IP=off`), and its
  entrypoint logs one `[clearcote] serve-state {...}` line saying what it applied: the engine that
  resolved (`licensed` or `open`), the proxy, how a proxy's password is answered (`engine` or `relay`),
  the idle exit, the sandbox. The SDKs' Docker launch reads the label before it starts a
  container (an image without it gets plain variables, with a warning, and is refused a proxy password it
  cannot answer) and refuses a container whose log does not show the licensed engine when a key was
  given, or the proxy (and its login) when one was given.
- The SDKs' Docker launch starts this image with `--rm`, `--platform linux/amd64`, `--shm-size 1g`,
  `-p 127.0.0.1::9222`, `CC_IDLE_EXIT_SECONDS=30`, the seccomp profile (serve protocol 3, on an x86_64
  Docker only), the `clearcote-cache` volume (with a licence key only) and owner labels
  (`com.clearcotelabs.sdk-launch`, `com.clearcotelabs.owner-host`, `com.clearcotelabs.owner-token`), so a
  container whose program was killed stops on its own and is removed; the next launch from the same user
  and machine removes any whose owner process is certainly gone at once (never one from another machine or
  container sharing the Docker daemon). Several licensed launches share the `clearcote-cache` volume; the
  first one downloads the engine and the others wait for it.
- `tini` is PID 1, so browser helper processes that exit inside the container (for example from
  scripts you `docker exec` that launch their own browsers) are reaped instead of piling up as
  `<defunct>` entries. `docker stop` still reaches the browser and releases the licence seat.
- The image runs as a **non-root** user (`cc`). Running the browser as **root** in your own container
  works with the open build from Chromium 151 (`0.1.0-pre.25`) on, an official build with DCHECKs
  compiled out. The open 150 build (`0.1.0-pre.23`) and older were compiled with DCHECKs, and
  Chromium's process-priority call aborts them when a root container refuses the call: for those, add
  `--cap-add=SYS_NICE` or run as a normal user.
- There is no GPU in the container, so WebGL renders in software through the backend that matches
  the GPU the persona names: a Linux persona (Mesa/OpenGL) through Mesa's own GL on the Xvfb display
  (headful, the default), a Windows persona (Direct3D11) through SwiftShader. Under `CC_HEADLESS=1`
  there is no display, so a Linux persona renders through Mesa over EGL instead (same limits).
  A `--use-angle=` in `CC_EXTRA_ARGS` wins.
  Pair with the [canvas bridge](../docs/CANVAS-BRIDGE.md) for real-GPU pixel coherence.
