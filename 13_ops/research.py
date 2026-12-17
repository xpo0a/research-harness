"""Small rule-based research planner. Proposals do not contain executable jobs."""
import hashlib,json
def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()

def proposal(topic,source,title,why,question,cohort,endpoint,check,stop,budget):
    body=dict(topic=topic,source=source,title=title,why=why,question=question,cohort=cohort,
        endpoint=endpoint,check=check,stop=stop,budget=budget)
    rev=digest(body)
    return dict(id='P-'+rev[:10],revision=rev,body=body,state='PENDING')

def suggest(history,experiments,curves):
    plans=[]
    for r in experiments:
        if r['state'] not in ('FINISHED','FAILED') or r.get('historical'):continue
        name=r['id'];failed=r['state']=='FAILED'
        plans.append(proposal('diagnosis' if failed else 'replication',name,
         ('这次中断需要排查吗？ · ' if failed else '是否需要再次核对结果？ · ')+name[:36],
         '新登记的实验已报告'+('失败' if failed else '结束')+'，当前计数 '+str(r.get('done'))+' / '+str(r.get('total'))+'。尚未进行独立验收。',
         '失效能否用最小输入稳定复现？' if failed else '同一协议下，结论对记录分组和随机性是否稳定？',
         '先复查本次运行的冻结输入、协议和样本身份。隔离重复记录与外部验证数据。',
         '最早异常分片、异常类型和复现率。' if failed else '核对任务全集、主要统计量、配对差和不确定性。',
         '先复核清单和分母。由评审指定独立检查、可接受误差和预算，保留原结果。',
         '输入不全、统计口径不明或来源不独立即暂停。','先进行 CPU 元数据核对，复跑需另行提交。'))
    return plans
