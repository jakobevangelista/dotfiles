# CLI session recovery and Odin-to-Muninn handoff

`odin-sessions` is installed on Odin and Muninn through Home Manager. It uses
Nix's Python, tmux, SSH, and Neovim. Home Manager installs the same package at
both `~/bin/odin-sessions` and `~/.local/bin/odin-sessions`, so PATH order cannot
select an older user launcher. Run `odin-sessions --version` to confirm
`odin-sessions 2.1 (side-chat snapshots)`. For a user-only installation, update
both launchers and preserve the private snapshots. An existing shell can cache
the system-profile command, and the previous system configuration can reapply
its old `~/bin` link at boot. Until the new system configuration is activated,
invoke `~/.local/bin/odin-sessions` explicitly for both snapshot and restore.

Code lives in the Nix store. Private snapshots stay under
`${XDG_DATA_HOME:-~/.local/share}/odin-session-rescue`, retaining the old default
location. `ODIN_SESSION_RESCUE_DIR` can select another private state directory.
Snapshots and transcripts must not be committed to dotfiles or the Nix store.

## Move the CLI workspace to Muninn

First ensure the updated configuration is installed on both machines and
Muninn is running. This tool does not start, restart, or reconfigure the VM.
The migration uses Odin's private SSH route to `jakob@10.88.0.10` and requires
its existing trusted host key. It does not depend on either tailnet.

1. Finish pending agent work and take a fresh snapshot **on Odin**:

   ```sh
   odin-sessions snapshot
   odin-sessions verify
   ```

2. Close the source Codex and Amp CLI sessions/server cleanly. Keep a plain
   shell for the transfer. Stop editing after the snapshot; it contains the
   editor buffers from that moment. The tool never kills source processes.

3. Transfer the snapshot **from Odin**:

   ```sh
   odin-sessions send muninn
   ```

   Send refuses while source Codex/Amp CLI processes are running. The
   destination receives into a private staging directory, checks hashes and
   backup integrity, then publishes the snapshot and `latest`. Existing
   snapshots are never overwritten; a failed transfer keeps the previous
   `latest`. No agents or tmux panes are started by the transfer.

4. Inspect and restore **inside Muninn**:

   ```sh
   odin-sessions restore --dry-run
   odin-sessions restore --handoff
   tmux attach
   ```

   `--handoff` confirms that the source CLI sessions are closed. It is needed
   when the snapshot comes from another host. Keep them closed on Odin after
   transfer: the script cannot prevent you from manually reopening a source
   conversation later. Existing destination tmux sessions are skipped.

For a layout rehearsal inside Muninn without starting agents:

```sh
odin-sessions restore --socket session-preview --shells-only
tmux -L session-preview attach
```

When finished with that rehearsal only:

```sh
tmux -L session-preview kill-server
```

Use `--snapshot PATH` with `verify`, `restore`, or `send` to select an older
snapshot explicitly. The latest snapshot may be stale until refreshed.

## What moves

- tmux sessions, window/pane layout, names, working directories, and selection.
- Codex CLI conversations by saved ID, preserving the existing restore flags.
- Codex side conversations as new saved forks containing their exported dialogue.
- Codex inside shell wrappers, including `support/window`, and session-specific
  tmux default commands such as the support case launcher.
- Identified Amp conversations and its no-TUI server.
- Neovim sessions and captured unsaved buffers, restored into memory.
- Ordinary shells in their saved directories.

Restore checks required directories, executables, Codex transcript presence,
and active destination agents before creating panes. Muninn's shared worktree
paths already match Odin's. Portable Codex rollouts are shared, while SQLite
databases stay private to each host. A fresh guest without the expected Codex
SQLite index can discover IDs from transcript metadata. Do not share live
SQLite databases or overwrite guest databases with the backup.

For Codex versions that use a shared daemon, restore starts/checks that daemon
before creating panes. A package-installation or daemon-start failure aborts
the restore with its error instead of leaving failed Codex launches in every
window. Each launch pins the checked Codex executable so an older tmux-server
PATH cannot select a different package. Explicit `--no-daemon` snapshots skip
the shared-server check.

After a partial restore, keep the original snapshot. Do not replace it with a
snapshot of failed shells. Finish active work and close the partial sessions
before retrying; restore deliberately skips sessions that already exist.
Use `--snapshot PATH` to select the original backup explicitly.

The script restores tmux workspace state, not running computations, pending
tool calls, SSH connections, or arbitrary unsent terminal input. Codex drafts
captured through Neovim are saved as files (see below). Unsupported programs
reopen as shells and are listed in the snapshot notes. Current supported
agent adapters are Codex and Amp. Terminal captures are saved as recovery
files, never replayed as shell input.

## Recover locally after a reboot

The original workflow still works:

```sh
odin-sessions snapshot
odin-sessions verify
# After the reboot:
odin-sessions restore
```

The same-boot agent-restore guard remains in place. A shells-only rehearsal
can run without a reboot. The tool preserves existing tmux sessions.

## Side conversations and drafts

The same `snapshot`, `verify`, and `restore` commands handle side chats; there
is no separate stitching step. Before snapshot, finish active turns, display
each side conversation in its pane, and leave the panes alone until capture
finishes. Run snapshot from a plain shell. Capture uses `/status`, `/export`,
and the side/parent toggle to verify the current IDs, including clients whose
startup command still refers to an older conversation. Side capture requires
Codex's shared local daemon; unknown versions or unsupported views fail closed.
Capture temporarily zooms each target pane so narrow or hidden panes cannot
clip status IDs and export commands. Small windows are temporarily enlarged.
The original selected pane, layout, zoom, dimensions and sizing policy are
restored even on failure. Side/parent switches wait for a stable composer.

Snapshot exports the complete Markdown transcript, backs up persistent Codex
histories, then creates a new parent fork using a separate Codex server with
copied data and no authentication. After that helper stops, it appends native
message and turn records to the new fork. Original conversations are never
edited. No model turn is started by this process. The snapshot manifest maps
the original pane, parent ID, side ID, export, and new saved fork ID.

All exported user/assistant text becomes conversation history for continuation
and native scrollback. Activity blocks become labelled historical text, never
live tool calls. If activity exceeds 64 KiB, it stays in scrollback and the
complete Markdown archive rather than being included in the next model prompt.
The imported notice gives Codex the archive path. This preserves what `/export`
contains, not the side chat's private runtime state, pending tools, or image
binaries that the Markdown export does not include. Existing Codex attachments
are backed up separately. Stitching uses Codex's internal paginated rollout
format, tested with 0.157.0 and 0.162.1; rerun the integration test after upgrades.

When the composer has unsent text and `EDITOR`/`VISUAL` selects Neovim, capture
uses Codex's external editor to save and temporarily clear the exact draft,
then puts it back before leaving the pane. Draft files and their restoration
status are recorded in `manifest.json` and `side-chats/capture.json`. After
reboot, retrieve drafts from those files; restore never submits them or types
them into the new composer. Unknown editors require saving the draft yourself
before snapshot. A failure retains the partial backup and leaves the previous
`latest` unchanged, so check that snapshot reports success before shutting down.

The final daemon audit rejects snapshots with user side chats that were not
exported. `verify` checks hashes, exact imported message text/roles, and parent
history dependencies. Restore installs missing histories and archives without
overwriting host SQLite databases or existing work, then opens side panes on
the saved fork IDs. Parent histories remain independently resumable. The
`support` session follows the same flow; its case notes remain in `~/support`.

Restored applications run as commands inside interactive shells. Quitting an
application, interrupting it with Ctrl+C, or a startup failure returns to that
shell instead of closing the pane or its window. Restore temporarily disables
window renumbering while placing saved indexes, then inherits the configured
policy again. Automatic window naming also follows the user's tmux settings.
Saved dimensions are used only to reconstruct pane layouts. Restore clears
the manual sizing override created by `resize-window`, so windows inherit the
configured `window-size` policy and resize when clients attach or change size.

Older restores replaced their pane's shell with the application. Updating the
tool does not change those already-running processes. They can be protected
without restarting applications using pane-local `remain-on-exit` and a
one-time `pane-died` hook that respawns a shell (without `-k`), then removes the
hook and restores the original exit setting. Scope such repairs to identified
restored panes; do not restart the session or replay old application commands.

## Build and validation

```sh
cd ~/dotfiles
nix build --no-link --no-update-lock-file "path:$PWD#odin-sessions"
nix flake check --no-build --no-update-lock-file "path:$PWD"
```

The package tests recovery compatibility, transcript-based discovery,
cross-host guards, transfer verification, overwrite refusal, and unsafe
archive rejection. Isolated tmux tests verify shell survival after Ctrl+C,
normal exits, and application failures, plus inherited window settings.
Side-chat tests check exact roles/text, draft safety, large activity logs,
parent dependency validation, and retaining `latest` on capture failure.

An opt-in integration test uses real Codex and tmux with a loopback model
endpoint and disposable homes, sockets, and snapshots. It captures a side chat
and multiline draft, stops the source processes, restores into a fresh home,
and verifies the next model request contains parent and side history. It does
not use account credentials or alter the live workspace:

```sh
ODIN_SESSIONS_TEST_CODEX="$(command -v codex)" \
  python3 -B -m unittest discover -s pkgs/odin-sessions -p test_codex_e2e.py
```

Real session handoff still requires source agents to be
closed and Muninn to be running with the new package installed.
