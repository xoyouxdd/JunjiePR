// Image/PDF preview dialogs and attachment controls.
import { bindDialogLayer } from './dialogs.js';
import { esc, portalPath } from './format.js';
import { mountLearningPdf } from './learning-reader.js';

function imagePreviewUrl(url){const separator=String(url).includes('?')?'&':'?';return portalPath(`${url}${separator}preview=1`);}

const isMobilePreview=()=>window.matchMedia('(max-width: 760px), (pointer: coarse)').matches;
let mobilePreviewSequence=0;
let activeMobilePreview, lastMobilePreview;

function restoreMobilePreview(event){
  const entry=event.state?.materialPreview;
  if(activeMobilePreview&&activeMobilePreview.entry!==entry)activeMobilePreview.layer.close();
  if(!entry||entry!==lastMobilePreview?.entry||activeMobilePreview)return;
  if(lastMobilePreview.trigger?.isConnected)lastMobilePreview.reopen(entry);
  else history.back();
}

function bindMobilePreview(overlay,trigger,initialFocus,onClose,reopen,restoreEntry){
  const entry=restoreEntry??++mobilePreviewSequence;
  if(!restoreEntry){
    history.pushState({...history.state,materialPreview:entry},'');
    lastMobilePreview={entry,trigger,reopen};
    window.addEventListener('popstate',restoreMobilePreview);
  }
  const scroll={left:window.scrollX,top:window.scrollY,behavior:'instant'};
  const shell=trigger?.closest('.app-shell');
  const shellTop=shell?.scrollTop;
  let backRequested=false;
  const ownEntry=()=>history.state?.materialPreview===entry;
  const layer=bindDialogLayer(overlay,{
    initialFocus,
    allowClose:()=>{
      if(!ownEntry())return true;
      if(!backRequested){backRequested=true;history.back();}
      return false;
    },
    onClose:()=>{
      activeMobilePreview=undefined;
      onClose();
      trigger?.focus({preventScroll:true});
      if(shell?.isConnected)shell.scrollTop=shellTop;
      window.scrollTo(scroll);
    },
  });
  activeMobilePreview={entry,layer};
  return layer;
}

async function openImagePreview(url,title='签卡图片',trigger,restoreEntry){
  const mobile=Boolean(restoreEntry)||isMobilePreview();
  if(mobile&&activeMobilePreview)return;
  const overlay=document.createElement('div');
  overlay.className='modal-overlay image-preview-overlay';
  overlay.innerHTML=`<section class="image-preview-dialog" role="dialog" aria-modal="true" aria-label="${esc(title)}"><header><strong>${esc(title)}</strong><button type="button" class="image-preview-close" data-image-preview-close aria-label="关闭图片预览" title="关闭">×</button></header><div class="image-preview-stage"><span data-image-preview-status>图片加载中…</span><img data-image-preview-image alt="${esc(title)}" hidden></div></section>`;
  document.body.appendChild(overlay);
  const status=overlay.querySelector('[data-image-preview-status]'),image=overlay.querySelector('[data-image-preview-image]'),closeButton=overlay.querySelector('[data-image-preview-close]'),controller=new AbortController();
  let objectUrl='',loginRequired=false;
  const onClose=()=>{
    controller.abort();
    if(objectUrl)URL.revokeObjectURL(objectUrl);
    if(loginRequired){
      if(mobile)location.replace(portalPath('/login'));
      else location.href=portalPath('/login');
    }
  };
  const layer=mobile?bindMobilePreview(overlay,trigger,closeButton,onClose,entry=>openImagePreview(url,title,trigger,entry),restoreEntry):bindDialogLayer(overlay,{initialFocus:closeButton,onClose});
  const close=()=>layer.close();
  closeButton.onclick=close;
  overlay.onclick=event=>{if(event.target===overlay)close();};
  image.onload=()=>image.classList.toggle('is-landscape',image.naturalWidth>image.naturalHeight*1.3);
  try{
    const response=await fetch(imagePreviewUrl(url),{credentials:'same-origin',signal:controller.signal});
    if(controller.signal.aborted)return;
    if(response.status===401){loginRequired=true;close();return;}
    if(!response.ok)throw new Error('图片加载失败');
    const blob=await response.blob();
    if(controller.signal.aborted)return;
    if(!blob.type.startsWith('image/'))throw new Error('该材料不是可预览图片');
    objectUrl=URL.createObjectURL(blob);image.src=objectUrl;image.hidden=false;status.hidden=true;
  }catch(error){if(!controller.signal.aborted&&error.name!=='AbortError')status.textContent=error.message||'图片加载失败，请稍后重试';}
}

async function openMobilePdfPreview(previewUrl,title,trigger,restoreEntry){
  if(activeMobilePreview)return;
  const controller=new AbortController();
  const overlay=document.createElement('div');
  overlay.className='modal-overlay material-pdf-overlay';
  overlay.innerHTML=`<section class="image-preview-dialog material-pdf-dialog" role="dialog" aria-modal="true" aria-label="${esc(title)}">
    <header><strong>${esc(title)}</strong><button type="button" class="secondary" data-file-preview-close aria-label="关闭PDF预览">关闭</button></header>
    <div class="material-pdf-stage"><div class="material-pdf-reader" data-file-preview-reader><p role="status">PDF加载中…</p></div></div>
  </section>`;
  document.body.appendChild(overlay);
  const reader=overlay.querySelector('[data-file-preview-reader]');
  const closeButton=overlay.querySelector('[data-file-preview-close]');
  let loginRequired=false;
  const layer=bindMobilePreview(overlay,trigger,closeButton,()=>{
    controller.abort();
    reader.learningPdfDispose?.();
    if(loginRequired)location.replace(portalPath('/login'));
  },entry=>openMobilePdfPreview(previewUrl,title,trigger,entry),restoreEntry);
  closeButton.onclick=()=>layer.close();
  try{
    const response=await fetch(previewUrl,{credentials:'same-origin',signal:controller.signal});
    if(controller.signal.aborted)return;
    if(response.status===401){loginRequired=true;layer.close();return;}
    if(!response.ok)throw new Error('PDF加载失败，请稍后重试。');
    if(response.headers.get('content-type')?.split(';',1)[0]!=='application/pdf')throw new Error('该材料不是可预览PDF');
    const bytes=await response.arrayBuffer();
    if(!controller.signal.aborted)await mountLearningPdf(reader,bytes,()=>!controller.signal.aborted,'PDF材料页面');
  }catch(error){
    if(controller.signal.aborted)return;
    const message=document.createElement('p');
    message.setAttribute('role','alert');
    message.textContent=error.message||'PDF加载失败，请稍后重试。';
    reader.replaceChildren(message);
  }
}

async function openPdfPreview(url,title='PDF文件',trigger){
  const previewUrl=imagePreviewUrl(url);
  if(isMobilePreview())return openMobilePdfPreview(previewUrl,title,trigger);
  const overlay=document.createElement('div');overlay.className='modal-overlay image-preview-overlay';overlay.innerHTML=`<section class="image-preview-dialog pdf-preview-dialog" role="dialog" aria-modal="true" aria-label="${esc(title)}"><header><strong>${esc(title)}</strong><button type="button" class="image-preview-close" data-file-preview-close aria-label="关闭PDF预览" title="关闭">×</button></header><div class="image-preview-stage pdf-preview-stage"><span data-file-preview-status>PDF加载中…</span><iframe data-pdf-preview title="${esc(title)}" hidden></iframe></div></section>`;document.body.appendChild(overlay);const status=overlay.querySelector('[data-file-preview-status]'),frame=overlay.querySelector('[data-pdf-preview]'),closeButton=overlay.querySelector('[data-file-preview-close]'),controller=new AbortController();let objectUrl='',closed=false;const layer=bindDialogLayer(overlay,{initialFocus:closeButton,onClose:()=>{closed=true;controller.abort();if(objectUrl){URL.revokeObjectURL(objectUrl);objectUrl='';}}});const close=()=>layer.close();closeButton.onclick=close;overlay.onclick=event=>{if(event.target===overlay)close();};try{const response=await fetch(previewUrl,{credentials:'same-origin',signal:controller.signal});if(response.status===401){close();location.href=portalPath('/login');return;}if(!response.ok)throw new Error('PDF加载失败');const blob=await response.blob();if(blob.type!=='application/pdf')throw new Error('该材料不是可预览PDF');objectUrl=URL.createObjectURL(blob);frame.src=objectUrl;frame.hidden=false;status.hidden=true;}catch(error){if(!closed&&error.name!=='AbortError')status.textContent=error.message||'PDF加载失败，请稍后重试';}
}

function bindFilePreviews(root=document){root.querySelectorAll('[data-file-preview]').forEach(button=>button.onclick=()=>{const title=button.dataset.fileTitle||'查看材料';if(button.dataset.fileKind==='pdf')void openPdfPreview(button.dataset.filePreview,title,button);else void openImagePreview(button.dataset.filePreview,title,button);});}

function bindImagePreviews(root=document){root.querySelectorAll('[data-image-preview]').forEach(button=>button.onclick=()=>openImagePreview(button.dataset.imagePreview,button.dataset.imageTitle||'签卡图片',button));bindFilePreviews(root);}

function imagePreviewButton(url,title='签卡图片'){return `<button type="button" class="evidence-link evidence-preview-link" data-image-preview="${esc(url)}" data-image-title="${esc(title)}">${esc(title)}</button>`;}

function attachmentControl(url,title,previewKind=''){if(!url)return '';if(previewKind==='image')return `<button type="button" class="evidence-link evidence-preview-link" data-file-preview="${esc(url)}" data-file-kind="image" data-file-title="${esc(title)}">${esc(title)}</button>`;if(previewKind==='pdf')return `<button type="button" class="evidence-link evidence-preview-link" data-file-preview="${esc(url)}" data-file-kind="pdf" data-file-title="${esc(title)}">${esc(title)}</button>`;return `<a class="evidence-link" href="${esc(portalPath(url))}" target="_blank" rel="noopener">${esc(title)}</a>`;}

export { attachmentControl, bindFilePreviews, bindImagePreviews, imagePreviewButton };
