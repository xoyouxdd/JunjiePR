import { queueExport } from './export-tasks.js';
// Statistics hierarchy, detail navigation and filtered queries.
import { api, json } from './api.js';
import { mountTrialMedalResults } from './attendance-medals.js';
import { beginViewRequest, pageTimeout, registerPageCleanup, render } from './context.js';
import { confirmModal, formModal } from './dialogs.js';
import { bindFilePreviews } from './files.js';
import { actingNoteMarkup, esc, fmt, fmtDeduction, monthNow, portalPath } from './format.js';
import { memberRecordCard } from './members.js';
import { gotoTab, menuItems, renderTabs } from './navigation.js';
import { opt } from './records.js';
import { app, has, state } from './state.js';
import { toast } from './toast.js';
import { TREND_SPANS, mountTrendChart, trendResultsHtml } from './trends.js';

const statisticsDetailContext = () => new URLSearchParams(location.search);

function recognitionRateSummary(data){
  if(!data.recognition_rates)return '';
  return `<details class="panel monthly-recognition-rates"><summary>${esc(data.month)} 当月被认可率</summary>
    <p class="field-hint">当月被认可率＝已确认认可次数 ÷ 参与人数，以百分比显示。同一人获多次认可会重复计次，结果可以超过 100%。参与人数按月末口径排除停用、归档、LOA 和 STA 人员，人数为零时显示“—”。</p>
    <p class="field-hint">查看获认可的人员占比，请使用 HR 月报的获认可覆盖率。该指标按人数去重。</p>
    <div class="monthly-recognition-rate-groups">${data.recognition_rates.map(row=>`<article>
      <h3>${esc(row.name)}</h3><strong class="monthly-recognition-rate-value">${row.rate===null?'—':fmt(row.rate)+'%'}</strong>
      <dl><div><dt>认可次数</dt><dd>${esc(row.recognition_count)} 次</dd></div><div><dt>参与人数</dt><dd>${esc(row.employee_count)} 人</dd></div></dl>
    </article>`).join('')}</div></details>`;
}

function managementRecognitionCounts(data){
  const issuers=data.issuer_counts;
  if(!issuers)return '';
  const venues=issuers.venue_columns||[];
  const rows=issuers.rows.map(row=>`<tr><td>${esc(row.employee_name)}<br><small>${esc(row.employee_no)}</small></td><td>${esc(row.role_name)}</td><td>${row.count}</td>${venues.map(column=>`<td>${row.venue_counts[column.key]||0}</td>`).join('')}<td>+${fmt(row.score)}</td></tr>`).join('');
  return `<section class="panel"><h2>管理层认可次数</h2><p class="field-hint">按 GSM、TA GSM、AM、OM 签卡人汇总已确认认可。按签卡人所属圈筛选，无所属圈的 AM/OM 按接收人所属圈筛选；使用管理层被认可人群和签卡人搜索条件。</p><div class="table-wrap mobile-frozen-table" role="region" aria-label="管理层认可次数汇总表格" tabindex="0"><table data-management-recognitions><thead><tr><th>签卡人</th><th>角色</th><th>认可次数（总数）</th>${venues.map(column=>`<th>${esc(column.name)}</th>`).join('')}<th>累计加分</th></tr></thead><tbody>${rows||`<tr><td colspan="${venues.length+4}" class="empty">当前范围暂无管理层认可记录</td></tr>`}</tbody></table></div></section>`;
}

function statisticsHierarchyRows(rows,emptyMessage='当前条件下暂无数据'){
  if(!rows.length)return `<tr><td colspan="6" class="empty">${esc(emptyMessage)}</td></tr>`;
  const scoreButton=(row,kind,value,scoreClass='')=>row.employee_ids?.length===0?esc(value):
    `<button type="button" class="statistics-score-link ${scoreClass}" data-stats-detail="${kind}" data-employee-ids="${esc((row.employee_ids||[row.employee_id]).join(','))}" data-employee-name="${esc(row.name||row.employee_name)}" data-score="${esc(value)}" aria-expanded="false">${esc(value)}</button>`;
  return rows.map(row=>{
    if(row.node_type!=='employee'){
      const meta=row.node_type==='attraction'?'景点圈':row.node_type==='gsm'?(row.role_name||'GSM'):row.node_type==='gsm_team'?`共同承接 · ${row.supervisor_count||0}个主管 · CM ${row.cm_count||0}人 · TR ${row.tr_count||0}人（共${row.member_count||0}人）`:`${row.role_name||'主管'} · ${row.member_count||0}人`;
      const average=row.member_count?`<strong>${fmt(row.average_score)}</strong><small class="average-calculation">${fmt(row.total_score)} ÷ ${row.member_count}人</small>`:'<small class="average-calculation">暂无计分人员</small>';
      const scores=row.node_type==='supervisor'?`<td>${scoreButton(row,'recognitions','+'+fmt(row.recognition_score),'score-positive')}</td><td>${scoreButton(row,'deductions',fmtDeduction(row.deduction_score),'score-negative')}</td><td>${scoreButton(row,'attendance',fmt(row.attendance_score))}</td><td>${scoreButton(row,'all',fmt(row.total_score),'member-total-link')}</td><td>${average}</td>`:'<td></td><td></td><td></td><td></td><td></td>';
      const expanded=row.node_type!=='supervisor';
      return `<tr class="statistics-org-row ${row.node_type==='supervisor'?'statistics-score-row statistics-supervisor-row':''}" data-stats-node="${esc(row.node_id)}" data-stats-parent="${esc(row.parent_id)}" data-level="${row.level}"><th><button type="button" class="statistics-tree-toggle" data-stats-toggle="${esc(row.node_id)}" aria-expanded="${expanded}"><span class="statistics-tree-arrow">${expanded?'⌄':'›'}</span><strong>${esc(row.name)}</strong><small>${esc(meta)}</small></button></th>${scores}</tr>`;
    }
    const archived=row.archive_disabled_on;
    return `<tr class="statistics-score-row statistics-employee-row${archived?' statistics-archived-row':''}" data-stats-node="${esc(row.node_id)}" data-stats-parent="${esc(row.parent_id)}" data-level="3"><th><strong translate="no">${esc(row.employee_name)}</strong><small>${esc(row.employee_no)} · ${esc(row.role_name||row.role_code)}</small>${archived?`<small>${esc(archived)} 停用 · 停用后已删除，不计分</small>`:''}${actingNoteMarkup(row)}</th><td>${scoreButton(row,'recognitions','+'+fmt(row.recognition_score),'score-positive')}</td><td>${scoreButton(row,'deductions',fmtDeduction(row.deduction_score),'score-negative')}</td><td>${scoreButton(row,'attendance',fmt(row.attendance_score))}</td><td>${scoreButton(row,'all',fmt(row.total_score),'member-total-link')}</td><td></td></tr>`;
  }).join('');
}

function statisticsDetailHtml(data,button){
  const ids=(button.dataset.employeeIds||'').split(',').filter(Boolean),kind=button.dataset.statsDetail;
  const employeeRows=new Map(data.hierarchy.filter(row=>row.node_type==='employee').map(row=>[String(row.employee_id),row]));
  let records=[];
  ids.forEach(id=>{const detail=data.details[id]||{all_records:[]},employee=employeeRows.get(id)||{};records.push(...(detail.all_records||[]).map(record=>({...record,employee_name:employee.employee_name||'',employee_no:employee.employee_no||''}))) });
  if(kind==='recognitions')records=records.filter(record=>record.record_type==='recognition');
  else if(kind==='deductions')records=records.filter(record=>record.record_type==='deduction');
  else if(kind==='attendance')records=records.filter(record=>['attendance','sick_leave'].includes(record.record_type));
  records.sort((a,b)=>`${b.business_date}|${b.submitted_at}`.localeCompare(`${a.business_date}|${a.submitted_at}`));
  const titles={recognitions:'加分明细',deductions:'扣分明细',attendance:'全勤分明细',all:'全部记录'};
  const scopeName=ids.length>1?`${button.dataset.employeeName} · ${ids.length}名直属员工`:button.dataset.employeeName;
  return `<section class="panel statistics-detail-panel"><div class="statistics-detail-heading"><div><h2>${esc(scopeName)} · ${titles[kind]}</h2><span>合计 ${esc(button.dataset.score)}；未计入或不通过记录仍会显示</span></div><button type="button" class="secondary" id="closeStatsDetail">关闭</button></div><div class="member-detail-list">${records.map(memberRecordCard).join('')||'<div class="empty">本月暂无相关记录</div>'}</div></section>`;
}

function statisticsDetailKinds(kind){
  if(kind==='recognitions')return ['recognition'];
  if(kind==='deductions')return ['deduction'];
  if(kind==='attendance')return ['attendance','sick_leave'];
  return ['recognition','deduction','attendance','sick_leave'];
}

function statisticsDetailTitle(kind){
  return {recognitions:'加分有效明细',deductions:'扣分有效明细',attendance:'全勤分有效明细',all:'综合分有效明细'}[kind]||'员工有效绩效明细';
}

function statisticsDetailUrl({month,employeeIds,kind,returnFilters={}}){
  const params=new URLSearchParams({month:String(month),employee_ids:(employeeIds||[]).join(','),kind:String(kind||'all')});
  ['attraction_id','title','keyword'].forEach(key=>{const value=returnFilters[key];if(value)params.set(`return_${key}`,String(value));});
  return `${location.pathname}?${params.toString()}`;
}

let statisticsHistoryBound=false;
let statisticsDetailLocation;
let statisticsListRestore;

function showStatisticsTab(tab){
  state.tab=tab;
  renderTabs();
  void render();
}

export function bindStatisticsHistory(){
  if(statisticsHistoryBound)return;
  statisticsHistoryBound=true;
  window.addEventListener('popstate',event=>{
    if(event.state?.materialPreview)return;
    const params=statisticsDetailContext(),detail=params.has('employee_ids');
    const list=event.state?.statisticsList;
    if(!detail&&(state.tab==='statisticsDetail'||list&&state.tab!=='statistics')&&
      (!event.state?.statisticsExit||params.get('view')==='statistics')){
      statisticsListRestore=list;
      showStatisticsTab('statistics');
    }else if(event.state?.statisticsExit){
      const view=params.get('view');
      if(view!==state.tab&&(menuItems().some(([id])=>id===view)||view==='changelog'))showStatisticsTab(view);
    }else if(detail&&event.state?.statisticsDetail&&
      (state.tab==='statistics'||(state.tab==='statisticsDetail'&&statisticsDetailLocation!==location.href))){
      showStatisticsTab('statisticsDetail');
    }
  });
}

function openStatisticsDetail(context,list){
  bindStatisticsHistory();
  const listUrl=statisticsDetailContext().has('employee_ids')?location.pathname:location.href;
  history.replaceState({...history.state,statisticsDetail:false,statisticsList:list},'',listUrl);
  history.pushState({statisticsDetail:true},'',statisticsDetailUrl(context));
  showStatisticsTab('statisticsDetail');
}

function bindArchivedScoreActions(body,records,month,isCurrent,reload){
  if(!has('ARCHIVED_SCORE_CORRECT'))return;
  const names={recognition:'更正认可分值',deduction:'查看原处分并更正',quarterly:'更正季度名单',attendance:'核对月度缺勤',manual:'作废本条缺勤'};
  records.forEach((row,index)=>{
    let kind=row.record_type;
    if(kind==='recognition'&&row.source==='quarterly_efficiency')kind='quarterly';
    if(kind==='sick_leave')kind=row.import_source==='manual'?'manual':'attendance';
    if(!names[kind]||!row.included)return;
    const button=document.createElement('button');
    button.type='button';button.className='secondary';button.textContent=names[kind];
    body.children[index].append(button);
    button.onclick=async()=>{
      const assertCurrent=()=>{if(!isCurrent()||!has('ARCHIVED_SCORE_CORRECT'))throw new Error('请重新打开原记录');};
      try{
        assertCurrent();
        if(kind==='deduction'){
          state.declarationRecordFocus={id:row.record_id,month};gotoTab('declarationStatistics');return;
        }
        if(kind==='attendance'){state.absenceCorrectionMonth=month;gotoTab('sickLeaveImport');return;}
        if(kind==='quarterly'){
          state.quarterlyCorrection={quarter:row.content.match(/^\d{4}-Q[1-4]/)?.[0],entry:row.content.split(' · ')[1]==='主管名单'?'supervisor':'frontline'};
          gotoTab('quarterlyEfficiency');return;
        }
        const identity=`${esc(row.employee_name)} · ${esc(row.title)} #${row.record_id} · ${esc(month)}`;
        const reasonField='<label>更正原因<textarea name="reason" maxlength="500" required></textarea></label>';
        let url,plan;
        if(kind==='recognition'){
          url='/api/archived-scores/recognitions/'+row.record_id;
          const ok=await formModal(names[kind],identity,`<label>登记分值<input name="score" type="number" min="${row.poc_period_type?1:0}" ${row.poc_period_type?'max="5" step="1"':'step="0.01"'} value="${esc(row.registered_score)}" required></label>`,'预览更正',{lockWhileSubmitting:true,onSubmit:async form=>{
            assertCurrent();
            if(!form.elements.score.reportValidity())throw new Error('请核对分值');
            plan=await api(url+'?score='+encodeURIComponent(form.elements.score.value));
          }});
          if(!ok||!isCurrent())return;
        }
        const impact=plan?`<p>登记分 ${fmt(plan.old_score)} → ${fmt(plan.new_score)}，当月计分 ${fmt(plan.old_credit)} → ${fmt(plan.new_credit)}。活动积点变动 0。</p>`:'<p>作废后，系统会按当月其余有效缺勤重新计算全勤分。</p>';
        const saved=await formModal(names[kind],identity,impact+reasonField,'确认更正',{lockWhileSubmitting:true,onSubmit:async form=>{
          assertCurrent();
          const reason=form.elements.reason.value.trim();
          if(!reason)throw new Error('请填写更正原因');
          if(plan)await api(url,json('POST',{score:plan.new_score,confirmation:plan.confirmation,reason}));
          else await api('/api/sick-leaves/'+row.record_id+'/void',json('POST',{reason}));
        }});
        if(saved&&isCurrent()){toast('更正已记录');await reload();}
      }catch(error){if(isCurrent())toast(error.message,true);}
    };
  });
}

function renderStatisticsDetail(){
  bindStatisticsHistory();
  statisticsDetailLocation=location.href;
  const request=beginViewRequest();
  const context=statisticsDetailContext(),month=context.get('month')||monthNow(),employeeIds=(context.get('employee_ids')||'').split(',').filter(value=>/^\d+$/.test(value)),kind=context.get('kind')||'all';
  const returnFilters={attraction_id:context.get('return_attraction_id')||'',title:context.get('return_title')||'',keyword:context.get('return_keyword')||''};
  const title=statisticsDetailTitle(kind);
  app.innerHTML=`<div class="section-gap"><section class="panel statistics-detail-page"><div class="statistics-detail-heading"><div><h2>${title}</h2><span>${esc(month)} · 仅展示已计入综合分的有效数据</span></div><button type="button" class="secondary" id="backToStatistics">返回组织树</button></div><div class="member-detail-list"></div></section></div>`;
  const heading=app.querySelector('h2'),body=app.querySelector('.member-detail-list'),back=app.querySelector('#backToStatistics');
  back.onclick=()=>{
    if(history.state?.statisticsDetail){
      back.disabled=true;
      history.back();
      return;
    }
    history.replaceState({statisticsExit:true},'',`${location.pathname}?view=statistics`);
    statisticsListRestore={filters:{month,...returnFilters}};
    showStatisticsTab('statistics');
  };
  if(!employeeIds.length){body.innerHTML='<p class="error" role="alert">缺少员工明细参数</p>';return;}
  async function load(){
    body.innerHTML='<div class="empty" role="status">正在加载有效绩效明细…</div>';
    try{
      const payload=await api(`/api/statistics/details?month=${encodeURIComponent(month)}&employee_ids=${encodeURIComponent(employeeIds.join(','))}&effective_only=true`);
      if(!request.isCurrent())return;
      const rows=Object.values(payload.details||{}),allowedTypes=new Set(statisticsDetailKinds(kind));
      const records=rows.flatMap(row=>(row.all_records||[]).filter(record=>allowedTypes.has(record.record_type)).map(record=>({...record,employee_name:row.employee_name,employee_no:row.employee_no,role_name:row.role_name}))).sort((a,b)=>`${b.business_date}|${b.submitted_at}`.localeCompare(`${a.business_date}|${a.submitted_at}`));
      const employeeLabel=rows.length===1?`${rows[0].employee_name} · ${rows[0].employee_no}`:`${rows.length}名员工`;
      heading.textContent=`${employeeLabel} · ${title}`;
      body.innerHTML=records.map(memberRecordCard).join('')||'<div class="empty">当前月份暂无有效记录</div>';
      bindArchivedScoreActions(body,records,month,()=>request.isCurrent(),load);
      bindFilePreviews(body);
    }catch(error){
      if(!request.isCurrent()||error?.name==='AbortError')return;
      body.innerHTML=`<p class="error" role="alert">${esc(error.message||'绩效明细加载失败，请重试。')}</p><button type="button" class="secondary" data-stats-detail-retry>重试</button>`;
      body.querySelector('[data-stats-detail-retry]').onclick=load;
    }
  }
  return load();
}

function bindStatisticsHierarchy(data,form,appliedFilters,restoredBranches){
  const rows=[...app.querySelectorAll('[data-stats-node]')];
  const expandEmployees=Boolean(String(appliedFilters.keyword||'').trim());
  const collapsed=new Set(restoredBranches??(expandEmployees?[]:rows.filter(row=>row.classList.contains('statistics-supervisor-row')).map(row=>row.dataset.statsNode)));
  const rowMap=new Map(rows.map(row=>[row.dataset.statsNode,row]));
  const refresh=()=>rows.forEach(row=>{let parent=row.dataset.statsParent,hidden=false;while(parent){if(collapsed.has(parent)){hidden=true;break}parent=rowMap.get(parent)?.dataset.statsParent||''}row.hidden=hidden});
  app.querySelectorAll('[data-stats-toggle]').forEach(button=>{
    const id=button.dataset.statsToggle;
    const update=()=>{
      const expanded=!collapsed.has(id);
      button.setAttribute('aria-expanded',String(expanded));
      button.querySelector('.statistics-tree-arrow').textContent=expanded?'⌄':'›';
    };
    update();
    button.onclick=()=>{
      if(collapsed.has(id))collapsed.delete(id);else collapsed.add(id);
      update();refresh();
    };
  });
  app.querySelectorAll('[data-stats-detail]').forEach(button=>button.onclick=()=>{
    const context={month:data.month,employeeIds:(button.dataset.employeeIds||'').split(',').filter(Boolean),kind:button.dataset.statsDetail,returnFilters:data.filters||{}};
    const table=button.closest('.statistics-hierarchy-scroll');
    const list={
      filters:appliedFilters,
      formFilters:Object.fromEntries(new FormData(form)),
      collapsed:[...collapsed],
      node:button.closest('[data-stats-node]')?.dataset.statsNode,
      kind:context.kind,
      scrollX:window.scrollX,scrollY:window.scrollY,
      shellScroll:app.closest('.app-shell')?.scrollTop,
      tableScroll:table?.scrollLeft,
      tableScrollTop:table?.scrollTop,
    };
    openStatisticsDetail(context,list);
  });
  refresh();
}

function applyStatisticsFilters(form,saved){
  for(const name of ['month','attraction_id','title','keyword','issuer_population','issuer_keyword']){
    if(!Object.hasOwn(saved,name))continue;
    const field=form.elements[name],value=String(saved[name]??'');
    if(name==='month'&&!value)continue;
    if(field&&(!field.options||[...field.options].some(option=>option.value===value)))field.value=value;
  }
}

async function renderStatistics(){
  const request=beginViewRequest();
  const listRestore=statisticsListRestore??history.state?.statisticsList;
  statisticsListRestore=undefined;
  const canExport=has('DATA_EXPORT');
  const canViewIssuers=['TA_GSM','GSM','AM','OM','SYSTEM_ADMIN'].includes(state.me.role_code);
  app.innerHTML=`<div class="section-gap statistics-workspace"><section class="panel stats-query"><div class="statistics-page-heading"><h2>${canExport?'景点数据与导出':'景点数据统计'}</h2><span class="access-mode ${canExport?'can-export':'read-only'}">${canExport?'可导出':'只读'}</span></div>
    <form id="statsFilter" class="statistics-filter"><label>月份<input name="month" type="month" value="${monthNow()}" required></label><label>景点圈<select name="attraction_id"><option value="">全部</option>${opt(state.options.employee_circles||state.options.attractions)}</select></label><label>人员类别<select name="title"><option value="">CM/TR全部</option><option value="CM">CM</option><option value="TR">TR</option><option value="SUPERVISOR">主管</option></select></label><label>员工搜索<input name="keyword" placeholder="姓名/员工号"></label>
    ${canViewIssuers?'<details class="issuer-filters"><summary>管理层筛选<span hidden>已设置</span></summary><div><label>管理层被认可人群<select name="issuer_population"><option value="frontline">CM/TR</option><option value="supervisor">LEAD</option><option value="all">全部人群</option></select></label><label>管理层签卡人搜索<input name="issuer_keyword" placeholder="AM、OM等签卡人姓名/工号"></label></div></details>':''}
    <div class="statistics-actions"><button class="primary">查询统计</button>${canExport?' <button type="button" id="exportBtn" class="secondary">导出 Excel</button>':''}</div></form>
    <div class="stats-tools">${canExport?'<div id="recentExports" class="recent-exports"><span class="field-hint">正在加载最近导出记录…</span></div>':''}</div></section>
    <section class="statistics-views"><div class="statistics-view-tabs" role="tablist"><button type="button" class="primary" data-stats-view="month" role="tab" aria-selected="true">当月统计</button><button type="button" class="secondary" data-stats-view="trend" role="tab" aria-selected="false">月度趋势</button></div><label class="trend-span" hidden>回溯月数<select id="trendSpan">${TREND_SPANS.map(n=>`<option value="${n}"${n===6?' selected':''}>${n} 个月</option>`).join('')}</select></label></section><div id="statsResults"></div></div>`;
  const form=document.getElementById('statsFilter');
  if(['GSM','AM','OM'].includes(state.me.base_role_code||state.me.role_code)){
    const trial=document.createElement('details');
    trial.className='attendance-medals';
    trial.innerHTML='<summary>全勤勋章试行结果</summary><div data-statistics-medal-trial></div>';
    app.querySelector('.stats-tools').append(trial);
    trial.ontoggle=()=>{
      const host=trial.querySelector('[data-statistics-medal-trial]');
      if(trial.open&&!host.hasChildNodes())mountTrialMedalResults(host,{isCurrent:()=>request.isCurrent()});
    };
  }
  const preferenceKey=`recognition-v2:statistics-filters:${state.me.employee_no}`,queryButton=form.querySelector('button[type="submit"],button:not([type])'),resultsHost=document.getElementById('statsResults');
  try{applyStatisticsFilters(form,JSON.parse(localStorage.getItem(preferenceKey)||'{}'));}catch(_error){}
  if(listRestore?.filters)applyStatisticsFilters(form,listRestore.filters);
  const issuerFilters=form.querySelector('.issuer-filters');
  if(issuerFilters){
    const markIssuerFilters=()=>{
      const active=form.elements.issuer_population.value!=='frontline'||Boolean(form.elements.issuer_keyword.value.trim());
      issuerFilters.querySelector('summary span').hidden=!active;
      return active;
    };
    issuerFilters.open=markIssuerFilters();
    issuerFilters.addEventListener('input',markIssuerFilters);
  }
  if(state.me.admin_circles){
    form.elements.attraction_id.querySelector('option[value=""]')?.remove();
    if(!form.elements.attraction_id.value)form.elements.attraction_id.selectedIndex=0;
  }
  let loadSequence=0,disposeTrend=null,trendMode='total';
  const clearTrend=()=>{disposeTrend?.();disposeTrend=null;};
  registerPageCleanup(clearTrend);
  const saveFilters=()=>{try{localStorage.setItem(preferenceKey,JSON.stringify({month:form.elements.month.value,attraction_id:form.elements.attraction_id.value,title:form.elements.title.value,keyword:form.elements.keyword.value,issuer_population:form.elements.issuer_population?.value,issuer_keyword:form.elements.issuer_keyword?.value}))}catch(_error){}};
  const emptyMessage=formData=>{const values=Object.fromEntries(formData);if(String(values.keyword||'').trim())return '没有匹配当前姓名或员工号的参与计分人员';if(values.attraction_id)return '该景点圈本月没有参与计分人员';if(values.title)return `本月没有符合 ${values.title} 条件的参与计分人员`;return '本月尚无业务数据或参与计分人员'};
  const load=async()=>{if(!request.isCurrent())return;clearTrend();const requestId=++loadSequence,formData=[...new FormData(form)],qs=new URLSearchParams(formData.filter(([,v])=>v)),originalText=queryButton.textContent;saveFilters();queryButton.disabled=true;queryButton.textContent='查询中…';resultsHost.innerHTML='<section class="panel"><div class="empty">正在加载统计数据…</div></section>';try{const d=await api('/api/statistics?'+qs);if(requestId!==loadSequence||!request.isCurrent())return;const selectedTitle=d.title||'',averageLabel=selectedTitle?`${selectedTitle}小组平均分`:'CM/TR小组平均分',attractionSelect=form.elements.attraction_id,attractionLabel=attractionSelect.selectedOptions[0]?.textContent||'全部',updatedLabel=d.data_updated_at||'暂无业务更新',organizationBasis=d.organization_basis||'当前组织归属';resultsHost.innerHTML=`${recognitionRateSummary(d)}<section class="panel"><h2>员工综合分</h2><p class="statistics-scope">统计范围：${esc(d.month)} · ${esc(attractionLabel)} · ${esc(selectedTitle==='SUPERVISOR'?'主管':(selectedTitle||'CM/TR全部'))}；数据更新至 ${esc(updatedLabel)}；组织口径：${esc(organizationBasis)}；平均分按小组综合分 ÷ 筛选后参与计分人数计算。</p><div class="table-wrap statistics-hierarchy-scroll" role="region" aria-label="员工综合分表格" tabindex="0"><table class="statistics-hierarchy-table"><thead><tr><th>组织 / 员工</th><th>加分</th><th>扣分</th><th>全勤分</th><th>小组综合分</th><th>${esc(averageLabel)}</th></tr></thead><tbody>${statisticsHierarchyRows(d.hierarchy,emptyMessage(formData))}</tbody></table></div></section>${managementRecognitionCounts(d)}<div id="statisticsDetail"></div>`;bindStatisticsHierarchy(d,form,Object.fromEntries(formData),requestId===1?listRestore?.collapsed:undefined)}catch(error){if(requestId===loadSequence&&request.isCurrent())resultsHost.innerHTML=`<section class="panel"><div class="error">${esc(error.message)}</div></section>`}finally{if(requestId===loadSequence&&request.isCurrent()){queryButton.disabled=false;queryButton.textContent=originalText}}};
  const loadRecentExports=async()=>{if(!canExport)return;const host=document.getElementById('recentExports');if(!request.isCurrent())return;try{const data=await api('/api/statistics/my-exports');if(!request.isCurrent())return;host.innerHTML=data.items.length?`<details class="recent-export-history"><summary><strong>本人最近景点数据导出</strong><span>${data.items.length} 条记录</span></summary><div class="table-wrap"><table class="recent-export-table"><thead><tr><th>导出时间</th><th>月份</th><th>景点圈</th><th>Title</th><th>员工搜索</th><th>员工数</th></tr></thead><tbody>${data.items.map(row=>`<tr><td data-label="导出时间">${esc(row.exported_at)}</td><td data-label="月份">${esc(row.month)}</td><td data-label="景点圈">${esc(row.attraction_name)}</td><td data-label="Title">${esc(row.title)}</td><td data-label="员工搜索">${esc(row.keyword||'无')}</td><td data-label="员工数">${row.employee_count}</td></tr>`).join('')}</tbody></table></div></details>`:'<span class="field-hint">当前账号暂无景点数据导出记录</span>'}catch(error){if(!request.isCurrent()||error?.name==='AbortError')return;host.innerHTML=`<span class="field-hint">最近导出记录暂时无法加载：${esc(error.message)}</span>`}};
  const spanLabel=app.querySelector('.trend-span'),spanSelect=document.getElementById('trendSpan'),viewButtons=[...app.querySelectorAll('[data-stats-view]')];let statsView='month';
  const drawTrend=data=>{
    clearTrend();
    resultsHost.innerHTML=trendResultsHtml(data,trendMode);
    disposeTrend=mountTrendChart(resultsHost,data,trendMode);
    resultsHost.querySelectorAll('[data-trend-mode]').forEach(button=>button.onclick=()=>{
      if(trendMode===button.dataset.trendMode)return;
      trendMode=button.dataset.trendMode;
      drawTrend(data);
      resultsHost.querySelector(`[data-trend-mode="${trendMode}"]`)?.focus({preventScroll:true});
    });
    resultsHost.querySelectorAll('[data-trend-month]').forEach(button=>button.onclick=()=>{
      form.elements.month.value=button.dataset.trendMonth;
      viewButtons.find(node=>node.dataset.statsView==='month').click();
    });
  };
  const loadTrend=async()=>{if(!request.isCurrent())return;clearTrend();const requestId=++loadSequence,qs=new URLSearchParams();qs.set('month',form.elements.month.value||monthNow());if(form.elements.attraction_id.value)qs.set('attraction_id',form.elements.attraction_id.value);if(form.elements.title.value)qs.set('title',form.elements.title.value);qs.set('months',spanSelect.value);resultsHost.innerHTML='<section class="panel"><div class="empty">正在加载趋势数据…</div></section>';try{const d=await api('/api/statistics/trend?'+qs);if(requestId!==loadSequence||!request.isCurrent())return;drawTrend(d);}catch(error){if(requestId!==loadSequence||!request.isCurrent())return;resultsHost.innerHTML=`<section class="panel"><div class="empty">${esc(error.message)}</div></section>`;toast(error.message,true);}};
  const loadCurrent=()=>statsView==='trend'?loadTrend():load();
  viewButtons.forEach(button=>button.onclick=()=>{if(statsView===button.dataset.statsView)return;statsView=button.dataset.statsView;viewButtons.forEach(other=>{const on=other.dataset.statsView===statsView;other.className=on?'primary':'secondary';other.setAttribute('aria-selected',on?'true':'false');});spanLabel.hidden=statsView!=='trend';const exportButton=document.getElementById('exportBtn');if(exportButton)exportButton.hidden=statsView==='trend';loadCurrent();});
  spanSelect.onchange=()=>{if(statsView==='trend')loadCurrent();};
  form.onsubmit=e=>{e.preventDefault();if(!queryButton.disabled)loadCurrent()};
  if(canExport){
    const exportButton=form.querySelector('#exportBtn');
    const exportLabel=exportButton.textContent;
    exportButton.onclick=async()=>{
      if(exportButton.disabled||!form.elements.month.reportValidity())return;

      const filters=new URLSearchParams([...new FormData(form)].filter(([,value])=>value));
      const attractionLabel=filters.has('attraction_id')?form.elements.attraction_id.selectedOptions[0].textContent:'全部可见景点圈';
      const title=filters.get('title');
      const titleLabel=title==='SUPERVISOR'?'主管':(title||'CM/TR全部');
      const keyword=filters.get('keyword')?.trim()||'不限';
      const issuerScope=canViewIssuers
        ? `<p>管理层被认可人群：${esc(form.elements.issuer_population.selectedOptions[0].textContent)}；签卡人搜索：${esc(filters.get('issuer_keyword')||'全部')}</p>`
        : '';

      exportButton.disabled=true;
      exportButton.textContent='核对人数…';
      try{
        const preview=await api('/api/statistics/export-preview?'+filters,{cache:'no-store'});
        if(!request.isCurrent())return;

        const sheetsNote=preview.has_supervisor_sheets
          ? '<p class="field-hint">文件另外包含导出范围内的主管工作表。</p>'
          : '';
        const confirmed=await confirmModal('确认导出景点数据',`
          <p><strong>${esc(filters.get('month'))} · ${esc(attractionLabel)} · ${esc(titleLabel)}</strong></p>
          <p>员工搜索：${esc(keyword)}</p>
          ${issuerScope}
          <dl class="statistics-export-counts">
            <div><dt>预计参与计分</dt><dd>${esc(preview.employee_count)} 人</dd></div>
            <div><dt>整月 LOA / STA</dt><dd>${esc(preview.loa_count)} 人</dd></div>
            ${preview.archive_count?`<div><dt>停用后已删除（不计分）</dt><dd>${esc(preview.archive_count)} 人</dd></div>`:''}
          </dl>
          ${sheetsNote}
        `,'导出 Excel');
        if(!confirmed||!request.isCurrent())return;

        exportButton.textContent='准备导出…';
        await queueExport('/api/statistics/export?'+filters);
        if(request.isCurrent())toast('已加入导出任务，可继续其他工作');
      }catch(error){
        if(request.isCurrent())toast(error.message||'暂时无法完成导出，请稍后重试',true);
      }finally{
        exportButton.disabled=false;
        exportButton.textContent=exportLabel;
      }
    };
  }
  await Promise.all([loadCurrent(),loadRecentExports()]);
  if(listRestore&&request.isCurrent()&&loadSequence===1){
    if(listRestore.formFilters)applyStatisticsFilters(form,listRestore.formFilters);
    const row=[...resultsHost.querySelectorAll('[data-stats-node]')].find(node=>node.dataset.statsNode===listRestore.node);
    const button=row?.querySelector('[data-stats-detail="'+CSS.escape(listRestore.kind||'')+'"]');
    const table=resultsHost.querySelector('.statistics-hierarchy-scroll');
    if(table&&listRestore.tableScroll!==undefined)table.scrollLeft=listRestore.tableScroll;
    if(table&&listRestore.tableScrollTop!==undefined)table.scrollTop=listRestore.tableScrollTop;
    button?.focus({preventScroll:true});
    const shell=app.closest('.app-shell');
    if(shell&&listRestore.shellScroll!==undefined)shell.scrollTop=listRestore.shellScroll;
    if(listRestore.scrollY!==undefined)window.scrollTo({left:listRestore.scrollX,top:listRestore.scrollY,behavior:'instant'});
  }
}

export { renderStatistics, renderStatisticsDetail, statisticsDetailContext };
