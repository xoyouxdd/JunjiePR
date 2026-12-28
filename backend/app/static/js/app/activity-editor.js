import { api, json } from './api.js';
import { esc, portalPath } from './format.js';
import { formModal } from './dialogs.js';
import { state } from './state.js';
import { toast } from './toast.js';
import { newSubmissionKey as key } from './submission.js';

const prizeLimit=30;
const day=86400000;

// The list owns the validation and tier rules. Bind these to this dialog only.
export async function editActivity(templateKey,draft,photos,fields){
  const {input,integer,required,ichibanTiers,auctionTitles,ichibanPrizeGroups,ichibanPrizeParts}=fields;
  function dateField(name,label,value){
    return input(name,label,'datetime-local',value.slice(0,19),`step="1" data-original="${esc(value)}"`);
  }

  function prizeFields(kind='draw',prize={},ichiban=false){
    const [tier,name]=ichiban?ichibanPrizeParts(prize.name||''):['',prize.name||''];
    const photo=prize.id?(prize.photo_url?`<img class="receipt-prize-photo" src="${esc(portalPath(prize.photo_url))}" alt="${esc(name)}" loading="lazy">`:''):photos.prizePhotoFields();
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

  const {bindPrizePhotos,uploadPrizePhotos}=photos;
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
