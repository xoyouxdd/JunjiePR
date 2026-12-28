import { api } from './api.js';
import { esc, portalPath } from './format.js';
import { beginViewRequest, deferredModule, pageTimeout, registerPageCleanup } from './context.js';
import { noticeModal } from './dialogs.js';
import { state } from './state.js';
import { toast } from './toast.js';
import { gotoTab } from './navigation.js';
import { backPersonal, personalEntry, pushPersonal, updatePersonal } from './personal-history.js';
import { loadUiLibrary } from './ui-libraries.js';

// A list needs only the card. Load the auction controls on opening a detail.
function clearanceCard(e,open){
  const title=esc(e.title).replace('疯狂动物城三周年狂欢','疯狂动物城<wbr>三周年狂欢').replace(' · ','<br>');
  return `<details class="panel activity-event cs-event" data-event="${e.id}" ${open?'open':''}>
    <summary><span class="activity-card-copy"><small>热力追踪 · ${labels[e.state]}</small><b>${title}</b>
    <span class="activity-card-cta-label">${open?'收起详情 −':'查看活动 ›'}</span></span></summary>
    <div class="activity-event-body" data-clearance="${e.id}">${e.lots?'':'<button type="button" class="secondary" data-detail-retry="'+e.id+'">加载详情</button>'}</div></details>`;
}

const loadPhotos=deferredModule('activity-photo',()=>import('./activity-photo.js'));
const loadDetails=deferredModule('activity-details',()=>import('./activity-details.js'));
const loadEditor=deferredModule('clearance-editor',()=>import('./clearance-editor.js'));
const loadClearance=deferredModule('activity-clearance',()=>import('./activity-clearance.js'));
const loadActivityEditor=deferredModule('activity-editor',()=>import('./activity-editor.js'));
const labels={draft:'草稿',published:'已发布',completed:'已结案',cancelled:'已取消',open:'开放',settled:'已开奖 / 成交',unsold:'流拍',pending:'待开奖',ready:'待领取',claimed:'旧核销（无签名）',issued:'已发放，待签收',disputed:'签收异常',signed:'已签收',refunded:'已退款',expired:'逾期关闭',defaulted:'竞拍违约'};
const stamp=value=>String(value||'').replace('T',' ').slice(0,16);
const integer=(value,min=1)=>{const number=Number(value);if(!Number.isSafeInteger(number)||number<min)throw new Error('请填写有效的整数');return number;};
const required=value=>{if(!String(value||'').trim())throw new Error('请填写完整的必填内容');return String(value).trim();};
const input=(name,label,type='text',value='',extra='')=>`<label>${label}<input name="${name}" type="${type}" value="${esc(value)}" ${extra} required></label>`;
const giftArt='<svg viewBox="0 0 160 120" fill="none" aria-hidden="true"><ellipse cx="80" cy="104" rx="47" ry="6" fill="currentColor" opacity=".12"/><rect x="40" y="48" width="80" height="54" rx="5" fill="currentColor" opacity=".7"/><rect x="35" y="39" width="90" height="18" rx="4" fill="currentColor"/><path d="M75 39h10v63H75z" fill="var(--panel)" opacity=".65"/><path d="M80 39C48 39 47 17 60 18c13 0 20 21 20 21Zm0 0c32 0 33-22 20-21-13 0-20 21-20 21Z" stroke="currentColor" stroke-width="5"/><path d="m23 23 2 6 6 2-6 2-2 6-2-6-6-2 6-2Zm112 45 2 5 5 2-5 2-2 5-2-5-5-2 5-2Z" fill="currentColor" opacity=".55"/></svg>';
const walletMarkup=funds=>`<div class="activity-wallet-total"><small>可用积点</small><strong>${esc(funds.available)}</strong></div>${funds.frozen?`<span class="activity-frozen">冻结 ${esc(funds.frozen)} 点 <abbr title="竞拍冻结的积点暂不可再次使用" aria-label="竞拍冻结的积点暂不可再次使用">ⓘ</abbr></span>`:''}`;
const signatureMarkup=count=>`待签收${count?`<span class="activity-count">${esc(count)}</span>`:''}`;
const ichibanTiers=[['S',1],['A',4],['B',20],['C',75]];
const auctionTitles=['INTERN','CM','TR','LEAD'];
const auctionLiveInterval=1500;
const circleLabel=ids=>ids.map(id=>(state.options.employee_circles||[]).find(circle=>circle.id===id)?.name||'指定景点圈').join('、');
const auctionPriceLabel=lot=>lot.state==='settled'?'成交价':lot.highest_price?'当前最高价':'起拍价';

const ichibanPrizeParts=name=>name.match(/^([SABC]) 档 · (.*)$/s)?.slice(1)||['',name];

function ichibanPrizeGroups(prizes){
  const groups=new Map(ichibanTiers.map(([tier])=>[tier,[]]));
  const ungraded=[];
  for(const prize of prizes){
    const [tier]=ichibanPrizeParts(prize.name);
    (groups.get(tier)||ungraded).push(prize);
  }
  if(ungraded.length)groups.set('',ungraded);
  return groups;
}

function editorResources(){
  return Promise.all([loadActivityEditor(),loadPhotos()]);
}

function warmEditor(){
  const network=navigator.connection;
  if(document.hidden||network?.saveData||['slow-2g','2g'].includes(network?.effectiveType))return;
  // A failed background import must not break the management list. The next
  // explicit action retries using deferredModule's versioned URL.
  void editorResources().catch(()=>{});
}

async function activityDialog(active,templateKey,draft=null){
  if(templateKey==='clearance'){
    const {clearanceEditor}=await loadEditor();
    return active()&&clearanceEditor(draft);
  }
  const [{editActivity},photos]=await editorResources();
  return active()&&editActivity(templateKey,draft,photos,{
    input,integer,required,ichibanTiers,auctionTitles,ichibanPrizeGroups,ichibanPrizeParts
  });
}

export async function renderActivities(){
  const request=beginViewRequest();
  const saved=personalEntry();
  const tracked=['activities','activityDetail','activityExpanded'].includes(saved?.screen);
  const destination=state.activityDestination || (tracked?{...saved,from:'home'}:null);
  state.activityDestination=null;
  if(!request.write('<section id="activitiesPage" class="activities-page"><p class="empty">正在查询活动…</p></section>'))return;
  const host=document.getElementById('activitiesPage');
  let data,filter=destination?.filter||'all',sequence=0,page=tracked?saved.page||1:1,displayedFilter='all';
  let loading=false;
  let focusedEvent=destination?.eventId||null,displayedEvent=null,returnToPending=tracked && saved.parent==='activities' && saved.screen==='activityDetail';
  let revealDestination=Boolean(destination);
  const details=new Map(),recordViews=new Map(),opened=new Set(tracked?saved.opened:[]),detailLoads=new Map();
  const clearanceViews=new Map();
  let clearance,detailUI,openingDialog=false;
  if(focusedEvent)opened.add(focusedEvent);
  const pager=(current,total,size,kind,id='')=>{const pages=Math.max(1,Math.ceil(total/size));return `<nav class="activity-pagination" aria-label="${kind==='list'?'活动':'核销记录'}分页"><button type="button" class="secondary" data-page-kind="${kind}" data-page-event="${id}" data-page="${current-1}" ${current<=1?'disabled':''}>上一页</button><span>${current} / ${pages} · ${total}${kind==='list'?'场':'条'}</span><button type="button" class="secondary" data-page-kind="${kind}" data-page-event="${id}" data-page="${current+1}" ${current>=pages?'disabled':''}>下一页</button></nav>`;};
  const active=()=>request.isCurrent()&&host.isConnected;
  const simpleCover=window.matchMedia('(prefers-reduced-motion: reduce), (forced-colors: active)');
  let featuredEventId,glassTarget,glassLoading,glassRuntime,unmountGlass;
  function clearCoverGlass(){
    glassTarget=null;
    unmountGlass?.();
    unmountGlass=null;
  }
  function disposeCoverGlass(){
    clearCoverGlass();
    glassRuntime?.disposeActivityCoverGlass();
  }
  function syncCoverGlass(){
    if(!active())return;
    if(simpleCover.matches||!featuredEventId){disposeCoverGlass();return;}
    const target=host.querySelector('details:not([open]) > summary .activity-cover-glass');
    if(target===glassTarget)return;
    clearCoverGlass();
    if(!target)return;
    glassTarget=target;
    const mount=runtime=>{
      if(!runtime||!active()||target!==glassTarget||!target.isConnected||target.closest('details').open||unmountGlass)return;
      glassRuntime=runtime;
      try{unmountGlass=runtime.mountActivityCoverGlass(target);}
      catch(_){/* The native activity summary and its CSS stay usable. */}
    };
    if(glassRuntime)mount(glassRuntime);
    else{
      glassLoading??=loadUiLibrary('activityGlass');
      void glassLoading.then(mount);
    }
  }
  simpleCover.addEventListener('change',syncCoverGlass);
  registerPageCleanup(()=>{
    simpleCover.removeEventListener('change',syncCoverGlass);
    disposeCoverGlass();
  });
  const backLink=()=>returnToPending
    ? '<button type="button" class="secondary" data-activity-back>‹ 返回待处理活动</button>'
    : destination?.from?'<button type="button" class="secondary" data-activity-back>‹ 返回积点卡</button>':'';
  function bindBack(){
    host.querySelector('[data-activity-back]')?.addEventListener('click',()=>{
      if(tracked && backPersonal(returnToPending?'activities':'home'))return;
      if(returnToPending){
        focusedEvent=null;returnToPending=false;filter='pending';opened.clear();revealDestination=true;load();
      }else gotoTab(destination.from);
    });
  }
  function paintPending(result){
    featuredEventId=undefined;
    disposeCoverGlass();
    const rows=result.items.map(item=>`<li class="activity-pending-row">
      <div><strong>${esc(item.title)}</strong><small>${esc({issued:'待签收'}[item.state]||labels[item.state])} · 已支出 ${esc(item.cost)} 点</small></div>
      <button type="button" class="secondary" data-pending-event="${esc(item.event_id)}">${{ready:'查看领取',issued:'查看签收'}[item.state]||'查看活动'} ›</button>
    </li>`).join('');
    host.innerHTML=`<section class="panel activity-pending">
      <header>${backLink()}<h2>我的待处理活动</h2></header>
      ${rows?`<ul class="activity-pending-list">${rows}</ul>`:'<p class="empty">暂无待处理活动</p>'}
      ${result.total>result.page_size?pager(page,result.total,result.page_size,'list'):''}
    </section>`;
    bindBack();
    host.querySelectorAll('[data-pending-event]').forEach(button=>button.onclick=()=>{
      focusedEvent=Number(button.dataset.pendingEvent);
      if(tracked)pushPersonal('activityDetail',{filter:'all',eventId:focusedEvent,page});
      returnToPending=true;
      filter='all';
      opened.clear();
      opened.add(focusedEvent);
      revealDestination=true;
      load();
    });
    host.querySelectorAll('[data-page-kind]').forEach(button=>button.onclick=()=>{
      page=Number(button.dataset.page);load();
    });
  }
  function paint(){
    clearCoverGlass();
    const funds=data.balance;
    const events=data.items;
    host.innerHTML=`${backLink()}<section class="panel activity-heading"><header class="activity-heading-top"><div><h2>${focusedEvent?'活动详情':'活动中心'}</h2>${data.can_create||data.can_manage?`<button type="button" class="activity-text-link" data-filter="manage" aria-pressed="${filter==='manage'}">管理活动</button>`:''}</div><button type="button" class="activity-text-link" data-my-records>我的记录 ›</button></header><div class="activity-wallet">${walletMarkup(funds)}</div></section>
      <div class="activity-toolbar"><nav class="activity-tabs" aria-label="活动筛选">${[['all','全部活动'],['mine','我的活动'],['sign',signatureMarkup(data.pending_signatures||0)]].map(([id,name])=>`<button type="button" data-filter="${id}" aria-pressed="${filter===id}">${name}</button>`).join('')}</nav><button type="button" class="activity-refresh" data-refresh aria-label="刷新" title="刷新活动"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M20 10a8 8 0 1 0-1.4 7M20 4v6h-6" stroke-linecap="round" stroke-linejoin="round"/></svg></button></div>
      ${filter==='manage'?`<div class="activity-manage-bar"><span>活动管理</span>${data.can_create?'<div class="activity-create-actions"><button type="button" class="secondary" data-create="ichiban">使用一番赏模板</button><button type="button" class="secondary" data-create="auction">使用拍卖模板</button><button type="button" class="secondary" data-create="clearance">大清仓竞拍</button><button type="button" class="primary" data-create>创建活动</button></div>':''}</div>`:''}
      <div class="activity-events">${events.map(event=>eventMarkup(details.get(event.id)||event,funds,opened.has(event.id))).join('')||'<section class="panel empty">暂无符合条件的活动</section>'}</div>${!focusedEvent&&data.total>data.page_size?pager(page,data.total,data.page_size,'list'):''}`;
    bindBack();
    host.querySelectorAll('[data-filter]').forEach(b=>b.onclick=()=>{
      focusedEvent=null;returnToPending=false;filter=b.dataset.filter;page=1;opened.clear();
      // Only the selected manager view may prepare the ordinary editor.
      if(filter==='manage'&&data.can_create)warmEditor();
      load();
    });
    host.querySelector('[data-refresh]').onclick=()=>load();
    host.querySelector('[data-my-records]').onclick=()=>host.querySelector('[data-filter=mine]').click();
    host.querySelectorAll('[data-create]').forEach(button=>button.addEventListener('click',async()=>{
      if(openingDialog)return;
      openingDialog=true;
      try{if(await activityDialog(active,button.dataset.create)&&active()){page=1;await load();}}
      catch(error){if(active()&&error.name!=='AbortError')toast(error.message,true);}
      finally{openingDialog=false;}
    }));
    bindEventControls(host);
    if(tracked && !focusedEvent){
      host.querySelectorAll('details[data-event] > summary').forEach(summary=>summary.addEventListener('click',()=>{
        const node=summary.parentElement, id=Number(node.dataset.event);
        const ids=new Set(opened);
        if(node.open)ids.delete(id);else ids.add(id);
        if(!ids.size && backPersonal('activities'))return;
        const fields={filter,page,opened:[...ids]};
        if(personalEntry()?.screen==='activities')pushPersonal('activityExpanded',fields);
        else updatePersonal('activityExpanded',fields);
      }));
    }
    host.querySelectorAll('details[data-event]').forEach(node=>node.addEventListener('toggle',()=>{
      if(!node.isConnected)return;const id=Number(node.dataset.event);
      node.querySelector('.activity-card-cta-label').textContent=node.open?'收起详情 −':'查看活动 ›';
      syncCoverGlass();
      if(node.open){opened.add(id);if(!details.has(id)&&!detailLoads.has(id))loadDetail(id);}else opened.delete(id);
    }));
    host.querySelectorAll('[data-page-kind]').forEach(b=>b.onclick=()=>{if(b.dataset.pageKind==='list'){page=Number(b.dataset.page);opened.clear();load();}else{const id=Number(b.dataset.pageEvent);recordViews.get(id).page=Number(b.dataset.page);loadRecords(id);}});
    syncCoverGlass();
  }
  function bindEventControls(root){
    root.querySelectorAll('[data-prize-photo-view]').forEach(button=>button.onclick=()=>noticeModal(button.dataset.photoName,`<img class="activity-photo-full" src="${esc(portalPath(button.dataset.photoUrl))}" alt="${esc(button.dataset.photoName)}">`,'关闭预览'));
    root.querySelectorAll('[data-detail-retry]').forEach(b=>b.onclick=()=>loadDetail(Number(b.dataset.detailRetry)));
    detailUI?.bindRecordControls(root);
  }
  function eventMarkup(event,funds,open){
    if(event.template_key==='clearance')return clearanceCard(event,open);
    const circles=esc(circleLabel(event.circle_ids)||'全员');
    const status=labels[event.state];
    const ichiban=event.template_key==='ichiban';
    const auction=event.template_key==='auction';
    const glass=event.id===featuredEventId?' activity-cover-glass':'';
    const summary=`<summary>${ichiban||auction?'':`<span class="activity-cover activity-cover-${event.kind==='auction'?'auction':'draw'}">${giftArt}<span>${event.kind==='draw'?'必得抽奖':'积点拍卖'}</span></span>`}<span class="activity-card-copy"><b>${esc(event.title)}</b><span class="activity-status" data-status="${esc(event.state)}">${esc(status)}</span><small>${auction?'使用可用积点竞拍':ichiban?`必得抽奖，适用范围：${circles}`:`${event.kind==='draw'?'参与即有礼':'以积点竞价'} · ${circles}`}</small><span class="activity-card-cta${glass}"><span class="activity-card-cta-label">${open?'收起详情 −':'查看活动 ›'}</span></span></span></summary>`;
    const cardStart=`<details class="panel activity-event${ichiban?' activity-ichiban':auction?' activity-auction-template':''}" data-event="${event.id}" ${open?'open':''}>${summary}`;
    if(!event.lots)return `${cardStart}<div class="activity-event-body"><p class="field-hint">展开后加载奖池和领取记录</p><button type="button" class="secondary" data-detail-retry="${event.id}">加载详情</button></div></details>`;
    return detailUI.detailCard(cardStart,event,funds,ichiban,auction);
  }
  async function loadRecords(id,repaint=true){
    const v=recordViews.get(id)||{status:'ready',keyword:'',page:1,token:0};recordViews.set(id,v);
    const token=++v.token,generation=sequence;v.loading=true;v.error='';if(repaint)detailUI.updateRecords(id);
    try{const r=await api(`/api/activities/${id}/records?`+new URLSearchParams({status:v.status,keyword:v.keyword,page:v.page}));if(!active()||v.token!==token||generation!==sequence)return;v.data=r;if(v.page>1&&!r.items.length){v.page=Math.max(1,Math.ceil(r.total/r.page_size));return await loadRecords(id,repaint);}}
    catch(e){if(!active()||v.token!==token||generation!==sequence)return;v.error=e.message;}
    finally{if(active()&&v.token===token&&generation===sequence){v.loading=false;if(repaint)detailUI.updateRecords(id);}}
  }
  async function loadDetail(id){
    const generation=sequence,token={};detailLoads.set(id,token);
    const history=filter==='mine'||filter==='sign'||focusedEvent===id;
    try{
      const [event,controls]=await Promise.all([
        api(`/api/activities/${id}${history?'?history=true':''}`),loadDetails()
      ]);
      if(!active()||generation!==sequence||detailLoads.get(id)!==token)return;
      detailUI??=controls.activityDetails({
        host,active,load,loadRecords,recordViews,details,currentData:()=>data,pager,labels,stamp,
        auctionPriceLabel,circleLabel,auctionTitles,ichibanPrizeParts,ichibanPrizeGroups,
        input,integer,required,activityDialog,warmEditor
      });
      if(event.template_key==='clearance'){
        clearance=await loadClearance();
        if(!active()||generation!==sequence||detailLoads.get(id)!==token)return;
      }
      details.set(id,event);if(event.manager&&event.template_key!=='clearance')await loadRecords(id,false);if(active()&&generation===sequence){
      const node=host.querySelector(`details[data-event="${id}"]`);if(!node)return;
      const template=document.createElement('template');template.innerHTML=eventMarkup(event,data.balance,node.open);
      const oldRecords=node.querySelector('.activity-records'),nextBody=template.content.querySelector('.activity-event-body');
      const focus=oldRecords?.contains(document.activeElement)?document.activeElement:null;
      if(oldRecords&&nextBody.querySelector('.activity-records'))nextBody.querySelector('.activity-records').replaceWith(oldRecords);
      if(node.contains(glassTarget))clearCoverGlass();
      node.querySelector('summary').innerHTML=template.content.querySelector('summary').innerHTML;
      syncCoverGlass();
      node.querySelector('.activity-event-body').replaceWith(nextBody);
      if(oldRecords){detailUI.updateRecords(id);focus?.focus();}
      bindEventControls(node);
      if(event.template_key==='clearance'){
        const preferPickup=filter==='sign'||returnToPending||Boolean(focusedEvent&&event.lots.some(l=>l.awards.length));
        clearance.mountClearance(nextBody,event,data.balance,clearanceViews,detailUI.action,load,preferPickup,()=>{
          if(active())host.querySelector('.activity-wallet').innerHTML=walletMarkup(data.balance);
        });
      }
    }}
    catch(e){if(active()&&generation===sequence&&detailLoads.get(id)===token&&e.name!=='AbortError')toast(e.message,true);}
    finally{if(detailLoads.get(id)===token)detailLoads.delete(id);}
  }
  async function load(quiet=false){
    if(!active())return;
    const current=++sequence;
    if(tracked && !focusedEvent){
      const screen=personalEntry()?.screen;
      if(screen)updatePersonal(screen,{screen:opened.size?'activityExpanded':'activities',filter,page,opened:[...opened],eventId:null});
    }
    loading=true;
    try{
      if(filter==='pending'){
        const result=await api('/api/activities/pending-redemptions?'+new URLSearchParams({page}));
        if(!active()||current!==sequence)return;
        if(page>1&&!result.items.length){page=Math.max(1,Math.ceil(result.total/result.page_size));return load(quiet);}
        const signature=JSON.stringify(result);
        if(displayedFilter!=='pending'||host.dataset.pendingSignature!==signature){
          paintPending(result);
          host.dataset.pendingSignature=signature;
        }
        displayedFilter='pending';
        if(revealDestination){host.scrollIntoView({block:'start'});revealDestination=false;}
        return;
      }
      const query=new URLSearchParams({page:focusedEvent?1:page,view:filter});
      if(focusedEvent)query.set('event_id',String(focusedEvent));
      const result=await api('/api/activities?'+query);
      if(!active()||current!==sequence)return;
      if(!focusedEvent&&page>1&&!result.items.length){page=Math.max(1,Math.ceil(result.total/result.page_size));return await load(quiet);}
      const samePage=data&&data.page===result.page&&displayedFilter===filter&&displayedEvent===focusedEvent
        &&data.items.map(e=>e.id).join(',')===result.items.map(e=>e.id).join(',');
      data=result;displayedFilter=filter;displayedEvent=focusedEvent;detailLoads.clear();
      featuredEventId=!focusedEvent&&filter==='all'
        ?result.items.find(event=>event.state==='published'&&['ichiban','auction'].includes(event.template_key))?.id
        :undefined;
      if(samePage){
        clearCoverGlass();
        host.querySelector('.activity-wallet').innerHTML=walletMarkup(data.balance);
        const signFilter=host.querySelector('[data-filter="sign"]');
        if(signFilter)signFilter.innerHTML=signatureMarkup(data.pending_signatures||0);
        for(const event of result.items){
          const node=host.querySelector(`details[data-event="${event.id}"]`);if(!node)continue;
          const template=document.createElement('template');template.innerHTML=eventMarkup(event,data.balance,node.open);
          node.querySelector('summary').innerHTML=template.content.querySelector('summary').innerHTML;
          if(!node.open){details.delete(event.id);node.querySelector('.activity-event-body').replaceWith(template.content.querySelector('.activity-event-body'));bindEventControls(node);}
        }
        const nav=host.querySelector('[data-page-kind="list"]')?.closest("nav.activity-pagination");
        if(nav){
          const template=document.createElement('template');template.innerHTML=pager(page,data.total,data.page_size,'list');
          const next=[...template.content.querySelectorAll('button')];nav.querySelectorAll('button').forEach((button,i)=>{button.disabled=next[i].disabled;button.dataset.page=next[i].dataset.page;});
          nav.querySelector('span').textContent=template.content.querySelector('span').textContent;
        }
        syncCoverGlass();
      }
      else{details.clear();paint();}
      await Promise.all(result.items.filter(e=>opened.has(e.id)).map(e=>loadDetail(e.id)));
      if(active()&&current===sequence&&revealDestination){host.scrollIntoView({block:'start'});revealDestination=false;}
    }
    catch(error){
      if(!active()||current!==sequence||error.name==='AbortError')return;
      if(data){if(!quiet)toast(error.message,true);}
      else{
        host.innerHTML=`${backLink()}<section class="panel"><p role="alert">${esc(error.message)}</p><button type="button" class="secondary" data-retry>重新加载</button></section>`;
        bindBack();
        host.querySelector('[data-retry]').onclick=()=>load();
      }
    }
    finally{if(current===sequence)loading=false;}
  }

  function canRefreshPage(){
    return !document.hidden&&!document.querySelector('.modal-overlay')&&!host.querySelector('input:focus,textarea:focus,select:focus');
  }

  function updateLotAction(button,event,lot){
    if(!button)return;
    const action=detailUI.lotAction(event,lot,data.balance);
    if(button.disabled!==action.disabled)button.disabled=action.disabled;
    if(button.textContent!==action.label)button.textContent=action.label;
  }

  function updateIchibanActions(serverTime){
    for(const id of opened){
      const event=details.get(id);
      if(event?.template_key!=='ichiban')continue;
      const card=host.querySelector(`details[data-event="${id}"][open]`);
      event.server_time=serverTime;
      for(const lot of event.lots){
        updateLotAction(card?.querySelector(`[data-action=join][data-lot="${lot.id}"]`),event,lot);
      }
    }
  }

  function updateAuctionLot(card,event,lot){
    const node=card?.querySelector(`[data-auction-lot="${lot.id}"]`);
    if(!node)return;
    const text=(selector,value)=>{
      const element=node.querySelector(selector);
      if(element.textContent!==String(value))element.textContent=value;
    };
    text('[data-auction-price-label]',auctionPriceLabel(lot));
    text('[data-auction-price]',lot.highest_price||lot.price);
    text('[data-auction-end]',`截止 ${stamp(lot.ends_at)}`);
    node.querySelector('[data-auction-leading]').hidden=!lot.leading||lot.state!=='open';
    updateLotAction(node.querySelector('[data-action=bid]'),event,lot);
  }

  async function updateAuctionLive(events){
    const current=sequence;
    const query=new URLSearchParams();
    events.forEach(event=>query.append('event_id',event.id));
    if(filter==='mine'||filter==='sign'||focusedEvent)query.set('history','true');
    const result=await api('/api/activities/auction-live?'+query);
    if(!active()||document.hidden||loading||current!==sequence)return;

    const walletChanged=data.balance.available!==result.balance.available||data.balance.frozen!==result.balance.frozen;
    // Clearance panels and their bid dialogs retain this wallet between full reloads.
    Object.assign(data.balance,result.balance);
    if(walletChanged){
      host.querySelector('.activity-wallet').innerHTML=walletMarkup(data.balance);
      updateIchibanActions(result.server_time);
    }
    const snapshots=new Map(result.events.map(event=>[event.id,event]));
    let needsRefresh=false;
    for(const event of events){
      if(!opened.has(event.id)||details.get(event.id)!==event)continue;
      const snapshot=snapshots.get(event.id);
      const lots=new Map(snapshot?.lots.map(lot=>[lot.id,lot]));
      if(snapshot?.state!==event.state||lots.size!==event.lots.length||event.lots.some(lot=>lots.get(lot.id)?.state!==lot.state)){
        needsRefresh=true;
        continue;
      }
      const openedNow=event.server_time<event.starts_at&&event.starts_at<=result.server_time;
      event.server_time=result.server_time;
      const card=host.querySelector(`details[data-event="${event.id}"]`);
      if(event.template_key==='clearance'){
        const changed=walletChanged||openedNow||snapshot.participants!==event.summary?.participants||event.lots.some(l=>{
          const next=lots.get(l.id);
          return next.highest_price!==l.highest_price||next.leading!==l.leading||next.ends_at!==l.ends_at||next.has_bid!==l.has_bid||next.price!==l.price;
        });
        for(const l of event.lots)Object.assign(l,lots.get(l.id));
        if(event.summary&&snapshot.participants!=null)event.summary.participants=snapshot.participants;
        if(changed)clearance.refreshClearance(card,event,data.balance,clearanceViews);
        continue;
      }
      for(const lot of event.lots){
        Object.assign(lot,lots.get(lot.id));
        updateAuctionLot(card,event,lot);
      }
    }
    if(needsRefresh&&canRefreshPage())await load(true);
  }

  async function pollAuctionLive(){
    if(!active())return;
    try{
      if(!document.hidden&&!loading&&data&&filter!=='pending'){
        const expanded=[...opened].map(id=>details.get(id)).filter(event=>event?.state==='published');
        const events=expanded.filter(event=>['auction','clearance'].includes(event.template_key)
          &&event.lots.some(lot=>lot.state==='open'&&(event.template_key==='clearance'||lot.auction_rules.starts_at<=event.server_time)));
        const watchingDraw=data.eligible&&expanded.some(event=>event.template_key==='ichiban'&&!event.manager&&event.in_scope
          &&event.lots.some(lot=>lot.state==='open'&&lot.remaining>0&&lot.my_count<lot.per_person
            &&event.starts_at<=event.server_time&&event.server_time<lot.ends_at));
        if(events.length||watchingDraw||data.balance.frozen>0)await updateAuctionLive(events);
      }
    }catch(_){/* The ordinary refresh remains available while the live read retries. */}
    finally{if(active())pageTimeout(pollAuctionLive,auctionLiveInterval);}
  }

  function tickAuctions(){
    if(!active())return;
    if(!document.hidden)for(const id of opened){
      const e=details.get(id);
      if(e?.template_key==='clearance')clearance.tickClearance(host.querySelector(`details[data-event="${id}"][open]`),e);
    }
    pageTimeout(tickAuctions,1000);
  }
  async function poll(){if(!active())return;if(canRefreshPage())await load(true);if(active())pageTimeout(poll,15000);}
  await load();
  if(active()){
    pageTimeout(poll,15000);
    pageTimeout(pollAuctionLive,auctionLiveInterval);
    pageTimeout(tickAuctions,1000);
  }
}
