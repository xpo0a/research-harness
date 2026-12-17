"""Linux integration probe. Runs in a fresh copy and never starts a service."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


def verify():
    source=Path(__file__).resolve().parent
    with TemporaryDirectory() as temp:
        root=Path(temp)
        for name in ('13_ops','14_flow'):
            for py in (source/name).glob('*.py'):
                target=root/name/py.name
                target.parent.mkdir(exist_ok=True)
                shutil.copyfile(py,target)
        env=dict(os.environ,CW_ENABLE_EXECUTION='0',CW_ENABLE_AGENTS='0',
                 CW_DISABLE_SYNC='1',CUDA_VISIBLE_DEVICES='',PYTHONPATH=str(root/'13_ops'))
        def run(*args):
            return subprocess.check_output([sys.executable,'-B',*args],cwd=root,
                                           env=env, timeout=60,text=True)
        controller='13_ops/cw.py'
        app='14_flow/app.py'
        run(controller,'init')
        marker=root/'experiments/example/progress.json'
        marker.parent.mkdir(parents=True,exist_ok=True)
        marker.write_text(json.dumps(dict(state='FINISHED',done=3,total=3)))
        run(controller,'snapshot')
        run(app,'sync')
        report=json.loads(run(app,'status'))
        assert report['plans']>=1 and report['jobs']==0 and not report['error'],report
        assert report['triage']['major']>=1,report
        run(controller,'snapshot')
        run(app,'sync')
        again=json.loads(run(app,'status'))
        assert again['plans']==report['plans'] and again['jobs']==0
        print('OK isolated discovery, review and restart',report)


if __name__=='__main__':
    verify()
