// Deduction entry and upgrade type selection.
import { api } from './api.js';
import { captureViewContext, registerPageCleanup } from './context.js';
import { bindDeductionMaterialPicker, deductionMaterialPickerMarkup, openDeductionMaterialRetry, showDeductionMaterialState } from './deduction-materials.js';
import { confirmModal, noticeModal, selectModal } from './dialogs.js';
import { employeePicker, requireEmployeeSelection } from './employee-picker.js';
import { showPerformanceRegistrationFeedback } from './feedback.js';
import { deductionLevelLabel, esc, fmt, today } from './format.js';
import { opt } from './records.js';
import { has, state } from './state.js';
import { clearSubmissionKey, requireSubmittedDate, submissionData } from './submission.js';
import { checkDeductionEvent, showExistingDeductionEvent } from './deduction-event.js';
import { confirmDeductionEntryDate } from './deduction-dates.js';
import { gotoTab } from './navigation.js';
import { scopedErrorToast, toast } from './toast.js';

const canRegisterAllDeductionLevels=()=>has('DEDUCTION_ALL')||has('HR_PERFORMANCE_REGISTER');
const canChooseEffectiveDate=code=>(state.options?.deduction_effective_date_levels||[]).includes(code);

async function handlePendingMaterialConflict(error,page,stateBox){
  const detail=error?.detail;
  const record=detail?.code==='PENDING_MATERIAL_EXISTS'?detail.record:null;
  if(!record?.id)return false;
  if(!page.isCurrent()){
    toast(detail.message||error.message,true);
    return true;
  }
  const title='已有待补材料记录';
  const message=`<p>${esc(detail.message||error.message)}</p><p><strong>原登记 #${esc(record.id)}：</strong>${esc(record.employee_name)} · ${esc(record.occurred_on)} · ${esc(record.deduction_type)} · ${esc(record.deduction_level)}</p>
    ${record.submitter_name?`<p>原登记人：${esc(record.submitter_name)}</p>`:''}`;
  if(detail.can_supplement_material!==true){
    await noticeModal(title,message);
    return true;
  }
  const go=await confirmModal(title,message,'去补充材料');
  if(go&&page.isCurrent()){
    openDeductionMaterialRetry(record.id,updated=>{
      if(updated.submitter_id===state.me.id)showDeductionMaterialState(stateBox,updated);
    });
  }
  return true;
}

function attendanceHint(code){
  return ({
    ATT_LATE_WITHIN_30:'包含上班晚打卡。',
    ATT_EARLY_LEAVE_WITHIN_30:'包含下班提前打卡。',
    ATT_MISSING_CLOCK:'包含忘记打卡、下班忘记打卡后超时补打。'
  })[code]||'';
}
function deductionUpgradeGroup(row){if(!row?.repeat_check)return null;if(['ATT_LATE_WITHIN_30','ATT_EARLY_LEAVE_WITHIN_30'].includes(row.code))return {category:'迟到早退',items:'迟到30分钟内、早退30分钟内'};return {category:'同类型',items:row.name};}

function deductionUpgradeOptionName(row){const group=deductionUpgradeGroup(row);return group?`${row.name}（${group.category}3个月内第2次触发升级）`:row.name;}

function deductionUpgradeOptionMarkup(row){const group=deductionUpgradeGroup(row);return `${esc(row.name)}${group?`<small class="deduction-upgrade-note">（${esc(group.category)}3个月内第2次触发升级）</small>`:''}`;}

function bindDeductionTypePicker(select){
  if(select.closest('[data-deduction-type-picker]'))return;
  const rows=select._typeRows||state.options.deduction_types||[],picker=document.createElement('div');
  picker.className='recognizer-picker deduction-type-picker';picker.dataset.deductionTypePicker='';
  select.before(picker);picker.append(select);select.classList.add('recognizer-native-select');select.setAttribute('aria-hidden','true');select.tabIndex=-1;
  picker.insertAdjacentHTML('beforeend',`<button type="button" class="recognizer-trigger" aria-label="扣分类型" aria-describedby="deductionUpgradeHint" aria-haspopup="listbox" aria-expanded="false" aria-controls="deductionTypeMenu"><span data-deduction-type-value></span><span aria-hidden="true" class="recognizer-trigger-icon">▾</span></button><div id="deductionTypeMenu" class="recognizer-menu" role="listbox" aria-label="扣分类型" hidden>${rows.map(row=>`<button type="button" class="recognizer-person" role="option" tabindex="-1" data-deduction-type-option="${esc(row.id)}">${deductionUpgradeOptionMarkup(row)}</button>`).join('')}</div>`);
  const trigger=picker.querySelector('.recognizer-trigger'),menu=picker.querySelector('.recognizer-menu'),value=picker.querySelector('[data-deduction-type-value]'),buttons=[...menu.querySelectorAll('[data-deduction-type-option]')];
  const close=()=>{menu.hidden=true;trigger.setAttribute('aria-expanded','false');};
  const sync=()=>{const row=rows.find(item=>String(item.id)===select.value);value.innerHTML=row?deductionUpgradeOptionMarkup(row):'请选择';buttons.forEach(button=>button.setAttribute('aria-selected',String(button.dataset.deductionTypeOption===select.value)));};
  const focusOption=index=>{const button=buttons[Math.max(0,Math.min(index,buttons.length-1))];button?.focus();};
  const open=()=>{menu.hidden=false;trigger.setAttribute('aria-expanded','true');focusOption(buttons.findIndex(button=>button.dataset.deductionTypeOption===select.value));};
  trigger.onclick=event=>{event.preventDefault();if(menu.hidden)open();else close();};
  trigger.onkeydown=event=>{if(event.key==='ArrowDown'||event.key==='ArrowUp'){event.preventDefault();open();}else if(event.key==='Escape'){event.preventDefault();close();}};
  buttons.forEach((button,index)=>{
    button.onclick=event=>{event.preventDefault();select.value=button.dataset.deductionTypeOption;select.dispatchEvent(new Event('change',{bubbles:true}));close();trigger.focus();};
    button.onkeydown=event=>{
      if(event.key==='ArrowDown'||event.key==='ArrowUp'){event.preventDefault();focusOption(index+(event.key==='ArrowDown'?1:-1));}
      else if(event.key==='Home'||event.key==='End'){event.preventDefault();focusOption(event.key==='Home'?0:buttons.length-1);}
      else if(event.key==='Escape'){event.preventDefault();close();trigger.focus();}
      else if(event.key==='Tab'){close();}
    };
  });
  const outside=event=>{if(!picker.contains(event.target))close();};document.addEventListener('click',outside);registerPageCleanup(()=>document.removeEventListener('click',outside));
  picker.addEventListener('focusout',event=>{if(!picker.contains(event.relatedTarget))close();});
  select.addEventListener('change',sync);const resetPicker=()=>queueMicrotask(()=>{close();sync();});select.form.addEventListener('reset',resetPicker);select._disposeTypePicker=()=>{document.removeEventListener('click',outside);select.removeEventListener('change',sync);select.form?.removeEventListener('reset',resetPicker);picker.before(select);picker.remove();select.classList.remove('recognizer-native-select');select.removeAttribute('aria-hidden');select.removeAttribute('tabindex');};sync();
}

function deductionForm(targetScope='frontline'){const supervisorScope=targetScope==='supervisor';const levels=canRegisterAllDeductionLevels()||supervisorScope?state.options.deduction_levels:state.options.deduction_levels.filter(x=>x.code==='STATEMENT'),types=state.options.deduction_types||[];return `<section class="panel"><h2>${supervisorScope?'主管扣分登记':'扣分登记'}</h2><p>${supervisorScope?'按姓名或员工号搜索主管；可登记全部等级。':'按姓名或员工号搜索CM/TR'}；未上传材料时可先登记为待补充，材料就绪后才扣分。</p><form id="deductionForm" class="form-stack" enctype="multipart/form-data">${employeePicker('被扣分员工（必选）','deductionEmployee','deduction','输入姓名或工号查找全部在职CM/TR','',supervisorScope?'supervisor':'')}<div class="grid two deduction-classification-fields"><label>扣分类型<select name="deduction_type_id" id="deductionTypeSelect" aria-describedby="deductionUpgradeHint">${opt(types,'id',deductionUpgradeOptionName)}</select><span id="deductionUpgradeHint" class="field-hint" aria-live="polite"></span></label><label>扣分等级<select name="deduction_level_id" id="deductionLevelSelect">${deductionLevelOptions(levels)}</select></label></div><label>事件日期<input name="occurred_on" id="deductionOccurredOn" type="date" value="${today()}" required><span id="deductionEffectiveDateHint" class="field-hint" aria-live="polite" hidden>备忘录和警告以系统登记当天为生效日，计入登记当月。这里仍可填写原事件日期。</span></label><div id="deductionRepeatWarning" class="repeat-warning" hidden></div><details class="form-more"><summary>更多选项</summary><label>已有原声明编号（选填）<input name="original_statement_id" inputmode="numeric" pattern="#?[1-9][0-9]{0,17}" maxlength="19" placeholder="例如 #210"><span class="field-hint">同一事件已有声明时，填写原编号查看原单。</span></label><label>事件说明<textarea name="description" required></textarea></label>${deductionMaterialPickerMarkup()}</details><div id="deductionMaterialState" aria-live="polite"></div><div class="form-sticky-actions"><button id="deductionSubmit" class="danger">提交扣分登记</button></div></form></section>`;}

function deductionLevelOptions(levels){
  return levels.map(level=>`<option value="${level.id}" data-code="${esc(level.code)}" data-base-name="${esc(level.name)}" data-points="${esc(level.points)}">${esc(level.name)} · ${fmt(level.points)}分</option>`).join('');
}

function bindDeductionUpgradeHint(){
 const form=document.getElementById('deductionForm'),select=document.getElementById('deductionTypeSelect'),hint=document.getElementById('deductionUpgradeHint');if(!form||!select||!hint)return;
 bindDeductionTypePicker(select);
 const level=document.getElementById('deductionLevelSelect'),effectiveHint=document.getElementById('deductionEffectiveDateHint');
 const employee=form.querySelector('[name=employee_id]');
 const syncLevelLabels=()=>{
   const isIntern=Boolean(employee?.value&&employee.dataset.isIntern==='1');
   for(const option of level.options){
     const {baseName,code,points}=option.dataset;
     if(baseName!==undefined)option.textContent=`${deductionLevelLabel({code,name:baseName},isIntern)} · ${fmt(points)}分`;
   }
 };
 const decisionDateIssuer=has('HR_PERFORMANCE_REGISTER')||['TA_GSM','GSM','AM','OM'].includes(state.me?.role_code);
  const legacyHint=effectiveHint.textContent;
  const syncEffectiveDate=()=>{
    const code=level.selectedOptions[0]?.dataset.code,selectable=canChooseEffectiveDate(code);
    effectiveHint.hidden=!(selectable||decisionDateIssuer&&['MEMO','WARNING_1','WARNING_2'].includes(code));
    effectiveHint.textContent=selectable?'提交确认时可选择扣分生效日，原事件日期会单独保留。':legacyHint;
  };
 const sync=()=>{syncEffectiveDate();const row=(select._typeRows||state.options.deduction_types||[]).find(item=>String(item.id)===select.value),group=deductionUpgradeGroup(row);hint.textContent=row?.fixed_points!=null?`本类别每次固定扣${fmt(row.fixed_points)}分，处分等级仍按权限记录。`:group?`${attendanceHint(row.code)}${group.items}按同一组累计。按事件日期前后各3个月内已登记的有效声明判断是否触发升级。`:'该类型按有效记录逐条计分，不触发此处的重复升级判断。';};
 let sequence=0;const context=captureViewContext();
 form.querySelector('[name=occurred_on]')?.addEventListener('change',async event=>{const seq=++sequence;if(!event.target.value)return;try{const options=await api('/api/scoring/deduction-options?'+new URLSearchParams({on_date:event.target.value}));if(seq!==sequence||!context.isCurrent())return;const previous=select.value,level=document.getElementById('deductionLevelSelect'),previousLevel=level.value;select._disposeTypePicker?.();select._typeRows=options.types;select.innerHTML=opt(options.types,'id',deductionUpgradeOptionName);if(options.types.some(row=>String(row.id)===previous))select.value=previous;const levels=canRegisterAllDeductionLevels()||form.querySelector('[data-target-scope="supervisor"]')?options.levels:options.levels.filter(row=>row.code==='STATEMENT');level.innerHTML=deductionLevelOptions(levels);if(levels.some(row=>String(row.id)===previousLevel))level.value=previousLevel;bindDeductionTypePicker(select);sync();select.dispatchEvent(new Event('change',{bubbles:true}));}catch(error){if(context.isCurrent())toast(error.message,true);}});
 level.addEventListener('change',syncEffectiveDate);select.addEventListener('change',()=>{sync();syncLevelLabels();});
 employee?.addEventListener('change',syncLevelLabels);
 form.addEventListener('reset',()=>queueMicrotask(()=>{sync();syncLevelLabels();}));sync();syncLevelLabels();
}

function bindDeductionV2244(){
  const page=captureViewContext();
  const submitError=scopedErrorToast();
  registerPageCleanup(submitError.clear);
  const form=document.getElementById('deductionForm'),submit=document.getElementById('deductionSubmit'),material=bindDeductionMaterialPicker(form),stateBox=document.getElementById('deductionMaterialState');
  const supervisorTarget=Boolean(form.querySelector('[data-employee-picker][data-target-scope="supervisor"]'));
  form.onsubmit=async event=>{
    event.preventDefault();
    if(!requireEmployeeSelection(form)||form.dataset.submitting==='true')return;
    form.dataset.submitting='true';submit.disabled=true;
    try{
      const data=submissionData(form),occurredOn=form.querySelector('[name=occurred_on]'),direct=has('DEDUCTION_DIRECT')&&!canRegisterAllDeductionLevels(),materialMode=material.appendTo(data);
      const selectedLevel=form.elements.deduction_level_id.selectedOptions?.[0];
      const levelCode=selectedLevel?.dataset.code,levelLabel=selectedLevel?.textContent.split(' · ')[0];
      requireSubmittedDate(data,occurredOn,'事件日期');
      if(!await checkDeductionEvent(data,page)||!page.isCurrent())return;
      if(!supervisorTarget&&(direct||canRegisterAllDeductionLevels())&&materialMode&&String(data.get('deduction_level_id'))===String(state.options.deduction_levels.find(x=>x.code==='STATEMENT')?.id)){
        const preview=await api('/api/deduction-upgrades/preview?'+new URLSearchParams({employee_id:data.get('employee_id'),deduction_type_id:data.get('deduction_type_id'),occurred_on:data.get('occurred_on')}));
        if(!page.isCurrent())return;
        if(preview.eligible){
          const first=preview.first_record;
          const reviewerId=await selectModal('可升级声明工单',`<p>该员工三个月内已有同类声明，将进入升级审核。</p><p><strong>历史声明：</strong>${esc(first.occurred_on)} · ${esc(first.deduction_type)} · ${esc(first.description)}</p><p>仅两张声明参与升级，经理确认实际开具的备忘录或一级警告。</p><p>提交后本次声明不可撤回、不可作废；本次不计分，等待审核结果。</p><label>审核经理（GSM）</label>`,(preview.reviewers||[]).map(x=>({id:x.id,label:`${x.name} · ${x.employee_no} · ${x.role_name}`})),'提交工单',{defaultValue:preview.default_reviewer_id||''});
          if(!reviewerId)return;
          data.set('reviewer_id',reviewerId);
          const out=await api('/api/deduction-upgrades',{method:'POST',body:data});
          submitError.clear();
          clearSubmissionKey(form);form.reset();material.reset();if(!page.isCurrent()){toast('声明已登记');return;}
          if(out.processing)showDeductionMaterialState(stateBox,out.record);
          if(!showPerformanceRegistrationFeedback('upgrade',out))toast(out.processing?'扣分登记已提交，材料正在生成PDF。生成结果请到“我的登记记录”查看。':'声明升级工单已提交，等待审核');
          return;
        }
      }
      const materialMessage=materialMode==='photos'?'PDF生成成功后才会正式扣分。':materialMode==='pdf'?'PDF材料就绪后生效。':'未上传材料：将创建待补充记录，TA主管、主管、TA GSM和GSM均可补充；在材料就绪前不扣分。';
      const post=()=>api('/api/deductions',{method:'POST',body:data});
      let out;
      if(canChooseEffectiveDate(levelCode)){
        let previousDate;
        while(!out&&page.isCurrent()){
          const selected=await confirmDeductionEntryDate(data,levelCode,levelLabel,materialMessage,previousDate);
          if(!selected||!page.isCurrent())return;
          previousDate=selected.effective_on;
          data.set('effective_on',previousDate);
          data.set('effective_date_confirmation',selected.confirmation);
          try{out=await post();}
          catch(error){
            if(error.detail?.code!=='DEDUCTION_ENTRY_PREVIEW_CHANGED')throw error;
            if(page.isCurrent())submitError.show(error.message);
          }
        }
        if(!out)return;
      }else{
        if(!await confirmModal('确认提交声明',materialMessage,'确认提交'))return;
        out=await post();
      }
      submitError.clear();
      clearSubmissionKey(form);form.reset();material.reset();if(!page.isCurrent()){toast('声明已登记');return;}
      if(out.record?.material_status==='processing')showDeductionMaterialState(stateBox,out.record);
      const feedbackOptions=canChooseEffectiveDate(levelCode)?{onViewRecord:record=>{state.deductionEntryFocus=record;gotoTab('entries');}}:undefined;
      if(!showPerformanceRegistrationFeedback('deduction',out,feedbackOptions)){if(out.record?.material_status==='processing')toast('扣分登记已提交，材料正在后台处理。');else if(out.record?.material_status==='missing'){await confirmModal('声明已登记', '<p>该声明尚未上传材料，已登记为“待补充材料”。</p><p><strong>暂不扣分。</strong>请在“待办”或“我的登记记录”中点击“补充材料”完成上传。</p>', '我知道了');}else toast('扣分已生效');}
    }catch(error){
      const detail=error?.detail;
      if(detail?.code==='SAME_DEDUCTION_EVENT'&&detail.record&&page.isCurrent())await showExistingDeductionEvent(detail.record,page);
      else if(!(await handlePendingMaterialConflict(error,page,stateBox))&&page.isCurrent())submitError.show(error.message);
    }finally{delete form.dataset.submitting;submit.disabled=false;}
  };
}

export { bindDeductionUpgradeHint, bindDeductionV2244, deductionForm };
