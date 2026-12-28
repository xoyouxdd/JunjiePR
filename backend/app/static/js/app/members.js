// Member scores, attachments and expandable score details.
import { api } from './api.js';
import { mountMedalCollection } from './attendance-medals.js';
import { beginViewRequest, captureViewContext } from './context.js';
import { attachmentControl, bindFilePreviews } from './files.js';
import { declarationMaterialUploader, esc, fmt, fmtDeduction, monthNow, prefersReducedMotion } from './format.js';
import { navIcon, updateIdentityMemberCount } from './navigation.js';
import { coveredSickDisclosure, splitCoveredSickRecords } from './records.js';
import { app } from './state.js';
import { avatarMarkup } from './avatars.js';

function memberScoreRow(row){
  const name=esc(row.employee_name);
  const button=(kind,label,value,scoreClass='')=>{
    const action=kind==='all'?'查看当月全部记录':`查看${label}明细`;
    return `<button type="button" class="member-score-link ${scoreClass}" data-member-detail="${kind}" data-employee-id="${row.employee_id}" aria-controls="memberDetail" aria-expanded="false" aria-label="${name}，${label} ${value}，${action}" title="${action}"><span>${value}</span></button>`;
  };
  return `<tr class="member-score-row" data-member-row="${row.employee_id}">
    <th scope="row">
      <div class="member-score-person">
        <span class="member-score-avatar" aria-hidden="true">${avatarMarkup(row.avatar_key,row.employee_name)}</span>
        <div><strong>${name}</strong><small><span>${esc(row.employee_no)}</span><span>· ${esc(row.role_name)}</span></small></div>
      </div>
    </th>
    <td>${button('recognition','加分','+'+fmt(row.recognition_score),row.recognition_score>0?'score-positive':'')}</td>
    ${row.notes?`<td>${memberNotes(row.notes)}</td>`:`<td>${button('deduction','扣分',fmtDeduction(row.deduction_score),row.deduction_score>0?'score-negative':'')}</td>
    <td>${button('attendance','全勤分',fmt(row.attendance_score))}</td>
    <td>${button('all','综合分',fmt(row.total_score),'member-total-link')}</td>`}
  </tr>`;
}

function memberNotes(notes){
  return [['sick_days','病假','天'],['MEMO','备忘录','份'],['WARNING_1','一级警告','份'],['WARNING_2','二级警告','份']]
    .filter(([key])=>Number(notes[key])>0).map(([key,name,unit])=>`${name} ${Number(notes[key])} ${unit}`).join(' · ')||'—';
}

function memberAttachment(record){
  return attachmentControl(record.attachment_url,record.attachment_name||'查看材料',record.attachment_preview_kind);
}

function memberRecordCard(record){
  const scoreClass=record.record_type==='recognition'?'score-positive':record.record_type==='deduction'?'score-negative':'';
  const includedClass=record.included?'included':'excluded';
  const stateClass=record.status==='rejected'?'is-rejected':record.status==='void'?'is-void':record.status==='pending'?'is-pending':'';
  const score=record.record_type==='sick_leave'?'':`<strong class="member-record-score ${scoreClass} ${!record.included?'not-included':''}">${esc(record.score_text)}</strong>`;
  const reason=record.status==='rejected'&&record.reason?`<div class="member-reject-reason"><strong>不通过原因：</strong>${esc(record.reason)}</div>`:'';
  const employee=record.employee_name?`<span class="member-record-employee">${esc(record.employee_name)}${record.employee_no?` · ${esc(record.employee_no)}`:''}</span>`:'';
  return `<article class="member-detail-card ${stateClass} ${!record.included?'is-excluded':''}"><div class="member-detail-top"><div><span class="member-record-type type-${record.record_type}">${esc(record.record_type_name)}</span>${employee}<strong>${esc(record.business_date)} · ${esc(record.title)}</strong></div>${score}</div><p translate="no">${esc(record.content)}</p>${reason}<div class="member-detail-meta"><span class="member-record-status status-${esc(record.status)}">${esc(record.status_name)}</span><span>登记人：${esc(record.operator_name)}</span>${declarationMaterialUploader(record)}<span class="member-included ${includedClass}">${record.included?'已计入综合分':'未计入综合分'}</span>${memberAttachment(record)}</div></article>`;
}

function memberScoreDetailHtml(row,kind){
  if(row.notes){
    const records=row.recognitions.map(item=>`<article class="member-detail-card"><div class="member-detail-top"><strong>${esc(item.business_date)} · ${esc(item.title)}</strong><strong class="score-positive">+${fmt(item.score)}</strong></div><p translate="no">${esc(item.content)}</p></article>`).join('');
    return `<section class="panel member-detail-panel"><div class="statistics-detail-heading"><div><h2>${esc(row.employee_name)} · 认可加分明细</h2><span>合计 +${fmt(row.recognition_score)}</span></div><button type="button" class="secondary" data-close-member-detail>关闭</button></div><div class="member-detail-list">${records||'<p class="empty">当月暂无已计分的认可记录</p>'}</div></section>`;
  }
  const titles={recognition:'加分明细',deduction:'扣分明细',attendance:'全勤分明细',all:'全部记录'};
  const all=row.details.all_records||[];
  const records=kind==='all'?all:kind==='attendance'?all.filter(record=>['attendance','sick_leave'].includes(record.record_type)):all.filter(record=>record.record_type===kind);
  const {visible,covered}=splitCoveredSickRecords(records);
  const summary=`<div class="member-detail-summary"><span>加分 <strong class="score-positive">+${fmt(row.recognition_score)}</strong></span><span>扣分 <strong class="score-negative">${fmtDeduction(row.deduction_score)}</strong></span><span>全勤 <strong>${fmt(row.attendance_score)}</strong></span><span>综合 <strong>${fmt(row.total_score)}</strong></span></div>`;
  const attendance=row.details.attendance;
  const calculation=kind==='attendance'&&attendance?`<div class="statistics-attendance-summary"><span>基础分 <strong>${fmt(attendance.base_score)}</strong></span><span>全勤奖励 <strong>${fmt(attendance.perfect_bonus)}</strong></span><span>病假扣减 <strong>${fmtDeduction(attendance.sick_deduction)}</strong></span><span>实际 / 计费病假 <strong>${Number(attendance.actual_sick_days).toFixed(1)} / ${attendance.charged_sick_days}天</strong></span></div>`:'';
  return `<section class="panel member-detail-panel"><div class="statistics-detail-heading"><div><h2>${esc(row.employee_name)} · ${titles[kind]}</h2><span>${esc(row.employee_no)} · ${esc(row.role_name)}</span></div><button type="button" class="secondary" data-close-member-detail>关闭</button></div>${summary}${calculation}<div class="member-detail-list">${visible.map(memberRecordCard).join('')||(!covered.length?'<div class="empty">本月暂无相关记录</div>':'')}</div>${coveredSickDisclosure(covered,`<div class="member-detail-list">${covered.map(memberRecordCard).join('')}</div>`)}</section>`;
}

function bindMemberScoreDetails(data){
  const host=document.getElementById('memberDetail'),rowMap=new Map(data.rows.map(row=>[String(row.employee_id),row]));let activeButton=null;
  const close=()=>{if(activeButton){activeButton.setAttribute('aria-expanded','false');activeButton.closest('tr').classList.remove('is-selected')}activeButton=null;host.innerHTML='';};
  document.querySelectorAll('[data-member-detail]').forEach(button=>button.onclick=()=>{const wasActive=activeButton===button;close();if(wasActive)return;const row=rowMap.get(button.dataset.employeeId);if(!row)return;activeButton=button;button.setAttribute('aria-expanded','true');button.closest('tr').classList.add('is-selected');host.innerHTML=memberScoreDetailHtml(row,button.dataset.memberDetail);bindFilePreviews(host);if(!data.recognition_only){const medalHost=document.createElement('div');host.querySelector('section').append(medalHost);mountMedalCollection(medalHost,row.employee_id,{isCurrent:()=>activeButton===button});}host.querySelector('[data-close-member-detail]').onclick=close;host.scrollIntoView({behavior:prefersReducedMotion()?'auto':'smooth',block:'nearest'});});
}

async function renderMembers(){
  beginViewRequest();
  app.innerHTML=`<div class="section-gap member-records-page">
    <section class="panel member-overview" aria-labelledby="memberOverviewTitle">
      <h2 id="memberOverviewTitle">组员记录</h2>
      <form id="memberFilter" class="member-score-filter" role="search" aria-label="组员筛选">
        <label><span class="member-filter-label">月份</span><input name="month" type="month" value="${monthNow()}" required></label>
        <label><span class="member-filter-label">员工搜索</span><span class="member-filter-search"><span class="member-filter-icon">${navIcon('search')}</span><input name="keyword" type="search" placeholder="姓名/工号"></span></label>
        <button type="submit" class="primary">查询</button>
      </form>
    </section>
    <section class="panel member-results-panel" aria-label="组员月度积分"><div id="memberResults"></div></section>
    <div id="memberDetail"></div>
  </div>`;
  const form=document.getElementById('memberFilter');
  const results=document.getElementById('memberResults');
  const page=captureViewContext(form,{latest:false});
  const load=async()=>{
    if(!page.isCurrent())return;
    const request=beginViewRequest();
    const qs=new URLSearchParams([...new FormData(form)].filter(([,value])=>value));
    results.innerHTML='<p class="empty" role="status" aria-busy="true">正在查询组员信息…</p>';
    document.getElementById('memberDetail').innerHTML='';
    try{
      const data=await api('/api/member-score-summary?'+qs);
      if(!request.isCurrent())return;
      updateIdentityMemberCount(data.member_count);
      results.innerHTML=`<div class="member-results-context">
        <span role="status">${data.rows.length} 名组员</span>
        <span id="memberOverviewHint"${data.recognition_only?'':' title="点综合分查看当月全部记录"'}>${data.recognition_only?'点认可加分看明细':'点分数看明细'}</span>
      </div>
      <div class="table-wrap member-score-wrap">
        <table class="member-score-table${data.recognition_only?' member-recognition-table':''}" aria-labelledby="memberOverviewTitle" aria-describedby="memberOverviewHint">
          <thead><tr><th scope="col">员工</th>${data.recognition_only?'<th scope="col" aria-sort="descending">认可加分 ↓</th><th scope="col">备注</th>':`<th scope="col">加分</th><th scope="col">扣分</th><th scope="col">全勤分</th><th scope="col" aria-sort="descending">综合分 <span aria-hidden="true">↓</span></th>`}</tr></thead>
          <tbody>${data.rows.map(memberScoreRow).join('')||`<tr><td colspan="${data.recognition_only?3:5}" class="empty">无直属CM/TR或无匹配员工</td></tr>`}</tbody>
        </table>
      </div>`;
      bindMemberScoreDetails(data);
    }catch(error){
      if(request.isCurrent()&&error.name!=='AbortError')results.innerHTML=`<p class="error" role="alert">查询失败：${esc(error.message)} 请重新查询。</p>`;
    }
  };
  form.onsubmit=e=>{e.preventDefault();load()};
  await load();
}

export { memberRecordCard, renderMembers };
