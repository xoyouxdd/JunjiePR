import { api, json } from './api.js';
import { esc, portalPath } from './format.js';
import { deferredModule } from './context.js';
import { formModal } from './dialogs.js';
import { toast } from './toast.js';
import { newSubmissionKey as key } from './submission.js';

const loadSignature=deferredModule('activity-signature',()=>import('./activity-signature.js'));
const defaultPenalty=amount=>Math.floor((amount+2)/4);
function prizePhotoMarkup(prize){
  if(!prize.photo_url)return '';
  const name=esc(prize.name);
  return `<button type="button" class="activity-prize-photo" data-prize-photo-view data-photo-name="${name}" data-photo-url="${esc(prize.photo_url)}" aria-label="查看${name}照片"><img src="${esc(portalPath(prize.photo_url))}" alt="${name}" loading="lazy" decoding="async"></button>`;
}


// One controller per mounted activity page. Only the module is shared between
// visits. Read the latest eligibility and balance after every list refresh.
export function activityDetails({
  host,active,load,loadRecords,recordViews,details,currentData,pager,labels,stamp,
  auctionPriceLabel,circleLabel,auctionTitles,ichibanPrizeParts,ichibanPrizeGroups,
  input,integer,required,activityDialog,warmEditor
}){
  function ichibanPrizeMarkup(prize){
    const [tier,name]=ichibanPrizeParts(prize.name);
    return `<li class="activity-ichiban-prize" data-tier="${tier}">
      ${tier?`<span class="activity-ichiban-tier">${tier} 档</span>`:''}
      <div><strong>${esc(name)}</strong>${prize.description?`<p>${esc(prize.description)}</p>`:''}${prizePhotoMarkup(prize)}</div>
      <span class="activity-ichiban-quantity">${prize.quantity} 份</span>
    </li>`;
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

  function detailCard(cardStart,event,funds,ichiban,auction){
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
  function lotAction(event,lot,funds){
    const draw=event.kind==='draw';
    const auction=event.template_key==='auction';
    const startsAt=lot.auction_rules?.starts_at||event.starts_at;
    const isOpen=event.state==='published'&&lot.state==='open'&&event.server_time>=startsAt&&event.server_time<lot.ends_at;
    const minimum=lot.highest_price?lot.highest_price+lot.step:lot.price;
    const canPay=draw?funds.available>=lot.price:funds.available>=0&&funds.available+(lot.leading?lot.highest_price:0)>=minimum;
    const shortfall=Math.max(0,(draw?lot.price:minimum)-(funds.available+(!draw&&lot.leading?lot.highest_price:0)));
    const inScope=auction?lot.in_scope:event.in_scope;
    const reason=!isOpen?(lot.state==='open'?'未开放或已截止':auction&&lot.state==='settled'?'已成交':labels[lot.state]):event.manager?'管理人员不参与本人管理的活动':!currentData().eligible?'当前身份不能消费积点':!inScope?'当前不在参与范围':draw&&lot.remaining<=0?'已售完':draw&&lot.my_count>=lot.per_person?'已达到参与上限':!canPay?`可用积点不足，还差${shortfall}点`:'';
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
    if(type==='view_receipt'||type==='sign'){
      if(button.disabled)return;
      button.disabled=true;
      try{
        const {viewActivityReceipt,signActivityAward}=await loadSignature();
        if(!active()||!button.isConnected)return;
        if(type==='view_receipt')await viewActivityReceipt(button.dataset.receipt);
        else if(await signActivityAward(Number(button.dataset.award))&&active())await load();
      }catch(e){if(active()&&e.name!=='AbortError')toast(e.message,true);}
      finally{button.disabled=false;}
      return;
    }
    const awardId=Number(button.dataset.award);
    const event=[...details.values()].find(e=>e.id===Number(button.dataset.event)||e.lots.some(l=>l.id===Number(button.dataset.lot)||l.awards.some(a=>a.id===awardId))||recordViews.get(e.id)?.data?.items.some(a=>a.id===awardId));
    if(type==='edit-draft'){
      if(button.disabled)return;
      button.disabled=true;
      try{
        // The detail read remains mandatory. Never reuse a previous revision.
        if(event?.draft_revision&&event.owner&&event.template_key!=='clearance')warmEditor();
        const draft=await api(`/api/activities/${button.dataset.event}`);
        if(!active())return;
        if(draft.draft_revision)await activityDialog(active,draft.template_key,draft);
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
        body=input('count','参与次数','number',1,`min="1" max="${Math.min(lot.remaining,lot.per_person-lot.my_count,Math.floor(currentData().balance.available/lot.price))}"`);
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

  return {detailCard,bindRecordControls,updateRecords,lotAction,action};
}
