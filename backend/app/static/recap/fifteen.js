'use strict'
function reset15(z){delete z.meta15;delete z.base15;delete z.opts15}
function base15(z){return z.base15||db.date}
function restore15(z,r){
 reset15(z);z.src=r.src;z.base15=r.base||r.date||db.date;z.opts15=(r.opts||[]).map(o=>r.date&&r.date!==db.date?{...o,only:undefined,pick:undefined,ack:false}:o)
 if(r.token&&r.date===db.date)z.meta15={token:r.token,src:r.src,valid:r.kind==='valid'}
}
function identity15(z,src){
 if(z.meta15?.src!==src)z.meta15={src,token:crypto.randomUUID()}
 if(z.items.length)z.meta15.valid=z.items.some(r=>r.target&&!r.skip)
 return z.meta15.token
}
function options15(z){
 if(z.items.length)z.opts15=z.items.filter(r=>r.target).map(r=>({t:r.t,due:r.due15,track:!!r.track,only:r.only15,pick:r.pick15,ack:r.ack15,ver:r.old?.ver}))
 return z.opts15||[]
}
function relative15(t,base){
 const abs=t.match(/\b20\d\d-\d\d-\d\d\b/)?.[0]
 if(abs&&!isNaN(Date.parse(abs))&&new Date(abs).toISOString().startsWith(abs))return abs
 return /后天|后日/.test(t)?later(later(base)):/明早|明晚|明天|明日|次日/.test(t)?later(base):base
}
function prep15(z){
 const base=base15(z)
 for(const r of z.items){
  if(!r.target||r.skip)continue
  const prior=z.opts15?.find(o=>o.t===r.t&&o.ver===r.old?.ver)
  if(r.why==='同批进展已合并，请核对原文'&&!r.old&&!/停运|疏散|伤|信号|客诉|警情|待确认/.test(r.t))r.selected=true
  if(prior?.pick!=null)r.selected=r.pick15=prior.pick
  if(r.k!=='event'||r.old?.num)continue
  if(!r.follow&&/后天|后日|明晚|今晚.{0,8}(?:跟进|确认)|需要跟进/.test(r.t))r.follow=r.t
  if(base!==db.date&&!r.old)r.follow ||= r.t
  if(!r.follow)continue
  const slot=r.t.match(/(?:FZ|ZT)(?:O|M[14]?|C)(?![A-Za-z0-9])/i)?.[0]
  if(slot)r.slot=slot.toUpperCase()
  r.due15=prior?.due||relative15(r.follow,base)
  r.track=!!prior?.track
  r.only15=prior?.only??(base!==db.date&&!r.old)
  if(r.only15)r.track=true
  r.ack15=!!prior?.ack
  if(base!==db.date&&prior?.pick==null)r.selected=false
 }
}
function follow15(r,i,z){
 if(!r.follow||r.old?.num)return ''
 const base=base15(z),cross=base!==db.date
 const due=r.due15||relative15(r.follow,base)
 return '<div class="track15">'+(cross&&!r.old?'<label><input type="checkbox" data-only15="'+i+'" '+(r.only15?'checked':'')+'> 仅转为待办，不重复记入今日事件</label>':'')+
 (!r.only15?'<label class="follow7"><input type="checkbox" data-follow7="'+i+'" '+(r.track?'checked':'')+'> 加入跟进</label>':'')+
 (r.track?'<label>执行日期 '+esc(r.slot?.split(' ').at(-1)||'')+' <input type="date" aria-label="执行日期" data-date15="'+i+'" value="'+esc(due)+'"></label>'+
 (due<db.date?'<label class="warn7"><input type="checkbox" data-ack15="'+i+'" '+(r.ack15?'checked':'')+'> 已逾期，确认保留原日期</label>':''):'')+'</div>'
}
function setTask15(r,next,d,z){
 const base=base15(z),due=r.due15||relative15(r.follow,base)
 check(/^\d{4}-\d{2}-\d{2}$/.test(due)&&!isNaN(Date.parse(due)),'请核对跟进日期')
 check(due>=d.date||r.ack15,'跟进日期已过去，请确认原日期或调整')
 const slot=r.slot?.split(' ').at(-1)
 next.assignDate=due
 next.v.负责人=slot?(due===d.date?'今日 ':due===later(d.date)?'次日 ':due+' ')+slot:''
 next.v.下一步=r.follow.replace(/明早|明晚|明天|明日|次日|后天|后日|今晚|今日|今天|20\d\d-\d\d-\d\d/g,m=>due+(/早/.test(m)?'早班':/晚/.test(m)?'晚班':''))
 if(!next.v.下一步.includes(due))next.v.下一步=due+' '+next.v.下一步
 if(r.only15){
  check(base<d.date&&!r.old&&r.k==='event','仅可将原日新事项转为待办')
  next.origin=base;delete next.v.邮件正文
 }else if(base!==d.date&&next.v.邮件正文){
  next.v.邮件正文='原 '+base+' · '+next.v.邮件正文.replace(/明早|明晚|明天|明日|次日|后天|后日|今晚|今日|今天/g,m=>relative15(m,base))
 }
}
main.addEventListener('input',e=>{
 const el=e.target,z=draft7(),a=el.dataset
 const i=a.date15??a.only15??a.ack15??a.follow7??a.pick7
 if(i==null)return
 const r=z.items[i];if(!r||r.editing!=null)return
 if(a.date15!=null){if(!el.value){el.value=r.due15;return}r.due15=el.value;r.ack15=false}
 if(a.only15!=null){r.only15=el.checked;if(r.only15)r.track=true}
 if(a.ack15!=null)r.ack15=el.checked
 if(a.follow7!=null)r.track=el.checked
 if(a.pick7!=null)r.pick15=r.selected
 delete z.meta15;keep7(z)
 if(a.pick7==null)$('#results7').innerHTML=result7(z)
})
function append15(z,t){
 if(writing13||z.items.some(r=>r.editing!=null)){say('请先完成当前编辑，再粘贴');return}
 if(z.src.trim()&&base15(z)!==db.date){say('请先处理原日草稿，再粘贴今日消息');return}
 options15(z)
 z.src=[z.src.trimEnd(),t.trim()].filter(Boolean).join('\n');analyze7(z)
 const el=$('#paste7');if(el){el.value=z.src;el.setSelectionRange(z.src.length,z.src.length);focus7()}
}


function recent15(d){
 const mine=rows(d).filter(r=>r.who===me&&r.created&&r.k==='event').sort((a,b)=>b.time.localeCompare(a.time)).slice(0,3)
 return mine.length?'<details class="tasks11" id="mine15"><summary>最近记录 · '+mine.length+'</summary>'+mine.map(r=>b('edit:'+r.id,r.s+' · '+(r.v.时间||'')+' '+(r.v.简述||'查看详情'),'link')).join('')+'</details>':''
}
