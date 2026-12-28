'use strict';
const preferred7=()=>localStorage.getItem(storage+'-view-'+me)==='letter'?'letter':'form';
const example7='各位辛苦啦，15:20 SDMT 入口指示牌已重新固定，未影响运营，麻烦明早 FZO 开园前复查，谢谢！\n15:45 SDMT 出口指示牌松动，已报修。\n16:10 HPS 入口临时调整，已安排现场引导。\nWTP 今日病假0人，明日1人\nMAZE 21:12 清客完毕，FZ 21:25 清场完毕。\n[图片]';
const more7='17:50 SDMT 出口指示牌已修复，现场复查正常。\n18:10 HPS 入口已恢复，已撤除临时引导。';
const key7=()=>[storage,db.run,db.date,me].join('/'),drafts7=new Map();
function draft7(){const k=key7();if(!drafts7.has(k))drafts7.set(k,{src:'',items:[],done:'',expanded:true});return drafts7.get(k)}
function keep7(z){persist13(z)}
const pics7=d=>d.pics7||[];
function intake7(d){
 const z=draft7();
 if(compact11)return quick11(d,z);return header9(z,d)+
 (z.done?'<div class="done7">'+esc(z.done)+' '+b('v7jump','查看写入位置','link')+'</div>':'')+
 '<div class="compose7"><textarea id="paste7" rows="'+(z.expanded?2:1)+'" placeholder="粘贴微信群消息，自动匹配今日记录…">'+esc(z.src)+'</textarea><div class="tools7"><label class="file7">＋ 图片<input id="file7" type="file" accept="image/png,image/jpeg,image/webp"></label>'+''+'</div></div>'+
 '<div class="foot7">'+small('仅限隔离测试 · 浏览器处理 · 确认后写入')+b('v7parse','快速规则对照','link')+(z.src?b('v7clear','清空草稿','link'):'')+'</div><div id="results7">'+result7(z)+'</div></div>'
}
function refresh7(){if($('#intake7'))$('#intake7').outerHTML=intake7(day())}
function focus7(){const e=$('#paste7');if(e){e.focus({preventScroll:true});e.scrollIntoView({block:'center'})}}
const canon7=t=>t.replace(/[\s。，！!、,；;]/g,'').toLowerCase();
function lines7(t){return t.replace(/\r/g,'').replace(/([。；;])\s*(?=(?:\d{1,2}[:：]\d\d\s*)?(?:SDMT|MAZE|HPS|WTP|ZHP|ZPD|FZ|热力追踪|General|小熊|矿车|迷宫))/ig,'\n').replace(/：/g,':').replace(/[,，；;。]\s*(?=(?:FZ|MAZE|SDMT|WTP|HPS|ZHP|ZPD|热力追踪|General)\s*(?:\d{1,2}:|今日|今天|明日|明天|病假))/gi,'\n').split(/\n+/).map(t=>t.trim().replace(/^(?:各位|大家|各位同事)?(?:辛苦[啦了]?|晚上好|早上好|好)[~～!！,，\s]+/,'').replace(/[,，\s]*(?:谢谢大家|谢谢|辛苦了)[!！。]*$/,'').replace(/^[^:，,]{1,12}:\s*(?=\d{1,2}:\d\d\s+(?:SDMT|WTP|HPS|MAZE|ZHP))/i,'').replace(/[。；]+$/,'').trim()).filter(Boolean)}
function find7(t,d){
 const norm=t.replace(/\bZPD\b/ig,'热力追踪'),x=suggest(norm),stamp=canon7(t);
 let s=x.s,k='event',v={},old,why='',target,ref='',follow='',slot='',add=false;
 const tm=x.time,nums=[...t.matchAll(/(?:[01]?\d|2[0-3]):[0-5]\d/g)].map(m=>m[0].padStart(5,'0'));
 const field=(f,re)=>{const m=t.match(re);if(m)v[f]=m[1]};
 const issue=msg=>({t,stamp,why:msg,s,k,v,selected:false});
 if(/^\[图片\]|^【图片】/.test(t))return issue('只有图片占位符，请改用文字，照片在 Outlook 添加');
 if(/^(收到|好的|谢谢|辛苦了|OK)[！!。]*$/i.test(t))return {...issue('寒暄或回复'),skip:true};
 const number=t.match(/MOD-\d{4,}/i)?.[0].toUpperCase();
 if(number){
 const item=open(d).find(r=>r.num===number);
 if(!item||!writable(db,d,me,item)||!can(db,d,me,item.area))return issue('未找到可更新的未完成编号，请核对');
 if(s&&s!==item.s)return issue('编号和景点不符');
 return {t,stamp,k:item.k,s:item.s,area:item.area,old:item,target:item.id,carry:true,selected:false,why:'补充到 '+number+' · '+subject(item)+'，不会自动关闭',v:{待确认结果:[item.v.待确认结果,t].filter(Boolean).join('；')}}
 }
 if(!s&&/FZ/i.test(t)&&/清场/.test(t)&&!alias.some(([re])=>re.test(t)))s='General';
 if(!s&&/跨景点|全区/.test(t))s='General';
 if(!s&&/LEAD/i.test(t)&&/病假/.test(t))s='LEAD';
 const audit=t.toUpperCase().match(/\b(FZ|ZT)(O|M[14]?|C)\b/);
 if(audit&&/审计/.test(t)){
 s=audit[0];k='audit';if(d.duty[s]!==me)return issue('请由该班次本人填写审计');
 old=list(d,k,s).find(r=>r.by===me);
 for(const f of forms.audit){const m=t.match(new RegExp(f+'[：: ]*([^，,。；;]+)','i'));if(m)v[f]=m[1]}
 if(!Object.keys(v).length)return issue('请标明安全、礼仪、D-look、现场问题或处理反馈');
 target=old?.id||(d.rows['audit-'+s]?'audit-'+s+'-'+me:'audit-'+s);why='请核对本人实际完成的审计'
 }
 if(!s)return issue('需明确景点，或拆成多条消息');
 if(/清场|清客/.test(t)&&/病假|投入|退出|ready|VA\s*\d|停运/i.test(t))return issue('同一条包含不同栏目，请分行核对');
 if(/病假/.test(t)&&/ready|投入|退出|停运/i.test(t))return issue('同一条包含不同栏目，请分行核对');
 if(/(?:(?:病假|人)\s*[:：]?\s*-\d|\d+\.\d+\s*人)/.test(t))return issue('请核对人数');
 if(/(清场|清客)/.test(t)&&/未清|未完|没有|取消|暂缓/.test(t))return issue('尚未完成，不能记录为实际时间');
 if(k==='audit'){}else if(/病假/.test(t)){
 k='sick';if(!sickSites.includes(s))return issue('请注明病假所属景点');
 field('今日',/今[日天]\s*(?:病假)?\s*[:为]?\s*(\d{1,3})(?!\d)/);field('明日',/明[日天]\s*(?:病假)?\s*[:为]?\s*(\d{1,3})(?!\d)/);
 if(/病假/.test(t)&&/\d+人.*[病假]/.test(t))why='请核对日期与数量';if(!Object.keys(v).length||(/明[天日]/.test(t)&&!v.明日)||(/今[天日]/.test(t)&&!v.今日))return issue('请注明今日或明日人数，零请明确写 0');
 }else if(/清客|清场/.test(t)){
 if(block9(t)||!/完毕|完成|已清|结束|清空/.test(t))return issue('未明确实际完成，不填清场时间');if(!tm||nums.length>1||/预计|计划|尚未|未完成/.test(t))return issue('请分别注明实际清客或清场时间');
 if(s==='General'){k='general';v['FZ 实际清场']=tm;old=clearance6(d)[1];target=old.id;if(!old.ver)old=null}
 else{k='ops';v.清场=tm}
 }else if(/\bVA\s*[\d#]*|VA记录/i.test(t)){
 k='va';if(!['WTP','热力追踪'].includes(s)||!tm)return issue('核对 VA 景点和发生时间');
 v.时间=tm;field('编号',/VA\s*(?:编号)?\s*[:#]?\s*([A-Za-z0-9-]+)/i);field('原因',/原因\s*[:为]?\s*([^，,。]+)/);
 if(!v.编号||!v.原因)return issue('请注明 VA 编号和原因');
 v.备注=t.replace(/^[^，,]*[，,]?/,'').replace(/原因\s*[:为]?\s*[^，,。]+[，,]?/,'');if(!v.备注)delete v.备注;old=list(d,k,s).find(r=>r.v.编号===v.编号);why='专项记录，请核对编号和原因'
 }else if(/信号\s*90|90信号/.test(t)){
 k='signal';if(!tm||!rides.includes(s))return issue('请确认信号来源时间及景点');
 v.来源时间=tm;field('信息来源',/来源[:为 ]*([^，,。]+)/);field('响应结果',/结果[:为 ]*([^，,。]+)/);if(nums[1])v.响应时间=nums[1];
 if(!v.信息来源)return issue('请注明信息来源，不含个人资料');
 why='请核对信号时间、结果及隐私'
 }else if(/Downtime|停运|\b10[014]\b/i.test(t)){
 k='down';if(!tm||!rides.includes(s))return issue('请核对停运时间与景点');
 v.时间=tm;v.发生日期=d.date;field('原事件代码',/\b(10[014])\b/);field('WO 工单',/\bWO\s*[:#]?\s*([\w-]+)/i);field('原因',/原因[:为 ]*([^，,。]+)/);
 if(nums[1]&&/恢复/.test(t))v.恢复时间=nums[1];
 if(!v.原事件代码)return issue('请按实际口径填写原事件代码');
 old=list(d,k,s).find(r=>r.v.时间===tm);why='核对代码、时间及未提取字段，不能替代正式记录'
 }else if(/Ready|投入|设备交接|退出/i.test(t)&&rides.includes(s)){
 k='ops';if(/Ready/i.test(t)&&tm)v.Ready=tm;for(const f of ['投入','设备交接','退出'])field(f,new RegExp(f+'\\s*[:为]?\\s*(\\d+)'));
 if(!Object.keys(v).length||/未.*ready|预计|计划/i.test(t))return issue('请核对实际 Ready 时间或设备数');
 if(/早检/.test(t))field('早检',/早检[: ]*([^，,。]+)/);if(/备用|异常/.test(t))why='请核对未提取的其他信息'
 }else{
 if(s==='LEAD')return issue('请核对所属景点');if(!tm)return issue('事件缺少时间，补充原文后重新整理');
 const events=list(d,'event',s).filter(r=>!r.source&&r.v.进度!=='已完成');
 const where=['入口','出口','上客','下客','东侧','西侧','南侧','北侧'].find(f=>t.includes(f));
 const similar=events.filter(r=>{const title=r.v.简述||'';if(thing9(t)&&thing9(title)&&thing9(t)!==thing9(title))return false;return title.length>=3&&[...title].some((_,j)=>j+3<=title.length&&t.includes(title.slice(j,j+3)))});
 const same=similar.filter(r=>!where||r.v.简述.includes(where));
 const change=/已|进展|恢复|完成|复查/.test(t);
 const matches=same.length?same:events.filter(r=>where&&(!thing9(t)||thing9(t)===thing9(r.v.简述))&&r.v.简述.includes(where)&&/恢复|修复|已完成/.test(t));
 if(matches.length===1&&change){old=matches[0];if(!same.length||old.origin!==d.date||!where)why='可能是同一事项，请核对原记录'}
 else if(matches.length>1||similar.length||events.some(r=>r.v.时间===tm))why='位置或描述相似，请核对后单独新增';
 if(old&&old.origin!==d.date){
 if(!old.num||!writable(db,d,me,old)||!can(db,d,me,old.area))return issue('请在交接清单中核对原事项');
 return {t,stamp,k,s,area:old.area,target:old.id,old,carry:true,selected:false,why:'疑似历史交接 '+old.num+' · '+subject(old)+'，仅补充进展',v:{待确认结果:[old.v.待确认结果,t].filter(Boolean).join('；')}}
 }
 const body=t.replace(/麻烦|请大家/g,'').replace(/^[\u4e00-\u9fa5A-Za-z]{1,8}:\s*(?=\d{1,2}:\d\d)/,'').replace(/[，,]\s*谢谢.*/,'');
 if(old){v.处理经过=[old.v.处理经过,body].filter(Boolean).join('；');v.邮件正文=[old.v.邮件正文||[old.v.时间,old.v.简述,old.v.处理经过].filter(Boolean).join('，'),body].join('；')}
 else{v={时间:tm,分类:x.cat||'其他',简述:x.title.replace(/^(SDMT|MAZE|WTP|HPS|ZHP|General|热力追踪)\s*/i,'')||x.title,处理经过:x.handled,邮件正文:body};if(!x.cat&&!why)why='暂归其他，请核对'}
 follow=x.next||(/明早|明日|次日|明天|下一班/.test(body)?body:'');slot=x.owner;if(/复查正常|复核正常|复查无异常|已复查|已复核|无需跟进|不用跟进/.test(follow)&&!/明早|明天|下一班|次日/.test(follow))follow='';
 }
 const area=s==='General'?(old?.area||areaFree6(d)):areaFor(s);
 if(!can(db,d,me,area))return issue('该景点需由 '+area+' 当值 MOD 处理');
 if(k==='ops'&&s==='MAZE'&&['设备交接','投入','退出'].some(f=>v[f]))return issue('请核对设备数量所属景点');
 if(['ops','sick'].includes(k))target=k+'-'+s;
 old=old||d.rows[target];if(old&&!writable(db,d,me,old))return issue('当前身份不可更新原记录');
 if(['down','signal','va'].includes(k)&&list(d,k,s).some(r=>r.state==='无异常'))return issue('与已确认无异常冲突，请先核对原记录');
 if(old&&k!=='event'){
 const changes=Object.keys(v).filter(f=>old.v[f]&&old.v[f]!==v[f]);
 if(changes.length)why='将更改 '+changes.map(f=>f+' '+old.v[f]+' → '+v[f]).join('、');
 if(Object.keys(v).every(f=>old.v[f]===v[f]))return {...issue('数值没有变化'),skip:true}
 }
 return {s,k,area,stamp,t,v,old,target:old?.id||target||crypto.randomUUID(),why,selected:!why,follow,slot}
}
function plan7(z){z.stats9=null;z.ticket8=null;z.busy8=false;z.report8='';z.rule8=true;
 z.done='';z.items=[];keep7(z);
 if(private5(z.src)||z.src.length>16000){z.error='请先移除号码、邮箱和链接，单次不超过 16000 字';return}
 z.error='';const d=day(),seen=new Set(d.stamps7||[]),targets=new Set();
 for(const t of lines7(z.src)){
 const h=canon7(t),r=seen.has(h)?{t,skip:true,why:'已整理'}:find7(t,d);
 seen.add(h);
 if(r.target&&targets.has(r.target)){delete r.target;r.selected=false;r.why='同一记录有多条消息，写入前一条后再核对'}
 if(r.target)targets.add(r.target);
 z.items.push(r)
 }
 prep15(z);keep7(z)
}
function label7(r){if(r.carry)return r.s+' · 交接进展';return r.s+' · '+(r.k==='general'?'清场':r.k==='event'?'运营事件':titles[r.k])}
function result7(z){if(z.items.length&&z.items.every(r=>r.skip))return small('重复或无需记录，已忽略');return conflict13(z)||((z.src&&base15(z)!==db.date?'<div class="origin15">原消息 '+esc(base15(z))+' · 当前 '+db.date+'，请核对勾选</div>':'')+(compact11?miniResult12(z):summary9(z)+plain7(z)))}
function plain7(z){
 if(z.error)return note(z.error,true)+(compact11?b('v8start','重新整理','link'):'');
 if(!z.items.length)return '';
 let skip=z.items.filter(r=>r.skip),n=z.items.filter(r=>r.selected).length,check=z.items.length-skip.length-n;
 return '<div class="summary7"><strong>整理结果</strong><span>'+n+' 项已选</span><span class="warn7">'+check+' 项待核</span><span>'+skip.length+' 项忽略</span></div>'+
 z.items.map((r,i)=>{
 if(r.skip)return '';
 const val=r.carry?r.t:r.k==='event'?r.v.邮件正文:entries(r.v||{}).map(([f,v])=>f+' '+v).join('　');
 return '<div class="line7 '+(r.why?'review7':'')+'"><input aria-label="选入第 '+(i+1)+' 项" type="checkbox" data-pick7="'+i+'" '+(r.selected?'checked ':'')+(r.target?'':'disabled')+'><div><b>'+(r.target?esc(label7(r))+' <em>'+(r.old?'更新':'新增')+'</em>':'待补充')+'</b><div>'+esc(r.target?val:r.t)+'</div>'+
 (r.why?'<div class="warn7">'+esc(r.why)+'</div>':'')+
 follow15(r,i,z)+
 (r.old?.num?small('沿用 '+r.old.num+'，不会自动关闭'):'')+
 (r.raw10?b('rewrite10:'+i,r.v.邮件正文===r.raw10?'使用精简版':'已精简 · 还原原文','link'):'')+(r.ai8?'<div class="hint8">'+esc(r.ai8)+'</div>':'')+'<details><summary>原文与修改</summary><textarea data-edit7="'+i+'" rows="2">'+esc(r.editing??r.t)+'</textarea>'+b('v7edit:'+i,'重新识别','link')+(r.k==='event'&&r.old&&!r.carry&&!r.stamps9?b('v7new:'+i,'改为单独新增','link'):'')+b('v7drop:'+i,'忽略此条','link')+'</details></div></div>'
 }).join('')+(skip.length?'<details><summary>已整理或忽略 · '+skip.length+'</summary>'+skip.map(r=>small(r.t)).join('')+'</details>':'')+
 '<div class="submit7">'+small('未选内容保留在草稿中')+b('v7write','确认写入 '+n+' 项','primary',!n)+'</div>'
}
let inputTimer7;
function sync7(z){z.src=z.items.map(r=>r.t).join('\n');keep7(z);refresh7()}
function analyze7(z){clearTimeout(inputTimer7);if(z.src.trim())return process9(z);plan7(z);refresh7()}
main.addEventListener('input',e=>{
 const el=e.target,z=draft7();
 if(el.id==='paste7'){if(!el.value)reset15(z);if(!el.value)main.querySelector('[data-a=v7clear]')?.remove();z.stats9=null;z.src=el.value;z.ticket8=null;z.busy8=false;z.report8='';z.rule8=false;z.error='';if(main.querySelector('[data-a=v8start]'))main.querySelector('[data-a=v8start]').disabled=false;
 const foot=$('.foot7');if(foot&&!foot.querySelector('[data-a=v7clear]'))foot.insertAdjacentHTML('beforeend',b('v7clear','清空草稿','link'));$('.done7')?.remove();z.done='';z.items=[];keep7(z);clearTimeout(inputTimer7);$('#results7').innerHTML=small('正在匹配当日记录…');inputTimer7=setTimeout(()=>{if(z===draft7()&&$('#paste7')){if(z.src.trim())process9(z);else $('#results7').innerHTML=''}},compact11?380:1150)}
 if(el.dataset.pick7!=null&&z.items.some(r=>r.editing!=null)){el.checked=!el.checked;say('请先重新识别修改的文字');return}if(el.dataset.pick7!=null){z.items[el.dataset.pick7].selected=el.checked;$('#results7').innerHTML=result7(z)}
 if(el.dataset.follow7!=null)z.items[el.dataset.follow7].track=el.checked;
 if(el.dataset.edit7!=null){z.items[el.dataset.edit7].editing=el.value;keep7(z);const write=main.querySelector('[data-a=v7write]');write.disabled=true;write.textContent='请先重新识别'}
});
async function write7(z){
 check(!z.busy8,'请等待网页整理完成');const selected=z.items.filter(r=>r.selected&&r.target);check(selected.length,'请选择记录');
 check(!z.items.some(r=>r.editing!=null),'请先重新识别编辑项');
 const key=key7(),src=z.src;const chosen15=options15(z).filter(o=>selected.some(r=>r.t===o.t));
 await tx((x,d,u)=>{
 check(key===key7()&&src===z.src,'草稿或身份已变化');
 d.stamps7||=[];
 for(const r of selected){
 const prev=d.rows[r.target];check(!changed13(d,r),'相关记录已更新，请重新核对');

 const a=prev||skeleton(r.k,r.s,r.area,r.target);
 check(can(x,d,u,r.area)&&writable(x,d,u,a)&&(a.origin===d.date||r.carry&&a.num&&a.v.进度!=='已完成'),'权限或运营日期变化，请核对');
 check(!(r.k==='general'&&r.v['FZ 实际清场']&&block9(r.t))&&!(r.k==='ops'&&r.v.清场&&block9(r.t)),'清场尚未完成');check(!private5(r.t)&&!private5(JSON.stringify(r.v)),'请删除敏感内容');
 const next=clone(a);Object.assign(next.v,r.v);if(r.k==='event')next.sources10=[...(next.sources10||[]),r.t];
 if(r.carry)next.v.进度='跟进中';
 if(['signal','down','va'].includes(r.k))check(!list(d,r.k,r.s).some(y=>y.state==='无异常'),'专项状态有变化，请重新整理');
 if(r.k==='event'&&!prev)check(!list(d,'event',r.s).some(y=>y.origin===d.date&&y.v.时间===r.v.时间&&y.v.简述===r.v.简述),'该事件已存在，核对后忽略或补充原记录');
 if(r.track&&r.follow&&!next.num){
 next.num='MOD-'+String(++x.seq).padStart(4,'0');next.v.进度='待处理';setTask15(r,next,d,z)
 }
 Object.assign(next,{ver:a.ver+1,by:a.by||u,created:a.created||now(),who:u,time:now(),state:a.state==='待确认'?'待确认':'已填写'});
 d.rows[next.id]=next;d.stamps7.push(...(r.stamps9||[r.stamp]));log(d,u,'微信整理 · '+label7(r),prev,next,r.area)
 }
 d.log[0].base15=base15(z);d.log[0].opts15=chosen15;d.log[0].input14=selected.length===z.items.length?src:selected.map(r=>r.t).join('\n')
 });
 if(z.src!==src||key!==key7())return;z.src=z.items.filter(r=>!r.selected&&!r.skip).map(r=>r.t).join('\n');z.stats9=null;z.report8='';z.rule8=false;z.items=z.items.filter(r=>!r.selected&&!r.skip);for(const it of z.items)if(it.dayRev8!=null)it.dayRev8=day().rev;keep7(z);z.expanded=false;z.done='✓ 已写入 '+selected.length+' 项 · '+[...new Set(selected.map(r=>r.s))].join(' / ');const r=selected[0];z.dest=r.carry?1:({audit:2,sick:8,va:7,signal:9,down:10})[r.k]??3+Object.values(groups).findIndex(g=>g.includes(r.s));render();if(!compact11)say(z.done);if(compact11&&!z.src)window.scrollTo(0,0)
}
async function run7(a,id){
 const z=draft7();
 if(a==='v7parse'){z.src=$('#paste7').value;clearTimeout(inputTimer7);plan7(z);refresh7();if(!z.src)focus7();return}
 if(a==='v7sample'||a==='v7more'){z.src=[z.src,a==='v7sample'?demo8:more8].filter(Boolean).join('\n');analyze7(z);return}
 if(a==='v7edit'){const r=z.items[id];r.t=$('[data-edit7="'+id+'"]').value;z.src=z.items.map(it=>it.editing??it.t).join('\n');analyze7(z);return}
 if(a==='v7drop'){z.items.splice(+id,1);sync7(z);return}
 if(a==='v7new'){const r=z.items[id],x=suggest(r.t);check(x.time&&x.title,'请补充时间和内容');delete r.old;r.target=crypto.randomUUID();r.v={时间:x.time,分类:x.cat||'其他',简述:x.title,处理经过:x.handled,邮件正文:r.t};r.selected=true;r.why='已选择单独新增';refresh7();return}
 if(a==='v7clear'){if(recapConfirm('清空未写入的草稿？')){z.src='';analyze7(z)}return}
 if(a==='v7write'){if(writing13)return;writing13=true;
 const btn=main.querySelector('[data-a=v7write]');
 btn.disabled=true;
 try{await write7(z)}catch(err){btn.disabled=false;db=read();refresh7();throw err}finally{writing13=false}return
 }
 if(a==='v7jump')return jump(z.dest);
 if(a==='v7gallery')return gallery7();
 if(a==='v7image'){const f=await (await fetch('./sample.png')).blob();return image7(f,true)}

 if(a==='v7use'){if(!$('#guard8').hidden)check($('#verify8').checked,'请先核实现场描述');const t=$('#ocr7').value.trim();check(t&&!private5(t),'请检查文字并删除敏感内容');z.src=[z.src.replace(/^\s*(?:\[图片\]|【图片】)\s*$/m,''),t].filter(Boolean).join('\n');abandon();focus7();return process9(z)}
 if(a==='v7attach')return attach7();
 if(a==='v7flag'){await tx((x,d,u)=>{const p=pics7(d).find(p=>p.id===id);check(p&&can(x,d,u,p.area)&&!finalized(d),'当前不能更改照片');const before=p.mail;p.mail=!p.mail;log(d,u,'调整照片附件 · '+p.title,before,p.mail,p.area)});gallery7();return}
}

let photo7;
async function image7(f,auto=false){
 check(f&&['image/jpeg','image/png','image/webp'].includes(f.type)&&f.size<12000000,'请使用 12 MB 内 PNG、JPG 或 WebP');
 if(!await flush())return;
 const key=key7(),m=await createImageBitmap(f),c=document.createElement('canvas'),ratio=Math.min(1,1800/Math.max(m.width,m.height));
 c.width=Math.round(m.width*ratio);c.height=Math.round(m.height*ratio);const g=c.getContext('2d');g.fillStyle='white';g.fillRect(0,0,c.width,c.height);g.drawImage(m,0,0,c.width,c.height);m.close();
 if(key!==key7()||view!=='home'||dlg.open)return;
 const items=rows(day()).filter(r=>r.origin===db.date&&['event','ops','general','va','down'].includes(r.k)&&writable(db,day(),me,r));
 photo7={c,key,scene:auto==='scene'};
 modal('照片与截图','<div class="photo7"><img alt="待处理图片" src="'+c.toDataURL('image/jpeg',.85)+'"><div>'+small('仅限虚构图片。截图请手动摘录；现场照片可单独关联记录。')+
 '<h3>照片说明</h3>'+small('手动补充景点、时间和可见事实。')+'<div class="guard8" hidden id="guard8"><b>读图草稿 · 请对照原图</b><p>核对时间与景点，删除未经证实的判断。</p><label><input type="checkbox" id="verify8"> 我已核对文字、数字及现场描述</label></div><textarea id="ocr7" placeholder="手动输入文字…" rows="4"></textarea><div class="tools7">'+b('v7use','送去整理','wx')+'</div></div></div>'+
 '<details class="attach7"><summary>作为现场照片保存</summary><label>关联到<select id="target7">'+items.map(r=>'<option value="'+esc(r.id)+'">'+esc(r.s+' · '+(r.v.简述||titles[r.k])).slice(0,85)+'</option>').join('')+'</select></label><input id="title7" maxlength="42" placeholder="照片说明，如入口维修后"><label><input type="checkbox" id="mail7"> 提醒收班 MOD 手动添加至 Outlook</label>'+b('v7attach','关联并保存','primary')+'</details>',b('done','取消'));

}

async function attach7(){
 const p=photo7,id=$('#target7').value,title=$('#title7').value.trim(),mail=$('#mail7').checked;
 check(title&&!private5(title),'请填写不含敏感资料的照片说明');
 const url=p.c.toDataURL('image/jpeg',.8);
 await tx((x,d,u)=>{
 const r=d.rows[id];check(p.key===key7()&&r&&writable(x,d,u,r),'请重新选择记录');
 const item={id:crypto.randomUUID(),target:id,title,s:r.s,area:r.area,by:u,time:now(),mail};
 d.pics7||=[];d.pics7.push({...item,url});log(d,u,'关联照片 · '+title,null,item,r.area)
 });const draft=draft7();draft.src=draft.src.replace(/^\s*(?:\[图片\]|【图片】)\s*$/m,'').trim();draft.items=draft.items.filter(r=>!/^\[图片\]/.test(r.t));keep7(draft);photo7=null;abandon();say('照片已关联 · '+title)
}
function photosClose7(d){
 const n=pics7(d).filter(p=>p.mail).length;
 return (pics7(d).length?'<div class="card4">'+b('v7gallery','查看照片 · '+n+' 张需手动添加至 Outlook','link')+'</div>':'')
}
function gallery7(){
 const d=day();
 modal('今日照片 · '+pics7(d).length,small('照片保存在当前浏览器。复制邮件不会附带图片，请下载已选照片后手动添加。')+
 (pics7(d).map(p=>'<div class="pic7"><img alt="关联照片" src="'+p.url+'"><div><b>'+esc(p.s+' · '+p.title)+'</b>'+small(d.rows[p.target]?.v.简述||titles[d.rows[p.target]?.k]||'')+small(p.by+' · '+p.time)+pill(p.mail?'需附邮件':'仅本机')+' <a href="'+p.url+'" download="'+esc(p.title)+'.jpg">下载照片</a> '+(can(db,d,me,p.area)&&!finalized(d)?b('v7flag:'+p.id,p.mail?'取消邮件提醒':'加入邮件提醒','link'):'')+'</div></div>').join('')||note('尚无照片。点「＋ 图片」，选择「作为现场照片保存」。')),b('done','完成'))
}
main.addEventListener('change',e=>{if(e.target.id==='file7'){const f=e.target.files[0];e.target.value='';if(f)image7(f).catch(err=>say(err.message))}});
document.addEventListener('paste',e=>{
 if(view!=='home'||dlg.open||!$('#paste7'))return;
 const f=e.clipboardData.files[0];if(f?.type.startsWith('image/')){e.preventDefault();say('请在 Outlook 手动添加照片');return}
 if(e.target.id==='paste7'&&e.target.selectionStart===e.target.selectionEnd){
 const t=e.clipboardData.getData('text/plain');if(t){e.preventDefault();const z=draft7();append15(z,t)}return
 }
 if(e.target.closest('input,textarea,select,[contenteditable]'))return;
 const t=e.clipboardData.getData('text/plain');if(t){e.preventDefault();const z=draft7();append15(z,t)}
});
dlg.addEventListener('close',()=>{if(!dlg.open)photo7=null});
