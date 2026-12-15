import { queueExport } from './export-tasks.js';
import { api, apiFallbackMessage, json, readApiBody } from './api.js';
import { beginViewRequest, registerPageCleanup } from './context.js';
import { confirmModal } from './dialogs.js';
import { attachmentControl, bindImagePreviews, imagePreviewButton } from './files.js';
import { esc, portalPath, today } from './format.js';
import { navIcon, refreshActionBadge } from './navigation.js';
import { app, state } from './state.js';
import { newSubmissionKey, withSubmitLock } from './submission.js';
import { toast } from './toast.js';
import { announcementWorkspaces, setAnnouncementBadge } from './announcement-state.js';
import { renderAnnouncementPosterEditor } from './announcement-media.js';
import { announcementEmpty, announcementError, announcementShell, announcementSkeleton, announcementToolbar } from './announcement-ui.js';

/* Operational announcements. All authorization and signing transitions are server-side. */
const announcementLevel={1:'阅读',2:'确认',3:'签字'};
const announcementStatus={pending:'待查收',completed:'已查收',suspended:'暂缓',exited:'退出范围',superseded:'已替换',withdrawn:'已撤回',expired:'已过期'};
const announcementDate=value=>String(value||'—').replace('T',' ').slice(0,19);
const announcementChangeLabels={title:'标题',summary:'重点',body:'正文',category:'板块',scope:'签收范围',
  tiers:'接收层级',confirmation_level:'确认方式',training:'培训设置',effective_on:'生效日',
  due_on:'截止日',expires_on:'失效日',images:'配图',attachments:'附件'};
function announcementRevision(a,canConfirm=false,heading=`V${a.version} 更新`){
  if(a.version<=1)return '';
  const fields=(a.changed_fields||[]).map(key=>announcementChangeLabels[key]).filter(Boolean);
  const removed=[a.removed_body_lines&&`删除正文 ${a.removed_body_lines} 行`,
    a.removed_assets?.images&&`移除配图 ${a.removed_assets.images} 张`,
    a.removed_assets?.attachments&&`移除附件 ${a.removed_assets.attachments} 个`].filter(Boolean);
  return `<div class="announcement-update"><strong>${esc(heading)}</strong>${fields.length?`<p>已调整 ${fields.join('、')}</p>`:''}${a.change_summary?`<p>${esc(a.change_summary)}</p>`:''}${removed.length?`<p>${removed.join(' · ')}</p>`:''}${canConfirm?'<span>请确认当前版本</span>':''}</div>`;
}
function announcementAssetChange(asset){
  return asset.change?`<mark>${asset.change==='added'?'新增':'已修改'}</mark>`:'';
}
function announcementMarkedField(a,key,value){
  return a.changed_fields?.includes(key)?`<mark>${esc(value)}</mark>`:esc(value);
}
function announcementMarkedBody(a){
  return a.body_lines.map(({changed,text})=>changed?`<mark>${esc(text)}</mark>`:esc(text)).join('\n');
}
function disableAnnouncementControls(container){
  const controls=[...container.querySelectorAll('input,textarea,select,button')].map(el=>[el,el.disabled]);
  controls.forEach(([el])=>el.disabled=true);
  return ()=>controls.forEach(([el,disabled])=>el.disabled=disabled);
}
function bindAnnouncementExportDownloads(host,isCurrent){
  const panel=host.querySelector('.announcement-export-panel');
  if(!panel)return;
  const links=[...panel.querySelectorAll('.announcement-export-link')],controller=new AbortController();
  let busy=false;
  registerPageCleanup(()=>controller.abort());
  links.forEach(link=>link.onclick=async event=>{
    event.preventDefault();
    if(busy)return;
    busy=true;panel.setAttribute('aria-busy','true');
    links.forEach(item=>item.setAttribute('aria-disabled','true'));
    const title=link.querySelector('strong'),hint=link.querySelector('small'),oldTitle=title.textContent,oldHint=hint.textContent;
    title.textContent='正在生成报告…';hint.textContent='正在整理记录与签名，请稍候';
    try{
      const url=new URL(link.href,location.href);
      const path=url.pathname.replace(/^\/recognition(?=\/api\/)/,'');
      await queueExport(path+url.search);
      toast('报告已加入导出任务，可继续其他工作');
    }catch(error){if(error.name!=='AbortError'&&isCurrent())toast(error.message||'导出失败，请稍后重试',true);}
    finally{busy=false;panel.removeAttribute('aria-busy');links.forEach(item=>item.removeAttribute('aria-disabled'));title.textContent=oldTitle;hint.textContent=oldHint;}
  });
}
function announcementProgress(a){
  const receipt=a.receipt;
  if(a.status==='withdrawn')return '已撤回';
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
  let options;
  try{options=await api('/api/announcements/options');}catch(error){if(request.isCurrent()&&error.name!=='AbortError'){request.write(`<div class="announcement-center"><section class="panel ann-center-panel">${announcementError(error.message)}</section></div>`);app.querySelector('[data-ann-retry]').onclick=renderAnnouncements;}return;}
  if(!request.isCurrent())return;
  state.me.announcement_publisher=options.can_publish;
  setAnnouncementBadge(options.counts);
  let ui=announcementWorkspaces.get(state.me.id);
  if(!ui){ui={view:'pending',category:'',q:'',page:1,draft:null};announcementWorkspaces.set(state.me.id,ui);}
  const views=[['pending','待查收'],['history','已查收'],['favorites','收藏'],['messages','消息']];
  if(options.can_follow||options.can_publish||options.can_admin)views.push(['manage',state.me.role_codes?.some(r=>['SUPERVISOR','TA_SUPERVISOR'].includes(r))&&!state.me.role_codes?.some(r=>['GSM','TA_GSM','AM'].includes(r))?'小组':'管理']);
  if(options.can_train)views.push(['training','培训跟进']);
  if(options.can_handover||options.can_admin)views.push(['handover','交接']);
  if(options.can_admin)views.push(['admin','授权']);
  if(!views.some(([key])=>key===ui.view))ui.view='pending';
  request.write(announcementShell(options,ui,views));
  const host=document.getElementById('announcementContent');
  let seq=0,cleanupSignature=()=>{},grantSelection=null,responsibilityRequest=0;
  registerPageCleanup(()=>cleanupSignature());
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
  function beginScreen(message){cleanupSignature();selectView();host.innerHTML=announcementSkeleton(message);announce(message);}
  function screenError(error,retry){if(error.name==='AbortError')return;host.innerHTML=announcementError(error.message,{back:true});host.querySelector('[data-ann-retry]').onclick=retry;host.querySelector('[data-ann-back]').onclick=feed;announce('加载失败，可重新加载');}
  function versionState(a){return a.status==='withdrawn'?'已撤回':a.version!==a.current_version?'历史版本':a.receipt?.status==='exited'?'退出范围':a.receipt?.status==='suspended'?'暂缓':a.effective?'有效':a.effective_on>today()?'未生效':'已失效';}
  function badges(a){return `<span class="badge">${esc(a.category)}</span><span>${esc(a.scope_label)}</span><span>V${a.version}</span><span>${a.training_required?'培训码＋签字':announcementLevel[a.confirmation_level]}</span>${a.version>1&&a.receipt?.status==='pending'?'<mark>有更新</mark>':''}`;}
  function card(a){
    const cover=a.attachments.find(x=>x.kind==='cover'),progress=announcementProgress(a);
    const counts=a.management_counts,manage=ui.view==='manage';
    const updated=a.version>1&&(manage||a.receipt?.status==='pending');
    const canEdit=manage&&a.can_edit&&a.status==='published'&&a.version===a.current_version&&a.publisher_id===Number(state.me.id);
    const tone=a.receipt?.status==='completed'?'complete':a.receipt?.status==='pending'&&a.effective?'pending':'neutral';
    return `<article class="announcement-card${manage?' ann-manage-row':''}${updated?' has-update':''}" data-ann-card="${a.id}" data-ann-card-version="${a.version}">${cover?`<img class="announcement-cover" src="${esc(portalPath(cover.url+'?preview=true'))}" alt="${esc(cover.caption||a.title)}" loading="lazy">`:''}<div class="announcement-card-main">${!manage&&a.published_at?`<div class="ann-date-tile" aria-hidden="true"><strong>${esc(announcementDate(a.published_at).slice(8,10))}</strong><small>${esc(announcementDate(a.published_at).slice(5,7))}月</small></div>`:''}<div class="ann-card-top"><span class="ann-card-category">${esc(a.category)}</span><span class="ann-receipt-state" data-tone="${tone}">${esc(progress)}</span>${manage&&updated?'<span class="ann-card-revision">已更新</span>':''}</div><h3>${esc(a.title)}</h3>${a.summary?`<p>${esc(a.summary)}</p>`:''}<div class="ann-card-scope"><span>${esc(a.scope_label)}</span><span>V${a.version}${!manage&&updated?' · 有更新':''}</span><span>${a.training_required?'培训码＋签字':announcementLevel[a.confirmation_level]}</span></div>${manage&&counts?`<div class="ann-management-progress"><strong>${counts.completed} / ${counts.required}</strong><small>已签 / 应签 · 待签 ${Math.max(0,counts.required-counts.completed)}</small></div>`:''}<div class="announcement-card-footer"><div class="ann-card-time"><time datetime="${esc(a.published_at||'')}">${esc(announcementDate(a.published_at).slice(0,10))}</time>${(a.publisher_name||a.author)?`<span>${esc(a.publisher_name||a.author)}</span>`:''}${a.due_on&&a.receipt?.status==='pending'?`<span class="ann-card-due">截止 ${esc(a.due_on)}</span>`:''}</div><div class="actions"><button type="button" class="${ui.view==='pending'?'primary':'secondary'}" data-ann-open="${a.id}" data-ann-version="${a.version}" aria-label="${esc((ui.view==='pending'?(updated?'查看更新':announcementLevel[a.confirmation_level]):'查看')+'：'+a.title)}">${ui.view==='pending'?(updated?'查看更新':announcementLevel[a.confirmation_level]):'查看'}${navIcon('chevron')}</button>${ui.view==='training'?`<button type="button" class="primary" data-ann-training="${a.id}">培训跟进</button>`:''}${ui.view==='manage'?`<button type="button" class="secondary" data-ann-records="${a.id}">签收</button>`:''}${canEdit?`<button type="button" class="secondary" data-ann-card-edit="${a.id}" aria-label="${esc('编辑：'+a.title)}">${navIcon('pencil')}编辑</button>`:''}</div></div></div></article>`;
  }
  function bindFeedActions(){
    host.querySelectorAll('[data-ann-clear]').forEach(button=>button.onclick=()=>{ui.q='';ui.category='';ui.page=1;ui.filtersOpen=false;feed({focusSearch:true});});
    host.querySelector('[data-ann-empty-publish]')?.addEventListener('click',()=>publish());
    host.querySelector('[data-ann-empty-history]')?.addEventListener('click',()=>{ui.view='history';ui.page=1;ui.q='';ui.category='';feed();});
  }
  async function feed({focusSearch=false,focusFilter=false}={}){
    const token=++seq;cleanupSignature();selectView();announce('正在加载'+views.find(([key])=>key===ui.view)?.[1]);
    host.innerHTML=announcementSkeleton();
    try{
      if(ui.view==='messages'){await messages(token);return;}
      if(ui.view==='admin'){await adminPanel(token);return;}
      if(ui.view==='handover'){await handoverCenter(token);return;}
      host.innerHTML=announcementToolbar(options,ui);
      const results=host.querySelector('.ann-feed-results'),search=host.querySelector('form'),picker=host.querySelector('.ann-category-picker');
      picker.addEventListener('toggle',()=>{if(picker.isConnected)ui.filtersOpen=picker.open;});
      search.onsubmit=event=>{event.preventDefault();ui.q=search.elements.q.value;ui.page=1;feed({focusSearch:true});};
      host.querySelectorAll('[data-ann-category]').forEach(button=>button.onclick=()=>{ui.category=button.dataset.annCategory;ui.page=1;ui.filtersOpen=false;feed({focusFilter:true});});
      bindFeedActions();
      if(focusSearch)search.elements.q.focus({preventScroll:true});
      if(focusFilter)picker.querySelector('summary').focus({preventScroll:true});
      const query=new URLSearchParams({view:ui.view,q:ui.q,category:ui.category,page:String(ui.page)});
      const data=await api('/api/announcements?'+query);if(!active()||token!==seq)return;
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
      host.querySelectorAll('[data-ann-card-edit]').forEach(button=>button.onclick=()=>edit(Number(button.dataset.annCardEdit)));
      host.querySelectorAll('[data-ann-card]').forEach(article=>article.onclick=event=>{if(!event.target.closest('button,a,input,summary'))open(Number(article.dataset.annCard),Number(article.dataset.annCardVersion));});
    }catch(error){if(active()&&token===seq&&error.name!=='AbortError'){const results=host.querySelector('.ann-feed-results')||host;results.removeAttribute('aria-busy');results.innerHTML=announcementError(error.message);results.querySelector('[data-ann-retry]').onclick=feed;const total=host.querySelector('[data-ann-total]');if(total)total.textContent='读取失败';announce('加载失败，可重新加载');}}
  }
  async function open(id,version){const token=++seq;beginScreen('正在打开公告…');try{
    let a=await api('/api/announcements/'+id+(version?'?version='+version:''));if(!active()||token!==seq)return;
    if(a.receipt?.status==='pending'&&a.version===a.current_version&&a.effective){
      a.receipt=await api('/api/announcements/'+id+'/receipt',json('POST',{version:a.version,action:'read'}));
      if(!active()||token!==seq)return;await counts();if(!active()||token!==seq)return;
    }
    const receipt=a.receipt,canConfirm=receipt?.status==='pending'&&a.effective&&a.version===a.current_version;
    const inlineImages=a.attachments.filter(x=>x.kind!=='attachment');
    const attached=a.attachments.filter(x=>x.kind==='attachment');
    const marked=(key,value)=>announcementMarkedField(a,key,value);
    host.innerHTML=`<button type="button" class="secondary" data-ann-back>返回</button><article class="announcement-detail"><div class="announcement-meta">${badges(a)}<span class="badge announcement-progress" data-ann-progress>${esc(announcementProgress(a))}</span></div><h2>${marked('title',a.title)}</h2><div class="announcement-card-footer"><span class="field-hint">${esc(a.author)} · ${esc(announcementDate(a.updated_at))}</span><button type="button" class="secondary" data-ann-favorite aria-pressed="${Boolean(a.favorite)}">${a.favorite?'已收藏':'收藏'}</button></div>${announcementRevision(a,canConfirm)}${a.status==='withdrawn'?`<div class="announcement-update"><strong>已撤回</strong><p>${esc(a.withdrawn_reason)}</p></div>`:''}${a.summary?`<p class="announcement-summary">${marked('summary',a.summary)}</p>`:''}<div class="announcement-body">${announcementMarkedBody(a)}</div>${inlineImages.map(x=>`<figure><button type="button" class="announcement-image-button" data-image-preview="${esc(x.url)}" data-image-title="${esc(x.caption||a.title)}"><img class="announcement-body-image" src="${esc(portalPath(x.url+'?preview=true'))}" alt="${esc(x.caption||a.title)}"></button>${x.caption||x.change?`<figcaption>${esc(x.caption)} ${announcementAssetChange(x)}</figcaption>`:''}</figure>`).join('')}<details class="announcement-extra"><summary>范围 · 附件 · 版本</summary><p>${marked('scope',a.scope_label)} · ${marked('tiers',a.tiers.map(t=>options.tiers[t]||t).join('、'))}</p><p>生效 ${marked('effective_on',a.effective_on)}${a.expires_on?' · 失效 '+marked('expires_on',a.expires_on):' · '+marked('expires_on','持续有效')}${a.due_on?' · 截止 '+marked('due_on',a.due_on):''}</p><div class="actions">${attached.map(x=>`<span class="ann-attachment-change">${attachmentControl(x.url,x.filename,x.filename.toLowerCase().endsWith('.pdf')?'pdf':'')} ${announcementAssetChange(x)}</span>`).join('')||'<span class="field-hint">无附件</span>'}</div><div class="actions">${a.versions.filter(x=>x.accessible).map(x=>`<button type="button" class="secondary" data-ann-history-version="${x.number}" ${x.number===a.version?'disabled':''}>V${x.number}</button>`).join('')}</div></details>${receipt?.confirmed_at?`<p class="announcement-confirmed">✓ 已查收 V${a.version} · ${esc(announcementDate(receipt.confirmed_at))}</p>${receipt.signature_url?imagePreviewButton(receipt.signature_url,'查看本人签字'):''}`:''}${canConfirm?`<form id="announcementReceiptForm" class="form-stack"><label class="checkbox-row"><input name="acknowledged" type="checkbox" required>我已阅读并知悉 V${a.version} 的要求</label>${a.training_required?'<label>培训码<input name="training_code" inputmode="numeric" maxlength="6" pattern="[0-9]{6}" autocomplete="off" placeholder="培训师提供的6位码" required></label><button type="button" class="secondary" data-ann-verify-code>验证培训码</button><p data-ann-verified class="field-hint">请参加培训，输入码后签字。</p>':''}<div data-ann-signature-step ${a.training_required?'hidden':''}>${a.confirmation_level===3?'<canvas id="announcementSignature" class="announcement-signature" aria-label="手写签名区域"></canvas><button type="button" class="secondary" data-ann-clear-signature>重写</button>':''}<button type="submit" class="primary">${a.confirmation_level===3?'提交签字':'我已知悉'}</button></div></form>`:''}${a.can_train?'<div class="actions"><button type="button" class="primary" data-ann-training-open>培训跟进</button></div>':''}${a.can_manage?`<div class="actions"><button type="button" class="secondary" data-ann-show-records>签收记录</button></div>`:''}</article>`;
    announce('已打开公告：'+a.title);
    host.querySelector('[data-ann-back]').onclick=feed;
    host.querySelector('[data-ann-favorite]').onclick=async event=>{const button=event.currentTarget;if(button.disabled)return;const next=!a.favorite;button.disabled=true;button.setAttribute('aria-busy','true');try{await api('/api/announcements/'+id+'/favorite?enabled='+next,json('POST',{}));if(active()&&token===seq){a.favorite=next;button.textContent=a.favorite?'已收藏':'收藏';button.setAttribute('aria-pressed',String(a.favorite));toast(next?'已收藏公告':'已取消收藏');}}catch(error){if(active()&&token===seq)fail(error);}finally{button.removeAttribute('aria-busy');button.disabled=false;}};
    host.querySelectorAll('[data-ann-history-version]').forEach(b=>b.onclick=()=>open(id,Number(b.dataset.annHistoryVersion)));
    host.querySelector('[data-ann-show-records]')?.addEventListener('click',()=>records(id,a.version));
    host.querySelector('[data-ann-training-open]')?.addEventListener('click',()=>trainingPanel(id));
    bindImagePreviews(host);
    let signature=()=>null;
    if(canConfirm&&a.confirmation_level===3&&!a.training_required)signature=bindSignature();
    const form=host.querySelector('#announcementReceiptForm');
    if(form&&a.training_required){
      const input=form.elements.training_code,step=form.querySelector('[data-ann-signature-step]'),verify=form.querySelector('[data-ann-verify-code]'),hint=form.querySelector('[data-ann-verified]');
      input.oninput=()=>{cleanupSignature();signature=()=>null;step.hidden=true;host.querySelector('[data-ann-progress]').textContent='待培训';hint.textContent='请验证培训师提供的码。';};
      verify.onclick=async()=>{const code=input.value;if(!/^[0-9]{6}$/.test(code)){toast('请输入6位培训码',true);return;}cleanupSignature();signature=()=>null;step.hidden=true;host.querySelector('[data-ann-progress]').textContent='待培训';verify.disabled=true;try{const result=await api('/api/announcements/'+id+'/training/verify',json('POST',{version:a.version,code}));if(!active()||token!==seq||input.value!==code)return;step.hidden=false;host.querySelector('[data-ann-progress]').textContent='待签字';signature=bindSignature();hint.textContent='培训师：'+result.trainer_name+' · 有效至 '+announcementDate(result.expires_at);host.querySelector('#announcementSignature')?.scrollIntoView({block:'center',behavior:'auto'});}catch(e){fail(e);}finally{if(verify.isConnected)verify.disabled=false;}};
    }
    if(form)form.onsubmit=event=>{event.preventDefault();withSubmitLock(form,async()=>{try{const signed=signature();if(a.confirmation_level===3&&!signed){toast('请先在签名区域手写签字',true);host.querySelector('#announcementSignature')?.scrollIntoView({block:'center',behavior:'auto'});return;}await api('/api/announcements/'+id+'/receipt',json('POST',{version:a.version,action:'confirm',acknowledged:form.elements.acknowledged.checked,signature:signed,training_code:form.elements.training_code?.value||''}));if(!active()||token!==seq)return;ui.view='history';ui.page=1;ui.category='';await counts();await feed();toast('已查收，已存入历史');}catch(e){fail(e);}});};
  }catch(e){if(active()&&token===seq)screenError(e,()=>open(id,version));}}
  function bindSignature(){const canvas=host.querySelector('#announcementSignature'),context=canvas.getContext('2d');const ratio=Math.min(2,window.devicePixelRatio||1);canvas.width=Math.round(canvas.clientWidth*ratio);canvas.height=160*ratio;context.scale(ratio,ratio);context.strokeStyle='#182b40';context.lineWidth=2.5;context.lineCap='round';let drawing=false,drawn=false;
    const point=e=>{const box=canvas.getBoundingClientRect();return [e.clientX-box.left,e.clientY-box.top];};
    canvas.onpointerdown=e=>{drawing=true;canvas.setPointerCapture(e.pointerId);context.beginPath();context.moveTo(...point(e));};
    canvas.onpointermove=e=>{if(!drawing)return;context.lineTo(...point(e));context.stroke();drawn=true;};
    canvas.onpointerup=canvas.onpointercancel=()=>drawing=false;
    host.querySelector('[data-ann-clear-signature]').onclick=()=>{context.clearRect(0,0,canvas.width,canvas.height);drawn=false;};
    cleanupSignature=()=>{canvas.onpointerdown=canvas.onpointermove=canvas.onpointerup=canvas.onpointercancel=null;};
    return ()=>drawn?canvas.toDataURL('image/png'):null;
  }
  async function messages(token){const [data,incoming]=await Promise.all([api('/api/announcements/notifications?page='+ui.page),api('/api/announcements/handovers')]);if(!active()||token!==seq)return;
    host.innerHTML=`${incoming.map(h=>`<section class="announcement-handover"><h3>待接受交接</h3><dl class="announcement-handover-facts"><div><dt>交接对象</dt><dd>${esc(h.title)} · ${h.count?h.count+"份公告":"V"+h.version}<br>${esc(h.scope_label)}</dd></div><div><dt>负责人交接</dt><dd>${esc(h.from_name)} → ${esc(h.to_name)}</dd></div><div><dt>发起时间</dt><dd>${esc(announcementDate(h.requested_at))}</dd></div></dl><p>${esc(h.reason)}</p><p class="field-hint">交接包含正文、附件、历史版本及签收记录。</p><button type="button" class="primary" data-ann-accept="${h.id}">接受交接</button></section>`).join('')}${data.items.map(n=>`<article class="announcement-message"><div><strong>${esc(n.message)}</strong><p class="field-hint">${esc(announcementDate(n.created_at))} · ${n.read_at?'已读':'未读'}</p></div><div class="actions"><button type="button" class="secondary" data-ann-message-open="${n.announcement_id}" data-ann-notice-id="${n.id}">查看</button>${n.read_at?'':`<button type="button" class="secondary" data-ann-message-read="${n.id}">已读</button>`}</div></article>`).join('')||(!incoming.length?announcementEmpty('messages'):'')}${data.total>30?`<nav class="ann-pagination" aria-label="消息分页"><button type="button" class="secondary" data-ann-msg-page="${ui.page-1}" ${ui.page===1?'disabled':''}>上一页</button><span>${ui.page} / ${Math.max(1,Math.ceil(data.total/30))}</span><button type="button" class="secondary" data-ann-msg-page="${ui.page+1}" ${ui.page*30>=data.total?'disabled':''}>下一页</button></nav>`:''}`;
    announce(`已显示${data.items.length}条消息`);
    host.querySelectorAll('[data-ann-msg-page]').forEach(b=>b.onclick=()=>{ui.page=Number(b.dataset.annMsgPage);feed();});
    host.querySelectorAll('[data-ann-message-read]').forEach(b=>b.onclick=async()=>{try{await api('/api/announcements/notifications/'+b.dataset.annMessageRead+'/read',json('POST',{}));await counts();await feed();}catch(e){fail(e);}});
    host.querySelectorAll('[data-ann-message-open]').forEach(b=>b.onclick=async()=>{try{await api('/api/announcements/notifications/'+b.dataset.annNoticeId+'/read',json('POST',{}));await counts();await open(Number(b.dataset.annMessageOpen));}catch(e){fail(e);}});
    host.querySelectorAll('[data-ann-accept]').forEach(b=>b.onclick=async()=>{b.disabled=true;const h=incoming.find(x=>x.id===Number(b.dataset.annAccept));if(!await confirmModal('接受公告交接',`<p><strong>${esc(h.title)}</strong> · V${h.version}</p><p>${esc(h.from_name)} → ${esc(h.to_name)}</p><p>${esc(h.reason)}</p><p>接受后，你将接管${h.count?"本组全部 "+h.count+" 份公告":"该公告"}的管理，其他共同负责人保留。</p>`,'确认接受')){if(active()&&token===seq)b.disabled=false;return;}if(!active()||token!==seq)return;try{await api('/api/announcements/handovers/'+b.dataset.annAccept+'/accept',json('POST',{}));await counts();await feed();toast('交接已接受');}catch(e){b.disabled=false;fail(e);}});
  }
  async function handoverCenter(token){
    const data=await api('/api/announcements/handover-center');if(!active()||token!==seq)return;
    const {groups}=data;
    const categories=[...new Set([...options.categories,...groups.map(a=>a.category)])];
    host.innerHTML=`<h2>${data.all_visible?'全部板块交接':'我的板块交接'}</h2><p class="field-hint">${data.all_visible?'最高管理员可查看全部公告组':'仅显示本人发布或共同负责的公告组'} · 按板块和景点圈 / 项目整组交接；一人离任，其他共同负责人保留。</p><div class="announcement-handover-center">${categories.map(category=>{
      const rows=groups.filter(a=>a.category===category);if(!rows.length)return '';
      const count=rows.reduce((n,a)=>n+a.count,0),pending=rows.reduce((n,a)=>n+a.pending,0);
      return `<details class="announcement-handover-category"><summary><strong>${esc(category)}</strong><span>${rows.length}组 · ${count}份公告${pending?' · 待接受 '+pending:''}</span></summary><div>${rows.map(a=>`<article class="announcement-handover-card"><div><h3>${a.scope_kind==='project'?'项目 POC':'景点圈'} · ${esc(a.scope_label)}</h3><p><strong>现任负责人：${a.owners.map(p=>esc(p.name)).join('、')}</strong>${a.shared&&a.owners.length>1?' <span class="badge">共同管理</span>':''}</p><p class="field-hint">${a.count}份公告 · 查看、导出、更新、撤下及培训师管理${a.pending?' · 等待继任者接受':''}</p><details class="announcement-extra"><summary>本组公告 · ${a.count}</summary>${a.announcements.map(x=>`<p>${esc(x.title)} · V${x.version}${x.status==='withdrawn'?' · 已撤回':''} <button type="button" class="secondary" data-ann-handover-records="${x.id}">查看公告</button></p>`).join('')}</details></div><div class="actions">${a.can_handover?`<button type="button" class="primary" data-ann-group-handover="${esc(a.key)}">整组交接</button>`:''}${options.can_admin?`<button type="button" class="secondary" data-ann-group-owners="${esc(a.key)}">设置共同负责人</button>`:''}</div></article>`).join('')}</div></details>`;
    }).join('')||'<p class="empty">暂无本人发布或负责的公告组</p>'}</div><div data-ann-responsibility-workbench></div>`;
    host.querySelectorAll('[data-ann-handover-records]').forEach(button=>button.onclick=()=>records(Number(button.dataset.annHandoverRecords)));
    host.querySelectorAll('[data-ann-group-handover]').forEach(button=>button.onclick=()=>responsibilityManager(button.dataset.annGroupHandover,'handover'));
    host.querySelectorAll('[data-ann-group-owners]').forEach(button=>button.onclick=()=>responsibilityManager(button.dataset.annGroupOwners,'owners'));
  }
  async function responsibilityManager(key,mode){
    const token=seq,action=++responsibilityRequest;
    try{
      const group=await api('/api/announcements/responsibility?'+new URLSearchParams({key}));if(!active()||token!==seq||action!==responsibilityRequest)return;
      const op=host.querySelector('[data-ann-responsibility-workbench]')||host.querySelector('[data-ann-handover-form]');
      const ids=group.owners.map(p=>p.id),choices=group.candidates.filter(p=>!ids.includes(p.id));
      op.innerHTML=`<form class="form-stack announcement-handover-form"><h3>${mode==='owners'?'设置共同负责人':'整组交接'} · ${esc(group.category)}</h3><p>${esc(group.scope_label)} · ${group.count}份公告</p><p class="field-hint">${mode==='owners'?'最高管理员指定一至两位共同负责人，共享本组所有公告和后续同范围公告的管理。':'本次仅替换选定的离任负责人，其他共同负责人保留；正文、附件、签收和历史记录完整保留。'}</p>${mode==='owners'?`<fieldset class="announcement-fieldset"><legend>共同负责人（最多两位）</legend><div class="announcement-checks">${group.candidates.map(p=>`<label class="checkbox-row"><input type="checkbox" name="member_ids" value="${p.id}" ${ids.includes(p.id)?'checked':''}>${esc(p.name)} · ${esc(p.employee_no)}</label>`).join('')}</div></fieldset>`:`<label>离任负责人<select name="from_id" required>${group.owners.filter(p=>options.can_admin||p.id===state.me.id).map(p=>`<option value="${p.id}">${esc(p.name)} · ${esc(p.employee_no)}</option>`).join('')}</select></label><label>继任者<select name="successor_id" required><option value="">选择继任者</option>${choices.map(p=>`<option value="${p.id}">${esc(p.name)} · ${esc(p.employee_no)}</option>`).join('')}</select></label>${options.can_admin?'<label class="checkbox-row"><input type="checkbox" name="force">管理员兜底交接（直接生效）</label>':''}<label class="checkbox-row"><input type="checkbox" required>已核对本组全部公告、附件及待签情况</label>`}<details class="announcement-extra"><summary>涉及公告 · ${group.count}</summary>${group.announcements.map(a=>`<p>${esc(a.title)} · V${a.version}</p>`).join('')}</details><label>${mode==='owners'?'设置原因':'交接说明'}<textarea name="reason" required maxlength="1000"></textarea></label><div class="actions"><button type="submit" class="primary">${mode==='owners'?'保存共同负责人':'提交整组交接'}</button><button type="button" class="secondary" data-ann-handover-cancel>取消</button></div></form>`;
      const form=op.querySelector('form');
      if(form.elements.force){const setForce=()=>form.elements.force.checked=Number(form.elements.from_id.value)!==state.me.id;setForce();form.elements.from_id.onchange=setForce;}
      op.querySelector('[data-ann-handover-cancel]').onclick=()=>{responsibilityRequest++;op.innerHTML='';};
      form.onsubmit=e=>{e.preventDefault();withSubmitLock(form,async()=>{
        try{
          const base={key:group.key,expected_revision:group.revision,reason:form.elements.reason.value};
          if(mode==='owners'){
            const member_ids=[...form.querySelectorAll('[name=member_ids]:checked')].map(x=>Number(x.value));
            if(member_ids.length<1||member_ids.length>2){toast('请选择一至两位共同负责人',true);return;}
            await api('/api/announcements/responsibilities',json('POST',{...base,member_ids}));
          }else{
            await api('/api/announcements/responsibility-handover',json('POST',{...base,from_id:Number(form.elements.from_id.value),successor_id:Number(form.elements.successor_id.value),force:!!form.elements.force?.checked,announcements:group.announcements.map(a=>({id:a.id,version:a.version})).sort((a,b)=>a.id-b.id)}));
          }
          if(active()&&token===seq&&action===responsibilityRequest){toast(mode==='owners'?'共同负责人已保存':form.elements.force?.checked?'整组交接已完成':'整组交接等待继任者接受');await feed();await counts();}
        }catch(error){fail(error);}
      });};
      op.scrollIntoView({block:'start',behavior:'smooth'});
    }catch(error){fail(error);}
  }
  async function records(id,version){
    const token=++seq;beginScreen('正在读取签收记录…');
    try{
      const data=await api('/api/announcements/'+id+'/records'+(version?'?version='+version:''));
      if(!active()||token!==seq)return;
      const a=data.announcement,c=data.counts,h=data.handover;
      const handoverStatus={pending:'待继任者接受',accepted:'已完成',forced:'管理员兜底完成',cancelled:'已取消'};
      const people=p=>`${esc(p.name)} <small>${esc(p.employee_no)}</small>`;
      const handoverPanel=h?`<details class="announcement-handover" aria-label="公告交接"><summary class="announcement-handover-summary"><strong>公告交接</strong><span>现任：${(h.owners||[h.owner]).map(p=>esc(p.name)).join("、")}</span></summary><div class="announcement-handover-body"><div class="announcement-heading"><h3>交接安排</h3>${(h.can_handover??(a.can_edit||options.can_admin))?'<button type="button" class="secondary" data-ann-handover>整组交接</button>':''}</div>
          <dl class="announcement-handover-facts"><div><dt>交接对象</dt><dd>ANN-${String(id).padStart(6,'0')} · 当前 V${a.current_version}<br>${esc(a.scope_label)}</dd></div><div><dt>当前负责人</dt><dd>${(h.owners||[h.owner]).map(people).join("、")}</dd></div><div><dt>交接范围</dt><dd>本板块同范围的全部公告、附件、历史版本及签收记录</dd></div></dl>
          ${h.history.filter(x=>x.status==='pending').map(x=>`<div class="announcement-handover-pending"><strong>待继任者接受</strong><p>${people(x.from)} → ${people(x.to)}</p><p>${esc(x.reason)}</p><small>发起 ${esc(announcementDate(x.requested_at))}</small></div>`).join('')}
          <div data-ann-handover-form></div>
          <details class="announcement-extra"><summary>交接记录 · ${h.history.length}</summary><div class="announcement-handover-history">${h.history.map(x=>`<article><div class="announcement-heading"><strong>${esc(handoverStatus[x.status]||x.status)}</strong><span class="field-hint">${esc(announcementDate(x.completed_at||x.requested_at))}</span></div><p>${people(x.from)} → ${people(x.to)}</p><p>${esc(x.reason)}</p><small>发起人 ${people(x.requested_by)} · 发起 ${esc(announcementDate(x.requested_at))}${x.completed_at?' · 完成 '+esc(announcementDate(x.completed_at)):''}</small></article>`).join('')||'<p class="field-hint">暂无交接记录</p>'}</div></details>
        </div></details>`: '';
      host.innerHTML=`<button type="button" class="secondary" data-ann-back>返回</button><h2>${esc(a.title)} · V${a.version}</h2>${a.status==='withdrawn'?`<div class="announcement-update"><strong>已撤回</strong><p>${esc(a.withdrawn_reason)}</p></div>`:''}
        <div class="announcement-stat-row"><span>${a.effective?'应签':'原应签'} <strong>${c.required}</strong></span><span>已签 <strong>${c.completed}</strong></span><span>${a.effective?'待签':'未签'} <strong>${c.pending}</strong></span><span class="field-hint">暂缓 ${c.suspended} · 退出 ${c.exited}${data.scoped?' · 当前管理范围':''}</span></div>
        <div class="announcement-record-toolbar"><label>按小组查看<select data-ann-record-group aria-label="筛选小组"><option value="">全部小组 · ${data.items.length}人</option>${data.groups.map(g=>`<option value="${esc(g.key)}">${esc(g.attraction_name+' · '+g.name)} · 已签${g.completed} / 应签${g.required}</option>`).join('')}</select></label><label>按培训师查看<select data-ann-record-trainer><option value="">全部人员</option><option value="unassigned">未验培训码</option>${[...new Map(data.items.filter(r=>r.trainer_id).map(r=>[r.trainer_id,r])).values()].map(r=>`<option value="${r.trainer_id}">${esc(r.trainer_name)} · ${esc(r.trainer_no)}</option>`).join('')}</select></label><span class="field-hint">${esc(data.group_basis)}分布 · 导出仍包含全部有权查看人员</span></div>
        <section class="announcement-export-panel" aria-label="导出报表"><div class="announcement-heading"><h3>导出报表</h3><span class="field-hint">V${a.version} · ${data.scoped?'当前管理范围':'全部有权查看人员'}</span></div><div class="announcement-export-grid"><a class="announcement-tool-link announcement-export-link announcement-export-pdf" href="${esc(portalPath('/api/announcements/'+id+'/export?version='+a.version+'&format=pdf'))}"><strong>下载签收 PDF</strong><small>总览、分组明细与签字凭据</small></a><a class="announcement-tool-link announcement-export-link announcement-export-excel" href="${esc(portalPath('/api/announcements/'+id+'/export?version='+a.version+'&format=xlsx'))}"><strong>下载签收 Excel</strong><small>查看汇总、筛选签收与公告正文</small></a>${a.can_followup_export?`<a class="announcement-tool-link announcement-export-link announcement-export-followup" href="${esc(portalPath('/api/announcements/'+id+'/followup-export?version='+a.version))}"><strong>下载培训跟进 Excel</strong><small>按圈 / 小组核对培训师与签字进度</small></a>`:''}</div><p class="field-hint">小组和培训师筛选只影响页面，导出包含全部有权查看人员。</p></section>
        <div data-ann-record-groups></div>
        <div class="actions"><button type="button" class="secondary" data-ann-record-detail>查看公告</button><button type="button" class="secondary" data-ann-remind ${a.version!==a.current_version||!a.effective?'disabled':''}>提醒全部待签</button>${a.can_edit&&a.training_required&&a.version===a.current_version?'<button type="button" class="secondary" data-ann-trainers>培训师授权</button>':''}${a.can_edit?`<button type="button" class="secondary" data-ann-edit ${a.status==='withdrawn'?'disabled':''}>编辑</button><button type="button" class="secondary" data-ann-withdraw ${a.status==='withdrawn'?'disabled':''}>撤回</button>`:''}</div>
        <details class="announcement-extra"><summary>历史版本</summary><div class="actions" id="announcementRecordVersions"></div></details><div id="announcementOperation"></div>
        ${handoverPanel}`;
      bindAnnouncementExportDownloads(host,()=>request.isCurrent()&&token===seq);
      const renderGroups=()=>{
        const key=host.querySelector('[data-ann-record-group]').value,trainer=host.querySelector('[data-ann-record-trainer]').value;
        const target=host.querySelector('[data-ann-record-groups]');
        target.innerHTML=data.groups.filter(g=>!key||g.key===key).map(group=>{
          const rows=data.items.filter(r=>r.group_key===group.key&&(!trainer||(trainer==='unassigned'?!r.trainer_id:String(r.trainer_id)===trainer)));
          if(!rows.length)return '';
          const required=rows.filter(r=>!['suspended','exited'].includes(r.status)),completed=required.filter(r=>r.confirmed_at).length;
          return `<details class="announcement-record-group"><summary><span><strong>${esc(group.name)}</strong><small>${esc(group.attraction_name)} · ${rows.length}人</small>${group.id?`<small class="announcement-group-leaders">${[group.formal_leader_name?`组长：${esc(group.formal_leader_name)}`:'',group.acting_leader_name?`代理组长：${esc(group.acting_leader_name)}`:''].filter(Boolean).join('　｜　')||'负责人未设置'}</small>`:''}</span><span class="announcement-group-counts">已签 <b>${completed}</b> / ${a.effective?'应签':'原应签'} ${required.length}<small>${a.effective?'待签':'未签'} ${required.length-completed}</small></span></summary><div class="table-wrap"><table><thead><tr><th>人员 / 层级</th><th>状态</th><th>阅读 / 确认</th><th>培训 / 凭据</th></tr></thead><tbody>${rows.map(r=>`<tr><td>${esc(r.employee_name)}<br><small>${esc(r.employee_no)} · ${esc(r.role_label)}</small></td><td>${esc(r.overdue?'逾期未签':announcementStatus[r.status])}<br><small>${esc(r.reason)}</small></td><td>${esc(announcementDate(r.seen_at))}<br>${esc(announcementDate(r.confirmed_at))}${r.due_on?'<br><small>截止 '+esc(r.due_on)+'</small>':''}</td><td>${r.trainer_name?`培训师：${esc(r.trainer_name)}<br><small>${esc(r.trainer_no)} · 批次${r.training_session_id}<br>验码 ${esc(announcementDate(r.training_verified_at))}</small><br>`:''}${r.signature_url?imagePreviewButton(r.signature_url,'签字'):'—'}</td></tr>`).join('')}</tbody></table></div></details>`;
        }).join('')||'<p class="empty">此筛选下暂无接收记录</p>';
        bindImagePreviews(target);
      };
      renderGroups();host.querySelector('[data-ann-record-group]').onchange=renderGroups;host.querySelector('[data-ann-record-trainer]').onchange=renderGroups;
      host.querySelector('[data-ann-back]').onclick=feed;
      const full=await api('/api/announcements/'+id+'?version='+a.version);if(!active()||token!==seq)return;
      host.querySelector('#announcementRecordVersions').innerHTML=full.versions.filter(v=>v.accessible).map(v=>`<button type="button" class="secondary" data-ann-record-version="${v.number}" ${v.number===a.version?'disabled':''}>V${v.number}</button>`).join('');
      host.querySelectorAll('[data-ann-record-version]').forEach(b=>b.onclick=()=>records(id,Number(b.dataset.annRecordVersion)));
      host.querySelector('[data-ann-remind]').onclick=async()=>{try{const result=await api('/api/announcements/'+id+'/remind',json('POST',{expected_version:a.current_version,reason:'查收提醒'}));toast(`已提醒${result.count}人`);}catch(e){fail(e);}};
      host.querySelector('[data-ann-trainers]')?.addEventListener('click',()=>trainerManager(id,a,token));
      host.querySelector('[data-ann-record-detail]').onclick=()=>open(id,a.version);
      host.querySelector('[data-ann-edit]')?.addEventListener('click',()=>edit(id));
      host.querySelector('[data-ann-withdraw]')?.addEventListener('click',()=>{const op=host.querySelector('#announcementOperation');op.innerHTML='<form class="form-stack"><label>撤回原因<textarea name="reason" required maxlength="1000" placeholder="说明原因及替代指引"></textarea></label><p class="field-hint">通知历次接收人员，保留正文和签收记录。</p><button type="submit" class="primary">确认撤回</button></form>';op.querySelector('form').onsubmit=e=>{e.preventDefault();withSubmitLock(e.target,async()=>{try{await api('/api/announcements/'+id+'/withdraw',json('POST',{reason:e.target.elements.reason.value,expected_version:a.current_version}));if(active()&&token===seq)await records(id);toast('公告已撤回');}catch(error){fail(error);}});};});
      host.querySelector('[data-ann-handover]')?.addEventListener('click',()=>responsibilityManager(h.scope_key,'handover'));
    }catch(e){if(active()&&token===seq)screenError(e,()=>records(id,version));}
  }
  async function trainingPanel(id){
    const token=++seq;beginScreen('正在读取培训进度…');
    try{
      let data=await api('/api/announcements/'+id+'/training');if(!active()||token!==seq)return;
      host.innerHTML=`<button type="button" class="secondary" data-ann-back>返回</button><h2>${esc(data.title)} · V${data.version}</h2><form data-ann-code-form class="form-stack"><label>培训码有效时长<select name="hours">${[1,2,3,4,5,6].map(h=>`<option value="${h}" ${h===2?'selected':''}>${h}小时</option>`).join('')}</select></label><div class="actions"><button type="submit" class="primary">生成培训码</button><button type="button" class="secondary" data-ann-end-code>结束我的码</button></div><p class="field-hint">培训讲解并核对后向参加人员提供。重新生成仅使自己的旧码失效。</p><div data-ann-current-code aria-live="polite"></div></form><label>按小组查看<select data-ann-training-group><option value="">全部小组</option>${data.groups.map(g=>`<option value="${esc(g.key)}">${esc(g.attraction_name)} · ${esc(g.name)}</option>`).join('')}</select></label><p class="field-hint" data-ann-training-updated></p><div data-ann-training-progress></div><details class="announcement-extra"><summary>我的培训批次</summary><div data-ann-sessions></div></details>`;
      host.querySelector('[data-ann-back]').onclick=feed;
      const renderProgress=()=>{if(!active()||token!==seq)return;const key=host.querySelector('[data-ann-training-group]').value;host.querySelector('[data-ann-training-progress]').innerHTML=data.groups.filter(g=>!key||g.key===key).map(g=>`<details class="announcement-record-group"><summary>${esc(g.attraction_name)} · ${esc(g.name)} · 已签 ${g.completed} / 应签 ${g.required}</summary>${data.items.filter(r=>r.group_key===g.key).map(r=>`<article class="work-card"><strong>${esc(r.employee_name)}</strong> <small>${esc(r.employee_no)}</small><p>${esc(r.overdue?'逾期未签':announcementStatus[r.status])} · ${r.trainer_name?'培训师：'+esc(r.trainer_name):'待培训验码'}${r.confirmed_at?' · 签字 '+esc(announcementDate(r.confirmed_at)):''}</p></article>`).join('')}</details>`).join('')||'<p class="empty">暂无接收人员</p>';host.querySelector('[data-ann-sessions]').innerHTML=data.sessions.map(c=>`<p>批次 ${c.id} · ${c.active?'有效':'已结束或过期'} · ${esc(announcementDate(c.created_at))} — ${esc(announcementDate(c.expires_at))}</p>`).join('')||'<p>尚未生成</p>';host.querySelector('[data-ann-training-updated]').textContent='进度更新于 '+new Date().toLocaleTimeString();};
      renderProgress();host.querySelector('[data-ann-training-group]').onchange=renderProgress;
      let refreshing=false;
      async function refresh(){if(refreshing||!active()||token!==seq)return;refreshing=true;try{const next=await api('/api/announcements/'+id+'/training');if(active()&&token===seq){data=next;renderProgress();}}catch(e){if(active()&&token===seq){host.querySelector('[data-ann-training-updated]').textContent='同步失败，请刷新；当前进度可能过期';fail(e);}}finally{refreshing=false;}}
      const timer=setInterval(()=>{if(!active()||token!==seq){clearInterval(timer);return;}refresh();},15000);registerPageCleanup(()=>clearInterval(timer));
      const form=host.querySelector('[data-ann-code-form]');form.onsubmit=e=>{e.preventDefault();const hours=Number(form.elements.hours.value);withSubmitLock(form,async()=>{try{const result=await api('/api/announcements/'+id+'/training/codes',json('POST',{version:data.version,hours,request_key:newSubmissionKey()}));if(!active()||token!==seq)return;host.querySelector('[data-ann-current-code]').innerHTML=result.code?`<p class="announcement-training-code"><strong>${esc(result.code)}</strong><br>有效至 ${esc(announcementDate(result.expires_at))}</p>`:'<p>本次已生成，请明确重新生成以替换旧码。</p>';await refresh();}catch(e){fail(e);}});};
      host.querySelector('[data-ann-end-code]').onclick=async()=>{try{await api('/api/announcements/'+id+'/training/end',json('POST',{expected_version:data.version,reason:'培训师结束本场培训'}));if(active()&&token===seq){host.querySelector('[data-ann-current-code]').textContent='我的码已结束';await refresh();}}catch(e){fail(e);}};
    }catch(e){if(active()&&token===seq)screenError(e,()=>trainingPanel(id));}
  }
  async function trainerManager(id,a,token){
    try{const candidate=await api('/api/announcements/training-options');if(!active()||token!==seq)return;const op=host.querySelector('#announcementOperation');op.innerHTML=`<form class="form-stack" data-ann-trainers-form><h3>培训师授权</h3><label>范围<select name="trainer_scope"><option value="circle" ${a.trainer_scope==='circle'?'selected':''}>本景点圈TR</option><option value="all" ${a.trainer_scope==='all'?'selected':''}>全部景点圈TR</option></select></label><div data-ann-manage-trainers class="announcement-checks"></div><p class="field-hint">取消授权立即使该TR的码失效，已有签收记录保留。可全部取消暂停培训。</p><button type="submit" class="primary">保存授权</button></form>`;const form=op.querySelector('form');let selected=new Set(a.trainer_ids);
      function choices(){op.querySelector('[data-ann-manage-trainers]').innerHTML=candidate.items.filter(x=>form.elements.trainer_scope.value==='all'||x.attraction_id===a.trainer_circle_id).map(x=>`<label class="checkbox-row"><input type="checkbox" name="trainer_ids" value="${x.id}" ${selected.has(x.id)?'checked':''}>${esc(x.name)} · ${esc(x.employee_no)}</label>`).join('');op.querySelectorAll('[name=trainer_ids]').forEach(x=>x.onchange=()=>{if(x.checked)selected.add(Number(x.value));else selected.delete(Number(x.value));});}
      choices();form.elements.trainer_scope.onchange=choices;form.onsubmit=e=>{e.preventDefault();const ids=[...form.querySelectorAll('[name=trainer_ids]:checked')].map(x=>Number(x.value)),scope=form.elements.trainer_scope.value;withSubmitLock(form,async()=>{try{await api('/api/announcements/'+id+'/training/trainers',json('POST',{expected_version:a.current_version,trainer_scope:scope,trainer_ids:ids}));if(active()&&token===seq){toast('培训师授权已更新');await records(id,a.version);}}catch(e){fail(e);}});};
    }catch(e){fail(e);}
  }
  async function edit(id){
    const token=++seq;
    beginScreen('正在读取公告编辑内容…');
    try{
      const latest=await api('/api/announcements/'+id);
      if(!active()||seq!==token)return;
      if(!latest.can_edit||latest.status!=='published'||latest.version!==latest.current_version){
        toast('当前公告不可编辑',true);
        await feed();
        return;
      }
      await publish(latest);
    }catch(error){if(active()&&seq===token)screenError(error,()=>edit(id));}
  }
  async function publish(existing=null,resume=false){const token=++seq;beginScreen(existing||resume&&ui.draft?.id?'正在读取公告编辑内容…':'正在准备发布…');let trainingOptions;try{trainingOptions=await api('/api/announcements/training-options');}catch(e){if(active()&&token===seq)screenError(e,()=>publish(existing,resume));return;}if(!active()||token!==seq)return;const seed=resume&&ui.draft?ui.draft:existing?{...existing,due_on:existing.announcement_due_on===undefined?existing.due_on:existing.announcement_due_on,change_summary:'',expected_version:existing.current_version,request_key:newSubmissionKey()}: {title:'',summary:'',body:'',category:options.categories[0],scope_kind:options.publisher.circles.length?'circle':'project',attraction_ids:options.publisher.circles.slice(0,1),project_id:options.publisher.projects[0]?.id||null,tiers:['frontline','lead'],confirmation_level:2,training_required:false,trainer_scope:'circle',trainer_ids:[],effective_on:today(),expires_on:'',due_on:'',attachments:[],request_key:newSubmissionKey()};
    let attachments=(seed.attachments||[]).map(x=>({...x}));
    const contentFields=`<h3 class="ann-form-section-title">公告内容</h3><label>标题<input name="title" maxlength="120" required value="${esc(seed.title)}"></label><label>重点<input name="summary" maxlength="500" value="${esc(seed.summary)}"></label><label>正文<textarea name="body" required maxlength="20000" rows="9">${esc(seed.body)}</textarea></label>`;
    const assetFields=`<details class="announcement-extra" ${seed.id&&attachments.length?'open':''}><summary>配图与附件</summary><div class="actions"><button type="button" class="secondary" data-ann-library>选待用图片</button><button type="button" class="secondary" data-ann-poster>制作海报</button></div><div class="announcement-form-grid"><label>上传图片<input type="file" data-ann-images accept="image/jpeg,image/png,image/webp" multiple></label><label>上传附件<input type="file" data-ann-documents accept=".pdf,.docx,.xlsx,.pptx" multiple></label></div><div id="announcementLibrary"></div><div id="announcementAttachments"></div></details>`;
    host.innerHTML=`<div data-ann-editor-heading><button type="button" class="secondary" data-ann-back>${navIcon('arrowBack')}返回列表</button>${seed.id?`<p class="field-hint">正在编辑 V${seed.expected_version}</p>`:''}<h2>${seed.id?'编辑公告':'发布公告'}</h2></div><form id="announcementPublishForm" class="form-stack">${seed.id?contentFields:''}<h3 class="ann-form-section-title">发布范围</h3><div class="announcement-form-grid"><label>板块<select name="category">${options.categories.map(x=>`<option ${x===seed.category?'selected':''}>${esc(x)}</option>`).join('')}</select></label><label>发布身份 / 范围<select name="scope_kind"><option value="circle" ${seed.scope_kind==='circle'?'selected':''} ${options.publisher.circles.length?'':'disabled'}>景点圈负责人</option>${options.publisher.all_leads||seed.scope_kind==='all_leads'?`<option value="all_leads" ${seed.scope_kind==='all_leads'?'selected':''} ${options.publisher.all_leads?'':'disabled'}>所有 Lead（含 TA Lead）</option>`:''}<option value="project" ${seed.scope_kind==='project'?'selected':''} ${options.publisher.projects.length?'':'disabled'}>项目 POC</option></select></label></div><p class="field-hint">同一账号可兼任景点圈负责人和项目 POC；本次公告按所选身份的授权范围及接收人员发布。</p><div data-ann-circle-scope class="announcement-checks">${options.circles.filter(c=>options.publisher.circles.includes(c.id)).map(c=>`<label class="checkbox-row"><input type="checkbox" name="attraction_ids" value="${c.id}" ${seed.attraction_ids.includes(c.id)?'checked':''}>${esc(c.name)}</label>`).join('')}</div><label data-ann-project-scope>项目<select name="project_id">${options.publisher.projects.map(p=>`<option value="${p.id}" ${p.id===seed.project_id?'selected':''}>${esc(p.name)}</option>`).join('')}</select></label>${seed.id?'':contentFields}${seed.id?'':assetFields}<h3 class="ann-form-section-title">签收对象与方式</h3><p class="field-hint" data-ann-all-leads-hint hidden>覆盖所有景点圈的 Lead／TA Lead，不包含其他层级。</p><fieldset class="announcement-fieldset" data-ann-receiving-tiers><legend>接收层级</legend><div class="announcement-checks">${Object.entries(options.tiers).map(([key,label])=>`<label class="checkbox-row"><input type="checkbox" name="tiers" value="${key}" ${seed.tiers.includes(key)?'checked':''}>${esc(label)}</label>`).join('')}</div></fieldset><label>确认方式<select name="confirmation_level">${[1,2,3].map(x=>`<option value="${x}" ${x===seed.confirmation_level?'selected':''}>${announcementLevel[x]}</option>`).join('')}</select></label><div data-ann-training-settings><label class="checkbox-row"><input name="training_required" type="checkbox" ${seed.training_required?'checked':''}>培训码＋本人签字</label><div data-ann-trainer-fields ${seed.training_required?'':'hidden'}><label>培训师范围<select name="trainer_scope"><option value="circle" ${seed.trainer_scope!=='all'?'selected':''}>本景点圈TR</option><option value="all" ${seed.trainer_scope==='all'?'selected':''}>全部景点圈TR</option></select></label><div data-ann-trainer-choices class="announcement-checks"></div></div></div>${seed.id?assetFields:''}<h3 class="ann-form-section-title">生效与截止</h3><div class="announcement-form-grid"><label>生效<input type="date" name="effective_on" required value="${esc(seed.effective_on)}"></label><label>截止（选填）<input type="date" name="due_on" value="${esc(seed.due_on||'')}"></label><label>失效（选填）<input type="date" name="expires_on" value="${esc(seed.expires_on||'')}"></label></div>${seed.id?`<label>变更说明<textarea name="change_summary" required maxlength="1000" placeholder="说明修改、新增或取消的要求">${esc(seed.change_summary||'')}</textarea></label>`:''}<p class="field-hint">有效公告自动补收至新人、调入及返岗人员。</p>${seed.id?'<div class="actions ann-edit-actions"><button type="button" class="secondary" data-ann-back>取消</button><button type="submit" class="primary">预览</button></div>':'<button type="submit" class="primary">预览</button><div id="announcementPublishReview"></div>'}</form>${seed.id?'<div id="announcementPublishReview" hidden></div>':''}<div id="announcementPosterWorkbench" hidden></div>`;
    const form=host.querySelector('#announcementPublishForm'),review=host.querySelector('#announcementPublishReview');
    const heading=host.querySelector('[data-ann-editor-heading]');
    let libraryPage=1,uploading=false,publishing=false;
    const current=()=>active()&&seq===token&&form.isConnected;
    const clearReview=()=>{if(current())review.innerHTML='';};
    const values=()=>{const raw=new FormData(form),fixed=seed.id&&seed.responsibility_scope_locked;return {...seed,title:raw.get('title'),summary:raw.get('summary'),body:raw.get('body'),category:fixed?seed.category:raw.get('category'),scope_kind:fixed?seed.scope_kind:raw.get('scope_kind'),attraction_ids:fixed?seed.attraction_ids:raw.get('scope_kind')==='circle'?raw.getAll('attraction_ids').map(Number):[],project_id:fixed?seed.project_id:raw.get('scope_kind')==='project'?Number(raw.get('project_id')):null,tiers:(fixed?seed.scope_kind:raw.get('scope_kind'))==='all_leads'?['lead']:raw.getAll('tiers'),confirmation_level:Number(raw.get('confirmation_level')),training_required:Number(raw.get('confirmation_level'))===3&&form.elements.training_required.checked,trainer_scope:raw.get('trainer_scope')||'circle',trainer_ids:Number(raw.get('confirmation_level'))===3&&form.elements.training_required.checked?raw.getAll('trainer_ids').map(Number):[],effective_on:raw.get('effective_on'),due_on:raw.get('due_on')||null,expires_on:raw.get('expires_on')||null,attachments:attachments.map(({file_id,kind,caption})=>({file_id,kind,caption:caption||''})),change_summary:raw.get('change_summary')||''};};
    const scopeLabel=data=>data.scope_kind==='all_leads'?'所有 Lead（含 TA Lead）':
      data.scope_kind==='circle'?options.circles.filter(x=>data.attraction_ids.includes(x.id)).map(x=>x.name).join('、'):
      options.publisher.projects.find(x=>x.id===data.project_id)?.name||'项目';
    function trainerChoices(){const scope=form.elements.trainer_scope.value;const checked=[...form.querySelectorAll('[name=trainer_ids]:checked')].map(x=>Number(x.value));const selected=form.querySelector('[name=trainer_ids]')?checked:seed.trainer_ids||[];form.querySelector('[data-ann-trainer-choices]').innerHTML=trainingOptions.items.filter(x=>scope==='all'||x.attraction_id===trainingOptions.own_circle_id).map(x=>`<label class="checkbox-row"><input name="trainer_ids" type="checkbox" value="${x.id}" ${selected.includes(x.id)?'checked':''}>${esc(x.name)} · ${esc(x.employee_no)} · ${esc(options.circles.find(c=>c.id===x.attraction_id)?.name||'')}</label>`).join('')||'<span class="field-hint">此范围暂无可授权TR</span>';}
    function trainingVisibility(){const enabled=Number(form.elements.confirmation_level.value)===3;form.querySelector('[data-ann-training-settings]').hidden=!enabled;form.querySelector('[data-ann-trainer-fields]').hidden=!enabled||!form.elements.training_required.checked;}
    trainerChoices();trainingVisibility();form.elements.trainer_scope.onchange=trainerChoices;form.elements.confirmation_level.onchange=trainingVisibility;form.elements.training_required.onchange=trainingVisibility;
    const draft=()=>{
      ui.draft={...values(),attachments:attachments.map(x=>({...x}))};
      const bar=center.querySelector('[data-ann-draft-bar]');
      if(bar){bar.querySelector('[data-ann-draft-label]').textContent=seed.id?'有一份未保存的公告修改':'有一份未发布的草稿';bar.hidden=false;}
    };
    let previousScope=seed.scope_kind,previousTiers=seed.scope_kind==='all_leads'?['frontline','lead']:[...seed.tiers];
    const scope=()=>{
      const kind=form.elements.scope_kind.value,allLeads=kind==='all_leads';
      if(allLeads&&previousScope!=='all_leads')previousTiers=[...form.querySelectorAll('[name=tiers]:checked')].map(x=>x.value);
      host.querySelector('[data-ann-circle-scope]').hidden=kind!=='circle';host.querySelector('[data-ann-project-scope]').hidden=kind!=='project';
      host.querySelector('[data-ann-all-leads-hint]').hidden=!allLeads;host.querySelector('[data-ann-receiving-tiers]').hidden=allLeads;
      const authorization=kind==='circle'||allLeads?options.publisher:options.publisher.projects.find(p=>p.id===Number(form.elements.project_id.value));
      [...form.elements.category.options].forEach(x=>x.disabled=!authorization?.categories.includes(x.value));
      if(form.elements.category.selectedOptions[0]?.disabled)form.elements.category.value=authorization?.categories[0]||'';
      form.querySelectorAll('[name=tiers]').forEach(x=>{x.disabled=allLeads||!authorization?.tiers.includes(x.value);if(allLeads)x.checked=x.value==='lead';else if(previousScope==='all_leads')x.checked=!x.disabled&&previousTiers.includes(x.value);else if(x.disabled)x.checked=false;});
      previousScope=kind;
    };scope();
    form.elements.scope_kind.onchange=scope;form.elements.project_id.onchange=scope;
    if(seed.id&&seed.responsibility_scope_locked){form.querySelectorAll('[name=category],[name=scope_kind],[name=project_id],[name=attraction_ids]').forEach(x=>x.disabled=true);const hint=document.createElement('p');hint.className='field-hint';hint.textContent='板块和发布范围由共同负责人配置。可在下方调整接收层级。';form.querySelector('.announcement-form-grid').after(hint);}
    form.oninput=()=>{draft();clearReview();};
    form.addEventListener('change',()=>{draft();clearReview();});
    host.querySelectorAll('[data-ann-back]').forEach(button=>button.onclick=()=>{draft();feed();});
    let posterDispose=null;
    host.querySelector('[data-ann-poster]').onclick=async()=>{
      if(uploading||publishing)return;
      if(attachments.length>=12){toast('最多添加12个文件',true);return;}
      draft();clearReview();posterDispose?.();
      const workbench=host.querySelector('#announcementPosterWorkbench');
      form.hidden=true;workbench.hidden=false;
      const outgoing=values();outgoing.scope=scopeLabel(outgoing);
      posterDispose=await renderAnnouncementPosterEditor({container:workbench,isCurrent:current,seed:outgoing,
        onClose:()=>{if(current()){workbench.hidden=true;workbench.innerHTML='';form.hidden=false;}},
        onUse:item=>{if(!current())return;if(attachments.length>=12)throw new Error('最多添加12个文件');if(!attachments.some(x=>x.file_id===item.file_id))attachments.push({file_id:item.file_id,kind:attachments.some(x=>x.kind==='cover')?'image':'cover',caption:item.alt_text||'',filename:item.title,url:'/api/files/'+item.file_id});assets();draft();toast('配图已加入公告');}
      });
    };
    function assets(){clearReview();host.querySelector('#announcementAttachments').innerHTML=attachments.map((x,index)=>`<div class="announcement-asset-row">${x.kind!=='attachment'&&x.url?`<img src="${esc(portalPath(x.url+(x.url.includes('?')?'&':'?')+'preview=true'))}" alt="${esc(x.caption||x.filename||'待用图片')}">`:''}<span>${esc(x.filename||'图片')} · ${x.kind==='cover'?'封面':x.kind==='image'?'正文图':'附件'}</span>${x.kind==='attachment'?'':`<button type="button" class="secondary" data-ann-cover="${index}">${x.kind==='cover'?'取消封面':'设封面'}</button><input aria-label="图片说明" data-ann-caption="${index}" maxlength="300" value="${esc(x.caption||'')}" placeholder="图片说明">`}<button type="button" class="secondary" data-ann-remove-asset="${index}">移除</button></div>`).join('');
      host.querySelectorAll('[data-ann-remove-asset]').forEach(b=>b.onclick=()=>{attachments.splice(Number(b.dataset.annRemoveAsset),1);assets();draft();});
      host.querySelectorAll('[data-ann-cover]').forEach(b=>b.onclick=()=>{
        const picked=attachments[Number(b.dataset.annCover)],wasCover=picked.kind==='cover';
        attachments.forEach(x=>{if(x.kind==='cover')x.kind='image';});
        if(!wasCover)picked.kind='cover';
        assets();draft();
      });
      host.querySelectorAll('[data-ann-caption]').forEach(input=>input.oninput=()=>{attachments[Number(input.dataset.annCaption)].caption=input.value;draft();});
    }assets();
    async function library(){try{const data=await api('/api/announcement-media/images?page='+libraryPage);if(!current())return;host.querySelector('#announcementLibrary').innerHTML=`<div class="announcement-library-grid">${data.items.map(x=>`<button type="button" class="secondary" data-ann-pick-image="${x.id}"><img src="${esc(portalPath(x.preview_url))}" alt="${esc(x.alt_text||x.title)}" loading="lazy"><span>${esc(x.title)}</span></button>`).join('')||'<p class="field-hint">暂无待用图片，可上传或制作海报。</p>'}</div><div class="actions"><button type="button" class="secondary" data-ann-library-prev ${libraryPage===1?'disabled':''}>上一页</button><span>${libraryPage} / ${data.pages}</span><button type="button" class="secondary" data-ann-library-next ${libraryPage>=data.pages?'disabled':''}>下一页</button></div>`;
      host.querySelectorAll('[data-ann-pick-image]').forEach(b=>b.onclick=()=>{const x=data.items.find(x=>x.id===Number(b.dataset.annPickImage));if(attachments.length>=12){toast('最多添加12个文件',true);return;}if(!attachments.some(a=>a.file_id===x.file_id))attachments.push({file_id:x.file_id,kind:'image',caption:x.alt_text||'',filename:x.title,url:'/api/files/'+x.file_id});assets();draft();});
      host.querySelector('[data-ann-library-prev]').onclick=()=>{libraryPage--;library();};host.querySelector('[data-ann-library-next]').onclick=()=>{libraryPage++;library();};
    }catch(e){fail(e);}}
    host.querySelector('[data-ann-library]').onclick=library;
    async function upload(input,images){if(uploading||publishing){toast('请等待当前操作完成',true);input.value='';return;}const files=[...input.files];if(files.length+attachments.length>12){toast('最多添加12个文件',true);input.value='';return;}clearReview();uploading=true;input.disabled=true;form.querySelector('button[type=submit]').disabled=true;try{for(const file of files){if(file.size>(images?10:20)*1024*1024)throw new Error(images?'图片不能超过10MB':'附件不能超过20MB');const data=new FormData();data.set(images?'image':'file',file);if(images){data.set('title',file.name.slice(0,120));data.set('source','photo');data.set('request_key',newSubmissionKey());}const result=await api(images?'/api/announcement-media/images':'/api/announcements/assets',{method:'POST',body:data});if(!current())return;const item=images?{file_id:result.item.file_id,kind:'image',caption:'',filename:file.name,url:'/api/files/'+result.item.file_id}:result;attachments.push(item);assets();draft();}}catch(e){fail(e);}finally{uploading=false;input.disabled=false;input.value='';if(current())form.querySelector('button[type=submit]').disabled=false;}}
    host.querySelector('[data-ann-images]').onchange=e=>upload(e.target,true);host.querySelector('[data-ann-documents]').onchange=e=>upload(e.target,false);
    function showEditReview(data,markup){
      const a={...data,...markup};
      const marked=(key,value)=>announcementMarkedField(a,key,value);
      const thumbnails=a.attachments.map(asset=>{
        const caption=asset.caption||asset.filename;
        const media=asset.kind==='attachment'
          ?attachmentControl(asset.url,asset.filename,asset.filename.toLowerCase().endsWith('.pdf')?'pdf':'')
          :`<button type="button" class="secondary ann-preview-image" data-image-preview="${esc(asset.url)}" data-image-title="${esc(caption)}"><img src="${esc(portalPath(asset.url+'?preview=true'))}" alt="${esc(caption)}"></button><span>${esc(caption)}</span>`;
        return `<div class="ann-preview-asset">${media}${announcementAssetChange(asset)}</div>`;
      }).join('');
      review.innerHTML=`<button type="button" class="secondary ann-continue-edit" data-ann-continue-edit>${navIcon('arrowBack')}继续编辑</button>
        <article class="ann-edit-preview" aria-label="公告修改预览">
          <p class="field-hint">${marked('category',a.category)} · V${a.version}</p>
          <h2>${marked('title',a.title)}</h2>
          <p class="field-hint">首次发布 ${esc(announcementDate(seed.published_at).slice(0,10))}${seed.publisher_name?' · '+esc(seed.publisher_name):''}</p>
          ${announcementRevision(a,false,'本次修改')}
          ${a.summary?`<p><strong>重点</strong>　${marked('summary',a.summary)}</p>`:''}
          <div class="announcement-review-body">${announcementMarkedBody(a)}</div>
          <section class="ann-edit-scope"><p><strong>签收对象</strong>　${marked('scope',scopeLabel(a))} · ${marked('tiers',a.tiers.map(t=>options.tiers[t]||t).join('、'))}</p>
          <p class="field-hint">${marked(a.training_required?'training':'confirmation_level',a.training_required?'培训码＋签字 · '+a.trainer_ids.map(id=>trainingOptions.items.find(x=>x.id===id)?.name||id).join('、'):announcementLevel[a.confirmation_level])}
            · 生效 ${marked('effective_on',a.effective_on)} · 截止 ${marked('due_on',a.due_on||'未设置')} · 失效 ${marked('expires_on',a.expires_on||'持续有效')}</p></section>
          ${thumbnails}
          <p class="field-hint">当前接收对象按新版查收，旧版签收记录保留。</p>
          <div class="actions ann-edit-actions"><button type="button" class="primary" data-ann-final-publish>保存修改</button></div>
        </article>`;
      heading.hidden=true;form.hidden=true;review.hidden=false;
      const back=review.querySelector('[data-ann-continue-edit]');
      back.onclick=()=>{
        heading.hidden=false;form.hidden=false;review.hidden=true;clearReview();
        form.querySelector('[name=title]').focus();
      };
      bindImagePreviews(review);
      back.focus();
    }
    async function save(data){
      if(publishing||!current())return;
      publishing=true;
      const restore=disableAnnouncementControls(data.id?review:form);
      try{
        const {id,versions,body_lines,...outgoing}=data;
        const response=await api(id?'/api/announcements/'+id+'/versions':'/api/announcements',json('POST',outgoing));
        if(!current())return;
        ui.draft=null;
        center.querySelector('[data-ann-draft-bar]')?.setAttribute('hidden','');
        ui.view='manage';ui.page=1;
        toast(id?'修改已保存':'公告已发布');
        await counts();
        if(current())await records(response.id);
      }catch(error){fail(error);}
      finally{restore();publishing=false;}
    }
    form.onsubmit=async e=>{
      e.preventDefault();
      if(uploading||publishing)return;
      const data=values();
      if(data.training_required&&!data.trainer_ids.length){toast('请选择培训师',true);return;}
      if(!data.tiers.length||data.scope_kind==='circle'&&!data.attraction_ids.length){toast('请选择范围和接收层级',true);return;}
      draft();
      if(data.id){
        publishing=true;
        const restore=disableAnnouncementControls(form);
        try{
          const markup=await api('/api/announcements/'+data.id+'/versions/preview',json('POST',data));
          if(!current())return;
          showEditReview(data,markup);
        }catch(error){fail(error);return;}
        finally{restore();publishing=false;}
      }else{
        review.innerHTML=`<div class="announcement-review"><h3>${esc(data.title)}</h3><p>${esc(data.category)} · ${esc(scopeLabel(data))}
          <br>${data.tiers.map(x=>esc(options.tiers[x])).join('、')} · ${data.training_required?'培训码＋签字 · 培训师 '+data.trainer_ids.map(id=>esc(trainingOptions.items.find(x=>x.id===id)?.name||id)).join('、'):announcementLevel[data.confirmation_level]} · 生效 ${esc(data.effective_on)}${data.due_on?' · 截止 '+esc(data.due_on):''}${data.expires_on?' · 失效 '+esc(data.expires_on):' · 持续有效'} · 附件 ${data.attachments.length}</p><p>${esc(data.summary)}</p><p class="announcement-review-body">${esc(data.body)}</p><button type="button" class="primary" data-ann-final-publish>确认发布</button></div>`;
      }
      review.querySelector('[data-ann-final-publish]').onclick=()=>save(data);
    };
  }
  async function adminPanel(token){const config=await api('/api/announcements/admin/config');if(!active()||token!==seq)return;
    host.innerHTML=`<h2>发布权限管理</h2><p class="field-hint">已授权人员直接点击“修改权限”，无需重复授权。新增发布者或新增圈公告 / 项目 POC 授权时，展开下方发布授权；两种授权互不覆盖。</p><details class="announcement-extra" data-ann-grant-editor><summary>发布授权（新增 / 修改）</summary><form id="announcementGrantForm" class="form-stack"><h3 data-ann-grant-title>新增发布授权</h3><p class="field-hint" data-ann-grant-hint></p><div class="announcement-form-grid"><label>类型<select name="scope_kind"><option value="circle">圈公告</option><option value="project">项目 POC</option></select></label><label>人员<select name="employee_id" required></select></label><label data-ann-grant-project>项目<select name="project_id">${config.projects.filter(x=>x.active).map(p=>`<option value="${p.id}">${esc(p.name)}</option>`).join('')}</select></label></div><label class="checkbox-row"><input name="enabled" type="checkbox" checked>允许发布</label><fieldset class="announcement-fieldset" data-ann-grant-circles><legend>景点圈</legend><div class="announcement-checks">${options.circles.map(c=>`<label class="checkbox-row"><input type="checkbox" name="attraction_ids" value="${c.id}">${esc(c.name)}</label>`).join('')}</div></fieldset><h3 class="ann-form-section-title">接收与查收</h3><fieldset class="announcement-fieldset"><legend>接收层级</legend><div class="announcement-checks">${Object.entries(options.tiers).map(([key,label])=>`<label class="checkbox-row"><input type="checkbox" name="tiers" value="${key}" checked>${esc(label)}</label>`).join('')}</div></fieldset><fieldset class="announcement-fieldset"><legend>板块</legend><div class="announcement-checks">${options.categories.map(c=>`<label class="checkbox-row"><input type="checkbox" name="categories" value="${esc(c)}" checked>${esc(c)}</label>`).join('')}</div></fieldset><div class="announcement-form-grid"><label>生效<input name="starts_on" type="date" required value="${today()}"></label><label>到期（选填）<input name="ends_on" type="date"></label></div><label>原因<input name="reason" required maxlength="1000"></label><button type="submit" class="primary" data-ann-grant-save>保存授权</button></form></details><details class="announcement-extra" data-ann-grant-list open><summary>当前授权（可直接修改）</summary><div class="table-wrap"><table><thead><tr><th>人员 / 操作</th><th>范围</th><th>层级 / 板块</th><th>状态</th><th>有效期 / 原因</th></tr></thead><tbody>${config.grants.map(g=>`<tr><td>${esc(config.employees.find(e=>e.id===g.employee_id)?.name||g.employee_id)}<br>${esc(config.employees.find(e=>e.id===g.employee_id)?.employee_no||'')}<br><button type="button" class="secondary" data-ann-grant-edit="${g.id}">修改权限</button></td><td>${g.scope_kind==='project'?esc(config.projects.find(p=>p.id===g.project_id)?.name||'项目'):g.attraction_ids.map(id=>esc(options.circles.find(c=>c.id===id)?.name||id)).join('、')}</td><td>${g.tiers.map(t=>esc(options.tiers[t]||t)).join('、')}<br>${g.categories.map(esc).join('、')}</td><td>${!g.enabled?'暂停':g.starts_on>today()?'未生效':g.ends_on&&g.ends_on<today()?'已到期':'允许'}</td><td>${esc(g.starts_on)} — ${esc(g.ends_on||'长期')}<br>${esc(g.reason)}</td></tr>`).join('')||'<tr><td colspan="5">尚无人工授权记录</td></tr>'}</tbody></table></div></details><hr><details class="announcement-extra"><summary>项目与成员</summary><form id="announcementProjectForm" class="form-stack"><label>项目<select name="id"><option value="">新建项目</option>${config.projects.map(p=>`<option value="${p.id}">${esc(p.name)}</option>`).join('')}</select></label><label>名称<input name="name" required maxlength="100"></label><label class="checkbox-row"><input name="active" type="checkbox" checked>启用项目</label><label>成员<select name="employee_ids" multiple size="8">${config.employees.map(e=>`<option value="${e.id}">${esc(e.name)} · ${esc(e.employee_no)}</option>`).join('')}</select></label><button type="submit" class="primary">保存项目</button></form></details>`;
    const form=host.querySelector('#announcementGrantForm');
    function loadGrant(){const project=form.elements.scope_kind.value==='project';host.querySelector('[data-ann-grant-project]').hidden=!project;host.querySelector('[data-ann-grant-circles]').hidden=project;const employee=Number(form.elements.employee_id.value),projectId=project?Number(form.elements.project_id.value):0;const grant=config.grants.find(g=>g.employee_id===employee&&g.scope_kind===form.elements.scope_kind.value&&g.project_id===projectId);const candidate=config.employees.find(e=>e.id===employee);form.elements.enabled.checked=grant?grant.enabled:true;form.querySelectorAll('[name=attraction_ids]').forEach(x=>x.checked=(grant?.attraction_ids||candidate?.publisher.circles||[]).includes(Number(x.value)));form.querySelectorAll('[name=tiers]').forEach(x=>x.checked=(grant?.tiers||Object.keys(options.tiers)).includes(x.value));form.querySelectorAll('[name=categories]').forEach(x=>x.checked=(grant?.categories||options.categories).includes(x.value));form.elements.starts_on.value=grant?.starts_on||today();form.elements.ends_on.value=grant?.ends_on||'';form.elements.reason.value='';grantSelection={employee_id:employee,scope_kind:form.elements.scope_kind.value,project_id:projectId};form.querySelector('[data-ann-grant-title]').textContent=grant?'修改发布权限':'新增发布授权';form.querySelector('[data-ann-grant-save]').textContent=grant?'保存修改':'保存授权';form.querySelector('[data-ann-grant-hint]').textContent=grant?'正在修改 '+(candidate?.name||employee)+' 的现有授权。保存后直接更新该记录，请填写本次修改原因。':'选择人员并设置发布范围、接收层级、板块和有效期。';}
    function employees(selectedEmployee){const project=form.elements.scope_kind.value==='project';const eligible=config.employees.filter(e=>project||e.role_codes.some(r=>['GSM','TA_GSM','AM'].includes(r)));form.elements.employee_id.innerHTML=eligible.map(e=>`<option value="${e.id}">${esc(e.name)} · ${esc(e.employee_no)}</option>`).join('');if(selectedEmployee)form.elements.employee_id.value=String(selectedEmployee);loadGrant();}
    form.elements.scope_kind.onchange=()=>employees();form.elements.employee_id.onchange=loadGrant;form.elements.project_id.onchange=loadGrant;const selected=grantSelection;if(selected){form.elements.scope_kind.value=selected.scope_kind;if(selected.scope_kind==='project')form.elements.project_id.value=String(selected.project_id);}employees(selected?.employee_id);host.querySelectorAll('[data-ann-grant-edit]').forEach(button=>button.onclick=()=>{const row=config.grants.find(g=>g.id===Number(button.dataset.annGrantEdit));const candidate=config.employees.find(e=>e.id===row.employee_id);if(!candidate||row.scope_kind==='circle'&&!candidate.role_codes.some(r=>['GSM','TA_GSM','AM'].includes(r))||row.scope_kind==='project'&&!config.projects.some(p=>p.id===row.project_id&&p.active)){toast('该人员或项目当前不可授权',true);return;}form.elements.scope_kind.value=row.scope_kind;if(row.scope_kind==='project')form.elements.project_id.value=String(row.project_id);employees(row.employee_id);host.querySelector("[data-ann-grant-editor]").open=true;form.scrollIntoView({block:'start',behavior:'smooth'});form.elements.enabled.focus({preventScroll:true});});
    form.onsubmit=e=>{e.preventDefault();withSubmitLock(form,async()=>{const raw=new FormData(form);try{await api('/api/announcements/admin/grants',json('POST',{employee_id:Number(raw.get('employee_id')),scope_kind:raw.get('scope_kind'),project_id:raw.get('scope_kind')==='project'?Number(raw.get('project_id')):0,enabled:form.elements.enabled.checked,attraction_ids:raw.get('scope_kind')==='circle'?raw.getAll('attraction_ids').map(Number):[],tiers:raw.getAll('tiers'),categories:raw.getAll('categories'),starts_on:raw.get('starts_on'),ends_on:raw.get('ends_on')||null,reason:raw.get('reason')}));toast('发布权限已保存');await feed();}catch(error){fail(error);}});};
    const project=host.querySelector('#announcementProjectForm');project.elements.id.onchange=()=>{const row=config.projects.find(p=>p.id===Number(project.elements.id.value));project.elements.name.value=row?.name||'';project.elements.active.checked=row?row.active:true;[...project.elements.employee_ids.options].forEach(x=>x.selected=(row?.employee_ids||[]).includes(Number(x.value)));};
    project.onsubmit=e=>{e.preventDefault();withSubmitLock(project,async()=>{try{const raw=new FormData(project);await api('/api/announcements/admin/projects',json('POST',{id:raw.get('id')?Number(raw.get('id')):null,name:raw.get('name'),active:project.elements.active.checked,employee_ids:raw.getAll('employee_ids').map(Number)}));toast('项目已保存');await feed();}catch(error){fail(error);}});};
  }
  center.querySelectorAll('[data-ann-side]').forEach(button=>button.onclick=()=>center.querySelector(`[data-ann-view="${button.dataset.annSide}"]`)?.click());
  center.querySelectorAll('[data-ann-view]').forEach(button=>button.onclick=()=>{ui.view=button.dataset.annView;ui.page=1;ui.q='';ui.category='';ui.filtersOpen=false;if(workspace?.open){workspace.open=false;workspace.querySelector('summary').focus({preventScroll:true});}feed();});
  center.querySelector('.ann-personal-tabs').addEventListener('keydown',event=>{if(!['ArrowRight','ArrowLeft','Home','End'].includes(event.key))return;const buttons=[...center.querySelectorAll('.ann-personal-tabs button')],index=buttons.indexOf(event.target);if(index<0)return;event.preventDefault();const next=event.key==='Home'?0:event.key==='End'?buttons.length-1:(index+(event.key==='ArrowRight'?1:buttons.length-1))%buttons.length;buttons[next].click();buttons[next].focus({preventScroll:true});});
  document.querySelector('[data-ann-new]')?.addEventListener('click',()=>publish());
  document.querySelector('[data-ann-resume]')?.addEventListener('click',()=>publish(null,true));
  await feed();
}

export { announcementProgress, renderAnnouncements };
