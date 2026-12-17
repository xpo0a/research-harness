"""Read-only cross-check. Run in the flow virtual environment, outside the service."""
from pathlib import Path
from collections import Counter
from datetime import datetime,timezone
import json,time,sqlite3,sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'13_ops'))
import cw
from engine import VERSION

def check(ok,what):
    if not ok:
        raise ValueError(what)

def verify():
    home=cw.D/'cwflow'
    with (home/'view.json').open('rb') as x:
        v=json.load(x)
        import os
        fresh=os.fstat(x.fileno()).st_mtime
    s=cw.load(cw.D/'snapshot.json')
    w=cw.load(cw.D/'watch.json')
    now=time.time()
    ages=[round(now-x,2) for x in (s['ts'],w['ts'],fresh)]
    check(all(-5<=age<35 for age in ages),'stale telemetry')
    check(not v.get('error') and not v['orphan_jobs'] and v['version']==VERSION,'service or version')
    plans={p['id']:p for p in cw.allitems('plans')}
    jobs={r['id']:r for r in cw.allitems('jobs')}
    items=v['items']
    check(len(items)==len(plans) and set(plans)=={i['id'] for i in items},'plan coverage')
    mapped=[]
    conn=sqlite3.connect((home/'state.sqlite').resolve().as_uri()+'?mode=ro',uri=True)
    try:
        check(conn.execute('PRAGMA quick_check').fetchone()[0]=='ok','SQLite integrity')
        threads={row[0] for row in conn.execute('SELECT DISTINCT thread_id FROM checkpoints')}
    finally:
        conn.close()
    for x in items:
        p=plans[x['id']]
        check(x['thread'] in threads,'missing thread')
        check(x['phase']!='ERROR' and x['revision']==p['revision']==cw.digest(p['body'])
              and x['review']==p['state'],'review mismatch')
        check(len(x['hypotheses'])>=2 and x['design']['controls'] and
              x['critique']['verdict'] in ('REVIEW','BLOCK'),'missing analysis')
        for row in x['jobs']:
            job=jobs[row['id']]
            check(p['id']==job['plan'] and job['state']==row['state'],'job binding')
            check(job['revision']==p['revision'],'job revision')
            mapped.append(row['id'])
    check(len(mapped)==len(set(mapped))==len(jobs) and set(mapped)==set(jobs),'job coverage')
    check(len({x['thread'] for x in items})==len(plans),'thread uniqueness')
    return dict(result='PASS',utc=datetime.now(timezone.utc).isoformat(),version=VERSION,
                ages_seconds=ages,plans=len(plans),linked_threads=len(items),jobs=len(mapped),
                states=Counter(p['state'] for p in plans.values()),phases=Counter(x['phase'] for x in items),
                outcomes=Counter(j['outcome']['status'] for i in items for j in i['jobs']),
                historical=sum(bool(r.get('historical')) for r in s['runs']),watch_events=len(w['active']),
                scope='workflow integrity only, no scientific acceptance')
if __name__=='__main__':
    for attempt in range(3):
        try:
            print(json.dumps(verify(),indent=2))
            break
        except ValueError:
            if attempt==2:
                raise
            time.sleep(11)
