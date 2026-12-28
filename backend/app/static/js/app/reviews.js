// Frontline/supervisor recognition review and statement-upgrade review.
import { api, json } from './api.js';
import { beginViewRequest, captureViewContext, clearPageResources, registerPageCleanup } from './context.js';
import { confirmModal, promptModal, selectModal } from './dialogs.js';
import { attachmentControl, bindFilePreviews } from './files.js';
import { deductionLevelLabel, esc, fmt, recognitionScoreNote, recognitionScoreText } from './format.js';
import { refreshActionBadge } from './navigation.js';
import { sameDayDuplicateBadge, statusBadge } from './records.js';
import { app, state } from './state.js';
import { toast } from './toast.js';

function reviewContents(r){return `<p><strong>认可日期：${esc(r.recognition_date||'未记录')}</strong><br><small>提交时间：${esc(r.submitted_at)}</small></p><p>${esc(r.recognition_type)} · 认可人：${esc(r.recognizer_name)} · ${recognitionScoreText(r)}</p><p><span translate="no">${esc(r.content)}</span>${sameDayDuplicateBadge(r)}${r.image_url?` ${attachmentControl(r.image_url,'查看认可图片',r.image_preview_kind)}`:''}</p>${recognitionScoreNote(r)}${r.review_note?`<small>复核说明：<span translate="no">${esc(r.review_note)}</span></small>`:''}`;}

function reviewCard(r){return `<article class="work-card" data-review-row="${r.id}"><div class="work-card-head"><strong translate="no">${esc(r.employee_name)}</strong><small>${esc(r.employee_no)}</small><span class="review-status">${statusBadge(r)}</span></div>${reviewContents(r)}<div class="review-actions">${reviewActions(r)}</div></article>`;}

function renderInlineReview(root, record, apiBase, isCurrent, {onSaved,onUnavailable}){
  root.innerHTML=`${reviewContents(record)}<div class="review-actions inline-review-actions"><button type="button" class="secondary" data-close-inline-review>返回明细</button>${reviewActions(record)}</div>`;
  bindFilePreviews(root);
  bindRecordReviewActions(root,apiBase,isCurrent,onSaved,onUnavailable);
}

function reviewTableRow(r){return `<tr data-review-row="${r.id}"><td><strong>认可日期：${esc(r.recognition_date||'未记录')}</strong><br><small>提交时间：${esc(r.submitted_at)}</small></td><td>${esc(r.employee_name)}<br><small>${esc(r.employee_no)}</small></td><td>${esc(r.recognition_type)} · ${esc(r.recognizer_name)}${sameDayDuplicateBadge(r)}<br><span translate="no">${esc(r.content)}</span>${r.image_url?`<br>${attachmentControl(r.image_url,'查看认可图片',r.image_preview_kind)}`:''}${r.monthly_cap_reason?`<br><small>${esc(r.monthly_cap_reason)}</small>`:''}${r.review_note?`<br><small>复核说明：<span translate="no">${esc(r.review_note)}</span></small>`:''}</td><td>${recognitionScoreText(r)}</td><td class="review-status">${statusBadge(r)}</td><td class="review-actions">${reviewActions(r)}</td></tr>`;}

function replaceReviewRows(record){app.querySelectorAll(`[data-review-row="${record.id}"]`).forEach(row=>{row.outerHTML=row.tagName==='TR'?reviewTableRow(record):reviewCard(record);});bindFilePreviews(app);}

// 组长复核直属组员；主管复核页（正式GSM/AM/OM）复用同一套界面，只换接口。
let reviewApiBase='/api/reviews';

async function renderReview(showHistory=false, offset=0){
  const request=beginViewRequest();
  const view=showHistory?'history':'queue';
  const supervisorQueue=reviewApiBase==='/api/supervisor-reviews';
  const requestedLimit=!showHistory&&state.reviewFocus?1:200;
  const data=await api(reviewApiBase+'?view='+view+'&limit='+requestedLimit+'&offset='+offset);
  if(!request.isCurrent())return;
  const rows=data.items||[];
  if(!showHistory&&!rows.length&&offset>0)return renderReview(false,Math.max(0,offset-Number(data.limit||200)));
  const focused=!showHistory&&Boolean(state.reviewFocus);
  const displayRows=focused?rows.slice(0,1):rows;
  const total=Number(data.total||0);
  const limit=Number(data.limit||200);
  const pageOffset=Number(data.offset||offset||0);
  const hasMore=Boolean(data.has_more);
  const mobileQuery=window.matchMedia('(max-width: 760px)');
  const cards=displayRows.map(reviewCard).join('')||'<div class="empty">暂无记录</div>';
  const table=`<div class="table-wrap sticky-col"><table><thead><tr><th>认可日期 / 提交时间</th><th>${supervisorQueue?'主管':'组员'}</th><th>认可信息</th><th>分值</th><th>状态</th><th>操作</th></tr></thead><tbody>${rows.map(reviewTableRow).join('')||'<tr><td colspan="6" class="empty">暂无记录</td></tr>'}</tbody></table></div>`;
  const hint=showHistory?`已处理记录（已确认和不通过，共${total}条）`:`待复核记录（共${total}条，最早提交的在前）`;
  const pager=(total>limit||pageOffset>0||hasMore)?`<div class="pagination"><button type="button" id="reviewPrev" class="secondary" ${pageOffset<=0?'disabled':''}>上一页</button><span>本页${rows.length}条 · 共${total}条</span><button type="button" id="reviewNext" class="secondary" ${hasMore?'':'disabled'}>下一页</button></div>`:'';
  if(!request.write(`<section class="panel review-page">
    <div class="review-heading">
      <div><h2>${supervisorQueue?'主管复核':'复核'}</h2><p>${hint}</p></div>
      <div class="review-tools">
        ${!showHistory?`<button type="button" class="secondary" id="reviewFocusToggle">${focused?'返回完整列表':'逐条处理'}</button>`:''}
        <button type="button" class="secondary" id="reviewHistoryToggle">${showHistory?'返回待处理':'查看已处理历史'}</button>
      </div>
    </div>
    ${focused?'<p class="field-hint">逐条核对图片与内容，处理成功后载入最早待复核的一条。</p>':''}
    <div class="${focused?'review-focused':''}">${focused||mobileQuery.matches?`<div class="work-card-list">${cards}</div>`:table}</div>${focused?'':pager}</section>`))return;
  const reload=(history,offset)=>{const owner=captureViewContext(app,{latest:false});clearPageResources();void renderReview(history,offset).catch(error=>{if(error?.name!=='AbortError'&&owner.isCurrent())toast(error.message||'加载复核记录失败，请重试',true);});};
  const handleLayoutChange=()=>reload(showHistory,pageOffset);
  mobileQuery.addEventListener?.('change',handleLayoutChange);
  registerPageCleanup(()=>mobileQuery.removeEventListener?.('change',handleLayoutChange));
  document.getElementById('reviewFocusToggle')?.addEventListener('click',()=>{state.reviewFocus=!focused;reload(false,0);});
  if(focused)app.querySelectorAll('[data-action=confirm]').forEach(button=>button.textContent='确认，继续下一条');
  document.getElementById('reviewHistoryToggle').onclick=()=>reload(!showHistory,0);
  document.getElementById('reviewPrev')?.addEventListener('click',()=>{if(pageOffset<=0)return;reload(showHistory,Math.max(0,pageOffset-limit));});
  document.getElementById('reviewNext')?.addEventListener('click',()=>{if(!hasMore)return;reload(showHistory,pageOffset+limit);});
  bindFilePreviews(app);
  bindReviewActions(showHistory,pageOffset);
}

function reviewActions(r){
  if(r.review_read_only)return '<small class="field-hint">上级主动认可 · 仅供查看</small>';
  return r.status==='pending'?`<button data-review="${r.id}" data-revision="${r.review_revision??0}" data-action="confirm" class="primary">确认</button> <button data-review="${r.id}" data-revision="${r.review_revision??0}" data-action="reject" class="danger">不通过</button>`:`<button data-review="${r.id}" data-revision="${r.review_revision??0}" data-action="restore" class="secondary">还原</button>`;
}

const reviewWrites=new Set();
function bindReviewActions(showHistory=false,offset=0){
  const page=captureViewContext();
  bindRecordReviewActions(app,reviewApiBase,page.isCurrent,async record=>{
    if(!showHistory&&record.status!=='pending'){
      clearPageResources();await renderReview(showHistory,offset);
    }else{replaceReviewRows(record);bindReviewActions(showHistory,offset);}
  },async()=>{
    toast('记录已变化，已重新查询，请核对后操作',true);
    clearPageResources();await renderReview(showHistory,offset);
  });
}

function bindRecordReviewActions(root,apiBase,isCurrent,onSaved,onUnavailable){
  root.querySelectorAll('[data-review]').forEach(button=>button.onclick=async()=>{
    const key=apiBase+'/'+button.dataset.review;
    if(reviewWrites.has(key))return;
    reviewWrites.add(key);
    const peers=[...root.querySelectorAll(`[data-review="${button.dataset.review}"]`)];
    peers.forEach(node=>node.disabled=true);
    try{
      const note=button.dataset.action==='reject'?(await promptModal('请输入不通过原因','请填写不通过原因（必填）','不通过原因'))||'':'';
      // The accepted action keeps its captured queue across navigation;
      // only repaint/refresh belongs to the original page context.
      if(button.dataset.action==='reject'&&!note)return;
      const out=await api(key,json('POST',{action:button.dataset.action,note,expected_revision:Number(button.dataset.revision)}));
      const summary=refreshActionBadge();toast('操作成功');
      if(isCurrent()&&out.record)await onSaved(out.record,summary);
    }catch(error){
      if(onUnavailable&&isCurrent()&&(error.detail?.code==='RECOGNITION_REVIEW_STATE_CHANGED'||error.status===404)){
        await onUnavailable(refreshActionBadge());
      }else{toast(error.message,true);}
    }
    finally{reviewWrites.delete(key);peers.forEach(node=>node.disabled=false);}
  });
}

function upgradeReviewCards(items, assisting=false){
  return items.map(row=>`<article class="group-card" data-upgrade="${row.id}" data-second-type="${row.second_type_id||''}" data-first-id="${row.first_record?.id||''}"><div class="record-line"><strong>${esc(row.employee_name)} · ${esc(row.employee_no)}</strong><span class="badge warn">待审核</span></div><p>${esc(row.deduction_type)} · 指定审核人：${esc(row.reviewer_name)} · 提交人：${esc(row.submitted_by)} · ${esc(row.created_at)}</p><p><strong>A1：</strong>${esc(row.first_record?.occurred_on||'')} · ${esc(row.first_record?.deduction_type||'')} · ${esc(row.first_record?.description||'')} ${attachmentControl(row.first_record?.document_url||'','查看A1声明',row.first_record?.document_preview_kind||'')}</p><p><strong>A2：</strong>${esc(row.second_record?.occurred_on||'')} · ${esc(row.second_record?.deduction_type||'')} · ${esc(row.second_record?.description||'')} ${attachmentControl(row.second_record?.document_url||'','查看A2声明',row.second_record?.document_preview_kind||'')}</p><p class="field-hint">${esc(row.minimum_level_error||'仅两张原声明参与升级；结果按实际开具的备忘录或一级警告确认。')}</p><div class="actions"><button type="button" class="secondary" data-upgrade-type="${row.id}">修改第二张声明类型</button><button type="button" class="danger" data-upgrade-reject="${row.id}">${assisting?'协助判定不通过':'不通过'}</button><button type="button" class="primary" data-upgrade-approve="${row.id}" data-intern="${row.is_intern?'1':'0'}" ${row.minimum_level_error?'disabled':''}>${assisting?'协助同意升级':'同意升级'}</button></div></article>`).join('')||'<p class="empty">暂无声明升级待审核工单</p>';
}

function upgradeReviewWorkspace(data){
  const items=data.items||[],mine=items.filter(row=>row.reviewer_id===state.me.id);
  const assisting=items.filter(row=>row.reviewer_id!==state.me.id);
  const notices=(data.notices||[]).map(row=>{
    const outcome=row.status==='approved'?(row.result_level?'审核通过 · 已开具'+row.result_level:'审核通过'):row.status==='reclassified'?'已办结 · 第二张声明已改类型':'审核不通过';
    return `<article class="group-card" data-upgrade-notice="${row.id}"><div class="record-line"><strong>${esc(row.employee_name)} · 工单 #${row.id}</strong><span class="badge">已处理</span></div><p>${esc(row.resolved_by_name)} 已协助处理 · ${esc(outcome)}</p><p class="field-hint">${esc(row.resolved_at)}</p><button type="button" class="secondary" data-dismiss-upgrade-notice="${row.id}">关闭提醒</button></article>`;
  }).join('');
  return `${notices?`<h3>协助结果</h3>${notices}`:''}<h3>我的待审核</h3>${upgradeReviewCards(mine)}<h3>可协助</h3>${upgradeReviewCards(assisting,true)}`;
}

function bindUpgradeReviewActions(root,refresh){const page=captureViewContext();
  const showError=error=>{
    toast(error.message,true);
    if(['UPGRADE_ALREADY_RESOLVED','UPGRADE_PAIR_CHANGED'].includes(error.detail?.code))page.refresh(refresh);
  };
  root.querySelectorAll('[data-dismiss-upgrade-notice]').forEach(button=>button.onclick=async()=>{
    button.disabled=true;
    try{
      await api('/api/deduction-upgrades/'+button.dataset.dismissUpgradeNotice+'/dismiss-notice',json('POST',{}));
      page.refresh(refresh);
    }catch(error){toast(error.message,true);}
    finally{button.disabled=false;}
  });
  const levels=(state.options.deduction_levels||[]).filter(x=>['MEMO','WARNING_1'].includes(x.code));
  bindFilePreviews(root);
  const pairSnapshot=button=>{
    const card=button.closest('[data-upgrade]');
    return {expected_type_id:Number(card.dataset.secondType),expected_first_id:Number(card.dataset.firstId)};
  };
  root.querySelectorAll('[data-upgrade-type]').forEach(button=>button.onclick=async()=>{
    const pair=pairSnapshot(button);
    const choices=(state.options.deduction_types||[]).filter(type=>type.id!==pair.expected_type_id);
    const typeId=await selectModal('修改第二张声明类型','<p>按新类型重新匹配。能配对时继续审核；没有配对时工单办结，第二张按新类型计分，原首张可继续叠加。</p>',choices,'下一步');
    if(!typeId)return;
    const selected=choices.find(type=>type.id===Number(typeId));
    const reason=await promptModal('确认改为'+selected.name,'请填写修改原因','修改原因','保存类型');
    if(!reason)return;
    try{
      const result=await api('/api/deduction-upgrades/'+button.dataset.upgradeType+'/type',json('PATCH',{...pair,type_id:Number(typeId),reason}));
      toast(result.request.status==='pending'?'类型已修改，仍需审核升级':'工单已办结，第二张声明已按新类型生效');
      page.refresh(refresh);
    }catch(error){showError(error);}
  });
  root.querySelectorAll('[data-upgrade-reject]').forEach(button=>button.onclick=async()=>{const note=await promptModal('不通过声明升级','请填写处理说明（必填）','处理说明','确认不通过');if(!note)return;try{await api('/api/deduction-upgrades/'+button.dataset.upgradeReject+'/resolve',json('POST',{...pairSnapshot(button),decision:'reject',handling_note:note}));toast('工单已处理，第二条声明已作废');page.refresh(refresh)}catch(error){showError(error)}});
  root.querySelectorAll('[data-upgrade-approve]').forEach(button=>button.onclick=async()=>{const levelId=await selectModal('选择升级结果','请选择真实开具的处分结果。',levels.map(x=>({id:x.id,label:`${deductionLevelLabel(x,button.dataset.intern==='1')} · ${fmt(x.points)}分`})),'下一步');if(!levelId)return;const note=await promptModal('处理说明','请输入处理说明（必填）','处理说明','下一步');if(!note)return;const done=await confirmModal('确认真实处分已完成开具',`<p>请确认已开具所选处分。</p><p>处分以确认当天为生效日，计入当天所属月份。第二条声明不计分。</p>`,'是，已完成开具并继续');if(!done)return;try{await api('/api/deduction-upgrades/'+button.dataset.upgradeApprove+'/resolve',json('POST',{...pairSnapshot(button),decision:'approve',result_level_id:levelId,handling_note:note,issued_confirmed:true}));toast('升级处分已生效');page.refresh(refresh)}catch(error){showError(error)}});
}

async function renderUpgradeReview(){
  const request=beginViewRequest();
  const data=await api('/api/deduction-upgrades/pending');
  if(!request.isCurrent())return;
  if(!request.write(`<section class="panel"><h2>待审核 · 声明升级审核</h2><p>该页面已并入“待办中心”的待审核标签，此入口仅用于兼容已打开页面。</p><div class="governance-case-list">${upgradeReviewWorkspace(data)}</div></section>`))return;
  bindUpgradeReviewActions(app,renderUpgradeReview);
}

function upgradeRecoveryCards(items){
  return items.map(row=>`<article class="group-card" data-upgrade-recovery="${row.id}"><strong>${esc(row.employee_name)} · ${esc(row.employee_no)}</strong><p>${row.awaiting_reviewer?'原指定审核经理':'审核经理已失效'}：${esc(row.reviewer_name)} · ${esc(row.status_name)}</p><p>${row.awaiting_reviewer?'PDF 已生成，重新指派后可直接进入审核。':'原声明和材料保留，重新指派后继续处理。'}</p><button type="button" class="secondary" data-recover-upgrade="${row.id}">重新选择审核经理</button></article>`).join('');
}

function bindUpgradeRecoveryActions(root,data,refresh){
  const page=captureViewContext();
  root.querySelectorAll('[data-recover-upgrade]').forEach(button=>button.onclick=async()=>{
    const row=(data.items||[]).find(item=>String(item.id)===button.dataset.recoverUpgrade);
    if(!row)return;
    const id=await selectModal('重新指派审核经理','原声明、材料和历史记录将保留。',(data.reviewers||[]).map(r=>({id:r.id,label:`${r.name} · ${r.employee_no} · ${r.role_name}`})),'下一步');
    if(!id||!page.isCurrent())return;
    const reason=await promptModal('重新指派原因','请说明重新指派的原因。','原因','确认重新指派');
    if(!reason||!page.isCurrent())return;
    button.disabled=true;
    try{await api('/api/deduction-upgrades/'+row.id+'/recover',json('POST',{reviewer_id:Number(id),expected_reviewer_id:row.reviewer_id,expected_status:row.status,reason}));toast('审核经理已重新指派');page.refresh(refresh);}
    catch(error){toast(error.message,true);}finally{button.disabled=false;}
  });
}

function renderSupervisorReview(){reviewApiBase='/api/supervisor-reviews';return renderReview();}
function renderFrontlineReview(){reviewApiBase='/api/reviews';return renderReview();}

export { bindUpgradeReviewActions, bindUpgradeRecoveryActions, upgradeRecoveryCards, renderFrontlineReview, renderInlineReview, renderSupervisorReview, renderUpgradeReview, upgradeReviewCards, upgradeReviewWorkspace };
