// Localize interface copy only. Keep the mounted view, form controls, API data
// and business identifiers intact, including during background refreshes.
const storageKey = 'junjiepr.language';
const source = 'zh-CN';
const attributes = ['aria-label','aria-description','aria-valuetext','placeholder','title','label','alt','data-label','data-title'];
const validityMessages = new WeakMap();
const originals = new WeakMap();
let language = source;
let catalog, loading, observer, request = 0;

function preference() {
  try { return localStorage.getItem(storageKey) === 'en' ? 'en' : source; }
  catch { return source; }
}

async function loadEnglish() {
  if (catalog) return;
  const url = new URL('language-en.json', import.meta.url);
  url.search = new URL(import.meta.url).search;
  loading ??= fetch(url).then(response => {
    if (!response.ok) throw new Error('Language unavailable');
    return response.json();
  }).finally(() => { loading = null; });
  const messages = await loading;
  if (typeof messages?.系统语言 !== 'string' || !messages.$formats) throw new Error('Invalid language file');
  catalog = messages;
  indexFormats(messages.$formats);
}

// Only translate whole labels. Do not substitute words in names, notes,
// uploaded content, messages, employee records or editable text.
const protectedContent = [
  '[translate="no"]','[contenteditable]','script','style','code','pre','canvas','[data-language]',
  '.identity-portrait','.personal-profile-main h2','.personal-profile-avatar','.appearance-identity strong',
  '.employee-search-result strong','.employee-selected strong','.recognizer-menu strong','.batch-recognizer-person strong',
  '[data-hr-circle]:not([data-hr-circle="none"]) .hr-circle-head h3','.hr-person-name',
  '.hr-block-title > span','.group-name','.group-circle-name','.statistics-tree-toggle strong',
  '.member-score-person strong','.member-score-avatar','.rt-staffing-point li strong',
  '.monthly-recognition-rate h3',
  'select:is([name*="attraction"],[name*="circle"]) option:not([value=""])',
  'select[name*="employee"]:not([name="recognizer_employee_id"]) option:not([value=""])',
  '.announcement-card-main h3','.announcement-card-main p','.announcement-detail > h2',
  '.announcement-summary','.announcement-body','.announcement-update p','.changelog-items',
  '.rt-ticker-track','.rt-pn','.rt-person-menu-head strong','[data-op-pid] .rt-name',
  '.points-redemption-copy strong','.activity-copy','.activity-events h3','.activity-events h2',
  '.learning-circles [data-circle]','.learning-row h3','.learning-detail-heading h2',
  '.video-card-copy h3','.guest-entry-copy strong','.guest-fold-title',
  '[data-wh-action="query-stock-item"]','.wh-task-title strong','.wh-owner-identity strong',
  '.recognition-inbox-item blockquote p','.mm-name','.mm-facts','.mm-originals article p',
].join(',');
// Match a complete message against fixed pieces, without constructing a
// regular expression from the catalog. Keep the interpolated values intact.
const formats = new Map();
const monthNames = ['一','二','三','四','五','六','七','八','九','十','十一','十二'];
const englishMonths = ['January','February','March','April','May','June','July','August','September','October','November','December'];
const systemValues = new Set([
  'TA主管','TA 主管','代理TA主管','代理TA GSM','代理主管','最高管理员','景点圈HR','HR管理员',
  '声明','备忘录','一级警告','二级警告','违规病假','迟到早退','同类型','考勤-未打卡','考勤-异地打卡',
  '安全','服务','效率','团队','团队合作','礼仪','展开','收起',
  '消息','待查收','已查收','收藏','公告','待签收','岗位知识库','声明登记统计',
  '考勤-迟到30分钟内','考勤-迟到30分钟以上','考勤-早退30分钟内','考勤-早退30分钟以上',
  'CM/TR全部','全部人群','当前组织归属（该月尚未月结）','CM/TR获认可','主管获认可','合计','整体',
  '暂无健康报告','未配置','未安排','待指定','拦截登记','全勤分','综合分','改善','未当值 MOD',
  '全部景点圈','全部小组','全部人员','全部角色','全部状态','全部月份','全部类型','全部日期','未分组',
  '已确认','未确认','已提交','未提交','未处理','已处理','已撤销','已作废','待处理','待复核','已通过','不通过','已驳回',
  '病假','无薪病假','事假','旷工','迟到','早退','全勤','扣分','加分','认可','主管','经理','管理员','培训师',
  '开园','闭园','工作中','休息中','休息','用餐','待上岗','在岗','排班','已完成','未完成','进行中','已结束',
]);
const han = /[\u3400-\u9fff]/;
function indexFormats(messages) {
  for (const [pattern, output] of Object.entries(messages)) {
    const parts = pattern.split(/\{\d+\}/);
    const anchor = parts.reduce((best, part) => part.length > best.length ? part : best, '');
    const key = anchor.match(han)?.[0] || pattern.match(han)?.[0];
    if (!key) continue;
    if (!formats.has(key)) formats.set(key, []);
    formats.get(key).push({
      pattern, parts, output, anchor, size:parts.join('').length,
      usesArtwork:pattern.startsWith('已使用'),
      hasSeparator:/ · | \| | \/ /.test(pattern),
    });
  }
}

function parameters(text, parts) {
  if (!text.startsWith(parts[0]) || !text.endsWith(parts[parts.length - 1])) return;
  let start = parts[0].length;
  const values = [];
  for (let i = 1; i < parts.length; ++i) {
    const end = i === parts.length-1 ? text.length-parts[i].length : text.indexOf(parts[i], start+1);
    if (end <= start) return;
    values.push(text.slice(start, end));
    start = end + parts[i].length;
  }
  return values;
}

function formatted(text, requireSeparator = false) {
  let best, args;
  for (const key of new Set(text)) {
    const candidates = formats.get(key);
    if (!candidates) continue;
    for (const entry of candidates) {
      if (requireSeparator && !entry.hasSeparator) continue;
      if (entry.size <= (best?.size || 0) || !text.includes(entry.anchor)) continue;
      const values = parameters(text, entry.parts);
      if (!values) continue;
      // Short units must not match the end of a name or a longer sentence.
      if (entry.size <= 2 && !values.some(v => systemValues.has(v) || /^[\dA-Za-z.:/ +%-]+$/.test(v))) continue;
      if (entry.size <= 2 && values.some(v => /[，。；！？]/.test(v))) continue;
      best = entry;
      args = values;
    }
  }
  if (!best) return;
  return best.output.replace(/\{(\d+)\}/g, (_, i) => {
    const value = args[i];
    if (!han.test(value)) return value;
    // These placeholders contain user-provided names or notes, even when
    // they happen to be identical to a role, category or action label.
    if (i === '0' && /^(?:来自 |复核说明：|负责人：|签卡人：|登记人：|主管 |代理主管 |带组 · |景点圈 |\{0\}，|\{0\} · \{1\} (?:· \{2\}分|PR排名))/.test(best.pattern)) return value;
    if (/^\d{4}年\d{1,2}月$/.test(value)) return english(value);
    const month = value.endsWith('月') ? monthNames.indexOf(value.slice(0,-1)) : -1;
    if (month !== -1) return englishMonths[month];
    if (systemValues.has(value) || best.usesArtwork) return catalog[value] || value;
    return value;
  });
}

// Identity strings mix application-defined roles and counts with literal
// names, employee IDs and circle names. Only localize the application fields.
function identityText(text, element) {
  const badge = element.closest('#userBadge');
  if (badge?.dataset.roleLabel) {
    const {employeeName, employeeNo, roleLabel, circleLabel} = badge.dataset;
    const parts = element === badge ? [employeeName, employeeNo] : [];
    if (element !== badge && !element.matches('.identity-meta')) return;
    const members = text.match(/(?:^| · )(\d+)名组员$/);
    return [...parts, roleLabel.split(' · ').map(s => catalog[s] || s).join(' · '),
      circleLabel, members && english(members[1] + '名组员')].filter(Boolean).join(' · ');
  }
  if (element.id === 'rtWho') {
    const parts = text.split(' · ');
    return parts.map((s,i) => i < parts.length-1 ? s.replace(/(?:^|· )([^·]+)$/, (all, role) =>
      catalog[role] ? all.replace(role, () => catalog[role]) : all) : s).join(' · ');
  }
}

function compound(text) {
  // A rule preview is assembled from three independent scoring settings.
  if (/^(按声明\/|固定扣减|每次固定加|每次按认可人角色加分).+；.+；/.test(text)) {
    const clauses = text.replace(/。$/, '').split('；');
    const terms = clauses.map(s => english(s, null, false));
    if (terms.every(Boolean)) return terms.join('. ') + '.';
  }
  // Staffing notices join independently rendered counts. A generic
  // template ending in "people" would swallow the preceding labels.
  if (/^(?:保留 \d+ 岗|需接替 \d+ 人|缺 \d+ 人) · /.test(text)) {
    return text.split(' · ').map(part => english(part,null,false) || part).join(' · ');
  }
  // A name in a formatted row may also be a valid button label. Preserve
  // it by matching the row before splitting it into independent messages.
  if (/ · | \| | \/ /.test(text)) {
    const row = formatted(text, true);
    if (row) return row;
  }
  // Keep final punctuation on each sentence. A lookbehind literal prevents
  // Safari before 16.4 from parsing the entire workbench, even in Chinese.
  const parts = text.split(/(\n+| · | \| | \/ )/)
    .flatMap(part => part.match(/[^。！？]*[。！？]|[^。！？]+/g) || []);
  const joined = parts.length > 1 ? parts.map(part => {
    const label = part.trim();
    if (!han.test(label)) return part;
    const translated = english(label, null, false);
    return translated ? part.replace(label, () => translated) : part;
  }).join('').replace(/([.!?])(?=[A-Z])/g, '$1 ') : text;
  if (!han.test(joined)) return joined;
  const whole = formatted(text);
  if (!whole || !han.test(whole)) return whole || joined;
  // A generic prefix can match an entire multi-sentence notification.
  // Prefer the individual sentences if they give more complete coverage.
  return joined !== text && /\n|[。！？]./.test(text) ? joined : whole;
}

const phoneLabels = {
  公告中心:'News',个人中心:'Me',员工管理:'Staff',绩效登记:'Log',登记:'Log',
  景点数据:'Data',PR排名:'Ranks',组员记录:'Team',登记记录:'Entries',月结:'Closing',
  修改密码:'Password',审计日志:'Logs',跨圈调动:'Transfers',POC贡献:'POC',
};
const months = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
function english(text, element, combine = true) {
  if (element?.matches('[data-filter-range] option') && text.startsWith('覆盖')) return 'Includes ' + text.slice(2);
  if (element?.matches('[data-filter-feature] option, .grant-section > strong')) {
    return text.split(' · ').map(s => catalog[s] || s).join(' · ');
  }
  if (element?.matches('#hrReportSlide option')) {
    return text.replace(/^(\d+\. )(.+)$/, (_, number, title) => number + (english(title) || title));
  }
  if (element?.matches('.hr-slide header p') && /^全部景点圈  \d+\/\d+$/.test(text)) {
    return text.replace('全部景点圈', catalog['全部景点圈']);
  }
  if (element?.matches('.hr-slide td') && /^\d+ .+ \/ .+ \/ \d+人$/.test(text)) {
    return text.replace(/(\d+)人$/, (_, count) => count + (count === '1' ? ' person' : ' people'));
  }
  if (element?.matches('#hrReportDataCutoff, .hr-slide-context, .hr-slide-copy p') && text.includes('数据截至 ')) {
    return text.split(/( · |\n)/).map(s => english(s) || s).join('');
  }
  if (element?.matches('.hr-slide header p') && text.includes('  实际加分 ')) {
    const [scope, scores] = text.split('  实际加分 ');
    return (scope === '全部景点圈' ? catalog[scope] : scope) + '  ' + english('实际加分 ' + scores);
  }
  if (element?.matches('#userBadge, .identity-meta, #rtWho')) {
    const identity = identityText(text,element);
    if (identity) return identity;
  }
  const paging = /^第(\d+)页，共(\d+)[条项]$/.exec(text);
  if (paging) {
    if (element && !element.matches('.pagination span')) return;
    return 'Page ' + paging[1] + ' · ' + paging[2] + (paging[2] === '1' ? ' item' : ' items');
  }
  if (phoneLabels[text] && element?.closest('.tabs-mobile .nav-label')) return phoneLabels[text];
  if (text === '收藏' && element?.closest('[data-ann-view="favorites"]')) return 'Saved';
  if (text === '公告中心' && element?.matches('.tabs-desktop .nav-label')) return 'Notices';
  if (text === '公告' && element?.matches('.ann-desktop-word')) return ' notice';
  if (Object.prototype.hasOwnProperty.call(catalog, text)) return catalog[text];
  let m;
  if ((m = /^(.+)（全局）$/.exec(text)) && catalog[m[1]]) return catalog[m[1]] + ' (all circles)';
  if ((m = /^(\d{4}-\d\d-\d\d) (周[一二三四五六日天])$/.exec(text))) return m[1] + ' ' + english(m[2]);
  if ((m = /^1\s*(人|次|项|天|小时|份|个月)$/.exec(text))) {
    return '1 ' + ({人:'person',次:'time',项:'item',天:'day',小时:'hour',份:'copy',个月:'month'})[m[1]];
  }
  if ((m = /^(.+)　(待确认|待指定|待排|未安排)$/.exec(text))) return (catalog[m[1]] || m[1]) + ' · ' + catalog[m[2]];
  if ((m = /^(SDMT|MAZE|HPS|WTP|LEAD|热力追踪) (设备交接|投入|退出|早检|启动备注|日常运营|异常|清场|再次清客|计划关队|今日|明日|原报表代号)$/.exec(text))) {
    return m[1] + ' · ' + (m[2] === '退出' ? 'Out of service' : catalog[m[2]]);
  }
  if ((m = /^(\d{4})年(\d{1,2})月(\d{1,2})日$/.exec(text))) return months[Number(m[2])-1] + ' ' + m[3] + ', ' + m[1];
  if ((m = /^(\d{1,2})月(\d{1,2})日$/.exec(text))) return months[Number(m[1])-1] + ' ' + m[2];
  if ((m = /^周([一二三四五六日天])$/.exec(text))) return ['Mon','Tue','Wed','Thu','Fri','Sat','Sun','Sun']['一二三四五六日天'.indexOf(m[1])];
  if ((m = /^版本 ([\w.-]+)$/.exec(text))) return 'Version ' + m[1];
  if ((m = /^工号 (\S+)$/.exec(text))) return 'ID ' + m[1];
  if ((m = /^(\d+)名组员$/.exec(text))) return m[1] + (m[1] === '1' ? ' member' : ' members');
  if ((m = /^(\d{4})年(\d{1,2})月(的签卡记录|暂无签卡|签卡汇总)?$/.exec(text))) {
    const month = months[Number(m[2])-1] + ' ' + m[1];
    return ({的签卡记录:'Cards for ',暂无签卡:'No cards for ',签卡汇总:'Card summary for ' }[m[3]] || '') + month;
  }
  if ((m = /^(\d{1,2})月$/.exec(text))) return months[Number(m[1])-1];
  if ((m = /^(\d{4})年$/.exec(text))) return m[1];
  if ((m = /^(\d+) 封未读$/.exec(text))) return m[1] + ' unread';
  if ((m = /^1 (条|条结果|张|笔)$/.exec(text))) {
    return '1 ' + ({条:'item',条结果:'result',张:'card',笔:'entry'})[m[1]];
  }
  if ((m = /^([+-]?\d+) (点|分|条|条结果|张|笔)$/.exec(text))) {
    return m[1] + ' ' + ({点:'pts',分:'pts',条:'items',条结果:'results',张:'cards',笔:'entries'})[m[2]];
  }
  if ((m = /^认可实际计入 ([\d.]+) 分。$/.exec(text))) return 'Recognition points credited: ' + m[1] + '.';
  if ((m = /^登记 (\d+)$/.exec(text))) return 'Entry ' + m[1];
  if ((m = /^(\d+)\/5 条$/.exec(text))) return m[1] + '/5';
  if ((m = /^提交 (\d+) 条认可$/.exec(text))) return 'Submit ' + m[1] + ' entries';
  if ((m = /^待复核记录（共(\d+)条，最早提交的在前）$/.exec(text))) return m[1] + ' pending · Oldest first';
  if ((m = /^已处理记录（已确认和不通过，共(\d+)条）$/.exec(text))) return m[1] + ' reviewed · Approved and rejected';
  if ((m = /^本页(\d+)条 · 共(\d+)条$/.exec(text))) return m[1] + ' of ' + m[2];
  if ((m = /^工作区 \/ (管理|小组|培训跟进|交接|授权)$/.exec(text))) return 'Workspace / ' + catalog[m[1]];
  if ((m = /^已显示(\d+)条公告，共(\d+)条$/.exec(text))) return 'Showing ' + m[1] + ' of ' + m[2] + ' announcements';
  if ((m = /^(\d+ \/ \d+) · (\d+)条$/.exec(text))) return m[1] + ' · ' + m[2] + ' items';
  if ((m = /^本次更新公告 · (V[\w.-]+)$/.exec(text))) return 'What’s new · ' + m[1];
  if ((m = /^当前系统 (V[\w.-]+) · (.*)。下面只列出和你这个角色相关的变更。$/.exec(text))) {
    return 'Current version ' + m[1] + ' · Changes for your role (' + (catalog[m[2]] || m[2]) + ').';
  }
  return combine ? compound(text) : formatted(text);
}

const optionLabels = new WeakMap();
function optionLabel(element) {
  const previous = optionLabels.get(element);
  if (previous && element.getAttribute('label') === previous) element.removeAttribute('label');
  optionLabels.delete(element);
  if (language !== 'en' || element.hasAttribute('label') || element.closest(protectedContent)) return;
  const value = element.textContent.trim();
  const translated = uiText(value);
  if (translated !== value) {
    element.setAttribute('label', translated);
    optionLabels.set(element, translated);
  }
}

function localize(node, attribute) {
  const element = attribute ? node : node.parentElement;
  if (!element) return;
  // An option with no value submits its text. Localize its display label
  // separately, so selecting it still sends the original business key.
  if (element.tagName === 'OPTION' && !element.hasAttribute('value')) {
    if (attribute === 'label' && optionLabels.has(element)) return;
    if (!attribute) return optionLabel(element);
  }
  const value = attribute ? element.getAttribute(attribute) : node.data;
  const saved = originals.get(node);
  const key = attribute || 'text';
  const previous = saved?.[key];
  let replacement;
  if (previous && value === previous.english) {
    if (language === 'en') return;
    replacement = previous.original;
    delete saved[key];
  } else {
    if (previous) delete saved[key];
    if (language !== 'en' || !value || value.length > 4096 || !/[\u3400-\u9fff]/.test(value)) return;
    const text = value.trim();
    const translated = english(text, element);
    if (typeof translated !== 'string' || translated === text) return;
    if (!attribute && element.matches('.identity-name, textarea, .mobile-identity-card dd:not([data-role-label]):not([data-identity-member-count] dd)')) return;
    if (!attribute && element.matches('.medal-circle h3')) return;
    if (!attribute && element.matches('.personal-profile-main p') && node !== element.firstChild && text !== '未分配') return;
    if (element.closest(protectedContent) && (!attribute || attribute === 'label' || element.closest('[translate="no"]'))) return;
    replacement = value.replace(text, () => translated);
    const record = saved || {};
    record[key] = {original:value, english:replacement};
    originals.set(node, record);
  }
  if (attribute) element.setAttribute(attribute, replacement);
  else node.data = replacement;
}

function visit(root) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
  for (let node = root; node; node = walker.nextNode()) {
    if (node.nodeType === Node.TEXT_NODE) localize(node);
    else if (node.nodeType === Node.ELEMENT_NODE) {
      if (validityMessages.has(node)) setUiValidity(node, validityMessages.get(node));
      for (const name of attributes) if (node.hasAttribute(name)) localize(node, name);
    }
  }
}

function observeChanges() {
  observer ??= new MutationObserver(changes => {
    // Process only the changed subtrees. Our own translations need no second pass.
    observer.disconnect();
    try {
      for (const change of changes) {
        if (!change.target.isConnected) continue;
        if (change.type === 'attributes') localize(change.target, change.attributeName);
        else if (change.type === 'characterData') localize(change.target);
        else if (change.target.tagName === 'OPTION') visit(change.target);
        else for (const node of change.addedNodes) if (node.isConnected) visit(node);
      }
    } finally { observeChanges(); }
  });
  observer.observe(document.documentElement, {
    childList:true, subtree:true, characterData:true, attributeFilter:attributes,
  });
}

function syncPicker(message = '') {
  for (const button of document.querySelectorAll('.about-language [data-language]')) {
    button.setAttribute('aria-pressed', String(button.dataset.language === language));
  }
  const status = document.querySelector('[data-language-status]');
  if (status) status.textContent = message;
}

async function setLanguage(next, save = false) {
  const id = ++request;
  if (next === 'en' && !catalog) {
    syncPicker('正在加载英语…');
    try { await loadEnglish(); }
    catch {
      if (id === request) syncPicker('英语加载失败，请重新点击 English。');
      return;
    }
  }
  if (id !== request) return;
  if (language !== next) {
    observer?.disconnect();
    language = next;
    document.documentElement.lang = next;
    visit(document.documentElement);
    if (language === 'en') observeChanges();
    document.dispatchEvent(new Event('fz-language-change'));
  }
  syncPicker();
  if (save) {
    try { localStorage.setItem(storageKey, next); }
    catch { syncPicker(language === 'en' ? 'Language changed for this page only.' : '浏览器未允许保存，语言仅在当前页面生效。'); }
  }
}

// For labels rendered outside the DOM, such as canvas instructions.
export function uiText(label) {
  return language === 'en' && typeof label === 'string' && (label === '、' || han.test(label)) ? english(label) ?? label : label;
}

export function setUiValidity(control, message) {
  if (message) validityMessages.set(control, message);
  else validityMessages.delete(control);
  control.setCustomValidity(uiText(message));
}

// The browser's default message follows the OS locale. Supply English for
// the current report only, without leaving a valid field in an invalid state.
function nativeValidation(event) {
  const control = event.target;
  const flags = control.validity;
  if (language !== 'en' || !flags || flags.customError) return;
  let message = 'Please enter a valid value.';
  if (flags.valueMissing) {
    message = control.type === 'checkbox' ? 'Please check this box.' :
      control.matches('select, input[type=radio]') ? 'Please select an option.' :
      control.type === 'file' ? 'Please select a file.' : 'Please fill out this field.';
  } else if (flags.rangeUnderflow) message = 'Minimum value: ' + control.min + '.';
  else if (flags.rangeOverflow) message = 'Maximum value: ' + control.max + '.';
  else if (flags.tooShort) message = 'Enter at least ' + control.minLength + ' characters.';
  else if (flags.tooLong) message = 'Enter no more than ' + control.maxLength + ' characters.';
  else if (flags.patternMismatch) message = control.title || 'Please use the required format.';
  else if (flags.typeMismatch && control.type === 'email') message = 'Please enter a valid email address.';
  else if (flags.typeMismatch && control.type === 'url') message = 'Please enter a valid URL.';
  control.setCustomValidity(message);
  queueMicrotask(() => {
    if (control.validationMessage === message && !validityMessages.has(control)) control.setCustomValidity('');
  });
}

export function bindLanguagePicker(root) {
  syncPicker();
  for (const button of root.querySelectorAll('[data-language]')) {
    button.onclick = () => setLanguage(button.dataset.language, true);
  }
}

if (typeof window !== 'undefined' && window.addEventListener) {
  // The rotation board and the daily recap still run as classic scripts.
  window.FZLanguage = {text:uiText};
  if (typeof document !== 'undefined') document.addEventListener?.('invalid', nativeValidation, true);
  if (preference() === 'en') void setLanguage('en');
  window.addEventListener('storage', event => {
    if (event.key === storageKey || event.key === null) void setLanguage(preference());
  });
}
