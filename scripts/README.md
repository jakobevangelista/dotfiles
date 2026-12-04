# Scripts

## Video projects and camera cards

1. **Ingest.** Insert a card and run `video ingest <project-slug>`. Pick the
   clips you need. The command creates the project under `~/Documents/videos`
   or adds clips to the existing project. Run the same command after each shoot
   to add footage from another card or date. Use the full dated folder name
   when more than one project has the same slug.
2. **Edit.** Open or save the Premiere project in its `project-files/` folder
   and import from its local `footage/` folder. Keep other media used in the
   edit inside the project too. For an existing edit, copy and relink anything
   that still points to a card, Desktop, Downloads, or another folder.
3. **Archive.** Save the project in Premiere, then run `video archive <project>`.
   This saves a complete revision on Unraid with the project file, autosaves,
   media, assets, and exports. Known previews and caches are skipped.
4. **Restore.** Run `video restore <dated-project> --dest <new-folder>` and open
   the restored Premiere project. It defaults to the latest revision, or you
   can give it `--revision <revision>` to restore a specific one. The restore
   checks every file against the archive's SHA-256 manifest.

```sh
video ingest scale_cfp
video ingest scale_cfp --clip C0647.MP4 --clip C0649.MP4
video card --card /Volumes/Untitled
video archive scale_cfp
video restore 2026-11-28_scale_cfp --dest ~/Documents/restored-scale-cfp
```

Each ingest also backs up the **whole card**, including originals, photos, and
camera sidecars, while the project gets only the clips you selected. Use
`video card` when you just want a copy of the card. Keep the card inserted until
the Mac copy is verified. Wait for both the Mac and Unraid verification
messages before formatting it. If a transfer is interrupted, rerun the command
with the same card to resume it. Use `--card /Volumes/<name>` when more than one
card is mounted.

### Where files live

| Location | Contents |
| --- | --- |
| `~/Documents/videos/<dated-project>/` | Working project on the Mac |
| `~/.local/state/video/card-copies/` | Verified local card copies |
| `/mnt/user/Media/CardImports/` | Verified full-card imports on Unraid |
| `/mnt/user/Media/Projects/<year>/<dated-project>/` | Complete project revisions on Unraid |
| `/mnt/user/Media/Recovery/Mac/` | One-time recovery snapshot of the November 2026 Mac projects and loose dependencies |

The archive looks for SHA-256 matches in card imports, existing project
revisions, and the legacy media archive. It uses XFS reflinks on the matching
file's array disk and uploads files that still need to be copied. Every revision
can be restored as a complete project. Use `video archive <project>
--new-revision` to archive it again when the contents are identical.

Home Manager installs `video` to `~/bin`. From a checkout, you can also run
`~/dotfiles/scripts/video.py` directly. The command uses Python 3, rsync, and SSH
to Unraid over Tailscale. `VIDEO_NAS_HOST`, `VIDEO_NAS_ROOT`,
`VIDEO_PROJECTS`, and `VIDEO_STATE` override the defaults.

## Historical backups

The old `plusEvMediaBackup` share contains dated originals under
`CameraBackup/`, full snapshots under `FullProjectBackups/`, and older projects
under `projects/`, `shorts/`, and `youtube/`. Copy a complete historical project
to the Mac before opening it. For a project with `media-manifest.tsv`, mount
`plusEvMediaBackup` and use the legacy restore script to put the matching
`CameraBackup` clips back into its local `footage/` folder.

```sh
~/dotfiles/scripts/restore_project_media.sh --dry-run ~/Documents/videos/2026-04-26_first_short
~/dotfiles/scripts/restore_project_media.sh ~/Documents/videos/2026-04-26_first_short
```

The older backup and one-off migration scripts remain in this directory for
reference. The normal workflow for new material is `video`.
