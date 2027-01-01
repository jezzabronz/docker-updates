"""Which versions of an image can be installed, and writing the chosen one into a compose file."""
import re

import yaml

FLOATING = {"latest", "stable", "master", "main", "release", "edge", "develop", "development", "nightly", "beta", "rolling", "production", "public", "lts"}
EARLY = re.compile(r"(?:[-._]?(?:alpha|beta|rc|dev|develop|nightly|pre|preview|snapshot|canary|test|ea)|[ab](?=\d))(?![a-z])[-.]?\d*(?:\.\d+)*", re.I)
# A rebuild of the same version: -ls333, -r2-ls300, -07dfddaeb, -1
BUILD = re.compile(r"(?:-r\d+)?(?:-ls\d+|-[0-9a-f]{7,}|-\d+)?")


def dated(text):
    """20220121 and 220121 are the same day."""
    return text[2:] if re.fullmatch(r"20\d{6}", text) else text


def numbers(text):
    return tuple(int(n) for n in re.findall(r"\d+", text))


def parse(tag):
    """'v5.0.0rc1-full' -> its numbers, whether it is an early version, its build and its kind ('-full'). None if it isn't a version."""
    m = re.fullmatch(r"(v?)(\d+(?:\.\d+)*)(.*)", tag)
    if not m or not ("." in m[2] or len(m[2]) in (6, 8)):
        return None
    rest = m[3]
    early = EARLY.match(rest)
    if early:
        rest = rest[early.end():]
    build = BUILD.match(rest)
    if build.end() < len(rest) and rest[build.end()] not in "-_":
        build = BUILD.match("")
    return {"tag": tag, "v": m[1], "numbers": numbers(dated(m[2])), "dotted": "." in m[2], "early": early[0] if early else "",
            "build": build[0], "kind": rest[build.end():]}


def order(p):
    return p["numbers"], not p["early"], numbers(p["early"]), numbers(p["build"]), p["tag"]


def kind_of(tag):
    """The flavour of an image a tag asks for: 'master-omnibus' -> '-omnibus', 'latest' -> ''."""
    p = parse(tag)
    if p:
        return p["kind"]
    if re.fullmatch(r"\d+(-.+)?", tag):    # 11 or 16-alpine
        return tag[len(re.match(r"\d+", tag)[0]):]
    words = [w for w in tag.split("-") if w not in FLOATING]
    return "-" + "-".join(words) if words else ""


def held(tag):
    """The numbers a tag holds the app at: 'mariadb:11' stays on 11. None for tags such as latest."""
    p = parse(tag)
    if p:
        return p["numbers"]
    m = re.fullmatch(r"v?(\d+)(-.+)?", tag)
    return (int(m[1]),) if m else None


def installable(tags, tag):
    """The versions of the same flavour as this tag, newest first."""
    kind, now = kind_of(tag), parse(tag)
    found = [p for p in map(parse, tags) if p and p["kind"] == kind]
    if any(p["dotted"] for p in found):
        found = [p for p in found if p["dotted"]]
    # Where the version is also published without its build number, that is enough, unless a build is already in use.
    plain = [p for p in found if not p["build"]]
    if plain and not (now and now["build"]):
        found = plain
    elif now and now["build"]:
        found = [p for p in found if p["build"]]
    final = [p for p in found if not p["early"]]
    if final and not (now and now["early"]):
        found = final
    # 1.27 moves on to each new 1.27.x, so it doesn't pin anything.
    longer = {p["numbers"][:n] for p in found for n in (1, 2) if len(p["numbers"]) > n}
    found = [p for p in found if p["numbers"] not in longer]
    v = now["v"] if now else None
    best = {}
    for p in found:
        k = p["numbers"], p["early"], p["build"]
        if k not in best or p["v"] == v:
            best[k] = p
    return sorted(best.values(), key=order, reverse=True)


def newest(found):
    """The highest number. Only a fallback: what the project itself calls latest is better."""
    return next((p["tag"] for p in found if not p["early"]), found[0]["tag"] if found else "")


def behind(tag, latest):
    """Whether the newest version is beyond what this tag will ever give."""
    now, new = held(tag), parse(latest) if latest else None
    if not now or not new:
        return False
    if not parse(tag) or len(now) < 3:       # 11, or 11.4: fine until 12, or 11.5
        return new["numbers"][:len(now)] > now
    return order(new) > order(parse(tag))


def follow(tags, tag):
    """Tags that move to each new version, of the same flavour, for going back to automatic updates."""
    kind = kind_of(tag)
    names = ["latest" + kind, kind[1:]] + [n + kind for n in ("stable", "master", "main")]
    return [n for n in names if n in tags]


class CantEdit(Exception):
    pass


def value(node, key):
    """The last one wins, as it does for Docker."""
    if isinstance(node, yaml.MappingNode):
        for k, v in reversed(node.value):
            if k.value == key:
                return v


def image_node(text, service):
    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError as e:
        raise CantEdit("the compose file can't be read") from e
    return value(value(value(root, "services"), service), "image")


def with_tag(text, service, tag):
    """The same compose file with only this service's image tag changed. Returns it with the old image."""
    node = image_node(text, service)
    if not isinstance(node, yaml.ScalarNode):
        raise CantEdit("the image isn't written under this service in its compose file")
    a, b = node.start_mark.index, node.end_mark.index
    raw, old = text[a:b], node.value
    quote = raw[:1] if raw[:1] in "'\"" else ""
    if raw != quote + old + quote:
        raise CantEdit("the image line in its compose file is written in an unusual way")
    if "$" in old:
        raise CantEdit("its compose file takes the version from a setting, such as one in .env. Change it there instead")
    if "@" in old:
        raise CantEdit("its compose file names an exact build (sha256)")
    name = old[:old.rindex(":")] if ":" in old.rsplit("/", 1)[-1] else old
    return text[:a] + quote + name + ":" + tag + quote + text[b:], old
