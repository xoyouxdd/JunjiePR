import { api, json } from './api.js';
import { beginViewRequest, registerPageCleanup } from './context.js';
import { bindDialogLayer } from './dialogs.js';
import { esc, fmt, monthNow, portalPath } from './format.js';
import { app, has, state } from './state.js';
import { toast } from './toast.js';

const endpoint='/api/quarterly-efficiency';
const slots={frontline:{heat:'热力',dwarf:'矮人',bear:'小熊',pot:'罐子'},supervisor:{supervisors:'主管名单'}};
const titles={frontline:'CM/TR',supervisor:'主管 / TA 主管'};
const score=value=>`${fmt(value)} 分`;
const delta=value=>`${value>0?'+':''}${value} 点`;
const time=value=>value.replace('T',' ').slice(0,16);
const unresolved=file=>file.issues.filter(issue=>!issue.handled).length;

export function renderQuarterlyEfficiency(){
  const request=beginViewRequest(), batches=new Map();
  const [currentYear,currentMonth]=monthNow().split('-').map(Number);
  const archiveAdmin=has('ARCHIVED_SCORE_CORRECT');
  const canPost=state.me.admin_features?.includes('quarter')||archiveAdmin||['GSM','TA_GSM'].includes(state.me.role_code);
  const tabs=canPost?{...titles,history:'入账记录'}:{frontline:titles.frontline,history:'入账记录'};
  let year=currentYear, quarter=Math.ceil(currentMonth/3), entry='frontline', dialog;
  const focus=state.quarterlyCorrection;
  delete state.quarterlyCorrection;
  if(archiveAdmin&&focus?.quarter){[year,quarter]=focus.quarter.split('-Q').map(Number);entry=focus.entry;}
  const key=()=>`${year}-Q${quarter}`;
  const scope=()=>{
    const id=`${key()}-${entry}`;
    if(!batches.has(id))batches.set(id,{files:{},fileErrors:{},previous:undefined,history:undefined,fileLimitMB:10,busy:false,loading:false,needsStatus:false,error:''});
    return batches.get(id);
  };
  registerPageCleanup(()=>dialog?.close());

  function openDialog(title,body,action,actionText){
    const overlay=document.createElement('div');
    overlay.className='modal-overlay';
    overlay.innerHTML=`<section class="modal-card quarterly-efficiency-dialog" role="dialog" aria-modal="true" aria-label="${esc(title)}">
      <div class="quarterly-efficiency-heading"><h3>${esc(title)}</h3><button type="button" class="secondary" data-close>关闭</button></div>
      <div class="quarterly-efficiency-dialog-body">${body}</div>
      <div class="modal-actions"><button type="button" class="primary" data-confirm>${esc(actionText)}</button></div>
    </section>`;
    document.body.appendChild(overlay);
    const close=overlay.querySelector('[data-close]'),confirm=overlay.querySelector('[data-confirm]');
    let pending=false;
    const layer=bindDialogLayer(overlay,{initialFocus:close,allowClose:()=>!pending,onClose:()=>{dialog=null;}});
    dialog=layer;
    close.onclick=()=>layer.close();
    confirm.onclick=async()=>{
      pending=true;confirm.disabled=true;close.disabled=true;
      try{await action(overlay);pending=false;layer.close();}
      catch(error){
        if(request.isCurrent())toast(error.message,true);
        if(error.status===409){
          pending=false;layer.close();
          if(request.isCurrent())void loadStatus();
        }
      }
      finally{
        pending=false;confirm.disabled=false;close.disabled=false;
        if(!request.isCurrent())layer.close();
      }
    };
    return {overlay,confirm};
  }

  function reviewFile(file,slot,current){
    const period=key(), expectedEntry=entry;
    const {overlay,confirm}=openDialog(`核对${slots[entry][slot]}文件`,file.issues.map(issue=>`<article class="notice quarterly-efficiency-issue">
      <strong>第 ${issue.line} 行 · ${esc(issue.reason)}</strong>
      <p>文件 ${esc(issue.number)} · ${esc(issue.name)} · ${score(issue.points/2)}</p>
      ${issue.system_number?`<p>系统档案 ${esc(issue.system_number)} · ${esc(issue.system_name)}</p>`:''}
      <label>处理方式<select data-line="${issue.line}"><option value="">请选择</option><option value="skip">跳过这行</option>${issue.can_use?'<option value="use">按系统档案导入</option>':''}</select></label>
    </article>`).join(''),async review=>{
      const decisions=Object.fromEntries([...review.querySelectorAll('[data-line]')].map((field,index)=>[
        field.dataset.line,{choice:field.value,fingerprint:file.issues[index].fingerprint}
      ]));
      const updated=await api(`${endpoint}/files/${slot}/review`,json('POST',{quarter:period,entry:expectedEntry,month:current.month,token:file.token,decisions}));
      current.files[slot]=updated;
      if(request.isCurrent()&&scope()===current)draw();
    },'完成核对');
    const fields=[...overlay.querySelectorAll('[data-line]')];
    const update=()=>{confirm.disabled=fields.some(field=>!field.value);};
    fields.forEach((field,index)=>{field.value=file.issues[index].decision||'';field.onchange=update;});
    update();
  }

  async function loadStatus(){
    const current=scope(),history=entry==='history',params=new URLSearchParams({quarter:key()});
    if(current.busy||current.loading){draw();return;}
    if(!history)params.set('entry',entry);
    current.loading=true;
    current.error='';draw();
    try{
      const data=await api(`${endpoint}/${history?'history':'status'}?${params}`);
      if(history)current.history=data.records;
      else{
        current.month=data.month;current.previous=data.batch;current.files=data.files||{};
        current.fileLimitMB=data.file_limit_mb??10;
        current.needsStatus=false;
      }
    }
    catch(error){
      current.error=current.needsStatus?'已入账，文件状态刷新失败。刷新后可继续操作。':error.message;
    }
    finally{
      current.loading=false;
      if(request.isCurrent()&&scope()===current)draw();
    }
  }

  async function saveMonth(current, month){
    if(!canPost||current.busy||current.loading||current.previous!==null||month===current.month)return;
    const payload={quarter:key(),entry,month,previous_month:current.month};
    current.busy=true;current.error='';draw();
    let refresh=false;
    try{
      await api(`${endpoint}/month`,json('PUT',payload));
      current.month=month;
      refresh=true;
    }catch(error){
      if(error.status===409){
        refresh=true;
        if(request.isCurrent()&&scope()===current)toast(error.message,true);
      }else current.error=error.message;
    }finally{
      current.busy=false;
      if(refresh){
        current.previous=undefined;
        current.monthDraft=undefined;
      }
      if(request.isCurrent()&&scope()===current){
        if(refresh)await loadStatus();
        else draw();
      }
    }
  }

  async function checkFile(slot,file){
    const current=scope(),input=new FormData();
    if(current.busy||current.loading||current.needsStatus)return;
    if(file.size>current.fileLimitMB*1024*1024){
      current.fileErrors[slot]={name:file.name,message:`单份文件不能超过 ${current.fileLimitMB} MB。`};
      draw();
      return;
    }
    input.set('quarter',key());input.set('entry',entry);input.set('slot',slot);input.set('file',file);
    input.set('month',current.month);
    input.set('previous_token',current.files[slot]?.token||'');
    current.busy=true;current.error='';draw();
    try{
      const checked=await api(`${endpoint}/files`,{method:'POST',body:input});
      current.files[slot]=checked;
      delete current.fileErrors[slot];
      if(request.isCurrent()&&scope()===current){
        if(checked.issues.length)reviewFile(checked,slot,current);
        else toast('共享文件已提交');
      }
    }catch(error){current.fileErrors[slot]={name:file.name,message:error.message};}
    finally{current.busy=false;if(request.isCurrent()&&scope()===current)draw();}
  }

  function previewMarkup(plan){
    const counts=plan.rows.reduce((out,row)=>{
      if(row.removed)out.removed++;
      else if(row.old_score!==row.score)out.changed++;
      return out;
    },{removed:0,changed:0});
    return `<p class="notice">计入 <strong>${esc(plan.month)}</strong> · ${plan.count} 人 · PR 合计 ${score(plan.total_score)} · 积点净调整 ${delta(plan.points_delta)}
      ${plan.previous?`<br>分值有变化 ${counts.changed} 人 · 本次移除 ${counts.removed} 人。移除项会退出当前入口的计分。`:''}</p>
      <div class="quarterly-efficiency-results">${plan.rows.map(row=>`<article class="record-card"><div class="quarterly-efficiency-heading"><strong>${esc(row.name)} · ${esc(row.number)}</strong><strong>${row.removed?'移除':score(row.score)}</strong></div>
      <p>${esc(row.label)} · ${esc(row.source)} · 计入 ${esc(row.population)}${plan.previous?` · 原 ${score(row.old_score)}`:''}</p>
      ${row.loa_excluded?`<p class="field-hint">本月按 LOA 不计 PR · 文件 ${score(row.file_score)} · 本次发放 0 积点</p>`:''}
      <small>活动积点 ${delta(row.points_delta)}${row.shortfall?` · 应扣 ${-row.points_due} 点，实扣 ${-row.points_delta} 点，可用余额 0 点`:''}</small></article>`).join('')}</div>
      ${plan.issues.length?`<p class="field-hint">已复核异常 ${plan.issues.length} 条，其中跳过 ${plan.issues.filter(issue=>issue.decision==='skip').length} 条。</p>`:''}`;
  }

  async function preview(){
    const current=scope();
    if(!canPost||current.busy||current.loading||current.needsStatus||Object.keys(current.fileErrors).length)return;
    const payload={quarter:key(),entry,month:current.month,files:Object.fromEntries(Object.entries(current.files).map(([slot,file])=>[slot,file.token]))};
    current.busy=true;current.error='';draw();
    try{
      const plan=await api(`${endpoint}/preview`,json('POST',payload));
      if(!request.isCurrent()||scope()!==current)return;
      if(plan.pending){
        for(const [slot,file] of Object.entries(current.files))file.issues=plan.issues.filter(issue=>issue.slot===slot);
        current.error='名单有待核对内容，请重新核对对应文件。';
        return;
      }
      const reasonField=archiveAdmin?'<label>更正原因<textarea name="reason" maxlength="500" required></textarea></label>':'';
      openDialog('确认季度效率加分',previewMarkup(plan)+reasonField,async overlay=>{
        const reason=overlay.querySelector('[name="reason"]')?.value.trim();
        if(archiveAdmin&&!reason)throw new Error('请填写更正原因');
        current.previous=await api(`${endpoint}/commit`,json('POST',{...payload,confirmation:plan.confirmation,reason}));
        current.fileErrors={};
        current.needsStatus=true;
        for(const file of Object.values(current.files))file.posted=true;
        if(request.isCurrent()&&scope()===current){
          toast('季度效率加分已入账');
          void loadStatus();
        }
      },plan.previous?'确认覆盖并入账':'确认入账');
    }catch(error){current.error=error.message;}
    finally{current.busy=false;if(request.isCurrent()&&scope()===current)draw();}
  }

  function historyMarkup(current){
    const records=current.history;
    const group=(label,batches)=>`<details class="quarterly-efficiency-disclosure">
      <summary><strong>${label}</strong><span class="field-hint"> · ${batches.length} 批</span></summary>
      <div class="quarterly-efficiency-results">
        ${batches.length?batches.map(record=>`<article class="record-card">
          <div class="quarterly-efficiency-heading"><strong>${esc(titles[record.entry])} · 第 ${record.revision} 批</strong></div>
          <p class="field-hint">入账人 ${esc(record.operator)} · ${esc(time(record.created_at))}</p>
          <p>计入 ${esc(record.month)} · 名单 ${record.count} 人 · 入账 PR ${score(record.score)}</p></article>`).join(''):
          '<p class="field-hint">本季度暂无记录。</p>'}
      </div>
    </details>`;
    return `<div class="quarterly-efficiency-heading"><div><h3>本季度入账记录</h3><p class="field-hint">人数和分数以每次确认入账时为准。</p></div>
      <button type="button" class="secondary" data-refresh ${current.loading?'disabled':''}>刷新记录</button></div>
      ${current.error?`<p role="alert" class="error">${esc(current.error)}</p>`:''}
      ${current.loading?'<p role="status">正在查询入账记录…</p>':''}
      ${records?.length?group('生效的入账信息',records.filter(record=>record.effective))+
        group('历史覆盖记录',records.filter(record=>!record.effective)):
        records&&!current.loading?'<p class="empty">本季度还没有入账记录。</p>':''}`;
  }

  function importMarkup(current){
    if(archiveAdmin&&current.previous===null&&!current.loading&&!current.error)return '<p class="empty">此入口尚未入账，暂无可更正的名单。</p>';
    const groups=Object.entries(slots[entry]);
    const loaded=current.previous!==undefined;
    const disabled=current.busy||current.loading?'disabled':'';
    const fileDisabled=current.needsStatus?'disabled':disabled;
    const retryLabel=current.needsStatus?'立即刷新':loaded?'':'重新查询';
    const verified=groups.filter(([slot])=>!current.fileErrors[slot]&&current.files[slot]&&!unresolved(current.files[slot])).length;
    const awaiting=verified===groups.length&&Object.values(current.files).some(file=>!file.posted);
    return `
      ${current.previous?`<details class="notice quarterly-efficiency-posted"><summary><strong>本季度 ${titles[entry]} 名单已入账</strong></summary>
        <p>计入 ${esc(current.previous.month)} · 入账人 ${esc(current.previous.operator)} · ${esc(time(current.previous.created_at))} · ${current.previous.count} 人 · ${score(current.previous.score)}</p>
        <small>覆盖文件后，重新确认入账才会调整已记分数。</small></details>`:''}
      ${loaded?`<div class="notice quarterly-efficiency-template">
        <div><strong>文件要求</strong>
          <p>Excel（.xls / .xlsx），单份不超过 ${current.fileLimitMB} MB。保留「员工号、姓名、分数」表头，从第 2 行填写。</p>
          <p>兼容 7 位和 8 位工号。按工号查找，系统姓名包含文件姓名即可通过。</p></div>
        <a class="quarterly-efficiency-template-link" href="${portalPath(`${endpoint}/template?entry=${entry}`)}" download>下载导入模板</a>
      </div>
      <div class="quarterly-efficiency-heading"><div><h3>${entry==='frontline'?'CM/TR 四份景点文件':'主管名单'}</h3><p class="field-hint">${entry==='frontline'?'四份都核对完成后，同一员工按最高分计入。':'按表内分数入账。正式主管归主管，TA 主管归 CM/TR。'}</p></div><button type="button" class="secondary" data-refresh ${disabled}>刷新文件</button></div>
      <div class="quarterly-efficiency-files">${groups.map(([slot,label])=>{
        const file=current.files[slot],failure=current.fileErrors[slot];
        return `<div class="panel" data-slot="${slot}"><strong>${esc(label)}</strong><input type="file" aria-label="${esc(label)}文件" accept=".xls,.xlsx" data-file="${slot}" ${fileDisabled} hidden>
        ${file?`<p><strong>${esc(file.name)}</strong></p><small>提交人 ${esc(file.uploader)} · ${esc(time(file.uploaded_at))}</small>
        ${file.reviewer?`<small>异常核对人 ${esc(file.reviewer)} · ${esc(time(file.reviewed_at))}</small>`:''}
        <small>${file.count} 行 · ${unresolved(file)?`待核对 ${unresolved(file)} 条`:file.posted?'已入账':'已核对'}</small>`:'<small>尚未提交</small>'}
        ${failure?`<div role="alert" class="error"><strong>${file?'更换失败':'上传失败'}</strong><p>${esc(failure.name)} · ${esc(failure.message)}</p></div>
          <div class="actions"><button type="button" class="secondary" data-reupload="${slot}" ${fileDisabled}>重新上传</button>${file?`<button type="button" class="secondary" data-keep="${slot}" ${fileDisabled}>沿用旧文件</button>`:''}</div>`:
          `<div class="actions"><button type="button" class="secondary" data-reupload="${slot}" ${fileDisabled}>${file?'覆盖文件':'提交文件'}</button>${file?.issues.length?`<button type="button" class="secondary" data-review="${slot}" ${fileDisabled}>核对异常</button>`:''}</div>`}</div>`;
      }).join('')}</div>`:''}
      ${current.previous===undefined&&!current.error?'<p role="status">正在查询本季度入账状态…</p>':''}
      ${current.error?`<p role="alert" class="error">${esc(current.error)}</p>${retryLabel?`<button type="button" class="secondary" data-retry>${retryLabel}</button>`:''}`:''}
      ${loaded?`<div class="quarterly-efficiency-heading"><p role="status">已通过核对 ${verified} / ${groups.length} 份${awaiting&&!canPost?' · 待 GSM 或 TA GSM 确认入账':''}</p>
      ${canPost?`<button type="button" class="primary" data-preview ${!awaiting?'disabled':fileDisabled}>查看入账预览</button>`:''}</div>`:''}`;
  }

  function draw(){
    if(!request.isCurrent())return;
    const current=scope();
    const editableMonth=canPost&&!archiveAdmin&&current.previous===null;
    const years=[...new Set([currentYear,currentYear-1,currentYear-2,currentYear-3,year])].sort((a,b)=>b-a);
    app.innerHTML=`<section class="panel quarterly-efficiency"><h2>季度效率加分</h2><p class="field-hint">${archiveAdmin?'可核对和更正所有景点圈已入账的季度名单。':canPost?'可提交所有景点圈的名单并确认入账。':'可提交和核对所有景点圈的 CM/TR 名单，由 GSM 或 TA GSM 确认入账。'}</p>
      <div class="quarterly-efficiency-period"><label>年份<select data-year>${years.map(value=>`<option ${value===year?'selected':''}>${value}</option>`).join('')}</select></label>
      <label>季度<select data-quarter>${[1,2,3,4].map(value=>`<option value="${value}" ${value===quarter?'selected':''}>第${value}季度</option>`).join('')}</select></label>
      ${entry==='history'?'':editableMonth?`<form class="quarterly-efficiency-month" data-month-form>
        <label>计入月份<input data-month type="month" min="2000-01" max="2099-12" pattern="20[0-9]{2}-(0[1-9]|1[0-2])" placeholder="YYYY-MM"
          value="${esc(current.monthDraft??current.month)}" required ${current.busy||current.loading?'disabled':''}></label>
        <button type="submit" class="secondary" disabled>保存月份</button></form>`:
        `<label class="quarterly-efficiency-month">计入月份<input type="text" value="${esc(current.month??'')}" readonly></label>`}</div>
      <div class="actions" role="tablist" aria-label="季度效率加分">${Object.entries(tabs).map(([value,title])=>`<button type="button" role="tab" aria-selected="${entry===value}" class="${entry===value?'primary':'secondary'}" data-entry="${value}">${title}</button>`).join('')}</div>
      ${entry==='history'?historyMarkup(current):importMarkup(current)}</section>`;
    app.querySelector('[data-year]').onchange=e=>{year=Number(e.target.value);void loadStatus();};
    app.querySelector('[data-quarter]').onchange=e=>{quarter=Number(e.target.value);void loadStatus();};
    const monthForm=app.querySelector('[data-month-form]'), previewButton=app.querySelector('[data-preview]');
    if(monthForm){
      const field=monthForm.querySelector('[data-month]'), save=monthForm.querySelector('button');
      const previewDisabled=previewButton.disabled;
      const update=()=>{
        const changed=field.value!==current.month;
        save.disabled=field.disabled||!field.validity.valid||!changed;
        previewButton.disabled=previewDisabled||changed;
      };
      field.oninput=()=>{current.monthDraft=field.value;update();};
      monthForm.onsubmit=event=>{event.preventDefault();void saveMonth(current,field.value);};
      update();
    }
    app.querySelectorAll('[data-entry]').forEach(button=>button.onclick=()=>{entry=button.dataset.entry;void loadStatus();});
    app.querySelectorAll('[data-file]').forEach(input=>input.onchange=()=>{
      if(app.contains(input)&&input.files[0])void checkFile(input.dataset.file,input.files[0]);
    });
    app.querySelectorAll('[data-reupload]').forEach(button=>button.onclick=()=>app.querySelector(`[data-file="${button.dataset.reupload}"]`).click());
    app.querySelectorAll('[data-keep]').forEach(button=>button.onclick=()=>{
      const slot=button.dataset.keep;
      delete current.fileErrors[slot];draw();
      app.querySelector(`[data-reupload="${slot}"]`)?.focus({preventScroll:true});
    });
    app.querySelectorAll('[data-review]').forEach(button=>button.onclick=()=>reviewFile(current.files[button.dataset.review],button.dataset.review,current));
    previewButton?.addEventListener('click',preview);
    app.querySelector('[data-retry]')?.addEventListener('click',loadStatus);
    app.querySelector('[data-refresh]')?.addEventListener('click',loadStatus);
  }

  return loadStatus();
}
