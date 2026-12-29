// Shared by the employee action center, rotation board and rest-room screen.
(() => {
  const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const legend='<p class="rt-task-legend"><span class="rt-tone-new">蓝色 · 新上岗</span><span class="rt-tone-continue">浅紫 · 继续在岗</span><span class="rt-tone-rest">浅绿 · 去休息</span><span class="rt-tone-special">橙色 · 特殊任务</span></p>';
  function movements(task){
    const before=task.beforePosts||[],after=task.afterPosts||[];
    const rows=[];
    for(const post of after){
      if(!post.occ)continue;
      const original=before.find(p=>p.occ===post.occ);
      rows.push({pid:post.occ,name:post.occName,from:original?.name||'待上岗',to:post.name,
        key:post.key,original,newWorker:!original,seven:post.seven,missed:post.missedCheckIn,
        fixed:post.mode101?.phase==='fixed'?(original?'101 跳过':'101 接替'):post.hold?'定岗':'',outcome:'post'});
    }
    for(const post of before){
      if(!post.occ||after.some(p=>p.occ===post.occ))continue;
      const departure=task.departures?.find(p=>p.pid===post.occ);
      const step=task.handoffChain?.find(s=>s.postKey===post.key);
      const route=task.routes?.find(r=>r.pid===post.occ);
      const to=departure?.outcome||step?.outcome||((task.shiftEndPosts||[]).includes(post.key)?'done':null);
      // Older executed receipts omitted routes. Their explicit shift-end list
      // and known task kind still establish the single outgoing person's destination.
      const legacy=task.status==='executed'&&Array.isArray(task.shiftEndPosts)
        ?({push:'rest',push7:'rest',off:'rest',sick:'sick',out:'away'})[task.kind]:null;
      const outcome=to==='pending'?'rest':to||(/病假/.test(route?.to)?'sick':/出圈/.test(route?.to)?'away':/下班/.test(route?.to)?'done':/休息/.test(route?.to)?'rest':legacy||'unknown');
      rows.push({pid:post.occ,name:post.occName,from:post.name,to:({rest:'休息室',done:'下班',sick:'病假',away:'出圈'})[outcome]||'下岗，确认去向',
        original:post,outcome,seven:post.seven,missed:post.missedCheckIn,kind:step?.kind||(task.kind==='push7'&&post.seven?'push7':null)});
    }
    return rows;
  }
  function specials(task,rows,{compact=false}={}){
    const notices=rows.filter(r=>(compact?['sick','away','unknown']:['done','sick','away','unknown']).includes(r.outcome)||r.kind==='push7').map(r=>`${r.name} · ${r.to}${r.kind==='push7'?'（接替7点班）':''}`);
    const openings=task.openingPosts||(task.opening?[task.opening]:[]);
    if(!compact)for(const post of openings)notices.push(`加岗 · ${post.name}`);
    for(const post of task.beforePosts||[]){
      const after=(task.afterPosts||[]).find(p=>p.key===post.key);
      if(!after||post.open&&after.open===false)notices.push(`撤岗 · ${post.name}`);
    }
    if(task.kind==='push7'&&!rows.some(r=>r.kind==='push7'))notices.push('接替7点班 · 按指定岗位执行');
    const relieved=outcome=>(task.beforePosts||[]).some(p=>p.mode101&&rows.some(r=>r.pid===p.occ&&r.outcome===outcome));
    if(relieved('away')&&(task.beforePosts||[]).some(p=>p.mode101?.phase==='fixed'))notices.push('101 模式 · 直接接替，原人员出圈');
    else if(relieved('done'))notices.push('103 恢复 · 直接接替，原人员下班');
    else if(task.kind==='mode101_exit'||(task.beforePosts||[]).some(p=>p.mode101?.phase==='return'&&p.mode101.target===null&&rows.some(r=>r.pid===p.occ&&r.outcome!=='post')))notices.push('101 待下线 · 优先接替，表头不变');
    else if((task.beforePosts||[]).some(p=>p.mode101?.phase==='fixed'))notices.push('101 模式 · 置灰岗位按指定路线跳过');
    else if((task.beforePosts||[]).some(p=>p.mode101))notices.push('101 待恢复 · 按指定路线接替');
    // Preserve any special instructions not covered by a known movement type.
    if(!notices.length&&!compact)for(const part of task.instructionParts||[])if(part.emphasis)notices.push(part.text);
    return notices.length?`<aside class="rt-task-special" role="note"><strong>特别注意</strong>${[...new Set(notices)].map(text=>`<div>${esc(text)}</div>`).join('')}</aside>`:'';
  }
  function render(task,{batch=false,group='',entryTime=()=>''}={}){
    if(!Array.isArray(task?.beforePosts)||!Array.isArray(task.afterPosts))return '';
    const rows=movements(task),beforeByKey=new Map(task.beforePosts.map(p=>[p.key,p]));
    const badge=post=>(post?.seven?'<small class="rt-badge p7">7点</small>':'')+(post?.missedCheckIn?'<small class="rt-badge rt-missed-attendance">未答到</small>':'');
    const tone=row=>row.outcome==='rest'?'rt-tone-rest':row.outcome!=='post'?'rt-tone-special':row.newWorker?'rt-tone-new':batch?'rt-tone-continue':'';
    const moving=list=>`<div class="rt-movement-list">${list.map(row=>`<div class="rt-movement-row ${tone(row)}" data-movement-pid="${esc(row.pid)}"><div><strong>${esc(row.name)}</strong>${badge(row)}${row.fixed?`<small class="rt-badge post-hold">${esc(row.fixed)}</small>`:''}</div><span class="rt-movement-from">${esc(row.from)}</span><span aria-hidden="true">→</span><b>${esc(row.to)}</b></div>`).join('')}</div>`;
    const table=(posts,after)=>`<div class="rt-task-line"><header class="g-${esc(group)}">${esc(task.line)}</header>${posts.map(post=>{
      const row=rows.find(r=>r.pid===post.occ),original=beforeByKey.get(post.key),changed=after&&post.occ!==original?.occ;
      const departure=!after&&rows.find(r=>r.pid===post.occ&&r.outcome!=='post');
      const opening=(task.openingPosts||(task.opening?[task.opening]:[])).some(p=>p.key===post.key);
      const style=after&&row?tone(row):departure?tone(departure):'';
      return `<div class="rt-task-slot ${style}${changed?' changed':''}${after&&row?.newWorker?' new-worker':''}${opening?' opening-row':''}"><span>${esc(post.name)}${opening?`<small>${after?'加岗':'待加岗'}</small>`:''}</span><div class="rt-task-person"><strong>${esc(post.occName||(post.open===false?'未开岗':'空岗'))}</strong>${entryTime(post)}${badge(post)}</div></div>`;
    }).join('')}</div>`;
    return `<section class="rt-task-comparison${batch?' rt-batch-comparison':' rt-route-comparison'}"><h4>${batch?'整批排岗前后':`${esc(task.line)}线 · 顺推路线`}</h4>${specials(task,rows)}${batch?`${legend}<div class="rt-task-columns"><div><p>执行前 · 原站位</p>${table(task.beforePosts,false)}</div><div><p>执行后 · 最终站位</p>${table(task.afterPosts,true)}</div></div>${rows.some(r=>r.outcome!=='post')?'<h4>下岗去向</h4>'+moving(rows.filter(r=>r.outcome!=='post')):''}`:`<p class="rt-task-route-hint">按顺序接替 · 去休息的人员回休息室确认</p>${moving(rows)}`}</section>`;
  }
  function departureReceipt(receipt){
    const task=receipt?.task;
    if(receipt?.action!=='depart'||receipt.status!=='executed'||!task)return '';
    const adjustment=receipt.route_adjustment;
    let notice='';
    if(adjustment){
      const previous=adjustment.previous_line;
      const message=previous&&previous!==receipt.line?`预计 ${previous}，已调整至 ${receipt.line}。`:'接替路线已更新。';
      notice=`<p class="rt-route-change" role="status">${esc(message)}</p>`;
    }
    const exits=new Map((task.departures||[]).map(step=>[step.pid,step.outcome]));
    const destinations={done:'下班',sick:'病假',away:'出圈',rest:'回休息室确认休息／吃饭',pending:'回休息室确认休息／吃饭'};
    const order=(task.routes||[]).map(step=>`<li>${esc(step.name)} · ${esc(step.from)} → ${esc(destinations[exits.get(step.pid)]||step.to)}</li>`).join('');
    return `<section data-departure-receipt>${notice}<p><strong>${esc(receipt.line)}线 · ${esc(receipt.post||task.entryPost)}</strong></p>${order?`${specials(task,movements(task))}<h4>接替顺序</h4><ol>${order}</ol>`:render(task)}</section>`;
  }
  function boardingTask(task,{pid,line=task.line,post=task.entryPost,when='',label='本次上岗任务',adjustment,control='',batch=false,receipt=false}={}){
    const projected=movements(task);
    const exits=new Map((task.departures||[]).map(step=>[step.pid,step.outcome]));
    const destinations={done:'下班',sick:'病假',away:'出圈',rest:'回休息室确认休息／吃饭',pending:'回休息室确认休息／吃饭'};
    const rows=task.routes?.length?task.routes.map(step=>({
      ...step,to:destinations[exits.get(step.pid)]||step.to,
      outcome:exits.get(step.pid)||(step.to==='下班'?'done':null),
    })):projected.filter(row=>row.pid===pid||row.from!==row.to);
    const own=rows.find(row=>row.pid===pid);
    const originalOrder=new Map((batch?task.beforePosts||[]:[]).map((position,index)=>[position.occ,index]));
    // Incoming workers follow final post order. The handoffs and departures
    // below them follow the original posts, including workers leaving the line.
    const route=batch?rows.sort((a,b)=>(originalOrder.get(a.pid)??-1)-(originalOrder.get(b.pid)??-1)):
      own?[own,...rows.filter(row=>row!==own)]:rows;
    const endings=route.filter(row=>row.outcome==='done').map(row=>row.name);
    const openings=task.ownOpeningPosts?.length?task.ownOpeningPosts:task.openingPosts||(task.opening?[task.opening]:[]);
    const pushes=batch?(task.linePushes??(task.handoff?.outcome==='post'?task.handoff.steps:task.pushes)):task.pushes;
    const tags=[
      ...[...new Set(endings)].map(name=>`<span class="rt-batch-shift-end">推下班 · ${esc(name)}</span>`),
      ...openings.map(opening=>`<span class="rt-task-opening">加岗 · ${esc(opening.name)}</span>`),
    ];
    const previous=adjustment?.previous_line;
    const notice=adjustment?`<p class="rt-route-change" role="status">${previous&&previous!==line?`线路已调整 · 确认前 ${esc(previous)} → 实际 ${esc(line)}`:'接替路线已更新'}</p>`:'';
    const steps=route.map(row=>{
      const isOwn=row.pid===pid;
      const incoming=batch&&(row.newWorker||row.from==='待上岗');
      const tone=isOwn?' rt-boarding-own':incoming?' rt-boarding-new':'';
      const from=incoming||isOwn&&['待上岗','休息室'].includes(row.from)?'出发':row.from;
      return `<li class="rt-movement-row${tone}${row.outcome==='done'?' rt-boarding-exit':''}" data-movement-pid="${esc(row.pid)}"><strong>${isOwn?'本人':esc(row.name)}</strong><span class="rt-movement-from">${esc(from)}</span><span aria-hidden="true">→</span><b>${esc(row.to)}</b></li>`;
    }).join('');
    const instruction=task.instructionParts?.length?task.instructionParts.map(part=>part.emphasis?`<strong>${esc(part.text)}</strong>`:esc(part.text)).join(''):esc(task.instruction);
    return `<section class="rt-boarding-task"${receipt?' data-departure-receipt':''}><div class="rt-boarding-meta"><h3>${esc(label)}</h3>${when?`<span>${esc(when)}</span>`:''}</div>
      <p class="rt-boarding-destination"><strong>${esc(line)} 线 · ${esc(post)}</strong>${pushes?`<span> · ${esc(pushes)}推</span>`:''}</p>
      ${tags.length?`<div class="rt-boarding-tags">${tags.join('')}</div>`:''}${notice}${control}
      ${steps?`<section class="rt-boarding-route"><h4>${label.startsWith('待出发')?'预计接替路线':'本次接替路线'}</h4><ol class="rt-movement-list">${steps}</ol></section>`:instruction?`<p>${instruction}</p>`:''}
      ${specials(task,projected,{compact:!!steps})}</section>`;
  }
  // Keep the native editor outside the frequently replaced task markup. Reusing
  // the node also preserves the caret, IME composition and a pending pointer click.
  let exceptionDraft=null;
  function syncExceptionEditor(container, data, {account, workbench=false, blocked=false, paused=false}) {
    const p=data.person;
    const token=p?.confirmationTokens?.resolve_exception;
    const key=p?.canReportException&&token&&!data.readOnly&&!paused
      ?JSON.stringify([account,data.attraction_id,data.clock.date,p.pid,p.exceptionId||token]):null;
    container.hidden=!key;
    if(exceptionDraft?.key!==key)exceptionDraft=null;
    if(!key){
      if(container.firstChild)container.replaceChildren();
      return;
    }
    let form=container.firstElementChild;
    if(form?.dataset.incident!==key){
      form=document.createElement('form');
      form.className='panel rt-exception-editor';
      form.dataset.incident=key;
      form.innerHTML='<label>个人原因<textarea required maxlength="500"></textarea></label><button type="submit" class="primary"></button><p class="field-hint">结束异常后查看新任务，再确认上岗。</p>';
      const field=form.querySelector('textarea'),button=form.querySelector('button');
      field.name=workbench?'rotationExceptionReason':'reason';
      (workbench?button:form).setAttribute('data-exception-report','');
      field.value=exceptionDraft?.value||'';
      field.oninput=()=>{exceptionDraft={key,value:field.value};};
      container.replaceChildren(form);
    }
    const button=form.querySelector('button');
    form.dataset.confirmationToken=token;
    const label=p.canResolveException?'结束异常并重新排岗':'提交异常原因';
    if(button.textContent!==label)button.textContent=label;
    button.disabled=blocked;
  }
  function awayTime(p,now,formatTime){
    const until=p.away?.until;
    if(p.state!=='away'||!Number.isFinite(until))return '';
    if(now<=until)return '约定回圈 '+formatTime(until);
    const minutes=Math.floor(now-until);
    return minutes?'回圈时间已超 '+minutes+' 分钟':'回圈时间已超不足 1 分钟';
  }
  function batchDestination(preview,formatTime){
    if(!preview)return '';
    const destination=preview.line
      ?`${esc(preview.line)}线 · ${esc(preview.entryPost)}`
      :`休息至 ${esc(formatTime(preview.restUntil))}`;
    return `<span class="rt-go" data-batch-preview>预计 ${destination}</span>`;
  }
  function sessionMarker(){
    return /(?:^|;\s*)rc_rotation_session_change=([^;]*)/.exec(document.cookie)?.[1]||'';
  }
  function boardingCountdown(seconds,boarding){
    if(seconds===null)return '';
    return boarding?`${seconds}s`:`${Math.floor(seconds/60)}分${String(seconds%60).padStart(2,'0')}s`;
  }
  globalThis.RotationTaskPresentation={render,departureReceipt,boardingTask,batchDestination,movements,legend,syncExceptionEditor,awayTime,sessionMarker,boardingCountdown};
})();
