// Employee search and target-scope selection.
import { api } from './api.js';
import { captureViewContext } from './context.js';
import { esc } from './format.js';
import { opt } from './records.js';
import { app, has, state } from './state.js';
import { toast } from './toast.js';

function employeePicker(label,key,usage,searchHint='输入姓名或工号查找全部在职CM/TR',endpoint='',targetScope=''){
  const registration=['recognition','deduction'].includes(usage)&&has('HR_PERFORMANCE_REGISTER')?state.options.performance_registration:null;
  const circles=registration?.employee_circles||state.options.employee_circles||state.options.attractions||[];
  const supervisorScope=targetScope==='supervisor';
  const global=Boolean(registration)||supervisorScope||['loa','sta','password_reset','absence_backup','activity_points_manual'].includes(usage)||(['SUPERVISOR','TA_GSM','GSM'].includes(state.me.role_code)&&['deduction','attendance'].includes(usage));
  const pinyin=!endpoint&&!targetScope&&['recognition','deduction','attendance'].includes(usage);
  const hint=supervisorScope?'可搜索范围：全部景点圈在职主管，不含代理TA GSM期间的主管（必须输入姓名或员工号）':['loa','absence_backup'].includes(usage)?'可搜索范围：全部景点圈在职员工（必须输入姓名或员工号）':usage==='sta'?'可搜索范围：本景点圈在职员工（必须输入姓名或员工号）':usage==='password_reset'?'请输入姓名或工号搜索可重置密码的员工':usage==='activity_points_manual'?searchHint:global?'可搜索范围：全部景点圈在职CM/TR（必须输入姓名或员工号）':searchHint;
  const guidance=pinyin
    ? (global?'可搜索全部景点圈在职CM/TR，须输入关键词。':'')+'可按姓名、工号、全拼或拼音首字母查找，拼音至少输入两个字母。'
    : hint;
  const empty=pinyin?'没有找到符合条件的在职CM/TR':`没有找到符合条件的${hint.replace('输入姓名或工号查找','')}`;
  return `<div class="employee-picker" data-employee-picker data-target-scope="${esc(targetScope)}" data-global-search="${global?'1':'0'}" data-employee-endpoint="${esc(endpoint)}" data-usage="${esc(usage)}" data-search-hint="${esc(guidance)}" data-empty-label="${esc(empty)}"><span class="employee-picker-label">${esc(label)}</span><div class="employee-picker-filters"><label>员工景点圈<select data-employee-attraction><option value="">全部景点圈</option>${opt(circles)}</select></label><label>搜索员工<input id="${key}Search" data-employee-search autocomplete="off" inputmode="search" placeholder="${pinyin?'姓名、工号或拼音':'输入姓名或工号'}"></label></div><input type="hidden" name="employee_id" id="${key}Value"><div id="${key}Results" class="employee-search-results" hidden></div><div id="${key}Selected" class="employee-selected" hidden></div><span id="${key}Hint" class="field-hint">${esc(guidance)}</span></div>`;
}

function circleTransferEmployeePicker(){const scope=state.me.role_code==='HR_CIRCLE'?`可搜索范围：${state.me.attraction_name||'所属'}景点圈的在职CM/TR`:'可搜索范围：全部景点圈的在职CM/TR';return `<div class="employee-picker" data-employee-picker data-usage="circle_transfer" data-search-hint="输入姓名或工号查找可调动员工"><span class="employee-picker-label">员工</span><div class="employee-picker-filters"><label>搜索员工<input id="circleTransferEmployeeSearch" data-employee-search autocomplete="off" inputmode="search" placeholder="输入姓名或工号"><small class="field-hint employee-search-scope">${esc(scope)}</small></label></div><input type="hidden" name="employee_id" id="circleTransferEmployeeValue"><div id="circleTransferEmployeeResults" class="employee-search-results" hidden></div><div id="circleTransferEmployeeSelected" class="employee-selected" hidden></div><span id="circleTransferEmployeeHint" class="field-hint">输入姓名或工号查找可调动员工</span></div>`;}

function bindEmployeeSearches(root){
  const page=captureViewContext();
  root.querySelectorAll('[data-employee-picker]').forEach(picker=>{
    const input=picker.querySelector('[data-employee-search]'),attraction=picker.querySelector('[data-employee-attraction]'),target=picker.querySelector('[name=employee_id]'),results=picker.querySelector('.employee-search-results'),selected=picker.querySelector('.employee-selected'),hint=picker.querySelector(`#${input.id.replace('Search','Hint')}`)||picker.querySelector('.field-hint'),usage=picker.dataset.usage,periodType=usage==='sta'?'STA':'LOA',endpoint=picker.dataset.employeeEndpoint,searchHint=picker.dataset.searchHint||'输入姓名或工号查找全部在职CM/TR',emptyLabel=picker.dataset.emptyLabel||'没有找到符合条件的在职CM/TR',globalSearch=picker.dataset.globalSearch==='1';
    let timer=null,controller=null,sequence=0,composing=false;
    if(state.me.attraction_id&&attraction&&!globalSearch)attraction.value=String(state.me.attraction_id);
    const clearSelected=()=>{target.value='';delete target.dataset.attractionId;delete target.dataset.isIntern;delete target.dataset.dutyRoleCode;delete target.dataset.loaActive;delete target.dataset.loaPeriodId;delete target.dataset.loaStartsOn;delete target.dataset.loaEndsOn;target.dispatchEvent(new Event('change'));selected.hidden=true;selected.innerHTML='';input.readOnly=false;};
    const closeResults=()=>{results.hidden=true;results.innerHTML='';};
    const choose=row=>{target.value=String(row.id);target.dataset.attractionId=String(row.attraction_id||'');if(usage==='deduction')target.dataset.isIntern=row.is_intern?'1':'';target.dataset.dutyRoleCode=row.duty_role_code||'';target.dataset.loaActive=row.loa_active?'1':'';target.dataset.loaPeriodId=row.loa_period_id||'';target.dataset.loaStartsOn=row.loa_starts_on||'';target.dataset.loaEndsOn=row.loa_ends_on||'';target.dispatchEvent(new Event('change'));input.value=`${row.name} · ${row.employee_no}`;input.readOnly=true;closeResults();const loaNote=row.loa_active?` · ${periodType}：${esc(row.loa_starts_on)}${row.loa_ends_on?` 至 ${esc(row.loa_ends_on)}`:' 起'}`:'';selected.innerHTML=`<div><strong>${esc(row.name)}</strong><span class="badge">${esc(row.role_name)}</span><small>${esc(row.employee_no)} · ${esc(row.attraction_name||'未分配景点圈')}${row.group_name?` · ${esc(row.group_name)}`:''}${loaNote}</small></div><button type="button" class="secondary" data-employee-clear>重新选择</button>`;selected.hidden=false;selected.querySelector('[data-employee-clear]').onclick=()=>{clearSelected();input.value='';closeResults();hint.textContent=searchHint;input.focus();};hint.textContent=row.loa_active?(row.loa_ends_on?`该员工当前处于${periodType}，至 ${row.loa_ends_on}。`:`该员工已进入${periodType}：${row.loa_starts_on}，请填写结束日期。`):'已选择员工';};
    const renderRows=data=>{const rows=data.items||[];if(!rows.length){results.innerHTML=`<div class="employee-search-empty">${esc(emptyLabel)}</div>`;results.hidden=false;hint.textContent='没有匹配员工';return;}results.innerHTML=rows.map((row,index)=>`<button type="button" class="employee-search-result" data-result-index="${index}"><span><strong>${esc(row.name)}</strong><em>${esc(row.role_name)}${row.loa_active?` · ${periodType}`:''}</em></span><small>${esc(row.employee_no)} · ${esc(row.attraction_name||'未分配景点圈')}${row.group_name?` · ${esc(row.group_name)}`:''}${row.loa_active?` · ${periodType}：${esc(row.loa_starts_on)}${row.loa_ends_on?` 至 ${esc(row.loa_ends_on)}`:' 起'}`:''}</small></button>`).join('');results.hidden=false;results.querySelectorAll('[data-result-index]').forEach(button=>button.onclick=()=>choose(rows[Number(button.dataset.resultIndex)]));hint.textContent=data.total>rows.length?`找到${data.total}名，显示前${rows.length}名，请继续输入缩小范围`:`找到${data.total}名员工`;};
    const search=async()=>{
      const requestId=sequence,keyword=input.value.trim();
      if(!keyword||composing||!page.isCurrent()||!app.contains(picker))return;
      controller=new AbortController();
      results.innerHTML='<div class="employee-search-empty">正在搜索…</div>';
      results.hidden=false;
      hint.textContent='正在搜索';
      const qs=new URLSearchParams({keyword,limit:'30'});
      if(!endpoint)qs.set('usage',usage);
      if(picker.dataset.targetScope)qs.set('scope',picker.dataset.targetScope);
      if(attraction?.value)qs.set('attraction_id',attraction.value);
      const current=()=>requestId===sequence&&page.isCurrent()&&app.contains(picker);
      try{
        const data=await api((endpoint||'/api/employee-targets')+'?'+qs,{signal:controller.signal});
        if(current())renderRows(data);
      }catch(error){
        if(error.name!=='AbortError'&&current()){
          closeResults();
          hint.textContent='搜索失败，请稍后重试';
          toast(error.message,true);
        }
      }
    };
    const schedule=event=>{
      // Invalidate immediately, including during the debounce and IME composition.
      ++sequence;
      clearTimeout(timer);
      controller?.abort();
      closeResults();
      clearSelected();
      hint.textContent=searchHint;
      if(!composing&&!event?.isComposing&&input.value.trim())timer=setTimeout(search,120);
    };
    input.addEventListener('compositionstart',()=>{composing=true;schedule();});
    input.addEventListener('compositionend',()=>{composing=false;schedule();});
    input.addEventListener('input',schedule);
    attraction?.addEventListener('change',()=>{
      if(target.value)input.value='';
      schedule();
    });
  });
}

function requireEmployeeSelection(form){const target=form.querySelector('[name=employee_id]');if(!target||target.value)return true;toast('请先搜索并选择员工',true);form.querySelector('[data-employee-search]')?.focus();return false;}

export { bindEmployeeSearches, circleTransferEmployeePicker, employeePicker, requireEmployeeSelection };
