"""Public operations. Only a local operator can invoke authorize; the web bridge has no such route."""
import argparse,json,time,sys,os,traceback
from pathlib import Path
from collections import Counter
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'13_ops'))
import cw
import revisions
import triage
import council

def view():
    try:
        path=cw.D/'cwflow/view.json'
        with path.open('rb') as f:
            return dict(json.load(f),ts=os.fstat(f.fileno()).st_mtime)
    except (ValueError,OSError):
        return {'ts':0,'items':[],'error':'尚无可用的工作流快照'}

def emit(x):
    print(json.dumps(x,ensure_ascii=False,allow_nan=False,separators=(',',':')),flush=True)


def payload(fields):
    raw=sys.stdin.buffer.readline(2**20+1)
    if len(raw)>2**20:
        raise ValueError('Payload too large')
    obj=json.loads(raw)
    cw.need(type(obj) is dict and set(obj)==set(fields),'Unexpected fields')
    return obj


def summary(v):
    return {'ts':v['ts'],'version':v.get('version'),'plans':len(v['items']),
            'phases':Counter(x['phase'] for x in v['items']),
            'jobs':sum(len(x['jobs']) for x in v['items']),
            'orphan_jobs':v.get('orphan_jobs',[]),'error':v.get('error','')}


def dashboard():
    data = cw.public()
    state = view()
    try:
        result = triage.project(cw, data, state)
        import evidence_feed
        result['evidence'] = evidence_feed.read(cw.H)
        if os.getenv('CW_ENABLE_AGENTS') == '1':
            result['council'] = council.panel(cw, result)
        else:
            result['council'] = dict(status='OFFLINE', reviews=[], error='尚未启用外部评审服务。',
                directive=council.ORDER['directive'], execution=dict(status='WAITING', summary='仅本机规则核查。', at=0),
                version='1', cohort=None)
        return result
    except (ValueError, TypeError, KeyError, OSError, AttributeError, RecursionError):
        # A broken or stale frame must not enable actions or hide existing failures.
        return dict(data, flow=dict(state, error=state.get('error') or '等待完整的评审与作业快照。'))


def main():
    cli=argparse.ArgumentParser()
    sub=cli.add_subparsers(dest='op',required=True)
    for op in ('stream','daemon','sync','status','triage','council-status','council-retry','notes','review','revise'):
        sub.add_parser(op)
    sub.add_parser('advise').add_argument('plan')
    gate=sub.add_parser('authorize')
    gate.add_argument('--request',type=Path,required=True)
    gate.add_argument('--confirm-digest',required=True)
    args=cli.parse_args()
    if args.op=='stream':
        while True:
            emit(dashboard())
            time.sleep(5)
    if args.op=='status':
        frame=dashboard()
        emit(dict(summary(frame['flow']),triage=frame.get('triage')))
        return
    if args.op=='triage':
        cw.need(payload(['scope'])['scope']=='routine','Routine scope required')
        counts=triage.reconcile(cw,view)
        emit(dict(ok=True,**{k:counts[k] for k in ('verified','major','new','pending')}))
        return
    if args.op in ('council-retry','authorize'):
        cw.need(os.getenv('CW_ENABLE_AGENTS') == '1','Agent transport disabled')
    if args.op in ('council-status','council-retry'):
        frame=dashboard()
        cw.need(frame.get('triage'),'No valid frame')
        if args.op=='council-retry':
            council.run(cw,frame,retry=True)
            frame=dashboard()
        emit(frame['council'])
        return
    if args.op=='notes':
        revisions.receive(cw,payload(['notes'])['notes'])
        emit({'ok':True})
        return
    if args.op=='revise':
        data=payload(['id','revision','feedback'])
        p=revisions.revise(cw,data['id'],data['revision'],data['feedback'])
        emit({'ok':True,'id':p['id']})
        return
    import engine
    if args.op=='review':
        data=payload(['id','revision','decision'])
        frame=dashboard()
        cw.need(frame.get('triage') and any(p['id']==data['id'] and p['revision']==data['revision']
                and p.get('agent_review',{}).get('kind')=='MAJOR' for p in frame['plans']),
                'Only major decisions may be submitted')
        engine.review(data['id'],data['revision'],data['decision'])
        emit({'ok':True,'id':data['id']})
    elif args.op=='advise':
        from advisor import advise
        plan=cw.read_small(cw.planfile(args.plan))
        engine.checked(args.plan,plan['revision'])
        item=next(i for i in view()['items'] if i['id']==args.plan and i['revision']==plan['revision'])
        result=advise(plan,{},item['hypotheses'],item['design'],item['critique'])
        emit(result or {'disabled':True})
    elif args.op=='authorize':
        # Digest is of the exact request bytes, independently reviewed by the operator.
        import hashlib
        cw.need(args.request.is_file() and not args.request.is_symlink()
                and args.request.stat().st_size<=65536,'Invalid request file')
        raw=args.request.read_bytes()
        cw.need(hashlib.sha256(raw).hexdigest()==args.confirm_digest,'Request digest mismatch')
        for stamp in (cw.D/'snapshot.json',cw.D/'watch.json'):
            cw.need(-5<=time.time()-cw.load(stamp)['ts']<35,'Harness heartbeat missing')
        # Model output cannot supply or modify a request. The bound order is the only input.
        import codex_order, rolecli
        emit(codex_order.execute(cw, engine, raw, args.confirm_digest, rolecli.ask))
    elif args.op=='sync':
        stats=summary(engine.sync())
        stats['triage']=triage.reconcile(cw,view)
        emit(stats)
    elif args.op=='daemon':
        from concurrent.futures import ThreadPoolExecutor
        with cw.lock('flow-daemon',True), ThreadPoolExecutor(max_workers=1) as broker:
            work=None
            last=None
            while True:
                before=time.monotonic()
                try:
                    stats=summary(engine.sync())
                    stats['triage']=triage.reconcile(cw,view)
                    if work is not None and work.done():
                        done,work=work,None
                        done.result()
                    if work is None and (stats['triage']['major'] or stats['triage']['verified']):
                        frame=dashboard()
                        if frame.get('triage') and frame['council']['status'] in ('RUNNING','PARTIAL'):
                            work=broker.submit(council.run,cw,frame)
                    if stats['phases']!=last or stats['triage']['new']:
                        emit(stats)
                        last=stats['phases']
                except Exception:
                    traceback.print_exc()
                time.sleep(max(2,10-time.monotonic()+before))


if __name__=='__main__':
    try:
        main()
    except BrokenPipeError:
        os._exit(0)
    except Exception as exc:
        print('CW flow rejected operation:',type(exc).__name__,str(exc)[:180],file=sys.stderr)
        sys.exit(1)
