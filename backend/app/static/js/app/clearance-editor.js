import { api, json } from './api.js';
import { esc, portalPath } from './format.js';
import { formModal } from './dialogs.js';
import { toast } from './toast.js';
import { newSubmissionKey as key } from './submission.js';
import { prizePhotoFields, bindPrizePhotos, uploadPrizePhotos } from './activity-photo.js';

export const zones=['大件区','中件区','小件区','清仓区'];
const defaults=[30,10,5,1];
const local=days=>new Date(Date.now()+28800000+days*86400000).toISOString().slice(0,16);
const field=(name,label,value,type='text',attrs='')=>`<label>${label}<input required name="${name}" type="${type}" value="${esc(value)}" ${attrs}></label>`;
const when=(name,label,t)=>field(name,label,t.slice(0,16),'datetime-local');
const picker=`<div class="cs-picker">
  <div class="cs-row"><input name="lookup" placeholder="搜索姓名或完整工号" aria-label="搜索协办人" maxlength="80"><button type="button" class="secondary" data-find>搜索</button></div>
  <div data-options class="cs-row"></div><div data-picked class="cs-row"></div>
  <small>可指定多名协办人独立发放。成为协办人后本场不能再竞拍，移除后也不恢复。</small></div>`;

function bindPicker(form,picked){
  const search=form.elements.lookup,options=form.querySelector('[data-options]');
  const render=()=>{
    form.querySelector('[data-picked]').innerHTML=picked.map((e,i)=>`<button type="button" class="secondary" data-remove-helper="${i}">${esc(e.name)} · ${esc(e.employee_no)} ×</button>`).join('');
  };
  render();
  let results=[];
  const lookup=async()=>{
    const value=search.value.trim();if(!value)return;
    try{
      const rows=await api('/api/activities/clearance/helpers?keyword='+encodeURIComponent(value));
      if(!form.isConnected||search.value.trim()!==value)return;
      results=rows;
      options.innerHTML=rows.map((e,i)=>`<button type="button" class="secondary" data-helper="${i}">＋ ${esc(e.name)} · ${esc(e.employee_no)}</button>`).join('')||'未找到可用账号';
    }catch(e){toast(e.message,true);}
  };
  form.querySelector('[data-find]').onclick=lookup;
  search.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing){e.preventDefault();lookup();}};
  search.oninput=()=>options.replaceChildren();
  form.querySelector('.cs-picker').addEventListener('click',e=>{
    const b=e.target.closest('button');if(!b)return;
    if(b.hasAttribute('data-helper')){
      const person=results[+b.dataset.helper];
      if(!picked.some(p=>p.id===person.id))picked.push(person);
      search.value='';options.replaceChildren();render();
    }
    if(b.hasAttribute('data-remove-helper')){picked.splice(+b.dataset.removeHelper,1);render();}
  });
}

export function editHelpers(event){
  const picked=[...event.helpers],request_key=key();
  return formModal('调整协办人','参拍员工须无领先拍品，已领齐并签收，且无待处理的领取异常。',picker,'保存协办名单',{
    lockWhileSubmitting:true,onReady:f=>bindPicker(f,picked),
    onSubmit:()=>api(`/api/activities/${event.id}/clearance/helpers`,json('POST',{
      request_key,version:event.helper_version,helper_employee_nos:picked.map(p=>p.employee_no)
    }))
  });
}

export function relist(event){
  const lot_ids=event.lots.filter(l=>l.state==='unsold').map(l=>l.id),request_key=key();
  return formModal('流拍重拍',`共 ${lot_ids.length} 件，全部以 1 积点重新开拍，原同款限购继续有效。`,
    when('end','重拍截止时间（北京时间）',local(1)),'确认重新开拍',{
      lockWhileSubmitting:true,onSubmit:f=>api(`/api/activities/${event.id}/clearance/relist`,json('POST',{request_key,lot_ids,ends_at:f.elements.end.value}))
    });
}

function groupEditor(g={},zone=0){
  const z=g.zone??zone;
  return `<details class="cs-group activity-prize-editor" ${g.name?'':'open'} data-photo-id="${esc(g.photo_id||'')}">
    <summary></summary><div class="cs-stack">
    ${field('prize_name','物品名称',g.name||'','text','maxlength="90" placeholder="例如：森林绿保温杯"')}
    <div class="cs-fields"><label>分区<select name="zone">${zones.map((name,i)=>`<option value="${i}" ${i===z?'selected':''}>${name}</option>`).join('')}</select></label>
    ${field('qty','件数',g.quantity||1,'number','min="1" max="300"')}
    ${field('price','单件起拍价',g.price||defaults[z],'number','min="1" max="1000000"')}</div>
    ${g.photo_id?`<div class="cs-row" data-original-photo><img class="cs-thumb" alt="原图" src="${esc(portalPath('/api/activities/photos/'+g.photo_id))}"><button class="secondary" type="button" data-drop-photo>移除原图</button></div>`:''}
    ${prizePhotoFields()}
    <label>物品说明（选填）<input name="note" maxlength="1000" value="${esc(g.description||'')}"></label>
    <div class="cs-row"><button type="button" class="secondary" data-drop>删除此款</button><button type="button" class="secondary" data-fold>收起此款</button></div>
    </div></details>`;
}

function draftGroups(draft){
  const groups=new Map();
  for(const lot of draft?.lots||[]){
    const r=lot.auction_rules;
    if(!groups.has(r.group))groups.set(r.group,{...r,price:lot.price,description:lot.prizes[0].description,quantity:0});
    groups.get(r.group).quantity++;
  }
  return [...groups.values()];
}

export async function clearanceEditor(draft=null){
  const groups=draftGroups(draft),helpers=[...(draft?.helpers||[])],request_key=key();
  const dates=draft?.deadlines||zones.map((_,i)=>local(2).slice(0,10)+'T'+(18+i)+':00');
  let dispose;
  const body=`<div data-clearance-editor class="cs-stack">
    <div class="cs-banner"><strong>三周年狂欢<br>积点竞拍</strong></div>
    ${field('title','活动标题',draft?.title||'疯狂动物城三周年狂欢 · 积点竞拍','text','maxlength="120"')}
    <p class="field-hint">仅热力追踪 · CM、TR、Intern、TA LEAD、LEAD、TA GSM。每款限得 1 件，最低加价 1 积点，最后 60 秒出价单件延时。</p>
    <div class="cs-fields two">${when('start','全场开拍',draft?.starts_at||local(0))}${when('until','领取截止',draft?.claim_until||local(9))}
    ${dates.map((t,i)=>when('end'+i,zones[i]+'截止',t)).join('')}</div>
    ${field('location','领取地点及联系方式',draft?.location||'','text','maxlength="300"')}
    <label>活动说明（选填）<textarea maxlength="5000" name="note_event">${esc(draft?.description||'')}</textarea></label>
    <details class="cs-config"><summary>协办人（选填，发布后可调整）</summary>${picker}</details>
    <div class="cs-row"><strong data-inventory></strong><small>同款拍照一次，系统按件编号</small></div>
    <div data-groups>${groups.length?groups.map(g=>groupEditor(g)).join(''):groupEditor()}</div>
    <button type="button" data-add-group class="secondary">＋ 添加下一款</button>
    </div>`;
  try{
    return await formModal(draft?'编辑清仓草稿':'新建大清仓活动','按北京时间填写，保存草稿后再核对发布。',body,'保存草稿',{
      lockWhileSubmitting:true,
      onReady(form){
        dispose=bindPrizePhotos(form);bindPicker(form,helpers);
        const root=form.querySelector('[data-groups]');
        const update=()=>{
          let total=0;
          [...root.children].forEach((row,i)=>{
            const n=row.querySelector('[name=qty]').valueAsNumber||0;
            total+=n;
            const name=row.querySelector('[name=prize_name]').value.trim()||'新物品';
            row.querySelector('summary').textContent=`${i+1}. ${name} · ${zones[+row.querySelector('select').value]} · ${n} 件 · ${row.querySelector('[name=price]').value} 积点起`;
          });
          form.querySelector('[data-inventory]').textContent=`${root.children.length} 款 · ${total} / 300 件`;
        };
        form.querySelector('[data-add-group]').onclick=()=>{
          if(root.children.length>=300){toast('本场最多 300 件',true);return;}
          const zone=Number(root.lastElementChild?.querySelector('select').value||0);
          for(const r of root.children)r.open=false;
          root.insertAdjacentHTML('beforeend',groupEditor({},zone));update();
          root.lastElementChild.querySelector('input').focus();
        };
        root.oninput=update;
        root.addEventListener('change',e=>{
          if(e.target.name==='zone'){
            e.target.closest('.cs-group').querySelector('[name=price]').value=defaults[+e.target.value];update();
          }
        });
        root.onclick=e=>{
          const r=e.target.closest('.cs-group');if(!r)return;
          if(e.target.matches('[data-fold]'))r.open=false;
          if(e.target.matches('[data-drop-photo]')){r.dataset.photoId='';r.querySelector('[data-original-photo]').remove();}
          if(e.target.matches('[data-drop]')){
            if(root.children.length===1){toast('至少保留一款物品',true);return;}
            r.remove();update();
          }
        };
        update();
      },
      async onSubmit(form){
        const bad=form.querySelector(':invalid');
        if(bad){const parent=bad.closest('details');if(parent)parent.open=true;bad.reportValidity();throw Error('请检查必填内容和数量');}
        const v=name=>form.elements.namedItem(name).value.trim();
        const deadlines=zones.map((_,i)=>v('end'+i));
        const rows=[...form.querySelectorAll('.cs-group')];
        const groups=rows.map(r=>{
          const value=name=>r.querySelector('[name='+name+']').value.trim();
          return {name:value('prize_name'),quantity:+value('qty'),zone:+value('zone'),price:+value('price'),
            description:value('note'),photo_id:r.dataset.photoId||null};
        });
        if(groups.reduce((n,g)=>n+g.quantity,0)>300)throw Error('本场拍品超过 300 件');
        if(groups.some(g=>!g.name)||!v('title')||!v('location'))throw Error('请填写活动标题、领取地点和物品名称');
        const times=[v('start'),...deadlines,v('until')];
        if(times.some((t,i)=>i>0&&times[i-1]>=t))throw Error('请按开拍、大件、中件、小件、清仓、领取截止的顺序填写时间');
        const payload={request_key,title:v('title'),description:v('note_event'),starts_at:v('start'),ends_at:deadlines[3],deadlines,
          claim_until:v('until'),location:v('location'),groups,helper_employee_nos:helpers.map(p=>p.employee_no),revision:draft?.draft_revision};
        const photos=await uploadPrizePhotos(form);
        rows.forEach((r,i)=>{if(photos.has(r))groups[i].photo_id=photos.get(r);});
        await api(draft?`/api/activities/${draft.id}/clearance`:'/api/activities/clearance',json(draft?'PUT':'POST',payload));
        toast('清仓草稿已保存，请核对后发布');
      }
    });
  }finally{dispose?.();}
}
