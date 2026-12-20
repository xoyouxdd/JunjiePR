import { api, json } from './api.js';
import { esc, portalPath } from './format.js';
import { beginViewRequest, pageTimeout, registerPageCleanup } from './context.js';
import { formModal, noticeModal } from './dialogs.js';
import { state } from './state.js';
import { toast } from './toast.js';
import { newSubmissionKey as key } from './submission.js';
import { prizePhotoFields, bindPrizePhotos, uploadPrizePhotos } from './activity-photo.js';
import { signActivityAward, viewActivityReceipt } from './activity-signature.js';
import { gotoTab } from './navigation.js';
import { backPersonal, personalEntry, pushPersonal, updatePersonal } from './personal-history.js';
import { loadUiLibrary } from './ui-libraries.js';
import { clearanceEditor } from './clearance-editor.js';
import { clearanceCard, mountClearance, refreshClearance, tickClearance } from './activity-clearance.js';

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
const prizeLimit=30;
const day=86400000;
const auctionLiveInterval=1500;
const defaultPenalty=amount=>Math.floor((amount+2)/4);
const circleLabel=ids=>ids.map(id=>(state.options.employee_circles||[]).find(circle=>circle.id===id)?.name||'指定景点圈').join('、');
const auctionPriceLabel=lot=>lot.state==='settled'?'成交价':lot.highest_price?'当前最高价':'起拍价';

function prizePhotoMarkup(prize){
  if(!prize.photo_url)return '';
  const name=esc(prize.name);
  return `<button type="button" class="activity-prize-photo" data-prize-photo-view data-photo-name="${name}" data-photo-url="${esc(prize.photo_url)}" aria-label="查看${name}照片"><img src="${esc(portalPath(prize.photo_url))}" alt="${name}" loading="lazy" decoding="async"></button>`;
}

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

function dateField(name,label,value){
  return input(name,label,'datetime-local',value.slice(0,19),`step="1" data-original="${esc(value)}"`);
}

function ichibanPrizeMarkup(prize){
  const [tier,name]=ichibanPrizeParts(prize.name);
  return `<li class="activity-ichiban-prize" data-tier="${tier}">
    ${tier?`<span class="activity-ichiban-tier">${tier} 档</span>`:''}
    <div><strong>${esc(name)}</strong>${prize.description?`<p>${esc(prize.description)}</p>`:''}${prizePhotoMarkup(prize)}</div>
    <span class="activity-ichiban-quantity">${prize.quantity} 份</span>
  </li>`;
}

function prizeFields(kind='draw',prize={},ichiban=false){
  const [tier,name]=ichiban?ichibanPrizeParts(prize.name||''):['',prize.name||''];
  const photo=prize.id?(prize.photo_url?`<img class="receipt-prize-photo" src="${esc(portalPath(prize.photo_url))}" alt="${esc(name)}" loading="lazy">`:''):prizePhotoFields();
  return `<div class="activity-prize-editor" data-prize="${prize.id||''}" data-tier="${tier}">
    ${input('prize_name',tier?`${tier} 档奖品名称`:'奖品名称','text',name,`maxlength="${tier?114:120}"`)}
    ${input('prize_quantity',kind==='auction'?'份数（每个竞拍单元一件）':'份数','number',prize.quantity??1,kind==='auction'?'readonly':'min="1" max="1000"')}
    <label>奖品说明<input name="prize_description" value="${esc(prize.description||'')}" maxlength="2000"></label>
    ${photo}${kind==='draw'&&(ichiban||!prize.id)?'<button type="button" class="secondary" data-remove-prize>移除此奖品</button>':''}
  </div>`;
}

function ichibanPrizeFields(prizes){
  return `<p class="field-hint" data-pool-total aria-live="polite"></p>
    ${[...ichibanPrizeGroups(prizes)].map(([tier,items])=>`<fieldset class="activity-ichiban-tier-editor" data-ichiban-tier="${tier}">
      <legend>${tier?`${tier} 档`:'未分档奖品'}</legend>
      <p class="field-hint" data-tier-total></p>
      <div data-prizes>${items.map(prize=>prizeFields('draw',prize,true)).join('')}</div>
      ${tier?`<button type="button" class="secondary" data-add-prize>添加 ${tier} 档奖品</button>`:''}
    </fieldset>`).join('')}`;
}

function updateIchibanTotals(form){
  let poolTotal=0;
  for(const group of form.querySelectorAll('[data-ichiban-tier]')){
    const quantities=[...group.querySelectorAll('[name=prize_quantity]')];
    const total=quantities.reduce((sum,field)=>sum+(field.validity.valid?field.valueAsNumber:0),0);
    group.querySelector('[data-tier-total]').textContent=`${quantities.length} 种，共 ${total} 份`;
    poolTotal+=total;
  }
  form.querySelector('[data-pool-total]').textContent=`奖池合计 ${poolTotal} 份`;
}

function auctionScopeFields(rules){
  const circles=state.options.employee_circles||[];
  const selected=rules.circle_ids.length>0;
  return `<div class="activity-auction-scope">
    <fieldset class="activity-auction-titles"><legend>参与 Title</legend>
      <label class="activity-check"><input type="checkbox" name="all_titles">全选四类</label>
      <div>${auctionTitles.map(title=>`<label class="activity-check"><input type="checkbox" name="lot_title" value="${title}" ${rules.titles.includes(title)?'checked':''}>${title==='LEAD'?'LEAD 及以上':title}</label>`).join('')}</div>
      <p class="field-hint">TALEAD 归入 TR。LEAD 及以上跨圈参与，含 TAGSM。</p>
    </fieldset>
    <div data-auction-circle-settings>
      <label>INTERN、CM、TR 的景点圈<select name="lot_circle_mode"><option value="all">全部景点圈</option><option value="selected" ${selected?'selected':''}>指定景点圈</option></select></label>
      <div data-auction-circles ${selected?'':'hidden'}>${circles.map(circle=>`<label class="activity-check"><input type="checkbox" name="lot_circle_id" value="${esc(circle.id)}" ${rules.circle_ids.includes(circle.id)?'checked':''}>${esc(circle.name)}</label>`).join('')}</div>
    </div>
  </div>`;
}

function syncAuctionTitleSelection(lot){
  const choices=[...lot.querySelectorAll('[name=lot_title]')];
  const selected=choices.filter(choice=>choice.checked).length;
  const all=lot.querySelector('[name=all_titles]');
  all.checked=selected===choices.length;
  all.indeterminate=selected>0&&selected<choices.length;
  lot.querySelector('[data-auction-circle-settings]').hidden=!choices.some(choice=>choice.checked&&choice.value!=='LEAD');
}

function lotFields(kind,ichiban=false,lot=null,eventEnd=null,auctionDates=null){
  const draw=kind==='draw';
  const auction=Boolean(auctionDates);
  const rules=lot?.auction_rules||{starts_at:auctionDates?.start,circle_ids:[],titles:auctionTitles};
  const defaultPrizes=ichiban?ichibanTiers.map(([tier,quantity])=>({name:`${tier} 档 · `,quantity})): [{}];
  const prizes=lot?.prizes||defaultPrizes;
  return `<fieldset class="activity-lot-editor" data-lot="${lot?.id||''}"><legend>${draw?'奖池':'拍品'}</legend>
  <div class="activity-form-grid">${auction?'':input('lot_name',draw?'奖池名称':'拍品名称','text',lot?.name??(ichiban?'年末礼物奖池':''),'maxlength="120"')}${input('price',draw?'每次消耗积点':'起拍积点','number',lot?.price??(ichiban?15:auction?50:20),'min="1" max="1000000"')}
  ${draw?input('per_person','每人最多参与次数','number',lot?.per_person??1,ichiban?'readonly':'min="1" max="100"'):input('step','最低加价积点','number',lot?.step??(auction?5:1),'min="1"')}
  ${draw?'':`<label>结束前自动延时<select name="extend_seconds"><option value="60">最后 1 分钟出价，顺延 1 分钟</option><option value="0" ${(lot?.extend_seconds??(auction?0:60))===0?'selected':''}>不延时</option></select></label>`}
  ${auction?`${dateField('lot_starts_at','开拍时间',rules.starts_at)}${dateField('lot_ends_at','截止时间',lot?.ends_at??auctionDates.end)}`:lot&&lot.ends_at!==eventEnd?dateField('lot_ends_at',draw?'本奖池开奖时间':'本拍品截止时间',lot.ends_at):''}</div>
  ${auction?auctionScopeFields(rules):''}
  ${ichiban?ichibanPrizeFields(prizes):`<div data-prizes>${prizes.map(prize=>prizeFields(kind,prize)).join('')}</div>`}
  ${!lot&&!ichiban&&draw?'<button type="button" class="secondary" data-add-prize>增加奖品</button>':''}
  ${ichiban||(lot&&!auction)?'':`<button type="button" class="secondary" data-remove-lot>移除此${draw?'奖池':'拍品'}</button>`}</fieldset>`;
}

async function activityDialog(templateKey,draft=null){
  if(templateKey==='clearance')return clearanceEditor(draft);
  const ichiban=templateKey==='ichiban';
  const auction=templateKey==='auction';
  const requestKey=key();
  const localStart=Date.now()+8*3600000;
  const localInput=days=>new Date(localStart+days*day).toISOString().slice(0,16);
  const auctionDates=auction?{start:localInput(0),end:localInput(1)}:null;
  const initialKind=auction?'auction':'draw';
  let disposePhotos;
  try{return await formModal(draft?'编辑草稿':ichiban?'使用一番赏模板':auction?'使用拍卖模板':'创建积点活动','先保存草稿并核对规则，再发布。时间均为北京时间。',`
    ${ichiban?'<div class="activity-ichiban-editor-cover"><strong>年末一番赏</strong><span>单奖池必得抽奖</span></div>':''}
    ${auction?'<div class="activity-auction-editor-cover"><strong>积点拍卖</strong><span>每件拍品独立设置出价与参与范围</span></div>':''}
    ${input('title','活动名称','text',draft?.title??(ichiban?'年末一番赏':auction?'积点拍卖':''),'maxlength="120"')}
    ${ichiban||auction||draft?`<input type="hidden" name="kind" value="${esc(draft?.kind||initialKind)}">`:'<label>玩法<select name="kind"><option value="draw">多奖池必得抽奖</option><option value="auction">积点拍卖</option></select></label>'}
    <label>活动介绍<textarea name="description" maxlength="5000">${esc(draft?.description||'')}</textarea></label>
    ${draft||auction?'':`<label>参与范围<select name="scope"><option value="all">全员</option><option value="own">本圈</option><option value="selected">指定多个圈</option></select></label>
    <div data-circle-choices hidden>${(state.options.employee_circles||[]).map(c=>`<label class="activity-check"><input type="checkbox" name="circle_ids" value="${c.id}">${esc(c.name)}</label>`).join('')}</div>`}
    <div class="activity-form-grid">${auction?'':`${dateField('starts_at','开放时间',draft?.starts_at??localInput(0))}${dateField('ends_at','截止及开奖时间',draft?.ends_at??localInput(ichiban?4:1))}`}${dateField('claim_until','领取截止（含宽限期）',draft?.claim_until??localInput(ichiban?11:8))}</div>
    ${input('location','领取地点及联系方式','text',draft?.location||'','maxlength="300"')}
    ${draft?'':'<label>协助人员工号（选填，多个用逗号分隔）<input name="helpers"></label>'}
    <div data-lots>${draft?draft.lots.map(lot=>lotFields(draft.kind,ichiban,lot,draft.ends_at,auctionDates)).join(''):lotFields(initialKind,ichiban,null,null,auctionDates)}</div>${ichiban||(draft&&!auction)?'':`<button type="button" class="secondary" data-add-lot>${auction?'添加拍品':'增加奖池 / 拍品'}</button>`}
    <p class="field-hint">${auction?'成交后违约扣除成交价的 25%，四舍五入到整数积点，退回差额。主办方缺货时全额退回。':`抽奖每次必得一份奖品，按份数限售。工作人员发放后，必须由员工本人手机签字确认；退款由发起人办理。超过领取宽限期后可关闭资格，默认不退点；主办方缺货须退款。${ichiban?'':'拍卖出价成功后不可自行撤价。'}`}</p>`, '保存草稿', {
    lockWhileSubmitting:true,
    onReady(form){
      form.querySelectorAll('[data-original]').forEach(field=>{field.dataset.initial=field.value;});
      if(draft&&!ichiban&&!auction)return;
      disposePhotos=bindPrizePhotos(form);
      const kind=form.elements.kind;
      if(!ichiban&&!auction)kind.onchange=()=>{form.querySelector('[data-lots]').innerHTML=lotFields(kind.value);};
      if(!draft&&!auction)form.elements.scope.onchange=()=>{form.querySelector('[data-circle-choices]').hidden=form.elements.scope.value!=='selected';};
      if(auction){
        form.querySelectorAll('.activity-lot-editor').forEach(syncAuctionTitleSelection);
        form.addEventListener('change',event=>{
          const field=event.target;
          const lot=field.closest('.activity-lot-editor');
          if(field.name==='lot_circle_mode')lot.querySelector('[data-auction-circles]').hidden=field.value==='all';
          if(field.name==='all_titles'){
            lot.querySelectorAll('[name=lot_title]').forEach(choice=>{choice.checked=field.checked;});
            syncAuctionTitleSelection(lot);
          }
          if(field.name==='lot_title')syncAuctionTitleSelection(lot);
        });
      }
      if(ichiban){
        updateIchibanTotals(form);
        form.addEventListener('input',event=>{if(event.target.name==='prize_quantity')updateIchibanTotals(form);});
      }
      form.onclick=event=>{
        const button=event.target.closest('button');if(!button)return;
        if(button.hasAttribute('data-add-lot')){
          const container=form.querySelector('[data-lots]');
          if(auction&&container.children.length>=20){toast('每场最多添加 20 件拍品',true);return;}
          container.insertAdjacentHTML('beforeend',lotFields(kind.value,false,null,null,auctionDates));
          if(auction){syncAuctionTitleSelection(container.lastElementChild);container.lastElementChild.querySelector('[name=price]').focus();}
        }
        if(button.hasAttribute('data-add-prize')){
          const lot=button.closest('.activity-lot-editor');
          if(ichiban&&lot.querySelectorAll('.activity-prize-editor').length>=prizeLimit){toast(`奖池最多可放 ${prizeLimit} 种奖品`,true);return;}
          const group=button.closest('[data-ichiban-tier]');
          const items=(group||lot).querySelector('[data-prizes]');
          items.insertAdjacentHTML('beforeend',group?prizeFields('draw',{name:`${group.dataset.ichibanTier} 档 · `},true):prizeFields());
          items.lastElementChild.querySelector('[name=prize_name]').focus();
          if(ichiban)updateIchibanTotals(form);
        }
        if(button.hasAttribute('data-remove-prize')){
          const lot=button.closest('.activity-lot-editor');
          if(lot.querySelectorAll('.activity-prize-editor').length<=1){toast('奖池至少保留一种奖品',true);return;}
          const group=button.closest('[data-ichiban-tier]');
          button.closest('.activity-prize-editor').remove();
          (group?.querySelector('[data-add-prize]')||lot.querySelector('[data-add-prize],[name=prize_name]'))?.focus();
          if(ichiban)updateIchibanTotals(form);
        }
        if(button.hasAttribute('data-remove-lot')){const parent=form.querySelector('[data-lots]');if(parent.children.length>1)button.closest('fieldset').remove();else toast('至少保留一个奖池或拍品',true);}
      };
    },
    async onSubmit(form){
      const v=name=>form.elements[name].value;
      const date=field=>required(field.value===field.dataset.initial?field.dataset.original:field.value);
      const lots=[...form.querySelectorAll('.activity-lot-editor')].map(lot=>{
        const lv=name=>lot.querySelector(`[name=${name}]`)?.value;
        const savedLot=draft?.lots.find(item=>item.id===Number(lot.dataset.lot));
        const deadline=lot.querySelector('[name=lot_ends_at]');
        const prizes=[...lot.querySelectorAll('.activity-prize-editor')].map(p=>{
          const name=required(p.querySelector('[name=prize_name]').value);
          return {...(p.dataset.prize?{id:Number(p.dataset.prize)}:{}),name:p.dataset.tier?`${p.dataset.tier} 档 · ${name}`:name,
            quantity:v('kind')==='auction'?1:integer(p.querySelector('[name=prize_quantity]').value),description:p.querySelector('[name=prize_description]').value};
        });
        let auctionRules;
        if(auction){
          const titles=[...lot.querySelectorAll('[name=lot_title]:checked')].map(choice=>choice.value);
          if(!titles.length)throw new Error(`请为「${prizes[0].name}」至少选择一个 Title`);
          const scoped=titles.some(title=>title!=='LEAD')&&lv('lot_circle_mode')==='selected';
          const circleIds=scoped?[...lot.querySelectorAll('[name=lot_circle_id]:checked')].map(choice=>Number(choice.value)):[];
          if(scoped&&!circleIds.length)throw new Error(`请为「${prizes[0].name}」至少选择一个景点圈`);
          auctionRules={starts_at:date(lot.querySelector('[name=lot_starts_at]')),circle_ids:circleIds,titles};
        }
        return {...(savedLot?{id:savedLot.id}:{}),...(deadline?{ends_at:date(deadline)}:{}),
          ...(auctionRules?{auction_rules:auctionRules}:{}),name:auction?prizes[0].name:required(lv('lot_name')),price:integer(lv('price')),per_person:v('kind')==='draw'?integer(lv('per_person')):savedLot?.per_person??1,
          step:v('kind')==='auction'?integer(lv('step')):savedLot?.step??1,extend_seconds:v('kind')==='auction'?Number(lv('extend_seconds')):savedLot?.extend_seconds??0,
          prizes};
      });
      const payload={request_key:requestKey,title:required(v('title')),description:v('description'),
        starts_at:auction?lots.map(lot=>lot.auction_rules.starts_at).sort()[0]:date(form.elements.starts_at),
        ends_at:auction?lots.map(lot=>lot.ends_at).sort().at(-1):date(form.elements.ends_at),
        claim_until:date(form.elements.claim_until),location:required(v('location')),lots};
      if(draft){
        payload.revision=draft.draft_revision;
      }else{
        let circles=[];
        if(!auction&&v('scope')==='own'){if(!state.me.attraction_id)throw new Error('当前没有所属圈，请选择其他范围');circles=[state.me.attraction_id];}
        if(!auction&&v('scope')==='selected'){circles=[...form.querySelectorAll('[name=circle_ids]:checked')].map(i=>Number(i.value));if(!circles.length)throw new Error('请选择至少一个圈');}
        Object.assign(payload,{kind:v('kind'),circle_ids:circles,helper_employee_nos:v('helpers').split(/[,，\s]+/).filter(Boolean)});
        if(ichiban||auction)payload.template_key=templateKey;
      }
      const locked=[...form.querySelectorAll('input,select,textarea,button')].map(node=>[node,node.disabled]);locked.forEach(([node])=>{node.disabled=true;});
      try{
        const photos=await uploadPrizePhotos(form);
        [...form.querySelectorAll('.activity-lot-editor')].forEach((lot,i)=>[...lot.querySelectorAll('.activity-prize-editor')].forEach((prize,j)=>{if(photos.has(prize))lots[i].prizes[j].photo_id=photos.get(prize);}));
        await api(draft?`/api/activities/${draft.id}/draft`:'/api/activities',json(draft?'PUT':'POST',payload));
      }finally{locked.forEach(([node,disabled])=>{node.disabled=disabled;});}
      toast('草稿已保存，请核对后发布');
    }
  });}finally{disposePhotos?.();}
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
    host.querySelectorAll('[data-filter]').forEach(b=>b.onclick=()=>{focusedEvent=null;returnToPending=false;filter=b.dataset.filter;page=1;opened.clear();load();});
    host.querySelector('[data-refresh]').onclick=()=>load();
    host.querySelector('[data-my-records]').onclick=()=>host.querySelector('[data-filter=mine]').click();
    host.querySelectorAll('[data-create]').forEach(button=>button.addEventListener('click',async()=>{if(await activityDialog(button.dataset.create)){page=1;await load();}}));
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
    bindRecordControls(root);
  }
  function bindRecordControls(root){
    root.querySelectorAll('[data-record-state]').forEach(b=>b.onclick=()=>{const id=Number(b.dataset.recordEvent),v=recordViews.get(id);v.status=b.dataset.recordState;v.page=1;loadRecords(id);});
    root.querySelectorAll('[data-record-search]').forEach(form=>{
      const id=Number(form.dataset.recordSearch);
      form.elements.keyword.oninput=()=>{recordViews.get(id).draft=form.elements.keyword.value;};
      form.onsubmit=e=>{e.preventDefault();const v=recordViews.get(id);v.keyword=form.elements.keyword.value.trim();v.page=1;loadRecords(id);};
    });
    root.querySelectorAll('[data-page-kind="records"]').forEach(b=>b.onclick=()=>{const id=Number(b.dataset.pageEvent);recordViews.get(id).page=Number(b.dataset.page);loadRecords(id);});
    root.querySelectorAll('[data-action]').forEach(b=>b.onclick=()=>action(b));
  }
  function updateRecords(id){
    const root=host.querySelector(`[data-records-event="${id}"]`),event=details.get(id);if(!root||!event)return;
    const template=document.createElement('template');template.innerHTML=recordsMarkup(event);
    // Keep interactive nodes alive across responses: a refresh between pointerdown
    // and click must not swallow a user's next state or page selection.
    root.querySelectorAll('[data-record-state]').forEach(button=>{
      const next=template.content.querySelector(`[data-record-state="${button.dataset.recordState}"]`);
      button.className=next.className;button.setAttribute('aria-pressed',next.getAttribute('aria-pressed'));
      button.querySelector('span').textContent=next.querySelector('span').textContent;
    });
    root.querySelector('.activity-record-list').replaceWith(template.content.querySelector('.activity-record-list'));
    const oldPages=root.querySelector('.activity-record-pagination'),newPages=template.content.querySelector('.activity-record-pagination');
    if(oldPages.querySelector('nav')&&newPages.querySelector('nav')){
      const buttons=[...newPages.querySelectorAll('button')];
      oldPages.querySelectorAll('button').forEach((button,i)=>{button.disabled=buttons[i].disabled;button.dataset.page=buttons[i].dataset.page;});
      oldPages.querySelector('span').textContent=newPages.querySelector('span').textContent;
    }else oldPages.replaceChildren(...newPages.childNodes);
    bindRecordControls(root);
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
    return `${cardStart}
      <div class="activity-event-body">${event.description?`<p class="activity-copy">${esc(event.description)}</p>`:''}${auction?`<p class="activity-auction-claim"><strong>成交领取</strong> ${stamp(event.claim_until)} 前，${esc(event.location)}</p>`:ichiban?'':`<p class="field-hint">开放 ${stamp(event.starts_at)} · 原定截止 ${stamp(event.ends_at)}<br>领取截止（含宽限期）${stamp(event.claim_until)} · ${esc(event.location)}</p>
      <p class="field-hint">${event.kind==='draw'?'每次参与必得一份随机奖品，按库存限售。':'出价成功不可自行撤回；被超价立即解冻，成交后扣点。'}待领取逾期可关闭；已发放须由员工本人签字，不能自动算完成。缺货由发起人退款。</p>`}
      ${event.summary?`<div class="activity-summary"><span>参与 / 成交 <b>${event.summary.records}</b> 笔</span><span>净消耗 <b>${event.summary.net_used}</b> 点</span><span>已退回 <b>${event.summary.refunded}</b> 点</span><span>冻结 <b>${event.summary.frozen}</b> 点</span><span>待领取 <b>${event.summary.ready}</b> 份</span><span>待签收 <b>${event.summary.issued||0}</b> 份</span><span>签收异常 <b>${event.summary.disputed||0}</b> 份</span><span>已签收 <b>${event.summary.claimed}</b> 份</span></div>`:''}
      ${event.owner&&event.state!=='draft'?`<div class="activity-actions"><a class="secondary activity-export" data-activity-export href="${esc(portalPath('/api/activities/'+event.id+'/export'))}">导出核销Excel</a></div>`:''}
      ${event.owner?`<div class="activity-actions">${event.state==='draft'?`${event.draft_revision?`<button type="button" class="secondary" data-action="edit-draft" data-event="${event.id}">编辑草稿</button>`:''}<button type="button" class="primary" data-action="publish" data-event="${event.id}">核对并发布</button>`:''}${['draft','published'].includes(event.state)?`<button type="button" class="secondary" data-action="cancel-event" data-event="${event.id}">取消整场</button>`:''}${event.state==='published'?`<button type="button" class="secondary" data-action="complete" data-event="${event.id}">办理结案</button>`:''}</div>`:''}
      <div class="activity-lots">${event.lots.map(lot=>lotMarkup(event,lot,funds)).join('')}</div>${event.manager?recordsMarkup(event):''}</div></details>`;
  }
  function awardMarkup(event,a){
    const auction=event.template_key==='auction';
    return `<article class="activity-award"><div><b>凭证 #${a.id} · ${esc(a.prize||'等待开奖')}</b><small>${event.manager?`${esc(a.employee_name)} · ${esc(a.employee_no)} · `:''}${a.cost}积点 · ${esc(labels[a.state])}${a.overdue?'（已过领取期限）':''}${a.reason?' · '+esc(a.reason):''}</small>${a.issued_at?`<small>发放：${esc(a.issued_name)} · ${stamp(a.issued_at)}</small>`:''}</div>
    ${a.state==='defaulted'?`<p class="field-hint">扣除 ${a.penalty} 积点，退回 ${a.refund} 积点。</p>`:''}
    ${auction&&!event.manager&&a.state==='ready'?`<button type="button" class="secondary" data-action="auction-default" data-award="${a.id}">放弃成交</button>`:''}
    ${a.evidence_problem?`<p class="error" role="alert">${esc(a.evidence_problem)}</p>`:''}
    ${a.receipt_id?`<button type="button" class="secondary" data-action="view_receipt" data-receipt="${esc(a.receipt_id)}">查看本人签收档案</button>`:''}
    ${!event.manager&&a.state==='issued'?`<div class="activity-actions"><button type="button" class="primary" data-action="sign" data-award="${a.id}">本人签字确认领取</button><button type="button" class="secondary" data-action="dispute" data-award="${a.id}">未收到 / 奖品有误</button></div>`:''}
    ${event.owner&&['claimed','expired'].includes(a.state)?`<button type="button" class="secondary" data-action="correct" data-award="${a.id}">纠正旧核销 / 误关闭</button>`:''}
    ${event.manager&&a.state==='ready'?`<div class="activity-actions"><button type="button" class="primary" data-action="issue" data-award="${a.id}">已发放，等待本人签收</button>${event.owner?`<button type="button" class="secondary" data-action="refund" data-award="${a.id}">缺货退款</button>`:''}${a.overdue?`<button type="button" class="secondary" data-action="expire" data-award="${a.id}">${auction?'确认逾期违约':'逾期关闭'}</button>`:''}</div>`:''}
    ${event.owner&&['issued','disputed'].includes(a.state)?`<div class="activity-actions"><button type="button" class="secondary" data-action="recall" data-award="${a.id}">核实后撤回发放</button>${a.state==='disputed'?`<button type="button" class="secondary" data-action="request_sign" data-award="${a.id}">问题解决，请本人签收</button>`:''}</div>`:''}
    ${event.owner&&['issued','disputed','signed'].includes(a.state)?`<button type="button" class="secondary" data-action="return_refund" data-award="${a.id}">核实交付后退款</button>`:''}
    </article>`;
  }
  function recordsMarkup(event){
    const v=recordViews.get(event.id);
    if(!v)return '<p class="field-hint">正在加载领取记录…</p>';
    const r=v.data,counts=r?.counts||{};
    const statuses=['ready','issued','disputed','signed','claimed','refunded','pending','expired',...(event.template_key==='auction'?['defaulted']:[]),'all'];
    return `<section class="activity-awards activity-records" data-records-event="${event.id}" aria-label="领取核销记录"><header><h3>领取核销</h3><span class="field-hint">按凭证核对，一份一笔</span></header><form class="activity-record-search" data-record-search="${event.id}"><label>查找记录<input name="keyword" value="${esc(v.draft??v.keyword)}" placeholder="凭证号 / 姓名 / 工号" maxlength="80"></label><button class="secondary" type="submit">搜索记录</button></form><div class="activity-state-tabs" aria-label="领取状态">${statuses.map(s=>`<button type="button" class="${v.status===s?'primary':'secondary'}" data-record-state="${s}" data-record-event="${event.id}" aria-pressed="${v.status===s}">${s==='all'?'全部':labels[s]} <span>${s==='all'?Object.values(counts).reduce((a,b)=>a+b,0):counts[s]||0}</span></button>`).join('')}</div><div class="activity-record-list" aria-live="polite">${v.loading?'<p class="empty">正在查询记录…</p>':v.error?`<p class="error" role="alert">${esc(v.error)}，请点击状态或搜索重试。</p>`:r?.items.length?r.items.map(a=>awardMarkup(event,a)).join(''):'<p class="empty">当前条件下暂无记录</p>'}</div><div class="activity-record-pagination">${r?pager(v.page,r.total,r.page_size,'records',event.id):''}</div></section>`;
  }
  async function loadRecords(id,repaint=true){
    const v=recordViews.get(id)||{status:'ready',keyword:'',page:1,token:0};recordViews.set(id,v);
    const token=++v.token,generation=sequence;v.loading=true;v.error='';if(repaint)updateRecords(id);
    try{const r=await api(`/api/activities/${id}/records?`+new URLSearchParams({status:v.status,keyword:v.keyword,page:v.page}));if(!active()||v.token!==token||generation!==sequence)return;v.data=r;if(v.page>1&&!r.items.length){v.page=Math.max(1,Math.ceil(r.total/r.page_size));return await loadRecords(id,repaint);}}
    catch(e){if(!active()||v.token!==token||generation!==sequence)return;v.error=e.message;}
    finally{if(active()&&v.token===token&&generation===sequence){v.loading=false;if(repaint)updateRecords(id);}}
  }
  async function loadDetail(id){
    const generation=sequence,token={};detailLoads.set(id,token);
    const history=filter==='mine'||filter==='sign'||focusedEvent===id;
    try{const event=await api(`/api/activities/${id}${history?'?history=true':''}`);if(!active()||generation!==sequence||detailLoads.get(id)!==token)return;details.set(id,event);if(event.manager&&event.template_key!=='clearance')await loadRecords(id,false);if(active()&&generation===sequence){
      const node=host.querySelector(`details[data-event="${id}"]`);if(!node)return;
      const template=document.createElement('template');template.innerHTML=eventMarkup(event,data.balance,node.open);
      const oldRecords=node.querySelector('.activity-records'),nextBody=template.content.querySelector('.activity-event-body');
      const focus=oldRecords?.contains(document.activeElement)?document.activeElement:null;
      if(oldRecords&&nextBody.querySelector('.activity-records'))nextBody.querySelector('.activity-records').replaceWith(oldRecords);
      if(node.contains(glassTarget))clearCoverGlass();
      node.querySelector('summary').innerHTML=template.content.querySelector('summary').innerHTML;
      syncCoverGlass();
      node.querySelector('.activity-event-body').replaceWith(nextBody);
      if(oldRecords){updateRecords(id);focus?.focus();}
      bindEventControls(node);
      if(event.template_key==='clearance'){
        const preferPickup=filter==='sign'||returnToPending||Boolean(focusedEvent&&event.lots.some(l=>l.awards.length));
        mountClearance(nextBody,event,data.balance,clearanceViews,action,load,preferPickup,()=>{
          if(active())host.querySelector('.activity-wallet').innerHTML=walletMarkup(data.balance);
        });
      }
    }}
    catch(e){if(active()&&generation===sequence&&detailLoads.get(id)===token&&e.name!=='AbortError')toast(e.message,true);}
    finally{if(detailLoads.get(id)===token)detailLoads.delete(id);}
  }
  function lotAction(event,lot,funds){
    const draw=event.kind==='draw';
    const auction=event.template_key==='auction';
    const startsAt=lot.auction_rules?.starts_at||event.starts_at;
    const isOpen=event.state==='published'&&lot.state==='open'&&event.server_time>=startsAt&&event.server_time<lot.ends_at;
    const minimum=lot.highest_price?lot.highest_price+lot.step:lot.price;
    const canPay=draw?funds.available>=lot.price:funds.available>=0&&funds.available+(lot.leading?lot.highest_price:0)>=minimum;
    const shortfall=Math.max(0,(draw?lot.price:minimum)-(funds.available+(!draw&&lot.leading?lot.highest_price:0)));
    const inScope=auction?lot.in_scope:event.in_scope;
    const reason=!isOpen?(lot.state==='open'?'未开放或已截止':auction&&lot.state==='settled'?'已成交':labels[lot.state]):event.manager?'管理人员不参与本人管理的活动':!data.eligible?'当前身份不能消费积点':!inScope?'当前不在参与范围':draw&&lot.remaining<=0?'已售完':draw&&lot.my_count>=lot.per_person?'已达到参与上限':!canPay?`可用积点不足，还差${shortfall}点`:'';
    const joinLabel=event.template_key==='ichiban'?'报名抽奖':'消耗积点参与';
    return {label:reason||(draw?joinLabel:'我要出价'),disabled:Boolean(reason)};
  }
  function lotMarkup(event,lot,funds){
    const draw=event.kind==='draw';
    const ichiban=event.template_key==='ichiban';
    const auction=event.template_key==='auction';
    const rules=lot.auction_rules;
    const startsAt=rules?.starts_at||event.starts_at;
    const isOpen=event.state==='published'&&lot.state==='open'&&event.server_time>=startsAt&&event.server_time<lot.ends_at;
    const minimum=lot.highest_price?lot.highest_price+lot.step:lot.price;
    const status=lotAction(event,lot,funds);
    const actions=`<div class="activity-actions"><button type="button" class="primary" data-action="${draw?'join':'bid'}" data-lot="${lot.id}" ${status.disabled?'disabled':''}>${esc(status.label)}</button>${event.owner&&lot.state==='open'&&!ichiban&&(!auction||event.state!=='draft')?`<button type="button" class="secondary" data-action="cancel" data-lot="${lot.id}">取消此${draw?'奖池':'拍品'}</button>`:''}</div>`;
    const total=ichiban?lot.prizes.reduce((sum,prize)=>sum+prize.quantity,0):0;
    const prize=lot.prizes[0];
    const auctionScope=auction?[
      rules.titles.includes('LEAD')?'LEAD 及以上跨圈':null,
      rules.titles.some(title=>title!=='LEAD')?`${circleLabel(rules.circle_ids)||'全部景点圈'}：${auctionTitles.filter(title=>title!=='LEAD'&&rules.titles.includes(title)).join('、')}`:null
    ].filter(Boolean).join('。'):'';
    return `<section class="activity-lot${ichiban?' activity-ichiban-lot':auction?' activity-auction-lot':''}" ${auction?`data-auction-lot="${lot.id}"`:''}>${auction?`
      <div class="activity-auction-lot-heading"><h3>${esc(lot.name)}</h3><span data-auction-leading ${lot.leading&&lot.state==='open'?'':'hidden'}>你的出价领先</span></div>
      ${prizePhotoMarkup(prize)}${prize.description?`<p class="activity-copy">${esc(prize.description)}</p>`:''}
      <dl class="activity-auction-facts">
        <div><dt data-auction-price-label>${auctionPriceLabel(lot)}</dt><dd><span data-auction-price>${lot.highest_price||lot.price}</span> <small>积点</small></dd></div>
        <div><dt>最低加价</dt><dd>${lot.step} <small>积点</small></dd></div>
      </dl>
      <p class="activity-auction-dates"><span>开拍 ${esc(stamp(startsAt))}</span><span data-auction-end>截止 ${esc(stamp(lot.ends_at))}</span></p>
      <p class="field-hint">${esc(auctionScope)}${lot.extend_seconds?'。末分钟出价顺延 1 分钟。':''}</p>
      ${actions}`:ichiban?`
      <div class="activity-ichiban-entry">
        <dl class="activity-ichiban-facts">
          <div><dt>每次消耗</dt><dd>${lot.price} <small>积点</small></dd></div>
          <div><dt>${isOpen?'剩余名额':'奖品总数'}</dt><dd>${isOpen?Math.max(0,lot.remaining):total} <small>份</small></dd></div>
          <div><dt>每人最多</dt><dd>${lot.per_person} <small>次</small></dd></div>
        </dl>
        ${actions}
      </div>
      <p class="activity-ichiban-schedule">${esc(stamp(event.starts_at))} 开放，${esc(stamp(lot.ends_at))} 统一开奖</p>
      <h3>${esc(lot.name)}</h3><ul class="activity-ichiban-prizes">${[...ichibanPrizeGroups(lot.prizes).values()].flat().map(ichibanPrizeMarkup).join('')}</ul>
      <p class="field-hint">领取截止 ${esc(stamp(event.claim_until))}，领取地点及联系方式：${esc(event.location)}<br>领取时由本人签收，逾期可关闭资格。主办方缺货时退回积点。</p>`:`
      <div class="activity-lot-title"><h3>${esc(lot.name)}</h3><strong>${draw?lot.price:lot.state==='settled'?lot.highest_price:minimum}<small> ${draw?'积点 / 次':lot.state==='settled'?'积点成交':'积点起出价'}</small></strong></div>
      <ul class="activity-prizes">${lot.prizes.map(p=>`<li>${prizePhotoMarkup(p)}<b>${esc(p.name)}</b> × ${p.quantity}${p.description?`<span>${esc(p.description)}</span>`:''}</li>`).join('')}</ul>
      <p class="field-hint">${draw?`剩余 ${Math.max(0,lot.remaining)} 份 · 每人限 ${lot.per_person} 次 · 你已参与 ${lot.my_count} 次`:`当前最高 ${lot.highest_price||'暂无'} · 最低加价 ${lot.step} 点${lot.leading?' · 你当前领先':''}`}<br>${draw?'开奖':'竞拍截止'} ${stamp(lot.ends_at)}${!draw?` · ${lot.extend_seconds?'最后1分钟出价自动顺延1分钟':'不自动延时'}`:''}</p>
      ${actions}`}
      ${lot.awards.length?`<div class="activity-awards"><h4>${event.manager?'参与及发奖记录':'我的号码与奖品'}</h4>${lot.awards.map(a=>awardMarkup(event,a)).join('')}</div>`:''}
      ${!draw&&lot.bids.length?`<details class="activity-bids"><summary>${event.manager?'最近竞价记录':'我的最近出价'}</summary>${lot.bids.map(b=>`<p>${esc(b.employee_name||'我')} · ${b.amount} 积点 · ${stamp(b.at)}</p>`).join('')}</details>`:''}</section>`;
  }
  async function action(button){
    const type=button.dataset.action;
    if(type==='view_receipt'){try{await viewActivityReceipt(button.dataset.receipt);}catch(e){if(active()&&e.name!=='AbortError')toast(e.message,true);}return;}
    if(type==='sign'){try{if(await signActivityAward(Number(button.dataset.award))&&active())await load();}catch(e){if(active()&&e.name!=='AbortError')toast(e.message,true);}return;}
    const awardId=Number(button.dataset.award);
    const event=[...details.values()].find(e=>e.id===Number(button.dataset.event)||e.lots.some(l=>l.id===Number(button.dataset.lot)||l.awards.some(a=>a.id===awardId))||recordViews.get(e.id)?.data?.items.some(a=>a.id===awardId));
    if(type==='edit-draft'){
      button.disabled=true;
      try{
        const draft=await api(`/api/activities/${button.dataset.event}`);
        if(!active())return;
        if(draft.draft_revision)await activityDialog(draft.template_key,draft);
        else toast('此活动已无法编辑，请核对当前状态',true);
        if(active())await load();
      }catch(error){if(active()&&error.name!=='AbortError')toast(error.message,true);}
      finally{button.disabled=false;}
      return;
    }
    const award=recordViews.get(event?.id)?.data?.items.find(a=>a.id===awardId)||event?.lots.flatMap(l=>l.awards).find(a=>a.id===awardId);
    const lot=event?.lots.find(l=>l.id===Number(button.dataset.lot)||l.id===award?.lot_id||l.awards.some(a=>a.id===awardId));
    const requestKey=key();
    const auction=event?.template_key==='auction';
    const firstBid=type==='bid'&&auction&&!lot.has_bid;
    let path,body='',title=button.textContent,subtitle='',confirm='确认';
    if(type==='join'){
      path=`lots/${lot.id}/join`;confirm='确认消耗积点';
      if(event.template_key==='ichiban'){
        subtitle=`报名将消耗 ${lot.price} 积点。开奖后，你将获得一份随机奖品。`;
      }else{
        body=input('count','参与次数','number',1,`min="1" max="${Math.min(lot.remaining,lot.per_person-lot.my_count,Math.floor(data.balance.available/lot.price))}"`);
        subtitle=`${esc(lot.name)}：每次${lot.price}积点，每次必得一份奖品。`;
        body+='<p data-cost class="field-hint"></p>';
      }
    }else if(type==='bid'){
      const minimum=lot.highest_price?lot.highest_price+lot.step:lot.price;
      path=`lots/${lot.id}/bid`;
      body=input('amount','本次出价积点','number',minimum,`min="${minimum}" max="1000000000"`);
      subtitle='出价领先时冻结对应积点，被超价后释放，成交后扣点。出价不可自行撤回。';confirm='确认出价并冻结';
      if(firstBid){
        title=`首次出价 · ${lot.name}`;
        body+=`<div class="activity-auction-warning"><strong>成交违约扣除 25%</strong><p>成交后放弃或确认逾期违约，将按最终成交价的 25% 四舍五入扣除，退回差额。</p><p data-default-preview aria-live="polite"></p></div>
          <label class="receipt-confirm"><input type="checkbox" name="accepted_default_terms">我已了解本拍品的成交和违约规则</label>`;
      }
    }else if(type==='auction-default'){
      path=`awards/${award.id}/auction-default`;
      subtitle=`「${esc(award.prize)}」成交价 ${award.cost} 积点。确认放弃将扣除 ${defaultPenalty(award.cost)} 积点，退回 ${award.cost-defaultPenalty(award.cost)} 积点。`;
      body=input('reason','放弃原因')+'<label class="receipt-confirm"><input type="checkbox" name="accepted_default">我确认放弃这件拍品并接受上述扣点</label>';
      confirm='确认放弃并处理积点';
    }else if(['issue','refund','expire','correct','recall','request_sign','return_refund','dispute'].includes(type)){
      path=`awards/${award.id}/${type==='dispute'?'dispute':'fulfill'}`;subtitle=`凭证 #${award.id} · ${esc(award.employee_name||'')} · ${esc(award.employee_no||'')} · ${esc(award.prize)} · ${award.cost}积点`;
      body=input('reason',type==='issue'?'发放备注':'处理原因','text',type==='issue'?'奖品已交付，等待员工本人签收':'');
      if(type==='issue')body+='<p class="field-hint">请实际交付后确认。此操作不会完成核销，仍需员工本人手机签字。</p>';
      if(['recall','return_refund'].includes(type))body+='<label class="receipt-confirm"><input type="checkbox" name="verified_return">已核实奖品未交付，或实物已收回</label>';
      if(type==='return_refund')body+=`<p class="field-hint">将退回${award.cost}积点；原签名和档案永久保留，不能删除或覆盖。</p>`;
      if(type==='refund')body+=`<p class="field-hint">将退回该次实际消耗的${award.cost}积点。该奖品不能再核销，库存不会自动重新出售。</p>`;
      if(type==='expire'&&auction)body+=`<p class="activity-auction-warning">确认逾期违约将扣除 ${defaultPenalty(award.cost)} 积点，退回 ${award.cost-defaultPenalty(award.cost)} 积点。</p>`;
    }else if(type==='cancel'||type==='cancel-event'){
      path=type==='cancel'?`lots/${lot.id}/cancel`:`${event.id}/cancel`;body=input('reason','取消原因');subtitle='仅限尚未开奖或成交部分。抽奖退回参与积点，拍卖释放冻结积点。';
    }else{
      path=`${event.id}/${type}`;subtitle=type==='publish'?'请核对参与范围、奖品库存、时间和规则。发布后不能修改核心交易规则。':'待领取等事项全部处理完毕后才能结案。';
    }
    const success=await formModal(title,subtitle,body,confirm,{lockWhileSubmitting:true,
      onReady(form){
        const cost=form.querySelector('[data-cost]');
        if(cost){const update=()=>{cost.textContent=`本次消耗 ${(Number(form.elements.count.value)||0)*lot.price} 积点；获得对应数量的奖品。`;};form.elements.count.oninput=update;update();}
        if(firstBid){
          const amount=form.elements.amount;
          const preview=form.querySelector('[data-default-preview]');
          const update=()=>{preview.textContent=amount.validity.valid?`若按当前出价成交，违约将扣除 ${defaultPenalty(amount.valueAsNumber)} 积点。`:'';};
          amount.addEventListener('input',update);update();
        }
        const acceptance=form.elements.accepted_default_terms||form.elements.accepted_default;
        if(acceptance){
          const submit=form.querySelector('[type=submit]');
          const sync=()=>{submit.disabled=!acceptance.checked;};
          acceptance.addEventListener('change',sync);sync();
        }
      },
      async onSubmit(form){const payload={request_key:requestKey};if(type==='join')payload.count=event.template_key==='ichiban'?1:integer(form.elements.count.value);if(type==='bid')payload.amount=integer(form.elements.amount.value);
        if(firstBid){if(!form.elements.accepted_default_terms.checked)throw new Error('请先确认这件拍品的违约规则');payload.accepted_default_terms=true;}
        if(type==='auction-default'){if(!form.elements.accepted_default.checked)throw new Error('请确认放弃成交和违约积点');payload.accepted=true;}
        if(type==='publish'&&event.draft_revision)payload.revision=event.draft_revision;
        if(form.elements.verified_return){if(!form.elements.verified_return.checked)throw new Error('请先核实奖品交付或收回情况');payload.verified_return=true;}if(form.elements.reason)payload.reason=required(form.elements.reason.value);if(['issue','refund','expire','correct','recall','request_sign','return_refund','dispute'].includes(type)&&type!=='dispute')payload.action=type;
        await api('/api/activities/'+path,json('POST',payload));toast('操作已完成');}
    });
    if(success&&active())await load();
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
        const nav=host.querySelector('nav[aria-label="活动分页"]');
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
    const action=lotAction(event,lot,data.balance);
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
        if(changed)refreshClearance(card,event,data.balance,clearanceViews);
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
      if(e?.template_key==='clearance')tickClearance(host.querySelector(`details[data-event="${id}"][open]`),e);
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
