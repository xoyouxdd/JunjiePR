// Only an explicit change can open a confirmation or save a policy.
import { api, json } from './api.js';
import { state } from './state.js';
import { toast } from './toast.js';

export const editorProtocol=1;
export function createScoreEditor({panel,notice,data,configRevision,canEdit,request,reload,message,render,btn,esc,saving,validDate,protocol,collection,ruleSummary,readEditor,setEditor}){
 let pending=null;
 function save(path,body){
  const options=json('POST',body);
  options.headers['X-Score-Editor']=editorProtocol+'/'+data.date;
  return api(path,options);
 }
 function change(kind,scope,code,policy){return {revision:configRevision,kind,scope,code,effective_date:data.date,policy};}
 async function commit(){
  if(!canEdit||saving.busy||!pending)return;
  if(protocol!==editorProtocol||typeof validDate!=='function'){
   message('分值设置页面版本已变化，未提交修改。请刷新工作台后重新核对。');
   return;
  }
  if(!validDate())return;
  saving.busy=true;notice.hidden=true;
  const dateInput=panel.querySelector('[data-date]');
  dateInput.disabled=true;
  try{
   let body;
   if(pending.type==='rates'||pending.type==='levels'){
    const kind=pending.type==='rates'?'role':'level',scope=kind==='role'?data.tab:'all';
    const codes=kind==='level'?['STATEMENT','MEMO','WARNING_1','WARNING_2']:data.tab==='frontline'?['TA_SUPERVISOR','SUPERVISOR','TA_GSM','GSM','AM','OM']:['TA_GSM','GSM','AM','OM'];
    const values=pending.rates||pending.levels;
    await save('/api/hr/scoring-config/batch',{revision:configRevision,changes:codes.map((code,i)=>change(kind,scope,code,{score:values[i]}))});
   }else{
    const c=pending.rule,loss=data.tab==='deductions';
    const fields=loss?['name','active','mode','score','repeat','group','direct','manager']:['name','active','mode','score','count','cap','overflow'];
    const policy=Object.fromEntries(fields.map(key=>[key,c[key]]));
    if(pending.type==='delete')policy.active=false;
    body=change(loss?'deduction':'recognition',loss?'all':data.tab,c.fresh?'':c.id,policy);
    await save('/api/hr/scoring-config',body);
   }
   if(!request.isCurrent())return;
   if(await reload(data.date,true))message('规则已保存，按所选生效日期用于新登记；历史记录保持原计分结果。');
   const options=await api('/api/options');if(request.isCurrent())state.options=options;
  }catch(error){
   if(!request.isCurrent())return;
   if(error.status===409&&validDate()){
    message(error.message+'。本次修改未保存，请先保留预览中的改动。重新读取将清除当前编辑。');
    const retry=document.createElement('button');
    retry.type='button';retry.className='ss-primary';retry.textContent='重新读取当前日期';
    retry.onclick=()=>{if(validDate()&&!saving.busy)void reload(data.date);};
    notice.append(retry);
    panel.querySelector('[data-commit]')?.setAttribute('disabled','');
    notice.scrollIntoView({block:'nearest'});
   }else{message(error.message);toast(error.message,true);}
  }
  finally{saving.busy=false;dateInput.disabled=false;}
 }
 function changedScores(){
  const levels=pending.type==='levels';
  const before=levels?data.levels:data.rates[data.tab],after=levels?pending.levels:pending.rates;
  const labels=levels?['声明','备忘录','一级警告','二级警告']:data.tab==='frontline'?['TA主管','主管','TA GSM','GSM','AM','OM']:['TA GSM','GSM','AM','OM'];
  const changes=after.flatMap((value,i)=>Number(before[i])===value?[]:[labels[i]+' '+before[i]+' → '+value+' 分']);
  return (changes.join('，')||'各项分值与所选日期一致')+'。'+(levels?'主管仍只可登记声明。':'仅更新当前被认可人群的角色分值。');
 }
 function confirmView(){if(!pending)return '';const text=pending.type==='delete'?'将停用此类别，不再用于新登记；历史记录和分值保留。':(pending.type==='rates'||pending.type==='levels')?changedScores():ruleSummary(pending.rule);return `<section class="ss-confirm"><h3>${pending.type==='delete'?'确认删除 / 停用':'确认规则变更'}${pending.rule?' · '+esc(pending.rule.name):''}</h3><p>${esc(text)}</p><p style="margin-top:8px">生效日期：${esc(data.date)}。历史记录保留原计分结果。</p><div class="ss-editor-actions">${btn('返回','data-cancel-confirm')}${btn(pending.type==='delete'?'确认处理':'确认生效','data-commit',pending.type==='delete'?'ss-danger':'ss-primary')}</div></section>`;}
 function click(button){
  if(button.dataset.delete){pending={type:'delete',rule:{...collection().find(c=>c.id===button.dataset.delete)}};setEditor(null);render();panel.querySelector('[data-commit]').focus();return;}
  if(button.dataset.enable){pending={type:'rule',rule:{...collection().find(c=>c.id===button.dataset.enable),active:true}};render();panel.querySelector('[data-commit]').focus();return;}
  if(button.hasAttribute('data-save-levels')){const levels=[...panel.querySelectorAll('[data-level]')].map(input=>Number(input.value));if(levels.some(v=>!isFinite(v)||v<0)){message('请填写有效的非负扣分值。');return;}pending={type:'levels',levels};render();panel.querySelector('[data-commit]').focus();return;}
  if(button.hasAttribute('data-save-rates')){const rates=[...panel.querySelectorAll('[data-role-rate]')].map(input=>Number(input.value));if(rates.some(v=>!isFinite(v)||v<0)){message('请填写有效的非负角色分值。');return;}pending={type:'rates',rates};render();panel.querySelector('[data-commit]').focus();return;}
  if(button.hasAttribute('data-cancel-confirm')){pending=null;render();return;}
  if(button.hasAttribute('data-commit')){void commit();}
 }
 function submit(form){
  const rule=readEditor(),error=form.querySelector('[data-editor-error]');let reason='';if(!rule.name||collection().some(c=>c.id!==rule.id&&c.name===rule.name))reason='请输入不重复的类别名称。';else if(rule.mode==='fixed'&&(!isFinite(rule.score)||rule.score<0))reason='固定分值须为有效非负数字。';else if(!rule.loss&&(rule.count!==null&&(!Number.isInteger(rule.count)||rule.count<1)||rule.cap!==null&&(!isFinite(rule.cap)||rule.cap<=0)))reason='请填写有效的月度次数或分值上限。';else if(rule.loss&&!rule.direct&&!rule.manager)reason='至少保留一个可登记角色。';if(reason){error.hidden=false;error.textContent=reason;return;}setEditor(rule);pending={type:'rule',rule};render();panel.querySelector('[data-commit]').focus();
 }
 return {confirmView,click,submit,get confirming(){return !!pending;}};
}
