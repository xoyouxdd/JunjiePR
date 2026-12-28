// entries
import { api, json } from './api.js';
import { beginViewRequest, captureViewContext, registerPageCleanup } from './context.js';
import { openDeductionMaterialRetry } from './deduction-materials.js';
import { openDeductionDateCorrection } from './deduction-dates.js';
import { confirmModal, promptModal } from './dialogs.js';
import { bindFilePreviews } from './files.js';
import { declarationMaterialUploader, esc, monthStart, today } from './format.js';
import { gotoTab } from './navigation.js';
import { coveredSickDisclosure, entryCard, entryRow, splitCoveredSickRecords, statusBadge } from './records.js';
import { mountRecognitionGrid } from './recognition-grid.js';
import { app, state } from './state.js';
import { scopedErrorToast, toast } from './toast.js';

async function renderEntries(){
  const isSupervisor=['TA_SUPERVISOR','SUPERVISOR'].includes(state.me.role_code);
  const isGsm=['GSM','TA_GSM'].includes(state.me.role_code);
  const pocOnly=['AM','OM'].includes(state.me.role_code);
  const canCollaborate=['TA_SUPERVISOR','SUPERVISOR','TA_GSM','GSM'].includes(state.me.role_code);
  const title=pocOnly?'POC登记记录':isSupervisor?'主管登记记录':'我的登记记录';
  const description=pocOnly?'展示本人开具的POC特别贡献。':isSupervisor?'可查询本人登记的认可和普通声明。切换到全部主管，可查看其他主管登记的普通声明。':'展示本人登记的数据和重复处分跟进状态。';
  const scopeField=isSupervisor?'<label>查看范围<select name="scope"><option value="mine">我的登记记录</option><option value="supervisors">全部主管登记记录</option></select></label>':'';
  const recordTypes=pocOnly?'<option value="recognition">POC特别贡献</option>':isSupervisor?'<option value="all">全部</option><option value="deduction">扣分</option><option value="sick_leave">缺勤</option>':'<option value="all">全部</option><option value="recognition">加分</option><option value="deduction">扣分</option><option value="sick_leave">缺勤</option><option value="follow_up">处分跟进</option>';
  app.innerHTML=`<div class="section-gap entry-workspace"><section class="panel">
    <div class="entry-heading"><h2>${title}</h2><button type="button" id="allHistoryBtn" class="secondary">查看全部历史</button></div>
    <p class="field-hint">${description}</p>
    <form id="entryFilter" class="entry-filter">${scopeField}<label>开始日期<input name="start_date" type="date" value="${monthStart()}"></label><label>结束日期<input name="end_date" type="date" value="${today()}"></label><label>记录类型<select name="record_type">${recordTypes}${isGsm?'<option value="all_follow_ups">全部景点圈重复违规跟进单</option>':''}</select></label><label>状态<select name="status"><option value="">全部</option><option value="confirmed">已确认</option><option value="pending">待复核 / 待经理跟进</option><option value="issued">已开具</option><option value="rejected">不通过</option><option value="pending_material">待补充材料</option><option value="material_processing">材料生成中</option><option value="material_failed">材料生成失败</option><option value="active">已生效</option><option value="covered">已覆盖</option><option value="void">已作废</option></select></label><label>员工搜索<input name="keyword" placeholder="姓名/员工号"></label><button type="submit" class="primary">查询</button></form></section><div id="entryResults"></div></div>`;
  const form=document.getElementById('entryFilter');
  const resultsHost=document.getElementById('entryResults');
  const loadError=scopedErrorToast();
  let displayed=null,lockedButtons=null,disposeGrid=null;
  registerPageCleanup(loadError.clear);
  registerPageCleanup(()=>disposeGrid?.());
  const page=captureViewContext(form,{latest:false});
  const focusDeduction=record=>{
    form.elements.start_date.value=record.occurred_on;
    form.elements.end_date.value=record.occurred_on;
    form.elements.record_type.value='deduction';
    form.elements.status.value='';
  };
  // Keep both cursors tied to the displayed rows until the latest pair of reads succeeds.
  const load=async(record,changes={})=>{if(!page.isCurrent())return;
    if(record)focusDeduction(record);
    const request=beginViewRequest();
    const next={entryPage:1,materialPage:1,materialStatus:'',materialScope:state.pendingMaterialScope||'mine',...displayed,...changes};
    if(!displayed||record||changes.search){
      next.entryPage=1;
      next.query=new URLSearchParams([...new FormData(form)].filter(([,value])=>value));
    }
    const {materialScope,materialStatus}=next;
    const qs=new URLSearchParams(next.query);
    qs.set('page',String(next.entryPage));qs.set('page_size','100');
    if(qs.get('record_type')==='all_follow_ups'){
      qs.set('scope','all_follow_ups');
      qs.set('record_type','follow_up');
    }
    if(!lockedButtons){
      lockedButtons=resultsHost.querySelectorAll('.pagination button:enabled');
      lockedButtons.forEach(button=>button.disabled=true);
      resultsHost.setAttribute('aria-busy','true');
    }
    let results;
    try {
      results=await Promise.all([
        api('/api/my-entries?'+qs),
        canCollaborate?api('/api/deductions/pending-materials?'+new URLSearchParams({scope:materialScope,page:String(next.materialPage),page_size:'50',status:materialStatus})):Promise.resolve({items:[]}),
      ]);
    } catch(error) {
      if(!request.isCurrent()||error?.name==='AbortError')return;
      if(!displayed)throw error;
      const scope=resultsHost.querySelector('[data-pending-material-scope]');
      const status=resultsHost.querySelector('[data-pending-material-status]');
      if(scope)scope.value=displayed.materialScope;
      if(status)status.value=displayed.materialStatus;
      loadError.show(error.message||'未能加载记录，已保留原页，请重试。');
      return;
    } finally {
      if(request.isCurrent()){
        lockedButtons.forEach(button=>button.disabled=false);
        lockedButtons=null;
        resultsHost.removeAttribute('aria-busy');
      }
    }
    if(!request.isCurrent())return;
    loadError.clear();
    const [data,pendingMaterials]=results;
    const materialPage=pendingMaterials.page??next.materialPage;
    displayed={query:next.query,entryPage:data.page,materialPage,materialScope,materialStatus};
    if(canCollaborate)state.pendingMaterialScope=materialScope;
    const collaboration=(pendingMaterials.items||[]);
    const previousMaterials=document.querySelector('#entryResults > .entry-materials');
    const expanded=previousMaterials?.open??(materialScope==='all');
    const materialCount=Number(pendingMaterials.total??collaboration.length);
    const collaborationPanel=canCollaborate?`<details class="panel entry-materials" ${expanded?'open':''}>
      <summary>待补充声明材料 <span class="badge ${materialCount?'warn':''}">${materialCount} 条</span><small>${materialScope==='all'?'全部景点圈':'我的景点圈'}${materialStatus==='material_failed'?' · 生成失败':materialStatus?' · 待补充':''}</small></summary>
      <p class="field-hint">TA主管、主管、TA GSM和GSM均可协作补充；补齐并处理成功后才会正式扣分。本人提交且尚未计分的记录可作废。</p><div class="entry-material-filters"><label class="material-scope-filter">景点圈范围<select data-pending-material-scope><option value="mine" ${materialScope==='mine'?'selected':''}>我的景点圈</option><option value="all" ${materialScope==='all'?'selected':''}>全部景点圈</option></select></label><label>材料状态<select data-pending-material-status><option value="">全部待处理</option><option value="pending_material" ${materialStatus==='pending_material'?'selected':''}>待补充材料</option><option value="material_failed" ${materialStatus==='material_failed'?'selected':''}>材料生成失败</option></select></label></div>
      ${collaboration.length?`<div class="mobile-only work-card-list">${collaboration.map(row=>{const own=Number(row.submitter_id)===Number(state.me.id);const origin=own?'<small class="material-inline-state">我提交</small>':'<small class="material-inline-state">协作补充</small>';const uploader=declarationMaterialUploader(row);const ownVoid=own?` <button data-entry-void="${row.id}" class="secondary">作废</button>`:'';return `<article class="work-card"><div class="work-card-head"><strong translate="no">${esc(row.employee_name)}</strong><small>${esc(row.employee_no)}</small>${statusBadge(row)}</div><p>${esc(row.occurred_on)} · ${esc(row.deduction_type)}</p><p>${origin}</p>${uploader?`<p class="field-hint">${uploader}</p>`:''}<div class="work-card-actions"><button data-entry-material-retry="${row.id}" class="secondary">补充材料</button>${ownVoid}</div></article>`;}).join('')}</div><div class="desktop-only table-wrap sticky-col"><table><thead><tr><th>登记时间</th><th>员工</th><th>事件日期</th><th>内容</th><th>状态</th><th>操作</th></tr></thead><tbody>${collaboration.map(row=>{const own=Number(row.submitter_id)===Number(state.me.id);const origin=own?'<br><small class="material-inline-state">我提交</small>':'<br><small class="material-inline-state">协作补充</small>';const uploader=declarationMaterialUploader(row);const ownVoid=own?` <button data-entry-void="${row.id}" class="secondary">作废</button>`:'';return `<tr><td>${esc(row.submitted_at)}</td><td>${esc(row.employee_name)}<br><small>${esc(row.employee_no)}</small></td><td>${esc(row.occurred_on)}</td><td>${esc(row.deduction_type)} · ${esc(row.deduction_level)}${origin}<br>${esc(row.description)}${uploader?`<br><small>${uploader}</small>`:''}</td><td>${statusBadge(row)}</td><td><button data-entry-material-retry="${row.id}" class="secondary">补充材料</button>${ownVoid}</td></tr>`;}).join('')}</tbody></table></div>`:'<div class="empty">当前范围暂无待补充声明材料</div>'}<div class="pagination"><button type="button" class="secondary" data-material-prev ${materialPage<=1?'disabled':''}>上一页</button><span>第${materialPage}页，共${Number(pendingMaterials.total??collaboration.length)}条</span><button type="button" class="secondary" data-material-next ${materialPage*50>=Number(pendingMaterials.total??collaboration.length)?'disabled':''}>下一页</button></div></details>`:'';
    const {visible,covered}=splitCoveredSickRecords(data.items);
    const table=items=>`<div class="desktop-only table-wrap sticky-col" data-entry-native><table><thead><tr><th>登记时间</th><th>类别</th><th>员工</th><th>业务日期</th><th>内容</th><th>分值/天数</th><th>状态</th><th>操作</th></tr></thead><tbody>${items.map(entryRow).join('')}</tbody></table></div>`;
    const coveredContent=`<div class="mobile-only work-card-list">${covered.map(entryCard).join('')}</div>${table(covered)}`;
    disposeGrid?.();disposeGrid=null;
    document.getElementById('entryResults').innerHTML=`${collaborationPanel}<section class="panel entry-records"><h3>查询结果 <span class="badge">${Number(data.total)} 条</span></h3><div class="mobile-only work-card-list">${visible.map(entryCard).join('')||(!covered.length?'<div class="empty">无匹配记录</div>':'')}</div>${visible.length?table(visible):!covered.length?'<div class="desktop-only empty">无匹配记录</div>':''}${coveredSickDisclosure(covered,coveredContent)}<div class="pagination"><button id="entryPrev" class="secondary" ${data.page<=1?'disabled':''}>上一页</button><span>第${data.page}页，共${data.total}条</span><button id="entryNext" class="secondary" ${data.page*data.page_size>=data.total?'disabled':''}>下一页</button></div></section>`;
    bindFilePreviews(document.getElementById('entryResults'));
    bindEntryActions(load);
    if(record)document.querySelectorAll(`[data-entry-deduction="${Number(record.id)}"]`).forEach(row=>{if(row.getClientRects().length)row.scrollIntoView({block:'center'});});
    if(visible.length&&visible.every(row=>row.record_type==='recognition')){
      const panel=document.getElementById('entryResults').lastElementChild;
      disposeGrid=mountRecognitionGrid(panel,visible,()=>bindEntryActions(load));
    }
    resultsHost.querySelector('[data-pending-material-scope]')?.addEventListener('change',event=>load(null,{materialScope:event.target.value,materialPage:1}));
    resultsHost.querySelector('[data-pending-material-status]')?.addEventListener('change',event=>load(null,{materialStatus:event.target.value,materialPage:1}));
    resultsHost.querySelector('[data-material-prev]')?.addEventListener('click',()=>load(null,{materialPage:materialPage-1}));
    resultsHost.querySelector('[data-material-next]')?.addEventListener('click',()=>load(null,{materialPage:materialPage+1}));
    document.getElementById('entryPrev').onclick=()=>load(null,{entryPage:data.page-1});
    document.getElementById('entryNext').onclick=()=>load(null,{entryPage:data.page+1});
  };
  form.onsubmit=e=>{e.preventDefault();load(null,{search:true})};
  document.getElementById('allHistoryBtn').onclick=()=>{form.querySelector('[name=start_date]').value='';form.querySelector('[name=end_date]').value='';load(null,{search:true})};
  const focus=state.deductionEntryFocus;
  delete state.deductionEntryFocus;
  await load(focus);
}

function bindEntryActions(done){const page=captureViewContext();
  document.querySelectorAll('[data-correct-deduction-date]').forEach(button=>button.onclick=async()=>{
    const saved=await openDeductionDateCorrection(Number(button.dataset.correctDeductionDate),()=>page.isCurrent());
    if(saved)page.refresh(done,saved);
  });
  document.querySelectorAll('[data-entry-withdraw]').forEach(button=>button.onclick=async()=>{
    const active=button.hasAttribute('data-active-recognition');
    const reason=active?await promptModal('撤回主动认可','撤回后原签卡停止计分，接收人会看到撤回通知。请填写可展示给接收人的原因。','例如：认可内容填写有误','确认撤回'):null;
    if(active?!reason:!await confirmModal('撤回签卡','<p>撤回后该条记录不再计分，操作记录仅供高级别导出复查，是否继续？</p>','确认撤回'))return;
    try{
      await api('/api/recognitions/'+button.dataset.entryWithdraw,active?json('DELETE',{reason}):{method:'DELETE'});
      toast(active?'原签卡已撤回，可以重新发卡':'加分记录已撤回');
      page.refresh(done);
    }catch(error){toast(error.message,true);}
  });
  document.querySelectorAll('[data-entry-reissue]').forEach(button=>button.onclick=async()=>{
    try{
      const draft=await api('/api/recognitions/'+button.dataset.entryReissue+'/reissue');
      if(!page.isCurrent())return;
      state.recognitionReissueDraft=draft;
      state.registerMode='active';
      state.registerTarget=draft.supervisor_target?'supervisor':'frontline';
      gotoTab('register');
    }catch(error){toast(error.message,true);}
  });
  document.querySelectorAll('[data-entry-void]').forEach(button=>button.onclick=async()=>{const reason=await promptModal('作废扣分记录','请输入作废原因（必填）：','作废原因');if(!reason)return;try{await api('/api/deductions/'+button.dataset.entryVoid+'/void',json('POST',{reason}));toast('扣分记录已作废');page.refresh(done)}catch(error){toast(error.message,true)}});
  document.querySelectorAll('[data-entry-material-retry]').forEach(button=>button.onclick=async()=>{try{const current=(await api('/api/deductions/'+button.dataset.entryMaterialRetry+'/material-status')).record;if(!page.isCurrent())return;openDeductionMaterialRetry(current.id,()=>page.refresh(done));}catch(error){toast(error.message,true)}});
  document.querySelectorAll('[data-entry-sick-void]').forEach(button=>button.onclick=async()=>{const reason=await promptModal('作废缺勤记录','请输入作废原因（必填）：','作废原因');if(!reason)return;try{await api('/api/sick-leaves/'+button.dataset.entrySickVoid+'/void',json('POST',{reason}));toast('缺勤记录已作废，全勤分已重新计算');page.refresh(done)}catch(error){toast(error.message,true)}});
}

export { renderEntries };
