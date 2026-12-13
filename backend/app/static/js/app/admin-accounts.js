import { api, json } from './api.js';
import { confirmModal, formModal } from './dialogs.js';
import { esc } from './format.js';
import { app, state } from './state.js';
import { toast } from './toast.js';

const endpoint='/api/admin/delegated-accounts';
const circles=()=>state.options.employee_circles||state.options.attractions;
export const granted=code=>state.me.role_code!=='ADMIN'||state.me.admin_features.includes(code);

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
  panel.innerHTML=`<h3>ADMIN 权限配置</h3>
    <p>仅开通所选功能。该角色不参与计分、考勤、排名及轮岗人员池。权限按账号独立保存。</p>
    <label>管理范围<select data-range><option value="all">全部景点圈</option>
      <option value="some" ${all?'':'selected'}>指定景点圈</option></select></label>
    <div class="grant-grid" data-circles>${circles().map(c=>`<label><input type="checkbox" data-circle="${c.id}" ${initial.circles?.includes(c.id)?'checked':''}>${esc(c.name)}</label>`).join('')}</div>
    <div class="actions"><strong data-count aria-live="polite"></strong>
      <button type="button" class="secondary" data-all>全选可用项</button>
      <button type="button" class="secondary" data-clear>清空</button></div>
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
    panel.querySelector('[data-count]').textContent=`已选 ${boxes().filter(x=>x.checked).length} 项`;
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
  let keyword='';
  async function load(){
    try{
      const {items}=await api(endpoint);
      if(!request.isCurrent())return;
      holder.innerHTML=`<h2>ADMIN 账号</h2><label>查找账号<input type="search" placeholder="姓名或员工号" value="${esc(keyword)}"></label><div data-results></div>`;
      const input=holder.querySelector('input'),results=holder.querySelector('[data-results]');
      function draw(){
        keyword=input.value;
        results.innerHTML=items.filter(r=>(r.name+r.employee_no).includes(keyword.trim())).map(r=>`<article class="admin-row" data-id="${r.id}">
          <div><strong>${esc(r.name)} · ${esc(r.employee_no)}</strong> <span class="badge">${r.enabled?'启用':'停用'}</span>
          <p>${r.circles===null?'全部景点圈':esc(circles().filter(c=>r.circles.includes(c.id)).map(c=>c.name).join('、'))} · 已开通 ${r.features.length} 项</p></div>
          <div class="actions"><button class="primary" data-action="grant">权限管理</button><button class="secondary" data-action="reset">重置密码</button>
          <button class="secondary" data-action="${r.enabled?'disable':'enable'}">${r.enabled?'停用':'启用'}</button></div></article>`).join('')||'<p class="empty">暂无匹配的 ADMIN 账号</p>';
      }
      input.oninput=draw;draw();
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
              lockWhileSubmitting:true,onReady:form=>bindGrant(form,null,row),onSubmit:form=>save(form.readAdminGrant())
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
