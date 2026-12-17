// Only the REG-managed note below is written. The plugin maintains its own index and canvas.
const fs=require('node:fs'),path=require('node:path'),crypto=require('node:crypto'),assert=require('node:assert/strict');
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
const v=vault, target=path.join(v,folder), modulePath=path.join(v,'.obsidian/plugins/reg-graph/main.js');
const sha=b=>crypto.createHash('sha256').update(b).digest('hex');
assert.equal(fs.realpathSync.native(target),target);
assert.equal(fs.realpathSync.native(modulePath),modulePath);
assert.equal(sha(fs.readFileSync(modulePath)),pluginHash);
const db=require(modulePath).project(v,undefined,folder,'cli'),cmd=(...args)=>db.command(args);
const title='实时实验与待评审计划';
const snap=JSON.parse(fs.readFileSync(0,'utf8'));
function retry(f){
 for(let i=0;;i++)try{return f()}catch(e){
 if(!['EPERM','EACCES','EBUSY'].includes(e.code)||i>5)throw e;Atomics.wait(new Int32Array(new SharedArrayBuffer(4)),0,0,350);
 }}
const entries=cmd('list',graph);
assert(!db.archived() && entries.some(n=>n.id===parent),'REG 父节点未找到');
const found=entries.filter(x=>db.load(x.id).title===title);
assert(found.length<=1);const id=found.length?found[0].id:cmd('add',parent,title,'experiment').id;
let node=db.load(id);assert(node.links.some(x=>x.to===parent));
const safe=s=>String(s??'').replace(/[^\p{L}\p{N} .·→、，。？+−/％%_-]/gu,' ').slice(0,110);
const display={PENDING:'待评审',APPROVED:'评审通过',RETURNED:'退回',RUNNING:'运行中',FAILED:'失败',DISCOVERED:'已登记',QUEUED:'排队',FINISHED:'已结束',UNVERIFIED:'待验收',UNKNOWN:'进度未知',MISSING:'目录缺失',BLOCKED:'受阻',STOPPED:'已停止'};
const pendingReviews=new Map([['MAJOR','待人工评审'],['ROUTINE','待 Agent 代审']]);
function planLine(p){
 const info=p.agent_review, verified=p.state==='AGENT_VERIFIED', pending=p.state==='PENDING';
 let status=verified?'Agent 已核对（仅元数据）':display[p.state]||safe(p.state);
 if(pending){
  status=info?.paused_since?'暂停待复核':pendingReviews.get(info?.kind)||status;
  if(p.phase==='BLOCKED'||p.critique?.verdict==='BLOCK')status='受阻 · '+status;
 }
 let detail=safe(p.body.title);
 if((verified||pending)&&typeof info?.reason==='string'&&info.reason.trim()){
  const sensitive=/[\\\/]|(?:password|token|secret|api[_ -]?key|密码|密钥)\s*[:=：]|-----BEGIN|[\w.+-]+@[\w.-]+\.\w+|(?:^|\s)(?:sk-|ghp_|AKIA)[a-zA-Z0-9_-]{8,}/iu;
  detail+=' · '+(sensitive.test(info.reason)?'内容已隐藏':safe(info.reason));
 }
 return '| '+safe(p.id)+' | '+status+' | '+detail+' |';
}
let body=db.splitNote(node).body;
const start='<!-- CW-LIVE-BEGIN -->',end='<!-- CW-LIVE-END -->';
let lines=['**实验动态**　[本机实时看板](http://127.0.0.1:'+port+'/)','',
'| 运行或计划 | 状态 | 进度或评审问题 |','|---|---|---|'];
for(const r of snap.runs.filter(x=>!x.historical))lines.push('| '+safe(r.id)+' | '+(display[r.state]||safe(r.state))+' | '+(r.done==null?'未报告计数':safe(r.done)+' / '+safe(r.total??'未知'))+' |');
for(const p of snap.plans)lines.push(planLine(p));
const active=Object.values(snap.watch.active||{});
lines.push('','**异常**　'+(active.length?active.map(a=>safe(a.text)).join('；'):'本次采样未发现告警。'));
lines.push('','历史索引共 '+snap.runs.filter(x=>x.historical).length+' 条。运行结束不代表独立验收。Agent 仅核对元数据，不代表人工批准，不触发执行。计划评审通过后仍须明确提交才能运行。');
const payload=lines.join('\n'),sum=sha(payload);
if(body.includes(start)||body.includes(end)){
 assert.equal(body.split(start).length,2);assert.equal(body.split(end).length,2);
 const previous=body.split(start)[1].split(end)[0];const m=previous.match(/<!-- content:([0-9a-f]{64}) -->\n([\s\S]*?)\n$/);
 assert(m&&sha(m[2])===m[1],'Generated block changed by hand; merge before syncing');
 if(m[1]===sum){
  if(node.status==='planned')retry(()=>cmd('status',id,'active'));
  const state=cmd('check',graph)[0];assert(!state.unresolved&&!state.refresh);
  console.log(db.relative(id));process.exit(0)
 }
}else{
 assert(!body.trim(),'Unexpected note body');
 body='> 仅在状态、进度或评审发生变化时更新。最新心跳和完整信息见本机看板。\n\n'+start+'\n'+end+'\n\n## 人工备注\n\n此处可记录评审意见。自动同步保留本节。';
}
const dt=new Date().toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});
body=body.split(start)[0]+start+'\n状态变更记录时间 '+dt+'（UTC+8）\n\n<!-- content:'+sum+' -->\n'+payload+'\n'+end+body.split(end)[1];
retry(()=>db.change(node,'edit',{title,body}));
if(db.load(id).status==='planned')retry(()=>cmd('status',id,'active'));
const ck=cmd('check',graph)[0];assert(!ck.unresolved&&!ck.refresh);console.log(db.relative(id));
