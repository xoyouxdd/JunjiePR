// Employee organization, identity editing, account status, workbook import and employee-number change.
import { api, json } from './api.js';
import { beginViewRequest, captureViewContext, registerPageCleanup } from './context.js';
import { confirmModal, formModal, showSaveWarnings } from './dialogs.js';
import { employeeNumber, esc, portalPath, today } from './format.js';
import { gotoTab } from './navigation.js';
import { opt } from './records.js';
import { app, state } from './state.js';
import { toast } from './toast.js';
import { avatarMarkup, bindDirectoryAvatars } from './avatars.js';
import { bindEmployeeAccountChanges, employeeAccountChangesPanel, reviewNewEmployee } from './hr-account-changes.js';

import {bindGrant,granted} from './admin-accounts.js';
const HR_DUTY_ROLE_CODES=['TA_SUPERVISOR','TA_GSM'];

// 本职可叠加的代理职务：CM/TR → TA主管，主管 → TA GSM。
const HR_DUTY_FOR_BASE={CM:'TA_SUPERVISOR',TR:'TA_SUPERVISOR',SUPERVISOR:'TA_GSM'};

function hrTag(html,tone=''){return `<span class="org-tag ${tone}">${html}</span>`;}

// 组名在本景点圈内去掉圈名显示（热力追踪A组 → A组）；HR改过的名字原样显示。
function hrGroupShortName(group,circleName=''){return circleName&&group.name.startsWith(circleName)&&group.name.length>circleName.length?group.name.slice(circleName.length):group.name;}

// 负责人说明：两位都有就都写，只有一位写一位，都没有写“无负责人”。
function hrGroupLeaderText(group){return [group.formal_leader?`主管 ${group.formal_leader.name}`:'',group.acting_leader?`代理主管 ${group.acting_leader.name}`:''].filter(Boolean).join(' · ')||'无负责人';}

function hrLeaderTags(formal,acting){if(!formal&&!acting)return hrTag('无负责人 · 签卡暂无人复核','warn');return `${formal?hrTag(`<b>主管</b>${esc(formal.name)}`):hrTag('未设置主管','warn')}${acting?hrTag(`<b>代理主管</b>${esc(acting.name)}`,'accent'):''}`;}

function hrIdentityTags(employee){
  if(HR_DUTY_ROLE_CODES.includes(employee.base_role_code))return `${hrTag(esc(employee.base_role_name||employee.role_name))}${hrTag('旧记录：请确认本职','warn')}`;
  return `${hrTag(esc(employee.base_role_name||employee.role_name||'未配置'))}${employee.duty_role_code?hrTag(`代理${esc(employee.duty_role_name)}`,'accent'):''}`;
}

function hrTypeCell(employee){
  const type=employee.employee_type||'';
  if(!type)return '<span class="not-applicable">未填写</span>';
  return `<strong>${esc(type)} · ${type.toLowerCase()==='intern'?'实习生':'正式工'}</strong>${type.toLowerCase()==='intern'?`<small>实习结束：${esc(employee.internship_ends_on||'未设置')}</small>`:''}`;
}

function hrTypeFields(employee={},key='create'){
  return `<label class="hr-create-type">员工Type（选填）<input name="employee_type" list="hrTypes-${key}" maxlength="80" value="${esc(employee.employee_type||'')}" placeholder="如 Intern、Comp28、Comp40"><datalist id="hrTypes-${key}"><option value="Intern"><option value="Comp28"><option value="Comp40"></datalist><span class="field-hint" data-type-hint>Intern为实习生，其他非空Type为正式工；不改变角色权限。</span></label><label class="hr-create-intern-end" data-intern-date ${employee.employee_type?.toLowerCase()==='intern'?'':'hidden'}>实习结束日期（选填）<input name="internship_ends_on" type="date" value="${esc(employee.internship_ends_on||'')}"><span class="field-hint">到期当天有效，次日起自动停用；连续停用满3天可删除。</span></label>`;
}

function bindHrTypeFields(form){
  const input=form.elements.employee_type,end=form.elements.internship_ends_on,field=form.querySelector('[data-intern-date]');
  const sync=()=>{const intern=input.value.trim().toLowerCase()==='intern';field.hidden=!intern;if(!intern&&end.value){end.value='';form.querySelector('[data-type-hint]').textContent='已清空实习结束日期，不再按实习期限自动停用；已停用账号保持停用。';}};
  input.addEventListener('input',sync);sync();
}

function expiredInternForm(form){
  const parts=Object.fromEntries(new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date()).map(p=>[p.type,p.value]));
  const day=`${parts.year}-${parts.month}-${parts.day}`;
  return form.elements.employee_type.value.trim().toLowerCase()==='intern'&&form.elements.internship_ends_on.value&&form.elements.internship_ends_on.value<day;
}

function hrDisplayStatus(employee){
  if(employee.account_deleted_at)return 'deleted';
  if(employee.account_enabled===false)return 'disabled';
  return employee.employment_status||'active';
}

function hrStatusCell(employee){
  const status=hrDisplayStatus(employee);
  if(status==='deleted')return hrTag('已删除·留档','muted');
  if(status==='disabled')return hrTag('停用','muted');
  if(status==='loa')return hrTag('LOA','warn');
  if(status==='terminated')return hrTag('待删除','muted');
  return '在职';
}

function hrEditable(employee){return employee.base_role_code!=='ADMIN'&&['edit','status','delete','groups'].some(granted)&&!employee.account_deleted_at&&state.options.roles.some(role=>role.code===employee.role_code);}

function hrPersonHead(groupLabel){return `<div class="hr-person-row hr-person-head" aria-hidden="true"><span>员工</span><span>角色</span><span>Type／身份标识</span><span>${groupLabel}</span><span>状态</span><span></span></div>`;}

function hrPersonRow(employee,groupCell){
  return `<div class="hr-person-row" data-hr-person="${employee.id}" data-status="${esc(hrDisplayStatus(employee))}" data-search="${esc(`${employee.name} ${employee.employee_no}`.toLowerCase())}"><div class="hr-person-name">${avatarMarkup(employee.avatar_key,employee.name,{deferred:true})}<strong>${esc(employee.name)}</strong><small>${esc(employee.employee_no)}</small></div><div class="hr-person-identity">${hrIdentityTags(employee)}</div><div class="hr-person-type">${hrTypeCell(employee)}</div><div class="hr-person-group">${groupCell}</div><div class="hr-person-status">${hrStatusCell(employee)}</div><div class="hr-person-actions">${hrEditable(employee)?`<button type="button" class="secondary" data-hr-edit="${employee.id}">编辑</button>`:'<span class="not-applicable" title="仅最高管理员可编辑">只读</span>'}</div></div>`;
}

// 组员行唯一可直接修改的项目：所属小组。
function hrMemberGroupCell(employee,circle){
  const current=circle.groups.find(group=>group.id===employee.group_id);
  if(!hrEditable(employee)||!employee.is_active)return esc(current?hrGroupShortName(current,circle.name):'未分组');
  return `<select class="inline-select" data-hr-group-select="${employee.id}" data-original="${employee.group_id||''}" aria-label="${esc(employee.name)}的所属小组"><option value="">未分组</option>${circle.groups.map(group=>`<option value="${group.id}" ${group.id===employee.group_id?'selected':''}>${esc(`${hrGroupShortName(group,circle.name)}（${hrGroupLeaderText(group)}）`)}</option>`).join('')}</select>`;
}

function hrBlock(title,tags,rows,{groupLabel='小组',empty='暂无人员',link=false,collapsed=false,key=''}={}){
  const head=`<span class="hr-block-title">${title}</span>${tags}${link?'<button type="button" class="link-button" data-goto-groups>去小组管理 →</button>':''}`;
  const body=`${hrPersonHead(groupLabel)}${rows||`<div class="empty">${empty}</div>`}`;
  return collapsed?`<details class="hr-block" data-hr-block data-hr-key="${esc(key)}"><summary class="hr-block-head">${head}</summary>${body}</details>`:`<div class="hr-block" data-hr-block><div class="hr-block-head">${head}</div>${body}</div>`;
}

function hrCircleSection(circle){
  const count=value=>hrTag(`${value}人`,'plain');
  // 主管列表和各小组默认折叠（标题上保留负责人与人数），未分组保持展开方便分配。
  const idleSupervisors=circle.supervisors.filter(employee=>!employee.led_group_id).length;
  const supervisors=circle.supervisors.map(employee=>hrPersonRow(employee,employee.led_group_name?esc(employee.led_group_name):hrTag('暂未带组','warn'))).join('');
  const groups=circle.groups.map(group=>hrBlock(`<span title="${esc(group.name)}">${esc(hrGroupShortName(group,circle.name))}</span>`,`${hrLeaderTags(group.formal_leader,group.acting_leader)}${count(group.member_count)}`,group.members.map(employee=>hrPersonRow(employee,hrMemberGroupCell(employee,circle))).join(''),{empty:'暂无组员',link:true,collapsed:true,key:`group-${group.id}`})).join('');
  const unassigned=circle.unassigned.length?hrBlock('未分组',hrTag(`${circle.unassigned.length}人`,'warn'),circle.unassigned.map(employee=>hrPersonRow(employee,hrMemberGroupCell(employee,circle))).join('')):'';
  const managers=circle.managers.length?hrBlock('GSM及以上 / HR',count(circle.managers.length),circle.managers.map(employee=>hrPersonRow(employee,'—')).join(''),{groupLabel:'',collapsed:true}):'';
  const inactive=circle.inactive.length?hrBlock('待删除人员',count(circle.inactive.length),circle.inactive.map(employee=>hrPersonRow(employee,'—')).join(''),{groupLabel:'',collapsed:true}):'';
  const managerTags=`${circle.gsm_names.length?hrTag(`<b>景点GSM</b>${esc(circle.gsm_names.join('、'))}`):hrTag('未配置GSM','warn')}${circle.ta_gsm_names.length?hrTag(`<b>代理GSM</b>${esc(circle.ta_gsm_names.join('、'))}`,'accent'):''}`;
  return `<section class="hr-circle" data-hr-circle="${circle.id}"><header class="hr-circle-head"><h3>${esc(circle.name)}</h3>${managerTags}</header>${hrBlock('主管',`${count(circle.supervisors.length)}${idleSupervisors?hrTag(`暂未带组 ${idleSupervisors}人`,'warn'):''}`,supervisors,{groupLabel:'带组',empty:'暂无主管',collapsed:true,key:`supervisors-${circle.id}`})}${groups}${unassigned}${managers}${inactive}</section>`;
}

function hrOrganizationMarkup(organization){
  const circles=organization.circles||[],others=organization.others||[];
  const circleFilter=circles.length>1?`<label>景点圈<select id="hrCircleFilter"><option value="all">全部景点圈</option>${circles.map(circle=>`<option value="${circle.id}">${esc(circle.name)}</option>`).join('')}</select></label>`:'';
  const warnings=(organization.warnings||[]).map(row=>`<div class="notice warn hr-org-warning"><span>${esc(row.message)}。</span><button type="button" class="link-button" data-goto-groups>去小组管理安排 →</button></div>`).join('');
  const otherSection=others.length?`<section class="hr-circle" data-hr-circle="none"><header class="hr-circle-head"><h3>未归属景点圈</h3></header>${hrBlock('其他人员',hrTag(`${others.length}人`,'plain'),others.map(employee=>hrPersonRow(employee,'—')).join(''),{groupLabel:''})}</section>`:'';
  return `<div class="hr-filter hr-org-toolbar">${circleFilter}<label>搜索<input id="hrSearch" placeholder="搜索姓名或员工号"></label><label>人员状态<select id="hrStatusFilter"><option value="all">全部状态</option><option value="active">在职</option><option value="loa">LOA（长期病假）</option><option value="disabled">停用</option><option value="terminated">待删除</option></select></label></div>${warnings}<div id="hrOrgTree">${circles.map(hrCircleSection).join('')}${otherSection}</div>`;
}

function hrOrganizationPeople(organization){
  const people=new Map();
  (organization.circles||[]).forEach(circle=>{[...circle.supervisors,...circle.unassigned,...circle.managers,...circle.inactive,...circle.groups.flatMap(group=>group.members)].forEach(employee=>people.set(String(employee.id),employee))});
  (organization.others||[]).forEach(employee=>people.set(String(employee.id),employee));
  return people;
}

// 员工编辑弹窗：身份 / 归属 / 状态与账号。主管带组在小组管理设置。
function hrEditEmployee(employee,organization){const page=captureViewContext();
  const circles=organization.circles||[];
  const baseRoles=state.options.roles.filter(role=>!HR_DUTY_ROLE_CODES.includes(role.code));
  const legacy=HR_DUTY_ROLE_CODES.includes(employee.base_role_code);
  const originalBase=legacy?'':employee.base_role_code;
  const roleName=code=>(state.options.roles.find(role=>role.code===code)||{}).name||code;
  const account=employee.account_deleted_at?`<span class="badge danger" title="${esc(employee.account_deletion_reason||'员工与业务档案已保留')}">已删除·留档</span>`:`<select name="enabled"><option value="true" ${employee.account_enabled?'selected':''}>启用</option><option value="false" ${!employee.account_enabled?'selected':''}>停用</option></select>`;
  const archive=granted('delete')&&!employee.account_deleted_at&&employee.login_account&&!['HR_CIRCLE','HR_ADMIN','SYSTEM_ADMIN'].includes(employee.role_code)?`<button type="button" class="danger" data-delete-login-account ${employee.account_deletion_eligible?'':'disabled'} title="${esc(employee.account_deletion_reason||'先停用账号并保存，连续满3天后可删除')}">删除</button><p class="field-hint">${esc(employee.account_deletion_reason||'先停用账号并保存，连续满3天后可删除')}</p>`:'';
  const body=`<fieldset class="hr-edit-section"><legend>角色与身份标识</legend><label>本职<select name="base_role">${legacy?'<option value="">请选择本职</option>':''}${baseRoles.map(role=>`<option value="${role.code}" ${role.code===originalBase?'selected':''}>${esc(role.name)}</option>`).join('')}</select></label>${legacy?`<p class="field-hint legacy-duty-hint">旧记录：请选择本职（${employee.base_role_code==='TA_GSM'?'主管':'CM/TR'}）后保存，代理职务保留</p>`:''}<label>代理职务<select name="duty"></select></label><label data-duty-end>代理至<input name="role_ends_on" type="date" value="${esc(employee.duty_ends_on||'')}"></label><p class="field-hint" data-duty-hint></p>${hrTypeFields(employee,'edit')}</fieldset><fieldset class="hr-edit-section"><legend>归属</legend><label>景点圈<select name="attraction"><option value="">无</option>${state.options.attractions.map(attraction=>`<option value="${attraction.id}" ${attraction.id===employee.attraction_id?'selected':''}>${esc(attraction.name)}</option>`).join('')}</select></label><label data-group-field>所属小组<select name="group"></select></label><p class="field-hint" data-group-hint></p></fieldset><fieldset class="hr-edit-section"><legend>状态与账号</legend><label>人员状态<select name="employment_status"></select></label><label data-loa-field>LOA开始日期<input name="loa_start_date" type="date" value="${esc(employee.loa_start_date||today())}"></label><label>账号状态${account}</label>${archive}</fieldset><label>修改原因<input name="reason" maxlength="200" placeholder="选填，会写入审计"></label>`;
  return formModal(`编辑员工 · ${employee.name}`,`${esc(employee.employee_no)} · ${esc(employee.attraction_name||'未分配景点圈')}`,body,'保存',{
    onReady:(form,close)=>{
      bindHrTypeFields(form);
      const base=form.elements.base_role,duty=form.elements.duty,attraction=form.elements.attraction,group=form.elements.group,status=form.elements.employment_status;
      const dutyEnd=form.querySelector('[data-duty-end]'),dutyHint=form.querySelector('[data-duty-hint]'),groupField=form.querySelector('[data-group-field]'),groupHint=form.querySelector('[data-group-hint]'),loaField=form.querySelector('[data-loa-field]');
      const originalDuty=legacy?employee.base_role_code:(employee.duty_role_code||'');
      let dutyChoice=originalDuty,groupChoice=String(employee.group_id||'');
      const sync=()=>{
        const baseCode=base.value,frontline=['CM','TR'].includes(baseCode)||(legacy&&employee.base_role_code==='TA_SUPERVISOR'&&!baseCode);
        const baseChanged=!legacy&&baseCode!==originalBase,available=HR_DUTY_FOR_BASE[baseCode];
        duty.innerHTML=legacy?`<option value="${employee.base_role_code}">代理${esc(roleName(employee.base_role_code))}（保留）</option>`:`<option value="">无</option>${available&&!baseChanged?`<option value="${available}">代理${esc(roleName(available))}</option>`:''}`;
        duty.value=[...duty.options].some(option=>option.value===dutyChoice)?dutyChoice:'';
        duty.disabled=legacy||baseChanged||!available;
        dutyEnd.hidden=!duty.value;
        dutyHint.textContent=baseChanged&&HR_DUTY_FOR_BASE[baseCode]?'更换本职后，请先保存，再设置代理职务。':duty.value?'不填结束日期表示长期代理。结束代理后，他代理的小组自动交回主管。':'';
        groupField.hidden=!frontline;
        const circle=circles.find(row=>String(row.id)===String(attraction.value));
        group.innerHTML=`<option value="">未分组</option>${(circle?circle.groups:[]).map(row=>`<option value="${row.id}">${esc(`${row.name}（${hrGroupLeaderText(row)}）`)}</option>`).join('')}`;
        group.value=[...group.options].some(option=>option.value===groupChoice)?groupChoice:'';
        groupHint.textContent=frontline?'只列本景点圈的小组。':'主管不选小组，带组在小组管理设置。';
        const loaAllowed=frontline,current=status.value||employee.employment_status;
        status.innerHTML=`<option value="active">在职</option>${loaAllowed?'<option value="loa">LOA（长期病假）</option>':''}${employee.employment_status==='terminated'?'<option value="terminated">待删除（历史停用人员）</option>':''}`;
        status.value=[...status.options].some(option=>option.value===current)?current:'active';
        loaField.hidden=status.value!=='loa';
      };
      base.onchange=()=>{dutyChoice=base.value===originalBase?originalDuty:'';sync()};
      duty.onchange=()=>{dutyChoice=duty.value;sync()};
      group.onchange=()=>{groupChoice=group.value};
      attraction.onchange=()=>{groupChoice=String(attraction.value)===String(employee.attraction_id)?String(employee.group_id||''):'';sync()};
      status.onchange=sync;sync();
      if(!['SYSTEM_ADMIN','HR_CIRCLE','HR_ADMIN'].includes(employee.base_role_code))bindGrant(form,base);
      else base.querySelector('option[value=ADMIN]')?.remove();
      if(!granted('edit'))for(const field of [base,duty,attraction,form.elements.employee_type,form.elements.internship_ends_on,form.elements.role_ends_on])if(field)field.disabled=true;
      if(!granted('loa'))status.disabled=true;
      if(!granted('status')){status.disabled=true;if(form.elements.enabled)form.elements.enabled.disabled=true;}
      if(!granted('groups'))group.disabled=true;
      form.querySelector('[data-delete-login-account]')?.addEventListener('click',async()=>{if(!await confirmModal('删除人员',`<p>确认删除 <strong>${esc(employee.name)}（${esc(employee.employee_no)}）</strong> 吗？</p><p>该人员将移出日常人员名单，不能再登录；历史记录、附件、调动和审计档案均保留，导出标记“已删除·留档”。</p>`,'确认删除'))return;try{await api('/api/hr/employees/'+employee.id+'/account',json('DELETE',{reason:form.elements.reason.value.trim()||'连续停用满3天后删除人员，保留员工与业务档案'}));toast('已删除，历史数据已留档');close();page.refresh(renderHrEmployees)}catch(error){toast(error.message,true)}});
    },
    onSubmit:async form=>{
      const base=form.elements.base_role.value,duty=form.elements.duty.value;
      if(!base)throw new Error('请选择本职');
      const roleCode=legacy?base:(duty||base);
      const frontline=!form.querySelector('[data-group-field]').hidden;
      const enabled=form.elements.enabled;
      const body={employee_type:form.elements.employee_type.value.trim(),internship_ends_on:form.elements.internship_ends_on.value,role_code:roleCode,attraction_id:form.elements.attraction.value||null,employment_status:form.elements.employment_status.value,loa_start_date:form.elements.loa_start_date.value||'',account_enabled:enabled?enabled.value==='true':false,group_id:frontline?(form.elements.group.value||null):null,reason:form.elements.reason.value.trim()||'HR员工管理编辑'};
      if(HR_DUTY_ROLE_CODES.includes(roleCode))body.role_ends_on=form.elements.role_ends_on.value||'';
      if(roleCode==='ADMIN'){
        body.admin_grant=form.readAdminGrant();
        if(!await confirmModal('转换为 ADMIN','原会话将失效，员工将退出计分、考勤、排名和轮岗人员池，历史记录保留。'))throw new Error('已取消转换');
      }
      if(!granted('edit'))for(const key of ['employee_type','internship_ends_on','role_code','role_ends_on','attraction_id'])delete body[key];
      if(!granted('status')){delete body.account_enabled;delete body.employment_status;}
      if(!granted('loa')){delete body.loa_start_date;delete body.employment_status;}
      if(!granted('groups'))delete body.group_id;
      if(expiredInternForm(form)&&employee.account_enabled&&!await confirmModal('实习结束日期已过','保存后该账号将停用，历史数据保留。'))throw new Error('已取消，修改内容已保留');
      const result=await api('/api/hr/employees/'+employee.id,json('PUT',body));
      toast('已保存');if(page.isCurrent())showSaveWarnings(result);page.refresh(renderHrEmployees);
    },
  });
}

function bindHrOrganization(organization){const page=captureViewContext();
  registerPageCleanup(bindDirectoryAvatars(document.getElementById('hrOrgTree')));
  const people=hrOrganizationPeople(organization),search=document.getElementById('hrSearch'),statusFilter=document.getElementById('hrStatusFilter'),circleFilter=document.getElementById('hrCircleFilter');
  const refresh=()=>{
    const query=employeeNumber(search.value).toLowerCase(),status=statusFilter.value,circle=circleFilter?circleFilter.value:'all';
    document.querySelectorAll('[data-hr-circle]').forEach(section=>{section.hidden=circle!=='all'&&section.dataset.hrCircle!==circle;});
    document.querySelectorAll('[data-hr-person]').forEach(row=>{row.hidden=(query&&!row.dataset.search.includes(query))||(status!=='all'&&row.dataset.status!==status);});
    const filtering=Boolean(query)||status!=='all';
    document.querySelectorAll('[data-hr-block]').forEach(block=>{const rows=[...block.querySelectorAll('[data-hr-person]')];block.hidden=filtering&&!rows.some(row=>!row.hidden);if(filtering&&block.tagName==='DETAILS'&&!block.hidden)block.open=true;});
  };
  // 保存后页面会重新渲染，记住已展开的主管栏和小组。
  const opened=state.hrOpenBlocks||(state.hrOpenBlocks=new Set());
  document.querySelectorAll('details[data-hr-key]').forEach(block=>{const key=block.dataset.hrKey;if(key&&opened.has(key))block.open=true;block.addEventListener('toggle',()=>{if(!key)return;if(block.open)opened.add(key);else opened.delete(key)})});
  search.oninput=refresh;statusFilter.onchange=refresh;if(circleFilter)circleFilter.onchange=refresh;
  document.querySelectorAll('[data-goto-groups]').forEach(button=>button.onclick=event=>{event.preventDefault();gotoTab('hrGroups')});
  document.querySelectorAll('[data-hr-edit]').forEach(button=>button.onclick=()=>{const employee=people.get(button.dataset.hrEdit);if(employee)hrEditEmployee(employee,organization)});
  document.querySelectorAll('[data-hr-group-select]').forEach(select=>select.onchange=async()=>{
    const employee=people.get(select.dataset.hrGroupSelect),target=select.selectedOptions[0]?.textContent||'未分组';
    if(!(await confirmModal('调整所属小组',`<p>确认将 ${esc(employee.name)} 调整到“${esc(target)}”？</p><p>待复核的签卡将转给新小组的负责人。</p>`,'确认调整'))){select.value=select.dataset.original;return}
    try{const result=await api('/api/hr/employees/'+employee.id,json('PUT',{group_id:select.value||null,reason:'HR调整小组'}));toast('已调整小组');if(page.isCurrent())showSaveWarnings(result);page.refresh(renderHrEmployees)}catch(error){select.value=select.dataset.original;toast(error.message,true)}
  });
  refresh();
}

function employeeNumberChangePanel(){
  if(!['HR_CIRCLE','SYSTEM_ADMIN','ADMIN'].includes(state.me.role_code))return '';
  const scope=state.me.role_code==='HR_CIRCLE'?'当前权限：仅可变更所属景点圈内 CM、TR、TA主管、主管的员工号。':'当前权限：可变更常规员工账号（CM/TR/TA主管/主管/TA GSM/GSM/AM/OM）的员工号。HR和最高管理员账号不在此入口处理。';
  return `<details class="panel account-status-panel hr-tool-panel"><summary><span><strong>员工号变更</strong><small>实习转正等场景更换员工号，保留同一员工档案</small></span><span class="badge">展开</span></summary><div class="account-status-content"><p>用于实习转正等员工号变更场景。系统保留同一员工档案、角色、景点圈、小组、加扣分、缺勤和审计历史，不会新建第二个账号。</p><div class="notice"><strong>可操作范围</strong><br>${esc(scope)}<br>变更后原账号立即失效，当前登录会话将退出；历史员工号可继续用于此处搜索和导出复查。</div><form id="employeeNumberChangeForm" class="form-stack"><label>搜索员工<input name="keyword" autocomplete="off" placeholder="输入当前/历史员工号或姓名"></label><div id="employeeNumberChangeResults" class="employee-search-results" hidden></div><input type="hidden" name="employee_id"><div id="employeeNumberChangeSelected" class="employee-selected" hidden></div><label>新员工号<input name="new_employee_no" inputmode="numeric" pattern="0?[0-9]{7}" minlength="7" maxlength="8" required disabled placeholder="7位员工号，可前加0"><span class="field-hint">7位数字，前面可加一个0；系统会校验员工与登录账号均未被占用。</span></label><label>变更原因<input name="reason" maxlength="300" required disabled placeholder="例如：实习转正，更换正式员工号"></label><label class="check-line"><input name="reset_password" type="checkbox" disabled> 同时重置密码为新员工号后四位（首次登录必须修改）</label><button type="submit" class="warn" disabled>确认变更员工号</button></form></div></details>`;
}

function bindEmployeeNumberChange(){const page=captureViewContext();
  const form=document.getElementById('employeeNumberChangeForm');if(!form)return;
  const keyword=form.elements.keyword,results=document.getElementById('employeeNumberChangeResults'),selected=document.getElementById('employeeNumberChangeSelected'),target=form.elements.employee_id,newNumber=form.elements.new_employee_no,reason=form.elements.reason,reset=form.elements.reset_password,submit=form.querySelector('button[type=submit]');let timer=null,controller=null,sequence=0;
  const clearSelected=()=>{target.value='';selected.hidden=true;selected.innerHTML='';newNumber.value='';newNumber.disabled=true;reason.value='';reason.disabled=true;reset.checked=false;reset.disabled=true;submit.disabled=true;};
  const choose=row=>{target.value=String(row.id);keyword.value=`${row.name} · ${row.employee_no}`;results.hidden=true;results.innerHTML='';newNumber.disabled=false;reason.disabled=false;reset.disabled=false;submit.disabled=false;const historic=row.matched_historical_no?`<small>命中历史员工号：${esc(row.matched_historical_no)}</small>`:'';selected.innerHTML=`<div><strong>${esc(row.name)}</strong><span class="badge">${esc(row.role_name)}</span><small>当前员工号：${esc(row.employee_no)} · ${esc(row.attraction_name)}</small>${historic}</div><button type="button" class="secondary">重新选择</button>`;selected.hidden=false;selected.querySelector('button').onclick=()=>{clearSelected();keyword.value='';keyword.focus();};newNumber.focus();};
  const search=async()=>{const value=keyword.value.trim(),requestId=++sequence;clearSelected();if(!value){results.hidden=true;results.innerHTML='';return;}controller?.abort();controller=new AbortController();results.hidden=false;results.innerHTML='<div class="employee-search-empty">正在搜索…</div>';try{const data=await api('/api/hr/employee-number-targets?'+new URLSearchParams({keyword:value,limit:'30'}),{signal:controller.signal});if(requestId!==sequence||!page.isCurrent())return;const rows=data.items||[];if(!rows.length){results.innerHTML='<div class="employee-search-empty">没有找到可变更员工号的账号</div>';return;}results.innerHTML=rows.map((row,index)=>`<button type="button" class="employee-search-result" data-number-result="${index}"><span><strong>${esc(row.name)}</strong><em>${esc(row.role_name)}</em></span><small>当前：${esc(row.employee_no)} · ${esc(row.attraction_name)}${row.matched_historical_no?` · 历史：${esc(row.matched_historical_no)}`:''}</small></button>`).join('');results.querySelectorAll('[data-number-result]').forEach(button=>button.onclick=()=>choose(rows[Number(button.dataset.numberResult)]));}catch(error){if(error.name!=='AbortError'&&requestId===sequence&&page.isCurrent()){results.innerHTML='<div class="employee-search-empty">搜索失败，请稍后重试</div>';toast(error.message,true);}}};
  registerPageCleanup(()=>{clearTimeout(timer);controller?.abort();});
  keyword.oninput=()=>{clearTimeout(timer);timer=setTimeout(search,120);};
  form.onsubmit=async event=>{event.preventDefault();if(!target.value)return;const body={employee_id:Number(target.value),new_employee_no:employeeNumber(newNumber.value),reason:reason.value.trim(),reset_password:reset.checked};if(!/^\d{7}$/.test(body.new_employee_no)){toast('新员工号必须为7位纯数字',true);newNumber.focus();return;}if(!body.reason){toast('请填写员工号变更原因',true);reason.focus();return;}const confirmed=await confirmModal('确认变更员工号',`<p>确认将所选员工的登录员工号变更为 <strong>${esc(body.new_employee_no)}</strong> 吗？</p><p>原员工号将不能登录；当前会话会立即退出。员工档案、景点圈、小组和所有历史记录均保持同一人。</p>${body.reset_password?'<p>密码将同时重置为新员工号后四位，首次登录必须修改。</p>':'<p>密码保持不变。</p>'}`,'确认变更');if(!confirmed)return;try{const out=await api('/api/hr/employees/'+body.employee_id+'/employee-number',json('POST',body));toast(out.unchanged?'员工号未变化':'员工号已变更，原登录会话已失效');page.refresh(renderHrEmployees)}catch(error){toast(error.message,true)}};
}

function accountStatusBadge(label,code){
  const tone=['enabled','changed'].includes(code)?'ok':['locked','disabled','employee_inactive'].includes(code)?'danger':['pending_change','unknown','unprovisioned'].includes(code)?'warn':'';
  return `<span class="badge ${tone}">${esc(label)}</span>`;
}

function accountStatusRows(rows){
  if(!rows.length)return '<tr><td colspan="7" class="empty">没有符合筛选条件的账号</td></tr>';
  return rows.map(row=>`<tr><td>${esc(row.login_account||'未开通')}<br><small>${esc(row.employee_no)}</small></td><td><strong>${esc(row.name)}</strong></td><td>${esc(row.role_name)}</td><td>${esc(row.attraction_name)}</td><td>${accountStatusBadge(row.account_status,row.account_status_code)}</td><td>${accountStatusBadge(row.password_status,row.password_status_code)}${row.password_changed_at?`<br><small>修改于：${esc(row.password_changed_at)}</small>`:''}</td><td>${accountStatusBadge(row.login_status,row.last_login_at?'ok':'warn')}<br><small>${esc(row.last_login_at||'暂无登录记录')}</small></td></tr>`).join('');
}

function accountStatusPanel(){
  return `<details id="accountStatusPanel" class="panel account-status-panel"><summary><span><strong>账号状态与登录情况</strong><small>按需展开查看，不影响员工管理操作。</small></span><span class="badge">展开查看</span></summary><div id="accountStatusContent" class="account-status-content"><p class="field-hint">可按景点圈、账号状态或关键词筛选；仅展示状态和时间，不会显示真实密码。</p></div></details>`;
}

function accountStatusContent(data){
  const scope=data.scope_label||'权限范围内账号',rows=data.items||[];
  const attractions=[...new Set(rows.map(row=>row.attraction_name).filter(Boolean))].sort((a,b)=>a.localeCompare(b,'zh-CN'));
  return `<div class="record-line"><div><h2>账号状态与登录情况</h2><p>当前可查看：${esc(scope)}。仅展示状态和时间，不会显示真实密码。</p></div><span class="badge">${rows.length} 个账号</span></div><div class="hr-filter account-status-filters"><label>景点圈<select id="accountStatusAttraction"><option value="all">全部景点圈</option>${attractions.map(name=>`<option value="${esc(name)}">${esc(name)}</option>`).join('')}</select></label><label>搜索账号<input id="accountStatusSearch" autocomplete="off" placeholder="姓名、员工号或账号"></label><label>状态筛选<select id="accountStatusFilter"><option value="all">全部状态</option><option value="never_logged_in">从未登录</option><option value="pending_change">待修改初始/重置密码</option><option value="changed">已修改密码</option><option value="unknown">历史密码状态未记录</option><option value="locked">临时锁定</option><option value="disabled">账号已停用</option></select></label></div><p id="accountStatusSummary" class="field-hint"></p><div class="table-wrap sticky-col mobile-frozen-table" role="region" aria-label="账号状态表格" tabindex="0"><table class="account-status-table"><thead><tr><th>登录账号 / 员工号</th><th>员工</th><th>角色</th><th>景点圈</th><th>账号状态</th><th>密码状态</th><th>最后登录</th></tr></thead><tbody id="accountStatusRows">${accountStatusRows(rows)}</tbody></table></div>`;
}

function bindAccountStatus(data){
  const input=document.getElementById('accountStatusSearch'),filter=document.getElementById('accountStatusFilter'),attraction=document.getElementById('accountStatusAttraction'),target=document.getElementById('accountStatusRows'),summary=document.getElementById('accountStatusSummary'),items=data.items||[];
  if(!input||!filter||!attraction||!target||!summary)return;
  const refresh=()=>{const keyword=employeeNumber(input.value).toLowerCase(),mode=filter.value,circle=attraction.value;const rows=items.filter(row=>{const text=[row.login_account,row.employee_no,row.name,row.role_name].join(' ').toLowerCase();if(circle!=='all'&&row.attraction_name!==circle)return false;if(keyword&&!text.includes(keyword))return false;if(mode==='never_logged_in')return !row.last_login_at;if(mode==='pending_change')return row.password_status_code==='pending_change';if(mode==='changed')return row.password_status_code==='changed';if(mode==='unknown')return row.password_status_code==='unknown';if(mode==='locked')return row.account_status_code==='locked';if(mode==='disabled')return row.account_status_code==='disabled';return true;});target.innerHTML=accountStatusRows(rows);summary.textContent=`当前显示 ${rows.length} / ${items.length} 个账号（${circle==='all'?'全部景点圈':circle}）。`};
  input.oninput=refresh;filter.onchange=refresh;attraction.onchange=refresh;refresh();
}

function bindAccountStatusPanel(){const page=captureViewContext();
  const panel=document.getElementById('accountStatusPanel'),content=document.getElementById('accountStatusContent');
  if(!panel||!content)return;
  let loaded=false,loading=false;
  const load=async()=>{if(loaded||loading||!page.isCurrent())return;loading=true;content.innerHTML='<p class="field-hint">正在加载账号状态…</p>';try{const data=await api('/api/hr/account-status');if(!page.isCurrent())return;content.innerHTML=accountStatusContent(data);loaded=true;bindAccountStatus(data);}catch(error){if(!page.isCurrent()||error?.name==='AbortError')return;content.innerHTML='<p class="error-text">账号状态加载失败，请稍后重试。</p><button type="button" class="secondary" id="retryAccountStatus">重新加载</button>';document.getElementById('retryAccountStatus').onclick=()=>{loading=false;load();};}finally{loading=false;}};
  panel.addEventListener('toggle',()=>{if(panel.open)load();});
}

const importValue=value=>esc(value||'空白');
async function chooseEmployeeImport(batch,formData,isCurrent){
  let reviewed=batch,decisions=[];
  const duplicates=(batch.duplicates||[]).filter(row=>!row.unchanged);
  if(!duplicates.length&&!batch.would_create){toast('文件与系统一致，无需更新');return null;}
  if(duplicates.length){
    const cards=duplicates.map(row=>{
      const original=[];
      if(row.current?.employee_type)original.push(`原Type：${esc(row.current.employee_type)}`);
      if(row.current?.internship_ends_on)original.push(`原实习结束：${esc(row.current.internship_ends_on)}`);
      return `<div class="hr-import-row" data-import-row="${row.row}"><label class="hr-import-pick"><input type="checkbox" name="action" aria-label="覆盖第${row.row}行 ${esc(row.employee_no)}" ${row.can_update?'':'disabled'}><span data-import-action-label>跳过</span></label><div class="hr-import-person"><strong>${esc(row.name)}</strong><small>${esc(row.employee_no)} · 第${row.row}行${row.attraction_name?` · ${esc(row.attraction_name)}`:''}</small>${row.name_conflict?`<small>文件姓名：${esc(row.excel_name)}</small>`:''}</div><div class="hr-import-change">${row.can_update?`<span>文件Type：<strong>${importValue(row.after.employee_type)}</strong> · 实习结束：<strong>${importValue(row.after.internship_ends_on)}</strong></span>${original.length?`<small data-import-original>${original.join('；')}</small>`:''}`:`<small class="hr-import-reason">${esc(row.reason)}</small>`}</div></div>`;
    }).join('');
    const body=`<div class="hr-import-toolbar"><div class="actions"><button type="button" class="secondary" data-import-all>全部覆盖</button><button type="button" class="secondary" data-import-none>全部跳过</button></div><strong data-import-count role="status" aria-live="polite"></strong></div><p class="field-hint hr-import-help">勾选覆盖为文件内容，不勾选跳过。仅更新Type和实习结束日期，文件空白会覆盖清空。</p><div class="hr-import-list" role="group" aria-label="员工导入处理列表">${cards}</div>`;
    const accepted=await formModal('确认导入',`新增 ${batch.would_create} 人；以下 ${duplicates.length} 条需要处理。`,body,'确认导入',{
      onReady:form=>{
        form.closest('.modal-card').classList.add('hr-import-modal');
        const rows=[...form.querySelectorAll('[data-import-row]')];
        const refresh=()=>{let count=0;rows.forEach(row=>{const input=row.querySelector('[name=action]'),checked=input.checked&&!input.disabled;if(checked)count++;row.classList.toggle('is-selected',checked);row.querySelector('[data-import-action-label]').textContent=checked?'覆盖':'跳过';});form.querySelector('[data-import-count]').textContent=`覆盖 ${count} 人 · 跳过 ${rows.length-count} 人`;};
        form.querySelector('[data-import-all]').onclick=()=>{rows.forEach(row=>{const input=row.querySelector('[name=action]');if(!input.disabled)input.checked=true;});refresh();};
        form.querySelector('[data-import-none]').onclick=()=>{rows.forEach(row=>row.querySelector('[name=action]').checked=false);refresh();};
        form.addEventListener('change',refresh);refresh();
      },
      onSubmit:async form=>{
        if(!isCurrent())throw new Error('页面已变化，请重新打开员工导入');
        decisions=[...form.querySelectorAll('[data-import-row]')].map(row=>({row:Number(row.dataset.importRow),action:row.querySelector('[name=action]').checked&&!row.querySelector('[name=action]').disabled?'update':'skip'}));
        const body=formData();body.append('preview','true');body.append('decisions',JSON.stringify(decisions));
        reviewed=await api('/api/hr/import-employees',{method:'POST',body});
        if(reviewed.expired?.length&&!await confirmModal('实习到期提示',`<p>以下Intern已到期，导入后将按现有规则停用账号：</p><ul>${reviewed.expired.map(row=>`<li>${esc(row.name)} · ${esc(row.employee_no)} · ${esc(row.internship_ends_on)}</li>`).join('')}</ul>`,'继续导入'))throw new Error('已取消，请重新核对导入选择');
      }
    });
    if(!accepted||!isCurrent())return null;
  }else if(!await confirmModal('确认导入',`<p>将新增 ${batch.would_create} 人。</p>`,'确认导入'))return null;
  return {reviewed,decisions};
}

function temporaryRecognizerPanel(){
  return `<details class="panel account-status-panel hr-tool-panel" id="temporaryRecognizerPanel"><summary><span><strong>临时主管认可资格</strong><small>本月日期多选，仅赋予认可计分资格，不改变本职、权限或小组</small></span><span class="badge">展开</span></summary><div class="account-status-content" data-temporary-recognizer-content><p>展开后加载本月资格。</p></div></details>`;
}

function bindTemporaryRecognizers(){
  const panel=document.getElementById('temporaryRecognizerPanel'),content=panel.querySelector('[data-temporary-recognizer-content]');
  const context=captureViewContext();let loaded=false,loading=false;
  const load=async()=>{
    if(loading)return;loading=true;
    try{
      const data=await api('/api/hr/temporary-recognizers');if(!context.isCurrent())return;
      const circles=[...new Map(data.employees.map(e=>[e.attraction_id,e.attraction_name])).entries()];
      content.innerHTML=`<p>按认可发生日期核验，分值沿用TA主管配置；本人仍为CM/TR，不授予代录、扣分、复核或带组权限。可补录本月资格，不自动重算已有认可；已有认可引用的日期不能直接取消。</p><form data-temporary-form><div class="hr-filter"><label>景点圈<select name="circle"><option value="">全部景点圈</option>${circles.map(([id,name])=>`<option value="${id??''}">${esc(name)}</option>`).join('')}</select></label><label>搜索员工<input name="keyword" placeholder="姓名或员工号"></label><label>员工<select name="employee" required><option value="">请选择员工</option></select></label></div><fieldset class="temporary-recognizer-days"><legend>${esc(data.month)} · 选择资格日期（可多选）</legend><div class="temporary-recognizer-calendar" data-temporary-days></div></fieldset><p class="field-hint" data-temporary-summary>请选择员工和日期</p><label>调整原因<textarea name="reason" maxlength="500" required placeholder="如：临时主管认可安排"></textarea></label><div class="actions"><button class="primary" type="submit">确认保存</button></div></form><h3>本月资格记录</h3><div class="temporary-recognizer-records">${data.employees.filter(e=>e.records.length).map(e=>`<div class="notice"><strong>${esc(e.name)} · ${esc(e.employee_no)}</strong><p>${esc(e.attraction_name)} · 有效日期：${e.dates.length?esc(e.dates.map(d=>d.slice(5)).join('、')):'无'}</p><button type="button" class="secondary" data-adjust-temporary="${e.id}">调整日期</button><details><summary>查看记录及原因</summary>${e.records.map(r=>`<p>${esc(r.date)} · ${r.status==='active'?'有效':'已取消'} · ${esc(r.reason)}</p>`).join('')}</details></div>`).join('')||'<p class="empty">本月暂无临时主管认可资格</p>'}</div>`;
      const form=content.querySelector('form'),employee=form.elements.employee,calendar=form.querySelector('[data-temporary-days]'),summary=form.querySelector('[data-temporary-summary]');
      const selected=()=>data.employees.find(e=>String(e.id)===employee.value);
      const syncSummary=()=>{const dates=[...calendar.querySelectorAll('input:checked')].map(el=>el.value);summary.textContent=`已选${dates.length}天${dates.length?'：'+dates.map(d=>d.slice(5)).join('、'):''}`;};
      const drawDays=()=>{
        const person=selected(),[year,month]=data.month.split('-').map(Number),count=new Date(year,month,0).getDate(),offset=(new Date(year,month-1,1).getDay()+6)%7;
        calendar.innerHTML=['一','二','三','四','五','六','日'].map(d=>`<span class="temporary-weekday">${d}</span>`).join('')+Array.from({length:offset},()=>'<span aria-hidden="true"></span>').join('')+Array.from({length:count},(_,i)=>{const day=`${data.month}-${String(i+1).padStart(2,'0')}`,checked=person?.dates.includes(day);return `<label><input type="checkbox" value="${day}" aria-label="${day}" ${checked?'checked':''} ${!person||(!person.eligible&&!checked)?'disabled':''}><span>${i+1}</span></label>`;}).join('');
        form.elements.reason.value='';syncSummary();form.querySelector('[type=submit]').disabled=!person;
      };
      const filter=()=>{const prior=employee.value,keyword=form.elements.keyword.value.trim().toLowerCase();employee.innerHTML='<option value="">请选择员工</option>'+data.employees.filter(e=>(!form.elements.circle.value||String(e.attraction_id)===form.elements.circle.value)&&`${e.name} ${e.employee_no}`.toLowerCase().includes(keyword)).map(e=>`<option value="${e.id}">${esc(e.name)} · ${esc(e.employee_no)}${e.eligible?'':'（仅可核对已有资格）'}</option>`).join('');employee.value=prior;drawDays();};
      employee.onchange=drawDays;form.elements.circle.onchange=filter;form.elements.keyword.oninput=filter;calendar.onchange=syncSummary;filter();
      content.querySelectorAll('[data-adjust-temporary]').forEach(button=>button.onclick=()=>{form.elements.circle.value='';form.elements.keyword.value='';filter();employee.value=button.dataset.adjustTemporary;drawDays();form.scrollIntoView({block:'start',behavior:'auto'});});
      form.onsubmit=async event=>{
        event.preventDefault();const person=selected(),button=form.querySelector('[type=submit]');if(!person||button.disabled)return;
        const dates=[...calendar.querySelectorAll('input:checked')].map(el=>el.value),reason=form.elements.reason.value.trim();
        if(!reason){toast('请填写调整原因',true);return;}
        button.disabled=true;
        try{
          if(!await confirmModal('确认临时主管认可资格',`<p>${esc(person.name)} · ${esc(person.employee_no)}</p><p>${dates.length?esc(dates.join('、')):'取消本月全部资格日期'}</p><p>合计${dates.length}天，仅赋予认可计分资格。</p>`,'确认保存')||!context.isCurrent())return;
          await api('/api/hr/temporary-recognizers/'+person.id,json('PUT',{dates,reason,expected_revision:person.revision}));
          toast('临时主管认可资格已保存');loaded=false;
        }catch(error){toast(error.message,true);}
        finally{button.disabled=false;}
        loading=false;if(context.isCurrent())await load();
      };
      loaded=true;
    }catch(error){if(context.isCurrent()){content.innerHTML='<p>资格加载失败，请收起后重新展开。</p>';toast(error.message,true);}}
    finally{loading=false;}
  };
  panel.addEventListener('toggle',()=>{if(panel.open&&!loaded)load();});
}

async function renderHrEmployees(showChanges = false){
  const request=beginViewRequest();
  const organization=['staff','edit','status','delete','groups'].some(granted)?await api('/api/hr/organization'):{circles:[],others:[],warnings:[]};
  if(!request.isCurrent())return;
  app.innerHTML=`<div class="section-gap hr-directory"><details class="panel account-status-panel hr-tool-panel"><summary><span><strong>Excel 导入</strong><small>下载模板，勾选或批量处理已有员工</small></span><span class="badge">展开</span></summary><div class="account-status-content"><p>请先下载V3六列模板。员工号为7位纯数字，前面可加一个0；密码自动使用后四位，首次登录需修改；默认在职、账号启用，已过期Intern创建为停用。角色支持CM、TR、Lead、GSM、AM、OM（沿用HR可管理范围）；TA职务在页面设置。Type与实习结束日期选填，日期仅用于Intern。已有本圈工号和姓名一致的员工可覆盖为文件中的Type和实习结束日期，空白也会覆盖清空；内容一致无需处理。姓名不一致只能跳过，请到系统员工管理中核对修改。跨圈员工仅显示基础信息并跳过，调圈请使用跨圈调动。日期支持Excel日期及12/4/2026 到期等格式，年在后的斜杠日期按月/日/年解析。</p><form id="importEmployees" enctype="multipart/form-data"><div class="actions native-file-actions"><label class="secondary native-file-trigger" for="importEmployeesWorkbook">选择文件</label><a class="secondary download-link" href="${portalPath('/api/hr/import-template')}">下载导入模板</a><button type="submit" class="primary">导入员工</button></div><input id="importEmployeesWorkbook" class="native-file-input" name="workbook" type="file" accept=".xlsx" required><span class="field-hint" data-import-filename>请选择 Excel 文件（.xlsx）</span></form></div></details><details class="panel account-status-panel hr-tool-panel hr-create-panel"><summary><span class="hr-create-heading"><strong>新建员工账号</strong><small>填写员工基础信息，创建后可在下方员工管理中分配小组</small></span><span class="badge">展开</span></summary><div class="account-status-content"><form id="newEmployee" class="hr-filter"><label class="hr-create-employee-no">员工号<input name="employee_no" inputmode="numeric" pattern="0?[0-9]{7}" minlength="7" maxlength="8" required placeholder="7位员工号，可前加0"><span class="field-hint">7位数字，前面可加一个0；已删除的同一人员可用原工号重新注册，在用账号不能重复创建。</span></label><label class="hr-create-name">姓名<input name="name" required placeholder="请输入员工姓名"></label><label class="hr-create-role">角色<select name="role_code">${opt(state.options.roles,'code',x=>x.name)}</select></label><label class="hr-create-attraction">景点圈<select name="attraction_id"><option value="">无</option>${opt(state.options.employee_circles||state.options.attractions)}</select></label>${hrTypeFields()}<label class="hr-create-password">初始密码<input name="password" placeholder="留空使用员工号后4位"><span class="field-hint">首次登录后必须立即修改密码。</span></label><div class="actions hr-create-actions"><button type="submit" class="primary">创建账号</button></div></form></div></details>${employeeNumberChangePanel()}${temporaryRecognizerPanel()}${accountStatusPanel()}
  <section class="panel hr-roster"><h2>员工管理</h2><p class="field-hint">组员可直接调整小组，其他资料请点“编辑”。主管和代理主管请到<button type="button" class="link-button" data-goto-groups>小组管理</button>设置。</p>${hrOrganizationMarkup(organization)}</section></div>`;
  const importForm=document.getElementById('importEmployees'),workbookInput=importForm.querySelector('[name=workbook]'),fileHint=importForm.querySelector('[data-import-filename]');
  workbookInput.onchange=()=>{fileHint.textContent=workbookInput.files[0]?workbookInput.files[0].name:'请选择 Excel 文件（.xlsx）';};
  importForm.onsubmit=async event=>{
    event.preventDefault();const button=importForm.querySelector('[type=submit]');if(button.disabled)return;button.disabled=true;
    try{
      const file=workbookInput.files[0];if(!file)throw new Error('请选择Excel文件');
      const form=()=>{const body=new FormData();body.append('workbook',file);return body;};
      const check=form();check.append('preview','true');
      const out=await api('/api/hr/import-employees',{method:'POST',body:check});if(!request.isCurrent())return;
      const choice=await chooseEmployeeImport(out,form,()=>request.isCurrent());if(!choice||!request.isCurrent())return;
      const body=form();body.append('expected_digest',choice.reviewed.digest);body.append('decisions',JSON.stringify(choice.decisions));
      // With no occupied rows the initial preview did not include an explicit choice list.
      if(!out.duplicates?.length)body.delete('decisions');
      const saved=await api('/api/hr/import-employees',{method:'POST',body});
      toast(`新增 ${saved.created} 人，更新 ${saved.updated||0} 人，跳过 ${saved.skipped||0} 人`);
      if(saved.duplicates?.length)await confirmModal('导入已完成',`<p>新增 ${saved.created} 人，更新 ${saved.updated||0} 人；跳过 ${saved.skipped||0} 人。</p>`,'知道了');
      request.refresh(renderHrEmployees);
    }catch(error){toast(error.message,true)}finally{button.disabled=false}
  };
  const createForm=document.getElementById('newEmployee');bindHrTypeFields(createForm);bindGrant(createForm,createForm.elements.role_code);
  document.getElementById('employeeNumberChangeForm').closest('details').insertAdjacentHTML('afterend', employeeAccountChangesPanel());
  const restorePanel = () => request.refresh(() => renderHrEmployees(true));
  bindEmployeeAccountChanges({ isCurrent: request.isCurrent, reload: restorePanel });
  if (showChanges === true) document.getElementById('hrAccountChanges').open = true;
  createForm.onsubmit = async event => {
    event.preventDefault();
    const button = createForm.querySelector('[type=submit]');
    if (button.disabled) return;
    const payload = Object.fromEntries(new FormData(createForm));
    if(payload.role_code==='ADMIN'){
      try{payload.admin_grant=createForm.readAdminGrant();}
      catch(error){toast(error.message,true);return;}
    }
    const expired = expiredInternForm(createForm);
    const controls = [...createForm.querySelectorAll('button,input,select')].filter(item => !item.disabled);
    controls.forEach(item => { item.disabled = true; });
    try {
      const choice = await reviewNewEmployee(payload, request.isCurrent);
      if (!choice || !request.isCurrent()) return;
      if (choice.action === 'converted') {
        toast('已完成实习转正');
        restorePanel();
        return;
      }
      if (expired && !await confirmModal('实习结束日期已过', '该员工创建后将为停用状态，历史记录仍会保留。')) return;
      if (!request.isCurrent()) return;
      const out = await api('/api/hr/employees', json('POST', { ...payload, identity_review: choice.digest }));
      toast(out.rehired ? '员工已重新注册，历史记录已保留'
        : out.account_change_id ? '员工已创建，可在开户与转正操作记录撤销' : '员工已创建');
      request.refresh(renderHrEmployees);
    } catch (error) {
      toast(error.message, true);
    } finally {
      controls.forEach(item => { item.disabled = false; });
    }
  };
  bindHrOrganization(organization);
  bindAccountStatusPanel();
  bindEmployeeNumberChange();
  bindTemporaryRecognizers();
  if(state.me.role_code==='ADMIN'){
    for(const [code,id] of Object.entries({create:'newEmployee',import:'importEmployees',temporary:'temporaryRecognizerPanel',number:'employeeNumberChangeForm',conversion:'hrAccountChanges',staff:'accountStatusPanel'})){
      if(!granted(code))document.getElementById(id)?.closest('details')?.remove();
    }
    if(!granted('groups'))app.querySelectorAll('[data-hr-group-select]').forEach(x=>x.disabled=true);
    if(!['staff','edit','status','delete','groups'].some(granted))app.querySelector('.section-gap > section.panel')?.remove();
    if(!granted('groups'))app.querySelector('[data-goto-groups]')?.closest('p')?.remove();
  }
}

export { hrGroupShortName, hrTag, renderHrEmployees };
