"""Only the controller issues work. Neither role can write plans or release jobs."""
import concurrent.futures
import json
import re
import time


# Change only here, as a controller release. No dynamic prompt, command, or policy from the UI.
ORDER = {
    'id': 'REVIEW-01',
    'directive': '核查异常与准入条件，整理作业缺口。方向、进度和结论由你决定。',
    'agy': 'REVIEW_RISKS', 'codex': 'RECONCILE_COUNTS',
    'authority': 'ADVISORY_ONLY', 'max_batch': 12
}
RESULTS = ('HOLD', 'ESCALATE', 'SUGGEST', 'CLEAR')
RISK = {'FAILURE': '作业失败', 'GATE': '准入受阻', 'CHANGE': '方案或依据待核'}


def _require(test):
    if not test:
        raise ValueError('Invalid controller payload')


def _schema(fields):
    def obj(properties):
        return {'type':'object','additionalProperties':False,
                'properties':properties,'required':list(properties)}
    return obj({'items':{'type':'array','items':obj({'ref':{'type':'string'},**fields})}})


AGY_SCHEMA = _schema({'result':{'type':'string','enum':list(RESULTS)},'reason':{'type':'string'}})
CODEX_SCHEMA = _schema({'gap':{'type':'integer'}})


def _tasks(cw, frame):
    """Export no names, free text, paths, private IDs, scientific measurements or notes."""
    _require(frame.get('triage',{}).get('version') and not frame['flow'].get('error'))
    runs = {r['id']:r for r in frame['runs']}
    context = {row.get('id'): [row.get('notes'),row.get('feedback')]
               for row in frame['flow']['items']}
    sources = {j['id']:row for row in frame['flow']['items'] for j in row['jobs']}
    for p in sorted(frame['plans'], key=lambda p:p['id']):
        if p.get('agent_review',{}).get('kind') != 'MAJOR' or p['state'] != 'PENDING':
            continue
        i, rev, body = p['id'], p['revision'], p['body']
        _require(re.fullmatch(r'[0-9a-f]{64}',rev) and i=='P-'+rev[:10] and cw.digest(body)==rev)
        run_id = body.get('source','')
        run = runs.get(run_id, {})
        gate = sources.get(run_id,{}).get('phase')=='BLOCKED'
        risk = 'GATE' if gate else 'FAILURE' if run.get('state')=='FAILED' else 'CHANGE'
        done,total = run.get('done'),run.get('total')
        if not (type(done) is int and type(total) is int and 0<=done<=total<=10**10):
            done,total = None,None
        fact = {'risk':risk,'done':done,'total':total,'gate':gate}
        token = [ORDER,rev,fact,p['agent_review']['reason']]
        for pid in (i,sources.get(run_id,{}).get('id')):
            if any(context.get(pid,())):
                token.append(cw.digest(context[pid]))
        key = cw.digest(token)
        yield dict(id=i, revision=rev, fact=fact, key=key)


def _cohort(cw, frame):
    # A separate group opinion never substitutes for individual receipts.
    members=sorted((p['id'],p['revision'],p['agent_review']['at']) for p in frame['plans']
                   if p.get('state')=='AGENT_VERIFIED' and p.get('agent_review',{}).get('kind')=='AUTO')
    if not members:
        return None
    count=len(members)
    _require(count==frame['triage']['verified'])
    return {'key':cw.digest(['ROUTINE-SUMMARY-1',members]),
            'fact':dict(risk='ROUTINE',total=count,done=count,gate=False)}


def _ask(role, batch, ask):
    public = [{'ref':str(n+1),**entry['fact']} for n,entry in enumerate(batch)]
    if role=='agy':
        spec=AGY_SCHEMA
        task=('作为只读评审员，仅建议。逐项复核匿名任务的进度及准入风险。'
              'FAILURE 表示作业失败，GATE 表示原计划准入受阻，CHANGE 表示方案或凭据需核对。'
              '结果为 HOLD 建议暂缓、ESCALATE 交上级、SUGGEST 建议调整、CLEAR 未见异议。'
              '每项 reason 用一句简体中文解释理由，建议不超过45字，不猜测根因，不宣称通过或已执行。')
    else:
        _require(role=='codex')
        spec=CODEX_SCHEMA
        task=('执行总控下发的缺口对账，逐项计算 gap=total-done。缺少任一计数时填 -1。'
              '只提交对账表，禁止改动任何计划。')
    if role=='agy' and batch[0]['fact']['risk']=='ROUTINE':
        task=('只复核普通项的汇总，不推定科研通过。total 是当前归档卡数，done 是其中版本一致、'
              '作业正常结束、计数齐全且无该作业告警的卡数。请评审本批是否适合仅作元数据归档。'
              '结果为 CLEAR 未见异议、SUGGEST 建议调整、HOLD 建议暂缓、ESCALATE 交上级。'
              '用一句简短中文解释 reason，明确独立科学验收另计。保留字符串 ref。')
    prompt=task+'不使用工具、不访问文件、不生成命令。保留每条 ref 字符串，只返回符合指定 JSON Schema 的对象。输入 '+json.dumps(public,separators=(',',':'))
    res=ask(role,prompt,spec)
    _require(type(res) is dict and set(res)=={'items'} and type(res['items']) is list
             and len(res['items'])==len(public))
    out={}
    for r in res['items']:
        _require(type(r) is dict and set(r)==set(spec['properties']['items']['items']['required']))
        ref=r['ref']
        _require(type(ref) is str and ref not in out and ref in {p['ref'] for p in public})
        src=public[int(ref)-1]
        if role=='agy':
            reason=r['reason']
            _require(r['result'] in RESULTS and type(reason) is str and 2<=len(reason.strip())<=160
                     and reason.isprintable() and not re.search(r'https?://|[<>\\`]|[A-Za-z]:/|[\w.-]+@',reason))
            out[ref]={'result':r['result'],'reason':reason.strip()}
        else:
            expected=-1 if src['total'] is None else src['total']-src['done']
            _require(type(r['gap']) is int and r['gap']==expected)
            out[ref]={'gap':expected}
    return [out[p['ref']] for p in public]


def _dir(cw):
    d=cw.D/'cwflow'/'council'
    _require(not d.parent.is_symlink() and not d.is_symlink())
    return d


def _receipt(cw,task,role):
    path=_dir(cw)/(task['key']+'.'+role+'.json')
    _require(not path.is_symlink())
    if not path.exists():
        return path, {}
    rec=cw.read_small(path)
    _require(rec['order']==ORDER['id'] and rec['role']==role and rec['task']==task
             and rec.get('status') in ('DONE','RUNNING','FAILED'))
    if rec['status']=='RUNNING' and time.time()-rec['at']>210:
        rec=dict(rec,status='FAILED')
    if rec['status']=='DONE':
        _require(rec['seal']==cw.digest([task,role,rec['output'],rec['at']]))
    return path,rec


def _work(cw, tasks, role, ask, retry):
    pending=[]
    for t in tasks:
        path,rec=_receipt(cw,t,role)
        if rec and (rec['status']!='FAILED' or not (retry or
                    (rec['attempt']<2 and time.time()-rec['at']>90))):
            continue
        pending.append((t,path,rec.get('attempt',0)+1))
        if len(pending)>=ORDER['max_batch']:
            break
    if not pending:
        return
    def record(t,path,n,status,output=None):
        at=time.time()
        cw.save(path,dict(task=t,order=ORDER['id'],role=role,at=at,attempt=n,status=status,
                          output=output,seal=cw.digest([t,role,output,at])))
    for row in pending:
        record(*row,'RUNNING')
    try:
        results=_ask(role,[r[0] for r in pending],ask)
    except Exception as exc:
        # Store no provider log, raw response, prompt, account or path.
        print('council',role,'rejected',type(exc).__name__,flush=True)
        for row in pending:
            record(*row,'FAILED')
        return
    for row,result in zip(pending,results):
        record(*row,'DONE',result)


def deferred(frame):
    return {p['id'] for p in frame['plans'] if p.get('agent_review', {}).get('paused_since')}


def run(cw, frame, ask=None, retry=False):
    """One event-driven batch per role. Only confirmed operator retries override the retry cap."""
    if ask is None:
        from rolecli import ask
    with cw.lock('council',True):
        _dir(cw).mkdir(mode=0o700,exist_ok=True)
        paused=deferred(frame)
        tasks=[t for t in _tasks(cw,frame) if t['id'] not in paused]
        batch=_cohort(cw,frame)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            work=[pool.submit(_work,cw,tasks,role,ask,retry) for role in ('agy','codex')]
            for f in work:
                f.result()
        if batch:
            # Coalesce bursts. Never block a major review or rerun an unchanged batch.
            stamp=_dir(cw)/'last-batch.json'
            _require(not stamp.is_symlink())
            last=cw.read_small(stamp) if stamp.exists() else {}
            if retry or last.get('key')==batch['key'] or time.time()-last.get('at',0)>=180:
                if last.get('key')!=batch['key']:
                    cw.save(stamp,{'key':batch['key'],'at':time.time()})
                _work(cw,[batch],'agy',ask,retry)


def panel(cw, frame):
    reviews=[]
    cohort=None
    counts=[]
    stamps=[]
    states={'agy':[],'codex':[]}
    try:
        paused=deferred(frame)
        for task in _tasks(cw,frame):
            for role in states:
                _,record=_receipt(cw,task,role)
                state=record.get('status','WAITING')
                if task['id'] in paused and state!='DONE':
                    continue
                states[role].append(state)
                if state!='DONE':
                    continue
                result=record['output']
                if role=='agy':
                    reviews.append(dict(id=task['id'],revision=task['revision'],
                                        subject=RISK[task['fact']['risk']]+' · '+task['id'],
                                        at=record['at'],result=result['result'],reason=result['reason']))
                else:
                    counts.append(result['gap'])
                    stamps.append(record['at'])
        batch=_cohort(cw,frame)
        if batch:
            _,rec=_receipt(cw,batch,'agy')
            states['agy'].append(rec.get('status','WAITING'))
            if rec.get('status')=='DONE':
                cohort=dict(at=rec['at'],count=batch['fact']['total'],result=rec['output']['result'],
                            reason=rec['output']['reason'])
        both=states['agy']+states['codex']
        status='PARTIAL' if 'FAILED' in both else 'RUNNING' if any(s!='DONE' for s in both) else 'READY'
        codes=states['codex']
        ex=('FAILED' if 'FAILED' in codes else 'RUNNING' if 'RUNNING' in codes
            else 'WAITING' if not codes or 'WAITING' in codes else 'DONE')
        summary=(f'已对账 {len(counts)} 项，{sum(n>0 for n in counts)} 项存在计数缺口。'
                 if counts else '等待总控下发对账任务。')
        if any(n<0 for n in counts):
            summary+=f'{counts.count(-1)} 项缺少计数。'
        error='部分任务未返回有效结果，已保留人工评审。' if status=='PARTIAL' else ''
    except (KeyError,AttributeError,ValueError,TypeError,OSError,RecursionError):
        status,ex,summary,reviews,error='OFFLINE','WAITING','等待复核。',[],'协作记录暂时不可用。'
    return dict(version='1',status=status,directive=ORDER['directive'],cohort=cohort,
                reviews=sorted(reviews,key=lambda item:item['at'],reverse=True),
                execution=dict(status=ex,summary=summary,at=max(stamps,default=0)),error=error)
