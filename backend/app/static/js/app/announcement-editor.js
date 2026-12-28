// The list does not need the publication form, draft or poster tools.
import { api, json } from './api.js';
import { deferredModule } from './context.js';
import { attachmentControl, bindImagePreviews } from './files.js';
import { esc, portalPath, today } from './format.js';
import { navIcon } from './navigation.js';
import { newSubmissionKey } from './submission.js';
import { toast } from './toast.js';
import { announcementLevel, announcementDate } from './announcement-ui.js';

const loadPoster=deferredModule('announcement-media',()=>import('./announcement-media.js'));

export async function renderEditor({actionUI,visit,token,existing,resume,trainingOptions,host,options,ui,
    active,fail,center,feed,counts,records}){
  const { announcementRevision, announcementAssetChange, announcementMarkedField, announcementMarkedBody, disableAnnouncementControls }=actionUI;
  const seed=resume&&ui.draft?ui.draft:existing?{...existing,due_on:existing.announcement_due_on===undefined?existing.due_on:existing.announcement_due_on,change_summary:'',expected_version:existing.current_version,request_key:newSubmissionKey()}: {title:'',summary:'',body:'',category:options.categories[0],scope_kind:options.publisher.circles.length?'circle':'project',attraction_ids:options.publisher.circles.slice(0,1),project_id:options.publisher.projects[0]?.id||null,tiers:['frontline','lead'],confirmation_level:2,training_required:false,trainer_scope:'circle',trainer_ids:[],effective_on:today(),expires_on:'',due_on:'',attachments:[],request_key:newSubmissionKey()};
  let attachments=(seed.attachments||[]).map(x=>({...x}));
  const contentFields=`<h3 class="ann-form-section-title">公告内容</h3><label>标题<input name="title" maxlength="120" required value="${esc(seed.title)}"></label><label>重点<input name="summary" maxlength="500" value="${esc(seed.summary)}"></label><label>正文<textarea name="body" required maxlength="20000" rows="9">${esc(seed.body)}</textarea></label>`;
  const assetFields=`<details class="announcement-extra" ${seed.id&&attachments.length?'open':''}><summary>配图与附件</summary><div class="actions"><button type="button" class="secondary" data-ann-library>选待用图片</button><button type="button" class="secondary" data-ann-poster>制作海报</button></div><div class="announcement-form-grid"><label>上传图片<input type="file" data-ann-images accept="image/jpeg,image/png,image/webp" multiple></label><label>上传附件<input type="file" data-ann-documents accept=".pdf,.docx,.xlsx,.pptx" multiple></label></div><div id="announcementLibrary"></div><div id="announcementAttachments"></div></details>`;
  host.innerHTML=`<div data-ann-editor-heading><button type="button" class="secondary" data-ann-back>${navIcon('arrowBack')}返回列表</button>${seed.id?`<p class="field-hint">正在编辑 V${seed.expected_version}</p>`:''}<h2>${seed.id?'编辑公告':'发布公告'}</h2></div><form id="announcementPublishForm" class="form-stack">${seed.id?contentFields:''}<h3 class="ann-form-section-title">发布范围</h3><div class="announcement-form-grid"><label>板块<select name="category">${options.categories.map(x=>`<option ${x===seed.category?'selected':''}>${esc(x)}</option>`).join('')}</select></label><label>发布身份 / 范围<select name="scope_kind"><option value="circle" ${seed.scope_kind==='circle'?'selected':''} ${options.publisher.circles.length?'':'disabled'}>景点圈负责人</option>${options.publisher.all_leads||seed.scope_kind==='all_leads'?`<option value="all_leads" ${seed.scope_kind==='all_leads'?'selected':''} ${options.publisher.all_leads?'':'disabled'}>所有 Lead（含 TA Lead）</option>`:''}<option value="project" ${seed.scope_kind==='project'?'selected':''} ${options.publisher.projects.length?'':'disabled'}>项目 POC</option></select></label></div><p class="field-hint">同一账号可兼任景点圈负责人和项目 POC；本次公告按所选身份的授权范围及接收人员发布。</p><div data-ann-circle-scope class="announcement-checks">${options.circles.filter(c=>options.publisher.circles.includes(c.id)).map(c=>`<label class="checkbox-row"><input type="checkbox" name="attraction_ids" value="${c.id}" ${seed.attraction_ids.includes(c.id)?'checked':''}>${esc(c.name)}</label>`).join('')}</div><label data-ann-project-scope>项目<select name="project_id">${options.publisher.projects.map(p=>`<option value="${p.id}" ${p.id===seed.project_id?'selected':''}>${esc(p.name)}</option>`).join('')}</select></label>${seed.id?'':contentFields}${seed.id?'':assetFields}<h3 class="ann-form-section-title">签收对象与方式</h3><p class="field-hint" data-ann-all-leads-hint hidden>覆盖所有景点圈的 Lead／TA Lead，不包含其他层级。</p><fieldset class="announcement-fieldset" data-ann-receiving-tiers><legend>接收层级</legend><div class="announcement-checks">${Object.entries(options.tiers).map(([key,label])=>`<label class="checkbox-row"><input type="checkbox" name="tiers" value="${key}" ${seed.tiers.includes(key)?'checked':''}>${esc(label)}</label>`).join('')}</div></fieldset><label>确认方式<select name="confirmation_level">${[1,2,3].map(x=>`<option value="${x}" ${x===seed.confirmation_level?'selected':''}>${announcementLevel[x]}</option>`).join('')}</select></label><div data-ann-training-settings><label class="checkbox-row"><input name="training_required" type="checkbox" ${seed.training_required?'checked':''}>培训码＋本人签字</label><div data-ann-trainer-fields ${seed.training_required?'':'hidden'}><label>培训师范围<select name="trainer_scope"><option value="circle" ${seed.trainer_scope!=='all'?'selected':''}>本景点圈TR</option><option value="all" ${seed.trainer_scope==='all'?'selected':''}>全部景点圈TR</option></select></label><div data-ann-trainer-choices class="announcement-checks"></div></div></div>${seed.id?assetFields:''}<h3 class="ann-form-section-title">生效与截止</h3><div class="announcement-form-grid"><label>生效<input type="date" name="effective_on" required value="${esc(seed.effective_on)}"></label><label>截止（选填）<input type="date" name="due_on" value="${esc(seed.due_on||'')}"></label><label>失效（选填）<input type="date" name="expires_on" value="${esc(seed.expires_on||'')}"></label></div>${seed.id?`<label>变更说明<textarea name="change_summary" required maxlength="1000" placeholder="说明修改、新增或取消的要求">${esc(seed.change_summary||'')}</textarea></label>`:''}<p class="field-hint">有效公告自动补收至新人、调入及返岗人员。</p>${seed.id?'<div class="actions ann-edit-actions"><button type="button" class="secondary" data-ann-back>取消</button><button type="submit" class="primary">预览</button></div>':'<button type="submit" class="primary">预览</button><div id="announcementPublishReview"></div>'}</form>${seed.id?'<div id="announcementPublishReview" hidden></div>':''}<div id="announcementPosterWorkbench" hidden></div>`;
  const form=host.querySelector('#announcementPublishForm'),review=host.querySelector('#announcementPublishReview');
  const heading=host.querySelector('[data-ann-editor-heading]');
  let libraryPage=1,uploading=false,publishing=false;
  const current=()=>active()&&visit.seq===token&&form.isConnected;
  const clearReview=()=>{if(current())review.innerHTML='';};
  const values=()=>{const raw=new FormData(form),fixed=seed.id&&seed.responsibility_scope_locked;return {...seed,title:raw.get('title'),summary:raw.get('summary'),body:raw.get('body'),category:fixed?seed.category:raw.get('category'),scope_kind:fixed?seed.scope_kind:raw.get('scope_kind'),attraction_ids:fixed?seed.attraction_ids:raw.get('scope_kind')==='circle'?raw.getAll('attraction_ids').map(Number):[],project_id:fixed?seed.project_id:raw.get('scope_kind')==='project'?Number(raw.get('project_id')):null,tiers:(fixed?seed.scope_kind:raw.get('scope_kind'))==='all_leads'?['lead']:raw.getAll('tiers'),confirmation_level:Number(raw.get('confirmation_level')),training_required:Number(raw.get('confirmation_level'))===3&&form.elements.training_required.checked,trainer_scope:raw.get('trainer_scope')||'circle',trainer_ids:Number(raw.get('confirmation_level'))===3&&form.elements.training_required.checked?raw.getAll('trainer_ids').map(Number):[],effective_on:raw.get('effective_on'),due_on:raw.get('due_on')||null,expires_on:raw.get('expires_on')||null,attachments:attachments.map(({file_id,kind,caption})=>({file_id,kind,caption:caption||''})),change_summary:raw.get('change_summary')||''};};
  const scopeLabel=data=>data.scope_kind==='all_leads'?'所有 Lead（含 TA Lead）':
    data.scope_kind==='circle'?options.circles.filter(x=>data.attraction_ids.includes(x.id)).map(x=>x.name).join('、'):
    options.publisher.projects.find(x=>x.id===data.project_id)?.name||'项目';
  function trainerChoices(){const scope=form.elements.trainer_scope.value;const checked=[...form.querySelectorAll('[name=trainer_ids]:checked')].map(x=>Number(x.value));const selected=form.querySelector('[name=trainer_ids]')?checked:seed.trainer_ids||[];form.querySelector('[data-ann-trainer-choices]').innerHTML=trainingOptions.items.filter(x=>scope==='all'||x.attraction_id===trainingOptions.own_circle_id).map(x=>`<label class="checkbox-row"><input name="trainer_ids" type="checkbox" value="${x.id}" ${selected.includes(x.id)?'checked':''}>${esc(x.name)} · ${esc(x.employee_no)} · ${esc(options.circles.find(c=>c.id===x.attraction_id)?.name||'')}</label>`).join('')||'<span class="field-hint">此范围暂无可授权TR</span>';}
  function trainingVisibility(){const enabled=Number(form.elements.confirmation_level.value)===3;form.querySelector('[data-ann-training-settings]').hidden=!enabled;form.querySelector('[data-ann-trainer-fields]').hidden=!enabled||!form.elements.training_required.checked;}
  trainerChoices();trainingVisibility();form.elements.trainer_scope.onchange=trainerChoices;form.elements.confirmation_level.onchange=trainingVisibility;form.elements.training_required.onchange=trainingVisibility;
  const draft=()=>{
    ui.draft={...values(),attachments:attachments.map(x=>({...x}))};
    const bar=center.querySelector('[data-ann-draft-bar]');
    if(bar){bar.querySelector('[data-ann-draft-label]').textContent=seed.id?'有一份未保存的公告修改':'有一份未发布的草稿';bar.hidden=false;}
  };
  let previousScope=seed.scope_kind,previousTiers=seed.scope_kind==='all_leads'?['frontline','lead']:[...seed.tiers];
  const scope=()=>{
    const kind=form.elements.scope_kind.value,allLeads=kind==='all_leads';
    if(allLeads&&previousScope!=='all_leads')previousTiers=[...form.querySelectorAll('[name=tiers]:checked')].map(x=>x.value);
    host.querySelector('[data-ann-circle-scope]').hidden=kind!=='circle';host.querySelector('[data-ann-project-scope]').hidden=kind!=='project';
    host.querySelector('[data-ann-all-leads-hint]').hidden=!allLeads;host.querySelector('[data-ann-receiving-tiers]').hidden=allLeads;
    const authorization=kind==='circle'||allLeads?options.publisher:options.publisher.projects.find(p=>p.id===Number(form.elements.project_id.value));
    [...form.elements.category.options].forEach(x=>x.disabled=!authorization?.categories.includes(x.value));
    if(form.elements.category.selectedOptions[0]?.disabled)form.elements.category.value=authorization?.categories[0]||'';
    form.querySelectorAll('[name=tiers]').forEach(x=>{x.disabled=allLeads||!authorization?.tiers.includes(x.value);if(allLeads)x.checked=x.value==='lead';else if(previousScope==='all_leads')x.checked=!x.disabled&&previousTiers.includes(x.value);else if(x.disabled)x.checked=false;});
    previousScope=kind;
  };scope();
  form.elements.scope_kind.onchange=scope;form.elements.project_id.onchange=scope;
  if(seed.id&&seed.responsibility_scope_locked){form.querySelectorAll('[name=category],[name=scope_kind],[name=project_id],[name=attraction_ids]').forEach(x=>x.disabled=true);const hint=document.createElement('p');hint.className='field-hint';hint.textContent='板块和发布范围由共同负责人配置。可在下方调整接收层级。';form.querySelector('.announcement-form-grid').after(hint);}
  form.oninput=()=>{draft();clearReview();};
  form.addEventListener('change',()=>{draft();clearReview();});
  host.querySelectorAll('[data-ann-back]').forEach(button=>button.onclick=()=>{draft();feed();});
  let posterDispose=null;
  const posterButton=host.querySelector('[data-ann-poster]');
  posterButton.onclick=async()=>{
    if(uploading||publishing)return;
    if(attachments.length>=12){toast('最多添加12个文件',true);return;}
    posterButton.disabled=true;
    let poster;
    try{poster=await loadPoster();}
    catch(error){if(current())fail(error);return;}
    finally{posterButton.disabled=false;}
    if(!current()||uploading||publishing)return;
    if(attachments.length>=12){toast('最多添加12个文件',true);return;}
    draft();clearReview();posterDispose?.();
    const workbench=host.querySelector('#announcementPosterWorkbench');
    form.hidden=true;workbench.hidden=false;
    const outgoing=values();outgoing.scope=scopeLabel(outgoing);
    posterDispose=await poster.renderAnnouncementPosterEditor({container:workbench,isCurrent:current,seed:outgoing,
      onClose:()=>{if(current()){workbench.hidden=true;workbench.innerHTML='';form.hidden=false;}},
      onUse:item=>{if(!current())return;if(attachments.length>=12)throw new Error('最多添加12个文件');if(!attachments.some(x=>x.file_id===item.file_id))attachments.push({file_id:item.file_id,kind:attachments.some(x=>x.kind==='cover')?'image':'cover',caption:item.alt_text||'',filename:item.title,url:'/api/files/'+item.file_id});assets();draft();toast('配图已加入公告');}
    });
  };
  function assets(){clearReview();host.querySelector('#announcementAttachments').innerHTML=attachments.map((x,index)=>`<div class="announcement-asset-row">${x.kind!=='attachment'&&x.url?`<img src="${esc(portalPath(x.url+(x.url.includes('?')?'&':'?')+'preview=true'))}" alt="${esc(x.caption||x.filename||'待用图片')}">`:''}<span>${esc(x.filename||'图片')} · ${x.kind==='cover'?'封面':x.kind==='image'?'正文图':'附件'}</span>${x.kind==='attachment'?'':`<button type="button" class="secondary" data-ann-cover="${index}">${x.kind==='cover'?'取消封面':'设封面'}</button><input aria-label="图片说明" data-ann-caption="${index}" maxlength="300" value="${esc(x.caption||'')}" placeholder="图片说明">`}<button type="button" class="secondary" data-ann-remove-asset="${index}">移除</button></div>`).join('');
    host.querySelectorAll('[data-ann-remove-asset]').forEach(b=>b.onclick=()=>{attachments.splice(Number(b.dataset.annRemoveAsset),1);assets();draft();});
    host.querySelectorAll('[data-ann-cover]').forEach(b=>b.onclick=()=>{
      const picked=attachments[Number(b.dataset.annCover)],wasCover=picked.kind==='cover';
      attachments.forEach(x=>{if(x.kind==='cover')x.kind='image';});
      if(!wasCover)picked.kind='cover';
      assets();draft();
    });
    host.querySelectorAll('[data-ann-caption]').forEach(input=>input.oninput=()=>{attachments[Number(input.dataset.annCaption)].caption=input.value;draft();});
  }assets();
  async function library(){try{const data=await api('/api/announcement-media/images?page='+libraryPage);if(!current())return;host.querySelector('#announcementLibrary').innerHTML=`<div class="announcement-library-grid">${data.items.map(x=>`<button type="button" class="secondary" data-ann-pick-image="${x.id}"><img src="${esc(portalPath(x.preview_url))}" alt="${esc(x.alt_text||x.title)}" loading="lazy"><span>${esc(x.title)}</span></button>`).join('')||'<p class="field-hint">暂无待用图片，可上传或制作海报。</p>'}</div><div class="actions"><button type="button" class="secondary" data-ann-library-prev ${libraryPage===1?'disabled':''}>上一页</button><span>${libraryPage} / ${data.pages}</span><button type="button" class="secondary" data-ann-library-next ${libraryPage>=data.pages?'disabled':''}>下一页</button></div>`;
    host.querySelectorAll('[data-ann-pick-image]').forEach(b=>b.onclick=()=>{const x=data.items.find(x=>x.id===Number(b.dataset.annPickImage));if(attachments.length>=12){toast('最多添加12个文件',true);return;}if(!attachments.some(a=>a.file_id===x.file_id))attachments.push({file_id:x.file_id,kind:'image',caption:x.alt_text||'',filename:x.title,url:'/api/files/'+x.file_id});assets();draft();});
    host.querySelector('[data-ann-library-prev]').onclick=()=>{libraryPage--;library();};host.querySelector('[data-ann-library-next]').onclick=()=>{libraryPage++;library();};
  }catch(e){fail(e);}}
  host.querySelector('[data-ann-library]').onclick=library;
  async function upload(input,images){if(uploading||publishing){toast('请等待当前操作完成',true);input.value='';return;}const files=[...input.files];if(files.length+attachments.length>12){toast('最多添加12个文件',true);input.value='';return;}clearReview();uploading=true;input.disabled=true;form.querySelector('button[type=submit]').disabled=true;try{for(const file of files){if(file.size>(images?10:20)*1024*1024)throw new Error(images?'图片不能超过10MB':'附件不能超过20MB');const data=new FormData();data.set(images?'image':'file',file);if(images){data.set('title',file.name.slice(0,120));data.set('source','photo');data.set('request_key',newSubmissionKey());}const result=await api(images?'/api/announcement-media/images':'/api/announcements/assets',{method:'POST',body:data});if(!current())return;const item=images?{file_id:result.item.file_id,kind:'image',caption:'',filename:file.name,url:'/api/files/'+result.item.file_id}:result;attachments.push(item);assets();draft();}}catch(e){fail(e);}finally{uploading=false;input.disabled=false;input.value='';if(current())form.querySelector('button[type=submit]').disabled=false;}}
  host.querySelector('[data-ann-images]').onchange=e=>upload(e.target,true);host.querySelector('[data-ann-documents]').onchange=e=>upload(e.target,false);
  function showEditReview(data,markup){
    const a={...data,...markup};
    const marked=(key,value)=>announcementMarkedField(a,key,value);
    const thumbnails=a.attachments.map(asset=>{
      const caption=asset.caption||asset.filename;
      const media=asset.kind==='attachment'
        ?attachmentControl(asset.url,asset.filename,asset.filename.toLowerCase().endsWith('.pdf')?'pdf':'')
        :`<button type="button" class="secondary ann-preview-image" data-image-preview="${esc(asset.url)}" data-image-title="${esc(caption)}"><img src="${esc(portalPath(asset.url+'?preview=true'))}" alt="${esc(caption)}"></button><span>${esc(caption)}</span>`;
      return `<div class="ann-preview-asset">${media}${announcementAssetChange(asset)}</div>`;
    }).join('');
    review.innerHTML=`<button type="button" class="secondary ann-continue-edit" data-ann-continue-edit>${navIcon('arrowBack')}继续编辑</button>
      <article class="ann-edit-preview" aria-label="公告修改预览">
        <p class="field-hint">${marked('category',a.category)} · V${a.version}</p>
        <h2>${marked('title',a.title)}</h2>
        <p class="field-hint">首次发布 ${esc(announcementDate(seed.published_at).slice(0,10))}${seed.publisher_name?' · '+esc(seed.publisher_name):''}</p>
        ${announcementRevision(a,false,'本次修改')}
        ${a.summary?`<p><strong>重点</strong>　${marked('summary',a.summary)}</p>`:''}
        <div class="announcement-review-body">${announcementMarkedBody(a)}</div>
        <section class="ann-edit-scope"><p><strong>签收对象</strong>　${marked('scope',scopeLabel(a))} · ${marked('tiers',a.tiers.map(t=>options.tiers[t]||t).join('、'))}</p>
        <p class="field-hint">${marked(a.training_required?'training':'confirmation_level',a.training_required?'培训码＋签字 · '+a.trainer_ids.map(id=>trainingOptions.items.find(x=>x.id===id)?.name||id).join('、'):announcementLevel[a.confirmation_level])}
          · 生效 ${marked('effective_on',a.effective_on)} · 截止 ${marked('due_on',a.due_on||'未设置')} · 失效 ${marked('expires_on',a.expires_on||'持续有效')}</p></section>
        ${thumbnails}
        <p class="field-hint">新版生效时切换待办和培训码，旧版签收记录保留。</p>
        <div class="actions ann-edit-actions"><button type="button" class="primary" data-ann-final-publish>保存修改</button></div>
      </article>`;
    heading.hidden=true;form.hidden=true;review.hidden=false;
    const back=review.querySelector('[data-ann-continue-edit]');
    back.onclick=()=>{
      heading.hidden=false;form.hidden=false;review.hidden=true;clearReview();
      form.querySelector('[name=title]').focus();
    };
    bindImagePreviews(review);
    back.focus();
  }
  async function save(data){
    if(publishing||!current())return;
    publishing=true;
    const restore=disableAnnouncementControls(data.id?review:form);
    try{
      const {id,versions,body_lines,...outgoing}=data;
      const response=await api(id?'/api/announcements/'+id+'/versions':'/api/announcements',json('POST',outgoing));
      if(!current())return;
      ui.draft=null;
      center.querySelector('[data-ann-draft-bar]')?.setAttribute('hidden','');
      ui.view='manage';ui.page=1;
      toast(response.scheduled?'新版已安排于 '+response.scheduled.effective_on+' 生效':id?'修改已保存':'公告已发布');
      await counts();
      if(current())await records(response.id);
    }catch(error){fail(error);}
    finally{restore();publishing=false;}
  }
  form.onsubmit=async e=>{
    e.preventDefault();
    if(uploading||publishing)return;
    const data=values();
    if(data.training_required&&!data.trainer_ids.length){toast('请选择培训师',true);return;}
    if(!data.tiers.length||data.scope_kind==='circle'&&!data.attraction_ids.length){toast('请选择范围和接收层级',true);return;}
    draft();
    if(data.id){
      publishing=true;
      const restore=disableAnnouncementControls(form);
      try{
        const markup=await api('/api/announcements/'+data.id+'/versions/preview',json('POST',data));
        if(!current())return;
        showEditReview(data,markup);
      }catch(error){fail(error);return;}
      finally{restore();publishing=false;}
    }else{
      review.innerHTML=`<div class="announcement-review"><h3>${esc(data.title)}</h3><p>${esc(data.category)} · ${esc(scopeLabel(data))}
        <br>${data.tiers.map(x=>esc(options.tiers[x])).join('、')} · ${data.training_required?'培训码＋签字 · 培训师 '+data.trainer_ids.map(id=>esc(trainingOptions.items.find(x=>x.id===id)?.name||id)).join('、'):announcementLevel[data.confirmation_level]} · 生效 ${esc(data.effective_on)}${data.due_on?' · 截止 '+esc(data.due_on):''}${data.expires_on?' · 失效 '+esc(data.expires_on):' · 持续有效'} · 附件 ${data.attachments.length}</p><p>${esc(data.summary)}</p><p class="announcement-review-body">${esc(data.body)}</p><button type="button" class="primary" data-ann-final-publish>确认发布</button></div>`;
    }
    review.querySelector('[data-ann-final-publish]').onclick=()=>save(data);
  };
}
