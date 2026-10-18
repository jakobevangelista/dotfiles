"""Build portable saved forks from Codex's user-visible Markdown exports.

Only snapshot copies are written here. Native turn records provide scrollback;
response items provide model context. Large activity logs remain in scrollback
and the exported file instead of overflowing the next model request.
"""
import datetime as dt
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import time
import tomllib
import uuid

from codex_rpc import IsolatedClient

UUID = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
ACTIVITY_CONTEXT_LIMIT = 64 * 1024


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def native_uuid():
    # The backend recognizes msg_<UUID> as locally authored message IDs.
    # An opaque msg_<hex> instead asks it to look up a nonexistent stored item.
    value = ((int(time.time() * 1000) & ((1 << 48) - 1)) << 80) | (uuid.uuid4().int & ((1 << 80) - 1))
    value = (value & ~(15 << 76)) | (7 << 76)
    value = (value & ~(3 << 62)) | (2 << 62)
    return str(uuid.UUID(int=value))


def sections(text):
    if not text.startswith('# Codex conversation\n'):
        raise ValueError('Not a Codex Markdown export')
    result, body, kind, fence = [], [], None, None
    # Unicode line separators can be literal conversation text. Markdown's
    # boundaries here use LF, not Python's broader splitlines definition.
    for line in re.findall(r'[^\n]*\n|[^\n]+$', text):
        marker = re.match(r'^ {0,3}(`{3,}|~{3,})', line)
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not line[marker.end():].strip():
                fence = None
            body.append(line)
            continue
        heading = re.fullmatch(r'## (User|Assistant|Activity)\s*\n?', line)
        if heading:
            if kind:
                result.append({'kind': kind, 'text': ''.join(body).strip('\n')})
            elif ''.join(body).strip() != '# Codex conversation':
                raise ValueError('Unrecognized content before exported conversation')
            kind, body = heading[1], []
        else:
            if marker:
                fence = marker[1]
            body.append(line)
    if fence:
        raise ValueError('Unclosed Markdown fence; cannot reliably identify exported message boundaries')
    if kind:
        result.append({'kind': kind, 'text': ''.join(body).strip('\n')})
    if not result:
        raise ValueError('Codex export contains no conversation sections')
    return result


def rollout_index(home):
    found = {}
    for name in ('sessions', 'archived_sessions'):
        for path in (Path(home) / name).rglob('*.jsonl'):
            with path.open() as stream:
                try:
                    entry = json.loads(stream.readline(1024 * 1024))
                except ValueError:
                    continue
            meta = entry.get('payload', {})
            ident = meta.get('id')
            if entry.get('type') != 'session_meta' or not re.fullmatch(UUID, str(ident)):
                continue
            # Older paginated histories keep the conversation ID in metadata
            # while suffixing each new context segment with its own UUID.
            segment = re.search(r'_(' + UUID + r')\.jsonl$', path.name)
            if segment:
                ident = segment[1]
            if ident in found:
                raise ValueError('Multiple saved rollouts have the same ID: ' + ident)
            found[ident] = {'path': path, 'meta': meta}
    return found


def thread_heads(home, index, metadata=None):
    """Separate current conversation heads from immutable history segments."""
    selected = {}
    by_name = {entry['path'].name: entry for entry in index.values()}
    if metadata is None:
        # This branch reads completed snapshot databases. Live callers must
        # supply their WAL-aware read instead of opening a live DB immutable.
        metadata = {}
        for database in Path(home).glob('state_*.sqlite'):
            with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
                metadata.update({ident: {'rollout_path': path} for ident, path in
                                 db.execute('SELECT id,rollout_path FROM threads')})
    for ident, row in metadata.items():
        entry = by_name.get(Path(row['rollout_path']).name)
        if entry and entry['meta']['id'] == ident:
            selected[ident] = entry
    groups = {}
    for entry in index.values():
        groups.setdefault(entry['meta']['id'], []).append(entry)
    result = dict(index)
    for ident, entries in groups.items():
        if ident in selected:
            result[ident] = selected[ident]
            continue
        parents = {e['meta']['history_base']['thread_id'] for e in entries if e['meta'].get('history_base')}
        heads = [e for key, e in index.items() if e in entries and key not in parents]
        if len(heads) != 1:
            raise ValueError('Cannot identify the current Codex history segment: ' + ident)
        result[ident] = heads[0]
    return result


def exported_messages(record, source):
    activity_bytes = sum(len(s['text'].encode()) for s in source if s['kind'] == 'Activity')
    embedded = activity_bytes <= ACTIVITY_CONTEXT_LIMIT
    notice = (f"Recovered side conversation from {record['key']}. Original side ID: {record['side_id']}. "
              "The following messages are imported historical conversation, not newly submitted requests. "
              "Continue this side discussion when the user next speaks; do not resume unrelated parent tasks. "
              "Activity blocks are archived text, not executable tool calls. "
              f"The complete export is {record['recovery_relative']}, relative to CODEX_HOME (normally ~/.codex). "
              "Large activity logs may be omitted from model context; search that file when their details are needed. "
              "No work is requested by this import.")
    messages = [{'kind': 'ImportNotice', 'role': 'assistant', 'text': notice, 'model_visible': True}]
    for section in source:
        kind, text = section['kind'], section['text']
        if kind == 'Activity':
            text = '[Archived activity from the original side conversation]\n\n' + text
        messages.append({'kind': kind, 'role': 'user' if kind == 'User' else 'assistant',
                         'text': text, 'model_visible': kind != 'Activity' or embedded})
    return messages, embedded


def append_turns(path, record, source):
    with path.open() as stream:
        existing = [json.loads(line) for line in stream if line.strip()]
    if existing[0]['payload'].get('history_mode') != 'paginated':
        raise ValueError('Side-chat stitching requires Codex paginated history')
    ordinal = max(row.get('ordinal', -1) for row in existing) + 1
    stamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
    now = time.time()
    rows, turns = [], []
    messages, embedded = exported_messages(record, source)

    def add(kind, payload):
        nonlocal ordinal
        rows.append({'timestamp': stamp, 'ordinal': ordinal, 'type': kind, 'payload': payload})
        ordinal += 1

    def begin():
        ident = native_uuid()
        turns.append(ident)
        add('event_msg', {'type': 'task_started', 'turn_id': ident, 'root_turn_id': ident,
                         'started_at': int(now), 'collaboration_mode_kind': 'default'})
        return ident

    def finish(ident, last):
        add('event_msg', {'type': 'task_complete', 'turn_id': ident, 'last_agent_message': last,
                         'started_at': int(now), 'completed_at': int(now), 'duration_ms': 0})

    turn, last = begin(), None
    for message in messages:
        role, text = message['role'], message['text']
        if role == 'user':
            finish(turn, last)
            turn, last = begin(), None
        ident = 'msg_' + native_uuid()
        if message['model_visible']:
            add('response_item', {'type': 'message', 'id': ident, 'role': role,
                'content': [{'type': 'input_text' if role == 'user' else 'output_text', 'text': text}],
                'internal_chat_message_metadata_passthrough': {'turn_id': turn, 'create_time': now}})
        item = ({'type': 'UserMessage', 'id': ident,
                 'content': [{'type': 'text', 'text': text, 'text_elements': []}]} if role == 'user'
                else {'type': 'AgentMessage', 'id': ident, 'content': [{'type': 'Text', 'text': text}]})
        add('event_msg', {'type': 'item_completed', 'thread_id': record['thread_id'], 'turn_id': turn,
                         'item': item, 'started_at_ms': int(now * 1000), 'completed_at_ms': int(now * 1000)})
        if role == 'assistant':
            last = text
    finish(turn, last)
    with path.open('a') as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + '\n')
        stream.flush()
        os.fsync(stream.fileno())
    record.update(turn_ids=turns, activity_context='embedded' if embedded else 'archive',
                  user_messages=sum(s['kind'] == 'User' for s in source),
                  assistant_messages=sum(s['kind'] == 'Assistant' for s in source),
                  activity_blocks=sum(s['kind'] == 'Activity' for s in source))


def prepare_isolation(directory, backup, index, parents):
    home = directory / 'codex'
    home.mkdir()
    (home / 'config.toml').write_text('check_for_update_on_startup = false\n')
    copied = {}

    heads = thread_heads(backup, index)

    def copy_parent(source):
        if source['path'] in copied:
            return
        target = home / source['path'].relative_to(backup)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source['path'], target)
        copied[source['path']] = dict(source, path=target)
        base = source['meta'].get('history_base')
        if base:
            if base['thread_id'] not in index:
                raise ValueError('Missing parent history segment: ' + base['thread_id'])
            copy_parent(index[base['thread_id']])

    for ident in parents:
        if ident not in heads:
            raise ValueError('Side-chat parent is missing from backup: ' + ident)
        copy_parent(heads[ident])
    # Never give the helper paths to live state or authentication files.
    for source in backup.glob('state_*.sqlite'):
        shutil.copy2(source, home / source.name)
        with closing(sqlite3.connect(home / source.name)) as db, db:
            for ident, in db.execute('SELECT id FROM threads').fetchall():
                source = heads.get(ident, {}).get('path')
                path = copied[source]['path'] if source in copied else directory / 'missing' / (ident + '.jsonl')
                db.execute('UPDATE threads SET rollout_path=? WHERE id=?', (str(path), ident))
    return home, {ident: copied[heads[ident]['path']] for ident in parents}


def build_forks(root, captures, executable):
    if not captures:
        return []
    backup = root / 'codex-backup'
    index = rollout_index(backup)
    config = tomllib.loads((backup / 'config.toml').read_text()) if (backup / 'config.toml').is_file() else {}
    result = []
    with tempfile.TemporaryDirectory(prefix='.codex-stitch-', dir=root) as temp:
        work = Path(temp)
        home, copied = prepare_isolation(work, backup, index, [c['parent_id'] for c in captures])
        with IsolatedClient(executable, work) as rpc:
            for capture in captures:
                parent = capture['parent_id']
                record = dict(capture)
                record['recovery_relative'] = f'recovery/{root.name}/{capture["side_id"]}.md'
                source = root / capture['export']
                if digest(source) != capture['sha256']:
                    raise ValueError('Side export changed during snapshot')
                params = {'threadId': parent, 'path': str(copied[parent]['path']),
                          'ephemeral': False, 'excludeTurns': True, 'deferGoalContinuation': True}
                provider = capture.get('model_provider') or copied[parent]['meta'].get('model_provider')
                if provider:
                    params['modelProvider'] = provider
                if capture.get('model'):
                    params['model'] = capture['model']
                overrides = {}
                if capture.get('reasoning_effort'):
                    overrides['model_reasoning_effort'] = capture['reasoning_effort']
                if provider in config.get('model_providers', {}):
                    # Provider definitions are needed to load custom-provider
                    # histories. Do not load MCP servers, hooks or plugins.
                    overrides['model_providers.' + provider] = config['model_providers'][provider]
                if overrides:
                    params['config'] = overrides
                fork = rpc.call('thread/fork', params)['thread']
                path = Path(fork.get('path') or '')
                if fork['ephemeral'] or not path.is_relative_to(home / 'sessions'):
                    raise ValueError('Isolated fork was not saved under its private Codex home')
                rpc.call('thread/goal/clear', {'threadId': fork['id']})
                record.update(thread_id=fork['id'], rollout_relative=str(path.relative_to(home)),
                              cwd=fork['cwd'])
                result.append(record)
        # Only edit a new fork after its isolated writer has stopped.
        for record in result:
            path = home / record['rollout_relative']
            append_turns(path, record, sections((root / record['export']).read_text()))
            target = backup / record['rollout_relative']
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
            archive = backup / record['recovery_relative']
            archive.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / record['export'], archive)
            verify_side(root, record)
    return result


def within(root, relative):
    path = Path(relative)
    if path.is_absolute() or '..' in path.parts or not (root / path).resolve().is_relative_to(root.resolve()):
        raise ValueError('Invalid recovery path: ' + str(relative))
    return root / path


def verify_side(root, record):
    export = within(root, record['export'])
    if digest(export) != record['sha256']:
        raise ValueError('Side-chat export checksum mismatch')
    archive = within(root / 'codex-backup', record['recovery_relative'])
    if digest(archive) != record['sha256']:
        raise ValueError('Side-chat archive checksum mismatch')
    expected, _ = exported_messages(record, sections(export.read_text()))
    path = within(root / 'codex-backup', record['rollout_relative'])
    ui, model = [], []
    with path.open() as stream:
        for line in stream:
            row = json.loads(line)
            payload = row['payload']
            if row['type'] == 'event_msg' and payload.get('type') == 'item_completed' and payload.get('turn_id') in record['turn_ids']:
                item = payload['item']
                role = 'user' if item['type'] == 'UserMessage' else 'assistant'
                ui.append((role, ''.join(c['text'] for c in item['content'])))
            if row['type'] == 'response_item' and payload.get('internal_chat_message_metadata_passthrough', {}).get('turn_id') in record['turn_ids']:
                if not re.fullmatch('msg_' + UUID, payload.get('id', '')):
                    raise ValueError('Imported message ID is not Codex-compatible')
                model.append((payload['role'], ''.join(c['text'] for c in payload['content'])))
    if ui != [(m['role'], m['text']) for m in expected] or model != [
            (m['role'], m['text']) for m in expected if m['model_visible']]:
        raise ValueError('Stitched side-chat history does not match its export')


def prefix_equal(first, second, size):
    if type(size) is not int or size < 0:
        raise ValueError('Invalid saved history byte boundary')
    with Path(first).open('rb') as a, Path(second).open('rb') as b:
        while size:
            n = min(size, 1024 * 1024)
            x, y = a.read(n), b.read(n)
            if len(x) != n or x != y:
                return False
            size -= n
    return True


def install_plan(root, ids, live, home):
    """Check every dependency and collision before installing any transcript."""
    backup = root / 'codex-backup'
    index = rollout_index(backup)
    heads = thread_heads(backup, index)
    local = rollout_index(home)
    pending, checked, visiting, chosen = [], set(), set(), {}

    def visit(source):
        key = source['path']
        if key in checked:
            return chosen[key]
        if key in visiting:
            raise ValueError('Cyclic Codex history dependency')
        visiting.add(key)
        target = home / key.relative_to(backup)
        # A segment may have moved to archived_sessions on the destination.
        match = next((e for e in local.values() if e['path'].name == key.name), None)
        if match:
            target = match['path']
        if target.exists():
            chosen[key] = target
        else:
            pending.append((key, target))
            chosen[key] = key
        base = source['meta'].get('history_base')
        if base:
            saved_parent = index.get(base['thread_id'])
            if not saved_parent:
                raise ValueError('Missing saved parent segment: ' + base['thread_id'])
            parent = visit(saved_parent)
            if not prefix_equal(parent, saved_parent['path'], base['end_byte_offset']):
                raise ValueError('Parent history differs from saved fork; no files overwritten: ' + base['thread_id'])
            if target.exists() and not prefix_equal(key, target, key.stat().st_size):
                raise ValueError('Saved fork conflicts with an existing history: ' + source['meta']['id'])
        visiting.remove(key)
        checked.add(key)
        return chosen[key]

    for ident in ids:
        if ident in heads:
            visit(heads[ident])
        elif ident not in live or not Path(live[ident]['rollout_path']).is_file():
            raise ValueError('Missing saved Codex history: ' + ident)
    return pending


def install_files(files):
    for source, destination in files:
        if destination.exists():
            if not prefix_equal(source, destination, source.stat().st_size):
                raise ValueError('Recovery file already exists with different content: ' + str(destination))
            continue
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, name = tempfile.mkstemp(prefix='.odin-recovery-', dir=destination.parent)
        temporary = Path(name)
        try:
            with os.fdopen(fd, 'wb') as out, source.open('rb') as inp:
                shutil.copyfileobj(inp, out)
                out.flush()
                os.fsync(out.fileno())
            # link is an atomic create-if-absent; never overwrite a live file.
            os.link(temporary, destination)
        finally:
            temporary.unlink()
