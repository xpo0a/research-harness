"""Offline controller tests. No project state, provider, or job runner is used."""
import contextlib
import copy
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import council


class FakeCW:
    """Only receipt writes are allowed. There is deliberately no approval or submit API."""

    def __init__(self, directory):
        self.D = Path(directory)
        self.receipts = self.D / 'cwflow' / 'council'
        self.receipts.parent.mkdir()

    @staticmethod
    def digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    @staticmethod
    def read_small(path):
        return json.loads(path.read_text(encoding='utf-8'))

    def save(self, path, record):
        if path.parent != self.receipts or path.suffix != '.json':
            raise AssertionError('write outside council')
        path.write_text(json.dumps(record), encoding='utf-8')

    @staticmethod
    def lock(name, exclusive):
        if (name, exclusive) != ('council', True):
            raise AssertionError('unexpected lock')
        return contextlib.nullcontext()


def plan(source):
    body = {'source': source, 'notes': 'secret-notes', 'path': '/private/input'}
    revision = FakeCW.digest(body)
    return dict(id='P-' + revision[:10], revision=revision, body=body, state='PENDING',
                agent_review={'kind': 'MAJOR', 'reason': 'secret-rationale'})


class TestCouncil(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cw = FakeCW(tmp.name)
        self.frame = dict(triage={'version': '1'}, flow={'items': []},
                          runs=[dict(id='secret-run', state='FAILED', done=3, total=5)],
                          plans=[plan('secret-run')])
        self.calls = []

    def test_pause_is_branch_local(self):
        old=self.frame['plans'][0]
        old['agent_review']['paused_since']=1
        council.run(self.cw,self.frame,ask=self.ask,retry=True)
        self.assertFalse(self.calls)
        self.assertEqual(council.panel(self.cw,self.frame)['status'],'READY')
        self.frame['plans'].append(plan('new-run'))
        council.run(self.cw,self.frame,ask=self.ask)
        self.assertEqual(len(self.calls),2)
        del old['agent_review']['paused_since']
        self.assertEqual(council.panel(self.cw,self.frame)['status'],'RUNNING')
        council.run(self.cw,self.frame,ask=self.ask)
        self.assertEqual(len(self.calls),4)
        old['agent_review']['paused_since']=1
        self.assertEqual(len(council.panel(self.cw,self.frame)['reviews']),2)

    def ask(self, role, prompt, schema):
        self.calls.append((role, prompt, schema))
        rows = json.loads(prompt.split('输入 ', 1)[1])
        # Return in reverse order so that positional matching would fail.
        def reply(row):
            if role == 'agy':
                return dict(ref=row['ref'], result='CLEAR', reason='复核' + row['risk'])
            gap = -1 if row['done'] is None else row['total'] - row['done']
            return dict(ref=row['ref'], gap=gap)
        return {'items': [reply(row) for row in reversed(rows)]}

    def run_batch(self, ask=None, retry=False):
        council.run(self.cw, self.frame, ask=ask or self.ask, retry=retry)
        return council.panel(self.cw, self.frame)

    def test_aggregate_is_bound_to_membership_and_never_releases(self):
        p=self.frame['plans'][0]
        p.update(state='AGENT_VERIFIED',agent_review=dict(kind='AUTO',at=100))
        self.frame['triage']['verified']=1
        first=self.run_batch()
        self.assertEqual(first['cohort']['count'],1)
        self.assertEqual(first['reviews'],[])
        self.assertEqual(self.run_batch(),first)
        self.assertEqual([r[0] for r in self.calls],['agy'])
        self.assertNotIn(p['id'],self.calls[0][1])
        self.assertNotIn('secret',self.calls[0][1])
        self.assertEqual(p['state'],'AGENT_VERIFIED')
        p['agent_review']['at']=101
        self.assertIsNone(council.panel(self.cw,self.frame)['cohort'])
        self.assertIsNone(self.run_batch()['cohort'])
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.run_batch(retry=True)['cohort']['result'],'CLEAR')

    def test_different_notes_do_not_reuse_old_review(self):
        p=self.frame['plans'][0]
        self.frame['flow']['items'].append(dict(id=p['id'],notes=['secret'],jobs=[]))
        self.assertEqual(len(self.run_batch()['reviews']),1)
        self.frame['flow']['items'][0]['notes']=['updated secret']
        self.assertFalse(council.panel(self.cw,self.frame)['reviews'])
        self.assertTrue(all('secret' not in row[1] for row in self.calls))

    def test_ordinary_or_decided_plans_never_dispatched(self):
        self.frame['plans'][0]['agent_review']['kind'] = 'MINOR'
        self.frame['plans'].append(dict(plan('other'), state='APPROVED'))
        self.assertEqual(self.run_batch()['reviews'], [])
        self.assertEqual(self.calls, [])
        self.assertEqual(list(self.cw.receipts.iterdir()), [])

    def test_anonymous_inputs_and_advisory_only_even_when_clear(self):
        self.frame['plans'].append(plan('secret-blocked'))
        self.frame['flow']['items'].append(dict(phase='BLOCKED', jobs=[{'id': 'secret-blocked'}]))
        self.frame['runs'].append(dict(id='secret-blocked', state='FAILED', done=True, total=8))
        before = copy.deepcopy(self.frame)
        panel = self.run_batch()
        self.assertEqual(self.frame, before)
        self.assertEqual(panel['status'], 'READY')
        self.assertCountEqual([role for role, *_ in self.calls], ['agy', 'codex'])
        for _, prompt, schema in self.calls:
            for token in ['secret-', '/private/'] + [p[k] for p in before['plans']
                                                     for k in ('id', 'revision')]:
                self.assertNotIn(token, prompt + json.dumps(schema))
            rows = json.loads(prompt.split('输入 ', 1)[1])
            self.assertEqual([r.pop('ref') for r in rows], ['1', '2'])
            self.assertCountEqual(rows, [dict(risk='FAILURE', gate=False, done=3, total=5),
                                         dict(risk='GATE', gate=True, done=None, total=None)])
        self.assertEqual({r['id']: r['reason'] for r in panel['reviews']},
                         {before['plans'][0]['id']: '复核FAILURE',
                          before['plans'][1]['id']: '复核GATE'})
        self.assertIn('1 项缺少计数', panel['execution']['summary'])
        self.assertIn('1 项存在计数缺口', panel['execution']['summary'])

    def test_duplicate_batch_and_changed_evidence(self):
        original = self.run_batch()
        self.assertEqual(self.run_batch(retry=True), original)
        self.assertEqual(len(self.calls), 2)
        self.frame['runs'][0]['done'] = 5
        stale = council.panel(self.cw, self.frame)
        self.assertEqual(stale['reviews'], [])
        self.assertEqual(stale['execution']['status'], 'WAITING')
        self.assertIn('0 项存在计数缺口', self.run_batch()['execution']['summary'])
        self.assertEqual(len(self.calls), 4)
        self.frame['plans'][0]['agent_review']['reason'] = 'changed'
        self.assertEqual(council.panel(self.cw, self.frame)['reviews'], [])

    def test_untrusted_replies(self):
        task = next(council._tasks(self.cw, self.frame))
        valid = dict(ref='1', result='HOLD', reason='需要复核')
        for bad in [dict(valid, result='APPROVE'), dict(valid, command='submit'),
                    dict(valid, ref=1), dict(valid, ref='2'), dict(valid, reason='<script>'),
                    dict(valid, reason='https://example.org'), dict(valid, reason='多行\n理由')]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                council._ask('agy', [task], lambda *_: {'items': [bad]})
        with self.assertRaises(ValueError):
            council._ask('agy', [task, task], lambda *_: {'items': [valid, valid]})
        for gap in (True, 2.0, '2', 3, -1):
            with self.subTest(gap=gap), self.assertRaises(ValueError):
                council._ask('codex', [task], lambda *_: {'items': [dict(ref='1', gap=gap)]})

    def test_partial_failure_retry_cap_and_redaction(self):
        def flaky(role, prompt, schema):
            if role == 'codex':
                self.calls.append((role, prompt, schema))
                raise RuntimeError('private-provider-error')
            return self.ask(role, prompt, schema)

        output = io.StringIO()
        with contextlib.redirect_stdout(output), patch.object(council.time, 'time') as now:
            for timestamp in [1000, 1001, 1100, 1300]:
                now.return_value = timestamp
                panel = self.run_batch(flaky)
                self.assertEqual(panel['status'], 'PARTIAL')
                self.assertEqual(len(panel['reviews']), 1)
                self.assertEqual(panel['execution']['status'], 'FAILED')
            self.assertCountEqual([r for r, *_ in self.calls], ['agy', 'codex', 'codex'])
            for path in self.cw.receipts.iterdir():
                self.assertNotIn('private-provider-error', path.read_text(encoding='utf-8'))
            self.assertNotIn('private-provider-error', output.getvalue() + json.dumps(panel))
            self.assertEqual(self.run_batch(retry=True)['status'], 'READY')
            self.assertEqual([r for r, *_ in self.calls[3:]], ['codex'])

    def test_corrupt_receipt_fails_closed(self):
        self.run_batch()
        path = next(self.cw.receipts.glob('*.agy.json'))
        record = self.cw.read_small(path)
        record['output']['reason'] = '未经核查'
        for data in (json.dumps(record), '{'):
            path.write_text(data, encoding='utf-8')
            panel = council.panel(self.cw, self.frame)
            self.assertEqual(panel['status'], 'OFFLINE')
            self.assertEqual(panel['reviews'], [])
            with self.assertRaises(ValueError):
                self.run_batch(retry=True)
            self.assertEqual(path.read_text(encoding='utf-8'), data)
        self.assertEqual(len(self.calls), 2)

    def test_unverified_plan_is_never_sent(self):
        self.frame['plans'][0]['body']['source'] = 'tampered'
        with self.assertRaises(ValueError):
            self.run_batch()
        self.assertEqual(self.calls, [])
        self.assertEqual(council.panel(self.cw, self.frame)['status'], 'OFFLINE')


if __name__ == '__main__':
    unittest.main()
