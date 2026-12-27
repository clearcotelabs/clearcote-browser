#!/usr/bin/env python3
"""Fetch the prebuilt host tools a Chromium 158 build needs that the source tarball does not carry
(a gclient checkout would download them; ungoogled's pruning removes a few more).

Every version, object name and hash is read from the source tree itself (DEPS, go.mod, rc.sha1, ...),
so nothing here needs editing for a point release. Idempotent. Usage: fetch_build_tools.py <src>
"""
import hashlib, io, json, os, re, shutil, stat, sys, tarfile, urllib.request, zipfile

SRC = os.path.abspath(sys.argv[1])
CIPD = "https://chrome-infra-packages.appspot.com/dl/"
GCS = "https://storage.googleapis.com/"
p = lambda *a: os.path.join(SRC, *a)
read = lambda *a: open(p(*a), encoding="utf-8").read()


def get(url, sha256=None, sha1=None):
    for attempt in range(3):
        try:
            data = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "curl/8"}), timeout=300).read()
            break
        except OSError:
            if attempt == 2:
                raise
    for want, algo in ((sha256, "sha256"), (sha1, "sha1")):
        if want and hashlib.new(algo, data).hexdigest() != want:
            sys.exit(f"FATAL: {algo} mismatch for {url}")
    return data


def write(path, data, mode=0o755):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    os.chmod(path, mode)


def untar(data, dest, strip=""):
    os.makedirs(dest, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as t:
        members = []
        for m in t.getmembers():
            name = m.name[2:] if m.name.startswith("./") else m.name
            if strip:
                if not name.startswith(strip + "/"):
                    continue
                name = name[len(strip) + 1:]
                if m.islnk() and m.linkname.startswith(strip + "/"):
                    m.linkname = m.linkname[len(strip) + 1:]
            m.name = name
            members.append(m)
        t.extractall(dest, members=members)


def step(name, done, fn):
    if os.path.exists(done):
        print(f"  {name}: present")
        return
    detail = fn()
    if not os.path.exists(done):
        sys.exit(f"FATAL: {name}: {done} still missing after the fetch")
    print(f"  {name}: fetched {detail or ''}")


g = {"Var": lambda n: "{%s}" % n, "Str": str}
exec(read("DEPS"), g)
DEPS, VARS = g["deps"], g["vars"]
VERSION = ".".join(re.findall(r"=(\d+)", read("chrome", "VERSION")))


def gcs(dep, cond=""):
    d = DEPS[dep]
    o = next(o for o in d["objects"] if cond in o.get("condition", ""))
    return get(f"{GCS}{d['bucket']}/{o['object_name']}", sha256=o["sha256sum"])


def cipd_file(package, version, member, dest):
    write(dest, zipfile.ZipFile(io.BytesIO(get(f"{CIPD}{package}/+/{version}"))).read(member))
    return version


step("gn", p("buildtools/linux64/gn"), lambda: cipd_file("gn/gn/linux-amd64", VARS["gn_version"], "gn", p("buildtools/linux64/gn")))
# gn 158 emits ninja validations ("|@"), which distro ninja < 1.11 cannot parse.
step("ninja", p("third_party/ninja/ninja"),
     lambda: cipd_file("infra/3pp/tools/ninja/linux-amd64", VARS["ninja_version"], "ninja", p("third_party/ninja/ninja")))
step("clang-format", p("buildtools/linux64-format/clang-format"),
     lambda: write(p("buildtools/linux64-format/clang-format"), gcs("src/buildtools/linux64-format")))
step("libclang", p("third_party/llvm-libclang/lib/libclang.so"),
     lambda: untar(gcs("src/third_party/llvm-libclang", 'host_os == "linux"'), p("third_party/llvm-libclang")))


def bidi():
    tmp = p("third_party/chromium-bidi/.fetch")
    untar(gcs("src/third_party/chromium-bidi/node_modules"), tmp)
    inner = os.path.join(tmp, "node_modules")
    shutil.copytree(inner if os.path.isdir(inner) else tmp, p("third_party/chromium-bidi/node_modules"), symlinks=True, dirs_exist_ok=True)
    shutil.rmtree(tmp)


step("chromium-bidi node_modules", p("third_party/chromium-bidi/node_modules/rollup"), bidi)


def tsgo():
    ver = re.search(r"version:\d+@[\d.]+", str(DEPS["src/third_party/typescript/linux-amd64/src"])).group()
    dest = p("third_party/typescript/linux-amd64/src")
    zipfile.ZipFile(io.BytesIO(get(f"{CIPD}chromium/third_party/typescript/linux-amd64/+/{ver}"))).extractall(dest)
    os.chmod(os.path.join(dest, "lib/tsc"), 0o755)
    return ver


step("typescript", p("third_party/typescript/linux-amd64/src/lib/tsc"), tsgo)


def esbuild():
    devtools = read("third_party/devtools-frontend/src/DEPS")
    ver = re.search(r"'third_party/esbuild'.*?version:\d+@(\d+\.\d+\.\d+)", devtools, re.S).group(1)
    meta = json.loads(get(f"https://registry.npmjs.org/@esbuild/linux-x64/{ver}"))["dist"]
    t = tarfile.open(fileobj=io.BytesIO(get(meta["tarball"], sha1=meta["shasum"])))
    write(p("third_party/devtools-frontend/src/third_party/esbuild/esbuild"), t.extractfile("package/bin/esbuild").read())
    return ver


step("esbuild", p("third_party/devtools-frontend/src/third_party/esbuild/esbuild"), esbuild)


def go():
    want = "go" + re.search(r"(?m)^go (\S+)", read("third_party/dawn/go.mod")).group(1)
    rels = [r for r in json.loads(get("https://go.dev/dl/?mode=json&include=all"))
            if r["stable"] and (r["version"] == want or r["version"].startswith(want + "."))]
    rel = max(rels, key=lambda r: [int(x) for x in r["version"][2:].split(".")])
    f = next(f for f in rel["files"] if (f["os"], f["arch"], f["kind"]) == ("linux", "amd64", "archive"))
    untar(get("https://go.dev/dl/" + f["filename"], sha256=f["sha256"]), p("third_party/dawn/tools/golang/linux-amd64"), strip="go")
    return rel["version"]


step("go", p("third_party/dawn/tools/golang/linux-amd64/bin/go"), go)


def gperf():
    host = shutil.which("gperf") or sys.exit("FATAL: gperf is required (apt-get install gperf)")
    os.makedirs(p("third_party/gperf/cipd/bin"), exist_ok=True)
    os.symlink(host, p("third_party/gperf/cipd/bin/gperf"))


step("gperf", p("third_party/gperf/cipd/bin/gperf"), gperf)


# Windows target only, harmless for Linux: the resource compiler and the prebuilt MIDL type libraries.
def rc():
    sha = read("build/toolchain/win/rc/linux64/rc.sha1").strip()
    write(p("build/toolchain/win/rc/linux64/rc"), get(f"{GCS}chromium-browser-clang/rc/{sha}", sha1=sha))
    return sha


step("rc", p("build/toolchain/win/rc/linux64/rc"), rc)


def tlb():
    url = f"https://chromium.googlesource.com/chromium/src/+archive/refs/tags/{VERSION}/third_party/win_build_output.tar.gz"
    t, n = tarfile.open(fileobj=io.BytesIO(get(url))), 0
    for m in t.getmembers():
        if m.isfile() and m.name.endswith(".tlb"):
            write(p("third_party/win_build_output", m.name), t.extractfile(m).read(), 0o644)
            n += 1
    write(p("third_party/win_build_output/.clearcote-tlb"), f"{n} from {VERSION}\n".encode(), 0o644)
    return f"{n} files"


step("MIDL type libraries", p("third_party/win_build_output/.clearcote-tlb"), tlb)

# A tarball has no .git, so location tags cannot be generated.
f = p("build/config/gclient_args.gni")
s = open(f, encoding="utf-8").read()
if "generate_location_tags = true" in s:
    open(f, "w", encoding="utf-8").write(s.replace("generate_location_tags = true", "generate_location_tags = false"))
print("OK: build tools present")
