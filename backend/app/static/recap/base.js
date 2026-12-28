'use strict';
const folds=new Map();
function prepareSheet(){
 const d=day(),miss=omissions(d);
 for(const table of main.querySelectorAll('.gridtable')){
 const labels=Array.from(table.querySelectorAll('th'),v=>v.innerText||v.textContent);
 table.querySelectorAll('tbody tr').forEach(tr=>Array.from(tr.cells).forEach((td,i)=>td.dataset.col=labels[i]))
 }
 for(let i=2;i<=11;i++){
 const e=$('#part'+i);if(!e)continue;
 const h=e.querySelector('h2'),g=Object.values(groups)[i-3],rr=rows(d).filter(r=>g?g.includes(r.s):r.k===({2:'audit',7:'va',8:'sick',9:'signal',10:'down',11:'next'})[i]);
 const missing=miss.filter(([n])=>n===i).map(v=>v[1]).join('、');
 if(!folds.has(i))folds.set(i,!(g&&g[0]!=='General'&&can(db,d,me,areaFor(g[0]))));
 h.innerHTML=b('fold:'+i,chapters[i],'fold')+' '+(missing?pill('待核对 · '+missing,'amber'):rr.length?pill(rr.length+' 条记录'):pill('未填写'));
 paintFold(i)
 }
}
function paintFold(i){
 const e=$('#part'+i);if(!e)return;
 e.classList.toggle('folded',folds.get(+i));
 e.querySelector('.fold')?.setAttribute('aria-expanded',String(!folds.get(+i)));
 if(!folds.get(+i))e.querySelectorAll('textarea.cell').forEach(autosize)
}
function toggleSection(i){folds.set(+i,!folds.get(+i));paintFold(i)}
function expandSection(i){if(+i>=2){folds.set(+i,false);paintFold(i)}}
function review(d){
 return '<details class="review"><summary>下一班先看 · '+open(d).length+' 项未关闭，随班次延续</summary>'+open(d).map(r=>'<p>'+esc([r.num,subject(r),owner(r,d)||'负责人待确认',r.v.下一步||'下一步待确认'].join(' · '))+'</p>').join('')+'</details>'+small('核对范围包括已排班审计、景点状态、病假、次日安排及待确认项。VA、信号 90 与 Downtime 请按实际情况查看。')
}
const sampleMsg='各位辛苦了！15:20 SDMT 入口指示牌已重新固定，未影响运营，麻烦明早 FZO 开园前复查，谢谢！\n\n15:45 SDMT 出口指示牌松动，已报修。\n\n16:10 HPS 入口临时调整，已安排现场引导。';
const alias=[[/SDMT|矿车/i,'SDMT'],[/MAZE|迷宫/i,'MAZE'],[/HPS|罐子/i,'HPS'],[/WTP|小熊/i,'WTP'],[/ZHP|热力追踪/i,'热力追踪'],[/general|跨景点/i,'General']];
const timeRx=/(?:[01]?\d|2[0-3])[:：][0-5]\d/;
function siteOf(t){let m=alias.filter(([re])=>re.test(t));return m.length===1?m[0][1]:''}
function blocks(raw){
 const out=[];
 for(const part of raw.split(/\n\s*\n/)){
 let last='';
 for(let line of part.trim().split(/\n/)){
 line=line.trim().replace(/^(?:各位|大家)?(?:早上好|下午好|晚上好|辛苦了|辛苦啦|好呀|收到|谢谢大家|谢谢)[！!，,。 ]*/g,'').trim();
 line=line.replace(/^(?:各位|大家)?(?:早上好|下午好|晚上好|辛苦了|辛苦啦|收到|谢谢大家|谢谢)[！!，,。 ]*/,'');
 if(!line||/^(收到|谢谢|好的|辛苦了)[！!。]*$/.test(line))continue;
 if(last&&siteOf(line)&&((siteOf(last)&&siteOf(line)!==siteOf(last))||timeRx.test(line)&&!/(进展|补充|更新|已恢复|已完成)/.test(line))){out.push(last);last=''}
 last+=(last?'。':'')+line;
 }
 if(last)out.push(last)
 }
 return [...new Set(out)]
}
function suggest(t){
 let s=siteOf(t),time=t.match(timeRx)?.[0].replace('：',':').padStart(5,'0')||'';
 let cat=[[/客诉|投诉/,'客诉'],[/安全|AOR/i,'安全/AOR'],[/维修|报修|松动|检修/,'维修'],[/培训|带教/,'培训'],[/临时|引导|调整/,'现场变化']].find(([re])=>re.test(t))?.[1]||'';
 const parts=t.split(/[。！？!；，,\n]+/).map(a=>a.trim()).filter(a=>a&&!/^(谢谢大家|谢谢|辛苦啦|收到|麻烦了)$/.test(a));
 let title=parts.shift()||'',next=[],handled=[];
 const slot=t.toUpperCase().match(/(?:FZ|ZT)(?:M[14]?|O|C)(?![0-9])/)?.[0];
 for(let p of parts){
 if(/复查|跟进|待确认|复核|明早|明日|明天|次日|下一班/.test(p)&&!/(无需|不用|不必|已复查|已复核)/.test(p))next.push(p.replace(/^麻烦/,''));
 else handled.push(p)
 }
 if(time&&!/约|左右|前后|之前|之后|前|后|至|[-~～]/.test(title))title=title.replace(timeRx,'').trim()||title;
 if(time&&title.startsWith(time)&&/^\d\d:\d\d\s*左右/.test(title))title=title.replace(/^\d\d:\d\d\s*左右/,'约 '+time+' · ');
 const owner=slot&&next.length?(/次日|明早|明天|明日/.test(t)?'次日 ':'今日 ')+slot:'';
 return {s,time,cat,title,next:next.join('，'),handled:handled.join('，'),owner}
}
let source='',wxBusy=false;
function wxExit(){dlg.classList.remove('wechat');source='';wxBusy=false}
function wxCancel(){
 if(wxBusy)return;
 if(($('#source')?.value.trim()||source)&&!recapConfirm('放弃本次整理？未采用的内容不会写入汇报。'))return;
 abandon()
}
function wxOpen(){
 dlg.classList.add('wechat');
 modal('微信整理','<div class="intro">本地规则整理 · 仅用虚构信息，不连接微信或外部 AI</div><label>粘贴群消息<textarea id="source" maxlength="6000" rows="8" placeholder="在这里粘贴，手机长按输入框即可。不同事件请空一行，同一事件的进展可紧接下一行。">'+esc(source)+'</textarea></label>'+small('请先移除姓名、联系方式、游客及医疗信息。不会保存原始聊天。'),b('sample','填入示例')+b('parse','整理','wx'));
 status('核对后才写入');$('#source').focus()
}
