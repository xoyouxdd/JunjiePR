// Role-aware navigation, identity display and action badges. Pages are composed through context.render().
import { api, json } from './api.js';
import { setAnnouncementBadge, startAnnouncementNotifications } from './announcement-state.js';
import { coalescedRefresh, subscribeRotationUpdates } from './rotation-updates.js';
import { logout } from './auth.js';
import { render } from './context.js';
import { mountDailyWish } from './daily-wish.js';
import { bindDialogLayer, dismissTopLayer, leaveLayer } from './dialogs.js';
import { esc } from './format.js';
import { app, has, state, tabs } from './state.js';
import { backPersonal, pushPersonal, syncPersonalHistory } from './personal-history.js';
import { confirmHistoryExit } from './submission.js';
import { avatarMarkup, showAvatarSettings } from './avatars.js';
import { showAppearanceSettings } from './appearance.js';
import { bindLanguagePicker } from '../language.js';

const avatarAllowed=()=>!['HR_CIRCLE','HR_ADMIN','ADMIN'].includes(state.me?.base_role_code||state.me?.role_code)&&!state.me?.rotation_temporary;
const openAvatarSettings=()=>{document.getElementById('appearanceBtn')?.focus({preventScroll:true});showAvatarSettings({onSaved:renderUserBadge});};

// 本职计分（CM/TR代理TA主管、主管含代理TA GSM）但菜单按管理角色显示时，补上本人成绩入口。
function isActingFrontline(){return ['CM','TR','SUPERVISOR'].includes(state.me?.base_role_code)&&!['CM','TR'].includes(state.me?.role_code);}

function menuItems() {
  const r=state.me.role_code, items=[];
  if(r==='ADMIN')return [...state.me.admin_menu,['password',has('PASSWORD_RESET')?'密码管理':'修改密码']];
  if (['CM','TR'].includes(r)) items.push(['home','个人中心'],['register','登记']);
  else if (['TA_SUPERVISOR','SUPERVISOR'].includes(r)) items.push(['review','复核'],['members','组员记录'],['register','绩效登记'],['entries','主管登记记录']);
  else if (['TA_GSM','GSM'].includes(r)) {items.push(['statistics',has('DATA_EXPORT')?'景点数据与导出':'景点数据查看'],['prRankings','PR排名数据'],['register','绩效登记'],['entries','我的登记记录']);}
  else if (['AM','OM'].includes(r)) {items.push(['statistics','景点数据与导出'],['prRankings','PR排名数据'],['register','POC特别贡献'],['entries','POC登记记录']);}
  else if (r==='SYSTEM_ADMIN') items.push(['hrEmployees','员工管理'],['monthClose','月结'],['circleHrAccounts','景点圈HR账号'],['hrGroups','小组管理'],['circleTransfers','跨圈调动'],['logs','审计日志'],['hrScores','分值设置']);
  else if (r==='HR_CIRCLE') {
    items.push(['hrEmployees','员工管理'],['monthClose','月结'],['hrGroups','小组管理'],['circleTransfers','跨圈调动'],['logs','审计日志'],['hrScores','分值设置'],['prRankings','PR排名数据']);
    if(has('HR_PERFORMANCE_REGISTER'))items.push(['register','绩效登记'],['entries','我的登记记录']);
  }
  else if (r==='HR_ADMIN') {items.push(['hrEmployees','员工管理'],['hrGroups','小组管理'],['circleTransfers','跨圈调动'],['logs','审计日志'],['hrScores','分值设置']);}
  else if (has('DATA_VIEW')) items.push(['statistics',has('DATA_EXPORT')?'景点数据与导出':'景点数据查看']);
  if (r==='GSM'||(r==='TA_GSM'&&state.me.base_role_code==='SUPERVISOR'&&state.me.led_groups?.some(group=>group.leader_type==='formal'))){
    if(has('REVIEW_DIRECT'))items.push(['review','复核']);
    if(has('MEMBER_RECORDS'))items.push(['members','组员记录']);
  }
  if(has('DATA_VIEW')&&!items.some(([id])=>id==='statistics'))items.push(['statistics',has('DATA_EXPORT')?'景点数据与导出':'景点数据查看']);
  if(['CM','TR','SUPERVISOR','TA_SUPERVISOR','TA_GSM','GSM','AM','OM'].includes(state.me.base_role_code||r))items.push(['activityPoints','我的积点卡']);
  if(!state.me.rotation_temporary)items.push(['activities','活动中心']);
  if(state.me.warehouse_entry)items.push(['warehouse','物资管理']);
  if(state.me.guest_letter_access)items.push(['guestLetters','游客来信']);
  if(state.me.guest_letter_manage)items.push(['guestLetterManage','游客来信管理']);
  if(state.me.guest_letter_assign)items.push(['guestLetterManagers','礼仪 GSM 授权']);
  if(has('REVIEW_SUPERVISOR'))items.splice(Math.min(items.length,1),0,['supervisorReview','主管复核']);
  if(has('LOA_REGISTER'))items.push(['loa','LOA登记']);
  if(has('SICK_LEAVE_IMPORT'))items.push(['sickLeaveImport','缺勤登记']);
  if(['SUPERVISOR','GSM','TA_GSM'].includes(r)||has('ARCHIVED_SCORE_CORRECT'))items.push(['quarterlyEfficiency','季度效率加分']);
  if(has('DECLARATION_STATS_VIEW'))items.push(['declarationStatistics','声明登记统计']);
  if(has('HR_MONTHLY_REPORT')&&['GSM','AM','OM','SYSTEM_ADMIN'].includes(r))items.push(['hrMonthlyReport','HR月报制作']);
  if(r==='SYSTEM_ADMIN')items.splice(5,0,['operations','系统运营']);
  if(r==='SYSTEM_ADMIN'&&state.me.base_role_code==='SYSTEM_ADMIN'&&has('SYSTEM_ADMIN'))items.push(['activityPointsGrant','积点补录']);
  const personalAllowed=!['HR_CIRCLE','HR_ADMIN'].includes(state.me.base_role_code||r);
  if(personalAllowed&&!items.some(([id])=>id==='home')){
    const scored=['CM','TR','SUPERVISOR'].includes(state.me.base_role_code)||['TA_SUPERVISOR','SUPERVISOR'].includes(r);
    if(scored)items.unshift(['home','个人中心']);
  }
  items.splice(['CM','TR'].includes(r)?1:0,0,['actionCenter','待办']);
  if(state.me.rotation_entry)items.push(['rotationTest','轮岗看板']);
  if(state.me.recap_entry)items.push(['recap','每日汇报']);
  items.splice(Math.min(items.length,1),0,['announcements','公告中心']);
  items.push(['password',has('PASSWORD_RESET')?'密码管理':'修改密码']);
  items.push(['videoLearning','视频学习']);
  if(!state.me.rotation_temporary)items.push(['learningShares','岗位知识库']);
  return items;
}

// 手机底部栏按角色固定最常用的入口（不含「更多」），没有权限的项自动跳过，不足 4 个时按菜单顺序补齐。
const MOBILE_PRIMARY_TABS={
  CM:['actionCenter','home','register','password'],
  TR:['actionCenter','home','register','password'],
  TA_SUPERVISOR:['actionCenter','review','register','members'],
  ACTING_FRONTLINE:['actionCenter','review','register','home'],
  SUPERVISOR:['actionCenter','review','register','home'],
  TA_GSM:['actionCenter','statistics','register','entries'],
  GSM:['actionCenter','statistics','register','entries'],
  AM:['actionCenter','statistics','register','prRankings'],
  OM:['actionCenter','statistics','register','prRankings'],
  HR_ADMIN:['actionCenter','hrEmployees','logs','circleTransfers'],
  HR_CIRCLE:['actionCenter','hrEmployees','register','monthClose','logs'],
  SYSTEM_ADMIN:['actionCenter','hrEmployees','monthClose','logs'],
};

const MOBILE_PRIMARY_COUNT=4;

// 底部栏宽度有限，长名称用短名显示（无障碍标签和「更多」里仍用全名）。
const MOBILE_SHORT_LABELS={'景点数据与导出':'景点数据','景点数据查看':'景点数据','我的登记记录':'登记记录','主管登记记录':'登记记录','PR排名数据':'PR排名','POC特别贡献':'POC贡献'};

function mobilePrimaryIds(items){
  const available=new Set(items.map(([id])=>id));
  const ids=((['CM','TR'].includes(state.me.base_role_code)&&isActingFrontline()?MOBILE_PRIMARY_TABS.ACTING_FRONTLINE:MOBILE_PRIMARY_TABS[state.me.role_code])||['actionCenter']).filter(id=>available.has(id));
  if(available.has('announcements')&&!ids.includes('announcements'))ids.splice(1,0,'announcements');
  for(const [id] of items){ if(ids.length>=MOBILE_PRIMARY_COUNT) break; if(!ids.includes(id)&&!NAV_FOOTER_IDS.includes(id)) ids.push(id); }
  const primary=ids.slice(0,MOBILE_PRIMARY_COUNT);
  const personal=available.has('home')&&['CM','TR','TA_SUPERVISOR','SUPERVISOR'].includes(state.me.role_code)?'home':null;
  if(personal&&!primary.includes(personal))primary[primary.length-1]=personal;
  return primary;
}

function userIdentityParts(){
  const me=state.me;
  return {name:me.name,employeeNo:me.employee_no,role:me.role_label||me.role_name,circle:me.attraction_name||'',members:me.member_count?`${me.member_count}名组员`:''};
}

function renderUserBadge(){
  const badge=document.getElementById('userBadge');
  if(!badge) return;
  const p=userIdentityParts();
  badge.innerHTML=`<span class="identity-portrait" aria-hidden="true">${avatarMarkup(state.me.avatar_key,p.name)||`<span>${esc((p.name||'我').slice(0,1))}</span>`}</span><span class="identity-copy"><span class="identity-name">${esc(p.name)}<small class="identity-employee-no">工号 ${esc(p.employeeNo)}</small></span><span class="identity-meta">${esc(p.role)}${p.circle?' · '+esc(p.circle):''}${p.members?' · '+esc(p.members):''}</span></span>`;
  badge.title=[p.name,p.employeeNo,p.role,p.circle,p.members].filter(Boolean).join(' · ');
  Object.assign(badge.dataset,{employeeName:p.name,employeeNo:p.employeeNo,roleLabel:p.role||'',circleLabel:p.circle});
  const appearance=document.getElementById('appearanceBtn');
  if(appearance){
    appearance.hidden=!!state.me.rotation_temporary;
    delete appearance.dataset.avatarSettings;delete appearance.dataset.appearanceSettings;
    appearance.setAttribute('aria-label','个人外观');
    if(avatarAllowed()){appearance.dataset.avatarSettings='';appearance.onclick=openAvatarSettings;}
    else{appearance.dataset.appearanceSettings='';appearance.onclick=showAppearanceSettings;}
  }
  const logoutButton=document.getElementById('logoutBtn');if(logoutButton)logoutButton.hidden=!state.me.rotation_temporary;
}

function updateIdentityMemberCount(count){
  if(!state.me||!Number.isInteger(count)||count<0||state.me.member_count===count)return;
  state.me.member_count=count;
  renderUserBadge();
  const row=tabs.querySelector('[data-identity-member-count]');
  if(row){
    const label=userIdentityParts().members;
    row.querySelector('dd').textContent=label;
    row.hidden=!label;
  }
}

function mobileIdentityCard(){
  const p=userIdentityParts();
  const rows=[['姓名',p.name],['工号',p.employeeNo],['角色',p.role],['景点圈',p.circle]].filter(([,v])=>v);
  return `<section class="mobile-identity-card" aria-label="我的身份"><dl>${rows.map(([k,v])=>`<div><dt>${esc(k)}</dt><dd${k==='角色'?' data-role-label':''}>${esc(v)}</dd></div>`).join('')}<div data-identity-member-count${p.members?'':' hidden'}><dt>组员</dt><dd>${esc(p.members)}</dd></div></dl>${avatarAllowed()?'<button type="button" class="secondary" data-avatar-settings>个人外观与头像</button>':'<button type="button" class="secondary" data-appearance-settings>个人外观</button>'}</section>`;
}

const NAV_FOOTER_IDS=['password'];

// The board keeps its existing shell. Other pages share one presentation
// taxonomy between the sidebar and the phone drawer, after authorization.
const BOARD_GROUPS=[
  {id:'work',label:'工作',ids:['recap','announcements','home','review','supervisorReview','register','quarterlyEfficiency','absence','members','entries','videoLearning','guestLetters','warehouse','guestLetterManage']},
  {id:'data',label:'数据',ids:['statistics','prRankings','declarationStatistics','sickLeaveImport','hrMonthlyReport']},
  {id:'people',label:'人事',ids:['hrEmployees','circleHrAccounts','hrGroups','circleTransfers','loa']},
  {id:'close',label:'结算',ids:['monthClose','hrScores']},
  {id:'govern',label:'治理',ids:['logs']},
  {id:'system',label:'系统',ids:['operations','guestLetterManagers']},
  {id:'rotation',label:'轮岗',ids:['rotationTest']},
];

const WORKSPACE_GROUPS=[
  {label:'日常工作',ids:['announcements','home']},
  {label:'登记与复核',ids:['review','supervisorReview','register','entries','members','quarterlyEfficiency']},
  {label:'数据与报表',ids:['statistics','prRankings','declarationStatistics','hrMonthlyReport']},
  {label:'人事与考勤',ids:['hrEmployees','hrGroups','circleTransfers','absence','sickLeaveImport','loa']},
  {label:'结算与系统',ids:['monthClose','hrScores','operations','logs','circleHrAccounts','guestLetterManagers']},
  {label:'现场与物资',ids:['recap','warehouse']},
  {label:'轮岗',ids:['rotationTest']},
  {label:'学习与成长',ids:['videoLearning','learningShares']},
  {label:'活动与来信',ids:['activities','activityPoints','activityPointsGrant','guestLetters','guestLetterManage']},
];

const mickeyHeadPath='M9.8 30.5C6.3 27.7 5.9 22.2 8.1 18.4 2.7 17.1 1.8 11.5 4.9 8.7 8.2 5.6 13.7 6.9 14.7 13.2 16.7 12.5 19.2 12.6 21.3 13.1 22 7.5 27.2 5.7 30.3 8.7 33.2 11.5 32.9 16.5 27.8 18.3 30.1 22.4 29.4 27.4 26.2 30.1 22.4 33.4 14.1 33.9 9.8 30.5Z';

function navIcon(id){
  const inner={
    warehouse:'<path d="m3 8 9-5 9 5v12H3zM7 20v-9h10v9M7 14h10M7 17h10"/>',
    activities:'<path d="M3 8h18v4H3zM5 12v9h14v-9M12 8v13M12 8C4 8 4 2 8 3q3 0 4 5c8 0 8-6 4-5q-3 0-4 5"/>',
    activityPoints:'<rect x="3" y="5" width="18" height="14" rx="3"/><path d="M3 10h18M7 15h4"/>',
    activityPointsGrant:'<path d="M14 5H4v14h16v-8M15 6h6M18 3v6M8 14h5"/>',
    quarterlyEfficiency:'<path d="M4 20h16M5 16l5-6 4 3 6-8M14 5h6v6"/>',
    hrMonthlyReport:'<path d="M5 3h10l4 4v14H5zM14 3v5h5M9 16v-3M12 16v-6M15 16v-2"/>',
    sickLeaveImport:'<path d="M4 6h16v15H4zM8 3v5M16 3v5M9 14h6M12 11v6"/>',
    wish:'<path d="m10 3 2.6 6.4L19 12l-6.4 2.6L10 21l-2.6-6.4L1 12l6.4-2.6zM19 2v6M16 5h6"/>',
    guestLetters:'<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m4 7 8 6 8-6"/>',
    guestLetterManage:'<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m4 7 8 6 8-6"/>',
    guestLetterManagers:'<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
    home:'<path d="M4 11 12 4l8 7"/><path d="M6 10.5V20h4.5v-6h3V20H18v-9.5"/>',
    actionCenter:'<rect x="4" y="4" width="16" height="16" rx="2"/><path d="M8 10h8M8 14h5"/>',
    announcements:'<path d="M4 10v5h4l9 4V6L8 10H4zM8 15l2 5M20 9v7"/>',
    videoLearning:'<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m10 9 5 3-5 3z"/>',
    learningShares:'<path d="M12 5v16M12 5C8 2 4 3 3 4v15c3-2 6-1 9 2 3-3 6-4 9-2V4c-3-2-6-1-9 1Z"/>',
    register:'<circle cx="12" cy="12" r="8"/><path d="M12 8v8M8 12h8"/>',
    review:'<rect x="4" y="4" width="16" height="16" rx="2"/><path d="M8 12.5 10.5 15l5.5-6"/>',
    supervisorReview:'<rect x="4" y="4" width="16" height="16" rx="2"/><path d="M8 12.5 10.5 15l5.5-6"/>',
    members:'<circle cx="9" cy="8" r="3"/><circle cx="17" cy="9" r="2.4"/><path d="M3.6 19c.6-3.2 2.8-5 5.4-5s4.8 1.8 5.4 5M14.2 14.4c2 .3 3.7 1.8 4.2 4.6"/>',
    absence:'<rect x="4" y="5" width="16" height="15" rx="2"/><path d="M8 3v4M16 3v4M4 10h16M9.5 14.5l5 5M14.5 14.5l-5 5"/>',
    loa:'<rect x="4" y="5" width="16" height="15" rx="2"/><path d="M8 3v4M16 3v4M4 10h16M9 14h6M9 17h4"/>',
    entries:'<rect x="6" y="3" width="12" height="18" rx="2"/><path d="M9 8h6M9 12h6M9 16h4"/>',
    statistics:'<path d="M4 19h16M7 16V11M12 16V8M17 16v-5"/>',
    declarationStatistics:'<rect x="4" y="4" width="16" height="16" rx="2"/><path d="M8 9h8M8 13h8M8 17h5"/>',
    prRankings:'<path d="M8 20h8M12 16v4M7 4h10v5a5 5 0 0 1-10 0V4zM7 6H4.8A3.2 3.2 0 0 0 8 10.2M17 6h2.2A3.2 3.2 0 0 1 16 10.2"/>',
    hrEmployees:'<circle cx="12" cy="8" r="3.4"/><path d="M5 20c1.1-3.6 3.6-5.5 7-5.5s5.9 1.9 7 5.5"/>',
    monthClose:'<rect x="4" y="5" width="16" height="15" rx="2"/><path d="M8 3v4M16 3v4M4 10h16M8.5 15.5 11 18l4.5-5"/>',
    circleHrAccounts:'<rect x="4" y="10" width="16" height="10" rx="1.5"/><path d="M8 10V7.5a4 4 0 0 1 8 0V10"/>',
    hrGroups:'<circle cx="8" cy="8" r="2.4"/><circle cx="16" cy="8" r="2.4"/><circle cx="12" cy="16" r="2.4"/><path d="M10 9.6 11.2 13.8M14 9.6 12.8 13.8"/>',
    circleTransfers:'<path d="M8 7h11l-3.2-3.2M16 17H5l3.2 3.2"/>',
    rotationTest:'<path d="M19 12a7 7 0 0 1-12.2 4.7M5 12a7 7 0 0 1 12.2-4.7"/><path d="M17.5 3.5v4h-4M6.5 20.5v-4h4"/>',
    logs:'<path d="M6 4h9l3 3v13H6z"/><path d="M15 4v3h3M8 12h8M8 16h5.5"/>',
    hrScores:'<path d="M4 7h10M4 12h16M4 17h7"/><circle cx="16.5" cy="7" r="2"/><circle cx="12.5" cy="17" r="2"/>',
    operations:'<circle cx="12" cy="12" r="3"/><path d="M12 3.5V6M12 18v2.5M5 6.6 6.8 8M17.2 16l1.8 1.4M5 17.4 6.8 16M17.2 8l1.8-1.4"/>',
    changelog:'<circle cx="12" cy="12" r="8"/><path d="M12 8v4.2L15 14"/>',
    password:'<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
    about:'<circle cx="12" cy="12" r="8"/><path d="M12 11v6M12 7v.1"/>',
    more:'<circle cx="6" cy="12" r="1.5"/><circle cx="12" cy="12" r="1.5"/><circle cx="18" cy="12" r="1.5"/>',
    search:'<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4 4"/>',
    filter:'<path d="M4 6h16M7 12h10M10 18h4"/>',
    inbox:'<path d="m5 5-2 9v6h18v-6l-2-9H5Z"/><path d="M3 14h5l2 3h4l2-3h5"/>',
    bookmark:'<path d="M6 4h12v17l-6-4-6 4V4Z"/>',
    mickey:`<path d="${mickeyHeadPath}" transform="scale(.667)" stroke-width="2.1"/>`,
    check:'<path d="m5 12 4 4L19 6"/>',
    pencil:'<path d="m4 16 12-12 4 4-12 12H4zm10-10 4 4"/>',
    arrowBack:'<path d="m11 5-7 7 7 7M4 12h16"/>',
    chevron:'<path d="m8 5 7 7-7 7"/>',
    grid:'<rect x="4" y="4" width="6" height="6" rx="1"/><rect x="14" y="4" width="6" height="6" rx="1"/><rect x="4" y="14" width="6" height="6" rx="1"/><rect x="14" y="14" width="6" height="6" rx="1"/>',
    circle:'<circle cx="12" cy="12" r="8"/>',
  };
  return `<svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${inner[id]||(id==='profile'?inner.hrEmployees:inner.circle)}</svg>`;
}

function groupedMenu(items,definitions){
  const byId=new Map(items.map(item=>[item[0],item]));
  const used=new Set();
  const pin=byId.get('actionCenter')||null;
  if(pin) used.add('actionCenter');
  const groups=[];
  for(const def of definitions){
    const groupItems=def.ids.map(id=>byId.get(id)).filter(Boolean);
    if(!groupItems.length) continue;
    groupItems.forEach(([id])=>used.add(id));
    const pointsOnly=groupItems.every(([id])=>id==='activityPoints'||id==='activityPointsGrant');
    groups.push({id:def.id,label:pointsOnly?'积点管理':def.label,items:groupItems});
  }
  const footer=NAV_FOOTER_IDS.map(id=>byId.get(id)).filter(Boolean);
  footer.forEach(([id])=>used.add(id));
  const leftover=items.filter(([id])=>!used.has(id));
  if(leftover.length) groups.push({id:'other',label:'其他',items:leftover});
  return {pin,groups,footer};
}

function sidebarMenu(items,workspace){
  if(!workspace)return groupedMenu(items,BOARD_GROUPS);
  if(!items.some(([id])=>id==='rotationTest'))return groupedMenu(items,WORKSPACE_GROUPS);

  // Keep exactly as many destinations ahead of the board as before. Where
  // possible pair both learning links after it and both guest links before it.
  const original=groupedMenu(items,BOARD_GROUPS);
  const index=original.groups.findIndex(group=>group.id==='rotation');
  const before=original.groups.slice(0,index).flatMap(group=>group.items);
  const after=original.groups.slice(index+1).flatMap(group=>group.items);
  const video=before.findIndex(([id])=>id==='videoLearning');
  const activity=after.findIndex(([id])=>id==='activities');
  if(video>=0&&activity>=0)[before[video],after[activity]]=[after[activity],before[video]];
  const regroup=part=>groupedMenu(part,WORKSPACE_GROUPS).groups;
  return {...original,groups:[...regroup(before),original.groups[index],...regroup(after)]};
}

function isTabActive(id){return id===state.tab||(id==='statistics'&&state.tab==='statisticsDetail');}

function currentPageMeta(grouped){
  if(state.tab==='changelog') return {group:'',name:'更新记录'};
  if(state.tab==='statisticsDetail') return {group:'数据与报表',name:'绩效明细'};
  if(grouped.pin&&grouped.pin[0]===state.tab) return {group:'',name:grouped.pin[1]};
  for(const group of grouped.groups){
    const item=group.items.find(([id])=>id===state.tab);
    if(item) return {group:group.label,name:item[1]};
  }
  const foot=grouped.footer.find(([id])=>id===state.tab);
  if(foot) return {group:'',name:foot[1]};
  return {group:'',name:''};
}

function renderPageHeading(grouped){
  const heading=document.getElementById('pageHeading');
  if(!heading) return;
  const meta=currentPageMeta(grouped);
  if(!meta.name||state.tab==='actionCenter'){heading.hidden=true;heading.innerHTML='';return;}
  heading.hidden=false;
  heading.innerHTML=`${meta.group?`<span class="page-heading-group">${esc(meta.group)}</span>`:''}<h1>${esc(meta.name)}</h1>`;
}

function syncAppBadge(total){
  const count=Math.max(0,Number(total)||0);
  try{
    if(count&&typeof navigator.setAppBadge==='function')navigator.setAppBadge(Math.min(count,99));
    else if(!count&&typeof navigator.clearAppBadge==='function')navigator.clearAppBadge();
  }catch(_){/* Browser and installed-app badge support is optional. */}
}

let actionBadgeRequest=0;
let rotationBadgeRequest=0,rotationBadge=null,actionBadgeBase=null;

function paintActionBadge(total,todoCount){
  state.actionBadgeTotal=Math.max(0,Number(total)||0);
  document.querySelectorAll('[data-action-center-badge]').forEach(badge=>{
    badge.textContent=state.actionBadgeTotal>99?'99+':String(state.actionBadgeTotal);
    badge.hidden=state.actionBadgeTotal===0;
  });
  if(todoCount!==undefined){
    const todo=app.querySelector('[data-action-center-todo-count]');
    const summary=app.querySelector('[data-action-center-total-count]');
    if(todo)todo.textContent=String(todoCount);
    if(summary)summary.textContent=String(state.actionBadgeTotal);
  }
  syncAppBadge(state.actionBadgeTotal);
}

function rotationBadgeRead(){return {account:state.me?.id,sequence:++rotationBadgeRequest};}

function applyRotationBadge(count,read){
  if(!state.me||!Number.isInteger(count)||count<0||read.account!==state.me.id)return;
  if(rotationBadge?.account!==read.account||read.sequence>=rotationBadge.sequence)rotationBadge={...read,count};
  if(actionBadgeBase?.account===read.account){
    paintActionBadge(actionBadgeBase.total+rotationBadge.count,actionBadgeBase.todo+rotationBadge.count);
  }
}

function setActionBadge(total,data,read){
  ++actionBadgeRequest;
  if(!data){paintActionBadge(total);return;}
  const rotation=Number(data.items?.find(item=>item.type==='rotation_step')?.count||0);
  actionBadgeBase={account:state.me?.id,total:total-rotation,todo:Number(data.total||0)-rotation};
  applyRotationBadge(rotation,read);
}

async function fetchActionBadge(){
  if(state.me?.rotation_temporary)return;
  if(!state.me||!menuItems().some(([id])=>id==='actionCenter'))return;
  const request=++actionBadgeRequest;
  const read=rotationBadgeRead();
  const employeeId=state.me.id;
  const isUpgradeReviewer=state.me.role_code==='GSM'&&has('DEDUCTION_ALL');
  try{
    const [data,upgradeData,recoveryData]=await Promise.all([
      api('/api/action-center'),
      isUpgradeReviewer?api('/api/deduction-upgrades/pending?mine_only=true'):Promise.resolve({items:[]}),
      api('/api/deduction-upgrades/recovery'),
    ]);
    if(request!==actionBadgeRequest||state.me?.id!==employeeId)return;
    const todoCount=Number(data.total||0);
    setActionBadge(todoCount+(upgradeData.items||[]).length+(upgradeData.notices||[]).length+(recoveryData.items||[]).length,data,read);
    if(data.announcement_counts)setAnnouncementBadge(data.announcement_counts);
    return data;
  }catch(_){/* A badge refresh must never interrupt the existing page workflow. */}
}

const refreshActionBadge=coalescedRefresh(fetchActionBadge);
const refreshRotationBadge=coalescedRefresh(async()=>{
  const read=rotationBadgeRead();
  const result=await api('/api/rotation-board/todo-count',{viewScoped:false});
  applyRotationBadge(result.rotation_todo_count,read);
});
let rotationBadgeIdentity=null,stopRotationBadge=null;

function syncRotationBadge(){
  const identity=state.me?.rotation_entry&&state.me.role_code!=='ADMIN'&&!state.me?.rotation_temporary?state.me.id:null;
  if(identity===rotationBadgeIdentity)return;
  stopRotationBadge?.();stopRotationBadge=null;rotationBadgeIdentity=identity;
  if(identity!==null)stopRotationBadge=subscribeRotationUpdates(()=>{
    if(state.me?.id===identity&&!document.querySelector('[data-rotation-live]'))void refreshRotationBadge();
  });
}

function showAboutSystem(trigger){
  if(document.querySelector('[data-about-dialog]'))return;
  const overlay=document.createElement('div');
  overlay.className='modal-overlay';
  overlay.innerHTML=`<section class="modal-card about-system" data-about-dialog role="dialog" aria-modal="true" aria-labelledby="aboutSystemTitle">
    <header class="about-system-heading">
      <h3 id="aboutSystemTitle">关于系统</h3>
      <button type="button" class="about-system-close" data-about-close aria-label="关闭关于系统">×</button>
    </header>
    <div class="about-system-brand">
      <img src="${esc(document.querySelector('.app-brand-logo').src)}" alt="" width="58" height="58">
      <h2>FZ团队工作台</h2>
      <p class="field-hint" data-about-version aria-live="polite">正在读取版本…</p>
    </div>
    <div class="about-language" role="group" aria-labelledby="aboutLanguageTitle">
      <span id="aboutLanguageTitle">系统语言</span>
      <div class="about-language-options" translate="no">
        <button type="button" lang="zh-CN" data-language="zh-CN">简体中文</button>
        <button type="button" lang="en" data-language="en">English</button>
      </div>
    </div>
    <p class="field-hint about-system-status" data-language-status role="status"></p>
    <section class="about-system-editions" aria-label="版本积累">
      <p class="about-system-edition-total" role="status"><strong data-about-edition-count>—</strong><span data-about-edition-label>个版本有记录</span></p>
      <p class="about-system-origin">从 2026 年 7 月的试点起步</p>
      <span class="about-system-gold-star" aria-hidden="true">✦</span>
    </section>
    <details class="about-system-history">
      <summary><span>成长历程</span><span class="about-system-chevron" aria-hidden="true">›</span></summary>
      <ol>
        <li><strong>2026 年 7 月 · 试点起步</strong><span>开始尝试汇总月度认可与签卡明细</span></li>
        <li><strong>认可与复核</strong><span>把登记、批复和统计放到同一个工作台</span></li>
        <li><strong>公告与轮岗</strong><span>集中查看公告、轮岗安排和个人待办</span></li>
        <li><strong>岗位知识库</strong><span>把景点圈的岗位经验整理成攻略</span></li>
      </ol>
    </details>
    <button type="button" class="secondary about-system-updates" data-about-updates><span>更新记录</span><span aria-hidden="true">›</span></button>
    <dl class="about-system-credits">
      <div class="about-system-maintainers"><dt>建设与维护</dt><dd><span data-about-maintainers>正在读取…</span><button type="button" class="link-button about-system-edit" data-about-edit hidden>编辑名单</button></dd></div>
      <div><dt>建议与反馈</dt><dd><span data-about-feedback>正在读取…</span></dd></div>
    </dl>
    <form class="about-system-editor" data-about-form hidden>
      <label for="aboutMaintainers">建设与维护</label>
      <textarea id="aboutMaintainers" name="maintainers" rows="2" maxlength="200" required placeholder="多个姓名可分行填写"></textarea>
      <label for="aboutFeedback">建议与反馈</label>
      <textarea id="aboutFeedback" name="feedback" rows="2" maxlength="200" placeholder="填写提供建议与反馈的人员姓名"></textarea>
      <p class="field-hint">每项最多200字，可分行填写；建议与反馈可留空。</p>
      <div class="about-system-editor-actions"><button type="submit">保存</button><button type="button" class="secondary" data-about-cancel>取消</button></div>
    </form>
    <p class="field-hint about-system-status" data-about-status role="status" aria-live="polite"></p>
  </section>`;
  document.body.appendChild(overlay);
  bindLanguagePicker(overlay);
  const close=overlay.querySelector('[data-about-close]');
  let saving=false,credits=null;
  const layer=bindDialogLayer(overlay,{initialFocus:close,allowClose:()=>!saving,onClose:()=>{const target=trigger?.getClientRects().length?trigger:tabs.querySelector('[data-open-more]');target?.focus({preventScroll:true});}});
  close.onclick=()=>layer.close();
  overlay.addEventListener('click',event=>{if(event.target===overlay)layer.close();});
  overlay.querySelector('[data-about-updates]').onclick=()=>{layer.close();gotoTab('changelog');};
  const version=overlay.querySelector('[data-about-version]');
  const editionCount=overlay.querySelector('[data-about-edition-count]'),editionLabel=overlay.querySelector('[data-about-edition-label]');
  const paintVersions=(data)=>{
    if(!overlay.isConnected)return;
    version.textContent=data.app_version?`版本 ${data.app_version}`:'暂时无法读取版本';
    const counted=Number.isInteger(data.version_count)&&data.version_count>=0;
    editionCount.textContent=counted?data.version_count:'—';
    editionLabel.textContent=counted?'个版本有记录':'暂时无法读取版本数';
  };
  api('/api/changelog').then(paintVersions).catch(()=>paintVersions({}));
  const names=overlay.querySelector('[data-about-maintainers]'),feedback=overlay.querySelector('[data-about-feedback]'),edit=overlay.querySelector('[data-about-edit]'),form=overlay.querySelector('[data-about-form]'),input=form.elements.maintainers,feedbackInput=form.elements.feedback,cancel=overlay.querySelector('[data-about-cancel]'),status=overlay.querySelector('[data-about-status]'),updates=overlay.querySelector('[data-about-updates]');
  const paintCredits=()=>{names.translate=feedback.translate=false;names.textContent=credits.maintainers;feedback.textContent=credits.feedback||'—';edit.hidden=!credits.can_edit;};
  api('/api/about-system').then(data=>{if(!overlay.isConnected)return;credits=data;paintCredits();}).catch(()=>{if(overlay.isConnected){names.textContent='名单读取失败，请重新打开';feedback.textContent='—';}});
  edit.onclick=()=>{if(!credits?.can_edit)return;input.value=credits.maintainers;feedbackInput.value=credits.feedback;form.hidden=false;edit.hidden=true;status.textContent='';input.focus();};
  cancel.onclick=()=>{form.hidden=true;status.textContent='';paintCredits();edit.focus();};
  form.onsubmit=async event=>{
    event.preventDefault();if(saving||!credits?.can_edit)return;
    saving=true;status.textContent='正在保存…';
    const controls=[...form.querySelectorAll('button,textarea'),close,updates];controls.forEach(node=>node.disabled=true);
    try{credits=await api('/api/about-system',json('PUT',{maintainers:input.value,feedback:feedbackInput.value,revision:credits.revision}));form.hidden=true;paintCredits();status.textContent='已保存';edit.focus();}
    catch(error){status.textContent=error.message;}
    finally{saving=false;controls.forEach(node=>node.disabled=false);}
  };
}

function positionLandingWish(host,landingTab){
  const landing=state.tab===landingTab;
  host.hidden=!landing;
  if(!landing)return;
  const workbench=landingTab==='actionCenter';
  if(workbench||landingTab==='home')app.after(host);
  else app.before(host);
  let toggle=host.querySelector('[data-workbench-wish-toggle]');
  if(workbench&&!toggle){
    toggle=document.createElement('button');
    toggle.type='button';
    toggle.dataset.workbenchWishToggle='';
    toggle.innerHTML=navIcon('wish')+'今日小祝福'+navIcon('chevron');
    toggle.setAttribute('aria-expanded','false');
    toggle.onclick=()=>toggle.setAttribute('aria-expanded',String(toggle.getAttribute('aria-expanded')!=='true'));
    host.prepend(toggle);
  }else if(!workbench)toggle?.remove();
  mountDailyWish(host,state.me.id,{integrated:true});
}

function drawerGroups(overflow,tabButton,about){
  const button=item=>tabButton(item,'mobile-more-item');
  const section=(label,content)=>`<section class="drawer-group" aria-label="${esc(label)}"><p>${esc(label)}</p><div>${content}</div></section>`;
  // Keep the board at the same boundary in the authorized overflow list.
  const board=overflow.findIndex(([id])=>id==='rotationTest');
  const part=items=>{
    const {groups,pin}=groupedMenu(items,WORKSPACE_GROUPS);
    return (pin?button(pin):'')+groups.map(g=>section(g.label,g.items.map(button).join(''))).join('');
  };
  const body=board<0?part(overflow):part(overflow.slice(0,board))+button(overflow[board])+part(overflow.slice(board+1));
  return body+section('账号与帮助',overflow.filter(([id])=>NAV_FOOTER_IDS.includes(id)).map(button).join('')+about);
}

let syncMenuHistory;

// Install only for the authenticated workbench. Subviews continue to own
// their history within a tab. The menu never stores form values or files.
export function enableMenuHistory(){
  if(syncMenuHistory||!history.pushState||state.me.rotation_temporary)return;
  const owner=state.me.id;
  let current=null,guard=null;
  const index=()=>window.navigation?.currentEntry?.index;
  const stay=destination=>{
    const delta=current.index-destination.index;
    history.go(delta||Math.sign(current.step-destination.step)||1);
  };
  const target=url=>url.searchParams.has('employee_ids')?'statisticsDetail':url.searchParams.get('view');
  function save(push,tab,step,url,extra={}){
    const entry={...extra,workspace:{owner,tab,step}};
    history[push?'pushState':'replaceState'](entry,'',url);
  }
  function menuUrl(tab){
    const url=new URL(location.href);
    if(url.searchParams.has('employee_ids')){
      for(const key of ['employee_ids','kind','month','return_attraction_id','return_title','return_keyword'])url.searchParams.delete(key);
    }
    url.searchParams.set('view',tab);
    return url;
  }
  syncMenuHistory=tab=>{
    if(tab==='rotationTest')return; // The board uses its own document.
    const url=new URL(location.href),entry=history.state?.workspace;
    const sameOwner=entry?.owner===owner;
    const step=sameOwner?entry.step:(current?.step??0);
    try{
      if(!current){
        const valid=(!entry||sameOwner)&&(!target(url)||target(url)===tab);
        save(false,tab,step,valid?url:menuUrl(tab),valid?history.state:{});
      }else if(current.tab!==tab&&target(url)!==tab){
        // Personal and statistics links may already have pushed their destination.
        if(!sameOwner)save(false,current.tab,step,url,history.state);
        save(true,tab,step+1,menuUrl(tab));
      }
      current={tab,step:history.state?.workspace?.step??step,index:index()};
    }catch{
      // A restricted webview can refuse history writes. Keep in-app navigation usable.
      current={tab,step,index:index()};
    }
  };
  window.addEventListener('popstate',event=>{
    if(!current||state.me?.id!==owner)return;
    const entry=event.state?.workspace;
    const url=new URL(location.href);
    const requested=target(url)||entry?.tab;
    const items=menuItems();
    const allowed=items.some(([id])=>id===(requested==='statisticsDetail'?'statistics':requested))||requested==='changelog';
    const valid=(!entry||entry.owner===owner)&&allowed;
    const tab=valid?requested:items.find(([id])=>id!=='rotationTest')?.[0];
    if(!tab||tab==='rotationTest')return;
    if(valid&&tab===current.tab&&!guard){
      current.index=index();
      return;
    }
    const destination={tab,step:entry?.step??current.step,index:index()};
    const restore=()=>{
      current=destination;
      if(!valid)save(false,tab,current.step,menuUrl(tab));
      gotoTab(tab);
    };
    // The URL has already moved. Cancel must traverse back to the original
    // entry without re-rendering the edited form or truncating Forward.
    if(guard){
      event.stopImmediatePropagation();
      guard.destination=destination;
      guard.restore=restore;
      return;
    }
    if(dismissTopLayer()){
      event.stopImmediatePropagation();
      stay(destination);
      return;
    }
    const leave=confirmHistoryExit();
    if(!leave){restore();return;}
    event.stopImmediatePropagation();
    guard={destination,restore};
    leave.then(approved=>{
      const pending=guard;
      guard=null;
      if(pending.destination.tab===current.tab)return;
      if(approved){pending.restore();return;}
      stay(pending.destination);
    });
  },true);
}

function renderTabs() {
  if(state.me.role_code!=='ADMIN'||state.me.admin_features.includes('news'))startAnnouncementNotifications(refreshActionBadge);
  syncRotationBadge();
  const items=menuItems(),landingTab=items[0]?.[0];
  if (!state.tab || (!items.some(i=>i[0]===state.tab) && !['statisticsDetail','changelog'].includes(state.tab))) state.tab=landingTab;
  syncMenuHistory?.(state.tab);
  syncPersonalHistory(state.tab, gotoTab);
  const wishHost=document.getElementById('themeStory');
  if(wishHost)positionLandingWish(wishHost,landingTab);
  // Presentation scope only; navigation membership and permissions stay intact.
  app.dataset.view=state.tab;
  app.toggleAttribute('data-workspace-ui',!['announcements','rotationTest'].includes(state.tab));
  const tabButton=([id,name],extraClass='')=>`<button type="button" data-tab="${id}" class="${isTabActive(id)?'active':''} ${extraClass}" ${isTabActive(id)?'aria-current="page"':''} title="${esc(name)}" aria-label="${esc(name)}">${navIcon(id)}<span class="nav-label">${esc(name)}</span>${id==='announcements'?`<b class="nav-count-badge" data-announcement-badge ${(state.me.announcement_counts?.pending||0)?'':'hidden'}>${(state.me.announcement_counts?.pending||0)>99?'99+':(state.me.announcement_counts?.pending||0)}</b>`:id==='actionCenter'?`<b class="nav-count-badge" data-action-center-badge ${state.actionBadgeTotal?'':'hidden'}>${state.actionBadgeTotal>99?'99+':state.actionBadgeTotal}</b>`:''}</button>`;
  const workspace=state.tab!=='rotationTest'&&!state.me.rotation_temporary;
  const grouped=sidebarMenu(items,workspace);
  tabs.toggleAttribute('data-grouped-nav',workspace);
  const desktopPin=grouped.pin?`<div class="nav-pin">${tabButton(grouped.pin)}</div>`:'';
  const desktopGroups=grouped.groups.map(group=>{
    const active=group.items.some(([id])=>isTabActive(id));
    return `<section class="nav-group${active?' is-active':''}" aria-label="${esc(group.label)}"><p class="nav-group-label">${esc(group.label)}</p>${group.items.map(item=>tabButton(item)).join('')}</section>`;
  }).join('');
  const aboutButton=extraClass=>`<button type="button" class="${extraClass}" data-open-about aria-label="关于系统">${navIcon('about')}<span class="nav-label">关于系统</span></button>`;
  const desktopFooter=`<div class="nav-footer">${grouped.footer.map(item=>tabButton(item)).join('')}${aboutButton('nav-about')}</div>`;
  const ids=mobilePrimaryIds(items);
  const primary=ids.map(id=>items.find(i=>i[0]===id));
  const overflow=items.filter(i=>!ids.includes(i[0]));
  const overflowActive=overflow.some(([id])=>id===state.tab);
  const mobileTab=([id,name])=>tabButton([id,name]).replace(`<span class="nav-label">${esc(name)}</span>`,`<span class="nav-label">${esc(MOBILE_SHORT_LABELS[name]||name)}</span>`);
  const previousNavScroll=tabs.querySelector('.nav-scroll')?.scrollTop||0;
  const mobileAbout=aboutButton('secondary mobile-more-item nav-about');
  const drawerContent=workspace?drawerGroups(overflow,tabButton,mobileAbout):overflow.map(item=>tabButton(item,'mobile-more-item')).join('');
  const moreMenu=`<div class="mobile-more-menu" role="group" aria-label="更多功能">${drawerContent}</div>`;
  tabs.innerHTML=`<div class="tabs-desktop">${desktopPin}<div class="nav-scroll">${desktopGroups}</div>${desktopFooter}</div><div class="tabs-mobile has-overflow">${primary.map(mobileTab).join('')}<button type="button" data-open-more class="${overflowActive?'active':''}" aria-label="打开更多功能" title="更多">${navIcon('more')}<span class="nav-label">更多</span></button></div><div class="mobile-more-drawer" hidden><div class="mobile-more-drawer-panel" role="dialog" aria-modal="true" aria-label="更多功能"><header><strong>更多功能</strong><button type="button" class="secondary" data-close-more>关闭</button></header>${mobileIdentityCard()}${moreMenu}${workspace?'':mobileAbout}<button type="button" class="secondary mobile-logout" data-mobile-logout>退出登录</button></div></div>`;
  const nextNavScroll=tabs.querySelector('.nav-scroll');
  if(nextNavScroll&&previousNavScroll)nextNavScroll.scrollTop=previousNavScroll;
  document.body.classList.add('has-nav');
  renderPageHeading(grouped);
  const drawer=tabs.querySelector('.mobile-more-drawer');
  let drawerLayer=null;
  const closeDrawer=()=>{drawerLayer?.close();};
  drawer?.addEventListener('click',event=>{if(event.target===drawer)closeDrawer();});
  tabs.querySelectorAll('[data-open-about]').forEach(button=>button.onclick=()=>{closeDrawer();showAboutSystem(button);});
  tabs.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>{
    closeDrawer();
    const target=b.dataset.tab;
    if(target==='home' && backPersonal('home'))return;
    if(state.tab==='home'){
      if(target==='guestLetters')pushPersonal('guestList',{pane:'all',page:1,selected:null});
      if(target==='activities')pushPersonal('activities',{filter:'all',page:1});
    }
    gotoTab(target);
  });
  tabs.querySelector('[data-open-more]')?.addEventListener('click',()=>{if(!drawer||!drawer.hidden)return;drawer.hidden=false;drawerLayer=bindDialogLayer(drawer,{root:drawer.querySelector('.mobile-more-drawer-panel')||drawer,initialFocus:drawer.querySelector('[data-close-more]'),remove:false,inertRoots:[document.getElementById('app'),document.getElementById('pageHeading'),tabs.querySelector('.tabs-desktop'),tabs.querySelector('.tabs-mobile')].filter(Boolean),onClose:()=>{drawerLayer=null;leaveLayer(drawer,()=>{drawer.hidden=true;});}});});
  tabs.querySelector('[data-close-more]')?.addEventListener('click',closeDrawer);
  tabs.querySelector('[data-avatar-settings]')?.addEventListener('click',()=>{closeDrawer();openAvatarSettings();});
  tabs.querySelector('[data-appearance-settings]')?.addEventListener('click',()=>{closeDrawer();showAppearanceSettings();});
  tabs.querySelector('[data-mobile-logout]')?.addEventListener('click',logout);
}

function gotoTab(tab){if(tab==="recap"){location.assign("/recap");return;}state.tab=tab;renderTabs();render();}

export { applyRotationBadge, gotoTab, menuItems, mickeyHeadPath, mobilePrimaryIds, navIcon, refreshActionBadge, renderTabs, renderUserBadge, rotationBadgeRead, setActionBadge, updateIdentityMemberCount };
