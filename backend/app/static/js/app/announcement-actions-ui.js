// Revision and editing helpers are needed only after opening an announcement.
import { esc } from './format.js';

const announcementChangeLabels={title:'标题',summary:'重点',body:'正文',category:'板块',scope:'签收范围',
  tiers:'接收层级',confirmation_level:'确认方式',training:'培训设置',effective_on:'生效日',
  due_on:'截止日',expires_on:'失效日',images:'配图',attachments:'附件'};
function announcementRevision(a,canConfirm=false,heading=`V${a.version} 更新`){
  if(a.version<=1)return '';
  const fields=(a.changed_fields||[]).map(key=>announcementChangeLabels[key]).filter(Boolean);
  const removed=[a.removed_body_lines&&`删除正文 ${a.removed_body_lines} 行`,
    a.removed_assets?.images&&`移除配图 ${a.removed_assets.images} 张`,
    a.removed_assets?.attachments&&`移除附件 ${a.removed_assets.attachments} 个`].filter(Boolean);
  return `<div class="announcement-update"><strong>${esc(heading)}</strong>${fields.length?`<p>已调整 ${fields.join('、')}</p>`:''}${a.change_summary?`<p>${esc(a.change_summary)}</p>`:''}${removed.length?`<p>${removed.join(' · ')}</p>`:''}${canConfirm?'<span>请确认当前版本</span>':''}</div>`;
}
function announcementAssetChange(asset){
  return asset.change?`<mark>${asset.change==='added'?'新增':'已修改'}</mark>`:'';
}
function announcementMarkedField(a,key,value){
  return a.changed_fields?.includes(key)?`<mark>${esc(value)}</mark>`:esc(value);
}
function announcementMarkedBody(a){
  return a.body_lines.map(({changed,text})=>changed?`<mark>${esc(text)}</mark>`:esc(text)).join('\n');
}
function disableAnnouncementControls(container){
  const controls=[...container.querySelectorAll('input,textarea,select,button')].map(el=>[el,el.disabled]);
  controls.forEach(([el])=>el.disabled=true);
  return ()=>controls.forEach(([el,disabled])=>el.disabled=disabled);
}
export { announcementRevision, announcementAssetChange, announcementMarkedField, announcementMarkedBody, disableAnnouncementControls };
