'use strict';
let mode6='form',map6=[],edit6=null;
function switch6(){return '<div class="switch6">'+b('mode6:form','智能表单',mode6==='form'?'on6':'')+b('mode6:letter','邮件编辑',mode6==='letter'?'on6':'')+'</div>'}
function letterHome(d){
 return '<div class="layout"><aside class="dir6"><strong>邮件目录</strong>'+chapters.map((t,i)=>b('loc6:'+i,t,'link')).join('')+'</aside><article class="sheet6 mail"><div class="spread"><div><small>'+subject10(d)+'</small><b>点击浅蓝色正文或单元格编辑</b></div>'+b('mode6:form','查看班次与确认','link')+'</div><div id="liveMail">'+previewHTML(d)+'</div></article></div>'
}
function wxRisk6(t,x,ms){
 if(!x.s)return '景点不明确，请核对原文再选择。';
 if(ms.length>1)return '可能匹配多条记录，请核对具体事项。';
 if(!ms.length)return '';
 const r=ms[0],old=[r.v.简述,r.v.处理经过].join(' ');
 for(const set of [['入口','出口'],['东侧','西侧','南侧','北侧'],['左侧','右侧'],['上客','下客']]){
 const a=set.find(v=>old.includes(v)),z=set.find(v=>v!==a&&t.includes(v));
 if(a&&z)return '位置不同 · 原记录「'+a+'」／本次「'+z+'」。请判断是否同一事项。'
 }
 const subject=r.v.简述.replace(/^(SDMT|MAZE|WTP|HPS|ZHP)\s*/i,'').replace(/松动|损坏|异常|故障|待复查|报修|待维修/g,'').trim();
 if(subject.length<3||!t.includes(subject)||!/(已|进展|补充|完成|修复|恢复|复查)/.test(t))return '与「'+r.v.简述+'」部分相似，不能确定是同一事件。';
 return ''
}
function reviewShift6(d,s){
 const latest=new Map();
 for(const l of d.log){
 const r=l.after;if(!r?.k||l.slot!==s||l.who!==d.duty[s]||r.k==='audit')continue;
 if(!latest.has(r.id))latest.set(r.id,{r,created:false});
 if(!l.before)latest.get(r.id).created=true
 }
 const items=[...latest.values()];
 return '<div class="recap6">'+(items.map(({r,created})=>small((created?'新增':'修改')+' · '+r.s+' '+titles[r.k]+'　'+(r.v.简述||details(r)||r.state))+(r.v.进度&&r.v.进度!=='已完成'?small('交接 → '+owner(r,d)+' · '+(r.v.下一步||'下一步待确认')):r.v.提醒截止?small('持续提醒至 '+r.v.提醒截止):'')).join('')||small('本班暂无其他新增或修改'))+'</div>'
}
function progress6(d){
 const left=seats(d).filter(k=>!signed(d,k));
 return '<div class="card4"><details><summary>班次确认　'+(seats(d).length-left.length)+' / '+seats(d).length+'　查看全部</summary>'+shiftLine(d)+'</details>'+small(left.length?'待确认　'+left.map(k=>k+' '+d.duty[k]).join('、'):'全部班次已确认')+handoverActions(d)+'</div>'
}
function clearance6(d){
 const id='general-FZ-'+me;
 return [d.rows['ops-MAZE']||skeleton('ops','MAZE'),list(d,'general').find(r=>r.origin===d.date&&r.area==='FZ'&&r.v['FZ 实际清场'])||d.rows[id]||skeleton('general','General','FZ',id)]
}
function times6(d){
 if(!can(db,d,me,'FZ'))return '';
 return '<div class="card4"><h2>清客与清场</h2><div class="time6">'+clearance6(d).map((r,i)=>{
 const f=i?'FZ 实际清场':'清场',value=r.v[f];
 return '<label>'+(i?'FZ 清场':'MAZE 清客')+cell(r,f,'实际时间',value&&!/^\d\d:\d\d$/.test(value)?'text':'time').replace('<input ','<input name="'+(i?'FZ':'MAZE')+'close" ')+'</label>'
 }).join('')+'</div></div>'
}
function issues6(d){
 const items=omissions(d).map(([i,v])=>[i,chapters[i]+' · '+v]);
 const [maze,fz]=clearance6(d);
 if(!maze.v.清场)items.push([3,'MAZE · 清客时间']);
 if(!fz.v['FZ 实际清场'])items.push([6,'FZ · 清场时间']);
 for(const [i,k] of [[7,'va'],[9,'signal'],[10,'down']]){
 const left=(k==='va'?['WTP','热力追踪']:rides).filter(s=>!list(d,k,s).length);
 if(left.length)items.push([i,titles[k]+' 未核对 · '+left.join('、')])
 }
 for(const r of open(d))if(!r.v.负责人||!r.v.下一步)items.push([1,subject(r)+' · 交接信息待补']);
 return items
}
function checks6(d){
 const items=issues6(d);
 return '<div class="card4 issues6"><h2>建议核对 · '+items.length+'</h2>'+small('点击定位到邮件，空白不会转为零或 N/A。')+items.map(([i,v])=>b('loc6:'+i,v+' ›','link')).join('')+'</div>'
}
function final6(){
 const d=day();check(preview.rev===d.rev&&allSigned(d)&&areas.every(a=>d.ok[a])&&canSign(db,d,me),'请刷新并完成班次核对');
 modal('定稿前仍有待核内容',note('空白及待核标记将原样保留，不会自动判定无异常。',true)+issues6(d).map(([i,v])=>b('loc6:'+i,v+' ›','link')).join(''),b('done','返回补充')+b('accept6','保留待核、定稿并复制正文','primary'))
}
function pick6(){
 const key='pick-panel',input=picked();
 pending.set(key,{key,k:'mailpick',s:'交接',f:'选入邮件',input,base:'',id:key});marker('正在保存…');
 clearTimeout(timeout);timeout=setTimeout(flush,200)
}
function saved6(){
 if(view!=='close')return;
 preview={...snap(day()),run:db.run};
 const title=$('.pagehead .date');if(title)title.textContent=subject10(day())+' · 数据版本 '+day().rev;
 if(!$('.inline6'))refreshMail6();
 for(const el of main.querySelectorAll('[data-a^="final"]'))el.disabled=!allSigned(day())||!areas.every(a=>day().ok[a]);
 const temp=document.createElement('div');temp.innerHTML=closePage(day());
 for(const selector of ['#review12']){
 const a=main.querySelector(selector),z=temp.querySelector(selector);if(a&&z){for(const el of a.querySelectorAll('details[open][id]')){const next=z.querySelector('#'+el.id);if(next)next.open=true}a.replaceWith(z)}
 }
}
function refreshMail6(){
 const e=$('#liveMail');if(!e)return;
 const mailEl=e.parentElement,y=mailEl.scrollTop;
 e.innerHTML=previewHTML(view==='close'?preview:day());decorate6();mailEl.scrollTop=y
}
function locate6(i){
 if(view==='close')main.classList.add('mailmode');
 if(i===1&&!main.querySelector('[data-section6="1"]')){
 if(view==='close'&&$('.pickmail')){if($('#morechecks12'))$('#morechecks12').open=true;main.classList.remove('mailmode');$('.pickmail').scrollIntoView({block:'center'});say('请先勾选要放进邮件的交接事项');return}
 say('暂无选入邮件的交接事项，可在收班检查中选择');return
 }
 const t=main.querySelector('[data-section6="'+i+'"]')||$('#liveMail');
 if(!t)return;
 t.scrollIntoView({block:'center'});t.animate([{background:'#ffe6a2'},{background:'#fff1cf'},{background:'transparent'}],1800)
}
function decorate6(){
 const root=$('#liveMail');if(!root)return;
 map6=[];edit6=null;
 const d=day(),editable=view==='home'||(preview.rev===d.rev&&preview.run===db.run&&!finalized(d));
 const headings=[...root.querySelectorAll('h3')];
 function parts(h){let a=[];for(let e=h.nextElementSibling;e&&e.tagName!=='H3';e=e.nextElementSibling)a.push(e);return a}
 const rec=(k,s)=>list(d,k,s).filter(r=>r.origin===d.date);
 function link(el,r,fields,label,custom){
 if(el&&r?.id)el.dataset.record12=r.id;
 if(!el||!editable||(r&&!writable(db,d,me,r))||(!custom&&!writable(db,d,me,r)))return;
 el.dataset.a='inline6:'+map6.length;map6.push({r,fields,label,custom,el});
 el.classList.add('tap6');el.tabIndex=0;el.setAttribute('role','button');el.title='编辑 '+label;el.setAttribute('aria-label','编辑 '+label);
 }
 function addLine(h,k,s){
 if(!editable||!can(db,d,me,areaFor(s)))return;
 const btn=document.createElement('button');btn.className='link tiny6';btn.textContent='＋ '+titles[k];btn.dataset.a='add:'+k+':'+s+':'+areaFor(s);h.append(btn)
 }
 for(const h of headings){
 const title=h.textContent,children=parts(h),table=children.find(e=>e.tagName==='TABLE');
 const trs=table?[...table.rows].slice(1):[];
 let i=title==='FZ MOD Recap　'+d.date?0:title==='下一班先看'?1:title===titles.audit?2:title.includes('VA记录')?7:title==='病假信息'?8:title.includes('信号90')?9:title==='Downtime'?10:title==='明日 MOD 安排 · '+later(d.date)?11:chapters.indexOf(title);
 h.dataset.section6=i;if(i===2)mobile13();
 if(i===1)choices(d).filter(r=>d.picks.includes(r.id)).forEach((r,j)=>{if(writable(db,d,me,r))link(children[j],r,[],subject(r),'edit:'+r.id)});
 if(i===2){
 let n=0;
 for(const s of dutySlots(d)){
 const rr=rec('audit',s).filter(r=>r.by===d.duty[s]);
 if(!rr.length)rr.push(skeleton('audit',s,areaFor(s),d.rows['audit-'+s]?'audit-'+s+'-'+d.duty[s]:'audit-'+s));
 for(const r of rr){
 const tr=trs[n++];if(!tr)continue;
 ;['安全','礼仪','D-look','现场问题','处理反馈'].forEach((field,j)=>link(tr.cells[j+1],r,[field],s+' '+field))
 }
 }
 }
 if(i>=3&&i<=6){
 let n=0;
 for(const s of groups[title]){
 const general=s==='General',k=general?'general':'ops',events=events10(rec('event',s));
 const rr=rec(k,s);
 if(!rr.length&&!(general&&rec('event',s).length)){
 const area=general?areas.find(a=>can(db,d,me,a))||'FZ':areaFor(s);
 rr.push(skeleton(k,s,area,general?'general-'+area+'-'+me:k+'-'+s))
 }
 for(const r of rr){
 link(children[n++],r,general?forms.general.filter(f=>r.area==='FZ'||f!=='FZ 实际清场'):['日常运营','早检','Ready','启动备注','异常',...(s==='MAZE'?['计划关队','清场','再次清客']:['设备交接','投入','退出','清场'])],s+' 运营正文');
 if(!general&&r.state==='待确认')n++
 }
 for(const r of events)link(children[n++],r,r.v.邮件正文?['邮件正文']:['简述','处理经过','待确认结果'],s+' 事件正文')
 }
 const site=groups[title][0],area=i===6?areas.find(a=>can(db,d,me,a)):areaFor(site);
 if(editable&&area&&can(db,d,me,area))h.insertAdjacentHTML('beforeend',b('add:event:'+site+':'+area,'＋ 事件','link tiny6'));
 if(i===6&&editable&&areaFree6(d))h.insertAdjacentHTML('beforeend',b('add:general:General:'+areaFree6(d),'＋ 跨景点事项','link tiny6'))
 }
 if(i===7||i===9){
 const va=i===7,s=va?(title.includes('小熊')?'WTP':'热力追踪'):rides.find(k=>can(db,d,me,areaFor(k))),k=va?'va':'signal';
 if(s)addLine(h,k,s);
 const rr=rec(k,va?s:undefined).filter(r=>r.state!=='无异常');
 const sets=va?[['时间'],['编号'],['原因'],['备注','VA 状态']]:[['信息来源','来源时间'],['大致体验时间'],['响应时间','响应结果'],['备注']];
 trs.forEach((tr,j)=>{if(rr[j])sets.forEach((f,k)=>link(tr.cells[k],rr[j],f,rr[j].s+' '+f[0]))});
 if(!table&&va&&rec(k,s).length)link(children[0],rec(k,s)[0],[],s+' VA','edit:'+rec(k,s)[0].id)
 }
 if(i===8)trs.forEach((tr,j)=>{const s=sickSites[j],r=d.rows['sick-'+s]||skeleton('sick',s);forms.sick.forEach((f,k)=>link(tr.cells[k+1],r,[f],s+' 病假 '+f))});
 if(i===10){
 const s=rides.find(k=>can(db,d,me,areaFor(k)));if(s)addLine(h,'down',s);
 rec('down').filter(r=>r.state!=='无异常').forEach((r,j)=>link(children[j],r,[],r.s+' Downtime','edit:'+r.id))
 }
 if(i===11)areas.forEach((a,j)=>{if(can(db,d,me,a))link(children[j],null,[],a+' 次日安排','plan:'+a)})
 }
}
function areaFree6(d){return areas.find(a=>can(db,d,me,a))}

async function act6(a,id){
 if(a==='mode6'){
 if(mode6===id)return;
 const prev=mode6==='letter',last=[...main.querySelectorAll(prev?'[data-section6]':'.chapter')].filter(e=>e.getBoundingClientRect().top<220).at(-1);
 const n=Number(prev?last?.dataset.section6:last?.id.slice(4));
 mode6=id;localStorage.setItem(storage+'-view-'+me,id);go('home');if(n>0){if(prev)jump(n);else locate6(n)}return
 }
 if(a==='loc6'){if(dlg.open)abandon();if($('.inline6'))refreshMail6();locate6(+id);return}
 if(a==='accept6'){await signing();dlg.close();dlg.innerHTML='';await act('copy');return}
 if(a==='end6'){
 const k=edit6,top=map6[k]?.el.getBoundingClientRect().top;
 refreshMail6();const el=map6[k]?.el;el?.focus({preventScroll:true});
 if(el&&top<120)el.scrollIntoView({block:'center'});return
 }
 if(a!=='inline6')return;
 if($('.inline6'))refreshMail6();
 const info=map6[id];if(!info)return;
 const {r,fields,custom,el,label}=info;
 if(custom)return act(custom);
 edit6=id;
 const panel=document.createElement('div');panel.className='inline6';
 const fs=fields.filter(f=>![...main.querySelectorAll('.time6 [data-key]')].some(t=>t.dataset.key===r.id+'|'+f));
 const states=r.k==='audit'?['未填写','已填写','待确认','未执行','无异常']:r.k==='ops'?['未填写','已填写','待确认','无异常']:null;
 panel.innerHTML='<div class="spread"><b>'+esc(label)+'</b>'+b('end6','完成','primary')+'</div>'+
 (fs.length<fields.length?small('清客、清场时间请在收班检查中填写'):'')+
 fs.map(f=>'<label>'+esc(f)+cell(r,f,'点击填写',r.k==='sick'||['设备交接','投入','退出'].includes(f)?'number':['Ready','响应时间','来源时间'].includes(f)?'time':'memo')+'</label>').join('')+(states?'<label>状态'+cell(r,'状态','','',states)+'</label>':'')+small('自动保存 · 表单与邮件同步');
 if(el.tagName==='TD'){const row=el.parentElement,tr=document.createElement('tr');row.after(tr);const td=tr.insertCell();td.colSpan=row.cells.length;td.append(panel)}else el.after(panel);
 panel.querySelectorAll('textarea').forEach(t=>autosize(t));panel.querySelector('.cell')?.focus({preventScroll:true});panel.scrollIntoView({block:'center'})
}
main.addEventListener('keydown',e=>{if(e.target.matches('.tap6')&&e.key==='Enter'){e.preventDefault();e.target.click()}});
