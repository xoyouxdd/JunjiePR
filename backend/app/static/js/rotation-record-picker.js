'use strict';

function recordPickerView({id,label,query='',selected=null,placeholder='输入姓名或工号'}){
  const value=selected?recordChoiceLabel(selected):query;
  return `<div id="${esc(id)}Picker" class="employee-picker rt-record-picker">
    <label for="${esc(id)}">${esc(label)}</label>
    <input id="${esc(id)}" type="text" inputmode="search" autocomplete="off" maxlength="100" data-record-query
      role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="${esc(id)}Choices"
      placeholder="${esc(placeholder)}" value="${esc(value)}" ${selected?'readonly':''}>
    <div class="employee-search-results" id="${esc(id)}Choices" role="listbox" aria-label="${esc(label)}候选" hidden></div>
    <div class="employee-selected" data-record-selected ${selected?'':'hidden'}>
      ${selected?`<div>${recordChoiceBody(selected)}</div><button type="button" class="secondary" data-record-clear>重新选择</button>`:''}
    </div><small class="field-hint" data-record-hint role="status" hidden></small>
  </div>`;
}
function recordChoiceLabel(row){
  return row.meta&&row.meta!==row.name?`${row.name} · ${row.meta}`:row.name;
}
function recordChoiceBody(row){
  return `<span><strong>${esc(row.name)}</strong>${row.badge?`<em>${esc(row.badge)}</em>`:''}</span>${row.meta?`<small>${esc(row.meta)}</small>`:''}`;
}
async function recordPersonChoices({start,end},q,signal){
  const data=await rtApi('/api/rotation-board/record-people?'+new URLSearchParams({start,end,q}),{signal});
  return data.items.map(p=>({pid:p.pid,name:p.name,meta:p.pid}));
}
async function recordActorChoices(date,q,signal){
  const data=await rtApi('/api/rotation-board/records/actors?'+new URLSearchParams({date,q}),{signal});
  return data.items.map(p=>({pid:p.key,name:p.name||p.account||'历史账号',meta:p.account||'',
    badge:p.kind==='screen'?'大屏':p.kind==='temporary'?'临时账号':''}));
}

function bindRecordPicker(root,{search,onSelect,onClear,onInput,onNoMatch}){
  const input=root.querySelector('[data-record-query]'),results=root.querySelector('[role=listbox]');
  const selected=root.querySelector('[data-record-selected]'),hint=root.querySelector('[data-record-hint]');
  let timer,controller,disposed=false,rows=[],lastQuery=null;
  function status(message=''){hint.textContent=message;hint.hidden=!message;}
  function close(){
    results.hidden=true;results.replaceChildren();input.setAttribute('aria-expanded','false');status();
  }
  function cancel(){
    clearTimeout(timer);controller?.abort();controller=null;lastQuery=null;rows=[];
  }
  function choose(row){
    if(!row||disposed||!root.isConnected)return;
    cancel();close();input.readOnly=true;input.value=recordChoiceLabel(row);
    selected.innerHTML=`<div>${recordChoiceBody(row)}</div><button type="button" class="secondary" data-record-clear>重新选择</button>`;
    selected.hidden=false;onSelect(row);
  }
  async function lookup(){
    clearTimeout(timer);
    const q=input.value.trim();
    if(disposed||!root.isConnected||input.readOnly||!q)return [];
    if(lastQuery===q)return rows;
    controller?.abort();
    const request=new AbortController();controller=request;
    status('正在搜索…');
    try{
      const found=await search(q,request.signal);
      if(request.signal.aborted||disposed||!root.isConnected||input.value.trim()!==q)return [];
      rows=found;lastQuery=q;
      results.innerHTML=rows.map((row,i)=>`<button type="button" role="option" aria-selected="false" class="employee-search-result" data-record-option="${esc(row.pid)}" data-index="${i}">${recordChoiceBody(row)}</button>`).join('');
      results.hidden=!rows.length;input.setAttribute('aria-expanded',String(!!rows.length));
      status(rows.length>=12?'显示前 12 项，可继续输入缩小范围':rows.length?'':'没有匹配记录');
      return rows;
    }catch(error){
      if(!request.signal.aborted&&!disposed&&root.isConnected){close();status(error.message||'搜索失败，请重试');}
      return [];
    }
  }
  function schedule(event){
    cancel();close();onInput?.(input.value);
    if(input.value.trim()&&!event.isComposing)timer=setTimeout(lookup,120);
  }
  input.oninput=schedule;
  input.oncompositionend=schedule;
  root.onfocusout=event=>{if(event.relatedTarget&&!root.contains(event.relatedTarget)){cancel();close();}};
  root.onclick=event=>{
    const option=event.target.closest('[data-record-option]');
    if(option){choose(rows[Number(option.dataset.index)]);return;}
    if(event.target.closest('[data-record-clear]')){
      cancel();close();input.readOnly=false;input.value='';selected.hidden=true;selected.replaceChildren();
      onClear?.();document.getElementById(input.id)?.focus();
    }
  };
  root.onkeydown=event=>{
    if(event.isComposing)return;
    if(event.key==='Escape'){cancel();close();input.focus();event.preventDefault();return;}
    const opts=Array.from(results.querySelectorAll('[role=option]'));
    if(!opts.length||!['ArrowDown','ArrowUp'].includes(event.key))return;
    event.preventDefault();
    const i=opts.indexOf(event.target);
    const next=event.key==='ArrowDown'?(i+1)%opts.length:(i<=0?opts.length-1:i-1);
    opts[next].focus();
  };
  return {
    async submit(){
      const q=input.value.trim();
      const found=await lookup();
      if(disposed||!root.isConnected||q!==input.value.trim())return;
      const exact=found.filter(row=>row.pid===q||row.meta===q);
      if(exact.length===1)choose(exact[0]);
      else if(found.length===1)choose(found[0]);
      else if(found.length>1){status('请选择对应人员');results.querySelector('button')?.focus();}
      else if(q&&lastQuery===q)onNoMatch?.(q);
    },
    dispose(){disposed=true;cancel();root.onclick=null;root.onkeydown=null;root.onfocusout=null;input.oninput=null;input.oncompositionend=null;}
  };
}
