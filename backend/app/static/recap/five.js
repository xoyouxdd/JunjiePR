'use strict';
const suffix={O:'Opening',M:'Mid',M1:'Mid1',M4:'Mid4',C:'Closing'},onShift={};
const nextDuty=d=>Object.fromEntries(slots.map(k=>[k,d.rows['next-'+k.slice(0,2)]?.v[suffix[k.slice(2)]]||'']));
function headNames(duty,a){
 const map=new Map();
 for(const k of slots)if(k.startsWith(a)&&duty[k]){
 const u=duty[k];if(!map.has(u))map.set(u,[]);map.get(u).push(k.slice(2))
 }
 return [...map].map(([u,parts])=>u+'('+parts.join('/')+')').join(' / ')
}
function working(d,u,a){
 const mine=seats(d).filter(k=>k.startsWith(a)&&d.duty[k]===u),key=onShift[u+a];
 return mine.includes(key)?key:mine.filter(k=>!signed(d,k)).at(-1)||mine.at(-1)
}
function shiftLine(d){
 return areas.map(a=>'<div class="shift5"><strong>'+a+'</strong><div>'+seats(d).filter(k=>k.startsWith(a)).map(k=>{
 const sign=d.signed[k],ok=signed(d,k);
 return '<div class="seat5 '+(ok?'ok':me===d.duty[k]?'mine':'')+'"><b>'+k+'</b> '+esc(d.duty[k])+small(ok?(sign.actor?'代核 · '+sign.actor:'✓ 已确认')+' '+sign.time.slice(11,16):'待确认')+(sign?.reason?small(sign.reason):'')+'</div>'
 }).join('')+'</div></div>').join('')
}
function mine5(d){return seats(d).filter(k=>k[2]!=='C'&&d.duty[k]===me&&!signed(d,k))}
function handoverActions(d){
 const mine=mine5(d);
 return '<div class="actions5">'+(mine.length?b('batch','确认本人班次 · '+mine.join(' / '),'wx'):'')+areas.map(a=>primary(db,d,me,a)?pendingShifts(d,a).filter(k=>d.duty[k]!==me).map(k=>b('proxy:'+k,'代核 '+k+' · '+d.duty[k])).join(''):'').join('')+'</div>'
}
function dashboard(d){
 const mine=mine5(d);
 return '<div class="spread"><b>当日班次　'+seats(d).filter(k=>signed(d,k)).length+' / '+seats(d).length+' 已确认</b>'+
 (canRoster(db,me)?b('nav:admin','调整排班','link'):'')+'</div>'+shiftLine(d)+
 '<div class="spread controls5">'+areas.map(a=>{
 const ks=seats(d).filter(k=>k.startsWith(a)&&d.duty[k]===me);
 return ks.length>1?'<label>当前录入班次 <select data-selshift="'+a+'">'+opt(ks,working(d,me,a))+'</select></label>':''
 }).join('')+(mine.length?b('batch','确认本人班次 · '+mine.join(' / '),'wx'):small(primary(db,d,me,'FZ')||primary(db,d,me,'ZT')?'晚班在收班检查中确认。忘签时可注明原因代核。':'按实际班位分别记录审计。'))+'</div>'
}
function planLine(a,duty){
 const mode=duty[a+'M']?'常规 M':duty[a+'M1']||duty[a+'M4']?'拆分 M1 / M4':'无中班';
 return '<div class="plan5" data-plan="'+a+'"><div class="spread"><h2>'+a+' MOD</h2><select aria-label="'+a+' 中班模式" data-mode>'+opt(['常规 M','拆分 M1 / M4','无中班'],mode)+'</select></div><div class="inputs5">'+slots.filter(k=>k.startsWith(a)).map(k=>'<label data-code="'+k+'" '+(inactive(k,mode)?'hidden':'')+'>'+k+'<select name="'+k+'"><option value="">未安排</option>'+opt(db.qualified,duty[k])+'</select></label>').join('')+'</div><p></p></div>'
}
function inactive(k,mode){return k[2]==='M'&&(k.length===3?mode!=='常规 M':mode!=='拆分 M1 / M4')}
function readPlan(root){
 const values={};for(const e of root.querySelectorAll('[data-code]'))values[e.dataset.code]=e.hidden?'':e.querySelector('select').value;
 return values
}
function updatePlan(el){
 const a=el.dataset.plan;
 for(const e of el.querySelectorAll('[data-code]'))e.hidden=inactive(e.dataset.code,el.querySelector('[data-mode]').value);
 if($('#nextHint12')){const duty={...nextDuty(day()),...readPlan(el)},chosen=day().nextLead12||duty.FZC;$('#nextHint12').textContent='次日汇总 MOD · '+(chosen&&Object.values(duty).includes(chosen)?chosen:'待指定')+(day().nextLead12?'（管理人员指定）':'（跟随 FZC）')}
 el.querySelector('p').textContent='邮件抬头　'+(headNames(readPlan(el),a)||'未安排')
}
function rosterForm(d){return areas.map(a=>planLine(a,d.duty)).join('')+field('汇总 MOD',d.lead,'',['',...db.qualified])+small('拆分可只选 M1 或 M4。换人后原审计保留在历史，不转签。晚班空缺须先指定代班才能收班。')}
function tomorrow(d){
 return nextBox12(d)+areas.map(a=>'<div class="spread next5"><b>'+a+' MOD　'+esc(headNames(nextDuty(d),a)||'待排')+'</b>'+(can(db,d,me,a)?b('plan:'+a,'调整次日班次','link'):'')+'</div>').join('')
}
let approveState,lastActor='';
function stamp(d,k,u,reason){
 const before=d.signed[k]||null,after={who:d.duty[k],time:now(),...(reason?{actor:u,reason}:{})};
 d.signed[k]=after;log(d,u,k+(reason?' 代核 · '+reason:' 本班确认'),before,after)
}
function startApprove(k){
 const d=day(),ks=k?[k]:mine5(d);
 approveState={ks,proxy:!!k,rev:d.rev,date:d.date,run:db.run};
 modal(k?'晚班代核 · '+k:'本人班次确认',note(k?'请核对原班内容并记录原因。保留原执行人和审计，不代填审计结论。':'可一次确认多个班次，也可仅勾选已完成的班次。审计各自保留。')+
 ks.map(s=>'<label class="verify5"><input type="checkbox" checked name="sign5" value="'+s+'" '+(k?'disabled':'')+'><b>'+s+' · '+esc(d.duty[s])+'</b>'+reviewShift6(d,s)+small('审计　'+(list(d,'audit',s).filter(r=>r.by===d.duty[s]).map(r=>r.state+' '+details(r)).join('；')||'未填写'))+'</label>').join('')+
 (k?'<label>代核原因（必填）<textarea rows="3" id="why" maxlength="160" placeholder="例如，已下班忘签，已核对当班内容"></textarea></label>':''),b('approve',k?'确认代核':'确认所选班次','primary'))
}
let planSeen;
async function do5(a,id){
 const d=day();
 if(['showchecks','showmail'].includes(a)){main.classList.toggle('mailmode',a==='showmail');window.scrollTo(0,0);return}
 if(a==='managerDemo'){lastActor=me;me=db.managers[0];go('admin');return}
 if(a==='returnDemo'){me=lastActor||d.lead||db.people[0];lastActor='';folds.clear();go('home');return}
 if(a==='plan'){planSeen={rev:d.rev,date:d.date};modal('次日 MOD · '+later(d.date),planLine(id,nextDuty(d))+'<div id="nextHint12"></div>',b('saveplan:'+id,'保存次日安排','primary'));updatePlan(dlg.querySelector('.plan5'));return}
 if(a==='saveplan'){
 const duty=readPlan(dlg);
 await tx((x,d,u)=>{
 check(d.rev===planSeen.rev&&d.date===planSeen.date&&can(x,d,u,id),'名单或权限已变化，请重新核对');
 const prev=d.rows['next-'+id],v={};
 for(const [k,name] of entries(duty))if(name){check(x.qualified.includes(name),'资格已变化');v[suffix[k.slice(2)]]=name}
 check(Object.keys(v).length,'请至少指定一个班次');
 const r={...skeleton('next',id),ver:(prev?.ver||0)+1,by:prev?.by||u,who:u,time:now(),created:prev?.created||now(),v,state:'已填写'};
 d.rows[r.id]=r;log(d,u,id+' 次日安排',prev,r,id)
 });abandon();if(view==='close')go('close');else jump(11);return
 }
 if(a==='proxy'||a==='batch'){if(view==='close')check(preview.rev===d.rev,'请刷新预览');startApprove(id);return}
 if(a==='approve'){
 const keys=[...dlg.querySelectorAll('[name=sign5]:checked')].map(e=>e.value),why=$('#why')?.value.trim()||'',st=approveState;
 check(keys.length,'请选择班次');check(!st.proxy||why,'请填写代核原因');check(!/1[3-9]\d{9}|https?:/.test(why),'请去掉个人号码和链接');
 await tx((x,d,u)=>{
 check(d.date===st.date&&st.run===x.run&&d.rev===st.rev,'已有改动，请重新打开核对');
 for(const k of keys){
 check(st.ks.includes(k)&&d.duty[k]&&!signed(d,k)&&k[2]!=='C'&&x.qualified.includes(u),'此班次已变更');
 check(st.proxy?primary(x,d,u,k.slice(0,2))&&d.duty[k]!==u:d.duty[k]===u,'不在授权范围');
 stamp(d,k,u,why)
 }
 });
 abandon();go(view);say('已确认 '+keys.join(' / '));return
 }
}
document.addEventListener('change',e=>{
 const plan=e.target.closest('.plan5');if(plan)updatePlan(plan);
 if(e.target.dataset.selshift){const k=e.target.dataset.selshift,v=e.target.value;flush().then(ok=>{if(ok)onShift[me+k]=v;const el=main.querySelector('[data-selshift='+k+']');if(el)el.value=working(day(),me,k)})}
 if(e.target.matches('[data-mailid]'))pick6();
});

let wxDay,wxRows;
const private5=t=>/1[3-9]\d{9}|https?:\/\/|\d{17}[xX0-9]|[\w.]+@[\w.]+/.test(t);
function wx5(t,i,stamp6,repeated){
 const x=suggest(t),allowed=rides.filter(s=>can(db,day(),me,areaFor(s))).concat('General');
 const options=wxRows.filter(r=>!x.s||r.s===x.s);
 const common=r=>[...r.v.简述].some((c,j)=>j+3<=r.v.简述.length&&t.includes(r.v.简述.slice(j,j+3)));
 const matched=options.filter(r=>common(r)||x.time&&x.time===r.v.时间);
 const risk=repeated?'这条消息已经整理过，默认忽略。':wxRisk6(t,x,matched);
 const found=matched.length===1&&!risk?matched[0]:null;
 const card=document.createElement('div');card.className='suggestion';
 const sel=(f,opts,v)=>'<label>'+f+'<select name="'+f+'">'+opt(['',...opts],v)+'</select></label>';
 const memo=(f,v)=>'<label class="full">'+f+'<textarea rows="2" name="'+f+'">'+esc(v)+'</textarea></label>';
 const defaultMode=repeated?'skip':risk?'review':found?'update':matched.length||!allowed.includes(x.s)?'skip':'new';
 const id='choice'+i;
 card.innerHTML='<div class="spread"><b>0'+(i+1)+'　'+esc(x.s||'景点待核')+'</b>'+pill(repeated?'已整理':matched.length?'疑似已有记录':'待核对','amber')+'</div>'+
 (risk?'<div class="risk6">'+esc(risk)+'</div>':'')+'<div class="mode5">'+[['update','补充原记录'],['new','单独新增'],['skip','忽略']].map(([k,name])=>'<label><input type="radio" name="'+id+'" value="'+k+'" '+(k===defaultMode?'checked':'')+(k==='update'&&!options.length?' disabled':'')+'>'+name+'</label>').join('')+'</div>'+
 '<div class="target5"><select aria-label="选择原事件" name="target">'+options.map(r=>'<option value="'+r.id+'" '+(found===r?'selected':'')+'>'+esc(r.s+' · '+r.v.时间+' '+r.v.简述)+'</option>').join('')+'</select><div class="before"></div></div>'+
 '<div class="draft5"><label>邮件正文<textarea rows="4" maxlength="1800" name="body"></textarea></label><details><summary>核对字段</summary><div class="mini">'+sel('景点',allowed,x.s)+'<label>发生时间<input type="time" name="时间"></label>'+sel('分类',cats,x.cat)+memo('简述',x.title)+memo('处理经过',x.handled)+'</div></details>'+
 '<label class="pick"><input type="checkbox" name="跟进">需要下一班跟进</label><div class="flow5">'+sel('负责人',selectedSlots().concat(db.qualified),x.owner)+memo('下一步',x.next)+'<label>预计确认<input type="datetime-local" name="预计确认"></label></div><small class="tip5"></small></div>';
 const f=k=>card.querySelector('[name="'+k+'"]'),val=k=>f(k).value.trim();
 const mode=()=>card.querySelector('input[type=radio]:checked')?.value||'review';
 let old=null,manual=false;
 const delta=[[x.title.includes(x.time)?'':x.time,x.title.replace(/^(?:SDMT|MAZE|HPS|WTP|ZHP)\s+/i,'')].filter(Boolean).join(' '),x.handled].filter(Boolean).join('，');
 function sync(){
 const follow=f('跟进').checked;
 card.querySelector('.flow5').hidden=!follow;
 card.querySelector('summary').textContent='核对字段 · '+['景点','时间','分类'].map(k=>val(k)||'待补').join(' / ');
 if(!manual){
 const title=val('简述'),first=[title.includes(val('时间'))?'':val('时间'),title].filter(Boolean).join(' ');
 const text=old&&old.v.邮件正文&&val('简述')===old.v.简述&&val('处理经过')===merged(old)?[old.v.邮件正文,delta]:[first,val('处理经过')];
 if(!follow&&val('下一步'))text.push(val('下一步'));
 f('body').value=text.filter(Boolean).join('，').replace(/。，/g,'。').replace(/[。]+$/,'')+'。'
 }
 card.querySelector('.tip5').textContent=manual?'正文已手改，字段另存，请核对两处一致。':old?.num?'延续 '+old.num+'，不重复创建待办。':x.next&&!follow?'建议交接 · '+x.next+'（勾选后生成待办）':'';
 const n=[...dlg.querySelectorAll('.suggestion')].filter(c=>['new','update'].includes(c.querySelector('input[type=radio]:checked')?.value)).length;
 const btn=dlg.querySelector('[data-a=adopt]');btn.textContent='写入今日汇报 · '+n+' 条';btn.disabled=!n
 }
 function merged(p){return [...new Set([p.v.处理经过,delta].filter(Boolean))].join('，')}
 function reset(){
 const m=mode();old=m==='update'?options.find(r=>r.id===val('target')):null;
 card.querySelector('.target5').hidden=!old;card.querySelector('.draft5').hidden=m==='skip'||m==='review';
 card.querySelector('.before').textContent=old?'原记录 · '+(old.v.邮件正文||[old.v.时间,old.v.简述,old.v.处理经过].filter(Boolean).join('，')):'';
 for(const [k,v] of entries({景点:x.s,时间:x.time,分类:x.cat,简述:x.title,处理经过:x.handled,负责人:x.owner,下一步:x.next,预计确认:''})){
 f(k).value=k==='处理经过'&&old?merged(old):old?.v[k]||v||'';
 f(k).disabled=!!old&&['景点','时间'].includes(k)
 }
 f('跟进').checked=!!old?.num;f('跟进').disabled=!!old?.num||!!old?.v.提醒截止;
 card.querySelector('details').open=m!=='skip'&&['时间','分类','简述','景点'].some(k=>!val(k));
 manual=false;sync()
 }
 card.addEventListener('input',e=>{if(e.target.type==='radio'||e.target===f('target'))return;if(e.target===f('body'))manual=true;sync()});
 card.onchange=e=>{if(e.target.type==='radio'||e.target===f('target'))reset()};
 card.collect=()=>{
 if(mode()==='review'){card.scrollIntoView({block:'center'});throw Error('差异项请先选补充、新增或忽略')}if(mode()==='skip')return;
 const s=val('景点'),v={时间:val('时间'),简述:val('简述'),分类:val('分类'),处理经过:val('处理经过'),邮件正文:val('body')};
 if(!s||!v.时间||!v.简述||!v.分类||!v.邮件正文){card.querySelector('details').open=true;card.scrollIntoView();throw Error('请补充景点、时间、分类、简述与正文')}
 if(f('跟进').checked){v.进度=old?.v.进度||'待处理';for(const k of ['负责人','下一步','预计确认'])v[k]=val(k)}
 check(!private5(JSON.stringify(v)),'请移除敏感信息');return {old,s,v,delta,stamp6}
 };
 dlg.querySelector('#draftList').appendChild(card);reset()
}
async function wxAct(a){
 if(wxBusy)return;
 if(a==='sample'){if(!$('#source').value.trim()||recapConfirm('替换为虚构示例？'))$('#source').value=sampleMsg;return}
 if(a==='backwx'){if(recapConfirm('返回原文会放弃整理后的修改，继续？'))wxOpen();return}
 if(a==='parse'){
 source=$('#source').value.trim();check(source&&!private5(source),'请使用虚构文字，移除号码、邮箱和链接');
 const parsed=blocks(source);check(parsed.length,'未识别到事件');
 wxDay=db.date;wxRows=list(day(),'event').filter(r=>r.origin===wxDay&&!r.source&&writable(db,day(),me,r));
 modal('核对微信内容','<div class="wxgrid"><div class="quote"><b>粘贴原文</b><p>'+esc(source)+'</p>'+small('本地匹配仅供参考。补充会保留原时间和编号，选择忽略可跳过。')+'</div><div id="draftList"></div></div>',b('backwx','返回原文')+b('adopt','写入今日汇报','wx'));
 const keys=await Promise.all(parsed.map(async t=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(t.trim())))).join('-')));
 parsed.forEach((t,i)=>wx5(t,i,keys[i],keys.indexOf(keys[i])!==i||wxRows.some(r=>r.wxKeys?.includes(keys[i]))));status('尚未写入');return
 }
 const data=[...dlg.querySelectorAll('.suggestion')].map(c=>c.collect()).filter(Boolean);
 check(data.length,'请选择事件');wxBusy=true;
 try{
 await tx((x,d,u)=>{
 check(d.date===wxDay,'运营日已变化');
 for(const {old,s,v,delta,stamp6} of data){
 const prev=old&&d.rows[old.id],area=old?.area||(s==='General'?areas.find(a=>can(x,d,u,a)):areaFor(s));
 check(old?prev&&prev.ver===old.ver&&writable(x,d,u,prev)&&prev.s===s:can(x,d,u,area),'权限或原记录有变化，请重新核对');
 check(!prev?.v.处理经过?.includes(delta),'此进展已记录，请勿重复写入');
 check(!list(d,'event',s).some(r=>r.id!==prev?.id&&r.origin===d.date&&r.v.时间===v.时间&&r.v.简述===v.简述),'重复事件，请核对后忽略');
 const t=now(),r={...(prev||skeleton('event',s,area,crypto.randomUUID())),v:{...prev?.v,...v},by:prev?.by||u,who:u,created:prev?.created||t,time:t,state:prev?.state||'已填写',ver:(prev?.ver||0)+1};
 r.wxKeys=[...new Set([...(prev?.wxKeys||[]),stamp6])];if(v.进度){r.num||='MOD-'+String(++x.seq).padStart(4,'0');r.assignDate=v.负责人?.startsWith('次日 ')?later(d.date):d.date}
 d.rows[r.id]=r;log(d,u,s+(prev?' · 补充进展':' · 新增事件'),prev,r,area)
 }
 });
 abandon();if(mode6==='letter'){locate6(3+Object.values(groups).findIndex(g=>g.includes(data[0].s)));say('已写入 '+data.length+' 条');return}const dest=3+Object.values(groups).findIndex(g=>g.includes(data[0].s));jump(dest);say('已写入 '+data.length+' 条')
 }finally{wxBusy=false}
}
window.addEventListener('beforeunload',e=>{if(source||$('#source')?.value||unsavedPick()){e.preventDefault();e.returnValue=true}})
