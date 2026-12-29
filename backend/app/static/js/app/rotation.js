// Formal employee rotation entry and personal action-center tasks.
import '../rotation-task-presentation.js';
import { api, json } from './api.js';
import { beginViewRequest, registerPageCleanup } from './context.js';
import { confirmModal, noticeModal, selectModal } from './dialogs.js';
import { applyRotationBadge, rotationBadgeRead } from './navigation.js';
import { rotationUpdatesConnected, subscribeRotationUpdates } from './rotation-updates.js';
import { esc, portalPath } from './format.js';
import { state } from './state.js';
import { toast } from './toast.js';

// Capture this before the workbench fetches the identity used to build its views.
const pageSession=globalThis.RotationTaskPresentation.sessionMarker();

// Existing navigation ID remains stable; real employee identity authorizes the formal board.
async function renderRotationTest(){
  const request=beginViewRequest();
  if(!request.isCurrent())return;
  const codes=state.me.role_codes||[state.me.role_code,...(state.me.duty_role_codes||[])];
  if(!codes.some(code=>['CM','TR','SUPERVISOR','TA_SUPERVISOR','GSM','TA_GSM','ADMIN'].includes(code))){location.href=portalPath('/?view=actionCenter');return;}
  location.href=portalPath('/rotation-board');
}

const hm=value=>{
  if(value===null||value===undefined)return '--:--';
  const minute=((Math.floor(value)%1440)+1440)%1440;
  return `${String(Math.floor(minute/60)).padStart(2,'0')}:${String(minute%60).padStart(2,'0')}`;
};
const taskTime=value=>value===null||value===undefined?'--:--':hm(value)+(Math.floor((value-Math.floor(value))*60+1e-6)?':'+String(Math.floor((value-Math.floor(value))*60+1e-6)).padStart(2,'0'):'');
const personalTaskPaused=p=>!!(p.timeoutCase||p.timeoutPending||p.task?.status==='exception_hold');
function personalAssignment(p,data){
  if(personalTaskPaused(p)||p.entryHold)return null;
  if(p.task)return ['assigned','forecast'].includes(p.task.status)?p.assign:null;
  return data.taskWorkflow===false?p.assign:null;
}
function minuteValue(at,now,elapsed){return Math.max(0,elapsed?Math.floor(now-at):Math.ceil(at-now));}
function minutesDisplay(at,now,elapsed=false){
  return `<span data-rotation-${elapsed?'elapsed':'countdown'}="${Number(at)}">${minuteValue(at,now,elapsed)}</span>`;
}
function personalTiming(p,now){
  const start=p.continuousStart??p.lineStart;
  if(p.state==='onpost'&&start!==null&&start!==undefined)return `<p role="status">${p.timingUnverified?'历史时间待核实 · 核实后已记录':'连续在岗'} ${minutesDisplay(start,now,true)} 分钟</p>`;
  return p.timingUnverified?'<p role="status">历史时间待核实</p>':'';
}
function personalReceipt(result){
  if(result.action==='reenter')return result.state==='meal'?'已进圈吃饭':'已进圈休息';
  if(result.action==='resolve_exception')return '异常原因已提交';
  if(result.action==='batch_check_in')return '已签到';
  return result.action==='depart'?'已确认上岗安排，请前往 '+esc(result.line)+'线 · '+esc(result.post)+' 执行':'已到休息室';
}
function taskLine(line,pid,live=false){
  if(!line)return '';
  const heading=live?'本线实时站位':`${esc(line.id)}线 · 岗位详情`;
  return `<div class="rt-line"><div class="rt-line-head"><strong>${heading}</strong></div>${line.posts.map(post=>{
    const me=post.occ===pid;
    return `<div class="rt-post${me?' me':''}"><span class="rt-pn">${esc(post.name)}</span><span class="rt-who-name">${me?`<strong class="rt-own-post-name">${esc(post.occName||'空岗')}</strong>`:esc(post.occName||'空岗')}${post.missedCheckIn?'<small class="rt-badge rt-missed-attendance">未答到</small>':''}${post.hold?'<span class="rt-badge post-hold">定岗</span>':''}</span><span class="rt-mins">${live&&me?'本人':post.open?'':'未开岗'}</span></div>`;
  }).join('')}</div>`;
}

function manualBoardingTask(result,receipt=false){
  if(result?.action!=='depart'||result.status!=='executed'||!result.task)return '';
  return globalThis.RotationTaskPresentation.boardingTask(result.task,{
    pid:result.pid,line:result.task.line||result.line,post:result.task.entryPost||result.post,when:`${taskTime(result.minute)} 手动确认`,
    adjustment:result.route_adjustment,control:'<p class="rt-direct-departure">已手动确认，请出发</p>',receipt,
  });
}
function showDepartureReceipt(receipt){
  const content=manualBoardingTask(receipt,true)||globalThis.RotationTaskPresentation.departureReceipt(receipt);
  if(!content)return false;
  void noticeModal('已确认上岗',content,'关闭');
  return true;
}

function livePosts(line,pid,open){
  if(!line?.posts)return '';
  const post=line.posts.find(item=>item.occ===pid);
  return `<details class="rt-live-posts" data-live-posts ${open?'open':''}><summary>查看我当前的实时岗位</summary>
    <div class="rt-live-posts-content"><div class="rt-boarding-meta"><strong>看板当前岗位</strong>${post?'<span class="rt-onpost-badge">已在岗</span>':''}</div>
    <p class="rt-live-position">${post?`${esc(line.id)} 线 · ${esc(post.name)}`:'当前未占岗'}</p>
    <p class="field-hint" role="status" data-live-posts-error hidden>暂未更新，显示上次站位。</p>${taskLine(line,pid,true)}</div></details>`;
}

function personalShift(p){
  return hm(p.end);
}
function morningRestCountdown(until,now){
  const seconds=Math.max(0,Math.ceil((until-now)*60-1e-6));
  return globalThis.RotationTaskPresentation.boardingCountdown(seconds,false).replace(/s$/, '秒');
}
function departureControl(person,task,now){
  const allowedAt=Math.max(...[person.readyAt,task?.allowedAt??person.assign?.departAt].filter(Number.isFinite));
  const deadline=task?.deadlineAt;
  const expired=Number.isFinite(deadline)&&now>=deadline-1e-8;
  const waiting=now<allowedAt-1e-8;
  const ready=!expired&&!waiting&&person.canDepart;
  const limit=waiting?allowedAt:ready?deadline:null;
  const seconds=Number.isFinite(limit)?Math.max(0,Math.ceil((limit-now)*60-1e-6)):null;
  const countdown=globalThis.RotationTaskPresentation.boardingCountdown(seconds,ready);
  const phase=expired?'expired':waiting?'rest':ready?'ready':'pending';
  if(phase==='rest'){
    const stage=person.state==='meal'?'用餐中':person.breakKind==='meal_rest'?'饭后休息':'';
    const text=stage?`${stage} · ${hm(allowedAt)}可上岗`:`休息至 ${hm(allowedAt)}`;
    return {phase,disabled:true,text,remaining:countdown.replace(/s$/, '秒')};
  }
  const label={expired:'上岗已超时',ready:'确认出发',pending:'等待上岗'}[phase];
  return {phase,disabled:!ready,text:countdown?`${label} ${countdown}`:label};
}
function departureButtonContent(control){
  return control.phase==='rest'?`<span>${control.text}</span> <strong class="rt-depart-remaining">${control.remaining}</strong>`:control.text;
}
function syncDepartureButton(button,person,task,now){
  const previous=button.dataset.departPhase;
  const control=departureControl(person,task,now);
  if(control.phase!==previous){
    button.innerHTML=departureButtonContent(control);
  }else if(control.phase==='rest'){
    const remaining=button.querySelector('.rt-depart-remaining');
    if(remaining.textContent!==control.remaining)remaining.textContent=control.remaining;
    if(button.firstElementChild.textContent!==control.text)button.firstElementChild.textContent=control.text;
  }else if(button.textContent!==control.text)button.textContent=control.text;
  button.disabled=control.disabled;
  button.dataset.departPhase=control.phase;
  return (previous==='rest'&&control.phase!=='rest')||(previous==='ready'&&control.phase==='expired');
}
function personalConfirmation(p,action,data,pending,result){
  if(personalTaskPaused(p))return '';
  const arrived=!action&&['rest','meal'].includes(p.state)&&result?.action==='arrive';
  if(action!=='arrive'&&!arrived)return '';
  const a=p.batchPreview?null:personalAssignment(p,data);
  const destination=`${esc(a?.line||'')} · ${esc(a?.entryPost||'入口岗位')}`;
  const selected=p.state==='meal'?'meal':'rest';
  const choice=(value,title,hint,checked,disabled=false)=>`<label class="rt-confirm-choice"><input type="radio" name="formalRotationMeal" value="${value}" ${checked?'checked':''} ${disabled?'disabled':''}><span><strong>${title}</strong><small>${hint}</small></span></label>`;
  const choices=p.mealOptions?.forced?choice('meal','吃饭','本次按原规则安排吃饭',true,true):p.mealOptions?.canChoose?choice('rest','休息','确认后开始休息计时',true)+choice('meal','吃饭','确认后开始吃饭计时',false):choice('rest','休息','本次按原规则安排休息',true);
  const source=p.lastDeparture,ending=p.arrivalOutcome;
  const outcome=ending==='done'?'本次确认后结束当日轮岗。':ending==='away'?'本次确认后按原安排转为圈外状态。':'';
  const receipt=result?`<p class="field-hint rt-confirm-receipt">最近安排生效：${hm(result.minute)} · ${personalReceipt(result)}</p>`:'';
  const submitControl=pending?'<p role="status">上次提交结果待核对，可刷新或使用原步骤重试。</p><button type="button" class="primary" data-rotation-retry>重试本次确认</button>'
    :action?'<button type="button" class="primary" data-rotation-task="arrive">确认已到休息室</button>'
    :'<button type="button" class="primary" disabled>已确认</button>';
  return `<section class="panel rt-personal-task rt-confirm-page" data-confirm-page="room">
    <header class="rt-confirm-brand"><strong>FZ工作台</strong><span>轮岗</span><a href="${portalPath('/rotation-board')}">当日看板</a></header>
    <div class="rt-personal-identity"><strong>${esc(p.name)}</strong><span>${personalShift(p)}</span><small class="rt-confirm-tag">${arrived?(selected==='meal'?'吃饭中':'休息中'):'待确认'}</small></div>
    <div class="rt-confirm-heading"><h3>回休息室确认</h3></div>
    <p class="rt-confirm-lead">实际到达休息室后，再确认。</p>${source?`<div class="rt-confirm-origin"><span>本次下岗</span><strong>${esc(source.line)} · ${esc(source.post)}</strong></div>`:''}
    ${ending?`<p class="rt-confirm-rule">${outcome}</p>`:arrived?`<div class="rt-confirm-result" role="status"><strong>${selected==='meal'?'吃饭':'休息'}已开始</strong><p>${selected==='meal'?'餐休':''}至 ${hm(p.readyAt)} · 剩 ${minutesDisplay(p.readyAt??data.clock.minute,data.clock.minute)} 分钟。</p></div>`:`<fieldset class="rt-confirm-choices"><legend>本次安排<small>${p.mealOptions?.canChoose?'当前可选择休息或吃饭':'按当前餐休规则安排'}</small></legend>${choices}</fieldset><p class="rt-confirm-rule">从本次确认开始计时，<br>以系统显示的餐休倒计时为准。</p>`}
    ${arrived&&a?`<div class="rt-confirm-destination"><span>${p.task?.status==='forecast'?'下一次预计安排':'下一次上岗任务已派发'}</span><strong>${destination}</strong><small>${taskTime(a.departAt)} 允许出发，餐休结束后才可确认。</small></div>`:''}
    ${personalTiming(p,data.clock.minute)}
    ${p.postHold?`<p class="field-hint">持续定岗 · ${hm(p.postHold.since)}起 · ${esc(p.postHold.reason)}</p>`:''}
    ${submitControl}${receipt}
  </section>`;
}

function personalBoarding(p,action,data,pending,result,batch){
  const {boardingTask}=globalThis.RotationTaskPresentation;
  let card='';
  if(action==='depart'){
    const a=personalAssignment(p,data),task=p.task||{routes:p.departureRoutes};
    const depart=departureControl(p,task,data.clock.minute);
    const retry='<p role="status">上次提交结果待核对。</p><button type="button" class="primary" data-rotation-retry>重试本次确认</button>';
    const content=departureButtonContent(depart);
    const button=`<button type="button" class="primary rt-depart-button" data-rotation-task="depart" data-depart-phase="${depart.phase}" ${depart.disabled?'disabled':''}>${content}</button>`;
    card=boardingTask(task,{pid:p.pid,line:a?.line,post:a?.entryPost||'入口岗位',label:'待出发 · 本次任务',
      when:p.task?.transferredFromName?`转接自 ${p.task.transferredFromName}`:'',
      control:`<div class="rt-confirm-depart-action">${pending?retry:button}</div>`});
  }else if(batch?.line){
    card=boardingTask(batch,{pid:p.pid,post:batch.post,when:`${taskTime(p.batchPresentation.at)} 批量排岗`,batch:true,
      control:'<p class="rt-direct-departure">已自动排岗，直接出发</p>'});
  }else if(!action&&p.state==='onpost'){
    card=manualBoardingTask(result);
  }
  return card?`<section class="panel rt-personal-task rt-confirm-page rt-personal-boarding" data-confirm-page="depart">
    <header class="rt-confirm-brand"><strong>个人轮岗</strong><a href="${portalPath('/rotation-board')}">当日看板</a></header>
    <div class="rt-personal-identity"><strong>${esc(p.name)}</strong><span>${personalShift(p)}</span></div>${card}</section>`:'';
}

const PERSONAL_POLL_MS=5000;
const PERSONAL_REFRESH_MS=25000;

function mountRotationTasks(host,request,reminderAnchor=host){
  if(!host||!state.me.rotation_entry)return;
  host.dataset.rotationLive='';
  const taskBody=document.createElement('div'),editor=document.createElement('div');
  host.replaceChildren(taskBody,editor);
  let renderedScope='';
  editor.onsubmit=event=>{event.preventDefault();void submit('resolve_exception');};
  if(!document.getElementById('formalRotationStyles')){const css=document.createElement('link');css.id='formalRotationStyles';css.rel='stylesheet';css.href=portalPath('/static/css/rotation.css')+new URL(import.meta.url).search;document.head.appendChild(css);}
  let actionEpoch=0;
  let busy=false,reading=null,closed=false,data=null,selectedCircle=null,queuedScope=false,queuedRefresh=false,lastReadAt=-Infinity;
  let checkedBoardingBoundary=null;
  const key='formalRotation.todo.'+state.me.id;
  let pending=null;try{pending=JSON.parse(sessionStorage.getItem(key)||'null');}catch{}
  selectedCircle=pending?.body?.attraction_id||null;
  const save=value=>{pending=value;try{if(value)sessionStorage.setItem(key,JSON.stringify(value));else sessionStorage.removeItem(key);}catch{}};
  const sessionCurrent=()=>{
    if(closed)return false;
    if(globalThis.RotationTaskPresentation.sessionMarker()===pageSession)return true;
    closed=true;
    document.body.hidden=true;
    location.reload();
    return false;
  };
  const current=()=>sessionCurrent()&&request.isCurrent()&&host.isConnected;
  const reminder=document.createElement('section');
  reminder.className='rt-shift-reminder';
  reminder.hidden=true;
  reminderAnchor.before(reminder);
  const punchKey='formalRotation.punchReminder.'+state.me.id;
  let punch=null, clockReceivedAt=0;
  try{punch=JSON.parse(sessionStorage.getItem(punchKey)||'null');}catch{}
  function savePunch(value){
    punch=value;
    try{sessionStorage.setItem(punchKey,JSON.stringify(value));}catch{}
  }
  function rememberPunch(date,body){
    if(body.action==='batch_check_in'&&body.confirmation_token&&punch?.token!==body.confirmation_token){
      savePunch({date,token:body.confirmation_token,dismissed:false});
    }
  }
  function localMinute(clock,receivedAt=clockReceivedAt){
    return clock.minute+(clock.paused?0:(performance.now()-receivedAt)/60000*(clock.speed??1));
  }
  function updateTimeDisplays(){
    if(!data?.clock)return;
    const now=localMinute(data.clock);
    for(const node of taskBody.querySelectorAll('[data-rotation-countdown],[data-rotation-elapsed]')){
      const elapsed=node.hasAttribute('data-rotation-elapsed');
      const at=Number(elapsed?node.dataset.rotationElapsed:node.dataset.rotationCountdown);
      const text=String(minuteValue(at,now,elapsed));
      if(node.textContent!==text)node.textContent=text;
    }
    const morning=taskBody.querySelector('[data-morning-rest-until]');
    if(morning){
      const text=morningRestCountdown(Number(morning.dataset.morningRestUntil),now);
      if(morning.textContent!==text)morning.textContent=text;
    }
    const departure=taskBody.querySelector('[data-depart-phase]');
    if(!busy&&departure&&syncDepartureButton(departure,data.person,data.person.task,now))void load();
    const p=data.person;
    const boardingAt=Math.max(p?.readyAt??-Infinity,p?.assign?.allowedAt??-Infinity,p?.assign?.notBefore??-Infinity);
    if(!busy&&!data.clock.paused&&!p?.canDepart&&p?.assign&&['rest','meal','ready'].includes(p.state)
        &&data.clock.minute<boardingAt&&now>=boardingAt){
      const boundary=[data.clock.date,data.attraction_id,p.pid,boardingAt].join(':');
      if(checkedBoardingBoundary!==boundary){
        checkedBoardingBoundary=boundary;
        void load(false,true);
      }
    }
  }
  function updateReminder(){
    const p=data?.person, clock=data?.clock;
    const deadline=p?.batchCheckInDeadline;
    const seconds=p?.canBatchCheckIn&&Number.isFinite(deadline)
      ? Math.ceil((deadline-localMinute(clock))*60-1e-6)
      : 0;
    const alreadyConfirmed=punch?.date===clock?.date&&punch?.token===p?.confirmationTokens?.batch_check_in;
    const canSign=seconds>0&&!alreadyConfirmed&&!data.readOnly&&!pending&&!host.dataset.scopeLoading;
    const showPunch=punch&&!punch.dismissed&&clock?.date===punch.date;
    const mode=canSign?'check-in':showPunch?'punch':'';
    if(reminder.dataset.mode!==mode){
      reminder.dataset.mode=mode;
      reminder.hidden=!mode;
      if(mode==='check-in'){
        reminder.innerHTML=`<div class="rt-shift-reminder-heading"><div><h3 role="status"></h3><p data-shift-deadline></p></div><span class="rt-shift-countdown" role="timer" aria-label="签到剩余时间"></span></div><button type="button" class="rt-shift-reminder-primary" data-rotation-task="batch_check_in">已到</button>`;
        reminder.querySelector('button').onclick=()=>submit('batch_check_in');
      }else if(mode==='punch'){
        reminder.innerHTML='<div><h3 role="status">上班卡打了吗？</h3><p>请在考勤系统完成上班打卡。</p></div><div class="rt-shift-reminder-actions"><button type="button" class="rt-shift-reminder-primary" data-punch-dismiss>已打卡</button><button type="button" class="secondary" data-punch-dismiss>稍后处理</button></div>';
        reminder.querySelectorAll('[data-punch-dismiss]').forEach(button=>button.onclick=()=>{
          savePunch({...punch,dismissed:true});
          updateReminder();
        });
      }else reminder.replaceChildren();
    }
    if(!canSign)return;
    const urgent=seconds<=120;
    reminder.classList.toggle('rt-shift-reminder-urgent',urgent);
    const title=reminder.querySelector('h3');
    const titleText=urgent?'签到即将截止':'请确认已到';
    if(title.textContent!==titleText)title.textContent=titleText;
    reminder.querySelector('[data-shift-deadline]').textContent=`${hm(p.start)} 班 · ${hm(deadline)} 截止`;
    reminder.querySelector('[role=timer]').textContent=`${String(Math.floor(seconds/60)).padStart(2,'0')}:${String(seconds%60).padStart(2,'0')}`;
    reminder.querySelector('button').disabled=busy;
  }
  const confirmScope=(title,message,options,label='确认')=>confirmModal(title,`<p>当前景点圈：${esc(data?.identity?.attraction_name||state.me.attraction_name||'')}</p>${message}`,label,options);
  const arrivalFormState=payload=>{
    const p=payload?.person;
    return JSON.stringify([payload?.clock?.date,payload?.attraction_id,p?.state,p?.confirmationTokens,
      p?.canDepart,p?.arrivalOutcome,p?.mealEligible,p?.ate,p?.mealOptions?.canChoose,p?.mealOptions?.forced,
      p?.mealOptions?.supply,p?.mealOptions?.required,p?.mealOptions?.reserveWithin,personalTaskPaused(p||{})]);
  };
  function load(force=false, invalidated=false, livePostsOnly=false){
    if(reading){
      if(force)queuedScope=true;
      else if(invalidated)queuedRefresh=true;
      return reading;
    }
    if(!current()||busy)return;
    const nextRead=read(force,livePostsOnly).finally(()=>{
      if(reading!==nextRead)return;
      reading=null;
      if((queuedScope||queuedRefresh)&&current()){
        const forceNext=queuedScope;
        queuedScope=false;
        queuedRefresh=false;
        void load(forceNext);
      }
    });
    reading=nextRead;
    return reading;
  }

  async function read(force,livePostsOnly){
    const epoch=actionEpoch;
    try{
      const requestedCircle=selectedCircle;
      const badgeRead=rotationBadgeRead();
      let next;
      try{
        next=await api('/api/rotation-board/me'+(requestedCircle?'?attraction_id='+requestedCircle:''));
      }catch(error){
        if(epoch!==actionEpoch||error.status!==403||!requestedCircle||pending||!current()||busy||requestedCircle!==selectedCircle)throw error;
        next=await api('/api/rotation-board/me');
      }
      if(epoch!==actionEpoch||!current()||busy||requestedCircle!==selectedCircle)return;
      lastReadAt=performance.now();
      applyRotationBadge(next.rotation_todo_count,badgeRead);
      const active=document.activeElement;
      const samePerson=data?.clock.date===next.clock.date&&data?.attraction_id===next.attraction_id
        &&data?.person?.pid===next.person?.pid;
      const oldLineup=taskBody.querySelector('[data-live-posts]');
      const lineupOpen=samePerson&&oldLineup?.open;
      const lineupFocused=samePerson&&active===oldLineup?.querySelector('summary');
      const sameArrival=data?.clock.date===next.clock.date&&data?.attraction_id===next.attraction_id
        &&data?.person?.confirmationTokens?.arrive===next.person?.confirmationTokens?.arrive;
      const keepControl=!force&&!pending&&host.contains(active)&&active?.matches?.('[name=formalRotationMeal]')
        &&arrivalFormState(data)===arrivalFormState(next);
      data=next;clockReceivedAt=performance.now();selectedCircle=next.attraction_id||selectedCircle;
      globalThis.RotationTaskPresentation.syncExceptionEditor(editor,data,{account:state.me.id,workbench:true,
        blocked:!!pending,paused:data.person&&personalTaskPaused(data.person)});
      if(keepControl&&!data.readOnly)return;
      if(data.readOnly&&pending)save(null);
      if(pending){
        if(pending.date!==data.clock.date){save(null);toast('此前轮岗确认已跨日，请联系主管核对当日记录。',true);}
        else{
          const entry=pending;
          const result=await api('/api/rotation-board/confirmation?date='+encodeURIComponent(entry.date)+'&token='+encodeURIComponent(entry.body.confirmation_token)+(entry.body.attraction_id?'&attraction_id='+entry.body.attraction_id:''));
          if(epoch!==actionEpoch||!current()||busy||pending!==entry)return;
          // A successful receipt lookup is authoritative even when the old
          // step was not committed or was revoked. Transport errors keep it.
          if(result.confirmed&&result.result?.action==='batch_check_in')rememberPunch(pending.date,pending.body);
          save(null);
          if(result.confirmed&&!showDepartureReceipt(result.result))toast('已核实轮岗确认成功');
          if(!result.confirmed)toast('旧步骤未生效或已撤销，请按最新任务操作。');
        }
      }
      if(!current())return;
      const reportButton=editor.querySelector('button');
      if(reportButton)reportButton.disabled=!!pending;
      const circles=data.rotation_circles||[];
      const scopeHtml=circles.length?`<div class="panel rt-personal-scope"><label>当前轮岗景点圈${circles.length>1?`<select data-personal-circle ${pending?'disabled':''}>${circles.map(c=>`<option value="${c.id}" ${c.id===data.attraction_id?'selected':''}>${esc(c.name)}</option>`).join('')}</select>`:`<strong>${esc(circles[0].name)}</strong>`}</label>${pending?'<small>此前确认结果待核对，核对完成后可切换。</small>':''}</div>`:'';
      // Keep the live picker mounted without deferring any updates to the task card.
      if(scopeHtml!==renderedScope||host.dataset.scopeLoading){
        host.querySelector('.rt-personal-scope')?.remove();
        taskBody.insertAdjacentHTML('beforebegin',scopeHtml);
        renderedScope=scopeHtml;
        host.querySelector('[data-personal-circle]')?.addEventListener('change',event=>{
          // A native selector changes its label before firing change. Keep
          // the displayed scope aligned with the in-flight confirmation.
          if(busy||pending){event.target.value=String(data.attraction_id);return;}
          selectedCircle=Number(event.target.value);host.dataset.scopeLoading='true';
          updateReminder();
          host.querySelectorAll('button,select').forEach(el=>el.disabled=true);void load(true);
        });
      }
      host.dataset.rotationCircle=data.attraction_id||'';
      delete host.dataset.scopeLoading;
      updateReminder();
      const previousMeal=sameArrival?host.querySelector('[name=formalRotationMeal]:checked')?.value:null;
      const p=data.person;
      const empty=host.parentElement.querySelector('.action-center-empty');if(empty)empty.hidden=!!p;
      const personalEmpty=document.getElementById('rotationPersonalEmpty');
      if(personalEmpty){personalEmpty.hidden=!!p;personalEmpty.textContent='当前没有已发布的本人轮岗安排，请等待主管更新班表。';}
      if(!p){taskBody.replaceChildren();return;}
      if(data.readOnly){
        taskBody.innerHTML=`<section class="panel rt-personal-task"><h3>我的轮岗</h3><div class="rt-personal-identity"><strong>${esc(p.name)}</strong><span>${personalShift(p)}</span></div><p role="status">旧版轮岗记录仅供查看。</p>${taskLine(data.line,p.pid)}</section>`;
        return;
      }
      if(personalTaskPaused(p)){
        taskBody.innerHTML=`<section class="panel rt-personal-task"><h3>关联任务待处理</h3><div class="rt-personal-identity"><strong>${esc(p.name)}</strong><span>${personalShift(p)}</span></div><p role="status">${p.timeoutPending?'等待前序完成后更新任务，暂不计确认超时':'同线关联任务待负责人核实，暂不计确认超时'}</p><p>旧详情暂停执行，请等待更新后的安排。</p>${personalTiming(p,data.clock.minute)}<a href="${portalPath('/rotation-board')}">当日看板</a></section>`;
        return;
      }
      const a=p.batchPreview?null:personalAssignment(p,data),autoMorning=p.morningRest&&p.batchCheckedIn;
      const needsArrival=['walkback','pending','op'].includes(p.state);
      const action=p.confirmationTokens?.reenter?'reenter':needsArrival?'arrive':!autoMorning&&a&&((['assigned','forecast'].includes(p.task?.status)&&['rest','meal','ready'].includes(p.state))||(p.state==='ready'&&p.canDepart))?'depart':null;
      const waiting=p.scheduledRestStart!==null&&p.scheduledRestStart!==undefined;
      const awayStatus=p.state==='away'&&(p.awayNotice?esc(p.awayNotice).replaceAll('\n','<br>'):
        ['出圈',esc(p.away?.reason||'').replaceAll('\n','<br>'),globalThis.RotationTaskPresentation.awayTime(p,data.clock.minute,hm)].filter(Boolean).join(' · '));
      const exceptionStatus=p.canResolveException&&p.canReportException&&p.confirmationTokens?.resolve_exception
        ?'请填写原因重新确认上岗':'上岗超时，等待大屏、主管、TR或经理人工安排';
      const result=p.state==='away'?null:data.confirmations?.find(r=>r.action!=='correct_check_in'&&!['reversed','superseded'].includes(r.status)
        &&(r.action!=='batch_check_in'||(p.upcomingShift&&p.batchCheckedIn))
        &&(r.action!=='depart'||(!p.batchPresentation?.current&&r.sequence===p.confirmationSequence)));
      const resting=['rest','meal'].includes(p.state);
      const reenteredWithoutTask=resting&&!a&&result?.action==='reenter';
      const breakLabel=reenteredWithoutTask&&p.state==='meal'?'吃饭中 · 餐休剩':p.state==='meal'?`用餐中 · 餐休至 ${hm(p.readyAt)} · 剩`:`${p.breakKind==='meal_rest'?'饭后休息':'休息'}至 ${hm(p.readyAt)} · 剩`;
      const status=p.state==='excluded'?esc(p.label||'不轮岗'):p.state==='away'?awayStatus:p.timeoutCase?'同线关联任务待负责人核实，暂不计确认超时':p.timeoutPending?'等待前序完成后更新任务，暂不计确认超时':waiting?`班次未开始 · ${hm(p.scheduledRestStart)}开始休息`:resting?`${breakLabel} ${minutesDisplay(p.readyAt??data.clock.minute,data.clock.minute)} 分钟`:p.state==='heading'?`前往 ${esc(a?.line||'')} 线，预计${hm(p.arriveAt)}到岗`:p.state==='onpost'?`已确认安排 · ${esc(p.line)}线 · ${esc(p.post)}`:p.state==='ready'&&!action?'等待上岗时间':action==='arrive'?'待确认休息／吃饭':p.state==='done'?'当日轮岗已结束':p.state==='exception'?exceptionStatus:'请留意当日轮岗安排';
      const receipt=result&&!reenteredWithoutTask?`<p class="field-hint">最近安排生效：${hm(result.minute)} · ${personalReceipt(result)}</p>`:'';
      const batch=!action&&!pending&&(p.batchPresentation?.current||
        p.state==='onpost'&&p.batchResult?.line&&Number.isFinite(p.batchOnPost)&&p.batchOnPost===p.batchResult.start)?p.batchResult:null;
      const boarding=personalBoarding(p,action,data,pending,result,batch);
      const confirmation=boarding||personalConfirmation(p,action,data,pending,result);
      taskBody.innerHTML=confirmation?confirmation:`<section class="panel rt-personal-task"><div class="record-line"><h3>${action==='arrive'?'回休息室确认':action==='depart'?'上岗前确认':'我的轮岗'}</h3><a class="secondary" href="${portalPath('/rotation-board')}">当日看板</a></div><div class="rt-personal-identity"><strong>${esc(p.name)}</strong><span>${personalShift(p)}</span></div><p data-rotation-status>${status}</p>${action==='arrive'?'<p class="rt-confirm-reminder">到达休息室后再确认，餐休从确认时开始计时。</p>':action==='depart'?'<p class="rt-confirm-reminder">看清本次任务，确认后前往指定岗位执行。</p>':''}${p.postHold?`<p role="status">持续定岗 · ${hm(p.postHold.since)}起 · ${esc(p.postHold.reason)}，手动取消或在当天轮岗结束时自动解除。</p>`:''}${a?`<p>安排：${esc(a.line)}线 · ${esc(a.entryPost||'入口岗位')}，${hm(a.departAt)}出发${a.targetName?' · 替换'+esc(a.targetName):''}</p>`:''}${a?`<p class="field-hint">${a.blocked?'安排失效，待主管核对':p.assignmentLocked?('本轮任务已派发'):'预计安排 · 整轮正式派发前可能调整'}；餐休结束后才可确认，以出发前最新任务为准。</p>`:''}${action==='arrive'&&p.mealOptions?.canChoose?'<fieldset><legend>本次选择</legend><label class="checkbox-row"><input type="radio" name="formalRotationMeal" value="rest" checked>休息</label><label class="checkbox-row"><input type="radio" name="formalRotationMeal" value="meal">吃饭</label></fieldset>':''}${action==='arrive'&&p.mealOptions?.forced?'<p>已到饭点，本次按原规则安排吃饭。</p>':''}${pending?'<p role="status">上次提交结果待核对，可刷新或使用原步骤重试。</p><button type="button" class="primary" data-rotation-retry>重试本次确认</button>':action?`<button type="button" class="primary" data-rotation-task="${action}">${action==='reenter'?'进圈':action==='batch_check_in'?'已到':action==='depart'?'确认去上岗':'确认已到休息室'}</button>`:''}${receipt}${taskLine(a||p.state==='onpost'?data.line:null,p.pid)}</section>`;
      if(state.me.rotation_temporary||data.attraction_id&&data.attraction_id!==state.me.attraction_id)host.querySelector('a[href]')?.remove();
      const otherNotices=state.me.rotation_temporary&&data.notices?.filter(n=>
        n.status==='open'&&n.kind!=='batch_check_in'&&!(p.awayNotice&&['reenter','away'].includes(n.kind)));
      if(otherNotices?.length)host.querySelector('.rt-personal-task').insertAdjacentHTML('beforeend',`<div role="status">${otherNotices.map(n=>`<p><strong>${esc(n.title)}</strong><br>${esc(n.body)}</p>`).join('')}</div>`);
      if(previousMeal==='meal'&&action==='arrive'&&p.mealOptions?.canChoose){const option=host.querySelector('[name=formalRotationMeal][value=meal]');if(option)option.checked=true;}
      host.querySelector('[data-rotation-task]')?.addEventListener('click',()=>submit(action,false,next));
      const panel=host.querySelector('.rt-personal-task');

      if(p.opDuty)panel.querySelector('.rt-personal-identity strong')?.append(' · '+p.opDuty);
      if(p.note&&p.note!==p.away?.reason)panel.querySelector('.rt-personal-identity')?.insertAdjacentHTML('afterend',`<p class="field-hint">班次备注 · ${esc(p.note)}</p>`);
      if(p.canCorrectCheckIn&&!pending){
        panel.querySelector('.rt-personal-identity')?.insertAdjacentHTML('beforeend','<button type="button" class="rt-badge rt-missed-attendance" data-rotation-correct-check-in title="补记已到">未答到</button>');
        panel.querySelector('[data-rotation-correct-check-in]')?.addEventListener('click',()=>submit('correct_check_in'));
      }
      if(p.morningRest){
        const batchAt=Number.isFinite(p.morningRestBatchAt)?hm(p.morningRestBatchAt):'休息结束前';
        const instruction=autoMorning?`系统将在 ${batchAt} 安排岗位`:'休息结束后请本人确认上岗';
        panel.insertAdjacentHTML('afterbegin',`<p><strong>07:30 上岗</strong> · ${instruction}</p>`);
        const restStatus=autoMorning&&panel.querySelector('[data-rotation-status]');
        if(restStatus&&Number.isFinite(p.readyAt)){
          const until=Math.max(...[p.readyAt,p.task?.allowedAt,p.assign?.notBefore].filter(Number.isFinite));
          restStatus.classList.add('rt-morning-rest');
          restStatus.innerHTML=`<span>休息至 ${hm(until)}</span>
            <strong class="rt-depart-remaining" data-morning-rest-until="${until}">${morningRestCountdown(until,localMinute(data.clock))}</strong>`;
        }
      }
      if(p.mealEligible&&!p.ate)panel.querySelector('.rt-personal-identity')?.insertAdjacentHTML('beforeend','<span class="rt-badge meal">未休饭</span>');
      if(action==='arrive'&&p.mealOptions?.reserveText)panel.querySelector('.rt-personal-identity')?.insertAdjacentHTML('afterend',`<p class="field-hint">${esc(p.mealOptions.reserveText)}。基础用餐条件及强制饭点沿用现有规则。</p>`);
      if(p.state==='onpost'&&p.preparing==='推下班')panel.querySelector('.rt-personal-identity')?.insertAdjacentHTML('beforeend','<span class="rt-badge prep">准备下班</span>');
      if(!confirmation)panel.insertAdjacentHTML('beforeend',personalTiming(p,data.clock.minute));
      if(p.departureBlocked)panel.insertAdjacentHTML('beforeend',`<p role="alert">${esc(p.departureBlocked)}</p>`);
      if(!boarding&&a&&p.departureRoutes?.length&&p.task){
        const comparison=globalThis.RotationTaskPresentation.render(p.task);
        panel.querySelector('[data-rotation-task],button.primary,.rt-line')?.insertAdjacentHTML('beforebegin',comparison);
      }
      if(batch&&!batch.line&&p.batchPresentation.notice&&data.clock.minute<p.batchPresentation.expiresAt){
        panel.querySelector('[data-rotation-status]')?.remove();
        panel.querySelector('.rt-personal-identity')?.insertAdjacentHTML('afterend',`<section class="rt-batch-summary" role="status"><strong>批量上岗结果</strong><p>本批岗位已排满 · 休息至 ${taskTime(batch.restUntil)}</p></section>`);
      }
      if(p.state==='onpost'&&data.line){
        panel.querySelector('.rt-line')?.remove();
        panel.insertAdjacentHTML('beforeend',livePosts(data.line,p.pid,lineupOpen));
        const lineup=panel.querySelector('[data-live-posts]');
        const summary=lineup?.querySelector('summary');
        if(lineupFocused)summary?.focus({preventScroll:true});
        summary?.addEventListener('click',()=>{
          const maxAge=rotationUpdatesConnected()?PERSONAL_REFRESH_MS:PERSONAL_POLL_MS;
          if(!lineup.open&&!reading&&performance.now()-lastReadAt>=maxAge)void load(false,false,true);
        });
      }
      if(p.awaitingShiftEntry){
        panel.insertAdjacentHTML('afterbegin',p.canDepart?'<p>准备上班 · 已到班</p>':'<p>准备上班 · 已到班，等待安排</p>');
      }else if(p.upcomingShift){
        const preview=p.batchPreview?null:p.previewAssign;
        const upcoming=p.batchCheckedIn?'已到确认成功 · 等待排岗':`准备上班 · 距到班 ${Math.max(0,Math.ceil(p.start-data.clock.minute))} 分钟`;
        panel.insertAdjacentHTML('afterbegin',`<p>${upcoming}${preview?` · 预计 ${esc(preview.line)}线${preview.entryPost?` · ${esc(preview.entryPost)}`:''}`:''}</p>`);
      }
      if(p.batchPreview)panel.querySelector('.rt-personal-identity')?.insertAdjacentHTML('afterend',
        `<p>${globalThis.RotationTaskPresentation.batchDestination(p.batchPreview,hm)}</p>`);
      host.querySelector('[data-rotation-retry]')?.addEventListener('click',()=>{if(pending)void submit(pending.body.action,true);});
    }catch(error){
      if(epoch!==actionEpoch||!current())return;
      lastReadAt=-Infinity;
      if(livePostsOnly&&error.status!==401&&error.status!==403&&!host.dataset.scopeLoading){
        const hint=taskBody.querySelector('[data-live-posts-error]');
        if(hint)hint.hidden=false;
        return;
      }
      if(error.status===401||error.status===403||host.dataset.scopeLoading)editor.replaceChildren();
      host.querySelector('.rt-personal-scope')?.remove();renderedScope='';
      taskBody.innerHTML=`<section class="panel"><p role="alert">轮岗待办暂未同步：${esc(error.message)}</p><button type="button" class="secondary" data-rotation-refresh>重新同步</button></section>`;taskBody.querySelector('[data-rotation-refresh]')?.addEventListener('click',()=>load(true));
    }
  }
  async function submit(action,retry=false,displayed=data){
    if(!current()||busy||host.dataset.scopeLoading||data?.readOnly||!data?.person)return;
    if(!retry&&action==='depart'&&departureControl(data.person,data.person.task,localMinute(data.clock)).disabled){
      toast('当前不可上岗，请查看最新安排',true);
      return;
    }
    if(!retry&&action==='depart'&&(displayed.attraction_id!==data.attraction_id||displayed.clock.date!==data.clock.date||
        displayed.person.pid!==data.person.pid||displayed.person.confirmationTokens?.depart!==data.person.confirmationTokens?.depart)){
      toast('上岗任务已更新，请查看最新安排');return;
    }
    const exceptionReason=host.querySelector('[name=rotationExceptionReason]')?.value.trim();
    if(action==='resolve_exception'&&!retry&&!exceptionReason){toast('请填写异常原因',true);return;}
    busy=true;
    // A pre-click poll may still be in flight. Its response cannot
    // overwrite the confirmation or delay the post-commit read.
    ++actionEpoch;
    reading=null;
    queuedScope=queuedRefresh=false;
    updateReminder();
    const p=data.person,meal=host.querySelector('[name=formalRotationMeal]:checked')?.value||'rest';
    const body=retry?{...pending.body}:{action,pid:p.pid,confirmation_token:p.confirmationTokens?.[action],meal_choice:meal,...(data.attraction_id?{attraction_id:data.attraction_id}:{})};
    if(action==='depart'){
      delete body.use_current_route;
      body.accept_latest_route=true;
    }
    if(!retry&&action==='resolve_exception')body.reason=exceptionReason;
    if(!retry&&action==='depart'){
      const task=displayed.person.task;
      body.expected_line=task?.line||displayed.person.assign?.line;
      body.expected_push7=task?.push7Route??null;
      body.expected_opening=task?.openingRoute??null;
      body.expected_kind=task?.kind;
      body.expected_route=task?.routeSignature??null;
    }
    if(retry&&action==='depart')body.expected_route??=null;
    const date=retry?pending.date:data.clock.date;
    const departButton=action==='depart'?host.querySelector(retry?'[data-rotation-retry]':'[data-rotation-task=depart]'):null;
    const departLabel=departButton?.textContent;
    async function refreshConfirmation(){
      const latest=await api('/api/rotation-board/me'+(body.attraction_id?'?attraction_id='+body.attraction_id:''));
      const next=latest.person;
      if(!current()||latest.clock.date!==date||(body.attraction_id&&latest.attraction_id!==body.attraction_id)
          ||next?.pid!==body.pid||next.confirmationTokens?.[action]!==body.confirmation_token)return null;
      return latest;
    }
    const watchConfirmation=(update=()=>{})=>({onOpen:(container,close)=>{
      let open=true, checking=false;
      const timer=setInterval(async()=>{
        if(!current()){clearInterval(timer);return;}
        if(checking||document.hidden)return;
        checking=true;
        try{
          const latest=await refreshConfirmation();
          if(open&&current()){
            if(latest&&!personalTaskPaused(latest.person))update(container,latest,close);
            else{toast('轮岗安排已更新，请查看当前状态');close();}
          }
        }catch{}finally{checking=false;}
      },5000);
      return ()=>{open=false;clearInterval(timer);};
    }});
    try{
      if(action==='correct_check_in'&&!retry
          &&!await confirmModal('补记已到','<p>确认本人已到？</p>','确认已到'))return;
      if(action==='reenter'&&!retry){
        const options=p.mealOptions||{},choices=[];
        if(!options.forced)choices.push({id:'rest',label:'休息'});
        if(options.canChoose||options.forced)choices.push({id:'meal',label:'吃饭'});
        const choice=await selectModal('进圈后做什么？','确认后开始餐休计时。',choices,'确认进圈',{defaultValue:choices[0].id});
        if(!choice||!current())return;
        body.meal_choice=choice;
      }
      let arriving=p, updated=false, out;
      while(current()){
        if(action==='arrive'){
          const message=()=>{
            const outcome=arriving.arrivalOutcome==='done'?'本次确认后结束当日轮岗。':arriving.arrivalOutcome==='away'?'本次确认后按原安排转为圈外状态。':arriving.mealOptions?.forced?'本次安排吃饭。':body.meal_choice==='meal'?'本次选择吃饭。':'本次选择休息。';
            return (updated?'到达后的安排已更新，请核对后确认。':'请确认本人已到达休息室。')+outcome;
          };
          if(!await confirmScope('确认已到休息室',`<p data-arrival-message aria-live="polite">${message()}</p>`,watchConfirmation((container,{person:next},close)=>{
            if(body.meal_choice==='meal'&&!next.mealOptions?.canChoose&&!next.mealOptions?.forced){toast('餐休条件已更新，请重新选择休息或吃饭');close();return;}
            if((next.arrivalOutcome??null)===(arriving.arrivalOutcome??null)&&next.mealOptions?.forced===arriving.mealOptions?.forced)return;
            arriving=next;updated=true;
            container.querySelector('[data-arrival-message]').textContent=message();
          }))||!current())return;
          body.expected_arrival_outcome=arriving.arrivalOutcome??null;
        }
        save({date,body});
        try{
          if(departButton){departButton.disabled=true;departButton.textContent='确认中…';}
          out=await api('/api/rotation-board/me/act',json('POST',body));
          break;
        }catch(error){
          if(action!=='arrive'||error.status!==409||!current())throw error;
          save(null);
          const next=(await refreshConfirmation())?.person;
          if(!current())return;
          if(!next||(next.arrivalOutcome??null)===body.expected_arrival_outcome)throw error;
          arriving=next;
          updated=true;
        }
      }
      if(!out||!current())return;
      if(out.executed||out.duplicate)rememberPunch(date,body);
      save(null);
      updateReminder();
      if(action==='depart'){
        if(!showDepartureReceipt(out.result))toast('上岗结果待核对，请查看最新安排',true);
      }else toast(action==='correct_check_in'?'已补记已到':action==='batch_check_in'?'已签到':out.duplicate?'本次已确认，无需重复操作':'轮岗已确认，正在同步看板');
    }catch(error){if(error.status&&error.status<500)save(null);toast(error.message||'提交结果待核对，请勿重复确认',true);}
    finally{
      busy=false;
      if(departButton?.isConnected){
        if(departButton.hasAttribute('data-depart-phase'))syncDepartureButton(departButton,data.person,data.person.task,localMinute(data.clock));
        else{departButton.disabled=false;departButton.textContent=departLabel;}
      }
      if(current())await load(false,true);
    }
  }
  const timer=setInterval(()=>{
    const p=data?.person;
    // The clock can change the available meal choices without a roster write.
    const choosingMeal=!data?.clock?.paused&&(p?.canArrive||p?.confirmationTokens?.reenter);
    if(!reading&&!document.hidden&&(!rotationUpdatesConnected()||choosingMeal||performance.now()-lastReadAt>=PERSONAL_REFRESH_MS))void load();
  },PERSONAL_POLL_MS);
  const unsubscribe=subscribeRotationUpdates(reason=>{
    if(reason!=='poll'&&current())void load(false,true);
  });
  const countdown=setInterval(()=>{
    if(!current()||document.hidden)return;
    updateReminder();updateTimeDisplays();
  },1000);
  const notice=window.BroadcastChannel?new BroadcastChannel('rotation-session-change'):null;
  if(notice)notice.onmessage=sessionCurrent;
  window.addEventListener('pageshow',sessionCurrent);
  window.addEventListener('focus',sessionCurrent);
  registerPageCleanup(()=>{closed=true;delete host.dataset.rotationLive;unsubscribe();clearInterval(timer);clearInterval(countdown);reminder.remove();
    notice?.close();window.removeEventListener('pageshow',sessionCurrent);window.removeEventListener('focus',sessionCurrent);});
  void load();
  return ()=>load();
}

export { renderRotationTest, mountRotationTasks };
