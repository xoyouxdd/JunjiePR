import { queueExport } from './export-tasks.js';
// PR ranking filters and presentation.
import { api } from './api.js';
import { beginViewRequest, registerPageCleanup } from './context.js';
import { actingNoteMarkup, esc, fmt, fmtDeduction, monthStart, portalPath, today } from './format.js';
import { opt } from './records.js';
import { app, rankingQuery, rankingScope, state } from './state.js';
import { toast } from './toast.js';

const prCategoryNames={overall:'综合分',recognition:'加分类型',deduction:'扣分类型',absence:'缺勤',leader:'主管发放排行',gsm_leader:'管理层认可次数',points:'积点榜'};

function prRankBadge(rank){return `<span class="pr-rank-badge ${rank<=3?`top-${rank}`:''}">${rank}</span>`;}

function prEmployeeCell(row,label='员工'){return `<strong translate="no">${esc(row.employee_name)}</strong><small>${esc(row.employee_no)} · ${esc(row.role_name||label)}</small>${actingNoteMarkup(row)}`;}

function prRecognitionCount(row,data){return `${esc(row.count)}${data.uncapped_ranking&&Number(row.score)>=5?` <small>（未封顶${fmt(row.uncapped_score)}分）</small>`:''}`;}

function supervisorCount(row){
  return row.supervisor_count?`<button type="button" class="secondary pr-supervisor-count" data-pr-supervisor="${row.employee_id}" aria-expanded="false" aria-label="查看${esc(row.employee_name)}发给主管的${row.supervisor_count}条认可">${row.supervisor_count} <span aria-hidden="true">▾</span></button>`:'0';
}

let supervisorHistorySequence=0;

function supervisorDetailHistory(){
  const entry=`${Date.now()}-${++supervisorHistorySequence}`;
  let active,reopen,backPending=false,disposed=false;
  const ownsEntry=()=>history.state?.prSupervisorDetail===entry;
  let scrollRestoration;
  function close(restorePosition=false){
    if(!active)return;
    const {button,host,restore}=active;
    active=null;
    button.setAttribute('aria-expanded','false');
    host.remove();
    if(restorePosition)restore();
  }
  function back(){
    if(!backPending&&ownsEntry()){
      backPending=true;
      history.back();
    }
  }
  function onPop(){
    backPending=false;
    if(ownsEntry()){
      if(!active&&!reopen?.()){
        back();
      }
      return;
    }
    close(true);
    if(scrollRestoration!==undefined)history.scrollRestoration=scrollRestoration;
    if(disposed)window.removeEventListener('popstate',onPop);
  }
  function dismiss(){
    reopen=null;
    close();
    back();
  }
  window.addEventListener('popstate',onPop);
  registerPageCleanup(()=>{
    disposed=true;
    dismiss();
    if(!backPending)window.removeEventListener('popstate',onPop);
  });
  return {
    dismiss,
    isOpen:host=>active?.host===host,
    toggle(button,show){
      if(backPending)return;
      if(active?.button===button){back();return;}
      const previousTop=button.getBoundingClientRect().top;
      const switching=Boolean(active);
      close();
      if(switching)window.scrollBy({top:button.getBoundingClientRect().top-previousTop,behavior:'instant'});
      if(!ownsEntry()){
        scrollRestoration=history.scrollRestoration;
        history.scrollRestoration='manual';
        history.pushState({...history.state,prSupervisorDetail:entry},'');
      }
      reopen=()=>{
        if(!button.isConnected)return false;
        const {scrollX,scrollY}=window;
        const shell=button.closest('.app-shell');
        const shellScroll=shell?.scrollTop;
        const scroller=button.closest('.pr-ranking-wrap');
        const tableScroll=scroller?.scrollLeft;
        history.scrollRestoration='manual';
        const host=show(back);
        active={button,host,restore(){
          button.focus({preventScroll:true});
          if(shell)shell.scrollTop=shellScroll;
          if(scroller)scroller.scrollLeft=tableScroll;
          window.scrollTo({left:scrollX,top:scrollY,behavior:'instant'});
        }};
        return true;
      };
      reopen();
    },
  };
}

function bindSupervisorDetails(results,data,filters,isCurrent,detailHistory){
  function show(button,close){
    const row=data.rows.find(item=>String(item.employee_id)===button.dataset.prSupervisor);
    const tableRow=button.closest('tr'),card=button.closest('.pr-ranking-card');
    const host=document.createElement(tableRow?'tr':'div');
    host.className='pr-supervisor-detail-row';
    if(tableRow){
      const cell=host.insertCell();
      cell.colSpan=tableRow.cells.length;
      tableRow.after(host);
    }else card.append(host);
    const container=tableRow?host.firstElementChild:host;
    container.innerHTML=`<section class="pr-supervisor-detail" aria-label="发给主管的认可明细">
      <div class="pr-supervisor-heading"><strong>${esc(row.employee_name)} · 发给主管</strong><button type="button" class="secondary" data-pr-close>收起</button></div>
      <div data-pr-detail-body aria-live="polite">正在加载认可明细…</div></section>`;
    button.setAttribute('aria-expanded','true');
    container.querySelector('[data-pr-close]').onclick=close;
    const body=container.querySelector('[data-pr-detail-body]');
    const query=new URLSearchParams(filters);
    query.set('supervisor_details_for',row.employee_id);
    async function loadDetails(){
      try{
        const {records}=await api('/api/pr-rankings?'+query);
        if(!isCurrent()||!detailHistory.isOpen(host))return;
        if(records.length!==row.supervisor_count){
          body.textContent='认可记录刚有更新，请重新查询榜单后再展开。';
          return;
        }
        body.innerHTML=`<p class="field-hint">共 ${records.length} 条已确认认可</p><div class="pr-supervisor-records">
          ${records.map(record=>`<div class="pr-supervisor-record"><div><strong translate="no">${esc(record.employee_name)}</strong><small>${esc(record.employee_no)}</small></div>
          <time datetime="${esc(record.date)}">${esc(record.date)}</time><span translate="no">${esc(record.content)}</span><strong>+${fmt(record.score)} 分</strong></div>`).join('')}</div>`;
      }catch(error){if(isCurrent()&&detailHistory.isOpen(host))body.textContent=error.message;}
    }
    void loadDetails();
    return host;
  }
  for(const button of results.querySelectorAll('[data-pr-supervisor]')){
    button.onclick=()=>detailHistory.toggle(button,close=>show(button,close));
  }
}

function prRankingCards(data){
  if(data.category==='points'){
    const rows=data.rows.map(row=>`<article class="pr-points-row" role="listitem">
      ${prRankBadge(row.rank)}
      <div class="pr-card-employee">${prEmployeeCell(row)}<small>${esc(row.attraction_name)}</small></div>
      <strong class="pr-points-value">${esc(row.score)} <small>点</small></strong>
    </article>`).join('');
    return `<div class="pr-ranking-cards" role="list">${rows||'<div class="empty">当前条件下暂无排名数据</div>'}</div>`;
  }
  const field=(label,value,className='')=>`<div><dt>${label}</dt><dd class="${className}">${value}</dd></div>`;
  const cards=data.rows.map(row=>{
    let fields=[];
    if(data.category==='overall')fields=[field('角色',esc(row.role_name)),field('小组',esc(row.group_label||'未分组')),field('加分',`+${fmt(row.recognition_score)}`,'score-positive'),field('扣分',fmtDeduction(row.deduction_score),'score-negative'),field('全勤分（整月）',fmt(row.attendance_score)),field('综合分',fmt(row.total_score),'pr-total-score')];
    else if(data.category==='absence')fields=[field('角色',esc(row.role_name)),field('小组',esc(row.group_label||'未分组')),field('登记次数',esc(row.count)),field('区间缺勤天数',Number(row.leave_days||0).toFixed(1)),field('原单天数',Number(row.registered_days??row.leave_days??0).toFixed(1)),field('整月扣减全勤分',fmtDeduction(row.score),'score-negative'),field('最近缺勤',esc(row.recent_date||'—'))];
    else if(['leader','gsm_leader'].includes(data.category))fields=[field('角色',esc(row.role_name)),field('认可次数（总数）',esc(row.count)),...(data.category==='gsm_leader'?[field('发给主管',supervisorCount(row))]:[]),...(data.venue_columns||[]).map(c=>field(esc(c.name),esc(row.venue_counts?.[c.key]||0))),field('累计加分',`+${fmt(row.score)}`,'score-positive'),field('最近一次认可',esc(row.recent_date||'—'))];
    else {const recognition=data.category==='recognition';fields=[field('角色',esc(row.role_name)),field('小组',esc(row.group_label||'未分组')),field('登记次数',prRecognitionCount(row,data)),field(recognition?'累计加分':'累计扣分',recognition?`+${fmt(row.score)}`:fmtDeduction(row.score),recognition?'score-positive':'score-negative'),field(recognition?'最近加分':'最近扣分',esc(row.recent_date||'—'))]}
    return `<article class="pr-ranking-card ${row.rank<=3?'pr-top-card':''}" role="listitem"><header><div>${prRankBadge(row.rank)}<span>第 ${row.rank} 名</span></div><div class="pr-card-employee">${prEmployeeCell(row,data.category==='leader'?'主管':'员工')}</div></header><dl>${fields.join('')}</dl></article>`;
  }).join('');
  return `<div class="pr-ranking-cards" role="list">${cards||'<div class="empty">当前条件下暂无排名数据</div>'}</div>`;
}

function prRankingTable(data){
  const commonHead='<th>排名</th><th>员工</th><th>角色</th>';
  let head='',rows='';
  if(data.category==='points'){
    head='<th>排名</th><th>员工</th><th>景点圈</th><th>小组</th><th class="pr-points-value">区间累计积点</th>';
    rows=data.rows.map(row=>`<tr>
      <td>${prRankBadge(row.rank)}</td><td>${prEmployeeCell(row)}</td>
      <td>${esc(row.attraction_name)}</td><td>${esc(row.group_label||'未分组')}</td>
      <td class="pr-points-value">${esc(row.score)} <small>点</small></td>
    </tr>`).join('');
  }else if(data.category==='overall'){
    head=`${commonHead}<th>小组</th><th>加分</th><th>扣分</th><th>全勤分（整月）</th><th>综合分</th>`;
    rows=data.rows.map(row=>`<tr class="${row.rank<=3?'pr-top-row':''}"><td>${prRankBadge(row.rank)}</td><td>${prEmployeeCell(row)}</td><td>${esc(row.role_name)}</td><td>${esc(row.group_label||'未分组')}</td><td class="score-positive">+${fmt(row.recognition_score)}</td><td class="score-negative">${fmtDeduction(row.deduction_score)}</td><td>${fmt(row.attendance_score)}</td><td class="pr-total-score">${fmt(row.total_score)}</td></tr>`).join('');
  }else if(data.category==='absence'){
    head=`${commonHead}<th>小组</th><th>登记次数</th><th>区间缺勤天数</th><th>原单天数</th><th>整月扣减全勤分</th><th>最近一次缺勤</th>`;
    rows=data.rows.map(row=>`<tr class="${row.rank<=3?'pr-top-row':''}"><td>${prRankBadge(row.rank)}</td><td>${prEmployeeCell(row)}</td><td>${esc(row.role_name)}</td><td>${esc(row.group_label||'未分组')}</td><td>${row.count}</td><td>${Number(row.leave_days||0).toFixed(1)}</td><td>${Number(row.registered_days??row.leave_days??0).toFixed(1)}</td><td class="score-negative">${fmtDeduction(row.score)}</td><td>${esc(row.recent_date||'—')}</td></tr>`).join('');
  }else if(['leader','gsm_leader'].includes(data.category)){
    const personLabel=data.category==='gsm_leader'?'GSM / TA GSM / AM / OM':'LEAD / TA LEAD',venues=data.venue_columns||[];
    const management=data.category==='gsm_leader';
    head=`<th>排名</th><th>${personLabel}</th><th>角色</th><th>认可次数（总数）</th>${management?'<th>发给主管</th>':''}${venues.map(c=>`<th>${esc(c.name)}</th>`).join('')}<th>累计加分</th><th>最近一次认可</th>`;
    rows=data.rows.map(row=>`<tr class="${row.rank<=3?'pr-top-row':''}"><td>${prRankBadge(row.rank)}</td><td>${prEmployeeCell(row,personLabel)}</td><td>${esc(row.role_name)}</td><td>${row.count}</td>${management?`<td>${supervisorCount(row)}</td>`:''}${venues.map(c=>`<td>${esc(row.venue_counts?.[c.key]||0)}</td>`).join('')}<td class="score-positive">+${fmt(row.score)}</td><td>${esc(row.recent_date||'—')}</td></tr>`).join('');
  }else{
    const scoreLabel=data.category==='recognition'?'累计加分':'累计扣分',dateLabel=data.category==='recognition'?'最近一次加分':'最近一次扣分';
    head=`${commonHead}<th>小组</th><th>登记次数</th><th>${scoreLabel}</th><th>${dateLabel}</th>`;
    rows=data.rows.map(row=>`<tr class="${row.rank<=3?'pr-top-row':''}"><td>${prRankBadge(row.rank)}</td><td>${prEmployeeCell(row)}</td><td>${esc(row.role_name)}</td><td>${esc(row.group_label||'未分组')}</td><td>${prRecognitionCount(row,data)}</td><td class="${data.category==='recognition'?'score-positive':'score-negative'}">${data.category==='recognition'?'+':''}${data.category==='recognition'?fmt(row.score):fmtDeduction(row.score)}</td><td>${esc(row.recent_date||'—')}</td></tr>`).join('');
  }
  const pageButtons=[];for(let page=1;page<=data.pages;page++){if(page===1||page===data.pages||Math.abs(page-data.page)<=1)pageButtons.push(`<button type="button" class="${page===data.page?'active':''}" data-pr-page="${page}">${page}</button>`);else if(pageButtons[pageButtons.length-1]!=='<span>…</span>')pageButtons.push('<span>…</span>')}
  const pagination=data.category==='points'&&data.pages===1?'':`<div class="pr-pagination"><button type="button" data-pr-page="${Math.max(1,data.page-1)}" ${data.page<=1?'disabled':''}>上一页</button>${pageButtons.join('')}<button type="button" data-pr-page="${Math.min(data.pages,data.page+1)}" ${data.page>=data.pages?'disabled':''}>下一页</button><span>${data.page_size}条/页</span></div>`;
  const scope=data.rank_total>data.total?`匹配 <strong>${data.total}</strong> 人，保留原榜 ${data.rank_total} 人中的名次`:`共 <strong>${data.total}</strong> 人`;
  const note=data.attendance_note?`<p class="field-hint">${data.partial_month?'<strong>查询包含非整月日期。</strong> ':''}${esc(data.attendance_note)}</p>`:'';
  return `<div class="pr-result-meta"><span>${scope} · ${data.circle_scope==='issuer'?'签卡人所属圈：':''}${esc(data.attraction_name)}${data.population_name?' · 被认可人群：'+esc(data.population_name):''} · ${esc(data.start_date)} 至 ${esc(data.end_date)}</span>${data.subtype_name?`<span>当前类型：<strong>${esc(data.subtype_name)}</strong></span>`:''}${data.uncapped_ranking?'<span>未封顶分数按已生效记录原始分值合计；累计分值排名使用此分数，不改变实际绩效计分。</span>':''}</div>${note}${prRankingCards(data)}<div class="table-wrap pr-ranking-wrap"><table class="pr-ranking-table"><thead><tr>${head}</tr></thead><tbody>${rows||`<tr><td colspan="${(head.match(/<th>/g)||[]).length}" class="empty">当前条件下暂无排名数据</td></tr>`}</tbody></table></div>${pagination}`;
}

async function renderPrRankings(firstRead){
  const request=beginViewRequest();
  const detailHistory=supervisorDetailHistory();
  let category='overall',sortBy='score',page=1,requestSequence=0,exportBusy=false;
  const {scopedHr,circles,all,circle}=rankingScope();
  const canExport=state.me.admin_features?.includes('rank_export')||['GSM','AM','OM','HR_CIRCLE'].includes(state.me.role_code);
  const canViewPoints=['GSM','AM','OM'].includes(state.me.role_code);
  const categories=Object.entries(prCategoryNames).filter(([key])=>key!=='points'||canViewPoints);
  if(scopedHr&&!circles.length){app.innerHTML='<section class="panel"><h2>PR排名数据</h2><p>当前HR账号未配置有效的所属景点圈，请联系管理员核对。</p></section>';return;}
  const circleOptions=`${!all?'':'<option value="">全部景点圈</option>'}${circles.map(row=>`<option value="${esc(row.id)}" ${String(row.id)===circle?'selected':''}>${esc(row.name)}</option>`).join('')}`;
  const prHint=state.me.admin_features?'仅显示已授权范围，选择景点圈后查询排名。':scopedHr?'景点圈HR仅可查询及导出本圈CM/TR绩效与发放统计，不开放主管个人绩效排名。':'TA GSM、GSM、AM和OM均可查询三个景点圈或全部景点圈；各榜单按需加载，不会一次读取全部排名。';
  app.innerHTML=`<div class="section-gap pr-ranking-page"><section class="panel"><h2>PR排名数据</h2><p data-pr-hint>${prHint}</p><form id="prFilter" class="pr-ranking-filter"><label><span data-pr-circle-label>景点圈</span><select name="attraction_id">${circleOptions}</select></label><label>开始日期<input name="start_date" type="date" value="${monthStart()}" max="${today()}" required></label><label>结束日期<input name="end_date" type="date" value="${today()}" max="${today()}" required></label><label>排名人群<select name="population"><option value="frontline">CM/TR</option>${scopedHr?'':'<option value="supervisor">LEAD</option>'}</select></label><label><span data-pr-search-label>员工搜索</span><input name="keyword" placeholder="搜索姓名或工号"></label><div class="pr-ranking-actions"><button class="primary">查询</button>${canExport?'<button type="button" id="prExport" class="secondary">导出</button>':'<span class="field-hint">TA GSM仅支持查询</span>'}</div></form></section><section class="panel pr-ranking-data"><div id="prCategoryTabs" class="pr-category-tabs">${categories.map(([key,name])=>`<button type="button" data-pr-category="${key}" class="${key===category?'active':''}">${name}</button>`).join('')}</div><div id="prSubfilters" class="pr-subfilters"></div><div id="prResults"><div class="empty">正在加载排名…</div></div></section></div>`;
  const form=document.getElementById('prFilter'),subfilters=document.getElementById('prSubfilters'),results=document.getElementById('prResults');
  const recognitionTypes=state.options.recognition_types||[],deductionTypes=state.options.deduction_types||[];
  let scorePopulation='frontline',gsmPopulation='all';
  const isIssuer=()=>['leader','gsm_leader'].includes(category);
  const rankingPage=form.closest('.pr-ranking-page');
  const configurePopulation=()=>{
    rankingPage.dataset.prBoard=category;
    rankingPage.querySelector('[data-pr-hint]').textContent=category==='points'?'GSM、AM 和 OM 可查看积点榜。':prHint;
    const population=form.elements.population,fixed=scopedHr||category==='leader';
    population.innerHTML=(category==='gsm_leader'&&!scopedHr?'<option value="all">全部人群</option>':'')+'<option value="frontline">CM/TR</option>'+(fixed?'':'<option value="supervisor">LEAD</option>');
    population.value=fixed?'frontline':category==='gsm_leader'?gsmPopulation:scorePopulation;
    population.disabled=fixed;
    form.querySelector('[data-pr-circle-label]').textContent=isIssuer()&&!scopedHr?'签卡人所属圈':'景点圈';
    form.querySelector('[data-pr-search-label]').textContent=isIssuer()?'签卡人搜索':'员工搜索';
  };
  const renderSubfilters=()=>{
    let selector='';
    if(category==='recognition')selector=`<label>认可类型<select name="subtype_id"><option value="">全部加分类别</option>${opt(recognitionTypes)}</select></label>`;
    if(category==='deduction')selector=`<label>扣分类型<select name="subtype_id"><option value="">全部扣分类型</option>${opt(deductionTypes)}</select></label>`;
    if(category==='absence')selector='<label>缺勤类型<select name="subtype_id"><option value="">全部缺勤类型</option><option value="1">病假</option><option value="2">违规病假</option></select></label>';
    if(category==='leader'||category==='gsm_leader')selector=`<label>加分类别<select name="subtype_id"><option value="">全部加分类别</option>${opt(recognitionTypes)}</select></label>`;
    const sortControl=['recognition','deduction','absence'].includes(category)?`<div class="pr-sort-control"><span>排名依据</span><button type="button" data-pr-sort="score" class="${sortBy==='score'?'active':''}">${category==='absence'?'整月扣减全勤分':'累计分值'}</button><button type="button" data-pr-sort="count" class="${sortBy==='count'?'active':''}">登记次数</button></div>`:'';
    const hint=category==='points'?'按所选期间获得的积点排名，补录和修正按入账日计入。':isIssuer()?(scopedHr?'仅统计本圈CM/TR收到的已确认认可，次数只归签卡人；景点明细按发生景点归圈。':'仅统计签卡人的已确认认可，代录不计；按签卡人所属圈筛选，无所属圈的AM/OM按接收人所属圈筛选；明细按发生景点归圈。'):'切换类型后仅加载当前榜单';
    subfilters.innerHTML=`${selector}${sortControl}<span class="field-hint">${hint}</span>`;
    subfilters.querySelector('select')?.addEventListener('change',()=>{page=1;load()});
    subfilters.querySelectorAll('[data-pr-sort]').forEach(button=>button.onclick=()=>{const subtype=subfilters.querySelector('[name=subtype_id]')?.value;sortBy=button.dataset.prSort;page=1;renderSubfilters();const selector=subfilters.querySelector('[name=subtype_id]');if(selector&&subtype)selector.value=subtype;load()});
  };
  const params=()=>rankingQuery(new FormData(form),category,form.elements.population.value,sortBy,page,subfilters.querySelector('[name=subtype_id]')?.value);
  let queried=null;
  const updateExportState=()=>{
    const button=document.getElementById('prExport');
    if(!button)return;
    button.disabled=exportBusy||!queried;
    button.textContent=queried?'导出':'请先查询再导出';
  };
  const invalidateQuery=()=>{
    if(!request.isCurrent())return;
    requestSequence++;
    queried=null;
    if(results.getAttribute('aria-busy')==='true'){
      results.removeAttribute('aria-busy');
      results.innerHTML='<div class="empty">条件已改变，请重新查询</div>';
    }
    updateExportState();
  };
  form.addEventListener('input',invalidateQuery,true);
  form.addEventListener('change',invalidateQuery,true);
  const load=async()=>{
    if(!request.isCurrent())return;
    detailHistory.dismiss();
    invalidateQuery();
    const requestId=requestSequence, filters=params();
    const isCurrent=()=>requestId===requestSequence&&request.isCurrent();
    results.setAttribute('aria-busy','true');
    results.innerHTML='<div class="empty">正在加载排名…</div>';
    try{
      const url='/api/pr-rankings?'+filters;
      const read=firstRead?.url===url?firstRead.read:api(url);
      firstRead=null;
      const data=await read;
      if(!isCurrent())return;
      results.innerHTML=prRankingTable(data);
      queried=filters.toString();
      updateExportState();
      if(data.category==='gsm_leader')bindSupervisorDetails(results,data,filters,isCurrent,detailHistory);
      results.querySelectorAll('[data-pr-page]').forEach(button=>button.onclick=()=>{page=Number(button.dataset.prPage);load();});
    }catch(error){if(isCurrent())results.innerHTML=`<div class="error">${esc(error.message)}</div>`;}
    finally{if(isCurrent())results.removeAttribute('aria-busy');}
  };
  document.getElementById('prCategoryTabs').querySelectorAll('[data-pr-category]').forEach(button=>button.onclick=()=>{category=button.dataset.prCategory;sortBy=['leader','gsm_leader'].includes(category)?'count':'score';page=1;document.querySelectorAll('[data-pr-category]').forEach(item=>item.classList.toggle('active',item===button));configurePopulation();renderSubfilters();updateExportState();load()});
  form.onsubmit=event=>{event.preventDefault();page=1;load()};
  form.elements.attraction_id.onchange=()=>{
    if(category==='points'&&form.reportValidity()){
      page=1;
      load();
    }
  };
  form.elements.population.onchange=()=>{if(category==='gsm_leader')gsmPopulation=form.elements.population.value;else if(category!=='leader')scorePopulation=form.elements.population.value;page=1;load()};
  if(canExport)document.getElementById('prExport').onclick=async()=>{if(exportBusy||!form.reportValidity())return;if(!queried||queried!==params().toString()){invalidateQuery();return;}exportBusy=true;updateExportState();try{await queueExport('/api/pr-rankings/export?'+queried);if(request.isCurrent())toast('已加入导出任务');}catch(error){if(request.isCurrent())toast(error.message,true);}finally{exportBusy=false;if(request.isCurrent())updateExportState();}};
  configurePopulation();renderSubfilters();updateExportState();await load();
}

export { renderPrRankings };
