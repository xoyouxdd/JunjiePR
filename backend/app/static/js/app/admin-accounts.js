import { api, json } from './api.js';
import { confirmModal, formModal } from './dialogs.js';
import { esc } from './format.js';
import { app, state } from './state.js';
import { toast } from './toast.js';

const endpoint='/api/admin/delegated-accounts';
const circles=()=>state.options.employee_circles||state.options.attractions;
export const granted=code=>state.me.role_code!=='ADMIN'||state.me.admin_features.includes(code);

function scopeText(ids,available){
  if(ids===null)return '全部景点圈';
  if(!ids.length)return '尚未选择景点圈';
  const names=available.filter(c=>ids.includes(c.id)).map(c=>c.name);
  const missing=ids.length-names.length;
  return (names.join('、')||'无有效景点圈')+(missing?`（${missing} 个已失效）`:'');
}

function grantOverview(row,available,catalog){
  const assigned=new Set(row.features);
  const groups=new Map();
  let globalCount=0,known=0;
  for(const item of catalog){
    if(!assigned.has(item.code))continue;
    if(!groups.has(item.group))groups.set(item.group,[]);
    groups.get(item.group).push(item);
    known++;
    if(item.scope==='global')globalCount++;
  }
  const inactive=row.circles!==null&&!available.some(c=>row.circles.includes(c.id));
  const warning=!row.enabled?'账号已停用，以下配置暂不生效。':
    row.employee_active===false?'员工已停用，当前无法使用该账号。':
    inactive?'授权范围内没有有效景点圈，请重新核对。':
    !known?'未开通可用的管理功能。':'';
  return `<div class="grant-overview">
    <strong>${esc(row.name)} · ${esc(row.employee_no)}</strong> <span class="badge ${warning?'warn':'ok'}">${row.enabled?'启用':'停用'}</span>
    <p>管理范围 · ${esc(scopeText(row.circles,available))}</p>
    ${warning?`<p class="field-hint">${warning}</p>`:''}
    <details><summary>权限明细 · ${known} 项${globalCount?`，含 ${globalCount} 项全局功能`:''}</summary>
      ${[...groups].map(([group,items])=>`<div class="grant-section"><strong>${esc(group)} · ${items.length}</strong>
        <ul>${items.map(item=>`<li>${esc(item.title)}${item.scope==='global'?' <span class="badge warn">全局</span>':''}</li>`).join('')}</ul></div>`).join('')}
      ${!known?'<p>暂无已开通功能</p>':''}
      ${assigned.size>known?`<p class="field-hint">另有 ${assigned.size-known} 项历史配置已不在当前权限目录中。</p>`:''}
    </details>
  </div>`;
}

export function bindGrant(form,select,initial={features:[],circles:null}){
  if(!state.me.admin_catalog)return;
  const groups=new Map();
  for(const item of state.me.admin_catalog){
    if(!groups.has(item.group))groups.set(item.group,[]);
    groups.get(item.group).push(item);
  }
  const panel=document.createElement('div');
  panel.className='admin-grant';
  const all=initial.circles===null;
  const available=initial.activeCircles||circles();
  panel.innerHTML=`<h3>ADMIN 权限配置</h3>
    <p>仅开通所选功能。该角色不参与计分、考勤、排名及轮岗人员池。权限按账号独立保存。</p>
    <label>管理范围<select data-range><option value="all">全部景点圈</option>
      <option value="some" ${all?'':'selected'}>指定景点圈</option></select></label>
    <div class="grant-grid" data-circles>${available.map(c=>`<label><input type="checkbox" data-circle="${c.id}" ${initial.circles?.includes(c.id)?'checked':''}>${esc(c.name)}</label>`).join('')}</div>
    <div class="actions"><strong data-count aria-live="polite"></strong>
      <button type="button" class="secondary" data-all>全选可用项</button>
      <button type="button" class="secondary" data-clear>清空</button></div>
    <div class="grant-changes" data-grant-changes aria-live="polite"></div>
    <p class="field-hint">全局功能涉及全部景点圈。轮岗功能需包含热力追踪。</p>
    ${[...groups].map(([group,items],i)=>`<details ${i===0?'open':''}><summary>${esc(group)} <small></small></summary>
      <label><input type="checkbox" data-group>本组全选</label>
      <div class="grant-grid">${items.map(x=>`<label><input type="checkbox" data-code="${x.code}" data-scope="${x.scope}" ${initial.features.includes(x.code)?'checked':''}>${esc(x.title)}${x.scope==='global'?'（全局）':''}</label>`).join('')}</div></details>`).join('')}`;
  (form.querySelector('.modal-actions')||form.querySelector('[type=submit]').parentElement).before(panel);
  const range=panel.querySelector('[data-range]');
  const boxes=(root=panel)=>[...root.querySelectorAll('[data-code]')];
  const selected=()=>[...panel.querySelectorAll('[data-circle]:checked')].map(x=>Number(x.dataset.circle));
  function sync(){
    panel.hidden=!!select&&select.value!=='ADMIN';
    const scoped=range.value==='some';
    panel.querySelector('[data-circles]').hidden=!scoped;
    const heat=circles().some(c=>c.name==='热力追踪'&&selected().includes(c.id));
    for(const box of boxes()){
      box.disabled=scoped&&(box.dataset.scope==='global'||box.dataset.scope==='rotation'&&!heat);
      if(box.disabled)box.checked=false;
    }
    for(const group of panel.querySelectorAll('details')){
      const enabled=boxes(group).filter(x=>!x.disabled), count=enabled.filter(x=>x.checked).length;
      const toggle=group.querySelector('[data-group]');
      toggle.disabled=!enabled.length;
      toggle.checked=count>0&&count===enabled.length;
      toggle.indeterminate=count>0&&!toggle.checked;
      group.querySelector('small').textContent=`${count} / ${enabled.length}`;
    }
    const checked=new Set(boxes().filter(x=>x.checked).map(x=>x.dataset.code));
    panel.querySelector('[data-count]').textContent=`已选 ${checked.size} 项`;
    const ids=scoped?selected():null;
    const added=state.me.admin_catalog.filter(item=>checked.has(item.code)&&!initial.features.includes(item.code));
    const removed=state.me.admin_catalog.filter(item=>initial.features.includes(item.code)&&!checked.has(item.code));
    const changed=all?scoped:!scoped||ids.length!==initial.circles.length||ids.some(id=>!initial.circles.includes(id));
    const labels=items=>items.map(item=>esc(item.title)).join('、');
    panel.querySelector('[data-grant-changes]').innerHTML=`
      <strong>${initial.revision?'保存后范围':'管理范围'} · ${esc(scopeText(ids,available))}</strong>
      ${initial.revision&&changed?`<p>原范围 · ${esc(scopeText(initial.circles,available))}</p>`:''}
      ${added.length?`<p>新增 ${added.length} 项 · ${labels(added)}</p>`:''}
      ${removed.length?`<p class="grant-removed">移除 ${removed.length} 项 · ${labels(removed)}</p>`:''}
      ${!checked.size?'<p>当前未选择管理功能</p>':''}`;
  }
  panel.onchange=e=>{
    if(e.target.matches('[data-group]'))boxes(e.target.closest('details')).forEach(x=>x.checked=e.target.checked&&!x.disabled);
    sync();
  };
  for(const attr of ['all','clear'])panel.querySelector('[data-'+attr+']').onclick=()=>{
    boxes().forEach(x=>x.checked=attr==='all'&&!x.disabled);sync();
  };
  select?.addEventListener('change',sync);
  form.readAdminGrant=()=>{
    const ids=range.value==='all'?null:selected();
    if(ids&&!ids.length)throw new Error('请至少选择一个景点圈');
    return {features:boxes().filter(x=>x.checked).map(x=>x.dataset.code),circles:ids};
  };
  sync();
}

export function bindAdminAccounts(request){
  if(!state.me.admin_catalog)return;
  const hr=app.querySelector('section');
  const holder=document.createElement('section');
  holder.className='panel';holder.hidden=true;
  hr.after(holder);
  hr.insertAdjacentHTML('beforebegin','<div class="actions"><button class="primary" data-hr-list>景点圈HR账号</button><button class="secondary" data-admin-list>ADMIN 账号</button></div>');
  const original=app.querySelector('[data-hr-list]'), admin=app.querySelector('[data-admin-list]');
  const show=on=>{
    hr.hidden=on;holder.hidden=!on;
    original.className=on?'secondary':'primary';admin.className=on?'primary':'secondary';
  };
  original.onclick=()=>show(false);
  let keyword='',feature='',range='',sequence=0;
  async function load(){
    const serial=++sequence;
    try{
      const {items,active_circles:available=circles()}=await api(endpoint);
      if(!request.isCurrent()||serial!==sequence)return;
      const catalog=state.me.admin_catalog;
      holder.innerHTML=`<h2>ADMIN 账号</h2><div class="grant-filters">
        <label>查找账号<input type="search" placeholder="姓名或员工号" value="${esc(keyword)}"></label>
        <label>管理范围<select data-filter-range><option value="">所有范围</option><option value="all">仅全部景点圈</option>
        ${available.map(c=>`<option value="${c.id}">覆盖${esc(c.name)}</option>`).join('')}</select></label>
        <label>已配置功能<select data-filter-feature><option value="">全部功能</option>
        ${catalog.map(item=>`<option value="${esc(item.code)}">${esc(item.group)} · ${esc(item.title)}</option>`).join('')}</select></label></div>
        <p class="field-hint" data-grant-total role="status"></p><div data-results></div>`;
      const input=holder.querySelector('input'),results=holder.querySelector('[data-results]');
      const featureSelect=holder.querySelector('[data-filter-feature]'),rangeSelect=holder.querySelector('[data-filter-range]');
      featureSelect.value=feature;rangeSelect.value=range;
      function draw(){
        keyword=input.value;
        feature=featureSelect.value;range=rangeSelect.value;
        const visible=items.filter(r=>(r.name+r.employee_no).toLowerCase().includes(keyword.trim().toLowerCase())
          &&(!feature||r.features.includes(feature))
          &&(!range||r.circles===null||(range!=='all'&&r.circles.includes(Number(range)))));
        holder.querySelector('[data-grant-total]').textContent=`显示 ${visible.length} / ${items.length} 个账号 · 指定圈筛选包含管理全部景点圈的账号`;
        results.innerHTML=visible.map(r=>`<article class="admin-row" data-id="${r.id}">
          ${grantOverview(r,available,catalog)}
          <div class="actions"><button class="primary" data-action="grant">权限管理</button><button class="secondary" data-action="reset">重置密码</button>
          <button class="secondary" data-action="${r.enabled?'disable':'enable'}">${r.enabled?'停用':'启用'}</button></div></article>`).join('')||'<p class="empty">暂无匹配的 ADMIN 账号</p>';
      }
      input.oninput=featureSelect.onchange=rangeSelect.onchange=draw;draw();
      results.onclick=async e=>{
        const button=e.target.closest('[data-action]');
        if(!button||button.disabled)return;
        button.disabled=true;
        const row=items.find(r=>r.id===Number(button.closest('article').dataset.id));
        const action=button.dataset.action;
        const save=values=>api(endpoint+'/'+row.id,json('PUT',{action,revision:row.revision,...values}));
        try{
          if(action==='grant'){
            if(!await formModal('权限管理',esc(row.name+' · '+row.employee_no),'','保存权限',{
              lockWhileSubmitting:true,onReady:form=>bindGrant(form,null,{...row,activeCircles:available}),onSubmit:form=>save(form.readAdminGrant())
            }))return;
          }else{
            if(!await confirmModal(button.textContent,esc(row.name+' · '+row.employee_no)+(action==='reset'?' 的密码将重置为员工号后四位，原会话失效。':'，确认操作？')))return;
            await save({});
          }
          if(request.isCurrent()){toast('ADMIN 账号已更新');await load();}
        }catch(error){toast(error.message,true);}finally{button.disabled=false;}
      };
    }catch(error){toast(error.message,true);}
  }
  admin.onclick=()=>{show(true);void load();};
}
