// Native ES module composition. Business pages share explicit modules and never depend on this entry.
import { renderAbsence, renderLoa, renderSickLeaveImport } from './app/absence.js';
import { renderAccountReset, renderCircleHrAccounts, renderPasswordChangeRequired, renderPasswordPage } from './app/accounts.js';
import { showReleaseAnnouncement } from './app/announcement.js';
import { renderAnnouncements } from './app/announcements.js';
import { api } from './app/api.js';
import { logout } from './app/auth.js';
import { configureViews, render, beginViewRequest } from './app/context.js';
import { renderDeclarationStatistics } from './app/declarations.js';
import { renderEntries } from './app/entries.js';
import { startExportTasks } from './app/export-tasks.js';
import { esc } from './app/format.js';
import { renderGuestLetters } from './app/guest-letters.js';
import { renderGuestLetterManage, renderGuestLetterManagers } from './app/guest-letter-manager.js';
import { renderHome } from './app/home.js';
import { renderActivityPoints, renderActivityPointsGrant } from './app/activity-points.js';
import { renderActivities } from './app/activities.js';
import { renderCircleTransfers, renderHrGroups, renderHrScores, renderLogs, renderMonthClose } from './app/hr.js';
import { renderHrEmployees } from './app/hr-employees.js';
import { renderMembers } from './app/members.js';
import { renderHrMonthlyReport } from './app/monthly-report.js';
import { enableMenuHistory, gotoTab, menuItems, refreshActionBadge, renderTabs, renderUserBadge } from './app/navigation.js';
import { renderActionCenter, renderChangelog, renderOperations } from './app/operations.js';
import { renderPrRankings } from './app/rankings.js';
import { renderRegister } from './app/registration.js';
import { renderFrontlineReview, renderSupervisorReview, renderUpgradeReview } from './app/reviews.js';
import { renderRotationTest, mountRotationTasks } from './app/rotation.js';
import { applyCircleTheme, installPageBindHint, installScreenWatermark, installSecurityEvents } from './app/security.js';
import { app, state } from './app/state.js';
import { installFormProtection } from './app/submission.js';
import { bindStatisticsHistory, renderStatistics, renderStatisticsDetail, statisticsDetailContext } from './app/statistics.js';
import { toast } from './app/toast.js';
import { renderVideoLearning } from './app/video-learning.js';
import { renderLearningShares } from './app/learning-shares.js';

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

configureViews({
  home: renderHome,
  guestLetters: renderGuestLetters,
  guestLetterManage: renderGuestLetterManage,
  guestLetterManagers: renderGuestLetterManagers,
  activityPoints: renderActivityPoints,
  activityPointsGrant: renderActivityPointsGrant,
  activities: renderActivities,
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
  declarationStatistics: renderDeclarationStatistics,
  prRankings: renderPrRankings,
  password: renderPasswordPage,
  accountReset: renderAccountReset,
  circleHrAccounts: renderCircleHrAccounts,
  hrEmployees: renderHrEmployees,
  monthClose: renderMonthClose,
  circleTransfers: renderCircleTransfers,
  hrGroups: renderHrGroups,
  hrScores: renderHrScores,
  logs: renderLogs,
  changelog: renderChangelog,
  sickLeaveImport: renderSickLeaveImport,
  loa: renderLoa,
  hrMonthlyReport: renderHrMonthlyReport,
  rotationTest: renderRotationTest,
  announcements: renderAnnouncements,
  videoLearning: renderVideoLearning,
  learningShares: renderLearningShares,
});

installSecurityEvents();
installFormProtection();
document.getElementById('logoutBtn').onclick=logout;

async function initializeApp(){
  try{
    state.me=await api('/api/me');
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
    state.options=await api('/api/options');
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
    await render();
    void showReleaseAnnouncement().catch(error=>toast(error.message||'更新公告加载失败',true));
  }catch(error){
    if(error.status===401)return;
    app.innerHTML=`<section class="panel"><h2>暂时无法连接系统</h2><p role="alert">${esc(error.message||'请检查网络后重试。')}</p><button type="button" class="primary" id="retryInitialize">重新连接</button></section>`;
    document.getElementById('retryInitialize').onclick=()=>{app.innerHTML='<section class="empty" role="status">正在重新连接…</section>';void initializeApp();};
  }
}

void initializeApp();
