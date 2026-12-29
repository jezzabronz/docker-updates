"""One page: an icon per running container, and an Update button when its image has a newer version."""
import http.client, ipaddress, json, os, re, socket, ssl, subprocess, threading, time, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.environ.get("CONFIG_DIR") or "/config"
PORT = 8102
EVERY = max(float(os.environ.get("CHECK_HOURS") or 1), 0.25) * 3600
ADDRESS = os.environ.get("SERVER_ADDRESS", "").strip()   # where links point; empty means the address the page was opened with
NAMES = {h.strip().lower() for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h.strip()}
FIND_LINKS = os.environ.get("FIND_LINKS", "1") != "0"
HOST = os.environ.get("PROBE_HOST") or "host.docker.internal"  # the server, as seen from inside this container
SELF = os.environ.get("HOSTNAME", "")  # this container's own short id
L = "com.docker.compose."
ACCEPT = ", ".join("application/vnd." + t for t in (
    "oci.image.index.v1+json", "docker.distribution.manifest.list.v2+json",
    "oci.image.manifest.v1+json", "docker.distribution.manifest.v2+json"))

lock = threading.Lock()        # guards the three dictionaries
updating = threading.Lock()    # one update at a time
remote = {}                    # image name -> (digest or None, error)
jobs = {}                      # container name -> {"state": "waiting|working|done|failed", "text": ...}
checked = {"at": 0}
old = {"count": 0, "bytes": 0, "built": 0, "state": "", "text": "", "at": 0}   # images left behind by updates
links = {}                     # container id -> the web page found on its ports
tries = {}                     # container id -> how many times its ports have been tried


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and all(isinstance(v, dict) for v in d.values()):
            return d
        print(path, "ignored: it should be a list of names, each with its settings in { }", flush=True)
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        print(path, "ignored:", e, flush=True)
    return {}


CATALOG = read_json(os.path.join(HERE, "catalog.json"))   # image name -> what is known about that app
APPS = read_json(os.path.join(CONFIG, "apps.json"))       # container name -> the owner's own settings, which win
TILES = {"clock", "speed", "network", "fresh-cargo"}                     # icons that fill their tile
versions = {}                  # container id -> version, for the apps that have to be asked
filed = {}                     # container name -> the image its compose file names, or None if that can't be read


def run(*cmd, timeout=60, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw)


# ---------- Versions ----------
def tidy(v):
    """'1:11.8.8+maria~ubu2404' -> '11.8.8', 'v2.1.3' -> '2.1.3', '7.1.2.11103-ls333' -> '7.1.2.11103'"""
    v = re.sub(r"^\d+:", "", v.strip()).lstrip("v")
    v = re.sub(r"(-ls\d+|-[0-9a-f]{9,}|\+maria.*|-\d+\.el\d+|-\d+debian\d+)$", "", v)
    return v if re.match(r"\d+\.\d", v) else ""


def image_version(img):
    """The version written on the image, skipping ones that belong to the system it was built on."""
    conf = img.get("Config") or {}
    lab = conf.get("Labels") or {}
    env = dict(e.split("=", 1) for e in conf.get("Env") or [] if "=" in e)
    for k in ("MARIADB_VERSION", "MYSQL_VERSION"):
        if tidy(env.get(k, "")):
            return tidy(env[k])
    v = lab.get("org.opencontainers.image.version", "")
    if re.fullmatch(r"\d\d\.(04|10)", v):  # Ubuntu's own version, not the app's
        v = ""
    if env.get("NGINX_VERSION") and v.startswith(env["NGINX_VERSION"]):
        v = ""
    return tidy(v) or next((tidy(x) for k, x in lab.items() if re.fullmatch(r"(com\.)?\w+\.version", k) and tidy(x)), "")


def about(name, image):
    """Everything known about an app: the catalog entry for its image, then the owner's settings on top."""
    repo = split_image(image)[1] if image else ""
    known = CATALOG.get(repo) or CATALOG.get(repo.rsplit("/", 1)[-1]) or {}
    own = APPS.get(name, {})
    out = {**known, **own}
    if known.get("database"):
        out["title"] = own.get("title") or re.sub(r"[-_. ]+", " ", name).strip().capitalize()
    out.setdefault("title", re.sub(r"[-_. ]+", " ", name).strip().capitalize() or name)
    return out


def ask_version(c):
    cmd = about(c["name"], c["image"]).get("version")
    if not isinstance(cmd, list) or not cmd or c["state"] != "running" or c["id"] in versions:
        return
    try:
        r = run("docker", "exec", c["name"], *cmd, timeout=15)
        found = re.search(r"(?<![\d/])\d+\.\d+(\.\d+)*(-[a-z0-9]+)?|\b\d{6}(?=-[0-9a-f]{7,})", re.sub(r"\d{4}/\d\d/\d\d \S+", "", r.stdout + r.stderr))
        versions[c["id"]] = found.group(0) if found and not r.returncode else ""
    except subprocess.TimeoutExpired:
        versions[c["id"]] = ""


# ---------- Links ----------
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):
        return None


# Only used to see whether a port on this server shows a web page, so a home-made certificate is fine.
web = urllib.request.build_opener(NoRedirect, urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))


def is_page(url, any_reply=False):
    try:
        with web.open(url, timeout=3) as r:
            return any_reply or "html" in (r.headers.get("Content-Type") or "")
    except urllib.error.HTTPError as e:
        return any_reply or e.code in (301, 302, 303, 307, 308, 401)
    except Exception:
        return False


def find_link(c):
    if c["id"] in links or c["state"] != "running" or tries.get(c["id"], 0) >= 5:
        return
    app = about(c["name"], c["image"])
    known = app.get("port")
    # On the server's own network an image may list other ports, or none, so add the usual one.
    found = c["ports"] + ([(known, known)] if c["host_network"] and known and (known, known) not in c["ports"] else [])
    if "link" in app or not found:
        return
    tries[c["id"]] = tries.get(c["id"], 0) + 1
    path = app.get("path", "/")
    found = sorted(found, key=lambda p: (p[0] != known, p[1]))[:12]
    for inside, outside in found:
        for scheme in ("http", "https"):
            if is_page(f"{scheme}://{HOST}:{outside}{path}"):
                links[c["id"]] = f"{scheme}://{{host}}:{outside}{path}"
                return
    # Some apps refuse a visitor using an address they don't know. If it's the app's usual port, any reply will do.
    if found[0][0] == known:
        for scheme in ("https", "http"):
            if is_page(f"{scheme}://{HOST}:{found[0][1]}{path}", any_reply=True):
                links[c["id"]] = f"{scheme}://{{host}}:{found[0][1]}{path}"
                return


def link(c, app):
    """An address for the page to open. {host} becomes the server's address."""
    v = app["link"] if "link" in app else links.get(c["id"], "")
    v = "http://{host}" + v if isinstance(v, str) and v.startswith(":") else v
    return v if isinstance(v, str) and re.match(r"https?://", v) else ""


def ports(c, img):
    if c["HostConfig"].get("NetworkMode") == "host":
        return [(int(p.split("/")[0]),) * 2 for p in (img.get("Config") or {}).get("ExposedPorts") or {} if p.endswith("/tcp")]
    return sorted({(int(k.split("/")[0]), int(b["HostPort"])) for k, v in (c["NetworkSettings"].get("Ports") or {}).items()
                   if k.endswith("/tcp") for b in v or [] if b.get("HostIp") not in ("127.0.0.1", "::1")})


# ---------- What is running ----------
def containers():
    ids = run("docker", "ps", "-q", "--no-trunc").stdout.split()
    if not ids:
        return []
    # A container can vanish between the two calls, so keep whatever inspect does return.
    found = json.loads(run("docker", "inspect", *ids).stdout or "[]")
    images = {}
    for i in json.loads(run("docker", "image", "inspect", *{c["Image"] for c in found}).stdout or "[]"):
        images[i["Id"]] = i
    out = []
    for c in found:
        lab = c["Config"].get("Labels") or {}
        img = images.get(c["Image"], {})
        out.append({
            "name": c["Name"].lstrip("/"), "id": c["Id"], "image": c["Config"]["Image"],
            "digests": [d.split("@")[1] for d in img.get("RepoDigests") or []],
            "version": image_version(img), "ports": ports(c, img),
            "host_network": c["HostConfig"].get("NetworkMode") == "host", "made": (img.get("Created") or "")[:10], "state": c["State"]["Status"],
            "project": lab.get(L + "project"), "service": lab.get(L + "service"),
            "dir": lab.get(L + "project.working_dir"),
            "files": [f for f in (lab.get(L + "project.config_files") or "").split(",") if f],
            "env": [f for f in (lab.get(L + "project.environment_file") or "").split(",") if f]})
    return sorted(out, key=lambda c: c["name"].lower())


# ---------- What the registries have ----------
def split_image(image):
    """'plexinc/pms-docker' -> ('registry-1.docker.io', 'plexinc/pms-docker', 'latest')"""
    name = image.split("@")[0]
    tag = "latest"
    if ":" in name.rsplit("/", 1)[-1]:
        name, tag = name.rsplit(":", 1)
    host, _, rest = name.partition("/")
    if rest and ("." in host or ":" in host or host == "localhost"):
        if host in ("docker.io", "index.docker.io"):
            host, name = "registry-1.docker.io", rest
        else:
            return host, rest, tag
    else:
        host = "registry-1.docker.io"
    return host, name if "/" in name else "library/" + name, tag


def ask(url, token=None):
    head = {"Accept": ACCEPT, "User-Agent": "fresh-cargo"}
    if token:
        head["Authorization"] = "Bearer " + token
    return urllib.request.urlopen(urllib.request.Request(url, headers=head, method="HEAD"), timeout=20)


def latest(image):
    """The digest the registry has for this name now. HEAD requests, so nothing is downloaded."""
    host, repo, tag = split_image(image)
    url = f"https://{host}/v2/{repo}/manifests/{tag}"
    try:
        r = ask(url)
    except urllib.error.HTTPError as e:
        want = dict(re.findall(r'(\w+)="([^"]*)"', e.headers.get("WWW-Authenticate") or ""))
        if e.code != 401 or not want.get("realm", "").startswith("https://"):
            raise
        q = urllib.parse.urlencode({"service": want.get("service", ""), "scope": f"repository:{repo}:pull"})
        with urllib.request.urlopen(want["realm"] + "?" + q, timeout=20) as t:
            t = json.load(t)
        r = ask(url, t.get("token") or t.get("access_token"))
    with r:
        d = r.headers.get("Docker-Content-Digest")
    if not d:
        raise ValueError("the registry gave no version")
    return d


def check(images):
    def one(image):
        for attempt in (1, 2):
            try:
                got = (latest(image), None)
                break
            except Exception as e:
                got = (None, f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else str(e) or type(e).__name__)
                time.sleep(attempt)
        with lock:
            remote[image] = got
    todo, workers = list(images), []
    def work():
        while todo:
            try:
                one(todo.pop())
            except IndexError:
                return
    for _ in range(6):
        workers.append(threading.Thread(target=work))
        workers[-1].start()
    for w in workers:
        w.join()


def file_image(c):
    """The image the compose file names for this container. Updating follows the file, so it has to match."""
    try:
        r = compose(c, "config", "--format", "json", timeout=60)
    except (OSError, subprocess.TimeoutExpired):  # most often a folder outside STACKS_DIR
        return None
    if r.returncode:
        return None
    return (json.loads(r.stdout).get("services", {}).get(c["service"]) or {}).get("image")


def checker():
    while True:
        try:
            cs = containers()
            for c in cs:
                ask_version(c)
            if FIND_LINKS:
                with ThreadPoolExecutor(8) as pool:
                    list(pool.map(find_link, cs))
            cs = [c for c in cs if c["digests"]]
            due = time.time() - checked["at"] >= EVERY
            for c in cs:
                if c["service"] and c["files"] and (due or c["name"] not in filed):
                    filed[c["name"]] = file_image(c)
            check({c["image"] for c in cs if due or c["image"] not in remote})
            if due:
                count_old()
                checked["at"] = time.time()
        except Exception as e:
            print("check failed:", e, flush=True)
        time.sleep(60)


def status(c):
    if not c["digests"]:
        return "local", "Built on this server"
    digest, err = remote.get(c["image"], (None, None))
    if err:
        return "unknown", "Could not check: " + err
    if not digest:
        return "unknown", "Not checked yet"
    if digest in c["digests"]:
        return "current", "Up to date"
    if not (c["project"] and c["service"] and c["files"]):
        return "unknown", "Update available, but it has no compose file"
    if SELF and c["id"].startswith(SELF):
        return "unknown", "Update available. This page can't update itself: run docker compose pull, then docker compose up -d, in its folder"
    if c["name"] not in filed:
        return "unknown", "Not checked yet"
    if filed[c["name"]] is None:
        return "unknown", "Update available, but its compose file can't be read"
    if split_image(filed[c["name"]]) != split_image(c["image"]):
        return "unknown", "Update available, but its compose file says " + filed[c["name"]]
    return "update", "Update available"


# ---------- Updating ----------
def compose(c, *args, timeout):
    cmd = ["docker", "compose", "--ansi", "never", "-p", c["project"], "--project-directory", c["dir"]]
    for f in c["files"]:
        cmd += ["-f", f]
    for f in c["env"]:
        cmd += ["--env-file", f]
    return run(*cmd, *args, timeout=timeout, cwd=c["dir"], stdin=subprocess.DEVNULL)


def say(name, state, text=""):
    with lock:
        jobs[name] = {"state": state, "text": text, "at": time.time()}
    print(f"{name}: {state} {text}", flush=True)


def update(name):
    with updating:
        try:
            c = next((c for c in containers() if c["name"] == name), None)
            if not c:
                return say(name, "failed", "It is no longer running")
            filed[name] = file_image(c)  # the file may have been edited since the last check
            state, why = status(c)
            if state != "update":
                return say(name, "failed", why)
            for word, args, limit in (("Downloading", ["pull", c["service"]], 3600),
                                      ("Restarting", ["up", "-d", "--no-deps", c["service"]], 600)):
                say(name, "working", word)
                r = compose(c, *args, timeout=limit)
                if r.returncode:
                    lines = [x.strip() for x in r.stderr.splitlines() if x.strip()]
                    return say(name, "failed", f"{word} failed: " + (lines[-1] if lines else "no reason given")[:300])
            say(name, "working", "Checking it started")
            time.sleep(8)
            now = json.loads(run("docker", "inspect", name).stdout or "[]")
            if not now or now[0]["State"]["Status"] != "running" or now[0]["RestartCount"]:
                return say(name, "failed", "Updated, but it is not staying up. Check its logs.")
            check({c["image"]})
            c = next((c for c in containers() if c["name"] == name), None)
            if c:
                ask_version(c)
            count_old()
            say(name, "done", "Updated")
        except subprocess.TimeoutExpired:
            say(name, "failed", "It took too long and was stopped")
        except Exception as e:
            say(name, "failed", str(e)[:300])


# ---------- Old images ----------
class Docker(http.client.HTTPConnection):
    """Docker's own API, which gives exact sizes."""
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect("/var/run/docker.sock")


def docker_api(method, path, timeout=120):
    c = Docker("docker", timeout=timeout)
    try:
        c.request(method, path)
        r = c.getresponse()
        body = json.loads(r.read() or b"{}")
        if r.status != 200:
            raise OSError(body.get("message") or f"Docker answered {r.status}")
        return body
    finally:
        c.close()


def is_old(i):
    """No name and no container, running or stopped. An update leaves the previous image like this."""
    return not [t for t in i.get("RepoTags") or [] if t != "<none>:<none>"] and i.get("Containers") == 0


def count_old():
    d = docker_api("GET", "/system/df?type=image")
    # Newer versions of Docker put the list under ImageUsage.
    images = d.get("Images") or (d.get("ImageUsage") or {}).get("Items") or []
    gone = [i for i in images if is_old(i)]
    built = [i for i in gone if not [r for r in i.get("RepoDigests") or [] if not r.startswith("<none>")]]
    # Parts shared with other images aren't counted, so this is the least that will be freed.
    with lock:
        old.update(count=len(gone), built=len(built), bytes=sum(max(0, i["Size"] - max(0, i.get("SharedSize", 0))) for i in gone))


def remove_old():
    with updating:  # never while an update is part way through
        try:
            q = urllib.parse.quote(json.dumps({"dangling": ["true"]}))
            freed = docker_api("POST", "/images/prune?filters=" + q, timeout=1800).get("SpaceReclaimed", 0)
            state, text = "done", freed
        except Exception as e:
            state, text = "failed", str(e)[:300]
        try:
            count_old()
        except Exception as e:
            print("could not count old images:", e, flush=True)
        with lock:
            old.update(state=state, text=text, at=time.time())
        print("old images:", state, text, flush=True)


# ---------- The page ----------
def face(app):
    icon = str(app.get("icon") or "")
    return {"title": str(app["title"]), "icon": icon, "fill": bool(app.get("fill", icon in TILES))}


def listing():
    out = []
    cs = containers()
    with lock:
        tidy_up = {k: v for k, v in old.items() if k != "at"}
        if old["state"] == "done" and time.time() - old["at"] > 60:
            tidy_up["state"] = ""
        for c in cs:
            state, text = status(c)
            j = jobs.get(c["name"])
            if j and j["state"] == "done" and time.time() - j["at"] > 30:
                j = None
            app = about(c["name"], c["image"])
            out.append({"name": c["name"], **face(app), "link": link(c, app),
                        "version": versions.get(c["id"]) or c["version"], "made": c["made"], "image": c["image"], "status": state, "text": text, "running": c["state"] == "running",
                        "job": j and {"state": j["state"], "text": j["text"]}})
        seen = {c["name"] for c in cs}
        # A container is briefly missing while it is being replaced, or gone if the update failed.
        for n, j in jobs.items():
            if n not in seen and j["state"] in ("waiting", "working", "failed"):
                out.append({"name": n, **face(about(n, "")),
                            "link": "", "version": "", "made": "", "image": "", "status": "unknown", "text": "Not running", "running": False,
                            "job": {"state": j["state"], "text": j["text"]}})
    return {"containers": sorted(out, key=lambda c: c["title"].lower()), "checked": checked["at"], "address": ADDRESS, "old": tidy_up}


TYPES = {"svg": "image/svg+xml", "png": "image/png"}


def icons():
    """File name -> where it is. The owner's icons win over the built-in ones."""
    out = {}
    for d in (os.path.join(HERE, "icons"), os.path.join(CONFIG, "icons")):
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            if n.rsplit(".", 1)[-1] in TYPES:
                for ext in TYPES:
                    out.pop(n.rsplit(".", 1)[0] + "." + ext, None)
                out[n] = os.path.join(d, n)
    return out



class Handler(BaseHTTPRequestHandler):
    def send(self, code, body, kind="application/json", cache="no-store"):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", cache),
                     ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "SAMEORIGIN"),
                     ("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src 'self' data:")):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def local(self):
        """Only answer to an IP address or an allowed name, so another website can't reach this page through a made-up one."""
        host = re.sub(r":\d+$", "", self.headers.get("Host") or "").strip("[]").lower()
        if host == "localhost" or host in NAMES:
            return True
        try:
            return bool(ipaddress.ip_address(host))
        except ValueError:
            self.send(403, {"error": "Open this page by the server's IP address, or add this name to ALLOWED_HOSTS"})
            return False

    def do_GET(self):
        if self.path == "/health":
            return self.send(200, {"ok": True})
        if not self.local():
            return
        if self.path == "/":
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                page = f.read().replace(b"{{icons}}", json.dumps(sorted(icons())).replace("<", "\\u003c").encode())
            return self.send(200, page, "text/html; charset=utf-8")
        if self.path == "/api/containers":
            try:
                return self.send(200, listing())
            except Exception as e:
                return self.send(500, {"error": str(e)[:200]})
        if self.path == "/font.woff2":
            with open(os.path.join(HERE, "font.woff2"), "rb") as f:
                return self.send(200, f.read(), "font/woff2", "max-age=604800")
        name = self.path[len("/icons/"):] if self.path.startswith("/icons/") else ""
        have = icons() if name else {}
        name = urllib.parse.unquote(name)
        if name in have:
            with open(have[name], "rb") as f:
                return self.send(200, f.read(), TYPES[name.rsplit(".", 1)[-1]], "max-age=3600")
        self.send(404, {"error": "Not found"})

    def do_POST(self):
        # Browsers won't let another site send this header, so a stray web page can't press the button.
        if not self.local():
            return
        if self.headers.get("X-Fresh-Cargo") != "1":
            return self.send(403, {"error": "Not allowed"})
        if self.path == "/api/remove-old-images":
            with lock:
                if old["state"] != "working":
                    if not old["count"]:
                        return self.send(409, {"error": "There are no old images"})
                    old.update(state="working", text="")
                    threading.Thread(target=remove_old).start()
            return self.send(202, {"ok": True})
        if not self.path.startswith("/api/update/"):
            return self.send(404, {"error": "Not found"})
        name = urllib.parse.unquote(self.path[len("/api/update/"):])
        c = next((c for c in containers() if c["name"] == name), None)
        if not c:
            return self.send(404, {"error": "No such container"})
        with lock:
            if status(c)[0] != "update":
                return self.send(409, {"error": "No update available"})
            if jobs.get(name, {}).get("state") in ("waiting", "working"):
                return self.send(202, {"ok": True})
            jobs[name] = {"state": "waiting", "text": "Waiting", "at": time.time()}
        threading.Thread(target=update, args=(name,)).start()
        self.send(202, {"ok": True})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    threading.Thread(target=checker, daemon=True).start()
    print(f"Fresh Cargo on port {PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
