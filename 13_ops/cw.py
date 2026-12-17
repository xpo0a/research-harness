"""Portable research controller. No executable instructions are read from monitored directories."""
import argparse,hashlib,json,math,os,re,sys,subprocess,time,traceback,uuid
from pathlib import Path as P
from contextlib import contextmanager
import psutil
from resource_local import sample,fit
from research import digest,suggest
H=P(__file__).resolve().parents[1]
D=H/'runtime'
O=H/'13_ops'
os.umask(0o077)
ID=re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}')
def need(ok,why):
    if not ok:raise ValueError(why)
def load(f,default=None):
    try:return json.loads(f.read_bytes())
    except FileNotFoundError:
        if default is not None:return default
        raise
def save(f,a):
    tmp=f.with_suffix('.'+uuid.uuid4().hex+'.tmp')
    with tmp.open('x',encoding='utf8') as w:
        json.dump(a,w,ensure_ascii=False,allow_nan=False);w.flush();os.fsync(w.fileno())
    tmp.replace(f)
def log(name,**data):
    p=D/'events.jsonl'
    if p.exists() and p.stat().st_size>5_000_000:p.replace(D/'events.prev.jsonl')
    with p.open('a',encoding='utf8') as w:w.write(json.dumps(dict(ts=time.time(),event=name,**data),ensure_ascii=False)+'\n')
@contextmanager
def lock(name,nowait=False):
    import fcntl  # Runtime controller is Linux-only.
    with (D/(name+'.lock')).open('a') as f:
        fcntl.flock(f,fcntl.LOCK_EX|(fcntl.LOCK_NB if nowait else 0))
        yield
def setup():
    for f in [D,D/'plans',D/'jobs',D/'runs',H/'experiments']:f.mkdir(mode=0o700,exist_ok=True)
def safe_id(s):
    need(ID.fullmatch(s),'Invalid ID');return s
def planfile(i):return D/'plans'/(safe_id(i)+'.json')
def jobfile(i):return D/'jobs'/(safe_id(i)+'.json')
def allitems(which):return [load(f) for f in sorted((D/which).glob('*.json'))]
def review(i,rev,decision):
    with lock('db'):
        f=planfile(i);p=load(f)
        need(i=='P-'+rev[:10] and p['id']==i and p['state']=='PENDING' and decision in ('approve','return'),'Not pending')
        need(p['revision']==rev==digest(p['body']),'Review version changed')
        p.update(state='APPROVED' if decision=='approve' else 'RETURNED',reviewed=time.time())
        save(f,p);log('review',id=i,state=p['state'],revision=rev)
        return p['state']
def checked_plan(i,rev):
    p=load(planfile(i))
    need(i=='P-'+rev[:10] and p['id']==i and p['state']=='APPROVED' and p['revision']==rev==digest(p['body']),'No review for this exact version')
def script(name):
    safe_id(name);p=O/'programs'/name
    need(p.is_file() and not p.is_symlink() and p.suffix=='.py' and p.resolve().parent==(O/'programs').resolve(),'Require an installed local Python entry point')
    return p
def execution_enabled():
    return sys.platform.startswith('linux') and os.getenv('CW_ENABLE_EXECUTION') == '1'

def submit(a):
    need(execution_enabled(), 'Execution disabled')
    with lock('db'):
        checked_plan(a.plan,a.revision)
        src=script(a.program)
        need(0<=a.cores<=128 and 0<=a.gpus<=2 and a.ram>0 and 0<=a.vram<=80 and (not a.gpus or a.vram>0),'Invalid request')
        need(a.total>0 and a.timeout>=30 and a.stall>=15,'Invalid time/count bound')
        hw=sample(H)
        need(a.cores<max(hw['limit'],2) and a.gpus<=len(hw['gpus']),'Request exceeds visible hardware')
        need(not jobfile(a.id).exists() and not (D/'runs'/a.id).exists(),'Use a new run ID')
        req=dict(id=a.id,plan=a.plan,revision=a.revision,program=a.program,sha=hashlib.sha256(src.read_bytes()).hexdigest(),
            args=a.arguments,cores=a.cores,gpus=a.gpus,ram=a.ram,vram=a.vram,total=a.total,timeout=a.timeout,stall=a.stall,
            state='QUEUED',queued=time.time())
        save(jobfile(a.id),req);log('queued',id=a.id)
def match_pid(j):
    try:return abs(psutil.Process(j['pid']).create_time()-j['birth'])<0.01 and psutil.Process(j['pid']).status()!=psutil.STATUS_ZOMBIE
    except (psutil.Error,KeyError):return False
def live_group(j):
    if 'pid' not in j:return False
    try:os.killpg(j['pid'],0);return True
    except ProcessLookupError:return False
def launch(j,allocation):
    need(execution_enabled(), 'Execution disabled')
    checked_plan(j['plan'],j['revision'])
    src=script(j['program'])
    need(hashlib.sha256(src.read_bytes()).hexdigest()==j['sha'],'Entry point changed')
    wd=D/'runs'/j['id'];wd.mkdir()
    save(wd/'request.json',j)
    j.update(state='STARTING',allocation=allocation,started=time.time());save(jobfile(j['id']),j)
    env={k:os.environ[k] for k in ('PATH','LANG','LC_ALL','HOME','TMPDIR','LD_LIBRARY_PATH') if k in os.environ}
    env.update(CUDA_VISIBLE_DEVICES=','.join(allocation['gpu']),CW_RUN_DIR=str(wd),CW_TOTAL=str(j['total']),
               CW_PROGRESS=str(wd/'progress.json'),CW_RUN_ID=j['id'],PYTHONUNBUFFERED='1')
    for key in ['OMP_NUM_THREADS','MKL_NUM_THREADS','OPENBLAS_NUM_THREADS','NUMEXPR_NUM_THREADS']:env[key]=str(len(allocation['cpu']))
    with (wd/'output.log').open('xb') as output:
        p=subprocess.Popen(['taskset','-c',','.join(map(str,allocation['cpu'])),sys.executable,'-B',str(src),*j['args']],
           cwd=wd,stdout=output,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,env=env,start_new_session=True)
    j.update(pid=p.pid,state='RUNNING',birth=psutil.Process(p.pid).create_time())
    save(jobfile(j['id']),j);log('started',id=j['id'],allocation=allocation)
    return p
def read_small(f):
    if f.is_symlink() or not f.is_file() or f.stat().st_size>1048576:raise ValueError('missing/large/symlink status')
    data=load(f);need(isinstance(data,dict),'malformed status')
    return data
def number(d,names):
    for k in names:
        v=d.get(k)
        if type(v) in (int,float) and math.isfinite(v) and v==int(v):return int(v)
    return None
def progress(f):
    d=read_small(f)
    a=number(d,['completed','done','finished','processed','current','step','epoch'])
    b=number(d,['total','total_tasks','steps','max_steps','epochs'])
    if a is None and all(number(d,[k]) is not None for k in ('verified_new','reused')):a=int(d['verified_new']+d['reused'])
    state=str(d.get('state',d.get('status','UNKNOWN'))).upper()
    state={'SUCCESS':'FINISHED','COMPLETED':'FINISHED','COMPLETE':'FINISHED','DONE':'FINISHED','PASS':'FINISHED',
        'ERROR':'FAILED','ACTIVE':'RUNNING','IN_PROGRESS':'RUNNING','PENDING':'QUEUED','CANCELLED':'STOPPED'}.get(state,state)
    if state not in ('FINISHED','FAILED','RUNNING','STOPPED','QUEUED'):state='UNKNOWN'
    alerts=[]
    if (a is not None and a<0) or (b is not None and (b<1 or a is not None and a>b)):alerts.append('计数越界')
    if state=='FINISHED' and b is not None and a!=b:alerts.append('结束计数不完整')
    if d.get('deviation') or d.get('checks_passed') is False:alerts.append('实验报告偏差或检查失败')
    if any(number(d,[name]) not in (0,None) for name in ('difference_count','independent_difference_count','failed_count','errors')):alerts.append('失败或差异计数非零')
    return dict(done=a,total=b,state=state,alerts=alerts,updated=f.stat().st_mtime)
def observe(j,prev,f,managed):
    if f is None:return j
    try:
        q=progress(f)
        if q['done'] is not None and prev.get('done') is not None and q['done']<prev['done']:q['alerts'].append('进度回退')
        if q['total'] is not None and prev.get('total') not in (None,q['total']):q['alerts'].append('任务总数变化')
        if q['state']=='FAILED':q['alerts'].append('实验自报失败')
        for warning in ('进度回退','任务总数变化','实验自报失败','实验报告偏差或检查失败','失败或差异计数非零','计数越界'):
            if warning in prev.get('alerts',[]) and warning not in q['alerts']:q['alerts'].append(warning)
        if managed:
            if q['total'] not in (None,j['total']):q['alerts'].append('偏离提交总数')
            q.pop('state');q.pop('total')
        j.update(q)
    except (OSError,ValueError,TypeError):
        j.update(alerts=['状态文件无法读取'],updated=prev.get('updated',0))
    return j
def dispatch(procs,hw):
    jobs=allitems('jobs');held=[];queue=[]
    for j in jobs:
        i=j['id'];wd=D/'runs'/i
        if not execution_enabled():continue
        if j['state']=='STARTING':
            j.update(state='UNKNOWN',alerts=['启动被中断，需人工确认']);save(jobfile(i),j)
        if j['state']=='RUNNING':
            p=procs.get(i)
            old=j.copy();f=wd/'progress.json'
            observe(j,old,f if f.exists() else None,True)
            if p is not None:rc=p.poll()
            else:rc=None
            if (rc is not None or not match_pid(j)) and not live_group(j):
                ok=rc==0 and j.get('done')==j['total'] and not j.get('alerts')
                j.update(state=('FINISHED' if ok else 'UNVERIFIED' if rc in (None,0) else 'FAILED'),exit_code=rc,ended=time.time())
                procs.pop(i,None);log('exited',id=i,status=j['state'],exit_code=rc)
            if j!=old:save(jobfile(i),j)
        if j['state']=='QUEUED':queue.append(j)
        if j['state'] in ('STARTING','RUNNING','UNKNOWN'):held.append(j['allocation'])
    if queue and execution_enabled():
        allocations=fit(hw,held,queue)
        for j in queue:
            if j['id'] not in allocations:continue
            try:procs[j['id']]=launch(j,allocations[j['id']])
            except Exception as e:
                j.update(state='UNKNOWN' if 'allocation' in j else 'BLOCKED',alerts=['启动失败或依赖变化 '+type(e).__name__])
                save(jobfile(j['id']),j);log('launch_failed',id=j['id'])
    return [{k:v for k,v in j.items() if k not in ('args','sha','revision')}|{'scope':'MANAGED','kind':'managed'} for j in jobs]
MARKERS=['progress.json','PROGRESS.json','status.json','STATUS.json','experiment.json','EXPERIMENT.json','run.json','final_summary.json','FINAL_SUMMARY.json','summary.json','SUMMARY.json','run.sh','train.py']
def roots():
    return {'INBOX':H/'experiments'}
def discover(deep):
    # The first census records old files without turning completed runs back into new jobs.
    db=load(D/'discovery.json',{'baseline':{},'runs':{},'seeded':False})
    last=db['baseline'];seen=db['runs'];updated=False
    missing=[]
    for key,root in roots().items():
        if root.is_symlink() or not root.is_dir():missing.append(key);continue
        for base,dirs,files in os.walk(root):
            loc=P(base);depth=len(loc.relative_to(root).parts)
            dirs[:]=[n for n in dirs if not n.startswith('.') and n not in ('__pycache__','site-packages','node_modules','clean_venv') and not (loc/n).is_symlink()]
            if not depth:continue
            if not deep:dirs[:]=[]
            names=set(files);markers=[n for n in MARKERS if n in names and not (loc/n).is_symlink()]
            rel=key+'/'+str(loc.relative_to(root))
            if not markers and depth!=1:continue
            stamp='-'
            if markers:
                try:stamp=','.join(n+str((loc/n).stat().st_mtime_ns) for n in markers)
                except FileNotFoundError:continue
            old=last.get(rel)
            if old==stamp:continue
            last[rel]=stamp;updated=True
            if rel in seen:continue
            if key!='INBOX' and not db['seeded']:continue
            if depth>1 and not markers:continue
            if old is not None and not markers:continue
            s={'id':re.sub('[^a-zA-Z0-9_.-]','_',loc.name)[:56]+'-'+digest(rel)[:10],
                'path':str(loc),'scope':'EXTERNAL','kind':'observed','registered':time.time()}
            seen[rel]=s;log('discovered',id=s['id'])
    if deep:db['seeded']=True;db['last_deep']=time.time()
    if updated or deep:save(D/'discovery.json',db)
    return seen,missing
def external(seen,prev):
    runs=[]
    for s in seen.values():
        loc=P(s['path']);old=prev.get(s['id'],{})
        j=dict(s,state='DISCOVERED')
        if not loc.is_dir() or loc.is_symlink():j.update(state='MISSING',alerts=['已登记目录缺失或路径改变'])
        else:
            files=[loc/n for n in MARKERS if n.endswith('.json') and (loc/n).is_file()]
            if files:
                f=next((f for f in files if f.name.lower() in ('progress.json','status.json')),files[0])
                observe(j,old,f,False)
            elif old.get('updated'):j.update(state='UNKNOWN',alerts=['进度文件缺失'])
            if old.get('state') in ('RUNNING','FINISHED','FAILED') and j['state'] not in (old['state'],'FINISHED','FAILED','STOPPED'):
                j.setdefault('alerts',[]).append('状态逆转或丢失')
        runs.append(j)
    return runs
def tick(procs,deep):
    seen,missing=discover(deep)
    prev={r['id']:r for r in load(D/'snapshot.json',{}).get('runs',[])}
    ext=external(seen,prev)
    hw=sample(H)
    with lock('db'):
        jobs=dispatch(procs,hw)
        curves=[]
        plans=allitems('plans');known={p['body']['source'] for p in plans}
        for p in suggest([],jobs+ext,curves):
            if p['body']['source'] in known:continue
            p['created']=time.time();save(planfile(p['id']),p);plans.append(p);known.add(p['body']['source']);log('proposal',id=p['id'])
    runs=jobs+ext
    for r in runs:
        prior=prev.get(r['id'],{})
        if not r.get('historical'):
            if prior.get('state')!=r['state']:log('transition',id=r['id'],state=r['state'])
            r['advanced']=prior.get('advanced',time.time()) if prior.get('done')==r.get('done') and prior.get('state')==r['state'] else time.time()
            if r['state']=='RUNNING' and prior.get('done') and r.get('done') and r['done']>prior['done'] and r.get('total'):
                r['eta_s']=round((r['total']-r['done'])*(time.time()-prior['advanced'])/(r['done']-prior['done']))
            elif 'eta_s' in prior and r['state']=='RUNNING':r['eta_s']=prior['eta_s']
    save(D/'snapshot.json',dict(ts=time.time(),runs=runs,hw=hw,missing_roots=missing,plans=plans,curves=curves))
def issues(s,now):
    out={}
    def alert(i,msg):out[i]=msg
    if now-s.get('ts',0)>60:alert('collector','采集器超过 60 秒没有心跳')
    if s.get('hw',{}).get('gpu_error'):alert('gpu','无法读取 GPU，暂停新 GPU 分配')
    for k in s.get('missing_roots',[]):alert('root:'+k,'实验根不可用 '+k)
    for r in s.get('runs',[]):
        i=r['id'];state=r['state']
        for a in r.get('alerts',[]):alert(i+':'+a,i+' · '+a)
        if state in ('UNVERIFIED','BLOCKED','FAILED') and not r.get('historical'):alert(i+':'+state,i+' · '+state)
        if state=='RUNNING':
            if now-r.get('advanced',now)>r.get('stall',900):alert(i+':stall',i+' · 超过设定时限无进展')
            if r.get('started') and now-r['started']>r.get('timeout',86400):alert(i+':timeout',i+' · 已超过预计运行上限')
            if r.get('kind')=='managed' and not match_pid(r):alert(i+':pid',i+' · 主进程已退出或无法确认')
    return out
def watchdog():
    now=time.time();s=load(D/'snapshot.json',{});new=issues(s,now)
    old=load(D/'watch.json',{});prior=old.get('active',{})
    active={k:prior.get(k,dict(text=v,since=now)) for k,v in new.items()}
    recent=old.get('recent',[])
    for k in active.keys()-prior.keys():
        recent.append(active[k]);log('alert',message=active[k]['text'])
    for k in prior.keys()-active.keys():log('clear',key=k)
    save(D/'watch.json',dict(ts=now,active=active,recent=recent[-30:]))
def daemon(mode):
    with lock(mode,True):
        procs={};sweep=0;boot=time.time()
        while True:
            start=time.time()
            try:
                if mode=='guard':
                    if (D/'snapshot.json').exists() or start-boot>60:watchdog()
                else:
                    tick(procs,start>=sweep)
                    if start>=sweep:sweep=time.time()+60
            except Exception:
                traceback.print_exc();log('loop_error',mode=mode)
            time.sleep(max(.5,5-(time.time()-start)))
def public():
    s=load(D/'snapshot.json',{});s['watch']=load(D/'watch.json',{})
    s['remote_clock']=time.time()
    for r in s.get('runs',[]):r.pop('path',None)
    return s
def main():
    setup()
    parser=argparse.ArgumentParser()
    sub=parser.add_subparsers(dest='cmd',required=True)
    for c in ('init','snapshot','controller','guard','stream','status','plans'):
        sub.add_parser(c)
    a=parser.parse_args()
    if a.cmd=='init':
        print('Ready:', D)
    elif a.cmd=='snapshot':
        # One-shot collection must never launch a detached worker.
        os.environ.pop('CW_ENABLE_EXECUTION',None)
        with lock('controller',True),lock('guard',True):
            tick({},True)
            watchdog()
    elif a.cmd in ('controller','guard'):daemon(a.cmd)
    elif a.cmd=='stream':
        while True:
            print(json.dumps(public(),ensure_ascii=False),flush=True);time.sleep(5)
    elif a.cmd=='status':print(json.dumps(public(),ensure_ascii=False,indent=2))
    elif a.cmd=='plans':print(json.dumps(allitems('plans'),ensure_ascii=False,indent=2))
if __name__=='__main__':main()
