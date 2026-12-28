'use strict'
const different=(x,y)=>JSON.stringify(x)!==JSON.stringify(y)
function command(before,after,date){
 const old=before.days[date], d=after.days[date]
 const cmd={epoch:before.epoch,day:date,actor:document.body.dataset.employee}
 if(d?.restoreRequest)return {...cmd,op:'restore',...d.restoreRequest}
 if(after.date!==before.date)return {...cmd,op:'advance'}
 const sent=Object.keys(before.days).find(k=>!after.days[k]||different(before.days[k].sent11,after.days[k].sent11))
 if(sent)return {...cmd,day:sent,op:'receipt',sent:!!after.days[sent]?.sent11||!after.days[sent]}
 if(different(old.duty,d.duty)||d.lead!==old.lead)return {...cmd,op:'roster',duty:d.duty,lead:d.lead}
 if(d.finals.length!==old.finals.length)return {...cmd,op:'final'}
 const changes=[...new Set([...Object.keys(d.rows),...Object.keys(old.rows)])].filter(k=>different(old.rows[k],d.rows[k])).map(id=>({id,ver:old.rows[id]?.ver||0,value:d.rows[id]||null}))
 if(changes.length){
  const {input14,base15,opts15,added13}=d.log[0]
  const undo=d.log.find(l=>l.undone13&&!old.log.some(x=>x.rev===l.rev&&x.undone13))?.rev
  return {...cmd,op:'rows',changes,input14,base15,opts15,added13,undo}
 }
 if(different(d.picks,old.picks))return {...cmd,op:'picks',ids:d.picks}
 if(different(d.deferred14,old.deferred14))return {...cmd,op:'defer',tokens:d.deferred14}
 if(different(d.nextLead12,old.nextLead12))return {...cmd,op:'next',name:d.nextLead12}
 const slots=Object.keys(d.signed).filter(k=>different(old.signed[k],d.signed[k]))
 const groups=areas.filter(a=>d.ok[a]&&different(old.ok[a],d.ok[a]))
 check(slots.length||groups.length,'本次没有可保存的变更')
 return {...cmd,op:'sign',slots,groups}
}
async function requestRecap(cmd,since=-1){
 const response=await fetch('/api/recap'+(cmd?'':'?since='+since),cmd?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(cmd)}:{cache:'no-store'})
 if([401,403].includes(response.status)&&!cmd){document.body.textContent='登录已失效或权限已变化，请重新登录';storeDB=false}
 const result=await response.json()
 if(!response.ok)throw Object.assign(Error(result.detail||'暂时无法保存'),{status:response.status})
 if(result.me&&result.me!==me&&me){location.reload();throw Error('请重新登录')}
 return result
}
let busy=0
async function updateStore(fn){
 busy++
 try{
  for(let attempt=0;attempt<4;attempt++){
   // Project only for display. A historical edit still needs the real operating date.
   const start=await requestRecap()
   if(!fn)return cache=project14(start)
   const next=fn(clone(start))
   const cmd=command(start,next,db.date)
   try{
    const result=await requestRecap(cmd)
    return cache=project14({...start,...result})
   }catch(e){if(e.status!==409||e.message!=='协作有更新'||attempt===3)throw e}
  }
 }finally{busy--}
}
const introKey=storage+'-trained'
function guide(){
 return '<section class="training"><h2>练习一次 · 不写入日报</h2><p>从微信复制含时间、景点、处置结果的消息，核对归类后再写入。后续进展可继续粘贴。</p><label>练习消息 · 可替换为虚构内容<textarea id="practiceMsg" rows="3" maxlength="350">16:30 罐子出口新增临时围挡，已安排现场引导。</textarea></label>'+b('practiceParse','整理看看','primary')+'<p id="practiceResult">点击整理，核对时间和景点后模拟写入。</p><p id="feedback" role="status"></p></section><section><h2>我的班次</h2><p>早班核对交接、Ready 与早检。中班更新事件。每人只记录实际执行的审计，兼班分别确认。需要接班人处理时勾选跟进并核对日期。</p><p>未填写会保留为空。确无异常时选无异常，人数为零时填 0。</p><h2>收班</h2><p>两组分别确认，汇总人核对正文后定稿。先粘贴正文到 Outlook，再复制主题，图片手动添加。发送后再确认已发送。</p>'+b('nav:home','返回汇报')+'</section>'
}
function learn(a){
 if(a==='tryRecap')return
 if(a==='skip'){localStorage.setItem(introKey,'1');render()}else go('guide')
}
function orientation(d){
 if(view!=='home')return
 const seats=slots.filter(s=>d.duty[s]===me)
 const tasks=[]
 if(seats.some(s=>s.endsWith('O')))tasks.push('复核交接、早检与 Ready')
 if(seats.some(s=>s.includes('M')))tasks.push('更新运营事件')
 if(seats.some(s=>!list(d,'audit',s).some(r=>r.by===me)))tasks.push('填写本班审计')
 if(seats.some(s=>s.endsWith('C')))tasks.push('本组收班')
 if(d.lead===me)tasks.push('汇总邮件')
 const title=seats.length?seats.join(' / ')+' · '+tasks.join('、'):canRoster(db,me)?'尚未当值 · 可先排班':'尚未当值 · 汇报只读'
 main.insertAdjacentHTML('afterbegin','<section class="orientation"><strong>'+esc(d.date+'　'+title)+'</strong> '+(canRoster(db,me)?b('nav:admin','每日排班','link'):'')+(!localStorage.getItem(introKey)?'<p>粘贴微信 → 核对景点和时间 → 确认写入</p>'+b('learn','体验一次 · 不写入','primary')+b('skip','跳过','link'):'')+'</section>')
}
async function watch(){
 try{
  if(storeDB&&!busy&&!document.hidden){
   const epoch=db.epoch, result=await requestRecap(null,epoch)
   if(!busy&&epoch===db.epoch&&result.epoch!==epoch)await channel.onmessage({fresh:result})
   if(!busy&&result.epoch===epoch&&!pending.size&&!problem&&!flight)marker('已同步')
  }
 }catch{marker('同步中断 · 正在重试')}finally{setTimeout(watch,(view==="close"?3500:5000)+Math.random()*900)}
}
async function start(){
 db=await updateStore();me=db.me;storeDB=true;mode6=preferred7()
 tidy11(db);revive13();render();scheduleDraft();watch()
}


const deviceKey=storage+'-device'
if(!localStorage.getItem(deviceKey))localStorage.setItem(deviceKey,crypto.randomUUID())
const device=localStorage.getItem(deviceKey)
let markerTimer
function scheduleDraft(){
 clearTimeout(markerTimer)
 markerTimer=setTimeout(pushDraft,450)
}
async function pushDraft(){
 if(!storeDB||!active(db,day(),me))return
 if(busy||writing13)return scheduleDraft()
 const date=db.date
 const tokens=drafts13().filter(r=>r.date===date&&r.who===me&&r.kind==='valid').map(r=>r.token).sort()
 if(!different(day().clients?.[me]?.[device]||[],tokens))return
 try{
  await requestRecap({op:'draft',device,epoch:db.epoch,day:date,tokens,actor:document.body.dataset.employee})
  if(storeDB&&!busy)await channel.onmessage()
 }catch(e){
  if(e.status===409)await channel.onmessage()
  if(storeDB&&e.status!==403)setTimeout(scheduleDraft,5000)
 }
}

start().catch(e=>{console.error(e);main.textContent='加载失败，请登录工作台后重试'})
