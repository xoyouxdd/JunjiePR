// Versioned scoring rules. Existing HR navigation and edit permissions remain intact.
import {api} from './api.js';
import {state} from './state.js';
import {beginViewRequest,deferredModule} from './context.js';

const loadEditor=deferredModule('score-editor',()=>import('./score-editor.js'));
const editButtons='[data-add],[data-edit],[data-delete],[data-enable],[data-save-levels],[data-save-rates]';

export async function renderScoreSettings(firstRead){
 const request=beginViewRequest();
 const initial=await (firstRead??api('/api/hr/scoring-config'));
 if(!request.isCurrent())return;
 if(!request.write(`<div id="scoreRuleWorkbench"><div class="ss-titlebar"><div><div class="ss-crumb">结算 / 计分规则</div><h1>分值设置</h1><p>按人群配置加分规则，独立管理扣分等级、叠加方式与登记范围。</p></div><span class="ss-preview-tag" data-edit-scope>全局规则</span></div>
 <div class="ss-scope"><span>全景点圈统一规则</span><span class="ss-scope-note">变更按生效日期留存，历史记录保留原分值</span></div>
 <div class="ss-tabs" role="tablist" aria-label="计分人群与规则"><button type="button" class="cursor-interaction" role="tab" id="sr-frontline" data-tab="frontline" aria-selected="true" aria-controls="sr-panel"><strong>小伙伴加分</strong><small>被认可人 CM / TR</small></button><button type="button" class="cursor-interaction" role="tab" id="sr-supervisor" data-tab="supervisor" aria-selected="false" aria-controls="sr-panel"><strong>主管加分</strong><small>被认可人 主管本职</small></button><button type="button" class="cursor-interaction" role="tab" id="sr-deductions" data-tab="deductions" aria-selected="false" aria-controls="sr-panel"><strong>减分设置</strong><small>类别 · 等级 · 登记范围</small></button></div>
 <section id="sr-panel" role="tabpanel" aria-labelledby="sr-frontline"></section><div class="ss-message" role="status" aria-live="polite" hidden></div>
</div>`))return;


 const root=document.getElementById('scoreRuleWorkbench'),panel=root.querySelector('#sr-panel'),notice=root.querySelector('.ss-message');
 let configRevision=initial.revision,canEdit=initial.can_edit,dateSequence=0,protocol=initial.editor_protocol;
 const esc=v=>String(v).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;');
 const btn=(text,attr='',cls='')=>`<button type="button" class="cursor-interaction ${cls}" ${attr}>${text}</button>`;
 const select=(name,options,value)=>`<select name="${name}">${options.map(([v,t])=>`<option value="${v}" ${String(v)===String(value)?'selected':''}>${t}</option>`).join('')}</select>`;
 function hydrate(response,tab='frontline',operator='all'){
  return {tab,date:response.date,operator,
    gain:Object.fromEntries(['frontline','supervisor'].map(scope=>[scope,response.recognition[scope].map(c=>({...c,id:c.code,used:true,mode:c.dedicated?'dedicated':c.mode}))])),
    rates:Object.fromEntries(['frontline','supervisor'].map(scope=>[scope,response.roles[scope].map(r=>r.score)])),
    levels:['STATEMENT','MEMO','WARNING_1','WARNING_2'].map(code=>response.levels.find(r=>r.code===code).score),loss:response.deduction.map(c=>({...c,id:c.code,loss:true,used:true}))};
 }
 let data=hydrate(initial),ready=true;
 const saving={busy:false};
 let editor=null,controls=null,action=0;
 function resetEditor(){
  ++action;
  editor=null;
  controls=null;
 }
 function invalidateDate(){
  ++dateSequence;
  ready=false;
  resetEditor();
  // Keep the date input mounted until its change event, but immediately
  // invalidate confirmations and any editor import still in flight.
  panel.querySelectorAll('button,select,input:not([data-date])').forEach(el=>el.disabled=true);
 }
 async function reload(day=data.date,saved=false){
  invalidateDate();
  const seq=dateSequence;
  notice.hidden=true;
  panel.innerHTML=`<div class="sr-toolbar"><label class="sr-date">生效日期<input data-date type="date" value="${esc(day)}" aria-label="规则生效日期"></label><span role="status">正在读取分值…</span></div>`;
  try{
   if(!day)throw new Error('请选择完整的生效日期。');
   const response=await api('/api/hr/scoring-config?'+new URLSearchParams({on_date:day}));
   if(!active()||seq!==dateSequence)return false;
   if(response.date!==day||!response.revision)throw new Error('返回的生效日期或版本不正确。');
   data=hydrate(response,data.tab,data.operator);
   configRevision=response.revision;
   protocol=response.editor_protocol;
   canEdit=response.can_edit;
   ready=true;
   render();
   return true;
  }catch(error){
   if(!active()||seq!==dateSequence)return false;
   ready=false;
   panel.querySelector('[role=status]').innerHTML=btn('重新加载','data-retry-date');
   message((saved?'已保存，但刷新失败。':'')+error.message+' 当前日期的分值未加载，已暂停编辑。');
   return false;
  }
 }
 function message(text){notice.textContent=text;notice.hidden=false;}
 function heading(title,help,action=''){return `<div class="ss-section-head"><div><h2>${title}</h2><p class="ss-help">${help}</p></div>${action}</div>`;}
 function rateDetails(){const manager=data.tab==='supervisor',names=manager?['TA GSM','GSM','AM','OM']:['TA主管','主管','TA GSM','GSM','AM','OM'];return `<details class="sr-role-rates"><summary class="cursor-interaction">认可人角色分值 · ${manager?'主管获认可':'CM/TR获认可'}（展开设置）</summary><div class="sr-rategrid">${names.map((name,i)=>`<label>${name}签发 / 分<input type="number" min="0" step="0.01" value="${data.rates[data.tab][i]}" data-role-rate="${i}" aria-label="${name}签发分值"></label>`).join('')}</div><div class="sr-rate-note">仅用于“按认可人角色”类别；固定分值类别单独设置。${manager?'代理TA GSM期间保留现有签发人限制。':''}</div><div class="sr-level-foot">${btn('保存角色分值','data-save-rates','ss-primary')}</div></details>`;}
 function gainEditor(){if(!editor||editor.loss||controls?.confirming)return '';if(editor.mode==='dedicated')return `<section class="sr-editor"><div class="sr-editor-title"><h3>POC特别贡献</h3>${btn('关闭','data-cancel-editor')}</div><p class="ss-help">保留现有专用开具入口，不并入普通认可类别。专用授权、分值与审核流程需一并维护。</p></section>`;const c=editor;return `<form class="sr-editor" data-rule-form><div class="sr-editor-title"><h3>${c.fresh?'新增加分类别':esc(c.name)+' · 计分规则'}</h3><span class="ss-person-tag">${data.tab==='frontline'?'被认可人：CM / TR':'被认可人：主管'}</span></div><div class="ss-fields"><label>类别名称<input name="name" required maxlength="30" value="${esc(c.name)}" placeholder="例如：特别服务认可"></label><label>每次计分方式${select('mode',[['role','按认可人角色分值'],['fixed','固定分值']],c.mode)}</label><label data-fixed-field>每次固定加分<input type="number" name="score" min="0" step="0.01" value="${c.score}"></label></div><fieldset><legend>每月计分限制</legend><label class="sr-check"><input type="checkbox" name="countEnabled" ${c.count!==null?'checked':''}>每人每月最多计分<input name="count" aria-label="每月计分次数" type="number" min="1" step="1" value="${c.count||1}">次</label><label class="sr-inline-label" data-count-overflow>超过次数${select('overflow',[['zero','允许登记，重复不再加分'],['block','拦截重复登记']],c.overflow)}</label><label class="sr-check"><input type="checkbox" name="capEnabled" ${c.cap!==null?'checked':''}>每人每月本类别最多加<input name="cap" aria-label="每月类别分值上限" type="number" min="0.01" step="0.01" value="${c.cap||5}">分</label><p class="ss-help">次数限制与分值封顶可单独启用，也可同时使用；按员工、类别及认可月份统计。</p></fieldset><div class="sr-summary" data-live-summary aria-live="polite"></div><p class="ss-error" role="alert" data-editor-error hidden></p><div class="ss-editor-actions">${btn('取消','data-cancel-editor')}<button type="submit" class="ss-primary cursor-interaction">预览变更</button></div></form>`;}
 function lossEditor(){if(!editor?.loss||controls?.confirming)return '';const c=editor;return `<form class="sr-editor" data-rule-form><div class="sr-editor-title"><h3>${c.fresh?'新增减分类别':esc(c.name)+' · 减分规则'}</h3></div><div class="ss-fields"><label>类别名称<input name="name" maxlength="30" required value="${esc(c.name)}"></label><label>每次扣分方式${select('mode',[['level','按处分等级扣分'],['fixed','固定扣分']],c.mode)}</label><label data-fixed-field>每次扣减分值<input type="number" min="0.01" step="0.01" name="score" value="${c.score}"></label><label>多次记录如何计分${select('repeat',[['sum','独立事件逐条累计扣分'],['upgrade','重复处分按升级规则处理']],c.repeat)}</label><label data-upgrade-field>重复判定范围<input value="${esc((c.group||[]).map(id=>data.loss.find(row=>row.id===id)?.name||'本类别').join(' / ')||'本类别')}" readonly></label></div><div data-upgrade-field class="sr-current">重复升级按现有3个月判定窗口；第二份声明与升级结果联动，避免来源记录重复计分。</div><fieldset><legend>哪些角色可以登记此类别</legend><div class="sr-role-checks"><label class="sr-check"><input type="checkbox" name="direct" ${c.direct?'checked':''}>TA主管 / 主管</label><label class="sr-check"><input type="checkbox" name="manager" ${c.manager?'checked':''}>TA GSM / GSM</label></div><p class="ss-help">主管仅可登记声明等级；类别可见范围不改变原有人员范围和处分权限。</p></fieldset><div class="sr-summary" data-live-summary aria-live="polite"></div><p class="ss-error" role="alert" data-editor-error hidden></p><div class="ss-editor-actions">${btn('取消','data-cancel-editor')}<button type="submit" class="ss-primary cursor-interaction">预览变更</button></div></form>`;}
 function ruleSummary(c){if(c.loss)return `${c.mode==='level'?'按声明/备忘录/一级警告/二级警告扣分':'固定扣减'+Number(c.score).toFixed(2)+'分'}；${c.repeat==='sum'?'独立事件逐条累计':'重复处分按3个月窗口升级'}；${c.direct?'主管可登记':'主管不可登记'}，${c.manager?'GSM/TA GSM可登记':'GSM/TA GSM不可登记'}。`;return `${c.mode==='fixed'?'每次固定加'+Number(c.score).toFixed(2)+'分':'每次按认可人角色加分'}；${c.count!==null?'每月最多计分'+c.count+'次，超过后'+(c.overflow==='zero'?'记0分':'拦截登记'):'不限制月计分次数'}；${c.cap!==null?'本类别每月最多加'+Number(c.cap).toFixed(2)+'分，超过部分不计分':'不设类别月度分值上限'}。`;}
 function gainView(){const rows=data.gain[data.tab];return `<div class="ss-section">${heading('加分类别与计分规则','先选类别，再设置每次分值、月度次数和分值上限。',btn('+ 新增类别','data-add','ss-primary'))}<div class="sr-toolbar"><label class="sr-date">生效日期<input data-date type="date" value="${esc(data.date)}" aria-label="规则生效日期"></label><span class="ss-person-tag">${data.tab==='frontline'?'小伙伴 CM / TR':'主管本职'}</span></div>${rateDetails()}${gainEditor()}${controls?.confirmView()||''}<div class="sr-rulehead"><span>加分类别</span><span>每次计分方式</span><span>月度规则</span><span style="text-align:right">操作</span></div>${rows.map(c=>`<div class="sr-rulerow ${c.active?'':'ss-disabled'}"><div><strong>${esc(c.name)}</strong><small>${c.active?'已启用':'已停用'}</small></div><div><span class="sr-rulepill ${c.mode==='fixed'?'fixed':''}">${c.mode==='fixed'?'固定 '+c.score.toFixed(2)+' 分':c.mode==='role'?'按认可人角色':'专用开具规则'}</span></div><div>${c.mode==='dedicated'?'保留专用流程':c.cap!==null?'每月本项上限 '+c.cap.toFixed(2)+' 分':c.count!==null?'每月最多计分 '+c.count+' 次':'月次数、分值不限'}<small>${c.mode==='dedicated'?'专用入口管理':c.count!==null?'超过次数'+(c.overflow==='zero'?'记0分':'拦截登记'):c.cap!==null?'超过部分不再加分':'可单独设置月度限制'}</small></div><div class="sr-actions">${btn(c.mode==='dedicated'?'查看':'配置',`data-edit="${esc(c.id)}"`)}${c.mode==='dedicated'?'':c.active?btn('删除',`data-delete="${esc(c.id)}"`,'ss-danger'):btn('启用',`data-enable="${esc(c.id)}"`)}</div></div>`).join('')}<div class="sr-notes">安全、礼仪、包容、效率、演出分别按类别封顶。两种月度限制独立配置，不与签发人角色混淆。</div></div>`;}
 function lossView(){const active=data.loss.filter(c=>c.active),direct=active.filter(c=>c.direct).length,manager=active.filter(c=>c.manager).length,rows=data.loss.filter(c=>data.operator==='all'||c.active&&c[data.operator]);return `<div class="ss-section">${heading('减分类别与登记范围','分开设置扣分依据、重复处理及可登记角色。',btn('+ 新增类别','data-add','ss-primary'))}<div class="sr-toolbar"><label class="sr-preview-select">登记端预览<select data-operator><option value="all" ${data.operator==='all'?'selected':''}>全部类别（${active.length}）</option><option value="direct" ${data.operator==='direct'?'selected':''}>主管 / TA主管（${direct}）</option><option value="manager" ${data.operator==='manager'?'selected':''}>GSM / TA GSM（${manager}）</option></select></label><label class="sr-date">生效日期<input data-date type="date" value="${esc(data.date)}" aria-label="规则生效日期"></label></div>${lossEditor()}${controls?.confirmView()||''}<div class="sr-rulehead"><span>减分类别</span><span>扣分与重复处理</span><span>可登记角色</span><span style="text-align:right">操作</span></div>${rows.map(c=>`<div class="sr-rulerow ${c.active?'':'ss-disabled'}"><div><strong>${esc(c.name)}</strong><small>${c.active?'已启用':'已停用'}</small></div><div>${c.mode==='level'?'按处分等级扣分':'每次扣 '+c.score.toFixed(2)+' 分'}<small>${c.repeat==='upgrade'?'3个月内重复升级':'独立事件可累计'}</small></div><div>${c.direct?'主管 / TA主管':'主管不可登记'}<small>${c.manager?'GSM / TA GSM可登记':'GSM / TA GSM不可登记'}</small></div><div class="sr-actions">${btn('配置',`data-edit="${esc(c.id)}"`)}${c.active?btn('删除',`data-delete="${esc(c.id)}"`,'ss-danger'):btn('启用',`data-enable="${esc(c.id)}"`)}</div></div>`).join('')}<div class="sr-notes">当前主管端比经理端少两类：迟到30分钟以上、早退30分钟以上。登记角色与被扣分人群是两个维度。</div></div><details class="ss-section sr-levels"><summary class="cursor-interaction" style="padding:16px 18px">处分等级与扣分分值（展开设置）</summary><div class="sr-level-list">${['声明','备忘录','一级警告','二级警告'].map((name,i)=>`<label>${name} / 分<input type="number" min="0" step="0.01" data-level="${i}" value="${data.levels[i]}"></label>`).join('')}</div><div class="sr-level-foot">主管只可登记声明；经理按现有权限选择处分等级。重复升级与两次声明合并须保留来源关联。<div style="margin-top:12px">${btn('预览等级变更','data-save-levels','ss-primary')}</div></div></details>`;}
 function render(){root.querySelectorAll('[data-tab]').forEach(el=>el.setAttribute('aria-selected',String(data.tab===el.dataset.tab)));panel.setAttribute('aria-labelledby','sr-'+data.tab);panel.innerHTML=data.tab==='deductions'?lossView():gainView();updateEditor();root.querySelector('[data-edit-scope]').textContent=canEdit?'最高管理员可编辑':'当前账号只读';if(!canEdit){panel.querySelectorAll('[data-add],[data-delete],[data-enable],[data-save-rates],[data-save-levels],[type=submit]').forEach(el=>el.hidden=true);panel.querySelectorAll('.sr-editor input,.sr-editor select,[data-role-rate],[data-level]').forEach(el=>el.disabled=true);}}
 function readEditor(){const form=panel.querySelector('[data-rule-form]');if(!form)return null;const f=new FormData(form);if(editor.loss)return {...editor,name:String(f.get('name')||'').trim(),mode:f.get('mode'),score:Number(f.get('score')),repeat:f.get('repeat'),group:editor.group||[],direct:f.has('direct'),manager:f.has('manager')};return {...editor,name:String(f.get('name')||'').trim(),mode:f.get('mode'),score:Number(f.get('score')),count:f.has('countEnabled')?Number(f.get('count')):null,cap:f.has('capEnabled')?Number(f.get('cap')):null,overflow:f.get('overflow')};}
 function updateEditor(){const form=panel.querySelector('[data-rule-form]');if(!form)return;if(!editor.loss){form.elements.count.disabled=!form.elements.countEnabled.checked;form.elements.cap.disabled=!form.elements.capEnabled.checked;}const c=readEditor();if(editor.loss){const direct=form.elements.direct;const locked=c.mode==='fixed'||['ATT_LATE_OVER_30','ATT_EARLY_LEAVE_OVER_30'].includes(editor.id);direct.disabled=locked;if(locked)direct.checked=false;c.direct=direct.checked;}form.querySelectorAll('[data-fixed-field]').forEach(el=>el.hidden=c.mode!=='fixed');form.querySelectorAll('[data-upgrade-field]').forEach(el=>el.hidden=c.repeat!=='upgrade');if(!editor.loss){form.querySelector('[data-count-overflow]').hidden=c.count===null;form.elements.count.disabled=c.count===null;form.elements.cap.disabled=c.cap===null;}form.querySelector('[data-live-summary]').innerHTML='<strong>生效后的计分说明</strong><span></span>';form.querySelector('[data-live-summary] span').textContent=ruleSummary(c);}
 function collection(){return data.tab==='deductions'?data.loss:data.gain[data.tab];}

 const owner=state.me,revision=owner?.admin_revision;
 const active=()=>request.isCurrent()&&root.isConnected&&owner===state.me&&revision===state.me?.admin_revision;
 const validDate=()=>active()&&ready&&panel.querySelector('[data-date]')?.value===data.date;
 function prepare(event){
  if(controls||!canEdit||!active()||!event.target.closest(editButtons+', [data-role-rate],[data-level]'))return;
  const net=navigator.connection;
  if(document.hidden||net?.saveData||['slow-2g','2g'].includes(net?.effectiveType))return;
  void loadEditor().catch(()=>{});
 }
 for(const type of ['pointerover','focusin','pointerdown'])panel.addEventListener(type,prepare);

 async function edit(target,invoke){
  if(!canEdit||saving.busy||!validDate())return;
  if(!controls){
   const intent=++action;
   let module;
   try{module=await loadEditor();}
   catch(error){
    if(active()&&intent===action)message(error.message+' 请再次点击原操作重试。');
    return;
   }
   if(!validDate()||intent!==action||!panel.contains(target))return;
   if(protocol!==1||module.editorProtocol!==protocol||!configRevision){
    message('分值设置页面与服务版本不一致，已暂停保存。请刷新工作台后重新核对。');
    return;
   }
   controls=module.createScoreEditor({panel,notice,data,configRevision,canEdit,request,reload,message,render,btn,esc,saving,validDate,protocol,
    collection,ruleSummary,readEditor,setEditor:value=>{editor=value;}});
  }
  invoke(controls);
 }
 root.addEventListener('input',event=>{
  if(event.target.matches('[data-date]')){invalidateDate();return;}
  if(event.target.closest('[data-rule-form]')){++action;updateEditor();}
 });
 root.addEventListener('change',async event=>{
  if(event.target.matches('[data-date]')){
   await reload(event.target.value);
   return;
  }
  if(!ready)return;
  if(event.target.matches('[data-operator]')){data.operator=event.target.value;resetEditor();render();}
  if(event.target.closest('[data-rule-form]'))updateEditor();
 });
 root.addEventListener('click',event=>{
  const button=event.target.closest('button');
  if(!button||!active())return;
  if(button.hasAttribute('data-retry-date')){void reload(panel.querySelector('[data-date]').value);return;}
  if(!validDate()||saving.busy)return;
  if(button.dataset.tab){data.tab=button.dataset.tab;resetEditor();notice.hidden=true;render();return;}
  if(button.hasAttribute('data-cancel-editor')){resetEditor();render();return;}
  // Keep form fields and live feedback synchronous, even on the first tap.
  if(button.dataset.edit||(button.hasAttribute('data-add')&&canEdit)){
   resetEditor();
   if(button.hasAttribute('data-add')||collection().find(c=>c.id===button.dataset.edit)?.mode!=='dedicated')prepare(event);
   if(button.hasAttribute('data-add')){editor=data.tab==='deductions'?{id:'new-'+Date.now(),name:'',loss:true,fresh:true,mode:'level',score:1,repeat:'sum',group:[],direct:true,manager:true,used:false,active:true}:{id:'new-'+Date.now(),name:'',fresh:true,mode:'fixed',score:3,count:null,cap:null,overflow:'zero',used:false,active:true};render();panel.querySelector('[name=name]').focus();return;}
   if(button.dataset.edit){editor={...collection().find(c=>c.id===button.dataset.edit),loss:data.tab==='deductions'};render();panel.querySelector('.sr-editor').scrollIntoView({block:'nearest'});return;}
  }
  if(button.matches('[data-delete],[data-enable],[data-save-levels],[data-save-rates],[data-cancel-confirm],[data-commit]')){
   void edit(button,handler=>handler.click(button));
  }
 });
 root.addEventListener('submit',event=>{
  if(!event.target.matches('[data-rule-form]'))return;
  event.preventDefault();
  void edit(event.target,handler=>handler.submit(event.target));
 });
 render();
}
