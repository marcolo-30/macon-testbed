"""Where every container image comes from (docs/scenario.md, "Images").

One place decides, per scenario, how an image reaches the cluster:

  images.source: local      (default for backend k3d) docker build + k3d image import of
                            the local tag (macon-agent:dev, netprobe:dev, ...); manifests use
                            that tag with imagePullPolicy Never (the agent: IfNotPresent).
  images.source: registry   (default for backend existing) nothing is built or imported;
                            manifests use <registry>/macon-<name>@<digest> from
                            macon/images.lock.yaml (or <repository>:<tag> with a warning
                            while the digest is empty) and imagePullPolicy IfNotPresent.

The built-in images (agent, netprobe, qos-app, ubench, hello) are
listed in macon/images.lock.yaml, which .github/workflows/images.yml publishes to
GHCR. `type: container` components with `build:` are pushed by the user with
`macon images push <scenario> --registry <prefix>`, which writes their digests to
a lock next to the app spec (<spec>.lock.yaml); `macon up` reads it.

CLI (python3 -m macon images ...):
  list  [scenario]                          every image and the reference a scenario uses
  lock  <tag> [--dry-run]                   fill tag + digest of every built-in image from the
                                            registry (docker buildx imagetools inspect, read-only)
  push  <scenario> --registry <prefix> [--platform linux/amd64,linux/arm64] [--tag T] [--dry-run]
                                            buildx build --push the container apps' `build:`
                                            components with your own docker login
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

from macon import paths

REPO = paths.REPO   # the checkout root (git tag, relative names)
LOCK = Path(__file__).resolve().parent / "images.lock.yaml"
SOURCES = ("local", "registry")
DEFAULT_SOURCE = {"k3d": "local", "existing": "registry"}
DEFAULT_PLATFORMS = "linux/amd64,linux/arm64"
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
# <host>[:port]/<path>, lower case, no scheme and no trailing slash
REGISTRY_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:[0-9]{1,5})?(/[a-z0-9]([a-z0-9._-]*[a-z0-9])?)*$")
NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
LOCK_KEYS = {"repository", "tag", "digest", "local", "context", "dockerfile"}
# imagePullPolicy of the local tags (what the manifests had before v0.10)
LOCAL_PULL = {"agent": "IfNotPresent"}
DEFAULT_CLUSTER = "continuum"

_warned = set()


class ImagesError(ValueError):
    """Bad lock file, scenario images block or missing digest: the message says what to fix."""


def warn(msg):
    """Once per message, on stderr (manifests are rendered many times per run)."""
    if msg not in _warned:
        _warned.add(msg)
        print(f"    [warn] {msg}", file=sys.stderr)


def run(cmd, **kw):
    """Default command runner (patched in the tests)."""
    return subprocess.run(cmd, check=True, **kw)


# --- lock file ------------------------------------------------------------------------

def parse_lock(raw, where="macon/images.lock.yaml"):
    """Validated {name: entry} of a parsed lock file."""
    if not isinstance(raw, dict) or not raw:
        raise ImagesError(f"{where}: expected a mapping {{name: {{repository, digest, ...}}}}")
    out = {}
    for name, e in raw.items():
        w = f"{where}: {name}"
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise ImagesError(f"{w}: image names must match [a-z0-9-]+")
        if not isinstance(e, dict):
            raise ImagesError(f"{w}: expected a mapping")
        unknown = sorted(set(e) - LOCK_KEYS)
        if unknown:
            raise ImagesError(f"{w}: unknown keys {unknown} (allowed: {', '.join(sorted(LOCK_KEYS))})")
        for k in ("repository", "local", "context"):
            if not isinstance(e.get(k), str) or not e[k]:
                raise ImagesError(f"{w}: `{k}` must be a non-empty string")
        repo = e["repository"]
        if not REGISTRY_RE.match(repo):
            raise ImagesError(f"{w}: repository {repo!r} is not <registry>/<path> in lower case")
        digest = e.get("digest") or ""
        if not isinstance(digest, str) or (digest and not DIGEST_RE.match(digest)):
            raise ImagesError(f"{w}: digest must be empty or sha256:<64 hex> (got {digest!r})")
        tag = e.get("tag") or ""
        if not isinstance(tag, str) or (tag and not re.match(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$", tag)):
            raise ImagesError(f"{w}: tag {tag!r} is not a valid image tag")
        out[name] = {"repository": repo, "tag": tag, "digest": digest, "local": e["local"],
                     "context": e["context"], **({"dockerfile": e["dockerfile"]} if e.get("dockerfile") else {})}
    return out


def load_lock(path=LOCK):
    try:
        with open(path, encoding="utf-8") as f:
            raw = yaml.safe_load(f)
    except OSError as e:
        raise ImagesError(f"cannot read {path}: {e.strerror}") from None
    return parse_lock(raw, str(path))


def default_registry(lock=None):
    """The common prefix of the lock's repositories (ghcr.io/marcolo-30)."""
    lock = load_lock() if lock is None else lock
    prefixes = {e["repository"].rsplit("/", 1)[0] for e in lock.values()}
    return sorted(prefixes)[0] if len(prefixes) == 1 else None


# --- scenario -------------------------------------------------------------------------

def resolve_block(raw, backend):
    """Validated `images:` block of a scenario, defaults filled: {source, registry}."""
    raw = {} if raw is None else raw
    if not isinstance(raw, dict):
        raise ImagesError("images: expected a mapping such as {source: registry}")
    unknown = sorted(set(raw) - {"source", "registry"})
    if unknown:
        raise ImagesError(f"images: unknown key(s) {', '.join(map(str, unknown))} (allowed: source, registry)")
    src = raw.get("source", DEFAULT_SOURCE.get(backend, "local"))
    if src not in SOURCES:
        raise ImagesError(f"images.source: must be 'local' or 'registry' (got {src!r})")
    if src == "local" and backend != "k3d":
        raise ImagesError(f"images.source: local needs backend k3d (k3d image import); backend {backend} "
                          "pulls from a registry: use source: registry")
    if src == "local" and "registry" in raw:
        raise ImagesError("images.registry: only applies to source: registry")
    out = {"source": src}
    if src == "registry":
        reg = raw.get("registry")
        if reg is None:
            reg = default_registry()
            if not reg:
                raise ImagesError("images.registry: the lock file has several prefixes; give one")
        if not isinstance(reg, str) or not REGISTRY_RE.match(reg.rstrip("/")):
            raise ImagesError(f"images.registry: expected <host>[:port]/<path> in lower case, no scheme "
                              f"(e.g. ghcr.io/you), got {reg!r}")
        out["registry"] = reg.rstrip("/")
    return out


def block(scenario):
    """The scenario's resolved images block; older resolved scenarios (no key) are local."""
    if scenario and scenario.get("images"):
        return scenario["images"]
    backend = ((scenario or {}).get("infra") or {}).get("backend", "k3d")
    return resolve_block(None, backend) if backend == "k3d" else {"source": "registry",
                                                                  "registry": default_registry()}


def source(scenario):
    return block(scenario)["source"]


def cluster_of(scenario):
    inf = (scenario or {}).get("infra") or {}
    return inf.get("cluster_name") or DEFAULT_CLUSTER


# --- references -----------------------------------------------------------------------

def registry_ref(name, registry=None, lock=None):
    """<registry>/macon-<name>@<digest>, or :<tag> (:latest) with a warning while no digest.

    The digest is content-addressed: a copy in another registry (docker buildx
    imagetools create) keeps it, so it is used with any `registry` prefix.
    """
    lock = load_lock() if lock is None else lock
    if name not in lock:
        raise ImagesError(f"unknown image '{name}' (images: {', '.join(lock)})")
    e = lock[name]
    repo = e["repository"] if not registry else f"{registry}/{e['repository'].rsplit('/', 1)[1]}"
    if e["digest"]:
        return f"{repo}@{e['digest']}"
    tag = e["tag"] or "latest"
    warn(f"image {name}: no digest in macon/images.lock.yaml, using {repo}:{tag} (not reproducible; "
         "run `python3 -m macon images lock <tag>` after the images workflow published it)")
    return f"{repo}:{tag}"


def ref(name, scenario=None, override=None, lock=None):
    """The image reference a manifest uses for built-in image `name` (an explicit
    `override`, e.g. params.image, is used as given)."""
    if override:
        return override
    lock = load_lock() if lock is None else lock
    if name not in lock:
        raise ImagesError(f"unknown image '{name}' (images: {', '.join(lock)})")
    b = block(scenario)
    if b["source"] == "local":
        return lock[name]["local"]
    return registry_ref(name, b.get("registry"), lock)


def pull_policy(name, scenario=None):
    return LOCAL_PULL.get(name, "Never") if source(scenario) == "local" else "IfNotPresent"


def build_commands(tag, context, cluster, dockerfile=None, quiet=False):
    """docker build + k3d image import (the local source)."""
    extra = ["-f", str(paths.find(dockerfile))] if dockerfile else []
    q = ["-q"] if quiet else []
    return [["docker", "build", *q, "-t", tag, *extra, str(paths.find(context))],
            ["k3d", "image", "import", tag, "-c", cluster]]


def build_local(tag, context, cluster=DEFAULT_CLUSTER, dockerfile=None, runner=None, quiet=False):
    from macon import proc
    runner = runner or proc.run
    for cmd in build_commands(tag, context, cluster, dockerfile, quiet):
        runner(cmd)


def ensure(scenario, names, log=print, dry_run=False, runner=None, lock=None, quiet=False):
    """Make built-in images `names` available to the scenario's cluster.

    local: build + import each one (the tag does not change on rebuilds, so
    callers restart what uses it). registry: nothing to build; log the reference.
    Returns the names built locally.
    """
    lock = load_lock() if lock is None else lock
    built = []
    for name in names:
        r = ref(name, scenario, lock=lock)
        if source(scenario) == "registry":
            log(f"    image {name}: {r} (registry, not built)")
            continue
        e = lock[name]
        log(f"    image {name}: build {r} and k3d image import")
        if not dry_run:
            build_local(e["local"], e["context"], cluster_of(scenario), e.get("dockerfile"), runner, quiet)
        built.append(name)
    return built


# --- container apps (images with build:) ---------------------------------------------

def app_lock_path(app, scenario):
    """<spec>.lock.yaml next to the app spec file; <scenario>.lock.yaml for an inline spec."""
    spec = app.get("spec")
    if isinstance(spec, str):
        p = Path(spec)
        p = paths.find(p)
    else:
        p = Path((scenario or {}).get("path") or paths.workspace() / "scenario.yaml")
    return p.with_name(p.stem + ".lock.yaml")


def load_app_lock(path):
    try:
        with open(path, encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
    except FileNotFoundError:
        return {}
    except OSError as e:
        raise ImagesError(f"cannot read {path}: {e.strerror}") from None
    imgs = raw.get("images") if isinstance(raw, dict) else None
    if not isinstance(imgs, dict):
        raise ImagesError(f"{path}: expected {{images: {{<local tag>: {{repository, digest}}}}}}")
    for tag, e in imgs.items():
        if not isinstance(e, dict) or not isinstance(e.get("repository"), str) \
                or not DIGEST_RE.match(str(e.get("digest") or "")):
            raise ImagesError(f"{path}: {tag}: needs repository and digest sha256:<64 hex>")
    return imgs


def component_image(app, scenario, c, lock_path=None):
    """(image, imagePullPolicy) of one validated container component."""
    if "build" not in c:
        return c["image"], "IfNotPresent"
    if source(scenario) == "local":
        return c["image"], "Never"
    path = lock_path or app_lock_path(app, scenario)
    e = load_app_lock(path).get(c["image"])
    if not e:
        from macon.apps.common import RenderError
        raise RenderError(f"app {app['name']}: component image {c['image']} has `build:` and images.source is "
                          f"registry, but {_rel(path)} has no digest for it: run `python3 -m macon images push "
                          f"{_rel((scenario or {}).get('path') or '<scenario>')} --registry <prefix>`")
    return f"{e['repository']}@{e['digest']}", "IfNotPresent"


def build_app_images(app, scenario, components, log=print, runner=None):
    """Local source: docker build + k3d import of each `build:` image once. Registry: nothing."""
    if source(scenario) == "registry":
        log(f"    app {app['name']}: images from {_rel(app_lock_path(app, scenario))} (registry, not built)")
        return []
    done = []
    for c in components:
        if "build" in c and c["image"] not in done:
            done.append(c["image"])
            build_local(c["image"], c["build"]["context"], cluster_of(scenario), c["build"].get("dockerfile"),
                        runner)
    return done


def _rel(path):
    try:
        return str(Path(path).resolve().relative_to(REPO))
    except ValueError:
        return str(path)


def _git_tag():
    p = subprocess.run(["git", "-C", str(REPO), "rev-parse", "--short=12", "HEAD"], text=True,
                       capture_output=True)
    return p.stdout.strip() or "dev"


def push(scenario, registry, platforms=DEFAULT_PLATFORMS, tag=None, log=print, dry_run=False, runner=None):
    """buildx build --push every `build:` image of the scenario's container apps to
    <registry>/<image name>:<tag>, then write the digests to each app's lock.
    Uses the caller's docker login; returns {lock path: {local tag: entry}}."""
    from macon.apps import container
    registry = registry.rstrip("/")
    if not REGISTRY_RE.match(registry):
        raise ImagesError(f"--registry: expected <host>[:port]/<path> in lower case, got {registry!r}")
    tag = tag or _git_tag()
    runner = runner or (lambda cmd: run(cmd))
    out = {}
    for app in scenario["apps"]:
        if app["type"] != "container":
            continue
        spec = container.load_spec(app["spec"])
        path = app_lock_path(app, scenario)
        seen = set(out.get(path, {}))
        entries = dict(load_app_lock(path))
        for c in spec["components"].values():
            if "build" not in c or c["image"] in seen:
                continue
            seen.add(c["image"])
            name = c["image"].rsplit(":", 1)[0].rsplit("/", 1)[-1]
            repo = f"{registry}/{name}"
            b = c["build"]
            with tempfile.TemporaryDirectory() as tmp:
                meta = os.path.join(tmp, "metadata.json")
                cmd = ["docker", "buildx", "build", "--platform", platforms, "--push", "-t", f"{repo}:{tag}",
                       "--metadata-file", meta]
                if b.get("dockerfile"):
                    cmd += ["-f", str(paths.find(b["dockerfile"]))]
                cmd.append(str(paths.find(b["context"])))
                log("+ " + " ".join(cmd))
                if dry_run:
                    continue
                runner(cmd)
                try:
                    with open(meta, encoding="utf-8") as f:
                        digest = json.load(f).get("containerimage.digest", "")
                except (OSError, ValueError):
                    digest = ""
            if not DIGEST_RE.match(digest):
                raise ImagesError(f"{c['image']}: buildx returned no digest (got {digest!r}); nothing written")
            log(f"    {c['image']} -> {repo}@{digest}")
            entries[c["image"]] = {"repository": repo, "tag": tag, "digest": digest,
                                   "platforms": platforms.split(",")}
            out.setdefault(path, {})[c["image"]] = entries[c["image"]]
        if path in out and not dry_run:
            text = ("# Written by `python3 -m macon images push`: the pushed images of the `build:`\n"
                    "# components of this app (images.source: registry). Regenerate, do not edit.\n")
            path.write_text(text + yaml.safe_dump({"images": entries}, sort_keys=True), encoding="utf-8")
            log(f"    wrote {_rel(path)}")
    if not out and not dry_run:
        log("    no `type: container` component with `build:` in this scenario: nothing to push")
    return out


# --- lock <tag> -----------------------------------------------------------------------

def inspect_digest(image, runner=None):
    """Digest of a published image (index) with docker buildx imagetools inspect (read-only)."""
    runner = runner or (lambda cmd: run(cmd, text=True, capture_output=True))
    p = runner(["docker", "buildx", "imagetools", "inspect", image, "--format", "{{json .Manifest}}"])
    try:
        digest = json.loads(p.stdout).get("digest", "")
    except (ValueError, AttributeError):
        digest = ""
    if not DIGEST_RE.match(digest or ""):
        raise ImagesError(f"{image}: no digest from docker buildx imagetools inspect (got {digest!r})")
    return digest


def rewrite_lock_text(text, values):
    """The lock text with `tag` / `digest` of the given entries replaced ({name: {tag, digest}}),
    comments and order kept. Raises if an entry or one of its keys is not found exactly once."""
    lines, current, seen = text.splitlines(keepends=True), None, {}
    for i, line in enumerate(lines):
        m = re.match(r"^([a-z0-9][a-z0-9-]*):\s*$", line)
        if m:
            current = m.group(1)
            continue
        m = re.match(r"^(  )(tag|digest):.*$", line.rstrip("\n"))
        if m and current in values:
            key = m.group(2)
            lines[i] = f'  {key}: "{values[current][key]}"\n'
            seen[(current, key)] = seen.get((current, key), 0) + 1
    for name in values:
        for key in ("tag", "digest"):
            if seen.get((name, key)) != 1:
                raise ImagesError(f"lock file: `{key}` of {name} found {seen.get((name, key), 0)} times "
                                  "(expected once); nothing written")
    return "".join(lines)


def lock(tag, path=LOCK, log=print, dry_run=False, runner=None):
    """Fill tag + digest of every built-in image of <repository>:<tag>; writes only if all resolve."""
    entries = load_lock(path)
    values = {}
    for name, e in entries.items():
        digest = inspect_digest(f"{e['repository']}:{tag}", runner)
        values[name] = {"tag": tag, "digest": digest}
        log(f"    {name}: {e['repository']}@{digest}")
    text = rewrite_lock_text(Path(path).read_text(encoding="utf-8"), values)
    parse_lock(yaml.safe_load(text), str(path))           # still valid
    if dry_run:
        log("    (dry run: lock file not written)")
    else:
        Path(path).write_text(text, encoding="utf-8")
        log(f"    wrote {_rel(path)}")
    return values


# --- CLI ------------------------------------------------------------------------------

def add_parser(sub):
    """`macon images ...` (called from macon/cli.py)."""
    s = sub.add_parser("images", help="list | lock <tag> | push <scenario>: where the images come from")
    s.add_argument("action", choices=("list", "lock", "push"))
    s.add_argument("target", nargs="?", help="lock: the published tag (e.g. v0.10.0); list / push: a scenario")
    s.add_argument("--registry", help="push: registry prefix, e.g. ghcr.io/you (your docker login)")
    s.add_argument("--platform", default=DEFAULT_PLATFORMS, help=f"push: platforms (default {DEFAULT_PLATFORMS})")
    s.add_argument("--tag", help="push: image tag (default: the git short SHA)")
    s.add_argument("--dry-run", action="store_true", help="print the commands, write nothing")
    return s


def main_args(args):
    from macon import scenario as sc
    try:
        if args.action == "lock":
            if not args.target:
                raise ImagesError("usage: macon images lock <tag> (the tag the images workflow published)")
            lock(args.target, dry_run=args.dry_run)
            return 0
        scenario = sc.load(args.target) if args.target else None
        if args.action == "list":
            lk = load_lock()
            b = block(scenario)
            print(f"source: {b['source']}" + (f", registry {b['registry']}" if b.get("registry") else "")
                  + (f" (scenario {scenario['name']})" if scenario else " (default for k3d)"))
            for name in lk:
                print(f"  {name:<14} {ref(name, scenario, lock=lk)}  pull {pull_policy(name, scenario)}")
            return 0
        if not scenario or not args.registry:
            raise ImagesError("usage: macon images push <scenario> --registry <prefix>")
        push(scenario, args.registry, platforms=args.platform, tag=args.tag, dry_run=args.dry_run)
        return 0
    except (ImagesError, sc.ScenarioError) as e:
        print(f"ABORTED: {e}", file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as e:
        print(f"ABORTED: {' '.join(map(str, e.cmd))} failed ({e.returncode})", file=sys.stderr)
        return 1
