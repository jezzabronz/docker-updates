"""One page: an icon per running container, and an Update button when its image has a newer version."""
import hmac, html, http.client, ipaddress, json, os, re, signal, socket, ssl, subprocess, sys, threading, time, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pin

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.environ.get("CONFIG_DIR") or "/config"
PORT = 8102
STARTED = time.time()
VERSION = os.environ.get("APP_VERSION", "")   # set when the image is built
EVERY = max(float(os.environ.get("CHECK_HOURS") or 1), 0.25) * 3600
ADDRESS = os.environ.get("SERVER_ADDRESS", "").strip()   # where links point; empty means the address the page was opened with
NAMES = {h.strip().lower() for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h.strip()}
FIND_LINKS = os.environ.get("FIND_LINKS", "1") != "0"
KEY = os.environ.get("ACCESS_KEY", "").strip()   # every request must carry it. Empty: locked until one is set. "off": open to anyone
OPEN = KEY.lower() == "off"
HTTPS = os.environ.get("HTTPS", "").strip().lower() not in ("", "0", "no", "off", "false")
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
checked = {"at": 0, "busy": False}
wake = threading.Event()       # set to check now instead of waiting
old = {"count": 0, "bytes": 0, "built": 0, "state": "", "text": "", "at": 0}   # images left behind by updates
links = {}                     # container id -> the web pages found on its ports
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
CHOICES = os.path.join(CONFIG, "choices.json")
choices = read_json(CHOICES)                              # container name -> the port picked on the page
APPS = read_json(os.path.join(CONFIG, "apps.json"))       # container name -> the owner's own settings, which win
TILES = {"clock", "speed", "network", "fresh-cargo"}                     # icons that fill their tile
versions = {}                  # container id -> version, for the apps that have to be asked
filed = {}                     # container name -> the image its compose file names, or None if that can't be read


# Compose prefers these to an app's own .env file, so this page's settings must not reach other apps' compose files.
OWN = ("ACCESS_KEY", "HTTPS", "SERVER_ADDRESS", "ALLOWED_HOSTS", "CHECK_HOURS", "FIND_LINKS", "APP_VERSION", "CONFIG_DIR", "PROBE_HOST")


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


# ---------- What's new ----------
def project_notes(image, labels):
    """The releases page of the GitHub project that the image says it comes from, or ''."""
    m = re.match(r"https://github\.com/([\w.-]+)/([\w.-]+?)(\.git)?(/|$)", str(labels.get("org.opencontainers.image.source") or ""), re.A)
    if not m:
        return ""
    # An image can carry the label of the one it was built on. So the project has to share a word with the image's name.
    words = lambda s: set(re.findall(r"[a-z0-9]+", s.lower())) - {"docker", "image", "images", "container", "server", "app", "library", "latest"}
    return f"https://github.com/{m[1]}/{m[2]}/releases" if words(split_image(image)[1]) & words(m[1] + " " + m[2]) else ""


def notes(c, app):
    v = app.get("notes", c.get("notes", ""))
    return v if isinstance(v, str) and re.match(r"https?://", v) else ""


# ---------- Links ----------
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):
        return None


# Only used to see whether a port on this server shows a web page, so a home-made certificate is fine.
web = urllib.request.build_opener(NoRedirect, urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))


def page_at(url, any_reply=False):
    """The title of the web page there ('' if it has none), or None if there is no page."""
    try:
        with web.open(url, timeout=8) as r:
            if "html" not in (r.headers.get("Content-Type") or ""):
                return "" if any_reply else None
            found = re.search(r"<title[^>]*>(.*?)</title>", r.read(100000).decode("utf-8", "replace"), re.S | re.I)
            title = " ".join(html.unescape(found.group(1)).split())[:60] if found else ""
            return "" if title.lower().startswith("loading") else title
    except urllib.error.HTTPError as e:
        return "" if any_reply or e.code in (301, 302, 303, 307, 308, 401) else None
    except Exception:
        return None


def open_ports(c, app):
    """[(port inside, port on the server)], the app's usual one first."""
    known = app.get("port")
    # On the server's own network an image may list other ports, or none, so add the usual one.
    more = [(known, known)] if c["host_network"] and known and (known, known) not in c["ports"] else []
    return sorted(c["ports"] + more, key=lambda p: (p[0] != known, p[1]))[:12]


def path_for(app, inside):
    return app.get("path", "/") if inside == app.get("port") or not app.get("port") else "/"


def probe(app, port, any_reply=False):
    inside, outside = port
    for scheme in ("https", "http") if any_reply else ("http", "https"):
        title = page_at(f"{scheme}://{HOST}:{outside}{path_for(app, inside)}", any_reply)
        if title is not None:
            return {"port": outside, "scheme": scheme, "title": title, "path": path_for(app, inside), "usual": inside == app.get("port")}


def find_links(cs):
    todo = []
    for c in cs:
        app = about(c["name"], c["image"])
        if c["state"] != "running" or "link" in app or tries.get(c["id"], 0) >= 5:
            continue
        have = {p["port"] for p in links.get(c["id"], [])}
        want = [p for p in open_ports(c, app) if p[1] not in have]
        if want:
            tries[c["id"]] = tries.get(c["id"], 0) + 1
            todo.append((c, app, want))
    with ThreadPoolExecutor(16) as pool:
        asked = [(c, app, want, [pool.submit(probe, app, p) for p in want]) for c, app, want in todo]
        for c, app, want, answers in asked:
            found = links.get(c["id"], []) + [a.result() for a in answers if a.result()]
            # Some apps refuse a visitor using an address they don't know. If it's the app's usual port, any reply will do.
            if not found and want[0][0] == app.get("port"):
                found = [p for p in [probe(app, want[0], any_reply=True)] if p]
            if found:
                links[c["id"]] = sorted(found, key=lambda p: (not p["usual"], p["port"]))


def pages(c, app):
    """The web pages found. None when the owner has set the link."""
    return [] if "link" in app else links.get(c["id"], [])


def options(c, app):
    """What the page offers to choose from: the web pages found, then the other ports in case one was missed."""
    found = pages(c, app)
    seen = {p["port"] for p in found}
    rest = [{"port": o, "scheme": "http", "title": "", "path": path_for(app, i), "usual": i == app.get("port")}
            for i, o in open_ports(c, app) if o not in seen]
    all_ = [{**p, "found": p in found} for p in found + rest] if found else []
    now = (current(c, app) or {}).get("port")
    return [{**p, "chosen": p["port"] == now} for p in all_] if len(all_) > 1 else []


def current(c, app):
    found = pages(c, app)
    return chosen(c, app) or (found[0] if len(found) == 1 else None)


def chosen(c, app):
    """The page picked earlier, as long as the container still has that port."""
    pick = choices.get(c["name"])
    if "link" in app or not pick or pick.get("scheme") not in ("http", "https"):
        return None
    return pick if pick.get("port") in [p[1] for p in open_ports(c, app)] else None


def link(c, app):
    """An address for the page to open. {host} becomes the server's address. Empty if there is none, or a choice to make."""
    if "link" in app:
        v = app["link"]
        v = "http://{host}" + v if isinstance(v, str) and v.startswith(":") else v
        return v if isinstance(v, str) and re.match(r"https?://", v) else ""
    page = current(c, app)
    if not page:
        return ""
    inside = next((i for i, o in open_ports(c, app) if o == page["port"]), None)
    return f"{page['scheme']}://{{host}}:{page['port']}{path_for(app, inside)}"


def choose(name, page):
    with lock:
        new = {**choices, name: {"port": page["port"], "scheme": page["scheme"]}}
        with open(CHOICES + ".tmp", "w", encoding="utf-8") as f:
            json.dump(new, f, indent=2)
        try:  # so the file belongs to whoever owns the folder, not to root
            own = os.stat(CONFIG)
            os.chown(CHOICES + ".tmp", own.st_uid, own.st_gid)
        except OSError:
            pass
        os.replace(CHOICES + ".tmp", CHOICES)
        choices.update(new)


# ---------- Logs ----------
def logs(name):
    """The last 500 lines, without the colour codes meant for a terminal."""
    r = subprocess.run(["docker", "logs", "--tail", "500", name], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       stdin=subprocess.DEVNULL, timeout=30)
    text = re.sub(r"\x1b(\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(\x07|\x1b\\))", "", r.stdout.decode("utf-8", "replace"))
    return r.returncode == 0, re.sub(r"\r+\n", "\n", text)[-500000:]


def ports(c, img):
    if c["HostConfig"].get("NetworkMode") == "host":
        return [(int(p.split("/")[0]),) * 2 for p in (img.get("Config") or {}).get("ExposedPorts") or {} if p.endswith("/tcp")]
    return sorted({(int(k.split("/")[0]), int(b["HostPort"])) for k, v in (c["NetworkSettings"].get("Ports") or {}).items()
                   if k.endswith("/tcp") for b in v or [] if b.get("HostIp") not in ("127.0.0.1", "::1")})


# ---------- What is running ----------
def containers():
    ids = run("docker", "ps", "-aq", "--no-trunc").stdout.split()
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
        if HELPER in lab:
            continue
        img = images.get(c["Image"], {})
        out.append({
            "name": c["Name"].lstrip("/"), "id": c["Id"], "image": c["Config"]["Image"],
            "digests": [d.split("@")[1] for d in img.get("RepoDigests") or []],
            "version": image_version(img), "notes": project_notes(c["Config"]["Image"], lab), "ports": [] if not OPEN and is_self({"id": c["Id"]}) else ports(c, img),   # opened directly, this page only refuses
            "host_network": c["HostConfig"].get("NetworkMode") == "host", "made": (img.get("Created") or "")[:10], "state": c["State"]["Status"],
            "project": lab.get(L + "project"), "service": lab.get(L + "service"),
            "dir": lab.get(L + "project.working_dir"),
            "files": [f for f in (lab.get(L + "project.config_files") or "").split(",") if f],
            "env": [f for f in (lab.get(L + "project.environment_file") or "").split(",") if f]})
    # A container on the server's own network can't be using a port that another one has published.
    taken = {p[1] for c in out if not c["host_network"] for p in c["ports"]}
    for c in out:
        if c["host_network"]:
            c["ports"] = [p for p in c["ports"] if p[1] not in taken]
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


class Registry:
    """One image's place in its registry. Signs in as a visitor when asked to, and remembers that."""
    def __init__(self, host, repo):
        self.host, self.repo, self.token = host, repo, None

    def ask(self, path, method="GET", timeout=10):
        head = {"Accept": ACCEPT if method == "HEAD" else "application/json", "User-Agent": "fresh-cargo"}
        if self.token:
            head["Authorization"] = "Bearer " + self.token
        return urllib.request.urlopen(urllib.request.Request(f"https://{self.host}{path}", headers=head, method=method), timeout=timeout)

    def get(self, path, method="GET", timeout=10):
        try:
            return self.ask(path, method, timeout)
        except urllib.error.HTTPError as e:
            want = dict(re.findall(r'(\w+)="([^"]*)"', e.headers.get("WWW-Authenticate") or ""))
            if e.code != 401 or not want.get("realm", "").startswith("https://"):
                raise
        q = urllib.parse.urlencode({"service": want.get("service", ""), "scope": f"repository:{self.repo}:pull"})
        with urllib.request.urlopen(want["realm"] + "?" + q, timeout=10) as t:
            t = json.load(t)
        self.token = t.get("token") or t.get("access_token")
        return self.ask(path, method, timeout)

    def digest(self, tag):
        """What this name points at now. HEAD requests, so nothing is downloaded."""
        with self.get(f"/v2/{self.repo}/manifests/{tag}", "HEAD") as r:
            d = r.headers.get("Docker-Content-Digest")
        if not d:
            raise ValueError("the registry gave no version")
        return d

    def tags(self):
        """Every tag. Large projects have over ten thousand, a thousand to a page."""
        path, out = f"/v2/{self.repo}/tags/list?n=1000", []
        for _ in range(60):
            with self.get(path, timeout=20) as r:
                out += json.load(r).get("tags") or []
                more = re.match(r'<([^>]+)>;\s*rel="?next', r.headers.get("Link") or "")
            if not more:
                break
            u = urllib.parse.urlsplit(more[1])    # only ever the same registry
            path = u.path + "?" + u.query
        return out


def latest(image):
    """The digest the registry has for this name now."""
    host, repo, tag = split_image(image)
    return Registry(host, repo).digest(tag)


# ---------- Which versions there are ----------
TAGS_FOR = 6 * 3600            # how long a list of versions is kept
offers = {}                    # image name -> {"at", "versions", "latest", "follow"}
asking = {}                    # image name -> a lock, so two people asking at once make one request
asking_lock = threading.Lock()


def find_offer(image):
    host, repo, tag = split_image(image)
    reg = Registry(host, repo)
    tags = reg.tags()
    found, follow = pin.installable(tags, tag), pin.follow(tags, tag)
    best = pin.newest(found)
    # Old tags can have odd numbers, and the highest may be a preview. So ask which version the project calls latest.
    top = [p["tag"] for p in found if not p["early"]][:12]
    if follow and top:
        def digest(t):
            try:
                return reg.digest(t)
            except Exception:
                return None
        want = digest(follow[0])
        with ThreadPoolExecutor(6) as pool:
            same = [t for t, d in zip(top, pool.map(digest, top)) if d and d == want]
        best = same[0] if same else best
    return {"at": time.time(), "versions": [p["tag"] for p in found], "latest": best, "follow": follow}


def offer(image, fresh=False):
    """The versions that can be installed in place of this image."""
    with asking_lock:
        mine = asking.setdefault(image, threading.Lock())
    with mine:
        have = offers.get(image)
        if not have or fresh or time.time() - have["at"] > TAGS_FOR:
            have = offers[image] = find_offer(image)
        return have


def pinned(c):
    """For a container whose compose file holds it at a version: that version, the latest, and whether it is behind."""
    tag = split_image(c["image"])[2]
    if not c["digests"] or pin.held(tag) is None:
        return None
    new = (offers.get(c["image"]) or {}).get("latest", "")
    return {"tag": tag, "latest": new, "behind": pin.behind(tag, new)}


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
        asked = wake.is_set()
        wake.clear()
        try:
            cs = containers()
            for c in cs:
                ask_version(c)
            if FIND_LINKS:
                find_links(cs)
            cs = [c for c in cs if c["digests"] and c["state"] not in STOPPED]
            due = asked or time.time() - checked["at"] >= EVERY
            for c in cs:
                if c["service"] and c["files"] and (due or c["name"] not in filed):
                    filed[c["name"]] = file_image(c)
            check({c["image"] for c in cs if due or c["image"] not in remote})
            for image in {c["image"] for c in cs if pinned(c)}:
                if due or image not in offers:
                    try:
                        offer(image)
                    except Exception as e:
                        print(f"{image}: could not list its versions: {e}", flush=True)
                        offers.setdefault(image, {"at": 0, "versions": [], "latest": "", "follow": []})
            if due:
                count_old()
                checked["at"] = time.time()
        except Exception as e:
            print("check failed:", e, flush=True)
        checked["busy"] = wake.is_set()
        wake.wait(60)


STOPPED = ("exited", "created", "dead")


def is_self(c):
    return bool(SELF) and c["id"].startswith(SELF)


def status(c):
    if c["state"] in STOPPED:
        return "stopped", "Stopped"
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
    return run(*cmd, *args, timeout=timeout, cwd=c["dir"], stdin=subprocess.DEVNULL,
               env={k: v for k, v in os.environ.items() if k not in OWN})


def say(name, state, text=""):
    with lock:
        jobs[name] = {"state": state, "text": text, "at": time.time()}
    print(f"{name}: {state} {text}", flush=True)


def step(c, word, args, limit):
    """One docker compose command. Raises with the reason if it fails."""
    say(c["name"], "working", word)
    r = compose(c, *args, timeout=limit)
    if r.returncode:
        raise OSError(f"{word} failed: " + last_line(r.stderr))


def last_line(text):
    return ([x.strip() for x in text.splitlines() if x.strip()] or ["no reason given"])[-1][:300]


def bring_up(c, done):
    name = c["name"]
    step(c, "Restarting", ["up", "-d", "--no-deps", c["service"]], 600)
    say(name, "working", "Checking it started")
    time.sleep(8)
    now = json.loads(run("docker", "inspect", name).stdout or "[]")
    if not now or now[0]["State"]["Status"] != "running" or now[0]["RestartCount"]:
        raise OSError(f"{done}, but it is not staying up. Check its logs.")
    c = next((c for c in containers() if c["name"] == name), None)
    if c:
        check({c["image"]})
        filed[name] = file_image(c)
        ask_version(c)
    count_old()
    say(name, "done", done)


def one_at_a_time(job):
    def run_it(name, *args):
        with updating:
            try:
                for _ in range(300):      # this page may have just been replaced, and could still be put back
                    if not helper():
                        break
                    time.sleep(1)
                c = next((c for c in containers() if c["name"] == name), None)
                if not c:
                    return say(name, "failed", "It is no longer running")
                job(c, *args)
            except subprocess.TimeoutExpired:
                say(name, "failed", "It took too long and was stopped")
            except Exception as e:
                say(name, "failed", str(e)[:400])
    return run_it


@one_at_a_time
def update(c):
    filed[c["name"]] = file_image(c)  # the file may have been edited since the last check
    state, why = status(c)
    if state != "update":
        return say(c["name"], "failed", why)
    step(c, "Downloading", ["pull", c["service"]], 3600)
    if is_self(c):
        return replace_self(c)
    bring_up(c, "Updated")


# ---------- Updating this page ----------
# Replacing a container stops it, so this page can't replace its own. A short-lived helper, made from the version that is
# running now, does it from outside. If the new version doesn't start, the helper puts the old one back.
HELPER = "fresh-cargo.helper"
RESULT = os.path.join(CONFIG, "self-update.json")


def helper():
    return run("docker", "ps", "-q", "--filter", "label=" + HELPER).stdout.strip()


def replace_self(c):
    say(c["name"], "working", "Restarting")
    image = run("docker", "inspect", "-f", "{{.Image}}", c["id"]).stdout.strip()
    keep = [x for k in ("HOME", "DOCKER_CONFIG", "CONFIG_DIR") if k in os.environ for x in ("-e", k)]
    r = run("docker", "run", "-d", "--rm", "--label", HELPER, "--network", "none", "--no-healthcheck", "--volumes-from", c["id"], *keep,
            image, "python3", "-u", "/app/server.py", "replace", c["name"], image)
    if r.returncode:
        raise OSError("Restarting failed: " + last_line(r.stderr))
    while helper():     # normally this page is stopped while it waits here
        time.sleep(1)
    if not read_result():
        raise OSError("The update stopped part way. Run docker compose up -d in its folder")


def read_result():
    """What the helper left for the page that is running now."""
    try:
        with open(RESULT, encoding="utf-8") as f:
            d = json.load(f)
        os.remove(RESULT)
        say(str(d["name"]), "done" if d["ok"] else "failed", str(d["text"]))
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def settled(name, was, limit=180):
    """Wait for the new container to answer. Returns what is wrong, or ''."""
    end, good = time.time() + limit, 0
    while time.time() < end:
        now = json.loads(run("docker", "inspect", name).stdout or "[]")
        if now and now[0]["Id"] != was:
            state = now[0]["State"]
            health = (state.get("Health") or {}).get("Status")
            if now[0]["RestartCount"] or state["Status"] in STOPPED or health == "unhealthy":
                return "it is not staying up"
            good = good + 1 if state["Status"] == "running" else 0
            if health == "healthy" or not health and good >= 10:
                return ""
        time.sleep(1)
    return "it did not answer in time"


def replace(name, old_image):
    """Runs in the helper."""
    c = next(c for c in containers() if c["name"] == name)
    up = ["up", "-d", "--no-deps", "--pull", "never"]
    try:
        r = compose(c, *up, c["service"], timeout=600)
        why = last_line(r.stderr) if r.returncode else settled(name, c["id"])
    except Exception as e:
        why = str(e)[:300]
    ok, text = not why, "Updated"
    if why:
        print("The new version failed:", why, flush=True)
        print(logs(name)[1][-3000:], flush=True)
        try:
            r = run("docker", "tag", old_image, c["image"])
            if not r.returncode:
                r = compose(c, *up, c["service"], timeout=600)
            back = last_line(r.stderr) if r.returncode else settled(name, "")
        except Exception as e:
            back = str(e)[:300]
        text = f"The new version didn't start, so the old one was put back: {why}" if not back else f"The new version didn't start ({why}), and putting the old one back failed: {back}"
    print(text, flush=True)
    with open(RESULT + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"name": name, "ok": ok, "text": text}, f)
    os.replace(RESULT + ".tmp", RESULT)


# ---------- Choosing a version ----------
READ_ONLY = ("Fresh Cargo can't change your compose files, because their folder is mounted read-only. In its own docker-compose.yml, "
             "remove :ro from the end of the STACKS_DIR line, then run docker compose up -d")


def read_file(path):
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def source(c):
    """The compose file that names this container's image: the last of its files to do so."""
    for path in reversed(c["files"]):
        if pin.image_node(read_file(path), c["service"]) is not None:
            return os.path.realpath(path)
    raise pin.CantEdit("the image isn't written under this service in its compose file")


def why_not(c):
    """Why this container's version can't be changed here, or ''."""
    if is_self(c):
        return "This page can't change its own version. Edit its docker-compose.yml instead"
    if c["state"] in STOPPED:
        return "Start it first"
    if not c["digests"]:
        return "It was built on this server, so there are no versions to choose from"
    if not (c["project"] and c["service"] and c["files"]):
        return "It has no compose file to change"
    try:
        path = source(c)
        pin.with_tag(read_file(path), c["service"], "x")
    except pin.CantEdit as e:
        return "Can't change this one: " + str(e)
    except (OSError, UnicodeDecodeError):
        return "Its compose file can't be read. It may be outside STACKS_DIR"
    return "" if os.access(os.path.dirname(path), os.W_OK) and os.access(path, os.W_OK) else READ_ONLY


def config_of(c):
    r = compose(c, "config", "--format", "json", timeout=60)
    if r.returncode:
        raise OSError("Its compose file has a problem: " + last_line(r.stderr))
    return json.loads(r.stdout)


def write_tag(c, tag):
    """Put the tag in the compose file. Docker reads the new file first, to be sure that nothing else in it has changed."""
    path = source(c)
    text = read_file(path)
    new, old = pin.with_tag(text, c["service"], tag)
    before, spare = config_of(c), os.path.join(os.path.dirname(path), ".fresh-cargo-" + os.path.basename(path))
    own = os.stat(path)
    try:
        # It can hold passwords, so it is never readable by more people than the original.
        with open(os.open(spare, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8", newline="") as f:
            f.write(new)
            f.flush()
            os.fsync(f.fileno())
        os.chown(spare, own.st_uid, own.st_gid)
        os.chmod(spare, own.st_mode & 0o7777)
        after = config_of({**c, "files": [spare if os.path.realpath(f) == path else f for f in c["files"]]})
        changed = after["services"][c["service"]]
        if split_image(changed["image"]) != (*split_image(old)[:2], tag):
            raise OSError("Nothing was changed, because the compose file didn't give the version that was asked for")
        changed["image"] = before["services"][c["service"]]["image"]
        if after != before:
            raise OSError("Nothing was changed, because other parts of the compose file would have changed too")
        if read_file(path) != text:
            raise OSError("Nothing was changed, because someone else was editing the compose file. Try again")
        os.replace(spare, path)
    finally:
        if os.path.exists(spare):
            os.remove(spare)
    print(f"{c['name']}: {path}: {old} is now {tag}", flush=True)


@one_at_a_time
def change(c, tag):
    why = why_not(c)
    if why:
        return say(c["name"], "failed", why)
    filed[c["name"]] = now = file_image(c)
    if not now or split_image(now)[:2] != split_image(c["image"])[:2]:
        return say(c["name"], "failed", "Its compose file names a different image from the one that is running")
    # Downloaded first, so a version that doesn't exist for this computer changes nothing.
    say(c["name"], "working", "Downloading")
    image = (now[:now.rindex(":")] if ":" in now.rsplit("/", 1)[-1] else now) + ":" + tag
    r = run("docker", "pull", "-q", image, timeout=3600)
    if r.returncode:
        return say(c["name"], "failed", "Nothing was changed. Downloading failed: " + last_line(r.stderr))
    write_tag(c, tag)
    offers[image] = offers[c["image"]]
    bring_up(c, ("Pinned to " if pin.held(tag) else "Now following ") + tag)


# ---------- Start, stop, restart, delete ----------
ACTIONS = {"start": "Starting", "stop": "Stopping", "restart": "Restarting", "delete": "Deleting"}


def act(action, c):
    """By id, so a container that has been replaced in the meantime is left alone."""
    try:
        # Delete stops it properly first. Without -v, so its volumes are kept.
        steps = [["stop", c["id"]], ["rm", c["id"]]] if action == "delete" else [[action, c["id"]]]
        for step in steps:
            r = run("docker", *step, timeout=600)
            if r.returncode:
                raise OSError((r.stderr.strip().splitlines() or ["no reason given"])[-1][:300])
        with lock:
            jobs.pop(c["name"], None)
        print(f"{c['name']}: {action} done", flush=True)
        if action == "delete":
            count_old()
    except Exception as e:
        why = "it took too long" if isinstance(e, subprocess.TimeoutExpired) else str(e)
        with lock:
            if jobs.get(c["name"], {}).get("state") == "working":
                jobs[c["name"]] = {"state": "failed", "text": f"Could not {action} it: {why}", "at": time.time(), "action": True}
        print(f"{c['name']}: {action} failed: {why}", flush=True)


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
    read_result()
    with lock:
        tidy_up = {k: v for k, v in old.items() if k != "at"}
        if old["state"] == "done" and time.time() - old["at"] > 60:
            tidy_up["state"] = ""
        for c in cs:
            state, text = status(c)
            j = jobs.get(c["name"])
            if j and (j["state"] == "done" and time.time() - j["at"] > 30 or j["state"] == "failed" and j.get("action") and time.time() - j["at"] > 60):
                j = None
            app = about(c["name"], c["image"])
            out.append({"name": c["name"], **face(app), "link": link(c, app), "notes": notes(c, app),
                        "pages": options(c, app),
                        "version": versions.get(c["id"]) or c["version"], "made": c["made"], "image": c["image"], "pinned": pinned(c), "status": state, "text": text, "running": c["state"] == "running", "self": is_self(c), "compose": bool(c["project"] and c["files"]),
                        "job": j and {"state": j["state"], "text": j["text"], "action": bool(j.get("action"))}})
        seen = {c["name"] for c in cs}
        # A container is briefly missing while it is being replaced, or gone if the update failed.
        for n, j in jobs.items():
            if n not in seen and j["state"] in ("waiting", "working", "failed"):
                out.append({"name": n, **face(about(n, "")),
                            "link": "", "notes": "", "pages": [], "version": "", "made": "", "image": "", "pinned": None, "status": "unknown", "text": "Not running", "running": False, "self": False, "compose": True,
                            "job": {"state": j["state"], "text": j["text"], "action": bool(j.get("action"))}})
    return {"containers": sorted(out, key=lambda c: c["title"].lower()), "checked": checked["at"], "checking": checked["busy"], "address": ADDRESS, "old": tidy_up, "version": VERSION, "started": STARTED}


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



# ---------- Who may open it ----------
LOCKED = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Locked</title>
<style>:root{color-scheme:light dark}body{max-width:42rem;margin:12vh auto;padding:0 20px;font:16px/1.55 system-ui,sans-serif}h1{font-size:1.6rem;line-height:1.2}li{margin:0 0 14px}pre{padding:12px 14px;border:1px solid #8886;border-radius:10px;overflow:auto;font-size:14px}</style></head><body>%s</body></html>"""
WRONG = LOCKED % """<h1>This page is locked</h1><p>Open it from where it was set up, such as Home Assistant.</p>
<p>If that's where you are, the key there doesn't match the one on the server.</p>"""
NO_KEY = LOCKED % """<h1>Fresh Cargo needs an access key</h1>
<p>Anyone who can open this page can control Docker on this server, so from version 2 it stays locked until you choose who can open it. Your containers are still running and nothing has been changed.</p>
<ol><li>In Fresh Cargo's <b>docker-compose.yml</b>, add these two lines under <b>environment:</b> if they aren't there.<pre>      ACCESS_KEY: ${ACCESS_KEY:-}
      HTTPS: ${HTTPS:-}</pre></li>
<li>Make a key.<pre>openssl rand -hex 32</pre></li>
<li>Put it in the <b>.env</b> file in the same folder.<pre>ACCESS_KEY=the key you made</pre></li>
<li>In that folder, run:<pre>docker compose up -d</pre></li>
<li>Have Home Assistant or your reverse proxy send the key with every request, as a header.<pre>X-Fresh-Cargo-Key: the key you made</pre></li></ol>
<p>Don't use either of those? Put <b>ACCESS_KEY=off</b> in step 3 and skip steps 2 and 5. Anyone on your network can then open this page, as before version 2.</p>
<p><a href="https://github.com/jezzabronz/fresh-cargo#access-key" target="_blank" rel="noopener">Full steps, with examples</a></p>"""


def make_certificate(folder):
    """A certificate of its own, kept in the config folder. Put your own cert.pem and key.pem there to use those instead."""
    cert, key = os.path.join(folder, "cert.pem"), os.path.join(folder, "key.pem")
    if os.path.exists(cert) and os.path.exists(key):
        return cert, key
    if os.path.exists(cert) or os.path.exists(key):
        raise OSError(f"{folder} needs both cert.pem and key.pem, or neither")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    names = ["DNS:localhost", "IP:127.0.0.1"]
    for n in [ADDRESS, *sorted(NAMES)]:
        try:
            names.append("IP:" + str(ipaddress.ip_address(n)))
        except ValueError:
            if re.fullmatch(r"[a-zA-Z0-9]([a-zA-Z0-9.-]*[a-zA-Z0-9])?", n):
                names.append("DNS:" + n)
    r = run("openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "3650", "-subj", "/CN=Fresh Cargo",
            "-addext", "subjectAltName=" + ",".join(dict.fromkeys(names)), "-keyout", key + ".tmp", "-out", cert + ".tmp")
    if r.returncode:
        raise OSError("could not make a certificate: " + last_line(r.stderr))
    os.chmod(key + ".tmp", 0o600)
    own = os.stat(CONFIG)
    for path in (folder, key + ".tmp", cert + ".tmp"):
        try:
            os.chown(path, own.st_uid, own.st_gid)
        except OSError:
            pass
    os.replace(key + ".tmp", key)
    os.replace(cert + ".tmp", cert)
    return cert, key


class Server(ThreadingHTTPServer):
    """Each connection makes its secure handshake in its own thread, so a slow visitor can't hold up the rest."""
    secure = None

    def finish_request(self, request, client_address):
        if self.secure:
            request.settimeout(10)
            try:
                request = self.secure.wrap_socket(request, server_side=True)
            except OSError:     # not a secure request, or the visitor left
                return
            try:
                super().finish_request(request, client_address)
            finally:
                try:
                    request.close()
                except OSError:
                    pass
        else:
            super().finish_request(request, client_address)

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], OSError):   # visitors who leave early aren't worth a line in the log
            super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    timeout = 60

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

    def allowed(self):
        """With a key, only requests that carry it. Without one, nobody, until the owner says who."""
        if OPEN:
            return self.local()
        given = (self.headers.get("X-Fresh-Cargo-Key") or "").strip().encode("latin-1", "replace")
        if KEY and hmac.compare_digest(given, KEY.encode()):
            return True
        if self.command == "GET" and self.path.split("?")[0] == "/":
            self.send(403, (WRONG if KEY else NO_KEY).encode(), "text/html; charset=utf-8")
        else:
            self.send(403, {"error": "The access key is missing or wrong" if KEY else "Set ACCESS_KEY first"})
        return False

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
        if not self.allowed():
            return
        if self.path == "/":
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                page = f.read().replace(b"{{icons}}", json.dumps(sorted(icons())).replace("<", "\\u003c").encode())
                page = page.replace(b"{{v}}", urllib.parse.quote(VERSION or str(int(STARTED))).encode())
            return self.send(200, page, "text/html; charset=utf-8")
        if self.path == "/api/containers":
            try:
                return self.send(200, listing())
            except Exception as e:
                return self.send(500, {"error": str(e)[:200]})
        if self.path.startswith("/api/logs/"):
            name = urllib.parse.unquote(self.path[len("/api/logs/"):])
            if not re.fullmatch(r"[a-zA-Z0-9][\w.-]*", name, re.A):
                return self.send(404, {"error": "No such container"})
            try:
                ok, text = logs(name)
                return self.send(200, {"text": text}) if ok else self.send(502, {"error": text.strip()[-300:] or "Docker gave no reason"})
            except Exception as e:
                return self.send(500, {"error": str(e)[:200]})
        if self.path.startswith("/api/versions/"):
            return self.versions(urllib.parse.unquote(self.path[len("/api/versions/"):]))
        if self.path == "/font.woff2":
            with open(os.path.join(HERE, "font.woff2"), "rb") as f:
                return self.send(200, f.read(), "font/woff2", "max-age=604800")
        name = self.path[len("/icons/"):] if self.path.startswith("/icons/") else ""
        have = icons() if name else {}
        name = urllib.parse.unquote(name.split("?")[0])   # ?v= makes browsers fetch icons again after an update
        if name in have:
            with open(have[name], "rb") as f:
                return self.send(200, f.read(), TYPES[name.rsplit(".", 1)[-1]], "max-age=3600")
        self.send(404, {"error": "Not found"})

    def do_POST(self):
        # Browsers won't let another site send this header, so a stray web page can't press the button.
        if not self.allowed():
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
        if self.path == "/api/check":
            checked["busy"] = True
            wake.set()
            return self.send(202, {"ok": True})
        if self.path.startswith("/api/container/"):
            action, _, name = self.path[len("/api/container/"):].partition("/")
            return self.do_action(action, urllib.parse.unquote(name))
        if self.path.startswith("/api/version/"):
            return self.set_version(urllib.parse.unquote(self.path[len("/api/version/"):]))
        if self.path.startswith("/api/page/"):
            return self.pick(urllib.parse.unquote(self.path[len("/api/page/"):]))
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

    def do_action(self, action, name):
        c = next((c for c in containers() if c["name"] == name), None)
        if action not in ACTIONS or not c:
            return self.send(404, {"error": "No such container"})
        if is_self(c):
            return self.send(409, {"error": "This page can't do that to itself"})
        with lock:
            if jobs.get(name, {}).get("state") in ("waiting", "working"):
                return self.send(409, {"error": "It is busy. Try again when it has finished."})
            jobs[name] = {"state": "working", "text": ACTIONS[action], "at": time.time(), "action": True}
        threading.Thread(target=act, args=(action, c)).start()
        self.send(202, {"ok": True})

    def versions(self, name):
        c = next((c for c in containers() if c["name"] == name), None)
        if not c:
            return self.send(404, {"error": "No such container"})
        why = why_not(c)
        if why and why != READ_ONLY:
            return self.send(409, {"error": why})
        try:
            have = offer(c["image"])
        except Exception as e:
            return self.send(502, {"error": "Could not list its versions: " + (f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else str(e) or type(e).__name__)[:200]})
        self.send(200, {"now": split_image(c["image"])[2], "versions": have["versions"], "latest": have["latest"], "follow": have["follow"], "problem": why})

    def set_version(self, name):
        tag = self.body("tag")
        if not isinstance(tag, str):
            return self.send(400, {"error": "No version given"})
        c = next((c for c in containers() if c["name"] == name), None)
        if not c:
            return self.send(404, {"error": "No such container"})
        why = why_not(c)
        if why:
            return self.send(409, {"error": why})
        # Only what was offered, so nothing else can be written into a compose file.
        have = offers.get(c["image"]) or {}
        if tag not in have.get("versions", []) + have.get("follow", []):
            return self.send(409, {"error": "That version isn't on the list. Open the list again"})
        with lock:
            if jobs.get(name, {}).get("state") in ("waiting", "working"):
                return self.send(409, {"error": "It is busy. Try again when it has finished."})
            jobs[name] = {"state": "waiting", "text": "Waiting", "at": time.time()}
        threading.Thread(target=change, args=(name, tag)).start()
        self.send(202, {"ok": True})

    def body(self, key):
        try:
            return json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 1000)))[key]
        except (ValueError, KeyError, TypeError):
            return None

    def pick(self, name):
        port = self.body("port")
        if port is None:
            return self.send(400, {"error": "No port given"})
        c = next((c for c in containers() if c["name"] == name), None)
        page = c and next((p for p in options(c, about(name, c["image"])) if p["port"] == port), None)
        if not page:
            return self.send(404, {"error": "That page is no longer there"})
        try:
            choose(name, page)
        except OSError as e:
            print("could not save the choice:", e, flush=True)
            return self.send(500, {"error": "Your choice could not be saved, because the config folder is read-only. In docker-compose.yml, change ./config:/config:ro to ./config:/config, then run docker compose up -d."})
        self.send(200, {"ok": True})

    def log_message(self, *a):
        pass


def main():
    signal.signal(signal.SIGTERM, lambda *a: os._exit(0))    # otherwise Docker waits ten seconds before every restart
    server = Server(("0.0.0.0", PORT), Handler)
    if HTTPS:
        # Never falls back to plain http: whoever asked for this would not know that their key was readable.
        try:
            server.secure = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
            server.secure.load_cert_chain(*make_certificate(os.path.join(CONFIG, "tls")))
        except OSError as e:
            sys.exit(f"HTTPS is on, but its certificate can't be used: {e}")
    threading.Thread(target=checker, daemon=True).start()
    print(f"Fresh Cargo on port {PORT}" + (", https" if HTTPS else ""), flush=True)
    if not KEY:
        print("Locked: set ACCESS_KEY in .env. Open the page to see how", flush=True)
    elif OPEN:
        print("ACCESS_KEY is off: anyone who can reach this port can control Docker", flush=True)
    elif len(KEY) < 16:
        print("ACCESS_KEY is short enough to guess. Make one with: openssl rand -hex 32", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    replace(*sys.argv[2:]) if sys.argv[1:2] == ["replace"] else main()
