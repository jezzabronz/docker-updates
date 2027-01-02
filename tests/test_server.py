import http.client, json, os, sys, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from unittest import mock

CONFIG = tempfile.mkdtemp()
os.makedirs(CONFIG + "/icons")
with open(CONFIG + "/icons/plex.png", "wb") as f:
    f.write(b"mine")
with open(CONFIG + "/apps.json", "w") as f:
    json.dump({"tv": {"title": "Telly", "link": ":1/x"}, "off": {"link": ""}, "bad": {"link": "javascript:alert(1)"}}, f)
os.environ.update(CONFIG_DIR=CONFIG, ALLOWED_HOSTS="nas.local", HOSTNAME="", ACCESS_KEY="off", HTTPS="")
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

    def setUp(self):
        for d in (s.links, s.tries, s.choices):
            d.clear()
            self.addCleanup(d.clear)

    def test_two_pages_need_a_choice(self):
        c = box("g", "scrutiny", ports=[(8086, 8086), (8080, 8980)])
        app = s.about("g", "scrutiny")
        with mock.patch.object(s, "page_at", return_value="Hi"):
            s.find_links([c])
        self.assertEqual([(p["port"], p["usual"]) for p in s.pages(c, app)], [(8980, True), (8086, False)])
        self.assertEqual(s.link(c, app), "")
        s.choose("g", s.pages(c, app)[1])
        self.assertEqual(s.link(c, app), "http://{host}:8086/")
        self.assertEqual(s.read_json(s.CHOICES)["g"]["port"], 8086)
        # Still known after a restart, before the ports have been looked at again.
        s.links.clear()
        self.assertEqual(s.link(c, app), "http://{host}:8086/")
        # Asked again if the container no longer has that port.
        self.assertEqual(s.link({**c, "ports": [(8080, 8980)]}, app), "")

    def test_one_page_opens_directly(self):
        c = box("one", ports=[(80, 5080), (9000, 5900)])
        with mock.patch.object(s, "page_at", lambda url, any_reply=False: "Hi" if ":5080" in url and url.startswith("http:") else None):
            s.find_links([c])
        app = s.about("one", "org/app")
        self.assertEqual(s.link(c, app), "http://{host}:5080/")
        # The other port is still offered, in case it was the right one.
        self.assertEqual([(p["port"], p["found"], p["chosen"]) for p in s.options(c, app)], [(5080, True, True), (5900, False, False)])
        s.choose("one", s.options(c, app)[1])
        self.assertEqual(s.link(c, app), "http://{host}:5900/")

    def test_own_link_is_never_asked_about(self):
        c = box("tv", ports=[(80, 80), (81, 81)])
        with mock.patch.object(s, "page_at", return_value="Hi") as look:
            s.find_links([c])
        look.assert_not_called()
        self.assertEqual(s.pages(c, s.about("tv", "x")), [])

    def test_app_that_refuses_strangers(self):
        c = box("h", "gethomepage/homepage", ports=[(3000, 3333)])
        with mock.patch.object(s, "page_at", lambda url, any_reply=False: "" if any_reply and url.startswith("http:") else None):
            s.find_links([c])
        self.assertEqual(s.link(c, s.about("h", "gethomepage/homepage")), "http://{host}:3333/")

    def test_host_network_uses_the_known_port(self):
        c = box("ha", "homeassistant/home-assistant", host_network=True)
        with mock.patch.object(s, "page_at", return_value=""):
            s.find_links([c])
        self.assertEqual(s.link(c, s.about("ha", "homeassistant/home-assistant")), "http://{host}:8123/")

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

    def test_stopped_is_not_offered_updates(self):
        self.assertEqual(s.status(box(state="exited"))[0], "stopped")

    def test_never_goes_backwards(self):
        s.filed["app"] = "org/app:0.9"
        self.assertEqual(s.status(box())[0], "unknown")
        s.filed["app"] = None
        self.assertEqual(s.status(box())[0], "unknown")
        s.filed["app"] = "docker.io/org/app:1"
        self.assertEqual(s.status(box())[0], "update")

    def test_folder_that_is_not_mounted(self):
        self.assertIsNone(s.file_image(box(dir="/no/such/folder")))

    def test_offers_to_update_itself(self):
        with mock.patch.object(s, "SELF", "abc123"):
            self.assertEqual(s.status(box())[0], "update")

    def test_result_from_the_helper(self):
        self.addCleanup(s.jobs.clear)
        self.assertFalse(s.read_result())
        for ok, want in ((True, "done"), (False, "failed")):
            with open(s.RESULT, "w") as f:
                json.dump({"name": "app", "ok": ok, "text": "x"}, f)
            self.assertTrue(s.read_result())
            self.assertEqual((s.jobs["app"]["state"], os.path.exists(s.RESULT)), (want, False))


class News(unittest.TestCase):
    def test_project_page(self):
        for image, source, want in (
                ("lscr.io/linuxserver/sonarr:latest", "https://github.com/linuxserver/docker-sonarr", "linuxserver/docker-sonarr"),
                ("nickfedor/watchtower", "https://github.com/nicholas-fedor/watchtower.git", "nicholas-fedor/watchtower"),
                ("authelia/authelia:4", "https://github.com/authelia/authelia/tree/566a", "authelia/authelia"),
                ("openspeedtest/latest", "https://github.com/nginx/docker-nginx-unprivileged", ""),   # the image it was built on
                ("a/b", "https://github.com.evil.example/a/b", ""), ("a/b", "javascript:alert(1)//a/b", ""), ("a/b", None, "")):
            self.assertEqual(s.project_notes(image, {"org.opencontainers.image.source": source}), want and f"https://github.com/{want}/releases", image)

    def test_the_owners_choice_wins(self):
        c = box(notes="https://github.com/a/b/releases")
        self.assertEqual(s.notes(c, {}), "https://github.com/a/b/releases")
        self.assertEqual(s.notes(c, {"notes": "https://x.example/"}), "https://x.example/")
        self.assertEqual(s.notes(c, {"notes": ""}), "")
        self.assertEqual(s.notes(c, {"notes": "javascript:alert(1)"}), "")


class ComposeSettings(unittest.TestCase):
    def test_own_settings_stay_here(self):
        with mock.patch.dict(os.environ, {"ACCESS_KEY": "secret", "HTTPS": "1", "HOME": "/home/x"}), mock.patch.object(s, "run") as run:
            s.compose(box(), "up", timeout=1)
        env = run.call_args.kwargs["env"]
        self.assertEqual((env.get("ACCESS_KEY"), env.get("HTTPS"), env["HOME"]), (None, None, "/home/x"))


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

    PATHS = [("GET", p) for p in ("/", "/?x", "/api/containers", "/api/logs/app", "/api/versions/app", "/icons/plex.png", "/font.woff2", "/nope")] + [
        ("POST", p) for p in ("/api/check", "/api/update/app", "/api/remove-old-images", "/api/container/stop/app", "/api/version/app", "/api/page/app")]

    def test_key_is_needed_for_everything(self):
        with mock.patch.object(s, "OPEN", False), mock.patch.object(s, "KEY", "right-key"), mock.patch.object(s, "act") as act:
            for method, path in self.PATHS:
                for given in ({}, {"X_Fresh_Cargo_Key": "wrong"}, {"X_Fresh_Cargo_Key": ""}, {"X_Fresh_Cargo_Key": "right-key2"}, {"X_Fresh_Cargo_Key": "caf\u00e9"}):
                    code, body = self.ask(path, method, X_Fresh_Cargo="1", **given)
                    self.assertEqual(code, 403, (path, given))
                    for secret in (b"right-key", b"Fresh Cargo", b"org/app"):
                        self.assertNotIn(secret, body, path)
            act.assert_not_called(); self.update.assert_not_called()
            self.assertEqual(self.ask("/health"), (200, b'{"ok": true}'))
            ok = {"X_Fresh_Cargo_Key": "right-key"}
            self.assertEqual(self.ask("/", Host="home.example", **ok)[0], 200)
            self.assertEqual(self.ask("/api/check", "POST", **ok)[0], 403)      # still not from a stray web page
            self.assertEqual(self.ask("/api/update/app", "POST", X_Fresh_Cargo="1", **ok)[0], 202)

    def test_locked_until_a_key_is_set(self):
        with mock.patch.object(s, "OPEN", False), mock.patch.object(s, "KEY", ""):
            for method, path in self.PATHS:
                for given in ({}, {"X_Fresh_Cargo_Key": ""}, {"X_Fresh_Cargo_Key": "x"}):
                    self.assertEqual(self.ask(path, method, X_Fresh_Cargo="1", **given)[0], 403, path)
            self.assertIn(b"ACCESS_KEY=off", self.ask("/")[1])
            self.assertEqual(self.ask("/health")[0], 200)
        self.update.assert_not_called()

    def test_page_and_icons(self):
        self.assertNotIn(b"{{icons}}", self.ask("/")[1])
        self.assertNotIn(b"{{v}}", self.ask("/")[1])
        self.assertEqual(self.ask("/icons/plex.png")[1], b"mine")
        self.assertEqual(self.ask("/icons/plex.png?v=1.2.3")[1], b"mine")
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

    def test_actions(self):
        ok = {"X_Fresh_Cargo": "1"}
        with mock.patch.object(s, "act") as go:
            self.assertEqual(self.ask("/api/container/stop/app", "POST")[0], 403)
            self.assertEqual(self.ask("/api/container/stop/app", "POST", Host="evil.example", **ok)[0], 403)
            for bad in ("stop/nope", "kill/app", "stop", "stop/", "/app"):
                self.assertEqual(self.ask("/api/container/" + bad, "POST", **ok)[0], 404, bad)
            with mock.patch.object(s, "SELF", "abc123"):
                self.assertEqual(self.ask("/api/container/delete/app", "POST", **ok)[0], 409)
            go.assert_not_called()
            self.assertEqual(self.ask("/api/container/stop/app", "POST", **ok)[0], 202)
            self.assertEqual(self.ask("/api/container/delete/app", "POST", **ok)[0], 409)  # one thing at a time
            go.assert_called_once()

    def test_delete_keeps_volumes(self):
        for code, left in ((0, None), (1, "failed")):
            s.jobs["app"] = {"state": "working", "text": "", "at": 0, "action": True}
            with mock.patch.object(s, "run", return_value=mock.Mock(returncode=code, stderr="no\n")) as go, mock.patch.object(s, "count_old"):
                s.act("delete", box())
            self.assertEqual([a[0] for a in go.call_args_list], [("docker", "stop", "abc123app"), ("docker", "rm", "abc123app")][:2 - code])
            self.assertEqual(s.jobs.get("app", {}).get("state"), left)

    def test_check_now(self):
        self.addCleanup(s.wake.clear)
        self.assertEqual(self.ask("/api/check", "POST")[0], 403)
        self.assertFalse(s.wake.is_set())
        self.assertEqual(self.ask("/api/check", "POST", X_Fresh_Cargo="1")[0], 202)
        self.assertTrue(s.wake.is_set())
        self.assertTrue(json.loads(self.ask("/api/containers")[1])["checking"])

    def test_pick_a_page(self):
        def pick(body, **head):
            c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=5)
            c.request("POST", "/api/page/app", body, headers=head)
            r = c.getresponse(); r.read(); c.close()
            return r.status
        ok = {"X-Fresh-Cargo": "1"}
        s.links["abc123app"] = [{"port": p, "scheme": "http", "title": "", "path": "/", "usual": False} for p in (1, 2)]
        self.addCleanup(s.links.clear); self.addCleanup(s.choices.clear)
        self.assertEqual(pick('{"port": 2}'), 403)
        self.assertEqual(pick('{"port": 3}', **ok), 404)
        for bad in ("", "nope", "[]", "{}"):
            self.assertEqual(pick(bad, **ok), 400, bad)
        self.assertEqual(s.choices, {})
        self.assertEqual(pick('{"port": 2}', **ok), 200)
        self.assertEqual(s.choices["app"]["port"], 2)
        with mock.patch.object(s, "choose", side_effect=OSError("read-only")):
            self.assertEqual(pick('{"port": 1}', **ok), 500)

    def test_choose_a_version(self):
        def put(body, **head):
            c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=5)
            c.request("POST", "/api/version/app", body, headers=head)
            r = c.getresponse(); r.read(); c.close()
            return r.status
        ok = {"X-Fresh-Cargo": "1"}
        s.offers["org/app:1"] = {"at": s.time.time(), "versions": ["1.2.0"], "latest": "1.2.0", "follow": ["latest"]}
        self.addCleanup(s.offers.clear)
        with mock.patch.object(s, "why_not", return_value="") as why, mock.patch.object(s, "change") as go:
            self.assertEqual(json.loads(self.ask("/api/versions/app")[1])["versions"], ["1.2.0"])
            self.assertEqual(self.ask("/api/versions/nope")[0], 404)
            self.assertEqual(put('{"tag": "1.2.0"}'), 403)
            self.assertEqual(put('{"tag": "1.2.0"}', Host="evil.example", **ok), 403)
            for bad in ("", "[]", "{}", '{"tag": 1}'):
                self.assertEqual(put(bad, **ok), 400, bad)
            self.assertEqual(put('{"tag": "9.9.9"}', **ok), 409)
            why.return_value = s.READ_ONLY
            self.assertEqual(put('{"tag": "1.2.0"}', **ok), 409)
            self.assertEqual(json.loads(self.ask("/api/versions/app")[1])["problem"], s.READ_ONLY)
            go.assert_not_called()
            why.return_value = ""
            self.assertEqual(put('{"tag": "1.2.0"}', **ok), 202)
            self.assertEqual(put('{"tag": "latest"}', **ok), 409)  # busy
            go.assert_called_once_with("app", "1.2.0")

    def test_logs(self):
        done = mock.Mock(returncode=0, stdout=b"\x1b[32mgreen\x1b[0m \xff\r\n<b>x</b>\n")
        with mock.patch.object(s.subprocess, "run", return_value=done) as go:
            code, body = self.ask("/api/logs/app")
            self.assertEqual((code, json.loads(body)["text"]), (200, "green \ufffd\n<b>x</b>\n"))
            self.assertEqual(go.call_args[0][0][-1], "app")
            go.reset_mock()
            for bad in ("--help", "-f", "", "a%20b", "a/b", "..%2fx"):
                self.assertEqual(self.ask("/api/logs/" + bad)[0], 404, bad)
            self.assertEqual(self.ask("/api/logs/app", Host="evil.example")[0], 403)
            go.assert_not_called()
            done.returncode = 1
            self.assertEqual(self.ask("/api/logs/gone")[0], 502)

    def test_list_has_no_private_details(self):
        d = json.loads(self.ask("/api/containers")[1])
        self.assertEqual([c["status"] for c in d["containers"]], ["update", "current"])
        self.assertNotIn("dir", d["containers"][0]); self.assertNotIn("env", d["containers"][0])


if __name__ == "__main__":
    unittest.main()
