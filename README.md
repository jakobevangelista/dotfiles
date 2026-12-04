# Jakob's Dotfiles

Personal macOS and NixOS configuration managed with [nix-darwin](https://github.com/LnL7/nix-darwin), NixOS flakes, and [Home Manager](https://github.com/nix-community/home-manager).

## What's Managed

**System (nix-darwin / `darwin.nix`):**
- Required Homebrew formulae, casks, and taps; additional manual installs are left alone
- Rectangle shortcuts plus non-sensitive Raycast preferences

**User (Home Manager / `home.nix`):**
- Zsh (plugins, aliases, completions, history)
- Neovim
- Starship prompt
- Direnv + nix-direnv
- Git
- Tmux config
- Ghostty config
- Karabiner-Elements profile and complex-modification rule

**Shared Linux/macOS dotfiles (`modules/home/shared-dotfiles.nix`):**
- Neovim
- Tmux
- OpenCode
- Starship
- `tmux-sessionizer`

**NixOS hosts (`hosts/nixos/*`):**
- `odin` server scaffold
- Host system config
- Generated hardware config per machine

For SD-card imports, local Premiere edits, and Unraid archives, see the
[video workflow](scripts/README.md#video-projects-and-camera-cards).

## Setup

### Prerequisites

Install Apple's Command Line Tools (`xcode-select --install`) and
[Homebrew](https://brew.sh/) first. On Apple Silicon, Homebrew must be available at
`/opt/homebrew/bin/brew`; this configuration manages its packages, not its installation.

Install Nix via the [Determinate installer](https://github.com/DeterminateSystems/nix-installer):

```bash
curl -fsSL https://install.determinate.systems/nix | sh -s -- install --determinate
```

Open a new terminal afterward. `nix.enable = false` lets Determinate manage the daemon.

Homebrew 6 requires explicit trust for third-party formulae. After reviewing these
three vendors' formulae, authorize the packages used by this configuration:

```bash
brew trust --formula hashicorp/tap/terraform derailed/k9s/k9s stripe/stripe-cli/stripe
```

### Choose the Mac

The computer name and account short name are separate settings. These targets use
the existing accounts; rebuilding does not rename an account or move its home.

| Flake target | Account / home | Host additions |
| --- | --- | --- |
| `jakobs-goated-inngest-macbook` | `jakob` / `/Users/jakob` | Returned main Mac; shared development additions below; preserves standalone Codex |
| `jakob-temp-macbook-pro` | `jakobtest` / `/Users/jakobtest` | 1Password SSH agent and CLI, Geist Mono Nerd Font, Node 24, OpenCode; preserves standalone Codex in `~/.local/bin` |

### SSH with 1Password (new Mac)

Install and sign in to 1Password, then enable **Settings > Developer > Use the SSH
Agent**. On the old Mac, import an existing private key using **New Item > SSH Key >
Add Private Key > Import a Key File**. Importing the same key preserves its existing
GitHub/server authorizations. Alternatively, generate an Ed25519 key in 1Password
and add its **public** key to [GitHub](https://github.com/settings/keys) and any servers.
Private keys stay outside this repository.

Both Mac targets write `~/.ssh/config` with 1Password's agent socket. After
activation, run `ssh -T git@github.com` and approve the 1Password prompt. Successful
GitHub authentication prints a greeting and exits with status 1 (there is no shell).
See the [1Password SSH guide](https://www.1password.dev/ssh/get-started).

The `ovh-vps` SSH shortcut connects to `ubuntu@100.77.149.90` over Tailscale.

If 1Password has already generated `~/.ssh/config`, preserve it as a backup before
the first switch so Home Manager can take ownership of that path.

Tailscale needs a separate sign-in and macOS network-extension approval. Joining
the tailnet provides connectivity; servers still need to authorize your SSH key.

### Clone and Bootstrap

```bash
git clone https://github.com/jakobevangelista/dotfiles.git ~/dotfiles
cd ~/dotfiles
host=jakob-temp-macbook-pro  # Use the matching target from the table above.
nix build --no-update-lock-file "path:$PWD#darwinConfigurations.${host}.system"
sudo ./result/sw/bin/darwin-rebuild switch --flake "path:$PWD#$host"
```

The first command builds the pinned configuration before the privileged switch
installs packages and activates system/user settings. Keep `flake.lock` unchanged
for a first install. The `path:` form also includes newly added local host files.
After activation, open a new terminal. Git rewrites HTTPS GitHub URLs to SSH, so
finish SSH authentication before installing editor plugins or cloning projects.

If the first activation reports an unexpected `/etc/zshenv`, inspect it. The
Determinate installer may have created a Nix-only initialization snippet. Preserve
that file as `/etc/zshenv.before-nix-darwin` before retrying; do not overwrite an
existing backup or discard unrelated settings.

Tmux's config uses TPM if present. Install it once, then install the declared plugins
with **prefix + I** (the prefix is **Ctrl-a**):

```bash
git clone https://github.com/tmux-plugins/tpm ~/.tmux/plugins/tpm
```

Neovim installs its plugins on first launch. Its writable Lazy lockfile lives at
`~/.local/state/nvim/lazy-lock.json`, initially seeded from the repository's tracked
lockfile because the managed config is read-only. After intentional plugin updates,
copy that state lockfile back to `.config/nvim/lazy-lock.json` to record the new pins.
On an existing machine, use `:Lazy restore` after copying updated repository pins
to the state lockfile when you want to adopt those exact versions.

Project-specific runtimes, `~/.env` secrets, AI-tool sign-ins, and remote services
are separate setup steps. The `oc` alias expects the existing tailnet proxy at
`100.125.253.7:3456` to be reachable.

## Odin NixOS Server

The Odin host is built from the `#odin` flake output. The installer clone under `/mnt/etc/dotfiles` is only for install; after reboot, manage the repo from `~/dotfiles`.

> **Critical concept — `hardware-configuration.nix` is per-machine and MUST be committed.**
> This file is generated by `nixos-generate-config` and describes this specific machine: the kernel modules needed in the initrd, plus the root/boot filesystem UUIDs. A dirty local installer checkout can work once, but a clean clone only has committed content. If the generated hardware config is copied but never committed, a future rebuild from a fresh clone will fall back to the placeholder stub, produce an initrd with the wrong disk drivers, and the machine can drop to an emergency shell on the next boot, for example while waiting for `/dev/disk/by-label/nixos`.
> **Always `git add && git commit` the hardware config before rebuilding.**

### Fresh Install

Boot the NixOS installer, become root, and **confirm the target disk**. The device name depends on the disk bus:

- **NVMe**: `/dev/nvme0n1`, partitions `nvme0n1p1`/`nvme0n1p2` (note the `p`)
- **SATA/AHCI**: `/dev/sda`, partitions `sda1`/`sda2`
- **virtio VM**: `/dev/vda`, partitions `vda1`/`vda2`

```bash
sudo -i
lsblk -f                       # identify the real target device
ls /sys/firmware/efi/efivars   # must exist (confirms UEFI boot)
```

Choose one partitioning path below. The examples assume `/dev/nvme0n1`; **substitute your actual device everywhere**.

#### Option A: Wipe the Whole Disk

Use this only for a fresh disk or when you intentionally want to erase the full drive. `mklabel gpt` replaces the partition table.

```bash
parted /dev/nvme0n1 -- mklabel gpt
parted /dev/nvme0n1 -- mkpart ESP fat32 1MiB 512MiB
parted /dev/nvme0n1 -- set 1 esp on
parted /dev/nvme0n1 -- mkpart primary ext4 512MiB 100%

mkfs.fat -F 32 -n BOOT /dev/nvme0n1p1
mkfs.ext4 -L nixos /dev/nvme0n1p2

mount /dev/disk/by-label/nixos /mnt
mkdir -p /mnt/boot
mount /dev/disk/by-label/BOOT /mnt/boot
```

#### Option B: Use Existing Unallocated Space

Use this when the disk already has partitions you want to keep. **Do not run `mklabel gpt`**, and do not run `mkfs.*` on existing partitions.

First inspect the disk and find the free range you want to use:

```bash
lsblk -f
parted /dev/nvme0n1 -- print free
```

In the `Free Space` row, use the `Start` value as the start of the new partitions. Use the `End` value as the end, or `100%` only if that free space reaches the end of the disk. You can also choose a smaller end value if you only want to use part of the free space.

Create a dedicated 512 MiB Odin ESP at the start of the free range, then create root after it. This avoids depending on a tiny existing Windows ESP. For example, if free space starts at `200GiB`:

```bash
parted /dev/nvme0n1 -- mkpart ESP fat32 200GiB 200.5GiB
parted /dev/nvme0n1 -- print     # identify the new ESP partition number
parted /dev/nvme0n1 -- set X esp on
parted /dev/nvme0n1 -- mkpart primary ext4 200.5GiB 100%
lsblk -f                       # identify the new ESP/root partition numbers

mkfs.fat -F 32 -n BOOT /dev/nvme0n1pX
mkfs.ext4 -L nixos /dev/nvme0n1pY

mount /dev/disk/by-label/nixos /mnt
mkdir -p /mnt/boot
mount /dev/disk/by-label/BOOT /mnt/boot
```

If you intentionally reuse an existing sufficiently large ESP, skip creating/formatting the `BOOT` partition and mount the existing ESP at `/mnt/boot` instead.

`primary` is just the partition name/type passed to `parted`; the important values are the `Start` and `End` boundaries. Always confirm the new partition names with `lsblk -f` before formatting.

Generate the hardware config, clone this repo, copy the generated hardware config into the Odin host, **and commit it** so the flake actually uses it instead of the stub:

```bash
nixos-generate-config --root /mnt
git clone https://github.com/jakobevangelista/dotfiles.git /mnt/etc/dotfiles
cp /mnt/etc/nixos/hardware-configuration.nix \
   /mnt/etc/dotfiles/hosts/nixos/odin/hardware-configuration.nix

git -C /mnt/etc/dotfiles add hosts/nixos/odin/hardware-configuration.nix
git -C /mnt/etc/dotfiles \
    -c user.email=jakobevangelista@gmail.com -c user.name="Jakob Evangelista" \
    commit -m "odin: machine-specific hardware-configuration.nix"
```

Enable flakes in the installer shell and install:

```bash
mkdir -p ~/.config/nix
printf 'experimental-features = nix-command flakes\n' > ~/.config/nix/nix.conf

nixos-install --flake /mnt/etc/dotfiles#odin
nixos-enter --root /mnt -c 'passwd jakob'
reboot
```

### After Reboot

Log in as `jakob`. The generated hardware config persists at `/etc/nixos/hardware-configuration.nix` on the installed system. Clone the repo into your home directory, re-copy and commit that hardware config, then rebuild:

```bash
git clone https://github.com/jakobevangelista/dotfiles.git ~/dotfiles

# A fresh clone may only contain the placeholder stub. Restore this machine's
# generated hardware config before the first rebuild from ~/dotfiles.
cp /etc/nixos/hardware-configuration.nix ~/dotfiles/hosts/nixos/odin/hardware-configuration.nix
git -C ~/dotfiles add hosts/nixos/odin/hardware-configuration.nix
git -C ~/dotfiles commit -m "odin: hardware-configuration.nix for this machine"

sudo nixos-rebuild switch --flake ~/dotfiles#odin
exec zsh -l
```

Because `#odin` represents this one server, push the hardware config commit once it matches the real target machine. If Odin moves to different hardware, regenerate it with `nixos-generate-config`, re-copy it into `hosts/nixos/odin/hardware-configuration.nix`, and commit the replacement before rebuilding.

### Finding Odin's IP & Connecting via SSH

SSH is enabled by the config (`services.openssh.enable = true`), so `sshd` starts automatically once Odin reaches a normal boot. You just need its IP address.

From Odin itself, using the physical console or VM console:

```bash
hostname -I                 # prints all IP addresses
ip -4 addr show             # full per-interface detail, look for the 'inet' line
ip route get 1.1.1.1        # shows the source IP used for outbound traffic
```

From your network or router, check the router's DHCP lease or connected devices list for the host named `odin`, or for the machine's MAC address.

If Odin runs as an Unraid/KVM VM, from the Unraid host shell:

```bash
# Best when the QEMU guest agent is enabled in the guest:
virsh domifaddr Linux

# Works without the guest agent by reading host ARP/DHCP lease tables:
virsh domifaddr Linux --source arp
virsh domifaddr Linux --source lease

# Or look it up by MAC address from the libvirt XML:
arp -an | grep -i <vm-mac-address>
```

The Unraid web UI's **VMs** tab also displays the guest IP. For `virsh domifaddr Linux` without `--source`, and for reliable IP reporting in the UI, enable the guest agent by adding `services.qemuGuest.enable = true;` to `hosts/nixos/odin/default.nix` and rebuilding.

Then connect:

```bash
ssh jakob@<odin-ip>
```

For a stable address, set a DHCP reservation on your router, or configure a static IP in NixOS. If your network resolves hostnames through router DNS or mDNS/Avahi, you may also be able to use `ssh jakob@odin` or `ssh jakob@odin.local`.

### Odin Network Recovery

Odin's Intel Ethernet port is named `lan0` by matching its permanent MAC
`3c:7c:3f:ef:f4:dc`, independent of PCI bus numbering. The `odin-lan`
NetworkManager profile matches that MAC, obtains addresses and DNS automatically,
and retries activation indefinitely. VM NAT and the restricted LAN SSH fallback
use the same interface name. Keep the MacBook's `10.0.0.230` and `10.0.0.236`
addresses reserved in the router for that fallback to work. Replacing Odin's NIC
requires updating the MAC in `hosts/nixos/odin/networking.nix`.

For the first migration from `enp7s0`, **stage the configuration for the next boot**.
A live switch would install firewall/NAT rules for `lan0` before the NIC is
renamed. Have physical console access available and keep the previous boot
generation as a rollback option:

```bash
cd ~/dotfiles
nix flake check --no-build --no-update-lock-file "path:$PWD"
sudo nixos-rebuild boot --no-update-lock-file --flake "path:$PWD#odin"
```

Reboot when ready for the interruption (`sudo systemctl reboot`), then verify:

```bash
ip -br address show lan0
ip route show default
nmcli -f NAME,DEVICE connection show --active
tailscale status
systemctl --failed
sudo journalctl --namespace=network -b -u NetworkManager -u tailscaled
```

NetworkManager logs at INFO level. NetworkManager and Tailscale have a separate persistent
journal capped at 512 MiB and 30 days (whichever limit is reached first), with a
30-second sync interval. Container logging cannot consume this budget. Use
`sudo journalctl --namespace=network --list-boots` to find retained network
history, or `sudo journalctl --namespace='*' -b` to merge network logs with the
main journal's kernel, DNS, time-sync, and service lifecycle messages. Abrupt power loss can
still lose the most recent unsynced messages.

In the [Tailscale Machines console](https://login.tailscale.com/admin/machines),
select Odin's menu and **Disable key expiry** for unattended access. This is an
admin-console setting, not a NixOS setting. Verify it with
`tailscale status --json | jq '.Self.KeyExpiry'` (null or a zero timestamp means
no expiry). In the machine's firmware, verify **restore power after AC loss** is
enabled. These settings must be checked separately from rebuilding NixOS.

With console access and a maintenance window, test both recovery paths:

1. Boot Odin with Ethernet disconnected, wait several minutes, then reconnect
   it. Confirm `odin-lan` obtains a lease and Tailscale returns without commands
   or service restarts.
2. Interrupt the router's WAN while keeping its LAN/DHCP running, then restore
   WAN. Confirm Tailscale reconnects without restarting Odin. Separately test a
   router restart to cover delayed DHCP availability.

These changes improve recovery and retain evidence; the November 2026 logs did
not establish why Ethernet address acquisition failed for several days. A UPS
for Odin and the network equipment, or an independent management connection,
addresses failure modes that software retries cannot resolve.

### Muninn Workstation VM

Odin also defines `muninn`, a manually started 20 GiB Cloud Hypervisor
workstation with a persistent state disk and direct virtiofs access to the
host's `inngest-work`, `personal`, and `dotfiles` directories. Its entire VM
stack has a host cgroup memory ceiling so development workloads cannot consume
all of Odin's RAM.

See [docs/muninn-workstation.md](docs/muninn-workstation.md) for the security
boundary, storage model, MacBook SSH setup, and operating commands.

### Secrets

API keys are stored in `~/.env` (not tracked in git). This file is sourced automatically by zsh on startup.

### T3 Code on Odin

Odin runs T3 Code headlessly as Jakob's `t3code.service` user service, managed by
Home Manager in `modules/home/t3code.nix`. User lingering starts it at boot and
keeps it running after logout; systemd restarts it after a failure. Tailscale Serve
publishes it at **https://odin.tail1d42c.ts.net/** for devices allowed by the
tailnet's access policy. T3 Code still requires device pairing. Its backend
listens on `127.0.0.1:3773`; no SSH tunnel is needed for the HTTPS endpoint.
Existing projects, threads, settings, and pairings stay under `~/.t3`. Provider
CLIs come from Jakob's normal user/system package paths.

For the first transition from the temporary trial, wait for active agents and
terminal commands to finish, then apply and start the managed service:

```bash
sudo nixos-rebuild switch --flake ~/dotfiles#odin
systemctl --user start t3code.service
```

Starting the managed service stops `t3code-trial.service` before it binds the
same port. The service's `--tailscale-serve` flag configures the private HTTPS
proxy using Jakob's existing Tailscale operator permission. If Tailscale asks
for HTTPS to be enabled, follow its admin-console link once.

To pair a MacBook, phone, or another tailnet device, run this on Odin:

```bash
t3 pair --tailscale
```

Open the printed link on that device, or paste it into T3 Code's
**Settings → Connections → Add environment**. Generate a fresh link for each
device. Existing SSH-based pairings can add this HTTPS address as another route.

```bash
systemctl --user status t3code
journalctl --user -u t3code -f
systemctl --user restart t3code
systemctl --user stop t3code
tailscale serve status
```

T3 Code's headless CLI is pinned to nightly `0.1.14-nightly.20261203.5637` in
`pkgs/t3code/default.nix`, with its native binaries patched for NixOS. To upgrade,
update the version and release archive hash there, build `.#t3code`, then rebuild
Odin when agents are idle. Nightlies stay pinned until this explicit update;
the system-wide `flake.lock` is unchanged. Manage upgrades through Nix rather
than `t3 update` or `t3 service install`. The web UI served by Odin matches its
server; use a compatible nightly client if connecting from the Mac desktop app.

## Updating

After pulling or editing macOS configuration, rebuild with the target matching
that Mac's account from the table above:

```bash
host=jakob-temp-macbook-pro  # On the original Mac: jakobs-goated-inngest-macbook
sudo darwin-rebuild switch --flake "path:$HOME/dotfiles#$host"
```

This rebuilds everything: system packages, Homebrew, shell config, and dotfile symlinks.
Shared changes apply to either Mac on its next rebuild. Both Mac targets import
`hosts/darwin/development.nix` for 1Password SSH/CLI, Geist Mono Nerd Font,
Node 24, and OpenCode. The temporary host retains its own module for future overrides.

Karabiner's entire `~/.config/karabiner` directory is linked to the tracked
directory because Karabiner does not support linking `karabiner.json` by itself.
On the first rebuild after adopting this layout, the previous directory and its
automatic backups are retained at `~/.config/karabiner.before-home-manager`.

Raycast's launcher hotkey, window mode, appearance, icon choice, Notes format
bar, and Screenshots search preference are declared in `darwin.nix`. Raycast's
extensions, quicklinks, snippets, notes, and credentials live in its encrypted
data store and must be restored with Raycast's encrypted Settings & Data export
or Cloud Sync rather than committed to this repository.

After editing any Odin `.nix` file:

```bash
sudo nixos-rebuild switch --flake ~/dotfiles#odin
```

### Updating Odin AI CLI Packages

Antigravity CLI, Amp, Claude Code, Codex, Grok, Muse, and OpenCode are locally
pinned for Odin so they can track upstream releases without waiting for nixpkgs.
To update all seven with the flake-provided updater app and verify that each
changed package builds:

```bash
nix run .#update-ai-tools
```

Compatibility wrappers are also available under `scripts/`, so this is
equivalent:

```bash
scripts/update-ai-tools.sh
```

The individual updater apps are available when you need to update or rebuild one
package:

```bash
nix run .#update-antigravity -- [--force]
nix run .#update-amp -- [latest|VERSION] [--force]
nix run .#update-claude-code -- [latest|VERSION] [--force]
nix run .#update-codex -- [latest|VERSION] [--force]
nix run .#update-grok -- [latest|VERSION] [--force]
nix run .#update-muse -- [latest|VERSION] [--force]
nix run .#update-opencode -- [latest|VERSION] [--force]
```

Antigravity uses Google's official Linux release manifest and disables its
in-place self-updater because the Nix store is immutable. Its binary is managed
by Nix; run `agy` after activation to sign in.

Muse uses the stable channel and checksum manifest from Meta's official installer.
Its binary is managed by Nix; run `muse` after activation to sign in.

Apply the updated pins on Odin:

```bash
sudo nixos-rebuild switch --flake ~/dotfiles#odin
```

### Adding a Homebrew package

Add it to `darwin.nix` under `brews` (formulae) or `casks` (GUI apps), then rebuild:

```bash
# Edit darwin.nix, then:
host=jakob-temp-macbook-pro  # On the original Mac: jakobs-goated-inngest-macbook
sudo darwin-rebuild switch --flake "path:$HOME/dotfiles#$host"
```

`cleanup = "none"` preserves packages installed outside this configuration. Add
machine-specific packages in `hosts/darwin/` and shared Mac packages in `darwin.nix`.

## Rollback

```bash
# List previous generations
darwin-rebuild --list-generations

# Roll back to a specific generation
sudo darwin-rebuild switch --switch-generation <number>
```

## Structure

```
flake.nix    - Nix flake entry point (inputs + wiring)
darwin.nix   - nix-darwin config (Homebrew, system settings)
home.nix     - Home Manager config (zsh, aliases, plugins, packages, paths)
homes/       - Host-specific Home Manager configs
hosts/       - Host-specific system configs
modules/     - Shared Nix/Home Manager modules
.config/     - App configs (nvim, tmux, ghostty)
scripts/     - Utility scripts
.env         - Secrets (not in git)
```
