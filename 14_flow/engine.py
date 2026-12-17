"""Durable research workflow. Only explicit authorize() is capable of queue submission."""
import os
for key in ('LANGSMITH_TRACING','LANGCHAIN_TRACING','LANGCHAIN_TRACING_V2'):
    os.environ[key]='false'

import time,sqlite3,traceback,hashlib
from pathlib import Path
from typing import TypedDict
from contextlib import contextmanager,closing
from collections import defaultdict
from langgraph.graph import StateGraph,START,END
from langgraph.types import Command,interrupt
from langgraph.checkpoint.sqlite import SqliteSaver
import cw,roles,critic,outcomes,dispatch,revisions,scopes

# Invalidate derived work only when the analytical code changes. Never reissue a job.
VERSION=hashlib.sha256(b''.join(Path(m).read_bytes() for m in
    (__file__,roles.__file__,critic.__file__,scopes.__file__,outcomes.__file__))).hexdigest()[:16]


class Study(TypedDict,total=False):
    plan:dict
    context:dict
    hypotheses:list
    design:dict
    critique:dict
    review:str
    phase:str
    signals:list


def hypothesize(s):
    return {'hypotheses':roles.hypotheses(s['plan'],s['context'])}


def design(s):
    p,c,h=s['plan'],s['context'],s['hypotheses']
    h,d=scopes.refine(p,c,h,roles.design(p,c,h))
    return {'hypotheses':h,'design':d}


def inspect(s):
    p=s['plan']
    a=critic.audit(p,s['context'],s['hypotheses'],s['design'])
    hold=scopes.hold(p)
    if hold:
        a['blockers'].append(hold)
        a['verdict']='BLOCK'
    return {'critique':a,'review':p['state'],
            'phase':'BLOCKED' if a['verdict']=='BLOCK' else 'REVIEW'}


def human(s):
    p=s['plan']
    if p['state']=='PENDING':
        interrupt({'gate':'review','id':p['id'],'revision':p['revision']})
    # A resume token alone never authorizes anything. Reload the persisted decision.
    current=checked(p['id'],p['revision'])
    cw.need(current['state'] in ('RETURNED','APPROVED'),'Review required')
    report=inspect({**s,'plan':current})['critique']
    return {'review':current['state'],'critique':report,'phase':'RETURNED' if current['state']=='RETURNED'
            else 'BLOCKED' if report['verdict']=='BLOCK' else 'AUTHORIZATION'}


def observe(s):
    event=interrupt({'gate':'jobs','plan':s['plan']['id']})
    states=[x['status'] for x in event]
    phase=('RUNNING' if 'WAIT' in states else 'INVESTIGATE' if 'INVESTIGATE' in states
           else 'COMPLETE' if states else 'AUTHORIZATION')
    return {'signals':event,'phase':phase}


def build(saver):
    g=StateGraph(Study)
    for name,node in [('hypothesize',hypothesize),('design_study',design),
                      ('audit',inspect),('human',human),('observe',observe)]:
        g.add_node(name,node)
    for a,b in [(START,'hypothesize'),('hypothesize','design_study'),
                ('design_study','audit'),('audit','human'),('observe','observe')]:
        g.add_edge(a,b)
    g.add_conditional_edges('human',lambda s:'observe' if s['phase']=='AUTHORIZATION' else END)
    return g.compile(checkpointer=saver)


def root():
    path=cw.D/'cwflow'
    cw.need(not path.is_symlink(),'Unexpected workflow directory')
    path.mkdir(mode=0o700,exist_ok=True)
    return path


@contextmanager
def transaction():
    with cw.lock('cwflow'):
        db=root()/'state.sqlite'
        cw.need(not db.is_symlink(),'Unexpected database path')
        with closing(sqlite3.connect(db,timeout=20,check_same_thread=False)) as conn:
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA synchronous=FULL')
            yield build(SqliteSaver(conn))


def checked(i,rev):
    p=cw.read_small(cw.planfile(i))
    cw.need(p['id']==i=='P-'+rev[:10] and p['revision']==rev==cw.digest(p['body']),
            'Plan id or revision changed')
    return p


def context(p,curves,notes):
    body=p['body']
    return {'curves':curves if body.get('topic')=='external' else [],
            'notes':list(dict.fromkeys(body.get('reg_notes',[])+notes.get(p['id'],[]))),
            'feedback':body.get('feedback','')}


def analysis(p,jobs):
    rows=[]
    for job in jobs:
        rid=cw.safe_id(job['id'])
        if job.get('revision')!=p['revision']:
            result=dict(status='INVESTIGATE',summary='作业与计划版本不一致。',
                        findings=['需核对原始请求。'],next_steps=['暂停引用。'],metrics={})
        else:
            result=outcomes.analyze(job,cw.D/'runs'/rid)
        rows.append(dict(id=rid,state=job['state'],outcome=result))
    return rows


def advance(graph,p,c,jobs):
    # Review changes resume the *same* thread. A different scientific context
    # has its own history. Only transitions, not 5-second counters, become checkpoints.
    ident=VERSION+':'+p['revision']+':'+cw.digest(c)
    config={'configurable':{'thread_id':ident}}
    snap=graph.get_state(config)
    if not snap.values:
        graph.invoke({'plan':p,'context':c,'signals':[]},config)
        snap=graph.get_state(config)
    elif snap.next and not snap.interrupts:
        graph.invoke(None,config)
        snap=graph.get_state(config)
    if snap.next==('human',) and p['state']!='PENDING':
        graph.invoke(Command(resume={'review_recorded':True}),config)
        snap=graph.get_state(config)
    s=snap.values
    cw.need(s.get('review')==p['state'],'Checkpoint conflicts with Harness review')
    signals=[dict(id=j['id'],state=j['state'],status=j['outcome']['status']) for j in jobs]
    if snap.next==('observe',) and s.get('signals')!=signals:
        graph.invoke(Command(resume=signals),config)
        s=graph.get_state(config).values
    return dict(phase=s['phase'],hypotheses=s['hypotheses'],design=s['design'],
                unresolved=sum(x['status']=='INVESTIGATE' for x in signals),
                critique=s['critique'],jobs=jobs,thread=ident)


def records(which,broken):
    for f in sorted((cw.D/which).glob('*.json')):
        try:
            x=cw.read_small(f)
            cw.need(f.stem==cw.safe_id(x['id']) and isinstance(x['state'],str),'Invalid record')
            if which=='jobs':
                cw.safe_id(x['plan'])
            else:
                cw.need(isinstance(x['body'],dict) and isinstance(x['revision'],str)
                        and isinstance(x.get('parent',''),str),'Invalid plan')
            yield x
        except (ValueError,TypeError,KeyError,OSError,RecursionError) as exc:
            broken.append({'group':which,'id':f.stem[:96],'error':type(exc).__name__})


def sync():
    with transaction() as graph:
        snap=cw.load(cw.D/'snapshot.json',{})
        curves=snap.get('curves',[])
        notes=revisions.read_notes(cw)
        broken=[]
        plans=list(records('plans',broken))
        children={p['parent']:p['id'] for p in plans if p.get('parent')}
        jobs=defaultdict(list)
        for job in records('jobs',broken):
            jobs[job['plan']].append(job)
        items=[]
        for p in plans:
            i=p['id']
            row=dict(id=i,revision=p['revision'],title=p['body'].get('title',''),
                     review=p['state'],parent=p.get('parent',''),child=children.get(i,''),
                     error='',jobs=[],hypotheses=[],critique={},design={},notes=[],feedback='')
            try:
                checked(i,p['revision'])
                c=context(p,curves,notes)
                row.update(notes=c['notes'],feedback=c['feedback'])
                row.update(advance(graph,p,c,analysis(p,jobs[i])))
            except Exception as exc:
                traceback.print_exc()
                row.update(phase='ERROR',error='流程核对失败，请查看服务器记录。'+type(exc).__name__)
            items.append(row)
        orphan=sorted(set(jobs)-{p['id'] for p in plans})
        result=dict(ts=time.time(),version=VERSION,items=items,orphan_jobs=orphan)
        if broken or orphan or any(x['phase']=='ERROR' for x in items):
            result.update(error='存在异常或未关联记录，当前流程仅供查阅。',invalid=broken)
        path=root()/'view.json'
        try:
            old=cw.load(path,{})
            old['ts']=result['ts']
        except (TypeError,ValueError):
            old={}
        if old!=result:
            cw.save(path,result)
        else:
            os.utime(path,follow_symlinks=False)
        return result


def validate(i,rev):
    cw.need(not cw.load(root()/'view.json',{}).get('error'),'Incomplete workflow snapshot')
    p=checked(i,rev)
    c=context(p,cw.load(cw.D/'snapshot.json',{}).get('curves',[]),revisions.read_notes(cw))
    s=dict(plan=p,context=c)
    s.update(hypothesize(s))
    s.update(design(s))
    cw.need(inspect(s)['critique']['verdict']=='REVIEW','Scientific preflight blocked')
    return p


def review(i,revision,decision):
    with cw.lock('cwflow'):
        if decision=='approve':
            validate(i,revision)
        else:
            checked(i,revision)
        # cw.review takes the original database lock and rechecks revision.
        return cw.review(i,revision,decision)


def authorize(request):
    """Separate operator command. Daemon, stream, REG and browser cannot invoke this."""
    with cw.lock('cwflow'):
        p=validate(request['plan'],request['revision'])
        cw.need(p['state']=='APPROVED','No plan approval')
        if p['body'].get('topic') in ('restricted','external'):
            raise ValueError('Separate eligibility or protocol gate required')
        receipt=dispatch.enqueue(cw,request)
        if not receipt['reused']:
            cw.log('flow_handoff',id=receipt['id'],request_digest=cw.digest(request))
        return receipt
