'use strict';
const demo8='15:20 矿车入口指示牌已经固定好了，麻烦明早 FZO 再看一下\n小熊今天没有病假，明天一个\n21:12 迷宫清客完毕\n16:10 罐子入口临时调整，已安排现场引导';
const more8='16:50 上午那个牌子已复查，位置正常\n17:20 矿车出口指示牌松动，已通知维修\n18:10 罐子入口已恢复，现场引导已撤除';
let ready8=false
function health8(){}
function header8(z,d){
 return '<div id="intake7" class="intake7"><div class="head7"><div class="icon7">✦</div><div><strong>微信整理</strong> <span class="tag7" id="model8">'+'MiniLM · 浏览器 CPU'+'</span></div><div class="tools7">'+b('v7sample','群聊示例','link')+b('v7more','追加进展','link')+b('v7image','数据截图','link')+b('v8scene','现场示意图','link')+b('v7gallery','照片 '+pics7(d).length,'link')+'</div></div>'
}
function report8(z){
 if(z.busy8)return '<div class="assist8" role="status"><b>正在本机整理…</b> '+esc(z.busy8)+' · 可继续查看汇报</div>';
 if(z.rule8&&z.src)return small('快速规则对照 · 未使用大模型');
 if(!z.report8)return '';
 const a=z.report8;
 return '<details class="assist8"><summary>Qwen3-VL · '+esc(a.n)+' 条输入 · '+esc(a.seconds)+' 秒　查看模型建议</summary>'+small('本机实际返回 · 正式写入前还会核对原文数字、景点、权限和已有记录。')+a.output.map((v,i)=>'<div><b>'+esc(v.site)+' · '+esc(v.kind)+'</b> '+esc(v.text)+(v.ref&&a.ctx[v.ref-1]?small('建议关联 '+a.ctx[v.ref-1][2]):'')+'</div>').join('')+'</details>'
}
async function action8(a){
 if(a==='v8start'){let z=draft7();z.src=$('#paste7').value;if(!z.src.trim())return focus7();return process9(z)}
 if(a==='v8scene'){
 const c=document.createElement('canvas');c.width=850;c.height=540;const g=c.getContext('2d');
 function box(x,y,w,h,color){g.fillStyle=color;g.fillRect(x,y,w,h)}
 box(0,0,850,540,'#d2edf8');box(0,185,850,170,'#7caa78');box(0,335,850,220,'#c6c4b7');
 for(let x=0;x<850;x+=110){box(x,155,18,175,'#5f5950');g.fillStyle='#398162';g.beginPath();g.arc(x+10,148,90,0,Math.PI*2);g.fill()}
 g.save();g.translate(490,412);g.rotate(-.33);box(-13,-285,26,290,'#474f57');box(-159,-320,318,138,'white');box(-151,-312,302,122,'#1464b0');g.fillStyle='white';g.beginPath();g.moveTo(-118,-268);for(const [x,y] of [[45,-268],[45,-297],[120,-251],[45,-205],[45,-234],[-118,-234]])g.lineTo(x,y);g.fill();g.restore();
 for(const x of [210,650]){box(x-55,465,110,16,'#393939');g.fillStyle='#fc6923';g.beginPath();g.moveTo(x-40,465);g.lineTo(x-7,350);g.lineTo(x+7,350);g.lineTo(x+40,465);g.fill();box(x-19,391,38,16,'white')}
 return image7(await new Promise(r=>c.toBlob(r)),'scene')
 }
}

const numeric8=t=>t.replace(/没有病假|无病假/g,'病假0').replace(/[零一二两三四五六七八九](?=个|人|组|台)/g,c=>String('零一二三四五六七八九'.indexOf(c==='两'?'二':c))).replace(/：/g,':').match(/\d+(?::\d{2})?/g)||[];
function source8(t){return siteOf(t.replace(/七矿/g,'矿车').replace(/ZPD/ig,'热力追踪'))}
function risk8(r,msg){r.why=[r.why,msg].filter(Boolean).join(' · ');r.selected=false;return r}

function resolve8(t,m,d,refs){
 const stamp=canon7(t),site=source8(t),ref=refs[m.ref-101],raw=find7(t,d);
 const conflict=ref&&[['入口','出口'],['东侧','西侧'],['南侧','北侧'],['上客','下客']].some(([a,b])=>(t.includes(a)&&ref.v.简述.includes(b))||(t.includes(b)&&ref.v.简述.includes(a)));
 const match=ref&&!conflict&&(!site||ref.s===site)&&(!site||ref.s===m.site)&&ref.k==='event';
 const caption=String(m.text||'').replace(/：/g,':').trim();
 const prediction='模型建议 · '+String(m.site)+' / '+String(m.kind);
 const changed=numeric8(t).sort().join('|')!==numeric8(caption).sort().join('|');
 const neg=/未恢复|未修复|未完成|未清场|尚未|没有恢复|未开放/;
 const danger=changed||neg.test(t)!==neg.test(caption)||!caption||private5(caption)||caption.length>800;
 let r=raw;
 const cleanSite=sites.includes(m.site)?m.site:null;
 const s=site||cleanSite;
 let text=caption;
 if(s&&!source8(text))text=s+' '+text;
 if(!danger&&s&&(!site||!cleanSite||cleanSite===site)&&(!source8(text)||source8(text)===s)&&!raw.skip){
 const suggested=find7(text,d);
 if(suggested.target&&(!raw.target||suggested.k===raw.k)&&(!raw.old||raw.old.id===suggested.old?.id)&&(!raw.target||suggested.s===raw.s)){
 if(raw.k==='event'&&suggested.k==='event'||!raw.target)r=suggested
 }
 }
 if(raw.target&&raw.k!=='event')r=raw;if(!site&&!match&&!raw.target)r=raw;
 if(raw.carry)r=raw;
 if(!raw.target&&/病假/.test(t)&&site&&!/预计|疑似|大概/.test(t)){
 const normalized=t.replace(/没有病假|无病假/g,'病假0人').replace(/[零一二两三四五六七八九](?=个|人)/g,c=>'零一二三四五六七八九'.indexOf(c==='两'?'二':c)+'');
 const fixed=find7(normalized,d);if(fixed.target&&fixed.k==='sick')r=fixed
 }
 if(!site&&match&&!numeric8(caption).some(n=>!numeric8(t).includes(n))&&m.site===ref.s&&/上午|刚才|之前|那个|上述|已修|已恢复/.test(t)&&timeRx.test(t)&&ref.origin===d.date&&writable(db,d,me,ref)&&can(db,d,me,ref.area)&&!/(病假|信号|停运|VA|Ready|101|清场|清客|审计)/i.test(t)){
 r={k:'event',old:ref,s:ref.s,area:ref.area,target:ref.id,v:{处理经过:[ref.v.处理经过,t].filter(Boolean).join('；'),邮件正文:[ref.v.邮件正文||[ref.v.时间,ref.v.简述,ref.v.处理经过].filter(Boolean).join('，'),t].join('；')}};
 risk8(r,'模型按上下文关联，请确认「'+ref.v.简述+'」')
 }
 if(!site&&r.target&&!raw.target)risk8(r,'原文未明确景点，需确认归属');
 if(raw.why&&!r.why&&!raw.skip&&raw.target)risk8(r,raw.why);
 if(r.target&&r.k==='event'&&!r.old&&cats.includes(m.kind)&&r.v.分类==='其他')r.v.分类=m.kind;
 if(r.target&&r.k==='event'&&!r.carry&&!r.old?.num&&/明早|明天|次日|下一班/.test(t)&&!/不需要|不用|无需/.test(t)){
 r.follow=t.split(/[,，。]/).find(i=>/明早|明天|次日|下一班/.test(i))||t;r.slot=suggest(t).owner
 }
 r.t=t;r.stamp=stamp;r.ai8=prediction+(r.old?' · 匹配 '+(r.old.v.简述||r.s):'');
 if(r.skip)return r;
 if(r.k==='sick'&&m.kind!=='病假')r.ai8+=' · 按人数原文归入病假';
 if(r.k==='general'&&m.site!=='General')r.ai8+=' · 按 FZ 清场原文归入 General';
 if(r.k==='event'&&r.target&&r.old&&/入口/.test(t)&&/出口/.test(r.old.v.简述)||r.k==='event'&&r.target&&r.old&&/出口/.test(t)&&/入口/.test(r.old.v.简述)){r.target=null;risk8(r,'入口与出口不能合并，请单独新增')}
 if(danger&&r.target&&raw.target&&r.s===raw.s&&r.k===raw.k&&(!cleanSite||raw.s===cleanSite)&&!numeric8(caption).some(n=>!numeric8(t).includes(n))&&!neg.test(t)){r.ai8+=' · 数字从原文保留'}else if(danger)risk8(r,'模型文字或数字与原文不一致，已保留原文建议');
 if(site&&cleanSite&&cleanSite!==site)risk8(r,'模型与景点别名不符，按原文核对');
 if(m.kind==='忽略'&&!raw.skip)risk8(r,'模型建议忽略，需人工核实');
 if(r.target&&r.k==='event'&&m.ref&&!r.carry&&(!match||r.old?.id!==ref?.id))risk8(r,'模型关联与记录不符，核对新增或更新');
 if(raw.target&&r.k==='event'&&r.v.邮件正文!==raw.v.邮件正文)risk8(r,'核对模型改写与原文');
 if(r.target&&r.k==='event'&&!r.old&&r.s!=='General'&&m.kind==='运营'&&/病假|清客|清场|信号90|Ready/i.test(t))risk8(r,'请核对专项栏目');
 return r
}
