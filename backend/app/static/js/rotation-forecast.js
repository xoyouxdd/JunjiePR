'use strict';
let forecastDrag=null;
let forecastPostClickTimer;
const forecastPhoneLayout=window.matchMedia('(max-width:760px), (pointer:coarse) and (max-height:600px)');
const forecastCollapsedPhoneLines=new Set();
let forecastFoldDate;
const FORECAST_POOL_LABELS={pending:'待确定休息',rest:'休息区',meal:'吃饭区',away:'圈外人员',other:'其他人员'};
// Version 2 forecast board.
function forecastActive(){return RT.data?.day?.ruleVersion===2;}
function forecastOperator(){return !forecastScreen()&&typeof isManager==='function'&&isManager();}
function forecastScreen(){return document.body.classList.contains('rotation-screen');}
function forecastPostOperator(){return forecastOperator()&&!forecastScreen();}
function forecastPhoneBoard(){
  return !forecastScreen()&&forecastPhoneLayout.matches;
}
function forecastClock(value){
  if(!Number.isFinite(value))return '—';
  const seconds=Math.round(value*60),day=Math.floor(seconds/86400);
  return `${day===1?'次日 ':day>1?'+'+day+'日 ':''}${pad2(Math.floor(seconds/3600)%24)}:${pad2(Math.floor(seconds/60)%60)}:${pad2(seconds%60)}`;
}
function forecastShiftFields(start,end,offset=0){
  const day=Number.isFinite(start)?Math.floor(start/1440):offset;
  return `<label>开始日期<select name="start_day_offset"><option value="0">本工作日</option><option value="1" ${day===1?'selected':''}>次日</option></select></label><label>开始<input type="time" name="start" value="${Number.isFinite(start)?hm(start):''}" required></label><label>结束<input type="time" name="end" value="${Number.isFinite(end)?hm(end):''}" required></label><p class="field-hint">结束时间不晚于开始时间时，按跨零点班次处理。</p>`;
}
function forecastPath(){return forecastScreen()?`${rotationScreenApi}/act`:'/api/rotation-board/act';}
async function forecastSend(body){
  const result=await rtPost(forecastPath(),body);
  await RT.load().catch(error=>toast('操作已保存，刷新失败：'+error.message,true));
  return result;
}
function forecastRoutes(task){return `<ul>${(task?.routes||[]).map(r=>`<li>${esc(r.name)}：${esc(r.from)} → ${esc(r.to)}</li>`).join('')}</ul>`;}
function forecastOverdue(p,n){
  if(p.state==='exception')return '<span class="rt-forecast-overdue">已超时</span>';
  if(!p.canDepart||p.task?.deadlineAt===null)return '';
  // The deadline includes closed-line pauses and delayed openings.
  const deadline=p.task?.deadlineAt,windowMinutes=p.task?.timeoutWindowMinutes??3;
  const start=Number.isFinite(deadline)?deadline-windowMinutes:p.readyAt;
  if(!Number.isFinite(start)||!Number.isFinite(n)||n<start)return '';
  const seconds=Math.floor(Math.max(0,n-start)*60+1e-6);
  return `<span class="rt-forecast-overdue" title="从可上岗起累计，满${windowMinutes}分钟进入异常池">超时${Math.floor(seconds/60)}分${pad2(seconds%60)}秒</span>`;
}
function forecastPostCheckIn(post,p){
  return p?.canBatchCheckIn&&(p.state==='onpost'||post.pendingCheckIn);
}
function forecastUnclaimedMealVisible(day,p){
  const eligible=p?.canMarkUnclaimedMeal??(p?.mealEligible&&!p.ate);
  return eligible&&day.personNameMarks?.[p.pid]?.meal!==false;
}
function forecastNameMarkBadges(day,p){
  return forecastUnclaimedMealVisible(day,p)?'<span class="rt-badge meal" data-f-name-mark-badge="meal">未休饭</span>':'';
}
function forecastLineCard(L,n,ops,{day=RT.data.day,viewOnly=false,expandScreenE=false,maxPosts=0}={}){
  const manage=!viewOnly&&forecastOperator(),editPosts=manage&&forecastPostOperator(),personTag=manage?'button':'span',screen=forecastScreen();
  const phone=forecastPhoneBoard();
  const times=`<span class="rt-sort-times"><span class="rt-sort-time" title="当前线路排序时间">${forecastClock(L.sortAt||0)}</span><span class="rt-previous-sort-time">上次 ${forecastClock(L.previousSortAt)}</span></span>`;
  const collapsed=typeof rotationLineCollapsed==='function'&&rotationLineCollapsed(L);
  const status=collapsed?'未开线':`${L.posts.filter(x=>x.open&&!x.hold&&x.mode101?.phase!=='fixed').length}/${L.posts.length}岗`;
  const toggleE=screen&&!viewOnly&&L.id==='E';
  const headTag=toggleE?'button':'div';
  const headAttrs=toggleE?` type="button" data-screen-toggle-e aria-expanded="${expandScreenE}" aria-label="${expandScreenE?'收起':'展开'} E 线岗位"`
    :viewOnly?'':` data-f-head="${esc(L.id)}"${manage?' tabindex="0" role="button"':''}`;
  const showPhoneToggle=phone&&manage&&!collapsed&&L.posts.length>0;
  if(manage&&forecastFoldDate!==day.date){
    forecastCollapsedPhoneLines.clear();
    forecastFoldDate=day.date;
  }
  const phoneCollapsed=showPhoneToggle&&forecastCollapsedPhoneLines.has(L.id);
  const postsId=showPhoneToggle?`rt-phone-posts-${encodeURIComponent(L.id)}`:'';
  const lineGroup=`g-${esc(L.group||'')}`;
  const caption=`<span class="rt-lid">${rotationDutyIcon(L.id, 'line-glyph')}${esc(L.id)}</span>${collapsed?'':times}${L.adding?'<span class="rt-badge">加岗</span>':''}<span>${status}</span>`;
  const toggleText=phoneCollapsed?'展开':'收起';
  const head=showPhoneToggle
    ?`<div class="rt-line-head rt-phone-line-head ${lineGroup}"><div class="rt-phone-line-menu"${headAttrs}>${caption}</div><button type="button" class="rt-phone-line-toggle" data-f-toggle-line="${esc(L.id)}" aria-controls="${postsId}" aria-expanded="${!phoneCollapsed}" aria-label="${toggleText} ${esc(L.id)} 线路">${toggleText}</button></div>`
    :`<${headTag} class="rt-line-head ${lineGroup}"${headAttrs}>${caption}</${headTag}>`;
  const hideRows=toggleE?!expandScreenE:collapsed;
  const rows=hideRows?'':L.posts.map((post,i)=>{
    const p=day.persons.find(p=>p.pid===post.occ),drag=manage&&!phone&&p&&!post.hold&&!post.plannedHold?' draggable="true" data-f-drag="'+esc(p.pid)+'"':'';
    const addTime=pendingAddTime(post)||(post.openingStatus?post.openAt:null);
    const adding=addTime||post.openingStatus;
    const marker=post.mode101,modeControl=manage&&marker;
    const leaving=marker?.phase==='return'&&marker.target===null&&p?.preparing==='推下班';
    const goal=leaving?'接替后下班':p?.pendingAwayRequest?'等待接替出圈':
      marker?.target===null?'待下线':L.posts.find(slot=>slot.key===marker?.target)?.name||post.name;
    const displayName=p&&marker?`${p.name}（${goal}）`:p?.name;
    const status=post.openExpired?'加岗已失效':adding?(post.openingStatus?'准备加岗':'待加'):post.prearranged||p?.state==='notyet'?'预排':post.open?(p?'在岗':'空岗'):'未开岗';
    const label=editPosts?`<button type="button" class="rt-pn"${phone||!L.active||post.plannedHold||post.hold?'':' draggable="true" title="点击操作，双击或 F2 改名，拖拽交换岗位"'} data-f-post="${esc(L.id)}#${i}" data-f-post-key="${esc(post.key)}" aria-label="${esc(post.name)}，岗位操作" aria-haspopup="dialog">${esc(post.name)}</button>`:`<span class="rt-pn"${screen?` title="${esc(post.name)}"`:''}>${esc(post.name)}</span>`;
    const canAct=!viewOnly&&!day.readOnly&&(manage||screen);
    const canCorrect=canAct&&post.missedCheckIn&&p?.canCorrectCheckIn;
    const canCheckIn=canAct&&!canCorrect&&forecastPostCheckIn(post,p);
    const attendanceBadge=(post.missedCheckIn||p?.missedCheckIn)&&!canCorrect
      ?'<small class="rt-badge rt-missed-attendance">未答到</small>'
      :post.pendingCheckIn&&!(screen&&canCheckIn)?'<small class="rt-badge prep">未签到</small>':'';
    const checkIn=canCorrect
      ?`<button type="button" class="rt-badge rt-missed-attendance rt-post-check-in" data-f-correct-check-in="${esc(p.pid)}" title="补记已到">未答到</button>`
      :canCheckIn?`<button type="button" class="secondary rt-post-check-in" data-f-check-in="${esc(p.pid)}"${screen?` aria-label="${esc(p.name)}签到"`:''}>已到</button>`:'';
    const continued=p?.state==='onpost'&&marker?.phase!=='fixed'&&rotationContinuedBatchPost(day,L,post,p.batchOnPost);
    const batch=!continued&&p?.state==='onpost'&&p.batchOnPost!=null&&marker?.phase!=='fixed';
    const end=rotationPostShiftEnd(p);
    const shiftNote=p?.note?`<small class="rt-sub">${esc(p.note)}</small>`:'';
    const notices=rotationSevenBadge(p,p?.state==='notyet'&&p.start===420)+attendanceBadge+forecastNameMarkBadges(day,p)
      +(p?.preparing?'<span class="rt-badge prep">'+preparingText(p.preparing)+'</span>':'')
      +(post.hold||post.plannedHold?`<span class="rt-badge post-hold">${post.hold?'定岗':'预予定岗'}</span>`:'');
    const schedule=rotationPostScheduleLabel(post);
    const timingBadge=schedule?`<span class="rt-plan-time">${esc(schedule)}</span>`:'';
    const addNotice=p&&addTime?`<span class="rt-badge prep">待加 ${esc(addTime)}</span>`:'';
    const rowClass=`rt-post${post.open?'':' closed'}${status==='未开岗'&&!p?' rt-unopened':''}${adding?' pending-add':''}${p?.preparing?' prep':''}${batch?' rt-batch-on-post':''}${continued?' rt-batch-continued':''}${marker?.phase==='fixed'?' rt-mode101-fixed':''}${screen?'':' rt-post-compact'}`;
    const rowAttrs=viewOnly?'':`data-f-slot="${esc(L.id)}#${i}" data-f-slot-key="${esc(post.key)}"`;
    const modeDrag=marker?.phase==='fixed'&&!post.hold&&p?.state==='onpost'?drag:'';
    const workerAttrs=modeControl?` type="button" data-mode101-post="${esc(post.key)}"${modeDrag}`:manage&&p?` type="button" data-f-person="${esc(p.pid)}"${drag}`:editPosts?` type="button" data-f-vacant="${esc(L.id)}#${i}" data-f-post-key="${esc(post.key)}" aria-haspopup="dialog"`:'';
    if(!screen){
      const entry=p?.state==='onpost'?rotationPostEntryTime(p):'';
      const summary=p?`<span class="rt-post-name" title="${esc(displayName)}">${esc(displayName)}</span>${end?`<span class="rt-post-end-label">下班 ${end}</span>`:''}`
        :`<span>${esc(post.openExpired?status:adding?(post.openingStatus?'等待接替':'待加岗'):status)}</span>${addTime?`<time>${esc(addTime)}</time>`:''}`;
      const detail=p?entry+shiftNote+notices+timingBadge+(status==='预排'?'<span class="rt-post-slot-status">预排</span>':'')
        :pendingCloseTime(post)?`<span class="rt-plan-time">${esc(post.closeAt)} 撤</span>`:'';
      const tag=p||modeControl||editPosts?personTag:'span';
      const batchLabel=batch?' title="系统批量上岗"':'';
      return `<div class="${rowClass}" ${rowAttrs}${batchLabel}>${label}<${tag} class="rt-who-name"${workerAttrs}>
        <span class="rt-post-person-main">${summary}</span>${detail?`<span class="rt-post-person-detail">${detail}</span>`:''}</${tag}>${checkIn}</div>`;
    }
    const who=displayName||(status==='准备加岗'?'等待接替':status==='待加'?'待加岗':status);
    const screenName=`<span class="rt-post-name" title="${esc(who)}">${esc(who)}</span>`;
    const timing=p&&end?`<span class="rt-screen-post-meta" title="下班 ${esc(end)}"><span class="rt-screen-post-end-prefix">下班 </span>${end}</span>`:
      !p&&addTime?`<time class="rt-screen-post-meta" title="计划加岗时间">${esc(addTime)}</time>`:'';
    const note=p?.note?`<small class="rt-screen-post-note" title="${esc(p.note)}">${esc(p.note)}</small>`:'';
    const marks=addNotice+notices+(status==='预排'&&p?'<small class="rt-badge prep">预排</small>':'');
    const footer=marks||checkIn?`<span class="rt-screen-post-footer"><span class="rt-screen-slot-marks">${marks}</span>${checkIn}</span>`:'';
    const details=note||footer?`<span class="rt-screen-post-details">${note}${footer}</span>`:'';
    return `<div class="${rowClass}" ${rowAttrs}${batch?' title="系统批量上岗"':''}>${label}<span class="rt-who-name rt-post-person-main">${screenName}${timing}</span>${details}</div>`;
  }).join('')+rotationLineSpaces(L,maxPosts);
  const eRows=toggleE?` style="--screen-e-rows:${expandScreenE?L.posts.length+1:1}"`:'';
  const posts=showPhoneToggle?`<div class="rt-phone-posts" id="${postsId}"${phoneCollapsed?' hidden':''}>${rows}</div>`:rows;
  return `<div class="rt-line${L.active?'':' off'}${hideRows||phoneCollapsed?' is-collapsed':''}${toggleE?' rt-screen-e-line':''}${screen?'':' rt-compact-line'}"${eRows}>${head}${posts}</div>`;
}
function forecastPreparing(p){return p.upcomingShift||p.state==='notyet'&&(p.canBatchCheckIn||p.batchCheckedIn);}
function sortBoardingQueue(people){
  return people.sort((a,b)=>(a.boardingOrder??Number.MAX_SAFE_INTEGER)-(b.boardingOrder??Number.MAX_SAFE_INTEGER));
}
function forecastPoolData(day){
  const posted=new Set(day.lines.flatMap(l=>l.posts.map(x=>x.occ).filter(Boolean)));
  const people=[...day.persons.filter(p=>p.state!=='onpost'&&(!posted.has(p.pid)||p.upcomingShift&&!openingShift(p))),...rosterSickPeople(day),...weeklyOffPeople(day)];
  const outside=people.filter(outsideKind),inside=people.filter(p=>!outsideKind(p));
  const pending=p=>p.initialPool==='pending'||!p.initialPool&&(opWaiting(p)||['pending','walkback','op'].includes(p.state));
  const rest=p=>!p.plannedOther&&p.initialPool!=='meal'&&!pending(p)&&(forecastPreparing(p)||plannedRestLabel(p)||p.state==='rest'||p.state==='ready'&&p.breakKind!=='meal');
  const definitions=[['pending',FORECAST_POOL_LABELS.pending,pending],
    ['meal',FORECAST_POOL_LABELS.meal,p=>p.initialPool==='meal'||p.state==='meal'||p.state==='ready'&&p.breakKind==='meal'],
    ['rest',FORECAST_POOL_LABELS.rest,rest],
    ['away',FORECAST_POOL_LABELS.away,outsideKind],['other',FORECAST_POOL_LABELS.other,p=>p.initialPool!=='meal'&&!pending(p)&&!rest(p)&&['notyet','other','done','excluded'].includes(p.state)],
    ['exception','异常池',p=>p.state==='exception']];
  return definitions.map(([key,title,filter])=>{
    const list=key==='away'?outside:inside.filter(filter);
    return [key,title,key==='rest'?sortBoardingQueue(list):list];
  });
}

function renderRotationTotals(container, day, now, pools) {
  const live = day?.ruleVersion === 2 && !day.readOnly && day.status !== 'ended';
  container.hidden = !live;
  if (!live) return;
  const showPoolCounts = container.hasAttribute('data-pool-totals');
  if (!container.firstElementChild) {
    const posts = ['posts', '岗位数', '启用线路中当前开放的岗位数'];
    const sick = ['sick', '病假人数', '当前时刻处于病假时段的人数'];
    const away = ['away', '出圈人数', '当前已出圈的人数'];
    const metrics = showPoolCounts
      ? [posts, sick, away, ...['pending', 'rest', 'meal'].map(key => [key, FORECAST_POOL_LABELS[key], '当前区域内的人数'])]
      : [posts, ['rest', '休息含待确认', '休息中与待确认休息的人数'], sick, away];
    container.innerHTML = metrics.map(([key, label, description]) =>
      `<span title="${description}">${rotationDutyIcon(key, 'mini-glyph')}${label} <strong data-rotation-total="${key}"></strong></span>`).join('');
  }
  const { rest, pending, meal, away } = Object.fromEntries(
    (pools ?? forecastPoolData(day)).map(([key, , people]) => [key, people]));
  const totals = {
    posts: day.lines.reduce((count, line) => count + (line.active ? line.posts.filter(post => post.open).length : 0), 0),
    pending: pending.length,
    rest: showPoolCounts ? rest.length : rest.filter(p => !p.canDepart && !p.canBatchCheckIn && !p.awaitingShiftEntry &&
      (p.state === 'rest' || p.state === 'ready')).length + pending.filter(p => p.state !== 'notyet').length,
    meal: meal.length,
    sick: away.filter(p => outsideKind(p) === '病假' &&
      (!Number.isFinite(p.start) || now >= p.start) && (!Number.isFinite(p.end) || now < p.end)).length,
    away: away.filter(p => p.state === 'away' && outsideKind(p) === '出圈').length,
  };
  for (const count of container.querySelectorAll('[data-rotation-total]')) {
    const total = String(totals[count.dataset.rotationTotal]);
    if (count.textContent !== total) count.textContent = total;
  }
}

function forecastRestDetail(p, n, pool, screen) {
  const prefix = p.breakKind === 'meal_rest' ? '饭后休息 · ' : '';
  const duration = prefix + Math.max(0, Math.ceil((p.readyAt ?? n) - n)) + '分钟';
  const clock = forecastClock(pool==='rest'?(p.boardingAt??p.readyAt):p.readyAt);
  if (screen && (pool === 'meal' || pool === 'rest')) {
    const minute = clock.replace(/:\d{2}$/, '');
    return `${duration}<br><span class="rt-screen-ready-at">${minute}&nbsp;可上岗</span>`;
  }
  return `${duration} · ${clock}可上岗`;
}

function forecastScreenBoardButton(p){
  const allowedAt=Math.max(...[p.readyAt,p.boardingAt,p.task?.allowedAt,p.assign?.notBefore].filter(Number.isFinite));
  const deadline=p.task?.deadlineAt;
  if(!p.canDepart&&!Number.isFinite(allowedAt))return '';
  const action=p.canDepart?` data-f-board="${esc(p.pid)}"`:'';
  const start=Number.isFinite(allowedAt)?` data-screen-board-at="${allowedAt}"`:'';
  const stop=Number.isFinite(deadline)?` data-screen-board-deadline="${deadline}"`:'';
  return `<button type="button" class="primary rt-screen-board-button" data-screen-board-button${p.state==='meal'||p.breakKind==='meal_rest'?' data-meal-break':''}${action}${start}${stop}${p.canDepart?'':' disabled'}><span class="rt-screen-board-label">${p.canDepart?'上岗':'休息至'}</span> <span class="rt-screen-countdown"></span></button>`;
}

const screenNameSegmenter=typeof Intl.Segmenter==='function' ? new Intl.Segmenter('zh') : null;
const screenAssignmentBadges=new Map([
  ['off', {label:'推下班', tone:'warn'}],
  ['opening', {label:'加岗', tone:'ok'}],
  ['out', {label:'推出圈', tone:'warn'}],
  ['sick', {label:'推病假', tone:'danger'}],
  ['push7', {label:'推7点', tone:'info'}],
  ['vacancy', {label:'补空岗', tone:'info'}],
  ['mode101_exit', {label:'待下线', tone:'warn'}],
]);

function forecastScreenName(p, showEnd=true){
  const full=p.name||'';
  const letters=screenNameSegmenter ? Array.from(screenNameSegmenter.segment(full), item=>item.segment) : Array.from(full);
  const fullName=letters.length>4 ? ` title="${esc(full)}" aria-label="${esc(full)}"` : '';
  const name=`<strong class="rt-screen-person-name${letters.length>=4?' is-four':''}"${fullName}>${esc(letters.slice(0,4).join(''))}</strong>`;
  const end=showEnd&&Number.isFinite(p.end) ? `<small class="rt-screen-person-end">${shortRotationShift(p)}</small>` : '';
  const note=[...new Set([p.opDuty,p.note!==p.away?.reason?p.note:null].filter(Boolean))].map(esc).join(' · ');
  return `<span class="rt-name-row rt-screen-person-row${end?'':' no-end'}">${name}${end}${note?`<small class="rt-screen-person-note">${note}</small>`:''}</span>`;
}

function forecastScreenAssignment(assignment){
  const badge=screenAssignmentBadges.get(assignment.kind);
  const mark=badge ? `<span class="rt-screen-task-badge ${badge.tone}" title="${esc(assignment.why||badge.label)}">${badge.label}</span>` : '';
  return `<div class="rt-screen-assignment"><span class="rt-go">预计 ${esc(assignment.line)}</span>${mark}</div>`;
}

function forecastPoolCard(p,key,n,{manage=false,screen=false,viewOnly=false,day=RT.data.day}={}){
  const drag=manage&&!forecastPhoneBoard()&&(!day.prestartPlanRevision||p.rosterSick||p.role==='rotation')?` draggable="true" data-f-drag="${esc(p.pid)}"`:'';
  const nameMarks=forecastNameMarkBadges(day,p);
  if(p.rosterAway||p.rosterSick){
    const editable=manage&&day.status==='live';
    const canMove=manage&&p.rosterSick&&day.rosterSickPoolMoves;
    const name=screen?forecastScreenName(p,!p.rosterAway):editable?`<button type="button" class="rt-forecast-name" data-f-person="${esc(p.pid)}">${esc(p.name)}</button>`:`<span class="rt-nm">${esc(p.name)}</span>`;
    const detail=p.rosterSick?sickLeaveLabel(p):`${p.weeklyMark} · ${p.weeklyShift||'无班次'}`;
    return `<div class="rt-chip dim"${canMove?drag:''}>${name}${nameMarks}<span class="rt-sub">${esc(detail)}</span></div>`;
  }
  const confirm=manage||screen,personTag=manage?'button':'span';
  const mealDrag=screen&&key==='rest'&&p.confirmationTokens?.rest_to_meal
    ?` draggable="true" data-f-drag="${esc(p.pid)}" title="拖到吃饭区"`:'';
  const upcoming=forecastPreparing(p),ready=!!p.canDepart,rest=['rest','meal','ready'].includes(p.state);
  const batch=p.batchPreview&&globalThis.RotationTaskPresentation.batchDestination(p.batchPreview,hm);
  const a=upcoming?p.previewAssign:p.assign,route=batch?null:upcoming?a:p.task;
  const openingRelief=screen&&upcoming&&a?.kind==='push7'&&(a.departAt??p.start)<=p.start;
  const placement=openingRelief?null:plannedRestLabel(p);
  const canCheckIn=confirm&&!viewOnly&&p.canBatchCheckIn;
  const screenBoarding=screen&&rest&&!viewOnly&&!canCheckIn?forecastScreenBoardButton(p):'';
  const exceptionAction=!viewOnly&&key==='exception'&&p.canReportException&&p.confirmationTokens?.resolve_exception
    ?`<button type="button" class="primary" data-f-exception="${esc(p.pid)}">${forecastExceptionLabel(p)}</button>`:'';
  const detail=screenBoarding?(p.state==='meal'?'用餐中':p.breakKind==='meal_rest'?'饭后休息':''):key==='away'?esc([outsideRosterDetail(p),globalThis.RotationTaskPresentation.awayTime(p,n,hm)].filter(Boolean).join(' · ')).replaceAll('\n',screen?' ':'<br>'):opWaiting(p)?(p.state==='notyet'?`OP · ${hm(p.start)}到班`:'OP'):placement?esc(placement):upcoming?`准备上班 · 距到班 ${Math.max(0,Math.ceil(p.start-n))} 分钟`:p.awaitingShiftEntry?(ready?'准备上班 · 已到班':'准备上班 · 已到班，等待安排'):p.exception?`原预计 ${esc(p.exception.assignment?.line||'')} · ${forecastClock(p.exception.allowedAt)}可上岗 · ${forecastClock(p.exception.at)}进异常池`:rest?forecastRestDetail(p,n,key,screen):p.state==='notyet'?`${forecastClock(p.start)}到班`:p.state==='done'?'已下班':'';
  const name=screen?forecastScreenName(p,key!=='rest'&&key!=='meal'):rotationName(p);
  const checkInAction=canCheckIn?`<button type="button" class="primary" data-f-check-in="${esc(p.pid)}">已到</button>`:'';
  const overdue=!screen||p.state==='exception'?forecastOverdue(p,n):'';
  const boardButton=screen?screenBoarding:manage&&ready?`<button type="button" class="primary" data-f-board="${esc(p.pid)}">可上岗</button>`:'';
  const badges=rotationSevenBadge(p,p.state==='notyet'&&p.start===420)+(p.missedCheckIn?'<small class="rt-badge rt-missed-attendance">未答到</small>':'')+nameMarks+overdue;
  const assignment=batch?(screen?`<div class="rt-screen-assignment">${batch}</div>`:batch)
    :a?(screen?forecastScreenAssignment(a):`<span class="rt-go">预计 ${esc(a.line)}${a.why?' · '+esc(a.why):''}${a.batchSize>1?' · 同分钟预计'+a.batchSize+'人':''}</span>`):'';
  const personAction=manage?` data-f-person="${esc(p.pid)}"`:'';
  const screenStatus=screen&&badges?`<div class="rt-screen-person-status">${badges}</div>`:'';
  const checkIn=canCheckIn?checkInAction:upcoming&&p.batchCheckedIn?'<span class="rt-sub">已签到</span>':'';
  const forecastDetail=!screen&&route?.routes?.length?`<details class="rt-forecast-detail"><summary>预计路线</summary>${forecastRoutes(route)}</details>`:'';
  const arrive=confirm&&['pending','walkback','op'].includes(p.state)
    ? `<button type="button" class="primary" data-f-arrive="${esc(p.pid)}">${screen?'去休息':'确认休息／吃饭'}</button>` : '';
  return `<div class="rt-chip${ready?' rt-can-board':''}"${drag}>`
    + `<div class="rt-forecast-person-head"><${personTag}${manage?' type="button"':''} class="rt-forecast-name"${personAction}${mealDrag}>${name}</${personTag}>${screen?'':badges}</div>`
    + `${screen?assignment:''}${screenStatus}${detail?`<span class="rt-sub">${detail}</span>`:''}${exceptionAction}${checkIn}`
    + `${screen?'':assignment}${forecastDetail}${boardButton}${arrive}</div>`;
}

function forecastPools(n,{day=RT.data.day,viewOnly=false}={}){
  const manage=!viewOnly&&forecastOperator(),screen=forecastScreen();
  const unseat=manage&&day.prestartPlanRevision&&me.capabilities.can_manage?
    '<div class="rt-daily-return" data-f-pool="unseat">拖入姓名移回待安排区</div>':'';
  return unseat+forecastPoolData(day).map(([key,title,list])=>{
    const card=p=>forecastPoolCard(p,key,n,{manage,screen,viewOnly,day});
    const groups=key==='other';
    const contents=groups?workflowShiftGroups(list,card,day):`<div class="rt-chips${list.length?'':' empty'}">${list.map(card).join('')||'暂无'}</div>`;
    return `<section class="rt-sect${key==='other'?' rt-others':''}${list.length?'':' is-empty'}"${viewOnly?'':` data-f-pool="${key}"`}><h2>${rotationPoolTitle(key, title)}<span class="rt-n">${list.length}</span>${manage&&key!=='exception'?'<button type="button" class="secondary rt-pool-add" data-f-add>新增人员</button>':''}</h2>${contents}</section>`;
  }).join('');
}
function forecastConfirm(p){
  if(RT.submitting||RT.pendingConfirmation){toast('正在核实此前确认，请稍候',true);return;}
  if(!p?.canDepart){toast('餐休尚未结束或此人已退出预排',true);return;}
  const task=p.task;
  if(!task)return;
  const body={action:'depart',pid:p.pid,confirmation_token:p.confirmationTokens.depart,accept_latest_route:true,
    expected_line:task.line,expected_push7:task.push7Route??null,expected_opening:task.openingRoute??null,
    expected_kind:task.kind,expected_route:task.routeSignature??null};
  const date=RT.data.day.date;
  const basis=`<p>预计 ${esc(task.line)}线 · ${esc(task.reason||'')}${Number.isFinite(task.sortAt)?` · 表头 ${esc(forecastClock(task.sortAt))} · ${task.participatingPosts}个参与岗位`:''}</p>`;
  confirmBox(`${esc(p.name)} · 确认上岗`,`${basis}${workflowComparison({task})}<p>确认后按最新站位安排，请按回执路线接替。</p>`,'确认上岗',async()=>{
    const current=personOf(p.pid);
    if(RT.data?.day?.date!==date||!current?.canDepart||current.confirmationTokens?.depart!==body.confirmation_token){
      toast('人员状态已变化，请查看最新安排',true);return true;
    }
    const origin=document.querySelector('#rtModal .rt-card');
    RT.submitting=true;
    storePendingConfirmation({token:body.confirmation_token,pid:p.pid,date});
    try{
      const result=await rtPost(forecastPath(),body);
      storePendingConfirmation(null);
      if(origin?.isConnected&&!showDepartureReceipt(result.result))toast('上岗结果待核对，请查看最新安排',true);
    }catch(error){if(!error.uncertain)storePendingConfirmation(null);toast(error.message,true);}
    finally{RT.submitting=false;scheduleLoad();}
    return true;
  },{lockWhileSubmitting:true});
  activeRotationConfirmation={pid:p.pid,date,token:body.confirmation_token,tokenAction:'depart'};
}
function forecastArrive(p){
  const date=RT.data.day.date,mealSignature=JSON.stringify(p.mealOptions);
  const choices=p.mealOptions?.forced?'<option value="meal">吃饭（已到强制饭点）</option>':'<option value="rest">休息</option>'+(p.mealOptions?.canChoose?'<option value="meal">吃饭</option>':'');
  const reserve=p.mealOptions?.reserveText?`<p class="field-hint">${esc(p.mealOptions.reserveText)}。基础用餐条件及强制饭点沿用现有规则。</p>`:'';
  formBox(`${p.name} · 确认餐休`,'<label>本次安排<select name="kind">'+choices+'</select></label>'+reserve,(values, form)=>{
    const repeat=values.kind==='meal'&&p.ate;
    const send=()=>forecastRun({action:'arrive',pid:p.pid,confirmation_token:p.confirmationTokens.arrive,meal_choice:values.kind,repeat_meal:repeat});
    return repeat?confirmRepeatMeal(send,form):send();
  });
  activeRotationConfirmation={pid:p.pid,date,token:p.confirmationTokens.arrive,tokenAction:'arrive',refresh:current=>{
    if(JSON.stringify(current.mealOptions)!==mealSignature){closeModal();toast('餐休条件已更新，请重新确认');}
  }};
}
function forecastPoolPerson(pid){
  const day=RT.data.day;
  const person=personOf(pid);
  if(person||!day.rosterSickPoolMoves)return person;
  const sick=rosterSickPeople(day).find(p=>p.pid===pid);
  return sick?{...sick,rosterDate:day.date}:weeklyOffPeople(day).find(p=>p.pid===pid);
}
function forecastNeedsShift(p){return p.rosterSick&&!(Number.isFinite(p.start)&&Number.isFinite(p.end));}
function dispatchNoteHint(){
  return typeof me!=='undefined' && me?.capabilities?.can_operate && !me.capabilities.admin_tabs
    ? '<p class="field-hint">手填的调度备注会在休息室大屏滚动显示，最长 1 小时。请勿填写私人信息，留空不播。</p>' : '';
}
function forecastAwayReasonField(){
  return '<label>出圈理由（选填）<textarea name="reason" rows="2" maxlength="500"></textarea></label>'+dispatchNoteHint();
}
function forecastHoldReasonField(){
  return '<label>定岗说明（选填）<input name="reason" maxlength="100"></label>'+dispatchNoteHint();
}
function forecastChoosePool(p, selected='pending', {allowAway=true,originalContext=null}={}){
  const context=p.rosterSick?null:originalContext||forecastPersonContext(p);
  const options=Object.entries(FORECAST_POOL_LABELS).filter(([key])=>allowAway||key!=='away')
    .map(([key,label])=>`<option value="${key}"${key===selected?' selected':''}>${label}</option>`).join('');
  const shift=forecastNeedsShift(p)?`<p class="field-hint">班表只标了病假。请补填当天班次，供餐休和上岗安排使用。</p>${forecastShiftFields()}`:'';
  const name=p.rosterSick?`<p>${esc(p.name)} · ${esc(sickLeaveLabel(p))}</p>`:'';
  formBox('移动人员池',`${name}<label>目标池<select name="pool">${options}</select></label>${shift}<div data-f-away-reason hidden>${forecastAwayReasonField()}</div>`,
    (v,form)=>forecastPoolMove(p,v.pool,form,v,context),{okText:'下一步',onOpen:host=>{
      const pool=host.querySelector('[name=pool]'),reason=host.querySelector('[data-f-away-reason]');
      const updateReason=()=>{reason.hidden=pool.value!=='away';reason.querySelector('textarea').disabled=reason.hidden;};
      pool.addEventListener('change',updateReason);
      updateReason();
    }});
}
function forecastExceptionLabel(p){
  return p.canResolveException?'填写原因并结束异常':'填写异常原因';
}
function forecastException(p){
  const token=p?.confirmationTokens?.resolve_exception;
  if(!p?.canReportException||!token||RT.data?.day?.status!=='live')return;
  const personal=!forecastScreen()&&!forecastOperator();
  const path=personal?'/api/rotation-board/me/act':forecastPath();
  const circle=RT.data.attraction_id;
  const submitText=p.canResolveException?'结束异常并重新排岗':'提交异常原因';
  formBox(`${esc(p.name)} · 填写异常原因`,'<label>异常原因<textarea name="reason" required maxlength="500"></textarea></label>',async values=>{
    const reason=values.reason.trim();
    if(!reason){toast('请填写异常原因',true);return false;}
    const result=await rtPost(path,{action:'resolve_exception',pid:p.pid,reason,confirmation_token:token,expected_recovery:p.canResolveException,
      ...(personal?{attraction_id:circle}:{})});
    await RT.load();
    if(result.duplicate){toast('这次异常已经提交，请以最新状态为准');return true;}
    const next=personOf(p.pid);
    if(!result.recovered)toast('原因已记录，当前仍在异常池');
    else toast(next?.canDepart?'异常已结束，可确认上岗':'异常已结束，请留意下一次上岗安排');
    return true;
  },{okText:submitText});
}
function forecastPersonStatus(p){
  if(p.requestedExit==='out')return '等待接替出圈';
  if(p.requestedExit==='sick')return '等待接替休病假';
  if(p.rosterAway)return p.weeklyMark;
  if(p.rosterSick)return '病假';
  if(p.state==='notyet'&&outsideKind(p))return outsideKind(p);
  if(p.state==='onpost')return [p.line&&`${p.line}线`,p.post].filter(Boolean).join(' · ')||'在岗';
  return {away:'已出圈',sick:'病假',pending:'待确认休息',walkback:'返回休息室',rest:'休息中',
    meal:'吃饭中',ready:'餐休结束',exception:'异常池',notyet:'未到班',done:'已下班',op:'OP',other:'其他人员',
    excluded:'不轮岗'}[p.state]||'';
}
function forecastMealMarkButton(p,day,{compact=false}={}){
  if(day.status!=='live'||!p?.canMarkUnclaimedMeal)return '';
  const label=forecastUnclaimedMealVisible(day,p)?'删除未休饭':'添加未休饭';
  const style=compact?'ghost rt-person-menu-meal':'secondary';
  return `<button type="button" class="${style}" data-f-meal-mark>${label}</button>`;
}
function bindForecastPersonStatusAction(host,selector,body,setSaving){
  const button=host.querySelector(selector);
  if(!button)return;
  button.onclick=async()=>{
    if(button.disabled)return;
    const controls=[...host.querySelectorAll('button:enabled')];
    setSaving(true);
    controls.forEach(control=>{control.disabled=true;});
    const saved=await forecastRun(body);
    setSaving(false);
    if(!button.isConnected)return;
    if(saved)closeModal();
    else controls.forEach(control=>{control.disabled=false;});
  };
}
function bindForecastMealMark(host,person,day,setSaving){
  if(!person?.canMarkUnclaimedMeal)return;
  bindForecastPersonStatusAction(host,'[data-f-meal-mark]',{
    action:'set_name_mark',pid:person.pid,date:day.date,mark:'meal',visible:!forecastUnclaimedMealVisible(day,person)
  },setSaving);
}
function forecastPlannedHold(p,day){
  for(const line of day.lines||[]){
    const index=line.posts.findIndex(post=>post.occ===p.pid&&post.plannedHold);
    if(index>=0)return line.id+'#'+index;
  }
  return null;
}
async function forecastPlanChange(day,body){
  if(!day.prestartPlanRevision||day.date!==RT.data.day?.date||!me.capabilities.can_manage){
    toast('预排已变化，请刷新后重试',true);return;
  }
  const owner=document.querySelector('#rtModal .rt-overlay');
  try{
    await rtPost('/api/rotation-board/daily/'+day.date,{...body,plan_revision:day.prestartPlanRevision});
    toast('预排已保存');
  }catch(error){return rotationSaveError(error,()=>RT.load(),owner);}
  await RT.load().catch(error=>toast(error.message,true));
}
function forecastHoldSlot(p,day){
  if(!day.prestartPlanRevision||!me.capabilities.can_manage||p.state!=='notyet')return null;
  for(const line of day.lines){
    const i=line.posts.findIndex(post=>post.occ===p.pid&&rotationPlanPerson(p,post,true).hold);
    if(line.active&&i>=0)return line.id+'#'+i;
  }
  return null;
}
function forecastPlanSeat(p,day){
  if(!day.prestartPlanRevision||!me.capabilities.can_manage||p.state!=='notyet')return null;
  for(const line of day.lines){
    const i=line.posts.findIndex(post=>post.occ===p.pid&&post.planKind);
    if(i>=0&&line.active)return {key:line.id+'#'+i,post:line.posts[i]};
  }
  return null;
}
function forecastPersonActions(p,day,plannedHold=forecastPlannedHold(p,day)){
  const actions=[],compact=[];
  if(p.rosterSick||p.rosterAway){
    if(p.rosterSick&&day.rosterSickPoolMoves)actions.push(['pool','移动到人员池']);
    return {actions,compact};
  }
  if(plannedHold)return {actions,compact};
  if(day.prestartPlanRevision&&me.capabilities.can_manage)compact.push(['plan_role','修改当日角色']);
  if(day.prestartPlanRevision&&p.role==='excluded'){
    compact.push(['shift','修改当天班次']);
    return {actions,compact};
  }
  const seat=forecastPlanSeat(p,day);
  const plan=rotationPlanPerson(p,seat?.post,true);
  if(day.prestartPlanRevision&&p.state==='notyet'&&outsideKind(p)&&me.capabilities.can_manage)
    actions.push(['plan_back','回圈，休息15分钟']);
  if(p.state==='away')actions.push(['back','回圈']);
  else if(!p.postHold&&!outsideKind(p)&&p.state!=='done'&&!p.requestedExit)actions.push(['away','出圈']);
  if(!p.postHold&&(!day.prestartPlanRevision||plan.movable))actions.push(['pool','移动到人员池']);
  if(plan.unseat)actions.push(['plan_unseat','移回待安排区']);
  if(p.canReportException)actions.push(['resolve_exception',forecastExceptionLabel(p)]);
  if(['rest','meal','ready'].includes(p.state))actions.push(['break_time','修改餐休剩余时间']);
  if(!p.postHold&&!p.requestedExit&&plan.movable&&!['done','excluded'].includes(p.state)){
    actions.push(['exchange','交换人员'],['place','安排到岗位']);
  }
  if(typeof boardOpeningEditor==='function'&&me.capabilities.can_manage&&(p.opDuty||p.role==='op'&&[300,315].includes(p.start)))compact.push(['opening_op','调整 OP / TR']);
  compact.push(['shift','修改当天班次']);
  if(forecastHoldSlot(p,day))actions.push(['plan_hold','设置持续定岗']);
  if(p.state==='onpost'&&!p.postHold)compact.push(['post_hold','设置持续定岗']);
  if(!p.postHold&&!p.requestedExit&&p.initialPool!=='sick'&&!['done','sick','excluded'].includes(p.state)){
    compact.push(['sick','病假']);
  }
  return {actions,compact};
}
function guardForecastMenu(host,day){
  const {date,prestartPlanRevision}=day;
  host.querySelector('.rt-card').addEventListener('click',event=>{
    if(event.target.closest('[data-close]'))return;
    const current=RT.data.day;
    if(current?.date===date&&current.prestartPlanRevision===prestartPlanRevision)return;
    event.preventDefault();
    event.stopImmediatePropagation();
    closeModal();
    toast('班表已变化，请重新选择',true);
  },true);
}
function forecastPerson(p){
  if(!p||!forecastOperator()||RT.data.day?.status!=='live')return;
  const day=RT.data.day;
  const plannedHold=forecastPlannedHold(p,day);
  const {actions,compact}=forecastPersonActions(p,day,plannedHold);
  const status=p.state==='notyet'&&p.initialPool&&FORECAST_POOL_LABELS[p.initialPool]&&p.initialPool!=='away'?FORECAST_POOL_LABELS[p.initialPool]:forecastPersonStatus(p);
  const pendingExit=p.pendingSickRequest
    ?{action:'cancel_pending_sick',request:p.pendingSickRequest,label:'取消等待接替休病假'}
    :p.pendingAwayRequest?{action:'cancel_pending_away',request:p.pendingAwayRequest,label:'取消等待接替出圈'}:null;
  const removableStatus=(label,cancelLabel,control)=>`<span class="rt-pill rt-person-menu-removable-pill"><span>${esc(label)}</span><button type="button" class="ghost rt-person-menu-remove-status" ${control} aria-label="${esc(cancelLabel)}">×</button></span>`;
  const shift=Number.isFinite(p.start)&&Number.isFinite(p.end)?`${forecastClock(p.start)}—${forecastClock(p.end)}`:'';
  const context=p.rosterSick||p.rosterAway?null:forecastPersonContext(p);
  const buttons=(items,style='secondary')=>items.map(([key,label])=>
    `<button type="button" class="${style}" data-f-operation="${key}">${label}</button>`).join('');
  let saving=false;
  const cancel=()=>{if(!saving)closeModal();};
  openModal(`<div class="rt-person-menu">
    <header class="rt-person-menu-head">
      <div><h3 id="rt-person-menu-title">${esc(p.name)}</h3><p>工号 ${esc(p.pid)}${shift?` · ${shift}`:''}</p></div>
      <button type="button" class="ghost rt-person-menu-close" data-close aria-label="关闭">×</button>
    </header>
    <div class="rt-person-menu-status">${status?(pendingExit?removableStatus(status,pendingExit.label,'data-f-cancel-exit'):`<span class="rt-pill">${esc(status)}</span>`):''}${plannedHold?(day.prestartPlanRevision&&me.capabilities.can_manage?removableStatus('预予定岗','取消预予定岗','data-f-operation="plan_resume"'):'<span class="rt-pill">预予定岗</span>'):''}${p.postHold?removableStatus('持续定岗','取消持续定岗','data-f-operation="post_hold"'):''}${forecastNameMarkBadges(day,p)}${forecastMealMarkButton(p,day,{compact:true})}</div>
    ${actions.length?`<div class="rt-person-menu-actions" role="group" aria-label="现场操作">${buttons(actions)}</div>`:''}
    ${compact.length?`<div class="rt-person-menu-compact" role="group" aria-label="次要操作">${buttons(compact,'ghost')}</div>`:''}
  </div>`,host=>{
    guardForecastMenu(host,day);
    host.querySelector('.rt-card').setAttribute('aria-labelledby','rt-person-menu-title');
    const setSaving=value=>{saving=value;};
    bindForecastMealMark(host,p,day,setSaving);
    if(pendingExit)bindForecastPersonStatusAction(host,'[data-f-cancel-exit]',{
      action:pendingExit.action,pid:p.pid,person_context:context,expected_request:pendingExit.request
    },setSaving);
    host.querySelectorAll('[data-f-operation]').forEach(button=>button.onclick=()=>{
      if(saving)return;
      const action=button.dataset.fOperation,base={action,pid:p.pid};
      if(day.prestartPlanRevision&&['away','sick','shift'].includes(action))base.expected_snapshot=day.forecastSnapshot;
      if(action==='plan_role')return rotationRoleEditor(p,body=>forecastPlanChange(day,body));
      if(action==='plan_unseat'){
        const seat=forecastPlanSeat(p,day);
        if(!seat||!rotationPlanPerson(p,seat.post,true).unseat)return;
        return rotationConfirmUnseat(p,seat.key,seat.post.planKind,body=>forecastPlanChange(day,body));
      }
      if(action==='plan_hold')return dailyHold(forecastHoldSlot(p,day),false,body=>forecastPlanChange(day,body));
      if(action==='plan_resume')return dailyHold(plannedHold,true,body=>forecastPlanChange(day,body));
      if(action==='plan_back')return confirmBox('回圈',`${esc(p.name)} · ${esc(p.pid)}，开班后休息15分钟。`,'确认回圈',
        ()=>forecastPlanChange(day,{action:'draft_person',pid:p.pid,operation:'back'}),{lockWhileSubmitting:true});
      if(action==='opening_op')return void boardOpeningEditor(day,p.pid);
      if(action==='exchange'||action==='place')forecastChoosePlacement(p.pid,action==='exchange');
      else if(action==='resolve_exception')forecastException(p);
      else if(action==='shift')formBox('修改当天班次',forecastShiftFields(p.start,p.end),async v=>{
        try{
          await rtPost(forecastPath(),{...base,...v,person_context:context,start_day_offset:Number(v.start_day_offset)});
        }catch(error){
          toast(error.message,true);
          if(error.status!==409)return false;
        }
        await RT.load().catch(error=>toast(error.message,true));
      });
      else if(action==='break_time')formBox('修改剩余时间',`<label>剩余分钟<input type="number" name="remaining" min="0" max="1440" step="0.1" value="${Math.max(0,Math.ceil(p.readyAt-nowMin()))}" required></label>`,v=>forecastRun({...base,remaining:Number(v.remaining)}));
      else if(action==='post_hold'){
        const title=p.postHold?'取消持续定岗':'设置持续定岗';
        const hold={...base,line:p.line,i:p.postIndex,on:!p.postHold,person_context:context,expected_hold:p.postHold??null};
        const summary=`<p>${esc(p.name)} · ${esc(p.post||'')}</p>`;
        if(p.postHold)confirmBox(title,summary,'确认',()=>forecastRun(hold),{lockWhileSubmitting:true});
        else formBox(title,summary+forecastHoldReasonField(),
          v=>forecastRun({...hold,reason:v.reason.trim()||'现场持续定岗'}),{okText:'确认'});
      }
      else if(action==='pool')forecastChoosePool(p,rotationPlanPerson(p,null,true).pool,{allowAway:false,originalContext:context});
      else if(action==='away'){
        const onPost=p.state==='onpost';
        formBox('出圈',`<p>${esc(p.name)}</p>${onPost?'<p class="field-hint">接替人员到岗后出圈。</p>':''}${forecastAwayReasonField()}`,
          v=>forecastRun({...base,reason:v.reason,person_context:context}),{okText:onPost?'确认等待接替':'确认出圈'});
      }
      else if(action==='back')confirmBox('回圈',`<p>${esc(p.name)} · 回圈后休息15分钟</p>`,'确认回圈',
        ()=>forecastRun({...base,person_context:context}),{lockWhileSubmitting:true});
      else if(action==='sick')confirmBox('登记病假',`<p>${esc(p.name)}</p>${p.state==='onpost'?'<p>接替人员到岗后休病假。</p>':''}`,
        '确认',()=>forecastRun({...base,person_context:context}),{lockWhileSubmitting:true});
    });
  },cancel);
}
async function forecastRun(body){
  const owner=document.querySelector('#rtModal .rt-overlay');
  try{await forecastSend(body);return true;}
  catch(error){return rotationSaveError(error,()=>RT.load(),owner);}
}
async function forecastSavePostName(key,original,name,day){
  if(name===original)return true;
  if(day.date!==RT.data.day?.date){toast('轮岗日期已变化，请重新选择',true);return false;}
  const body={action:'rename_post',post_key:key,expected_name:original,name};
  if(day.prestartPlanRevision)body.expected_snapshot=day.forecastSnapshot;
  const saved=await forecastRun(body);
  if(saved)toast('岗位名称已更新');
  return saved;
}
function forecastRenamePost(target){
  if(!forecastPostOperator()||RT.editingPost)return;
  clearTimeout(forecastPostClickTimer);
  const day=RT.data.day,key=target.dataset.fPostKey,post=day.lines.flatMap(L=>L.posts).find(p=>p.key===key);
  if(!post)return;
  const original=post.name,input=document.createElement('input');let finished=false;
  input.className='rt-inline-post-name';input.value=original;input.maxLength=40;input.setAttribute('aria-label','岗位名称');
  RT.editingPost=true;target.replaceWith(input);input.focus();input.select();
  const finish=async save=>{
    if(finished)return;finished=true;const value=input.value.trim();
    try{
      if(save&&!value)toast('岗位名称须为1至40字',true);
      else if(save)await forecastSavePostName(key,original,value,day);
    }
    finally{RT.editingPost=false;if(input.isConnected)input.replaceWith(target);RT.render();}
  };
  input.addEventListener('keydown',event=>{if(event.key==='Enter'||event.key==='Escape'){event.preventDefault();event.stopImmediatePropagation();void finish(event.key==='Enter');}});
  input.addEventListener('blur',()=>void finish(true));
}
function forecastPostSwap(source,line,i,targetKey,returnToForm){
  if(!forecastPostOperator())return;
  const sourceLine=RT.data.day.lines.find(L=>L.id===source.line),targetLine=RT.data.day.lines.find(L=>L.id===line);
  const left=sourceLine?.posts[source.i],right=targetLine?.posts[i];
  if(source.date!==RT.data.day.date||!left||!right||left.key!==source.key||right.key!==targetKey){toast('岗位已变化，请刷新后重新拖拽',true);return;}
  if(source.line===line&&source.i===i)return;
  if(!sourceLine.active||!targetLine.active){toast('请先启用线路',true);return;}
  if(!rotationDropAllowed([left,right]))return;
  if(source.snapshot!==RT.data.day.forecastSnapshot){toast('岗位已变化，请重新拖拽',true);return;}
  const planning=!!RT.data.day.prestartPlanRevision;
  formBox('选择岗位交换方式',`<p>${esc(source.line)} · ${esc(left.name)} ↔ ${esc(line)} · ${esc(right.name)}</p><label>交换方式<select name="swapMode"><option value="posts">只交换岗位，人员留在原位置</option><option value="with_people">岗位和人员一起交换</option></select></label><p>只交换岗位：人员保持原位置；连人带岗：岗位和人员一起移动。定岗须先解除。</p>${planning?rotationSevenReminder([left,right]):''}${forecastHeaderOption()}`,values=>forecastRun({action:'post_order',line:source.line,i:source.i,target_line:line,target_i:i,swapMode:values.swapMode,source_post_key:source.key,target_post_key:targetKey,expected_snapshot:source.snapshot,update_sort_time:values.update_sort_time==='on'}),{returnToForm,okText:planning?'确认交换':'确定'});
  forecastBindHeaderOption(document.querySelector('#rtModal [name=swapMode]'),mode=>{
    if(mode!=='with_people')return [];
    const copies=RT.data.day.lines.map(L=>({...L,posts:L.posts.slice()}));
    const from=copies.find(L=>L.id===source.line),to=copies.find(L=>L.id===line);
    [from.posts[source.i],to.posts[i]]=[to.posts[i],from.posts[source.i]];
    return copies.filter(L=>{
      const previous=RT.data.day.lines.find(x=>x.id===L.id),oldIndex=forecastHeadIndex(previous),newIndex=forecastHeadIndex(L);
      const before=previous.posts[oldIndex]?.occ,after=L.posts[newIndex]?.occ;
      return after&&after!==before&&personOf(after)?.state==='onpost';
    }).map(L=>L.id);
  });
}
function forecastHeadIndex(line){return line?.active?line.posts.findIndex(p=>p.open&&!p.hold&&p.mode101?.phase!=='fixed'):-1;}
function forecastHeaderOption(){return '<div data-f-header-option hidden><label class="checkbox-row"><input type="checkbox" name="update_sort_time">更新表头轮岗时间（默认不更新）</label><p class="field-hint" data-f-header-lines></p></div>';}
function forecastBindHeaderOption(select,affected){
  const host=document.querySelector('#rtModal [data-f-header-option]'),checkbox=host.querySelector('[name=update_sort_time]');
  const update=()=>{
    const lines=[...new Set(affected(select.value))];
    host.hidden=!lines.length;checkbox.disabled=!lines.length;checkbox.checked=false;
    host.querySelector('[data-f-header-lines]').textContent=`勾选后将 ${lines.join('、')} 线表头更新为当前时间；不勾选保留原表头。实际站岗计时按本次操作记录。`;
  };
  select.addEventListener('change',update);update();
}
function confirmRepeatMeal(send,returnToForm){confirmBox('再次进入吃饭区','此人已进过吃饭区，是否继续？','继续',send,{warn:true,returnToForm});return false;}
function forecastPersonContext(p){
  const onpost=p.state==='onpost',day=RT.data.day;
  let plannedSeat=null;
  if(day.prestartPlanRevision){
    for(const line of day.lines){
      const i=line.posts.findIndex(post=>post.occ===p.pid);
      if(i>=0){plannedSeat=[line.id+'#'+i,line.posts[i].key];break;}
    }
  }
  return {...(day.prestartPlanRevision?{plannedSeat}:{}),date:RT.data.day.date,state:p.state,readyAt:p.readyAt??null,sequence:p.confirmationSequence??0,
    line:onpost?p.line:null,postIndex:onpost?p.postIndex??null:null,requestedExit:p.requestedExit??null,
    role:p.role??null,start:p.start??null,end:p.end??null,initialPool:p.initialPool??null,plannedOther:p.plannedOther??null,manualPaused:!!p.manualPaused};
}
function forecast101Away(person,post,snapshot,context){
  if(person.requestedExit||post.hold||post.plannedHold||snapshot!==RT.data.day.forecastSnapshot){
    toast('站位已变化，请重新核对 101 模式',true);return;
  }
  formBox('出圈',`<p>${esc(person.name)} · ${esc(post.name)}</p><p class="field-hint">接替人员到岗后出圈，岗位继续保持 101。</p>${forecastAwayReasonField()}`,
    v=>forecastRun({action:'away',pid:person.pid,expected_snapshot:snapshot,person_context:context,reason:v.reason}),
    {okText:'确认等待接替'});
}
function forecastPoolMove(p,pool,form,values,context=null){
  if(!p)return;
  if(RT.data.day.prestartPlanRevision&&!p.rosterSick&&p.role!=='rotation'){
    toast('预排期间只能移动轮岗人员，请先核对当日角色',true);return false;
  }
  const body={action:'pool',pid:p.pid,pool};
  if(RT.data.day.prestartPlanRevision)body.expected_snapshot=RT.data.day.forecastSnapshot;
  let repeat=false;
  if(p.rosterSick){
    const needsShift=forecastNeedsShift(p);
    if(needsShift&&!values){forecastChoosePool(p,pool);return false;}
    const correction={date:p.rosterDate};
    if(needsShift)Object.assign(correction,{start:values.start,end:values.end,start_day_offset:Number(values.start_day_offset)});
    body.roster_sick=correction;
  }else{
    repeat=pool==='meal'&&p.ate&&!['rest','ready'].includes(p.state);
    body.repeat_meal=repeat;
    body.person_context=context??forecastPersonContext(p);
  }
  const destination=rotationPoolSummary(p,pool,!!RT.data.day.prestartPlanRevision);
  if(pool==='away'){
    if(!values){
      formBox('确认移入人员池',destination+forecastAwayReasonField(),
        v=>forecastRun({...body,reason:v.reason}),{okText:'确认移动'});
      return false;
    }
    body.reason=values.reason;
  }
  confirmBox(repeat?'再次进入吃饭区':'确认移入人员池',
    destination+(repeat?'<p>此人已进过吃饭区，是否继续？</p>':''),repeat?'继续':'确认移动',
    ()=>forecastRun(body),{warn:repeat,returnToForm:form,lockWhileSubmitting:true});
  return false;
}
function forecastChoosePlacement(pid,exchange){
  if(!forecastOperator())return;
  const day=RT.data.day,person=personOf(pid);
  if(!person)return;
  const slots=day.lines.flatMap(line=>line.posts.map((post,index)=>({line,post,index})));
  const source=slots.find(({post})=>post.occ===pid);
  const usable=({line,post})=>line.active&&!post.hold&&!post.plannedHold&&
    (post.mode101?.phase!=='return'||(!exchange&&!source?.post.mode101&&post.occ!==pid&&personOf(post.occ)?.towerRelief))&&
    day.postTransferOptions?.[post.key]?.status!=='closing'&&
    (post.open||day.prestartPlanRevision&&post.scheduledOpening);
  if(source&&!usable(source)){toast('此人所在岗位暂不可调整',true);return;}
  const compatible=(incoming,target,incomingSlot)=>{
    if(!usable(target))return false;
    if(target.post.mode101||incomingSlot?.post.mode101){
      return target.post.open&&['onpost','ready','rest','pending'].includes(incoming.state);
    }
    if(day.prestartPlanRevision){
      return !target.line.standby&&incoming.state==='notyet'&&incoming.role==='rotation'&&
        (!target.post.occ||personOf(target.post.occ)?.state==='notyet');
    }
    return target.post.open;
  };
  const choices=new Map();
  const add=(kind,key,label,items)=>{if(items.length)choices.set(kind+':'+key,{kind,label,items});};
  if(exchange&&source){
    for(const [key,label,people] of forecastPoolData(day)){
      const items=people.filter(p=>p.pid!==pid&&personOf(p.pid)&&!p.rosterSick&&!p.rosterAway&&
        !slots.some(slot=>slot.post.occ===p.pid)&&compatible(p,source))
        .map(p=>({key:p.pid,label:`${p.name} · ${p.pid}`,incoming:p,slot:source}));
      add('pool',key,label,items);
    }
  }
  for(const line of day.lines){
    const items=slots.filter(slot=>slot.line===line&&slot!==source&&compatible(person,slot,source)&&
      (!exchange||personOf(slot.post.occ))).map(slot=>{
        const other=personOf(slot.post.occ);
        return {key:slot.post.key,label:rotationTargetLabel(slot.post,other,exchange?'exchange':'people',!!day.prestartPlanRevision),
          incoming:person,slot};
      });
    add('line',line.id,`线路 ${line.id}`,items);
  }
  if(!choices.size){toast(exchange?'当前没有可交换的人员':'当前没有可安排的岗位',true);return;}
  const groups=new Map(),pools=new Set(),labels=new Map();
  for(const [key,group] of choices){
    if(group.kind==='pool')pools.add(key);
    labels.set(key,group.label);
    groups.set(key,group.items.map(item=>[item.key,item.label]));
  }
  rotationTargetPicker(groups,exchange?'交换人员':'安排到岗位',person.name+' · '+person.pid,exchange,
    (values,form)=>{
      const item=choices.get(values.scope)?.items.find(candidate=>candidate.key===values.choice);
      if(!item)return false;
      if(RT.data.day.forecastSnapshot!==day.forecastSnapshot){toast('站位或人员状态已变化，请重新选择',true);return true;}
      const {incoming,slot:{line,index}}=item;
      if(!forecastMode101Drop(incoming,line.id,index,day.forecastSnapshot,form)){
        forecastPlace(incoming.pid,line.id,index,{swapOnly:exchange,returnToForm:form});
      }
      return false;
    },pools,{groupName:'scope',targetName:'choice',labels});
}
function forecastTowerDestination(person){
  const outcome=person?.towerRelief?.outcome;
  return ({done:'下班',sick:'下岗休病假',away:'出圈',rest:'待确定休息'})[outcome]||
    (person?.pendingAwayRequest?'出圈':person?.requestedExit==='sick'?'下岗休病假':'待确定休息');
}

function forecastPlace(pid,line,i,{swapOnly=false,returnToForm}={}){
  const p=personOf(pid),L=RT.data.day.lines.find(x=>x.id===line),post=L?.posts[i];if(!p||!post)return;
  const sourceLine=RT.data.day.lines.find(x=>x.posts.some(item=>item.occ===pid));
  const sourcePost=sourceLine?.posts.find(item=>item.occ===pid),other=personOf(post.occ);
  const destination=`${esc(line)} · ${esc(post.name)}`;
  const source=sourcePost?`${esc(sourceLine.id)} · ${esc(sourcePost.name)}`:'';
  const returning=post.mode101?.phase==='return';
  if(returning&&other?.towerRelief){
    const snapshot=RT.data.day.forecastSnapshot;
    const seven=other.towerRelief.kind==='push7'?'<p>推7点</p>':'';
    const detail=`<p>${esc(p.name)} → ${destination}</p><p>${esc(other.name)} → ${forecastTowerDestination(other)}</p>${seven}<p>直接接替，表头时间不变。</p>`+
      (sourcePost?`<p>${source} · 原岗位空出</p>`:'');
    confirmBox('确认接替',detail,'直接接替',
      ()=>forecastRun({action:'place',pid,line,i,place_mode:'push',expected_snapshot:snapshot,update_sort_time:false}),
      {returnToForm,lockWhileSubmitting:true});
    return;
  }
  if(RT.data.day.prestartPlanRevision&&p.state==='notyet'){
    if(post.occ===pid)return;
    if(!L.active||!post.open&&!pendingAddTime(post)){toast('该岗位尚未开放，请先加岗',true);return;}
    if(!rotationDropAllowed([post,sourcePost]))return;
    const expected_snapshot=RT.data.day.forecastSnapshot;
    confirmBox('调整预排人员',`${esc(p.name)} · ${esc(p.pid)} → ${destination}${other?`<br>${esc(other.name)} · ${esc(other.pid)} → ${source||'待安排区'}`:''}${p.initialPool?'<br>安排到岗后恢复轮岗。':''}${rotationSevenReminder([sourcePost,post])}`,'确认交换',
      ()=>forecastRun({action:'move',pid,line,i,expected_snapshot}),{returnToForm,lockWhileSubmitting:true});
    return;
  }
  const swapLabel=other?(sourcePost?'直接交换，两人互换岗位':'直接交换，本人上岗、原岗人员回待确定休息'):'直接放入空岗';
  const exchange=!!(sourcePost&&other);
  const swapDetail=`${esc(p.name)}：${source?source+' → ':''}${destination}${other?`<br>${esc(other.name)}：${destination} → ${source||'待确定休息'}`:source?'；原岗位空出。':'；不替下其他人员。'}${exchange?'<br>保留各岗位的轮岗时间和线路表头时间。':''}`;
  if(swapOnly){
    const snapshot=RT.data.day.forecastSnapshot;
    confirmBox('确认交换人员',`<p>${swapDetail}</p>`,'确认交换',
      ()=>forecastRun({action:'place',pid,line,i,place_mode:'swap',expected_snapshot:snapshot}),
      {returnToForm,lockWhileSubmitting:true});
    return;
  }
  const original=p.exception?.assignment;
  const early=original?.kind==='push7'&&original.line===line&&i===forecastHeadIndex(L)&&personOf(original.target);
  const earlyIndex=early&&L.posts.findIndex(item=>item.occ===early.pid&&item.open&&!item.hold);
  const recover=early&&earlyIndex>=0&&early.start===420&&!early.sevenReplaced&&early.requestedExit!=='sick';
  const pushLabel=recover?`顺推至 ${esc(early.name)} 所在岗，送待确定休息`:'顺推，遇空岗填补，否则末岗下线';
  const snapshot=RT.data.day.forecastSnapshot;
  const swapOption=returning?'':`<option value="swap">${swapLabel}</option>`;
  formBox('现场安排',`<p>${esc(p.name)} → ${destination}${other?'（'+esc(other.name)+'）':''}</p><label>方式<select name="place_mode"><option value="push">${pushLabel}</option>${swapOption}</select></label><p data-f-place-detail hidden>${swapDetail}</p>${forecastHeaderOption()}`,v=>forecastRun({action:'place',pid,line,i,place_mode:v.place_mode,expected_snapshot:snapshot,update_sort_time:v.update_sort_time==='on'}));
  const select=document.querySelector('#rtModal [name=place_mode]'),detail=document.querySelector('#rtModal [data-f-place-detail]');
  select.onchange=()=>{detail.hidden=select.value!=='swap';};
  forecastBindHeaderOption(select,mode=>{
    if(mode==='swap'&&exchange)return [];
    return i===forecastHeadIndex(L)&&post.occ!==pid&&(mode!=='push'||!recover||
      !L.posts.slice(earlyIndex+1).some(item=>item.open&&!item.hold))?[L.id]:[];
  });
}

function forecastMode101Drop(person,lineId,index,snapshot,returnToForm){
  const day=RT.data.day;
  const sourceLine=day.lines.find(line=>line.posts.some(post=>post.occ===person.pid));
  const source=sourceLine?.posts.find(post=>post.occ===person.pid);
  const line=day.lines.find(item=>item.id===lineId);
  const destination=line?.posts[index];
  const fromFixed=source?.mode101?.phase==='fixed',toFixed=destination?.mode101?.phase==='fixed';
  if(!fromFixed&&!toFixed)return false;
  if(source===destination)return true;
  if(snapshot&&snapshot!==day.forecastSnapshot){toast('岗位安排已变化，请重新拖拽',true);return true;}
  if(!line?.active||!destination?.open||destination.hold||source?.hold||
      destination.mode101?.phase==='return'||source?.mode101?.phase==='return'){
    toast('请选择已开放且可交换的岗位',true);
    return true;
  }
  if(!['onpost','ready','rest','pending'].includes(person.state)){
    toast('此人当前不能接替 101 岗位',true);
    return true;
  }
  const other=personOf(destination.occ);
  if(person.state==='onpost'&&(person.requestedExit||other?.requestedExit)){
    toast('请先取消等待接替，再交换在岗人员',true);return true;
  }
  const from=source?`${esc(sourceLine.id)} · ${esc(source.name)}`:'';
  const to=`${esc(line.id)} · ${esc(destination.name)}`;
  const detail=`<p>${esc(person.name)} → ${to}</p>${other?`<p>${esc(other.name)} → ${from||forecastTowerDestination(other)}</p>`:''}`;
  const target=fromFixed?{post_key:source.key,destination_post_key:destination.key}:{post_key:destination.key};
  confirmBox(other?'确认交换人员':'确认移动人员',detail,'确认',
    ()=>forecastRun({action:'mode101_swap',pid:person.pid,...target,expected_snapshot:day.forecastSnapshot}),
    {returnToForm,lockWhileSubmitting:true});
  return true;
}

function newPostFields(line){
  const positions=line.posts.map((post,i)=>`<option value="${i}">第 ${i+1} 岗 · 在${esc(post.name)}前</option>`).join('');
  return `<label>新岗位名称<input name="name" maxlength="40"></label><label>插入位置<select name="position">${positions}<option value="${line.posts.length}" selected>第 ${line.posts.length+1} 岗 · 末尾</option></select></label>`;
}

function forecastPostSchedule(line,open,selectedIndex=null,{scheduleClose=false,create=false}={}){
  const day=RT.data.day;
  const L=day?.lines.find(item=>item.id===line);
  if(!L)return;
  const withWithdrawal=!open&&!scheduleClose&&Boolean(day.closurePreviews)&&!day.prestartPlanRevision;
  const cancelTime=post=>!open&&!scheduleClose&&!post.plannedHold&&pendingAddTime(post);
  const options=L.posts.map((p,i)=>({p,i})).filter(({p,i})=>(selectedIndex===null||i===selectedIndex)&&
    !p.mode101&&!p.hold&&!p.plannedHold&&day.postTransferOptions?.[p.key]?.status!=='closing'&&
    (open?!p.open:scheduleClose?pendingAddTime(p):p.open||cancelTime(p)||day.prestartPlanRevision&&L.standby&&!p.draftClosed));
  const canCreate=selectedIndex===null&&open&&RT.data.structuralPosts;
  if(!options.length&&!canCreate){toast(open?'没有可加的岗位':'没有可撤的岗位',true);return;}
  const selected=selectedIndex===null?null:options[0].p;
  const offset=Math.floor(nowMin()/1440);
  const postField=selected?`<p>${esc(L.id)} 线 · ${esc(selected.name)}</p>`:
    `<label>岗位<select name="i">${options.map(({p,i})=>`<option value="${i}">${esc(p.name)}${cancelTime(p)?' · 待加岗':''}</option>`).join('')}${canCreate?'<option value="new">新建岗位</option>':''}</select></label>`;
  const cancelling=selected&&cancelTime(selected);
  const newFields=canCreate?`<div class="form-stack" data-f-new-post hidden>${newPostFields(L)}</div>`:'';
  const scheduleFields=rotationScheduleFields(offset,scheduleClose?'撤岗时间（须晚于加岗时间）':undefined);
  const modeFields=withWithdrawal?`
    <label>撤岗方式<select name="withdrawal"><option value="push">顺推</option><option value="rest">不顺推，原岗人员下线</option></select></label>
    <label data-f-close-destination>顺推安排<select name="push_destination"></select></label>`:'';
  const fields=open?newFields+scheduleFields+'<p class="field-hint">定时加岗到点时线路仍停用，这次计划失效。</p>':
    `<div class="form-stack" data-f-close-options>${cancelling?'':scheduleFields+modeFields}</div><p class="field-hint" data-f-close-summary aria-live="polite"></p>`;
  const title=open?'顺推加岗':cancelling?'取消待加岗':scheduleClose?'设置撤岗时间':'撤岗';
  formBox(title,postField+fields,v=>{
    if(v.i==='new'){
      const body={action:'post_create',line:L.id,i:Number(v.position),name:v.name,expected_snapshot:day.forecastSnapshot};
      if(v.time)Object.assign(body,{openAt:v.time,day_offset:Number(v.day_offset)});
      return forecastRun(body);
    }
    const i=selectedIndex??Number(v.i),post=L.posts[i];
    const body={action:'post',line:L.id,i,post_key:post.key,open,expected_snapshot:day.forecastSnapshot};
    if(scheduleClose&&!v.time){toast('请选择撤岗时间',true);return false;}
    if(cancelTime(post))return forecastRun({...body,cancel_opening:true});
    body.day_offset=Number(v.day_offset);
    if(v.time)body[open?'openAt':'closeAt']=v.time;
    if(withWithdrawal){
      body.close_mode=v.withdrawal==='rest'?'rest':v.push_destination;
      if(!v.time&&body.close_mode!=='rest')body.expected_closure=day.closurePreviews?.[post.key]?.[body.close_mode]?.signature;
    }
    return forecastRun(body);
  });
  const form=document.querySelector('#rtModal [data-form]');
  if(scheduleClose)form.elements.time.required=true;
  if(canCreate&&create)form.elements.i.value='new';
  if(!cancelling){
    const fill=()=>{
      const post=selected||L.posts[Number(form.elements.i?.value)];
      rotationScheduleValue(form,open?pendingAddTime(post||{}):pendingCloseTime(post),offset);
    };
    form.elements.i?.addEventListener('change',fill);
    fill();
  }
  if(canCreate){
    const fields=form.querySelector('[data-f-new-post]');
    const showNew=()=>{
      const selected=form.elements.i.value==='new';
      fields.hidden=!selected;
      for(const field of fields.querySelectorAll('input,select'))field.disabled=!selected;
      form.elements.name.required=selected;
    };
    form.elements.i.addEventListener('change',showNew);
    showNew();
  }
  if(open)return;
  const destination=form.elements.push_destination,summary=form.querySelector('[data-f-close-summary]');
  const closeOptions=form.querySelector('[data-f-close-options]'),submit=form.querySelector('[type=submit]');
  const outcomes={done:'下班',sick:'进入病假区',away:'出圈'};
  let preferred='push_off';
  function showClosure(event){
    if(destination&&event?.target===destination)preferred=destination.value;
    const i=selectedIndex??Number(form.elements.i.value),post=L.posts[i];
    const addTime=cancelTime(post);
    closeOptions.hidden=Boolean(addTime);
    const submitLabel=addTime?'取消待加岗':'确定';
    // Keep the pressed button's text node when blurring the time field in WebKit.
    if(submit.textContent!==submitLabel)submit.textContent=submitLabel;
    if(addTime){
      submit.disabled=false;
      summary.textContent=rotationCancelAddNotice(post,addTime);
      return;
    }
    if(scheduleClose){summary.textContent='保留 '+pendingAddTime(post)+' 的加岗计划。';return;}
    if(!withWithdrawal){summary.textContent=day.prestartPlanRevision?'留空会将预排人员移回待安排区。':'';return;}
    const timed=Boolean(form.elements.time.value);
    const push=form.elements.withdrawal.value==='push';
    const variants=day.closurePreviews?.[post.key],off=variants?.push_off;
    const opening=variants?.push_open,sick=variants?.push_sick;
    const later=timed&&L.posts.length>i+1;
    const choices=[['push','普通顺推']];
    if(later||off?.target)choices.push(['push_off',timed?'到点时按下班时间优先推出待下班人员':
      `优先推出待下班人员 ${off.exitName}（${off.exitPost}）`]);
    if(opening||(later&&'push_open' in (variants||{})))choices.push(['push_open',timed?'到点时顺推加岗':
      `顺推加岗 · ${opening.openingPost}`]);
    if(sick||(later&&'push_sick' in (variants||{})))choices.push(['push_sick',timed?'到点时顺推接替病假人员':
      `顺推接替病假人员 ${sick.exitName}（${sick.exitPost}）`]);
    destination.replaceChildren(...choices.map(([value,label])=>new Option(label,value)));
    destination.value=choices.some(([value])=>value===preferred)?preferred:'push';
    form.querySelector('[data-f-close-destination]').hidden=!push||choices.length===1;
    submit.disabled=!variants;
    if(!variants){summary.textContent='请刷新看板后重新选择岗位。';return;}
    if(!push){summary.textContent='下线后先进入待确认休息区，到达休息室并确认后开始计时。病假、出圈或下班人员按对应安排处理。表头轮岗时间保持原值。';return;}
    if(timed){
      const fallback=destination.value==='push'?'':'若目标已处理或到点时不可用，则按普通顺推。';
      summary.textContent='到点按实际站位执行。同一线路同一时间开撤岗时保留表头轮岗时间。'+fallback;
      return;
    }
    const result=variants[destination.value];
    const exit=result.openingPost?`顺推填入 ${result.openingPost}。`:
      result.exitName?`${result.exitPost}的 ${result.exitName} ${outcomes[result.outcome]||'去待确定休息'}。`:'本次无人被推出。';
    summary.textContent=exit+(result.updateSortTime?'将更新表头轮岗时间。':'表头轮岗时间保持原值。');
  }
  form.addEventListener('input',showClosure);
  form.addEventListener('change',showClosure);
  showClosure();
}
function forecastPostClick(event,target){
  if(!forecastPostOperator()||event.detail>1||RT.modalOpen||RT.editingPost)return;
  const [line,index]=target.dataset.fPost.split('#'),i=Number(index);
  const key=target.dataset.fPostKey,date=RT.data.day.date;
  const show=()=>{
    if(!forecastActive()||!forecastPostOperator()||tab!=='board'||RT.modalOpen||RT.editingPost||RT.dragging)return;
    const day=RT.data.day;
    const post=day.lines.find(item=>item.id===line)?.posts[i];
    if(day.date!==date||post?.key!==key){toast('岗位安排已变化，请重新选择',true);return;}
    if(forecastPhoneBoard()||!day.lines.find(item=>item.id===line)?.active||post.plannedHold||post.hold||pendingCloseTime(post)||post.occ&&pendingAddTime(post))forecastPostMenu(line,i,key,date,post);
    else forecastPostSchedule(line,!post.open&&!pendingAddTime(post),i);
  };
  if(forecastPhoneBoard()||event.detail===0||event.pointerType==='touch'||event.sourceCapabilities?.firesTouchEvents)show();
  // A mouse double-click still starts inline renaming.
  else forecastPostClickTimer=setTimeout(show,350);
}
function forecastPickPost(source,post){
  const groups=new Map(),targets=new Map();
  for(const line of RT.data.day.lines){
    if(!line.active)continue;
    const items=[];
    line.posts.forEach((other,i)=>{
      if(other.key===source.key||other.hold||other.plannedHold||other.mode101)return;
      const p=personOf(other.occ);
      items.push([other.key,rotationTargetLabel(other,p,'posts')]);
      targets.set(other.key,{line:line.id,i});
    });
    if(items.length)groups.set('线路 '+line.id,items);
  }
  rotationTargetPicker(groups,'交换岗位',source.line+' · '+post.name,false,(values,form)=>{
    if(source.snapshot!==RT.data.day.forecastSnapshot){toast('岗位已变化，请重新选择',true);return true;}
    const target=targets.get(values.target);
    if(target)forecastPostSwap(source,target.line,target.i,values.target,form);
    return false;
  });
}
function forecastPostMenu(line,index,key,date,post){
  const source={line,i:index,key,date,snapshot:RT.data.day.forecastSnapshot};
  const pending=pendingAddTime(post);
  const day=RT.data.day,person=post.occ&&personOf(post.occ);
  const canHold=person&&day.prestartPlanRevision&&me.capabilities.can_manage&&
    (post.plannedHold||forecastHoldSlot(person,day)===line+'#'+index);
  openModal(`<h3>${esc(post.name)} · 岗位操作</h3><p>${esc(line)} 线</p>
    ${post.plannedHoldReason?`<p class="field-hint">上岗后定岗 · ${esc(post.plannedHoldReason)}</p>`:''}<div class="rt-actions">
    ${rotationPostButtons({daily:false,post,person,pending,hold:post.plannedHold,canHold,
      swap:day.lines.find(item=>item.id===line)?.active,structural:RT.data.structuralPosts,closing:day.postTransferOptions?.[key]?.status==='closing'})}
    <button type="button" class="ghost" data-close>关闭</button></div>`,host=>{
    guardForecastMenu(host,day);
    host.querySelector('[data-f-open-person]')?.addEventListener('click',()=>{
      if(day.date!==RT.data.day.date||source.snapshot!==RT.data.day.forecastSnapshot){
        toast('岗位安排已变化，请重新选择',true);closeModal();return;
      }
      forecastPerson(personOf(person.pid));
    });
    host.querySelector('[data-f-plan-hold]')?.addEventListener('click',()=>
      dailyHold(line+'#'+index,post.plannedHold,body=>forecastPlanChange(day,body)));
    host.querySelector('[data-f-cancel-close]')?.addEventListener('click',()=>rotationConfirmCancelClose(post,
      ()=>forecastRun({action:'post',line,i:index,post_key:key,open:false,cancel_close:true,expected_snapshot:source.snapshot})));
    const schedule=(open,i,options)=>{
      if(source.date!==RT.data.day.date||source.snapshot!==RT.data.day.forecastSnapshot){toast('岗位已变化，请重新选择',true);return;}
      forecastPostSchedule(line,open,i,options);
    };
    host.querySelector('[data-f-edit-add]')?.addEventListener('click',()=>schedule(true,index));
    host.querySelector('[data-f-plan-close]')?.addEventListener('click',()=>schedule(false,index,{scheduleClose:true}));
    host.querySelector('[data-f-create-post]')?.addEventListener('click',()=>schedule(true,null,{create:true}));
    host.querySelector('[data-f-delete-post]')?.addEventListener('click',()=>rotationConfirmDeletePost(date,line,index,post,
      ()=>forecastRun({action:'post_delete',line,i:index,post_key:key,expected_snapshot:source.snapshot})));
    host.querySelector('[data-f-swap-post]')?.addEventListener('click',()=>forecastPickPost(source,post));
    host.querySelector('[data-f-rename-post]').onclick=()=>formBox('修改岗位名称',
      `<label>岗位名称<input name="name" value="${esc(post.name)}" maxlength="40" required></label>`,values=>{
        const name=values.name.trim();
        if(!name){toast('请输入岗位名称',true);return false;}
        if(RT.data.day.date!==date){toast('轮岗日期已变化，请重新选择',true);return false;}
        return forecastSavePostName(key,post.name,name,day);
      },{okText:'保存'});
    host.querySelector('[data-f-schedule-post]')?.addEventListener('click',()=>{
      const day=RT.data.day,current=day.lines.find(item=>item.id===line)?.posts[index];
      if(day.date!==date||current?.key!==key||current.open!==post.open||pendingAddTime(current)!==pending){
        toast('岗位安排已变化，请重新选择',true);closeModal();return;
      }
      schedule(!current.open&&!pending,index);
    });
  });
}
function forecastHead(line){
  if(!forecastOperator()||forecastScreen())return;
  const L=RT.data.day.lines.find(x=>x.id===line);if(!L)return;
  const lineContext={date:RT.data.day.date,active:L.active,planRevision:RT.data.day.prestartPlanRevision??null};
  const emptyPosts=RT.data.structuralPosts?L.posts.map((post,i)=>({post,i,key:post.key})).filter(({post})=>post.canDeletePost):[];
  const snapshot=RT.data.day.forecastSnapshot;
  openModal(`<h3>${esc(line)} · 线路操作</h3><div class="rt-actions"><button type="button" class="secondary" data-f-sort>修改排序时间</button><button type="button" class="secondary" data-f-open>顺推加岗</button><button type="button" class="secondary" data-f-close>撤岗</button>${RT.data.day.postTransferFairnessAvailable?'<button type="button" class="secondary" data-f-transfer>跨线移岗</button>':''}${emptyPosts.length?'<button type="button" class="danger" data-f-delete-post>删除空岗</button>':''}<button type="button" class="secondary" data-f-line>${L.active?'停用':'启用'}线路</button><button type="button" class="ghost" data-close>关闭</button></div>`,host=>{
    guardForecastMenu(host,RT.data.day);
    host.querySelector('[data-f-sort]').onclick=()=>formBox('修改排序时间',`<label>日期<select name="day_offset">${[0,1,2].map(day=>`<option value="${day}" ${Math.floor((L.sortAt||0)/1440)===day?'selected':''}>${['本工作日','次日','后日'][day]}</option>`).join('')}</select></label><label>排序时间<input type="time" name="time" step="1" value="${forecastClock(L.sortAt||0).split(' ').at(-1)}" required></label>`,v=>forecastRun({action:'sort_time',line,...v,day_offset:Number(v.day_offset)}));
    host.querySelector('[data-f-open]').onclick=()=>forecastPostSchedule(line,true);
    if(typeof openRotationLine==='function'&&me?.capabilities?.can_records){
      const review=document.createElement('button');
      review.type='button';review.className='secondary';review.textContent='查看线路历史';
      review.onclick=()=>openRotationLine(line);
      host.querySelector('[data-f-line]').after(review);
    }
    host.querySelector('[data-f-close]').onclick=()=>forecastPostSchedule(line,false);
    host.querySelector('[data-f-transfer]')?.addEventListener('click',()=>forecastTransferForm(line));
    host.querySelector('[data-f-delete-post]')?.addEventListener('click',()=>rotationDeletePostPicker(emptyPosts,({post,i,key},form)=>
      rotationConfirmDeletePost(lineContext.date,line,i,post,()=>forecastRun({action:'post_delete',line,i,post_key:key,expected_snapshot:snapshot}),form)));
    host.querySelector('[data-f-line]').onclick=()=>{
      const scheduled=L.posts.filter(p=>L.active?pendingCloseTime(p):Number.isFinite(p.resumeCloseMinute));
      const detail=scheduled.map(p=>{
        const expired=!L.active&&nowMin()>=p.resumeCloseMinute;
        return `<li>${esc(p.name)} · ${esc(p.closeAt)} ${expired?'已到期，保持撤岗，需单独重开':'保留撤岗计划'}</li>`;
      }).join('');
      const hint=lineContext.planRevision?'将调整当天的预排人员，请在首班开始后重新核对。':'按当前现场站位调整本线路。';
      confirmBox(L.active?'停用线路':'启用线路',`<p>${hint}</p>${detail?'<ul>'+detail+'</ul>':''}`,
        L.active?'停用':'启用',()=>forecastRun({action:'line',line,active:!L.active,line_context:lineContext}));
    };
  });
}
function forecastAdd(){
  let request=0,revision=0,timer,selected=null,preview=null;
  const numbered=formalRotation?'<div data-f-temp-fields hidden><label>工号（选填）<input name="temporary_no" inputmode="numeric" maxlength="8" autocomplete="off"></label><p class="field-hint">填写工号后，本人可登录查看轮岗待办。</p><div data-f-identity aria-live="polite"></div></div>':'';
  openModal('<h3>新增人员</h3><label><span data-f-name-label>姓名或工号</span><input name="query" autocomplete="off" maxlength="100"></label><div data-f-results aria-live="polite"></div><label><input type="checkbox" name="temporary">新增临时人员</label>'+numbered+forecastShiftFields(null,null,nowMin()>=1440?1:0)+'<div class="rt-actions"><button type="button" class="primary" data-f-save>新增</button><button type="button" class="ghost" data-close>关闭</button></div>',host=>{
    const input=host.querySelector('[name=query]'),results=host.querySelector('[data-f-results]');
    const toggle=host.querySelector('[name=temporary]'),fields=host.querySelector('[data-f-temp-fields]');
    const number=host.querySelector('[name=temporary_no]'),identity=host.querySelector('[data-f-identity]');
    const save=host.querySelector('[data-f-save]');
    const clearPreview=()=>{++revision;preview=null;if(identity)identity.textContent='';save.textContent='新增';};
    host.querySelectorAll('input, select').forEach(field=>field.addEventListener('input',clearPreview));
    toggle.onchange=()=>{
      ++request;clearTimeout(timer);results.textContent='';selected=null;
      if(fields)fields.hidden=!toggle.checked;
      host.querySelector('[data-f-name-label]').textContent=toggle.checked?'姓名':'姓名或工号';
      if(!toggle.checked&&input.value)input.oninput();
    };
    input.oninput=()=>{selected=null;clearTimeout(timer);const generation=++request;
      results.textContent='';if(toggle.checked||!input.value.trim())return;
      timer=setTimeout(async()=>{try{const data=await rtApi('/api/rotation-board/people-search?q='+encodeURIComponent(input.value));if(!input.isConnected||generation!==request)return;
        results.innerHTML=data.people.map((p,i)=>`<button type="button" class="secondary" data-f-result="${i}">${esc(p.name)} · ${esc(p.pid)} · ${esc(p.attraction||'')}</button>`).join('');
        results.querySelectorAll('[data-f-result]').forEach(b=>b.onclick=()=>{selected=data.people[Number(b.dataset.fResult)];results.textContent=selected.name+' · '+selected.pid;});
      }catch(error){if(input.isConnected&&generation===request)results.textContent=error.message;}},200);
    };
    save.onclick=async()=>{const temporary=toggle.checked,pid=temporary?number?.value.trim():selected?.pid;
      if(!temporary&&!selected){toast('请先选择员工，或勾选临时人员',true);return;}
      const body={action:'add_person',temporary,pid,name:input.value.trim(),start_day_offset:Number(host.querySelector('[name=start_day_offset]').value),start:host.querySelector('[name=start]').value,end:host.querySelector('[name=end]').value};
      save.disabled=true;
      try{
        if(temporary&&pid&&!preview){
          const generation=revision;
          const result=await rtPost('/api/rotation-board/people-preview',body);
          if(!input.isConnected||generation!==revision)return;
          const facts=result.identity;
          const account=result.initial_pin?'新临时账号用完整工号登录，初始密码为工号后四位。'
            :result.reuse_account?'沿用已有轮岗登录方式。':facts.issues.length?'用原账号密码登录，仅可查看本人轮岗待办。':'用原员工账号登录。';
          identity.textContent=[facts.name,facts.origin_name,...facts.issues,account].filter(Boolean).join(' · ');
          preview=result;
          save.textContent='确认新增';
          return;
        }
        await forecastSend(preview?{...body,expected_identity:preview.digest,confirm_exceptions:true}:body);
        if(input.isConnected){++request;clearTimeout(timer);closeModal();}
      }catch(error){clearPreview();toast(error.message,true);}finally{save.disabled=false;}
    };
  });
}
document.addEventListener('click',event=>{
  clearTimeout(forecastPostClickTimer);
  if(!forecastActive())return;
  const target=event.target.closest('[data-f-toggle-line],[data-f-board],[data-f-check-in],[data-f-correct-check-in],[data-f-arrive],[data-f-exception],[data-f-person],[data-f-vacant],[data-f-post],[data-f-head],[data-f-add]');
  if(!target)return;event.preventDefault();event.stopImmediatePropagation();
  if(target.hasAttribute('data-f-toggle-line')){
    const id=target.dataset.fToggleLine;
    const collapse=target.getAttribute('aria-expanded')==='true';
    if(collapse)forecastCollapsedPhoneLines.add(id);
    else forecastCollapsedPhoneLines.delete(id);
    const label=collapse?'展开':'收起';
    target.textContent=label;
    target.setAttribute('aria-label',`${label} ${id} 线路`);
    target.setAttribute('aria-expanded',String(!collapse));
    target.closest('.rt-line').classList.toggle('is-collapsed',collapse);
    document.getElementById(target.getAttribute('aria-controls')).hidden=collapse;
  }
  else if(target.hasAttribute('data-f-board'))forecastConfirm(personOf(target.dataset.fBoard));
  else if(target.hasAttribute('data-f-check-in')){
    const p=personOf(target.dataset.fCheckIn);
    if(p?.canBatchCheckIn){
      target.disabled=true;
      void forecastRun({action:'batch_check_in',pid:p.pid,confirmation_token:p.confirmationTokens.batch_check_in})
        .then(ok=>{if(ok&&forecastScreen())toast(`${p.name} 已签到`);})
        .finally(()=>{target.disabled=false;});
    }
  }
  else if(target.hasAttribute('data-f-correct-check-in')){
    const p=personOf(target.dataset.fCorrectCheckIn);
    if(p?.canCorrectCheckIn){
      const body={action:'correct_check_in',pid:p.pid,confirmation_token:p.confirmationTokens.correct_check_in};
      confirmBox('补记已到',`<p>确认 ${esc(p.name)} 已到？</p>`,'确认已到',()=>forecastRun(body));
    }
  }
  else if(target.hasAttribute('data-f-arrive'))forecastArrive(personOf(target.dataset.fArrive));
  else if(target.hasAttribute('data-f-exception'))forecastException(personOf(target.dataset.fException));
  else if(target.hasAttribute('data-f-person'))forecastPerson(forecastPoolPerson(target.dataset.fPerson));
  else if(target.hasAttribute('data-f-post'))forecastPostClick(event,target);
  else if(target.hasAttribute('data-f-vacant')){
    const [line,i]=target.dataset.fVacant.split('#'),post=RT.data.day.lines.find(l=>l.id===line)?.posts[i];
    if(post?.key===target.dataset.fPostKey&&!post.occ&&forecastPostOperator())forecastPostMenu(line,Number(i),post.key,RT.data.day.date,post);
  }
  else if(target.hasAttribute('data-f-head'))forecastHead(target.dataset.fHead);
  else if(target.hasAttribute('data-f-add'))forecastAdd();
},true);
document.addEventListener('contextmenu',event=>{const head=event.target.closest('[data-f-head]');if(forecastActive()&&forecastOperator()&&head){event.preventDefault();forecastHead(head.dataset.fHead);}},true);
document.addEventListener('dblclick',event=>{const post=event.target.closest('[data-f-post]');if(!forecastActive()||!post||!forecastPostOperator()||RT.modalOpen)return;event.preventDefault();event.stopImmediatePropagation();forecastRenamePost(post);},true);
document.addEventListener('keydown',event=>{
  if(event.key==='Escape')clearTimeout(forecastPostClickTimer);
  if(!forecastActive()||!forecastOperator())return;
  if((event.key==='Enter'||event.key===' ')&&event.target.matches('[data-f-head][role="button"]')){
    event.preventDefault();forecastHead(event.target.dataset.fHead);
  }else if(event.key==='F2'&&event.target.matches('[data-f-post]')&&!RT.modalOpen){
    event.preventDefault();event.stopImmediatePropagation();forecastRenamePost(event.target);
  }
},true);
function forecastDragSource(element){
  if(!element||!forecastActive())return null;
  const {date,forecastSnapshot:snapshot}=RT.data.day;
  if(forecastScreen()){
    const pid=element.dataset.fDrag,token=personOf(pid)?.confirmationTokens?.rest_to_meal;
    return token&&element.closest('[data-f-pool=rest]')?{kind:'rest-to-meal',pid,date,token}:null;
  }
  if(!forecastOperator()||forecastPhoneBoard())return null;
  if(element.hasAttribute('data-f-post')){
    if(!forecastPostOperator()||RT.editingPost)return null;
    const [line,index]=element.dataset.fPost.split('#');
    return {kind:'post',line,i:Number(index),key:element.dataset.fPostKey,date,snapshot};
  }
  const pid=element.dataset.fDrag,person=forecastPoolPerson(pid);
  if(!person)return null;
  return {kind:'person',pid,date,snapshot,rosterSick:!!person.rosterSick,
    sourcePool:element.closest('[data-f-pool]')?.dataset.fPool,
    context:person.rosterSick?null:forecastPersonContext(person)};
}

document.addEventListener('dragstart',event=>{
  const element=event.target.closest('[data-f-post],[data-f-drag]');
  if(!element||!forecastActive()||(!forecastOperator()&&!forecastScreen()))return;
  if(forecastPhoneBoard()){event.preventDefault();return;}
  clearTimeout(forecastPostClickTimer);
  const source=rotationDragSourceAtStart(event,element);
  if(!source||source.kind==='daily'){event.preventDefault();return;}
  forecastDrag=source;
  event.stopImmediatePropagation();
  RT.dragging=true;
  const transfer=event.dataTransfer;
  transfer.effectAllowed='move';
  if(source.kind==='rest-to-meal'){
    transfer.setData('text/plain','转入吃饭区');
  }else if(source.kind==='post'){
    const encoded=JSON.stringify(source);
    transfer.setData('application/x-rotation-post',encoded);
    transfer.setData('text/plain','rotation-post:'+encoded);
  }else{
    transfer.setData('application/x-rotation-person',source.pid);
    transfer.setData('application/x-rotation-person-context',JSON.stringify(source));
    transfer.setData('text/plain','rotation-person:'+source.pid);
  }
},true);
function isRestToMealTarget(target){
  return forecastDrag?.kind==='rest-to-meal'&&target.closest('[data-f-pool=meal]');
}
// WebKit 快速松手时可能只有 dragenter，来不及触发第一次 dragover。
document.addEventListener('dragenter',event=>{
  if(isRestToMealTarget(event.target))event.preventDefault();
},true);
document.addEventListener('dragover',event=>{
  if(isRestToMealTarget(event.target))event.preventDefault();
  else if(forecastActive()&&forecastOperator()&&!forecastPhoneBoard()&&event.target.closest('[data-f-slot],[data-f-pool]:not([data-f-pool=exception])'))event.preventDefault();
},true);
document.addEventListener('dragend',()=>{if(!forecastTouch){forecastDrag=null;RT.dragging=false;RT.pressing=false;}},true);
function forecastDropGesture(gesture,pid,target){
  if(gesture?.kind==='rest-to-meal'&&forecastScreen()){
    if(!target?.closest('[data-f-pool=meal]')||RT.modalOpen)return;
    const p=personOf(gesture.pid);
    if(RT.data?.day?.date!==gesture.date||p?.confirmationTokens?.rest_to_meal!==gesture.token){
      toast('人员状态已变化，请重新拖拽',true);return;
    }
    confirmRotation(p,'rest_to_meal',forecastPath());
    return;
  }
  if(!target||!forecastActive()||!forecastOperator()||forecastPhoneBoard())return;
  const slot=target.closest('[data-f-slot]'),pool=target.closest('[data-f-pool]');
  if(!pid){
    if(!slot||!forecastPostOperator()||gesture?.kind!=='post'){toast('请将岗位拖到另一个岗位',true);return;}
    const [line,index]=slot.dataset.fSlot.split('#');forecastPostSwap(gesture,line,Number(index),slot.dataset.fSlotKey);return;
  }
  if(!slot&&!pool)return;
  if(!rotationDropAllowed([],gesture?.sourcePool,pool?.dataset.fPool,!!RT.data.day.prestartPlanRevision))return;
  const dragSnapshot=gesture?.snapshot;
  const person=forecastPoolPerson(pid);
  if(!person)return;
  if(gesture?.kind!=='person'||gesture.pid!==pid||gesture.date!==RT.data.day.date||
      gesture.rosterSick!==!!person.rosterSick||
      (person.rosterSick?dragSnapshot!==RT.data.day.forecastSnapshot:
        (Object.hasOwn(gesture.context||{},'plannedSeat')!==!!RT.data.day.prestartPlanRevision||
         Object.entries(forecastPersonContext(person)).some(([key,value])=>key==='plannedSeat'?
           JSON.stringify(gesture.context?.[key])!==JSON.stringify(value):gesture.context?.[key]!==value)))){
    toast('人员状态或岗位已变化，请重新拖拽',true);RT.render();return;
  }
  if(slot){
    if(person.rosterSick){toast('请先将班表病假人员移入人员池，再安排上岗',true);return;}
    if(dragSnapshot!==RT.data.day.forecastSnapshot){toast('岗位安排已变化，请重新拖拽',true);RT.render();return;}
    const [line,i]=slot.dataset.fSlot.split('#');
    if(!forecastMode101Drop(person,line,Number(i),dragSnapshot))forecastPlace(pid,line,Number(i));
  }
  else if(pool.dataset.fPool==='unseat'){
    const day=RT.data.day,seat=forecastPlanSeat(person,day);
    if(!seat||!rotationDropAllowed([seat.post]))return;
    if(dragSnapshot!==day.forecastSnapshot){toast('岗位安排已变化，请重新拖拽',true);return;}
    rotationConfirmUnseat(person,seat.key,seat.post.planKind,body=>forecastPlanChange(day,body));
  }
  else if(pool.dataset.fPool!=='exception'){
    const source=pool.dataset.fPool==='away'&&RT.data.day.lines.flatMap(l=>l.posts).find(p=>p.occ===pid);
    if(source?.mode101?.phase==='fixed')forecast101Away(person,source,dragSnapshot,gesture.context);
    else void forecastPoolMove(person,pool.dataset.fPool,undefined,undefined,gesture.context);
  }
}
document.addEventListener('drop',event=>{
  if(!forecastTouch&&forecastDrag?.kind==='rest-to-meal'){
    const source=forecastDrag;
    forecastDrag=null;RT.dragging=false;RT.pressing=false;
    if(event.target.closest('[data-f-pool=meal]')){
      event.preventDefault();event.stopImmediatePropagation();
      forecastDropGesture(source,source.pid,event.target);
    }
    return;
  }
  if(forecastTouch||!forecastActive()||!forecastOperator()||forecastPhoneBoard())return;
  if(forecastDrag&&forecastDrag.date!==RT.data.day.date){forecastDrag=null;RT.dragging=false;RT.pressing=false;toast('轮岗日期已变化，请重新拖拽',true);return;}
  const transfer=event.dataTransfer,raw=transfer.getData('text/plain');
  const postRaw=transfer.getData('application/x-rotation-post')||(raw.startsWith('rotation-post:')?raw.slice(14):'');
  const post=!!postRaw||forecastDrag?.kind==='post';
  const encoded=post?postRaw:transfer.getData('application/x-rotation-person-context');
  let gesture=forecastDrag;
  if(encoded){try{gesture=JSON.parse(encoded);}catch{gesture=null;}}
  const pid=post?null:transfer.getData('application/x-rotation-person')||(raw.startsWith('rotation-person:')?raw.slice(16):'')||gesture?.pid;
  if(!post&&!pid)return;
  event.preventDefault();event.stopImmediatePropagation();forecastDrag=null;RT.dragging=false;RT.pressing=false;
  forecastDropGesture(gesture,pid,event.target);
},true);

// Native HTML drag does not consistently start from a finger. Track its original
// source and hit-test its destination, then use the same drop rules as the mouse.
let forecastTouch=null;
function forecastTouchTarget(touch){
  return document.elementFromPoint(touch.clientX,touch.clientY)?.closest('[data-f-slot],[data-f-pool]');
}
function updateForecastTouchTarget(drag){
  let target=forecastTouchTarget(drag);
  if(drag.source.kind==='rest-to-meal'&&target?.dataset.fPool!=='meal')target=null;
  if(target===drag.origin||target?.dataset.fPool==='exception'||(drag.source.kind==='post'&&!target?.hasAttribute('data-f-slot')))target=null;
  if(drag.target!==target){
    drag.target?.classList.remove('rt-touch-target');
    target?.classList.add('rt-touch-target');
    drag.target=target;
  }
}
function scrollForecastTouch(){
  const drag=forecastTouch;
  if(!drag?.moved)return;
  drag.frame=0;
  if(scrollRotationEdge(drag.clientY)){
    updateForecastTouchTarget(drag);
    drag.frame=requestAnimationFrame(scrollForecastTouch);
  }
}
function clearForecastTouch(){
  const drag=forecastTouch;
  if(!drag)return;
  document.removeEventListener('touchmove',moveForecastTouch,true);
  cancelAnimationFrame(drag.frame);
  drag.target?.classList.remove('rt-touch-target');
  forecastTouch=null;RT.dragging=false;
}
document.addEventListener('touchstart',event=>{
  if(event.touches.length!==1){clearForecastTouch();return;}
  const sourceEl=event.target.closest('[data-f-post],[data-f-drag]');
  const control=event.target.closest('button,input,select,textarea,a');
  if(!sourceEl||forecastDrag||RT.modalOpen||(control&&control!==sourceEl&&!control.hasAttribute('data-f-person')))return;
  const source=forecastDragSource(sourceEl);
  if(!source)return;
  const touch=event.changedTouches[0];
  forecastTouch={id:touch.identifier,source,origin:sourceEl.closest('[data-f-slot],[data-f-pool]'),
    startX:touch.clientX,startY:touch.clientY,clientX:touch.clientX,clientY:touch.clientY,moved:false,frame:0};
  RT.dragging=true;
  document.addEventListener('touchmove',moveForecastTouch,{capture:true,passive:false});
},{capture:true,passive:true});
function moveForecastTouch(event){
  const drag=forecastTouch,touch=event.changedTouches[0];
  if(!drag||touch.identifier!==drag.id)return;
  if(!drag.moved&&Math.hypot(touch.clientX-drag.startX,touch.clientY-drag.startY)<10)return;
  if(event.cancelable)event.preventDefault();
  drag.moved=true;drag.clientX=touch.clientX;drag.clientY=touch.clientY;
  updateForecastTouchTarget(drag);
  if(!drag.frame)scrollForecastTouch();
}
// Some touch browsers also start HTML drag on a long press. Only one gesture
// may own the drop; this touch sequence is already handled below.
window.addEventListener('dragstart',event=>{
  if(forecastTouch){event.preventDefault();event.stopImmediatePropagation();}
},true);
window.addEventListener('contextmenu',event=>{if(forecastTouch)event.preventDefault();},true);
document.addEventListener('touchend',event=>{
  const drag=forecastTouch,touch=event.changedTouches[0];
  if(!drag||touch.identifier!==drag.id)return;
  clearForecastTouch();
  if(!drag.moved)return;
  // Cancel the compatibility click on the card or the newly opened dialog.
  if(event.cancelable)event.preventDefault();
  const target=forecastTouchTarget(touch);
  if(target&&target!==drag.origin&&!RT.modalOpen)forecastDropGesture(drag.source,drag.source.pid,target);
},{capture:true,passive:false});
document.addEventListener('touchcancel',clearForecastTouch,{capture:true,passive:true});
window.addEventListener('blur',clearForecastTouch);
forecastPhoneLayout.addEventListener('change',()=>{
  if(!forecastActive()||!forecastOperator()||tab!=='board')return;
  if(forecastPhoneBoard()){
    clearForecastTouch();
    forecastDrag=null;rotationMousePress=null;RT.dragging=false;RT.pressing=false;
  }
  if(!RT.modalOpen&&!RT.editingPost)RT.render();
});
