// List and navigation. Other screens share this visit's sequence and cleanup.
import { api } from './api.js';
import { beginViewRequest, deferredModule, registerPageCleanup } from './context.js';
import { esc, portalPath, today } from './format.js';
import { navIcon, refreshActionBadge } from './navigation.js';
import { app, state } from './state.js';
import { toast } from './toast.js';
import { announcementWorkspaces, setAnnouncementBadge } from './announcement-state.js';
import { announcementLevel, announcementStatus, announcementDate, announcementEmpty, announcementError, announcementShell, announcementSkeleton, announcementToolbar } from './announcement-ui.js';

const loadDetail=deferredModule('announcement-detail',()=>import('./announcement-detail.js'));
const loadEditor=deferredModule('announcement-editor',()=>import('./announcement-editor.js'));
const loadActionUI=deferredModule('announcement-actions-ui',()=>import('./announcement-actions-ui.js'));
const loadManagement=deferredModule('announcement-management',()=>import('./announcement-management.js'));

function announcementProgress(a){
  const receipt=a.receipt;
  if(a.status==='withdrawn')return '已撤回';
  if(a.version>a.current_version)return '待生效';
  if(a.version!==a.current_version)return '历史版本';
  if(receipt?.status==='completed')return '已完成';
  if(receipt&&receipt.status!=='pending')return announcementStatus[receipt.status]||'暂不可操作';
  if(!a.effective)return a.effective_on>today()?'未生效':'已失效';
  if(!receipt)return '有效';
  if(!receipt.seen_at)return '待阅读';
  if(a.training_required)return receipt.training_verified_at?'待签字':'待培训';
  return a.confirmation_level===3?'待签字':a.confirmation_level===2?'待确认':'待阅读';
}
async function renderAnnouncements(){
  const request=beginViewRequest('announcements');
  request.write(`<div class="announcement-center"><section class="panel ann-center-panel"><header class="ann-center-header"><div class="ann-center-identity"><h2>公告中心</h2><p>正在读取你的公告栏目</p></div></header><div class="announcement-content">${announcementSkeleton()}</div></section></div>`);
  let ui=announcementWorkspaces.get(state.me.id);
  const defaultPage=()=>!ui||(ui.view==='pending'&&!ui.q&&!ui.category&&ui.page===1);
  let response;
  try{response=await api('/api/announcements/options'+(defaultPage()?'?initial=true':''));}catch(error){if(request.isCurrent()&&error.name!=='AbortError'){request.write(`<div class="announcement-center"><section class="panel ann-center-panel">${announcementError(error.message)}</section></div>`);app.querySelector('[data-ann-retry]').onclick=renderAnnouncements;}return;}
  if(!request.isCurrent())return;
  const {initial_page:firstPage,...options}=response;
  state.me.announcement_publisher=options.can_publish;
  setAnnouncementBadge(options.counts);
  if(!ui){ui={view:'pending',category:'',q:'',page:1,draft:null};announcementWorkspaces.set(state.me.id,ui);}
  const views=[['pending','待查收'],['history','已查收'],['favorites','收藏'],['messages','消息']];
  if(options.can_follow||options.can_publish||options.can_admin)views.push(['manage',state.me.role_codes?.some(r=>['SUPERVISOR','TA_SUPERVISOR'].includes(r))&&!state.me.role_codes?.some(r=>['GSM','TA_GSM','AM'].includes(r))?'小组':'管理']);
  if(options.can_train)views.push(['training','培训跟进']);
  if(options.can_handover||options.can_admin)views.push(['handover','交接']);
  if(options.can_admin)views.push(['admin','授权']);
  if(!views.some(([key])=>key===ui.view))ui.view='pending';
  request.write(announcementShell(options,ui,views));
  const host=document.getElementById('announcementContent');
  const visit={seq:0,cleanupSignature:()=>{}};
  registerPageCleanup(()=>visit.cleanupSignature());
  const active=()=>request.isCurrent();
  const fail=e=>{if(active()&&e.name!=='AbortError')toast(e.message,true);};
  const center=host.closest('.announcement-center'),workspace=center.querySelector('.ann-workspaces');
  const announce=message=>{center.querySelector('[data-ann-live]').textContent=message;};
  function updateCenterStatus(){const status=center.querySelector('[data-ann-center-status]');status.innerHTML=options.counts.pending?`<strong data-ann-pending>${esc(options.counts.pending)}</strong> 条公告待查收`:'当前无待查收';}
  async function counts(){try{const value=await api('/api/announcements/summary');if(!active())return;options.counts=value;setAnnouncementBadge(value);updateCenterStatus();void refreshActionBadge();}catch(e){fail(e);}}
  function selectView(){center.dataset.annCurrentView=ui.view;center.querySelectorAll('[data-ann-side]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.annSide===ui.view)));center.querySelectorAll('[data-ann-view]').forEach(b=>{const selected=b.dataset.annView===ui.view;b.classList.toggle('primary',selected);b.classList.toggle('secondary',!selected);b.setAttribute('aria-pressed',String(selected));if(b.getAttribute('role')==='tab'){b.setAttribute('aria-selected',String(selected));b.tabIndex=selected?0:-1;}});const extra=views.find(([key])=>key===ui.view&&!['pending','history','favorites','messages'].includes(key));workspace?.classList.toggle('is-selected',!!extra);const context=center.querySelector('[data-ann-current-workspace]');context.hidden=!extra;context.textContent=extra?'工作区 / '+extra[1]:'';if(extra)center.querySelector('[data-ann-view=pending]').tabIndex=0;host.setAttribute('role',extra?'region':'tabpanel');host.setAttribute('aria-labelledby',extra?'ann-current-workspace':'ann-tab-'+ui.view);}
  const closeMenus=event=>{if(!center.isConnected)return;center.querySelectorAll('.ann-workspaces[open],.ann-category-picker[open]').forEach(menu=>{if(!menu.contains(event.target))menu.open=false;});};
  const escapeMenus=event=>{if(event.key!=='Escape')return;const menu=center.querySelector('.ann-workspaces[open],.ann-category-picker[open]');if(menu){menu.open=false;menu.querySelector('summary').focus();event.preventDefault();}};
  document.addEventListener('pointerdown',closeMenus);center.addEventListener('keydown',escapeMenus);registerPageCleanup(()=>{document.removeEventListener('pointerdown',closeMenus);center.removeEventListener('keydown',escapeMenus);});
  function beginScreen(message){visit.cleanupSignature();selectView();host.innerHTML=announcementSkeleton(message);announce(message);}
  function screenError(error,retry){if(error.name==='AbortError')return;host.innerHTML=announcementError(error.message,{back:true});host.querySelector('[data-ann-retry]').onclick=retry;host.querySelector('[data-ann-back]').onclick=feed;announce('加载失败，可重新加载');}
  function versionState(a){return a.status==='withdrawn'?'已撤回':a.version>a.current_version?'待生效':a.version!==a.current_version?'历史版本':a.receipt?.status==='exited'?'退出范围':a.receipt?.status==='suspended'?'暂缓':a.effective?'有效':a.effective_on>today()?'未生效':'已失效';}
  function badges(a){return `<span class="badge">${esc(a.category)}</span><span>${esc(a.scope_label)}</span><span>V${a.version}</span><span>${a.training_required?'培训码＋签字':announcementLevel[a.confirmation_level]}</span>${a.version>1&&a.receipt?.status==='pending'?'<mark>有更新</mark>':''}`;}
  function card(a){
    const cover=a.attachments.find(x=>x.kind==='cover'),progress=announcementProgress(a);
    const counts=a.management_counts,manage=ui.view==='manage';
    const updated=a.version>1&&(manage||a.receipt?.status==='pending');
    const canEdit=manage&&!a.scheduled&&a.can_edit&&a.status==='published'&&a.version===a.current_version&&a.publisher_id===Number(state.me.id);
    const tone=a.receipt?.status==='completed'?'complete':a.receipt?.status==='pending'&&a.effective?'pending':'neutral';
    return `<article class="announcement-card${manage?' ann-manage-row':''}${updated?' has-update':''}" data-ann-card="${a.id}" data-ann-card-version="${a.version}">${cover?`<img class="announcement-cover" src="${esc(portalPath(cover.url+'?preview=true'))}" alt="${esc(cover.caption||a.title)}" loading="lazy">`:''}<div class="announcement-card-main">${!manage&&a.published_at?`<div class="ann-date-tile" aria-hidden="true"><strong>${esc(announcementDate(a.published_at).slice(8,10))}</strong><small>${esc(announcementDate(a.published_at).slice(5,7))}月</small></div>`:''}<div class="ann-card-top"><span class="ann-card-category">${esc(a.category)}</span><span class="ann-receipt-state" data-tone="${tone}">${esc(progress)}</span>${manage&&updated?'<span class="ann-card-revision">已更新</span>':''}</div><h3>${esc(a.title)}</h3>${manage&&a.scheduled?`<p>V${a.scheduled.number} 将于 ${esc(a.scheduled.effective_on)} 生效</p>`:''}${a.summary?`<p>${esc(a.summary)}</p>`:''}<div class="ann-card-scope"><span>${esc(a.scope_label)}</span><span>V${a.version}${!manage&&updated?' · 有更新':''}</span><span>${a.training_required?'培训码＋签字':announcementLevel[a.confirmation_level]}</span></div>${manage&&counts?`<div class="ann-management-progress"><strong>${counts.completed} / ${counts.required}</strong><small>已签 / 应签 · 待签 ${Math.max(0,counts.required-counts.completed)}</small></div>`:''}<div class="announcement-card-footer"><div class="ann-card-time"><time datetime="${esc(a.published_at||'')}">${esc(announcementDate(a.published_at).slice(0,10))}</time>${(a.publisher_name||a.author)?`<span>${esc(a.publisher_name||a.author)}</span>`:''}${a.due_on&&a.receipt?.status==='pending'?`<span class="ann-card-due">截止 ${esc(a.due_on)}</span>`:''}</div><div class="actions"><button type="button" class="${ui.view==='pending'?'primary':'secondary'}" data-ann-open="${a.id}" data-ann-version="${a.version}" aria-label="${esc((ui.view==='pending'?(updated?'查看更新':announcementLevel[a.confirmation_level]):'查看')+'：'+a.title)}">${ui.view==='pending'?(updated?'查看更新':announcementLevel[a.confirmation_level]):'查看'}${navIcon('chevron')}</button>${ui.view==='training'?`<button type="button" class="primary" data-ann-training="${a.id}">培训跟进</button>`:''}${ui.view==='manage'?`<button type="button" class="secondary" data-ann-records="${a.id}">签收</button>`:''}${canEdit?`<button type="button" class="secondary" data-ann-card-edit="${a.id}" aria-label="${esc('编辑：'+a.title)}">${navIcon('pencil')}编辑</button>`:''}</div></div></div></article>`;
  }
  function bindFeedActions(){
    host.querySelectorAll('[data-ann-clear]').forEach(button=>button.onclick=()=>{ui.q='';ui.category='';ui.page=1;ui.filtersOpen=false;feed({focusSearch:true});});
    host.querySelector('[data-ann-empty-publish]')?.addEventListener('click',()=>publish());
    host.querySelector('[data-ann-empty-history]')?.addEventListener('click',()=>{ui.view='history';ui.page=1;ui.q='';ui.category='';feed();});
  }
  async function feed({focusSearch=false,focusFilter=false,initialPage=null}={}){
    const token=++visit.seq;visit.cleanupSignature();selectView();announce('正在加载'+views.find(([key])=>key===ui.view)?.[1]);
    host.innerHTML=announcementSkeleton();
    try{
      if(ui.view==='messages'){await manage('messages',token);return;}
      if(ui.view==='admin'){await manage('adminPanel',token);return;}
      if(ui.view==='handover'){await manage('handoverCenter',token);return;}
      host.innerHTML=announcementToolbar(options,ui);
      const results=host.querySelector('.ann-feed-results'),search=host.querySelector('form'),picker=host.querySelector('.ann-category-picker');
      picker.addEventListener('toggle',()=>{if(picker.isConnected)ui.filtersOpen=picker.open;});
      search.onsubmit=event=>{event.preventDefault();ui.q=search.elements.q.value;ui.page=1;feed({focusSearch:true});};
      host.querySelectorAll('[data-ann-category]').forEach(button=>button.onclick=()=>{ui.category=button.dataset.annCategory;ui.page=1;ui.filtersOpen=false;feed({focusFilter:true});});
      bindFeedActions();
      if(focusSearch)search.elements.q.focus({preventScroll:true});
      if(focusFilter)picker.querySelector('summary').focus({preventScroll:true});
      const query=new URLSearchParams({view:ui.view,q:ui.q,category:ui.category,page:String(ui.page)});
      const data=initialPage??await api('/api/announcements?'+query);if(!active()||token!==visit.seq)return;
      let month='';
      const list=data.items.map(a=>{let heading='';if(ui.view==='history'&&month!==String(a.published_at).slice(0,7)){month=String(a.published_at).slice(0,7);heading=`<h3 class="announcement-month">${esc(month)}</h3>`;}return heading+card(a);}).join('');
      results.removeAttribute('aria-busy');
      results.innerHTML=`<div class="announcement-list">${list||announcementEmpty(ui.view,{q:ui.q,category:ui.category,canPublish:options.can_publish})}</div>${data.pages>1?`<nav class="ann-pagination" aria-label="公告分页"><button type="button" class="secondary" data-ann-page="${data.page-1}" ${data.page===1?'disabled':''}>上一页</button><span>${data.page} / ${data.pages} · ${data.total}条</span><button type="button" class="secondary" data-ann-page="${data.page+1}" ${data.page>=data.pages?'disabled':''}>下一页</button></nav>`:''}`;
      host.querySelector('[data-ann-total]').textContent=`${data.total} 条${ui.q||ui.category?'结果':''}`;announce(`已显示${data.items.length}条公告，共${data.total}条`);
      bindFeedActions();
      host.querySelectorAll('[data-ann-page]').forEach(button=>button.onclick=()=>{ui.page=Number(button.dataset.annPage);feed();});
      host.querySelectorAll('[data-ann-open]').forEach(button=>button.onclick=()=>open(Number(button.dataset.annOpen),Number(button.dataset.annVersion)));
      host.querySelectorAll('[data-ann-training]').forEach(button=>button.onclick=()=>trainingPanel(Number(button.dataset.annTraining)));
      host.querySelectorAll('[data-ann-records]').forEach(button=>button.onclick=()=>records(Number(button.dataset.annRecords)));
      host.querySelectorAll('[data-ann-card-edit]').forEach(button=>button.onclick=()=>manage('edit',Number(button.dataset.annCardEdit)));
      host.querySelectorAll('[data-ann-card]').forEach(article=>article.onclick=event=>{if(!event.target.closest('button,a,input,summary'))open(Number(article.dataset.annCard),Number(article.dataset.annCardVersion));});
    }catch(error){if(active()&&token===visit.seq&&error.name!=='AbortError'){const results=host.querySelector('.ann-feed-results')||host;results.removeAttribute('aria-busy');results.innerHTML=announcementError(error.message);results.querySelector('[data-ann-retry]').onclick=feed;const total=host.querySelector('[data-ann-total]');if(total)total.textContent='读取失败';announce('加载失败，可重新加载');}}
  }
  async function open(id,version){
    const token=++visit.seq;
    beginScreen('正在打开公告…');
    try{
      const [a,detail,actionUI]=await Promise.all([api('/api/announcements/'+id+(version?'?version='+version:'')),loadDetail(),loadActionUI()]);
      if(!active()||token!==visit.seq)return;
      await detail.renderDetail({actionUI,visit,token,a,id,host,options,ui,active,fail,announce,counts,
        badges,announcementProgress,feed,open,records,trainingPanel});
    }catch(e){if(active()&&token===visit.seq)screenError(e,()=>open(id,version));}
  }

  async function publish(existing=null,resume=false){
    const token=++visit.seq;
    beginScreen(existing||resume&&ui.draft?.id?'正在读取公告编辑内容…':'正在准备发布…');
    try{
      const [trainingOptions,editor,actionUI]=await Promise.all([api('/api/announcements/training-options'),loadEditor(),loadActionUI()]);
      if(!active()||token!==visit.seq)return;
      await editor.renderEditor({actionUI,visit,token,existing,resume,trainingOptions,host,options,ui,
        active,fail,center,feed,counts,records});
    }catch(e){if(active()&&token===visit.seq)screenError(e,()=>publish(existing,resume));}
  }

  // Keep grant selection and action counters local to this visit. A late import
  // cannot open a screen over a different list or another menu destination.
  let management;
  async function manage(action,...args){
    // Feed tabs already have a request token. Button actions must supersede
    // the previous screen immediately, even on a slow first download.
    if(!management&&['records','trainingPanel','edit'].includes(action)){
      ++visit.seq;
      beginScreen('正在加载公告管理…');
    }
    const owner=visit.seq;
    try{
      if(!management){
        const module=await loadManagement();
        if(!active()||owner!==visit.seq)return;
        management??=module.createManagement({visit,request,options,ui,host,active,fail,announce,
          counts,feed,open,beginScreen,screenError,publish});
      }
      if(active()&&owner===visit.seq)return await management[action](...args);
    }catch(e){if(active()&&owner===visit.seq)screenError(e,()=>manage(action,...args));}
  }
  function records(...args){return manage('records',...args);}
  function trainingPanel(...args){return manage('trainingPanel',...args);}
  center.querySelectorAll('[data-ann-side]').forEach(button=>button.onclick=()=>center.querySelector(`[data-ann-view="${button.dataset.annSide}"]`)?.click());
  center.querySelectorAll('[data-ann-view]').forEach(button=>button.onclick=()=>{ui.view=button.dataset.annView;ui.page=1;ui.q='';ui.category='';ui.filtersOpen=false;if(workspace?.open){workspace.open=false;workspace.querySelector('summary').focus({preventScroll:true});}feed();});
  center.querySelector('.ann-personal-tabs').addEventListener('keydown',event=>{if(!['ArrowRight','ArrowLeft','Home','End'].includes(event.key))return;const buttons=[...center.querySelectorAll('.ann-personal-tabs button')],index=buttons.indexOf(event.target);if(index<0)return;event.preventDefault();const next=event.key==='Home'?0:event.key==='End'?buttons.length-1:(index+(event.key==='ArrowRight'?1:buttons.length-1))%buttons.length;buttons[next].click();buttons[next].focus({preventScroll:true});});
  document.querySelector('[data-ann-new]')?.addEventListener('click',()=>publish());
  document.querySelector('[data-ann-resume]')?.addEventListener('click',()=>publish(null,true));
  await feed({initialPage:defaultPage()?firstPage:null});
}

export { announcementProgress, renderAnnouncements };
