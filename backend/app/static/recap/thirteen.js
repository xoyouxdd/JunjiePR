'use strict'
const prefix13=storage+':draft:',tab13=crypto.randomUUID()
let holders13=new Map(),fault13='',storeError13='',writing13=false
function storage13(){return prefix13+db.run+':'}
function ownKey13(){return storage13()+db.date+':'+me+':'+tab13}
function drafts13(){
 const out=[]
 try{storeError13='';for(const k of Object.keys(localStorage))if(k.startsWith(storage13())){
 const r=JSON.parse(localStorage.getItem(k));if(r)out.push({...r,key:k})}
 }catch{storeError13='草稿库读取失败，请检查浏览器存储'}
 return out
}
function sharedDrafts(d){
 return entries(d.pending||{}).flatMap(([who,tokens])=>!Object.values(d.duty).includes(who)?[]:tokens.filter(t=>who!==me||!d.clients?.[me]?.[device]?.includes(t)).map(token=>({who,token,date:d.date,kind:'valid'})))
}
function pending13(date){return drafts13().filter(r=>r.date===date).concat(sharedDrafts(db.days[date]||{}))}
function guard13(d){
 const n=blocking14(d).length
 check(!storeError13&&!fault13&&!n,storeError13||fault13||'有 '+n+' 份未提交草稿，请先处理')
}
function persist13(z){
 if(z!==draft7())return
 const k=ownKey13(),src=z.items.some(r=>r.editing!=null)?z.items.map(r=>r.editing??r.t).join('\n'):z.src
 try{
 sessionStorage.setItem(key7()+'-owner',k);if(!src.trim()||z.items.length&&z.items.every(r=>r.skip&&r.editing==null)){localStorage.removeItem(k);fault13='';if(!src.trim())reset15(z)}
 else{
 const privateText=private5(src)||src.length>16000
 localStorage.setItem(k,JSON.stringify({date:db.date,who:me,time:now(),token:identity15(z,src),base:base15(z),opts:privateText?[]:options15(z),kind:privateText?'private':z.items.some(r=>r.editing!=null)?'input':z.meta15.valid?'valid':'input',src:privateText?'':src,invalid:privateText}))
 fault13=privateText?'含敏感信息或超长，原文未存储，请修改或清空':''
 }
 }catch{fault13='本机草稿保存失败，请保留输入并重试'}
 status13();scheduleDraft()
}
function status13(){
 const rack=$('#status13');if(!rack||!db)return
 const all=drafts13(),current=pending13(db.date),own=all.filter(r=>r.who===me&&r.key!==ownKey13())
 const title=fault13||storeError13||(compact11&&view==='home'&&navigator.onLine?'':navigator.onLine?'工作台共享 · 草稿仅本机':'离线 · 只保存在本浏览器')
 const notices=notice14(current)
 const link=own.length?b('inbox13','待处理草稿 '+own.length,'link'):''
 const last=undoable13()
 const undo=last&&view==='home'?b('undo13:'+last.rev,last.input14?'撤销并改写':'撤销最近写入','link'):''
 rack.innerHTML=dates14()+'<div class="line">'+esc(title)+(fault13?b('retry13','重试','link'):'')+link+undo+'</div>'+notices
 rack.classList.toggle('bad13',!!fault13||!!storeError13||!navigator.onLine)
 if(view==='close'){
 const badge=main.querySelector('.state12 b')
 if(badge){
 badge.dataset.original??=badge.textContent
 const lock=blocking14(day()).length||fault13||storeError13
 badge.textContent=lock?'待处理 · '+(fault13||storeError13||'现场草稿'):badge.dataset.original
 badge.parentElement.classList.toggle('wait14',!!lock)
 }
 for(const el of main.querySelectorAll('[data-a=final],[data-a^="sent11:"],[data-a=accept6]')){
 if(blocking14(day()).length||fault13||storeError13){if(!el.disabled)el.dataset.hold13='1';el.disabled=true}
 else if(el.dataset.hold13){delete el.dataset.hold13;el.disabled=el.dataset.a==='final'&&(!allSigned(day())||!areas.every(a=>day().ok[a])||preview?.rev!==day().rev)}
 }
 }
}
function inbox13(){
 const items=drafts13().filter(r=>r.who===me&&r.key!==ownKey13())
 holders13=new Map(items.map((r,i)=>[String(i),r]))
 modal('我的待处理草稿',small('仅本人可查看。带入后请核对运营日、时间与景点，确认前不会写入。')+items.map((r,i)=>'<section><b>'+esc(r.base||r.date)+' · '+esc(r.time.slice(11,16))+'</b><p class="draftText">'+esc(r.src||'不合规输入未保存，仅保留待核标记')+'</p>'+(r.src&&r.date<today14&&db.days[r.date]&&areas.some(a=>can(db,db.days[r.date],me,a))&&db.date!==r.date?b('back14:'+i,'补入原日 '+r.date,'primary'):'')+(r.src&&(!past14||r.date===db.date)&&areas.some(a=>can(db,day(),me,a))?b('take13:'+i,(r.date===db.date?'继续填写 ':'转入今日 / 仅跟进 ')+db.date,'primary'):'')+b('drop13:'+i,'放弃这份草稿')+'</section>').join(''),b('done','返回'))
}
function draftAction13(a,id){
 const r=holders13.get(id),z=draft7()
 check(r&&r.who===me&&r.key.startsWith(storage13()),'请重新打开草稿')
 const same=()=>{const v=JSON.parse(localStorage.getItem(r.key));return v&&v.token===r.token&&r.src===v.src&&v.time===r.time}
 check(same(),'原草稿已改变，请重新打开')
 if(a==='take13'){
 check(areas.some(s=>can(db,day(),me,s))&&r.src,'需当值 MOD 处理')
 check(!z.busy8&&!writing13&&!fault13&&!z.items.some(t=>t.editing!=null),'请先完成当前编辑')
 const swap=z.src.trim()&&JSON.parse(localStorage.getItem(ownKey13()))
 check(!z.src.trim()||swap?.src===z.src,'输入尚未保存，请先处理')
 if(!recapConfirm((swap?'当前输入将单独存入待处理草稿。\n':'')+'将 '+r.date+' 草稿带入 '+db.date+' 重新核对？不会直接写入。'))return
 check(same(),'草稿已更新')
 const saved=ownKey13()+':swap:'+crypto.randomUUID()
 if(swap)localStorage.setItem(saved,JSON.stringify(swap))
 restore15(z,r);z.items=[];z.done='';persist13(z)
 if(fault13&&swap){restore15(z,swap);localStorage.removeItem(saved)}
 check(!fault13,fault13)
 }else if(!recapConfirm('确定放弃这份未提交草稿？'))return
 check(same(),'原草稿已改变');localStorage.removeItem(r.key);abandon();go('home');scheduleDraft()
}
function revive13(){
 const k=key7(),old=sessionStorage.getItem(k+'-owner')
 if(old&&old!==ownKey13()&&old.startsWith(storage13())&&performance.getEntriesByType('navigation')[0]?.type==='reload'){
 const r=JSON.parse(localStorage.getItem(old))
 if(r?.who===me&&r.date===db.date&&r.src){const z=draft7();restore15(z,r);persist13(z);if(!fault13)localStorage.removeItem(old)}
 }
 sessionStorage.setItem(k+'-owner',ownKey13())
}
window.addEventListener('storage',e=>{if(e.key?.startsWith(prefix13)){
 if(e.key===ownKey13()&&!e.newValue&&draft7().src){draft7().ticket8=null;drafts7.delete(key7());if(view==='home')refresh7();say('该草稿已在另一窗口处理')}
 status13()
}})
for(const event of ['offline','online','pageshow'])addEventListener(event,()=>{if(storeDB)status13()})
function changed13(d,r){
 if(!r.target)return false
 const prev=d.rows[r.target]
 if((r.stamps9||[r.stamp]).some(stamp=>d.stamps7?.includes(stamp)))return true
 if(!prev)return !!r.old
 if(!r.old)return !['sick','ops'].includes(r.k)||prev.state!=='已填写'||Object.keys(r.v).some(k=>prev.v[k]!=null)
 if(prev.ver===r.old.ver)return false
 if(!['ops','sick'].includes(r.k)||prev.state==='无异常'||prev.state==='待确认'||prev.state!==r.old.state)return true
 return Object.keys(r.v).some(f=>(prev.v[f]??'')!==(r.old.v[f]??''))
}
function conflict13(z){
 return z.items.some(r=>r.target&&changed13(day(),r))?note('相关记录已更新，原文已保留。',true)+b('v8start','重新核对','primary'):''
}
function track13(d,u,start,stamps){
 const logs=d.log.filter(l=>l.rev>start)
 if(!logs.length||logs.some(l=>!l.after?.k||!l.after.id||!d.rows[l.after.id]||/撤销|恢复定稿|调整当值/.test(l.title)))return
 for(const l of logs)l.batch13=d.rev
 logs[0].added13=(d.stamps7||[]).slice(stamps)
}
function undoable13(){
 const d=day()
 return d.log.find(l=>l.who===me&&l.batch13===l.rev&&!l.undone13&&l.rev>(latest(d)?.rev||0))
}
function safe13(x,d,u,r,back){
 check(r&&r.origin===d.date&&can(x,d,u,r.area)&&writable(x,d,u,r),'只能恢复本人授权范围内的当日记录')
 check(!r.linked&&!r.linkId&&!r.num&&!r.v.进度&&!r.v.提醒截止&&!back?.linked&&!back?.linkId&&!back?.num&&!back?.v?.进度&&!back?.v?.提醒截止&&!pics7(d).some(p=>p.target===r.id)&&!d.picks.includes(r.id),'涉及待办、持续提醒、关联记录或照片，请在原记录核对')
 check(!['next'].includes(r.k),'班次请在排班中调整')
}
function reverse13(d,u,r,before,title){
 const copy=before?{...clone(before),ver:r.ver+1,who:u,time:now()}:null
 if(copy)d.rows[r.id]=copy;else delete d.rows[r.id]
 log(d,u,title,r,copy,r.area)
}
async function undo13(id){
 const l=undoable13()
 check(l&&l.rev===+id,'已定稿或写入有变化')
 const logs=day().log.filter(x=>x.batch13===l.rev)
 const draft=draft7(),key=key7()
 const current=draft.src,extra=l.input14&&current.trim()
 check(!draft.busy8&&!writing13&&!fault13&&!draft.items.some(r=>r.editing!=null),'请先完成当前编辑')
 const pendingKey=ownKey13()+':undo:'+crypto.randomUUID()
 if(!recapConfirm((extra?'当前草稿保留，撤销内容单独放回「待处理草稿」。\n':'')+(logs.some(e=>e.after?.num&&!e.before?.num)?'新建的未处理待办也将撤销。\n':'')+'撤销最近一次写入？\n'+logs.map(x=>x.title).join('\n')+'\n保留撤销记录，相关班次需重新确认。'))return
 if(extra)localStorage.setItem(pendingKey,JSON.stringify({date:db.date,who:me,time:now(),src:l.input14,base:l.base15||db.date,opts:l.opts15,token:crypto.randomUUID(),kind:'valid'}))
 try{await tx((x,d,u)=>{
 check(key===key7()&&draft.src===current,'输入已变化');const head=d.log.find(y=>y.rev===+id),batch=d.log.filter(y=>y.batch13===+id)
 check(head&&head.who===u&&!head.undone13&&head.rev>(latest(d)?.rev||0)&&batch.length===logs.length,'版本已改变，不能撤销')
 const seen=new Set()
 for(const entry of batch){
 const r=d.rows[entry.after.id];if(seen.has(entry.after.id))continue
 seen.add(entry.after.id)
 check(r&&r.ver===entry.after.ver&&r.who===u&&!d.log.some(a=>a.rev>head.rev&&(a.after?.id===r.id||a.before?.id===r.id)),'原记录已有新修改，已停止撤销')
 const before=batch.filter(y=>y.after.id===r.id).at(-1).before
 if(!before&&r.num&&r.v.进度==='待处理'&&head.input14&&r.by===u&&!past14&&!r.linked&&!r.linkId&&!r.v.提醒截止&&!d.picks.includes(r.id)&&!pics7(d).some(p=>p.target===r.id)){
 check(can(x,d,u,r.area)&&writable(x,d,u,r),'无撤销权限')
 }else safe13(x,d,u,r,before);reverse13(d,u,r,before,'撤销写入 · '+r.s)
 }
 head.undone13=true;d.stamps7=(d.stamps7||[]).filter(h=>!head.added13?.includes(h))
 })}catch(e){if(extra)localStorage.removeItem(pendingKey);throw e}
 draft.done=''
 if(extra){go('home');say('已撤销 · 原文已单独放回待处理草稿');return}
 if(l.input14&&key===key7()&&!draft.src.trim()){restore15(draft,{src:l.input14,base:l.base15,opts:l.opts15});draft.items=[];keep7(draft);go('home');analyze7(draft);say('已撤销 · 原文已放回输入框');return}
 go('home');say('已撤销，保留变更记录')
}


async function restore13(date,n,rev){
 const current=day(),f=current.finals.find(y=>y.n===Number(n))
 check(f&&date===db.date&&+rev===current.rev,'版本已变化，请重新打开历史')
 const eq=(a,b)=>JSON.stringify(a)===JSON.stringify(b)
 const delta=d=>[...new Set([...Object.keys(f.rows),...Object.keys(d.rows)])].filter(id=>{
 const a=f.rows[id],b=d.rows[id]
 return !a||!b||!eq([a.state,a.v],[b.state,b.v])
 })
 const ids=delta(current)
 check(ids.length||!eq(f.picks,current.picks),'与当前内容一致')
 const conflicts=[]
 for(const id of ids){
 const r=current.rows[id],back=f.rows[id]
 try{
 check(r&&r.who===me&&(!back||back.area===r.area)&&!current.log.some(l=>l.rev>f.rev&&l.who!==me&&(l.after?.id===id||l.before?.id===id)),'含他人修改或删除')
 safe13(db,current,me,r,back)
 }catch(error){conflicts.push((r||back).s+' · '+titles[(r||back).k]+' · '+error.message)}
 }
 check(!conflicts.length,'请先逐项核对：'+conflicts.join('、'))
 if(!recapConfirm('用定稿 V'+n+' 恢复当前工作稿？\n'+ids.map(id=>{const r=f.rows[id]||current.rows[id];return r.s+' · '+titles[r.k]}).join('\n')+'\n原定稿不变。恢复后两组须重新确认，重新定稿并发送。'))return
 await tx((x,d,u)=>{
 check(date===d.date&&canSign(x,d,u)&&d.rev===+rev&&d.finals.some(v=>v.n===+n&&v.rev===f.rev),'权限或版本变化，请刷新')
 guard13(d)
 check(eq(f.duty,d.duty)&&f.lead===d.lead&&f.nextLead12===d.nextLead12,'排班发生变化，不可直接恢复')
 for(const id of ids){
 const r=d.rows[id],back=f.rows[id]
 check(r&&r.who===u&&(!back||back.area===r.area)&&!d.log.some(l=>l.rev>f.rev&&l.who!==u&&(l.after?.id===id||l.before?.id===id)),'含他人修改或删除，不能覆盖，请逐项核对')
 safe13(x,d,u,r,back)
 reverse13(d,u,r,back,'恢复定稿 V'+n+' · '+r.s)
 }
 check(!d.log.some(l=>l.rev>f.rev&&l.who!==u&&l.title==='调整邮件交接项'),'交接选择已被另一个人修改')
 d.restoreRequest={number:f.n,final_rev:f.rev,rev:+rev}
 const before=d.picks;d.picks=clone(f.picks);d.stamps7=clone(f.stamps7||[])
 log(d,u,'恢复定稿 V'+n+' 为工作稿',before,d.picks,'all')
 for(const a of areas)delete d.signed[a+'C']
 delete d.sent11
 });abandon();go('close');say('已恢复为工作稿，原定稿保留，请重新核对')
}
function control13(a,id,s,rev){
 if(a==='undo13')return undo13(id)
 if(a==='restore13')return restore13(id,s,rev)
 if(a==='inbox13')return inbox13()
 if(a==='retry13')return persist13(draft7())
 return draftAction13(a,id)
}
function mobile13(){
 const root=$('#liveMail');if(!root)return
 const table=root.querySelector('[data-section6="2"]')?.nextElementSibling
 if(table?.tagName==='TABLE'){
 table.classList.add('audit13')
 for(const row of [...table.rows].slice(1))Array.from(row.cells).forEach((td,i)=>td.dataset.label13=table.rows[0].cells[i].innerText||table.rows[0].cells[i].textContent)
 }
}
const small13=matchMedia('(max-width:700px)')
let auto13=true
small13.addEventListener('change',async()=>{
 if(!auto13)return
 if(dlg.open||dirty||ime||pending.size||flight||problem||$('.inline6')||draft7().items.some(r=>r.editing!=null)){say('完成编辑后可切换视图');return}
 compact11=small13.matches
 if(view==='home'){const el=$('#paste7'),focused=el&&el===document.activeElement,start=el?.selectionStart;render();if(focused&&$('#paste7')){$('#paste7').focus();$('#paste7').setSelectionRange(start,start)}}
})
