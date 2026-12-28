// Recognition registration, batch self-registration and POC entry.
import { api } from './api.js';
import { beginViewRequest, captureViewContext, registerPageCleanup } from './context.js';
import { bindDeductionUpgradeHint, bindDeductionV2244, deductionForm } from './deductions.js';
import { confirmModal } from './dialogs.js';
import { bindEmployeeSearches, employeePicker, requireEmployeeSelection } from './employee-picker.js';
import { recognitionEncouragement, showPerformanceRegistrationFeedback, showRecognitionEncouragement } from './feedback.js';
import { esc, fmt, today } from './format.js';
import { opt } from './records.js';
import { app, has, state } from './state.js';
import { appendRecognitionImage, sendRecognitionImage, bindDateSubmissionFallbacks, clearSubmissionKey, newSubmissionKey, readableEvidenceFile, recognitionImageFailureMessage, recognitionImageIssueMessage, recognitionSubmissionData, requireSubmittedDate, submissionData, submittedDateValue, withSubmitLock } from './submission.js';
import { scopedErrorToast, toast } from './toast.js';
import { bindRecognitionPhoto } from './recognition-photo.js';
import { bindPocBatch, pocBatchMarkup } from './poc-batch.js';

function batchRecognizerGroups(rows){
  const groups=new Map();
  rows.forEach(row=>{
    const key=row.group_key||'other';
    if(!groups.has(key))groups.set(key,{label:row.group_label||'其他',order:row.group_order??99,rows:[]});
    groups.get(key).rows.push(row);
  });
  return [...groups.values()].sort((a,b)=>a.order-b.order);
}

function groupedRecognizerOptions(rows){
  return batchRecognizerGroups(rows).map(group=>`<optgroup label="${esc(group.label)}">${opt(group.rows,'id',row=>`${row.name} · ${row.role_name} · ${fmt(row.score)}分`)}</optgroup>`).join('');
}

function confirmSameDayRecognition(error, defaultTitle){
  const records=error.detail.previous_records||[];
  const title=records.some(row=>row.active_sender)?'已有主动发信':defaultTitle;
  const previous=records.map(row=>{
    const sender=row.active_sender?`加分人：${esc(row.active_sender)}（主动发信） · `:'';
    const source=row.batch_entry_index?`本批第 ${esc(row.batch_entry_index)} 条`:esc(row.submitted_at);
    return `<li>${sender}${source}：${esc(row.content)}</li>`;
  }).join('');
  return confirmModal(title,`<p>${esc(error.message)}</p><ul>${previous}</ul>`,'确认是独立表现，继续登记');
}

// Navigate the forms already mounted for this role. Moving between sections
// must not reset draft text, file inputs, validation or submission locks.
function addRegistrationLinks(){
  const sections=[...app.querySelectorAll('.section-gap > :is(section.panel,details.secondary-feature)')];
  if(sections.length<2)return;
  const links=document.createElement('nav');
  links.className='registration-links';
  links.setAttribute('aria-label','跳转到登记类型');
  for(const section of sections){
    const title=section.querySelector('h2');
    if(!title)continue;
    const jump=document.createElement('button');
    jump.type='button';
    jump.className='secondary';
    jump.textContent=title.textContent;
    jump.onclick=()=>{
      if(section.tagName==='DETAILS')section.open=true;
      title.tabIndex=-1;
      title.focus({preventScroll:true});
      section.scrollIntoView({block:'start'});
    };
    links.append(jump);
  }
  if(links.childElementCount>1)sections[0].before(links);
}

async function renderRegister(){
  const request=beginViewRequest();
  document.getElementById('recognitionForm')?._disposeRecognitionPhoto?.();
  // 正式GSM、TA GSM可为主管加分扣分；代理TA GSM期间的主管只能本人登记，由AM或正式GSM复核。
  const canRegisterHrPerformance=has('HR_PERFORMANCE_REGISTER');
  const canScoreFrontline=has('EMPLOYEE_ADD')||canRegisterHrPerformance;
  const canScoreSupervisors=has('SUPERVISOR_SCORE')&&['GSM','TA_GSM'].includes(state.me.role_code);
  const canProxy=canScoreFrontline||canScoreSupervisors;
  const showRecognition=state.me.admin_features?state.me.admin_features.includes('plus'):has('SELF_RECOGNITION')||canProxy;
  // 同时具备两类权限的人员仍可在员工登记与本人登记之间切换。
  const dualRecognition=has('SELF_RECOGNITION')&&canProxy;
  const canSendRecognition=canProxy&&['SUPERVISOR','TA_SUPERVISOR','GSM','TA_GSM'].includes(state.me.role_code);
  const selfMode=dualRecognition?state.registerMode==='self':!canProxy;
  const managerRecognition=!selfMode&&canSendRecognition;
  let reissue=state.recognitionReissueDraft;
  let reissueSigner=String(reissue?.recognizer_employee_id??'');
  const targetScope=!canScoreSupervisors?'frontline':!canScoreFrontline?'supervisor':(state.registerTarget==='supervisor'?'supervisor':'frontline');
  const supervisorTarget=!selfMode&&targetScope==='supervisor';
  const canIssuePoc=state.me.admin_features?.includes('poc')||['TA_GSM','GSM','AM','OM'].includes(state.me.role_code);
  const recognitionVenues=state.options.performance_registration?.recognition_venues||state.options.recognition_venues||[];
  const employeeField=!selfMode?employeePicker(supervisorTarget?'被加分主管（必选）':'被加分员工（必选）','addEmployee','recognition','输入姓名或工号查找全部在职CM/TR','',supervisorTarget?'supervisor':''):'';
  const registerModeSwitch=dualRecognition?`<div class="action-center-switch register-mode-switch">
    <button type="button" class="${selfMode?'secondary':'primary'}" data-register-mode="${canSendRecognition?'active':'proxy'}">${canSendRecognition?'主动发信':'为员工登记'}</button>
    <button type="button" class="${selfMode?'primary':'secondary'}" data-register-mode="self">本人登记</button>
  </div>`:'';
  const registerTargetSwitch=canScoreFrontline&&canScoreSupervisors&&!selfMode?`<div class="action-center-switch register-target-switch"><button type="button" class="${supervisorTarget?'secondary':'primary'}" data-register-target="frontline">登记CM/TR</button><button type="button" class="${supervisorTarget?'primary':'secondary'}" data-register-target="supervisor">登记主管</button></div>`:'';
  const imageRequired=selfMode;
  const imageField=(imageRequired||managerRecognition)?`<fieldset class="evidence-picker"><legend>${imageRequired?'认可图片（必传1张）':'认可图片（选填，最多1张）'}</legend><div class="evidence-actions native-file-actions"><label class="secondary native-file-trigger" for="recognitionCameraInput">拍照</label><label class="secondary native-file-trigger" for="recognitionAlbumInput">从相册选择</label></div><input id="recognitionCameraInput" class="native-file-input" name="image_camera" data-evidence-input data-evidence-camera-input type="file" accept="image/jpeg,image/png,image/webp,image/heic,image/heif,.jpg,.jpeg,.png,.webp,.heic,.heif" capture="environment"><input id="recognitionAlbumInput" class="native-file-input" name="image_album" data-evidence-input data-evidence-album-input type="file" accept="image/jpeg,image/png,image/webp,image/heic,image/heif,.jpg,.jpeg,.png,.webp,.heic,.heif"><span class="field-hint" data-evidence-name>${imageRequired?'请选择':'可附上'}一张JPG/JPEG、PNG、WebP或HEIC/HEIF图片，最大100MB。若入口未打开，请直接点击另一个入口重试。</span><div class="evidence-selected" data-evidence-preview hidden><button type="button" class="evidence-thumbnail" data-evidence-thumbnail aria-label="查看已选照片"><img alt="已选认可照片"></button><div class="evidence-selected-actions"><button type="button" class="secondary" data-evidence-view>查看大图</button><button type="button" class="secondary" data-evidence-remove>删除照片</button><small>删除后可重新拍照或从相册选择。</small></div><p class="field-hint" data-evidence-preview-status hidden></p></div></fieldset>`:'';
  const selfReviewHint=state.me.base_role_code==='SUPERVISOR'?((state.me.duty_role_codes||[]).includes('TA_GSM')?'代理TA GSM期间：本人提交后由AM或任一正式GSM复核（不限景点圈，不含本人），认可人可选择GSM、AM或OM。':'本人提交后由正式GSM复核，认可人只能选择TA GSM及以上。'):'本人提交后由所在小组的负责人复核（有代理主管时由代理主管复核），认可人不能选择本人。';
  const employeeRecognitionTitle='员工认可登记';
  const recognitionPanel=showRecognition?`<section class="panel"><h2>${selfMode?(dualRecognition?'本人登记':'快速登记'):(supervisorTarget?'主管加分登记':employeeRecognitionTitle)}</h2>${registerModeSwitch}${registerTargetSwitch}<p>${selfMode?selfReviewHint:managerRecognition?"提交成功后直接确认并计分，接收人可在首页拆信查看。":canRegisterHrPerformance?'请选择实际签卡人。提交后按现有规则计分。':'代录后默认通过，签卡人默认为当前账户。'}</p>
    <form id="recognitionForm" class="form-stack" enctype="multipart/form-data">${employeeField}<div class="grid two"><label>认可日期<input name="recognition_date" id="recognitionDate" type="date" value="${today()}" required></label><label>认可类型<select name="recognition_type_id" id="recognitionTypeSelect" required>${opt((state.options.recognition_types||[]).filter(row=>!row.dedicated_entry))}</select></label></div>
    <label>认可内容<input name="content" maxlength="20" required placeholder="请输入20字以内的认可内容"></label>${imageField}<label>发生景点<select name="occurred_attraction_id" id="attractionSelect" required><option value="">请选择</option>${opt(recognitionVenues)}</select></label>
    <label>认可人 / 签卡人<div class="recognizer-picker" data-recognizer-picker><select name="recognizer_employee_id" id="recognizerSelect" class="recognizer-native-select" aria-hidden="true" tabindex="-1"><option value="">请先选择员工</option></select><button type="button" class="recognizer-trigger" aria-haspopup="listbox" aria-expanded="false" aria-controls="recognizerMenu"><span data-recognizer-value>请选择</span><span aria-hidden="true" class="recognizer-trigger-icon">▾</span></button><div id="recognizerMenu" class="recognizer-menu" role="listbox" hidden></div></div><span id="scoreHint" class="field-hint">可选择三个景点圈的TALEAD/LEAD或TAGSM及以上；HR账号不显示</span></label><div class="form-sticky-actions"><button class="primary">${managerRecognition?'发送认可':'提交加分'}</button></div></form></section>`:'';
  const recognitionSection=showRecognition&&!selfMode&&!dualRecognition&&['TA_SUPERVISOR','SUPERVISOR'].includes(state.me.role_code)?`<details class="secondary-feature" ${reissue||managerRecognition?'open':''}><summary>其他功能 · ${employeeRecognitionTitle}</summary>${recognitionPanel}</details>`:recognitionPanel;
  const pocPanel=canIssuePoc?`<section class="panel" data-poc-panel><h2>POC特别贡献</h2><p>由获授权人员开具；仅CM/TR、TA主管、主管可获得。POC独立计分，不受五类认可单项月度上限影响。</p>${pocBatchMarkup()}<form id="pocRecognitionForm" class="form-stack" data-poc-form>${employeePicker('被认可员工（必选）','pocEmployee','poc','输入姓名或工号查找全部在职CM/TR、TA主管、主管')}<div class="grid two"><label>认可日期<input name="recognition_date" type="date" value="${today()}" required></label><label>认可周期<select name="poc_period_type" required><option value="month">月度</option><option value="quarter">季度</option></select></label></div><label>POC分值<select name="points" required><option value="">请选择</option><option value="1">+1 分</option><option value="2">+2 分</option><option value="3">+3 分</option><option value="4">+4 分</option><option value="5">+5 分</option></select></label><label>特别贡献原因<textarea name="poc_reason" maxlength="100" required placeholder="请填写特别贡献原因（最多100字）"></textarea></label><p class="field-hint">签卡人和代录人固定为当前登录账号；提交后直接计入POC独立加分。</p><div class="form-sticky-actions"><button class="primary">提交POC特别贡献</button></div></form></section>`:'';
  app.innerHTML=`<div class="section-gap">${recognitionSection}${pocPanel}${!selfMode&&(supervisorTarget||(targetScope==='frontline'&&(has('DEDUCTION_DIRECT')||has('DEDUCTION_ALL')||(canRegisterHrPerformance&&(!state.me.admin_features||state.me.admin_features.includes('minus'))))))?deductionForm(targetScope):''}</div>`;
  addRegistrationLinks();
  const clearReissue=()=>{
    if(state.recognitionReissueDraft===reissue)delete state.recognitionReissueDraft;
    reissue=null;
    if(request.isCurrent())app.querySelector('[data-reissue-notice]')?.remove();
  };
  if(state.followUpEntry){const row=state.followUpEntry;const note=document.createElement('p');note.className='notice';note.textContent=`待跟进：${row.employee_name} · ${row.employee_no} · ${row.occurred_on} · ${row.summary}。请在下方按原流程选择员工和事项进行登记。`;app.prepend(note);delete state.followUpEntry;}
  bindDateSubmissionFallbacks(app);
  bindEmployeeSearches(app);
  app.querySelectorAll('[data-register-mode]').forEach(button=>button.onclick=()=>{clearReissue();state.registerMode=button.dataset.registerMode;renderRegister();});
  app.querySelectorAll('[data-register-target]').forEach(button=>button.onclick=()=>{state.registerTarget=button.dataset.registerTarget;renderRegister();});
  const recognitionForm=document.getElementById('recognitionForm');
  const batchSelf=selfMode&&['CM','TR'].includes(state.me.base_role_code)&&has('SELF_RECOGNITION');
  if(recognitionForm&&batchSelf)await bindSelfRecognitionBatch(recognitionForm,imageField);
  if(!request.isCurrent())return;
  if(recognitionForm&&!batchSelf){
    const submitError=scopedErrorToast();
    registerPageCleanup(submitError.clear);
    const photo=bindRecognitionPhoto(recognitionForm);
    const attraction=document.getElementById('attractionSelect'), recognizer=document.getElementById('recognizerSelect'),recognitionType=document.getElementById('recognitionTypeSelect'),recognitionDate=document.getElementById('recognitionDate'),target=recognitionForm.querySelector('[name=employee_id]');let recognizerRows=[],recognitionTypes=state.options.recognition_types;
    function recognizerGroups(rows){const groups=new Map([['circle:heat',{label:'热力追踪主管',order:0,rows:[]}],['circle:dwarf',{label:'矮人迷宫主管',order:1,rows:[]}],['circle:bear',{label:'小熊罐子主管',order:2,rows:[]}],['tagsm_plus',{label:'TAGSM及以上',order:3,rows:[]}]]);rows.forEach(row=>{let key=row.group_key||'other';if(key.startsWith('circle:'))key=[...groups].find(([,group])=>group.label===row.group_label||group.label===`${row.group_label}主管`)?.[0]||key;const entry=groups.get(key)||{label:row.group_label||'其他',order:Number(row.group_order||99),rows:[]};entry.rows.push(row);groups.set(key,entry)});return [...groups.values()].sort((a,b)=>a.order-b.order);}
    function recognizerRowLabel(row){return `${row.name} · ${row.role_name} · ${fmt(row.score)}分`;}
    function renderRecognizerOptions(){const selectedType=recognitionTypes.find(x=>String(x.id)===recognitionType.value),specialCode=selectedType?.fixed_score!=null?selectedType.code:null;const creditedId=selfMode?state.me.id:Number(target?.value||0);const creditedIsSupervisor=selfMode?state.me.base_role_code==='SUPERVISOR':supervisorTarget;const creditedDuty=selfMode?(state.me.duty_role_codes||[])[0]||'':(target?.dataset.dutyRoleCode||'');const allowedRecognizer=x=>!creditedIsSupervisor||(creditedDuty==='TA_GSM'?['GSM','AM','OM'].includes(x.role_code):['TA_GSM','GSM','AM','OM'].includes(x.role_code));const rows=specialCode?recognizerRows.filter(x=>String(x.id)===`special:${specialCode}`).map(x=>({...x,score:selectedType.fixed_score,name:selectedType.name})):recognizerRows.filter(x=>!x.special&&x.id!==creditedId&&allowedRecognizer(x)).map(x=>({...x,score:creditedIsSupervisor?(x.supervisor_score??x.score):x.score}));recognizer.innerHTML='<option value="">请选择</option>'+opt(rows,'id',recognizerRowLabel);
      if(reissue&&!reissue.poc_period_type){
        if(rows.some(row=>String(row.id)===reissueSigner))recognizer.value=reissueSigner;
      }else if(specialCode&&rows.length){
        recognizer.value=String(rows[0].id);
      }else if(!selfMode){
        const own=rows.find(row=>row.id===state.me.id);
        if(own)recognizer.value=String(own.id);
      }
      const picker=recognizer.closest('[data-recognizer-picker]'),trigger=picker.querySelector('.recognizer-trigger'),valueLabel=picker.querySelector('[data-recognizer-value]'),menu=picker.querySelector('.recognizer-menu');const closeMenu=()=>{menu.hidden=true;trigger.setAttribute('aria-expanded','false');};if(picker._closeRecognizerMenu)document.removeEventListener('click',picker._closeRecognizerMenu);picker._closeRecognizerMenu=event=>{if(!picker.contains(event.target))closeMenu();};document.addEventListener('click',picker._closeRecognizerMenu);registerPageCleanup(()=>document.removeEventListener('click',picker._closeRecognizerMenu));const syncTrigger=()=>{const selected=rows.find(row=>String(row.id)===recognizer.value);valueLabel.textContent=selected?recognizerRowLabel(selected):'请选择';};const choose=id=>{recognizer.value=String(id);if(reissue&&!reissue.poc_period_type)reissueSigner=recognizer.value;syncTrigger();closeMenu();recognizer.dispatchEvent(new Event('change',{bubbles:true}));};const personButtons=items=>items.length?items.map(row=>`<button type="button" class="recognizer-person" role="option" data-recognizer-option="${esc(row.id)}">${esc(recognizerRowLabel(row))}</button>`).join(''):'<div class="recognizer-empty">暂无可选人员</div>';if(specialCode){menu.innerHTML=personButtons(rows);}else{menu.innerHTML=recognizerGroups(rows).map(group=>`<section class="recognizer-group"><button type="button" class="recognizer-group-toggle" aria-expanded="false">${esc(group.label)}<span aria-hidden="true">▸</span></button><div class="recognizer-group-list" hidden>${personButtons(group.rows)}</div></section>`).join('');menu.querySelectorAll('.recognizer-group-toggle').forEach(toggle=>toggle.onclick=()=>{const list=toggle.nextElementSibling,isOpen=!list.hidden;menu.querySelectorAll('.recognizer-group-list').forEach(other=>{other.hidden=true;other.previousElementSibling.setAttribute('aria-expanded','false');other.previousElementSibling.lastElementChild.textContent='▸';});if(!isOpen){list.hidden=false;toggle.setAttribute('aria-expanded','true');toggle.lastElementChild.textContent='▾';}});}menu.querySelectorAll('[data-recognizer-option]').forEach(button=>{button.setAttribute('aria-selected',String(button.dataset.recognizerOption===recognizer.value));button.onclick=()=>choose(button.dataset.recognizerOption);});trigger.onclick=()=>{if(menu.hidden){menu.hidden=false;trigger.setAttribute('aria-expanded','true');}else closeMenu();};trigger.onkeydown=event=>{if(event.key==='Escape'){closeMenu();return;}if(event.key==='Enter'||event.key===' '){event.preventDefault();trigger.click();}};recognizer.onchange=()=>{const r=rows.find(x=>String(x.id)===recognizer.value);syncTrigger();document.getElementById('scoreHint').textContent=r?(specialCode?`${r.name}固定 ${fmt(r.score)} 分${selectedType.monthly_limit?`；每名员工每月限${selectedType.monthly_limit}次`:''}`:`${r.group_label} · 本次认可分值：${fmt(r.score)} 分`):(reissue&&!reissue.poc_period_type?'当前签卡人不可用，请重新选择签卡人。':'分值按认可人当日角色及接收人本职自动计算');};recognizer.onchange();}
    // 快速切换日期时只采用最后一次请求的结果，避免较早返回的旧名单覆盖新名单。
    let recognizerRequest=0;
    async function loadRecognizers(circleId,dateValue=recognitionDate?.value){const requestId=++recognizerRequest;recognizerRows=[];recognizer.innerHTML='<option value="">正在加载…</option>';const params=new URLSearchParams({attraction_id:circleId});if(dateValue)params.set('recognition_date',dateValue);const creditedScope=(selfMode?state.me.base_role_code==='SUPERVISOR':supervisorTarget)?'supervisor':'frontline';const [rows,types]=await Promise.all([api('/api/recognizers?'+params),api('/api/scoring/recognition-options?'+new URLSearchParams({scope:creditedScope,on_date:dateValue||today()}))]);if(requestId!==recognizerRequest||!request.isCurrent())return;recognizerRows=rows;recognitionTypes=types;const previous=recognitionType.value;recognitionType.innerHTML=opt(types.filter(row=>!row.dedicated_entry));if(previous)recognitionType.value=types.some(row=>String(row.id)===previous&&!row.dedicated_entry)?previous:'';renderRecognizerOptions();}
    recognitionType.onchange=()=>{if(recognizerRows.length)renderRecognizerOptions();};
    target?.addEventListener('change',()=>{const circleId=target.dataset.attractionId;if(circleId)loadRecognizers(circleId);else{++recognizerRequest;recognizerRows=[];recognizer.innerHTML='<option value="">请先选择员工</option>';const picker=recognizer.closest('[data-recognizer-picker]');picker.querySelector('[data-recognizer-value]').textContent='请先选择员工';picker.querySelector('.recognizer-menu').hidden=true;picker.querySelector('.recognizer-trigger').setAttribute('aria-expanded','false');}}); recognitionDate?.addEventListener('change',()=>{const circleId=target?.dataset.attractionId||state.me.attraction_id;if(circleId)loadRecognizers(circleId);}); if(!target&&state.me.attraction_id) await loadRecognizers(state.me.attraction_id);
    recognitionForm.onsubmit=async e=>{
      e.preventDefault();
      const form=e.target;
      if(!requireEmployeeSelection(form))return;
      if(!recognizer.value){
        submitError.show('请选择认可人');
        recognizer.closest('[data-recognizer-picker]').querySelector('.recognizer-trigger').focus();
        return;
      }
      await withSubmitLock(form,async()=>{
        try{
          const data=recognitionSubmissionData(form,imageRequired);
          if(managerRecognition){
            data.set('active_recognition','true');
            if(reissue&&!reissue.poc_period_type)data.set('reissue_of_id',String(reissue.id));
          }
          requireSubmittedDate(data,recognitionDate,'认可日期');
          let result;
          for(;;){
            try{result=await sendRecognitionImage('/api/recognitions',data);break;}
            catch(error){
              const token=error?.detail?.same_day_duplicate_token;
              if(error?.detail?.code!=='SAME_DAY_RECOGNITION_DUPLICATE'||!token||token===data.get('same_day_duplicate_token'))throw error;
              if(!request.isCurrent()||!await confirmSameDayRecognition(error,'今日已有同类登记')||!request.isCurrent())return;
              data.set('same_day_duplicate_confirmed','true');
              data.set('same_day_duplicate_token',token);
            }
          }
          submitError.clear();
          clearSubmissionKey(form);
          if(reissue&&!reissue.poc_period_type){clearReissue();if(request.isCurrent())renderRecognizerOptions();}
          if(!request.isCurrent()){toast('认可已提交');return;}
          if(!showPerformanceRegistrationFeedback('recognition',result))showRecognitionEncouragement(result?.encouragement_options);
          form.querySelector('[name=content]').value='';
          photo.reset();
        }catch(error){if(request.isCurrent())submitError.show(recognitionImageFailureMessage(error)||error.message);}
      });
    };
  }
  if(!request.isCurrent())return;
  const pocForm=document.getElementById('pocRecognitionForm');
  bindPocBatch(app.querySelector('[data-poc-batch-form]'));
  if(pocForm){
    const submitError=scopedErrorToast();
    registerPageCleanup(submitError.clear);
    pocForm.onsubmit=async event=>{
      event.preventDefault();
      if(!requireEmployeeSelection(pocForm))return;
      await withSubmitLock(pocForm,async()=>{
        try{
          const data=submissionData(pocForm);
          if(reissue?.poc_period_type)data.set('reissue_of_id',String(reissue.id));
          requireSubmittedDate(data,pocForm.querySelector('[name=recognition_date]'),'认可日期');
          const out=await api('/api/recognitions/poc',{method:'POST',body:data});
          submitError.clear();
          clearSubmissionKey(pocForm);
          if(reissue?.poc_period_type)clearReissue();
          if(!request.isCurrent()){toast('POC特别贡献已登记并计分');return;}
          if(!showPerformanceRegistrationFeedback('recognition',out))toast('POC特别贡献已登记并计分');
          pocForm.reset();
          pocForm.querySelector('[name=employee_id]').value='';
          pocForm.querySelector('.employee-selected').hidden=true;
          pocForm.querySelector('[data-employee-search]').value='';
        }catch(error){if(request.isCurrent())submitError.show(error.message);}
      });
    };
  }
  if(reissue){
    const form=reissue.poc_period_type?pocForm:managerRecognition?recognitionForm:null;
    if(form){
      const notice=document.createElement('div');
      notice.className='notice';
      notice.dataset.reissueNotice='';
      notice.innerHTML=`<p><strong>重新发卡</strong> · 原签卡已撤回。请核对被认可人和内容后提交。</p><button type="button" class="secondary">退出更正</button>`;
      notice.querySelector('button').onclick=()=>{clearReissue();void renderRegister();};
      form.before(notice);
      const values=reissue.poc_period_type
        ? {recognition_date:reissue.recognition_date,poc_period_type:reissue.poc_period_type,points:reissue.points,poc_reason:reissue.poc_reason}
        : {recognition_date:reissue.recognition_date,recognition_type_id:reissue.recognition_type_id,occurred_attraction_id:reissue.occurred_attraction_id,content:reissue.content};
      Object.entries(values).forEach(([name,value])=>{form.elements.namedItem(name).value=String(value??'');});
      const employeeSearch=form.querySelector('[data-employee-search]');
      employeeSearch.value=reissue.employee_no;
      employeeSearch.dispatchEvent(new Event('input'));
      employeeSearch.focus();
    }
  }
  if(document.getElementById('deductionForm')){bindDeductionUpgradeHint();bindDeductionV2244();}
}

function selfRecognitionBatchItems(cards){
  return cards.map((card,i)=>{
    if(card._isLoading())throw new Error(`第${i+1}条：认可人正在加载，请稍后提交`);
    const item={};
    ['recognition_date','recognition_type_id','content','occurred_attraction_id','recognizer_employee_id'].forEach(name=>{
      const input=card.querySelector(`[name="${name}"]`);
      item[name]=name==='recognition_date'?submittedDateValue(input):input.value.trim();
      if(!item[name])throw new Error(`第${i+1}条：请完整填写登记信息`);
    });
    if(card.dataset.duplicateConfirmedPayload===JSON.stringify(item)&&card.dataset.duplicateConfirmedToken){
      item.same_day_duplicate_confirmed=true;
      item.same_day_duplicate_token=card.dataset.duplicateConfirmedToken;
    }
    return item;
  });
}

async function bindSelfRecognitionBatch(form,imageField){
  const page=captureViewContext(form);
  form.innerHTML=`<p class="field-hint">默认登记1条，最多5条。照片在本批共用，内容单独填写；可沿用上一条选择，请逐条核对后提交。</p>${imageField}<div class="section-gap" data-batch-entries></div><div class="action-row"><button type="button" class="secondary" data-batch-add>＋新增一条</button><span data-batch-count></span></div><div class="registration-reuse"><button type="button" class="secondary" data-batch-reuse disabled>沿用上一条选择</button><small>仅沿用日期、类型、景点和签卡人；内容须重新填写。</small></div><div class="form-sticky-actions"><button type="submit" class="primary" data-batch-submit>提交认可</button></div>`;
  const container=form.querySelector('[data-batch-entries]'),add=form.querySelector('[data-batch-add]'),submit=form.querySelector('[data-batch-submit]');
  const photo=bindRecognitionPhoto(form,{batch:true});
  const closeOtherPickers=event=>form.querySelectorAll('[data-batch-recognizer][open]').forEach(picker=>{if(!picker.contains(event.target))picker.open=false;});
  document.addEventListener('click',closeOtherPickers);
  registerPageCleanup(()=>document.removeEventListener('click',closeOtherPickers));
  let sequence=0,lastSubmittedChoice=null;
  const reuse=form.querySelector('[data-batch-reuse]');
  const choices=card=>Object.fromEntries(['recognition_date','recognition_type_id','occurred_attraction_id','recognizer_employee_id'].map(name=>[name,name==='recognition_date'?submittedDateValue(card.querySelector(`[name="${name}"]`)):card.querySelector(`[name="${name}"]`).value]));
  reuse.onclick=async()=>{const last=container.lastElementChild;if(last?._isLoading?.()){toast('签卡人正在加载，请稍候');return;}const seed=container.children.length>1||!lastSubmittedChoice?choices(last):lastSubmittedChoice;if(container.children.length===1&&lastSubmittedChoice&&!last.querySelector('[name=content]').value.trim()){await last._reuse(seed);}else await append(seed);};
  function update(){const cards=[...container.children];cards.forEach((card,i)=>{card.querySelector('[data-entry-title]').textContent=`登记 ${i+1}`;card.querySelector('[data-entry-remove]').disabled=cards.length===1;});form.querySelector('[data-batch-count]').textContent=`${cards.length}/5 条`;add.disabled=cards.length>=5;reuse.disabled=cards.length>=5;submit.textContent=cards.length===1?'提交认可':`提交 ${cards.length} 条认可`;}
  async function append(seed=null){
    if(container.children.length>=5||form.dataset.batchSubmitting)return;
    const id=++sequence,card=document.createElement('fieldset');card.className='form-stack';card.dataset.batchEntry=String(id);
    card.innerHTML=`<legend data-entry-title></legend><button type="button" class="secondary" data-entry-remove>删除此条</button><div class="grid two"><label>认可日期<input name="recognition_date" type="date" value="${today()}" required></label><label>认可类型<select name="recognition_type_id" required>${opt((state.options.recognition_types||[]).filter(row=>!row.dedicated_entry))}</select></label></div><label>认可内容<input name="content" maxlength="20" required placeholder="请输入20字以内的认可内容"></label><div class="grid two"><label>发生景点<select name="occurred_attraction_id" required><option value="">请选择</option>${opt(state.options.recognition_venues||[])}</select></label><label>认可人 / 签卡人<select name="recognizer_employee_id" required><option value="">正在加载…</option></select></label></div><span class="field-hint" data-entry-score>分值按认可人当日角色自动计算</span>`;
    if(seed)for(const name of ['recognition_date','recognition_type_id','occurred_attraction_id']){const input=card.querySelector(`[name="${name}"]`);input.value=seed[name]??'';}
    container.append(card);bindDateSubmissionFallbacks(card);update();
    const dateInput=card.querySelector('[name=recognition_date]'),type=card.querySelector('[name=recognition_type_id]'),recognizer=card.querySelector('[name=recognizer_employee_id]'),hint=card.querySelector('[data-entry-score]');let rows=[],candidates=[],recognitionTypes=state.options.recognition_types,requestVersion=0,loading=false;
    // Keep the original select as the serialization and validation owner.
    // Native optgroup menus cannot collapse on iOS, so expose grouped details.
    recognizer.classList.add('recognizer-native-select');recognizer.tabIndex=-1;recognizer.setAttribute('aria-hidden','true');
    const picker=document.createElement('details');picker.className='batch-recognizer-picker';picker.dataset.batchRecognizer=String(id);
    picker.innerHTML='<summary><span data-batch-recognizer-value>正在加载…</span><span class="batch-recognizer-chevron" aria-hidden="true">⌄</span></summary><div class="batch-recognizer-menu"></div>';
    recognizer.after(picker);
    const pickerSummary=picker.querySelector('summary'),pickerValue=picker.querySelector('[data-batch-recognizer-value]'),pickerMenu=picker.querySelector('.batch-recognizer-menu');
    const keepPickerVisible=()=>requestAnimationFrame(()=>{
      if(!picker.open||!card.isConnected||!page.isCurrent())return;
      const top=(document.querySelector('.app-topbar')?.getBoundingClientRect().bottom||0)+10;
      let bottom=innerHeight-12;
      [document.getElementById('tabs'),form.querySelector('.form-sticky-actions')].forEach(node=>{if(!node)return;const r=node.getBoundingClientRect();if(r.width&&r.top>top&&r.bottom<=innerHeight+1)bottom=Math.min(bottom,r.top-10);});
      const r=picker.getBoundingClientRect();if(r.top<top||r.bottom>bottom)window.scrollBy(0,r.top-top);
    });
    picker.addEventListener('toggle',event=>{if(event.target===picker&&picker.open)keepPickerVisible();});
    pickerSummary.onclick=event=>{if(loading||form.dataset.batchSubmitting)event.preventDefault();};
    picker.onkeydown=event=>{if(event.key==='Escape'){event.preventDefault();picker.open=false;pickerSummary.focus();}};
    recognizer.oninvalid=event=>{event.preventDefault();if(!loading){picker.open=true;pickerSummary.focus();}};
    function renderPicker(candidates,special){
      picker.open=false;
      const people=items=>items.map(row=>`<button type="button" class="batch-recognizer-person" data-batch-recognizer-option="${esc(row.id)}" aria-pressed="false">${esc(`${row.name} · ${row.role_name} · ${fmt(row.score)}分`)}</button>`).join('');
      pickerMenu.innerHTML=special?people(candidates):batchRecognizerGroups(candidates).map(group=>`<details class="batch-recognizer-group"><summary>${esc(group.label)}<span class="batch-recognizer-chevron" aria-hidden="true">⌄</span></summary><div>${people(group.rows)}</div></details>`).join('');
      if(!candidates.length)pickerMenu.innerHTML='<p class="field-hint">当前日期暂无可选签卡人</p>';
      pickerMenu.querySelectorAll('.batch-recognizer-group').forEach(group=>group.addEventListener('toggle',()=>{if(group.open){pickerMenu.querySelectorAll('.batch-recognizer-group').forEach(other=>{if(other!==group)other.open=false;});keepPickerVisible();}}));
      pickerMenu.querySelectorAll('[data-batch-recognizer-option]').forEach(button=>button.onclick=()=>{
        recognizer.value=button.dataset.batchRecognizerOption;
        recognizer.dispatchEvent(new Event('change',{bubbles:true}));
        picker.open=false;pickerMenu.querySelectorAll('.batch-recognizer-group').forEach(group=>{group.open=false;});pickerSummary.focus();
      });
    }
    card.querySelector('[data-entry-remove]').onclick=()=>{if(container.children.length>1&&!form.dataset.batchSubmitting){card.remove();update();}};
    function options(){const selectedType=recognitionTypes.find(x=>String(x.id)===type.value),special=selectedType?.fixed_score!=null?selectedType.code:null;candidates=rows.filter(x=>special?String(x.id)===`special:${special}`:!x.special&&x.id!==state.me.id).map(x=>special?({...x,score:selectedType.fixed_score,name:selectedType.name}):x);recognizer.innerHTML='<option value="">请选择</option>'+(special?opt(candidates,'id',x=>`${x.name} · ${x.role_name} · ${fmt(x.score)}分`):groupedRecognizerOptions(candidates));if(special&&candidates.length)recognizer.value=String(candidates[0].id);renderPicker(candidates,special);score();}
    function score(){const row=candidates.find(x=>String(x.id)===recognizer.value);hint.textContent=row?`${row.name} · 当日分值：${fmt(row.score)}分`:'分值按认可人当日角色及接收人本职自动计算';pickerValue.textContent=row?`${row.name} · ${row.role_name} · ${fmt(row.score)}分`:'请选择';pickerMenu.querySelectorAll('[data-batch-recognizer-option]').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.batchRecognizerOption===recognizer.value)));}
    async function load(){const version=++requestVersion;loading=true;picker.open=false;picker.setAttribute('aria-busy','true');pickerValue.textContent='正在加载…';recognizer.innerHTML='<option value="">正在加载…</option>';hint.textContent='正在获取当日认可人…';try{const value=submittedDateValue(dateInput);if(!value)throw new Error('请填写有效认可日期');const [result,types]=await Promise.all([api('/api/recognizers?'+new URLSearchParams({attraction_id:state.me.attraction_id,recognition_date:value})),api('/api/scoring/recognition-options?'+new URLSearchParams({scope:'frontline',on_date:value}))]);if(version!==requestVersion||!card.isConnected||!page.isCurrent())return;rows=result;recognitionTypes=types;const previousType=type.value;type.innerHTML=opt(types.filter(row=>!row.dedicated_entry));if(previousType)type.value=types.some(row=>String(row.id)===previousType&&!row.dedicated_entry)?previousType:'';options();}catch(error){if(version!==requestVersion||!page.isCurrent())return;rows=[];recognizer.innerHTML='<option value="">请选择日期后重试</option>';pickerMenu.innerHTML='';pickerValue.textContent='请选择日期后重试';hint.textContent=error.message||'认可人加载失败，请重新选择日期';}finally{if(version===requestVersion){loading=false;picker.removeAttribute('aria-busy');}}}
    dateInput.addEventListener('change',load);type.onchange=options;recognizer.onchange=score;card._isLoading=()=>loading;await load();
    card._reuse=async value=>{for(const name of ['recognition_date','recognition_type_id','occurred_attraction_id'])card.querySelector(`[name="${name}"]`).value=value[name]||'';dateInput.dataset.submitDate=value.recognition_date||'';delete dateInput.dataset.submitDateCleared;await load();if([...recognizer.options].some(option=>option.value===value.recognizer_employee_id)){recognizer.value=value.recognizer_employee_id;score();}card.querySelector('[name=content]').focus();};
    if(seed&&[...recognizer.options].some(option=>option.value===seed.recognizer_employee_id)){recognizer.value=seed.recognizer_employee_id;score();}
    if(seed)card.querySelector('[name=content]').focus();
  }
  add.onclick=()=>append();await append();
  form.onsubmit=async event=>{
    event.preventDefault();if(form.dataset.batchSubmitting)return;
    try{
      if(!form.reportValidity())return;
      const cards=[...container.children],items=selfRecognitionBatchItems(cards);
      const file=readableEvidenceFile(form);if(!file)throw new Error(recognitionImageIssueMessage(form));
      if(!form.dataset.submissionKey)form.dataset.submissionKey=newSubmissionKey();
      const controls=[...form.querySelectorAll('input,select,button')],disabled=controls.map(x=>x.disabled);form.dataset.batchSubmitting='true';controls.forEach(x=>{x.disabled=true;});submit.textContent=`正在提交 ${items.length} 条…`;
      try{
        let result;
        for(;;){
          const data=new FormData();
          data.set('entries',JSON.stringify(items));
          appendRecognitionImage(data,file);
          data.set('idempotency_key',form.dataset.submissionKey);
          try{result=await sendRecognitionImage('/api/recognitions/batch',data);break;}
          catch(error){
            if(error?.detail?.code!=='SAME_DAY_RECOGNITION_DUPLICATE')throw error;
            const index=Number(error.detail.entry_index)-1,token=error.detail.same_day_duplicate_token;
            const item=items[index];
            if(!item||!token||token===item.same_day_duplicate_token)throw error;
            if(!page.isCurrent()||!await confirmSameDayRecognition(error,'同类认可登记确认')||!page.isCurrent())return;
            const {same_day_duplicate_confirmed,same_day_duplicate_token,...fields}=item;
            cards[index].dataset.duplicateConfirmedPayload=JSON.stringify(fields);
            cards[index].dataset.duplicateConfirmedToken=token;
            items[index]={...fields,same_day_duplicate_confirmed:true,same_day_duplicate_token:token};
          }
        }
        lastSubmittedChoice=choices(cards[cards.length-1]);clearSubmissionKey(form);if(!page.isCurrent()){toast('认可已提交');return;}container.innerHTML='';photo.reset();const encouragement=recognitionEncouragement(result.encouragement_options);toast(`已提交 ${result.records.length} 条认可，等待逐条复核${encouragement?'\n'+encouragement:''}`,false,0,'encouragement');
      }finally{delete form.dataset.batchSubmitting;controls.forEach((x,i)=>{x.disabled=disabled[i];});if(!container.children.length)await append();update();}
    }catch(error){if([400,403,409,413,422].includes(error.status)&&error.detail?.code!=='IDEMPOTENCY_PAYLOAD_CONFLICT')clearSubmissionKey(form,true);toast(recognitionImageFailureMessage(error)||error.message||'提交失败，已保留填写内容',true);}
  };
}

export { renderRegister, selfRecognitionBatchItems };
