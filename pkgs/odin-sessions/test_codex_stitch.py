import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import codex_stitch as stitch
from codex_capture import Capture, composer, side_view
import rescue


class StitchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / '20261018T010203.123456Z'
        self.root.mkdir()
        self.backup = self.root / 'codex-backup'
        self.parent = stitch.native_uuid()
        self.fork = stitch.native_uuid()
        self.side = stitch.native_uuid()
        self.path = self.backup / 'sessions' / ('rollout-' + self.fork + '.jsonl')
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps({'ordinal': 0, 'type': 'session_meta',
            'payload': {'id': self.fork, 'cwd': '/project', 'history_mode': 'paginated'}}) + '\n')
        self.record = dict(thread_id=self.fork, parent_id=self.parent, side_id=self.side,
            key='support:1.1', export='side.md', rollout_relative=str(self.path.relative_to(self.backup)),
            recovery_relative=f'recovery/{self.root.name}/{self.side}.md')

    def build(self, text):
        export = self.root / 'side.md'
        export.write_text(text)
        self.record['sha256'] = stitch.digest(export)
        archive = self.backup / self.record['recovery_relative']
        archive.parent.mkdir(parents=True)
        archive.write_text(text)
        stitch.append_turns(self.path, self.record, stitch.sections(text))
        stitch.verify_side(self.root, self.record)
        with self.path.open() as stream:
            return [json.loads(line) for line in stream]

    def test_fenced_role_headings_and_consecutive_assistant_messages(self):
        text = '# Codex conversation\n\n## User\n\nQuestion\n\n## Assistant\n\n```md\n## User\nliteral example\n```\n\n## Assistant\n\nAnswer\n'
        parts = stitch.sections(text)
        self.assertEqual([s['kind'] for s in parts], ['User', 'Assistant', 'Assistant'])
        rows = self.build(text)
        originals = [r['payload']['content'][0]['text'] for r in rows if r['type'] == 'response_item']
        self.assertIn(parts[1]['text'], originals)

    def test_unclosed_fences_are_rejected_instead_of_guessing_roles(self):
        with self.assertRaisesRegex(ValueError, 'Unclosed'):
            stitch.sections('# Codex conversation\n\n## User\n\n```\n## Assistant\nbody')

    def test_unicode_separator_does_not_create_a_new_message(self):
        text = 'quoted\u2028## User\u2028still quoted'
        parts = stitch.sections('# Codex conversation\n\n## Assistant\n\n' + text + '\n')
        self.assertEqual(parts, [{'kind': 'Assistant', 'text': text}])

    def test_negative_history_boundary_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'byte boundary'):
            stitch.prefix_equal(self.path, self.path, -1)

    def test_large_activity_is_complete_in_ui_but_bounded_in_prompt(self):
        log = '    archived tool output\n' * 8000
        rows = self.build('# Codex conversation\n\n## User\n\nQuestion\n\n## Activity\n\n' + log + '\n## Assistant\n\nAnswer\n')
        response = [r['payload'] for r in rows if r['type'] == 'response_item']
        visible = [r['payload']['item'] for r in rows if r['type'] == 'event_msg' and r['payload']['type'] == 'item_completed']
        self.assertEqual(self.record['activity_context'], 'archive')
        self.assertLess(len(json.dumps(response)), 5000)
        self.assertTrue(any(log.rstrip('\n') in json.dumps(item).replace('\\n', '\n') for item in visible))
        self.assertIn('Question', [r['content'][0]['text'] for r in response])
        self.assertIn('Answer', [r['content'][0]['text'] for r in response])
        for item in response:
            self.assertRegex(item['id'], '^msg_' + stitch.UUID + '$')

    def test_changed_role_or_missing_ui_item_fails_verification(self):
        rows = self.build('# Codex conversation\n\n## User\n\nQuestion\n\n## Assistant\n\nAnswer\n')
        for row in rows:
            if row['type'] == 'response_item' and row['payload']['role'] == 'user':
                row['payload']['role'] = 'assistant'
        self.path.write_text(''.join(json.dumps(r) + '\n' for r in rows))
        with self.assertRaisesRegex(ValueError, 'does not match'):
            stitch.verify_side(self.root, self.record)

    def test_dependency_prefix_allows_append_but_refuses_rewritten_parent(self):
        parent_path = self.backup / 'sessions' / ('rollout-' + self.parent + '.jsonl')
        parent_path.write_text(json.dumps({'ordinal': 0, 'type': 'session_meta',
            'payload': {'id': self.parent, 'cwd': '/project'}}) + '\n')
        meta = json.loads(self.path.read_text())
        meta['payload']['history_base'] = {'thread_id': self.parent,
            'end_ordinal_exclusive': 1, 'end_byte_offset': parent_path.stat().st_size}
        self.path.write_text(json.dumps(meta) + '\n')
        home = self.root / 'destination'
        plan = stitch.install_plan(self.root, [self.fork], {}, home)
        self.assertEqual(len(plan), 2)
        stitch.install_files(plan)
        live_parent = home / parent_path.relative_to(self.backup)
        with live_parent.open('a') as stream:
            stream.write('{"type":"newer data"}\n')
        live = {self.parent: {'rollout_path': str(live_parent)}}
        self.assertEqual(stitch.install_plan(self.root, [self.fork], live, home), [])
        live_parent.write_text('corrupted\n')
        with self.assertRaisesRegex(ValueError, 'Parent history differs'):
            stitch.install_plan(self.root, [self.fork], live, home)

    def test_install_is_repeatable_and_never_overwrites_existing_files(self):
        target = self.root / 'target'
        stitch.install_files([(self.path, target)])
        stitch.install_files([(self.path, target)])
        target.write_text('existing work')
        with self.assertRaisesRegex(ValueError, 'different content'):
            stitch.install_files([(self.path, target)])
        self.assertEqual(target.read_text(), 'existing work')

    def test_legacy_context_segments_keep_the_latest_head_and_its_ancestors(self):
        parent_path = self.backup / 'sessions' / ('rollout-' + self.parent + '.jsonl')
        parent_path.write_text(json.dumps({'type': 'session_meta', 'payload': {
            'id': self.parent, 'cwd': '/project'}}) + '\n')
        segment_id = stitch.native_uuid()
        segment = self.backup / 'sessions' / ('rollout-' + self.parent + '_' + segment_id + '.jsonl')
        segment.write_text(json.dumps({'type': 'session_meta', 'payload': {
            'id': self.parent, 'cwd': '/project', 'history_base': {
                'thread_id': self.parent, 'end_byte_offset': parent_path.stat().st_size}}}) + '\n')
        index = stitch.rollout_index(self.backup)
        self.assertEqual(index[self.parent]['path'], parent_path)
        self.assertEqual(index[segment_id]['path'], segment)
        self.assertEqual(stitch.thread_heads(self.backup, index)[self.parent]['path'], segment)
        target = self.root / 'destination'
        plan = stitch.install_plan(self.root, [self.parent], {}, target)
        self.assertEqual({src for src, _ in plan}, {parent_path, segment})
        stitch.install_files(plan)
        self.assertEqual(stitch.install_plan(self.root, [self.parent], {}, target), [])

    def test_recovery_paths_cannot_escape_snapshot(self):
        with self.assertRaisesRegex(ValueError, 'Invalid recovery path'):
            stitch.within(self.root, '../outside')


class CaptureTests(unittest.TestCase):
    def test_incomplete_snapshot_keeps_previous_latest(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            old = base / 'old-good-snapshot'
            old.mkdir()
            (base / 'latest').symlink_to(old)
            def tmux(*args, **kwargs):
                if args[0] == 'list-panes':
                    if args[-1] == '#{pane_id}':
                        return '%1'
                    return f'test\t@1\t0\t0\t%1\t123\tcodex\t{base}\t1\tCodex'
                if args[0] == 'list-windows':
                    return 'test\t@1\t0\tCodex\t0000,80x24,0,0,1\t80\t24\t1\t0'
                if args[-1] == 'base-index':
                    return '0'
                return ''
            with patch.object(rescue, 'BASE', base), patch.object(rescue, 'SNAPSHOTS', base / 'snapshots'), \
                 patch.object(rescue, 'processes', return_value={}), \
                 patch.object(rescue, 'codex_metadata', return_value={}), \
                 patch.object(rescue, 'tmux', side_effect=tmux), \
                 patch.object(Capture, 'all', return_value=([], ['side export failed'])), \
                 patch.dict(os.environ, {'CODEX_HOME': str(base / 'empty-codex')}), \
                 contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(RuntimeError, 'previous latest unchanged'):
                    rescue.snapshot(SimpleNamespace(socket='isolated-test'))
            self.assertEqual((base / 'latest').resolve(), old)
            self.assertTrue(list((base / 'snapshots').glob('*/manifest.json')))

    def test_placeholder_is_distinct_from_identical_typed_text(self):
        hint = '\x1b[1m›\x1b[0m \x1b[2mAsk a follow-up question\x1b[0m\n\nSide from main thread'
        draft = '\x1b[1m›\x1b[0m Ask a follow-up question\n\nSide from main thread'
        self.assertTrue(composer(hint)[1])
        self.assertFalse(composer(draft)[1])
        self.assertTrue(side_view(hint))
        self.assertFalse(side_view('An old message said Side from main\n› \x1b[2mAsk Codex\x1b[0m\n\nmodel'))

    def test_busy_or_changed_composer_never_receives_enter(self):
        with tempfile.TemporaryDirectory() as temporary:
            calls = []
            def tmux(*args):
                calls.append(args)
                if args[0] == 'display-message':
                    return '123'
                return '› draft changed\n\nesc to interrupt'
            capture = Capture(Path(temporary), tmux, None, None, None, {})
            with self.assertRaisesRegex(RuntimeError, 'busy'):
                capture.send({'id': '%1', 'pid': 123}, '/status')
            self.assertFalse(any(c[0] == 'send-keys' for c in calls))
            with patch.object(capture, 'ready', return_value=('', True)), \
                 patch.object(capture, 'screen', return_value='› user typed something\n\nmodel'), \
                 patch('codex_capture.time.sleep'):
                with self.assertRaisesRegex(RuntimeError, 'nothing submitted'):
                    capture.send({'id': '%1', 'pid': 123}, '/status')
            self.assertFalse(any(c[-1] == 'Enter' for c in calls))

    def test_resize_waits_for_a_stable_composer_after_blank_redraw(self):
        with tempfile.TemporaryDirectory() as temporary:
            capture = Capture(Path(temporary), None, None, None, None, {})
            responses = [RuntimeError('Codex is busy or not at its composer'), ('', True), ('', True)]
            with patch.object(capture, 'ready', side_effect=responses) as ready, patch('codex_capture.time.sleep'):
                self.assertEqual(capture.wait_ready({'id': '%1'}), ('', True))
                self.assertEqual(ready.call_count, 3)

    def test_blank_redraw_after_readiness_is_retried_before_interpreting_view(self):
        with tempfile.TemporaryDirectory() as temporary:
            hint = '› \x1b[2mAsk Codex\x1b[0m\n\nSide from main thread'
            frames = iter([hint, '\x1b[0m\n  \n', hint])
            def tmux(*args):
                return '123' if args[0] == 'display-message' else next(frames)
            capture = Capture(Path(temporary), tmux, None, None, None, {})
            with patch('codex_capture.time.sleep'):
                self.assertTrue(capture.ready({'id': '%1', 'pid': 123}, side=True)[1])
                self.assertTrue(side_view(capture.screen({'id': '%1'})))

    def test_support_shell_wrapper_is_detected_as_codex(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'rollout.jsonl'
            path.write_text('{}\n')
            thread = stitch.native_uuid()
            pane = dict(id='%1', key='support:1.1', command='bash', cwd=temporary)
            child = dict(comm='codex', args=['codex', 'resume', thread], fds=[])
            program = rescue.pane_program(pane, [(123, child)],
                {thread: {'cwd': temporary, 'rollout_path': str(path)}}, [])
            self.assertEqual(program['thread_id'], thread)


if __name__ == '__main__':
    unittest.main()
