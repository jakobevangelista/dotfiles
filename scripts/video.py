#!/usr/bin/env python3
"""Keep working projects local and verify archives on Unraid."""

import argparse
import fcntl
import gzip
import hashlib
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path


PROJECTS = Path(os.environ.get("VIDEO_PROJECTS", "~/Documents/videos")).expanduser()
STATE = Path(os.environ.get("VIDEO_STATE", "~/.local/state/video")).expanduser()
HOST = os.environ.get("VIDEO_NAS_HOST", "root@100.70.175.59")
NAS = os.environ.get("VIDEO_NAS_ROOT", "/mnt/user/Media").rstrip("/")
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes"]
MANIFEST = ".video-sha256"
TRASH = {
    ".DS_Store", ".fseventsd", ".Spotlight-V100", ".TemporaryItems", ".Trash",
    ".Trashes", ".rsync-partial", MANIFEST,
}
CACHES = {
    "Adobe Premiere Pro Audio Previews", "Adobe Premiere Pro Video Previews",
    "Media Cache", "Media Cache Files", "Peak Files",
}
PROJECT_NAME = r"\d{4}-\d{2}-\d{2}_[a-zA-Z0-9_-]+"
REVISION = r"\d{4}-\d{2}-\d{2}_\d{6}(?:\d{6})?_[a-f0-9]{12}"
MEDIA_EXTENSIONS = {".mp4", ".mov", ".mxf", ".mts", ".wav", ".arw", ".jpg", ".hif", ".png", ".dng"}
LEGACY_MEDIA = tuple(
    f"plusEvMediaBackup/{name}"
    for name in ("CameraBackup", "FullProjectBackups", "projects", "shorts", "youtube")
)


def run(args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def remote(command, **kwargs):
    return run([*SSH, "--", HOST, command], **kwargs)


def quote(path):
    return shlex.quote(str(path))


def rsync(source, destination, skip=TRASH, extra=()):
    excludes = [f"--exclude={name}" for name in sorted(skip)]
    run([
        "rsync", "-rlt", "--partial-dir=.rsync-partial", "--stats",
        "-e", shlex.join(SSH), "--exclude=._*", *excludes, *extra,
        "--", str(source), str(destination),
    ])


def contents(root, skip=TRASH):
    def failed(error):
        raise error

    for folder, dirs, names in os.walk(root, onerror=failed):
        dirs[:] = sorted(name for name in dirs if name not in skip and not name.startswith("._"))
        for name in dirs:
            if (Path(folder) / name).is_symlink():
                raise ValueError(f"Symbolic link must be copied into the project first: {Path(folder) / name}")
        for name in sorted(names):
            if name in skip or name.startswith("._"):
                continue
            path = Path(folder) / name
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"Expected a regular file: {path}")
            yield path


def checksum(path):
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
        after = os.fstat(stream.fileno())
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError(f"File changed while reading: {path}")
    return digest.hexdigest()


def file_checksums(root, skip):
    checksums = {path.relative_to(root): checksum(path) for path in sorted(contents(root, skip))}
    if not checksums:
        raise ValueError(f"No files to back up in {root}")
    return checksums


def format_manifest(checksums):
    rows = []
    for path, digest in sorted(checksums.items()):
        name = "./" + path.as_posix()
        escaped = name.replace("\\", "\\\\").replace("\n", "\\n")
        prefix = "\\" if escaped != name else ""
        rows.append(f"{prefix}{digest}  {escaped}\n")
    return "".join(rows).encode()


def manifest(root, skip=TRASH):
    return format_manifest(file_checksums(root, skip))


def nas_media_by_size(roots, sizes):
    locations = " ".join(quote(folder) for folder in roots)
    listing = remote(
        rf"""set -e
        disks=$(findmnt -rn -t xfs -o TARGET | sed -n '/^\/mnt\/disk[0-9][0-9]*$/p')
        for folder in {locations}; do
            for disk in $disks; do
                root="$disk/$folder"
                if test -d "$root"; then
                    find "$root" -xdev \( -name '*.partial' -o -name .rsync-partial \) -prune -o \
                        -type f -printf '%s\t%p\0'
                fi
            done
        done
        """,
        capture_output=True,
    ).stdout
    candidates = defaultdict(list)
    for row in listing.split(b"\0"):
        if row:
            length, _, path = row.partition(b"\t")
            size = int(length)
            if size in sizes:
                candidates[size].append(Path(os.fsdecode(path)))
    return candidates


def clone_on_array(candidate, pending_file, digest, mtime_ns):
    # Use physical paths for both ends of FICLONE. The user share exposes
    # the completed files even when matches come from different array disks.
    disk = Path(*candidate.parts[:3])
    physical_file = disk / pending_file.relative_to("/mnt/user")
    seconds, nanos = divmod(abs(mtime_ns), 1_000_000_000)
    timestamp = f"@{'-' if mtime_ns < 0 else ''}{seconds}.{nanos:09d}"
    command = f"""set -eu
    test ! -e {quote(pending_file)} || exit 3
    actual=$(sha256sum < {quote(candidate)}) || exit 3
    test "${{actual%% *}}" = {quote(digest)} || exit 3
    mkdir -p -- {quote(physical_file.parent)} || exit 3
    temp=$(mktemp -- {quote(physical_file.parent / '.video-reflink.XXXXXXXX')}) || exit 3
    trap 'if test -e "$temp"; then unlink -- "$temp"; fi' EXIT
    cp --reflink=always -- {quote(candidate)} "$temp" 2>/dev/null || exit 3
    touch -m -d {quote(timestamp)} -- "$temp"
    mv -nT -- "$temp" {quote(physical_file)}
    test ! -e "$temp" || exit 3
    if ! test -f {quote(pending_file)}; then
        unlink -- {quote(physical_file)}
        exit 3
    fi
    """
    result = subprocess.run([*SSH, "--", HOST, command], check=False)
    if result.returncode == 3:
        return False
    result.check_returncode()
    return True


def seed_archive(project, pending, checksums):
    share_root = Path(NAS)
    if not share_root.is_relative_to("/mnt/user") or share_root == Path("/mnt/user"):
        return
    share = share_root.relative_to("/mnt/user")
    remaining = {
        path: (project / path).stat()
        for path in checksums
        if path.suffix.lower() in MEDIA_EXTENSIONS
    }
    for roots in ((share / "CardImports", share / "Projects"), LEGACY_MEDIA):
        if not remaining:
            break
        candidates = nas_media_by_size(roots, {info.st_size for info in remaining.values()})
        unmatched = {}
        for path, info in remaining.items():
            for candidate in candidates[info.st_size]:
                if clone_on_array(candidate, Path(pending) / path, checksums[path], info.st_mtime_ns):
                    print(f"Reflinked {path} from {candidate}", flush=True)
                    break
            else:
                unmatched[path] = info
        remaining = unmatched


def archive_key(sums):
    return hashlib.sha256(sums).hexdigest()[:12]


@contextmanager
def operation_lock(name):
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / f"{name}.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(f"Another operation is already running for {name}.") from None
        yield


def publish(source, target, sums, skip=TRASH, project_checksums=None):
    pending = f"{target}.partial"
    endpoint = f"{HOST}:{pending}/"
    check = "sha256sum --check --quiet -"
    found = remote(f"if test -d {quote(target)}; then printf yes; fi", capture_output=True)
    if found.stdout == b"yes":
        remote(f"cd {quote(target)} && {check}", input=sums)
        print(f"Verified existing NAS copy {target}", flush=True)
        return
    remote(f"test -d {quote(NAS)} && mkdir -p -- {quote(pending)}")
    if project_checksums:
        seed_archive(source, pending, project_checksums)
    print(f"Sending files to {target}", flush=True)
    rsync(f"{source}/", endpoint, skip, extra=("--delete",))
    expected_files = sums.count(b"\n")
    finalize = (
        f"set -eu; cd {quote(pending)}; cat > {MANIFEST}; "
        f"test \"$(find . -type f ! -path './{MANIFEST}' -printf x | wc -c)\" -eq {expected_files} || exit 42; "
        f"sha256sum --check --quiet {MANIFEST} || exit 42; "
        f"mv -nT -- {quote(pending)} {quote(target)}; test ! -e {quote(pending)}"
    )
    verified = subprocess.run(
        [*SSH, "--", HOST, finalize], input=sums,
    )
    if verified.returncode == 42:
        print("Retrying transfer with a checksum comparison.", flush=True)
        rsync(f"{source}/", endpoint, skip, extra=("--delete", "--checksum"))
        remote(finalize, input=sums)
    else:
        verified.check_returncode()
    print(f"Verified NAS copy {target}", flush=True)


def card_details(request):
    if request:
        card = Path(request).expanduser().resolve()
    else:
        candidates = [
            path for path in Path("/Volumes").iterdir()
            if not path.is_symlink() and path.is_mount()
            and ((path / "DCIM").is_dir() or (path / "PRIVATE").is_dir())
        ]
        if len(candidates) != 1:
            raise ValueError("Pass --card /Volumes/<card> to choose the camera card.")
        card = candidates[0]
    details = plistlib.loads(run(["diskutil", "info", "-plist", str(card)], capture_output=True).stdout)
    volume_id = details.get("VolumeUUID", "")
    if card.parent != Path("/Volumes") or details.get("MountPoint") != str(card) or not re.fullmatch(r"[0-9a-fA-F-]{36}", volume_id):
        raise ValueError(f"Expected a mounted camera volume in /Volumes: {card}")
    return card, volume_id


def identify_camera(card, requested):
    camera = requested
    if not camera:
        if (card / "PRIVATE" / "M4ROOT").is_dir():
            camera = "sony"
        elif any(path.is_dir() for path in (card / "DCIM").glob("*GOPRO")):
            camera = "gopro"
        else:
            camera = "camera"
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", camera):
        raise ValueError("Camera names can contain letters, digits, underscores, and hyphens.")
    return camera


def backup_card(card, volume_id, camera):
    print(f"Reading checksums from {card} ({volume_id})", flush=True)
    confirm_card(card, volume_id)
    sums = manifest(card)
    confirm_card(card, volume_id)
    media = [path for path in contents(card) if path.suffix.lower() in MEDIA_EXTENSIONS]
    newest = max((path.stat().st_mtime for path in media), default=None)
    shoot_day = datetime.fromtimestamp(newest).date() if newest else date.today()
    label = f"{shoot_day}_{camera}_{volume_id[:8].lower()}_{archive_key(sums)}"
    copies = STATE / "card-copies"
    local = copies / label
    if not local.exists():
        scratch = copies / volume_id
        scratch.mkdir(parents=True, exist_ok=True)
        rsync(f"{card}/", f"{scratch}/", extra=("--delete",))
        if manifest(scratch) != sums:
            confirm_card(card, volume_id)
            rsync(f"{card}/", f"{scratch}/", extra=("--checksum", "--delete"))
            if manifest(scratch) != sums:
                raise ValueError("Card and local copy differ. Keep the card inserted and rerun.")
        scratch.rename(local)
        (local / MANIFEST).write_bytes(sums)
    elif manifest(local) != sums:
        raise ValueError(f"Local copy differs from the card: {local}")
    print(f"Verified Mac copy {local}", flush=True)
    publish(local, f"{NAS}/CardImports/{label}", sums)


def confirm_card(card, volume_id):
    if card_details(card)[1] != volume_id:
        raise ValueError(f"The card at {card} changed during import.")


def project_name(value, create=False):
    if re.fullmatch(PROJECT_NAME, value):
        return value
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", value):
        raise ValueError("Use the project name or a slug with letters, digits, underscores, and hyphens.")
    matches = [
        path.name for path in PROJECTS.glob(f"*_{value}")
        if path.is_dir() and re.fullmatch(PROJECT_NAME, path.name) and path.name[11:] == value
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ValueError(f"Use the full dated project name. Matches: {', '.join(sorted(matches))}")
    if create:
        return f"{date.today()}_{value}"
    raise ValueError("Use the full dated project name.")


def choose_clips(card, selectors):
    choices = {
        path.relative_to(card).as_posix(): path for path in contents(card)
        if path.suffix.lower() in MEDIA_EXTENSIONS
        and not {"SUB", "THMBNL"}.intersection(path.relative_to(card).parts)
    }
    if not selectors:
        if not sys.stdin.isatty():
            raise ValueError("Select clips with --clip <filename> or --all-clips.")
        numbered = sorted(choices)
        for number, name in enumerate(numbered, start=1):
            print(f"{number:>3}  {name}")
        try:
            numbers = [int(token) for token in input("Clip numbers (space separated): ").split()]
            if not numbers or any(number < 1 or number > len(numbered) for number in numbers):
                raise ValueError
            selectors = [numbered[number - 1] for number in numbers]
        except ValueError:
            raise ValueError("Select one or more clip numbers from the list.") from None
    if selectors == ["*"]:
        if not choices:
            raise ValueError("No camera clips found.")
        return list(choices.values())
    selected = []
    for selector in selectors:
        matches = [
            path for name, path in choices.items()
            if selector.casefold() in (name.casefold(), path.name.casefold())
        ]
        if len(matches) != 1:
            raise ValueError(f"Clip must match a unique filename or relative path: {selector}")
        selected.append(matches[0])
    return list(dict.fromkeys(selected))


def add_clips(card, volume_id, camera, name, selectors):
    selected = choose_clips(card, selectors)
    project = PROJECTS / project_name(name, create=True)
    for folder in ("footage", "project-files", "exports", "thumbnails"):
        (project / folder).mkdir(parents=True, exist_ok=True)
    for clip in selected:
        dest = project / "footage" / f"{camera}_{volume_id[:8].lower()}" / clip.relative_to(card)
        digest = checksum(clip)
        if dest.exists() and checksum(dest) != digest:
            dest = dest.with_name(f"{dest.stem}_{digest[:12]}{dest.suffix}")
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            temp = dest.parent / ".rsync-partial" / dest.name
            temp.parent.mkdir(exist_ok=True)
            shutil.copy2(clip, temp)
            if checksum(temp) != digest:
                raise ValueError(f"Local copy differs from card: {clip}")
            temp.rename(dest)
        elif checksum(dest) != digest:
            raise ValueError(f"Existing media differs: {dest}")
        print(f"Ready to edit {dest}", flush=True)


def check_premiere_media(project):
    unresolved = set()
    for path in project.rglob("*.prproj"):
        if "Adobe Premiere Pro Auto-Save" in path.parts:
            continue
        raw = path.read_bytes()
        if raw.startswith(b"\x1f\x8b"):
            raw = gzip.decompress(raw)
        for media in ET.fromstring(raw).iter("Media"):
            absolute = media.findtext("ActualMediaFilePath") or media.findtext("FilePath")
            if not absolute or not Path(absolute).is_absolute():
                continue
            relative = media.findtext("RelativePath")
            local = (path.parent / relative).resolve() if relative else Path(absolute).resolve()
            if not local.is_file() or project not in local.parents:
                unresolved.add(absolute)
    if unresolved:
        listing = "\n".join(sorted(unresolved))
        raise ValueError(f"Bring these Premiere media files into the project and relink before archiving:\n{listing}")


def archive_project(name, new_revision=False):
    project = (PROJECTS / project_name(name)).resolve(strict=True)
    check_premiere_media(project)
    skip = TRASH | CACHES
    print(f"Reading checksums from {project}", flush=True)
    checksums = file_checksums(project, skip)
    sums = format_manifest(checksums)
    folder = f"{NAS}/Projects/{project.name[:4]}/{project.name}"
    key = archive_key(sums)
    completed = set(revisions(folder)) if new_revision else set()
    existing = [
        revision for revision in revisions(folder, include_partials=True)
        if revision.endswith(f"_{key}") and revision not in completed
    ]
    revision = existing[-1] if existing else f"{datetime.now():%Y-%m-%d_%H%M%S%f}_{key}"
    publish(project, f"{folder}/{revision}", sums, skip, checksums)


def revisions(folder, include_partials=False):
    result = remote(
        f"if test -d {quote(folder)}; then cd {quote(folder)} && printf '%s\\n' */; fi",
        capture_output=True, text=True,
    )
    names = result.stdout.splitlines()
    if include_partials:
        names = [name[:-len(".partial/")] + "/" if name.endswith(".partial/") else name for name in names]
    valid = [line.rstrip("/") for line in names if re.fullmatch(REVISION + "/", line)]
    return sorted(valid, key=lambda name: name[:11] + name.split("_")[1].ljust(12, "0"))


def restore_project(name, destination, revision):
    name = project_name(name)
    folder = f"{NAS}/Projects/{name[:4]}/{name}"
    choices = revisions(folder)
    if not choices:
        raise ValueError("There are no verified archive revisions for this project.")
    revision = revision or choices[-1]
    if revision not in choices:
        raise ValueError(f"Archive revision not found. Available: {', '.join(choices)}")
    source = f"{folder}/{revision}"
    destination = Path(destination).expanduser().absolute() if destination else PROJECTS / name
    if destination.exists():
        raise ValueError(f"Choose an empty restore destination using --dest: {destination}")
    scratch = destination.with_name(f"{destination.name}.{revision}.partial")
    scratch.mkdir(parents=True, exist_ok=True)
    sums = remote(f"cat -- {quote(f'{source}/{MANIFEST}')}", capture_output=True).stdout
    rsync(f"{HOST}:{source}/", f"{scratch}/", extra=("--checksum",))
    if manifest(scratch) != sums:
        raise ValueError(f"Restored files failed verification: {scratch}")
    check_premiere_media(scratch.resolve())
    scratch.rename(destination)
    print(f"Verified restored project {destination}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    card = commands.add_parser("card", help="Back up the card without changing a project")
    ingest = commands.add_parser("ingest", help="Add selected media and back up the card")
    for command in (card, ingest):
        command.add_argument("--card", metavar="/Volumes/NAME", help="Choose a mounted camera card")
        command.add_argument("--camera", help="Override the camera name")
    ingest.add_argument("project")
    selection = ingest.add_mutually_exclusive_group()
    selection.add_argument("--clip", action="append", help="Repeat to add more clips")
    selection.add_argument("--all-clips", action="store_true", help="Add every recognized media file")
    archive = commands.add_parser("archive", help="Save a verified revision on Unraid")
    archive.add_argument("project")
    archive.add_argument("--new-revision", action="store_true", help="Create a revision even if the project is unchanged")
    restore = commands.add_parser("restore", help="Restore a verified revision to a new local folder")
    restore.add_argument("project")
    restore.add_argument("--dest", help="Restore to a new folder")
    restore.add_argument("--revision")
    args = parser.parse_args()
    if args.action in {"card", "ingest"}:
        card, volume_id = card_details(args.card)
        camera = identify_camera(card, args.camera)
        with operation_lock(volume_id):
            if args.action == "ingest":
                name = project_name(args.project, create=True)
                with operation_lock(name):
                    add_clips(card, volume_id, camera, name, ["*"] if args.all_clips else args.clip)
            backup_card(card, volume_id, camera)
    else:
        name = project_name(args.project)
        with operation_lock(name):
            if args.action == "archive":
                archive_project(name, args.new_revision)
            else:
                restore_project(name, args.dest, args.revision)


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.CalledProcessError, ValueError, ET.ParseError) as error:
        sys.exit(f"video: {error}")
