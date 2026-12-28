import { api, json } from './api.js';
import { beginViewRequest, registerPageCleanup } from './context.js';
import { queueExport } from './export-tasks.js';
import { esc, monthNow } from './format.js';
import { readReportDraft, readReportRecovery, removeReportDraft, saveReportDraft, saveReportRecovery, watchReportRecovery } from './hr-report-drafts.js';
import { app, canMakeHrReport, state } from './state.js';
import { clearFormEdits } from './submission.js';
import { toast } from './toast.js';

const endpoint = '/api/hr-monthly-reports';
const byteLimit = 5 * 1024 * 1024;
const allowedPhotos = new Set(['image/png', 'image/jpeg', 'image/webp']);
const dateWindow = [3, 6, 9, 12];
const metric = (value, suffix = '') => value == null ? '—' : `${value}${suffix}`;
const fingerprints = new WeakMap();

async function photoFingerprint(file) {
  if (!globalThis.crypto?.subtle) throw new Error('当前连接无法校验照片指纹。请使用 HTTPS 页面重试，或取消团队活动章节。');
  if (!fingerprints.has(file)) {
    fingerprints.set(file, file.arrayBuffer().then(bytes => crypto.subtle.digest('SHA-256',bytes)).then(bytes =>
      Array.from(new Uint8Array(bytes), part => part.toString(16).padStart(2,'0')).join('')).catch(error => {
        fingerprints.delete(file);
        throw error;
    }));
  }
  return fingerprints.get(file);
}

function table(headers, rows) {
  if (!rows.length) return '<p class="field-hint">暂无数据</p>';
  const literal = headers.map(h => ['员工','工号','小组','签卡人','提名依据','景点圈'].includes(h));
  return `<div class="table-wrap"><table><thead><tr>${headers.map(h => `<th scope="col">${esc(h)}</th>`).join('')}</tr></thead><tbody>${
    rows.map(row => `<tr>${row.map((cell,i) => {
      const generated = (headers[i]==='景点圈' && cell==='范围合计') || (headers[i]==='提名依据' && cell==='排名推荐，由制作者确认');
      return `<td${literal[i] && !generated ? ' translate="no"' : ''}>${esc(cell)}</td>`;
    }).join('')}</tr>`).join('')
  }</tbody></table></div>`;
}

function reportDetails(title, content) {
  return `<details class="hr-report-detail"><summary>${esc(title)}</summary>${content}</details>`;
}

function dataContent(data) {
  const s = data.summary;
  const status = data.archive_version ? `已归档 v${data.archive_version}` : data.scoring_closed ? '计分已月结 · 月报待归档' : '草稿';
  const cards = [
    ['计分人数', s.employee_count], ['确认认可', metric(s.recognition_count, ' 次')],
    ['纳入认可', metric(s.scoring_recognition_count, ' 次')], ['获认可人数', metric(s.recognized_people, ' 人')],
    ['获认可覆盖率', metric(s.recognition_coverage, '%')], ['人均认可次数', metric(s.recognitions_per_employee, ' 次')],
    ['有效处分', metric(s.deduction_count, ' 次')], ['实际加分', s.recognition_score], ['实际扣分', s.deduction_score]
  ];
  return `<h3>${esc(data.month)} · ${esc(data.scope_name)} <span class="badge ${data.draft ? 'warn' : 'ok'}">${esc(status)}</span></h3>
    <div class="hr-report-summary">${cards.map(([label, value]) => `<div class="panel"><small>${esc(label)}</small><strong>${esc(metric(value))}</strong></div>`).join('')}</div>
    ${data.warnings.map(warning => `<p class="field-hint">${esc(warning)}</p>`).join('')}
    ${reportDetails('分圈认可及归属核对', table(['景点圈','确认次数','纳入次数','获认可人数','计分人数','覆盖率','人均次数','封存／当前','月结'], data.circles.map(r => [r.name,r.recognition_count,r.scoring_recognition_count,r.recognized_people,r.employee_count,metric(r.recognition_coverage,'%'),metric(r.recognitions_per_employee),`${r.snapshot_count}／${r.current_count}`,r.closed?'已月结':'草稿'])))}
    ${reportDetails('处分状态与等级', table(['景点圈','等级','状态','次数'], (data.deduction_breakdown || []).map(r => [r.circle,r.level,r.status,r.count])))}
    ${reportDetails('截至统计日的未结处分', table(['景点圈','本月待补','前期待补','本月审核','前期审核','待核实'], (data.backlog || []).map(r => [r.name,r.materials_new,r.materials_carried,r.reviews_new,r.reviews_carried,r.unverified])))}
    ${reportDetails('人员结构与变动', table(['景点圈','期初','截至统计日','期末待核实','入职','离职','调入','调出','角色变更'], (data.personnel || []).map(r => [r.name,r.opening,r.closing,r.closing_unverified,r.hired,r.departed,r.in,r.out,r.role_changes])))}
    ${reportDetails('考勤与免计分', table(['景点圈','可评全勤','全勤','全勤环比','缺勤','缺勤环比','病假','LOA','STA','免计分去重'], (data.attendance || []).map(r => [r.name,r.eligible,metric(r.perfect),metric(r.perfect_change),r.absence,metric(r.absence_change),r.sick,r.loa,r.sta,r.excluded])))}
    ${reportDetails('培训与宾客反馈', table(['景点圈','应完成人数','完成人数','应完成项','完成项','来信','受表扬人数'], (data.engagement || []).map(r => [r.name,r.training_people,r.trained_people,r.assigned_tasks,r.done_tasks,r.guest_letters,r.praised_people])))}
    ${reportDetails('全部范围月度趋势', table(['月份','计分人数','获认可人数','覆盖率','确认认可','有效处分'], (data.trend || []).map(r => [r.month+(r.draft?'（草稿）':''),r.employee_count,r.recognized_people,metric(r.recognition_coverage,'%'),r.recognition_count,r.deduction_count])))}
    ${[['减分分类',data.deductions],['加分分类',data.recognitions]].map(([title,rows]) => reportDetails(title,table(['景点圈','类别','类型','次数'],rows.map(r => [r.attraction_name,r.category,r.type,r.count])))).join('')}
    ${reportDetails('认可发放', table(['签卡人','次数'], data.issuers.map(r => [r.name,r.count])))}
    ${reportDetails('小组分排名', table(['小组','景点圈','人数','均分'], data.groups.map(r => [r.name,r.attraction_name,r.employee_count,r.average])))}`;
}

function rankingContent(rankings) {
  const fields = row => [row.rank,row.employee_name,row.employee_no,row.recognition_score,row.deduction_score,row.attendance_score,row.total_score];
  return rankings.filter(r => r.rows.length).map(r => reportDetails(`${r.attraction_name} · ${r.category} PR排名（${r.rows.length}人）`,
    `<div class="hr-rank-desktop">${table(['排名','员工','工号','加分','实际扣分','全勤','综合分'],r.rows.map(fields))}</div>
     <div class="hr-rank-mobile">${r.rows.map(e => `<details><summary><span>${esc(e.rank)}</span><strong translate="no">${esc(e.employee_name)}</strong><b>${esc(e.total_score)} 分</b></summary>
       <dl><div><dt>工号</dt><dd>${esc(e.employee_no)}</dd></div><div><dt>加分</dt><dd>${esc(e.recognition_score)}</dd></div><div><dt>实际扣分</dt><dd>${esc(e.deduction_score)}</dd></div><div><dt>全勤</dt><dd>${esc(e.attendance_score)}</dd></div></dl></details>`).join('')}</div>`
  )).join('');
}

function nominationContent(data, selected, showMore) {
  const recommended = new Set(data.candidates.map(row => row.employee_id));
  const rows = showMore
    ? data.rankings.flatMap(group => group.rows)
    : [...data.candidates, ...data.rankings.flatMap(group => group.rows).filter(row => selected.has(row.employee_id) && !recommended.has(row.employee_id))];
  if (!rows.length) return '<p class="field-hint">暂无候选</p>';
  return rows.map(row => {
    const id = row.employee_id;
    const chosen = selected.has(id);
    const additional = !recommended.has(id);
    return `<div class="hr-nomination"><label><input type="checkbox" data-report-excellent="${esc(id)}" ${chosen?'checked':''}>
      <span><strong translate="no">${esc(row.employee_name)}</strong> · <span translate="no">${esc(row.employee_no)} · ${esc(row.attraction_name)}</span> · ${esc(row.category)} · ${esc(row.total_score)} 分</span></label>
      <label data-reason-label="${esc(id)}" ${chosen?'':'hidden'}>${additional?'补充提名依据（必填）':'提名依据（选填）'}
        <input data-report-reason="${esc(id)}" maxlength="120" ${additional?'data-required-reason':''} value="${esc(selected.get(id)||'')}"></label></div>`;
  }).join('');
}

function reportView(options) {
  return `<div class="section-gap hr-report-page">
  <section class="panel"><h2>HR月报制作</h2>
    <form id="hrReportFilter" class="statistics-filter">
      <label>月份<input type="month" name="month" min="0002-01" max="${esc(options.maximum_month || monthNow())}" value="${esc(options.maximum_month || monthNow())}" required></label>
      <label>景点圈<select name="attraction_id"><option value="">全部景点圈</option>${options.attractions.map(r => `<option value="${esc(r.id)}">${esc(r.name)}</option>`).join('')}</select></label>
      <label>汇报形式<select name="mode"><option value="brief">会议简报</option><option value="detail">明细报告</option></select></label>
      <label id="hrReportVersionField" hidden>数据版本<select name="archive_version" aria-label="数据版本"></select></label>
      <label data-hr-detail>模板<select name="template">${options.templates.map(r => `<option value="${esc(r.id)}">${esc(r.name)}</option>`).join('')}</select></label>
      <label data-hr-detail>趋势区间<select name="trend_months">${dateWindow.map(n => `<option value="${n}" ${n===6?'selected':''}>近 ${n} 个月</option>`).join('')}</select></label>
      <div class="statistics-actions"><button type="submit" class="secondary">刷新数据</button><button type="button" id="hrReportExport" class="primary" disabled>导出 PPTX</button></div>
    </form>
    <p id="hrReportThemeDescription" class="field-hint"></p>
    <div class="hr-draft-bar"><button type="button" id="hrReportSaveDraft" class="secondary" disabled>保存本机草稿</button>
      <button type="button" id="hrReportRestoreExport" class="secondary" data-export-recover hidden>恢复上次导出草稿</button>
      <button type="button" id="hrReportDeleteDraft" class="secondary" hidden>删除已保存草稿</button><span id="hrReportDraftStatus" class="field-hint" role="status"></span></div>
    <div class="hr-draft-bar" id="hrReportArchiveActions" hidden><label id="hrReportArchiveReasonField" hidden>更正原因<input id="hrReportArchiveReason" maxlength="120"></label>
      <button type="button" id="hrReportArchive" class="secondary" disabled>归档数据</button></div>
    <p id="hrReportDataCutoff" class="field-hint" role="status"></p>
    <section id="hrReportArchiveReview" hidden></section>
    <details class="hr-report-detail"><summary>认可指标怎么算</summary>
      <p>获认可覆盖率＝获认可的计分人数 ÷ 计分人数，按人去重，最高为 100%。</p>
      <p>人均认可次数＝纳入统计的认可次数 ÷ 计分人数。同一人多次获认可会分别计次。</p>
      <p>景点数据的当月被认可率使用已确认认可次数和月末参与人数，可超过 100%。月报按计分范围核对，确认次数与纳入次数可能不同。分母为零时显示“—”。</p>
    </details>
  </section>
  <section class="panel hr-report-editor" data-form-draft>
    <div id="hrReportBriefEditor"><label for="hrReportMeetingNotes"><strong>下月安排</strong> <span class="field-hint">选填，最多 4 行、120 字</span></label>
      <textarea id="hrReportMeetingNotes" maxlength="120" rows="3" placeholder="填写跟进事项、负责人或完成时间"></textarea></div>
    <div data-hr-detail><h3>报告内容</h3>
    <div class="hr-report-sections">${options.sections.map(r => `<label><input type="checkbox" data-report-section="${esc(r.id)}" checked> ${esc(r.name)}</label>`).join('')}</div>
    <details id="hrReportExcellent" class="hr-report-detail"><summary>优秀员工提名 <span id="hrReportExcellentCount"></span></summary>
      <p class="field-hint">按各圈及类别推荐前三名，第三名同分者一并纳入。补充提名须说明依据。</p>
      <label class="hr-show-more"><input type="checkbox" id="hrReportMoreNominees"> 显示可补充提名人员</label>
      <div id="hrReportCandidates"></div></details>
    <details class="report-materials hr-report-detail"><summary>活动照片与补充说明</summary>
      <div class="report-materials-fields"><label>工作与规则说明<textarea id="hrReportNotes" maxlength="2000" rows="3"></textarea></label>
        <label>生日祝福<textarea id="hrReportBirthday" maxlength="1000" rows="3"></textarea></label>
        <label>活动照片<input id="hrReportPhotos" type="file" accept="image/png,image/jpeg,image/webp" multiple></label>
        <p class="field-hint">PNG、JPEG、WebP。最多12张，每张5 MB，总计30 MB，每张不超过1200万像素。</p>
        <p id="hrReportPhotoError" class="error" role="status" hidden></p><ul id="hrReportPhotoList"></ul>
        <label>活动说明<input id="hrReportCaption" maxlength="150" placeholder="活动名称、日期和说明"></label></div>
    </details></div>
  </section>
  <section class="panel hr-report-assembly"><div class="hr-report-panel-heading"><h3>成品预览</h3><button id="hrReportPlanRefresh" type="button" class="secondary">刷新成品预览</button></div>
    <div id="hrReportPlan" aria-live="polite"></div></section>
  <section class="panel" data-hr-detail><details id="hrReportData"><summary>核对源数据</summary><div id="hrReportPreview" aria-live="polite"></div></details></section></div>`;
}

function pageContent(page, files, imageUrls, config) {
  if (page.layout?.startsWith('brief-')) {
    const manual = page.layout === 'brief-actions' && config.meeting_notes?.trim();
    const hero = page.value ? `<div class="hr-brief-hero"><strong>${esc(page.value)}</strong><p>${esc(page.caption)}</p></div>` : '';
    return `<article class="hr-slide hr-brief-slide" data-layout="${esc(page.layout)}"><header><h4>${esc(page.title)}</h4>${page.subtitle?`<p>${esc(page.subtitle)}</p>`:''}</header>
      ${page.scope?`<p class="hr-brief-scope"${config.attraction_id ? ' translate="no"' : ''}>${esc(page.scope)}</p>`:''}
      ${page.rows?`<div class="hr-brief-body">${hero}<div class="hr-brief-rows"${manual ? ' translate="no"' : ''}>${page.rows.map(row => `<div class="hr-brief-row">${row.map((cell,index) => index===1?`<strong>${esc(cell)}</strong>`:`<span>${esc(cell)}</span>`).join('')}</div>`).join('')}</div></div>`:''}
      ${page.context?`<p class="hr-slide-context">${esc(page.context)}</p>`:''}</article>`;
  }
  const texts = Object.entries(page.text).filter(([key, value]) => value && key !== 'section');
  const literalText = key => key === 'body' || /^(?:excellent-(?:name|scope)|group-name)-/.test(key)
    || (key === 'photo-side' && config.photo_caption?.trim())
    || (['scope','closing-scope'].includes(key) && config.attraction_id);
  const photoUrls = page.photos.map(number => {
    if (!files[number]) return '';
    const url = URL.createObjectURL(files[number]);
    imageUrls.push(url);
    return url;
  });
  const chart = page.chart;
  const chartTable = chart ? table(['类别', ...chart.series.map(([label]) => label)], chart.categories.map((label, index) => [
    label, ...chart.series.map(([, values]) => metric(values[index], chart.percent ? '%' : ''))
  ])) : '';
  return `<article class="hr-slide" aria-label="${esc(page.title)}"><header><h4>${esc(page.title)}</h4>${page.subtitle?`<p>${esc(page.subtitle)}</p>`:''}</header>
    ${texts.length?`<div class="hr-slide-copy">${texts.map(([key,text]) => `<p${literalText(key) ? ' translate="no"' : ''}>${esc(text)}</p>`).join('')}</div>`:''}
    ${page.table?table(page.table.headers,page.table.rows):''}${chartTable}
    ${photoUrls.length?`<div class="hr-slide-photos">${photoUrls.map(url => `<img src="${esc(url)}" alt="所选活动照片">`).join('')}</div>`:''}
    ${page.context?`<p class="hr-slide-context"${page.layout.startsWith('photo') ? ' translate="no"' : ''}>${esc(page.context)}</p>`:''}</article>`;
}

async function photoError(file) {
  if (!allowedPhotos.has(file.type) || !file.size || file.size > byteLimit) return '照片须为有效的 PNG、JPEG、WebP，每张不超过 5MB。';
  try {
    const image = await createImageBitmap(file);
    const pixels = image.width * image.height;
    image.close();
    return pixels > 12_000_000 ? '照片像素超过1200万。' : '';
  } catch {
    return '读取失败，请重新选择照片。';
  }
}

async function renderHrMonthlyReport(firstRead) {
  const recovery = state.hrReportRecovery;
  state.hrReportRecovery = null;
  if (!canMakeHrReport()) {
    app.innerHTML = '<section class="panel"><div class="error">无HR月报制作权限</div></section>';
    return;
  }
  const request = beginViewRequest();
  const account = state.me.id;
  const options = await (firstRead ?? api(`${endpoint}/options`));
  if (!request.write(reportView(options))) return;
  const get = id => document.getElementById(id);
  const form = get('hrReportFilter');
  const host = get('hrReportPreview');
  const planHost = get('hrReportPlan');
  const editor = app.querySelector('.hr-report-editor');
  const exportButton = get('hrReportExport');
  const saveDraftButton = get('hrReportSaveDraft');
  const picker = get('hrReportPhotos');
  const memory = new Map();
  const freshDraft = () => ({template: options.templates[0]?.id, mode: options.default_mode || 'detail', sections: options.sections.map(row => row.id),
    archiveVersion: null, trendMonths: 6, notes: '', meetingNotes: '', birthday: '', caption: '', files: [], nominees: new Map(), saved: false, revision: 0, savedRevision: 0});
  const scopeKey = () => `${account}:${form.elements.month.value}:${form.elements.attraction_id.value || 'all'}`;
  let draft = freshDraft(), key, scope = null, report = null, currentPlan = null, planPage = 0, archiving = false;
  let resolvedLatestArchive;
  let sourceMarkup = '';
  let pendingRecovery = null;
  let version = 0, planVersion = 0, planTimer, exporting = false, pendingPhotos = 0, photoEpoch = 0;
  let imageUrls = [];
  const alive = () => request.isCurrent() && app.contains(form);

  function releaseImages() {
    imageUrls.forEach(url => URL.revokeObjectURL(url));
    imageUrls = [];
  }

  registerPageCleanup(() => { clearTimeout(planTimer); releaseImages(); });

  const canSaveDraft = () => account != null && scope && !pendingPhotos &&
    (!options.archives_supported || draft.archiveVersion != null || resolvedLatestArchive !== undefined);
  const reflectButtons = () => {
    exportButton.disabled = exporting || archiving || !currentPlan;
    saveDraftButton.disabled = !canSaveDraft();
    exportButton.textContent = exporting ? '正在加入任务…' : '导出 PPTX';
    get('hrReportPlanRefresh').disabled = !scope;
    const archive = get('hrReportArchive');
    archive.disabled = archiving || exporting || !currentPlan?.can_archive;
    get('hrReportArchiveActions').hidden = !currentPlan?.can_archive;
    get('hrReportArchiveReasonField').hidden = !currentPlan?.archives?.length;
    archive.textContent = archiving ? '正在归档…' : currentPlan?.archives?.length ? '归档修订版' : '归档数据';
  };
  const status = text => { get('hrReportDraftStatus').textContent = text; };
  const markDraft = () => {
    draft.revision++;
    editor.dispatchEvent(new Event('input', {bubbles:true}));
  };
  const showNominees = () => {
    get('hrReportCandidates').innerHTML = report?.rankings ? nominationContent(report, draft.nominees, get('hrReportMoreNominees').checked) : '';
    get('hrReportExcellentCount').textContent = draft.nominees.size ? `（已选 ${draft.nominees.size}）` : '';
  };
  const reflectPhotoList = () => {
    get('hrReportPhotoList').innerHTML = draft.files.map((file,index) => `<li><span>${esc(file.name)}</span><button class="secondary" type="button" data-remove-photo="${index}">移除</button></li>`).join('');
  };
  const reflectTheme = () => {
    const brief = draft.mode === 'brief';
    app.querySelectorAll('[data-hr-detail]').forEach(element => { element.hidden = brief; });
    get('hrReportBriefEditor').hidden = !brief;
    get('hrReportThemeDescription').textContent = brief ? '6 页，适合月会汇报。' : options.templates.find(r => r.id === draft.template)?.description || '';
  };
  const applyDraft = () => {
    form.elements.mode.value = draft.mode;
    form.elements.template.value = draft.template;
    form.elements.trend_months.value = String(draft.trendMonths);
    app.querySelectorAll('[data-report-section]').forEach(box => { box.checked = draft.sections.includes(box.dataset.reportSection); });
    get('hrReportNotes').value = draft.notes;
    get('hrReportMeetingNotes').value = draft.meetingNotes;
    get('hrReportBirthday').value = draft.birthday;
    get('hrReportCaption').value = draft.caption;
    get('hrReportMoreNominees').checked = false;
    picker.value = '';
    get('hrReportPhotoError').hidden = true;
    get('hrReportDeleteDraft').hidden = !draft.saved;
    reflectTheme();
    reflectPhotoList();
    showNominees();
    status(draft.saved ? '已恢复当前月份和景点圈的本机草稿' : '本机草稿仅保存在此账号使用的浏览器');
  };

  function settings() {
    const selection = {...scope, archive_version: draft.archiveVersion};
    if (draft.mode === 'brief') return {...selection, mode: 'brief', meeting_notes: draft.meetingNotes};
    return {...selection, template: draft.template, sections: draft.sections,
      trend_months: Number(draft.trendMonths), excellent_ids: [...draft.nominees.keys()],
      excellent_reasons: Object.fromEntries(draft.nominees), notes: draft.notes, birthday: draft.birthday,
      photo_caption: draft.caption, photo_count: draft.sections.includes('photos') ? draft.files.length : 0};
  }

  function showArchiveVersions(versions) {
    get('hrReportVersionField').hidden = !versions.length;
    const select = form.elements.archive_version;
    select.innerHTML = `<option value="">最新归档</option><option value="0">实时草稿</option>${versions.map(v => `<option value="${esc(v)}">归档 v${esc(v)}</option>`).join('')}`;
    select.value = draft.archiveVersion ?? '';
  }

  function showArchiveReview(result, config, ticket) {
    const panel = get('hrReportArchiveReview');
    const review = result.archive_review;
    panel.hidden = !review;
    if (!review) return;
    const messages = [];
    if (review.latest > result.archive_version) messages.push(`已有更新归档 v${review.latest}。`);
    if (review.open.length) messages.push(`${review.open.join('、')}当前未月结，实时数据可能继续变化。`);
    if (review.resealed.length) messages.push(`${review.resealed.join('、')}在归档后重新月结，请核对差异。`);
    panel.innerHTML = `<div class="${messages.length?'notice':'field-hint'}">
      ${messages.length?`<p role="status"><strong>归档提醒</strong> ${esc(messages.join(''))}</p>`:''}
      <p>当前为归档 v${result.archive_version}，导出沿用该版本。核对不会修改归档。</p>
      <div class="actions"><button type="button" class="secondary" data-report-compare>核对差异</button>
      <button type="button" class="secondary" data-report-live>查看实时草稿</button></div>
      <div data-report-difference aria-live="polite"></div></div>`;
    panel.querySelector('[data-report-live]').onclick = () => {
      form.elements.archive_version.value = '0';
      form.elements.archive_version.dispatchEvent(new Event('change', {bubbles:true}));
    };
    const button = panel.querySelector('[data-report-compare]');
    const target = panel.querySelector('[data-report-difference]');
    button.onclick = async () => {
      if (button.disabled || ticket !== planVersion) return;
      button.disabled = true;
      target.textContent = '正在核对同月、同范围的实时数据…';
      const params = new URLSearchParams({month:config.month, archive_version:result.archive_version});
      if (config.attraction_id) params.set('attraction_id',config.attraction_id);
      try {
        const diff = await api(`${endpoint}/compare?${params}`, {cache:'no-store'});
        if (!alive() || ticket !== planVersion) return;
        const people = diff.added + diff.removed + diff.changed;
        target.innerHTML = `<p><strong>${diff.changes.length || people ? '本月主要指标核对结果' : '本次核对的主要指标和员工计分结果一致'}</strong></p>
          <p>计分名单新增 ${diff.added} 人，移出 ${diff.removed} 人，分数或归属变化 ${diff.changed} 人。</p>
          ${diff.changes.length ? table(['变动指标', `归档 v${diff.archive_version}`, '实时数据'], diff.changes.map(r=>[r.label,r.before,r.after])) : ''}
          <p class="field-hint">仅核对本月主要指标，不比较历史趋势、照片和手填内容。${diff.scoring_closed?'如需修订，请切换至实时草稿核实后另存新版本。':'当前范围尚未全部月结，暂不能重新归档。'}</p>`;
      } catch (error) {
        if (alive() && ticket === planVersion) target.textContent = error.message || '核对失败，请稍后重试。';
      } finally {
        if (button.isConnected) button.disabled = false;
      }
    };
  }

  function showPlan() {
    releaseImages();
    const pages = currentPlan.pages;
    const skipped = currentPlan.skipped;
    planPage = Math.min(planPage, pages.length - 1);
    const page = pages[planPage];
    planHost.innerHTML = `<div class="hr-slide-nav">
      <button type="button" class="secondary" data-slide-step="-1" ${planPage===0?'disabled':''}>上一页</button>
      <label><span>共 ${pages.length} 页</span><select id="hrReportSlide" aria-label="选择预览页">${pages.map((p,index) => `<option value="${index}" ${planPage===index?'selected':''}>${index+1}. ${esc(p.title)}</option>`).join('')}</select></label>
      <button type="button" class="secondary" data-slide-step="1" ${planPage===pages.length-1?'disabled':''}>下一页</button></div>
      ${skipped.length?`<details class="hr-skipped"><summary>已跳过 ${skipped.length} 个章节</summary><ul>${skipped.map(item => `<li>${esc(item.name)} · ${esc(item.reason)}</li>`).join('')}</ul></details>`:''}
      <div class="hr-slide-frame" data-theme="${esc(draft.template)}">${pageContent(page,currentPlan.files,imageUrls,currentPlan.config)}</div>`;
    get('hrReportSlide').onchange = event => {
      planPage = Number(event.target.value);
      showPlan();
      get('hrReportSlide').focus();
    };
    planHost.querySelectorAll('[data-slide-step]').forEach(button => {
      button.onclick = () => {
        const step = button.dataset.slideStep;
        planPage += Number(step);
        showPlan();
        const next = planHost.querySelector(`[data-slide-step="${step}"]`);
        (next.disabled ? get('hrReportSlide') : next).focus();
      };
    });
  }

  async function loadPlan(ticket) {
    if (!scope || !alive() || (pendingPhotos && draft.mode === 'detail')) return;
    try {
      const config = settings();
      const files = config.sections?.includes('photos') ? [...draft.files] : [];
      if (files.length) config.photo_hashes = await Promise.all(files.map(photoFingerprint));
      if (!alive() || ticket !== planVersion) return;
      const result = await api(`${endpoint}/plan`, json('POST', config));
      if (!alive() || ticket !== planVersion) return;
      if (result.report) {
        const previousCandidates = report && JSON.stringify([report.candidates, report.rankings]);
        report = result.report;
        const removed = new Set(result.removed_nominees || []);
        for (const id of removed) draft.nominees.delete(id);
        if (removed.size) {
          markDraft();
          config.excellent_ids = config.excellent_ids.filter(id => !removed.has(id));
          toast(`${removed.size} 人已不在当前提名范围，勾选已移除`,true);
        }
        const markup = dataContent(report) + rankingContent(report.rankings);
        if (markup !== sourceMarkup) {
          const openSections = new Set([...host.querySelectorAll('details[open] > summary')].map(summary => summary.textContent));
          host.innerHTML = sourceMarkup = markup;
          host.querySelectorAll('details > summary').forEach(summary => {
            if (openSections.has(summary.textContent)) summary.parentElement.open = true;
          });
        }
        if (removed.size || previousCandidates !== JSON.stringify([report.candidates, report.rankings])) showNominees();
      }
      if (options.archives_supported) {
        if (config.archive_version == null) resolvedLatestArchive = result.archive_version ?? 0;
        showArchiveVersions(result.archives || []);
        showArchiveReview(result, config, ticket);
        get('hrReportDataCutoff').textContent = `数据截至 ${result.data_cutoff} · ${result.archive_version ? `归档 v${result.archive_version}` : '实时草稿'}`;
      }
      if (result.plan_error) {
        planHost.innerHTML = `<p class="error" role="alert">${esc(result.plan_error)}</p>`;
        return;
      }
      currentPlan = {...result, config, files};
      showPlan();
    } catch (error) {
      if (alive() && ticket === planVersion) {
        planHost.innerHTML = `<p class="error" role="alert">${esc(error.message)}</p>`;
        host.textContent = '等待同一次成品预览的核对数据';
        sourceMarkup = '';
      }
    } finally {
      if (alive() && ticket === planVersion) {
        host.removeAttribute('aria-busy');
        reflectButtons();
      }
    }
  }

  function schedulePlan(delay = 280) {
    clearTimeout(planTimer);
    const ticket = ++planVersion;
    get('hrReportArchiveReview').hidden = true;
    currentPlan = null;
    releaseImages();
    reflectButtons();
    if (scope) {
      planHost.innerHTML = '<p class="field-hint">正在更新成品预览…</p>';
      if (draft.mode === 'detail') host.setAttribute('aria-busy', 'true');
      planTimer = setTimeout(() => void loadPlan(ticket), delay);
    } else {
      planHost.textContent = '等待统计数据';
    }
  }

  async function load() {
    const current = ++version;
    scope = null;
    report = null;
    sourceMarkup = '';
    host.removeAttribute('aria-busy');
    host.innerHTML = '<p class="field-hint">正在读取统计数据…</p>';
    schedulePlan();
    if (!form.reportValidity()) {
      host.textContent = '请选择有效月份';
      return;
    }
    const nextKey = scopeKey();
    const recoveryDraft = pendingRecovery;
    if (nextKey !== key || recoveryDraft) {
      let restored = recoveryDraft || memory.get(nextKey);
      if (!restored) {
        restored = {...freshDraft(), mode: draft.mode};
        try {
          const saved = account == null ? null : await readReportDraft(nextKey);
          if (!alive() || current !== version) return;
          if (saved) restored = {...restored, ...saved, mode: saved.mode || 'detail', nominees: new Map(saved.nominees), saved: true, revision: 0, savedRevision: 0};
        } catch {
          if (!alive() || current !== version) return;
        }
      }
      if (!alive() || current !== version) return;
      memory.set(nextKey, restored);
      key = nextKey;
      resolvedLatestArchive = undefined;
      get('hrReportArchiveReason').value = '';
      get('hrReportDataCutoff').textContent = '';
      photoEpoch++;
      pendingPhotos = 0;
      draft = restored;
      if (options.archives_supported) showArchiveVersions(draft.archiveVersion > 0 ? [draft.archiveVersion] : []);
      applyDraft();
      if (recoveryDraft) {
        pendingRecovery = null;
        markDraft();
        status('已恢复这次导出的本机草稿，可核对新预览后再导出');
      }
    }
    if (!alive() || current !== version) return;
    const circle = form.elements.attraction_id.value;
    scope = {month: form.elements.month.value, attraction_id: circle ? Number(circle) : null};
    schedulePlan(0);
  }

  function restoreExport(record) {
    if (!record || record.owner !== account) throw new Error('未找到可恢复的本机月报草稿。');
    const {config, files} = record;
    const circle = String(config.attraction_id ?? '');
    if (![...form.elements.attraction_id.options].some(option => option.value === circle)) {
      throw new Error('草稿的原景点圈当前不可选，已保留本机草稿。');
    }
    const month = form.elements.month;
    if (!/^\d{4}-\d{2}$/.test(config.month) || config.month < month.min || config.month > month.max) {
      throw new Error('草稿的原月份当前不可选，已保留本机草稿。');
    }
    month.value = config.month;
    form.elements.attraction_id.value = circle;
    pendingRecovery = {...freshDraft(), archiveVersion:config.archive_version ?? null,
      mode:config.mode || 'detail', template:config.template || options.templates[0]?.id,
      sections:config.sections || [], trendMonths:config.trend_months || 6, meetingNotes:config.meeting_notes || '',
      notes:config.notes || '', birthday:config.birthday || '', caption:config.photo_caption || '', files,
      nominees:new Map((config.excellent_ids || []).map(id => [id, config.excellent_reasons?.[id] || '']))};
    planPage = 0;
    return load();
  }

  form.onsubmit = event => { event.preventDefault(); void load(); };
  form.elements.archive_version.onchange = () => {
    const value = form.elements.archive_version.value;
    draft.archiveVersion = value === '' ? null : Number(value);
    resolvedLatestArchive = undefined;
    markDraft();
    get('hrReportArchiveReason').value = '';
    void load();
  };
  form.elements.mode.onchange = () => { draft.mode = form.elements.mode.value; planPage = 0; markDraft(); reflectTheme(); void load(); };
  form.elements.template.onchange = () => { draft.template = form.elements.template.value; markDraft(); reflectTheme(); schedulePlan(); };
  form.elements.trend_months.onchange = () => { draft.trendMonths = Number(form.elements.trend_months.value); markDraft(); void load(); };
  for (const field of ['month','attraction_id']) form.elements[field].onchange = () => {
    // WebKit may commit the month on blur after the circle already loaded it.
    // Don't replace the comparison controls between pointerdown and click.
    if (scope && scope.month === form.elements.month.value &&
        scope.attraction_id === (Number(form.elements.attraction_id.value) || null)) return;
    void load();
  };
  get('hrReportPlanRefresh').onclick = () => void load();
  get('hrReportMoreNominees').onchange = showNominees;
  const recentExport = get('hrReportRestoreExport');
  let recoveryRead = 0;
  async function updateRecoveryButton() {
    const read = ++recoveryRead;
    try {
      const record = await readReportRecovery(account);
      if (alive() && read === recoveryRead) recentExport.hidden = !record;
    } catch { /* Draft storage may be disabled. */ }
  }
  if (account != null) {
    registerPageCleanup(watchReportRecovery(account, updateRecoveryButton));
    void updateRecoveryButton();
  }
  recentExport.onclick = async () => {
    try {
      const record = await readReportRecovery(account);
      if (!alive()) return;
      recentExport.hidden = !record;
      await restoreExport(record);
    } catch (error) {
      if (alive()) toast(error.message, true);
    }
  };
  editor.addEventListener('change', event => {
    const element = event.target;
    if (element.matches('[data-report-section]')) {
      draft.sections = [...editor.querySelectorAll('[data-report-section]:checked')].map(box => box.dataset.reportSection);
      draft.revision++;
      schedulePlan();
    } else if (element.matches('[data-report-excellent]')) {
      const id = Number(element.dataset.reportExcellent);
      if (element.checked) draft.nominees.set(id,'');
      else draft.nominees.delete(id);
      draft.revision++;
      get('hrReportExcellentCount').textContent = draft.nominees.size ? `（已选 ${draft.nominees.size}）` : '';
      editor.querySelector(`[data-reason-label="${id}"]`).hidden = !element.checked;
      schedulePlan();
    }
  });

  editor.addEventListener('input', event => {
    const element = event.target;
    if (element.matches('[data-report-reason]')) {
      const id = Number(element.dataset.reportReason);
      if (draft.nominees.has(id)) draft.nominees.set(id,element.value);
    } else {
      const field = {hrReportNotes:'notes',hrReportMeetingNotes:'meetingNotes',hrReportBirthday:'birthday',hrReportCaption:'caption'}[element.id];
      if (!field) return;
      draft[field] = element.value;
    }
    draft.revision++;
    schedulePlan();
  });

  editor.addEventListener('click', event => {
    const remove = event.target.closest('[data-remove-photo]');
    if (!remove) return;
    draft.files.splice(Number(remove.dataset.removePhoto),1);
    markDraft();
    reflectPhotoList();
    schedulePlan();
  });

  picker.onchange = async () => {
    const files = Array.from(picker.files);
    picker.value = '';
    const owner = draft;
    const epoch = photoEpoch;
    pendingPhotos++;
    schedulePlan();
    const rejected = [];
    try {
      for (const file of files) {
        const problem = await photoError(file);
        if (!alive() || epoch !== photoEpoch) return;
        if (problem) rejected.push(`${file.name} · ${problem}`);
        else if (owner.files.length >= 12 || owner.files.reduce((n,f) => n+f.size,file.size) > 30*1024*1024) {
          rejected.push(`${file.name} · 已达照片数量或总容量上限。`);
        } else {
          owner.files.push(file);
          owner.revision++;
        }
      }
    } finally {
      if (alive() && epoch === photoEpoch) {
        pendingPhotos--;
        const error = get('hrReportPhotoError');
        error.textContent = rejected.join(' ');
        error.hidden = !rejected.length;
        reflectPhotoList();
        schedulePlan();
      }
    }
  };

  saveDraftButton.onclick = async () => {
    if (!canSaveDraft()) return;
    const owner = draft;
    const revision = owner.revision;
    const savedArchiveVersion = owner.archiveVersion ?? resolvedLatestArchive ?? null;
    try {
      await saveReportDraft(key,{...owner,archiveVersion:savedArchiveVersion,nominees:[...owner.nominees]});
      owner.saved = true;
      owner.savedRevision = revision;
      const pinned = owner.revision === revision && owner.archiveVersion !== savedArchiveVersion;
      if (pinned) owner.archiveVersion = savedArchiveVersion;
      if (alive() && owner === draft) {
        get('hrReportDeleteDraft').hidden = false;
        if ([...memory.values()].every(item => item.revision === item.savedRevision)) clearFormEdits(editor);
        status(owner.revision === revision ? '已保存到本机 · 当前月份与景点圈' : '草稿已保存，还有更新尚未保存');
        if (pinned && scope) {
          form.elements.archive_version.value = savedArchiveVersion;
          void load();
        }
      }
    } catch {
      if (alive() && owner === draft) status('浏览器无法保存草稿。当前编辑内容仍在页面中。');
    }
  };

  get('hrReportDeleteDraft').onclick = async () => {
    const owner = draft;
    try {
      await removeReportDraft(key);
      owner.saved = false;
      if (alive() && owner === draft) {
        markDraft();
        get('hrReportDeleteDraft').hidden = true;
        status('已删除本机已保存的草稿');
      }
    } catch {
      if (alive() && owner === draft) status('浏览器无法删除草稿，请重试。');
    }
  };

  get('hrReportArchive').onclick = async () => {
    if (!currentPlan?.can_archive || exporting || archiving) return;
    const reason = get('hrReportArchiveReason').value.trim();
    const expected = currentPlan.archives[0] || 0;
    if (expected && !reason) {
      get('hrReportArchiveReason').focus();
      toast('请填写更正原因', true);
      return;
    }
    const owner = draft;
    const {config, digest} = currentPlan;
    archiving = true;
    reflectButtons();
    try {
      const archived = await api(`${endpoint}/archive`, json('POST', {...config, plan_digest:digest,
        expected_archive_version:expected, revision_reason:reason}));
      if (alive() && draft === owner && scopeKey() === key) {
        draft.archiveVersion = archived.archive_version;
        markDraft();
        get('hrReportArchiveReason').value = '';
        toast(`已归档 v${archived.archive_version}`);
        await load();
      }
    } catch (error) {
      if (alive() && draft === owner) toast(error.message, true);
    } finally {
      archiving = false;
      if (alive()) reflectButtons();
    }
  };

  exportButton.onclick = async () => {
    if (!currentPlan || exporting || archiving) return;
    const body = new FormData();
    const {config,digest,files,archive_version:reportVersion} = currentPlan;
    body.append('config',JSON.stringify({...config,plan_digest:digest}));
    files.forEach(file => body.append('photos',file));
    exporting = true;
    editor.dataset.submitting = 'true';
    reflectButtons();
    try {
      let reportRecoveryId;
      if (account != null) {
        try {
          reportRecoveryId = await saveReportRecovery(account, {...config,archive_version:reportVersion ?? 0}, files);
        } catch {
          if (alive()) status('浏览器无法保存导出恢复草稿，当前编辑内容仍在页面中。');
        }
      }
      if (state.me?.id !== account) return;
      await queueExport(`${endpoint}/export`,body,{reportRecoveryId});
      if (alive()) toast('月报已加入导出任务，可继续其他工作');
    } catch (error) {
      if (alive()) toast(error.message,true);
    } finally {
      exporting = false;
      if (alive()) {
        delete editor.dataset.submitting;
        reflectButtons();
      }
    }
  };
  if (recovery) {
    try {
      await restoreExport(recovery);
    } catch (error) {
      if (!alive()) return;
      toast(error.message, true);
      await load();
    }
  } else {
    await load();
  }
}

export { renderHrMonthlyReport };
