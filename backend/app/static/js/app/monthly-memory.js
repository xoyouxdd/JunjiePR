import { uiText } from '../language.js';
// Personal, browser-only recognition keepsake; never changes records or scores.
import { COPY_BANK } from './monthly-memory-copy.js';
import { esc, memberHomeMonthLabel, portalPath } from './format.js';

const allowedRoles=new Set(['CM','TR','TA_SUPERVISOR','SUPERVISOR','TALEAD','LEAD']);
const hash=text=>Array.from(text).reduce((value,char)=>(Math.imul(value,31)+char.codePointAt(0))>>>0,0);
const monthName=month=>['一','二','三','四','五','六','七','八','九','十','十一','十二'][Number(month.slice(5))-1]+'月';
function memoryEligible(me){return !me?.rotation_temporary&&allowedRoles.has(me?.base_role_code||me?.role_code);}
function memoryRecords(rows,me,month){return rows.filter(row=>row.status==='confirmed'&&String(row.recognition_date||'').slice(0,7)===month&&Number(row.employee_id)===Number(me.id)&&(String(row.content||'').trim()||String(row.poc_reason||'').trim())).sort((a,b)=>String(a.recognition_date).localeCompare(String(b.recognition_date))||Number(a.id)-Number(b.id));}
function quoteRecord(row){const text=String(row.content||'');const poc=String(row.poc_reason||'');return [text,poc&&poc!==text?poc:''].filter(Boolean).join('\n');}
function wrapEnglishTitle(title){
 if(title.length<=22)return title;
 const split=title.indexOf(' ',Math.floor(title.length/2)-2);
 return split<0?title:title.slice(0,split)+'\n'+title.slice(split+1);
}
function composeMemory({me,month,records,storage=null}){
 const seed=String(me.id)+'|'+month+'|'+COPY_BANK.version;
 const options=[...COPY_BANK.themes.filter(t=>['mixed','general','editorial'].includes(t.key))];
 const key='fz-memory-copy:'+me.id+':'+COPY_BANK.version;
 let history={};try{history=JSON.parse(storage?.getItem(key)||'{}')||{};if(typeof history!=='object'||Array.isArray(history))history={};}catch{}
 const monthIndex=value=>Number(value.slice(0,4))*12+Number(value.slice(5));
 const prior=history[month];const recent=Object.entries(history).filter(([m])=>m!==month&&/^\d{4}-(0[1-9]|1[0-2])$/.test(m)).sort(([a],[b])=>Math.abs(monthIndex(a)-monthIndex(month))-Math.abs(monthIndex(b)-monthIndex(month))||b.localeCompare(a)).slice(0,6).map(([,value])=>value);
 const choose=kind=>{const values=options.flatMap(t=>t[kind]);const excluded=new Set(recent.map(v=>v?.[kind]));const pool=values.filter(v=>!excluded.has(v));return prior&&values.includes(prior[kind])?prior[kind]:(pool.length?pool:values)[hash(seed+'|'+kind)%(pool.length||values.length)];};
 const selected={titles:choose('titles'),openings:choose('openings'),closings:choose('closings')};
 // Keep recently visited months, including an old month just reopened. A date-
 // sorted limit would discard that choice immediately and let its text drift.
 try{const entries=Object.entries(history).filter(([m])=>m!==month&&/^\d{4}-(0[1-9]|1[0-2])$/.test(m));const bounded=Object.fromEntries([...entries,[month,selected]].slice(-18));storage?.setItem(key,JSON.stringify(bounded));}catch{}
 const fill=text=>uiText(text.replaceAll('{month}',monthName(month)));
 const title=fill(selected.titles);const chars=Array.from(title);const heading=/^[^一-龥]+$/.test(title)?wrapEnglishTitle(title):title.includes('，')?title.replace('，','，\n'):chars.length>6?chars.slice(0,Math.ceil(chars.length/2)).join('')+'\n'+chars.slice(Math.ceil(chars.length/2)).join(''):title;
 return {heading,blocks:[{kind:'opening',text:fill(selected.openings)},{kind:'facts',text:uiText('本月收到的肯定：')+records.map(row=>'“'+quoteRecord(row)+'”').join(uiText('、'))},{kind:'closing',text:fill(selected.closings)}]};
}
// Canvas text measurement also drives pagination: every character is retained.
function layoutMemoryRows(context,text,width){
 const result=[],paragraphs=String(text).split('\n');
 paragraphs.forEach((paragraph,index)=>{const rows=[];let line='';for(const char of Array.from(paragraph)){if(line&&context.measureText(line+char).width>width){if(/[，。！？；：、）》”’]/.test(char)){line+=char;rows.push(line);line='';}else{rows.push(line);line=char;}}else line+=char;}if(line||!rows.length)rows.push(line);rows.forEach((value,i)=>result.push({line:value,raw:value+(i===rows.length-1&&index<paragraphs.length-1?'\n':'')}));});
 return result;
}
function wrapMemoryText(context,text,width){return layoutMemoryRows(context,text,width).map(row=>row.line);}
function paginateMemory(blocks){const canvas=document.createElement('canvas'),ctx=canvas.getContext('2d');ctx.font='34px "SimSun","Songti SC",serif';const pages=[[]];let used=0;for(const block of blocks){const rows=layoutMemoryRows(ctx,block.text,868);while(rows.length){let capacity=Math.floor((1180-used-36)/64);if(capacity<1){pages.push([]);used=0;capacity=17;}const chunk=rows.splice(0,capacity);pages.at(-1).push({kind:block.kind,rows:chunk.map(row=>row.line),text:chunk.map(row=>row.raw).join('')});used+=chunk.length*64+36;if(rows.length){pages.push([]);used=0;}}}return pages;}
let catalogPromise;
function loadCatalog(){if(!catalogPromise)catalogPromise=fetch(portalPath('/static/images/avatars/catalog.json')).then(r=>{if(!r.ok)throw Error('插画目录读取失败');return r.json();}).then(data=>data.avatars.filter(a=>/^[a-z0-9][a-z0-9-]{0,79}$/.test(a.key))).catch(error=>{catalogPromise=null;throw error;});return catalogPromise;}
async function createMemoryPng({page,heading,name,month,artURL,index,total}){
 const image=new Image();image.src=artURL;await image.decode();
 const canvas=document.createElement('canvas');canvas.width=1080;const ctx=canvas.getContext('2d');ctx.font='28px "Microsoft YaHei",sans-serif';const names=wrapMemoryText(ctx,name,600);const coverHeight=Math.max(530,440+(names.length-1)*38+52),coverOffset=coverHeight-530;
 canvas.height=600+coverOffset+page.reduce((n,b)=>n+b.rows.length*64+36,0)+195;const height=canvas.height;
 ctx.fillStyle='#faf6eb';ctx.fillRect(0,0,1080,height);const gradient=ctx.createLinearGradient(0,0,1080,coverHeight);gradient.addColorStop(0,'#285b49');gradient.addColorStop(1,'#183f35');ctx.fillStyle=gradient;ctx.fillRect(0,0,1080,coverHeight);
 ctx.save();ctx.beginPath();ctx.rect(0,0,1080,coverHeight);ctx.clip();ctx.strokeStyle='#d6c18a25';ctx.lineWidth=2;for(const x of [1050,1100]){ctx.beginPath();ctx.arc(x,30,270,0,Math.PI*2);ctx.stroke();}ctx.restore();
 ctx.fillStyle='#e3d1a0';ctx.font='25px "Microsoft YaHei",sans-serif';ctx.fillText(uiText('FZ · 月度回忆'),70,82);ctx.textAlign='right';ctx.fillText(month.replace('-',' / '),1010,82);ctx.textAlign='left';ctx.strokeStyle='#ffffff25';ctx.beginPath();ctx.moveTo(70,120);ctx.lineTo(1010,120);ctx.stroke();
 ctx.save();ctx.translate(210,327);ctx.rotate(-6*Math.PI/180);ctx.fillStyle='#fffdf5';ctx.shadowColor='#0e2b3450';ctx.shadowBlur=20;ctx.fillRect(-139,-145,278,290);ctx.shadowBlur=0;ctx.drawImage(image,-128,-134,256,256);ctx.restore();
 ctx.fillStyle='#d0c392';ctx.font='23px sans-serif';ctx.fillText('MONTHLY MEMORIES',410,215);ctx.fillStyle='#fff1bc';const titles=heading.split('\n');const longest=Math.max(...titles.map(s=>Array.from(s).length));ctx.font=`bold ${Math.min(64,Math.floor(590/longest))}px "SimSun","Songti SC",serif`;titles.forEach((s,i)=>ctx.fillText(s,410,300+i*83));
 ctx.fillStyle='#e0e6cc';ctx.font='28px "Microsoft YaHei",sans-serif';names.forEach((s,i)=>ctx.fillText(s,410,440+i*38));ctx.fillStyle='#c5a45d';ctx.fillRect(0,coverHeight,1080,6);
 let y=620+coverOffset;for(const block of page){if(block.kind==='facts'){ctx.fillStyle='#f6f2e8';ctx.fillRect(70,y-43,940,block.rows.length*64+20);ctx.fillStyle='#c4a25c';ctx.fillRect(70,y-43,5,block.rows.length*64+20);}ctx.fillStyle=block.kind==='closing'?'#786a47':'#3f5e4a';ctx.font='34px "SimSun","Songti SC",serif';for(const row of block.rows){ctx.fillText(row,106,y);y+=64;}y+=36;}
 ctx.strokeStyle='#e2dac4';ctx.beginPath();ctx.moveTo(70,height-150);ctx.lineTo(1010,height-150);ctx.stroke();ctx.fillStyle='#777f6d';ctx.font='23px "Microsoft YaHei",sans-serif';ctx.fillText(uiText('珍藏于 '+memberHomeMonthLabel(month)),70,height-105);ctx.fillText(uiText('FZ团队工作台'),70,height-45);ctx.textAlign='right';ctx.fillText(uiText(total>1?`${index+1} / ${total} · 月度回忆`:'月度回忆'),1010,height-45);
 const blob=await new Promise(resolve=>canvas.toBlob(resolve,'image/png'));if(!blob)throw Error('图片生成失败，请重试');return blob;
}
function mountMonthlyMemory(host,{me,month,rows,isCurrent,compact=false}){
 let readExpanded=false;
 me={...me}; // Keep the name and record owner bound to this mounted month.
 let disposed=false,busy=false,items=null,group='',catalogPage=0,page=0,art='new-zoo-clawhauser',urls=[],files=[],generation=0;
 const artPreferenceKey='fz-memory-artwork:'+me.id;
 try{const saved=localStorage.getItem(artPreferenceKey);if(/^[a-z0-9][a-z0-9-]{0,79}$/.test(saved||''))art=saved;}catch{}
 const valid=()=>!disposed&&host.isConnected&&isCurrent();
 const records=memoryRecords(rows,me,month);const buildNarrative=()=>records.length?composeMemory({me,month,records,storage:(()=>{try{return window.localStorage;}catch{return null;}})()}):null;
 let narrative=buildNarrative();
 let pages=narrative?paginateMemory(narrative.blocks):[];
 const artURL=()=>portalPath('/static/images/avatars/'+art+'-160.webp');
 function revoke(){urls.forEach(url=>URL.revokeObjectURL(url));urls=[];files=[];}
 function clearExport(){revoke();host.querySelector('[data-memory-exports]')?.replaceChildren();const share=host.querySelector('[data-memory-share]');if(share)share.hidden=true;}
 function card(){const blocks=pages[page]||[];return `<article class="monthly-memory-card${compact?' mm-compact-card':''}${readExpanded?' mm-is-expanded':''}"><div class="mm-top"><span>FZ · 月度回忆</span><span>${esc(month.replace('-',' / '))}</span></div><div class="mm-cover"><figure><img src="${esc(artURL())}" width="160" height="160" alt="${esc(items?.find(a=>a.key===art)?.name||'手绘插画')}" decoding="async"></figure><div><small>MONTHLY MEMORIES</small><h3>${esc(narrative.heading)}</h3><p class="mm-name">${esc(me.name)}</p></div></div><div class="mm-body">${blocks.map(block=>`<p class="mm-${block.kind}">${esc(block.text)}</p>`).join('')}<div class="mm-sign">珍藏于 ${esc(memberHomeMonthLabel(month))}</div><footer><span>FZ团队工作台</span><span>${pages.length>1?`${page+1} / ${pages.length} · `:''}月度回忆</span></footer></div></article>`;}
 function status(text){const node=host.querySelector('[data-memory-status]');if(node)node.textContent=text;}
 function renderCard(){host.querySelector('[data-memory-page]').closest('.mm-pages').hidden=pages.length<2;host.querySelector('[data-memory-card]').innerHTML=card();const image=host.querySelector('.mm-cover img');image.onerror=()=>{if(!valid()||!image.isConnected||host.querySelector('.mm-cover img')!==image||art==='new-zoo-clawhauser')return;art='new-zoo-clawhauser';++generation;clearExport();try{localStorage.removeItem(artPreferenceKey);}catch{}renderCard();if(items)renderCatalog();status('所选插画暂不可用，已使用默认插画，请重新保存图片');};host.querySelector('[data-memory-page]').textContent=`第 ${page+1} / ${pages.length} 张`;host.querySelector('[data-memory-prev]').disabled=page===0;host.querySelector('[data-memory-next]').disabled=page===pages.length-1;}
 function renderCatalog(){const selected=items.filter(item=>!group||item.group===group);const count=Math.max(1,Math.ceil(selected.length/8));catalogPage=Math.max(0,Math.min(catalogPage,count-1));host.querySelector('[data-memory-catalog]').innerHTML=`<label>插画分类<select data-memory-group><option value="">全部插画 · ${items.length} 张</option>${[...new Set(items.map(a=>a.group))].map(name=>`<option${name===group?' selected':''}>${esc(name)}</option>`).join('')}</select></label><div class="mm-art-grid">${selected.slice(catalogPage*8,catalogPage*8+8).map(a=>`<button type="button" data-memory-art="${esc(a.key)}" aria-pressed="${a.key===art}"><img src="${esc(portalPath('/static/images/avatars/'+a.key+'-160.webp'))}" width="160" height="160" loading="lazy" alt=""><span>${esc(a.name)}</span></button>`).join('')}</div><div class="mm-pages"><button type="button" data-memory-art-prev ${catalogPage===0?'disabled':''}>上一页</button><span>${catalogPage+1} / ${count}</span><button type="button" data-memory-art-next ${catalogPage===count-1?'disabled':''}>下一页</button></div>`;}
 if(!records.length){host.innerHTML='<p class="empty">本月暂无已确认的认可记录，有记录后即可生成回忆卡。</p>';return()=>{disposed=true;};}
 host.innerHTML=`<section class="monthly-memory-editor${compact?' monthly-memory-compact':''}"><header class="mm-heading"><div><h3>月度回忆</h3><p>${esc(memberHomeMonthLabel(month))} · 由本月 ${records.length} 条已确认认可整理</p></div></header><div data-memory-card></div><div class="mm-pages" ${pages.length<2?'hidden':''}><button type="button" data-memory-prev>← 上一张</button><span data-memory-page></span><button type="button" data-memory-next>下一张 →</button></div><div class="mm-actions">${compact?'<button type="button" class="secondary" data-memory-read aria-expanded="false">阅读全文</button>':''}<button type="button" class="secondary" data-memory-library aria-expanded="false">${compact?'换插画':'换插画 · 完整素材库'}</button><button type="button" class="primary" data-memory-save>${compact?'保存图片':'一键保存图片'}</button></div><div class="mm-library" data-memory-catalog hidden></div><details class="mm-originals"><summary>查看认可原话 · ${records.length} 条</summary>${records.map(row=>`<article><small>${esc(row.recognition_date)} · ${esc(row.recognition_type||'认可')}</small><p>${esc(quoteRecord(row))}</p></article>`).join('')}<p>原始记录保持不变，回忆卡仅供本人留存。</p></details><p data-memory-status class="field-hint" role="status" aria-live="polite"></p><button type="button" data-memory-share hidden>系统分享 / 存储图片</button><div class="mm-exports" data-memory-exports></div></section>`;
 renderCard();
 const click=async event=>{const button=event.target.closest('button');if(!button||busy||!valid())return;
 if(button.hasAttribute('data-memory-read')){readExpanded=!readExpanded;host.querySelector('.monthly-memory-card')?.classList.toggle('mm-is-expanded',readExpanded);button.setAttribute('aria-expanded',String(readExpanded));button.textContent=readExpanded?'收起全文':'阅读全文';}
 else if(button.hasAttribute('data-memory-library')){const target=host.querySelector('[data-memory-catalog]');if(!target.hidden){target.hidden=true;button.setAttribute('aria-expanded','false');return;}button.disabled=true;status('正在读取插画素材…');try{items=await loadCatalog();if(!valid())return;renderCatalog();target.hidden=false;button.setAttribute('aria-expanded','true');button.textContent=`换插画 · ${items.length} 张`;status('');}catch(error){if(valid())status(error.message+'，请再次点击重试');}finally{if(button.isConnected)button.disabled=false;}}
 else if(button.dataset.memoryArt){if(!items?.some(a=>a.key===button.dataset.memoryArt))return;art=button.dataset.memoryArt;try{localStorage.setItem(artPreferenceKey,art);}catch{}++generation;clearExport();renderCard();renderCatalog();status('插画已更新');}
 else if(button.hasAttribute('data-memory-art-prev')||button.hasAttribute('data-memory-art-next')){catalogPage+=button.hasAttribute('data-memory-art-next')?1:-1;renderCatalog();}
 else if(button.hasAttribute('data-memory-prev')||button.hasAttribute('data-memory-next')){page=Math.max(0,Math.min(pages.length-1,page+(button.hasAttribute('data-memory-next')?1:-1)));renderCard();}
 else if(button.hasAttribute('data-memory-share')){const token=generation;try{await navigator.share({files});if(valid()&&token===generation)status('已完成系统分享操作，仍可下载或长按图片保存。');}catch(error){if(valid()&&token===generation)status(error.name==='AbortError'?'已取消分享，仍可下载或长按图片保存。':'系统分享不可用，请下载或长按图片保存。');}}
 else if(button.hasAttribute('data-memory-save')){busy=true;const token=++generation;button.disabled=true;status('正在生成高清 PNG…');clearExport();try{await document.fonts.ready;if(!valid()||token!==generation)return;pages=paginateMemory(narrative.blocks);page=Math.min(page,pages.length-1);renderCard();const generated=[];for(let i=0;i<pages.length;i++){const blob=await createMemoryPng({page:pages[i],heading:narrative.heading,name:String(me.name||''),month,artURL:artURL(),index:i,total:pages.length});if(!valid()||token!==generation)return;generated.push(new File([blob],`${uiText('月度回忆')}_${month}_${String(me.name||uiText('本人')).replace(/[\\/:*?"<>|]/g,'_')}${pages.length>1?'_'+(i+1):''}.png`,{type:'image/png'}));}files=generated;urls=files.map(file=>URL.createObjectURL(file));const target=host.querySelector('[data-memory-exports]');files.forEach((file,i)=>{const link=document.createElement('a');link.href=urls[i];link.download=file.name;link.textContent=pages.length>1?`下载第 ${i+1} 张 PNG`:'下载 PNG';const img=document.createElement('img');img.src=urls[i];img.alt=me.name+'的月度回忆卡，可长按保存';target.append(link,img);if(files.length===1)link.click();});const share=host.querySelector('[data-memory-share]');try{share.hidden=!(navigator.canShare&&navigator.canShare({files}));}catch{share.hidden=true;}status(files.length===1?'PNG 已生成。如未开始下载，可点击下方“下载 PNG”；手机也可长按图片保存。':`已生成 ${files.length} 张图片，全部认可均已保留，请逐张下载或使用系统分享。`);}catch(error){if(valid()&&token===generation)status('保存失败：'+error.message+'。可重试，不影响原始记录。');}finally{busy=false;if(valid())button.disabled=false;}}
 };
 const change=event=>{if(!event.target.matches('[data-memory-group]'))return;group=event.target.value;catalogPage=0;renderCatalog();};host.addEventListener('click',click);host.addEventListener('change',change);
 const onLanguageChange=()=>{
  if(!valid())return;
  ++generation;clearExport();status('');
  narrative=buildNarrative();pages=paginateMemory(narrative.blocks);
  page=Math.min(page,pages.length-1);renderCard();
 };
 document.addEventListener('fz-language-change',onLanguageChange);
 return()=>{document.removeEventListener('fz-language-change',onLanguageChange);disposed=true;++generation;revoke();host.removeEventListener('click',click);host.removeEventListener('change',change);};
}
export { memoryEligible, memoryRecords, composeMemory, wrapMemoryText, paginateMemory, createMemoryPng, mountMonthlyMemory };
