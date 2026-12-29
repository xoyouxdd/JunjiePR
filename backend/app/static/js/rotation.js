'use strict';
// 正式轮岗看板、每日班表、名单、记录和设置。

const $app = document.getElementById('rtApp');
const $tabs = document.getElementById('rtTabs');
const boardTotals = document.getElementById('rtBoardTotals');
const boardAlerts = document.getElementById('rtBoardAlerts');
boardAlerts?.addEventListener('click', event => {
  const key = event.target.closest('[data-pool-alert]')?.dataset.poolAlert;
  if (!key) return;
  const target = key === 'ready' ? $app.querySelector('[data-f-board]') : null;
  (target || $app.querySelector(`[data-f-pool="${key === 'ready' ? 'rest' : key}"]`))?.scrollIntoView({block:'center'});
});
const TABS = [['board', '看板'], ['week', '周班表'], ['draft', '每日班表'], ['roster', '名单'], ['records', '记录'], ['settings', '设置']];
let me = null;
let tab = 'board';
try { tab = localStorage.getItem('rotation.tab') || 'board'; } catch (_) { /* 无痕模式不保存 */ }
const requestedTab = new URLSearchParams(location.search).get('tab');
if (TABS.some(([id]) => id === requestedTab)) tab = requestedTab;
if (!TABS.some(([id]) => id === tab)) tab = 'board';
const view = { rosterDate: null, roster: null, config: null, accounts: null };

const isManager = () => !!me?.capabilities?.can_operate && !personalRotation;

// 正在输入时不重绘，避免吞掉输入内容。
function editing() {
  const el = document.activeElement;
  return el && $app.contains(el) && /^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName);
}

// ---------------------------------------------------------------- 顶栏

function renderWho() {
  const who = document.getElementById('rtWho');
  who.textContent = `${me.name}（${me.employee_no}）· ${me.kind_label} · ${me.attraction_name}`;
}

// The standalone local simulator supplies its own controls on the formal board.
function renderClockBar() {}

function visibleRotationTab(id) {
  if (me.capabilities.admin_tabs) return id==='board'||me.capabilities.admin_tabs.includes(id);
  return me.capabilities.can_manage||id==='board'||id==='week'&&me.capabilities.can_maintain_week;
}

function renderTabs() {
  if (typeof syncRotationContacts === 'function') {
    syncRotationContacts(tab === 'board' && !personalRotation && me.capabilities.rotation_contacts);
  }
  if (!me.capabilities.admin_tabs && !isManager() && (personalRotation||!me.capabilities.can_maintain_week)) { $tabs.hidden = true; return; }
  $tabs.hidden = false;
  $tabs.innerHTML = TABS.filter(([id])=>visibleRotationTab(id)).map(([id, label]) => `<button type="button" class="${id === tab ? 'active' : ''}" data-tab="${id}" ${id === tab ? 'aria-current="page"' : ''}>${label}</button>`).join('');
  $tabs.querySelectorAll('[data-tab]').forEach(button => {
    button.onclick = () => {
      if(tab==='week'&&button.dataset.tab!=='week'&&!weeklyLeave())return;
      tab = button.dataset.tab;
      try { localStorage.setItem('rotation.tab', tab); } catch (_) { /* 忽略 */ }
      renderTabs();
      openTab();
    };
  });
}

function openTab() {
  if(!RT.data)return;
  if(tab==='week')void weeklyOpen();
  if(tab==='draft')void loadDaily(daily.date||RT.data.clock.date,daily.time);
  if(tab!=='records'){
    if(typeof leaveRotationRecords==='function')leaveRotationRecords();
    if(typeof rotationAnalytics!=='undefined')rotationAnalytics.layout(false);
  }
  if (tab === 'roster' && !view.roster) loadRoster(view.rosterDate || RT.data.clock.date);
  if (tab === 'settings' && !$app.querySelector('#settingsForm')) {
    view.config = null;
    void loadSettings();
  }
  RT.render();
  if (tab === 'roster') void loadRosterUploadHistory();
}

// ---------------------------------------------------------------- 看板

function boardView() {
  if(RT.data.requires_current_rules&&me.capabilities?.can_manage)return '<section class="panel rt-empty"><h2>尚未启用轮岗</h2><p class="rt-warn">旧版预排仅供查看。请在「每日班表」重新生成并核对后启用。</p></section>';
  const d = RT.data.day;
  if (!d) {
    if(RT.data.roster_changed&&me.capabilities.can_manage)return `<section class="panel rt-empty"><h2>${esc(RT.data.clock.date)} 尚未启用轮岗</h2><p class="rt-warn">班表已更新，旧预排已过期。请在「每日班表」重新生成预排，核对后手动启用。</p></section>`;
    return `<section class="panel rt-empty"><h2>${esc(RT.data.clock.date)} 尚未启用轮岗</h2><p>${me.capabilities.can_manage?'请在「名单」上传正式班表，并在「每日班表」核对预排。':'请等待主管发布当日班表。'}</p></section>`;
  }
  if(d.readOnly)return `<section class="panel rt-empty"><h2>${esc(d.date)} 旧版轮岗</h2><p class="rt-warn">当天记录仅供查看。${me.capabilities.can_manage?'可在「每日班表」回放当日状态。':''}</p></section>${workflowBoardContent(d,nowMin(),false,{readOnly:true})}`;
  if (d.status === 'ended') return `<section class="panel rt-empty"><h2>${esc(d.date)} 的轮岗已结束</h2><p>${me.capabilities.can_records?'可在「记录」查看当天的操作日志和个人轮岗记录。':'当天轮岗安排已结束。'}</p></section>${boardDayNotes(d.date)}`;
  return workflowBoardView(nowMin(),isManager(),me.capabilities.admin_tabs?isManager():me.capabilities.can_manage);
}

// ---------------------------------------------------------------- 初始化（草稿）

function initialDraftView(data) {
  const draft=data.draft;
  if(!draft)return `<section class="panel"><h2>${esc(data.date)} · 生成预排</h2><button type="button" class="primary" data-d="generate">生成草稿</button></section>`;
  return `<section class="panel"><h2>${esc(draft.date)} · 预排看板</h2>
    <p class="field-hint">${data.date===data.today?'请核对预排，确认发布后开始轮岗。':'未来日期只保存预排，不提前开始计时。'}</p>
    ${dailyBoard(data,true)}
    <details class="rt-daily-settings"><summary>预排设置 · 岗位人员、闭园时间、任务与角色</summary>
      ${!data.roster_changed?'<div class="rt-row"><button type="button" class="secondary" data-d="generate">重新生成草稿</button><button type="button" class="ghost" data-d="discard">放弃草稿</button></div>':''}
    </details>
    ${data.can_publish&&!data.roster_changed?'<button type="button" class="primary" data-d="publish">发布并开始轮岗</button>':''}
  </section>`;
}

// A 520px role list shows at most ten rows. Include a small scroll buffer.
const dailyRoleBatchSize=12;
function draftSettings(data, deferredLines=null, pendingRoles=null) {
  const draft=data.draft;
  const plan=draft.plan,persons=Object.values(draft.persons).sort((a,b)=>a.start-b.start||a.name.localeCompare(b.name,'zh')),rot=persons.filter(p=>p.role==='rotation');
  const held=new Set(draft.lines.flatMap(l=>l.posts.map(p=>p.draftHold?.pid).filter(Boolean)));
  const option=(selected,list)=>'<option value="">（空）</option>'+list.map(p=>`<option value="${esc(p.pid)}" ${p.pid===selected?'selected':''}>${esc(p.name)} · ${esc(p.pid)} · ${hm(p.start)}-${hm(p.end)}</option>`).join('');
  const placements=draft.lines.filter(l=>!l.standby).map(l=>{
    const fields=(current=plan)=>l.posts.map((x,i)=>{
      const key=`${l.id}#${i}`,kind=x.seven||current.seven[key]?'seven':'crew';
      const available=rot.filter(p=>!held.has(p.pid)||x.draftHold?.pid===p.pid);
      return `<label>${esc(x.name)}${x.seven?'（7点岗位）':''}<select data-draft="${kind}" data-key="${esc(key)}" ${x.draftHold||x.draftClosed?'disabled':''}>${option(current.seven[key]||current.crew[key],available)}</select></label>`;
    }).join('');
    deferredLines?.set(String(l.id),fields);
    return `<details data-draft-line="${esc(l.id)}"><summary>${esc(l.id)}线 · 选择预排人员</summary>${deferredLines?'':fields()}</details>`;
  }).join('');
  const early=rot.filter(p=>draft.ruleVersion===2
    ?p.start===435&&!p.initialPool&&!p.plannedOther&&!p.manualPaused
    :p.start>=420&&p.start<=435);
  const lates=rot.filter(p=>p.start>=720);
  const earlyKeys=Object.keys(plan.seven).sort((a,b)=>{const order=key=>{const [lid,i]=key.split('#');return draft.lines.find(l=>l.id===lid)?.posts[Number(i)]?.seven||9;};return order(a)-order(b);});
  const recommendations=data.push7_recommendations??earlyKeys.map((key,i)=>{
    const target=plan.seven[key];
    return {target,candidate:plan.push7Targets?plan.push7.find(pid=>plan.push7Targets[pid]===target):plan.push7[i]};
  });
  const push7Selects=recommendations.map(({target,candidate})=>`<label>${draft.ruleVersion===2?'早班候选 · ':'接替 '}${esc(draft.persons[target]?.name||target)}<select data-list="push7" data-target="${esc(target)}">${option(candidate,early)}</select></label>`).join(' ');
  const roleSelect=p=>`<select data-role="${esc(p.pid)}" ${held.has(p.pid)?'disabled':''}>${[['rotation','轮岗'],['op','OP'],['excluded','不轮岗']].map(([v,t])=>`<option value="${v}" ${p.role===v?'selected':''}>${t}</option>`).join('')}</select>`;
  const rows=persons.map(p=>`<tr><td>${esc(p.name)}</td><td>${esc(p.pid)}</td><td>${hm(p.start)}–${hm(p.end)}</td><td>${esc([p.note,p.label,p.mark].filter(Boolean).join('；'))}</td><td>${roleSelect(p)}</td></tr>`);
  if(pendingRoles)pendingRoles.push(...rows.splice(dailyRoleBatchSize));
  return `${draft.draftAlerts.map(a=>`<div class="rt-warn">${esc(a)}</div>`).join('')}
      <div class="rt-row"><label class="rt-daily-field">营业闭园时间<input type="time" id="draftClose" value="${esc(draft.closeAt||'')}"></label></div>
      ${placements}
      <h3>推7点和送失物</h3><p class="field-hint">7点岗位按所选人员实际班次生效。${draft.ruleVersion===2?'推7点优先推荐符合条件的 07:15–13:45 短班，同组内按历史完成次数从少到多推荐。确认时按实际站位顺推。':'推7点仅针对实际07:00班次人员，保留本周次数推荐。'}</p>
      <div class="rt-row"><span>推7点</span>${push7Selects||'今天没有预排的07:00人员'}</div>
      <div class="rt-row"><span>送失物</span>${Array.from({length:Math.max(2,plan.lost.length)},(_,i)=>`<select data-list="lost">${option(plan.lost[i],lates)}</select>`).join(' ')}</div>
      <h3>人员角色</h3><p class="field-hint">OP及不轮岗设置仅影响轮岗安排。</p>
      <div class="rt-scroll tall"><table class="rt-table"><thead><tr><th>姓名</th><th>工号</th><th>班次</th><th>备注</th><th>角色</th></tr></thead><tbody data-draft-roles>${rows.join('')}</tbody></table></div>`;
}

const linkedDate=new URLSearchParams(location.search).get('date')||'';
const daily={month:'',date:requestedTab==='draft'&&/^\d{4}-\d{2}-\d{2}$/.test(linkedDate)?linkedDate:'',calendar:null,calendarUnavailable:false,data:null,time:'',loading:false,error:'',request:0,busy:false};
function lockDailyControl(el){
  daily.pendingControls.push([el,el.disabled,el.draggable]);
  el.disabled=true;el.draggable=false;
}
function dailyPendingUI(){
  if(tab!=='draft')return;
  const position={x:window.scrollX,y:window.scrollY,parents:[]};
  for(let el=$app.parentElement;el;el=el.parentElement)position.parents.push([el,el.scrollLeft,el.scrollTop]);
  const pending=daily.busy||daily.loading||!!daily.error;
  $app.setAttribute('aria-busy',String(daily.busy||daily.loading));
  const status=$app.querySelector('[data-daily-status]');
  const selection=$app.querySelector('[data-daily-selection]');
  if(status){status.hidden=!!selection||!daily.busy&&!daily.loading;status.textContent=daily.busy?'正在保存调整…':daily.loading?'正在读取班表…':'';}
  if(selection){selection.textContent=daily.error?daily.error+'，请刷新班表后重试。':daily.busy?'正在保存调整…':daily.loading?'正在读取班表…':'';selection.title=selection.textContent;selection.setAttribute('role',daily.error?'alert':'status');}
  const error=$app.querySelector('[data-daily-error]');
  if(error){error.hidden=!!selection||!daily.error;error.textContent=daily.error?daily.error+'，请刷新班表后重试。':'';}
  const calendarWarning=$app.querySelector('[data-daily-calendar-warning]');
  if(calendarWarning)calendarWarning.hidden=!daily.calendarUnavailable;
  for(const [el,disabled,draggable] of daily.pendingControls||[]){el.disabled=disabled;el.draggable=draggable&&!forecastPhoneBoard();}
  daily.pendingControls=[];
  if(pending)$app.querySelectorAll('[data-op-pid],[data-daily-person],[data-daily-pid],[data-daily-post],[data-daily-rename],[data-draft],[data-list],[data-role],[data-d],#draftClose').forEach(lockDailyControl);
  $app.getBoundingClientRect(); // Flush layout before restoring browser scroll anchoring.
  for(const [el,x,y] of position.parents){el.scrollLeft=x;el.scrollTop=y;}
  window.scrollTo({left:position.x,top:position.y,behavior:'instant'});
}
function acceptDaily(data,liveVersion,liveEpoch){
  const status=data.prestart_live?'live':data.draft?'draft':data.day?.status||null;
  if(daily.calendar)daily.calendar={...daily.calendar,days:daily.calendar.days.map(d=>d.date===data.date?{...d,status}:d)};
  // Bind the plan to its read version: a save's SSE may arrive after this GET.
  daily.data=data;daily.liveVersion=data.version??liveVersion;daily.liveEpoch=data.syncEpoch??liveEpoch;
}
function futurePlanContent({clock,version,syncEpoch,...plan}){
  // Keep the date, revision, roster, edit permissions and recommendations.
  return JSON.stringify(plan);
}
function canSyncFuturePlan(){
  return tab==='draft'&&!daily.time&&!daily.loading&&!daily.busy&&!daily.error&&
    !RT.modalOpen&&!RT.dragging&&!RT.pressing&&!RT.editingPost&&!editing();
}
async function syncFuturePlan(){
  const {date,request}=daily;
  const {version,syncEpoch}=RT.data;
  if(daily.checking===request||daily.retryAt>Date.now())return;
  daily.checking=request;
  try{
    const data=await rtApi('/api/rotation-board/daily/'+date);
    // A foreground read, save, drag or dialog may have started during the GET.
    // Leave the old version in place so the next idle tick retries the check.
    if(request!==daily.request||date!==daily.date||!canSyncFuturePlan()||
       (data.syncEpoch??syncEpoch)!==RT.data.syncEpoch||
       Number(data.version)<Number(RT.data.draftVersion))return;
    daily.retryAt=0;
    if(futurePlanContent(data)===futurePlanContent(daily.data)){
      daily.liveVersion=data.version??version;daily.liveEpoch=data.syncEpoch??syncEpoch;
      return;
    }
    acceptDaily(data,version,syncEpoch);
    RT.render(false,true);
  }catch(error){
    if(request!==daily.request||tab!=='draft')return;
    if(!daily.retryAt)toast('班表同步失败，将自动重试。'+error.message,true);
    daily.retryAt=Date.now()+5000;
  }finally{
    if(daily.checking===request)daily.checking=null;
  }
}
async function loadDaily(date=daily.date||RT.data.clock.date,time=daily.time,prepare=true,{refreshMonth=true}={}){
  const month=date.slice(0,7);
  const retained=daily.data?.date===date;
  const cachedCalendar=daily.calendar?.month===month?daily.calendar:null;
  const readCalendar=refreshMonth||!cachedCalendar;
  const {version:liveVersion,syncEpoch:liveEpoch}=RT.data;
  const generation=++daily.request;
  if(!retained)dailyFolded.clear();
  if(daily.month!==month)daily.calendarUnavailable=false;
  Object.assign(daily,{date,month,time,calendar:cachedCalendar,loading:true,error:'',retryAt:0});
  if(retained)dailyPendingUI();else RT.render(false,true);
  try{
    const [calendarResult,dayResult]=await Promise.allSettled([
      readCalendar?rtApi('/api/rotation-board/daily?month='+encodeURIComponent(month)):cachedCalendar,
      rtApi('/api/rotation-board/daily/'+date+(time?'?at='+encodeURIComponent(time):'')),
    ]);
    if(generation!==daily.request)return;
    if(readCalendar){
      daily.calendarUnavailable=calendarResult.status==='rejected';
      if(!daily.calendarUnavailable)daily.calendar=calendarResult.value;
    }
    if(dayResult.status==='rejected')throw dayResult.reason;
    let data=dayResult.value;
    if(prepare&&data.date>data.today&&data.can_generate&&data.revision===0){try{await rtPost('/api/rotation-board/daily/'+date,{action:'draft_generate',revision:0});}catch(error){const latest=await rtApi('/api/rotation-board/daily/'+date);if(!latest.revision)throw error;}data=await rtApi('/api/rotation-board/daily/'+date);}
    if(generation!==daily.request)return;
    acceptDaily(data,liveVersion,liveEpoch);
  }catch(error){if(generation===daily.request){daily.error=error.message;if(!retained)daily.data=null;}}
  finally{if(generation===daily.request){daily.loading=false;if(tab==='draft'&&RT.data){if(retained&&daily.error)dailyPendingUI();else RT.render(false,true);}}}
}

const openingChoices=['OP1','OP2','OP3','OP4','OP5','OP6','OP7','TR',''];
function openingBadge(duty){
  return `<span class="rt-opening-badge" data-duty="${esc(duty)}">${esc(duty||'未标记')}</span>`;
}
function openingEditor(data,pid,send){
  const list=data.opening_duties||[],person=list.find(x=>x.pid===pid);
  if(!person?.editable){toast('早班安排已变化，请刷新',true);return;}
  const options=openingChoices.map(duty=>{
    const owner=duty&&list.find(x=>x.duty===duty&&x.pid!==pid);
    return `<option value="${duty}" ${duty===person.duty?'selected':''} ${(owner&&!owner.editable)||(duty==='TR'&&(list.length!==8||(!owner&&person.duty!=='TR'&&!data.op_tr_candidates?.some(x=>x.pid===pid))))?'disabled':''}>${duty||'取消标记'}${owner?' · 与'+esc(owner.name)+'互换':''}</option>`;
  }).join('');
  formBox(esc(person.name)+' · 调整 OP / TR',`<label>早班标记<select name="duty">${options}</select></label><p class="field-hint">只调整当天安排。TR 到班后自动出圈，取消 TR 会解除对应的出圈安排。</p>`,v=>send({action:'opening_op',pid,duty:v.duty}),{okText:'保存标记'});
}
function openingList(data){
  const list=data.opening_duties;
  if(!list?.length)return '';
  return `<section class="panel rt-opening-list"><strong>当日早班</strong>${data.op_tr_warning?`<span class="rt-warn" role="alert">${esc(data.op_tr_warning)}</span>`:''}${list.map(p=>`<button type="button" class="secondary" data-op-pid="${esc(p.pid)}" ${p.editable?'':'disabled'}>${esc(p.name)} ${openingBadge(p.duty)}</button>`).join('')}</section>`;
}
async function boardOpeningEditor(day,pid){
  const path='/api/rotation-board/daily/'+day.date;
  try{
    const data=await rtApi(path);
    if(RT.data.day?.date!==day.date||tab!=='board')return;
    openingEditor(data,pid,async body=>{
      try{
        await rtPost(path,{...body,revision:data.revision,plan_revision:data.plan_revision});
        toast('当日标记已保存');
        await RT.load();
      }catch(error){toast(error.message,true);return false;}
    });
  }catch(error){toast(error.message,true);}
}
function dailyBoard(data,editable=false){
  if(!data.day)return '';
  return `<div class="rt-workflow-board">${editable?rotationEndLabel(data.day):''}${workflowBoardContent(data.day,0,false,{daily:true,editable,frozen:data.frozen,draft:editable?data.draft:null})}</div>`;
}
function dailyRosterName(p,data){
  const item=data.opening_duties?.find(x=>x.pid===p.employee_no);
  if(!item)return rosterPersonName(p)+(p.weekly?.opDuty&&!data.revision?openingBadge(p.weekly.opDuty):'');
  return `<button type="button" class="ghost" data-op-pid="${esc(item.pid)}" ${item.editable?'':'disabled'}>${rosterPersonName(p)} ${openingBadge(item.duty)}</button>`;
}
function rosterPersonName(person){
  return esc(person.name)+(person.name_remark?`<small class="rt-roster-name-remark">${esc(person.name_remark)}</small>`:'');
}
function dailyHistory(data){
  if(data.opening_source==='weekly_sync'){
    const duties=new Map((data.opening_duties||[]).map(p=>[p.pid,p.duty]));
    const current={...data,day:{...data.day,persons:data.day.persons.map(p=>duties.has(p.pid)?{...p,opDuty:duties.get(p.pid)}:p)}};
    return `<section class="panel"><h2>${esc(data.date)} · 当日有效班表</h2><p>周班表同步于 ${hm(data.as_of)}</p>${dailyBoard(current)}<details><summary>查看首班开始时的安排</summary>${dailyBoard({...data,day:data.opening_day})}</details></section>`;
  }
  const note=data.opening_source==='late_publish'?`首班之后才启用轮岗，展示 ${hm(data.as_of)} 启用时固定的开班安排。`:data.opening_source==='unstarted_draft'?'此日期保留了未启用的预排，仅供回顾。':data.opening_source==='opening'?`首班 ${hm(data.as_of)} 开始时已固定，后续看板调整不改变本班表。`:data.opening_source==='initial_draft'?'此日期没有首班固定快照，展示当时保存的初始预排。':data.opening_source==='earliest_record'?'此日期没有首班固定快照，展示最早保存记录，仅供回顾。':'此日期没有开班快照，仅保留末次状态供回顾。';
  return `<section class="panel"><h2>${esc(data.date)} · 开班安排回顾</h2><p class="field-hint">只读 · ${esc(note)} 实际轮岗变化请到记录查看。</p>${dailyBoard(data)}${data.can_publish?'<button type="button" class="primary" data-d="publish">发布并开始轮岗</button>':''}</section>`;
}
function draftView(){
  const data=daily.data,calendar=daily.calendar;
  const selected=daily.date||RT.data.clock.date;
  const choices=calendar?.days?.length?calendar.days:[{date:selected}];
  const chooseTR=data?.date===selected&&data.op_tr_candidates?.length?'<button type="button" data-op-tr>指定早班 TR</button>':'';
  const controls=`<section class="panel rt-daily"><header><h2>每日班表</h2></header><div class="rt-row"><label>日期<select data-daily-date><option value="prev">上一月</option>${choices.map(x=>`<option value="${esc(x.date)}" ${x.date===selected?'selected':''}>${esc(x.date)} 周${'日一二三四五六'[new Date(x.date+'T12:00:00').getDay()]}</option>`).join('')}<option value="next">下一月</option></select></label><button type="button" class="secondary" data-daily-reload>刷新班表</button>${chooseTR}</div>
    <p role="alert" class="rt-warn" data-daily-calendar-warning ${daily.calendarUnavailable?'':'hidden'}>本月日历暂未同步，请刷新班表重试。</p>
    <p role="status" data-daily-status ${daily.loading||daily.busy?'':'hidden'}>${daily.busy?'正在保存调整…':daily.loading?'正在读取班表…':''}</p><p role="alert" class="rt-warn" data-daily-error ${daily.error?'':'hidden'}>${daily.error?esc(daily.error)+'，请刷新班表后重试。':''}</p></section>`;
  if(!data||data.date!==daily.date)return controls;
  const roster=openingList(data)+weeklyDailyNotes(data.roster.people)+`<section class="panel"><details><summary>上传班表 · ${data.roster.people.length}人${data.roster.file_name?' · '+esc(data.roster.file_name):''}</summary><div class="rt-scroll"><table class="rt-table"><thead><tr><th>姓名</th><th>工号</th><th>班次原文</th></tr></thead><tbody>${data.roster.people.map(p=>`<tr><td>${dailyRosterName(p,data)}</td><td>${esc(p.employee_no)}</td><td>${esc(p.cell)}</td></tr>`).join('')}</tbody></table></div></details></section>`;
  if(data.requires_current_rules&&data.can_generate){
    return controls+roster+'<section class="panel"><p class="rt-warn">旧版预排仅供查看。请重新生成并核对后启用。</p><button type="button" class="primary" data-d="generate">按当前规则重新生成预排</button></section>'+dailyHistory(data);
  }
  if(data.prestart_live){
    const live=RT.data.day;
    const day=daily.loading&&live?.date===data.date&&live.prestartPlanRevision?live:data.day;
    return controls+roster+`<section class="panel rt-workflow-board"><div class="rt-workflow-heading">
      <h2>${esc(data.date)} · 开班前看板</h2><button type="button" class="secondary" data-daily-open-board>前往看板调整</button></div>
      ${rotationEndLabel(day)}${workflowBoardContent(day,day===live?nowMin():data.clock.minute,false,{viewOnly:true})}</section>`;
  }
  if(data.can_edit){
    return controls+roster+`<section class="panel"><h3>调整当日预排</h3>${data.date>data.today&&!data.roster_changed?'<button type="button" data-daily-batch>批量调整岗位</button>':''}${data.roster_changed?'<p class="rt-warn" role="alert">班表已更新，旧预排已过期。请按新班表重新生成并核对。</p><button type="button" class="primary" data-d="generate">按新班表重新生成预排</button>':''}<p class="field-hint" data-daily-hint></p><span role="status" data-daily-selection class="rt-daily-selection"></span></section>`+initialDraftView(data);
  }
  if(data.day||data.times.length||data.legacy_history){
    return controls+roster+dailyHistory(data);
  }
  if(data.can_generate)return controls+roster+`<section class="panel"><h3>这一天已有班表</h3><p class="field-hint">生成预排后即可调整岗位和人员，不会提前计时。</p><button type="button" class="primary" data-d="generate">生成这一天的预排</button></section>`;
  return controls+roster+'<section class="panel rt-empty"><h3>暂无可查看的轮岗</h3><p class="field-hint">没有历史快照时不会根据现在的规则补造过去记录；新日期请先上传班表。</p></section>';
}
async function dailySend(body,onSaved){
  if(daily.busy||daily.loading||daily.error||!daily.data)return;
  daily.busy=true;dailyPendingUI();
  const date=daily.date,revision=daily.data.revision,planRevision=daily.data.plan_revision,request=daily.request;
  const owner=document.querySelector('#rtModal .rt-overlay');
  let saved=false;
  const swapping=['draft_swap_people','draft_swap_posts'].includes(body.action);
  try{
    await rtPost('/api/rotation-board/daily/'+date,{...body,revision,plan_revision:planRevision});
    saved=true;toast('每日班表已保存');
    onSaved?.();
    if(daily.request===request&&daily.date===date)await loadDaily(date,'',body.action!=='draft_discard',{refreshMonth:!swapping});
    // Swaps do not change the month calendar or require a foreground live-board
    // reload. Existing SSE/polling continues to synchronize the live board.
    if(!swapping)await RT.load();
  }catch(error){
    if(saved){toast('预排已保存，刷新失败：'+error.message,true);return;}
    if(daily.request!==request||daily.date!==date)return;
    return rotationSaveError(error,()=>loadDaily(date,daily.time,false,{refreshMonth:false}),owner);
  }finally{daily.busy=false;dailyPendingUI();}
}

function dailyIdentity(person){
  return person?person.name+' · '+person.pid:'';
}
function dailyLabel(key,mode,draft=daily.data?.draft){
  if(key.startsWith('person:'))return dailyIdentity(draft?.persons[key.slice(7)])||'待安排人员';
  const [line,index]=key.split('#'),post=draft?.lines.find(l=>l.id===line)?.posts[Number(index)];
  const pid=draft?.plan.seven[key]||draft?.plan.crew[key];
  return `${line}线 · ${post?.name||key}${mode==='people'?' · '+(dailyIdentity(draft?.persons[pid])||'空岗'):''}`;
}
function dailySchedulePost(raw){
  if(raw.closedAuto)return {...raw,openAt:null,closeAt:null};
  return raw.openExpired?{...raw,openAt:null}:raw;
}
function dailyLineMenu(lid){
  if(!dailyEditable())return;
  const data=daily.data,line=data.draft.lines.find(l=>l.id===lid);
  if(!line)return;
  const send=dailyMenuSend(),shown=data.day.lines.find(l=>l.id===lid).posts;
  const rows=shown.map((post,i)=>({key:lid+'#'+i,i,post,raw:dailySchedulePost(line.posts[i])}));
  const choices={
    open:rows.filter(r=>!r.raw.draftHold&&!r.post.open),
    close:rows.filter(r=>!r.raw.draftHold&&(r.post.open||r.raw.openAt||line.standby&&!r.raw.draftClosed)),
    delete:rows.filter(r=>RT.data.structuralPosts&&r.post.canDeletePost),
    transfer:rows.filter(r=>!r.raw.draftHold&&line.posts.length>1&&data.draft.lines.some(l=>l!==line))
  };
  if(RT.data.structuralPosts)choices.open.push({key:'create',post:{name:'新建岗位'},raw:{}});
  const labels={open:'加岗',close:'撤岗',delete:'删除空岗',transfer:'跨线移岗'};
  const buttons=Object.keys(labels).filter(k=>choices[k].length).map(k=>
    `<button type="button" class="secondary" data-line-action="${k}">${labels[k]}</button>`).join('');
  openModal(`<h3>${esc(lid)} · 线路操作</h3><p>${esc(data.date)} 预排</p><div class="rt-actions">${buttons}
    ${line.standby?'<button class="secondary" data-line-enable>启用线路</button>':'<button class="danger" data-line-disable>停用线路</button>'}<button class="ghost" data-close>关闭</button></div>`,host=>{
    host.querySelector('[data-line-enable],[data-line-disable]').onclick=()=>{
      if(data!==daily.data||daily.date!==data.date){closeModal();toast('班表已变化，请重新打开线路设置',true);return;}
      dailyToggleLine(lid);
    };
    host.querySelectorAll('[data-line-action]').forEach(button=>button.onclick=()=>{
      const action=button.dataset.lineAction;
      if(action==='transfer')return forecastTransferForm(lid,{data,send});
      if(action==='open'||action==='close')return dailySchedule(line,choices[action],action,send);
      rotationDeletePostPicker(choices.delete,({key},form)=>draftPostMenu(key,data,send,dailyToggleLine,'delete',form));
    });
  });
}
function dailySchedule(line,rows,action,send,fixed=false){
  const opening=action==='open',create=rows.some(row=>row.key==='create');
  const select=fixed?'':`<label>岗位<select name="post">${rows.map(r=>`<option value="${esc(r.key)}">${esc(r.post.name)}${r.raw.openAt?' · '+esc(r.raw.openAt)+' 加岗':''}</option>`).join('')}</select></label>`;
  const selected=form=>fixed?rows[0]:rows.find(row=>row.key===form.elements.post.value);
  const scheduleClose=fixed&&!opening&&!!rows[0].raw.openAt&&!rows[0].post.open;
  const title=scheduleClose?'设置撤岗时间':fixed&&create?'预排新建岗位':opening?'预排加岗':'预排撤岗';
  const okText=opening?'保存加岗预排':'保存撤岗预排';
  const cancelling=row=>!opening&&!!row.raw.openAt&&!row.post.open&&!fixed;
  formBox(title,select+(create?`<div data-create-fields>${newPostFields(line)}</div>`:'')+
    `<div data-schedule-fields>${rotationScheduleFields(0,scheduleClose?'撤岗时间（须晚于加岗时间）':opening?'加岗时间（留空则开班即开放）':'撤岗时间（留空则开班时关闭此岗）')}</div>
    <p class="field-hint" data-schedule-note></p>`,(v,form)=>{
      if(scheduleClose&&!v.time){toast('请选择撤岗时间',true);return false;}
      const row=selected(form),fields={time:v.time,day_offset:Number(v.day_offset)};
      if(row.key==='create')return send({action:'draft_post_create',line:line.id,i:Number(v.position),name:v.name,...fields});
      return send({action:'draft_post',post:row.key,change:action,...(cancelling(row)?{time:'',cancel_opening:true}:fields)});
    },{okText,warn:!opening,onOpen:host=>{
      const form=host.querySelector('form'),fields=form.querySelector('[data-schedule-fields]'),extra=form.querySelector('[data-create-fields]');
      const update=()=>{
        const row=selected(form),cancel=cancelling(row);
        if(extra){
          extra.hidden=row.key!=='create';
          for(const input of extra.querySelectorAll('input,select'))input.disabled=extra.hidden;
          form.elements.name.required=!extra.hidden;
        }
        fields.hidden=cancel;
        form.elements.time.disabled=cancel;
        form.elements.time.required=scheduleClose;
        form.querySelector('[type=submit]').textContent=cancel?'取消待加岗':okText;
        rotationScheduleValue(form,opening?row.raw.openAt:row.raw.closeAt);
        form.querySelector('[data-schedule-note]').textContent=cancel?rotationCancelAddNotice(row.post,row.raw.openAt):
          opening?(line.standby?'留空将启用该线。定时加岗到点时线路仍停用，这次计划失效。':'已有的撤岗时间将保留。'):
          scheduleClose?'保留原加岗计划，到点直接下线。':'留空会将预排人员移回待安排区。定时撤岗到点直接下线。';
      };
      if(!fixed)form.elements.post.onchange=update;
      update();
    }});
}
function dailyCreatePost(line,send){
  dailySchedule(line,[{key:'create',raw:{}}],'open',send,true);
}
function dailyEditable(){
  return tab==='draft'&&!daily.busy&&!daily.loading&&!daily.error&&daily.data?.can_edit&&!daily.data.prestart_live&&daily.data.date===daily.date;
}
function dailyToggleLine(lid){
  if(daily.busy||daily.loading||daily.error||!daily.data?.can_edit)return;
  if(!me?.capabilities?.can_manage)return;
  const line=daily.data.draft?.lines.find(l=>l.id===lid);if(!line)return;
  const active=!line.standby,date=daily.date,{revision,plan_revision}=daily.data;
  confirmBox(`${active?'停用':'启用'} ${esc(lid)}线预排`,
    `只保存 ${esc(date)} 的线路预排，不提前开始计时。${active?'该线路预排人员将返回待安排区，其他线路保持原安排。':'启用后可继续安排人员，按岗位配置及实际班次生效。'}`,
    active?'停用线路':'启用线路',()=>{
      if(daily.date!==date||daily.data?.revision!==revision||daily.data?.plan_revision!==plan_revision){toast('班表已变化，请重新打开线路设置',true);return;}
      return dailySend({action:'draft_line',line:lid,active:!active});
    },{warn:active});
}
function dailyMenuSend(){
  const date=daily.date,{revision,plan_revision}=daily.data;
  return (body,onSaved)=>{
    if(daily.date!==date||daily.data?.revision!==revision||daily.data?.plan_revision!==plan_revision||!daily.data.can_edit){
      toast('班表已变化，请重新打开预排操作',true);
      return;
    }
    return dailySend(body,onSaved);
  };
}
function dailyPostMenu(key){
  if(daily.busy||daily.loading||daily.error||!daily.data?.can_edit)return;
  draftPostMenu(key,daily.data,dailyMenuSend(),dailyToggleLine);
}
function draftPostMenu(key,data,send,openLine,action,returnToForm){
  const [lid,index]=key.split('#'),draft=data.draft;
  const line=draft.lines.find(item=>item.id===lid),raw=line?.posts[Number(index)];
  if(!raw)return;
  const post=dailySchedulePost(raw);
  const pid=draft.plan.seven[key]||draft.plan.crew[key],person=draft.persons[pid];
  const projected=data.day.lines.find(item=>item.id===lid)?.posts[Number(index)];
  const open=projected?.open;
  const hold=post.draftHold;
  const rename=()=>formBox('修改岗位名称',`<label>岗位名称<input name="name" required maxlength="40" value="${esc(post.name)}"></label>`,
    v=>{if(!v.name.trim()){toast('请输入岗位名称',true);return false;}return send({action:'draft_rename_post',post:key,expected_name:post.name,name:v.name.trim()});},{okText:'保存'});
  const change=(value,fields={})=>send({action:'draft_post',post:key,change:value,...fields});
  const operations={
    cancel:()=>confirmBox('取消待加岗',`${esc(lid)} · ${esc(post.name)}，取消 ${esc(post.openAt)} 加岗和关联的撤岗时间。${person?esc(dailyIdentity(person))+' 将移回待安排区。':''}`,
      '确认取消',()=>change('close',{time:'',cancel_opening:true}),{warn:true,lockWhileSubmitting:true}),
    open:()=>dailySchedule(line,[{key,raw:post,post:projected}],'open',send,true),
    close:()=>dailySchedule(line,[{key,raw:post,post:projected}],'close',send,true),
    delete:()=>rotationConfirmDeletePost(data.date,lid,Number(index),projected||post,()=>send({action:'draft_post_delete',post:key}),returnToForm)
  };
  if(action)return operations[action]();
  openModal(`<h3>${esc(lid)} · ${esc(post.name)}</h3><p>${esc(person?.name||(open?'空岗':'未开放'))} · ${esc(data.date)} 预排</p>${hold?`<p class="field-hint">上岗后定岗 · ${esc(hold.reason)}</p>`:''}<div class="rt-actions">
    ${rotationPostButtons({daily:true,post:projected||post,person,pending:!open&&post.openAt,hold,
      canHold:hold||person&&rotationPlanPerson(person,{...post,open},true).hold,
      swap:!line.standby&&openLine===dailyToggleLine,structural:RT.data.structuralPosts})}<button type="button" class="ghost" data-close>关闭</button></div>`,host=>{
    host.querySelector('[data-daily-hold]')?.addEventListener('click',()=>dailyHold(key,hold,send));
    host.querySelector('[data-daily-open]')?.addEventListener('click',operations.open);
    host.querySelector('[data-daily-name]').onclick=rename;
    host.querySelector('[data-swap-post]')?.addEventListener('click',()=>dailyPickTarget(key,'posts',data,send));
    host.querySelector('[data-cancel-add]')?.addEventListener('click',operations.cancel);
    host.querySelector('[data-daily-create-post]')?.addEventListener('click',()=>dailyCreatePost(line,send));
    host.querySelector('[data-daily-delete-post]')?.addEventListener('click',operations.delete);
    host.querySelector('[data-daily-close]')?.addEventListener('click',operations.close);
    host.querySelector('[data-daily-cancel-close]')?.addEventListener('click',()=>rotationConfirmCancelClose(post,()=>change('cancel_close')));
    host.querySelector('[data-daily-open-person]')?.addEventListener('click',()=>draftPersonMenu(pid,key,data,send));
  });
}
function dailyPersonMenu(pid,key){
  if(daily.busy||daily.loading||daily.error||!daily.data?.can_edit)return;
  draftPersonMenu(pid,key,daily.data,dailyMenuSend());
}
function draftPersonMenu(pid,key,data,send){
  const draft=data.draft,person=draft.persons[pid];
  if(!person)return;
  const roles=ROTATION_DAY_ROLES;
  const [lid,i]=key?.split('#')||[];
  const post=draft.lines.find(l=>l.id===lid)?.posts[i];
  const hold=post?.draftHold;
  const {hold:canHold,movable,unseat,pool}=rotationPlanPerson(person,
    post&&{...post,open:data.day.lines.find(l=>l.id===lid)?.posts[i]?.open},true);
  const outside=['away','sick'].includes(person.initialPool);
  const status={sick:'病假',away:'出圈',rest:'回圈休息',pending:'待确定休息',meal:'吃饭区'}[person.initialPool];
  openModal(`<div class="rt-person-menu"><header class="rt-person-menu-head"><div><h3 id="rt-daily-person-title">${esc(person.name)} · 人员操作</h3>
    <p>工号 ${esc(pid)} · ${hm(person.start)}–${hm(person.end)} · ${roles[person.role]} · ${esc(data.date)} 预排</p></div>
    <button class="ghost rt-person-menu-close" aria-label="关闭" data-close>×</button></header>
    <div class="rt-person-menu-status"><span class="rt-pill">${post?esc(lid+' · '+post.name):esc(status||roles[person.role])}</span>${hold?'<span class="rt-pill rt-person-menu-removable-pill">预予定岗<button type="button" class="ghost rt-person-menu-remove-status" aria-label="取消预予定岗" data-person-hold>×</button></span>':''}</div>
    <div class="rt-person-menu-actions" role="group" aria-label="预排操作">
    ${movable?'<button class="secondary" data-daily-place>安排到岗位</button><button class="secondary" data-daily-exchange>交换人员</button>':''}
    ${movable?'<button class="secondary" data-daily-move-pool>移动到人员池</button>':''}
    ${unseat?'<button class="secondary" data-daily-unseat>移回待安排区</button>':''}
    ${canHold&&!hold?'<button class="secondary" data-person-hold>设置持续定岗</button>':''}
    </div><div class="rt-person-menu-compact" role="group" aria-label="人员调整">
    ${hold?'':`${data.opening_duties?.some(x=>x.pid===pid&&x.editable)?'<button type="button" class="ghost" data-daily-op>调整 OP / TR</button>':''}
    <button type="button" class="ghost" data-daily-shift>修改当天班次</button>
    ${person.role!=='excluded'&&person.initialPool!=='sick'?'<button type="button" class="ghost" data-daily-person-sick>病假</button>':''}
    ${person.role==='excluded'?'':outside?'<button type="button" class="ghost" data-daily-person-back>回圈，休息15分钟</button>':
      '<button type="button" class="ghost" data-daily-person-away>出圈</button>'}
    <button type="button" class="ghost" data-daily-role>修改当日角色</button>`}</div></div>`,host=>{
    host.querySelector('.rt-card').setAttribute('aria-labelledby','rt-daily-person-title');
    host.querySelector('[data-person-hold]')?.addEventListener('click',()=>dailyHold(key,hold,send));
    host.querySelector('[data-daily-move-pool]')?.addEventListener('click',()=>formBox('移动到人员池',
      `<label>目标区域<select name="pool">${Object.entries(FORECAST_POOL_LABELS).filter(([k])=>k!=='away').map(([k,label])=>`<option value="${k}"${k===pool?' selected':''}>${esc(label)}</option>`).join('')}</select></label>`,
      (v,form)=>{dailyPoolMove(person,v.pool,send,form);return false;},{okText:'下一步'}));
    host.querySelector('[data-daily-place]')?.addEventListener('click',()=>dailyPickTarget(key||'person:'+pid,'people',data,send));
    host.querySelector('[data-daily-exchange]')?.addEventListener('click',()=>dailyPickTarget(key||'person:'+pid,'exchange',data,send));
    host.querySelector('[data-daily-op]')?.addEventListener('click',()=>openingEditor(data,pid,send));
    if(hold)return;
    host.querySelector('[data-daily-shift]').onclick=()=>formBox('修改当天班次',forecastShiftFields(person.start,person.end),v=>send({action:'draft_person',operation:'shift',pid,...v,start_day_offset:Number(v.start_day_offset)}));
    for(const operation of ['sick','away','back']){
      const button=host.querySelector('[data-daily-person-'+operation+']');
      if(!button)continue;
      const label=button.textContent;
      if(operation==='away'){
        button.onclick=()=>formBox('出圈',`<p>${esc(dailyIdentity(person))} · ${esc(data.date)}${key?'，当前岗位预排将清除。':''}</p>`+forecastAwayReasonField(),
          v=>send({action:'draft_person',operation,pid,reason:v.reason}),{warn:true,okText:'确认出圈'});
        continue;
      }
      button.onclick=()=>confirmBox(label,`${esc(dailyIdentity(person))} · ${esc(data.date)}，确认${esc(label)}？${key?'当前岗位预排将清除。':''}`,
        '确认'+label,()=>send({action:'draft_person',operation,pid}),{warn:operation!=='back'});
    }
    host.querySelector('[data-daily-unseat]')?.addEventListener('click',()=>dailyUnseat(key,draft,send));
    host.querySelector('[data-daily-role]').onclick=()=>rotationRoleEditor(person,send);
  });
}
function dailyHold(key,hold,send){
  const change=(change,reason)=>send({action:'draft_post',post:key,change,reason});
  if(hold)return confirmBox('取消预予定岗','取消这一天的定岗安排。','确认取消',()=>change('resume'));
  formBox('设置持续定岗','<p class="field-hint">预排人员实际到岗后生效。</p>'+forecastHoldReasonField(),
    v=>change('hold',v.reason),{okText:'保存定岗预排'});
}
function dailyPoolMove(person,pool,send,returnToForm){
  const move=values=>send({action:'draft_person',operation:'pool',pid:person.pid,pool,...values});
  const summary=rotationPoolSummary(person,pool,true);
  if(pool==='away')return formBox('确认移入人员池',summary+forecastAwayReasonField(),move,{okText:'确认移动'});
  confirmBox('确认移入人员池',summary,'确认移动',()=>move({}),{lockWhileSubmitting:true,returnToForm});
}
function dailyUnseat(key,draft,send){
  const kind=draft.plan.seven[key]?'seven':'crew',pid=draft.plan[kind][key];
  if(!pid)return;
  const [lid,i]=key.split('#');
  if(draft.lines.find(l=>l.id===lid)?.posts[i]?.draftHold){toast('请先取消预予定岗',true);return;}
  rotationConfirmUnseat(draft.persons[pid],key,kind,send);
}
function dailyPickTarget(source,mode,data,send){
  const draft=data.draft,posts=mode==='posts',exchange=mode==='exchange';
  const groups=new Map(),assigned=new Set();
  for(const line of draft.lines){
    if(line.standby)continue;
    const items=[];
    line.posts.forEach((post,i)=>{
      const key=line.id+'#'+i,pid=draft.plan.seven[key]||draft.plan.crew[key];
      if(pid)assigned.add(pid);
      if(key===source||post.draftHold||!posts&&(post.draftClosed||exchange&&!pid))return;
      items.push([key,rotationTargetLabel(post,draft.persons[pid],mode)]);
    });
    if(items.length)groups.set('线路 '+line.id,items);
  }
  const pools=new Set();
  if(exchange&&!source.startsWith('person:')){
    for(const [kind,label,people] of forecastPoolData(data.day)){
      if(kind==='exception')continue;
      const items=people.filter(p=>draft.persons[p.pid]?.role==='rotation'&&!assigned.has(p.pid)&&!p.rosterSick&&!p.rosterAway)
        .map(p=>['person:'+p.pid,dailyIdentity(p)]);
      if(items.length){groups.set(label,items);pools.add(label);}
    }
  }
  rotationTargetPicker(groups,posts?'交换岗位':exchange?'交换人员':'安排到岗位',dailyLabel(source,posts?'posts':'people',draft),exchange,
    (v,form)=>{
      const fromPool=v.target.startsWith('person:');
      dailyConfirmMove(fromPool?v.target:source,fromPool?source:v.target,posts?'posts':'people',draft,send,form);
      return false;
    },pools);
}
function dailyCanDrag(element){
  const {dailyPerson,dailyPost}=element.dataset,key=dailyPerson||dailyPost,draft=daily.data?.draft;
  if(!key||!draft)return false;
  if(key.startsWith('person:'))return draft.persons[key.slice(7)]?.role==='rotation';
  const [lid,i]=key.split('#'),line=draft.lines.find(l=>l.id===lid),post=line?.posts[i];
  return !!post&&!line.standby&&!post.draftHold&&(!dailyPerson||!post.draftClosed&&!!(draft.plan.seven[key]||draft.plan.crew[key]));
}
function dailyDragSource(element){
  if(!dailyEditable()||forecastPhoneBoard()||RT.modalOpen||!dailyCanDrag(element))return null;
  const {dailyPerson,dailyPost}=element.dataset;
  return {kind:'daily',sourcePool:element.closest('[data-daily-pool]')?.dataset.dailyPool,mode:dailyPerson?'people':'posts',key:dailyPerson||dailyPost,date:daily.date,
    revision:daily.data.revision,planRevision:daily.data.plan_revision};
}
function dailyDropSource(source,target){
  if(source?.kind!=='daily'||!['people','posts'].includes(source.mode)||typeof source.key!=='string')return;
  if(source.date!==daily.date||source.revision!==daily.data?.revision||source.planRevision!==daily.data?.plan_revision){
    toast('班表已变化，请重新拖拽',true);return;
  }
  if(!dailyEditable()||forecastPhoneBoard()||RT.modalOpen)return;
  const draft=daily.data.draft;
  if(target.startsWith('pool:')){
    if(source.mode!=='people')return;
    const pool=target.slice(5),key=source.key;
    if(pool==='unseat'){
      if(!key.startsWith('person:'))dailyUnseat(key,draft,dailyMenuSend());
      return;
    }
    const pid=key.startsWith('person:')?key.slice(7):draft.plan.seven[key]||draft.plan.crew[key];
    if(!rotationDropAllowed([],source.sourcePool,pool,true))return;
    if(pid&&draft.persons[pid])dailyPoolMove(draft.persons[pid],pool,dailyMenuSend());
    return;
  }
  dailyConfirmMove(source.key,target,source.mode,draft,dailyMenuSend());
}
function dailyConfirmMove(source,target,mode,draft,send,returnToForm){
  if(source===target)return;
  const slots=[source,target].filter(k=>!k.startsWith('person:')).map(k=>{
    const [lid,i]=k.split('#');return draft.lines.find(l=>l.id===lid)?.posts[i];
  });
  if(slots.some(p=>!p)||!rotationDropAllowed(slots))return;
  if(mode==='people'&&(slots.some(p=>p.draftClosed)||!source.startsWith('person:')&&!draft.plan.seven[source]&&!draft.plan.crew[source])){
    toast('请从人员姓名拖到可安排的岗位',true);return;
  }
  const reminder=rotationSevenReminder(slots);
  const label=k=>esc(dailyLabel(k,mode,draft));
  if(mode==='posts'){
    formBox('选择岗位交换方式',`<p>${label(source)} ↔ ${label(target)}</p>
      <label>交换方式<select name="swapMode"><option value="posts">只交换岗位，人员留在原位置</option>
      <option value="with_people">岗位和人员一起交换</option></select></label>${reminder}`,
      v=>send({action:'draft_swap_posts',source,target,swapMode:v.swapMode}),{okText:'确认交换',returnToForm});
    return;
  }
  const name=k=>dailyIdentity(draft.persons[draft.plan.seven[k]||draft.plan.crew[k]]);
  const fromPool=source.startsWith('person:');
  const destination=k=>esc(dailyLabel(k,'posts',draft));
  const rows=[];
  if(fromPool||name(source))rows.push(`${fromPool?label(source):esc(name(source))} → ${destination(target)}`);
  if(name(target))rows.push(`${esc(name(target))} → ${fromPool?'待安排区':destination(source)}`);
  if(!rows.length){toast('两个岗位都没有预排人员',true);return;}
  const restore=fromPool&&draft.persons[source.slice(7)]?.initialPool?'<p>安排到岗后恢复轮岗。</p>':'';
  confirmBox('调整预排人员',rows.join('<br>')+restore+reminder,'确认交换',
    ()=>send({action:'draft_swap_people',source,target}),{lockWhileSubmitting:true,returnToForm});
}
function dailyRenamePost(button){
  if(!dailyEditable()||RT.editingPost)return;
  const key=button.dataset.dailyRename,name=button.textContent,date=daily.date,request=daily.request;
  const input=document.createElement('input');input.type='text';input.className='rt-inline-post-name';input.value=name;input.maxLength=40;input.setAttribute('aria-label','岗位名称');
  let finished=false;RT.editingPost=true;button.replaceWith(input);input.focus();input.select();
  const finish=async save=>{
    if(finished)return;finished=true;const value=input.value.trim();
    try{
      if(save&&!value)toast('岗位名称须为1至40字',true);
      else if(save&&value!==name){
        if(daily.date!==date||daily.request!==request){toast('班表已变化，请重新修改',true);return;}
        await dailySend({action:'draft_rename_post',post:key,expected_name:name,name:value});
      }
    }finally{RT.editingPost=false;if(input.isConnected)input.replaceWith(button);if(tab==='draft')RT.render(false,true);}
  };
  input.addEventListener('keydown',event=>{if(event.key==='Enter'||event.key==='Escape'){event.preventDefault();event.stopPropagation();void finish(event.key==='Enter');}});
  input.addEventListener('blur',()=>void finish(true));
}
let dailyPostTimer;
const dailyFolded=new Set();
document.addEventListener('click',()=>clearTimeout(dailyPostTimer),true);
function dailyLayout(){
  if(tab!=='draft')return;
  const phone=forecastPhoneBoard();
  $app.querySelectorAll('[data-daily-person],[data-daily-post]').forEach(b=>{b.draggable=!phone&&!b.disabled&&dailyCanDrag(b);});
  $app.querySelectorAll('[data-daily-toggle]').forEach(button=>{
    const folded=phone&&dailyFolded.has(button.dataset.dailyToggle);
    button.hidden=!phone;
    button.textContent=folded?'展开':'收起';
    button.setAttribute('aria-label',`${button.textContent} ${button.dataset.dailyToggle} 线路`);
    button.setAttribute('aria-expanded',String(!folded));
    button.closest('.rt-line').classList.toggle('rt-daily-folded',folded);
  });
  const hint=$app.querySelector('[data-daily-hint]');
  if(hint)hint.textContent=phone?'点岗位名加撤岗、改名或交换岗位，点姓名安排或交换人员。':'点岗位名加撤岗，双击或 F2 改名。拖岗位可选交换方式，拖姓名换人或移回待安排区。';
}
if(typeof forecastPhoneLayout!=='undefined')forecastPhoneLayout.addEventListener('change',dailyLayout);
function dailyPostClick(event,button){
  clearTimeout(dailyPostTimer);
  if(event.detail>1||!dailyEditable()||RT.modalOpen||RT.editingPost)return;
  const key=button.dataset.dailyRename,data=daily.data;
  const show=()=>{
    if(!button.isConnected||data!==daily.data||!dailyEditable()||RT.modalOpen||RT.dragging||RT.editingPost)return;
    const [lid,i]=key.split('#'),line=data.draft.lines.find(l=>l.id===lid),post=line.posts[i];
    const open=data.day.lines.find(l=>l.id===lid)?.posts[i]?.open;
    const assigned=data.draft.plan.seven[key]||data.draft.plan.crew[key];
    const pending=!post.closedAuto&&!post.openExpired&&post.openAt&&!open;
    const menu=forecastPhoneBoard()||line.standby||post.draftHold||pendingCloseTime(post)||assigned&&pending;
    const action=menu?null:pending?'cancel':open?'close':'open';
    draftPostMenu(key,data,dailyMenuSend(),dailyToggleLine,action);
  };
  if(forecastPhoneBoard()||event.detail===0||event.pointerType==='touch'||event.sourceCapabilities?.firesTouchEvents)show();
  else dailyPostTimer=setTimeout(show,350);
}
function bindDraft(){
  clearTimeout(dailyPostTimer);
  $app.querySelectorAll('[data-daily-toggle]').forEach(button=>button.onclick=()=>{
    const key=button.dataset.dailyToggle;
    if(dailyFolded.has(key))dailyFolded.delete(key);else dailyFolded.add(key);
    dailyLayout();
  });
  dailyLayout();
  $app.querySelectorAll('[data-op-pid]').forEach(button=>button.onclick=()=>{
    const data=daily.data;
    if(daily.busy||daily.loading||daily.error)return;
    openingEditor(data,button.dataset.opPid,body=>{
      if(data!==daily.data||daily.date!==data.date){toast('班表已变化，请重新打开',true);return false;}
      return dailySend(body);
    });
  });
  $app.querySelector('[data-daily-batch]')?.addEventListener('click',openDailyBatch);
  $app.querySelectorAll('[data-daily-line]').forEach(head=>{
    head.onclick=()=>dailyLineMenu(head.dataset.dailyLine);
    head.oncontextmenu=event=>{event.preventDefault();event.stopPropagation();dailyLineMenu(head.dataset.dailyLine);};
    head.onkeydown=event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();head.click();}};
  });
  const month=$app.querySelector('[data-daily-month]'),date=$app.querySelector('[data-daily-date]');
  if(month)month.onchange=()=>{if(month.value)void loadDaily(month.value+'-01','');};
  if(date)date.onchange=()=>{
    let value=date.value;
    if(value==='prev'||value==='next'){
      const next=new Date(daily.date.slice(0,7)+'-01T12:00:00');
      next.setMonth(next.getMonth()+(value==='next'?1:-1));
      value=next.getFullYear()+'-'+String(next.getMonth()+1).padStart(2,'0')+'-01';
    }
    if(value)void loadDaily(value,'');
  };
  $app.querySelector('[data-daily-reload]')?.addEventListener('click',()=>void loadDaily(daily.date||RT.data.clock.date,daily.time));
  $app.querySelector('[data-op-tr]')?.addEventListener('click',()=>{
    const data=daily.data;
    formBox('指定早班 TR',`<label>出圈人员<select required name="pid"><option value="">请选择</option>${data.op_tr_candidates.map(p=>`<option value="${esc(p.pid)}">${esc(p.name)} · ${esc(p.pid)}</option>`).join('')}</select></label>`,values=>{
      if(data.date!==daily.date||daily.data?.revision!==data.revision){toast('班表已变化，请重新选择',true);return false;}
      return dailySend({action:'opening_tr',pid:values.pid});
    },{okText:'确认指定'});
  });
  $app.querySelector('[data-daily-open-board]')?.addEventListener('click',()=>{
    $tabs.querySelector('[data-tab=board]').click();
    void RT.load().catch(error=>toast(error.message,true));
  });
  $app.querySelectorAll('[data-daily-date-button]').forEach(b=>b.onclick=()=>void loadDaily(b.dataset.dailyDateButton,''));
  $app.querySelector('[data-daily-time]')?.addEventListener('change',e=>void loadDaily(daily.date,e.target.value));
  $app.querySelector('[data-daily-latest]')?.addEventListener('click',()=>void loadDaily(daily.date,''));
  let highlighted=null,dragSource=null;
  const mark=target=>{
    if(target&&dragSource){
      const key=target.dataset.dailySlot;
      const [lid,i]=key?.split('#')||[];
      const post=key&&daily.data?.draft?.lines.find(l=>l.id===lid)?.posts[i];
      if(key?(key===dragSource.key||!post||post.draftHold||dragSource.mode==='people'&&post.draftClosed):
        dragSource.mode!=='people')target=null;
    }
    if(highlighted===target)return;
    highlighted?.classList.remove('rt-touch-target');
    highlighted=target;
    target?.classList.add('rt-touch-target');
  };
  const dropSelector='[data-daily-slot],[data-daily-return],[data-daily-pool]';
  const dropKey=el=>el.dataset.dailySlot||'pool:'+(el.dataset.dailyPool||'unseat');
  $app.querySelectorAll('[data-daily-person],[data-daily-post]').forEach(b=>{
    const key=b.dataset.dailyPerson;
    if(key&&!key.startsWith('person:'))b.onclick=()=>{
      if(!dailyEditable()||RT.modalOpen)return;
      const plan=daily.data.draft.plan,pid=plan.seven[key]||plan.crew[key];
      if(pid)dailyPersonMenu(pid,key);else dailyPostMenu(key);
    };
    let touch=null,suppressClick=false;
    b.addEventListener('click',e=>{
      if(suppressClick&&e.detail){e.preventDefault();e.stopImmediatePropagation();}
    },true);
    b.onpointerdown=e=>{
      clearTimeout(dailyPostTimer);
      suppressClick=false;
      if(e.pointerType!=='touch'||forecastPhoneBoard())return;
      const source=dailyDragSource(b);
      if(!source)return;
      dragSource=source;touch={x:e.clientX,y:e.clientY,source};
      RT.dragging=true;b.setPointerCapture(e.pointerId);
    };
    const moved=e=>touch&&Math.hypot(e.clientX-touch.x,e.clientY-touch.y)>12;
    const hit=e=>document.elementFromPoint(e.clientX,e.clientY)?.closest(dropSelector);
    const scrollTouch=()=>{
      if(!touch)return;
      touch.frame=0;
      if(!b.isConnected||!scrollRotationEdge(touch.clientY))return;
      mark(hit(touch));
      touch.frame=requestAnimationFrame(scrollTouch);
    };
    b.onpointermove=e=>{
      if(!moved(e))return;
      touch.clientX=e.clientX;touch.clientY=e.clientY;
      mark(hit(e));
      if(!touch.frame)touch.frame=requestAnimationFrame(scrollTouch);
    };
    b.onpointerup=e=>{
      if(!touch)return;
      const source=touch.source,dragged=moved(e);
      cancelAnimationFrame(touch.frame);
      suppressClick=dragged;
      touch=null;RT.dragging=false;RT.pressing=false;mark(null);
      if(!dragged)return;
      e.preventDefault();
      const target=hit(e);
      if(target)dailyDropSource(source,dropKey(target));
    };
    b.onpointercancel=()=>{if(!touch)return;cancelAnimationFrame(touch.frame);touch=null;RT.dragging=false;RT.pressing=false;mark(null);};
    b.ondragstart=event=>{
      clearTimeout(dailyPostTimer);
      const source=rotationDragSourceAtStart(event,b);
      if(source?.kind!=='daily'||!dailyEditable()||forecastPhoneBoard()){event.preventDefault();return;}
      dragSource=source;RT.dragging=true;event.dataTransfer.setData('text/plain',JSON.stringify(source));
    };
    b.ondragend=()=>{dragSource=null;RT.dragging=false;RT.pressing=false;mark(null);};
  });
  $app.querySelectorAll('[data-daily-pid]').forEach(button=>button.onclick=()=>dailyPersonMenu(button.dataset.dailyPid));
  $app.querySelectorAll('[data-daily-rename]').forEach(button=>{
    button.onclick=event=>dailyPostClick(event,button);
    const rename=event=>{
      clearTimeout(dailyPostTimer);
      event.preventDefault();event.stopPropagation();
      if(!RT.modalOpen)dailyRenamePost(button);
    };
    button.ondblclick=rename;
    button.onkeydown=event=>{if(event.key==='F2')rename(event);};
  });
  $app.querySelectorAll(dropSelector).forEach(el=>{
    el.ondragover=e=>{if(!forecastPhoneBoard()&&RT.dragging){e.preventDefault();mark(el);}};
    el.ondragleave=e=>{if(!el.contains(e.relatedTarget))mark(null);};
    el.ondrop=event=>{
      event.preventDefault();RT.dragging=false;RT.pressing=false;mark(null);
      let source;
      try{source=JSON.parse(event.dataTransfer.getData('text/plain'));}catch{toast('请选择有效的岗位或人员',true);return;}
      dailyDropSource(source,dropKey(el));
    };
  });
  const send=body=>dailySend(body);
  $app.querySelectorAll('[data-d]').forEach(b=>b.onclick=()=>{
    if(b.dataset.d==='generate'){
      const {date,revision}=daily.data;
      if(revision===0)return void send({action:'draft_generate'});
      const rosterRevision=daily.data.roster.revision;
      confirmBox('重新生成预排',`将按最新班表重新生成 ${esc(date)} 的预排。已手动调整的岗位、人员、闭园时间和任务安排会被覆盖。确认继续吗？`,'确认重新生成',()=>{
        if(daily.date!==date||daily.data?.revision!==revision||daily.data?.roster?.revision!==rosterRevision){
          toast('班表已更新，请核对后重新操作',true);
          return;
        }
        return send({action:'draft_generate',confirm_regenerate:true,roster_revision:rosterRevision});
      },{warn:true,lockWhileSubmitting:true});
    }
    if(b.dataset.d==='discard')confirmBox('放弃预排','仅移除此日未发布预排，上传班表保留；再次打开未来日期会重新生成预排。','确认放弃',()=>send({action:'draft_discard'}));
    if(b.dataset.d==='publish')confirmBox('发布当天轮岗','将开始运行当天轮岗，未来日期不允许提前发布。','确认发布',()=>send({action:'publish'}));
  });
}

// Only ordinary assignments and the closing time can be patched in place.
// Any change to eligibility, positions, duties or recommendations rebuilds the form.
function dailySettingsShape(data){
  const {lines,persons,ruleVersion,draftAlerts,plan}=data.draft;
  const {crew,...duties}=plan;
  return JSON.stringify([data.date,data.syncEpoch,data.roster_changed,lines,persons,
    ruleVersion,draftAlerts,duties,data.push7_recommendations]);
}
const mountedDailySettings=new WeakMap();
function refreshOpenSettings(settings,html){
  const data=daily.data;
  if(!settings||!data?.can_edit||!data.draft||data.date<=data.today||
     data.date!==daily.date||daily.time||!mountedDailySettings.has(settings)||
     mountedDailySettings.get(settings)!==dailySettingsShape(data))return false;
  const template=document.createElement('template');
  template.innerHTML=html;
  const next=template.content.querySelector('.rt-daily-settings');
  if(!next||settings.parentElement?.parentNode!==$app||
     next.parentElement?.parentNode!==template.content)return false;
  // Keep the live form attached. Rebuild the surrounding panels with the same
  // markup and handlers as a full render, including the latest board and roster.
  function replaceSiblings(kept,fresh){
    while(kept.previousSibling)kept.previousSibling.remove();
    while(kept.nextSibling)kept.nextSibling.remove();
    while(fresh.previousSibling)kept.parentNode.prepend(fresh.previousSibling);
    while(fresh.nextSibling)kept.after(fresh.nextSibling);
  }
  replaceSiblings(settings.parentElement,next.parentElement);
  replaceSiblings(settings,next);
  const {plan,closeAt}=data.draft;
  const close=settings.querySelector('#draftClose');
  if(close.value!==(closeAt||''))close.value=closeAt||'';
  for(const field of settings.querySelectorAll('[data-draft]')){
    const key=field.dataset.key;
    const selected=plan.seven[key]||plan.crew[key]||'';
    if(field.value!==selected)field.value=selected;
  }
  return true;
}

function completeDailyRoles(settings,rows,send){
  if(!rows.length)return;
  const body=settings.querySelector('[data-draft-roles]');
  body.setAttribute('aria-busy','true');
  function appendBatch(){
    // Revisions that affect roles replace the form. Never populate a newer
    // table from an older callback, even when the selected date is unchanged.
    if(!body.isConnected)return;
    if(!settings.open){
      settings.ontoggle=()=>{
        if(!settings.open)return;
        settings.ontoggle=null;
        requestAnimationFrame(appendBatch);
      };
      return;
    }
    const batch=document.createElement('tbody');
    batch.innerHTML=rows.splice(0,dailyRoleBatchSize).join('');
    bindDraftSettings(batch,send);
    if(daily.busy||daily.loading||daily.error)batch.querySelectorAll('[data-role]').forEach(lockDailyControl);
    body.append(...batch.rows);
    if(rows.length)requestAnimationFrame(appendBatch);
    else body.removeAttribute('aria-busy');
  }
  // Allow the controls and first visible rows to paint before adding more.
  requestAnimationFrame(()=>requestAnimationFrame(appendBatch));
}

function bindDailySettings(openLines){
  const settings=$app.querySelector('.rt-daily-settings');
  if(!settings)return;
  const data=daily.data;
  function onFirstOpen(section,build){
    // Restored sections are already covered by the render's dailyPendingUI().
    if(section.open){build();return;}
    section.ontoggle=()=>{
      if(!section.open||!section.isConnected||tab!=='draft'||data.date!==daily.date)return;
      section.ontoggle=null;
      build();
      if(daily.loading||daily.busy||daily.error)dailyPendingUI();
    };
  }
  settings.open=!!openLines;
  onFirstOpen(settings,()=>{
    const lines=new Map();
    if(data.date>data.today)mountedDailySettings.set(settings,dailySettingsShape(data));
    // A restored form needs its full height immediately for scroll restoration.
    const pendingRoles=!openLines&&data.date>data.today?[]:null;
    settings.querySelector('summary').insertAdjacentHTML('afterend',draftSettings(data,lines,pendingRoles));
    const send=body=>{
      // A failed list/role edit can leave an unsaved selection in the DOM.
      // Reconcile those controls from the server even if its shape is unchanged.
      if(body.action==='draft_list'||body.action==='draft_role')mountedDailySettings.delete(settings);
      return dailySend(body);
    };
    bindDraftSettings(settings,send);
    if(pendingRoles)completeDailyRoles(settings,pendingRoles,send);
    for(const line of settings.querySelectorAll('[data-draft-line]')){
      const id=line.dataset.draftLine;
      line.open=!!openLines?.has(id);
      onFirstOpen(line,()=>{
        line.insertAdjacentHTML('beforeend',lines.get(id)(daily.data.draft.plan));
        bindDraftSettings(line,dailySend);
      });
    }
  });
}

function bindDraftSettings(root,send){
  const close=root.querySelector('#draftClose');if(close)close.onchange=()=>void send({action:'draft_close',close:close.value});
  root.querySelectorAll('[data-draft]').forEach(n=>n.onchange=()=>void send({action:'draft_set',kind:n.dataset.draft,key:n.dataset.key,pid:n.value}));
  root.querySelectorAll('[data-list]').forEach(n=>n.onchange=()=>{const list=[...root.querySelectorAll(`[data-list="${n.dataset.list}"]`)];void send({action:'draft_list',kind:n.dataset.list,pids:list.map(x=>x.value),...(n.dataset.list==='push7'?{targets:list.map(x=>x.dataset.target)}:{})});});
  root.querySelectorAll('[data-role]').forEach(n=>n.onchange=()=>void send({action:'draft_role',pid:n.dataset.role,role:n.value}));
}

async function openOpeningSettings(){
  const date=RT.data.day.date,path='/api/rotation-board/daily/'+date;
  openModal('<h3>预排设置</h3><p data-opening-loading role="status">正在读取预排…</p><button type="button" data-close>关闭</button>');
  const loading=document.querySelector('[data-opening-loading]');
  try{
    const data=await rtApi(path);
    if(!loading.isConnected)return;
    if(!data.prestart_live||!data.can_edit||RT.data.day?.date!==date){loading.textContent='开班安排已变化，请刷新看板。';return;}
    let saving=false;
    const save=async (body,onSaved)=>{
      if(saving)return false;
      saving=true;
      const owner=document.querySelector('#rtModal .rt-overlay');
      try{
        await rtPost(path,{...body,revision:data.revision,plan_revision:data.plan_revision});
        toast('预排已保存');
        await RT.load().catch(error=>toast(error.message,true));
        onSaved?.();
        return true;
      }catch(error){return rotationSaveError(error,()=>RT.load(),owner);}
      finally{saving=false;}
    };
    const posts=data.draft.lines.map(line=>`<optgroup label="${esc(line.id)}线">${line.posts.map((post,index)=>
      `<option value="${esc(line.id+'#'+index)}">${esc(post.name)}</option>`).join('')}</optgroup>`).join('');
    openModal(`<h3>预排设置</h3><label>岗位操作<select data-opening-post><option value="">选择岗位</option>${posts}</select></label>
      ${draftSettings(data)}<button type="button" class="secondary" data-close>关闭</button>`,host=>{
      const dialog=host.querySelector('[role="dialog"]');
      const select=dialog.querySelector('[data-opening-post]');
      select.onchange=()=>{if(select.value)draftPostMenu(select.value,data,save,forecastHead);};
      bindDraftSettings(dialog,async body=>{
        dialog.querySelectorAll('input,select,button').forEach(control=>{control.disabled=true;});
        await save(body);
        if(dialog.isConnected)closeModal();
      });
    });
  }catch(error){if(loading.isConnected)loading.textContent=error.message;}
}

// ---------------------------------------------------------------- 名单

let rosterRequest = 0;
async function loadRoster(day) {
  const request = ++rosterRequest;
  view.rosterDate = day;
  try {
    const roster = await rtApi(`/api/rotation-board/roster?date=${encodeURIComponent(day)}`);
    if (request !== rosterRequest) return;
    view.roster = roster;
    if (tab === 'roster') RT.render();
  } catch (error) {
    if (request === rosterRequest && tab === 'roster') toast(error.message, true);
  }
}

function rosterList() {
  const dates = RT.data.rosterDates || [];
  const r = view.roster;
  const kindName = { rotation: '轮岗', excluded: '不轮岗', off: '不在本区' };
  return `<h2>已有名单</h2>
      <div class="rt-row">${dates.length ? dates.map(d => `<button type="button" class="${r && r.date === d ? 'primary' : 'secondary'}" data-rdate="${esc(d)}">${esc(d)}</button>`).join('') : '<span class="field-hint">还没有上传名单</span>'}</div>
      ${r ? (r.available ? `<p class="field-hint">${esc(r.date)} 使用：${r.scope === 'day' ? '按天' : '按周'}名单「${esc(r.file_name)}」${r.hours ? `，营业时间 ${esc(r.hours.open)}-${esc(r.hours.close)}` : ''}，共 ${r.people.length} 人</p>
        <div class="rt-scroll tall"><table class="rt-table"><thead><tr><th>工号</th><th>姓名</th><th>班次原文</th><th>解析</th></tr></thead><tbody>${r.people.map(p => `<tr><td>${esc(p.employee_no)}</td><td>${rosterPersonName(p)}</td><td>${esc(p.cell)}</td><td>${kindName[p.kind] || ''}${p.label ? `：${esc(p.label)}` : ''}</td></tr>`).join('')}</tbody></table></div>` : `<p class="field-hint">${esc(r.date)} 没有名单。</p>`) : ''}`;
}

let rosterUploadPage = { items: [], next_before_id: null };
let rosterUploadBefore = null;
let rosterUploadHistoryRequest = 0;

function renderRosterUploadHistory() {
  if (tab !== 'roster') return;
  const panel = $app.querySelector('[data-roster-upload-history]');
  if (!panel) return;
  const { items, next_before_id: next } = rosterUploadPage;
  panel.querySelector('[data-upload-history-table]').innerHTML = items.length ? `<table class="rt-table">
    <thead><tr><th scope="col">上传人</th><th scope="col">上传时间</th><th scope="col">班表名称</th><th scope="col">班表日期</th></tr></thead>
    <tbody>${items.map(item => `<tr>
      <td>${esc(item.uploaded_by_name || '未记录')}</td>
      <td><time datetime="${esc(item.uploaded_at)}">${esc(item.uploaded_at.replace('T', ' '))}</time></td>
      <td>${esc(item.file_name || '未记录')}</td>
      <td>${esc(item.start_date)}${item.start_date !== item.end_date ? ` 至 ${esc(item.end_date)}` : ''}</td>
    </tr>`).join('')}</tbody></table>` : '';
  panel.querySelector('[data-upload-history-status]').textContent = items.length ? '' : '暂无上传记录。';
  panel.querySelector('[data-upload-history-latest]').hidden = rosterUploadBefore === null;
  panel.querySelector('[data-upload-history-older]').hidden = next === null;
  panel.querySelector('[data-upload-history-retry]').hidden = true;
}

async function loadRosterUploadHistory(before = null) {
  const panel = tab === 'roster' ? $app.querySelector('[data-roster-upload-history]') : null;
  if (!panel) return;
  const request = ++rosterUploadHistoryRequest;
  const status = panel.querySelector('[data-upload-history-status]');
  const buttons = panel.querySelectorAll('button');
  status.textContent = '正在加载上传记录…';
  buttons.forEach(button => { button.disabled = true; });
  try {
    const page = await rtApi('/api/rotation-board/roster/uploads' + (before === null ? '' : `?before_id=${before}`));
    if (request !== rosterUploadHistoryRequest) return;
    rosterUploadPage = page;
    rosterUploadBefore = before;
    renderRosterUploadHistory();
  } catch (error) {
    if (request !== rosterUploadHistoryRequest) return;
    status.textContent = `上传记录加载失败。${error.message}`;
    const retry = panel.querySelector('[data-upload-history-retry]');
    retry.hidden = false;
    retry.onclick = () => loadRosterUploadHistory(before);
  } finally {
    if (request === rosterUploadHistoryRequest) buttons.forEach(button => { button.disabled = false; });
  }
}

function rosterView() {
  return `<section class="panel"><h2>上传名单</h2>
    <p class="field-hint">支持 ZTP 周班表，或标准模板（列：工号、姓名、日期、班次、备注；班次如 07:15-16:15）。按天上传会覆盖按周上传的同一天。以班表为准加入轮岗，跨圈直接识别；账号异常集中确认加入或跳过，未注册人员建立独立轮岗身份。</p>
    <form id="rosterForm" class="rt-row">
      <input type="file" name="file" accept=".xlsx" required>
      <label><input type="radio" name="scope" value="week" checked> 按周</label>
      <label><input type="radio" name="scope" value="day"> 按天</label>
      <label>日期（按天时）<input type="date" name="date"></label>
      <button type="submit" class="primary">上传</button>
    </form>
    <section class="rt-roster-upload-history" data-roster-upload-history aria-labelledby="rtRosterUploadHistoryTitle">
      <h3 id="rtRosterUploadHistoryTitle">上传记录</h3>
      <p class="field-hint rt-upload-history-status" role="status" data-upload-history-status></p>
      <div data-upload-history-table></div>
      <div class="rt-row rt-upload-history-nav">
        <button type="button" class="secondary" data-upload-history-latest hidden>返回最新</button>
        <button type="button" class="secondary" data-upload-history-older hidden>查看更早记录</button>
        <button type="button" class="secondary" data-upload-history-retry hidden>重试</button>
      </div>
    </section></section>
    <section class="panel" data-roster-list>${rosterList()}</section>`;
}

function bindRosterDates() {
  $app.querySelectorAll('[data-rdate]').forEach(button => { button.onclick = () => loadRoster(button.dataset.rdate); });
}

function showRosterUploadError(error) {
  const detail = error.detail;
  if (detail?.code !== 'ROSTER_SHIFT_UNRECOGNIZED' || !detail.rows?.length) {
    toast(error.message, true);
    return;
  }
  const rows = detail.rows.map(row => `<tr><td>${esc(row.date)}</td><td>${esc(row.employee_no)}</td><td class="rt-roster-raw-shift">${esc(row.raw)}</td></tr>`).join('');
  openModal(`<h3 id="rtRosterShiftErrorTitle">周表有 ${detail.rows.length} 条班次无法识别</h3>
    <p>本次未导入。请在 Excel 修正后重新上传，班次格式如 07:15-16:15。</p>
    <div class="rt-scroll" tabindex="0" role="region" aria-label="无法识别的班次"><table class="rt-table">
    <thead><tr><th scope="col">日期</th><th scope="col">工号</th><th scope="col">班次原文</th></tr></thead><tbody>${rows}</tbody></table></div>
    <div class="modal-actions"><button type="button" class="primary" data-close>返回名单</button></div>`,
    host => host.querySelector('[role=dialog]').setAttribute('aria-labelledby', 'rtRosterShiftErrorTitle'));
}

function bindRoster() {
  const history = $app.querySelector('[data-roster-upload-history]');
  history.querySelector('[data-upload-history-latest]').onclick = () => loadRosterUploadHistory();
  history.querySelector('[data-upload-history-older]').onclick = () => loadRosterUploadHistory(rosterUploadPage.next_before_id);
  renderRosterUploadHistory();
  const form = document.getElementById('rosterForm');
  form.onsubmit = async event => {
    event.preventDefault();
    if(RT.modalOpen)return;
    const data = new FormData(form);
    if (!data.get('date')) data.delete('date');
    const button=form.querySelector('[type=submit]');if(button.disabled)return;button.disabled=true;
    const perform=async()=>{
      try{
        const out=await rtApi('/api/rotation-board/roster/upload',{method:'POST',body:data,timeoutMs:120000});
        const staleDates=out.stale_draft_dates||[];
        toast(staleDates.length?`班表已导入。${staleDates.join('、')} 的旧预排已过期，请到「每日班表」重新生成。`:`已导入 ${out.start_date}${out.end_date!==out.start_date?` 至 ${out.end_date}`:''}，共 ${out.entry_count} 条`);
        form.reset();void loadRosterUploadHistory();await RT.load();await loadRoster(out.start_date);return true;
      }catch(error){showRosterUploadError(error);return false;}
    };
    try {
      const check=new FormData();for(const [key,value] of data.entries())check.append(key,value);check.set('preview','true');
      const batch=await rtApi('/api/rotation-board/roster/upload',{method:'POST',body:check});
      data.set('expected_digest',batch.digest);
      if(batch.warnings?.length){
        openModal(`<h3>以下人员存在账号异常</h3><p>正常人员照常导入。勾选异常人员可仅加入轮岗，不会启用其工作台账号。</p><div class="rt-scroll">${batch.warnings.map(p=>`<label class="rt-roster-exception"><input type="checkbox" data-exception-no="${esc(p.employee_no)}" value="${esc(p.employee_no)}" checked><span><strong>${esc(p.name)} · ${esc(p.employee_no)}</strong><small>${esc(p.reasons.join('、'))}</small></span></label>`).join('')}</div>${batch.new.some(p=>batch.identities[p.employee_no]?.temporary)?`<p>另有 ${batch.new.filter(p=>batch.identities[p.employee_no]?.temporary).length} 位未注册人员，将创建独立轮岗身份。</p>`:''}<p class="field-hint">已有登录账号使用原密码；无登录账号使用工号后四位。情况仅在后台轮岗记录中标注。</p><div class="modal-actions"><button type="button" class="ghost" data-close>返回检查</button><button type="button" class="secondary" data-skip-exceptions>跳过异常人员</button><button type="button" class="primary" data-include-exceptions>确认加入轮岗</button></div>`,host=>{
          const commit=async(skipAll)=>{
            data.set('confirm_exceptions','true');
            data.set('skip_employee_nos',JSON.stringify([...host.querySelectorAll('[data-exception-no]')].filter(el=>skipAll||!el.checked).map(el=>el.value)));
            host.querySelectorAll('button,input').forEach(el=>el.disabled=true);
            if(await perform())closeModal();else host.querySelectorAll('button,input').forEach(el=>el.disabled=false);
          };
          host.querySelector('[data-include-exceptions]').onclick=()=>commit(false);
          host.querySelector('[data-skip-exceptions]').onclick=()=>commit(true);
        });return;
      }
      if(batch.new.length){
        confirmBox('确认班表人员',`<p>将为 ${batch.new.length} 位未注册人员创建仅可确认本人轮岗待办的临时账号。</p><div class="rt-scroll"><ul>${batch.new.map(p=>`<li>${esc(p.name)} · ${esc(p.employee_no)}</li>`).join('')}</ul></div><p class="field-hint">完整工号登录，密码为后四位；不进入正式员工统计。已有临时身份复用，历史记录保留。</p>`,'确认导入',perform);return;
      }
      await perform();
    } catch (error) { showRosterUploadError(error); }
    finally{button.disabled=false;}
  };
  bindRosterDates();
}

// 记录资源仅在管理人员打开此页时加载，使用与看板相同的静态版本。
const recordAssetsBase=new URL(document.currentScript?.src||'static/js/rotation.js',document.baseURI);
const recordAssets=new Map();
function loadRotationRecordAsset(path){
  if(recordAssets.has(path))return recordAssets.get(path);
  const url=new URL(path,recordAssetsBase);url.search=recordAssetsBase.search;
  const isStyle=path.endsWith('.css');
  const pending=new Promise((resolve,reject)=>{
    const node=document.createElement(isStyle?'link':'script');
    if(isStyle){node.rel='stylesheet';node.href=url.href;}else{node.src=url.href;}
    node.onload=resolve;
    node.onerror=()=>{node.remove();recordAssets.delete(path);reject(new Error('记录页面加载失败'));};
    document.head.appendChild(node);
  });
  recordAssets.set(path,pending);
  return pending;
}
function openRotationLine(line){
  if(!me.capabilities.can_records)return;
  closeModal();
  tab='records';
  renderTabs();
  void openRotationRecords(line);
}

async function openRotationRecords(line){
  if(typeof leaveRotationRecords==='function')leaveRotationRecords();
  const host=document.createElement('div');
  host.dataset.recordShell='';
  host.innerHTML='<p class="panel" role="status">正在打开轮岗记录…</p>';
  $app.replaceChildren(host);
  try{
    await Promise.all([
      '../css/rotation-records.css','rotation-record-picker.js','rotation-person-history.js','rotation-records.js',
      '../css/rotation-review.css','rotation-review.js','../css/rotation-analytics.css','rotation-analytics.js',
    ].map(loadRotationRecordAsset));
    if(!host.isConnected||tab!=='records'||!me.capabilities.can_records)return;
    if(line)rotationReview.openLine(line);
    const analytics=rotationAnalytics.active();
    const panel=analytics?rotationAnalytics.panel():rotationReview.active()?rotationReview.panel():'<div data-records-root></div>';
    host.innerHTML=rotationReview.nav()+panel;
    rotationAnalytics.layout(analytics);
    rotationReview.bind();
    if(analytics)rotationAnalytics.bind();
    else if(!rotationReview.active())mountRotationRecords(host.querySelector('[data-records-root]'));
  }catch(error){
    if(!host.isConnected||tab!=='records')return;
    host.innerHTML='<section class="panel"><p role="alert">记录页面加载失败</p><button type="button" class="secondary">重试</button></section>';
    host.querySelector('button').onclick=()=>openRotationRecords(line);
  }
}

// ---------------------------------------------------------------- 设置

const SETTING_LABELS = [
  ['walkMin', '默认路程（分钟）'], ['breakMin', '休息时长（分钟）'], ['mealMin', '吃饭时长（分钟）'], ['mealThreshold', '班次超过多少分钟才有吃饭'],
  ['mealEarliest', '最早安排吃饭时间'], ['mealAfterStart', '上班满多少分钟才开始安排吃饭'], ['mealForceAfterStart', '上班满多少分钟仍未吃饭强制安排'],
  ['mealReserveLeft', '计入吃饭储备的剩余餐休时间（分钟）'], ['mealReserveMinPeople', '允许自选吃饭所需的储备人数（不含本人）'], ['mealWarnLeft', '离下班不到多少分钟未吃饭提醒'], ['offLead', '下班/出圈前多少分钟被推'],
  ['noBoardBefore', '到岗时距下班/出圈不超过多少分钟不再上岗'], ['endLead', '提前多少分钟开始安排推下班/出圈的人'], ['outWarnAfter', '过了出圈时间多少分钟没人可推提醒'],
  ['departEarly', '可提前几分钟点去轮岗'], ['futureWait', '等定时开岗最多等多少分钟'], ['readyNotify', '超过出发时间多少分钟提醒'],
  ['walkBackWarn', '下线多少分钟未点去休息提醒'], ['unassignedWarn', '待出发多少分钟没有去向提醒'], ['lineOpenAt', '开园岗位开始时间'],
  ['opReleaseAt', 'OP 转待定时间'], ['parkClose', '默认闭园时间'], ['closeStopPush', '轮岗结束前多少分钟停止普通派发'], ['lostCount', '每天送失物人数'],
];

let settingsRequest = 0;

async function loadSettings() {
  const request = ++settingsRequest;
  let config, accounts = null;
  try {
    config = await rtApi('/api/rotation-board/config');
    if (me.capabilities?.screen_account_admin) accounts = (await rtApi(`${rotationScreenApi}/accounts`)).items;
  } catch (error) {
    if (request === settingsRequest && tab === 'settings') toast(error.message, true);
  }
  if (request !== settingsRequest || tab !== 'settings' || !config) return;
  view.config = config;
  view.accounts = accounts;
  RT.render(false, false, { refreshSettings: true });
}

function lateShiftSettings(config) {
  if (!config) return '';
  const selected = config.selected ?? config.defaults;
  const fields = Array.from({length:4}, (_, index) =>
    `<label>开班时间 ${index + 1}<select name="lateShift"><option value="">未选择</option>${
      config.options.map(([seconds, count]) =>
        `<option value="${seconds}" ${selected[index]===seconds?'selected':''}>${esc(forecastClock(seconds/60))} · ${count}人</option>`).join('')
    }</select></label>`).join('');
  return `<section class="panel"><h2>晚班继续轮岗</h2>
    <p class="field-hint">${esc(config.date)} · 默认选择当天开班最晚的 3 个班次，每个班次至少 2 人。可从当日班表手动选择最多 4 个开班时间。</p>
    <form id="lateShiftForm" class="rt-form-grid">${fields}
      <div class="rt-row"><button type="submit" class="primary" ${config.options.length?'':'disabled'}>保存当日班时</button>
      <button type="button" class="secondary" data-late-default ${config.selected===null?'disabled':''}>恢复默认</button></div>
    </form></section>`;
}

function settingsView() {
  const cfg = view.config;
  if (!cfg) return '<section class="empty">正在加载…</section>';
  const field = ([key, label]) => {
    const min = key==='mealThreshold'?cfg.defaults[key]:key==='mealReserveMinPeople'?1:0;
    const value = key==='mealThreshold'?Math.max(min,cfg.settings[key]):cfg.settings[key];
    const isTime = typeof cfg.defaults[key] === 'string';
    return `<label>${label}<input name="${key}" ${isTime ? 'type="time"' : `type="number" step="1" min="${min}"`} value="${esc(value)}" required></label>`;
  };
  return `<section class="panel"><h2>轮岗参数</h2><form id="settingsForm" class="rt-form-grid">${SETTING_LABELS.map(field).join('')}<div class="rt-row"><button type="submit" class="primary">保存参数</button></div></form></section>
    ${cfg.screenTicker && me.capabilities.can_settings ? `<section class="panel"><h2>休息室大屏 · 任务提醒</h2>
      <p class="field-hint">只播出圈和持续定岗时手填的调度备注。保留时间从填写时算起，取消安排或回圈即停播。</p>
      <form id="screenTickerForm" class="rt-form-grid">
        <label>备注保留时间（分钟）<input name="minutes" type="number" min="1" max="60" step="1" required value="${esc(cfg.screenTicker.minutes)}"><small>1–60 分钟</small></label>
        <label>每轮滚动时间（秒）<input name="seconds" type="number" min="5" max="300" step="1" required value="${esc(cfg.screenTicker.seconds)}"><small>5–300 秒，时间越长滚动越慢</small></label>
        <div class="rt-row"><button type="submit" class="primary">保存播放设置</button></div>
      </form></section>` : ''}
    ${lateShiftSettings(cfg.late_shifts)}
    <section class="panel"><h2>线和岗位</h2><p class="field-hint">每条线按顺序列出岗位，第一个是入口岗，最后一个是出口岗。可选：openAt 定时开岗、closeAt 定时撤岗、seven 7 点岗位顺序、standby 待命线、walk 路程分钟。</p>
      <form id="linesForm"><textarea name="lines" rows="16" class="rt-json" spellcheck="false">${esc(JSON.stringify(cfg.lines, null, 2))}</textarea><div class="rt-row"><button type="submit" class="primary">保存线和岗位</button></div></form></section>
    ${me.capabilities.screen_account_admin && view.accounts ? `<section class="panel"><h2>休息室大屏账号</h2>
      <table class="rt-table"><thead><tr><th>账号</th><th>状态</th><th>最近登录</th><th></th></tr></thead><tbody>${view.accounts.map(a => `<tr><td>${esc(a.login_account)}</td><td>${!a.enabled ? '已停用' : a.locked ? '已锁定' : '正常'}</td><td>${esc(a.last_login_at || '从未')}</td><td><button type="button" class="secondary" data-reset="${esc(a.login_account)}">重置密码</button></td></tr>`).join('')}</tbody></table></section>` : ''}`;
}

function bindSettings() {
  const sform = document.getElementById('settingsForm');
  if (!sform) return;
  if(me.capabilities.admin_tabs&&!me.capabilities.can_settings){
    for(const id of ['settingsForm','linesForm','lateShiftForm'])document.getElementById(id)?.closest('section')?.setAttribute('hidden','');
  }
  const tickerForm = document.getElementById('screenTickerForm');
  if (tickerForm) tickerForm.onsubmit = async event => {
    event.preventDefault();
    const button = tickerForm.querySelector('button');
    if (button.disabled) return;
    const {minutes,seconds} = tickerForm.elements;
    const body = JSON.stringify({minutes:minutes.valueAsNumber, seconds:seconds.valueAsNumber});
    button.disabled = minutes.disabled = seconds.disabled = true;
    try {
      const saved = await rtApi('/api/rotation-board/screen-ticker', {
        method:'PUT', headers:{'Content-Type':'application/json'}, body,
      });
      if (tickerForm.isConnected) {
        view.config.screenTicker = saved;
        toast('大屏播放设置已保存');
      }
    } catch (error) {
      toast(error.message, true);
    } finally {
      button.disabled = minutes.disabled = seconds.disabled = false;
    }
  };
  const lateForm = document.getElementById('lateShiftForm');
  if (lateForm) {
    const save = async selected => {
      lateForm.querySelectorAll('select,button').forEach(el => { el.disabled = true; });
      try {
        await rtApi('/api/rotation-board/config', { method:'PUT', headers:{'Content-Type':'application/json'},
          body:JSON.stringify({work_date:view.config.late_shifts.date, late_shifts:selected}) });
        toast(selected===null?'已恢复默认班时':'已保存当日班时');
      } catch (error) { toast(error.message, true); }
      await loadSettings();
    };
    lateForm.onsubmit = event => {
      event.preventDefault();
      const selected = new FormData(lateForm).getAll('lateShift').filter(Boolean).map(Number);
      if (!selected.length || new Set(selected).size !== selected.length) {
        toast('请选择 1 至 4 个不同开班时间', true);
        return;
      }
      void save(selected);
    };
    lateForm.querySelector('[data-late-default]').onclick = () => void save(null);
  }
  const saveParameters = sform.querySelector('button[type="submit"]');
  sform.onsubmit = async event => {
    event.preventDefault();
    if (saveParameters.disabled) return;
    const values = Object.fromEntries(new FormData(sform).entries());
    const controls = Array.from(sform.elements);
    controls.forEach(control => { control.disabled = true; });
    try {
      await rtApi('/api/rotation-board/config', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ settings: values }) });
      toast('参数已保存');
      if (sform.isConnected) await loadSettings();
    } catch (error) {
      toast(error.message, true);
    } finally {
      controls.forEach(control => { control.disabled = false; });
    }
  };
  document.getElementById('linesForm').onsubmit = async event => {
    event.preventDefault();
    let lines;
    try { lines = JSON.parse(new FormData(event.target).get('lines')); } catch (_) { toast('线和岗位不是有效的 JSON', true); return; }
    try { await rtApi('/api/rotation-board/config', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ lines }) }); toast('已保存，下次生成草稿时生效'); view.config = null; await loadSettings(); } catch (error) { toast(error.message, true); }
  };
  $app.querySelectorAll('[data-reset]').forEach(button => {
    button.onclick = () => formBox(`重置 ${esc(button.dataset.reset)} 的密码`, '<label>新密码<input name="password" type="text" minlength="4" maxlength="64" autocomplete="off" required></label><p class="field-hint">重置后该账号原有的登录全部失效。</p>', async f => {
      const updated = await act(`${rotationScreenApi}/accounts/${encodeURIComponent(button.dataset.reset)}/password`, { new_password: f.password }, '密码已重置');
      if (updated) await loadSettings();
      return updated;
    });
  });
}

// ---------------------------------------------------------------- 个人轮岗

function memberView() {
  const d = RT.data;
  const p = d.person;
  const n = nowMin();
  if(d.readOnly)return `<section class="panel rt-todo"><h2>我的轮岗</h2><p role="status">旧版轮岗记录仅供查看。</p><p>${esc(p?.name||'')} ${esc(p?.line||'')} ${esc(p?.post||'')}</p></section>`;
  if(p&&rotationTaskPaused(p))return `<section class="panel rt-todo"><h2>关联任务待处理</h2><strong>${esc(p.name)}</strong><p role="status">${p.timeoutPending?'等待前序完成后更新任务，暂不计确认超时':'同线关联任务待负责人核实，暂不计确认超时'}</p><p>旧详情暂停执行，请等待更新后的安排。</p></section>`;
  const assignment=p&&!p.batchPreview?rotationAssignment(p):null;
  const open = d.notices.filter(x => x.status === 'open');
  const done = d.notices.filter(x => x.status !== 'open');
  const action = p && (['walkback', 'pending'].includes(p.state)||opWaiting(p)) ? 'arrive' : assignment ? 'depart' : null;
  const can = action === 'arrive' || (action === 'depart' && canDepartNow(p, n));
  const departure = d.confirmations?.find(receipt=>receipt.action==='depart'&&!['reversed','superseded'].includes(receipt.status));
  const routeReview = departure?.task ? '<button type="button" class="secondary" data-personal-route>查看推岗路线</button>' : '';
  const actionButton = action ? `<div class="rt-actions"><button type="button" class="primary" data-member-act="${action}" ${can && !confirmationBlocked() ? '' : 'disabled'}>${RT.pendingConfirmation ? '正在核实确认结果' : RT.submitting ? '正在提交' : action==='entry_return'?'确认知晓，重新领取':action === 'arrive' ? '确认已到休息室' : can ? '确认上岗，开始推岗' : '等待出发'}</button></div>` : '';
  const todo = `<section class="panel rt-todo"><div class="rt-todo-head"><h2>待办</h2></div>
    ${open.length ? open.map(x => `<article class="rt-notice ${esc(x.kind)}"><strong>${esc(x.title)}</strong>${x.body ? `<p>${esc(x.body)}</p>` : ''}</article>`).join('') : '<p class="field-hint">当前没有轮岗待办。</p>'}
    ${action === 'depart' ? `<div class="rt-route">${assignmentDescription(assignment)}${p.task?workflowComparison(p):''}${p.task?`<p>${taskTime(p.task.allowedAt)} 可出发 · ${p.task.deadlineAt===null?'闭园后不计超时':taskTime(p.task.deadlineAt)+' 前确认'}</p>${n<p.task.allowedAt?`<p>餐休剩 ${Math.max(0,Math.ceil((p.readyAt??n)-n))} 分钟 · 距允许出发 ${Math.max(0,Math.ceil(p.task.allowedAt-n))} 分钟</p>`:''}`:''}</div>` : ''}${actionButton}${routeReview}
    ${done.length ? `<details><summary>已完成 ${done.length} 项</summary>${done.map(x => `<p class="rt-notice-done">${esc(x.updated_at || '')} ${esc(x.title)}</p>`).join('')}</details>` : ''}</section>`;
  if (!p) return `${todo}<section class="panel rt-empty"><h2>今天没有你的轮岗</h2><p>名单发布后这里会显示你的状态和所在线。</p></section>`;
  const state = poolState(p, n);
  let status = STATE_NAME[state] || '';
  if (p.state === 'onpost') status = `在 ${esc(p.line)} 线 ${esc(p.post || '')}，${p.timingUnverified?'核实后已记录':'连续在岗'} ${Math.max(0, Math.floor(n - (p.continuousStart ?? p.lineStart ?? n)))} 分钟`;
  if (state === 'rest' || state === 'meal') {
    const until = state === 'meal' ? p.readyAt : restUntil(p);
    const stage = state === 'meal' ? '用餐中 · 餐休' : p.breakKind === 'meal_rest' ? '饭后休息' : '休息';
    status = `${stage}至 ${hm(until)}，还剩 ${Math.max(0, Math.ceil(until - n))} 分钟`;
  }
  if (waitingInitialRest(p)) status = `班次未开始 · ${hm(p.scheduledRestStart)}自动开始休息`;
  if (d.ruleVersion===2&&p.upcomingShift) status = `准备上班 · 距到班 ${Math.max(0,Math.ceil(p.start-n))} 分钟`;
  if (p.state === 'heading') status = `前往 ${esc(p.assign ? p.assign.line : '')} 线，约 ${hm(p.arriveAt)} 到岗`;
  if (p.state === 'away' && p.away) status = `暂离：${esc(p.away.reason)}${p.away.until !== null && p.away.until !== undefined ? `，${hm(p.away.until)} 回` : ''}`;
  const preview = d.ruleVersion===2&&p.upcomingShift?p.previewAssign:null;
  const next = p.batchPreview ? `<p>${RotationTaskPresentation.batchDestination(p.batchPreview,hm)}</p>`
    : preview ? `<p>预计 ${esc(preview.line)}线${preview.entryPost?` · ${esc(preview.entryPost)}`:''}</p>`
    : assignment ? `<p>下一步：${goText(p)}，${taskTime(assignment.departAt)} 出发</p>` : '';
  const line = d.line&&(!rotationUsesTasks(p)||assignment||p.state==='onpost') ? `<section class="panel"><h2>${esc(d.line.id)} 线</h2><div class="rt-line">${d.line.posts.map(x => `<div class="rt-post${x.occ === p.pid ? ' me' : ''}${x.open ? '' : ' closed'}"><span class="rt-pn">${esc(x.name)}</span><span class="rt-who-name">${x.open ? esc(x.occName || '空岗') : '未开'}${x.hold?'<span class="rt-badge post-hold">定岗</span>':''}</span></div>`).join('')}</div></section>` : '';
  const today = (d.today || []).map(s => `<span class="rt-pill">${esc(s.line)} ${hm(s.start)}-${hm(s.end)}</span>`).join('');
  const week = Object.entries(d.week_minutes || {}).sort().map(([lineId, m]) => `<span class="rt-pill">${esc(lineId)} ${Math.round(m)} 分钟</span>`).join('');
  const results = (d.confirmations || []).filter(r=>!['reversed','superseded'].includes(r.status));
  const resultCard = r => `<article class="rt-confirmation"><strong>${hm(r.minute)} · ${r.action === 'depart' ? '已确认进线' : r.action==='entry_return'?'已恢复可分配状态':'已确认到达休息室'}</strong>${r.action === 'depart' ? `<p>进入 ${esc(r.line)} 线 · ${esc(r.post)}</p>${r.assignment?.targetName ? `<p>${esc(r.assignment.why || (r.assignment.mode === 'push7' ? '推7点' : '替换'))}：${esc(r.assignment.targetName)}<br>原岗位：${esc(r.assignment.targetLine || r.assignment.line)} · ${esc(r.assignment.targetPost)}</p>` : ''}${r.assignment?.mode === 'chain' ? '<p class="field-hint">从入口岗依次推进，推至目标人员所在岗位。</p>' : ''}` : r.action==='entry_return'?'<p>立即恢复分配，不新增休息时间。</p>':`<p>${STATE_NAME[r.state] || ''}${['rest','meal','ready'].includes(r.state) && r.readyAt ? `至 ${hm(r.readyAt)}` : ''}</p>`}<small>${r.source === 'member' ? '个人待办确认' : r.source==='screen'?'大屏确认':'主管确认'}</small></article>`;
  const confirmations = results.length ? `<section class="panel"><h2>本次确认</h2>${resultCard(results[0])}${results.length > 1 ? `<details><summary>此前确认 ${results.length - 1} 条</summary>${results.slice(1).map(resultCard).join('')}</details>` : ''}</section>` : '';
  return `${todo}<section class="panel"><h2>${esc(p.name)}</h2><p class="rt-status">${status}</p>${next}<p class="field-hint">班次 ${hm(p.start)}-${hm(p.end)}${p.mealEligible ? (p.ate ? '，已吃饭' : '，有吃饭') : ''}${badges(p)}</p></section>${confirmations}${line}
    <section class="panel"><h2>今天去过的线</h2><div class="rt-row">${today || '<span class="field-hint">暂无</span>'}</div><h2>本周各线累计</h2><div class="rt-row">${week || '<span class="field-hint">暂无</span>'}</div></section>`;
}

// ---------------------------------------------------------------- 渲染与加载

let memberBody,memberEditor;
RT.render = (fromTicker,forceDaily=false,{refreshSettings=false}={}) => {
  if (!RT.data || !me || RT.dragging) return;
  RT.mode101StatusAllowed = isManager() && !personalRotation;
  renderClock();
  if (personalRotation) {
    if(!memberBody){
      memberBody=document.createElement('div');
      memberEditor=document.createElement('div');
      $app.replaceChildren(memberEditor,memberBody);
    }
    RotationTaskPresentation.syncExceptionEditor(memberEditor,RT.data,{account:me.employee_no,
      blocked:confirmationBlocked(),paused:RT.data.person&&rotationTaskPaused(RT.data.person)});
    const expanded = [...memberBody.querySelectorAll('details')].map(el => el.open);
    memberBody.innerHTML = memberView();
    [...memberBody.querySelectorAll('details')].forEach((el, i) => { el.open = expanded[i] || false; });
    return;
  }
  const boardDay=RT.data.day;
  const liveBoard = isManager() && tab === 'board' && boardDay?.ruleVersion === 2 &&
    !boardDay.readOnly && boardDay.status !== 'ended';
  document.body.classList.toggle('rt-manager-live', liveBoard);
  const pools = liveBoard ? forecastPoolData(boardDay) : null;
  renderRotationTotals(boardTotals, boardDay, nowMin(), pools);
  if (boardAlerts) {
    boardAlerts.hidden = !liveBoard;
    if (liveBoard) {
      const byKey = Object.fromEntries(pools.map(([key,,people]) => [key,people]));
      const ready = new Set([...byKey.rest,...byKey.meal].filter(p => p.canDepart).map(p => p.pid));
      const counts = {pending:byKey.pending.length, ready:ready.size, exception:byKey.exception.length};
      for (const button of boardAlerts.querySelectorAll('[data-pool-alert]')) {
        const count = counts[button.dataset.poolAlert];
        button.classList.toggle('has-items', count > 0);
        const value = button.querySelector('strong');
        if (value.textContent !== String(count)) value.textContent = String(count);
      }
    }
  }
  const weeklyChanged=daily.data?.frozen&&!daily.time&&daily.date===boardDay?.date&&
    (daily.data.roster?.weekly_sync!==RT.data.roster?.weekly_sync||
     daily.data.opening_revision!==undefined&&daily.data.opening_revision!==(boardDay.openingRevision||''));
  const newlyEnabled=daily.data&&!daily.time&&!daily.data.prestart_live&&!daily.data.frozen&&
    daily.date===RT.data.clock.date&&boardDay?.date===daily.date&&boardDay.status==='live';
  if(tab==='draft'&&!forceDaily&&daily.data?.date===daily.date&&daily.date>daily.data.today&&!daily.time){
    // Today's live changes do not invalidate future plans. Older servers
    // without the draft hint still get a quiet check on global updates.
    if(canSyncFuturePlan()&&(daily.liveEpoch!==RT.data.syncEpoch||daily.date<=RT.data.clock.date||
       Number(daily.liveVersion)<Number(RT.data.draftVersion??RT.data.version)))void syncFuturePlan();
  }else if(tab==='draft'&&!forceDaily&&(daily.data?.can_edit||daily.data?.prestart_live||newlyEnabled||weeklyChanged)&&!daily.loading&&!daily.busy&&!daily.error&&!editing()){
    const boundary=daily.date<RT.data.clock.date||(daily.data.prestart_live&&nowMin()>=daily.data.first_start);
    if(newlyEnabled||boundary||!RT.modalOpen&&!fromTicker&&(Number(daily.liveVersion)<Number(RT.data.version)||daily.liveEpoch!==RT.data.syncEpoch)){void loadDaily(daily.date,'',false,{refreshMonth:false});return;}
  }
  // 每秒刷新只更新看板；表单页在正在输入或由计时器触发时不重绘
  if (fromTicker && tab !== 'board') return;
  if(tab==='week')return;
  if(tab==='records'){
    if(me.capabilities.can_records){
      if(!$app.querySelector('[data-record-shell]'))void openRotationRecords();
      return;
    }
    if(typeof leaveRotationRecords==='function')leaveRotationRecords();
    tab='board';renderTabs();
  }
  const rosterPanel = tab === 'roster' ? $app.querySelector('[data-roster-list]') : null;
  if (rosterPanel) {
    // Keep the upload input mounted, including while the file picker is open.
    const top = rosterPanel.querySelector('.rt-scroll')?.scrollTop ?? 0;
    rosterPanel.innerHTML = rosterList();
    const list = rosterPanel.querySelector('.rt-scroll');
    if (list) list.scrollTop = top;
    bindRosterDates();
    return;
  }
  // Live-board SSE must not replace the calendar or a pending daily-plan selection.
  if(tab==='draft'&&!forceDaily&&$app.querySelector('.rt-daily'))return;
  // Board updates still refresh the clock and totals above. Only a settings read can replace the form.
  if (tab === 'settings' && !refreshSettings && $app.querySelector('#settingsForm')) return;
  if (editing()&&!(forceDaily&&tab==='draft')) return;
  const pageScroll=tab==='draft'?{x:window.scrollX,y:window.scrollY,parents:[]}:null;
  if(pageScroll)for(let el=$app.parentElement;el;el=el.parentElement)pageScroll.parents.push([el,el.scrollLeft,el.scrollTop]);
  if (!fromTicker) renderClockBar();
  const html = tab === 'board' ? boardView() : tab === 'draft' ? draftView() : tab === 'roster' ? rosterView() : settingsView();
  const draftDetails = 'details:not([data-workflow-shift],.rt-daily-settings,.rt-daily-settings details)';
  const settings=tab==='draft'&&$app.querySelector('.rt-daily-settings[open]');
  const openLines=settings?new Set([...settings.querySelectorAll('[data-draft-line][open]')].map(el=>el.dataset.draftLine)):null;
  const expanded = tab==='draft'?[...$app.querySelectorAll(draftDetails)].map(el=>el.open):[];
  const scroll = [...$app.querySelectorAll('.rt-chips, .rt-scroll')].map(el => el.scrollTop);
  const restoreShiftFocus = globalThis.preserveWorkflowShiftFocus?.($app);
  const focusedLineToggle = document.activeElement?.dataset.fToggleLine;
  if(!refreshOpenSettings(settings,html)){
    $app.innerHTML = html;
    if(tab==='draft')bindDailySettings(openLines);
  }
  if(tab!=='draft')$app.removeAttribute('aria-busy');
  [...$app.querySelectorAll('.rt-chips, .rt-scroll')].forEach((el, i) => { el.scrollTop = scroll[i] || 0; });
  if(!isManager()&&!personalRotation)$app.querySelectorAll('[data-pid],[data-post],[data-line],[draggable]').forEach(el=>{el.removeAttribute('tabindex');el.draggable=false;if(el.tagName==='BUTTON')el.disabled=true;});
  if (tab === 'draft'){[...$app.querySelectorAll(draftDetails)].forEach((el,i)=>{el.open=expanded[i]||false;});bindDraft();dailyPendingUI();}
  restoreShiftFocus?.();
  if (focusedLineToggle) $app.querySelector(`[data-f-toggle-line="${CSS.escape(focusedLineToggle)}"]`)?.focus({preventScroll:true});
  if(pageScroll){for(const [el,x,y] of pageScroll.parents){el.scrollLeft=x;el.scrollTop=y;}window.scrollTo({left:pageScroll.x,top:pageScroll.y,behavior:'instant'});}
  if (tab === 'roster') bindRoster();
  if (tab === 'settings') bindSettings();
};

let rotationPageReady = false;
RT.load = async () => {
  if (!me) {
    me = await rtApi('/api/rotation-board/whoami');
    if (!visibleRotationTab(tab) || personalRotation) tab = 'board';
    if(me.capabilities.admin_tabs){
      const revision=me.capabilities.admin_revision;
      const accessTimer=setInterval(async()=>{
        if(document.hidden)return;
        try{
          const user=await rtApi('/api/me');
          if(user.admin_revision!==revision)location.replace('/');
        }catch{ /* the next authenticated board read also revalidates access */ }
      },5000);
      window.addEventListener('pagehide',()=>clearInterval(accessTimer),{once:true});
    }
    renderWho();
  }
  await loadLive(personalRotation ? '/api/rotation-board/me' : '/api/rotation-board/board');
  if (!rotationPageReady && RT.data) {
    renderTabs();
    if (me.capabilities.admin_tabs||isManager()||!personalRotation&&me.capabilities.can_maintain_week) openTab();
    rotationPageReady = true;
  }
};

$app.addEventListener('submit', async event => {
  const form = event.target.closest('[data-exception-report]');
  if (!form) return;
  event.preventDefault();
  const person = RT.data?.person;
  if (!personalRotation || !person?.canReportException || confirmationBlocked()) return;
  const reason = new FormData(form).get('reason')?.trim();
  if (!reason) return;
  RT.submitting = true;
  form.querySelector('button').disabled = true;
  try {
    const result = await rtPost('/api/rotation-board/me/act', {action:'resolve_exception',pid:person.pid,
      reason,confirmation_token:form.dataset.confirmationToken,attraction_id:RT.data.attraction_id});
    toast(result.recovered?'异常已提交，已重新获取轮岗安排':'异常已提交，请等待现场负责人处理');
    await RT.load();
  } catch (error) {
    toast(error.message, true);
  } finally {
    RT.submitting = false;
    form.querySelector('button').disabled = false;
  }
});

async function confirmPersonalDeparture(person) {
  if (confirmationBlocked() || !person.canDepart) return;
  const token=person.confirmationTokens.depart;
  if(RT.data.person?.confirmationTokens?.depart!==token)return;
  const task=person.task;
  RT.submitting=true;
  storePendingConfirmation({token,pid:person.pid,date:RT.data.clock.date});
  try{
    const result=await rtPost('/api/rotation-board/me/act',{action:'depart',pid:person.pid,
      confirmation_token:token,accept_latest_route:true,expected_line:task?.line||person.assign?.line,
      expected_push7:task?.push7Route??null,expected_opening:task?.openingRoute??null,
      expected_kind:task?.kind,expected_route:task?.routeSignature??null});
    storePendingConfirmation(null);
    if(!showDepartureReceipt(result.result))toast('上岗结果待核对，请查看最新安排',true);
  }catch(error){if(!error.uncertain)storePendingConfirmation(null);toast(error.message,true);}
  finally{RT.submitting=false;scheduleLoad();}
}

$app.addEventListener('click', event => {
  if(event.target.closest('[data-opening-settings]')&&tab==='board'&&me.capabilities.can_manage&&RT.data?.day?.prestartPlanRevision){
    void openOpeningSettings();
    return;
  }
  if(personalRotation&&event.target.closest('[data-personal-route]')){
    const receipt=RT.data.confirmations?.find(r=>r.action==='depart'&&!['reversed','superseded'].includes(r.status));
    if(receipt?.task){
      const p=RT.data.person;
      const adjusted=p?.line!==receipt.line||p?.post!==receipt.post||p?.confirmationSequence!==receipt.sequence;
      openModal(`<h3>本次已确认推岗路线</h3>${adjusted?'<p role="alert">安排已调整，请核对当前岗位及现场最新指令。以下为本次已确认路线。</p>':''}${RotationTaskPresentation.departureReceipt(receipt)}<button type="button" class="secondary" data-close>关闭</button>`);
    }
    return;
  }
  const button = event.target.closest('[data-member-act]');
  if (!button || button.disabled || !personalRotation || RT.data?.readOnly || !RT.data?.person) return;
  if(button.dataset.memberAct==='depart'){void confirmPersonalDeparture(RT.data.person);return;}
  confirmRotation(RT.data.person, button.dataset.memberAct, '/api/rotation-board/me/act');
});

document.getElementById('rtSwitch').onclick = () => {
  location.href = portalPath('/?view=actionCenter');
};

(async () => {
  try {
    await RT.load();
  } catch (error) {
    $app.innerHTML = `<section class="panel rt-empty"><h2>无法进入轮岗</h2><p>${esc(error.message)}</p></section>`;
    if (error.status === 401 || error.status === 403) return;
  }
  connectLive();
  startLocalTicker();
})();
