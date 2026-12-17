"""Linux placement. CPU numbers are OS logical IDs; allocate at most one per physical core."""
import os,subprocess,time
from pathlib import Path as P
import psutil

def affinity():
    groups={}
    for i in sorted(os.sched_getaffinity(0)):
        base=P('/sys/devices/system/cpu/cpu%d/topology'%i)
        key=(int((base/'physical_package_id').read_text()),int((base/'core_id').read_text()))
        groups.setdefault(key,[]).append(i)
    return list(groups.values())

def sample(root):
    cp=psutil.cpu_percent(.25,percpu=True)
    cpus=affinity()
    allowed=set(os.sched_getaffinity(0))
    busy=[(max(cp[i] for i in siblings),min(siblings)) for siblings in cpus if set(siblings)<=allowed]
    limit=len(busy)
    q=P('/sys/fs/cgroup/cpu.max')
    if q.exists():
        quota,period=q.read_text().split()
        if quota!='max':limit=min(limit,max(1,int(quota)//int(period)))
    cards=[];problem=''
    def query(what):
        return subprocess.check_output(['nvidia-smi','--query-'+what,'--format=csv,noheader,nounits'],
                                       text=True,timeout=4,stderr=subprocess.DEVNULL).splitlines()
    try:
        apps={line.split(',')[0].strip() for line in query('compute-apps=gpu_uuid,pid')}
        mask=os.getenv('CUDA_VISIBLE_DEVICES')
        for line in query('gpu=index,uuid,name,memory.total,memory.used,utilization.gpu'):
            i,u,n,t,m,load=map(str.strip,line.split(','))
            if mask is not None and not {i,u}.intersection(mask.split(',')):continue
            t,m,load=map(int,(t,m,load))
            cards.append(dict(index=int(i),uuid=u,name=n,total=t,used=m,util=load,
                idle=u not in apps and load<=5 and m<512))
    except (OSError,ValueError,subprocess.SubprocessError) as e:
        cards=[];problem=type(e).__name__ if os.environ.get('CW_REQUIRE_GPU')=='1' else ''
    candidates=[i for load,i in sorted(busy) if load<30]
    free=psutil.virtual_memory().available
    cg=P('/sys/fs/cgroup')
    if (cg/'memory.max').exists() and (cg/'memory.max').read_text().strip()!='max':
        free=min(free,int((cg/'memory.max').read_text())-int((cg/'memory.current').read_text()))
    return dict(gpus=cards,gpu_error=problem,cores=len(cpus),logical=len(cp),limit=limit,
        cpu_load=round(sum(cp)/len(cp),1),available=candidates,free_gib=round(free/2**30,1),observed=time.time())

def fit(hw,used,requests):
    """Backfill smaller jobs. Reserve enough capacity for an aging head job."""
    held={i for x in used for i in x['cpu']}
    bound={i for x in used for i in x['gpu']}
    cpu=[i for i in hw['available'] if i not in held][:max(0,hw['limit']-len(held)-int(hw['limit']>1))]
    gpu=[g for g in sorted(hw['gpus'],key=lambda g:g['used']) if g['idle'] and g['uuid'] not in bound]
    mem=hw['free_gib']-max(1,sum(x.get('ram',0) for x in used))
    output={}
    queue=sorted(requests,key=lambda x:x['queued'])
    for idx,req in enumerate(queue):
        n=req['gpus'];k=req['cores']
        if not k:
            waiting=[r for r in queue[idx:] if r['gpus']<=len(gpu) and r['ram']<=mem]
            fixed=sum(r['cores'] for r in waiting)
            share=(len(cpu)-fixed)//max(1,sum(r['cores']==0 for r in waiting))
            k=max(1,min(8*n if n else 16,share))
        viable=[g['uuid'] for g in gpu if (g['total']-g['used'])>=req['vram']*1024]
        if len(cpu)<k or len(viable)<n or req['ram']>mem:
            if time.time()-req['queued']>600:
                if len(viable)<n:gpu=[g for g in gpu if g['uuid'] not in viable]
                if len(cpu)<k:cpu=[]
                if req['ram']>mem:mem=0
            continue
        chosen=viable[:n]
        output[req['id']]=dict(cpu=cpu[:k],gpu=chosen,ram=req['ram'])
        gpu=[g for g in gpu if g['uuid'] not in chosen];cpu=cpu[k:];mem-=req['ram']
    return output
