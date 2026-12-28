// Native ES module composition. Business pages share explicit modules and never depend on this entry.
import { renderAbsence, renderLoa, renderSickLeaveImport } from './app/absence.js';
import { renderAccountReset, renderCircleHrAccounts, renderPasswordChangeRequired, renderPasswordPage } from './app/accounts.js';
import { showReleaseAnnouncement } from './app/announcement.js';
import { api } from './app/api.js';
import { configureViews, render, beginViewRequest, deferredModule, pageTimeout, registerPageCleanup } from './app/context.js';
import { renderEntries } from './app/entries.js';
import { startExportTasks } from './app/export-tasks.js';
import { esc, monthNow, monthStart, shiftMonth, today } from './app/format.js';
import { granted } from './app/admin-accounts.js';
import { guestLetterApi, renderGuestLetters } from './app/guest-letters.js';
import { renderHome } from './app/home.js';
import { renderActivityPoints, renderActivityPointsGrant } from './app/activity-points.js';
import { renderMembers } from './app/members.js';
import { enableMenuHistory, gotoTab, menuItems, refreshActionBadge, renderTabs, renderUserBadge } from './app/navigation.js';
import { renderActionCenter, renderChangelog, renderOperations } from './app/operations.js';
import { renderRegister } from './app/registration.js';
import { renderFrontlineReview, renderSupervisorReview, renderUpgradeReview } from './app/reviews.js';
import { renderRotationTest, mountRotationTasks } from './app/rotation.js';
import { applyCircleTheme, installPageBindHint, installScreenWatermark } from './app/security.js';
import { takeSession } from './app/startup.js';
import { app, state, has, canMakeHrReport, declarationQuery, monthCloseScope, monthCloseUrl, rankingQuery, rankingScope, defaultVideoLibrary } from './app/state.js';
import { bindStatisticsHistory, renderStatistics, renderStatisticsDetail, statisticsDetailContext } from './app/statistics.js';
import { toast } from './app/toast.js';

async function openWarehouse(){
  const request=beginViewRequest();
  const initialView=state.warehouseOpenTasks?'tasks':undefined;
  const warehouseCode=typeof state.warehouseOpenTasks==='string'?state.warehouseOpenTasks:undefined;
  state.warehouseOpenTasks=false;
  const {renderWarehouse}=await import('./app/warehouse.js');
  if(!request.isCurrent())return;
  return renderWarehouse(app,{
    api,initialView,warehouseCode,userId:state.me.id,isCurrent:request.isCurrent,onChanged:refreshActionBadge,
  });
}

function deferredView(name, firstImport, select, destination, prepare){
  const load=deferredModule(name,firstImport,select);
  if(!prepare)return {destination,load};
  return {destination,load,start(target){
    if(eligible(state.tab))return typeof prepare==='function'?prepare(target):api(prepare);
  }};
}

// Only the committed visit calls these. Match date/scope against the form again
// after import, including when the calendar changes during a slow download.
function monthStatus(){
  const {month,circle,available}=monthCloseScope(shiftMonth(monthNow(),-1));
  if(!available.length||!/^\d{4}-\d{2}$/.test(month))return;
  const url=monthCloseUrl(month,circle);
  return {url,read:api(url,{cache:'no-store'})};
}
function initialRanking(){
  const {scopedHr,circles,circle}=rankingScope();
  if(scopedHr&&!circles.length)return;
  const fields=[['attraction_id',circle],['start_date',monthStart()],['end_date',today()]];
  // FormData omits the disabled population control for circle HR.
  if(!scopedHr)fields.push(['population','frontline']);
  const url='/api/pr-rankings?'+rankingQuery(fields,'overall','frontline','score',1);
  return {url,read:api(url)};
}
function transferOptions(){
  return Promise.all([api('/api/hr/circle-transfers'),api('/api/hr/group-options')]);
}

const views={
  home: renderHome,
  guestLetters: renderGuestLetters,
  guestLetterManage: deferredView('guest-letter-manager',()=>import('./app/guest-letter-manager.js'),m=>m.renderGuestLetterManage),
  guestLetterManagers: deferredView('guest-letter-manager',()=>import('./app/guest-letter-manager.js'),m=>m.renderGuestLetterManagers,null,guestLetterApi+'/admin/managers'),
  activityPoints: renderActivityPoints,
  activityPointsGrant: renderActivityPointsGrant,
  activities: deferredView('activities',()=>import('./app/activities.js'),m=>m.renderActivities,'activityDestination'),
  actionCenter: renderActionCenter,
  warehouse: openWarehouse,
  operations: renderOperations,
  register: renderRegister,
  quarterlyEfficiency: async()=> (await import('./app/quarterly-efficiency.js')).renderQuarterlyEfficiency(),
  absence: renderAbsence,
  entries: renderEntries,
  review: renderFrontlineReview,
  supervisorReview: renderSupervisorReview,
  upgradeReview: renderUpgradeReview,
  members: renderMembers,
  statistics: renderStatistics,
  statisticsDetail: renderStatisticsDetail,
  declarationStatistics: deferredView('declarations',()=>import('./app/declarations.js'),m=>m.renderDeclarationStatistics,
    'declarationRecordFocus',focus=>has('DECLARATION_STATS_VIEW')?api(declarationQuery(focus,monthNow())):undefined),
  prRankings: deferredView('rankings',()=>import('./app/rankings.js'),m=>m.renderPrRankings,null,initialRanking),
  password: renderPasswordPage,
  accountReset: renderAccountReset,
  circleHrAccounts: renderCircleHrAccounts,
  hrEmployees: deferredView('hr-employees',()=>Promise.all([
    import('./app/hr-employees.js'),import('./app/hr-account-changes.js')
  ]).then(([directory])=>directory),m=>read=>m.renderHrEmployees(false,read),null,
    ()=>['staff','edit','status','delete','groups'].some(granted)?api('/api/hr/organization'):undefined),
  monthClose: deferredView('month-close',()=>import('./app/month-close.js'),m=>read=>m.renderMonthClose(read,warmRelatedHr),null,monthStatus),
  circleTransfers: deferredView('hr',()=>import('./app/hr.js'),m=>m.renderCircleTransfers,null,transferOptions),
  hrGroups: deferredView('hr',()=>import('./app/hr.js'),m=>m.renderHrGroups),
  hrScores: deferredView('score-settings',()=>import('./app/score-settings.js'),m=>m.renderScoreSettings,null,'/api/hr/scoring-config'),
  logs: deferredView('hr',()=>import('./app/hr.js'),m=>m.renderLogs,null,'/api/admin/logs'),
  changelog: renderChangelog,
  sickLeaveImport: renderSickLeaveImport,
  loa: renderLoa,
  hrMonthlyReport: deferredView('monthly-report',()=>import('./app/monthly-report.js'),m=>m.renderHrMonthlyReport,'hrReportRecovery','/api/hr-monthly-reports/options'),
  rotationTest: renderRotationTest,
  announcements: deferredView('announcements',()=>Promise.all([
    import('./app/announcements.js'),import('./app/announcement-ui.js')
  ]).then(([center])=>center),m=>m.renderAnnouncements),
  videoLearning: deferredView('video-learning',()=>import('./app/video-learning.js'),m=>m.renderVideoLearning,null,
    ()=>api('/api/video-learning/options'+(defaultVideoLibrary()?'?initial=true':''))),
  learningShares: deferredView('learning-shares',()=>import('./app/learning-shares.js'),m=>m.renderLearningShares,'learningApprovals',
    approvals=>api('/api/learning/options'+(approvals?'':'?initial=true'))),
};
const management=['announcements','guestLetterManage','guestLetterManagers','prRankings','declarationStatistics',
  'hrEmployees','monthClose','circleTransfers','hrGroups','hrScores','logs'];
for(const tab of management)views[tab].allowed=()=>eligible(tab);
configureViews(views);

// This is an allowlist of scripts only. Initial reads run exclusively from render().
const warmable=new Set(['activities','hrMonthlyReport','videoLearning','learningShares',...management]);
function eligible(tab){
  return state.me && !state.me.rotation_temporary && !state.me.must_change_password &&
    state.options && menuItems().some(([id])=>id===tab) &&
    (tab!=='hrMonthlyReport'||canMakeHrReport());
}

function canWarmFor(user,tab){
  const network=navigator.connection;
  return !document.hidden && !network?.saveData && !['slow-2g','2g'].includes(network?.effectiveType) &&
    state.me===user && tab!==state.tab && warmable.has(tab) && eligible(tab);
}

// These three views used to be included in the month-close download. Keep
// them ready for the next navigation, but only after a successful status read.
function warmRelatedHr(current){
  const user=state.me;
  const warm=()=>{
    if(!current())return;
    const tab=['hrGroups','circleTransfers','logs'].find(tab=>canWarmFor(user,tab));
    if(tab)void views[tab].load().catch(()=>{});
  };
  pageTimeout(()=>{
    if(window.requestIdleCallback)window.requestIdleCallback(warm);
    else warm();
  },350);
}

function installWarmup(landing){
  const user=state.me;
  const queue=[];
  let idleTimer,intentTimer,idleHandle,target,stopped=false,drawerObserver;
  const canWarm=tab=>canWarmFor(user,tab);
  function stopIdle(){
    stopped=true;
    clearTimeout(idleTimer);
    if(idleHandle!=null)window.cancelIdleCallback?.(idleHandle);
  }
  function cancelIntent(){
    clearTimeout(intentTimer);
    target=null;
  }
  function stopDrawer(){drawerObserver?.disconnect();drawerObserver=null;}
  function cancel(){stopIdle();cancelIntent();stopDrawer();}
  // Never read rules or month status speculatively. One visible drawer
  // shortcut may use the same script-only loader as an individual hover.
  function shortcutIntent(button,anchor=button){
    const tab=button?.dataset.tab;
    if(!tab||button.disabled||!canWarm(tab))return;
    cancelIntent();
    target=anchor;
    intentTimer=setTimeout(()=>{
      if(button.isConnected&&button.getClientRects().length&&canWarm(tab)&&!button.closest('[hidden]')){
        stopIdle();
        stopDrawer();
        if(tab==='activities'){
          const slot=queue.indexOf(tab);
          if(slot<0)return;
          queue.splice(slot,1);
        }
        void views[tab].load().catch(()=>{});
      }
    },140);
  }
  function watchDrawer(event){
    if(event.target.closest?.('[data-close-more]')){stopDrawer();cancelIntent();return;}
    if(!event.target.closest?.('[data-open-more]')||!window.IntersectionObserver)return;
    const drawer=document.querySelector('.mobile-more-drawer:not([hidden])');
    if(!drawer)return;
    stopDrawer();
    // One visible shortcut per drawer. Keep settlement intent ahead of the
    // activity fallback, which may only consume an unspent idle slot.
    const visible=new Set(),buttons=[];
    const observer=drawerObserver=new IntersectionObserver(entries=>{
      if(observer!==drawerObserver||!drawer.isConnected||drawer.hidden)return;
      for(const e of entries){
        if(e.intersectionRatio>=0.5)visible.add(e.target);
        else visible.delete(e.target);
      }
      const button=buttons.find(b=>visible.has(b)&&canWarm(b.dataset.tab));
      if(button&&button!==target)shortcutIntent(button);
      else if(!button&&buttons.includes(target))cancelIntent();
    },{threshold:0.5});
    for(const tab of ['hrScores','monthClose','activities']){
      if(tab==='activities'&&!queue.includes(tab))continue;
      const button=drawer.querySelector('[data-tab="'+tab+'"]');
      if(button&&canWarm(tab)){buttons.push(button);observer.observe(button);}
    }
  }
  document.addEventListener('click',watchDrawer);
  function intent(event){
    if(event.type==='pointerover'&&event.target.matches?.('.nav-group-label')){
      const group=event.target.parentElement;
      shortcutIntent(group.querySelector('[data-tab="monthClose"],[data-tab="hrScores"]'),event.target);
      return;
    }
    const button=event.target.closest?.('[data-tab],[data-workbench-tab],[data-action-tab]');
    if(!button||button.disabled||button===target&&event.type==='pointerover')return;
    const tab=button.dataset.tab||button.dataset.workbenchTab||button.dataset.actionTab;
    if(!canWarm(tab))return;
    stopDrawer();
    cancelIntent();
    target=button;
    const preload=()=>{
      if(!button.isConnected||!canWarm(tab))return;
      stopIdle();
      void views[tab].load().catch(()=>{});
    };
    if(event.type==='pointerdown')preload();
    else intentTimer=setTimeout(preload,event.type==='pointerover'?90:0);
  }
  function leave(event){
    if(target && target.contains(event.target) && !target.contains(event.relatedTarget))cancelIntent();
  }
  for(const type of ['pointerover','focusin','pointerdown'])document.addEventListener(type,intent,true);
  for(const type of ['pointerout','focusout','pointercancel'])document.addEventListener(type,leave,true);
  for(const type of ['pointerdown','keydown','wheel','touchstart'])document.addEventListener(type,stopIdle,{capture:true,once:true,passive:true});
  document.addEventListener('visibilitychange',cancel);
  window.addEventListener('pagehide',cancel);
  if(!['actionCenter','home'].includes(landing)||state.tab!==landing)return;
  registerPageCleanup(cancel);
  const priority=['GSM','AM','OM','SYSTEM_ADMIN','ADMIN'].includes(user.role_code)
    ? ['hrMonthlyReport','activities','videoLearning','learningShares']
    : ['activities','learningShares','videoLearning'];
  queue.push(...priority.filter(canWarm).slice(0,2));
  async function next(){
    const tab=queue.shift();
    if(stopped||state.tab!==landing||!canWarm(tab))return;
    try{await views[tab].load();}catch{return;}
    if(!stopped&&queue.length)schedule(400);
  }
  function schedule(delay){
    idleTimer=setTimeout(()=>{
      if(window.requestIdleCallback)idleHandle=window.requestIdleCallback(next);
      else void next();
    },delay);
  }
  // Scrolling cancels the original idle queue. Only spend an unused slot on a
  // visible mobile shortcut with pending notices, after the scroll has settled.
  function onScroll(event){
    if(!stopped||event.target!==document&&!event.target.matches?.('.app-shell')||state.tab!==landing||target||!queue.length||!user.announcement_counts?.pending)return;
    const button=document.querySelector('.tabs-mobile > [data-tab="announcements"]');
    if(!button?.getClientRects().length||!canWarm('announcements'))return;
    stopIdle();
    idleTimer=setTimeout(()=>{
      if(target||!button.isConnected||!button.getClientRects().length||state.tab!==landing||
          !user.announcement_counts?.pending||!canWarm('announcements'))return;
      document.removeEventListener('scroll',onScroll,true);
      void views.announcements.load().catch(()=>{});
    },450);
  }
  if(user.announcement_counts?.pending){
    document.addEventListener('scroll',onScroll,{capture:true,passive:true});
    registerPageCleanup(()=>document.removeEventListener('scroll',onScroll,true));
  }
  if(queue.length)schedule(1500);
}

async function initializeApp(){
  try{
    const session=await takeSession();
    state.me=session.me;
    if(state.me.rotation_temporary){
      document.getElementById('tabs').hidden=true;
      document.body.classList.add('rotation-personal-only');
      document.getElementById('userBadge').textContent=`${state.me.name} · ${state.me.attraction_name}`;
      applyCircleTheme();installPageBindHint();installScreenWatermark();
      app.innerHTML='<section class="panel"><h2>轮岗待办</h2><p class="field-hint">仅显示本人当日安排，请按实际到位情况确认。</p></section><div id="rotationPersonalTasks"></div><section class="empty" id="rotationPersonalEmpty" role="status">正在同步当日轮岗安排…</section>';
      mountRotationTasks(document.getElementById('rotationPersonalTasks'),beginViewRequest());
      return;
    }
    if(state.me.must_change_password){renderPasswordChangeRequired();return;}
    state.options=session.options;
    if(state.me.role_code==='ADMIN'){
      state.tab=menuItems().find(([id])=>id!=='rotationTest')[0];
      let checking=false;
      const refreshAccess=async()=>{
        if(checking||document.hidden)return;
        checking=true;
        try{
          const current=await api('/api/me');
          if(current.id!==state.me.id||current.admin_revision!==state.me.admin_revision||
             JSON.stringify(current.admin_circles)!==JSON.stringify(state.me.admin_circles))location.reload();
        }catch(error){if(error.status===403)location.reload();}
        finally{checking=false;}
      };
      setInterval(refreshAccess,5000);
      document.addEventListener('visibilitychange',refreshAccess);
    }
    if(!state.me.admin_features||state.me.admin_features.some(x=>['export','rank_export','declare_export','report'].includes(x)))startExportTasks(state.me, draft => {
      if (!menuItems().some(([id]) => id === 'hrMonthlyReport')) return false;
      state.hrReportRecovery = draft;
      gotoTab('hrMonthlyReport');
      return true;
    });
    const params=statisticsDetailContext(),view=params.get('view'),items=menuItems();
    if(items.some(([id])=>id===view)||view==='changelog')state.tab=view;
    if(params.has('employee_ids')&&items.some(([id])=>id==='statistics'))state.tab='statisticsDetail';
    enableMenuHistory();
    if(history.state?.statisticsExit||history.state?.statisticsList)bindStatisticsHistory();
    applyCircleTheme();
    installScreenWatermark();
    installPageBindHint();
    renderUserBadge();
    renderTabs();
    if(state.tab!=='actionCenter')void refreshActionBadge();
    const landing=state.tab;
    await render();
    installWarmup(landing);
    void showReleaseAnnouncement().catch(error=>toast(error.message||'更新公告加载失败',true));
  }catch(error){
    if(error.status===401)return;
    app.innerHTML=`<section class="panel"><h2>暂时无法连接系统</h2><p role="alert">${esc(error.message||'请检查网络后重试。')}</p><button type="button" class="primary" id="retryInitialize">重新连接</button></section>`;
    document.getElementById('retryInitialize').onclick=()=>{app.innerHTML='<section class="empty" role="status">正在重新连接…</section>';void initializeApp();};
  }
}

void initializeApp();
