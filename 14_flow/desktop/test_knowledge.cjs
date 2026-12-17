'use strict';
// Run both CLI entry points against an in-memory REG double. The mock file system
// supplies only stdin and fake plugin bytes. No vault, service or network access.
const fs=require('node:fs'), path=require('node:path'), assert=require('node:assert/strict');
const vm=require('node:vm'), crypto=require('node:crypto');
const graph='sample', root=graph+'-root', live=graph+'-current', work=graph+'-workflow';
const plugin='isolated test plugin', hash=crypto.createHash('sha256').update(plugin).digest('hex');
const scripts={};
for(const name of ['sync','knowledge']){
  const src=fs.readFileSync(path.join(__dirname,name+'.cjs'),'utf8');
  scripts[name]=new vm.Script(src,{filename:name+'.cjs'});
}
const nodes=new Map([[root,{id:root,title:'原节点',raw:'已有正文',links:[]}]]);
const original=JSON.stringify(nodes.get(root));
let edits=0;
const db={
  archived:()=>false, relative:id=>id+'.md', load:id=>nodes.get(id),
  splitNote:n=>({body:n.raw}),
  change(n,op,{title,body}){
    assert.equal(op,'edit');assert.equal(title,n.title);edits++;n.raw=body;
  },
  command([op,key,title,type]){
    if(op==='check')return [{unresolved:false,refresh:false}];
    if(op==='list'){assert.equal(key,graph);return [...nodes.values()];}
    if(op==='status'){nodes.get(key).status=title;return;}
    assert.equal(op,'add');assert([root,live].includes(key));
    const id=key===root?live:work;
    assert(!nodes.has(id));
    nodes.set(id,{id,title,type,raw:'',status:'planned',links:[{kind:'derived_from',to:key}]});
    return {id};
  }
};
function run(name,input,binary=plugin){
  const mockfs={realpathSync:{native:p=>p},readFileSync(file){
    if(file===0)return JSON.stringify(input);
    assert.match(file,/[\\/]reg-graph[\\/]main\.js$/);
    return binary;
  }};
  const builtins={'node:fs':mockfs,'node:path':path,'node:crypto':crypto,'node:assert/strict':assert};
  const main={}, stop={}, output=[], errors=[];
  function load(key){
    if(Object.hasOwn(builtins,key))return builtins[key];
    assert.match(key,/[\\/]reg-graph[\\/]main\.js$/);
    return {project:()=>db};
  }
  load.main=main;
  const fakeProcess={env:{CW_DISABLE_SYNC:'0',CW_REG_VAULT:path.resolve('mock'),CW_REG_FOLDER:'notes',
    CW_REG_GRAPH:graph,CW_REG_PARENT:root,CW_REG_SHA256:hash},stdout:{write:s=>output.push(s)},exit(code){assert.equal(code,0);throw stop;}};
  try{
    scripts[name].runInNewContext({require:load,module:main,process:fakeProcess,Buffer,
      console:{log:s=>output.push(s),error:s=>errors.push(s)}});
  }catch(e){if(e!==stop)throw e;}
  if(fakeProcess.exitCode)throw Error(errors.join('\n'));
  assert.equal(output.length,1);
  return name==='knowledge'?JSON.parse(output[0]):output[0];
}
const flow={ts:1887876512,items:Array.from({length:200},(_,i)=>{
  const id=i.toString(16).padStart(10,'0');
  return {id:'P-'+id,revision:id+'a'.repeat(54),phase:i===0?'RUNNING':'REVIEW',title:'合成计划 '+i,
    review:'PENDING',critique:{verdict:'REVIEW'},jobs:i?[]:[{id:'CHECK_CPU',state:'RUNNING'}]};
})};
flow.items[2].title='</a>|[[test]]\n# /data/secret';
const snap=()=>({runs:[{id:'R01',state:'RUNNING',done:1,total:2}],watch:{active:{}},
  plans:flow.items.slice(0,10).map(({id,title,review,agent_review,critique})=>
    ({id,body:{title},state:review,agent_review,critique}))});
const sync=()=>run('sync',snap()), knowledge=(x=flow)=>run('knowledge',x);
const liveNote=()=>nodes.get(live).raw, workNote=()=>nodes.get(work).raw;
assert.equal(sync(),live+'.md');
const initial=knowledge();
assert.deepEqual(initial,{notes:[],node:work});
assert(workNote().includes('CHECK_CPU 运行中')&&!workNote().includes('/data/secret'));
for(const note of [workNote(),liveNote()])assert(note.includes(' | 待评审 | '));
assert.equal(sync(),live+'.md');
assert.deepEqual(initial,knowledge({...flow,ts:flow.ts+20,items:[...flow.items].reverse()}));
assert.equal(edits,2);
const human=['本地私人备注','- P-0000000000 | 核对样本划分','- P-0000000000 | 核对样本划分',
  '~~~','- P-0000000001 | fenced','~~~','- P-abcdefff00 | 未注册','### 本地','- P-0000000001 | 外部段'].join('\n');
nodes.get(live).raw+='\n\n手工备注原文 | 不改动';
nodes.get(work).raw=workNote().replace('## 人工备注\n','## 人工备注\n'+human+'\n');
flow.items[0].phase='INVESTIGATE';
flow.items[0].jobs[0].state='FAILED';
const info=(kind,reason,at=0)=>({kind,reason,at});
flow.items[1].agent_review=info('MAJOR','关键变更');
flow.items[2].agent_review=info('ROUTINE','待核对');
Object.assign(flow.items[3],{phase:'ARCHIVED',review:'AGENT_VERIFIED',agent_review:info('AUTO','已核对记录',flow.ts)});
Object.assign(flow.items[4],{phase:'BLOCKED',critique:{verdict:'BLOCK'},agent_review:info('MAJOR','证据缺失')});
Object.assign(flow.items[5],{phase:'AUTHORIZATION',review:'APPROVED',agent_review:info('MAJOR','已处理')});
Object.assign(flow.items[6],{phase:'RETURNED',review:'RETURNED'});
flow.items[9].agent_review={...info('MAJOR','等待中'),paused_since:1};
flow.items[7].agent_review=info('MAJOR','TOKEN=masked');
function checkRows(){
  for(const note of [liveNote(),workNote()]){
    const row=i=>note.split('\n').find(x=>x.startsWith('| P-000000000'+i+' |'));
    assert.match(row(1),/待人工评审.*关键变更/);
    assert.match(row(3),/Agent 已核对（仅元数据）.*已核对记录/);
    assert.match(row(4),/待人工评审.*证据缺失/);
    assert.match(row(5),/通过/);assert.doesNotMatch(row(5),/待人工评审/);
    assert.match(row(6),/退回/);
    assert.match(row(7),/内容已隐藏/);assert.doesNotMatch(row(7),/masked/);
    assert.match(row(8),/待评审/);
    assert.match(row(9),/暂停待复核/);
    assert.match(note,/不代表人工批准，不触发执行/);
    assert.doesNotMatch(note,/undefined|AGENT_VERIFIED/);
  }
  assert.match(liveNote(),/受阻 · 待人工评审/);
  assert.match(workNote(),/### 受阻 · 1/);
  assert.match(workNote(),/### 待人工评审 · 2/);
  assert(workNote().includes(human)&&workNote().includes('CHECK_CPU 失败'));
  assert(liveNote().endsWith('手工备注原文 | 不改动'));
}
sync();
const changed=knowledge();
assert.deepEqual(changed,{notes:[{id:'P-0000000000',text:'核对样本划分'}],node:work});
checkRows();
for(const note of [liveNote(),workNote()])assert.match(note,/\| P-0000000002 \| .*待 Agent 代审/);
Object.assign(flow.items[2],{phase:'ARCHIVED',review:'AGENT_VERIFIED',agent_review:info('AUTO','已核对',flow.ts)});
sync();assert.deepEqual(knowledge(),changed);checkRows();
assert.match(workNote(),/### 已归档 · 2/);
for(const note of [liveNote(),workNote()])assert.doesNotMatch(note,/待 Agent 代审/);
sync();assert.deepEqual(knowledge(),changed);
assert.equal(edits,6);
const good=workNote();
for(const edit of [
  good.replace('核对样本划分','/private/path'), good.replace('核对样本划分','TOKEN=masked'),
  good.replace('核对样本划分','长'.repeat(501)),good.replace('合成计划','手动更改'),
  good.replace('CW-FLOW-END','BROKEN'),good.replace('## 人工备注','## 人工备注\n## 人工备注')
]){
  assert.notEqual(edit,good);nodes.get(work).raw=edit;assert.throws(()=>knowledge());assert.equal(workNote(),edit);
}
nodes.get(work).raw=good;
const prev=liveNote();
nodes.get(live).raw=prev.replace('已核对记录','用户改动');
assert.throws(sync,/changed by hand/);assert(liveNote().includes('用户改动'));nodes.get(live).raw=prev;
assert.throws(()=>knowledge({ts:1,items:[]}));
assert.throws(()=>knowledge({...flow,items:flow.items.concat(flow.items[0])}));
assert.throws(()=>run('knowledge',flow,'tampered'),/插件版本/);
assert.throws(()=>run('sync',snap(),'tampered'),/strictly equal/);
assert.equal(edits,6);assert.equal(nodes.size,3);assert.equal(JSON.stringify(nodes.get(root)),original);
for(const [id,parent] of [[work,live],[live,root]]){
  assert.equal(nodes.get(id).status,'active');assert.deepEqual(nodes.get(id).links,[{kind:'derived_from',to:parent}]);
}
console.log(JSON.stringify({passed:true,mode:'in-memory REG',items:flow.items.length,edits,notes:changed.notes.length}));
