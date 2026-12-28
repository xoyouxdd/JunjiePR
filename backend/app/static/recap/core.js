
'use strict';
const $=s=>document.querySelector(s), main=$('#main'),dlg=$('#dlg'), entries=Object.entries, clone=structuredClone;
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const opt=(list,value)=>list.map(x=>'<option '+(x===value?'selected':'')+'>'+esc(x)+'</option>').join('');
const b=(a,t,c='',disabled=false)=>'<button type="button" data-a="'+esc(a)+'" class="'+c+'" '+(disabled?'disabled':'')+'>'+esc(t)+'</button>';
const pill=(s,c='')=>'<span class="pill '+(c||(['已填写','无异常','已确认','已完成','已定稿'].includes(s)?'green':/待|修订|未执行/.test(s)?'amber':''))+'">'+esc(s)+'</span>';
const small=t=>'<small>'+esc(t)+'</small>', note=(t,w=false)=>'<div class="note '+(w?'notice':'')+'">'+esc(t)+'</div>';
let timer;
function say(t){$('#toast').textContent=t;clearTimeout(timer);timer=setTimeout(()=>$('#toast').textContent='',4000)}
const groups={'SDMT & MAZE':['SDMT','MAZE'],'HPS & WTP':['HPS','WTP'],'Zootopia':['热力追踪'],'General':['General']};
const sites=Object.values(groups).flat(),rides=sites.slice(0,-1),areas=['FZ','ZT'],slots=['FZO','FZM','FZM1','FZM4','FZC','ZTO','ZTM','ZTM1','ZTM4','ZTC'], sickSites=['SDMT','MAZE','WTP','HPS','热力追踪','LEAD'], dutySlots=d=>slots.filter(s=>d.duty[s]);
const titles={audit:'经理审计问题及反馈',ops:'景点运营',general:'General',event:'事件',va:'VA',sick:'病假',signal:'信号 90',down:'Downtime',next:'次日 MOD'};
const cats=['安全/AOR','客诉','维修','现场变化','培训','其他'],stages=['待处理','跟进中','待确认','已完成'];
const forms={
 audit:['安全','礼仪','D-look','现场问题','处理反馈'],ops:['Ready','早检','日常运营','异常','清场'],general:['跨景点信息','临时安排','次日交接','FZ 实际清场'],
 event:['分类','时间','简述','处理经过','待确认结果','授权记录编号','邮件正文','提醒截止'],
 va:['时间','编号','原因','备注','VA 状态'],sick:['今日','明日'],signal:['信息来源','来源时间','大致体验时间','响应时间','响应结果','备注'],
 down:['原事件代码','发生日期','时间','原因','恢复时间','总用时','提前下客人数','下客用时','疏散人数','疏散用时','强烈客诉','警情通报','返回券','WO 工单'],
 next:['Opening','Mid','Mid1','Mid4','Closing']};
const follow=['进度','负责人','下一步','预计确认','关闭结果'];
const keys=(k,s)=>k==='ops'?[...(s==='热力追踪'?['原报表代号']:[]),'Ready',...(s==='MAZE'?[]:['设备交接','投入','退出']),...forms.ops.slice(1),'启动备注','计划关队','再次清客']:forms[k];
const areaFor=s=>s==='热力追踪'||s.startsWith('ZT')?'ZT':'FZ';
const now=()=>new Date().toLocaleString('sv-SE',{hour12:false});
function later(day){return new Date(Date.parse(day)+86400000).toISOString().slice(0,10)}
const practice10=false,storage='recap-'+document.body.dataset.employee
function blank(date,duty={},lead=''){return {date,duty,lead,grants:[],rev:0,signed:{},picks:[],ok:{},rows:{},log:[],finals:[]}}
let storeDB,cache,channel=new BroadcastChannel(storage);
let past14=sessionStorage.getItem(storage+'-date')||'',today14=''
function project14(x){
 today14=x.date
 if(past14&&past14<today14&&x.days[past14])return {...x,date:past14}
 past14='';sessionStorage.removeItem(storage+'-date');return x
}
function read(){return cache}
let db,me,view='home',preview=null,filters={},dirty=false,saving=false,edit=null,saveTimer,stale=false;
const day=()=>db.days[db.date],rows=d=>Object.values(d.rows),manager=(x,u)=>x.managers.includes(u);
const assigned=(x,d,u,a)=>x.qualified.includes(u)&&slots.some(s=>s.startsWith(a)&&d.duty[s]===u);
const primary=(x,d,u,a)=>assigned(x,d,u,a)&&d.duty[a+'C']===u;
const grant=(x,d,u,a,mode)=>x.qualified.includes(u)&&d.grants.some(g=>g.u===u&&g.a===a&&g.mode===mode&&g.until>Date.now());
const can=(x,d,u,a)=>assigned(x,d,u,a)||grant(x,d,u,a,'补录');
const corre=(x,d,u,a)=>grant(x,d,u,a,'更正');
const active=(x,d,u)=>areas.some(a=>assigned(x,d,u,a));
const canSign=(x,d,u)=>d.lead===u&&active(x,d,u);
function writable(x,d,u,r){
 if(!x.qualified.includes(u)||r.v.进度==='已完成')return false;
 if(r.by&&corre(x,d,u,r.area))return true;
 if(!can(x,d,u,r.area))return false;
 if(r.k==='audit')return d.duty[r.s]===u&&(!r.by||r.by===u);
 if(r.s==='General'&&r.by&&r.by!==u)return r.v.进度&&r.area&&can(x,d,u,r.area)||false;
 return true;
}
function log(d,u,title,before,after,a){
 let slot='';if(a&&a!=='all'){
 slot=after?.k==='audit'?after.s:working(d,u,a);
 if(slot)delete d.signed[slot];
 }
 d.rev++;if(a==='all')d.ok={};else if(a){delete d.ok[a];delete d.signed[a+'C']}
 d.log.unshift({slot,rev:d.rev,who:u,time:now(),title,before:clone(before),after:clone(after)});
}
function latest(d){return d.finals.at(-1)}
function finalized(d){const f=latest(d);return !!f&&!d.log.some(l=>l.rev>f.rev&&!['临时授权','撤销授权','修改 MOD 资格'].includes(l.title))}
const canRoster=(x,u)=>!past14&&x.me===u&&x.qualified.includes(u);
function recheck(x,d,u){if(!manager(x,u))throw Error('仅授权管理人员可操作')}
function check(test,message='记录已变化，请刷新核对'){if(!test)throw Error(message)}
async function tx(fn){
 const run=db.run,date=db.date,u=me,real14=today14;
 let result,resultPreview;
 db=await updateStore(x=>{
  check(x.run===run&&x.date===real14&&x.days[date]&&(!past14||!sent11(x.days[date])),'运营日期已切换，请重新打开');
  const d=x.days[date];const same=view==='close'&&dlg.open&&preview?.rev===d.rev&&preview.run===x.run&&preview.date===date;
 const start13=d.rev,prevStamps=d.stamps7?.length||0;result=fn(x,d,u);if(date<x.date&&x.days[date]){
 carry14(x,d,start13,u)
 const added=d.log.filter(l=>l.rev>start13&&(l.after?.k||l.before?.k))
 if(added.length)d.late15={who:u,what:[...new Set(added.map(l=>(l.after||l.before).s))].join(' / '),time:now()}
 }track13(d,u,start13,prevStamps);if(same)resultPreview={...snap(d),run:x.run};return x;
 });
 if(resultPreview)preview=resultPreview;channel.postMessage('refresh');return result;
}
const open=d=>rows(d).filter(r=>r.v.进度&&r.v.进度!=='已完成').sort((a,b)=>(a.v.预计确认||'Z').localeCompare(b.v.预计确认||'Z'));
const list=(d,k,s)=>rows(d).filter(r=>r.k===k&&(!s||r.s===s));
const details=r=>entries(r.v).filter(([k,v])=>v).map(([k,v])=>k+' '+v).join(' · ');
const shiftName=s=>({O:'早',M:'中',C:'晚'}[s[2]]);

const chapters=['当值 MOD','下一班先看','经理审计与反馈',...Object.keys(groups),'VA','病假','信号 90','Downtime','次日 MOD'];
const two=i=>String(i+1).padStart(2,'0');
const selectedSlots=()=>dutySlots(day()).map(s=>'今日 '+s).concat(slots.filter(s=>nextDuty(day())[s]).map(s=>'次日 '+s));
function owner(r,d){
 const target=r.v.负责人||'待确认',slot=target.split(' ')[1];
 if(!slots.includes(slot))return (r.assignDate&&r.num?r.assignDate.slice(5)+' ':'')+target;
 const when=r.assignDate||(target.startsWith('次日')?later(r.origin):r.origin);
 let person=when===d.date?d.duty[slot]:when===later(d.date)?nextDuty(d)[slot]:r.lastPerson;
 return when.slice(5)+' '+slot+' · '+(person||'待排班');
}
function header(i,tools=''){
 return '<div class="chapter" id="part'+i+'"><div class="spread"><h2><i>'+two(i)+'</i>'+chapters[i]+'</h2><div class="line">'+tools+'</div></div>';
}
const td=(v,c='')=>'<td class="'+c+'">'+v+'</td>';
function table(head,body,width=[],cls=''){
 return '<div class="scroller '+cls+'"><table class="gridtable"><colgroup>'+head.map((_,i)=>'<col '+(width[i]?'class="width'+width[i]+'"':'')+'>').join('')+'</colgroup><thead><tr>'+head.map(v=>'<th>'+v+'</th>').join('')+'</tr></thead><tbody>'+body.join('')+'</tbody></table></div>';
}
const row=(cols,c='')=>'<tr class="'+c+'">'+cols.join('')+'</tr>';
const skeleton=(k,s,area=areaFor(s),id=k+'-'+s)=>({k,s,id,area,ver:0,v:{},state:'未填写',origin:db.date});
function cell(r,f,placeholder='点击填写',kind='text',choices=null){
 const key=r.id+'|'+f,v=f==='状态'?r.state:(r.v[f]??'');
 const able=writable(db,day(),me,r)&&r.origin===db.date;
 const attrs='data-base="'+esc(v)+'" class="cell" data-key="'+key+'" data-area="'+r.area+'" data-k="'+r.k+'" data-s="'+r.s+'" aria-label="'+esc(r.s+' '+f)+'" '+(able?'':'disabled')+' placeholder="'+esc(able?placeholder:'未填写')+'"';
 if(choices)return '<select '+attrs+'>'+opt(choices,v)+'</select>';
 if(kind==='memo')return '<textarea rows="1" maxlength="1600" '+attrs+'>'+esc(v)+'</textarea>';
 return '<input '+attrs+' value="'+esc(v)+'" type="'+kind+'" '+(kind==='number'?'min="0" max="99999"':'maxlength="90"')+'>';
}
const pad=(...args)=>td(cell(...args),'pad');
const stateCell=(r,states=['未填写','已填写','待确认','无异常'])=>writable(db,day(),me,r)?pad(r,'状态','','',states):td(pill(r.state));
function shiftTable(d,next=false){
 return table([next?'明日班次':'当值 MOD','早班  Opening','中班  Mid','晚班  Closing'],areas.map(a=>{
 const r=d.rows['next-'+a]||skeleton('next',a);
 return row([td(a+' MOD'),...forms.next.map((f,j)=>{
 const code=a+'OMC'[j];return next?pad(r,f,'','',['',...db.qualified]):td('<span class="code">'+code+'</span>'+esc(d.duty[code]||'空班'));
 })])}),[16], 'scheduleTable');
}
function taskView(d){
 return '<div class="chapter handover" id="part1"><div class="spread"><h2>下一班先看　'+open(d).length+'</h2>'+small('仅列未关闭事项')+'</div>'+
 (open(d).map(r=>'<div class="handoff"><div>'+pill(r.v.进度,'amber')+'<b>'+esc(subject(r))+'</b>'+small(r.num+' · '+r.s)+(r.v.待确认结果?small('进展 · '+r.v.待确认结果):'')+'</div><div>'+small('下一步')+esc(r.v.下一步||'待确认')+'</div><div>'+small('负责班次 / 人员')+esc(owner(r,d))+'</div><div>'+small('预计确认')+esc(r.v.预计确认?.slice(5).replace('T',' ')||'待确认')+'</div>'+b('edit:'+r.id,writable(db,d,me,r)?'跟进':'查看')+'</div>').join('')||small('暂无未完成事项'))+'</div>';
}
function auditTable(d){
 return header(2,small('按实际执行班次分别填写'))+
 table(['班次','执行人','审计结果','问题与处理反馈','明细'],dutySlots(d).flatMap(s=>{
  const rr=list(d,'audit',s).filter(r=>r.by===d.duty[s]);
  if(!rr.length||d.duty[s]===me&&!rr.some(r=>r.by===me))rr.push(skeleton('audit',s,areaFor(s),d.rows['audit-'+s]?'audit-'+s+'-'+d.duty[s]:'audit-'+s));
  return rr.map(r=>row([td(s),td(esc(r.by||d.duty[s]||'空班')),!d.duty[s]&&!r.by?td('—'):stateCell(r,['未填写','无异常','已填写','未执行','待确认']),
  !d.duty[s]&&!r.by?td('—'):pad(r,'处理反馈','输入反馈，或选择无异常','memo'),td(d.duty[s]||r.by?b(r.by?'edit:'+r.id:'add:audit:'+s+':'+areaFor(s),'明细','link'):'—')]));
 }),[11,13,17,0,11])+'</div>';
}
function eventRow(r){
 return '<div class="eventrow spread"><span class="text"><b>'+esc([r.s,r.v.时间,r.v.分类,r.v.简述||r.v.编号||r.v.原事件代码||r.v.信息来源].filter(Boolean).join(' · '))+'</b>'+(pics7(day()).some(p=>p.target===r.id)?b('v7gallery','查看关联照片','link'):'')+small(r.k==='event'?[r.v.邮件正文||r.v.处理经过,r.v.待确认结果,r.v.关闭结果].filter(Boolean).join(' / '):details(r))+'</span>'+pill(r.v.进度||r.state)+(r.k==='event'&&r.s!=='General'&&writable(db,day(),me,r)?b('linkdt:'+r.id,r.linked?'查看 DT':'关联 DT','link'):'')+b('edit:'+r.id,writable(db,day(),me,r)?'编辑':'查看','link')+'</div>';
}
function narration(r){
 const f=r.k==='general'?forms.general.filter(f=>r.area==='FZ'||f!=='FZ 实际清场'):['早检','启动备注','日常运营','异常',...(r.s==='MAZE'?['计划关队','清场','再次清客']:['清场'])],title=r.k==='general'?r.area+' · 跨景点事项':r.s+' · 运营记录';
 const canWrite=writable(db,day(),me,r);
 return '<div class="entry"><div class="spread"><b class="lead">'+title+'</b><div class="line">'+small(r.who?'更新 '+r.who+' '+r.time.slice(11,16):'')+
 (canWrite?b('follow:'+r.id,'＋ 设为跟进','link'):'')+'</div></div><div class="fields">'+f.map(k=>'<label class="'+(['日常运营','跨景点信息','异常'].includes(k)?'wide':'')+'">'+(k==='清场'?'实际清场 / 清客':k)+cell(r,k,k==='启动备注'?'准时 Ready、查 / 跑、WAV 等原文':k==='日常运营'?'直接输入或粘贴运营记录，支持多行…':'点击填写','memo')+'</label>').join('')+'</div></div>';
}
function group(d,i,ss){
 const a=areaFor(ss[0]),general=i===6,permissions=areas.filter(k=>can(db,d,me,k)),eligible=general?permissions.length:permissions.includes(a);
 let out=header(i,eligible?b('add:event:'+ss[0]+':'+(general?permissions[0]:a),'＋ 记录事件','link'):pill('查看'));
 if(!general){
 const data=ss.map(s=>d.rows['ops-'+s]||skeleton('ops',s));
 out+=table(['景点','Ready','设备交接','投入','退出','填写状态'],data.map(r=>row([td(r.s),pad(r,'Ready','','time'),...['设备交接','投入','退出'].map(f=>r.s==='MAZE'?td('—'):pad(r,f,'数量','number')),stateCell(r)])),[15,21,16,13,13,22],'ops');
 if(a==='ZT')out+='<div class="line" ><span>原报表代号</span><div>'+cell(data[0],'原报表代号','可保留 ZHP / ZPD')+'</div>'+small('统一记录到热力追踪')+'</div>';
 out+=data.map(narration).join('');
 }else{
 out+=areas.map(area=>{
 const id='general-'+area+'-'+me;
 const rr=list(d,'general','General').filter(r=>r.area===area&&r.origin===d.date);
 if(can(db,d,me,area)&&!rr.some(r=>r.by===me))rr.push(skeleton('general','General',area,id));
 return rr.map(narration).join('')}).join('');
 }
 return out+list(d,'event').filter(r=>ss.includes(r.s)&&r.origin===d.date).map(eventRow).join('')+'</div>';
}
function special(d,k,i){
 const editable=rides.filter(s=>can(db,d,me,areaFor(s)));
 const rr=list(d,k);
 return header(i,editable.length?b('add:'+k+':'+editable[0]+':'+areaFor(editable[0]),'＋ 新增 '+titles[k],'link'):'')+
 (rr.map(eventRow).join('')||small('未填写'))+'</div>';
}
function sickTable(d){
 const fields=['今日','明日'];
 return header(8,small('仅人数 · LEAD 单列，由 FZ 维护'))+table(['景点',...fields,'状态'],sickSites.map(s=>{
 const r=d.rows['sick-'+s]||skeleton('sick',s);return row([td(s),...fields.map(k=>pad(r,k,'未填写','number')),stateCell(r,['未填写','已填写','待确认'])])}).concat(row([td('景点小计'),...fields.map(k=>td('<span data-total="'+k+'">'+total(d,k)+'</span>')),td('')],'total')),[23,26,26,25])+'</div>';
}
function total(d,f){
 const values=rides.map(s=>d.rows['sick-'+s]?.v[f]);return values.some(v=>v==null||v==='')?'待补充':String(values.reduce((a,v)=>a+Number(v),0));
}
function page(title,sub,buttons=''){return '<div class="spread pagehead"><div><h1>'+title+'</h1><div class="date">'+esc(sub)+'</div></div><div class="actions">'+buttons+'</div></div>'}
function home(d){
 const areasHere=areas.filter(a=>can(db,d,me,a)),a=areasHere[0];
 if(compact11)return mobileHome11(d,a);const jumps=chapters.map((g,i)=>'<a href="#part'+i+'" data-jump="'+i+'"><i>'+two(i)+'</i>'+g+(i===1&&open(d).length?'<em>'+open(d).length+'</em>':'')+'</a>').join('');
 const controls='<div class="spread desktools"><div class="line">'+b('simple11','随手记','link')+switch6()+'<span>'+d.date+'</span><span id="sync" role="status">✓ 已同步</span></div><div class="actions"><select aria-label="跳转目录" class="quicklinks">'+opt(chapters,chapters[0])+'</select>'+(a?b('wechat','粘贴微信','wx')+b('add:event:'+(a==='FZ'?'SDMT':'热力追踪')+':'+a,'＋ 记录'):'')+b('recent','最新变化','compact')+b('todo','待完善','compact')+b('nav:close','收班检查','primary')+'</div></div><div id="problem" role="alert"></div>';
 const intake=a?intake7(d):'';if(mode6==='letter')return controls+intake+letterHome(d);
 const nav='<aside><strong>汇报目录</strong>'+jumps+'<div class="asideend"><b>收班进度</b>'+areas.map(z=>small(z+'　'+(d.ok[z]?'✓ 已确认':'待确认'))).join('')+small('汇总　'+(d.lead||'待指定'))+'</div></aside>';
 const doc='<article class="paper"><div class="chapter" id="part0"><div class="spread" ><div><span class="eyebrow">FZ  /  DAILY OPERATIONS</span><h1>MOD Recap</h1></div><div >'+pill(finalized(d)?'已定稿':latest(d)?'定稿后有修订':a?'可编辑 '+areasHere.join(' / '):areas.some(z=>corre(db,d,me,z))?'临时更正':'只读')+'<div id="peers"></div></div></div>'+
 dashboard(d)+'</div>'+taskView(d)+notices(d)+auditTable(d)+Object.values(groups).map((ss,i)=>group(d,i+3,ss)).join('')+special(d,'va',7)+sickTable(d)+special(d,'signal',9)+special(d,'down',10)+header(11,small(later(d.date)+' · 仅显示 MOD 资格名单'))+tomorrow(d)+'</div></article>';
 return controls+intake+'<div class="layout">'+nav+doc+'</div>';
}

const pending=new Map(),peers=new Map(),presence=new BroadcastChannel(storage+'-presence'),instance=crypto.randomUUID();
let timeout,flight,problem,remote=false,ime=false,selection=null;
const inlineEl=key=>[...main.querySelectorAll('[data-key]')].find(el=>el.dataset.key===key);
const marker=(text,bad=false)=>{const el=$('#sync');if(el){el.textContent=text;el.classList.toggle('bad',bad)}};
function autosize(el){if(el?.tagName==='TEXTAREA'){el.style.height='0px';el.style.height=el.scrollHeight+3+'px'}}
function navUpdate(){
 if(view!=='home')return;
 const idx=[...main.querySelectorAll('.chapter')].filter(n=>n.getBoundingClientRect().top<155).at(-1)?.id.slice(4)||'0';
 main.querySelectorAll('[data-jump]').forEach(n=>n.classList.toggle('chosen',n.dataset.jump===idx));
}
window.addEventListener('scroll',navUpdate,{passive:true});
function online(){
 if(!$('#peers'))return;
 const others=[...peers.values()].filter(p=>Date.now()-p.time<6300);
 $('#peers').textContent=others.length?'● '+[...new Set(others.map(p=>p.who+(p.place?' · 正在编辑 '+p.place:' · 在线')))].join('，'):'● '+me+' · 在线';
}
function ping(){const e=document.activeElement;presence.postMessage({instance,who:me,place:e?.dataset?.s||'',time:Date.now()});online()}
presence.onmessage=e=>{if(!peers.has(e.data.instance))ping();peers.set(e.data.instance,e.data);online()};
setInterval(ping,2900);
function initSheet(){
 if(view!=='home')return;
 if(compact11){ping();const z=draft7();if($('#paste7')&&z.src.trim()&&!z.items.length&&!z.busy8&&!z.error&&!z.done)queueMicrotask(()=>{if(z===draft7()&&$('#paste7')&&compact11)analyze7(z)});return}
 if(mode6==='letter'){const j=$('.quicklinks');if(j)j.onchange=()=>locate6(j.selectedIndex);online();ping();return}prepareSheet();main.querySelectorAll('textarea.cell').forEach(autosize);online();navUpdate();ping();
 const j=$('.quicklinks');if(j)j.onchange=()=>mode6==="letter"?locate6(j.selectedIndex):jump(j.selectedIndex);
}
function jump(i){if(view==='home'&&mode6==='letter'){locate6(+i);return}expandSection(i);const e=$('#part'+i);if(e)e.scrollIntoView({block:'start'})}
window.addEventListener('resize',()=>main.querySelectorAll('textarea.cell').forEach(autosize));
function repaint(){
 const current=document.activeElement,focus=current?.dataset.key,pos=window.scrollY,top=current?.getBoundingClientRect().top;
 const start=current?.selectionStart,end=current?.selectionEnd;
 render();
 const el=focus&&inlineEl(focus);
 if(el){el.focus({preventScroll:true});if(start!=null)el.setSelectionRange(start,end);window.scrollBy(0,el.getBoundingClientRect().top-top)}
 else window.scrollTo(0,pos);
}
function capture(el){
 const {key,k,s,area}=el.dataset,[id,f]=key.split('|');
 const old=pending.get(key),r=day().rows[id]||skeleton(k,s,area,id);
 const base=old?.base??el.dataset.base??'';
 pending.set(key,{key,k,s,area,id,f,base,input:el.value,valid:el.validity.valid,run:db.run,date:db.date,who:me});
 el.classList.add('dirty');autosize(el);
 if(problem&&!problem.conflict){problem=null;$('#problem').innerHTML=''}
 if(!problem)marker('正在编辑…');clearTimeout(timeout);if(!ime&&!problem)timeout=setTimeout(flush,700);
}
main.addEventListener('compositionstart',()=>{ime=true;clearTimeout(timeout)});
main.addEventListener('compositionend',e=>{ime=false;if(e.target.dataset.key)capture(e.target)});
main.addEventListener('input',e=>{if(e.target.dataset.key)capture(e.target)});
main.addEventListener('focusin',e=>{if(e.target.dataset.key)ping()});
main.addEventListener('focusout',e=>{
 if(e.target.tagName==='TEXTAREA'&&e.target.dataset.key){
  const t=e.target;selection={id:t.dataset.key.split('|')[0],text:t.value.slice(t.selectionStart,t.selectionEnd)};
 }
 if(e.target.dataset.key)setTimeout(()=>{if(!pending.size&&!flight&&remote&&!dlg.open&&view==='home'&&!document.activeElement?.dataset.key)refreshSheet();ping()},120)
});
function refreshSheet(){if(view!=='home'||dlg.open||pending.size||flight||ime||$('.inline6'))return;remote=false;db=read();repaint()}
function displayIssue(){
 const {key,message,existing,conflict}=problem,p=pending.get(key);
 marker('未保存 · 请核对',true);inlineEl(key)?.classList.add('invalid');
 $('#problem').innerHTML='<b>'+esc(p.s+' · '+p.f)+'</b>　'+esc(message)+(conflict?'<p>最新内容：'+esc(existing||'空白')+'</p><p>我的输入：'+esc(p.input||'空白')+'</p>':'')+
 '<div class="actions">'+b('locate','定位输入')+b('discardCell','放弃此格输入')+(conflict?b('resolve','采用我的输入','primary'):b('retry','重试保存','primary'))+'</div>';
}
async function flush(){
 clearTimeout(timeout);
 if(flight)return flight.then(ok=>ok&&pending.size?flush():ok);
 if(problem||ime)return false;
 if(!pending.size)return true;
 const batch=[...pending.values()];let cur=batch[0],existing,conflict=false;
 marker('保存中…');
 flight=(async()=>{
 try{
  const saved=await tx((x,d,u)=>{
   const versions={};
   if(view==='close')check(preview.date===d.date&&preview.rev===d.rev&&preview.run===x.run&&!finalized(d),'预览已变化，请保留输入，刷新后重新核对');
   for(const p of batch){
    cur=p;
    if(p.k==='mailpick'){
     check(canSign(x,d,u),'仅汇总 MOD 可勾选');log(d,u,'调整邮件交接项',d.picks,p.input);d.picks=p.input;continue
    }
    const {id,k,s,area,f,input}=p,prev=d.rows[id],r=prev||skeleton(k,s,area,id);
    check(p.date===d.date&&p.run===x.run&&p.who===u,'日期或身份已变化，请复制保存输入');
    check(writable(x,d,u,r)&&r.origin===d.date,'当前权限不允许修改');
    check(p.valid,'请核对时间或人数');check(!private5(input),'请移除个人号码或链接');
    existing=f==='状态'?r.state:r.v[f]??'';
    if(existing!==p.base&&input!==existing&&!(f==='状态'&&versions[id])){conflict=true;throw Error('另一窗口已修改此格，请核对')}
    const next=clone(r);
    if(k==='event'&&f==='简述')check(input.trim(),'事件简述不能为空');
    if(k==='event'&&['简述','处理经过','待确认结果'].includes(f))delete next.v.邮件正文;
    if(f==='状态'){
     check(!['未填写','无异常','未执行'].includes(input)||!Object.keys(next.v).length,'已有内容，请先清空，或保留已填写');
     check(input!=='已填写'||Object.keys(next.v).length,'请先填入实际内容');
     next.state=input;
    }else{
     if(input.trim())next.v[f]=input;else delete next.v[f];
     next.state=Object.keys(next.v).length?(r.state==='待确认'?'待确认':'已填写'):'未填写';
    }
    const t=now();Object.assign(next,{ver:r.ver+1,by:r.by||u,created:r.created||t,who:u,time:t});
    d.rows[id]=next;versions[id]=next;log(d,u,s+' · '+f,prev,next,area);
   }
   return versions;
  });
  for(const p of batch){
   const latest=pending.get(p.key),el=inlineEl(p.key);if(el)el.dataset.base=p.input;
   if(latest===p){pending.delete(p.key);el?.classList.remove('dirty','invalid')}
   else if(latest)latest.base=p.input;
   if(p.k==='mailpick')continue;const statusEl=inlineEl(p.id+'|状态');if(statusEl&&!pending.has(p.id+'|状态'))statusEl.dataset.base=statusEl.value=saved[p.id].state;
  }
  document.querySelectorAll('[data-total]').forEach(e=>e.textContent=total(day(),e.dataset.total));
  marker('✓ 已保存 '+now().slice(11));saved6();status13();remote=true;const h=$('.handover');if(h)h.outerHTML=taskView(day());return true;
 }catch(err){problem={key:cur.key,message:err.message,conflict,existing};displayIssue();return false}
 finally{flight=null;if(pending.size&&!problem&&!ime)timeout=setTimeout(flush,500);else if(!pending.size&&!main.contains(document.activeElement)&&!dlg.open)refreshSheet()}
 })();return flight;
}
function fix(a){
 const p=pending.get(problem.key),el=inlineEl(p.key);
 if(p.k==='mailpick'){if(a==='discardCell'){pending.delete(p.key);problem=null;go('close')}else if(a==='retry'){problem=null;flush()}return}if(a==='locate'){el.scrollIntoView({block:'center'});el.focus();return}
 if(a==='discardCell'){
  const r=read().days[db.date]?.rows[p.id];el.value=p.f==='状态'?r?.state||'未填写':r?.v[p.f]||'';el.dataset.base=el.value;pending.delete(p.key);el.classList.remove('dirty');
 }else if(a==='resolve')p.base=problem.existing;
 el.classList.remove('invalid');$('#problem').innerHTML='';problem=null;
 if(!pending.size){if(view==='close')go('close');else refreshSheet();marker('已读取当前版本')}else flush()
}
function fromText(id){
 const r=day().rows[id];
 if(!r){say('请先输入运营记录，再将其设为跟进');return}
 const summary=selection?.id===id&&selection.text||r.v.异常||r.v.日常运营||r.v.跨景点信息||r.v.次日交接||r.v.临时安排||r.v.早检||r.v.清场;
 if(!summary){say('请选择需要跟进的正文');return}
 const found=list(day(),'event',r.s).find(e=>e.source===id&&e.v.简述===summary.slice(0,500)&&e.v.进度!=='已完成');
 if(found){editor(found);return}
 const event=skeleton('event',r.s,r.area,crypto.randomUUID());event.source=id;event.state='已填写';event.v={分类:'其他',时间:now().slice(11,16),简述:summary.slice(0,500)};
 editor(event,true);$('#track').checked=true;$('#follow').hidden=false;get('负责人').scrollIntoView({block:'center'});status('选择班次或人员后保存');
}

document.addEventListener('keydown',e=>{if(view==='home'&&(e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='s'){e.preventDefault();if(edit)save(true);else if(!dlg.open)flush()}});
function omissions(d){
 const missing=[
 [2,dutySlots(d).filter(s=>!list(d,'audit',s).some(r=>r.by===d.duty[s]&&r.state!=='未填写')).join('、')],
 ...Object.values(groups).slice(0,3).map((ss,i)=>[3+i,ss.filter(s=>!d.rows['ops-'+s]||d.rows['ops-'+s].state==='未填写').join('、')]),
 [8,sickSites.filter(s=>forms.sick.some(k=>!d.rows['sick-'+s]?.v[k])).join('、')],
 [11,areas.filter(a=>!d.rows['next-'+a]).join('、')]].filter(([,value])=>value);
 for(const r of rows(d)){
 if(r.k==='audit'&&!d.duty[r.s])continue;if(r.state==='待确认'&&!r.v.进度)missing.push([({audit:2,va:7,sick:8,signal:9,down:10,next:11})[r.k]??(3+Object.values(groups).findIndex(g=>g.includes(r.s))),r.s+' 待确认']);
 }
 return missing
}
function gaps(d){
 const missing=omissions(d);
 return missing.length?'<div class="note"><b>建议核对 · 点击补填，空白不会自动转为 N/A</b><div class="line">'+missing.map(([i,v])=>b('gap:'+i,chapters[i]+' · '+v,'link')).join('')+'</div></div>':'';
}

const enums={分类:cats,进度:stages};
function field(k,v='',type='',options=null){
 const n='name="'+esc(k)+'"',wide=['邮件正文','简述','处理经过','下一步','待确认结果','关闭结果','现场问题','处理反馈','早检','日常运营','异常','清场','跨景点信息','临时安排','次日交接','原因','备注','响应结果','预计确认','授权原因'].includes(k);
 type=type||(['时间','来源时间','响应时间','恢复时间','Ready'].includes(k)?'time':['发生日期','提醒截止'].includes(k)?'date':k==='预计确认'?'datetime-local':['设备交接','投入','退出','今日','明日','提前下客人数','疏散人数'].includes(k)?'number':'text');
 const choices=options||enums[k];
 return '<label class="'+(wide?'wide':'')+'">'+esc(k)+(choices?'<select '+n+'>'+opt(choices,v)+'</select>':wide&&type==='text'?'<textarea maxlength="500" '+n+'>'+esc(v)+'</textarea>':'<input '+n+' type="'+type+'" '+(type==='number'?'min="0" max="99999"':'')+' maxlength="90" value="'+esc(v)+'">')+'</label>';
}
const get=k=>dlg.querySelector('[name="'+k+'"]'),val=k=>get(k)?.value.trim()||'';
const status=t=>{if($('#saveState'))$('#saveState').textContent=t};
function modal(title,html,buttons){
 dlg.innerHTML='<div class="content stack"><div class="spread"><h2>'+esc(title)+'</h2>'+b('done','关闭','link')+'</div>'+html+'</div><footer class="spread"><small role="status" id="saveState"></small><div class="actions">'+buttons+'</div></footer>';
 if(!dlg.open)dlg.showModal();dlg.querySelector('.content').scrollTop=0;
}
function abandon(){wxExit();clearTimeout(saveTimer);dlg.close();dlg.innerHTML='';dlg.oninput=null;edit=null;dirty=false;db=read();render()}
function editor(r,fresh=false){
 const d=day(),{k,s,v}=r,allowed=writable(db,d,me,r),ev=k==='event',carry=r.origin!==d.date,onlyTask=carry||s==='General'&&r.by&&r.by!==me&&!corre(db,d,me,r.area);
 edit={r:clone(r),fresh,blocked:false,seq:0};
 let states=['未填写','已填写','待确认'];
 if(!['event','sick','next'].includes(k))states.push('无异常');
 if(k==='audit')states.push('未执行');
 const scope=areas.filter(a=>can(db,d,me,a));
 const fields=keys(k,s);
 let body=small(d.date+' · '+r.area+(r.by?'　原记录 '+r.by+'　最近修改 '+r.who+' '+r.time:'　未填写'))+
 (carry?note('承接 '+r.origin+' 的原事项，只能更新跟进。'):!allowed?note('当前身份只读。本人审计、跨组更正及已关闭事项受单独限制。'):note('仅填运营事实。请勿输入游客、人事、医疗信息或真实资料。'))+
 '<fieldset class="fields" '+(!allowed||onlyTask?'disabled':'')+'>'+
 (fresh&&['event','va','down','signal'].includes(k)?field('景点',s,'',sites.filter(t=>t==='General'?ev:scope.includes(areaFor(t))&&(k!=='va'||['WTP','热力追踪'].includes(t)))):'')+
 (fresh&&(s==='General'||ev)&&scope.length>1?'<div id="region" '+(s==='General'?'':'hidden')+'>'+field('负责组',r.area,'',scope)+'</div>':'')+
 field('填写状态',r.state,'',states)+'<div id="values" class="fields wide">'+fields.map(f=>field(f,v[f],k==='va'&&f==='时间'?'text':'',f==='分类'?['',...cats]:k==='next'?['',...db.qualified]:null)).join('')+'</div></fieldset>';
 if(ev)body+=small('邮件正文可选，留空时按事件字段生成。提醒截止与需要跟进二选一。');if(ev&&r.linked)body+=note('已关联 Downtime，共用事件时间。');if(ev||k==='general'){
  body+='<label><input id="track" type="checkbox" '+(v.进度?'checked disabled':allowed?'':'disabled')+'> '+(ev?'需要跟进':'明确持续到下一班或下一日')+'　'+esc(r.num||'')+'</label><fieldset id="follow" class="fields" '+(!allowed?'disabled':'')+'>'+follow.map(f=>field(f,v[f],'',f==='负责人'?['',...selectedSlots(),...db.qualified]:null)).join('')+'<div class="wide">'+small(v.确认人?'确认人 '+v.确认人+' · '+v.确认时间:'负责人、下一步和预计确认留空时标为待确认。')+'</div></fieldset>';
 }
 body+='<div id="conflict"></div>';
 modal(titles[k]+' · '+s,body,allowed?b('save','保存','')+b('done','完成','primary'):b('done','返回','primary'));
 const toggle=()=>{
  $('#values').hidden=['无异常','未执行'].includes(val('填写状态'))&&!fields.some(f=>val(f));
  if($('#region'))$('#region').hidden=(val('景点')||s)!=='General';
  if($('#track')){$('#follow').hidden=!$('#track').checked;get('关闭结果').parentElement.hidden=val('进度')!=='已完成'}
 };
 toggle();
 if(!allowed)return;
 dlg.oninput=e=>{
  if(e.target===get('景点')||e.target===get('负责组')){
   const dest=val('景点')||s;
   dlg.querySelector('h2').textContent=titles[k]+' · '+dest;
   dlg.querySelector('.content>small').textContent=d.date+' · '+(dest==='General'?(val('负责组')||r.area):areaFor(dest))+'　新记录';
   toggle();if(!dirty)return;
  }
  if(e.target!==get('填写状态')&&val('填写状态')==='未填写')get('填写状态').value='已填写';
  toggle();dirty=true;edit.seq++;clearTimeout(saveTimer);
  if(edit.blocked)return;
  const closing=$('#track')?.checked&&val('进度')==='已完成';
  status(closing?'关闭时请填写结果并保存':'待自动保存…');
  if(!closing)saveTimer=setTimeout(()=>save(false),1100);
 };
}
async function save(manual){
 if(!edit||saving||edit.blocked)return false;
 if(!dirty)return true;
 const {r,fresh,seq}=edit,k=r.k,s=val('景点')||r.s,area=s==='General'?(val('负责组')||r.area):areaFor(s);
 const state=val('填写状态'),v={};clearTimeout(saveTimer);
 const tracking=$('#track')?.checked,closing=tracking&&val('进度')==='已完成';
 try{
  check(state&&state!=='未填写','请选择状态或填写内容');
  if(k==='general'&&tracking)check(keys(k,s).some(f=>val(f)),'请填写需延续的跨景点事项');
  check(!dlg.querySelector(':invalid'),'请核对日期或数字');
  for(const f of keys(k,s))if(val(f))v[f]=val(f);
  if(state==='无异常'||state==='未执行')check(!Object.keys(v).length&&!tracking,'请先核对并清空原内容');
  if(k==='event'){check(!v.提醒截止||!tracking&&v.提醒截止>=db.date,'持续提醒请填今天或以后的日期，不能同时设为待办');if(r.v.邮件正文&&r.v.邮件正文===v.邮件正文&&['时间','简述','处理经过','待确认结果'].some(f=>v[f]!==r.v[f]))delete v.邮件正文}if(k==='event')check(v.分类&&v.简述&&v.时间,'请填写分类、时间及简述');
  if(state==='已填写')check(Object.keys(v).length,'请填写内容');
  if(tracking)for(const f of follow)if(val(f)&&(closing||f!=='关闭结果'))v[f]=val(f);
  if(closing){check(r.num,'请先保存待办');check(v.关闭结果,'请输入关闭结果');if(!manual||!recapConfirm('确认关闭？将保留结果、确认人和时间。'))return false;v.确认人=me;v.确认时间=now()}
  check(!/1[3-9]\d{9}|https?:\/\/|\d{17}[xX0-9]/.test(JSON.stringify(v)),'请去掉个人号码或外部链接');
  saving=true;
  const saved=await tx((x,d,u)=>{
   const prev=d.rows[r.id];
   if(r.linkId&&!prev){
    const parent=d.rows[r.linkId];check(parent&&!parent.linked&&parent.ver===r.linkVer&&writable(x,d,u,parent)&&parent.s===s,'原记录有变化，请重新关联');
    const before=clone(parent);parent.linked=r.id;parent.ver++;parent.who=u;parent.time=now();log(d,u,'关联 Downtime',before,parent,area)
   }
   check(writable(x,d,u,prev||{...r,s,area}),'权限已变化，请联系授权管理人员');
   if((prev?.ver||0)!==r.ver){edit.blocked=true;
    $('#conflict').innerHTML=note('当前记录已被 '+prev.who+' 更新。你的输入仍在上方。',true)+
      '<div class="editlog">'+esc(prev.state+' · '+details(prev))+'</div>'+b('reload','放弃本地并读最新')+b('merge','已对照，继续合并');
    $('#conflict').scrollIntoView({block:'end'});edit.latest=clone(prev);throw Error('同条冲突，未覆盖他人记录')}
   check(!prev?.v.进度||tracking,'请通过关闭结果结束跟进');
   if(['va','signal','down'].includes(k))check(!list(d,k,s).some(i=>i.id!==r.id&&(state==='无异常'||i.state==='无异常')),'已有记录，请修改原记录');
   const t=now(),next={...(prev||r),s,area,v,state,ver:r.ver+1,who:u,time:t,by:prev?.by||u,created:prev?.created||t};
   if(prev?.linkId){check(state!=='无异常','有关联记录，请保留事件');const parent=d.rows[prev.linkId];check(parent?.v.时间===v.时间,'请从原事件更新发生时间')}
   if(prev?.linked&&d.rows[prev.linked]&&v.时间!==prev.v.时间){const dt=d.rows[prev.linked],copy=clone(dt);dt.v.时间=v.时间;dt.ver++;dt.time=t;dt.who=u;log(d,u,'同步事件时间',copy,dt,area)}
   if(tracking){const t=v.负责人||'';next.assignDate=t===r.v.负责人&&r.assignDate?r.assignDate:t.startsWith('次日 ')?later(d.date):d.date}if(tracking&&!next.num)next.num='MOD-'+String(++x.seq).padStart(4,'0');
   d.rows[r.id]=next;log(d,u,s+' · '+titles[k],prev,next,area);return next;
  });
  edit.r=clone(saved);edit.fresh=false;dirty=seq!==edit.seq;
  for(const f of ['景点','负责组'])if(get(f))get(f).disabled=true;
  if(saved.num)$('#track').disabled=true;
  status('已保存 · '+saved.time.slice(11)+' '+(saved.num||''));
  if(closing){abandon();say('已关闭 '+saved.num)}
  else if(dirty)saveTimer=setTimeout(()=>save(false),900);
  return !dirty;
 }catch(err){status('未保存 · '+err.message);return false}finally{saving=false}
}
function add(k,s,a){
 const multi=['event','general','va','signal','down'].includes(k)||k==='audit'&&!!day().rows[k+'-'+s];
 editor({id:multi?crypto.randomUUID():k+'-'+s,k,s,area:a,ver:0,state:'未填写',origin:db.date,v:k==='event'?{时间:now().slice(11,16)}:{}},true);
}
function assignment(d){
 return page('每日手选 MOD',d.date)+(d.previousPlan?.length?note('昨日预报，仅供选人参考 · '+d.previousPlan.map(p=>p.site+' '+Object.entries(p.v).filter(([,name])=>name).map(([slot,name])=>slot+' '+name).join(' / ')).join('　')+(d.previousLead?'　建议汇总 '+d.previousLead:'')):'')+note('TA GSM 及以上可每日选择班次和当日汇总 MOD。可兼班、留空、拆分中班或代班。保存变更后需重新确认。')+'<section>'+rosterForm(d)+b('roster','保存当日排班','primary')+ '</section>'+nextBox12(d,manager(db,me))+(!(manager(db,me)||canSign(db,d,me))||past14?'':'<details><summary>运营日管理</summary>'+note('次日需重新手选当值人员，不修改轮岗。')+b('advance','进入 '+later(d.date))+'</details>')
}
const adminVal=name=>main.querySelector('[name="'+name+'"]').value;
async function configure(action,id){
 const expected=day().rev;
 await tx((x,d,u)=>{
  check(canRoster(x,u)&&d.date===x.date,'仅可调整当前运营日排班');check(expected===d.rev,'数据有更新，请刷新后再配置');
  if(action==='roster'){
   const duty=readPlan(main),lead=adminVal('汇总 MOD');
   check(!lead||Object.values(duty).includes(lead),'汇总人需在当日值班名单中');
   const before={...d.duty,汇总:d.lead};
   check(lead!==d.lead||slots.some(s=>(d.duty[s]||'')!==duty[s]),'排班没有变化');
   for(const a of areas)if(slots.some(s=>s.startsWith(a)&&(d.duty[s]||'')!==(duty[s]||''))){delete d.ok[a];delete d.signed[a+'C']}
   for(const s of slots)if((d.duty[s]||'')!==(duty[s]||''))delete d.signed[s];d.duty=duty;d.lead=lead;log(d,u,'调整当值与汇总人',before,{...duty,汇总:lead});
  }
 });render();say('已更新并记录变更');
}

function mail(d){return mail10(d)}
function previewHTML(d){return mail(d).html.replace(/ style="[^"]*"/g,'')}
function subject(r){return r.v.简述||r.v.跨景点信息||r.v.临时安排||r.v.次日交接||'持续事项'}
function snap(d){const {duty,lead,date,ok,rows,rev,picks,signed}=d;return clone({duty,lead,date,ok,rows,rev,picks,signed,stamps7:d.stamps7,nextLead12:d.nextLead12,log:d.log.map(l=>({after:{id:l.after?.id}}))})}
function closePage(d){
 const old=preview.run!==db.run||preview.date!==d.date||preview.rev!==d.rev;
 const ready=areas.every(a=>d.ok[a])&&allSigned(d),done=finalized(d),lead=canSign(db,d,me),copy=done&&lead&&!old;
 const status=old?'预览已过期':done?'定稿 V'+latest(d).n:latest(d)?'待形成修订版':'汇总预览';
 const steps=areas.map(a=>'<div><b>'+a+' 收班 · '+esc(d.duty[a+'C']||'空班')+'</b>'+small(d.ok[a]?d.ok[a].who+' 已确认 '+d.ok[a].time.slice(11):'待本组确认')+
 (!d.ok[a]&&primary(db,d,me,a)?b('sign:'+a,'确认 '+a+' 晚班及本组','primary',old||pendingShifts(d,a).some(k=>d.duty[k]!==me)):'')+'</div>').join('');
 const waiting=areas.flatMap(a=>pendingShifts(d,a).filter(k=>d.duty[k]!==me));
 return '<div id="problem" role="alert"></div>'+page('收班检查',subject10(preview)+' · 数据版本 '+preview.rev+(old?' · 当前 V'+d.rev:''),'<span id="sync" role="status">'+(old?'待核对':'✓ 已同步')+'</span>'+b('nav:home',done?'返回修订':'返回填写')+b('refresh','刷新预览'))+
 '<div class="tabs5">'+b('showchecks','收班核对')+b('showmail','邮件预览')+'</div><div class="split5"><section class="checks5">'+

 '<div id="review12">'+review12(d,old,done,steps)+'</div>'+photosClose7(d)+
 '<div class="actions space">'+(!done&&!old?b('pin','暂存'):'')+(sessionStorage.getItem(storage+'-preview-'+me)?b('resume','查看暂存'):'')+
 (lead&&!done?b('final',latest(d)?'定稿修订版并复制正文':'确认定稿并复制正文','primary',!ready||old):'')+
 b('export','导出当前预览')+'</div>'+
 (lead&&!old?tools10(d,copy)+(copy?sendBox11(d):''):'')+'</section><section class="mail"><div class="mailtop"><b>邮件预览</b>'+small(done||old?'只读快照':'点击正文或单元格修改')+''+pill(status)+'<small>'+subject10(preview)+'</small></div><div id="liveMail">'+previewHTML(preview)+'</div></section></div>';
}
async function signing(a){
 const seen=preview;
 await tx((x,d,u)=>{
  check(x.run===seen.run&&d.rev===seen.rev&&d.date===seen.date,'预览已过期，须刷新重新确认');
  if(a){
   check(!pendingShifts(d,a).some(k=>d.duty[k]!==u),'尚有未确认的其他班次');
   for(const k of pendingShifts(d,a))stamp(d,k,u,'');
   check(primary(x,d,u,a)&&!d.ok[a],'仅本组收班 MOD 可确认');
   d.signed[a+'C']=d.ok[a]={who:u,time:now()};log(d,u,a+' 收班确认',null,d.ok[a]);
  }else{
   check(allSigned(d)&&canSign(x,d,u)&&areas.every(z=>d.ok[z])&&!finalized(d),'需两组确认和指定汇总 MOD');
   guard13(d);const n=d.finals.length+1;log(d,u,'定稿 V'+n,null,{汇总人:u});
   d.finals.push({...snap(d),n,time:now(),who:u});
  }
 });preview={...snap(day()),run:db.run};render();say(a?a+' 已确认':'已保存定稿，邮件尚未发送');
}
function download(filename,text){
 const a=document.createElement('a');a.href=URL.createObjectURL(new Blob(['\ufeff',text],{type:filename.endsWith('html')?'text/html':'application/json'}));
 a.download=filename;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),3000);
}
function showValue(v){if(!v)return '—';if(v.k)return v.by+' 记录 · '+v.state+' · '+details(v);if(Array.isArray(v))return v.join('、');return entries(v).filter(([k])=>k!=='id').map(([k,t])=>k+' '+(k==='until'?new Date(t).toLocaleString():t||'空')).join(' · ')}
function filtered(){
 const d=db.days[filters.date]||day();
 return d.log.filter(l=>(!filters.site||l.after?.s===filters.site)&&(!filters.category||l.after?.v?.分类===filters.category)&&(!filters.stage||l.after?.v?.进度===filters.stage));
}
function history(){
 const d=db.days[filters.date]||day();
 return page('历史与修订','仅保留当前运营日和未确认发送的历史。',b('json','导出筛选结果'))+
 '<section><div class="line">'+field('运营日',d.date,'',Object.keys(db.days).reverse())+field('景点',filters.site,'',['全部',...sites])+field('类别',filters.category,'',['全部',...cats])+field('待办状态',filters.stage,'',['全部',...stages])+b('find','查询','primary')+'</div></section>'+
 history11(d)+'<h2 class="space">定稿版本</h2><section>'+(d.finals.slice().reverse().map(f=>'<div class="item spread"><div><b>'+f.date+' · 定稿 V'+f.n+'</b>'+small(f.who+' · '+f.time+' · 数据 V'+f.rev)+'</div>'+b('snapshot:'+d.date+':'+f.n,'查看原稿')+'</div>').join('')||'该日尚无定稿')+'</section><h2 class="space">变更记录</h2>'+
 (filtered().map(l=>'<details><summary>V'+l.rev+'　'+esc(l.title)+'　<span class="sub">'+esc(l.who+' · '+l.time)+'</span></summary><div class="editlog">'+small('修改前')+esc(showValue(l.before))+small('修改后')+esc(showValue(l.after))+'</div></details>').join('')||'<section>无匹配记录</section>');
}
function roleLabel(d,u){
 const shifts=slots.filter(s=>d.duty[s]===u);
 if(shifts.length)return shifts.join(' / ')+(d.lead===u?' · 汇总':'');
 if(manager(db,u))return '授权管理';
 if(db.qualified.includes(u))return d.grants.some(g=>g.u===u&&g.until>Date.now())?'临时授权':'未当值 MOD';
 return db.viewers.includes(u)?'主管只读':'候选人员';
}
function render(){
 banner12();document.body.classList.toggle('compact11',compact11&&view==='home');const d=day(),mg=canRoster(db,me);
 const menu={home:'今日汇报',close:'收班检查',history:'历史查询',...(mg?{admin:'每日排班'}:{}),guide:'填写帮助'};
 if(!menu[view])view='home';
 $('#identity').textContent=me+' · '+roleLabel(d,me)
 $('#nav').innerHTML=entries(menu).map(([k,t])=>b('nav:'+k,t,view===k?'active':'')).join('');
 const expanded=[...main.querySelectorAll('details[open]')].map(e=>e.id).filter(Boolean);
 if(!db.viewers.includes(me)&&!db.qualified.includes(me)&&view!=='guide'){main.innerHTML=note('此账号没有查看权限。');return}
 main.innerHTML=({home:()=>home(d),close:()=>closePage(d),history,admin:()=>assignment(d),guide})[view]();
 main.querySelectorAll('.plan5').forEach(updatePlan);main.classList.toggle('write',view==='home');main.classList.toggle('closing5',view==='close');initSheet();decorate6();status13();orientation(d);for(const id of expanded)document.getElementById(id)?.setAttribute('open','');
}
function go(target){changes12=[];main.classList.remove('mailmode');db=read();view=target;if(target==='close')preview={...snap(day()),run:db.run};if(target==='history')filters={};render();window.scrollTo(0,0)}
channel.onmessage=async event=>{
 if(!storeDB)return;
 if(event?.fresh)cache=project14(event.fresh);else await updateStore();const fresh=read();tidy11(fresh);
 if(fresh.date===db.date&&fresh.run===db.run&&fresh.days[db.date]?.rev===day().rev&&fresh.days[db.date]?.sent11?.rev===day().sent11?.rev&&Object.keys(fresh.days).length===Object.keys(db.days).length&&!different(fresh.days,db.days))return;
 if(fresh.date===db.date&&fresh.run===db.run&&fresh.days[db.date].rev===day().rev&&!different(fresh.days[db.date].sent11,day().sent11)&&Object.keys(db.days).length===Object.keys(fresh.days).length){
 db=fresh;status13();return
 }
 if(fresh.date!==db.date||fresh.run!==db.run||!fresh.days[db.date]||Object.keys(db.days).some(date=>!fresh.days[date])){
 clearTimeout(inputTimer7);clearTimeout(timeout);pending.clear();fault13='';problem=null;preview=null;dirty=false;edit=null;photo7=null;if(dlg.open)dlg.close();dlg.innerHTML='';go('home');say('运营日或归档已更新，请核对当前日期');return}
 markRemote12(fresh);if(view==='home'&&document.activeElement?.id==='paste7'){db=fresh;if(draft7().items.length)document.querySelector('#results7').innerHTML=result7(draft7());marker('协作有更新');return}
 if(view==='home'&&!dlg.open){remote=true;if(pending.size||flight||ime||document.activeElement?.dataset.key){marker('协作有更新 · 输入保留');return}refreshSheet();return}if(dlg.open){if(edit)status('其他窗口有更新，当前输入已保留');return}
 if(view==='close'&&(pending.size||flight||$('.inline6')||main.querySelector('[data-empty]:checked'))){
 const title=$('.pagehead .date');if(title)title.textContent='其他窗口已更新 · 本页选择暂留，请核对后刷新预览';say('预览已过期，请刷新后核对');return}
 if(view==='admin'){say('当日有更新，提交配置前请重新打开每日排班');return}
 db=read();render();
};
async function advance(){
 await tx((x,d,u)=>{
  const date=later(d.date),duty={};

  check(canSign(x,d,u)||manager(x,u),'仅汇总 MOD 或授权管理人员可切换运营日');check(d.rev===day().rev&&sent11(d)===sent11(day()),'切换前状态已变化，请刷新');const next=blank(date,duty,'');
  for(const r of open(d)){const v=carry11(r,date);if(v.assignDate===d.date)v.lastPerson=d.duty[v.v.负责人?.split(' ')[1]];next.rows[r.id]=v}
  x.days[date]=next;x.date=date;sweep11(x);
 });tidy11(db);preview=null;go('home');say('新运营日已建立，未结待办已带入，请手选今日排班。');
}
async function act(code){
 const [a,id,s,area]=code.split(':');
 if(['managerDemo','returnDemo','reset','qualify','grant','revoke'].includes(a))return
 if(['practiceParse','practiceWrite'].includes(a)){
 const text=$('#practiceMsg').value.trim()
 check(text&&!private5(text),'请使用虚构消息，并移除敏感信息')
 const r=suggest(text)
 const box=$('#practiceResult'),hint=$('#feedback')
 if(!r.s||!r.time){hint.textContent='补上时间和景点，再整理一次。';return}

 if(a==='practiceWrite'&&box.dataset.source===text){
 hint.textContent='练习完成 · '+r.s+'，未写入正式汇报。'
 localStorage.setItem(introKey,'1');box.innerHTML=b('nav:home','开始填写','primary');return
 }
 box.dataset.source=text
 box.innerHTML='<strong>'+esc(r.s+' · '+r.time)+'</strong><br>'+esc(brief10(text))+'<br>'+b('practiceWrite','模拟确认写入','primary')
 hint.textContent='归类正确后，请核对时间和内容。'
 return
 }
 if(a==='learn'||a==='skip')return learn(a)

 if(['locate','resolve','retry','discardCell'].includes(a))return fix(a);if(a==='refresh'&&view==='close'&&problem){if(recapConfirm('刷新将丢弃尚未写入的输入，确认已另行保留？')){pending.clear();problem=null;go('close')}return}
 if(!dlg.open&&!await flush())return;
 if(['date14','back14','defer14'].includes(a))return action14(a,id)
 if(past14&&['advance','reset','assign12'].includes(a))throw Error('请先返回今日')
 if(['undo13','restore13','inbox13','take13','drop13','retry13'].includes(a))return control13(a,id,s,code.split(':')[3]);if(a==='simple11'||a==='full11')auto13=false;
 if(a==='assign12')return assign12(id);
 if(a==='locate12')return locate12();
 if(a==='refresh'&&changes12.length&&!problem){await updateStore();return locate12()}
 if(['simple11','full11','example11','sent11','undo11'].includes(a))return act11(a,id);
 if(a==='rewrite10'){const r=draft7().items[id];if(r?.raw10){r.v.邮件正文=r.v.邮件正文===r.raw10?r.brief10:r.raw10;refresh7()}return}
 if(a.startsWith('v9'))return action9(a,id);if(a.startsWith('v8'))return action8(a,id);if(a.startsWith('v7'))return run7(a,id);if(['mode6','loc6','inline6','end6','all6','accept6','mailtop6'].includes(a))return act6(a,id);
 if(view==='close'&&main.querySelector('[data-empty]:checked')&&['add','edit','plan','proxy','batch','pin','resume'].includes(a)){say('请先确认勾选的专项或取消勾选');return}
 if(a==='final'||a==='accept6')guard13(day());if(a==='final'&&issues6(day()).length&&!main.querySelector('[data-empty]:checked'))return final6();
 if(['batch','proxy','approve','plan','saveplan','managerDemo','showmail','showchecks','returnDemo'].includes(a))return do5(a,id);

 if(view==='close'&&!dlg.open&&main.querySelector('[data-empty]:checked')&&['final','sign','nav','refresh'].includes(a)){say('尚有勾选的专项，请确认无记录或取消勾选');return}
 if(a==='gap'){mode6='form';if(dlg.open)abandon();go('home');jump(id);return}
 if(['recent','seen','seat','empty','pick','linkdt','fixclose'].includes(a))return action4(a,id);if(a==='wechat')return focus7();
 if(a==='todo')return modal('待完善',gaps(day())||note('当前检查范围内没有空白项。'),b('done','返回'));
 if(a==='fold')return toggleSection(id);
 if(['sample','parse','adopt','backwx'].includes(a))return wxAct(a);if(a==='follow')return fromText(id);if(a==='nav'){await updateStore();return go(id)}
 if(a==='refresh'){await updateStore();return go('close')}
 if(a==='done')return finish();
 if(a==='save')return save(true);
 if(a==='edit')return editor(day().rows[id]);
 if(a==='add'&&id==='va'){const v=can(db,day(),me,'FZ')?'WTP':'热力追踪';return add(id,v,areaFor(v))}if(a==='add')return add(id,s,area);
 if(a==='merge'){edit.r.ver=edit.latest.ver;edit.blocked=false;$('#conflict').innerHTML='';status('请逐项合并，点击保存');return}
 if(a==='reload'){const r=edit.latest;abandon();editor(r);return}
 if(['grant','revoke','qualify','roster'].includes(a))return configure(a,id);
 if(a==='sign'||a==='final'){
  if(recapConfirm(a==='sign'?'确认本人 '+[...pendingShifts(day(),id),id+'C'].join('、')+' 及本组内容？未填写将原样保留。':'确认定稿并复制正文？请在 Outlook 粘贴后自行发送。')){await signing(id);if(a==='final')await act('copy')}return;
 }
 const pk=storage+'-preview-'+me;
 if(a==='pin'){sessionStorage.setItem(pk,JSON.stringify(preview));say('已暂存于本窗口，仅自己可见');return}
 if(a==='resume'){const last=JSON.parse(sessionStorage.getItem(pk));check(last&&last.run===db.run&&last.date===db.date,'该暂存不属于当前运营日');preview=last;render();return}
 if(a==='copy'||a==='plain'||a==='subject10'){
  const actual=await updateStore(),d=actual.days[actual.date];
  check(actual.run===preview.run&&d.rev===preview.rev&&d.date===preview.date&&finalized(d)&&canSign(actual,d,me),'内容有变化，无法复制旧稿');
  const m=mail(latest(d));
  try{
   if(a==='copy')await navigator.clipboard.write([new ClipboardItem({'text/html':new Blob([m.html],{type:'text/html'}),'text/plain':new Blob([m.text],{type:'text/plain'})})]);
   else await navigator.clipboard.writeText(a==='subject10'?subject10(d):m.text);
   const msg=(a==='subject10'?'已复制主题':a==='plain'?'已复制纯文本':'已定稿，已复制正文 · '+(m.html.match(/<table /g)||[]).length+' 张表格')+'，尚未发送。';if($('#receipt10'))$('#receipt10').textContent=msg;say(msg);
  }catch{if($('#receipt10'))$('#receipt10').textContent='已定稿 · 复制失败，请重试或手动复制';modal('已定稿 · 请手动复制纯文本','<textarea readonly rows="12">'+esc(a==='subject10'?subject10(d):m.text)+'</textarea>',b('done','完成'));dlg.querySelector('textarea').select()}
  return;
 }
 if(a==='export'){
  const ok=finalized(day())&&preview.run===db.run&&preview.rev===day().rev&&day().date===preview.date;
  download('Recap-'+preview.date+'-V'+preview.rev+'.html','<!doctype html><meta charset="utf-8">'+(ok?'':'<b>预览 · 非定稿</b>')+mail(preview).html);return
 }
 if(a==='find'){const value=k=>adminVal(k)==='全部'?'':adminVal(k);filters={date:value('运营日'),site:value('景点'),category:value('类别'),stage:value('待办状态')};render();return}
 if(a==='json'){download('Recap-变更.json',JSON.stringify(filtered(),null,2));return}
 if(a==='snapshot'){
  const f=db.days[id].finals[Number(s)-1];
  modal(id+' · 定稿 V'+s,small('汇总 '+f.who+' · '+f.time)+'<div class="mail">'+previewHTML(f)+'</div>',(id===db.date&&canSign(db,day(),me)?b('restore13:'+id+':'+s+':'+day().rev,'恢复为工作稿'):'')+b('frozen:'+id+':'+s,'导出定稿')+b('done','返回'));return
 }
 if(a==='frozen'){download('Recap-'+id+'-定稿V'+s+'.html','<!doctype html><meta charset="utf-8">'+mail(db.days[id].finals[Number(s)-1]).html);return}
 if(a==='advance'&&sent11(day()))guard13(day());if(a==='advance'&&fault13)throw Error('请先处理未保存的草稿');if(a==='advance'&&recapConfirm(sent11(day())?'进入下一运营日？本日已确认发送，将永久清除本日定稿、明细和照片。保留未结待办及次日安排，未提交草稿单独存放，需本人处理。':'进入下一运营日？尚未确认发送，当前记录将保留，可从页面顶部返回补录。'))return advance();
}
document.addEventListener('click',async e=>{
 const el=e.target.closest('[data-a]');if(!el||el.disabled)return;
 try{await act(el.dataset.a)}catch(err){
  if(view==='close'&&!dlg.open&&!pending.size&&read().days[db.date]?.rev!==day().rev){db=read();render()}
  if(dlg.open)status(err.message);else say(err.message);
 }
});

function recapConfirm(message){return window.confirm(window.FZLanguage?.text(message) ?? message);}
