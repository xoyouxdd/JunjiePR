import { api, json } from './api.js';
import { esc } from './format.js';
import { beginViewRequest } from './context.js';
import { app, has, state } from './state.js';
import { gotoTab } from './navigation.js';
import { personalEntry, pushPersonal, updatePersonal } from './personal-history.js';
import { confirmModal } from './dialogs.js';
import { bindEmployeeSearches, employeePicker, requireEmployeeSelection } from './employee-picker.js';
import { clearSubmissionKey, newSubmissionKey, withSubmitLock } from './submission.js';
import { toast } from './toast.js';

function pointsSource(item){
  if(item.origin==='quarterly_efficiency'){
    const action=item.loa_adjustment?'LOA调整':item.overwritten?'覆盖调整':'季度效率入账';
    const source=[item.quarter,item.source,action].filter(Boolean).join(' · ');
    return source+(item.shortfall?` · 应扣 ${-item.points_due} 点，实扣 ${-item.delta} 点，扣至可用余额 0 点`:'');
  }
  const labels={activity:'活动消费或退款',historical_backfill:'历史补计',legacy_import:'历史补录'};
  return (labels[item.origin]||'认可同步')+(item.origin==='legacy_import'&&item.cutoff?` · 截至${item.cutoff}`:'')+
    (item.delta<0&&item.origin!=='activity'?' · 撤销或调整':'');
}

function redemptionNote(redemption){
  if(!redemption)return '';
  const states={pending:'等待开奖',ready:'奖品待领取',issued:'奖品待签收',disputed:'签收异常待处理'};
  const title=redemption.title||`${redemption.count} 笔活动待完成`;
  const status=states[redemption.state];
  const single=redemption.count===1&&Number.isSafeInteger(redemption.event_id);
  const action=single?({ready:'查看领取',issued:'查看签收'}[redemption.state]||'查看活动'):'查看待处理';
  return `<button type="button" class="points-redemption" data-points-destination="${single?redemption.event_id:'pending'}">
    <span class="points-redemption-icon" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg></span>
    <span class="points-redemption-copy"><strong>${esc(title)}</strong><small>已支出 ${esc(redemption.cost)} 点${status?' · '+status:''}</small></span>
    <span class="points-redemption-status">${action} ›</span>
  </button>`;
}

export async function renderActivityPoints(){
  const request=beginViewRequest();
  if(!request.write('<div class="section-gap"><div id="personalActivityPoints"></div></div>'))return;
  await mountActivityPoints(document.getElementById('personalActivityPoints'),request);
}

export function renderActivityPointsGrant(){
  const request=beginViewRequest();
  if(!state.me.admin_features?.includes('points')&&(state.me.role_code!=='SYSTEM_ADMIN'||state.me.base_role_code!=='SYSTEM_ADMIN'||!has('SYSTEM_ADMIN')))return;
  if(!request.write(`<section class="panel">
    <h2>积点补录</h2><p>为一名员工补入活动积点。点数将累加到员工的积点卡。</p>
    <form class="form-stack" id="activityPointsGrantForm">
      ${employeePicker('补录员工（必选）','pointsGrantEmployee','activity_points_manual','输入姓名或工号查找员工','/api/activity-points/manual/targets')}
      <label>补录点数<input name="points" type="number" min="1" max="1000000" step="1" inputmode="numeric" required></label>
      <label>备注<textarea name="note" maxlength="500" required rows="3"></textarea></label>
      <div class="form-sticky-actions"><button class="primary" type="submit">补录积点</button></div>
    </form>
    <div data-points-grant-result role="status"></div>
  </section>`))return;
  const form=app.querySelector('#activityPointsGrantForm');
  const result=app.querySelector('[data-points-grant-result]');
  bindEmployeeSearches(form);
  form.onsubmit=async event=>{
    event.preventDefault();
    if(!requireEmployeeSelection(form))return;
    const data=new FormData(form),note=String(data.get('note')).trim();
    if(!note){toast('请填写备注',true);form.elements.note.focus();return;}
    const employee=form.querySelector('[data-employee-search]').value;
    const points=Number(data.get('points'));
    await withSubmitLock(form,async()=>{
      if(!await confirmModal('确认补录积点',`<p>为 ${esc(employee)} 补入 <strong>${esc(points)} 点</strong>？</p>`,'确认补录'))return;
      form.dataset.submissionKey ||= newSubmissionKey();
      try{
        const out=await api('/api/activity-points/manual',json('POST',{
          employee_id:Number(data.get('employee_id')),points,note,idempotency_key:form.dataset.submissionKey,
        }));
        if(!request.isCurrent())return;
        form.reset();
        form.querySelector('[data-employee-clear]')?.click();
        clearSubmissionKey(form);
        result.textContent=`已为 ${employee} 补入 ${out.points} 点。`;
      }catch(error){
        if(request.isCurrent())toast(error.message,true);
      }
    });
  };
}

export async function mountActivityPoints(host,request){
  let sequence=0;
  const saved=personalEntry();
  async function load(page=1, restoreOpen){
    const current=++sequence;
    host.innerHTML='<section class="panel activity-points-card" aria-busy="true">正在查询活动积点…</section>';
    try{
      const data=await api(`/api/activity-points/me?page=${page}`);
      if(!request.isCurrent()||current!==sequence||!host.isConnected)return;
      if(!data.eligible){host.replaceChildren();return;}
      const pages=Math.max(1,Math.ceil(data.total/data.page_size));
      host.innerHTML=`<section class="panel activity-points-card" aria-label="我的积点卡">
        <div class="activity-points-hero">
          <div class="points-pass">
            <div class="activity-points-heading"><div><span class="points-pass-brand">PR · RECOGNITION</span><h2>我的积点卡</h2></div><span class="points-lifetime">永久有效</span></div>
            <div class="points-pass-main"><div><span class="points-amount-label">累计获得</span><div class="points-amount"><strong>${esc(data.earned)}</strong><span>点</span></div></div><span class="points-pass-mark" aria-hidden="true"><svg viewBox="0 0 64 64" fill="none"><path d="M32 5 56 19v26L32 59 8 45V19Z"/><path d="m32 16 15 9v16l-15 9-15-9V25Z"/><path d="m23 32 6 6 13-14"/></svg></span></div>
          </div>
        </div>
        ${redemptionNote(data.pending_redemption)}
        <div class="points-detail-bar">
        <details class="points-detail"><summary><span>积点明细<span class="points-detail-count">${esc(data.total)} 笔</span></span><span class="points-detail-chevron" aria-hidden="true"></span></summary>
        <div class="activity-points-list">${data.items.length?data.items.map(item=>`<article><span class="points-entry-icon ${item.delta<0?'is-negative':''}" aria-hidden="true">${item.delta<0?'−':item.delta>0?'+':'·'}</span><div><strong>${esc(item.category)} · ${esc(item.signer_name)}</strong><small>${esc(item.business_date)} · ${esc(pointsSource(item))}</small></div><b class="${item.delta<0?'points-negative':''}">${item.delta>0?'+':''}${esc(item.delta)} 点</b></article>`).join(''):'<p class="empty">还没有积点记录，收到有效的上级认可后会自动累计。</p>'}</div>
        ${pages>1?`<div class="activity-points-pages"><button type="button" class="secondary" data-points-prev ${page<=1?'disabled':''}>上一页</button><span>${page} / ${pages}</span><button type="button" class="secondary" data-points-next ${page>=pages?'disabled':''}>下一页</button></div>`:''}</details>
        <button type="button" class="points-center-link" data-points-destination="all">去活动中心 ›</button>
        </div></section>`;
      const details=host.querySelector('details');
      host.dataset.page=String(page);
      details.open=restoreOpen ?? page>1;
      if(state.tab==='home'){
        updatePersonal('home',{pointsPage:page,pointsOpen:details.open});
        details.ontoggle=()=>{
          if(request.isCurrent() && details.isConnected)updatePersonal('home',{pointsPage:page,pointsOpen:details.open});
        };
      }
      host.querySelector('[data-points-prev]')?.addEventListener('click',()=>load(page-1));
      host.querySelector('[data-points-next]')?.addEventListener('click',()=>load(page+1));
      host.querySelectorAll('[data-points-destination]').forEach(button=>button.onclick=()=>{
        const destination=button.dataset.pointsDestination;
        state.activityDestination={from:state.tab, filter:destination==='pending'?'pending':'all',
          eventId:Number(destination)||null};
        if(state.tab==='home')pushPersonal(Number(destination)?'activityDetail':'activities',state.activityDestination);
        gotoTab('activities');
      });
    }catch(error){
      if(!request.isCurrent()||current!==sequence||!host.isConnected)return;
      host.innerHTML=`<section class="panel activity-points-card"><h2>我的积点卡</h2><p class="error" role="alert">${esc(error.message)}</p><button type="button" class="secondary" data-points-retry>重新查询</button></section>`;
      host.querySelector('[data-points-retry]').onclick=()=>load(page,restoreOpen);
    }
  }
  if(state.tab==='home' && saved?.screen==='home')await load(saved.pointsPage || 1,saved.pointsOpen);
  else await load();
}
