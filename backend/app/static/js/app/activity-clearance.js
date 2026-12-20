import { api, json } from './api.js';
import { esc, portalPath } from './format.js';
import { formModal, noticeModal } from './dialogs.js';
import { toast } from './toast.js';
import { newSubmissionKey as key } from './submission.js';
import { editHelpers, relist, zones } from './clearance-editor.js';
import { signActivityAward } from './activity-signature.js';

const time=t=>String(t).replace('T',' ').slice(5,16);
const lotNo=l=>String(l.auction_rules.number).padStart(2,'0')+'号';
const minimum=l=>l.highest_price?l.highest_price+1:l.price;
const button=(what,label,style='secondary',extra='')=>`<button type="button" class="${style}" data-cs="${what}" ${extra}>${label}</button>`;
const action=(what,label,attr)=>`<button type="button" class="secondary" data-action="${what}" ${attr}>${label}</button>`;
const stage={draft:'草稿',published:'已发布',completed:'已结案',cancelled:'已取消'};
const statuses={ready:'待发放',issued:'待本人签收',signed:'已签收',disputed:'签收异常',expired:'逾期关闭',refunded:'已退款'};
const labels={open:'竞拍中',settled:'已成交',unsold:'流拍',cancelled:'已取消'};
const rules=`<div class="cs-rules"><p>仅热力追踪本圈 CM、TR、Intern、TA LEAD、LEAD、TA GSM 可参拍。发起人及已担任本场协办人的员工不能竞拍。</p>
  <p>四区同时开拍，分区截止。同款逐件竞价，最多同时领先一件、成交一件，重拍也限购。不同款可同时参与。</p>
  <p>按起拍价或更高金额出价，每次至少加 1 积点。同价先提交成功者领先，只公开价格。领先锁点，加价只补差额，被超价立即解锁。</p>
  <p>每件最后 60 秒内收到有效出价时，倒计时恢复到 60 秒。截止后最高价成交，自动扣点。</p>
  <strong>出价不可撤回。成交后不可放弃，逾期未领不退积点。主办方缺货全额退回该件积点。</strong></div>`;

function viewFor(map,e){
  if(!map.has(e.id))map.set(e.id,{
    zone:-1,filter:0,expanded:new Set(),pages:new Map(),keyword:'',excluded:new Set(),
    pickup:!e.owner&&e.manager,claimFilter:'ready',held:new Map(),alerts:new Map(),closest:false
  });
  return map.get(e.id);
}

// Use Shanghai server time, then a monotonic clock between network snapshots.
const clocks=new WeakMap();
function syncTime(e){
  clocks.set(e,{start:performance.now(),server:Date.parse(e.server_time+'+08:00')});
}
function instant(e){
  const clock=clocks.get(e);
  return clock?clock.server+performance.now()-clock.start:Date.parse(e.server_time+'+08:00');
}
function active(e,l){
  const now=instant(e);
  return e.state==='published'&&l.state==='open'&&Date.parse(e.starts_at+'+08:00')<=now&&now<Date.parse(l.ends_at+'+08:00');
}
function clockLabel(e,l){
  if(!l||l.state!=='open'||e.state!=='published')return '';
  const r=l.auction_rules,extended=l.ends_at>(r.relist_end||e.deadlines[r.zone]);
  return `<span class="cs-clock" data-clock="${l.ends_at}" data-extra="${extended}"></span>`;
}
export function tickClearance(root,e){
  if(!root||e.state!=='published')return;
  const now=instant(e),opens=Date.parse(e.starts_at+'+08:00');
  for(const el of root.querySelectorAll('[data-clock]')){
    const before=now<opens;
    const secs=Math.max(0,Math.ceil((Date.parse(el.dataset.clock+'+08:00')-now)/1000));
    const pad=n=>String(n).padStart(2,'0');
    const left=secs<=300?pad(Math.floor(secs/60))+':'+pad(secs%60):
      (secs>=3600?Math.floor(secs/3600)+' 小时 ':'')+Math.floor(secs/60)%60+' 分钟';
    const text=before?'尚未开拍':!secs?'截止，等待结算':(el.dataset.extra==='true'?'已延时 ':'剩余 ')+left;
    if(el.textContent!==text)el.textContent=text;
    const level=before||!secs||secs>300?'normal':secs<=60?'last':'soon';
    if(el.dataset.level!==level)el.dataset.level=level;
    if(!secs)el.closest('.cs-product-copy,.cs-number-row')?.querySelectorAll('[data-cs^="bid:"]').forEach(b=>b.disabled=true);
  }
}

function groupInfo(e,funds,v){
  const byId=new Map();
  for(const l of e.lots){
    const group=l.auction_rules.group;
    if(!byId.has(group))byId.set(group,[]);
    byId.get(group).push(l);
  }
  return [...byId].map(([id,all])=>{
    const lead=all.find(l=>l.leading&&l.state==='open');
    const won=all.find(l=>l.leading&&l.state==='settled');
    const open=all.filter(l=>active(e,l));
    const outbid=!lead&&!won&&open.some(l=>l.has_bid&&!l.leading);
    const free=e.in_scope&&!won&&!lead?open.filter(l=>minimum(l)<=funds.available):[];
    const cheapest=open.reduce((a,l)=>!a||minimum(l)<minimum(a)?l:a,null);
    const closest=free.reduce((a,l)=>!a||minimum(l)>minimum(a)?l:a,null);
    const target=lead||(v.closest&&v.filter===1?closest:cheapest);
    const canPay=target&&active(e,target)&&!won&&e.in_scope&&minimum(target)<=funds.available+(lead?.highest_price||0);
    const untouched=all.filter(l=>l.state==='open'&&!l.highest_price);
    return {id,all,lead,won,open,outbid,cheapest,closest,target,canPay,free,untouched};
  });
}

function trackOutbid(e,v,funds){
  const held=new Map();
  let released=0;
  for(const l of e.lots){
    if(l.state==='open'&&l.leading)held.set(l.id,l.highest_price);
    if(v.held.has(l.id)&&l.has_bid&&!l.leading&&l.highest_price>v.held.get(l.id)&&l.state!=='cancelled'){
      v.alerts.set(l.id,{amount:l.my_bid||v.held.get(l.id),name:l.name});
      released+=l.my_bid||v.held.get(l.id);
    }
    if(l.leading)v.alerts.delete(l.id);
  }
  v.held=held;
  if(released&&!e.manager)toast(`出价已被超过，解锁 ${released} 积点，当前可用 ${funds.available} 积点`,false,4200,'warn');
}
function feedback(e,funds,v){
  if(e.manager||!v.alerts.size)return '';
  const entries=[...v.alerts], [id,last]=entries.at(-1);
  const total=entries.reduce((sum,[,a])=>sum+a.amount,0);
  const group=e.lots.find(l=>l.id===id)?.auction_rules.group;
  const again=e.in_scope&&e.lots.some(l=>l.auction_rules.group===group&&active(e,l))
    &&!e.lots.some(l=>l.auction_rules.group===group&&l.leading&&['open','settled'].includes(l.state));
  return `<aside class="cs-notice" role="status"><b>${esc(last.name)}${entries.length>1?' 等 '+entries.length+' 件':''}已被超价</b>
    <span>已解锁 ${total} 积点，当前可用 ${funds.available} 积点。</span>
    <div class="cs-row">${again?button('retry:'+group,'重新竞拍','primary'):''}${button('other','查看其他物品')}${button('dismiss','知道了','cs-link')}</div></aside>`;
}
function dashboard(e){
  const s=e.summary;
  if(!s)return '';
  const unbid=e.lots.filter(l=>l.state==='open'&&!l.highest_price).length;
  const locked=e.lots.reduce((n,l)=>n+(l.state==='open'?l.highest_price:0),0);
  const net=s.net_used,base=s.opening_points;
  const meter=(label,n,cls)=>`<div class="cs-meter ${cls}"><div><span>${label}</span><b>${base?(n*100/base).toFixed(1)+'%':'—'}</b></div>
    <progress aria-label="${label}" max="${base||1}" value="${base?Math.min(n,base):0}"></progress></div>`;
  return `<div class="cs-summary">
    <div class="cs-row cs-between"><strong>${e.lots.length} 件 · ${s.participants} 人参拍 · 成交 ${s.records} 件 · 流拍 ${e.lots.filter(l=>l.state==='unsold').length} 件</strong>
    ${button('unbid','无人出价 '+unbid+' 件','cs-link')}</div>
    <div class="cs-meters">${meter('实际消耗',net,'actual')}${meter('预计消耗（含锁定）',net+locked,'estimate')}</div>
    <small>${base==null?'开拍后记录可用积点':'开场可用 '+base+' 点'} · 净消耗 ${net} 点 · 锁定 ${locked} 点 · 已退 ${s.refunded} 点</small>
    <small>待领取 ${s.counts.ready||0} 件 · 待签收 ${s.counts.issued||0} 件 · 已签收 ${s.counts.signed||0} 件 · 异常 ${s.counts.disputed||0} 件</small></div>`;
}
function zonesAndFilters(e,funds,v,allGroups){
  const visible=allGroups.filter(g=>v.zone===-1||g.all[0].auction_rules.zone===v.zone);
  const lost=allGroups.filter(g=>g.outbid).length;
  const lead=allGroups.filter(g=>g.lead).length;
  const free=visible.reduce((n,g)=>n+g.free.length,0);
  const badge=lost?` <span class="cs-badge">${lost}</span>`:'';
  const filter=(i,label)=>button('filter:'+i,label,'secondary',`aria-pressed="${v.filter===i}"`);
  return `<div class="cs-zones">${zones.map((z,i)=>{
    const rows=e.lots.filter(l=>l.auction_rules.zone===i);
    const latest=rows.filter(l=>l.state==='open').reduce((a,l)=>!a||l.ends_at>a.ends_at?l:a,null);
    const end=latest?.ends_at||e.deadlines[i];
    return button('zone:'+i,`<b>${z} <span>${rows.length} 件</span></b><small>${time(end)} ${end===e.deadlines[i]?'截止':'最晚截止'}</small>
      ${latest?clockLabel(e,latest):rows.length?'已结束':'暂无拍品'}`,'secondary',`aria-pressed="${v.zone===i}"`);
  }).join('')}</div>
  <div class="cs-row cs-filters">${button('zone:-1','全部分区','cs-link',`aria-pressed="${v.zone<0}"`)}
    ${e.manager?filter(5,'仅看无人出价'):['全部','我能拍的','领先 '+lead,'被超价'+badge,'已拍得'].map((t,i)=>filter(i,t)).join('')}</div>
  ${e.in_scope&&e.state==='published'?`<div class="cs-row cs-between cs-budget"><span>可用 <b>${funds.available}</b> 积点 · 可选 ${visible.filter(g=>g.free.length).length} 款 ${free} 件</span>
    ${button('closest',v.closest?'恢复最低价推荐':'按接近余额推荐','cs-link',`aria-pressed="${v.closest}"`)}</div>`:''}`;
}
function miniPhoto(l){
  const p=l.prizes[0];
  return p.photo_url?button('photo:'+l.id,`<img src="${esc(portalPath(p.photo_url))}" alt="${esc(p.name)}" loading="lazy">`,'cs-image'):
    `<div class="cs-image cs-empty-art" data-color="${l.auction_rules.zone}">${zones[l.auction_rules.zone]}</div>`;
}
function priceTag(l){
  if(l.state!=='open')return labels[l.state]+(l.state==='settled'?' · '+l.highest_price+' 点':'');
  if(l.leading)return '我在领先 · '+l.highest_price+' 点';
  return l.highest_price?'当前 '+l.highest_price+' 点':'暂无出价';
}
function shelf(e,funds,v,groups){
  const cards=[];
  if(v.closest)groups.sort((a,b)=>(b.closest?minimum(b.closest):0)-(a.closest?minimum(a.closest):0));
  for(const g of groups){
    const {id,lead,won,open,outbid,cheapest,canPay}=g;
    const all=v.filter===5?g.untouched:g.all;
    if(!all.length||(v.zone!==-1&&all[0].auction_rules.zone!==v.zone))continue;
    if(v.filter===1&&!g.free.length||v.filter===2&&!lead||v.filter===3&&!outbid||v.filter===4&&!won)continue;
    const first=all[0],z=first.auction_rules.zone,p=first.prizes[0];
    const target=v.filter===5?g.untouched[0]:g.target;
    const expanded=v.expanded.has(id);
    const at=target||won||first;
    const fallback=all.some(l=>l.state==='open')?(e.state==='draft'?'草稿':e.starts_at>e.server_time?'未开拍':'结算中'):'已结束';
    const info=v.filter===5?all.length+' 件无人出价':won?'已拍得 '+lotNo(won):lead?'领先 '+lotNo(lead):outbid?'已被超价 · 已解锁':open.length?`${open.length} 件可竞拍`:fallback;
    const primary=target&&!won&&e.in_scope&&active(e,target)?button('bid:'+target.id,canPay?(lead?'提高出价':'出价 '+minimum(target)+' 积点'):'可用积点不足','primary',canPay?'':'disabled'):'';
    const page=Math.min(v.pages.get(id)||0,Math.floor((all.length-1)/10));
    const numberList=expanded?`<div class="cs-numbers">${all.slice(page*10,page*10+10).map(l=>{
      const allowed=e.in_scope&&!won&&(!lead||lead===l)&&active(e,l);
      const cost=minimum(l);
      const disabled=cost>funds.available+(l.leading?l.highest_price:0);
      return `<div class="cs-number-row"><div><b>${lotNo(l)} · ${priceTag(l)}</b><small>${time(l.ends_at)}:${l.ends_at.slice(17,19)} 截止</small>${clockLabel(e,l)}</div>
        ${allowed?button('bid:'+l.id,'出 '+cost+' 点','secondary',disabled?'disabled':''):''}
        ${e.owner&&active(e,l)?action('cancel','取消此件',`data-lot="${l.id}"`):''}</div>`;
    }).join('')}${all.length>10?`<div class="cs-paging">${button('prev:'+id,'上一组','secondary',page?'':'disabled')}<small>${page+1} / ${Math.ceil(all.length/10)}</small>${button('next:'+id,'下一组','secondary',(page+1)*10>=all.length?'disabled':'')}</div>`:''}</div>`:'';
    cards.push(`<article class="cs-product" data-group="${id}">${miniPhoto(first)}
      <div class="cs-product-copy"><small>${zones[z]} · 共 ${all.length} 件</small><h3>${esc(p.name)}</h3>
      ${p.description?`<p>${esc(p.description)}</p>`:''}
      <span class="${lead||won?'cs-good':outbid?'cs-alert':''}">${info}</span>
      <div class="cs-price">${won?'成交价':lead?'我的出价':v.closest?'推荐出价':cheapest?'最低可出':'起拍价'} <b>${won?.highest_price||lead?.highest_price||(target?minimum(target):first.price)}</b> 点</div>
      <small>${target&&!lead?'推荐 '+lotNo(target)+'<br>':''}${at.auction_rules.relisted?'重拍 · ':''}${time(at.ends_at)}:${at.ends_at.slice(17,19)} 截止</small>
      ${clockLabel(e,at)}${primary}${button('expand:'+id,expanded?'收起编号':'查看 '+all.length+' 件 / 选编号','cs-link',`aria-expanded="${expanded}"`)}</div>
      ${numberList}</article>`);
  }
  return cards.join('')||'<p class="field-hint">当前筛选下暂无拍品</p>';
}

function pickup(e,v){
  const manager=e.manager,groups=new Map(),word=v.keyword.toLowerCase();
  for(const l of e.lots){
    const a=l.awards[0];if(!a)continue;
    const id=a.employee_id||0;
    if(!groups.has(id))groups.set(id,[]);
    groups.get(id).push(l);
  }
  const people=[...groups];
  const matches=(lots,status)=>{
    if(status==='all')return true;
    if(status==='done')return lots.every(l=>['signed','refunded','expired'].includes(l.awards[0].state));
    return lots.some(l=>l.awards[0].state===status);
  };
  const filter=v.claimFilter;
  const pending=e.summary?.counts.ready||0;
  const filters=manager?`<div class="cs-stack"><div class="cs-row cs-filters">
    ${Object.entries({ready:'待领取',issued:'待签收',done:'已完成',disputed:'异常',all:'全部'}).map(([k,t])=>{
      const count=people.filter(([,lots])=>matches(lots,k)).length;
      return button('claims:'+k,t+' '+count+' 人','secondary',`aria-pressed="${filter===k}"`);
    }).join('')}</div>
    <small>剩余待发放 ${pending} 件 · 按人统计，分次领取可同时出现在不同待办中</small></div>`:'';
  const rows=people.filter(([,lots])=>{
    if(!manager)return true;
    const a=lots[0].awards[0];
    return matches(lots,filter)&&(!word||a.employee_name.toLowerCase().includes(word)||a.employee_no.toLowerCase()===word);
  });
  const list=rows.map(([id,lots])=>{
    const a=lots[0].awards[0];
    const ready=lots.filter(l=>l.awards[0].state==='ready'&&!l.awards[0].overdue&&!a.own);
    const issued=lots.filter(l=>l.awards[0].state==='issued');
    return `<section class="cs-person" data-person="${id}"><h3>${manager?esc(a.employee_name)+' · '+esc(a.employee_no):'我的领取'} · ${lots.length} 件</h3>
      ${lots.map(l=>{
        const item=l.awards[0],att=`data-award="${item.id}"`,state=item.state;
        const check=manager?ready.includes(l):issued.includes(l);
        const ops=[];
        if(!manager&&state==='issued')ops.push(action('dispute','未收到 / 物品有误',att));
        if(item.receipt_id&&(!manager||item.own))ops.push(action('view_receipt','签收档案',`data-receipt="${esc(item.receipt_id)}"`));
        if(e.owner&&!item.own){
          if(state==='ready')ops.push(action('refund','缺货退款',att));
          if(item.overdue)ops.push(action('expire','逾期关闭（不退点）',att));
          if(state==='disputed')ops.push(action('request_sign','核实后重新签收',att));
          if(['issued','disputed'].includes(state))ops.push(action('recall','核实后撤回发放',att));
          if(['issued','disputed','signed'].includes(state))ops.push(action('return_refund','核实收回后退款',att));
          if(state==='expired'&&e.state!=='completed')ops.push(action('correct','纠正误关闭',att));
        }
        return `<div class="cs-pick-line">
          ${check?`<input type="checkbox" data-pick="${item.id}" aria-label="选择${esc(l.name)}" ${v.excluded.has(item.id)?'':'checked'}>`:''}
          ${miniPhoto(l)}<div><b>${esc(l.name)}</b><small>#${item.id} · ${item.cost} 积点 · ${statuses[state]}${item.overdue?'（逾期）':''}</small>
          ${item.issued_name?`<small>${esc(item.issued_name)} · ${time(item.issued_at)} 发放</small>`:''}
          ${item.evidence_problem||state==='disputed'?`<small class="cs-alert">${esc(item.evidence_problem||item.reason)}</small>`:''}</div>
          ${ops.length?`<div class="cs-row">${ops.join('')}</div>`:''}</div>`;
      }).join('')}
      ${manager&&ready.length?button('issue:'+id,'确认本次发放','primary'):!manager&&issued.length?button('sign','本人签字领取','primary'):''}
      </section>`;
  }).join('')||'<p class="field-hint">当前筛选下暂无记录</p>';
  return filters+list;
}

function controls(e,v){
  const n=e.lots.filter(l=>l.state==='unsold').length;
  const eventAttr=`data-event="${e.id}"`;
  const draft=e.state==='draft',published=e.state==='published';
  const ops=[];
  if(e.owner){
    if(draft&&e.draft_revision)ops.push(action('edit-draft','编辑草稿',eventAttr),action('publish','核对并发布',eventAttr));
    if(published)ops.push(button('helpers','协办人管理（'+e.helpers.length+'）'));
    if(published&&n)ops.push(button('relist','重拍流拍品（'+n+'）'));
    if(!draft)ops.push(`<a class="secondary activity-export" data-activity-export href="${esc(portalPath('/api/activities/'+e.id+'/export'))}">导出成交清单 Excel</a>`);
    if((draft||published)&&e.lots.every(l=>['open','cancelled'].includes(l.state)))ops.push(action('cancel-event','取消整场',eventAttr));
    if(published&&!e.lots.some(l=>l.state==='open'))ops.push(action('complete','办理结案',eventAttr));
  }
  return `<div class="cs-stack">
    ${e.description?`<p class="activity-copy">${esc(e.description)}</p>`:''}
    <div class="cs-row cs-between"><span>${time(e.starts_at)} 开拍 · 同款限得 1 件</span>${button('rules','竞拍规则 ›','cs-link')}</div>
    <div class="cs-claim"><strong>领取</strong>　${esc(e.location)} · ${time(e.claim_until)} 前</div>
    <div data-cs-status></div>
    ${ops.length?`<div class="cs-row">${ops.join('')}</div>`:''}
    ${!draft?`<div class="cs-row cs-tabs">${button('shop',e.manager?'拍品管理':'全部拍品','secondary',`aria-pressed="${!v.pickup}"`)}
      ${button('pickup',e.manager?'现场兑奖':'我的领取（'+e.lots.filter(l=>l.awards.length).length+'）','secondary',`aria-pressed="${v.pickup}"`)}</div>`:''}
    ${v.pickup&&!draft?`${e.manager?`<div class="cs-row cs-search"><input type="search" value="${esc(v.keyword)}" aria-label="查找领取人" placeholder="姓名或完整工号"><small>核对工号和实物，未交付的请取消勾选</small></div>`:'<p class="field-hint">仅勾选本次实际收到的物品，签收不会再次扣点。</p>'}
      <div class="cs-stack" data-pickup>${pickup(e,v)}</div>`:`
      <div class="cs-stack" data-cs-filters></div>
      <div class="cs-shelf"></div>`}
    </div>`;
}

export function clearanceCard(e,open){
  const title=esc(e.title).replace('疯狂动物城三周年狂欢','疯狂动物城<wbr>三周年狂欢').replace(' · ','<br>');
  return `<details class="panel activity-event cs-event" data-event="${e.id}" ${open?'open':''}>
    <summary><span class="activity-card-copy"><small>热力追踪 · ${stage[e.state]}</small><b>${title}</b>
    <span class="activity-card-cta-label">${open?'收起详情 −':'查看活动 ›'}</span></span></summary>
    <div class="activity-event-body" data-clearance="${e.id}">${e.lots?'':'<button type="button" class="secondary" data-detail-retry="'+e.id+'">加载详情</button>'}</div></details>`;
}

async function bidDialog(e,l,funds,notify){
  const first=!e.terms_accepted;
  let seen=l.highest_price,request_key=key(),busy=false;
  const max=()=>funds.available+(l.leading?l.highest_price:0);
  const update=form=>{
    const a=form.elements.amount,n=a.valueAsNumber,low=minimum(l),high=max();
    const valid=Number.isSafeInteger(n)&&n>=low&&n<=high;
    a.min=low;a.max=high;
    form.querySelector('[data-current-price]').textContent=`${l.highest_price?'当前最高 '+l.highest_price:'起拍 '+l.price} 积点 · 最低可出 ${low} 积点`;
    form.querySelector('[data-calculation]').textContent=high<low?'可用积点不足，请查看其他物品。':valid?
      `本次${l.leading?'追加':''}锁定 ${n-(l.leading?l.highest_price:0)} 积点，剩余可用 ${high-n} 积点。`:`有效出价为 ${low} 至 ${high} 的整数`;
    const submit=form.querySelector('[type=submit]');
    submit.disabled=busy||!valid||(first&&!form.elements.accepted.checked);
    submit.textContent=busy?'正在出价…':form.dataset.reprice?'按最新价格确认出价':'确认出价并锁定';
    form.querySelectorAll('input,button[data-cs]').forEach(el=>el.disabled=busy);
  };
  const reprice=form=>{
    seen=l.highest_price;request_key=key();
    form.dataset.reprice='1';
    form.elements.amount.value=minimum(l);
    form.querySelector('[data-reprice]').textContent='有人抢先出价，本次出价未生效。请核对新价格后再次确认。';
    update(form);
  };
  return formModal(l.name,`${time(l.ends_at)} 截止 · 同款限得一件`,
    `<b data-current-price></b><div data-reprice class="cs-reprice" role="alert"></div>
    <label>出价金额（积点）<input name="amount" type="number" inputmode="numeric" required value="${minimum(l)}"></label>
    <div class="cs-row">${[['low','最低价'],[5,'+5'],[10,'+10'],['all','全部可用']].map(([a,t])=>button('quick:'+a,t)).join('')}</div>
    <div data-calculation aria-live="polite" class="cs-claim"></div>
    ${first?rules+'<label class="receipt-confirm"><input name="accepted" type="checkbox">我已阅读并同意本场竞拍规则</label>':'<small>出价不可撤回，成交不可放弃，逾期未领不退积点。</small>'}`,'确认出价并锁定',{
      lockWhileSubmitting:true,
      onReady(form){
        const a=form.elements.amount;
        form.querySelectorAll('[data-cs]').forEach(b=>b.onclick=()=>{
          const param=b.dataset.cs.split(':')[1],low=minimum(l);
          a.value=param==='all'?max():param==='low'?low:Math.min(max(),Math.max(low,a.valueAsNumber||low)+Number(param));
          update(form);
        });
        form.oninput=()=>update(form);update(form);
      },
      async onSubmit(f){
        if(seen!==l.highest_price){
          reprice(f);throw Error('价格已更新，请再次确认');
        }
        const amount=f.elements.amount.valueAsNumber;
        if(!Number.isSafeInteger(amount)||amount<minimum(l)||amount>max())throw Error('请核对有效出价及可用积点');
        if(first&&!f.elements.accepted.checked)throw Error('请先确认竞拍规则');
        busy=true;update(f);
        try{
          const result=await api(`/api/activities/lots/${l.id}/bid`,json('POST',{
            amount,expected_price:seen,accepted_default_terms:first,request_key
          }));
          notify({highest_price:amount,leading:true,has_bid:true,my_bid:amount,ends_at:result.ends_at},result.balance);
          toast('出价成功，已锁定 '+amount+' 积点');
        }catch(err){
          if(err.detail?.code==='price_changed'){
            const {highest_price,leading,ends_at,balance}=err.detail;
            if(highest_price>=l.highest_price)notify({highest_price,leading,ends_at},balance);
            reprice(f);
          }
          busy=false;
          setTimeout(()=>{if(f.isConnected)update(f);},0);
          throw err;
        }
      }
    });
}

async function pickupAction(btn,op,id,e){
  const ids=[...btn.closest('[data-person]').querySelectorAll('[data-pick]:checked')].map(i=>+i.dataset.pick);
  if(!ids.length)throw Error('请先勾选本次实际交付的物品');
  const url=`/api/activities/${e.id}/clearance/`;
  if(op==='sign'){
    const contexts=await api(url+'signing',json('POST',{award_ids:ids}));
    return signActivityAward(null,{eventId:e.id,contexts});
  }
  const items=e.lots.flatMap(l=>l.awards).filter(a=>ids.includes(a.id));
  const first=items[0],request_key=key();
  return formModal('确认发放 '+ids.length+' 件',`${esc(first.employee_name)} · ${esc(first.employee_no)}`,
    items.map(a=>`<b>${esc(a.prize)}</b>`).join('')+'<p>请确认实物已交给本人。提交后由员工本人在手机上签收。</p>','已交付，通知本人签收',{
      lockWhileSubmitting:true,onSubmit:()=>api(url+'issue',json('POST',{request_key,employee_id:id,award_ids:ids}))
    });
}

export function mountClearance(root,e,funds,views,actionHandler,reload,preferPickup,updateWallet){
  if(preferPickup&&!views.has(e.id))views.set(e.id,{...viewFor(views,e),pickup:true});
  const v=viewFor(views,e);
  syncTime(e);
  const paint=()=>{
    root.innerHTML=controls(e,v);
    refreshClearance(root,e,funds,views);
  };
  paint();
  root.onchange=ev=>{
    const input=ev.target.closest('[data-pick]');
    if(input)v.excluded[input.checked?'delete':'add'](+input.dataset.pick);
  };
  root.oninput=ev=>{
    if(!ev.target.matches('.cs-search input'))return;
    v.keyword=ev.target.value.trim();
    root.querySelector('[data-pickup]').innerHTML=pickup(e,v);
  };
  root.onclick=async ev=>{
    const b=ev.target.closest('button');if(!b||b.disabled)return;
    if(b.dataset.action){await actionHandler(b);return;}
    if(!b.dataset.cs)return;
    const [op,arg]=b.dataset.cs.split(':'),id=Number(arg);
    let l=e.lots.find(x=>x.id===id);
    if(op==='photo')return noticeModal(l.name,`<img class="activity-photo-full" src="${esc(portalPath(l.prizes[0].photo_url))}" alt="${esc(l.name)}">`,'关闭预览');
    if(op==='rules')return noticeModal('清仓竞拍规则',rules,'我知道了');
    if(op==='zone'){v.zone=v.zone===id?-1:id;v.filter=0;v.closest=false;paint();return;}
    if(op==='filter'){v.filter=id===5&&v.filter===5?0:id;v.closest=false;if([2,3].includes(id))v.zone=-1;paint();return;}
    if(op==='closest'){v.closest=!v.closest;v.filter=v.closest?1:0;paint();return;}
    if(op==='unbid'){v.pickup=false;v.filter=5;v.zone=-1;paint();return;}
    if(op==='claims'){v.claimFilter=arg;root.querySelector('[data-pickup]').innerHTML=pickup(e,v);return;}
    if(op==='dismiss'||op==='other'){
      v.alerts.clear();
      if(op==='other')Object.assign(v,{pickup:false,filter:1,zone:-1,closest:false});
      paint();return;
    }
    if(op==='retry'){
      const group=groupInfo(e,funds,v).find(g=>g.id===id);
      l=group?.cheapest;
      if(!l||group.won||group.lead||minimum(l)>funds.available){toast('同款暂无可出价编号，请查看其他拍品',true);return;}
    }
    if(op==='shop'||op==='pickup'){v.pickup=op==='pickup';paint();return;}
    if(op==='expand'){v.expanded[v.expanded.has(id)?'delete':'add'](id);paint();return;}
    if(op==='prev'||op==='next'){
      v.pages.set(id,(v.pages.get(id)||0)+(op==='next'?1:-1));paint();
      root.querySelector(`[data-group="${id}"] .cs-numbers`)?.scrollIntoView({block:'start'});return;
    }
    b.disabled=true;
    try{
      let success=false;
      if(op==='bid'||op==='retry'){
        if(!active(e,l)){toast('该件已截止，正在核对结果');await reload();return;}
        success=await bidDialog(e,l,funds,(changes,balance)=>{
          if(changes.my_bid){e.terms_accepted=true;v.held.set(l.id,changes.my_bid);}
          if(changes.highest_price>=l.highest_price){
            Object.assign(l,changes);
            if(balance){Object.assign(funds,balance);updateWallet();}
          }
          if(changes.my_bid){
            for(const [lid] of v.alerts)if(e.lots.find(a=>a.id===lid)?.auction_rules.group===l.auction_rules.group)v.alerts.delete(lid);
          }
          refreshClearance(root,e,funds,views);
        });
      }
      if(op==='helpers')success=await editHelpers(e);
      if(op==='relist')success=await relist(e);
      if(op==='sign'||op==='issue')success=await pickupAction(b,op,id,e);
      if(success){v.excluded.clear();await reload();}
    }catch(err){if(err.name!=='AbortError')toast(err.message,true);}
    finally{b.disabled=false;}
  };
}

export function refreshClearance(card,e,funds,views){
  if(!card)return;
  const v=viewFor(views,e);
  trackOutbid(e,v,funds);
  const status=card.querySelector('[data-cs-status]');
  if(status){
    const content=e.manager?dashboard(e):feedback(e,funds,v);
    if(status.innerHTML!==content)status.innerHTML=content;
  }
  const shelfEl=card?.querySelector('.cs-shelf');
  if(!shelfEl)return;
  const groups=groupInfo(e,funds,v);
  card.querySelector('[data-cs-filters]').innerHTML=zonesAndFilters(e,funds,v,groups);
  const html=shelf(e,funds,v,groups);
  const selected=shelfEl.querySelector(':focus')?.dataset.cs;
  shelfEl.innerHTML=html;
  if(selected)shelfEl.querySelector(`[data-cs="${selected}"]`)?.focus({preventScroll:true});
  tickClearance(card,e);
}
