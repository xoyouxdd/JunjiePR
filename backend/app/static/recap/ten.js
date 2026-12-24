'use strict';
const subject10=d=>'FZ MOD Recap '+d.date.replaceAll('-','')
function mail10(d){
 let html='',text='',section=''
 const font='font-family:Calibri,Arial,Microsoft YaHei,sans-serif;color:#223749;'
 const clean=x=>esc(String(x)).replaceAll('\n','<br>')
 function h(t){
 section=t
 const start=t===d.date,focus=t==='下一班先看',title=start?'FZ MOD Recap　'+t:t===later(d.date)?'明日 MOD 安排 · '+t:t
 html+='<h3 style="'+font+'font-size:'+(start?'15':'12')+'pt;line-height:1.4;margin:'+(start?'0':'16')+'px 0 6px;color:'+(focus?'#805514':'#154563')+';border-bottom:1px solid '+(focus?'#e4c78c':'#cedce6')+';padding-bottom:4px">'+clean(title)+'</h3>';text+='\n'+title+'\n'
 }
 function line(t){
 const focus=section==='下一班先看'
 html+='<p style="'+font+'margin:4px 0;line-height:1.5;font-size:11pt;'+(focus?'background-color:#fff4d9;border-left:3px solid #d6a03a;padding:8px 10px;':'')+'">'+clean(t)+'</p>';text+=t+'\n'
 }
 function table(head,body){
 const down=section==='Downtime'
 const cell=(v,i,j)=>{
 const tag=i?'td':'th',label=!i||down&&j%2===0
 return '<'+tag+(down&&j===1&&i===body.length&&body[i-1].length===2?' colspan="3"':'')+' valign="top" align="left" bgcolor="'+(label?'#eaf2f8':'#ffffff')+'" style="'+font+'text-align:left;font-size:10.5pt;line-height:1.4;padding:6px 8px;border:1px solid #c3d4df;word-break:normal;overflow-wrap:anywhere;'+(label?'font-weight:bold;':'')+'">'+clean(v)+'</'+tag+'>'
 }
 html+='<table width="100%" border="1" bordercolor="#c3d4df" cellpadding="6" cellspacing="0" style="width:100%;border-collapse:collapse;margin:6px 0 10px">'+[head,...body].map((row,i)=>'<tr>'+row.map((v,j)=>cell(v,i,j)).join('')+'</tr>').join('')+'</table>'
 text+=[head,...body].map(r=>r.join(' | ')).join('\n')+'\n'
 }
 formatRecap(d,h,table,line);return {html,text}
}
function brief10(t){
 return t.replace(/(^|[；\n])\s*(?:各位同事|各位|大家)?(?:辛苦啦|辛苦了|早上好|晚上好|大家好|麻烦大家看一下|同步一下|跟大家同步一下|汇报一下)[，,！!。 ]*/g,'$1')
 .replace(/([，,；; ]|^)(?:麻烦大家|麻烦|请大家|烦请)(?=明早|明天|次日|下一班|FZ|ZT|复查|跟进|确认)/g,'$1')
 .replace(/(?:哈|啦|哦|呢)?[，, ]*(?:谢谢大家|谢谢各位|谢谢|辛苦了|辛苦啦)[!！。~～ ]*(?=；|$)/g,'')
 .replace(/已经/g,'已').replace(/一下(?=[，,。；！!]|$)/g,'').replace(/(?:哈|啦|哦)(?=[，,。；！!]|$)/g,'')
 .replace(/(，|；)\s*(?:然后|这边的话|这边呢)[，, ]*/g,'$1').replace(/(；)(?=\d{1,2}:\d\d)/g,'\n').trim()
}
function shorten10(r){
 if(!r.target||r.k!=='event'||r.carry||!r.v.邮件正文)return
 const orig=r.v.邮件正文,base=r.old?.v.邮件正文||'',prefix=base&&orig.startsWith(base)?base:''
 const draft=prefix+brief10(orig.slice(prefix.length))
 if(!draft||draft===orig||numeric8(draft).join()!==numeric8(orig).join())return
 r.raw10=orig;r.brief10=draft;r.v.邮件正文=draft
}
function checks10(d){
 const items=issues6(d),n=seats(d).filter(k=>!signed(d,k)).length
 return '<div class="card4 issues6"><strong>'+(items.length?'建议核对 '+items.length+' 项':'收班检查 · 基础字段齐全')+'</strong>'+small((n?'请先完成班次确认':'当值班次已确认')+' · '+d.picks.length+' 项交接选入邮件')+items.map(([i,v])=>b('loc6:'+i,v+' ›','link')).join('')+'</div>'
}
function tools10(d,copy){
 const n=pics7(d).filter(p=>p.mail).length
 return '<div class="deliver10"><div><small>Outlook 邮件主题</small><strong>'+esc(subject10(d))+'</strong></div>'+(copy?'<div class="buttons10">'+b('subject10','复制主题')+b('copy','重新复制正文','primary')+b('plain','纯文本','link')+'</div><small role="status" id="receipt10">复制后请到 Outlook 粘贴，仍需手动发送。</small>':'<small>定稿时自动复制正文，主题可单独复制。</small>')+small(n?'需手动添加 '+n+' 张照片':'图片及附件需手动添加')+'</div>'
}

function events10(rr){return rr.filter(r=>!r.source).sort((a,b)=>String(a.v.时间||'99:99').localeCompare(String(b.v.时间||'99:99')))}
