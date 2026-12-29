import http.client, json, os, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock

CONFIG = tempfile.mkdtemp()
os.makedirs(CONFIG + "/icons")
with open(CONFIG + "/icons/plex.png", "wb") as f:
    f.write(b"mine")
with open(CONFIG + "/apps.json", "w") as f:
    json.dump({"tv": {"title": "Telly", "link": ":1/x"}, "off": {"link": ""}, "bad": {"link": "javascript:alert(1)"}}, f)
os.environ.update(CONFIG_DIR=CONFIG, ALLOWED_HOSTS="nas.local", HOSTNAME="")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server as s


def box(name="app", image="org/app:1", digests=("sha256:old",), **kw):
    return {"name": name, "id": "abc123" + name, "image": image, "digests": list(digests), "state": "running", "version": "", "made": "2026-01-01",
            "ports": [], "host_network": False, "project": "p", "service": "app", "dir": "/x", "files": ["/x/docker-compose.yml"], "env": [], **kw}


class Names(unittest.TestCase):
    def test_split_image(self):
        for image, want in {
            "mysql": ("registry-1.docker.io", "library/mysql", "latest"),
            "plexinc/pms-docker": ("registry-1.docker.io", "plexinc/pms-docker", "latest"),
            "docker.io/library/redis:7": ("registry-1.docker.io", "library/redis", "7"),
            "ghcr.io/a/b/c:v1": ("ghcr.io", "a/b/c", "v1"),
            "localhost:5000/x": ("localhost:5000", "x", "latest"),
            "ghcr.io/a/b:1@sha256:00": ("ghcr.io", "a/b", "1")}.items():
            self.assertEqual(s.split_image(image), want, image)

    def test_tidy(self):
        for v, want in {"1:11.8.8+maria~ubu2404": "11.8.8", "v2.1.3": "2.1.3", "7.1.2.11103-ls333": "7.1.2.11103", "26.7.0-1.el9": "26.7.0",
                        "1.43.3.10861-07dfddaeb": "1.43.3.10861", "latest": "", "main": "", "0.63.2-beta": "0.63.2-beta"}.items():
            self.assertEqual(s.tidy(v), want, v)

    def test_base_system_version_is_not_the_apps(self):
        img = lambda v, *env: {"Config": {"Labels": {"org.opencontainers.image.version": v}, "Env": list(env)}}
        self.assertEqual(s.image_version(img("24.04")), "")
        self.assertEqual(s.image_version(img("1.30.7-alpine", "NGINX_VERSION=1.30.7")), "")
        self.assertEqual(s.image_version(img("3.4.1")), "3.4.1")

    def test_known_apps_and_own_settings(self):
        self.assertEqual(s.about("x", "lscr.io/linuxserver/sonarr:latest")["title"], "Sonarr")
        self.assertEqual(s.about("tv", "plexinc/pms-docker")["title"], "Telly")
        self.assertEqual(s.about("photo_db", "mariadb:11")["title"], "Photo db")
        self.assertEqual(s.about("my-thing", "me/thing")["title"], "My thing")

    def test_catalog_icons_exist(self):
        have = {n.rsplit(".", 1)[0] for n in s.icons()}
        self.assertEqual([k for k, v in s.CATALOG.items() if v["icon"] not in have], [])


class Links(unittest.TestCase):
    def test_own_link(self):
        self.assertEqual(s.link(box("tv"), s.about("tv", "x")), "http://{host}:1/x")
        self.assertEqual(s.link(box("off"), s.about("off", "x")), "")
        self.assertEqual(s.link(box("bad"), s.about("bad", "x")), "")

    def test_found_link_tries_the_known_port_first(self):
        c = box("g", "scrutiny", ports=[(8086, 8086), (8080, 8980)])
        with mock.patch.object(s, "is_page", return_value=True):
            s.find_link(c)
        self.assertEqual(s.link(c, s.about("g", "scrutiny")), "http://{host}:8980/")

    def test_app_that_refuses_strangers(self):
        c = box("h", "gethomepage/homepage", ports=[(3000, 3333)])
        with mock.patch.object(s, "is_page", lambda url, any_reply=False: any_reply and url.startswith("http:")):
            s.find_link(c)
        self.assertEqual(s.links[c["id"]], "http://{host}:3333/")

    def test_host_network_uses_the_known_port(self):
        c = box("ha", "homeassistant/home-assistant", ports=[(9, 9)], host_network=True)
        with mock.patch.object(s, "is_page", return_value=True):
            s.find_link(c)
        self.assertEqual(s.links[c["id"]], "http://{host}:8123/")

    def test_local_only_ports_are_skipped(self):
        c = {"HostConfig": {}, "NetworkSettings": {"Ports": {"80/tcp": [{"HostIp": "127.0.0.1", "HostPort": "80"}], "81/tcp": [{"HostIp": "0.0.0.0", "HostPort": "91"}], "9/udp": [{"HostIp": "", "HostPort": "9"}]}}}
        self.assertEqual(s.ports(c, {}), [(81, 91)])


class Status(unittest.TestCase):
    def setUp(self):
        s.remote.clear(); s.filed.clear()
        s.remote["org/app:1"] = ("sha256:new", None)
        s.filed["app"] = "org/app:1"

    def test_states(self):
        self.assertEqual(s.status(box())[0], "update")
        self.assertEqual(s.status(box(digests=["sha256:new"]))[0], "current")
        self.assertEqual(s.status(box(digests=[]))[0], "local")
        self.assertEqual(s.status(box(files=[]))[0], "unknown")
        s.remote["org/app:1"] = (None, "HTTP 429")
        self.assertIn("429", s.status(box())[1])

    def test_never_goes_backwards(self):
        s.filed["app"] = "org/app:0.9"
        self.assertEqual(s.status(box())[0], "unknown")
        s.filed["app"] = None
        self.assertEqual(s.status(box())[0], "unknown")
        s.filed["app"] = "docker.io/org/app:1"
        self.assertEqual(s.status(box())[0], "update")

    def test_folder_that_is_not_mounted(self):
        self.assertIsNone(s.file_image(box(dir="/no/such/folder")))

    def test_not_itself(self):
        with mock.patch.object(s, "SELF", "abc123"):
            self.assertEqual(s.status(box())[0], "unknown")


class OldImages(unittest.TestCase):
    IMAGES = [
        {"RepoTags": [], "RepoDigests": ["a@sha256:1"], "Containers": 0, "Size": 500, "SharedSize": 100},
        {"RepoTags": ["<none>:<none>"], "RepoDigests": ["<none>@<none>"], "Containers": 0, "Size": 50, "SharedSize": 0},
        {"RepoTags": [], "RepoDigests": ["a@sha256:2"], "Containers": 1, "Size": 9000, "SharedSize": 0},
        {"RepoTags": ["mine:1"], "RepoDigests": [], "Containers": 0, "Size": 9000, "SharedSize": 0},
        {"RepoTags": None, "RepoDigests": [], "Containers": -1, "Size": 9000, "SharedSize": 0}]

    def test_counts_only_unnamed_and_unused(self):
        for reply in ({"Images": self.IMAGES}, {"ImageUsage": {"Items": self.IMAGES}}):
            with mock.patch.object(s, "docker_api", return_value=reply):
                s.count_old()
            self.assertEqual((s.old["count"], s.old["bytes"], s.old["built"]), (2, 450, 1))

    def test_asks_docker_for_unnamed_only(self):
        calls = []
        with mock.patch.object(s, "docker_api", lambda m, p, timeout=0: calls.append((m, s.urllib.parse.unquote(p))) or {"SpaceReclaimed": 7}):
            s.remove_old()
        self.assertEqual(calls[0], ("POST", '/images/prune?filters={"dangling": ["true"]}'))
        self.assertEqual((s.old["state"], s.old["text"], s.old["count"]), ("done", 7, 0))


class Web(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), s.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown(); cls.srv.server_close()

    def setUp(self):
        s.jobs.clear()
        s.remote["org/app:1"] = ("sha256:new", None); s.filed["app"] = "org/app:1"
        for p in (mock.patch.object(s, "containers", lambda: [box(), box("new", digests=["sha256:new"])]), mock.patch.object(s, "update")):
            self.update = p.start(); self.addCleanup(p.stop)

    def ask(self, path, method="GET", **head):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=5)
        c.request(method, path, headers={k.replace("_", "-"): v for k, v in head.items()})
        r = c.getresponse(); body = r.read(); c.close()
        return r.status, body

    def test_names(self):
        for host, want in {"192.168.1.5:8102": 200, "[fd00::1]:8102": 200, "localhost": 200, "NAS.local:8102": 200, "evil.example": 403, "127.0.0.1.evil.example": 403}.items():
            self.assertEqual(self.ask("/", Host=host)[0], want, host)

    def test_page_and_icons(self):
        self.assertNotIn(b"{{icons}}", self.ask("/")[1])
        self.assertEqual(self.ask("/icons/plex.png")[1], b"mine")
        self.assertEqual(self.ask("/icons/plex.svg")[0], 404)
        for bad in ("/icons/../server.py", "/icons/..%2fserver.py", "/server.py", "/icons/"):
            self.assertEqual(self.ask(bad)[0], 404, bad)

    def test_update_button(self):
        self.assertEqual(self.ask("/api/update/app", "POST")[0], 403)
        self.assertEqual(self.ask("/api/update/app", "POST", Host="evil.example", X_Fresh_Cargo="1")[0], 403)
        self.assertEqual(self.ask("/api/update/nope", "POST", X_Fresh_Cargo="1")[0], 404)
        self.assertEqual(self.ask("/api/update/new", "POST", X_Fresh_Cargo="1")[0], 409)
        self.update.assert_not_called()
        self.assertEqual(self.ask("/api/update/app", "POST", X_Fresh_Cargo="1")[0], 202)
        self.assertEqual(self.ask("/api/update/app", "POST", X_Fresh_Cargo="1")[0], 202)
        self.update.assert_called_once_with("app")

    def test_remove_old_images(self):
        s.old.update(count=0, state="")
        with mock.patch.object(s, "remove_old") as go:
            self.assertEqual(self.ask("/api/remove-old-images", "POST")[0], 403)
            self.assertEqual(self.ask("/api/remove-old-images", "POST", Host="evil.example", X_Fresh_Cargo="1")[0], 403)
            self.assertEqual(self.ask("/api/remove-old-images", "POST", X_Fresh_Cargo="1")[0], 409)
            go.assert_not_called()
            s.old.update(count=3)
            self.assertEqual(self.ask("/api/remove-old-images", "POST", X_Fresh_Cargo="1")[0], 202)
            self.assertEqual(self.ask("/api/remove-old-images", "POST", X_Fresh_Cargo="1")[0], 202)
            go.assert_called_once()
        s.old.update(count=0, state="")

    def test_list_has_no_private_details(self):
        d = json.loads(self.ask("/api/containers")[1])
        self.assertEqual([c["status"] for c in d["containers"]], ["update", "current"])
        self.assertNotIn("dir", d["containers"][0]); self.assertNotIn("env", d["containers"][0])


if __name__ == "__main__":
    unittest.main()
