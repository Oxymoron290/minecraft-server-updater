#!/usr/bin/env python3
"""Conservative Paper/Fabric + Modrinth updater. Python 3.11+, standard library only."""
import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid

AGENT = "minecraft-update/1.0 (https://github.com/Oxymoron290/minecraft-server-updater)"
BASE = "https://api.modrinth.com/v2"
PAPER = "https://fill.papermc.io/v3"
FABRIC = "https://meta.fabricmc.net/v2/versions"
REPOSITORY = "Oxymoron290/minecraft-server-updater"


def update_self():
    target = Path(__file__).resolve()
    current = target.stat()
    revision = request(f"https://api.github.com/repos/{REPOSITORY}/commits/main")["sha"]
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("GitHub did not return a valid commit SHA")
    url = f"https://raw.githubusercontent.com/{REPOSITORY}/{revision}/minecraft_update.py"
    req = urllib.request.Request(url, headers={"User-Agent": AGENT})
    with urllib.request.urlopen(req, timeout=90) as response:
        source = response.read()
    if not source.strip():
        raise ValueError("Downloaded updater is empty")
    try:
        compile(source, str(target), "exec")
    except (SyntaxError, ValueError) as error:
        raise ValueError(f"Downloaded updater is not valid Python: {error}") from error
    if source == target.read_bytes():
        print(f"Updater is already up to date (commit {revision})")
        return
    fd, temporary = tempfile.mkstemp(prefix=".minecraft-update-", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(source)
            out.flush()
            os.fchown(out.fileno(), current.st_uid, current.st_gid)
            os.fchmod(out.fileno(), stat.S_IMODE(current.st_mode))
            os.fsync(out.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    print(f"Updated {target} to commit {revision}; new code takes effect on the next invocation")


def server_type(manifest):
    if "server_type" in manifest:
        raise ValueError("Obsolete 'server_type' key; remove it and use either 'paper' or 'fabric'")
    kinds = [kind for kind in ("paper", "fabric") if kind in manifest]
    if len(kinds) != 1:
        raise ValueError("Manifest must contain exactly one configuration section: 'paper' or 'fabric'")
    if not isinstance(manifest[kinds[0]], dict):
        raise ValueError(f"'{kinds[0]}' configuration must be an object")
    return kinds[0]


def extension_dir(manifest):
    return "mods" if server_type(manifest) == "fabric" else "plugins"


def request(url):
    req = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=35) as response:
        return json.load(response)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def digest_file(path, algorithm):
    h = hashlib.new(algorithm)
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def safe_name(name):
    if not name or name in (".", "..") or Path(name).name != name or not name.lower().endswith(".jar"):
        raise ValueError(f"Unsafe JAR name: {name!r}")
    return name


def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def fetch_file(url, dest, expected, algorithm):
    if algorithm not in ("sha256", "sha512") or not re.fullmatch(r"[a-fA-F0-9]+", expected):
        raise ValueError("No trusted checksum for this artifact")
    if not url.startswith("https://"):
        raise ValueError("Insecure download URL")
    digest = hashlib.new(algorithm)
    req = urllib.request.Request(url, headers={"User-Agent": AGENT})
    with urllib.request.urlopen(req, timeout=90) as src, open(dest, "xb") as out:
        for block in iter(lambda: src.read(1024 * 1024), b""):
            digest.update(block)
            out.write(block)
        out.flush()
        os.fsync(out.fileno())
    if digest.hexdigest().lower() != expected.lower():
        raise ValueError(f"Checksum mismatch for {dest.name}")
    with open(dest, "rb") as f:
        if f.read(2) != b"PK":
            raise ValueError(f"Downloaded file is not a JAR: {dest.name}")


def fetch_fabric_launcher(url, dest):
    # Fabric's generated server launcher endpoint does not publish a checksum.
    # Fetch twice, compare content, and require explicit operator hash approval.
    for target in (dest, dest.with_suffix(".verify")):
        req = urllib.request.Request(url, headers={"User-Agent": AGENT})
        with urllib.request.urlopen(req, timeout=90) as src, open(target, "xb") as out:
            shutil.copyfileobj(src, out)
            out.flush()
            os.fsync(out.fileno())
    other = dest.with_suffix(".verify")
    if sha256(dest) != sha256(other):
        raise ValueError("Fabric launcher downloads have mismatched SHA-256 hashes")
    other.unlink()
    with open(dest, "rb") as f:
        if f.read(2) != b"PK":
            raise ValueError("Fabric launcher is not a JAR")
    return sha256(dest)


def candidates(plugin, mc, kind="paper"):
    loaders = ["fabric"] if kind == "fabric" else ["paper", "spigot", "bukkit"]
    params = urllib.parse.urlencode({"game_versions": json.dumps([mc]), "loaders": json.dumps(loaders)})
    versions = request(f"{BASE}/project/{urllib.parse.quote(plugin['project'])}/version?{params}")
    # Only explicitly compatible full releases, never betas/alphas or unspecified releases.
    allowed = {"release", "beta"} if plugin.get("allow_beta", False) else {"release"}
    versions = [v for v in versions if v.get("version_type") in allowed and mc in v.get("game_versions", []) and set(v.get("loaders", [])) & set(loaders)]
    # Prefer a purpose-built Paper artifact, even when a more recently published
    # Spigot build exists. Modrinth loader tags alone can describe both variants.
    versions.sort(key=lambda v: (paper_preference(v) if kind == "paper" else 0, v.get("date_published", ""), v.get("id", "")), reverse=True)
    return versions


def paper_preference(version):
    jars = [f.get("filename", "").lower() for f in version.get("files", []) if f.get("filename", "").lower().endswith(".jar")]
    if any(re.search(r"(?:^|[-_.])paper(?:[-_.]|$)", jar) for jar in jars):
        return 3
    if any(re.search(r"(?:^|[-_.])(?:spigot|bukkit)(?:[-_.]|$)", jar) for jar in jars):
        return 1
    if "paper" in version.get("loaders", []):
        return 2
    return 0


def server_release(manifest):
    mc = manifest["minecraft_version"]
    kind = server_type(manifest)
    if kind == "fabric":
        fabric_config = manifest.get("fabric", {})
        loaders = request(f"{FABRIC}/loader/{urllib.parse.quote(mc)}")
        loaders = [x.get("loader", x) for x in loaders]
        loaders = [x for x in loaders if x.get("stable") and x.get("version")]
        installers = [x for x in request(f"{FABRIC}/installer") if x.get("stable") and x.get("version")]
        if not loaders or not installers:
            raise ValueError("No stable Fabric loader/installer metadata found")
        loader = loaders[0]["version"]
        installer = installers[0]["version"]
        if fabric_config.get("loader_version"):
            loader = fabric_config["loader_version"]
        if fabric_config.get("installer_version"):
            installer = fabric_config["installer_version"]
        new = safe_name(f"fabric-server-mc.{mc}-loader.{loader}-launcher.{installer}.jar")
        return {"kind":"fabric", "name":"Fabric Loader", "new":new,
                "version":f"loader {loader}, launcher {installer}",
                "url":f"https://meta.fabricmc.net/v2/versions/loader/{mc}/{loader}/{installer}/server/jar",
                "algorithm":"manual-sha256"}
    else:
        builds = request(f"{PAPER}/projects/paper/versions/{urllib.parse.quote(mc)}/builds")
        if isinstance(builds, dict):
            builds = builds.get("builds", [])
        channel = manifest.get("paper", {}).get("channel", "STABLE")
        builds = [b for b in builds if b.get("channel", "").upper() == channel.upper()]
        builds.sort(key=lambda b: int(b["id"]), reverse=True)
        if not builds:
            raise ValueError(f"No Paper builds in channel {channel!r} for {mc}")
        b = builds[0]
        download = b.get("downloads", {}).get("server:default", {})
        checksum = download.get("checksums", {}).get("sha256")
        if not checksum:
            raise ValueError("Paper API did not provide a SHA-256 checksum")
        name = safe_name(download.get("name", f"paper-{mc}-{b['id']}.jar"))
        return {"kind":"paper", "name":"Paper", "new":name, "version":str(b["id"]),
                "url":download["url"], "hash":checksum, "algorithm":"sha256"}


def plan(manifest, state):
    root = Path(manifest["server_dir"])
    mc = manifest["minecraft_version"]
    kind = server_type(manifest)
    extension = extension_dir(manifest)
    entries = []
    if manifest[kind].get("enabled", True):
        symlink = root / "server.jar"
        if not symlink.is_symlink():
            raise ValueError("server.jar must be an existing symlink; refusing to replace a real file")
        current = safe_name(os.readlink(symlink))
        if not (root / current).is_file():
            raise ValueError("server.jar symlink target is missing")
        release = server_release(manifest)
        if current != release["new"]:
            release["old"] = current
            if kind == "fabric":
                release["original_sha256"] = sha256(root / current)
            entries.append(release)
    seen = set()
    for p in manifest["plugins"]:
        name = p["name"]
        old = safe_name(p["installed"])
        if old in seen:
            raise ValueError(f"Duplicate installed JAR: {old}")
        seen.add(old)
        policy = p.get("policy", "managed")
        path = root / extension / old
        if not p.get("project"):
            entries.append({"kind":"hold" if policy == "hold" else "blocked", "name":name,
                            "reason":"Modrinth project not identified; run adopt or set project ID"})
            continue
        if policy == "hold":
            if not path.is_file() or path.is_symlink():
                entries.append({"kind":"hold", "name":name, "reason":"installed JAR missing; no changes permitted"})
                continue
            releases = candidates(p, mc, kind)
            if not releases:
                entries.append({"kind":"hold", "name":name, "reason":f"no qualifying {mc} release; no changes permitted"})
                continue
            latest = releases[0]
            jars = [f for f in latest.get("files", []) if f.get("filename", "").lower().endswith(".jar")]
            paper_jars = [f for f in jars if kind == "paper" and re.search(r"(?:^|[-_.])paper(?:[-_.]|$)", f["filename"].lower())]
            selected = paper_jars if paper_jars else [f for f in jars if f.get("primary")]
            if not selected:
                selected = jars
            if len(selected) != 1:
                entries.append({"kind":"hold", "name":name, "reason":"compatible release has ambiguous JAR files; no changes permitted"})
                continue
            hashes = selected[0].get("hashes", {})
            tracked = state.get("plugins", {}).get(name, {})
            current = tracked.get("version_id") == latest["id"] and tracked.get("sha256") == sha256(path)
            if not current:
                current = any(digest_file(path, algo) == hashes[algo] for algo in ("sha512", "sha256", "sha1") if hashes.get(algo))
            reason = (f"current ({latest['version_number']})" if current else
                      f"compatible release {latest['version_number']} available (installed version may be untracked)")
            entries.append({"kind":"hold", "name":name, "reason":reason + "; no changes permitted"})
            continue
        if policy != "managed":
            raise ValueError(f"Unknown policy {policy} for {name}")
        if not path.is_file() or path.is_symlink():
            entries.append({"kind":"blocked", "name":name, "reason":f"Expected installed file missing or symlink: {old}"})
            continue
        versions = candidates(p, mc, kind)
        if not versions:
            entries.append({"kind":"blocked", "name":name, "reason":f"No eligible {mc} {kind} release"})
            continue
        v = versions[0]
        required = [d for d in v.get("dependencies", []) if d.get("dependency_type") == "required" and d.get("project_id")]
        known_projects = {x["project"] for x in manifest["plugins"]}
        if any(d["project_id"] not in known_projects for d in required):
            entries.append({"kind":"blocked", "name":name, "reason":"New release requires a project absent from manifest"})
            continue
        all_jars = [f for f in v.get("files", []) if f.get("filename", "").lower().endswith(".jar")]
        paper_jars = [f for f in all_jars if kind == "paper" and re.search(r"(?:^|[-_.])paper(?:[-_.]|$)", f["filename"].lower())]
        files = paper_jars if paper_jars else [f for f in all_jars if f.get("primary")]
        if not files:
            files = all_jars
        if len(files) != 1:
            entries.append({"kind":"blocked", "name":name, "reason":"Ambiguous JAR selection"})
            continue
        f = files[0]
        new = safe_name(f["filename"])
        hashes = f.get("hashes", {})
        algorithm = "sha512" if hashes.get("sha512") else "sha256"
        expected = hashes.get(algorithm)
        if not expected:
            entries.append({"kind":"blocked", "name":name, "reason":"Missing published checksum"})
            continue
        tracked = state.get("plugins", {}).get(name, {})
        local_hash = sha256(path)
        if tracked and tracked.get("sha256") != local_hash:
            entries.append({"kind":"blocked", "name":name, "reason":"Installed JAR changed outside updater; reconcile with 'adopt'"})
            continue
        if tracked.get("version_id") == v["id"]:
            continue
        # When no tracked version exists, exact filename alone is not definitive.
        if not tracked and local_hash in hashes.values():
            continue
        entries.append({"kind":"plugin", "name":name, "old":old, "new":new, "version":v["version_number"], "version_id":v["id"], "url":f["url"], "hash":expected, "algorithm":algorithm, "original_sha256":local_hash})
    return entries


def state_path(root):
    return root / ".minecraft-update" / "state.json"


def state_load(root):
    p = state_path(root)
    return json.loads(p.read_text()) if p.exists() else {"plugins":{}, "history":[]}


def adopt(manifest, state, manifest_path=None):
    root = Path(manifest["server_dir"])
    extension = extension_dir(manifest)
    active = root / extension
    params = urllib.parse.urlencode({"algorithm":"sha512"})
    found = []
    for file in sorted(active.glob("*.jar")):
        if not file.is_file() or file.is_symlink():
            continue
        digest = digest_file(file, "sha512")
        try:
            v = request(f"{BASE}/version_file/{digest}?{params}")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                print(f"UNRECOGNIZED FILE {file.name}: not indexed on Modrinth")
                continue
            raise
        found.append({"file":file, "version":v, "sha256":sha256(file)})

    # Exact installed filenames take precedence. Reconciliation may only claim
    # one on-disk JAR for one manifest entry.
    assigned = set()
    recognized_by_name = {item["file"].name:item for item in found}
    titles = {}

    def normal(value):
        return re.sub(r"[^a-z0-9]", "", value.lower())

    for p in manifest["plugins"]:
        old = safe_name(p["installed"])
        item = recognized_by_name.get(old)
        if item and old in assigned:
            print(f"AMBIGUOUS {p['name']}: JAR already assigned to another entry")
            continue
        if not item and (active / old).exists():
            print(f"UNRECOGNIZED {p['name']}: installed JAR could not be identified; unchanged")
            continue
        if not item:
            choices = []
            for candidate in found:
                filename = candidate["file"].name
                if filename in assigned:
                    continue
                project = candidate["version"]["project_id"]
                if p.get("project"):
                    match = project == p["project"]
                else:
                    stem = normal(filename)
                    wanted = normal(p["name"])
                    match = bool(wanted) and stem.startswith(wanted)
                if match:
                    choices.append(candidate)
            if not p.get("project") and not choices:
                for candidate in found:
                    if candidate["file"].name in assigned:
                        continue
                    project = candidate["version"]["project_id"]
                    if project not in titles:
                        titles[project] = request(f"{BASE}/project/{urllib.parse.quote(project)}").get("title", "")
                    if normal(titles[project]) == normal(p["name"]):
                        choices.append(candidate)
            if len(choices) != 1:
                print(f"{'AMBIGUOUS' if choices else 'SKIP'} {p['name']}: expected {old}; {len(choices)} matching active Modrinth JAR(s)")
                continue
            item = choices[0]
            print(f"RECONCILED {p['name']}: {old} -> {item['file'].name}")
            p["installed"] = item["file"].name
        v = item["version"]
        if p.get("project") and v.get("project_id") != p["project"]:
            print(f"MISMATCH {p['name']}: hash resolves to another project; unchanged")
            continue
        assigned.add(item["file"].name)
        if not p.get("project"):
            p["project"] = v["project_id"]
            print(f"DISCOVERED {p['name']} Modrinth project {p['project']}")
        state.setdefault("plugins", {})[p["name"]] = {"sha256":item["sha256"],"version_id":v["id"],"version":v["version_number"],"file":p["installed"]}
        print(f"ADOPTED {p['name']} {v['version_number']}")
    for item in found:
        if item["file"].name not in assigned:
            print(f"UNMANAGED FILE {item['file'].name}: identified but not registered; no changes made")
    if manifest_path:
        save_manifest(manifest_path, manifest)
    atomic_json(state_path(root), state)


def save_manifest(path, manifest):
    atomic_json(path, manifest)


def set_hold(manifest_path, manifest, name, held):
    matches = [p for p in manifest["plugins"] if p["name"].casefold() == name.casefold()]
    if len(matches) != 1:
        raise ValueError(f"Unknown or ambiguous plugin: {name}. Use 'list' to see names")
    p = matches[0]
    if not held and p["name"].casefold() == "geyser":
        updater = next((x for x in manifest["plugins"] if x["name"].casefold() == "geyserupdater"), None)
        if updater and (Path(manifest["server_dir"]) / extension_dir(manifest) / updater["installed"]).exists():
            raise ValueError("Remove GeyserUpdater's JAR and restart the Minecraft service before unholding Geyser")
    p["policy"] = "hold" if held else "managed"
    save_manifest(manifest_path, manifest)
    print(f"{p['name']}: {'held' if held else 'managed'}")


def set_beta(manifest_path, manifest, name, enabled):
    matches = [p for p in manifest["plugins"] if p["name"].casefold() == name.casefold()]
    if len(matches) != 1:
        raise ValueError(f"Unknown or ambiguous plugin: {name}")
    matches[0]["allow_beta"] = enabled
    save_manifest(manifest_path, manifest)
    print(f"{matches[0]['name']}: beta releases {'enabled' if enabled else 'disabled'}")


def selected_jar(version, kind):
    jars = [f for f in version.get("files", []) if f.get("filename", "").lower().endswith(".jar")]
    preferred = [f for f in jars if kind == "paper" and re.search(r"(?:^|[-_.])paper(?:[-_.]|$)", f["filename"].lower())]
    selected = preferred or [f for f in jars if f.get("primary")] or jars
    if len(selected) != 1:
        raise ValueError("Release has ambiguous JAR artifacts; select manually")
    safe_name(selected[0]["filename"])
    return selected[0]


def new_transaction(root, manifest, state):
    tx = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    backup = root / ".minecraft-update" / "backups" / tx
    backup.mkdir(parents=True)
    atomic_json(backup / "before.json", {"manifest":manifest,"state":state})
    return tx, backup


def normalize_project_reference(value):
    if value.startswith(("https://", "http://")):
        parsed = urllib.parse.urlparse(value)
        if parsed.scheme != "https" or parsed.hostname not in ("modrinth.com", "www.modrinth.com"):
            raise ValueError("Expected a HTTPS Modrinth project URL")
        parts = [urllib.parse.unquote(part) for part in parsed.path.strip("/").split("/")]
        if len(parts) != 2 or parts[0] not in ("mod", "plugin", "project"):
            raise ValueError("Expected a Modrinth project permalink, e.g. https://modrinth.com/mod/fabric-api")
        value = parts[1]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("Expected a Modrinth project ID, slug, or project permalink")
    return value


def disabled_inventory(manifest):
    """Read-only disabled inventory, enriched by historical remove transactions."""
    root = Path(manifest["server_dir"])
    directory = extension_dir(manifest)
    disabled_dir = root / (directory + "-disabled")
    if not disabled_dir.is_dir():
        return []
    records = {}
    backup_dir = root / ".minecraft-update" / "backups"
    if backup_dir.exists():
        for journal_path in sorted(backup_dir.glob("*/journal.json"), reverse=True):
            try:
                journal = json.loads(journal_path.read_text())
                before = json.loads((journal_path.parent / "before.json").read_text())
            except (ValueError, OSError, KeyError):
                continue
            if journal.get("status") not in ("complete", "applying"):
                continue
            for change in journal.get("changes", []):
                if change.get("kind") != "remove" or change.get("directory") != directory:
                    continue
                filename = change.get("old")
                if filename in records:
                    continue
                match = next((p for p in before.get("manifest", {}).get("plugins", []) if p.get("installed") == filename), None)
                if match:
                    records[filename] = {"entry":match,"sha256":change.get("before_sha256")}
    active = manifest["plugins"]
    entries = []
    for path in sorted(disabled_dir.glob("*.jar")):
        if not path.is_file() or path.is_symlink():
            continue
        record = records.get(path.name)
        entry = record["entry"] if record else None
        project_id = entry.get("project") if entry else None
        if project_id and any(p.get("project") == project_id for p in active):
            continue
        # Also suppress unmanaged old versions that clearly belong to an active project.
        simple = lambda val: re.sub(r"[^a-z0-9]", "", val.lower())
        if not project_id and any(simple(path.name).startswith(simple(p["name"])) for p in active if p.get("name")):
            continue
        entries.append({"path":path,"entry":entry,"name":entry["name"] if entry else path.stem,
                        "sha256":record.get("sha256") if record else None})
    return entries


def add_extension(manifest_path, manifest, state, project, allow_beta=False, held=False):
    root = Path(manifest["server_dir"])
    kind = server_type(manifest)
    extension = extension_dir(manifest)
    project = normalize_project_reference(project)
    identity = request(f"{BASE}/project/{urllib.parse.quote(project, safe='')}")
    project_id = identity["id"]
    name = identity["title"]
    if any(p.get("project") == project_id for p in manifest["plugins"]):
        raise ValueError(f"Project {name} is already in the manifest")
    if identity.get("project_type") not in ("mod", "plugin"):
        raise ValueError(f"Modrinth project {name} is not a mod/plugin")
    release_query = {"project":project_id, "allow_beta":allow_beta}
    versions = candidates(release_query, manifest["minecraft_version"], kind)
    if not versions:
        raise ValueError(f"No qualifying {kind} {manifest['minecraft_version']} release for {name}")
    version = versions[0]
    installed_projects = {p.get("project") for p in manifest["plugins"]}
    missing = [d["project_id"] for d in version.get("dependencies", []) if d.get("dependency_type") == "required" and d.get("project_id") and d["project_id"] not in installed_projects]
    if missing:
        raise ValueError(f"Required Modrinth dependencies not installed/tracked: {', '.join(missing)}. Add those first")
    item = selected_jar(version, kind)
    filename = item["filename"]
    path = root / extension / filename
    if path.exists() or path.is_symlink():
        raise ValueError(f"Destination already exists: {path}")
    hashes = item.get("hashes", {})
    algo = "sha512" if hashes.get("sha512") else "sha256"
    if not hashes.get(algo):
        raise ValueError("Release has no trustworthy downloadable checksum")
    tx, backup = new_transaction(root, manifest, state)
    stage = root / ".minecraft-update" / "staging" / tx
    stage.mkdir(parents=True)
    journal = {"id":tx, "status":"preparing", "changes":[]}
    try:
        staged = stage / filename
        fetch_file(item["url"], staged, hashes[algo], algo)
        digest = sha256(staged)
        journal["changes"] = [{"kind":"add", "name":name,"new":filename,"directory":extension,"after_sha256":digest}]
        atomic_json(backup / "journal.json", journal)
        print(f"ADD {name} {version['version_number']} -> {path}\nSHA-256: {digest}\nNo automatic restart or dependency installation")
        if input("Type ADD to install and register: ") != "ADD":
            print("Canceled; no installed files changed")
            return
        if path.exists() or path.is_symlink():
            raise ValueError(f"Destination created during download: {path}")
        journal["status"] = "applying"
        atomic_json(backup / "journal.json", journal)
        os.replace(staged, path)
        manifest["plugins"].append({"name":name,"project":project_id,"installed":filename,"policy":"hold" if held else "managed","allow_beta":allow_beta})
        state.setdefault("plugins", {})[name] = {"sha256":digest,"version_id":version["id"],"version":version["version_number"],"file":filename}
        state.setdefault("history", []).append(tx)
        save_manifest(manifest_path, manifest)
        atomic_json(state_path(root), state)
        journal["status"] = "complete"
        atomic_json(backup / "journal.json", journal)
        print(f"Installed {name}; restart Minecraft manually when ready. Rollback ID: {tx}")
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def remove_extension(manifest_path, manifest, state, name):
    root = Path(manifest["server_dir"])
    extension = extension_dir(manifest)
    matches = [p for p in manifest["plugins"] if p["name"].casefold() == name.casefold()]
    if len(matches) != 1:
        raise ValueError(f"Unknown or ambiguous extension: {name}")
    plugin = matches[0]
    filename = safe_name(plugin["installed"])
    path = root / extension / filename
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"Expected installed JAR missing or symlink: {path}")
    disabled_dir_name = extension + "-disabled"
    disabled_path = root / disabled_dir_name / filename
    if disabled_path.exists() or disabled_path.is_symlink():
        raise ValueError(f"Disabled destination already exists; refusing to overwrite: {disabled_path}")
    tx, backup = new_transaction(root, manifest, state)
    digest = sha256(path)
    journal = {"id":tx,"status":"preparing","changes":[{"kind":"remove","name":plugin["name"],"old":filename,"directory":extension,"disabled_directory":disabled_dir_name,"before_sha256":digest}]}
    atomic_json(backup / "journal.json", journal)
    print(f"DISABLE {plugin['name']} ({filename})\nMove to: {disabled_path}\nWorlds and extension configuration/data remain untouched")
    if input("Type REMOVE to move this JAR to the disabled folder and unregister it: ") != "REMOVE":
        print("Canceled; installed files unchanged")
        return
    if sha256(path) != digest:
        raise ValueError("Installed JAR changed while preparing removal")
    disabled_path.parent.mkdir(mode=0o755, exist_ok=True)
    if disabled_path.exists() or disabled_path.is_symlink():
        raise ValueError(f"Disabled destination appeared during confirmation: {disabled_path}")
    journal["status"] = "applying"
    atomic_json(backup / "journal.json", journal)
    os.replace(path, disabled_path)
    manifest["plugins"].remove(plugin)
    state.setdefault("plugins", {}).pop(plugin["name"], None)
    state.setdefault("history", []).append(tx)
    save_manifest(manifest_path, manifest)
    atomic_json(state_path(root), state)
    journal["status"] = "complete"
    atomic_json(backup / "journal.json", journal)
    print(f"Disabled {plugin['name']} in {disabled_dir_name}; restart manually. Rollback ID: {tx}")


def enable_extension(manifest_path, manifest, state, requested):
    root = Path(manifest["server_dir"])
    directory = extension_dir(manifest)
    options = [x for x in disabled_inventory(manifest)
               if x["name"].casefold() == requested.casefold() or x["path"].name.casefold() == requested.casefold()]
    if len(options) != 1:
        raise ValueError(f"Expected one eligible disabled mod/plugin named {requested!r}; found {len(options)}. Run 'list'")
    option = options[0]
    source = option["path"]
    filename = safe_name(source.name)
    destination = root / directory / filename
    if destination.exists() or destination.is_symlink():
        raise ValueError(f"Active destination already exists: {destination}")
    digest = sha256(source)
    if option["sha256"] and option["sha256"] != digest:
        raise ValueError("Disabled JAR changed since its removal; refusing to re-enable")
    query = urllib.parse.urlencode({"algorithm":"sha512"})
    try:
        version = request(f"{BASE}/version_file/{digest_file(source, 'sha512')}?{query}")
    except urllib.error.HTTPError as error:
        if error.code == 404:
            raise ValueError("Disabled JAR is not recognized by Modrinth; cannot safely register it") from error
        raise
    project_id = version["project_id"]
    if any(p.get("project") == project_id for p in manifest["plugins"]):
        raise ValueError("A version of this project is already active; refusing duplicate installation")
    entry = dict(option["entry"]) if option["entry"] else None
    if entry and entry.get("project") and entry["project"] != project_id:
        raise ValueError("Disabled JAR's project ID conflicts with its removal record")
    if entry is None:
        project = request(f"{BASE}/project/{urllib.parse.quote(project_id)}")
        entry = {"name":project["title"], "project":project_id,"installed":filename,"policy":"managed"}
    entry["project"] = project_id
    entry["installed"] = filename
    tx, backup = new_transaction(root, manifest, state)
    change = {"kind":"enable","name":entry["name"],"file":filename,"directory":directory,
              "disabled_directory":directory + "-disabled","sha256":digest}
    journal = {"id":tx,"status":"preparing","changes":[change]}
    atomic_json(backup / "journal.json", journal)
    print(f"ENABLE {entry['name']} {version['version_number']}\n{source} -> {destination}\nSHA-256: {digest}")
    if input("Type ENABLE to restore this JAR and register it: ") != "ENABLE":
        print("Canceled; no installed files changed")
        return
    if sha256(source) != digest or destination.exists() or destination.is_symlink():
        raise ValueError("Files changed during confirmation; refusing enable")
    journal["status"] = "applying"
    atomic_json(backup / "journal.json", journal)
    os.replace(source, destination)
    manifest["plugins"].append(entry)
    state.setdefault("plugins", {})[entry["name"]] = {"file":filename,"sha256":digest,
        "version_id":version["id"],"version":version["version_number"]}
    state.setdefault("history", []).append(tx)
    save_manifest(manifest_path, manifest)
    atomic_json(state_path(root), state)
    journal["status"] = "complete"
    atomic_json(backup / "journal.json", journal)
    print(f"Enabled {entry['name']}; restart Minecraft manually. Rollback ID: {tx}")


def upgrade(manifest_path, manifest, state, entries):
    root = Path(manifest["server_dir"])
    extension = extension_dir(manifest)
    changes = [e for e in entries if e["kind"] in ("paper", "fabric", "plugin")]
    if any(e["kind"] == "blocked" for e in entries):
        raise ValueError("Blocked plugins detected; resolve or mark them 'hold' before upgrading")
    if not changes:
        print("Nothing to upgrade.")
        return
    backup_root = root / ".minecraft-update" / "backups"
    transaction = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    backup = backup_root / transaction
    stage = root / ".minecraft-update" / "staging" / transaction
    backup.mkdir(parents=True)
    stage.mkdir(parents=True)
    snapshot = json.loads(json.dumps({"manifest":manifest,"state":state}))
    atomic_json(backup / "before.json", snapshot)
    journal = {"id":transaction, "changes":[], "status":"preparing"}
    try:
        for i, e in enumerate(changes):
            filename = f"{i:02d}-{e['new']}"
            if e["kind"] == "fabric":
                e["hash"] = fetch_fabric_launcher(e["url"], stage / filename)
            else:
                fetch_file(e["url"], stage / filename, e["hash"], e["algorithm"])
            e["stage"] = filename
            base = root if e["kind"] in ("paper", "fabric") else root / extension
            old = base / e["old"]
            if not old.is_file() or old.is_symlink():
                raise ValueError(f"Installed artifact missing or symlink: {old}")
            original_hash = sha256(old)
            if e.get("original_sha256") and original_hash != e["original_sha256"]:
                raise ValueError(f"Installed artifact changed during update: {old}")
            shutil.copy2(old, backup / filename)
            journal["changes"].append({"kind":e["kind"],"name":e["name"],"old":e["old"],"new":e["new"],"backup":filename,"before_sha256":original_hash,"after_sha256":sha256(stage / filename),"directory":extension})
        atomic_json(backup / "journal.json", journal)
        print(f"Verified and backed up {len(changes)} JAR(s). Transaction {transaction}")
        for e in changes:
            print(f"  {e['name']}: {e['old']} -> {e['new']}")
            if e["kind"] == "fabric":
                print(f"  Fabric launcher SHA-256: {e['hash']} (two matching downloads; no vendor-published checksum)")
        response = input("Type UPGRADE to activate these files (no restart): ")
        if response != "UPGRADE":
            print("Canceled; existing JARs untouched.")
            return
        journal["status"] = "applying"
        atomic_json(backup / "journal.json", journal)
        for e in changes:
            base = root if e["kind"] in ("paper", "fabric") else root / extension
            src = stage / e["stage"]
            dst = base / e["new"]
            if dst.exists() and e["old"] != e["new"] and sha256(dst) != sha256(src):
                raise ValueError(f"Refusing to overwrite existing different file: {dst}")
            if e["old"] == e["new"]:
                if sha256(dst) != e["original_sha256"]:
                    raise ValueError(f"Installed file modified since plan: {dst}")
                os.chmod(src, dst.stat().st_mode & 0o777)
                os.replace(src, dst)
            elif not dst.exists():
                os.replace(src, dst)
            if e["kind"] in ("paper", "fabric"):
                temp_link = root / (".server.jar-" + transaction)
                os.symlink(e["new"], temp_link)
                os.replace(temp_link, root / "server.jar")
            else:
                if e["old"] != e["new"]:
                    (base / e["old"]).unlink()
                next_p = next(p for p in manifest["plugins"] if p["name"] == e["name"])
                next_p["installed"] = e["new"]
                state.setdefault("plugins", {})[e["name"]] = {"file":e["new"],"sha256":sha256(dst),"version_id":e["version_id"],"version":e["version"]}
        state.setdefault("history", []).append(transaction)
        save_manifest(manifest_path, manifest)
        atomic_json(state_path(root), state)
        journal["status"] = "complete"
        atomic_json(backup / "journal.json", journal)
        print("Upgrade complete. Restart manually after checking the server, e.g. sudo systemctl restart minecraft")
    except Exception:
        print(f"ERROR: transaction {transaction} may need rollback; inspect backup {backup}", file=sys.stderr)
        raise
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def rollback(manifest_path, manifest, state, tx):
    root = Path(manifest["server_dir"])
    b = root / ".minecraft-update" / "backups" / tx
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}", tx) or not b.is_dir():
        raise ValueError("Unknown transaction ID")
    journal = json.loads((b / "journal.json").read_text())
    before = json.loads((b / "before.json").read_text())
    if journal["status"] not in ("complete", "applying"):
        raise ValueError("Transaction never began applying")
    # Refuse rollback if any current target has been subsequently changed.
    for c in journal["changes"]:
        if c["kind"] == "enable":
            active = root / c["directory"] / c["file"]
            disabled = root / c["disabled_directory"] / c["file"]
            if not active.is_file() or active.is_symlink() or sha256(active) != c["sha256"]:
                raise ValueError(f"Enabled JAR missing or modified: {active}")
            if disabled.exists() or disabled.is_symlink():
                raise ValueError(f"Disabled destination occupied: {disabled}")
            continue
        if c["kind"] == "add":
            installed = root / c["directory"] / c["new"]
            if installed.exists() and sha256(installed) != c["after_sha256"]:
                raise ValueError(f"Added JAR modified since transaction: {installed}")
            continue
        if c["kind"] == "remove":
            prior = root / c["directory"] / c["old"]
            if prior.exists() or prior.is_symlink():
                raise ValueError(f"Cannot restore removed JAR; path occupied: {prior}")
            archived = root / c["disabled_directory"] / c["old"] if c.get("disabled_directory") else b / c["backup"]
            if not archived.is_file() or archived.is_symlink() or sha256(archived) != c["before_sha256"]:
                raise ValueError(f"Disabled/archived JAR missing or modified: {archived}")
            continue
        base = root if c["kind"] in ("paper", "fabric") else root / c.get("directory", "plugins")
        current = base / c["new"]
        if current.exists() and sha256(current) != c["after_sha256"]:
            raise ValueError(f"Refusing rollback: modified file {current}")
        prior = base / c["old"]
        if prior.exists() and c["old"] != c["new"] and sha256(prior) != c["before_sha256"]:
            raise ValueError(f"Refusing rollback: previous filename in use {prior}")
        if sha256(b / c["backup"]) != c["before_sha256"]:
            raise ValueError(f"Corrupt backup: {c['backup']}")
    print(f"Rollback {tx}: {len(journal['changes'])} files; no automatic restart")
    if input("Type ROLLBACK to proceed: ") != "ROLLBACK":
        print("Canceled")
        return
    for c in reversed(journal["changes"]):
        if c["kind"] == "enable":
            os.replace(root / c["directory"] / c["file"], root / c["disabled_directory"] / c["file"])
            continue
        if c["kind"] == "add":
            (root / c["directory"] / c["new"]).unlink(missing_ok=True)
            continue
        if c["kind"] == "remove":
            if c.get("disabled_directory"):
                os.replace(root / c["disabled_directory"] / c["old"], root / c["directory"] / c["old"])
            else:
                shutil.copy2(b / c["backup"], root / c["directory"] / c["old"])
            continue
        base = root if c["kind"] in ("paper", "fabric") else root / c.get("directory", "plugins")
        prior = base / c["old"]
        if c["old"] == c["new"]:
            temp = prior.with_name(".rollback-" + tx + "-" + prior.name)
            shutil.copy2(b / c["backup"], temp)
            os.replace(temp, prior)
        elif not prior.exists():
            shutil.copy2(b / c["backup"], prior)
        if c["kind"] in ("paper", "fabric"):
            link = root / (".server.jar-rollback-" + tx)
            os.symlink(c["old"], link)
            os.replace(link, root / "server.jar")
        elif c["new"] != c["old"]:
            (base / c["new"]).unlink(missing_ok=True)
    save_manifest(manifest_path, before["manifest"])
    atomic_json(state_path(root), before["state"])
    journal["status"] = "rolled_back"
    atomic_json(b / "journal.json", journal)
    print("Rollback complete. Restart Minecraft manually.")


def init_prompt(label, default=None, choices=(), pattern=None):
    while True:
        value = input(f"{label}" + (f" [{default}]" if default is not None else "") + ": ").strip()
        if not value and default is not None:
            value = default
        if value and (not choices or value in choices) and (not pattern or re.fullmatch(pattern, value)):
            return value
        print("Invalid value." + (f" Choose one of: {', '.join(choices)}." if choices else ""))


def init_confirm(label):
    return init_prompt(label + " (yes/no)", "no", ("yes", "no", "y", "n")) in ("yes", "y")


def init_directory(value):
    path = Path(value).expanduser()
    if not path.is_absolute() or not re.fullmatch(r"/[A-Za-z0-9_./-]+", str(path)):
        raise ValueError("Use an absolute directory path containing only letters, numbers, /, _, -, and .")
    if path.is_symlink():
        raise ValueError(f"Select the real directory rather than a symlink: {path}")
    path = path.resolve()
    if path in [Path(p) for p in ("/", "/opt", "/srv", "/home", "/root", "/var", "/var/lib", "/tmp")]:
        raise ValueError(f"Select a dedicated server subdirectory, not {path}")
    if any(path.is_relative_to(Path(p)) for p in ("/etc", "/usr", "/bin", "/sbin", "/lib", "/proc", "/sys", "/dev", "/run", "/tmp", "/var/tmp")):
        raise ValueError(f"Server data must not be stored under a system directory: {path}")
    return path


def init_service_status(unit):
    result = subprocess.run(
        ["systemctl", "show", unit, "--property=LoadState,ActiveState,MainPID,FragmentPath,DropInPaths"],
        text=True, capture_output=True)
    status = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    if result.returncode and status.get("LoadState") != "not-found":
        raise ValueError(f"Cannot inspect {unit}: {result.stderr.strip() or result.stdout.strip()}")
    if status.get("LoadState") not in ("loaded", "not-found"):
        raise ValueError(f"Cannot safely configure {unit}: load state {status.get('LoadState')!r}")
    if status.get("ActiveState") not in ("inactive", "failed") or status.get("MainPID", "0") != "0":
        raise ValueError(f"Stop {unit} manually before init: sudo systemctl stop {unit}")
    return status


def init_check_idle(roots):
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if proc.joinpath("comm").read_text().strip() != "java":
                continue
            cwd = proc.joinpath("cwd").resolve(strict=True)
            args = proc.joinpath("cmdline").read_bytes().split(b"\0")
            paths = [cwd]
            if b"-jar" in args:
                jar = Path(os.fsdecode(args[args.index(b"-jar") + 1]))
                paths.append((cwd / jar).resolve())
            if any(path.is_relative_to(root) for root in roots for path in paths):
                raise ValueError(f"Java PID {proc.name} is using a selected server directory; stop it manually first")
        except (FileNotFoundError, ProcessLookupError):
            continue


def init_java_major(java):
    result = subprocess.run([java, "-version"], check=True, text=True, capture_output=True)
    match = re.search(r'version "(?:1\.)?(\d+)', result.stderr + result.stdout)
    if not match:
        raise ValueError(f"Cannot determine Java version from {java}")
    return int(match[1])


def init_write_text(path, text):
    fd, temporary = tempfile.mkstemp(prefix=".init-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(text)
            out.flush()
            os.fchmod(out.fileno(), 0o644)
            os.fsync(out.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def initialize(manifest_path):
    if os.geteuid() != 0:
        raise ValueError("Run init as root: sudo minecraft-update init")
    if not Path("/etc/debian_version").is_file() or not Path("/run/systemd/system").is_dir():
        raise ValueError("init requires a Debian-based host running systemd")
    if not sys.stdin.isatty():
        raise ValueError("init requires an interactive terminal")
    with open("/run/lock/minecraft-update-init.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("Another init is already running") from error
        initialize_server(manifest_path.expanduser().resolve())


def initialize_server(manifest_path):
    print("Set up a bare Paper/Fabric server. Existing worlds and extensions are never deleted.")
    print("Stop ALL services and manual Java processes using the source/destination before continuing.")
    mode = init_prompt("Setup mode (fresh/adopt/migrate)", choices=("fresh", "adopt", "migrate"))
    source = None
    source_jar = None
    source_kind = None
    old_manifest = None
    if mode != "fresh":
        source = init_directory(init_prompt("Existing server directory", "/opt/minecraft/server"))
        source_jar = source / safe_name(init_prompt("Existing server JAR filename", "server.jar"))
        if not (source / "server.properties").is_file() or not source_jar.is_file():
            raise ValueError("Existing servers must have server.properties and the selected readable server JAR")
        with open(source_jar, "rb") as jar:
            if jar.read(2) != b"PK":
                raise ValueError("Selected server file is not a JAR")
        source_kind = init_prompt("Existing server type (paper/fabric/spigot)", choices=("paper", "fabric", "spigot"))
        kind = "paper" if source_kind == "spigot" else source_kind
        print(f"Selected {source_kind} -> {kind}; Paper/Fabric world conversion is not supported.")
    else:
        kind = init_prompt("Server type (paper/fabric)", choices=("paper", "fabric"))
    root = source if mode == "adopt" else init_directory(init_prompt("Destination server directory", "/opt/minecraft/server"))
    if mode == "migrate" and (root.is_relative_to(source) or source.is_relative_to(root)):
        raise ValueError("Migration source and destination must be separate, non-nested directories")
    if mode != "adopt" and root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise ValueError(f"Destination must be absent or empty: {root}")
    if any(manifest_path.is_relative_to(directory) for directory in (root, source) if directory):
        raise ValueError("Keep the updater manifest outside the server/source directory")
    if manifest_path.exists():
        if mode == "fresh":
            raise ValueError(f"Manifest already exists; choose adopt or migrate: {manifest_path}")
        old_manifest = json.loads(manifest_path.read_text())
        if Path(old_manifest["server_dir"]).resolve() != source or server_type(old_manifest) != kind:
            raise ValueError("Existing manifest does not describe the selected source and server type; use --manifest with a different path")

    versions = request("https://piston-meta.mojang.com/mc/game/version_manifest_v2.json")
    default_mc = old_manifest["minecraft_version"] if old_manifest else versions["latest"]["release"] if mode == "fresh" else None
    mc = init_prompt("Minecraft version" if mode == "fresh" else "Installed Minecraft version (must match your existing world)",
                     default_mc, pattern=r"[A-Za-z0-9_.+-]+")
    if old_manifest and mc != old_manifest["minecraft_version"]:
        raise ValueError("init does not upgrade existing Minecraft versions; keep the manifest's version")
    version = next((v for v in versions["versions"] if v["id"] == mc and v["type"] == "release"), None)
    if version is None:
        raise ValueError(f"No official Minecraft release metadata found for {mc}")
    java_required = request(version["url"])["javaVersion"]["majorVersion"]
    java_major = int(init_prompt("Java major version", str(max(25, java_required)), pattern=r"[1-9][0-9]?"))
    if java_major < java_required:
        raise ValueError(f"Minecraft {mc} requires at least Java {java_required}")
    java = shutil.which("java")
    install_java = not java or init_java_major(java) < java_major
    if install_java and not init_confirm(f"Install openjdk-{java_major}-jre-headless using apt-get (no OS upgrade)"):
        raise ValueError(f"Install a suitable Java runtime and rerun init (Java {java_major} or later)")

    user = init_prompt("Dedicated service account", "minecraft", pattern=r"[a-z_][a-z0-9_-]{0,30}")
    try:
        account = pwd.getpwnam(user)
    except KeyError:
        account = None
    if account and account.pw_uid == 0:
        raise ValueError("Minecraft must not run as root")
    service = init_prompt("Systemd service name (without .service)", "minecraft", pattern=r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
    unit = service + ".service"
    unit_path = Path("/etc/systemd/system") / unit
    status = init_service_status(unit)
    if unit_path.is_symlink() or status.get("DropInPaths"):
        raise ValueError(f"Review/remove unit symlinks or drop-in overrides manually before configuring {unit}")
    if status["LoadState"] == "loaded" and not init_confirm(f"Back up and REPLACE the existing {unit}"):
        print("Canceled; existing service and server untouched.")
        return
    init_check_idle([directory for directory in (source, root) if directory])
    if source:
        for path in source.rglob("*"):
            if path.is_symlink():
                if not path.resolve().is_relative_to(source):
                    raise ValueError(f"External symlink is not supported by init's backup/migration: {path}")
                if mode == "migrate" and Path(os.readlink(path)).is_absolute():
                    raise ValueError(f"Convert absolute symlink to a relative symlink before migration: {path}")

    xms = init_prompt("Initial heap (-Xms)", "2G", pattern=r"[1-9][0-9]*[MG]")
    xmx = init_prompt("Maximum heap (-Xmx)", "10G" if kind == "paper" else "4G", pattern=r"[1-9][0-9]*[MG]")
    heap_mb = lambda value: int(value[:-1]) * (1024 if value[-1] == "G" else 1)
    if heap_mb(xms) > heap_mb(xmx):
        raise ValueError("Initial heap must not exceed maximum heap")
    memory = re.search(r"^MemTotal:\s+(\d+)", Path("/proc/meminfo").read_text(), re.MULTILINE)
    if memory and heap_mb(xmx) + 1024 > int(memory[1]) // 1024:
        if not init_confirm("Heap leaves less than 1 GiB for the OS (or exceeds RAM). Continue anyway"):
            print("Canceled; rerun init with a smaller heap.")
            return
    properties = {}
    if mode == "fresh":
        port = int(init_prompt("Java server port", "25565", pattern=r"[0-9]{1,5}"))
        players = int(init_prompt("Maximum players", "20", pattern=r"[1-9][0-9]{0,4}"))
        if not 1 <= port <= 65535:
            raise ValueError("Server port must be between 1 and 65535")
        properties = {
            "server-port":str(port),
            "level-name":init_prompt("World folder name", "world", pattern=r"[A-Za-z0-9][A-Za-z0-9_.-]*"),
            "motd":init_prompt("Server MOTD", "A Minecraft Server"),
            "max-players":str(players),
            "gamemode":init_prompt("Game mode", "survival", ("survival", "creative", "adventure", "spectator")),
            "difficulty":init_prompt("Difficulty", "normal", ("peaceful", "easy", "normal", "hard")),
            "online-mode":"true", "enable-rcon":"false",
            "white-list":"true" if init_confirm("Require a whitelist (edit whitelist.json before players connect)") else "false",
        }
    else:
        print("Existing server.properties, worlds, ops/whitelist, RCON settings, and extension files will be preserved.")
        print("Confirm that the selected Minecraft version matches the installed server; no world downgrade/upgrade is performed.")
    print("Minecraft EULA: https://aka.ms/MinecraftEULA")
    if input("Type I AGREE to accept the Minecraft EULA: ").strip() != "I AGREE":
        print("Canceled; EULA not accepted.")
        return
    enable = init_confirm("Enable the service at boot (already-enabled units stay enabled)")
    start = init_confirm("Start the server after setup")
    manifest = json.loads(json.dumps(old_manifest)) if old_manifest else {
        "server_dir":str(root), "minecraft_version":mc,
        kind:{"enabled":True, **({"channel":"STABLE"} if kind == "paper" else {})}, "plugins":[],
    }
    manifest["server_dir"] = str(root)
    download = mode == "fresh" or source_kind == "spigot"
    release = server_release(manifest) if download else None
    if not old_manifest and source:
        active = source / extension_dir(manifest)
        for path in sorted(active.glob("*.jar")):
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"Resolve extension symlinks/non-files manually before init: {path}")
            manifest["plugins"].append({"name":path.stem, "project":None, "installed":safe_name(path.name), "policy":"hold"})
    transaction = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    backup = (root.parent / "backups").resolve() / ("init-" + transaction)
    if backup.is_relative_to(root) or (source and backup.is_relative_to(source)):
        raise ValueError("Backup directory must be outside both server directories")
    print(f"\nPlan: {mode} {kind} {mc}, {root}, user {user}, heap {xms}/{xmx}")
    print(f"Manifest: {manifest_path}\nService: {unit_path}\nBackup/journal: {backup}")
    print(f"Java: {'install OpenJDK ' + str(java_major) if install_java else java}; enable at boot: {enable}; start now: {start}")
    print("All files within the destination server directory will be owned by the service account.")
    if mode == "migrate":
        print(f"The source {source} will be copied, not deleted. Never start both copies.")
    if release:
        print(f"Download: {release['new']} ({release['version']})")
    if input("Type INIT to apply this plan: ").strip() != "INIT":
        print("Canceled; server files untouched.")
        return

    with contextlib.ExitStack() as stack:
        if source:
            lockdir = source / ".minecraft-update"
            lockdir.mkdir(exist_ok=True)
            lock = stack.enter_context(open(lockdir / "lock", "w"))
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        init_service_status(unit)
        init_check_idle([directory for directory in (source, root) if directory])
        stage = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="minecraft-init-")))
        staged_jar = stage / "server.jar"
        if release:
            if kind == "fabric":
                digest = fetch_fabric_launcher(release["url"], staged_jar)
                print(f"Fabric launcher SHA-256: {digest}")
                print("Two matching downloads; Fabric publishes no independent checksum for this launcher.")
                if input("Type the full SHA-256 above to approve this launcher: ").strip() != digest:
                    raise ValueError("Fabric launcher not approved; server files untouched")
            else:
                fetch_file(release["url"], staged_jar, release["hash"], release["algorithm"])
            jar_name = release["new"]
        else:
            shutil.copyfile(source_jar, staged_jar)
            jar_name = safe_name(f"{kind}-adopted-mc.{mc}-{sha256(staged_jar)[:12]}.jar")
        if install_java:
            subprocess.run(["apt-get", "update"], check=True)
            subprocess.run(["apt-get", "install", "-y", f"openjdk-{java_major}-jre-headless"], check=True)
            files = subprocess.run(["dpkg-query", "-L", f"openjdk-{java_major}-jre-headless"],
                                   check=True, text=True, capture_output=True).stdout.splitlines()
            java = next((file for file in files if file.endswith("/bin/java") and Path(file).is_file()), None)
            if not java or init_java_major(java) < java_major:
                raise ValueError("Installed Java runtime could not be verified")
        java = str(Path(java).resolve())
        if not re.fullmatch(r"/[A-Za-z0-9_./+-]+", java):
            raise ValueError("Java executable path cannot safely be used in the generated service")
        backup.mkdir(parents=True, mode=0o700)
        journal = {"id":transaction, "status":"backing_up", "mode":mode, "source":str(source) if source else None,
                   "destination":str(root), "manifest":str(manifest_path), "service":unit}
        atomic_json(backup / "init.json", journal)
        try:
            if source:
                print("Creating full server backup (including worlds and extension data)...")
                with tarfile.open(backup / "server.tar.gz", "w:gz") as archive:
                    archive.add(source, arcname="server")
            if manifest_path.exists():
                shutil.copy2(manifest_path, backup / "manifest.json")
            if status.get("FragmentPath"):
                shutil.copy2(status["FragmentPath"], backup / "service.original")
                journal["original_service_path"] = status["FragmentPath"]
            init_service_status(unit)
            init_check_idle([directory for directory in (source, root) if directory])
            if mode != "adopt" and root.exists() and (not root.is_dir() or any(root.iterdir())):
                raise ValueError(f"Destination is no longer empty: {root}")
            journal["status"] = "applying"
            atomic_json(backup / "init.json", journal)
            if account is None:
                subprocess.run(["useradd", "--system", "--user-group", "--home-dir", str(root.parent),
                                "--no-create-home", "--shell", "/usr/sbin/nologin", user], check=True)
                account = pwd.getpwnam(user)
            if mode == "migrate":
                shutil.copytree(source, root, symlinks=True, dirs_exist_ok=True,
                                ignore=lambda directory, names: {".minecraft-update"} if Path(directory) == source else set())
                for path in root.rglob("*"):
                    if path.is_symlink():
                        original = source / path.relative_to(root)
                        target = root / original.resolve().relative_to(source)
                        path.unlink()
                        os.symlink(os.path.relpath(target, path.parent), path)
            else:
                root.mkdir(parents=True, exist_ok=True)
            if mode != "adopt":
                lockdir = root / ".minecraft-update"
                lockdir.mkdir(exist_ok=True)
                lock = stack.enter_context(open(lockdir / "lock", "w"))
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if mode == "migrate":
                    migrated_state = state_load(source)
                    migrated_state["history"] = []
                    atomic_json(state_path(root), migrated_state)
            (root / extension_dir(manifest)).mkdir(exist_ok=True)
            (root / (extension_dir(manifest) + "-disabled")).mkdir(exist_ok=True)
            destination = root / jar_name
            if destination.exists():
                if destination.is_symlink() or sha256(destination) != sha256(staged_jar):
                    raise ValueError(f"Refusing to overwrite an unrelated JAR: {destination}")
            else:
                with open(staged_jar, "rb") as src, open(destination, "xb") as out:
                    shutil.copyfileobj(src, out)
                    out.flush()
                    os.fsync(out.fileno())
                destination.chmod(0o644)
            temporary_link = root / (".server.jar-init-" + transaction)
            os.symlink(jar_name, temporary_link)
            os.replace(temporary_link, root / "server.jar")
            if properties:
                text = "".join(f"{key}={json.dumps(value, ensure_ascii=True)[1:-1]}\n" for key, value in properties.items())
                init_write_text(root / "server.properties", text)
            init_write_text(root / "eula.txt", "eula=true\n")
            for directory, dirs, files in os.walk(root, followlinks=False):
                for path in [Path(directory), *(Path(directory) / name for name in dirs + files)]:
                    os.chown(path, account.pw_uid, account.pw_gid, follow_symlinks=False)
            for flag, path in (("-w", root), ("-r", root / "server.jar"), ("-x", java)):
                accessible = subprocess.run(["runuser", "-u", user, "--", "test", flag, str(path)])
                if accessible.returncode:
                    raise ValueError(f"Service account {user} cannot access {path}; review parent-directory permissions")
            manifest_path.parent.mkdir(parents=True, exist_ok=True)
            save_manifest(manifest_path, manifest)
            init_write_text(unit_path, (
                "[Unit]\nDescription=Minecraft " + kind.title() + " server\nAfter=network-online.target\nWants=network-online.target\n\n"
                "[Service]\nType=simple\n"
                f"User={user}\nGroup={account.pw_gid}\nWorkingDirectory={root}\n"
                f"ExecStart={java} -Xms{xms} -Xmx{xmx} -jar {root}/server.jar nogui\n"
                "Restart=on-failure\nRestartSec=10\nTimeoutStopSec=180\nKillSignal=SIGINT\nSuccessExitStatus=0 130 143\n"
                "UMask=0027\nNoNewPrivileges=true\nPrivateTmp=true\nProtectSystem=full\n\n"
                "[Install]\nWantedBy=multi-user.target\n"))
            subprocess.run(["systemctl", "daemon-reload"], check=True)
            if enable:
                subprocess.run(["systemctl", "enable", unit], check=True)
            if start:
                subprocess.run(["systemctl", "start", unit], check=True)
                subprocess.run(["systemctl", "is-active", "--quiet", unit], check=True)
            journal["status"] = "complete"
            atomic_json(backup / "init.json", journal)
        finally:
            if journal["status"] != "complete":
                print(f"Setup incomplete; inspect {backup / 'init.json'} and backups before retrying.", file=sys.stderr)
                print("Java/account installation may persist. Do not start Minecraft until the partial setup is reviewed.", file=sys.stderr)
    print(f"Setup complete. Manifest: {manifest_path}; backup/journal: {backup}")
    if source and not old_manifest:
        print("Existing extension JARs were registered on hold. Run adopt to resolve their Modrinth identities.")
    print("No plugins/mods, firewall rules, router forwarding, RCON tools, or scheduled backups were installed.")
    if not start:
        print(f"Start manually when ready: sudo systemctl start {unit}")
    print(f"Review startup/world generation: sudo journalctl -u {unit} -n 100 --no-pager")


def main():
    p = argparse.ArgumentParser(
        description="Manage PaperMC and Modrinth plugin updates without automatic restarts.",
        epilog=("Examples:\n"
                "  minecraft-update check             Check all plugins, including holds\n"
                "  minecraft-update upgrade           Download, verify, back up and confirm\n"
                "  minecraft-update update            Update this tool from GitHub main\n"
                "  minecraft-update init              Set up or adopt a Debian Minecraft server\n"
                "  minecraft-update hold Geyser       Prevent Geyser upgrades\n"
                "  minecraft-update unhold Geyser     Permit Geyser upgrades\n"
                "  minecraft-update beta Geyser on   Permit beta builds for Geyser\n"
                "  minecraft-update install P7dR8mSH   Install by Modrinth project ID\n"
                "  minecraft-update install https://modrinth.com/mod/fabric-api\n"
                "  minecraft-update enable LevelZ    Restore a disabled JAR\n"
                "  minecraft-update remove Sodium    Move its JAR to mods-disabled/\n"
                "  minecraft-update history          Show prior transactions\n"
                "  minecraft-update rollback         Restore most recent completed upgrade\n"
                "  minecraft-update help hold        Details for one command\n"
                "Restart manually when ready: sudo systemctl restart minecraft"),
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--manifest", type=Path, default=Path("/etc/minecraft-update/manifest.json"))
    sub = p.add_subparsers(dest="command", required=True)
    commands = {}
    descriptions = {
        "check":"Check Paper and all plugins, including held plugins (no installation)",
        "upgrade":"Stage verified updates and require confirmation; never restart",
        "update":"Update this tool from GitHub main without changing Minecraft or its manifest",
        "init":"Interactively install, adopt, or migrate a Paper/Fabric server on Debian",
        "list":"Show active JARs (use --all to include eligible disabled JARs)",
        "adopt":"Reconcile active JAR filenames and project IDs using Modrinth hashes",
        "history":"List previous upgrade transactions",
        "hold":"Prevent installation of updates for a named plugin",
        "unhold":"Allow installation of updates for a named plugin",
        "beta":"Allow or disallow beta builds for a named plugin",
        "add":"Alias for install (Modrinth ID, slug, or project URL)",
        "install":"Install and register a mod/plugin from Modrinth ID, slug, or URL",
        "enable":"Restore a disabled mod/plugin JAR and register it",
        "remove":"Disable an installed mod/plugin by moving its JAR (preserve data)",
        "rollback":"Restore files and configuration from an upgrade transaction",
    }
    for command, description in descriptions.items():
        commands[command] = sub.add_parser(command, help=description, description=description)
    for command in ("hold", "unhold"):
        commands[command].add_argument("plugin", help="Plugin name from 'list' (case-insensitive)")
    beta = commands["beta"]
    beta.add_argument("plugin")
    beta.add_argument("mode", choices=("on", "off"))
    for name in ("add", "install"):
        installer = commands[name]
        installer.add_argument("project", help="Modrinth project ID, slug, or HTTPS project permalink")
        installer.add_argument("--beta", action="store_true", help="Allow beta versions for this project")
        installer.add_argument("--hold", action="store_true", help="Start newly installed project on hold")
    commands["remove"].add_argument("name", help="Installed name from 'list' (quote names containing spaces)")
    commands["list"].add_argument("--all", action="store_true", help="Also show disabled mods/plugins (excluding old duplicates)")
    commands["enable"].add_argument("name", help="Disabled name or exact JAR filename shown by 'list'")
    rb = commands["rollback"]
    rb.add_argument("transaction", nargs="?", help="Transaction ID (default: most recent complete)")
    helper = sub.add_parser("help", help="Show general help or help for one command")
    helper.add_argument("topic", nargs="?", choices=sorted(commands), help="Command to explain")
    a = p.parse_args()
    if a.command == "help":
        (commands[a.topic] if a.topic else p).print_help()
        return
    if a.command == "update":
        update_self()
        return
    if a.command == "init":
        initialize(a.manifest)
        return
    manifest_path = a.manifest.resolve()
    manifest = json.loads(manifest_path.read_text())
    root = Path(manifest["server_dir"]).resolve()
    extension = extension_dir(manifest)
    if not root.is_dir() or not (root / extension).is_dir():
        raise ValueError(f"Minecraft root/{extension} not found: {root}")
    lockdir = root / ".minecraft-update"
    lockdir.mkdir(exist_ok=True)
    with open(lockdir / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = state_load(root)
        if a.command == "adopt":
            adopt(manifest, state, manifest_path)
        elif a.command in ("hold", "unhold"):
            set_hold(manifest_path, manifest, a.plugin, a.command == "hold")
        elif a.command == "beta":
            set_beta(manifest_path, manifest, a.plugin, a.mode == "on")
        elif a.command in ("add", "install"):
            add_extension(manifest_path, manifest, state, a.project, a.beta, a.hold)
        elif a.command == "remove":
            remove_extension(manifest_path, manifest, state, a.name)
        elif a.command == "enable":
            enable_extension(manifest_path, manifest, state, a.name)
        elif a.command == "list":
            print(f"{server_type(manifest).title()} {manifest['minecraft_version']} -> {(root / 'server.jar').readlink()}")
            for item in manifest["plugins"]:
                print(f"{item['name']:<26} {item['installed']:<40} {item.get('policy','managed')}")
            if a.all:
                for item in disabled_inventory(manifest):
                    print(f"{item['name']:<26} {item['path'].name:<40} disabled")
        elif a.command == "history":
            for b in sorted((lockdir / "backups").glob("*/journal.json")) if (lockdir / "backups").exists() else []:
                j = json.loads(b.read_text())
                print(f"{j['id']}  {j['status']}  {len(j['changes'])} changes")
        elif a.command == "rollback":
            tx = a.transaction
            if not tx:
                journals = sorted((lockdir / "backups").glob("*/journal.json"), reverse=True)
                tx = next((json.loads(j.read_text())["id"] for j in journals if json.loads(j.read_text())["status"] == "complete"), None)
            if not tx:
                raise ValueError("No completed upgrade available")
            rollback(manifest_path, manifest, state, tx)
        else:
            entries = plan(manifest, state)
            for e in entries:
                if e["kind"] in ("hold", "blocked"):
                    print(f"{e['kind'].upper():<8} {e['name']}: {e['reason']}")
                else:
                    print(f"UPDATE   {e['name']}: {e['old']} -> {e['new']} ({e['version']})")
            if not entries:
                print("All tracked artifacts are up to date")
            if a.command == "upgrade":
                upgrade(manifest_path, manifest, state, entries)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, urllib.error.URLError, KeyError, json.JSONDecodeError, subprocess.CalledProcessError, EOFError) as e:
        print(f"minecraft-update: {e}", file=sys.stderr)
        sys.exit(1)
