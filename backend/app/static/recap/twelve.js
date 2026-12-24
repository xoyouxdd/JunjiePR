'use strict'
let changes12=[]
function next12(d,qualified=db.qualified){
 const duty=nextDuty(d),manual=d.nextLead12||'',name=manual||duty.FZC||''
 return {manual,name:name&&qualified.includes(name)&&Object.values(duty).includes(name)?name:'',missing:!duty.FZC||!qualified.includes(duty.FZC)}
}
function nextBox12(d,admin=false,lock=false){
 const t=next12(d),names=[...new Set(Object.values(nextDuty(d)).filter(u=>db.qualified.includes(u)))]
 return '<div class="next12"><div><small>次日汇总 MOD　'+later(d.date)+'</small><b>'+esc(t.name||'待指定')+'</b> '+(t.manual?'管理人员指定':'跟随 FZC')+'</div>'+
 (t.missing?note('次日 FZC 空缺，请安排收班人员。',true):'')+(t.manual&&!t.name?note('指定人员已不在次日当值名单，请重新指定。',true):'')+
 (admin?'<select id="override12" aria-label="指定次日汇总 MOD"><option value="">自动跟随 FZC</option>'+opt(names,t.manual)+'</select>'+b('assign12:'+d.rev,'保存次日汇总','primary'):(!admin&&!lock&&can(db,d,me,'FZ')&&!finalized(d)?b('plan:FZ','调整次日 FZ','link'):''))+'</div>'
}
async function assign12(rev){
 const name=$('#override12').value
 await tx((x,d,u)=>{
 recheck(x,d,u);check(String(d.rev)===rev,'排班有变化，请重新打开')
 check(!name||x.qualified.includes(name)&&Object.values(nextDuty(d)).includes(name),'请指定次日已排班的 MOD')
 const before=d.nextLead12||'';check(name!==before,'次日指定未变化')
 d.nextLead12=name;log(d,u,'指定次日汇总 MOD',{汇总:before},{汇总:name});delete d.ok.FZ;delete d.signed.FZC
 });go('admin');say('已更新次日汇总，请 FZ 收班重新确认')
}
function review12(d,old,done,steps){
 const t=next12(d),items=issues6(d),left=seats(d).filter(s=>!signed(d,s))
 const ready=allSigned(d)&&areas.every(a=>d.ok[a])
 const hint=old?'预览已过期，请查看变化后核对':done?'定稿 V'+latest(d).n:old?'预览已过期，请查看变化后核对':!ready?'待确认 · '+left.length+' 个班次':items.length?'请核对剩余事项':'已完成核对，可定稿'
 const complete=ready&&!old
 const tasks=(!done&&!old?checklist(d)+chooseMail(d):'')
 const alerts=items.length&& !old?'<div class="issues6 card4"><b>待核对 · '+items.length+'</b>'+items.map(([i,v])=>b('loc6:'+i,v+' ›','link')).join('')+'</div>':''
 return '<div class="state12 '+(complete&&!items.length?'ok12':'')+'"><b>'+esc(hint)+'</b>'+small('汇总 '+(d.lead||'待指定')+'　·　交接 '+d.picks.length+' 项')+'</div>'+
 (!d.lead?note('今日未指定汇总 MOD，请在每日排班中选择。',true):'')+
 (complete?'<details class="checked12" id="signed12"><summary>FZ、ZT 已确认 · '+seats(d).length+' 个班次</summary><div class="steps">'+steps+'</div></details>':'<div class="steps">'+steps+'</div>')+
 alerts+(!done&&!old?(left.some(s=>s[2]!=='C')?tasks:'<details class="checked12" id="morechecks12"><summary>清场、班次与交接　查看或修改</summary>'+tasks+'</details>'):'')+nextBox12(d,false,old)
}
function changeRow12(l){
 const r=l.after?.k?l.after:l.before?.k?l.before:null
 const s=r?.s||'',k=r?.k
 const section=({next:11,sick:8,va:7,signal:9,down:10,audit:2})[k]??(s?3+Object.values(groups).findIndex(g=>g.includes(s)):0)
 const title=r?s+' · '+(l.before?'更新':'新增')+(k==='event'?(r.v.简述||'事件'):titles[k]||'记录'):l.title
 return {id:r?.id,section,title,by:l.who,time:l.time.slice(11,16),rev:l.rev}
}
function markRemote12(x){
 if(compact11&&view==='home'||!['home','close'].includes(view)||x.run!==db.run||x.date!==db.date)return
 const d=x.days[x.date],rev=view==='close'?preview.rev:day().rev
 const newRows=d.log.filter(l=>l.rev>rev).map(changeRow12)
 if(!newRows.length)return
 changes12=[...newRows,...changes12.filter(r=>!newRows.some(n=>n.rev===r.rev))]
 banner12()
}
function banner12(){
 const bar=$('#live12');bar.hidden=true
 if(!['home','close'].includes(view)||!changes12.length||compact11&&view==='home')return
 const r=changes12[0]
 bar.innerHTML='<div><b>'+esc(r.title)+'</b>'+small(r.by+' · '+r.time+'　共 '+changes12.length+' 处更新')+'</div>'+b('locate12','查看变化','primary')
 bar.hidden=false
}
async function locate12(){
 check(!main.querySelector('[data-empty]:checked')&&!problem,'请先完成当前核对')
 const changes=changes12.slice(),fresh=await updateStore()
 check(fresh.date===db.date&&fresh.run===db.run,'日期变化，请刷新')
 markRemote12(fresh)
 const focus=changes12.length?changes12:changes
 go('close');main.classList.add('mailmode')
 let first=null
 for(const r of focus){
 const target=[...document.querySelectorAll('#liveMail [data-record12]')].find(el=>el.dataset.record12===r.id)||document.querySelector('[data-section6="'+r.section+'"]')
 if(target){target.classList.add('highlight12');first??=target}
 }
 if(first)first.scrollIntoView({block:'center'})
 say('已载入最新版本 · '+focus.length+' 处变化')
}
function miniResult12(z){
 if(base15(z)!==db.date||z.error||z.items.length!==1)return plain7(z)
 const r=z.items[0]
 if(!r.target||!r.selected||r.why||r.follow||r.old||r.carry)return plain7(z)
 const summary=r.k==='event'?r.v.邮件正文:entries(r.v).map(([k,v])=>k+' '+v).join('　')
 return '<div class="single12"><strong>'+esc(label7(r))+'</strong><div>'+esc(summary)+'</div>'+b('v7write','确认写入','primary')+'</div>'
}
function more12(){
 return '<details class="tasks11" id="more12"><summary>更多</summary><div class="more12">'+b('full11','完整表单')+b('nav:history','历史查询')+b('nav:guide','填写帮助')+b('recent','最近更新')+'</div></details>'
}
