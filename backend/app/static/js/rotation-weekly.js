'use strict';
const weekUI={catalog:[],doc:null,token:'',edits:new Map(),person:'',day:'',query:'',timer:null,busy:false,load:0,sort:'default',descending:false,sortDay:'',summary:false,end:null};
const weekApi='/api/rotation-board/weeks';
let weekScratch='';
function weekConfirm(message){return window.confirm(window.FZLanguage?.text(message) ?? message);}
const boardNotes={workDay:'',day:'',open:false,data:null,request:0,error:''};
function boardDayNotes(day){
  if(boardNotes.workDay!==day)Object.assign(boardNotes,{workDay:day,day,open:false,data:null,error:'',request:boardNotes.request+1});
  const {open,data,error}=boardNotes;
  const items=data?.items||[];
  const dateInput=open&&me.capabilities.can_operate?'<label>备注日期 <input type="date" data-note-day value="'+esc(boardNotes.day)+'"></label>':'';
  return '<section class="rt-day-notes"><button type="button" data-note-toggle aria-expanded="'+open+'">'+(open?'▾':'▸')+' 当日备注</button>'+
    dateInput+(open?(error?'<p>'+esc(error)+'</p>':!data?'<p>正在读取…</p>':items.length?items.map((n,i)=>'<p><strong>'+esc(n.name)+'</strong> · '+esc(n.text)+
      (me.capabilities.can_operate?' <button type="button" data-note-delete="'+i+'">删除</button>':'')+'</p>').join(''):'<p>当日暂无备注</p>'):'')+'</section>';
}
document.addEventListener('change',e=>{
  if(!e.target.matches('[data-note-day]')||!e.target.value||!e.target.validity.valid)return;
  Object.assign(boardNotes,{day:e.target.value,data:null,error:''});
  void loadBoardNotes();
});
async function loadBoardNotes(){
  const day=boardNotes.day,id=++boardNotes.request;
  try{
    const data=await rtApi('/api/rotation-board/day-notes/'+day);
    if(id===boardNotes.request)Object.assign(boardNotes,{data,error:''});
  }catch(e){if(id===boardNotes.request)boardNotes.error=e.message}
  if(tab==='board'&&boardNotes.open&&id===boardNotes.request)RT.render();
}
document.addEventListener('click',e=>{
  const toggle=e.target.closest('[data-note-toggle]'),del=e.target.closest('[data-note-delete]');
  if(!toggle&&!del)return;
  if(toggle){boardNotes.open=!boardNotes.open;boardNotes.day=boardNotes.workDay;boardNotes.data=null;boardNotes.error='';RT.render();if(boardNotes.open)void loadBoardNotes();return}
  const {day,data}=boardNotes,n=data?.items[Number(del.dataset.noteDelete)];
  if(!n)return;
  confirmBox('删除当日备注',esc(day+' · '+n.name+' · '+n.text),'删除',async()=>{
    try{
      await rtPost('/api/rotation-board/day-notes/'+day+'/delete',{...n,upload:data.upload,revision:data.revision});
      await loadBoardNotes();return true;
    }catch(error){toast(error.message,true);await loadBoardNotes();return false}
  });
});
function openDailyBatch(){
  const work=daily.data,day=work.date,list=[],draft=work.draft;
  const slots=draft.lines.filter(l=>!l.standby).flatMap(line=>line.posts.map((post,i)=>({key:line.id+'#'+i,line:line.id,name:post.name})));
  const labels=slots.map(p=>`<option value="${esc(p.key)}">${esc(p.line+' · '+p.name)}</option>`).join('');
  const lines=draft.lines.filter(l=>!l.standby).map(l=>`<option>${esc(l.id)}</option>`).join('');
  const people=Object.values(draft.persons).filter(p=>p.role==='rotation'&&!p.initialPool&&!p.manualPaused).map(p=>`<option value="${esc(p.pid)}">${esc(p.name)} · ${esc(p.pid)}</option>`).join('');
  function show(){
    openModal(`<h3>${esc(day)} · 批量调整岗位</h3><div class="rt-row"><label>操作<select id="wb-action"><option value="people">换人</option><option value="open">加岗</option><option value="close">撤岗</option><option value="rename">改名</option><option value="create">新建岗位</option></select></label><label id="wb-post-label">岗位<select id="wb-post">${labels}</select></label><label hidden id="wb-line-label">线路<select id="wb-line">${lines}</select></label><label id="wb-person-label">人员<select id="wb-person">${people}</select></label><label hidden id="wb-name-label">新岗位名<input maxlength="40" id="wb-name"></label><button id="wb-add">加入本次调整</button></div><ol>${list.map(({label})=>`<li>${esc(label)}</li>`).join('')}</ol><div class="rt-row">${list.length?'<button id="wb-undo">撤销上一项</button>':''}<button class="primary" id="wb-save" ${list.length?'':'disabled'}>保存预排</button><button data-close>关闭</button></div>`,host=>{
      const q=id=>host.querySelector('#wb-'+id);
      q('action').onchange=()=>{const action=q('action').value;q('person-label').hidden=action!=='people';q('name-label').hidden=!['create','rename'].includes(action);q('line-label').hidden=action!=='create';q('post-label').hidden=action==='create'};
      q('add').onclick=()=>{
        if(list.length>=60){toast('一次最多保存 60 项调整',true);return}
        const action=q('action').value,key=q('post').value,p=slots.find(x=>x.key===key),name=q('name').value.trim(),pid=q('person').value;
        if(['rename','create'].includes(action)&&!name){toast('请输入岗位名',true);return}
        const cmd=action==='people'?{action:'place',pid,post:key}:action==='rename'?{action:'draft_rename_post',post:key,name,expected_name:p.name}:action==='create'?{action:'append',line:q('line').value,name}:{action:'draft_post',post:key,change:action};
        const label=q('action').selectedOptions[0].textContent+' · '+(action==='create'?q('line').value:q('post').selectedOptions[0].textContent)+(action==='people'?' → '+q('person').selectedOptions[0].textContent:name?' → '+name:'');
        list.push({cmd,label});show()
      };
      if(q('undo'))q('undo').onclick=()=>{list.pop();show()};
      q('save').onclick=async()=>{
        if(daily.busy)return;
        const save=q('save');save.disabled=true;
        try{
          await rtPost('/api/rotation-board/daily/'+day,{action:'draft_batch',revision:work.revision,changes:list.map(x=>x.cmd)});
          closeModal();if(tab==='draft'&&daily.date===day)await loadDaily(day,'',false);toast('每日预排已保存')
        }catch(e){toast(e.message,true);save.disabled=false}
      }
    })
  }
  show()
}
const weekReasons=['22','TR','OJT','支援','培训师出圈'];
function weekKey(pid,day){return pid+'|'+day}
function weekCell(pid,day){return weekUI.edits.get(weekKey(pid,day))?.cell||weekUI.doc.people[pid]?.cells[day]}
function weekMark(c){return c.mark==='出圈'?`${c.reason||'出圈'} · ${c.from?c.from+(c.until?'–'+c.until:''):'全天'}`:c.mark}
function weekText(c){return `${esc(c.shift)||'—'}${c.opDuty?'<br>'+openingBadge(c.opDuty):''}${c.mark?`<small class="wk-mark">${esc(weekMark(c))}</small>`:''}`}
function weekDates(){return [...new Set(Object.values(weekUI.doc.people).flatMap(x=>Object.keys(x.cells)))].sort()}
function weekDay(day){return day.slice(5).replace('-','/')+' 周'+'日一二三四五六'[new Date(day+'T12:00:00').getDay()]}
function weekHistory(pid,day){
  return weekUI.doc.history.flatMap(h=>h.changes.filter(x=>x.pid===pid&&(!day||x.day===day)&&(x.before.shift!==x.after.shift||x.before.opDuty!==x.after.opDuty)).map(x=>({...x,author:h.author,time:h.time,revision:h.revision})))
}
function weekEntry(pid,day){return weekUI.doc.people[pid].cells[day]}
const weekShift=/^\s*\d{1,2}:\d{2}\s*[-–—－]\s*\d{1,2}:\d{2}/;
const weekCompare=new Intl.Collator('zh-CN',{numeric:true,sensitivity:'base'});
function weekRows(){
  const {sort,sortDay,doc,descending}=weekUI;
  const rows=Object.entries(doc.people).map(([pid,p])=>{
    const shift=weekCell(pid,sortDay)?.shift||'';
    const rank=/^(OFF|休息|轮休)$/i.test(shift.trim())?2:/^TR$/i.test((p.type||'').trim())?0:1;
    return {pid,p,shift,rank};
  });
  rows.sort((a,b)=>{
    const text=r=>sort==='name'?r.p.name:sort==='type'?r.p.type||'':sort==='shift'?r.shift:r.pid;
    const order=weekCompare.compare(text(a),text(b))||weekCompare.compare(a.pid,b.pid);
    return sort==='default'?(a.rank-b.rank||order):descending?-order:order;
  });
  return rows.map(r=>[r.pid,r.p]);
}
function weekHighlightName(row,dates){
  const days=dates.filter(d=>weekShift.test(weekCell(row.dataset.wperson,d)?.shift||'')).length;
  row.firstElementChild.classList.toggle('changed',days===6);
  row.firstElementChild.title=days===6?'本周排班 6 天':'';
}
function weekSummary(day){
  const counts=new Map(),reasons=new Map();
  let total=0;
  for(const pid of Object.keys(weekUI.doc.people)){
    const c=weekCell(pid,day);
    total++;
    let group='休息或其他';
    if(c){
      if(['病假','放休'].includes(c.mark))group=c.mark;
      else if(c.mark==='出圈')group=c.from&&weekShift.test(c.shift)?'可轮岗':c.from?'休息或其他':c.reason.toUpperCase()==='OJT'?'OJT':'全天出圈';
      else if(/OJT/i.test(c.shift))group='OJT';
      else if(/病假|\bSL\b/i.test(c.shift))group='病假';
      else if(/放休/.test(c.shift))group='放休';
      else if(weekShift.test(c.shift)&&!/不轮岗|ZPD|考试|Open|AP M&G|summer break|\([sm]\)/i.test(c.shift))group='可轮岗';
      if(c.mark==='出圈'&&!c.from)reasons.set(c.reason||'出圈',(reasons.get(c.reason||'出圈')||0)+1);
    }
    counts.set(group,(counts.get(group)||0)+1);
  }
  const allDay=[...reasons.values()].reduce((sum,n)=>sum+n,0);
  counts.set('全天出圈',allDay);
  return '<h3>'+weekDay(day)+' · 人数</h3><p>共 '+total+' 人</p><dl>'+['可轮岗','全天出圈','病假','OJT','放休','休息或其他'].map(k=>
    '<dt>'+k+'</dt><dd>'+(counts.get(k)||0)+' 人'+(k==='全天出圈'&&reasons.size?'<small>'+[...reasons].map(([r,n])=>esc(r)+' '+n+' 人').join('、')+'</small>':'')+'</dd>').join('')+'</dl>';
}
function weekSelection(table){
  const ids=[...table.querySelectorAll('tr[data-wperson]:not([hidden])')].map(r=>r.dataset.wperson);
  const dates=weekDates(),start=weekUI.person,day=weekUI.day;
  const [last,lastDay]=(weekUI.end||weekKey(start,day)).split('|');
  const a=ids.indexOf(start),b=ids.indexOf(last),x=dates.indexOf(day),y=dates.indexOf(lastDay);
  table.querySelectorAll('.wk-range').forEach(el=>el.classList.remove('wk-range'));
  if(Math.min(a,b,x,y)<0)return [];
  const grid=ids.slice(Math.min(a,b),Math.max(a,b)+1).map(pid=>dates.slice(Math.min(x,y),Math.max(x,y)+1).map(d=>weekKey(pid,d)));
  if(weekUI.end)for(const key of grid.flat())table.querySelector('[data-wcell="'+CSS.escape(key)+'"]')?.classList.add('wk-range');
  return grid;
}
const weekClipboard='application/x-rotation-week-cells';
function weekCopy(e,table){
  if(!e.target.closest('[data-wcell]'))return;
  const grid=weekSelection(table).map(row=>row.map(key=>weekCell(...key.split('|'))));
  if(!grid.length||grid.some(row=>row.some(c=>!c)))return;
  e.preventDefault();
  e.clipboardData.setData(weekClipboard,JSON.stringify(grid));
  e.clipboardData.setData('text/plain',grid.map(row=>row.map(c=>/["\n\t\r]/.test(c.shift)?'"'+c.shift.replaceAll('"','""')+'"':c.shift).join('\t')).join('\n'));
}
function weekParseTSV(text){
  const rows=[[]];let cell='',quoted=false;
  text=text.replace(/\r\n?/g,'\n').replace(/\n$/,'');
  for(let i=0;i<text.length;i++){
    const ch=text[i];
    if(ch==='"'&&(quoted||!cell)){if(quoted&&text[i+1]==='"'){cell+='"';i++}else quoted=!quoted}
    else if(!quoted&&(ch==='\n'||ch==='\t')){rows.at(-1).push(cell);cell='';if(ch==='\n')rows.push([])}
    else cell+=ch;
  }
  if(quoted)throw Error('粘贴内容引号不完整');
  rows.at(-1).push(cell);return rows;
}
function weekPaste(e,table,dates){
  const target=e.target.closest('[data-wcell]');if(!target||!weekUI.token||weekUI.busy)return;
  e.preventDefault();
  const ids=[...table.querySelectorAll('tr[data-wperson]:not([hidden])')].map(row=>row.dataset.wperson);
  const [pid,day]=target.dataset.wcell.split('|'), top=ids.indexOf(pid),left=dates.indexOf(day);
  try{
    const internal=e.clipboardData.getData(weekClipboard);
    const data=internal?JSON.parse(internal):weekParseTSV(e.clipboardData.getData('text/plain'));
    const changes=[];
    for(const [i,row] of data.entries())for(const [j,value] of row.entries()){
      const p=ids[top+i],d=dates[left+j],current=p&&d&&weekCell(p,d);
      if(!current)throw Error('粘贴范围超出可见班表');
      const fields=Object.keys(current).filter(k=>!['opDuty','opCleared'].includes(k));
      if(internal&&!fields.every(k=>typeof value?.[k]==='string'))throw Error('周表数据无效');
      const cell=internal?{...current,...Object.fromEntries(fields.map(k=>[k,value[k]]))}:{...current,shift:value};
      changes.push([p,d,cell]);
    }
    changes.forEach(([p,d,c])=>weekUpdate(p,d,c,dates));weekSide();
  }catch(error){toast(error.message,true)}
}
function weekChanged(pid,day){const edits=weekUI.edits.get(weekKey(pid,day));return !!(edits&&edits.cell.shift!==weekEntry(pid,day).shift||weekUI.changed.has(weekKey(pid,day)))}
function weeklyLeave(){
  if(weekUI.busy)return false;
  if(weekUI.edits.size&&!weekConfirm('放弃本次未保存的周表修改？'))return false;
  if(weekUI.token)void weekPost('release').catch(()=>{});
  weekUI.token='';weekUI.edits.clear();clearInterval(weekUI.timer);weekUI.load++;return true
}
function weekPost(action,extra={}){const w=weekUI.doc;return rtPost(weekApi+'/'+w.anchor,{action,token:weekUI.token,upload:w.upload,revision:w.revision,...extra})}
async function weeklyOpen(anchor){
  const request=++weekUI.load;
  $app.innerHTML='<section class="panel">正在读取周班表…</section>';
  try{
    const list=await rtApi(weekApi);if(request!==weekUI.load||tab!=='week')return;
    weekUI.catalog=list;
    if(!list.length){$app.innerHTML='<section class="panel"><h2>周班表维护</h2><p>请先在「名单」导入周班表。</p></section>';return}
    const today=RT.data.clock.date;
    const item=list.find(x=>x.anchor===anchor)||list.find(x=>x.anchor<=today&&today<=x.end)||list[0];
    const doc=await rtApi(weekApi+'/'+item.anchor);if(request!==weekUI.load||tab!=='week')return;
    weekUI.doc=doc;weekUI.changed=new Set(doc.history.flatMap(h=>h.changes.filter(x=>x.before.shift!==x.after.shift).map(x=>weekKey(x.pid,x.day))));
    const dates=weekDates();
    if(!dates.includes(weekUI.day))weekUI.day=dates.find(x=>x>today)||dates[0];
    if(!doc.people[weekUI.person]?.cells[weekUI.day])weekUI.person=Object.keys(doc.people).find(pid=>doc.people[pid].cells[weekUI.day]);
    if(!dates.includes(weekUI.sortDay))weekUI.sortDay=weekUI.day;
    weekUI.end=null;weekRender();
    clearInterval(weekUI.timer);
    weekUI.timer=setInterval(async()=>{
      if(tab!=='week'||weekUI.busy||weekUI.token||document.hidden)return;
      try{
        const status=await rtApi(weekApi+'/'+doc.anchor+'/status');
        if(request!==weekUI.load||weekUI.token||weekUI.busy)return;
        if(status.revision!==doc.revision||status.upload!==doc.upload){await weeklyOpen(doc.anchor);return}
        if(status.owner!==doc.owner){doc.owner=status.owner;weekRender()}
      }catch(e){if(tab==='week')toast(e.message,true)}
    },12000)
  }catch(e){if(request===weekUI.load)$app.textContent=e.message}
}
function weekRender(){
  const s=weekUI,w=s.doc,dates=weekDates();
  $app.innerHTML=`<section class="panel wk-head"><div><h2>周班表维护</h2><select id="wk-range" aria-label="选择周" ${s.token?'disabled':''}>${s.catalog.map(x=>`<option value="${x.anchor}" ${x.anchor===w.anchor?'selected':''}>${x.anchor} — ${x.end}</option>`).join('')}</select></div><div class="rt-row"><button id="wk-versions">版本记录 · V${w.revision}</button>${s.token?'<button id="wk-exit">退出维护</button><button class="primary" id="wk-save">核对并保存</button>':`<button class="primary" id="wk-lock">开始维护</button>`}</div></section><div class="wk-owner">${s.token?'你正在维护本周':w.owner?esc(w.owner)+' 正在维护本周 · 只读':'查看模式'} · 已保存 V${w.revision}</div>
    <div class="wk-layout"><section class="panel"><div class="wk-head"><label for="wk-search"><strong>搜索人员</strong></label><input id="wk-search" placeholder="输入部分姓名或工号" value="${esc(s.query)}"><label>排序 <select id="wk-sort">${[['default','默认 · TR 优先，OFF 靠后'],['name','姓名'],['pid','工号'],['type','Type'],['shift','所选日期班次']].map(([v,t])=>`<option value="${v}" ${s.sort===v?'selected':''}>${t}</option>`).join('')}</select></label>${s.sort!=='default'?`<button type="button" id="wk-direction" aria-label="切换排序方向">${s.descending?'降序 ↓':'升序 ↑'}</button>`:''}</div><small class="field-hint">支持姓名、工号模糊查询。点击日期查看人数；按住 Shift 点选区域，可复制或粘贴 Excel 班次。黄色姓名表示本周排班 6 天，黄色班次可查看改班记录。</small><div class="wk-scroll"><table class="wk-grid"><thead><tr><th>姓名 / 工号</th><th>Type</th>${dates.map(day=>`<th><button data-wday="${day}" aria-pressed="${day===s.sortDay}">${weekDay(day)}</button></th>`).join('')}</tr></thead><tbody>${weekRows().map(([pid,p])=>`<tr data-wperson="${esc(pid)}"><th><button class="wk-name" data-whistory="${esc(pid)}">${esc(p.name)}<small>${esc(pid)}</small></button></th><td class="wk-type">${esc(p.type||'—')}</td>${dates.map(day=>{const c=weekCell(pid,day);return `<td>${c?`<button data-wcell="${esc(weekKey(pid,day))}">${weekText(c)}</button>`:'—'}</td>`}).join('')}</tr>`).join('')}</tbody></table></div></section>
      <div class="wk-sidebar">
        <aside class="panel wk-side"></aside>
        <section class="panel wk-scratch">
          <label for="wk-scratch">临时粘贴区</label>
          <textarea id="wk-scratch" rows="7"></textarea>
        </section>
      </div>
    </div>`;
  const $=id=>$app.querySelector('#wk-'+id);
  const scratch=$('scratch');
  scratch.value=weekScratch;
  scratch.oninput=()=>{weekScratch=scratch.value};
  if($('lock'))$('lock').disabled=!!w.owner;
  $('range').onchange=e=>weeklyOpen(e.target.value);$('search').oninput=e=>{s.query=e.target.value;weekFilter()};
  $('sort').onchange=e=>{s.sort=e.target.value;s.descending=false;s.end=null;weekRender()};
  if($('direction'))$('direction').onclick=()=>{s.descending=!s.descending;s.end=null;weekRender()};
  $('versions').onclick=weekVersions;if($('lock'))$('lock').onclick=()=>weekCommand('lock');
  if($('save'))$('save').onclick=()=>weekCommand('save');if($('exit'))$('exit').onclick=()=>{if(weeklyLeave())weeklyOpen(w.anchor)};
  for(const el of $app.querySelectorAll('[data-wcell]')){const [pid,day]=el.dataset.wcell.split('|');el.classList.toggle('changed',weekChanged(pid,day));el.classList.toggle('dirty',s.edits.has(el.dataset.wcell))}
  for(const row of $app.querySelectorAll('[data-wperson]'))weekHighlightName(row,dates);
  const table=$app.querySelector('.wk-grid');
  table.onclick=e=>{
    const target=e.target.closest('[data-wday],[data-wcell],[data-whistory]');if(!target)return;
    if(target.dataset.wday){s.summary=true;s.sortDay=s.day=target.dataset.wday;s.end=null;weekRender();return}
    if(target.dataset.whistory){weekPersonLog(target.dataset.whistory);return}
    s.summary=false;
    if(e.shiftKey&&s.person)s.end=target.dataset.wcell;
    else{[s.person,s.day]=target.dataset.wcell.split('|');s.end=null}
    weekSide();weekSelection(table);
  };
  table.oncopy=e=>weekCopy(e,table);
  table.onpaste=e=>weekPaste(e,table,dates);
  weekFilter();weekSide()
}
function weekFilter(){weekUI.end=null;$app.querySelectorAll('.wk-range').forEach(el=>el.classList.remove('wk-range'));for(const row of $app.querySelectorAll('[data-wperson]')){const pid=row.dataset.wperson;row.hidden=!(weekUI.doc.people[pid].name+pid).includes(weekUI.query.trim())}}
function weekUpdate(pid,day,cell,dates){
  const key=weekKey(pid,day);if(JSON.stringify(cell)===JSON.stringify(weekEntry(pid,day))||Object.keys(cell).every(k=>cell[k]===weekEntry(pid,day)[k]))weekUI.edits.delete(key);
  else weekUI.edits.set(key,{pid,day,cell});
  const el=$app.querySelector(`[data-wcell="${CSS.escape(key)}"]`);
  if(el){el.innerHTML=weekText(cell);el.classList.toggle('changed',weekChanged(pid,day));el.classList.toggle('dirty',weekUI.edits.has(key));weekHighlightName(el.closest('tr'),dates||weekDates())}
}
function weekLogHtml(lines){return lines.map(x=>`<p><strong>${esc(x.day)}</strong>　${weekText(x.before)} → ${weekText(x.after)}<br><small>${esc(x.author)} · ${esc(x.time)} · V${x.revision}</small></p>`).join('')}
function weekPersonLog(pid){openModal(`<h3>${esc(weekUI.doc.people[pid].name)} · 改班记录</h3>${weekLogHtml(weekHistory(pid))||'<p>本周暂无已保存的改班记录</p>'}<button data-close>关闭</button>`)}
function weekSide(){
  const s=weekUI,pid=s.person,day=s.day,c=weekCell(pid,day),side=$app.querySelector('.wk-side');if(!side)return;
  if(s.summary){side.innerHTML=weekSummary(day);return}
  if(!c){side.textContent='请选择人员班次';return}
  $app.querySelector('.wk-grid .sel')?.classList.remove('sel');
  $app.querySelector(`[data-wcell="${CSS.escape(weekKey(pid,day))}"]`)?.classList.add('sel');
  const opts=(items,value)=>items.map(([v,t])=>`<option value="${esc(v)}" ${v===value?'selected':''}>${esc(t)}</option>`).join('');
  const field=(label,inner)=>`<label>${label}${inner}</label>`;
  const reason=weekReasons.includes(c.reason)?c.reason:'自定义';
  side.innerHTML=`<h3>${esc(s.doc.people[pid].name)} · ${weekDay(day)}</h3><small>${esc(pid)}</small>`+(s.token?
    field('班次',`<textarea data-wfield="shift" rows="2">${esc(c.shift)}</textarea>`)+field('当日状态',`<select data-wfield="mark">${opts([['','无标记'],...['病假','放休','出圈'].map(x=>[x,x])],c.mark)}</select>`)+
    (c.mark==='出圈'?field('出圈事由',`<select id="wk-reason">${opts([...weekReasons,'自定义'].map(x=>[x,x]),reason)}</select>`)+(reason==='自定义'?field('自定义事由',`<input data-wfield="reason" value="${esc(c.reason)}">`):'')+field('出圈时段',`<select id="wk-time">${opts([['all','全天'],['timed','指定时间']],c.from?'timed':'all')}</select>`)+(c.from?field('开始',`<input type="time" data-wfield="from" value="${esc(c.from)}">`)+field('结束（选填）',`<input type="time" data-wfield="until" value="${esc(c.until)}">`):''):'')+
    field('早班 OP / TR',`<select data-week-op><option value="auto" ${!c.opDuty&&!c.opCleared?'selected':''} disabled>按班次自动分配</option>${opts(openingChoices.map(x=>[x,x||'取消标记']),c.opDuty||(!c.opCleared?'auto':''))}</select><small>仅限 05:00、05:15 早班。保存时互换已占用的编号，8 人早班可指定 TR。</small>`)+
    field('每日班表备注',`<input data-wfield="note" placeholder="每日班表与看板备注" value="${esc(c.note)}">`)+(c.mark?'<button id="wk-clear">取消状态标记</button>':''):
    `<p>${weekText(c)}</p>`)+weekLogHtml(weekHistory(pid,day));
  function update(values,redraw){weekUpdate(pid,day,{...weekCell(pid,day),...values});if(redraw)weekSide()}
  const op=side.querySelector('[data-week-op]');
  if(op)op.onchange=()=>update({opDuty:op.value,opCleared:op.value?'':'1'},false);
  for(const el of side.querySelectorAll('[data-wfield]')){const k=el.dataset.wfield;if(k==='mark')el.onchange=()=>update({mark:el.value,reason:el.value==='出圈'?'22':'',from:'',until:''},true);
    else el.oninput=()=>update({[k]:el.value},false)}
  const why=side.querySelector('#wk-reason'),when=side.querySelector('#wk-time'),clear=side.querySelector('#wk-clear');
  if(why)why.onchange=()=>update({reason:why.value==='自定义'?'':why.value},true);
  if(when)when.onchange=()=>update({from:when.value==='all'?'':'10:00',until:''},true);
  if(clear)clear.onclick=()=>update({mark:'',reason:'',from:'',until:''},true)
}
async function weekCommand(action,extra={}){
  const s=weekUI;if(s.busy)return;if(action==='save'&&!s.edits.size&&!extra.restore){toast('没有需要保存的修改');return}
  s.busy=true;const area=$app.querySelector('.wk-layout');if(area)area.inert=true;
  try{const out=await weekPost(action,{changes:[...s.edits.values()],...extra});
    if(action==='lock'){s.token=out.token;weekRender();
      clearInterval(s.timer);s.timer=setInterval(()=>{if(s.token&&!s.busy)weekPost('renew').catch(e=>toast(e.message,true))},35000)}
    else{clearInterval(s.timer);s.token='';s.edits.clear();s.busy=false;await weeklyOpen(s.doc.anchor);toast('已保存 V'+out.revision+' '+Object.entries(out.days).map(([d,v])=>d+' '+v).join(' · '))}
  }catch(e){toast(e.message,true);if(!s.token)await weeklyOpen(s.doc.anchor)}
  finally{s.busy=false;if(area)area.inert=false}
}
function weekVersions(){
  const w=weekUI.doc;
  openModal(`<h3>周班表版本记录</h3>${w.history.map(h=>`<details><summary>V${h.revision} · ${esc(h.author)} · ${esc(h.time)} · ${h.changes.length} 处修改</summary>${h.changes.map(x=>`<p>${esc(x.day)} · ${esc(w.people[x.pid]?.name||x.pid)} · ${weekText(x.before)} → ${weekText(x.after)}${x.before.note!==x.after.note?' · 备注已更新':''}</p>`).join('')}${weekUI.token&&h.revision!==w.revision&&!weekUI.edits.size?`<button data-wrestore="${h.revision}">恢复此版本</button>`:''}</details>`).join('')}<button data-close>关闭</button>`,host=>host.querySelectorAll('[data-wrestore]').forEach(b=>b.onclick=()=>{if(weekConfirm('恢复此版本？今天 06:30 前的修改会同步到当天，未来日期照常同步。')){closeModal();weekCommand('save',{restore:Number(b.dataset.wrestore)})}}))
}
function weeklyDailyNotes(people){const selected=people.filter(p=>p.weekly?.note||p.weekly?.mark);return selected.length?`<section class="panel"><h3>周表标记与当日备注</h3>${selected.map(p=>`<p>${esc(p.name)} · ${esc(p.cell)}　${esc(weekMark(p.weekly))}　${esc(p.weekly.note)}</p>`).join('')}</section>`:''}
