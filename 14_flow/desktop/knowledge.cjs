'use strict';
// CLI reads one workflow snapshot. Only explicit plan-tagged notes leave the vault.
const fs = require('node:fs'), path = require('node:path'), crypto = require('node:crypto');
const env = process.env;
const vault = env.CW_REG_VAULT, folder = env.CW_REG_FOLDER;
const graph = env.CW_REG_GRAPH, parent = env.CW_REG_PARENT;
const pluginHash = env.CW_REG_SHA256;
const port = Number(env.CW_PORT || '18762');
if (env.CW_DISABLE_SYNC !== '0' || !vault || !path.isAbsolute(vault) ||
    !folder || path.isAbsolute(folder) || folder.split(/[\\/]/).some(p=>!p || p==='.' || p==='..') ||
    !/^[\w-]+$/.test(graph||'') || !/^[\w-]+$/.test(parent||'') ||
    !/^[a-f0-9]{64}$/.test(pluginHash||'') || !Number.isInteger(port) || port<1 || port>65535)
  throw Error('请核对 REG 环境变量');
const title = '科研工作流与复核意见', manual = '## 人工备注';
const begin = '<!-- CW-FLOW-BEGIN -->', end = '<!-- CW-FLOW-END -->';
const sha = s => crypto.createHash('sha256').update(s).digest('hex');
const phases = new Map([
  ['RUNNING','运行中'], ['ERROR','流程异常'], ['INVESTIGATE','待排查'], ['BLOCKED','受阻'],
  ['RETURNED','退回修订'], ['REVIEW','待评审'], ['AUTHORIZATION','待执行授权'], ['COMPLETE','运行结束'],
  ['ARCHIVED','已归档']
]);
const reviewGroups = new Map([['PAUSED','暂停待复核'],['MAJOR','待人工评审'],['ROUTINE','待 Agent 代审']]);
const sectionsByPhase = new Map([...phases, ...reviewGroups]);
const labels = new Map(Object.entries({
  APPROVED:'已通过', RETURNED:'已退回', PENDING:'待评审', BLOCK:'有阻断项', REVIEW:'交人工复核',
  AGENT_VERIFIED:'Agent 已核对（仅元数据）',
  QUEUED:'排队', STARTING:'启动中', RUNNING:'运行中', FINISHED:'已结束', FAILED:'失败',
  STOPPED:'已停止', BLOCKED:'受阻', UNKNOWN:'未知', UNVERIFIED:'未验收'
}));
function need(ok, message){ if(!ok) throw Error(message); }
function project(base){
  const dest = path.join(base,folder), plugin = path.join(base,'.obsidian/plugins/reg-graph/main.js');
  need(fs.realpathSync.native(dest)===dest && fs.realpathSync.native(plugin)===plugin,'REG 路径异常');
  need(sha(fs.readFileSync(plugin))===pluginHash,'未验证的 REG 插件版本');
  return require(plugin).project(base,undefined,folder,'cli');
}
const sensitive = /(?:[\\\/]|[A-Za-z]:[\\\/]|(?:^|\s)(?:sk-|ghp_|AKIA)[a-zA-Z0-9_-]{8,}|(?:password|token|secret|api[_ -]?key|密码|密钥)\s*[:=：]|-----BEGIN|[\w.+-]+@[\w.-]+\.\w+)/iu;
function cell(x){
  if(typeof x!=='string'||!x.trim())return '—';
  if(sensitive.test(x))return '内容已隐藏';
  const clean = x.replace(/[^\p{L}\p{N} .·→、，。？+−％%_-]/gu,' ').replace(/\s+/g,' ').trim();
  return clean.length>72 ? clean.slice(0,71)+'…' : clean||'—';
}
const label = x => labels.get(x)||cell(x);
function reviewText(row){
  const info=row.agent_review;
  if(row.review!=='PENDING' && row.review!=='AGENT_VERIFIED')return label(row.review);
  const status=info?.paused_since?reviewGroups.get("PAUSED"):row.review==='PENDING' ? reviewGroups.get(info?.kind)||label(row.review) : label(row.review);
  return info?.reason ? status+' · '+cell(info.reason) : status;
}
function render(flow){
  need(Number.isFinite(flow?.ts) && flow.ts>0 && Array.isArray(flow.items) && flow.items.length>0,'缺少有效工作流');
  const ids = new Set(), groups = new Map(Array.from(sectionsByPhase.keys(),k=>[k,[]]));
  for(const row of flow.items){
    need(typeof row?.id==='string' && /^P-[0-9a-f]{10}$/.test(row.id) && !ids.has(row.id),'计划编号异常或重复');
    need(typeof row.revision==='string' && /^[a-f0-9]{64}$/.test(row.revision),'计划版本缺失');
    need(phases.has(row.phase) && Array.isArray(row.jobs),'流程阶段或作业清单异常');
    ids.add(row.id);
    const kind=row.agent_review?.paused_since?'PAUSED':row.agent_review?.kind;
    const key=row.phase==='REVIEW' && row.review==='PENDING' && reviewGroups.has(kind) ? kind : row.phase;
    groups.get(key).push(row);
  }
  const sections = [...groups].filter(([,rows])=>rows.length);
  const lines = [
    '[本机工作流看板](http://127.0.0.1:'+port+'/#flow)','',
    '共 '+ids.size+' 项计划。'+sections.map(([k,r])=>sectionsByPhase.get(k)+' '+r.length+' 项').join('，')+'。','',
    'Agent 仅核对元数据，不代表人工批准，不触发执行。通过评审后仍需执行授权，运行结束后应另核科研证据。'
  ];
  for(const [k,rows] of sections){
    lines.push('','### '+sectionsByPhase.get(k)+' · '+rows.length,'',
      '| 计划编号 | 研究问题 | 评审 | 独立审查 | 关联作业及状态 |','|---|---|---|---|---|');
    for(const r of rows.sort((a,b)=>a.id.localeCompare(b.id))){
      const jobs = [...r.jobs].map(j=>{
        need(typeof j?.id==='string' && /^[\w.-]{1,96}$/.test(j.id),'无效作业编号');
        return j.id+' '+label(j.state);
      }).sort().join('、');
      lines.push('| '+[r.id,cell(r.title),reviewText(r),r.review==='AGENT_VERIFIED'?'元数据核对完成':r.agent_review?.kind==='ROUTINE'?'待核对':label(r.critique?.verdict),jobs||'—'].join(' | ')+' |');
    }
  }
  const body = lines.join('\n');
  need(Buffer.byteLength(body)<2_000_000,'摘要过大');
  return {body,ids};
}
function readNotes(body,ids){
  const lines=body.split('\n'), found=lines.reduce((a,s,i)=>s.trim()===manual?[...a,i]:a,[]);
  need(found.length===1,'缺少或重复人工备注区');
  const notes=[], counts=new Map(), seen=new Set();
  let fence='';
  for(const raw of lines.slice(found[0]+1)){
    const f=raw.match(/^\s*(~{3,}|\x60{3,})/);
    if(fence){ if(raw.trim().startsWith(fence))fence=''; continue; }
    if(f){fence=f[1];continue;}
    if(/^#{1,6}\s/.test(raw))break;
    const m=raw.match(/^- (P-[a-f0-9]{10}) \| (.+)$/);
    if(!m||!ids.has(m[1])||seen.has(raw))continue;
    const id=m[1],text=m[2].trim();
    need(text && Array.from(text).length<=500 && !sensitive.test(text) &&
      !/[\p{Cc}\p{Cf}<>]/u.test(text),'请核对回传意见的字数、路径、隐私信息或特殊字符');
    counts.set(id,(counts.get(id)||0)+1);
    need(counts.get(id)<=20 && notes.length<512,'回传意见过多');
    notes.push({id,text});seen.add(raw);
  }
  return notes;
}
function sync(base,flow){
  const {body,ids}=render(flow), db=project(base);
  const cmd=(...args)=>db.command(args);
  function verify(){
    const check=cmd('check',graph)[0];
    need(!check.unresolved && !check.refresh,'请在 REG 检查关系并刷新画布');
  }
  const live=cmd('list',graph).filter(n=>n.title==='实时实验与待评审计划');
  need(!db.archived() && live.length===1 && db.load(live[0].id).links.some(l=>l.to===parent),'原图谱或父节点不可用');
  const liveId=live[0].id;
  verify();
  const hits=cmd('list',graph).filter(n=>n.title===title || db.load(n.id).raw.includes(begin));
  need(hits.length<=1,'多个工作流笔记，请人工合并');
  const id=hits[0]?.id||cmd('add',liveId,title,'experiment').id;
  const node=db.load(id);
  need(node.title===title && node.type==='experiment' && ['planned','active'].includes(node.status) &&
    node.links.some(l=>l.kind==='derived_from'&&l.to===liveId),'请核对工作流节点与父关系');
  const orig=db.splitNote(node).body;
  const content=begin+'\n<!-- sha256:'+sha(body)+' -->\n'+body+'\n'+end;
  let next;
  if(!orig && node.status==='planned'){
    next=['> 计划、复核和作业关联随工作流变化更新。自动区外的备注保留。',manual,
      '向实验服务器发送一条意见，请在本节独占一行填写「- 计划编号 | 意见」，含空格。其余文字留在本地。意见限 500 字，勿填路径、链接、口令或个人信息。意见不会触发审批和运行。',
      '## 工作流摘要',content].join('\n\n');
  }else{
    const parts=orig.split(begin), pieces=parts[1]?.split(end);
    need(parts.length===2 && pieces.length===2 && !parts[0].includes(end),'自动区标记损坏');
    const m=pieces[0].match(/^\n<!-- sha256:([a-f0-9]{64}) -->\n([\s\S]*)\n$/);
    need(m && sha(m[2])===m[1],'自动区有手写改动，请先合并');
    next=parts[0]+content+pieces[1];
  }
  const notes=readNotes(next,ids);
  if(next!==orig)db.change(node,'edit',{title,body:next});
  if(node.status==='planned')cmd('status',id,'active');
  verify();
  const updated=db.load(id);
  need(db.splitNote(updated).body===next && JSON.stringify(updated.links)===JSON.stringify(node.links),'同步期间原文已变化，请重新核对');
  return {notes,node:id};
}
// The production CLI never accepts paths or executable content in a snapshot.
if(require.main===module){
  try{
    const flow=JSON.parse(fs.readFileSync(0,'utf8'));
    process.stdout.write(JSON.stringify(sync(vault,flow))+'\n');
  }catch(e){
    console.error('REG 工作流同步暂停。'+String(e.message).split('\n')[0].slice(0,120));
    process.exitCode=1;
  }
}
