'use strict'
let compact11=matchMedia('(max-width:700px)').matches
function mobileHome11(d,area){
 const a=area?intake7(d):small('当前身份仅可查看')
 return '<div id="problem"></div><div class="today11"><b>'+esc(d.date)+' · '+esc(me)+'</b><span id="sync">草稿仅本机</span></div>'+a+
 recent15(d)+'<details class="tasks11" id="handoff11"><summary>下一班先看 · '+open(d).length+' 项</summary>'+taskView(d)+'</details>'+
 more12()
}
function quick11(d,z){
 return '<div id="intake7" class="intake7"><div class="head11"><strong>随手记</strong>'+b('nav:guide','练习','link')+'</div>'+
 (z.done?'<div class="done7">'+esc(z.done)+'</div>':'')+
 '<textarea id="paste7" rows="4" placeholder="连续粘贴微信，自动分行整理">'+esc(z.src)+'</textarea>'+
 '<div class="foot7"><label class="file7">＋ 照片<input id="file7" type="file" accept="image/png,image/jpeg,image/webp"></label>'+(z.src?b('v7clear','清空草稿','link'):'')+'</div>'+
 '<div id="results7">'+result7(z)+'</div>'+small('核对后写入 · 请勿填写个人隐私')+'</div>'
}
function sent11(d){return !!(finalized(d)&&d.sent11&&d.sent11.n===latest(d).n&&d.sent11.rev===latest(d).rev)}
function sendBox11(d){
 if(!finalized(d)||!canSign(db,d,me))return ''
 return '<section class="send11">'+(sent11(d)?'<b>已确认发送 · V'+d.sent11.n+'</b>'+small('下一运营日自动清理本日，仅保留未结待办和次日安排。')+b('undo11','撤销发送确认','link')+b('advance','切换运营日','link'):b('sent11:'+d.date,'我已在 Outlook 发送')+small('发送后再点。确认并进入下一运营日后，永久清除本日定稿、明细、照片与原文。'))+'</section>'
}
function history11(d){
 if(d.date===db.date||!finalized(d)||!canSign(db,d,me))return ''
 return '<section class="send11">旧日 V'+latest(d).n+' 待确认发送。核对后可清除该日记录。'+b('sent11:'+d.date,'确认已发送并清除本日')+'</section>'
}
function sweep11(x){
 for(const [date,d] of Object.entries(x.days)){
 if(date>=x.date||!sent11(d))continue
 delete x.days[date]
 }
}
function carry11(r,date){
 const v=clone(r)
 delete v.sources10;delete v.linked;delete v.source
 v.v=Object.fromEntries(Object.entries(r.v).filter(([key])=>['时间','分类','简述','进度','负责人','下一步','预计确认','待确认结果'].includes(key)))
 if(!v.v.简述)v.v.简述=subject(r)

 return v
}
function tidy11(x){
 const valid=date=>!!x.days[date]
 for(const key of Object.keys(sessionStorage)){
 if(key.startsWith(storage+'/')&&!valid(key.split('/')[2]))sessionStorage.removeItem(key)
 if(key.startsWith(storage+'-preview-')){try{if(!valid(JSON.parse(sessionStorage[key]).date))sessionStorage.removeItem(key)}catch{}}
 }
 for(const key of drafts7.keys())if(!valid(key.split('/')[2])){drafts7.get(key).ticket8=null;drafts7.delete(key)}
 for(const k of Object.keys(localStorage))if(k.startsWith(storage+'-'+x.run+'-')&&!valid(k.slice((storage+'-'+x.run+'-').length).slice(0,10)))localStorage.removeItem(k)
 if(preview&&!valid(preview.date))preview=null
}
async function receipt11(date,undo=false){
 const d=db.days[date],f=d&&latest(d),old=date!==db.date
 check(f&&finalized(d)&&canSign(db,d,me),'请由该日汇总 MOD 核对定稿')
 if(!old)check(preview?.rev===d.rev&&preview.run===db.run,'请刷新预览')
 const msg=undo?'撤销本次发送确认？':date+' 定稿 V'+f.n+' 已在 Outlook 发送并检查附件？\n'+(old?'该运营日已结束，确认将立即永久清除本日定稿和明细。':'进入下一运营日后，自动清除定稿、明细、图片和微信原文。只留未结待办和次日安排。')
 if(!recapConfirm(msg))return
 await tx((x,current,u)=>{
 const rec=x.days[date]
 check(rec&&rec.rev===d.rev&&canSign(x,rec,u)&&finalized(rec)&&latest(rec).rev===f.rev&&sent11(d)===sent11(rec),'版本或发送状态已变化，请刷新')
 if(!undo)guard13(rec);if(undo)delete rec.sent11
 else rec.sent11={n:f.n,rev:f.rev,who:u,time:now()}
 sweep11(x)
 })
 if(!db.days[date]&&!old){tidy11(db);go('home');say('旧日已清理，已返回今日');return}tidy11(db);go(old?'history':'close');say(undo?'已撤销':old?'旧日已清除':'已记录发送确认，切换运营日后自动清理')
}
async function act11(a,id){
 if(a==='full11'||a==='simple11'){compact11=a==='simple11';go('home');return}
 if(a==='example11'){const z=draft7();z.src=[z.src,can(db,day(),me,'FZ')?'16:30 罐子出口新增临时围挡，已安排现场引导，谢谢！':'16:50 热力追踪出口新增临时围挡，已安排现场引导。'].filter(Boolean).join('\n');return analyze7(z)}
 return receipt11(id||db.date,a==='undo11')
}
