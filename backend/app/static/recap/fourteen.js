'use strict'
function blocking14(d){
 return pending13(d.date).filter(r=>r.kind==='valid'&&!d.deferred14?.includes(r.token))
}
function dates14(){
 if(past14)return '<div class="alert13">补录中 · '+esc(past14)+'　'+b('date14:today','返回今日 '+today14,'primary')+'</div>'
 const old=Object.keys(db.days).filter(k=>k<today14).sort().reverse()
 return old.length?'<div class="line">未确认发送 '+old.map(k=>b('date14:'+k,k+' 补录 / 收班'+(db.days[k].late15?' · '+db.days[k].late15.who+' 补录 '+db.days[k].late15.what:''),'link')).join('')+'</div>':''
}
function notice14(all){
 if(view!=='close'||!all.length)return ''
 const todo=blocking14(day()),mine=all.some(r=>r.key===ownKey13())
 const note=todo.length?esc([...new Set(todo.map(r=>r.who))].join('、'))+' 有 '+todo.length+' 份有效草稿，未计入正文。':'另有 '+all.length+' 份个人输入或已留待补录的草稿，不影响定稿。'
 return '<div class="'+(todo.length?'alert13':'info14')+'">'+note+(mine?b('nav:home','继续填写','link'):'')+(todo.length&&canSign(db,day(),me)?b('defer14','确认留待补录','link'):'')+'</div>'
}
async function action14(a,id){
 if(a==='defer14'){
  const waiting=blocking14(day())
  check(waiting.length,'草稿已处理')
  if(!recapConfirm('已与现场确认？这 '+waiting.length+' 份草稿不计入本次邮件。保留本人原文，已发送且跨日清理后只能转入今日。'))return
  await tx((x,d,u)=>{
   check(canSign(x,d,u)&&d.rev===day().rev,'请由汇总 MOD 刷新核对')
   const current=blocking14(d)
   check(current.length===waiting.length&&current.every(r=>waiting.some(t=>t.token===r.token)),'草稿有变化，请重新核对')
   d.deferred14=[...(d.deferred14||[]),...current.map(r=>r.token)]
   ;(d.decisions14??=[]).push({who:u,time:now(),authors:current.map(r=>r.who),rev:d.rev})
  })
  status13();say('已保留本人草稿，未写入邮件');return
 }
 const r=a==='back14'?holders13.get(id):null
 if(a==='back14')check(r&&r.who===me&&r.src&&JSON.parse(localStorage.getItem(r.key))?.token===r.token,'原草稿已变化')
 const target=r?r.date:id==='today'?'':id
 check(!fault13&&!dirty&&!writing13,'请先处理未保存的输入')
 const latest=await updateStore()
 check(!target||target<today14&&latest.days[target]&&!sent11(latest.days[target]),'该日已清理，不能补录')
 if(r)check(can(db,latest.days[target],me,'FZ')||can(db,latest.days[target],me,'ZT'),'无原日补录权限')
 if(dlg.open)abandon()
 clearTimeout(inputTimer7);past14=target;sessionStorage.setItem(storage+'-date',target)
 db=await updateStore();preview=null;go('home')
 if(r){
  check(db.date===target,'该日已清理')
  if(r.key===ownKey13()){if(!draft7().src){restore15(draft7(),r);analyze7(draft7())}return}
  draftAction13('take13',id)
 }
}
function carry14(x,d,start,u){
 for(const item of d.log.filter(l=>l.rev>start&&l.after?.k)){
  const row=item.after
  if(!row.num&&!row.v?.进度)continue
  check(!item.before?.num,'已有跨日待办请在今日更新')
  for(const date of Object.keys(x.days).filter(k=>k>d.date)){
   const dest=x.days[date]
   check(!dest.rows[row.id]&&!sent11(dest),'后续运营日已有记录，请在今日核对')
   const next=carry11(row,date)
   dest.rows[row.id]=next
   log(dest,u,'原日补录 · 新增跟进',null,next,row.area)
  }
 }
}
function keyboard14(){
 const v=visualViewport
 document.documentElement.style.setProperty('--ime14',Math.max(0,innerHeight-v.height-v.offsetTop)+'px')
}
if(window.visualViewport){visualViewport.addEventListener('resize',keyboard14);visualViewport.addEventListener('scroll',keyboard14);keyboard14()}
