import json, os, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from test_server import s   # one copy of the server, with its settings
import pin

FILE = """# my apps
services:
  web:
    image: 'org/app:1.2.3'   # pinned: 2 is broken
    environment: {A: "image: org/app:1.2.3"}
  other:
    image: org/app:1.2.3
"""


def tags(names, tag):
    return [p["tag"] for p in pin.installable(names.split(), tag)]


class Versions(unittest.TestCase):
    def test_newest_first_without_previews_or_moving_tags(self):
        self.assertEqual(tags("latest 1 1.9 1.9.0 1.10 1.10.1 1.10.0 2.0.0-rc1 2.0.0b3 nightly amd64-1.9.0 sha256-12", "latest"), ["1.10.1", "1.10.0", "1.9.0"])
        self.assertEqual(tags("1.0.0 1.1.0-rc1 1.1.0-rc2", "1.1.0-rc1"), ["1.1.0-rc2", "1.1.0-rc1", "1.0.0"])
        self.assertEqual(tags("0.1-develop 0.2-develop", "develop"), ["0.2-develop", "0.1-develop"])   # nothing but previews

    def test_same_flavour(self):
        names = "5.0.1 5.0.1-full 5.0.0rc1-full 4.5.11-full v0.9.0-omnibus v0.9-omnibus v0.9.0-web"
        self.assertEqual(tags(names, "4.5.11-full"), ["5.0.1-full", "4.5.11-full"])
        self.assertEqual(tags(names, "master-omnibus"), ["v0.9.0-omnibus"])

    def test_builds(self):
        self.assertEqual(tags("1.43.3.1-07dfddaeb 1.43.4.2-a91458577", "latest"), ["1.43.4.2-a91458577", "1.43.3.1-07dfddaeb"])
        names = "4.0.1 4.0.1.9-ls10 4.0.1.9-ls9"
        self.assertEqual(tags(names, "latest"), ["4.0.1"])
        self.assertEqual(tags(names, "4.0.1.9-ls9"), ["4.0.1.9-ls10", "4.0.1.9-ls9"])

    def test_dates(self):
        self.assertEqual(tags("20220121 220302 261223 261223-ce 12 99", "latest"), ["261223", "220302", "20220121"])

    def test_keeps_the_v_in_use(self):
        self.assertEqual(tags("v1.2.0 1.2.0", "v1.1.0"), ["v1.2.0"])
        self.assertEqual(tags("1.2.0 v1.2.0", "1.1.0"), ["1.2.0"])

    def test_behind(self):
        for tag, latest, want in (("latest", "2.0.0", False), ("1.2.3", "1.2.4", True), ("1.2.3", "1.2.3", False), ("11", "11.8.2", False), ("11", "12.0.1", True),
                                  ("5.6", "5.6.9", False), ("5.6", "5.7.1", True), ("3.0.0", "2.9.0", False), ("0.6-beta", "0.6", False), ("0.6.2-beta", "0.6.2", True), ("1.2.3", "", False)):
            self.assertEqual(pin.behind(tag, latest), want, (tag, latest))

    def test_latest_is_what_the_project_calls_latest(self):
        digests = {"latest": "sha256:b", "18.04.1": "sha256:z", "2.2.0": "sha256:b", "2.1.0": "sha256:a"}
        with mock.patch.object(s.Registry, "tags", lambda self: list(digests)), mock.patch.object(s.Registry, "digest", lambda self, t: digests[t]):
            o = s.find_offer("org/app")
        self.assertEqual((o["latest"], o["follow"]), ("2.2.0", ["latest"]))


class Editing(unittest.TestCase):
    def test_changes_one_tag_only(self):
        new, old = pin.with_tag(FILE, "web", "2.0.0")
        self.assertEqual(new, FILE.replace("'org/app:1.2.3'", "'org/app:2.0.0'"))
        self.assertEqual(old, "org/app:1.2.3")

    def test_ways_to_write_it(self):
        for line, want in {"image: a": "image: a:9", "image:  a/b  # x": "image:  a/b:9  # x", 'image: "h:5000/a"': 'image: "h:5000/a:9"',
                           "image: h:5000/a:1\r": "image: h:5000/a:9\r", "{image: a:1, restart: always}": "{image: a:9, restart: always}"}.items():
            text = "services:\n  é:\n    " + line + "\n"
            self.assertEqual(pin.with_tag(text, "é", "9")[0], text.replace(line, want), line)

    def test_refuses_what_it_cannot_do_safely(self):
        for body in ("image: a:${TAG:-1}", "image: a@sha256:00", "build: .", "image: [a]", "image: >-\n      a:1", "image: &x a:1", "image: 'a"):
            with self.assertRaises(pin.CantEdit, msg=body):
                pin.with_tag(f"services:\n  web:\n    {body}\n", "web", "9")

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "docker-compose.yml")
        with open(self.path, "w") as f:
            f.write(FILE)
        os.chmod(self.path, 0o640)
        self.c = {"name": "web", "id": "x1", "image": "org/app:1.2.3", "digests": ["sha256:a"], "state": "running", "project": "p", "service": "web", "dir": self.dir, "files": [self.path], "env": []}

    def config(self, c):
        """What docker compose config would say."""
        services = s.pin.yaml.safe_load(s.read_file(c["files"][0]))["services"]
        return json.loads(json.dumps({"services": services}))

    def test_writes_the_file(self):
        with mock.patch.object(s, "config_of", self.config):
            s.write_tag(self.c, "2.0.0")
        self.assertEqual(s.read_file(self.path), FILE.replace("'org/app:1.2.3'", "'org/app:2.0.0'"))
        self.assertEqual((os.stat(self.path).st_mode & 0o777, os.listdir(self.dir)), (0o640, ["docker-compose.yml"]))

    def test_leaves_the_file_alone_if_docker_reads_more_changes(self):
        def odd(c):
            d = self.config(c)
            d["services"]["other"]["image"] = c["files"][0]
            return d
        with mock.patch.object(s, "config_of", odd), self.assertRaises(OSError):
            s.write_tag(self.c, "2.0.0")
        self.assertEqual((s.read_file(self.path), os.listdir(self.dir)), (FILE, ["docker-compose.yml"]))

    def test_why_not(self):
        self.assertEqual(s.why_not(self.c), "")
        with mock.patch.object(s.os, "access", return_value=False):
            self.assertIn(":ro", s.why_not(self.c))
        for change in ({"digests": []}, {"files": []}, {"state": "exited"}, {"files": ["/no/such/file"]}, {"service": "nope"}):
            self.assertTrue(s.why_not({**self.c, **change}), change)
        with mock.patch.object(s, "SELF", "x1"):
            self.assertTrue(s.why_not(self.c))

    def test_failed_download_changes_nothing(self):
        for p in (mock.patch.object(s, "containers", lambda: [self.c]), mock.patch.object(s, "file_image", return_value="org/app:1.2.3"),
                  mock.patch.object(s, "run", return_value=mock.Mock(returncode=1, stderr="no such thing\n")), mock.patch.object(s, "compose"), mock.patch.object(s, "helper", return_value="")):
            p.start(); self.addCleanup(p.stop)
        self.addCleanup(s.jobs.clear)
        s.change("web", "2.0.0")
        self.assertEqual((s.jobs["web"]["state"], s.read_file(self.path)), ("failed", FILE))
        s.compose.assert_not_called()


if __name__ == "__main__":
    unittest.main()
