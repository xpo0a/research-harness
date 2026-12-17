"""Decide administrative follow-ups. This module has no path to execution or approval."""
import math
import os
import time
from collections import defaultdict

import research
import revisions


VERSION = 'metadata-1'
SCOPE = 'METADATA_ONLY'


def _unique(rows):
    by_id = {}
    for row in rows:
        key = row['id']
        if key in by_id:
            raise ValueError('Duplicate record')
        by_id[key] = row
    return by_id


def _time_ok(at):
    return type(at) in (int, float) and math.isfinite(at) and 0 < at <= time.time() + 5


def _current(cw, p):
    return (_time_ok(p.get('created')) and p['revision'] == cw.digest(p['body']) and p['id'] == 'P-' + p['revision'][:10]
            and cw.read_small(cw.planfile(p['id'])) == p)


def _decide(cw, p, row, plans, runs, jobs, notes, active, folder, write):
    """Fail closed. A successful sibling cannot clear a failed run on the same plan."""
    def major(reason):
        return dict(kind='MAJOR', at=0, reason=reason), 0

    i = p['id']
    if (not row or row['review'] != 'PENDING' or row['revision'] != p['revision']
            or row.get('error') or not _current(cw, p)):
        return major('计划版本与工作流不一致，请先核查。')
    if (row['phase'] != 'REVIEW' or row['critique']['verdict'] != 'REVIEW'
            or row['critique'].get('blockers') or row.get('jobs')):
        return major('审查存在阻断条件或已关联作业，请核对执行范围。')
    if (notes.get(i) or any(row.get(key) for key in ('notes', 'parent', 'child', 'feedback'))
            or p.get('parent') or p['body'].get('feedback')):
        return major('存在人工意见或修订记录，需确认是否改变实验方案。')
    body = p['body']
    if body.get('topic') == 'diagnosis':
        run = runs.get(body.get('source'), {})
        if run.get('state') == 'FAILED' and all(type(run.get(k)) is int for k in ('done','total')):
            return major(f"原作业失败，完成 {run['done']} 项，计划 {run['total']} 项。请决定是否排查。")
        return major('原作业失败，需决定是否排查或调整后续进度。')
    if body.get('topic') != 'replication':
        return major('涉及研究方案、数据、预算或结论，需你确认。')
    source = cw.safe_id(body['source'])
    if len(jobs.get(source, ())) != 1 or source not in runs:
        return major('缺少唯一的原始作业或运行记录，无法确认结果来源。')
    parent, link = jobs[source][0]
    original = plans[parent['id']]
    if parent.get('phase') == 'BLOCKED':
        why = next(iter(parent.get('critique', {}).get('blockers', [])), '请先核对准入条件。')
        return major('原计划受阻。' + str(why)[:150])
    if (parent.get('error') or parent['phase'] not in ('RUNNING', 'COMPLETE', 'INVESTIGATE')
            or parent.get('critique', {}).get('verdict') != 'REVIEW'
            or parent.get('critique', {}).get('blockers') or original['state'] != 'APPROVED'
            or not _time_ok(original.get('reviewed')) or parent['review'] != 'APPROVED' or parent['revision'] != original['revision']
            or not _current(cw, original)):
        return major('原计划有准入限制或批准版本不符，需确认数据资格和研究范围。')
    if notes.get(parent['id']) or parent.get('notes'):
        return major('原计划有人工意见，需确认是否影响本次结果。')
    job = cw.read_small(cw.jobfile(source))
    run = runs[source]
    outcome = link['outcome']
    if (job['id'] != source or job['plan'] != original['id'] or job['revision'] != original['revision']
            or run.get('historical') or run.get('kind') != 'managed' or run.get('scope') != 'MANAGED'
            or any(type(run[k]) is not int for k in ('done', 'total', 'exit_code'))
            or any(run[k] != job[k] for k in
                                            ('plan', 'state', 'done', 'total', 'exit_code', 'alerts'))
            or link['state'] != 'FINISHED' or job['state'] != 'FINISHED'
            or type(job['exit_code']) is not int or job['exit_code'] != 0
            or job['alerts'] != [] or any(k.split(':', 1)[0] == source for k in active)
            or outcome['status'] != 'COMPLETE' or outcome['findings'] != []
            or type(job['done']) is not int or type(job['total']) is not int
            or job['total'] <= 0 or job['done'] != job['total']):
        return major('作业状态、完成计数或告警异常，可能影响进度或结果。')
    # Rebuild the exact original follow-up. Labels and text keywords are insufficient.
    expected = research.suggest([], [job], [])
    if len(expected) != 1 or {k: v for k, v in p.items() if k != 'created'} != expected[0]:
        return major('跟进计划已改变，需确认指标、样本、预算及研究范围。')
    reason = f"原作业正常结束，共 {job['total']} 项，完成 {job['done']} 项，版本一致且无该作业告警。仅核对元数据。"
    record = dict(id=i, revision=p['revision'], source=source, original=original['id'],
                  original_revision=original['revision'], version=VERSION, actor='CW-Agent',
                  scope=SCOPE, decision='ARCHIVE', reason=reason, evidence=cw.digest([job, outcome]))
    path = folder / (i + '.json')
    created = 0
    if path.is_symlink():
        raise ValueError('Invalid audit path')
    if path.exists():
        saved = cw.read_small(path)
        at = saved.pop('at')
        if saved != record or not _time_ok(at):
            return major('原始凭据或核对记录发生变化，请确认结果是否仍然适用。')
    elif write:
        at = time.time()
        cw.save(path, dict(record, at=at))
        created = 1
    else:
        return dict(kind='ROUTINE', at=0, reason=reason), 0
    return dict(kind='AUTO', at=at, reason=reason, scope=SCOPE, actor='CW-Agent'), created


def review_timeout():
    try:
        hours = int(os.getenv('CW_REVIEW_HOURS', '24'))
        if 1 <= hours <= 8760:
            return hours * 3600
    except ValueError:
        pass
    return 86400


def overdue(p, row, now):
    # Only defer the waiting branch. The immutable plan stays pending.
    if (row and row.get('phase') == 'REVIEW' and not row.get('error')
            and not row.get('jobs') and row.get('review') == p.get('state') == 'PENDING'
            and row.get('revision') == p.get('revision') and _time_ok(p.get('created'))):
        deadline = p['created'] + review_timeout()
        if now >= deadline:
            return deadline
    return None


def project(cw, public, view, *, write=False):
    """Only write through reconcile() in production. Never alter input plans or graph state."""
    now = time.time()
    watch = public['watch']
    if (view.get('error') or view.get('orphan_jobs') or view.get('invalid')
            or not isinstance(watch['active'], dict)
            or not all(-5 <= now - stamp < 35 for stamp in (view['ts'], public['ts'], watch['ts']))):
        raise ValueError('Stale or incomplete evidence')
    folder = cw.D / 'cwflow' / 'routine'
    if folder.is_symlink() or folder.parent.is_symlink():
        raise ValueError('Invalid audit directory')
    plans = _unique([dict(p) for p in public['plans']])
    rows = _unique([dict(row) for row in view['items']])
    runs = _unique(public['runs'])
    notes = revisions.read_notes(cw)
    jobs = defaultdict(list)
    for row in rows.values():
        for job in row['jobs']:
            jobs[job['id']].append((row, job))
    if write:
        folder.mkdir(exist_ok=True, mode=0o700)
    stats = dict(version=VERSION, verified=0, major=0, pending=0, new=0)
    for i, p in plans.items():
        row = rows.get(i)
        if p['state'] != 'PENDING':
            continue
        try:
            decision, n = _decide(cw, p, row, plans, runs, jobs, notes, watch['active'], folder, write)
        except (ValueError, KeyError, TypeError, OSError, AttributeError, OverflowError, RecursionError):
            decision = dict(kind='MAJOR', at=0, reason='凭据不完整或核对失败，请核查原记录。')
            n = 0
        stats['new'] += n
        if decision['kind'] == 'MAJOR':
            try:
                since = overdue(p, row, now)
                if since and _current(cw, p):
                    decision.update(paused_since=since)
                    stats['paused'] = stats.get('paused', 0) + 1
            except (ValueError, KeyError, TypeError, OSError, OverflowError, RecursionError):
                pass
        p['agent_review'] = decision
        if row and row.get('revision') == p.get('revision'):
            row['agent_review'] = decision
        if decision['kind'] == 'AUTO':
            p['state'] = row['review'] = 'AGENT_VERIFIED'
            row['phase'] = 'ARCHIVED'
            stats['verified'] += 1
        elif decision['kind'] == 'ROUTINE':
            stats['pending'] += 1
        else:
            stats['major'] += 1
    return dict(public, plans=list(plans.values()), flow=dict(view, items=list(rows.values())), triage=stats)


def reconcile(cw, view):
    # Lock ordering matches review. Notes and approval changes cannot race a receipt.
    with cw.lock('cwflow'), cw.lock('db'):
        return project(cw, cw.public(), view(), write=True)['triage']
