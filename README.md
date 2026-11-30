# minecraft-update

An interactive installer and conservative update manager for **Paper** and **Fabric** Minecraft servers on Debian.

Set up a server, manage Modrinth plugins and mods, review updates before applying them, and roll back JAR changes. The CLI is a single Python script with **no third-party Python dependencies**.

> **You control restarts.** Update and extension commands never start, stop, or restart Minecraft. Only the interactive `init` wizard can configure systemd and, with your permission, start the server.

## Contents

- [Requirements](#requirements)
- [Installation](#installation)
- [Server setup](#server-setup)
- [Everyday usage](#everyday-usage)
- [Command reference](#command-reference)
- [Configuration](#configuration)
- [Backups and recovery](#backups-and-recovery)
- [Updating the CLI](#updating-the-cli)
- [Safety and limitations](#safety-and-limitations)
- [Contributing](#contributing)
- [License](#license)

## Requirements

- Debian-based Linux with **Python 3.11 or newer**.
- `curl` for the initial download; Git and a GitHub token are not required.
- A Java runtime compatible with your Minecraft version.
- Network access to GitHub, Mojang, PaperMC, Fabric, and Modrinth as needed.
- Root privileges and a running systemd instance for `init`.

The setup wizard can install a Debian OpenJDK package with your permission. It does not add package repositories or upgrade your Debian release.

## Installation

Install the prerequisites:

```bash
sudo apt-get update
sudo apt-get install python3 curl
python3 --version
```

Download, syntax-check, and install the CLI:

```bash
(
    set -eu
    tmp=$(mktemp)
    trap 'rm -f "$tmp"' EXIT

    curl --fail --silent --show-error --location \
        --proto '=https' --proto-redir '=https' \
        https://raw.githubusercontent.com/Oxymoron290/minecraft-server-updater/main/minecraft_update.py \
        -o "$tmp"

    python3 -c 'import pathlib, sys; compile(pathlib.Path(sys.argv[1]).read_bytes(), "minecraft_update.py", "exec")' "$tmp"

    sudo install -d -m 755 /opt/minecraft-update
    sudo install -o root -g root -m 755 \
        "$tmp" /opt/minecraft-update/minecraft_update.py

    if [ ! -e /usr/local/bin/minecraft-update ] && [ ! -L /usr/local/bin/minecraft-update ]; then
        sudo ln -s /opt/minecraft-update/minecraft_update.py /usr/local/bin/minecraft-update
    elif [ "$(readlink -f /usr/local/bin/minecraft-update)" != /opt/minecraft-update/minecraft_update.py ]; then
        printf '%s\n' 'CLI installed, but /usr/local/bin/minecraft-update points elsewhere; inspect it before changing it.' >&2
        exit 1
    fi
)
```

<details>
<summary>Prefer a one-line installer?</summary>

```bash
(set -eu; tmp=$(mktemp); trap 'rm -f "$tmp"' EXIT; curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' https://raw.githubusercontent.com/Oxymoron290/minecraft-server-updater/main/minecraft_update.py -o "$tmp"; python3 -c 'import pathlib, sys; compile(pathlib.Path(sys.argv[1]).read_bytes(), "minecraft_update.py", "exec")' "$tmp"; sudo install -d -m 755 /opt/minecraft-update; sudo install -o root -g root -m 755 "$tmp" /opt/minecraft-update/minecraft_update.py; if [ ! -e /usr/local/bin/minecraft-update ] && [ ! -L /usr/local/bin/minecraft-update ]; then sudo ln -s /opt/minecraft-update/minecraft_update.py /usr/local/bin/minecraft-update; elif [ "$(readlink -f /usr/local/bin/minecraft-update)" != /opt/minecraft-update/minecraft_update.py ]; then printf '%s\n' 'CLI installed, but /usr/local/bin/minecraft-update points elsewhere; inspect it before changing it.' >&2; exit 1; fi)
```

</details>

This installs **only the CLI**. It does not create or overwrite a server manifest.

```bash
minecraft-update help
sudo minecraft-update init
```

The installer downloads from `main`. Review the source before installing; for a reproducible installation, replace `main` in the URL with a specific commit SHA.

## Server setup

Run the interactive wizard:

```bash
sudo minecraft-update init
```

### Choose a setup mode

| Mode | Purpose |
| --- | --- |
| `fresh` | Install a bare Paper or Fabric server in a new or empty directory. |
| `adopt` | Configure an existing server in place. Also supports Spigot-to-Paper migration at the same Minecraft version. |
| `migrate` | Copy an existing server into a separate new or empty directory, leaving the source intact. Also supports Spigot-to-Paper. |

`init` asks about the server type, Minecraft version, directories, Java runtime, service account, systemd service name, and memory allocation. Fresh installs also prompt for the world name, MOTD, port, player limit, game mode, difficulty, and whitelist.

- Minecraft EULA acceptance and a final `INIT` confirmation are required.
- Enabling the service at boot and starting it immediately are **separate choices**, both defaulting to **no**. An already-enabled service stays enabled.
- Fresh installs enable online authentication, disable RCON, and start with **no plugins or mods**.
- Java defaults to at least version 25 and at least Mojang's declared requirement. Choose a runtime compatible with your server and extensions.
- Default heap sizes are `2G` initial and `10G` maximum for Paper, or `2G` initial and `4G` maximum for Fabric. Adjust these for your available RAM.

The wizard creates a non-login service account if needed, gives it ownership of the server directory, and generates a systemd unit using the selected Java executable. The unit runs Java directly, requests graceful shutdown, and restarts on failure. Minecraft never runs as root through the generated unit.

### Default layout

| Path | Purpose |
| --- | --- |
| `/opt/minecraft-update/minecraft_update.py` | Installed CLI |
| `/usr/local/bin/minecraft-update` | CLI symlink |
| `/etc/minecraft-update/manifest.json` | Server configuration and managed extensions |
| `/opt/minecraft/server/` | Server JAR, worlds, and configuration |
| `/opt/minecraft/server/plugins/` | Paper plugins |
| `/opt/minecraft/server/mods/` | Fabric mods |
| `/opt/minecraft/backups/init-<id>/` | Setup backup and journal |
| `/etc/systemd/system/minecraft.service` | Generated service unit |

`server.jar` is a relative symlink to a versioned JAR. Only the selected platform's extension directories are created, alongside `plugins-disabled/` or `mods-disabled/`.

### Existing servers

**Stop the existing service and any manually started Java instance before running `init`. Keep them stopped throughout setup.**

```bash
sudo systemctl stop minecraft
sudo minecraft-update init
```

- Enter the **installed Minecraft version**, not a desired upgrade version. Init does not perform game-version upgrades or downgrades.
- Existing worlds, server properties, operators, whitelists, RCON settings, and extension files are preserved. An existing updater manifest keeps its project IDs, holds, and other settings.
- Same-platform adoption keeps the selected installed JAR. Spigot-to-Paper downloads a stable Paper build for the selected game version.
- Existing services are replaced only after explicit confirmation. Masked/symlinked units and drop-in overrides require manual review first.
- External symlinks are refused. Directory migration additionally requires relative symlinks.
- A migrated source is **not deleted**. Never run both copies, and ensure old services cannot start the original unexpectedly.
- Paper-to-Fabric, Fabric-to-Paper, and world dimension conversion are not supported.

Without an existing manifest, active extension JARs are registered on **hold**, with project IDs left unresolved. Identify them afterward:

```bash
sudo minecraft-update adopt
sudo minecraft-update list
sudo minecraft-update check
```

Review unresolved or ambiguous results before selectively running `unhold`.

Init does not configure firewall rules, router forwarding, DNS, operator permissions, plugin-specific settings, RCON clients, or scheduled world backups. Non-default directories must be accessible to the service account; init does not relax permissions on personal home directories.

## Everyday usage

### Review and apply updates

```bash
sudo minecraft-update list
sudo minecraft-update check
sudo minecraft-update upgrade
```

`check` includes held extensions but does not install anything. `upgrade` stages and verifies proposed downloads, backs up the old JARs and manifest/state, and requires you to type `UPGRADE` before activation.

When ready, restart manually and inspect the logs:

```bash
sudo systemctl restart minecraft
sudo journalctl -u minecraft -n 100 --no-pager
```

Replace `minecraft` with your service name if you selected a different one. An active systemd unit does not guarantee that world generation or plugin loading has finished.

### Manage plugins and mods

Install by Modrinth slug, project ID, or HTTPS project URL:

```bash
sudo minecraft-update install fabric-api
sudo minecraft-update install P7dR8mSH
sudo minecraft-update install https://modrinth.com/mod/fabric-api
```

These are equivalent examples for a Fabric server; choose projects compatible with your platform. Required Modrinth project dependencies must be installed and tracked separately first.

```bash
sudo minecraft-update hold "Fabric API"
sudo minecraft-update unhold "Fabric API"
sudo minecraft-update install geyser --beta --hold
sudo minecraft-update beta Geyser on
```

Only release builds are eligible by default. `--beta` opts a project into beta releases; `--hold` prevents future upgrades without hiding available updates. Holds apply to individual extensions, not the Paper server or Fabric loader.

Disable an extension without deleting its data, then restore it when needed:

```bash
sudo minecraft-update remove "Fabric API"
sudo minecraft-update list --all
sudo minecraft-update enable "Fabric API"
```

Removal moves the JAR to the platform's disabled directory and unregisters it. Enabling verifies and moves an existing disabled JAR back; it does not download another copy. Removal can break dependent extensions. Restart Minecraft manually after installation, removal, enabling, or rollback.

### Reconcile manually changed JARs

```bash
sudo minecraft-update adopt
```

The standalone `adopt` command identifies active JARs by their Modrinth SHA-512 hashes and reconciles stale filenames or missing project IDs in **existing manifest entries**, where a unique match is possible.

It does not scan disabled directories, register arbitrary unmanaged JARs, or download, move, replace, or delete files. Unknown and ambiguous matches are reported for manual review.

## Command reference

| Command | Description |
| --- | --- |
| `init` | Interactively install, adopt, or migrate a server. |
| `update` | Update the CLI itself from GitHub `main`. |
| `check` | Check server and extension updates, including held extensions. |
| `upgrade` | Stage, verify, back up, and confirm eligible updates. |
| `list [--all]` | List active extensions; optionally include eligible disabled JARs. |
| `adopt` | Reconcile tracked active JARs using Modrinth hashes. |
| `install PROJECT [--beta] [--hold]` | Download and register a Modrinth plugin or mod. |
| `add PROJECT [--beta] [--hold]` | Alias for `install`. |
| `remove NAME` | Disable an extension while preserving its data. |
| `enable NAME` | Restore a disabled extension. |
| `hold NAME` / `unhold NAME` | Prevent or permit an extension's upgrades. |
| `beta NAME on\|off` | Opt into or out of beta releases. |
| `history` | Show JAR/extension transaction history. |
| `rollback [TRANSACTION_ID]` | Restore a transaction; defaults to the latest completed one. |
| `help [COMMAND]` | Show general or command-specific help. |

Use names from `list` for installed extensions; quote names containing spaces. `enable` also accepts an exact disabled JAR filename.

## Configuration

The default manifest is `/etc/minecraft-update/manifest.json`. Place the global `--manifest` option **before** the command to select another:

```bash
sudo minecraft-update --manifest /etc/minecraft-update/another.json init
sudo minecraft-update --manifest /etc/minecraft-update/another.json check
```

For multiple servers on one host, use distinct directories, manifests, service names, and ports.

### Minimal manifests

Paper:

```json
{
  "server_dir": "/opt/minecraft/server",
  "minecraft_version": "26.3",
  "paper": {
    "enabled": true,
    "channel": "STABLE"
  },
  "plugins": []
}
```

Fabric:

```json
{
  "server_dir": "/opt/minecraft/server",
  "minecraft_version": "26.3",
  "fabric": {
    "enabled": true
  },
  "plugins": []
}
```

Set `minecraft_version` to your server's actual version. Include **exactly one** top-level `paper` or `fabric` object. The `plugins` list tracks extensions on both platforms.

Optional Fabric `loader_version` and `installer_version` fields pin those components. Setting the selected platform's `enabled` field to `false` disables its server/loader update checks without disabling extension management.

[manifest-paper.json](./manifest-paper.json) and [manifest-fabric.json](./manifest-fabric.json) are populated examples, **not universal installation presets**. Their projects, filenames, and beta settings may not match your server. Do not copy them over a live manifest.

For older manifests containing the obsolete `server_type` key, back up the live file, remove that key, and retain the appropriate `paper` or `fabric` object and all extension settings.

## Backups and recovery

Different operations provide different recovery scopes:

| Operation | Backup scope |
| --- | --- |
| Existing-server `init` | Full server archive, existing manifest, and existing service unit, with an `init.json` journal. |
| JAR/extension changes | Changed JARs or reversible JAR moves, plus manifest/state snapshots and transaction journals. |
| CLI `update` | No automatic backup; not covered by `rollback`. |

**Regular JAR transactions do not back up worlds, databases, or plugin/mod data.** Maintain independent backups, especially before changing Minecraft versions or introducing major extension changes.

### Roll back a JAR transaction

```bash
sudo minecraft-update history
sudo minecraft-update rollback TRANSACTION_ID
```

Transaction backups are stored under `<server_dir>/.minecraft-update/backups/<transaction>/`. Roll back the most recent change first; avoid restoring older transactions out of order. Removed or disabled JARs must remain unmodified and in their expected locations for rollback to restore them safely.

An interrupted multi-JAR update can leave a partial change. **Do not restart Minecraft.** Inspect `history` and the transaction journal, then explicitly roll back the affected `applying` transaction after review.

### Recover from incomplete setup

Init backups are stored under `<destination-parent>/backups/init-<id>/`. Ensure sufficient disk space for the archive and, during migration, a second server copy.

Setup failures are not automatically rolled back. Inspect `init.json` and confirm which backups completed before restoring anything. Java/package/account changes may persist. Keep Minecraft stopped while restoring the server archive, original manifest, and unit. If init created a new local unit overriding a vendor unit, remove that override as part of restoring the original configuration; reload systemd afterward.

Directory migration retains the original updater journals in the source and full backup. The destination starts a new updater history while retaining tracked extension versions, preventing old rollback snapshots from pointing at the source directory.

Minecraft's `rollback` command does **not** undo setup or self-updates.

## Updating the CLI

```bash
sudo minecraft-update update
```

**`update` updates this tool; `upgrade` updates Minecraft server components and extensions.**

Self-update resolves `main` to an exact GitHub commit, downloads the script over HTTPS, syntax-checks it with the running Python interpreter, and atomically replaces the installed file. It follows the CLI symlink and preserves ownership and permissions. Download or validation failures leave the installed script untouched.

There is no confirmation prompt. Self-update trusts code published to this repository's `main` branch, requires write access to the script directory, and may encounter unauthenticated GitHub API rate limits. New code takes effect on the next invocation. Manifests, worlds, extensions, and services are untouched.

If upgrading from a version without `update`, rerun the [installer](#installation).

## Safety and limitations

- **Explicit compatibility:** Modrinth releases must declare the configured Minecraft version and a compatible loader. Metadata checks cannot guarantee that extensions work together.
- **Conservative selection:** Paper uses the configured build channel (`STABLE` by default). Paper-specific extension artifacts are preferred over Spigot/Bukkit alternatives. Fabric uses stable loader/installer releases unless pinned.
- **Verified downloads:** Paper JARs use published SHA-256 checksums. Modrinth JARs use published SHA-512 or SHA-256 checksums.
- **Fabric launcher caveat:** Fabric's generated launcher has no vendor-published checksum. It is downloaded twice, hashes are compared, and operator approval is required. This detects inconsistent transfers but is **not equivalent to an independent vendor-signed checksum**.
- **No automatic game-version upgrades:** Normal updates retain the manifest's Minecraft version. Treat game-version changes as a separate, backed-up migration.
- **Deliberate changes:** Install, remove, enable, and upgrade require explicit confirmations. Held extensions are checked but never upgraded.
- **Limited automation:** No scheduled updates, restarts, firewall changes, dependency installation for extensions, or world backup scheduling.
- **Ownership:** Root-run JAR updates can produce root-owned files. Adjust ownership if your service account must modify them.

## Contributing

Bug reports and focused pull requests are welcome.

- [Report an issue](https://github.com/Oxymoron290/minecraft-server-updater/issues) with your Python/Java versions, server type, Minecraft version, exact command, and relevant error output.
- Remove passwords, tokens, player/IP information, and other sensitive data from reports. Do not upload shell histories or unredacted server configuration.
- Keep changes compatible with Python 3.11+ and the single-script, standard-library-only installation.
- Document behavior changes and preserve explicit confirmations, compatibility checks, and backup safeguards.
- Discuss larger changes in an issue before implementation.

### Upstream APIs

- [PaperMC downloads service](https://docs.papermc.io/misc/downloads-service/)
- [Fabric Meta](https://meta.fabricmc.net/)
- [Modrinth API](https://docs.modrinth.com/api/)

## License

Released under the [MIT License](./LICENSE).

This is an independent community project, not an official Minecraft product or an endorsement by Mojang, Microsoft, PaperMC, or Fabric.
