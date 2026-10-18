"""Opt-in real Codex/tmux recovery test, with a loopback model and no auth.

ODIN_SESSIONS_TEST_CODEX=/path/to/codex python -m unittest discover \
    -s pkgs/odin-sessions -p test_codex_e2e.py
Set ODIN_SESSIONS_TEST_KEEP=1 to retain private test artifacts.
"""
import hashlib
import http.server
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from codex_capture import ANSI, composer, side_view
from codex_stitch import native_uuid
import rescue


@unittest.skipUnless(os.environ.get('ODIN_SESSIONS_TEST_CODEX'), 'opt-in real Codex integration test')
class CodexEndToEnd(unittest.TestCase):
    def test_capture_stitch_restore_and_continue(self):
        os.umask(0o077)
        root = Path(tempfile.mkdtemp(prefix='odin-sessions-e2e-'))
        if not os.environ.get('ODIN_SESSIONS_TEST_KEEP'):
            self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        print('E2E artifacts: ' + str(root), flush=True)
        executable = str(Path(os.environ['ODIN_SESSIONS_TEST_CODEX']).resolve())
        requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"data":[]}')

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append(body)
                user = [c.get('text', '') for i in body.get('input', []) if i.get('role') == 'user'
                        for c in i.get('content', []) if isinstance(c, dict)]
                last = user[-1] if user else ''
                text = ('SIDE_ANSWER_TWO: violet engine is the second label.' if 'SIDE_QUESTION_TWO' in last
                        else 'SIDE_ANSWER_ONE: amber otter is the first label.' if 'SIDE_QUESTION_ONE' in last
                        else 'RESTORE_CONTINUATION_OK' if 'CONTINUE_AFTER_RESTORE' in last
                        else 'PARENT_ANSWER: saved parent context.')
                rid, mid = 'resp_' + native_uuid(), 'msg_' + native_uuid()
                item = dict(id=mid, type='message', role='assistant', status='completed',
                            content=[dict(type='output_text', text=text, annotations=[])])
                events = [
                    ('response.created', {'response': dict(id=rid, object='response', status='in_progress', output=[])}),
                    ('response.output_item.added', {'output_index': 0, 'item': dict(item, status='in_progress', content=[])}),
                    ('response.content_part.added', {'item_id': mid, 'output_index': 0, 'content_index': 0,
                        'part': dict(type='output_text', text='', annotations=[])}),
                    ('response.output_text.delta', dict(item_id=mid, output_index=0, content_index=0, delta=text)),
                    ('response.output_text.done', dict(item_id=mid, output_index=0, content_index=0, text=text)),
                    ('response.output_item.done', dict(output_index=0, item=item)),
                    ('response.completed', {'response': dict(id=rid, object='response', status='completed', output=[item],
                        usage=dict(input_tokens=100, output_tokens=20, total_tokens=120))}),
                ]
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                for name, payload in events:
                    self.wfile.write(('event: ' + name + '\ndata: ' + json.dumps(dict(type=name, **payload)) + '\n\n').encode())
                    self.wfile.flush()

        receiver = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=receiver.serve_forever, daemon=True).start()
        self.addCleanup(receiver.server_close)
        self.addCleanup(receiver.shutdown)

        def environment(label):
            env = {k: v for k, v in os.environ.items() if k in ('PATH', 'LANG', 'LC_ALL', 'TZ')}
            env['PATH'] = str(Path(executable).parent) + ':' + env['PATH']
            env.update(TERM='xterm-256color', SHELL=shutil.which('bash'), EDITOR='nvim', HISTFILE='/dev/null',
                       ODIN_SESSION_RESCUE_DIR=str(root / 'snapshots-state'))
            for key, name in [('HOME', 'home'), ('CODEX_HOME', 'codex'), ('XDG_CONFIG_HOME', 'config'),
                              ('XDG_DATA_HOME', 'data'), ('XDG_STATE_HOME', 'state'), ('XDG_CACHE_HOME', 'cache'),
                              ('XDG_RUNTIME_DIR', 'run'), ('TMPDIR', 'tmp')]:
                path = root / label / name
                path.mkdir(parents=True, exist_ok=True)
                env[key] = str(path)
            config = ('model="probe"\nmodel_provider="mock"\ncheck_for_update_on_startup=false\n'
                      '[model_providers.mock]\nname="Local recovery test"\n'
                      f'base_url="http://127.0.0.1:{receiver.server_address[1]}/v1"\n'
                      'wire_api="responses"\nrequires_openai_auth=false\nsupports_websockets=false\n'
                      '[projects.' + json.dumps(str(root)) + ']\ntrust_level="trusted"\n'
                      '[tui]\nscreen_reader_detection_done=true\n')
            (Path(env['CODEX_HOME']) / 'config.toml').write_text(config)
            return env

        source, destination = environment('source'), environment('destination')
        source_socket, target_socket = 'rescue-src-' + root.name[-6:], 'rescue-dst-' + root.name[-6:]

        def tmux(socket, *args, env=source, check=True):
            return subprocess.run(['tmux', '-L', socket, '-f', '/dev/null', *map(str, args)],
                env=env, capture_output=True, text=True, check=check, timeout=15).stdout.rstrip('\n')

        for socket, env in [(source_socket, source), (target_socket, destination)]:
            self.addCleanup(lambda socket=socket, env=env: tmux(socket, 'kill-server', env=env, check=False))
            self.addCleanup(lambda env=env: subprocess.run([executable, 'app-server', 'daemon', 'stop'],
                env=env, capture_output=True, timeout=20))

        control = Path(source['CODEX_HOME']) / 'app-server-control/app-server-control.sock'
        control.parent.mkdir()
        log = (root / 'source-server.log').open('w')
        self.addCleanup(log.close)
        server = subprocess.Popen([executable, 'app-server', '--listen', 'unix://' + str(control)],
            env=source, cwd=root, stdout=log, stderr=log)

        def stop_server():
            if server.poll() is None:
                server.terminate()
                server.wait(timeout=10)
        self.addCleanup(stop_server)

        def wait(predicate, label, timeout=30):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if predicate():
                    return
                time.sleep(.2)
            self.fail('Timed out: ' + label)

        wait(control.exists, 'source app server')
        # A non-interactive shell wrapper reproduces support/window's process
        # tree and has no UUID in its startup command.
        command = shlex.join([executable, '--remote', 'unix://' + str(control), '--no-alt-screen', '-m', 'probe', '-s', 'read-only'])
        tmux(source_socket, 'new-session', '-d', '-s', 'support-fixture', '-x', '150', '-y', '45', '-c', root,
             source['SHELL'], '--noprofile', '--norc', '-c', command + '; exec bash --noprofile --norc')
        pane = tmux(source_socket, 'list-panes', '-a', '-F', '#{pane_id}')

        def screen(socket=source_socket, target=pane, env=source):
            return tmux(socket, 'capture-pane', '-p', '-e', '-J', '-S', '-120', '-t', target, env=env)

        def send(text, socket=source_socket, target=pane, env=source):
            tmux(socket, 'send-keys', '-t', target, '-l', text, env=env)
            time.sleep(.9)
            tmux(socket, 'send-keys', '-t', target, 'Enter', env=env)

        wait(lambda: composer(screen())[1], 'initial composer')
        send('PARENT_CONTEXT: retain this parent history.')
        wait(lambda: 'PARENT_ANSWER' in screen() and composer(screen())[1], 'parent response')
        send('/side')
        wait(lambda: side_view(screen()), 'side composer')
        send('SIDE_QUESTION_ONE: remember the label amber otter.')
        wait(lambda: 'SIDE_ANSWER_ONE' in screen() and composer(screen())[1], 'first side response')
        send('SIDE_QUESTION_TWO: remember the label violet engine.')
        wait(lambda: 'SIDE_ANSWER_TWO' in screen() and composer(screen())[1], 'second side response')
        draft = 'UNSENT draft α\nsecond line stays unsent'
        tmux(source_socket, 'send-keys', '-t', pane, '-l', draft)
        time.sleep(1)
        # Real workspaces have tiny hidden panes behind another zoomed pane.
        # The composer and /status must be captured at readable dimensions,
        # while retaining the user's exact layout and zoom selection.
        sibling = tmux(source_socket, 'split-window', '-h', '-t', pane, '-P', '-F', '#{pane_id}', source['SHELL'])
        tmux(source_socket, 'resize-pane', '-t', pane, '-x', '23')
        tmux(source_socket, 'split-window', '-v', '-t', pane, '-l', '34', source['SHELL'])
        tmux(source_socket, 'select-pane', '-t', sibling)
        tmux(source_socket, 'resize-pane', '-Z', '-t', sibling)
        layout_format = '#{window_layout}\t#{window_zoomed_flag}\t#{window_width}x#{window_height}'
        before_layout = tmux(source_socket, 'display-message', '-p', '-t', sibling, layout_format)
        before_requests = len(requests)
        snapshot = subprocess.run([sys.executable, '-B', rescue.__file__, 'snapshot', '--socket', source_socket],
            env=source, cwd=root, text=True, capture_output=True, timeout=120)
        (root / 'snapshot.log').write_text(snapshot.stdout + snapshot.stderr)
        self.assertEqual(snapshot.returncode, 0, snapshot.stdout + snapshot.stderr)
        self.assertEqual(len(requests), before_requests, 'Snapshot started an inference request')
        saved = (root / 'snapshots-state/latest').resolve()
        manifest = json.loads((saved / 'manifest.json').read_text())
        self.assertEqual(manifest['counts']['side_chats'], 1)
        self.assertEqual(manifest['counts']['programs'], {'codex': 1, 'shell': 2})
        self.assertEqual((saved / manifest['drafts'][0]['path']).read_text(), draft)
        self.assertTrue(manifest['drafts'][0]['restored'])
        self.assertEqual(tmux(source_socket, 'display-message', '-p', '-t', sibling, layout_format), before_layout)
        self.assertEqual(tmux(source_socket, 'display-message', '-p', '-t', sibling, '#{pane_active}'), '1')
        side = manifest['side_chats'][0]
        self.assertNotEqual(side['thread_id'], side['parent_id'])
        self.assertFalse(list((Path(source['CODEX_HOME']) / 'sessions').rglob('*' + side['thread_id'] + '.jsonl')))
        print('E2E snapshot and draft round trip passed', flush=True)
        tmux(source_socket, 'kill-server')
        stop_server()

        # Simulate a reboot only in this disposable manifest. The restore
        # command still uses its real guard; never alter the host boot ID.
        manifest['boot_id'] = 'previous-test-boot'
        rescue.write_json(saved / 'manifest.json', manifest)
        hashes = json.loads((saved / 'checksums.json').read_text())
        hashes['manifest.json'] = hashlib.sha256((saved / 'manifest.json').read_bytes()).hexdigest()
        rescue.write_json(saved / 'checksums.json', hashes)
        tmux(target_socket, 'new-session', '-d', '-s', 'keeper', '-c', root, destination['SHELL'], env=destination)
        address = tmux(target_socket, 'display-message', '-p', '#{socket_path},#{pid},0', env=destination)
        destination['TMUX'] = address
        restored = subprocess.run([sys.executable, '-B', rescue.__file__, 'restore', '--snapshot', str(saved)],
            env=destination, cwd=root, text=True, capture_output=True, timeout=120)
        (root / 'restore.log').write_text(restored.stdout + restored.stderr)
        self.assertEqual(restored.returncode, 0, restored.stdout + restored.stderr)
        target = next(line.split('\t')[0] for line in tmux(target_socket, 'list-panes', '-t', 'support-fixture',
            '-F', '#{pane_id}\t#{@odin_rescue_original_pane}', env=destination).splitlines() if line.endswith('\t' + pane))
        tmux(target_socket, 'resize-pane', '-Z', '-t', 'support-fixture', env=destination)
        tmux(target_socket, 'select-pane', '-t', target, env=destination)
        tmux(target_socket, 'resize-pane', '-Z', '-t', target, env=destination)
        wait(lambda: 'SIDE_ANSWER_TWO' in screen(target_socket, target, destination), 'restored native side scrollback', 45)
        send('CONTINUE_AFTER_RESTORE: acknowledge only.', target_socket, target, destination)
        wait(lambda: 'RESTORE_CONTINUATION_OK' in screen(target_socket, target, destination), 'restored continuation', 45)
        # Codex can issue a separate automatic title request after the reply.
        # Check the restored conversation's request, not that internal task.
        continuation = [r for r in requests if r.get('client_metadata', {}).get('thread_id') == side['thread_id']]
        self.assertTrue(continuation, 'No continuation request for the restored thread')
        payload = json.dumps(continuation[-1])
        for marker in ['PARENT_CONTEXT', 'SIDE_QUESTION_ONE', 'SIDE_ANSWER_ONE', 'SIDE_QUESTION_TWO', 'SIDE_ANSWER_TWO']:
            self.assertIn(marker, payload)
        self.assertNotIn('UNSENT draft', payload)
        self.assertTrue((Path(destination['CODEX_HOME']) / side['recovery_relative']).is_file())
        (root / 'restored-screen.txt').write_text(ANSI.sub('', screen(target_socket, target, destination)))
        (root / 'result.json').write_text(json.dumps({'status': 'passed', 'side_thread': side['thread_id'],
            'draft_round_trip': True, 'restored_context_markers': 5, 'snapshot_started_inference': False}, indent=2))
        print('E2E full restore and continuation passed', flush=True)


if __name__ == '__main__':
    unittest.main()
