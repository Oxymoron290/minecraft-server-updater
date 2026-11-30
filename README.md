# minecraft-update

A conservative update manager for Debian Paper and Fabric servers. Python 3.11+ and standard library only. Uses PaperMC Fill v3, Fabric Meta v2, and Modrinth v2; has no scheduled jobs and never calls `systemctl` itself.

Server type is derived exclusively from the manifest: include exactly one top-level `"paper": { ... }` or `"fabric": { ... }` object. The obsolete `server_type` key is rejected. No default server type is assumed. Existing installed manifests containing `server_type` must have that field removed before running this release.

**Upgrading an already configured Fabric host:** retain your live `/etc/minecraft-update/manifest.json` because `adopt`, holds, and add/remove may have changed it since installation. Back it up, then remove only its obsolete `server_type` field (for the original manifest, `sudo sed -i '/"server_type": "fabric",/d' /etc/minecraft-update/manifest.json`). Confirm that a top-level `fabric` object remains. Install the updated script separately. Do **not** overwrite your live manifest with the sample `manifest-fabric.json` unless intentionally starting fresh.

## Fabric installation (minecrafter / Pringles)

The ZIP includes `manifest-fabric.json` with all 16 JARs from the provided `/opt/minecraft/server/mods` listing. Each mod starts **held** to prevent unreviewed upgrades across Fabric dependencies. Modrinth project IDs for obscure mods are deliberately left `null`; `adopt` attempts to resolve them by the exact SHA-512 of the installed JAR, and saves confirmed project IDs to the manifest. Mods not indexed by Modrinth require manual project identification and remain held.

Upload the extracted folder to `minecrafter` (rather than `minecraft`), then on `minecrafter`:

```bash
sudo install -d -m 755 /opt/minecraft-update /etc/minecraft-update
sudo install -m 755 /tmp/minecraft-update/minecraft_update.py /opt/minecraft-update/minecraft_update.py
sudo install -m 644 /tmp/minecraft-update/manifest-fabric.json /etc/minecraft-update/manifest.json
sudo ln -s /opt/minecraft-update/minecraft_update.py /usr/local/bin/minecraft-update
sudo minecraft-update list
sudo minecraft-update adopt
sudo minecraft-update check
```

Inspect any `UNRECOGNIZED` or `MISMATCH` results before unholding. To allow a particular mod, run `sudo minecraft-update unhold 'Fabric API'`, then `check` and `upgrade`. Holds only block installation; they do not stop the updater from checking recognized mods. **Fabric loader** upgrades are checked independently of mod holds, so review compatibility before confirming an upgrade. The existing `server.jar` symlink is updated to the new launcher JAR, but Minecraft is **never restarted automatically**.

The Fabric Meta-generated launcher JAR has no vendor-published download checksum. For that one artifact, the program downloads twice and compares SHA-256 hashes, displays the hash for operator review, and requires confirmation before activation. This detects inconsistent transfers but **is not equivalent to an independent vendor-signed checksum**. Modrinth mod JARs use their published SHA-512 checksums.

The launcher updater retains the Minecraft version at `26.3`, chooses stable Fabric loader and installer versions, and never upgrades the game version automatically. The `fabric.loader_version` and `fabric.installer_version` fields may pin those versions when needed. Neither Minecraft worlds nor plugin/mod data are included in the JAR rollback snapshot. Back them up separately.

## Install on the Minecraft host

### Install directly from GitHub

On Debian with Python 3.11+ and `curl` installed, run this one-liner to download, syntax-check, and install the CLI (no GitHub token or Git required):

```bash
(set -eu; tmp=$(mktemp); trap 'rm -f "$tmp"' EXIT; curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' https://raw.githubusercontent.com/Oxymoron290/minecraft-server-updater/main/minecraft_update.py -o "$tmp"; python3 -c 'import pathlib, sys; compile(pathlib.Path(sys.argv[1]).read_bytes(), "minecraft_update.py", "exec")' "$tmp"; sudo install -d -m 755 /opt/minecraft-update; sudo install -o root -g root -m 755 "$tmp" /opt/minecraft-update/minecraft_update.py; if [ ! -e /usr/local/bin/minecraft-update ] && [ ! -L /usr/local/bin/minecraft-update ]; then sudo ln -s /opt/minecraft-update/minecraft_update.py /usr/local/bin/minecraft-update; elif [ "$(readlink -f /usr/local/bin/minecraft-update)" != /opt/minecraft-update/minecraft_update.py ]; then printf '%s\n' 'CLI installed, but /usr/local/bin/minecraft-update already points elsewhere; inspect it before changing it.' >&2; exit 1; fi)
```

This installs **only the script**, not a manifest. Existing manifests are untouched. For a new host, configure `/etc/minecraft-update/manifest.json` from the appropriate `manifest-paper.json` or `manifest-fabric.json` sample before using Minecraft-management commands. There is no `init` command yet. `help` and `update` work without a manifest.

### Update the updater

After pushing changes to this repository's `main` branch, run on each host:

```bash
sudo minecraft-update update
```

`update` updates **this tool**; `upgrade` updates **Minecraft and its extensions**. Self-update resolves the latest `main` commit through GitHub's API, downloads the script from that exact commit over HTTPS, and syntax-checks it with the running Python interpreter before atomically replacing the installed file. It follows the CLI symlink, preserves the installed file's ownership and permissions, and leaves the current file intact if download, validation, or replacement fails. Identical content is not reinstalled. The new code runs on the next invocation.

Self-update does not change manifests, mods/plugins, worlds, or services, and does not prompt for confirmation. It requires write access to the script's directory (normally via `sudo`), trusts code published to this repository's `main` branch, and uses the public GitHub API without authentication, so API rate limits may apply. It does not create an updater backup; Minecraft's `rollback` command does not undo self-updates.

### Manual installation with a manifest

Copy this directory to the Linux host (e.g. `scp -r minecraft-update oxymoron@minecraft:/tmp/`). Then, on the Linux host:

```bash
sudo install -d -m 755 /opt/minecraft-update /etc/minecraft-update
sudo install -m 755 /tmp/minecraft-update/minecraft_update.py /opt/minecraft-update/minecraft_update.py
sudo install -m 644 /tmp/minecraft-update/manifest.json /etc/minecraft-update/manifest.json
sudo ln -s /opt/minecraft-update/minecraft_update.py /usr/local/bin/minecraft-update
sudo minecraft-update list
```

If `/usr/local/bin/minecraft-update` already exists, inspect it before changing the symlink. The sample manifest assumes `server.jar` is a symlink and that the JAR filenames in the original spreadsheet actually exist under `/opt/minecraft/server/plugins`. **Run `list` and edit `installed` entries before anything else**: your live JAR filenames may differ, especially if you have already upgraded manually. The program refuses to act on a managed plugin whose listed installed JAR is absent.

```bash
sudo editor /etc/minecraft-update/manifest.json
sudo minecraft-update adopt
sudo minecraft-update help
sudo minecraft-update help hold
sudo minecraft-update add sodium
sudo minecraft-update install P7dR8mSH
sudo minecraft-update install https://modrinth.com/mod/fabric-api
sudo minecraft-update enable LevelZ
sudo minecraft-update add geyser --beta --hold
sudo minecraft-update remove Sodium
sudo minecraft-update hold ClaimsPlus
sudo minecraft-update unhold ClaimsPlus
sudo minecraft-update beta Geyser on
sudo minecraft-update check
sudo minecraft-update upgrade
sudo minecraft-update history
sudo minecraft-update rollback TRANSACTION_ID
```

`adopt` scans **active** `mods/*.jar` (Fabric) or `plugins/*.jar` (Paper), identifies JARs using Modrinth SHA-512 hashes, and records their versions. It now also **reconciles stale filenames and missing project IDs** in existing manifest entries, only when a unique match can be established. Existing project IDs are authoritative; for entries without IDs, filename-prefix matches are tried first, followed by exact normalized Modrinth project titles. Ambiguous matches are reported and skipped. It never scans disabled folders, automatically re-registers removed extensions, downloads, replaces, moves, or deletes a JAR. Files not recognized on Modrinth remain untouched. Run `sudo minecraft-update adopt`, then `sudo minecraft-update list` and `sudo minecraft-update check` after restoring an outdated manifest.

`check` also queries Modrinth for plugins on **hold**. A held plugin reports whether a compatible release exists and whether the installed JAR's published hash (or a verified tracked version) matches the latest eligible release. Where the installed release is unrecognized, the report says the installed version may be untracked rather than claiming a definite upgrade. Holds **always** prevent installation, even if an update is found. `upgrade` repeats these checks but still excludes held plugins.

### Adding and removing extensions

`add PROJECT` accepts a Modrinth project slug or ID, resolves the most recent eligible release for the configured Minecraft version and Paper/Fabric loader, checks declared required project dependencies, downloads its JAR, verifies the published hash, and requires the literal `ADD` confirmation. It registers the new JAR in the manifest and tracked-version state. Use `--beta` to allow beta releases (e.g. Geyser), or `--hold` to register it without permitting future upgrades. Missing required dependencies must be installed separately first. It never creates or modifies mod configuration folders.

`remove NAME` takes the installed name shown by `list` (case-insensitive, quote spaces). It requires the literal `REMOVE` confirmation, then **moves the JAR** to `/opt/minecraft/server/mods-disabled/` on Fabric or `/opt/minecraft/server/plugins-disabled/` on Paper, and unregisters it from the manifest/state. It refuses to overwrite an existing disabled JAR. **It does not delete mod/plugin data or configuration.** The pre-change manifest/state is backed up; `rollback TRANSACTION_ID` moves the unmodified disabled JAR back into its active folder and restores tracking. If the disabled JAR is modified or moved again, rollback refuses to overwrite it. Removal can break dependent mods; verify compatibility yourself before removing a library. Restart the Minecraft service manually after add/remove/rollback.

`install PROJECT` is the preferred spelling of `add`: it accepts a Modrinth project ID (such as `P7dR8mSH`), a slug (`fabric-api`), or an HTTPS project permalink (`https://modrinth.com/mod/fabric-api`). All are resolved through the Modrinth project API, and the **canonical project ID** is recorded in the manifest. Existing `add` commands remain supported. Other installation safeguards and `--beta`/`--hold` options are unchanged.

`list` shows active JARs by default. Run `list --all` to **also** show eligible JARs from `mods-disabled/` or `plugins-disabled/`, marked `disabled`. It uses prior removal transaction records to recover names and project IDs, and filters out old disabled versions of an already-active project. Unrecorded disabled JARs can still appear by filename. `enable NAME` accepts a disabled name or exact JAR filename, even without `--all`. It confirms an unambiguous candidate, verifies its identity with Modrinth and its previous removal hash when available, asks for literal `ENABLE`, and moves the existing JAR back into the active directory. It restores or creates the manifest and version-tracking entries without downloading another copy. It never overwrites an active JAR or installs a second version of an already-managed project. `enable` is journaled and reversible via `rollback`. Restart Minecraft manually after enabling.

The `upgrade` command downloads and verifies all proposed updates **before** requesting that you type `UPGRADE`. It backs up the old JARs and manifest/state snapshots in `/opt/minecraft/server/.minecraft-update/backups/<transaction>/`. It will **not restart the server**. After upgrading, validate and restart when ready:

```bash
sudo systemctl restart minecraft
sudo journalctl -u minecraft -n 120 --no-pager
```

Rollback restores previous JARs and the prior manifest/state (again requiring a manual restart). Use `history` to find transaction IDs. Rollback is intended for the most recent change; avoid rolling back older transactions out of order. No plugin **data** or world backup is taken. Make a proper world/database backup before introducing major plugin or Minecraft changes.

## Important policies

- The manifest tracks Minecraft `26.3` and only explicit Modrinth `release` builds declaring compatibility with `26.3` and Paper/Spigot/Bukkit. It intentionally does not guess compatibility from earlier MC versions.
- When separate Paper and Spigot artifacts are published, the updater prioritizes a Paper-labeled JAR and prefers Paper releases over newer Spigot-only releases. Spigot/Bukkit remains a fallback for plugins without dedicated Paper builds.
- ClaimsPlus and CoreProtect start `hold` because their spreadsheet entries predate your declared 26.3 target.
- `GeyserUpdater` and `Geyser` start `hold`. Your spreadsheet calls the updater 'floodgate', but its project ID is for the Geyser updater, **not Floodgate**. To switch Geyser management to this CLI, remove the GeyserUpdater JAR, restart Minecraft, then run `sudo minecraft-update beta Geyser on`, `sudo minecraft-update unhold Geyser`, and `sudo minecraft-update adopt`. Geyser's Modrinth releases (including version ID `oZDkECAI`) are tagged **beta**, even though they declare Paper and Minecraft 26.3 support. Only Geyser is opted into betas by default in the bundled manifest.
- Plugin dependency metadata is checked for required Modrinth projects; **plugin compatibility cannot be guaranteed from metadata alone**. Check upstream changelogs, especially for coordinated Multiverse/WorldEdit/WorldGuard upgrades.
- The manifest lists 14 plugins by their supplied Modrinth IDs. Plugins installed on disk but not listed are left alone.
- `check` is read-only except for creation of the updater's lock directory/file. Only the explicit `update` command updates the updater itself.
- Running `upgrade` as root may produce root-owned JAR files; this is normally fine for read-only loading. Adjust ownership if your service account needs to manage those files.
- This first release uses a transaction journal and backups, but a crash midway through applying multiple JARs can leave a partial update. Do not restart Minecraft after an interrupted update; inspect `history`, then rollback the `applying` transaction explicitly.
- The updater backs up and atomically replaces JARs even if the upstream reuses the same filename (such as `Geyser-Spigot.jar`). It refuses unrelated files colliding with a *different* destination name.

## API references

- PaperMC: https://docs.papermc.io/misc/downloads-service/
- Modrinth: https://docs.modrinth.com/api/operations/getprojectversions/
