"""Capture idle tmux Codex clients, including side chats and shell wrappers."""
import contextlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

from codex_rpc import LocalClient, codex_home
from codex_stitch import digest, sections, UUID

ANSI = re.compile(r'\x1b\[[0-9;:]*[A-Za-z]')


def composer(screen):
    """Return (text, placeholder), distinguishing dim hints from typed input."""
    plain = ANSI.sub('', screen)
    starts = list(re.finditer(r'^› ?', plain, re.M))
    if not starts:
        return None, False
    text = re.split(r'\n[ \t]*\n', plain[starts[-1].end():], maxsplit=1)[0].rstrip()
    prompt = next((s for s in reversed(screen.split('\n')) if '›' in ANSI.sub('', s)), '')
    rest = prompt.split('›', 1)[-1]
    # Codex renders its empty-composer hint in dim text. Do not mistake a
    # user who literally typed the same words for an empty composer.
    leading = re.match(r'^(?:\x1b\[[0-9;:]*[A-Za-z]|\s)*', rest)[0]
    hint = bool(re.search(r'\x1b\[(?:[0-9;]*;)?2m', leading))
    return text, hint or not text


def side_view(screen):
    return bool(re.search(r'\bSide\s+from\b', ANSI.sub('', screen).split('›')[-1]))


class Capture:
    def __init__(self, root, tmux, run, processes, descendants, metadata):
        self.root, self.tmux, self.run = root, tmux, run
        self.processes, self.descendants = processes, descendants
        self.metadata = metadata
        self.directory = root / 'side-chats'
        self.directory.mkdir()
        self.live = {}
        self.audit = False
        self.drafts = []

    def inventory(self):
        path = codex_home() / 'app-server-control/app-server-control.sock'
        if not path.exists():
            return {}
        with LocalClient(path) as rpc:
            threads = {}
            for ident in rpc.call('thread/loaded/list', {})['data']:
                threads[ident] = rpc.call('thread/read', {'threadId': ident, 'includeTurns': False})['thread']
        self.audit = True
        return threads

    def screen(self, pane, history=False):
        # A resize can clear the terminal in a separate write from its redraw,
        # even after an earlier readiness check passed. Never interpret that
        # transient empty frame as a conversation or composer change.
        for attempt in range(21):
            screen = self.tmux('capture-pane', '-p', '-e', '-J',
                               *(['-S', '-150'] if history else []), '-t', pane['id'])
            if ANSI.sub('', screen).strip() or attempt == 20:
                return screen
            time.sleep(.1)

    @contextlib.contextmanager
    def readable_pane(self, pane):
        """Temporarily expose the target at a size that cannot clip /status.

        Hidden panes retain their tiny dimensions when another pane is zoomed.
        Restore the selected pane, zoom, layout and sizing policy on every exit.
        """
        fields = self.tmux('display-message', '-p', '-t', pane['id'],
                          '#{window_id}\t#{window_width}\t#{window_height}\t#{window_zoomed_flag}\t#{window_layout}').split('\t')
        window, width, height, zoomed, layout = fields
        active = next(line.split('\t')[0] for line in self.tmux(
            'list-panes', '-t', window, '-F', '#{pane_id}\t#{pane_active}').splitlines() if line.endswith('\t1'))
        resized = int(width) < 120 or int(height) < 32
        policy = re.search(r'^window-size (.+)$', self.tmux('show-options', '-w', '-t', window), re.M)
        try:
            if zoomed == '1':
                self.tmux('resize-pane', '-Z', '-t', active)
            self.tmux('select-pane', '-t', pane['id'])
            if resized:
                self.tmux('resize-window', '-t', window, '-x', str(max(int(width), 120)),
                          '-y', str(max(int(height), 32)))
            self.tmux('resize-pane', '-Z', '-t', pane['id'])
            yield
        finally:
            if self.tmux('display-message', '-p', '-t', window, '#{window_zoomed_flag}') == '1':
                self.tmux('resize-pane', '-Z', '-t', window)
            if resized:
                self.tmux('resize-window', '-t', window, '-x', width, '-y', height)
                self.tmux('select-layout', '-t', window, layout)
            self.tmux('select-pane', '-t', active)
            if zoomed == '1':
                self.tmux('resize-pane', '-Z', '-t', active)
            if resized:
                if policy:
                    self.tmux('set-option', '-w', '-t', window, 'window-size', policy[1])
                else:
                    self.tmux('set-option', '-wu', '-t', window, 'window-size')

    def ready(self, pane, side=None):
        current = self.tmux('display-message', '-p', '-t', pane['id'], '#{pane_pid}')
        if current != str(pane['pid']):
            raise RuntimeError('Pane process changed during capture')
        screen = self.screen(pane)
        text, blank = composer(screen)
        footer = '\n'.join(ANSI.sub('', screen).split('\n')[-10:])
        if text is None or re.search(r'esc to interrupt|Working\s*\(', footer, re.I):
            raise RuntimeError('Codex is busy or not at its composer; finish the turn before snapshot')
        if side is not None and side_view(screen) != side:
            raise RuntimeError('Selected conversation changed during capture')
        return text, blank

    def send(self, pane, command):
        if not self.ready(pane)[1]:
            raise RuntimeError('Composer has text; refusing to submit it')
        self.tmux('send-keys', '-t', pane['id'], '-l', command)
        # Codex's paste detector needs the typing burst to end before Enter.
        time.sleep(.8)
        actual = composer(self.screen(pane))[0] or ''
        # Ratatui may hard-wrap a long /export path across several screen
        # rows. Preserve the slash-command token while comparing its path.
        if not actual.startswith(command.split(' ', 1)[0]) or re.sub(r'\s+', '', actual) != re.sub(r'\s+', '', command):
            raise RuntimeError('Composer changed while preparing a capture command; nothing submitted')
        self.tmux('send-keys', '-t', pane['id'], 'Enter')

    def status(self, pane):
        self.send(pane, '/status')
        known = set(self.metadata) | set(self.live)
        for _ in range(25):
            time.sleep(.2)
            if not self.ready(pane)[1]:
                continue
            screen = ANSI.sub('', self.screen(pane, history=True))
            if 'Session:' not in screen:
                continue
            tail = re.sub(r'\s+', '', screen.rsplit('Session:', 1)[1])
            match = re.match(UUID, tail)
            if match and match[0] in known:
                return match[0]
            short = re.match(r'[0-9a-f-]{8,36}', tail)
            candidates = [ident for ident in known if short and ident.startswith(short[0])]
            if len(candidates) == 1:
                return candidates[0]
        raise RuntimeError('Could not verify the current Codex conversation ID from /status')

    def wait_ready(self, pane, side=None):
        previous = None
        last_error = RuntimeError('Codex composer did not settle after redraw')
        for _ in range(40):
            time.sleep(.2)
            try:
                current = self.ready(pane, side=side)
            except RuntimeError as exc:
                previous = None
                last_error = exc
                continue
            if current == previous:
                return current
            previous = current
        raise last_error

    def wait_view(self, pane, side):
        return self.wait_ready(pane, side=side)

    def draft_editor(self, pane):
        previous = {pid for pid, proc in self.descendants(self.processes(), pane['pid']) if proc['comm'] == 'nvim'}
        started = time.time()
        self.tmux('send-keys', '-t', pane['id'], 'C-g')
        for _ in range(35):
            time.sleep(.2)
            for pid, proc in self.descendants(self.processes(), pane['pid']):
                if proc['comm'] != 'nvim' or pid in previous:
                    continue
                inodes = {m[1] for fd in proc['fds'] if (m := re.fullmatch(r'socket:\[(\d+)\]', fd))}
                for line in Path('/proc/net/unix').read_text().splitlines():
                    fields = line.split()
                    if len(fields) < 8 or fields[6] not in inodes or not fields[7].startswith('/'):
                        continue
                    try:
                        current = self.run(['nvim', '--server', fields[7], '--remote-expr', "expand('%:p')"],
                                           stdin=subprocess.DEVNULL, timeout=2)
                    except subprocess.SubprocessError:
                        continue
                    path = Path(current)
                    if not path.is_absolute() or not path.is_file():
                        continue
                    stat = path.stat()
                    arguments = [Path(a) if Path(a).is_absolute() else Path(proc['cwd']) / a
                                 for a in proc['args'][1:] if not a.startswith('-')]
                    if path in arguments and stat.st_uid == os.getuid() and stat.st_ctime >= started - .1:
                        return fields[7]
        raise RuntimeError('Could not access the draft editor; leave the editor open and retry after saving the draft')

    def editor_lines(self, socket):
        expression = "json_encode(getline(1,'$'))"
        return json.loads(self.run(['nvim', '--server', socket, '--remote-expr', expression],
                                  stdin=subprocess.DEVNULL, timeout=10))

    def close_editor(self, socket, lines):
        expression = 'luaeval("vim.api.nvim_buf_set_lines(0, 0, -1, false, _A)", json_decode(' + json.dumps(json.dumps(lines)) + '))'
        self.run(['nvim', '--server', socket, '--remote-expr', expression], stdin=subprocess.DEVNULL, timeout=10)
        if self.editor_lines(socket) != (lines or ['']):
            raise RuntimeError('Draft editor did not retain the exact saved text')
        self.run(['nvim', '--server', socket, '--remote-send', '<Esc>:wq<CR>'], stdin=subprocess.DEVNULL, timeout=10)
        time.sleep(.5)

    @contextlib.contextmanager
    def preserve_draft(self, pane, label):
        text, blank = self.ready(pane)
        if blank:
            yield
            return
        # External editors are user-configurable. Only automate the adapter
        # whose round trip we can verify; never clear an unknown draft.
        editor = os.environ.get('VISUAL') or os.environ.get('EDITOR', '')
        if not re.search(r'(^|[/\s])nvim(?:\s|$)', editor):
            raise RuntimeError('Unsent text requires the Neovim draft adapter; save the draft before snapshot')
        socket = self.draft_editor(pane)
        lines = self.editor_lines(socket)
        path = self.directory / f'pane-{pane["id"][1:]}-{label}-draft.txt'
        path.write_text('\n'.join(lines))
        with path.open('rb') as saved:
            os.fsync(saved.fileno())
        draft = {'pane_id': pane['id'], 'view': label, 'path': str(path.relative_to(self.root)), 'restored': False}
        self.drafts.append(draft)
        try:
            self.close_editor(socket, [])
            if not self.ready(pane)[1]:
                raise RuntimeError('Draft editor did not return an empty composer')
            yield
        finally:
            if not self.ready(pane)[1]:
                raise RuntimeError('Composer changed; original draft remains saved at ' + str(path))
            socket = self.draft_editor(pane)
            self.close_editor(socket, lines)
            draft['restored'] = True

    def one(self, pane):
        self.ready(pane)
        side = side_view(self.screen(pane))
        record = {'pane_id': pane['id'], 'key': pane['key'], 'side': side}
        with self.preserve_draft(pane, 'side' if side else 'main'):
            ident = self.status(pane)
            thread = self.live.get(ident)
            if thread and thread.get('status', {}).get('type') != 'idle':
                raise RuntimeError('Codex reports an active turn; finish it before snapshot')
            if not side:
                if ident not in self.metadata or (thread and thread.get('ephemeral')):
                    raise RuntimeError('Current main conversation has no saved history')
                record['thread_id'] = ident
                return record
            if not self.audit or not thread or not thread.get('ephemeral'):
                raise RuntimeError('Cannot verify this side chat against the shared Codex daemon')
            record['side_id'] = ident
            record.update(model=thread.get('model'), model_provider=thread.get('modelProvider'),
                          reasoning_effort=thread.get('reasoningEffort'))
            path = self.directory / f'pane-{pane["id"][1:]}-side.md'
            # A tokenized slash command cannot represent every possible path.
            # Codex treats the entire remainder as a path (including spaces).
            self.send(pane, '/export ' + str(path))
            for _ in range(50):
                time.sleep(.2)
                if path.exists() and self.ready(pane, side=True)[1]:
                    break
            else:
                raise RuntimeError('Side export did not finish')
            sections(path.read_text())
            record.update(export=str(path.relative_to(self.root)), sha256=digest(path))
            switched = False
            try:
                self.tmux('send-keys', '-t', pane['id'], 'C-_')
                switched = True
                self.wait_view(pane, False)
                with self.preserve_draft(pane, 'parent'):
                    record['parent_id'] = self.status(pane)
                    if record['parent_id'] not in self.metadata:
                        raise RuntimeError('Side-chat parent has no saved history')
            finally:
                if switched:
                    self.tmux('send-keys', '-t', pane['id'], 'C-_')
                    self.wait_view(pane, True)
            if self.status(pane) != ident:
                raise RuntimeError('Side chat changed during export')
        return record

    def all(self, panes):
        self.live = self.inventory()
        (self.directory / 'threads.json').write_text(json.dumps(self.live, indent=2) + '\n')
        records, errors = [], []
        for pane in panes:
            print('Capturing Codex ' + pane['key'], flush=True)
            try:
                with self.readable_pane(pane):
                    self.wait_ready(pane)
                    record = self.one(pane)
                records.append(record)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                errors.append(f'{pane["key"]}: {exc}')
            (self.directory / 'capture.json').write_text(json.dumps(
                {'panes': records, 'errors': errors, 'drafts': self.drafts}, indent=2) + '\n')
        if self.audit:
            current = self.inventory()
            exported = {row['side_id'] for row in records if row['side']}
            unexported = {ident for ident, t in (self.live | current).items() if t.get('ephemeral')
                          and t.get('canAcceptDirectInput', True)
                          and t.get('threadSource', 'user') in ('user', None)} - exported
            if unexported:
                errors.append(f'{len(unexported)} loaded side chats were not exported. Display them in their tmux panes and retry.')
        (self.directory / 'capture.json').write_text(json.dumps(
            {'panes': records, 'errors': errors, 'drafts': self.drafts}, indent=2) + '\n')
        return records, errors
