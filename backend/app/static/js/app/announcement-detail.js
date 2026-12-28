// Receipt acknowledgement and signature binding run only for the open detail.
import { api, json } from './api.js';
import { attachmentControl, bindImagePreviews, imagePreviewButton } from './files.js';
import { esc, portalPath } from './format.js';
import { withSubmitLock } from './submission.js';
import { toast } from './toast.js';
import { announcementDate } from './announcement-ui.js';

export async function renderDetail({actionUI,visit,token,a,id,host,options,ui,active,fail,announce,counts,
    badges,announcementProgress,feed,open,records,trainingPanel}){
  const { announcementRevision, announcementAssetChange, announcementMarkedField, announcementMarkedBody }=actionUI;
  if(a.receipt?.status==='pending'&&a.version===a.current_version&&a.effective){
    a.receipt=await api('/api/announcements/'+id+'/receipt',json('POST',{version:a.version,action:'read'}));
    if(!active()||token!==visit.seq)return;await counts();if(!active()||token!==visit.seq)return;
  }
  const receipt=a.receipt,canConfirm=receipt?.status==='pending'&&a.effective&&a.version===a.current_version;
  const inlineImages=a.attachments.filter(x=>x.kind!=='attachment');
  const attached=a.attachments.filter(x=>x.kind==='attachment');
  const marked=(key,value)=>announcementMarkedField(a,key,value);
  host.innerHTML=`<button type="button" class="secondary" data-ann-back>返回</button><article class="announcement-detail"><div class="announcement-meta">${badges(a)}<span class="badge announcement-progress" data-ann-progress>${esc(announcementProgress(a))}</span></div><h2>${marked('title',a.title)}</h2><div class="announcement-card-footer"><span class="field-hint">${esc(a.author)} · ${esc(announcementDate(a.updated_at))}</span><button type="button" class="secondary" data-ann-favorite aria-pressed="${Boolean(a.favorite)}">${a.favorite?'已收藏':'收藏'}</button></div>${announcementRevision(a,canConfirm)}${a.status==='withdrawn'?`<div class="announcement-update"><strong>已撤回</strong><p>${esc(a.withdrawn_reason)}</p></div>`:''}${a.summary?`<p class="announcement-summary">${marked('summary',a.summary)}</p>`:''}<div class="announcement-body">${announcementMarkedBody(a)}</div>${inlineImages.map(x=>`<figure><button type="button" class="announcement-image-button" data-image-preview="${esc(x.url)}" data-image-title="${esc(x.caption||a.title)}"><img class="announcement-body-image" src="${esc(portalPath(x.url+'?preview=true'))}" alt="${esc(x.caption||a.title)}"></button>${x.caption||x.change?`<figcaption>${esc(x.caption)} ${announcementAssetChange(x)}</figcaption>`:''}</figure>`).join('')}<details class="announcement-extra"><summary>范围 · 附件 · 版本</summary><p>${marked('scope',a.scope_label)} · ${marked('tiers',a.tiers.map(t=>options.tiers[t]||t).join('、'))}</p><p>生效 ${marked('effective_on',a.effective_on)}${a.expires_on?' · 失效 '+marked('expires_on',a.expires_on):' · '+marked('expires_on','持续有效')}${a.due_on?' · 截止 '+marked('due_on',a.due_on):''}</p><div class="actions">${attached.map(x=>`<span class="ann-attachment-change">${attachmentControl(x.url,x.filename,x.filename.toLowerCase().endsWith('.pdf')?'pdf':'')} ${announcementAssetChange(x)}</span>`).join('')||'<span class="field-hint">无附件</span>'}</div><div class="actions">${a.versions.filter(x=>x.accessible).map(x=>`<button type="button" class="secondary" data-ann-history-version="${x.number}" ${x.number===a.version?'disabled':''}>V${x.number}</button>`).join('')}</div></details>${receipt?.confirmed_at?`<p class="announcement-confirmed">✓ 已查收 V${a.version} · ${esc(announcementDate(receipt.confirmed_at))}</p>${receipt.signature_url?imagePreviewButton(receipt.signature_url,'查看本人签字'):''}`:''}${canConfirm?`<form id="announcementReceiptForm" class="form-stack"><label class="checkbox-row"><input name="acknowledged" type="checkbox" required>我已阅读并知悉 V${a.version} 的要求</label>${a.training_required?'<label>培训码<input name="training_code" inputmode="numeric" maxlength="6" pattern="[0-9]{6}" autocomplete="off" placeholder="培训师提供的6位码" required></label><button type="button" class="secondary" data-ann-verify-code>验证培训码</button><p data-ann-verified class="field-hint">请参加培训，输入码后签字。</p>':''}<div data-ann-signature-step ${a.training_required?'hidden':''}>${a.confirmation_level===3?'<canvas id="announcementSignature" class="announcement-signature" aria-label="手写签名区域"></canvas><button type="button" class="secondary" data-ann-clear-signature>重写</button>':''}<button type="submit" class="primary">${a.confirmation_level===3?'提交签字':'我已知悉'}</button></div></form>`:''}${a.can_train?'<div class="actions"><button type="button" class="primary" data-ann-training-open>培训跟进</button></div>':''}${a.can_manage?`<div class="actions"><button type="button" class="secondary" data-ann-show-records>签收记录</button></div>`:''}</article>`;
  announce('已打开公告：'+a.title);
  host.querySelector('[data-ann-back]').onclick=feed;
  host.querySelector('[data-ann-favorite]').onclick=async event=>{const button=event.currentTarget;if(button.disabled)return;const next=!a.favorite;button.disabled=true;button.setAttribute('aria-busy','true');try{await api('/api/announcements/'+id+'/favorite?enabled='+next,json('POST',{}));if(active()&&token===visit.seq){a.favorite=next;button.textContent=a.favorite?'已收藏':'收藏';button.setAttribute('aria-pressed',String(a.favorite));toast(next?'已收藏公告':'已取消收藏');}}catch(error){if(active()&&token===visit.seq)fail(error);}finally{button.removeAttribute('aria-busy');button.disabled=false;}};
  host.querySelectorAll('[data-ann-history-version]').forEach(b=>b.onclick=()=>open(id,Number(b.dataset.annHistoryVersion)));
  host.querySelector('[data-ann-show-records]')?.addEventListener('click',()=>records(id,a.version));
  host.querySelector('[data-ann-training-open]')?.addEventListener('click',()=>trainingPanel(id));
  bindImagePreviews(host);
  let signature=()=>null;
  if(canConfirm&&a.confirmation_level===3&&!a.training_required)signature=bindSignature();
  const form=host.querySelector('#announcementReceiptForm');
  if(form&&a.training_required){
    const input=form.elements.training_code,step=form.querySelector('[data-ann-signature-step]'),verify=form.querySelector('[data-ann-verify-code]'),hint=form.querySelector('[data-ann-verified]');
    input.oninput=()=>{visit.cleanupSignature();signature=()=>null;step.hidden=true;host.querySelector('[data-ann-progress]').textContent='待培训';hint.textContent='请验证培训师提供的码。';};
    verify.onclick=async()=>{const code=input.value;if(!/^[0-9]{6}$/.test(code)){toast('请输入6位培训码',true);return;}visit.cleanupSignature();signature=()=>null;step.hidden=true;host.querySelector('[data-ann-progress]').textContent='待培训';verify.disabled=true;try{const result=await api('/api/announcements/'+id+'/training/verify',json('POST',{version:a.version,code}));if(!active()||token!==visit.seq||input.value!==code)return;step.hidden=false;host.querySelector('[data-ann-progress]').textContent='待签字';signature=bindSignature();hint.textContent='培训师：'+result.trainer_name+' · 有效至 '+announcementDate(result.expires_at);host.querySelector('#announcementSignature')?.scrollIntoView({block:'center',behavior:'auto'});}catch(e){fail(e);}finally{if(verify.isConnected)verify.disabled=false;}};
  }
  if(form)form.onsubmit=event=>{event.preventDefault();withSubmitLock(form,async()=>{try{const signed=signature();if(a.confirmation_level===3&&!signed){toast('请先在签名区域手写签字',true);host.querySelector('#announcementSignature')?.scrollIntoView({block:'center',behavior:'auto'});return;}await api('/api/announcements/'+id+'/receipt',json('POST',{version:a.version,action:'confirm',acknowledged:form.elements.acknowledged.checked,signature:signed,training_code:form.elements.training_code?.value||''}));if(!active()||token!==visit.seq)return;ui.view='history';ui.page=1;ui.category='';await counts();await feed();toast('已查收，已存入历史');}catch(e){fail(e);}});};
  function bindSignature(){const canvas=host.querySelector('#announcementSignature'),context=canvas.getContext('2d');const ratio=Math.min(2,window.devicePixelRatio||1);canvas.width=Math.round(canvas.clientWidth*ratio);canvas.height=160*ratio;context.scale(ratio,ratio);context.strokeStyle='#182b40';context.lineWidth=2.5;context.lineCap='round';let drawing=false,drawn=false;
    const point=e=>{const box=canvas.getBoundingClientRect();return [e.clientX-box.left,e.clientY-box.top];};
    canvas.onpointerdown=e=>{drawing=true;canvas.setPointerCapture(e.pointerId);context.beginPath();context.moveTo(...point(e));};
    canvas.onpointermove=e=>{if(!drawing)return;context.lineTo(...point(e));context.stroke();drawn=true;};
    canvas.onpointerup=canvas.onpointercancel=()=>drawing=false;
    host.querySelector('[data-ann-clear-signature]').onclick=()=>{context.clearRect(0,0,canvas.width,canvas.height);drawn=false;};
    visit.cleanupSignature=()=>{canvas.onpointerdown=canvas.onpointermove=canvas.onpointerup=canvas.onpointercancel=null;};
    return ()=>drawn?canvas.toDataURL('image/png'):null;
  }
}
