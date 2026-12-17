import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import cw
import research
from resource_local import fit


class Operations(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for p in (patch.multiple(cw, H=root, D=root/'runtime', O=root/'13_ops'),
                  patch.dict(os.environ, CW_ENABLE_EXECUTION='0')):
            p.start()
            self.addCleanup(p.stop)
        cw.setup()

    def test_readonly(self):
        with self.assertRaises(ValueError):
            cw.submit(None)
        with self.assertRaises(ValueError):
            cw.launch({}, {})
        cw.save(cw.jobfile('a'), dict(id='a',state='QUEUED',args=['hidden']))
        before = cw.jobfile('a').read_bytes()
        with patch.object(cw, 'fit', side_effect=AssertionError):
            jobs = cw.dispatch({}, {})
        self.assertEqual(before, cw.jobfile('a').read_bytes())
        self.assertNotIn('args', jobs[0])

    def test_discover_and_monitor(self):
        folder = cw.H/'experiments'/'demo'
        folder.mkdir()
        cw.save(folder/'progress.json', dict(state='FAILED', done=1, total=2))
        seen, missing = cw.discover(True)
        self.assertFalse(missing)
        jobs = cw.external(seen, {})
        self.assertEqual(len(jobs), 1)
        plans = research.suggest([], jobs, [])
        self.assertEqual(plans[0]['state'], 'PENDING')
        self.assertEqual(plans[0]['body']['topic'], 'diagnosis')
        self.assertFalse(cw.allitems('jobs'))
        cw.save(cw.D/'snapshot.json', dict(runs=jobs, ts=1))
        cw.watchdog()
        frame = cw.public()
        self.assertNotIn('path',frame['runs'][0])
        self.assertIn(jobs[0]['id']+':FAILED',frame['watch']['active'])

    def test_cpu_only(self):
        hw = dict(available=[0,1,2], limit=3, gpus=[], free_gib=5)
        job = dict(id='a', gpus=1, cores=1, vram=1, ram=1, queued=0)
        self.assertEqual(fit(hw, [], [job]), {})
        tasks = fit(hw, [], [job, dict(job, id='b', gpus=0)])
        self.assertEqual(set(tasks), {'b'})

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux locks')
    def test_review_does_not_execute(self):
        p = research.proposal(*(['fixture'] * 10))
        cw.save(cw.planfile(p['id']), p)
        with self.assertRaises(ValueError):
            cw.review(p['id'], '0'*64, 'approve')
        cw.review(p['id'], p['revision'], 'approve')
        self.assertEqual(cw.allitems('jobs'), [])


if __name__ == '__main__':
    unittest.main()
