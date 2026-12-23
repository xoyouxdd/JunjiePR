import { queueExport } from './export-tasks.js';
// Declaration statistics and record detail presentation.
import { api, json } from './api.js';
import { toast } from './toast.js';
import { beginViewRequest, registerPageCleanup, unregisterPageCleanup } from './context.js';
import { confirmModal, formModal } from './dialogs.js';
import { bindFilePreviews } from './files.js';
import { openOriginalUpgrade } from './deduction-event.js';
import { deductionDateAction, openDeductionDateCorrection } from './deduction-dates.js';
import { declarationMaterialUploader, deductionLevelLabel, esc, fmt, monthNow, portalPath } from './format.js';
import { refreshActionBadge } from './navigation.js';
import { app, has, state } from './state.js';

const declarationLevelTones={STATEMENT:0,MEMO:1,WARNING_1:2,WARNING_2:3};
let disposeDeclarationSearch=null;

function declarationLevelTone(code){if(Object.prototype.hasOwnProperty.call(declarationLevelTones,code))return declarationLevelTones[code];return [...String(code||'')].reduce((n,ch)=>n+ch.charCodeAt(0),0)%6;}

function declarationStatusBadge(value){const tone=value==='已生效'?'ok':value==='已作废'?'danger':'warn';return `<span class="badge status-chip ${tone}">${esc(value)}</span>`;}

function currentDeclarationUpgrade(row){
  return row.upgrade_links?.find(link=>['awaiting_material','pending','approved'].includes(link.status));
}

function declarationWorkLabel(link){
  return link.status_name||({rejected:'审核不通过',approved:'已升级',pending:'待审核',awaiting_material:'待材料就绪'})[link.status]||link.status;
}

function declarationAssociationButtons(link,rowId){
  const labels={source_first:'首次声明',source_second:'第二次声明'};
  return link.records.filter(item=>item.id!==rowId).map(item=>
    `<button type="button" class="declaration-related-link" data-declaration-related="${item.id}">${esc(labels[item.role]||'对应'+item.level_name)} #${item.id} ↗</button>`
  ).join('');
}

function declarationRecordCard(row,levels=[],types=[],readOnly=false){
  const original=row.original_upgrade;
  const escalation=row.warning_escalation;
  const originalHistory=original?`<details class="declaration-original-upgrade-log">
    <summary>原单升级记录</summary>
    <div class="declaration-original-upgrade-detail">
      <div class="original-upgrade-comparison" aria-label="升级时的登记分值">
        <div><span>原登记 · ${esc(original.original_month)}</span><strong>${esc(original.original_level)} · ${esc(original.original_points)} 分</strong></div>
        <div class="original-upgrade-result"><span>升级结果 · ${esc(row.deduction_month)}</span><strong>${esc(original.result_level)} · ${esc(original.result_points)} 分</strong></div>
      </div>
      <dl>
        <div><dt>GSM 确认</dt><dd>${esc(original.decided_by)} <time>${esc(original.decided_at)}</time></dd></div>
        <div><dt>MOD 确认</dt><dd>${esc(original.mod_name)} <time datetime="${esc(original.mod_confirmed_on)}">${esc(original.mod_confirmed_on)}</time></dd></div>
        <div><dt>处理说明</dt><dd>${esc(original.reason)}</dd></div>
      </dl>
    </div>
  </details>`:'';
  const material=row=>row.document_url?`<button type="button" class="secondary declaration-material" data-file-preview="${esc(row.document_url)}" data-file-kind="pdf" data-file-title="${esc(row.employee_name)}的处分材料">查看材料</button> <a class="secondary declaration-material" href="${esc(portalPath(row.document_url))}" download>下载材料</a>`:'<span class="field-hint">暂无可查看材料</span>';
  const standalone=row=>!row.upgrade_request_id&&!row.upgrade_role&&!row.upgrade_links?.length&&!row.used_as_prior_warning;
  const admin=()=>!readOnly&&has('SYSTEM_ADMIN');
  const editable=row=>admin()&&standalone(row)&&['active','pending_material','material_failed'].includes(row.raw_status);
  const type=row=>admin()&&standalone(row)&&['active','pending_material','material_failed','void'].includes(row.raw_status)?`<select class="declaration-type-select" aria-label="修改${esc(row.employee_name)}的处分类型" data-correct-type="${row.id}">${row.retired_type?`<option disabled selected value="">${esc(row.type_name)}（已合并）</option>`:''}${types.filter(x=>x.active!==false||x.id===row.type_id).map(x=>`<option value="${x.id}" ${x.id===row.type_id?'selected':''}>${esc(x.name)}</option>`).join('')}</select>`:esc(row.type_name);
  const actions=row=>!readOnly&&!(row.retired_type&&row.raw_status==='void')&&standalone(row)&&((admin()&&(editable(row)||row.raw_status==='void'))||row.can_gsm_correct)?`<button type="button" class="secondary declaration-status-action" data-declaration-action="${row.raw_status==='void'?'restore':'void'}" data-record-id="${row.id}">${row.raw_status==='void'?'还原':'作废'}</button>`:'';
  const level=row=>editable(row)?`<select class="declaration-level-select" aria-label="修改${esc(row.employee_name)}的处分等级" data-correct-level="${row.id}" data-original-level="${row.level_id}">${levels.filter(x=>Object.hasOwn(declarationLevelTones,x.code)&&(!original||x.code!=='STATEMENT')).map(x=>`<option value="${x.id}" ${x.id===row.level_id?'selected':''}>${esc(deductionLevelLabel(x,row.is_intern))}${row.is_intern?` · ${fmt(x.points)} 分`:``}</option>`).join('')}</select>`:`<span class="badge declaration-level tone-${declarationLevelTone(row.level_code)}">${esc(row.level_name)}</span>`;
  const classification=row=>`<div class="declaration-classification"><label><span>类型</span>${type(row)}</label><label><span>等级</span>${level(row)}</label></div>`;
  const history=(row.upgrade_links||[]).filter(link=>['rejected','reclassified'].includes(link.status)).map(link=>
    `<div class="declaration-link-row"><span>工单 #${link.request_id} · ${esc(declarationWorkLabel(link))}</span>${declarationAssociationButtons(link,row.id)}</div>`
  ).join('');
  let reason=row.raw_status==='void'?'本条已作废，不计入绩效扣分，原记录和材料留档。':row.raw_status!=='active'?'本条尚未生效，当前不扣分。':row.upgrade_role==='source_second'?'本条是触发升级的第二次声明，不单独扣分；请查看对应备忘录或警告。':row.upgrade_role==='source_first'?(row.actual_points>0?'首次声明的扣分保留；对应备忘录或警告的扣分单独列示。':'首次声明单独计分，是否扣分按本条所属月份判断。'):row.upgrade_role==='result'?'由两张原声明升级生成，实际扣分按本条所属月份判断。':'实际扣分按本条记录所属月份及业务状态判断。';
  if(row.loa_excluded)reason+=' 本条所属月份为 LOA，不计入该月绩效，原登记分数保留。';
  if(row.original_month_history)reason=`本单已在 ${row.deduction_month} 重新生效，原月份保留记录和材料。`;
  const points=Number.isFinite(row.actual_points)?(row.actual_points?'−'+row.actual_points:'0'):'—';
  const uploader=declarationMaterialUploader(row);
  return `<article class="declaration-record ${row.upgrade_role==='result'?'declaration-upgrade-result':''}" data-declaration-record="${row.id}"><header class="declaration-record-heading"><div class="declaration-card-identity"><strong>${esc(row.employee_name)}</strong><small>${esc(row.employee_no)}</small><span class="field-hint">${esc(row.level_name)} #${row.id}</span>${declarationStatusBadge(row.business_status)}${original?'<span class="badge ok">已原单升级</span>':''}</div></header>
    <div class="declaration-record-context"><time>${row.incident_on?'生效日':'事件日期'} ${esc(row.occurred_on)}</time>${row.deduction_month?`<span>绩效月份 ${esc(row.deduction_month)}</span>`:''}</div>${classification(row)}
    <p class="declaration-description">${esc(row.description)}</p>${row.handling_status?`<p class="field-hint">${esc(row.handling_status)}</p>`:''}
    ${escalation?`<p class="declaration-description"><strong>二级警告升级备注</strong> ${esc(escalation.reason)}
      <br><small class="field-hint">历史一级警告 #${esc(escalation.prior_record_id)} · ${esc(escalation.operator_name)} · ${esc(escalation.confirmed_at)}</small></p>`:''}
    ${(row.warning_withdrawals||[]).map(entry=>`<p class="declaration-description"><strong>二级警告撤回备注</strong> ${esc(entry.reason)}
      <br><small class="field-hint">历史一级警告 #${esc(entry.prior_record_id)} · ${esc(entry.operator_name)} · ${esc(entry.withdrawn_at)}</small>
      <br><small class="field-hint">原升级备注 ${esc(entry.escalation_reason)}</small></p>`).join('')}
    <section class="declaration-score${row.original_month_history?' declaration-original-month-score':''}" aria-label="本条记录计分说明">
      ${row.original_month_history?`<div class="declaration-score-summary"><strong>${esc(original.original_month)} 本月不计分</strong><small>原单与材料留档 · 生效月 ${esc(row.deduction_month)}</small></div>`:`<span class="declaration-score-status">${esc(row.score_status||row.business_status)}</span>`}
      <span class="declaration-performance-score">实际扣分 <strong>${points}</strong> 分</span>
    </section>
    <div class="declaration-operations"><div class="declaration-material-actions">${material(row)}</div>
      ${!readOnly&&row.can_upgrade_original?`<button type="button" class="secondary declaration-original-upgrade-button" data-original-upgrade="${row.id}">原单升级 <span aria-hidden="true">›</span></button>`:''}
      ${!readOnly&&row.can_gsm_correct&&row.raw_status!=='void'?`<button type="button" class="secondary" data-gsm-correct-level="${row.id}">更正扣分</button>`:''}
      ${!readOnly?deductionDateAction(row):''}
      ${actions(row)}
    </div>
    ${originalHistory}
    ${uploader?`<p class="field-hint">${uploader}</p>`:''}
    <details class="declaration-card-details"><summary>详情${history?'及审核历史':''}</summary><div class="declaration-record-context"><span>${esc(row.attraction_name)}</span>${row.incident_on?`<span>原事件日期 ${esc(row.incident_on)}</span>`:'' }<span>登记人：${esc(row.submitter_name)} · ${esc(row.submitted_at)}</span><span>${esc(row.material_status)}</span></div>
    <p class="declaration-score-reason">${esc(reason)}</p><p class="declaration-registered-score">原登记分数 ${original?esc(original.original_points):Number.isFinite(row.registered_points)?esc(row.registered_points):'—'} 分</p>
    ${row.void_reason?`<p class="declaration-void-note">作废原因：${esc(row.void_reason)}</p>`:''}${history}</details></article>`;
}

function declarationRecordDetails(row,levels,types,related,group){
  const work=currentDeclarationUpgrade(row);
  const member=role=>related.get(work?.records.find(item=>item.role===role)?.id);
  const left=member('source_first')||row;
  const result=member('result');
  const correctMonth=has('ARCHIVED_SCORE_CORRECT')&&work?.status==='approved'&&work.confirmed_month&&
    result?.raw_status==='active'&&!result.warning_escalation&&!result.used_as_prior_warning&&result.deduction_month!==work.confirmed_month;
  const right=work?`<header class="declaration-upgrade-heading"><strong>工单 #${work.request_id}</strong><span class="badge warn">${esc(declarationWorkLabel(work))}</span></header>
    ${correctMonth?`<button type="button" class="secondary" data-correct-work-month="${work.request_id}">更正计分月份</button>`:''}
    ${has('SYSTEM_ADMIN')&&result?.can_escalate_warning?`<button type="button" class="secondary" data-escalate-warning="${work.request_id}">升级为二级警告</button>`:''}
    ${has('SYSTEM_ADMIN')&&result?.can_withdraw_warning?`<button type="button" class="secondary" data-withdraw-warning="${work.request_id}">撤回二级警告</button>`:''}
    <div class="declaration-upgrade-records" data-declaration-upgrade-records>${['source_second','result'].map(role=>{
      const record=member(role);
      if(!record||record.id===left.id)return '';
      const label=role==='source_second'?'第二张声明':record.level_name;
      return `<details class="declaration-upgrade-member" name="${esc(group)}-links-${row.id}" data-declaration-member="${record.id}"${record.id===row.id?' open':''}>
        <summary class="declaration-summary"><strong>${esc(label)} #${record.id}</strong><time datetime="${esc(record.occurred_on)}">${esc(record.occurred_on)}</time></summary>
        ${declarationRecordCard(record,levels,types,true)}</details>`;
    }).join('')}</div>`:left.upgrade_slot_open?`<div class="declaration-upgrade-placeholder"><strong>等待第二张声明</strong><p>三个月内如有符合规则的第二张声明，可发起升级。</p></div>`:'';
  return `<section class="declaration-pair" data-declaration-pair="${left.id}"><div class="declaration-original">${declarationRecordCard(left,levels,types,left.id!==row.id||row.original_month_history)}</div><aside class="declaration-upgrade-side" data-declaration-side${right?' data-default-side':' hidden'}>${right}<div data-declaration-relation-view class="declaration-relation-view" aria-live="polite" hidden></div></aside></section>`;
}

async function renderDeclarationStatistics(){
  disposeDeclarationSearch?.();
  if(!has('DECLARATION_STATS_VIEW')){app.innerHTML='<section class="panel"><div class="error">当前账号没有声明登记统计查看权限</div></section>';return;}
  const request=beginViewRequest();
  const focus=state.declarationRecordFocus;
  delete state.declarationRecordFocus;
  const initialParams=new URLSearchParams({month:focus?.month||monthNow(),status:focus?'':'current'});
  if(focus)initialParams.set('keyword','#'+focus.id);
  const initial=await api('/api/declaration-statistics?'+initialParams);
  if(!request.isCurrent())return;
  const levelOptions=initial.levels.map(row=>`<option value="${row.id}">${esc(row.name)}</option>`).join('');
  const circleOptions=initial.attractions.map(row=>`<option value="${row.id}">${esc(row.name)}</option>`).join('');
  const typeOptions=initial.types.map(row=>`<option value="${row.id}">${esc(row.name)}</option>`).join('');
  const canExport=has('DECLARATION_STATS_EXPORT');
  const defaultSearchHint='可输入部分姓名、工号或 #声明编号，也可从候选中选择';
  if(!request.write(`<div class="section-gap declaration-statistics-page">
    <section class="panel">
      <div class="statistics-page-heading"><h2>声明登记统计</h2><span class="access-mode ${canExport?'can-export':'read-only'}">${canExport?'可导出':'只读'}</span></div>
      <p>汇总全部处分等级的登记事件；景点圈按登记时归属统计，升级关联记录不重复计数。</p>
      <form id="declarationFilter" class="statistics-filter declaration-filter">
        <label>月份<input name="month" type="month" value="${monthNow()}" required></label>
        <label>景点圈<select name="attraction_id"><option value="">全部景点圈</option>${circleOptions}</select></label>
        <label>处分等级<select name="level_id"><option value="">全部等级</option>${levelOptions}</select></label>
        <label>处分类型<select name="type_id"><option value="">全部类型</option>${typeOptions}</select></label>
        <label>业务状态<select name="status" title="默认全部状态包含已生效、审核中、待补材料"><option value="current">全部状态</option><option value="">全部含作废</option>${['已生效','待补材料','审核中','已作废'].map(name=>`<option value="${name}">${name}</option>`).join('')}</select></label>
        <div class="declaration-search">
          <label for="declarationEmployeeSearch">员工搜索</label>
          <div class="declaration-search-control">
            <input id="declarationEmployeeSearch" name="keyword" placeholder="输入姓名或工号，支持模糊查询" autocomplete="off" inputmode="search" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="declarationEmployeeResults" aria-describedby="declarationEmployeeHint">
            <div id="declarationEmployeeResults" class="employee-search-results" role="listbox" aria-label="匹配员工" hidden></div>
          </div>
        </div>
        <small class="field-hint declaration-search-hint" id="declarationEmployeeHint" aria-live="polite">${defaultSearchHint}</small>
        <div class="statistics-actions">
          <button type="submit" class="primary">查询</button>
          <button type="reset" class="secondary">重置</button>
          ${canExport?'<button type="button" class="secondary" id="declarationExport">导出 Excel</button>':''}
        </div>
      </form>
    </section>
    <div id="declarationResults"></div>
  </div>`))return;
  const form=document.getElementById('declarationFilter'),host=document.getElementById('declarationResults');
  if(focus){
    form.elements.month.value=focus.month;
    form.elements.keyword.value='#'+focus.id;
    form.elements.status.value='';
  }
  const isCurrent=()=>request.isCurrent()&&app.contains(form);
  const ensureCurrentEdit=()=>{if(!isCurrent()||!has('SYSTEM_ADMIN'))throw new Error('页面或账号已变化，请关闭弹窗后重新查询');};
  let sequence=0;
  const show=(data,focusId)=>{
    const details=data.detail_records||data.records;
    const related=new Map([...details,...(data.related_records||[])].map(row=>[row.id,row]));
    const bindRelations=detail=>{
      const triggers=new WeakMap();
      detail.onclick=event=>{
        const summary=event.target.closest('[data-declaration-member] > summary');
        const member=summary?.parentElement;
        if(member&&!member.open&&matchMedia('(max-width: 760px)').matches){
          // The native accordion closes its previous member above this summary.
          requestAnimationFrame(()=>{
            if(!member.open||!member.closest('[data-declaration-list-row][open]')||!summary.getClientRects().length)return;
            const top=Math.max(0,document.querySelector('.app-topbar')?.getBoundingClientRect().bottom??0);
            const tabs=document.getElementById('tabs');
            const bottom=tabs?.getClientRects().length?tabs.getBoundingClientRect().top:innerHeight;
            const summaryTop=summary.getBoundingClientRect().top;
            const headingBottom=member.querySelector('.declaration-record-heading').getBoundingClientRect().bottom;
            if(summaryTop<top||headingBottom>bottom)window.scrollBy({top:summaryTop-top-8,behavior:'instant'});
          });
        }
        const button=event.target.closest('[data-declaration-related],[data-declaration-relation-close]');
        if(!button)return;
        const pair=button.closest('[data-declaration-pair]');
        const side=pair.querySelector('[data-declaration-side]');
        const area=side.querySelector('[data-declaration-relation-view]');
        const records=side.querySelector('[data-declaration-upgrade-records]');
        if(button.hasAttribute('data-declaration-relation-close')){
          area.hidden=true;
          area.replaceChildren();
          if(records)records.hidden=false;
          side.hidden=!side.hasAttribute('data-default-side');
          triggers.get(area)?.focus({preventScroll:true});
          return;
        }
        const row=related.get(Number(button.dataset.declarationRelated));
        if(!row)return;
        if(!area.contains(button))triggers.set(area,button);
        const links=(row.upgrade_links||[]).filter(link=>!['rejected','reclassified'].includes(link.status)).map(link=>declarationAssociationButtons(link,row.id)).join('');
        side.hidden=false;
        area.hidden=false;
        if(records)records.hidden=true;
        area.innerHTML=`<div class="declaration-relation-heading"><h3>关联记录 · ${esc(row.level_name)} #${row.id}</h3><button type="button" class="secondary" data-declaration-relation-close>收起关联</button></div>${declarationRecordCard(row,data.levels,data.types,true)}${links?`<div class="declaration-link-row declaration-upgrade-links">${links}</div>`:''}`;
        bindFilePreviews(area);
        area.querySelector('[data-declaration-relation-close]').focus({preventScroll:true});
        if(matchMedia('(max-width: 760px)').matches)area.scrollIntoView({block:'nearest'});
      };
    };
    const openDetails=(detail,rows)=>{
      const group=`declaration-list-${detail.dataset.declarationCircleDetail??detail.dataset.declarationLevelDetail}`;
      detail.innerHTML=rows.length?rows.map(row=>`<details class="declaration-list-row" data-declaration-list-row="${row.id}" name="${esc(group)}">
        <summary class="declaration-summary"><span class="declaration-summary-person"><strong>${esc(row.employee_name)}</strong><small>${esc(row.employee_no)}</small><time datetime="${esc(row.occurred_on)}">${esc(row.occurred_on)}</time></span><span class="declaration-summary-action"><span>查看内容 ›</span><span>收起内容 ⌃</span></span></summary>
        <div class="declaration-cards declaration-list-content"></div></details>`).join(''):'<div class="empty">当前范围没有符合条件的记录</div>';
      detail.querySelectorAll('[data-declaration-list-row]').forEach((item,index)=>{
        const content=item.lastElementChild;
        item.addEventListener('toggle',()=>{
          if(!item.open||content.hasChildNodes())return;
          content.innerHTML=declarationRecordDetails(rows[index],data.levels,data.types,related,group);
          bindFilePreviews(content);bindLevelCorrections(content,data);bindRelations(content);
          const warningButton=content.querySelector('[data-escalate-warning],[data-withdraw-warning]');
          if(warningButton)warningButton.onclick=async()=>{
            const withdrawal=warningButton.dataset.withdrawWarning;
            const workId=withdrawal||warningButton.dataset.escalateWarning;
            const url='/api/archived-scores/upgrades/'+workId+'/warning-escalation'+(withdrawal?'/withdrawal':'');
            const title=withdrawal?'撤回二级警告':'升级为二级警告', label=withdrawal?'撤回备注':'升级备注';
            try{
              const p=await api(url);
              if(!isCurrent())return;
              const effect=withdrawal
                ?`<p>原工单恢复为一级警告，${esc(p.month)} 的登记扣分由 ${fmt(p.old_points)} 分改为 ${fmt(p.new_points)} 分。</p>
                  ${p.new_actual_points!==p.new_points?`<p>本月实际扣分 ${fmt(p.new_actual_points)} 分。</p>`:''}
                  <p>历史一级警告 #${p.prior_record_id} 的扣分保留，撤回后可供后续新一级警告匹配。</p>`
                :`<p>历史一级警告 #${p.prior_record_id} · ${esc(p.prior_effective_on)} · ${esc(p.prior_type_name)}，保留扣分 ${fmt(p.prior_points)} 分。</p>
                  <p>本条在 ${esc(p.month)} 的扣分由 ${fmt(p.old_points)} 分改为 ${fmt(p.new_points)} 分，两条警告合计扣 ${fmt(p.total_points)} 分。</p>`;
              const saved=await formModal(title,`工单 #${p.work_id} · ${esc(p.employee_name)} · 警告 #${p.record_id}`,
                `${effect}<label>${label}<textarea name="reason" maxlength="500" required></textarea></label>`,
                withdrawal?'确认撤回':'确认升级',{lockWhileSubmitting:true,onSubmit:async modal=>{
                  ensureCurrentEdit();
                  const reason=modal.elements.reason.value.trim();
                  if(!reason)throw new Error('请填写'+label);
                  await api(url,json('POST',{reason,confirmation:p.confirmation}));
                }});
              if(saved&&isCurrent()){
                if(form.elements.level_id.value&&form.elements.level_id.value!==String(p.target_level_id))form.elements.level_id.value='';
                toast(withdrawal?'已撤回二级警告，原工单恢复为一级警告':'已在原工单升级为二级警告');
                void refreshActionBadge();
                await load(rows[index].id);
              }
            }catch(error){if(isCurrent())toast(error.message,true);}
          };
          const monthButton=content.querySelector('[data-correct-work-month]');
          if(monthButton)monthButton.onclick=async()=>{
            const url='/api/archived-scores/upgrades/'+monthButton.dataset.correctWorkMonth+'/month';
            try{
              const p=await api(url);
              if(!isCurrent())return;
              const saved=await formModal('更正计分月份',`工单 #${p.work_id} · ${esc(p.employee_name)} · 升级结果 #${p.record_id}`,
                `<p>原审核确认日 ${esc(p.resolved_at.slice(0,10))}</p><p>${esc(p.old_month)} 移出扣分 ${fmt(p.old_deduction)} 分，${esc(p.new_month)} 计入扣分 ${fmt(p.new_deduction)} 分。</p><label>更正原因<textarea name="reason" maxlength="500" required></textarea></label>`,
                '确认更正',{lockWhileSubmitting:true,onSubmit:async form=>{
                  ensureCurrentEdit();
                  const reason=form.elements.reason.value.trim();
                  if(!reason)throw new Error('请填写更正原因');
                  await api(url,json('POST',{reason,confirmation:p.confirmation}));
                }});
              if(saved&&isCurrent()){toast('计分月份已更正');await load(rows[index].id);}
            }catch(error){if(isCurrent())toast(error.message,true);}
          };
          const upgrade=content.querySelector('[data-original-upgrade]');
          if(upgrade)upgrade.onclick=async()=>{
            try{
              if(await openOriginalUpgrade(Number(upgrade.dataset.originalUpgrade),isCurrent)&&isCurrent()){
                toast('原单已升级');
                await load(Number(upgrade.dataset.originalUpgrade));
              }
            }catch(error){if(isCurrent())toast(error.message,true);}
          };
        });
      });
    };
    const cards=`<div class="declaration-kpis"><div class="trend-card declaration-total"><span class="trend-card-label">总记录数</span><strong>${data.total_records}</strong></div><div class="trend-card declaration-total"><span class="trend-card-label">涉及人数</span><strong>${data.employee_count}</strong></div>${data.levels.filter(row=>!data.protected_counts||row.code==='STATEMENT').map(row=>`<div class="trend-card declaration-kpi tone-${declarationLevelTone(row.code)}"><span class="trend-card-label">${esc(row.name)}</span><strong>${row.count}</strong></div>`).join('')}</div>`;
    const statuses=`<div class="declaration-statuses">${Object.entries(data.statuses).map(([name,count])=>`<span class="declaration-status-count">${declarationStatusBadge(name)}<strong>${count} 条</strong></span>`).join('')}</div>`;
    const displayCircles=[...data.circles];
    for(const row of details)if(!displayCircles.some(c=>c.attraction_id===row.attraction_id))displayCircles.push({attraction_id:row.attraction_id,attraction_name:row.attraction_name,record_count:0,employee_count:0,levels:[]});
    const circles=displayCircles.map(circle=>{
      const key=circle.attraction_id===null?'none':String(circle.attraction_id);
      const rows=details.filter(row=>(row.attraction_id===null?'none':String(row.attraction_id))===key);
      const displayLevels=data.levels.filter(level=>rows.some(row=>(row.group_level_id??row.level_id)===level.id)).map(level=>({...level,count:circle.levels.find(item=>item.id===level.id)?.count||0,details:rows.filter(row=>(row.group_level_id??row.level_id)===level.id).length}));
      return `<section class="declaration-circle"><button type="button" class="declaration-circle-toggle" data-declaration-circle="${esc(key)}" aria-expanded="false"><strong>${esc(circle.attraction_name)}</strong><span>${circle.record_count} 条计入汇总 · ${rows.length} 条明细</span><span aria-hidden="true">⌄</span></button><div class="declaration-inline" data-declaration-circle-detail="${esc(key)}" hidden></div><div class="declaration-levels">${displayLevels.map(level=>`<div class="declaration-level-item"><button type="button" class="declaration-level-toggle tone-${declarationLevelTone(level.code)}" data-declaration-level="${esc(key)}:${level.id}" aria-expanded="false"><span>${esc(level.name)}</span><strong>${level.count} 条计入汇总 · ${level.details} 条明细</strong><span aria-hidden="true">⌄</span></button><div class="declaration-inline" data-declaration-level-detail="${esc(key)}:${level.id}" hidden></div></div>`).join('')}</div></section>`;
    }).join('')||'<div class="empty">当前筛选范围暂无声明登记记录</div>';
    const protectedCounts=data.protected_counts;
    const protectedSummary=protectedCounts?`<section class="panel"><h2>当月处分数量</h2><p class="statistics-scope">按所选月份和景点圈汇总</p><div class="declaration-statuses">${data.levels.filter(level=>['MEMO','WARNING_1','WARNING_2'].includes(level.code)).map(level=>`<span>${esc(level.name)} <strong>${Number(protectedCounts[level.code]||0)} 份</strong></span>`).join('')}</div></section>`:'';
    host.innerHTML=`${protectedSummary}<section class="panel"><h2>${protectedCounts?'普通声明汇总':'月度汇总'}</h2><p class="statistics-scope">${esc(data.month)} · ${data.total_records} 条记录；展开景点圈或处分等级查看列表，点击单条查看内容。</p>${cards}${statuses}<div class="declaration-circle-list">${circles}</div></section>`;
    host.querySelectorAll('[data-declaration-circle]').forEach(button=>button.onclick=()=>{const key=button.dataset.declarationCircle,detail=host.querySelector(`[data-declaration-circle-detail="${key}"]`),open=detail.hidden;detail.hidden=!open;button.setAttribute('aria-expanded',String(open));if(open)openDetails(detail,details.filter(row=>(row.attraction_id===null?'none':String(row.attraction_id))===key));else detail.replaceChildren();});
    host.querySelectorAll('[data-declaration-level]').forEach(button=>button.onclick=()=>{const key=button.dataset.declarationLevel,[circleId,levelId]=key.split(':'),detail=host.querySelector(`[data-declaration-level-detail="${key}"]`),open=detail.hidden;detail.hidden=!open;button.setAttribute('aria-expanded',String(open));if(open)openDetails(detail,details.filter(row=>(row.attraction_id===null?'none':String(row.attraction_id))===circleId&&String(row.group_level_id??row.level_id)===levelId));else detail.replaceChildren();});
    const focused=details.find(row=>row.id===focusId);
    if(focused){
      const key=focused.attraction_id??'none';
      host.querySelector(`[data-declaration-circle="${key}"]`)?.click();
      const card=host.querySelector(`[data-declaration-list-row="${focusId}"]`);
      if(card){card.open=true;requestAnimationFrame(()=>{if(isCurrent())card.scrollIntoView({block:'center'});});}
    }
  };
  const bindLevelCorrections=(detail,data)=>{
    detail.querySelectorAll('[data-correct-deduction-date]').forEach(button=>button.onclick=async()=>{
      const rowId=Number(button.dataset.correctDeductionDate);
      const saved=await openDeductionDateCorrection(rowId,()=>isCurrent()&&button.isConnected);
      if(saved&&isCurrent()){
        form.elements.month.value=saved.deduction_month;
        await load(rowId);
      }
    });
    detail.querySelectorAll('[data-correct-type]').forEach(select=>select.onchange=async()=>{
      const row=(data.detail_records||data.records).find(x=>x.id===Number(select.dataset.correctType)),typeId=Number(select.value);
      select.value=row.retired_type?'':String(row.type_id);if(!typeId||typeId===row.type_id)return;
      const target=data.types.find(x=>x.id===typeId);
      const saved=await formModal('修改处分类型',`<p>${esc(row.employee_name)} · ${esc(row.employee_no)}</p><p>${esc(row.type_name)} → ${esc(target.name)}</p><p>统计分类将更新，扣分按更正后的类别规则核算；原材料和登记内容保留。</p>`, '<label>修改原因<textarea name="reason" maxlength="500" required></textarea></label>','确认修改',{lockWhileSubmitting:true,onSubmit:async f=>{
        ensureCurrentEdit();
        const reason=f.elements.reason.value.trim();if(!reason)throw new Error('请填写修改原因');
        await api('/api/deductions/'+row.id+'/type',json('PATCH',{type_id:typeId,expected_type_id:row.type_id,expected_level_id:row.level_id,expected_status:row.raw_status,reason}));
      }});if(saved&&request.isCurrent())await load();
    });
    detail.querySelectorAll('[data-declaration-action]').forEach(button=>button.onclick=async()=>{
      const row=(data.detail_records||data.records).find(x=>x.id===Number(button.dataset.recordId)),action=button.dataset.declarationAction,label=action==='restore'?'还原':'作废';
      let check;
      if(action==='restore'){
        try{check=await api('/api/deductions/'+row.id+'/correction-preview?action=restore');}
        catch(error){if(isCurrent())toast(error.message,true);return;}
        if(!isCurrent())return;
      }
      const candidates=check?.records||[];
      const sameDay=candidates.length?`<p>该员工同日还有其他记录，请按编号核对原单与材料。</p>
        <ul class="deduction-event-matches">${candidates.map(item=>`<li><strong>#${esc(item.id)} · ${esc(item.incident_on)} · ${esc(item.type_name)} · ${esc(item.level_name)}</strong><p>${esc(item.description)}</p></li>`).join('')}</ul>
        <label>不同事件的说明<textarea name="different_event_reason" maxlength="500" required></textarea></label>`:'';
      const saved=await formModal(label+'记录',`<p>${esc(row.employee_name)} · ${esc(row.employee_no)} · ${esc(row.type_name)} · ${esc(row.level_name)}</p><p>${action==='restore'?'恢复作废前状态，并按原计分月份核算。':'作废后该记录退出计分，保留历史记录和材料。'}</p>`,
        sameDay+'<label>操作原因<textarea name="reason" maxlength="500" required></textarea></label>','确认'+label,{lockWhileSubmitting:true,onSubmit:async f=>{
        if(!isCurrent()||!row.can_gsm_correct&&!has('SYSTEM_ADMIN'))throw new Error('页面或账号已变化，请重新查询');
        const reason=f.elements.reason.value.trim();if(!reason)throw new Error('请填写操作原因');
        const differentEventReason=f.elements.different_event_reason?.value.trim();
        if(candidates.length&&!differentEventReason)throw new Error('请确认并填写不同事件的说明');
        await api('/api/deductions/'+row.id+'/'+action,json('POST',{
          reason,expected_status:row.raw_status,expected_voided_at:row.voided_at,expected_type_id:row.type_id,expected_level_id:row.level_id,
          ...(candidates.length?{different_event_reason:differentEventReason,event_confirmation:check.confirmation}:{}),
        }));
      }});if(saved&&request.isCurrent())await load();
    });

    detail.querySelectorAll('[data-gsm-correct-level]').forEach(button=>button.onclick=async()=>{
      const id=Number(button.dataset.gsmCorrectLevel);
      try{
        const preview=await api('/api/deductions/'+id+'/correction-preview?action=level');
        if(!isCurrent())return;
        const levels=preview.levels.filter(level=>level.id!==preview.level_id);
        const saved=await formModal(`更正扣分 · #${id}`,`计分月份 ${esc(preview.month)} · 当前 ${esc(preview.level_name)}`,`
          <label>更正后的处分<select name="level_id" required><option value="">请选择</option>${levels.map(level=>`<option value="${level.id}">${esc(level.name)} · ${fmt(level.points)} 分</option>`).join('')}</select></label>
          <p class="field-hint" data-correction-points aria-live="polite">当前实际扣分 ${fmt(preview.actual_points)} 分</p>
          <label>更正原因<textarea name="reason" maxlength="500" required></textarea></label>
        `,'确认更正',{lockWhileSubmitting:true,onReady:form=>{
          const select=form.elements.level_id,points=form.querySelector('[data-correction-points]');
          select.onchange=()=>{
            const selected=levels.find(level=>level.id===Number(select.value));
            points.textContent=`当前实际扣分 ${fmt(preview.actual_points)} 分`+(selected?` → 更正后 ${fmt(selected.actual_points)} 分`:'');
          };
        },onSubmit:async form=>{
          if(!isCurrent())throw new Error('页面或账号已变化，请重新查询');
          const reason=form.elements.reason.value.trim(),levelId=Number(form.elements.level_id.value);
          if(!levels.some(level=>level.id===levelId)||!reason)throw new Error('请选择级别并填写更正原因');
          await api('/api/deductions/'+id+'/level',json('PATCH',{
            level_id:levelId,reason,confirmation:preview.confirmation,
            expected_level_id:preview.level_id,expected_type_id:preview.type_id,expected_status:preview.status,
          }));
        }});
        if(saved&&request.isCurrent())await load(id);
      }catch(error){if(isCurrent())toast(error.message,true);}
    });

    detail.querySelectorAll('[data-correct-level]').forEach(select=>select.onchange=async()=>{
      const row=(data.detail_records||data.records).find(x=>x.id===Number(select.dataset.correctLevel)),levelId=Number(select.value);
      select.value=String(row.level_id);
      if(levelId===row.level_id)return;
      const target=data.levels.find(x=>x.id===levelId);
      const saved=await formModal('修改处分级别',`<p>${esc(row.employee_name)} · ${esc(row.employee_no)} · ${esc(row.occurred_on)}</p><p>${esc(row.level_name)} → ${esc(deductionLevelLabel(target,row.is_intern))}</p><p>该记录的扣分同步按新级别更新，原登记内容与材料保留。</p>`, '<label>修改原因<textarea name="reason" maxlength="500" required></textarea></label>','确认修改',{lockWhileSubmitting:true,onSubmit:async f=>{
        ensureCurrentEdit();
        const reason=f.elements.reason.value.trim();if(!reason)throw new Error('请填写修改原因');
        await api('/api/deductions/'+row.id+'/level',json('PATCH',{level_id:levelId,expected_level_id:row.level_id,expected_type_id:row.type_id,expected_status:row.raw_status,reason}));
      }});
      if(saved&&request.isCurrent())await load();
    });
  };
  const params=()=>new URLSearchParams([...new FormData(form)].filter(([,value])=>value));
  const search=form.elements.keyword,choices=form.querySelector('#declarationEmployeeResults'),searchHint=form.querySelector('#declarationEmployeeHint');
  const searchArea=search.closest('.declaration-search'),actions=form.querySelector('.statistics-actions');
  let searchTimer,searchSequence=0,searchController;
  const closeSearch=()=>{clearTimeout(searchTimer);++searchSequence;searchController?.abort();choices.hidden=true;choices.replaceChildren();search.setAttribute('aria-expanded','false');};
  search.addEventListener('input',()=>{
    closeSearch();searchHint.textContent=defaultSearchHint;
    if(!search.value.trim())return;
    const id=searchSequence,filters=params();
    searchTimer=setTimeout(async()=>{
      if(!isCurrent())return;
      searchController=new AbortController();searchHint.textContent='正在搜索…';
      try{
        const data=await api('/api/declaration-statistics?'+filters,{signal:searchController.signal});
        if(id!==searchSequence||!isCurrent())return;
        const rows=[...new Map((data.detail_records||data.records).map(row=>[row.employee_id,row])).values()];
        choices.innerHTML=rows.length?rows.slice(0,30).map((row,index)=>`<button type="button" class="employee-search-result" role="option" aria-selected="false" data-search-result="${index}"><strong>${esc(row.employee_name)}</strong><small>${esc(row.employee_no)}</small></button>`).join(''):'<div class="employee-search-empty">当前月份及筛选条件下没有匹配记录</div>';
        choices.hidden=false;search.setAttribute('aria-expanded','true');
        searchHint.textContent=rows.length>30?`找到 ${rows.length} 名员工，显示前 30 名，请继续输入缩小范围`:`找到 ${rows.length} 名员工，可选择或直接查询`;
        choices.querySelectorAll('[data-search-result]').forEach(button=>button.onclick=()=>{const row=rows[Number(button.dataset.searchResult)];search.value=row.employee_no;closeSearch();searchHint.textContent=`已选择 ${row.employee_name} · ${row.employee_no}`;search.focus();});
      }catch(error){if(error.name!=='AbortError'&&id===searchSequence&&isCurrent())searchHint.textContent='搜索失败，可直接点击查询重试';}
    },120);
  });
  form.addEventListener('change',event=>{if(event.target!==search){closeSearch();searchHint.textContent=defaultSearchHint;}});
  form.addEventListener('reset',()=>{
    closeSearch();
    searchHint.textContent=defaultSearchHint;
    search.blur();
  });
  // Keep input focus through mouse/synthesized touch mousedown so WebKit's
  // null-relatedTarget blur cannot remove the candidate before its click.
  choices.addEventListener('mousedown',event=>{if(event.target.closest('[data-search-result]'))event.preventDefault();});
  // Keep the action row under the pointer until the click when closing in-flow suggestions.
  actions.addEventListener('mousedown',event=>{if(!choices.hidden&&searchArea.contains(document.activeElement))event.preventDefault();});
  const outsideSearch=event=>{if(!isCurrent()){disposeSearch();return;}if(!searchArea.contains(event.target)&&!actions.contains(event.target))closeSearch();};
  const disposeSearch=()=>{closeSearch();document.removeEventListener('pointerdown',outsideSearch,true);unregisterPageCleanup(disposeSearch);if(disposeDeclarationSearch===disposeSearch)disposeDeclarationSearch=null;};
  document.addEventListener('pointerdown',outsideSearch,true);
  disposeDeclarationSearch=registerPageCleanup(disposeSearch);
  searchArea.addEventListener('focusout',event=>{if(!searchArea.contains(event.relatedTarget))closeSearch();});
  searchArea.addEventListener('keydown',event=>{if(event.key==='Escape'){closeSearch();search.focus();}else if(['ArrowDown','ArrowUp'].includes(event.key)){const buttons=[...choices.querySelectorAll('button')];if(!buttons.length)return;event.preventDefault();const index=buttons.indexOf(document.activeElement),next=index<0?(event.key==='ArrowDown'?0:buttons.length-1):(index+(event.key==='ArrowDown'?1:-1)+buttons.length)%buttons.length;buttons[next].focus();}});
  const load=async(focusId)=>{if(!isCurrent())return;const id=++sequence,button=form.querySelector('button[type="submit"]');button.disabled=true;host.innerHTML='<section class="panel"><div class="empty">正在加载统计数据…</div></section>';try{const data=await api('/api/declaration-statistics?'+params());if(id===sequence&&isCurrent())show(data,focusId);}catch(error){if(id===sequence&&isCurrent())host.innerHTML=`<section class="panel"><div class="error">${esc(error.message)}</div></section>`;}finally{if(id===sequence)button.disabled=false;}};
  form.onsubmit=event=>{event.preventDefault();closeSearch();void load();};
  if(canExport)document.getElementById('declarationExport').onclick=async event=>{
    const button=event.currentTarget,filters=params();
    closeSearch();
    const confirmed=await confirmModal('导出声明登记统计',`<p>将按当前筛选条件导出 ${esc(filters.get('month'))} 的景点圈、等级汇总和逐条明细。</p>`,'导出 Excel');
    if(!confirmed||!isCurrent()||!has('DECLARATION_STATS_EXPORT')||button.disabled)return;
    button.disabled=true;
    try{await queueExport('/api/declaration-statistics/export?'+filters);if(isCurrent())toast('已加入导出任务');}
    catch(error){if(isCurrent())toast(error.message,true);}
    finally{button.disabled=false;}
  };
  show(initial,focus?.id);
}

export { renderDeclarationStatistics };
