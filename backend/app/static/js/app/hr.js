import {renderScoreSettings} from './score-settings.js';
// Groups, cross-circle transfers, month close, score rules and audit logs.
import { api, json } from './api.js';
import { beginViewRequest, render } from './context.js';
import { confirmModal, formModal, promptModal, showSaveWarnings } from './dialogs.js';
import { bindEmployeeSearches, circleTransferEmployeePicker, requireEmployeeSelection } from './employee-picker.js';
import { esc, fmt, monthNow, shiftMonth, today } from './format.js';
import { hrGroupShortName, hrTag } from './hr-employees.js';
import { gotoTab, menuItems, renderTabs } from './navigation.js';
import { opt, workItemDetailsHtml } from './records.js';
import { app, state } from './state.js';
import { toast } from './toast.js';

async function renderCircleTransfers(){
  const request=beginViewRequest();
  const [data,groupOptions]=await Promise.all([api('/api/hr/circle-transfers'),api('/api/hr/group-options')]);
  if(!request.isCurrent())return;
  const canActFor=(attractionId)=>state.me.role_code!=='HR_CIRCLE'||Number(state.me.attraction_id)===Number(attractionId);
  const transferRows=data.items.map(row=>{const incoming=row.status==='pending'&&canActFor(row.target_attraction_id),outgoing=row.status==='pending'&&canActFor(row.source_attraction_id),groups=groupOptions.filter(item=>Number(item.attraction_id)===Number(row.target_attraction_id));return `<article class="group-card"><div class="record-line"><strong>${esc(row.employee_name)} · ${esc(row.employee_no)}</strong><span class="badge ${row.status==='completed'?'ok':row.status==='pending'?'warn':'danger'}">${esc(row.status_name)}</span></div><p>${esc(row.source_attraction_name)} → ${esc(row.target_attraction_name)} · 原小组：${esc(row.source_group_name)}</p><p>原因：${esc(row.reason)} · 发起人：${esc(row.requested_by_name)} · ${esc(row.requested_at)}</p>${row.status==='completed'?`<p>已分配：${esc(row.target_group_name)}${row.target_leader_name?`（复核人 ${esc(row.target_leader_name)}）`:''}；迁移当月认可 ${row.migrated_record_counts.recognitions||0} 条、扣分 ${row.migrated_record_counts.deductions||0} 条、病假 ${row.migrated_record_counts.sick_leaves||0} 条。</p>`:''}${incoming?`<form data-circle-transfer-review="${row.id}" class="grid two"><label>目标小组<select name="target_group_id"><option value="">请选择</option>${groups.map(item=>`<option value="${item.id}">${esc(item.name)}（${esc(item.leader_label||'无负责人')}）</option>`).join('')}</select><span class="field-hint">没有合适的小组时，请先到小组管理新建。选择无负责人的小组时，该员工的签卡暂时无人复核。</span></label><label>审批说明<input name="review_note" placeholder="接受可选，拒绝必填"></label><div class="actions"><button type="button" class="secondary" data-transfer-reject>拒绝</button><button type="submit" class="primary">接受并立即生效</button></div></form>`:''}${outgoing?`<div class="actions"><button type="button" class="secondary" data-transfer-cancel="${row.id}">撤回申请</button></div>`:''}${row.review_note?`<p>审批说明：${esc(row.review_note)}</p>`:''}</article>`}).join('');
  app.innerHTML=`<div class="section-gap"><section class="panel"><h2>发起跨景点圈调动</h2><p>原景点圈HR发起，目标景点圈HR确认并选择目标小组；确认后员工、当月数据和待办事项立即同步迁移。</p><form id="circleTransferCreate" class="circle-transfer-form">${circleTransferEmployeePicker()}<div class="circle-transfer-details"><label>目标景点圈<select name="target_attraction_id" required><option value="">请选择</option>${opt(data.target_circles)}</select></label><label>调动原因<input name="reason" required maxlength="200"></label><div class="circle-transfer-submit"><button class="primary">提交目标HR确认</button></div></div></form></section><section class="panel"><h2>调动记录</h2>${transferRows||'<div class="empty">暂无跨景点圈调动记录</div>'}</section></div>`;
  bindEmployeeSearches(app);document.getElementById('circleTransferCreate').onsubmit=async event=>{event.preventDefault();if(!requireEmployeeSelection(event.target))return;try{await api('/api/hr/circle-transfers',json('POST',Object.fromEntries(new FormData(event.target))));toast('调动申请已提交目标HR');request.refresh(renderCircleTransfers)}catch(error){toast(error.message,true)}};
  app.querySelectorAll('[data-circle-transfer-review]').forEach(form=>{form.onsubmit=async event=>{event.preventDefault();const groupId=form.elements.target_group_id.value;if(!groupId){toast('请选择目标小组',true);return}const confirmed=await confirmModal('确认立即转圈',`<p>确认后员工归属、小组关系、当月数据和待办将立即迁移。</p>`,'接受并生效');if(!confirmed)return;try{const result=await api('/api/hr/circle-transfers/'+form.dataset.circleTransferReview+'/review',json('POST',{action:'accept',target_group_id:groupId,review_note:form.elements.review_note.value}));toast('跨圈调动已立即生效');if(request.isCurrent())showSaveWarnings(result);request.refresh(renderCircleTransfers)}catch(error){toast(error.message,true)}};form.querySelector('[data-transfer-reject]').onclick=async()=>{const note=form.elements.review_note.value.trim();if(!note){toast('拒绝原因必填',true);form.elements.review_note.focus();return}try{await api('/api/hr/circle-transfers/'+form.dataset.circleTransferReview+'/review',json('POST',{action:'reject',review_note:note}));toast('已拒绝调动申请');request.refresh(renderCircleTransfers)}catch(error){toast(error.message,true)}}});
  app.querySelectorAll('[data-transfer-cancel]').forEach(button=>button.onclick=async()=>{if(!await confirmModal('撤回调动申请','<p>确认撤回这条跨圈调动申请？</p>','确认撤回'))return;try{await api('/api/hr/circle-transfers/'+button.dataset.transferCancel+'/cancel',{method:'POST'});toast('申请已撤回');request.refresh(renderCircleTransfers)}catch(error){toast(error.message,true)}});
}

function previousScoreMonth(){return shiftMonth(monthNow(),-1);}

const monthCloseRecordTypes={
  recognition_review:'签卡复核',
  deduction_material:'声明材料',
};

function monthCloseChecklistRow(row,allowedTabs){
  const blocked=Number(row.count)>0;
  let action='已完成';
  if(blocked){
    if(row.target&&allowedTabs.has(row.target)){
      action=`<button type="button" class="secondary" data-month-target="${esc(row.target)}">去处理</button>`;
    }else if(row.record && Object.hasOwn(monthCloseRecordTypes,row.code)){
      action=`<small>${esc(row.record.employee_name)} · ${esc(row.record.employee_no)}</small>
        <button type="button" class="secondary" data-month-record-type="${esc(row.code)}" data-work-record="${Number(row.record.id)}" aria-label="查看${esc(row.record.employee_name)}的${esc(monthCloseRecordTypes[row.code])}记录">查看记录</button>`;
    }else{
      action=`<small>${esc(row.responsible||'请联系对应业务负责人处理')}</small>
        <button type="button" class="secondary" data-month-details="${esc(row.code)}">查看明细</button>`;
    }
  }
  return `<li class="${blocked?'notice danger':'notice'}"><strong>${esc(row.name)}</strong><span>${Number(row.count)} 项</span> ${action}</li>`;
}

function monthCloseRecordHtml(type,row){
  const materialStatus={
    pending_material:'待补材料',
    material_processing:'材料生成中，仍计入待办',
    material_failed:'材料生成失败，仍计入待办',
  };
  const label=type==='deduction_material'?materialStatus[row.status]:'待复核';
  return `<article class="work-card">
    <div class="work-card-head"><strong>${esc(row.employee_name)} · ${esc(row.employee_no)}</strong><span class="badge warn">${esc(label||'待处理')}</span></div>
    <p>${esc(row.occurred_on)} · ${esc(row.summary)}</p>
    <p>负责人：${esc(row.responsible||'请联系业务负责人')}</p>
    <p class="field-hint">处理沿用原权限与流程。</p>
  </article>`;
}

async function renderMonthClose(){
  const request=beginViewRequest();
  const circles=(state.options.employee_circles||state.options.attractions||[]).filter(row=>row.employee_circle!==false);
  const isCircleHr=state.me.role_code==='HR_CIRCLE';
  const ownId=Number(state.me.attraction_id||0);
  const available=isCircleHr?circles.filter(row=>Number(row.id)===ownId):circles;
  if(!available.length){app.innerHTML='<section class="panel"><h2>月结</h2><p class="error">当前账号没有可月结的景点圈。</p></section>';return;}
  app.innerHTML=`<div class="section-gap"><section class="panel"><h2>月结</h2><p>可关闭上月及更早月份，支持历史补结；当月和未来月份不能月结。关闭前须完成所选范围内所有待办与待跟进事项；最高管理员关闭全部景点圈时，待办检查覆盖所有圈。如确需更正，可填写原因后临时开放，所有操作均会写入审计。</p><form id="monthCloseForm" class="hr-filter"><label>结算月份<input name="month" type="month" value="${previousScoreMonth()}" required></label><label>景点圈<select name="attraction_id" ${isCircleHr?'disabled':''}>${(state.me.role_code==='SYSTEM_ADMIN'||state.me.admin_circles===null)?'<option value="">全部景点圈</option>':''}${opt(available)}</select></label><div class="actions form-sticky-actions"><button type="submit" class="primary">查询月结状态</button></div></form></section><section class="panel" id="monthCloseResult"><div class="empty">请选择月份并查询状态</div></section></div>`;
  const form=document.getElementById('monthCloseForm'),result=document.getElementById('monthCloseResult');
  const filterOwner=`${state.me.employee_no}:${state.me.role_code}`;
  const saved=state.monthCloseFilters;
  if(saved?.owner===filterOwner){
    form.elements.month.value=saved.month;
    if(!isCircleHr&&[...form.elements.attraction_id.options].some(option=>option.value===saved.circle)){
      form.elements.attraction_id.value=saved.circle;
    }
  }
  let sequence=0,submitting=false;
  const invalidate=()=>{++sequence;result.innerHTML='<div class="empty">筛选条件已变化，请重新查询月结状态</div>';};
  form.addEventListener('input',invalidate);
  form.addEventListener('change',invalidate);

  const show=async({returning=false}={})=>{
    if(!request.isCurrent())return;
    const requestId=++sequence;
    const current=()=>request.isCurrent()&&requestId===sequence;
    result.innerHTML='<div class="empty">正在查询月结状态…</div>';
    const month=form.elements.month.value;
    const circle=isCircleHr?String(ownId):form.elements.attraction_id.value;
    const attractionId=circle===''?null:Number(circle);
    if(!/^\d{4}-\d{2}$/.test(month)){
      result.innerHTML='<div class="empty">请选择结算月份并重新查询</div>';
      toast('请选择结算月份',true);
      return;
    }
    const scopeParams=new URLSearchParams();
    if(attractionId!==null)scopeParams.set('attraction_id',String(attractionId));
    const monthPath=`/api/month-closes/${month}`;
    const monthHeading=data=>`${esc(data.attraction_name)} · ${esc(data.month)} 月结`;
    const data=await api(scopeParams.size?`${monthPath}?${scopeParams}`:monthPath,{cache:'no-store'}).catch(error=>{
      if(current()){
        result.innerHTML='<div class="error">查询失败，请重试</div>';
        toast(error.message,true);
      }
      return null;
    });
    if(!data||!current())return;
    state.monthCloseFilters={owner:filterOwner,month,circle};

    const reopenTarget=Object.hasOwn(data,'reopen_target_attraction_id')?data.reopen_target_attraction_id:attractionId;
    const reopenScope=data.effective_scope||data.attraction_name;
    const globalReopen=data.is_closed&&reopenTarget===null;
    const checklist=data.checklist||[];
    const remaining=checklist.reduce((sum,row)=>sum+Number(row.count),0);
    const allowedTabs=new Set(menuItems().map(([id])=>id));
    const checklistRows=checklist.map(row=>monthCloseChecklistRow(row,allowedTabs)).join('')||'<li>暂无待核对项目</li>';
    const reminders=(data.advisories||[]).map(row=>
      `<li class="notice"><strong>${esc(row.title)}</strong><p>${esc(row.message)}</p>${
        row.target&&allowedTabs.has(row.target)?`<button type="button" class="secondary" data-month-target="${esc(row.target)}">前往核对</button>`:''}</li>`
    ).join('');
    const status=data.is_closed?`<span class="badge danger">已月结</span> ${esc(data.closed_by_name||'')} · ${esc(data.closed_at||'')}`:'<span class="badge ok">未月结</span>';
    result.innerHTML=`<h2 tabindex="-1">${monthHeading(data)}</h2><p>${status}</p>${data.is_closed?`<p>关闭原因：${esc(data.close_reason||'未填写')}</p><p>实际生效范围：<strong>${esc(reopenScope)}</strong></p>${data.reopen_block_reason?`<p class="notice">${esc(data.reopen_block_reason)}</p>`:''}`:`<p>以下项目全部为 0 后才可关闭月结。</p>`}${!data.is_closed&&data.close_block_reason?`<p class="notice">${esc(data.close_block_reason)}</p>`:''}<h3>月结检查清单</h3><p class="field-hint" role="status">${returning?'已刷新 · ':''}剩余 ${remaining} 项</p><ul class="month-close-checklist">${checklistRows}</ul><div data-month-detail-host></div><div class="actions">${!data.is_closed&&data.can_close?'<button type="button" class="primary" data-month-close>确认关闭月结</button>':''}${data.is_closed&&data.can_reopen?`<button type="button" class="warn" data-month-reopen>${globalReopen?'临时开放全部景点圈月结':'临时开放月结'}</button>`:''}</div>`;
    if(reminders)result.querySelector('[data-month-detail-host]').insertAdjacentHTML('afterend',
      `<section data-month-advisories><h3>核对提醒</h3><p class="field-hint">以下提醒不计入剩余项，不影响月结操作。</p><ul class="month-close-checklist">${reminders}</ul></section>`);
    if(returning)result.querySelector('h2').focus();

    let detailSequence=0;
    const fetchDetails=(type,params)=>{
      const query=new URLSearchParams(scopeParams);
      for(const [key,value] of Object.entries(params))query.set(key,String(value));
      return api(`${monthPath}/blockers/${encodeURIComponent(type)}?${query}`,{cache:'no-store'});
    };
    const openRecord=async(type,recordId)=>{
      const serial=++detailSequence;
      result.innerHTML=`<h2>${monthHeading(data)}</h2><div class="actions"><button type="button" class="secondary" data-month-return>返回月结清单</button></div><h3>${esc(monthCloseRecordTypes[type])}</h3><div data-month-record-body class="section-gap" aria-live="polite"><p class="empty">正在查询记录…</p></div>`;
      const back=result.querySelector('[data-month-return]');
      back.onclick=()=>show({returning:true});
      back.focus();
      const host=result.querySelector('[data-month-record-body]');
      try{
        const detail=await fetchDetails(type,{record_id:recordId});
        if(!current()||serial!==detailSequence||!host.isConnected)return;
        const record=detail.items[0];
        host.innerHTML=record?monthCloseRecordHtml(type,record):'<p class="empty">这条记录已不在待办中，返回清单可查看最新结果。</p>';
      }catch(error){
        if(current()&&serial===detailSequence&&host.isConnected)host.innerHTML=`<p class="error">${esc(error.message)}</p>`;
      }
    };
    result.querySelectorAll('[data-month-record-type]').forEach(button=>{
      button.onclick=()=>openRecord(button.dataset.monthRecordType,button.dataset.workRecord);
    });
    result.querySelectorAll('[data-month-details]').forEach(button=>button.onclick=()=>{
      const host=result.querySelector('[data-month-detail-host]');
      const type=button.dataset.monthDetails;
      const title=button.closest('li').querySelector('strong').textContent;
      const loadDetails=async(page=1)=>{
        const serial=++detailSequence;
        try{
          const detail=await fetchDetails(type,{page});
          if(!current()||serial!==detailSequence||!host.isConnected)return;
          const viewRecords=Object.hasOwn(monthCloseRecordTypes,type);
          host.innerHTML=`<h3>${esc(title)}明细</h3>${workItemDetailsHtml(detail,{viewRecords})}`;
          host.querySelector('[data-work-prev]').onclick=()=>loadDetails(detail.page-1);
          host.querySelector('[data-work-next]').onclick=()=>loadDetails(detail.page+1);
          host.querySelectorAll('[data-work-record]').forEach(recordButton=>{
            recordButton.onclick=()=>openRecord(type,recordButton.dataset.workRecord);
          });
        }catch(error){if(current()&&serial===detailSequence)toast(error.message,true);}
      };
      void loadDetails();
    });
    result.querySelectorAll('[data-month-target]').forEach(button=>button.onclick=()=>{
      state.tab=button.dataset.monthTarget;
      renderTabs();
      render();
    });

    const reasonPrompt=async(title,action)=>{
      if(submitting||!current())return;
      submitting=true;
      try{
        const reason=await promptModal(`${title}原因`,action==='reopen'?`本次开放范围：${esc(reopenScope)}。${globalReopen?'这会解除全部景点圈的全局月结限制；仍有单圈月结的，需另行按圈开放。':''}将写入审计。`:'将写入审计。','请填写原因','确认');
        if(reason===null||!current())return;
        if(!reason.trim()){toast('原因必填',true);return;}
        try{
          await api(`${monthPath}/${action}`,json('POST',{attraction_id:action==='reopen'?reopenTarget:attractionId,reason:reason.trim()}));
          toast(action==='close'?'月结已关闭':'月结已临时开放');
          request.refresh(show);
        }catch(error){
          const items=error?.detail?.items||[];
          toast(items.length?`${error.message}：${items.map(row=>`${row.name}${row.count}项`).join('；')}`:error.message,true);
        }
      }finally{submitting=false;}
    };
    result.querySelector('[data-month-close]')?.addEventListener('click',()=>reasonPrompt('确认关闭月结','close'));
    result.querySelector('[data-month-reopen]')?.addEventListener('click',()=>reasonPrompt(globalReopen?'临时开放全部景点圈月结':'临时开放月结','reopen'));
  };
  form.onsubmit=async event=>{
    event.preventDefault();
    try{await show();}
    catch(error){if(request.isCurrent()){result.innerHTML='<div class="error">查询失败，请重试</div>';toast(error.message,true);}}
  };
  await show();
}

// 小组管理：只管组本身和负责人（主管/代理主管）；组员在员工管理中调整。
function groupLeaderOptions(people,currentId,groupId,leaderType){
  const verb=leaderType==='formal'?'带':'代理';
  const label=person=>{
    const roleLabel=[person.role_label,person.gsm_circle_name].filter(Boolean).join(' · ');
    if(leaderType==='acting'&&person.formal_group_name)return `${person.name}（已任 ${person.formal_group_name} 主管）`;
    if(person.group_id&&person.group_id!==groupId)return `${person.name}（已${verb} ${person.group_name}）`;
    if(groupId&&person.group_id===groupId)return `${person.name}（${roleLabel} · 当前）`;
    return `${person.name}（${roleLabel}${leaderType==='formal'?' · 暂未带组':''}）`;
  };
  return `<option value="">不设置</option>${people.map(person=>`<option value="${person.id}" ${person.id===currentId?'selected':''} ${((person.group_id&&person.group_id!==groupId)||(leaderType==='acting'&&person.formal_group_name))?'disabled':''}>${esc(label(person))}</option>`).join('')}`;
}

function groupLeaderFields(circle,group,reasonRequired){
  const groupId=group?group.id:null;
  const supervisors=[...circle.supervisors];
  const formal=group?.formal_leader;
  if(formal&&!supervisors.some(person=>person.id===formal.id))supervisors.push({...formal,group_id:groupId});
  return `<label>主管<select name="supervisor_id">${groupLeaderOptions(supervisors,formal?.id||null,groupId,'formal')}</select></label><p class="field-hint">只列本景点圈、本职为主管的人；已带其他组的不可选。可留空。</p><label>代理主管<select name="acting_id">${groupLeaderOptions(circle.acting_candidates,group?.acting_leader?.id||null,groupId,'acting')}</select></label><p class="field-hint">可选所有景点圈的正式 GSM，或本圈代理 TA 主管。代理人接手本组复核，原主管可查看组员记录。已带其他组的人员须先交接。</p><label>原因<input name="reason" maxlength="200" ${reasonRequired?'required':''} placeholder="${reasonRequired?'例如：奚志成接手B组':'选填'}"></label>`;
}

async function renderHrGroups(){
  const request=beginViewRequest();
  const [data,alerts]=await Promise.all([api('/api/hr/groups'),api('/api/hr/alerts')]);
  if(!request.isCurrent())return;
  const circles=data.circles||[];
  if(!circles.length){request.write('<section class="panel"><h2>小组管理</h2><div class="empty">当前账号没有可管理的景点圈</div></section>');return;}
  const circle=circles.find(row=>String(row.id)===String(state.hrGroupsCircle))||circles[0];
  state.hrGroupsCircle=circle.id;
  const groups=circle.groups,missingSupervisor=groups.filter(group=>!group.formal_leader).length,idleSupervisors=circle.supervisors.filter(person=>!person.group_id).length;
  const metrics=[['小组',groups.length,''],['未设置主管',missingSupervisor,missingSupervisor?'warn':''],['暂未带组的主管',idleSupervisors,''],['未分组员工',circle.unassigned_count,circle.unassigned_count?'warn':'']];
  const circlePicker=circles.length>1?`<label class="group-circle-picker">景点圈<select id="groupCircle">${circles.map(row=>`<option value="${row.id}" ${row.id===circle.id?'selected':''}>${esc(row.name)}</option>`).join('')}</select></label>`:`<strong class="group-circle-name">${esc(circle.name)}</strong>`;
  const managerTags=`${circle.gsm_names.length?hrTag(`<b>景点GSM</b>${esc(circle.gsm_names.join('、'))}`):hrTag('未配置GSM','warn')}${circle.ta_gsm_names.length?hrTag(`<b>代理GSM</b>${esc(circle.ta_gsm_names.join('、'))}`,'accent'):''}`;
  const rows=groups.map(group=>{
    const formal=group.formal_leader,acting=group.acting_leader;
    const formalCell=formal?`${esc(formal.name)}${String(formal.role_label||'').includes('代理')?hrTag('代理GSM','accent'):''}`:hrTag('未设置主管','warn');
    return `<div class="group-row" data-group-row="${group.id}"><button type="button" class="group-name link-button" data-group-toggle="${group.id}" aria-expanded="false" title="${esc(group.name)}">${esc(hrGroupShortName(group,circle.name))}</button>${!formal&&!acting&&group.member_count?hrTag('无负责人','warn'):''}<div data-label="主管">${formalCell}</div><div data-label="代理主管">${acting?hrTag(esc(acting.name),'accent'):'<span class="muted-text">无</span>'}</div><div data-label="人数">${group.member_count}</div><div class="actions compact-actions"><button type="button" class="secondary" data-set-leaders="${group.id}">设置负责人</button><button type="button" class="secondary" data-rename-group="${group.id}">改名</button>${group.member_count===0?`<button type="button" class="danger" data-close-group="${group.id}">关闭</button>`:''}</div><div class="group-members" data-group-members="${group.id}" hidden>${group.members.map(member=>`<span>${esc(member.name)}<small>${esc(member.role_label)}</small></span>`).join('')||'<span class="muted-text">暂无组员</span>'}<p class="field-hint">组员只能查看；调整组员请到员工管理。</p></div></div>`;
  }).join('');
  if(!request.write(`<div class="section-gap"><section class="panel"><h2>组织提醒</h2>${alerts.filter(alert=>alert.status==='open').map(alert=>`<div class="notice">${esc(alert.message)} ${alert.due_date?`· ${alert.due_date}`:''}</div>`).join('')||'<div class="empty">无提醒</div>'}</section><section class="panel"><h2>小组管理</h2><p>改组在这里：新建小组、设置主管和代理主管、关闭空小组。新建小组按“景点圈 + 字母”命名，换负责人不改名，需要时可点“改名”；组员归属请在<button type="button" class="link-button" data-goto-employees>员工管理</button>中调整。</p><div class="group-toolbar">${circlePicker}${managerTags}<span class="toolbar-spacer"></span><button type="button" class="primary" id="createGroup">新建小组（${esc(circle.next_code)}组）</button></div><div class="group-metrics">${metrics.map(([label,value,tone])=>`<div class="group-metric ${tone}"><span>${label}</span><strong>${value}</strong></div>`).join('')}</div><div class="group-table"><div class="group-row group-head" aria-hidden="true"><span>小组</span><span>主管</span><span>代理主管</span><span>人数</span><span></span></div>${rows||'<div class="empty">该景点圈还没有小组</div>'}</div><p class="field-hint">点组名可展开查看组员。</p></section></div>`))return;
  document.getElementById('groupCircle')?.addEventListener('change',event=>{state.hrGroupsCircle=event.target.value;renderHrGroups()});
  app.querySelector('[data-goto-employees]').onclick=()=>gotoTab('hrEmployees');
  app.querySelectorAll('[data-group-toggle]').forEach(button=>button.onclick=()=>{const panel=app.querySelector(`[data-group-members="${button.dataset.groupToggle}"]`),open=panel.hidden;panel.hidden=!open;button.setAttribute('aria-expanded',String(open))});
  const leaderBody=form=>({supervisor_id:form.elements.supervisor_id.value||null,acting_id:form.elements.acting_id.value||null,reason:form.elements.reason.value.trim()});
  app.querySelectorAll('[data-set-leaders]').forEach(button=>button.onclick=()=>{
    const group=groups.find(row=>String(row.id)===button.dataset.setLeaders);
    formModal(`设置负责人 · ${group.name}`,`${group.member_count}名组员不受影响`,groupLeaderFields(circle,group,true),'保存',{onSubmit:async form=>{const body=leaderBody(form);if(!body.reason)throw new Error('请填写调整原因');const result=await api('/api/hr/groups/'+group.id+'/leaders',json('POST',{...body,revision:group.revision}));toast('负责人已更新');if(request.isCurrent())showSaveWarnings(result);request.refresh(renderHrGroups)}});
  });
  document.getElementById('createGroup').onclick=()=>formModal(`新建小组 · ${circle.name}${circle.next_code}组`,'组名按景点圈 + 下一个字母自动生成，之后可以改名。主管和代理主管可以稍后再设置，没有负责人时组员的签卡暂时无人复核。',groupLeaderFields(circle,null,false),'新建',{onSubmit:async form=>{const result=await api('/api/hr/groups',json('POST',{attraction_id:circle.id,...leaderBody(form)}));toast(`已新建${result.name}`);request.refresh(renderHrGroups)}});
  app.querySelectorAll('[data-rename-group]').forEach(button=>button.onclick=async()=>{
    const group=groups.find(row=>String(row.id)===button.dataset.renameGroup);
    const name=(await promptModal(`修改组名 · ${group.name}`,`<p>当前组名：<strong>${esc(group.name)}</strong></p><p>改名后，组员、负责人和历史记录都不变，排名、统计和导出改显示新组名。</p>`,'请输入新组名','下一步')||'').trim();
    if(!name||name===group.name)return;
    if(!await confirmModal('确认修改组名',`<p>确认将“${esc(group.name)}”改为“${esc(name)}”？</p><p>修改会写入审计日志。</p>`,'确认修改'))return;
    try{await api('/api/hr/groups/'+group.id+'/rename',json('POST',{name,revision:group.revision}));toast('组名已修改');request.refresh(renderHrGroups)}catch(error){toast(error.message,true)}
  });
  app.querySelectorAll('[data-close-group]').forEach(button=>button.onclick=async()=>{const group=groups.find(row=>String(row.id)===button.dataset.closeGroup);const reason=await promptModal(`关闭 ${group.name}`,'该组没有组员。关闭后不再出现在小组选项中，历史记录保留并标注“已关闭”；空出的字母会在下次新建小组时优先使用。请输入关闭原因（必填）：','关闭原因');if(!reason)return;try{await api('/api/hr/groups/'+group.id+'/close',json('POST',{reason,revision:group.revision}));toast('小组已关闭');request.refresh(renderHrGroups)}catch(error){toast(error.message,true)}});
}

async function renderHrScores(){return renderScoreSettings();}

async function renderLogs(){
  const request=beginViewRequest();const rows=await api('/api/admin/logs');if(!request.isCurrent())return;
  const scoped=state.me.role_code==='HR_CIRCLE';
  const scope=scoped?'仅显示本景点圈CM／TR、主管及TA主管的操作摘要；不显示GSM、TA GSM及以上人员的操作或人员记录。':'显示当前权限范围内的操作摘要。';
  const timestamp=value=>{
    const match=String(value??'').match(/^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})$/);
    return match?`<span class="audit-log-date">${esc(match[1])}</span> <span class="audit-log-clock">${esc(match[2])}</span>`:esc(value);
  };
  const columns='<colgroup><col class="audit-log-time-col"><col class="audit-log-operator-col"><col class="audit-log-action-col"><col class="audit-log-entity-col"><col class="audit-log-reason-col"></colgroup>';
  const header='<thead><tr><th scope="col">时间</th><th scope="col">操作人</th><th scope="col">动作</th><th scope="col">对象</th><th scope="col">原因</th></tr></thead>';
  const record=r=>`<tr><td>${timestamp(r.time)}</td><td>${esc(r.operator)}</td><td>${esc(r.action)}</td><td>${esc(r.entity)}</td><td>${esc(r.reason)}</td></tr>`;
  const groups=[],exactGroups=new Map();
  rows.forEach(row=>{
    const previous=groups[groups.length-1];
    if(row.action!=='Excel更新员工'||!row.batch_key){groups.push({rows:[row]});return;}
    let group=row.batch_exact?exactGroups.get(row.batch_key):previous?.key===row.batch_key?previous:null;
    if(!group){group={key:row.batch_key,exact:row.batch_exact,rows:[]};groups.push(group);if(row.batch_exact)exactGroups.set(row.batch_key,group);}
    group.rows.push(row);
  });
  const content=groups.map((group,index)=>{
    if(!group.key||group.rows.length<2)return record(group.rows[0]);
    const first=group.rows[0],count=group.rows.length,people=new Set(group.rows.map(r=>r.entity)).size,id=`audit-batch-${index}`;
    return `<tr class="audit-log-batch-row"><td>${timestamp(first.time)}</td><td>${esc(first.operator)}</td><td><strong>Excel批量更新</strong><button type="button" class="link-button audit-log-toggle" data-audit-batch="${id}" aria-controls="${id}" aria-expanded="false">展开明细（${count}条）</button></td><td>${people}名员工<span class="audit-log-batch-note">当前列表</span></td><td>${group.exact?'同一导入批次':'历史记录：相邻同秒更新合并展示'}<span class="audit-log-batch-note">原始日志逐条保留</span></td></tr><tr id="${id}" class="audit-log-detail-row" hidden><td colspan="5"><table class="audit-log-table audit-log-detail-table" aria-label="Excel更新明细">${columns}${header}<tbody>${group.rows.map(record).join('')}</tbody></table></td></tr>`;
  }).join('');
  if(!request.write(`<section class="panel audit-log-panel"><h2>审计日志</h2><p class="field-hint">${scope}</p>${rows.length?`<p class="field-hint">批量更新默认收起；人数及条数仅统计当前已加载的日志。</p><div class="table-wrap sticky-col mobile-frozen-table" role="region" aria-label="审计日志表格" tabindex="0"><table class="audit-log-table">${columns}${header}<tbody>${content}</tbody></table></div>`:'<div class="empty">当前范围内暂无审计记录</div>'}</section>`))return;
  app.querySelectorAll('[data-audit-batch]').forEach(button=>button.onclick=()=>{
    const detail=document.getElementById(button.dataset.auditBatch),open=button.getAttribute('aria-expanded')!=='true';
    detail.hidden=!open;button.setAttribute('aria-expanded',String(open));
    button.textContent=`${open?'收起':'展开'}明细（${detail.querySelectorAll('tbody > tr').length}条）`;
  });
}

export { renderCircleTransfers, renderHrGroups, renderHrScores, renderLogs, renderMonthClose };
