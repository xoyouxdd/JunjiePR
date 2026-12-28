'use strict';
const seats=d=>dutySlots(d).filter(k=>d.duty[k]);
const signed=(d,k)=>!!d.duty[k]&&d.signed[k]?.who===d.duty[k];
const pendingShifts=(d,a)=>seats(d).filter(k=>k.startsWith(a)&&k[2]!=='C'&&!signed(d,k));
const allSigned=d=>seats(d).every(k=>signed(d,k));
const ongoing=d=>rows(d).filter(r=>r.v.提醒截止>=d.date);
const choices=d=>[...open(d),...ongoing(d)];
const localKey=d=>storage+'-'+db.run+'-'+d.date+'-'+me;
function notices(d){return ongoing(d).map(r=>'<div class="notice4">持续提醒 · 至 '+esc(r.v.提醒截止)+'　'+esc(r.s+' '+subject(r))+'</div>').join('')}
function batches(d,u){
 return [['va','WTP'],['va','热力追踪'],...['signal','down'].flatMap(k=>rides.map(s=>[k,s]))].filter(([k,s])=>can(db,d,u,areaFor(s))&&!list(d,k,s).length)
}
function checklist(d){
 const empty=batches(d,me),missing=seats(d).filter(s=>!signed(d,s));
 const warnings=rows(d).filter(r=>r.origin===d.date&&['event','ops'].includes(r.k)&&!r.linked&&/\b10[014]\b|停运/.test(details(r)));
 const fields=[['MAZE','清场',d.rows['ops-MAZE']?.v.清场],['FZ','FZ 实际清场',list(d,'general').find(r=>r.area==='FZ'&&r.origin===d.date&&r.v['FZ 实际清场'])?.v['FZ 实际清场']]];
 return progress6(d)+times6(d)+
 (empty.length?'<details class="card4"><summary>专项核对 · '+empty.length+' 项未填</summary>'+small('只勾选已核对无记录的项目。未选项保留空白，病假人数需单独填写。')+
 ['va','signal','down'].map(k=>{const ss=empty.filter(t=>t[0]===k);return ss.length?'<div class="checks"><b>'+titles[k]+'</b>'+ss.map(([k,s])=>'<label><input type="checkbox" data-empty="'+k+'|'+s+'">'+s+'</label>').join('')+'</div>':''}).join('')+b('empty','确认所选无记录','outline')+'</details>':'')+
 warnings.map(r=>note(r.s+' 正文提及停运或事件代码，请按实际口径核对 Downtime。'+(r.k==='event'?'可从原事件关联。':''),true)).join('')
}
function chooseMail(d){
 return '<div class="card4 pickmail"><h2>下一班先看 · 选入邮件</h2>'+small('仅汇总 MOD 可选。未选事项继续在工作台显示，不影响原事件正文。')+
 (choices(d).map(r=>'<label><input type="checkbox" data-mailid="'+r.id+'" '+(d.picks.includes(r.id)?'checked ':'')+(canSign(db,d,me)?'':'disabled')+'>'+esc(r.s+' · '+subject(r))+'</label>').join('')||small('暂无事项'))+
 small('勾选即自动保存')+'</div>'
}
function picked(){return [...main.querySelectorAll('[data-mailid]:checked')].map(e=>e.dataset.mailid)}
function unsavedPick(){return view==='close'&&!!$('.pickmail')&&JSON.stringify(picked())!==JSON.stringify(choices(day()).filter(r=>day().picks.includes(r.id)).map(r=>r.id))}
function recent(d){
 const cursor=Number(localStorage.getItem(localKey(d))||0);
 modal('最新变化',small(cursor?'自上次标记已阅后':'首次查看 · 当日变更')+(d.log.filter(l=>l.rev>cursor).map(l=>'<div class="delta">'+small(l.time.slice(11,16)+' · '+l.who)+'<b>'+esc(l.title)+'</b>'+small(l.after?.k?details(l.after):'')+'</div>').join('')||note('没有新变化')),b('seen:'+d.rev,'标记已阅','primary'))
}
async function action4(a,id){
 const draft=[];const d=day(),seen=view==='close'?preview:d;
 if(a==='recent')return recent(d);
 if(a==='seen'){localStorage.setItem(localKey(d),id);abandon();return}
 if(a==='linkdt'){
 const r=d.rows[id];if(r.linked)return editor(d.rows[r.linked]);
 check(!list(d,'down',r.s).some(v=>v.state==='无异常'),'请先在 Downtime 更正已核对无记录的状态');
 const temp={...skeleton('down',r.s,r.area,crypto.randomUUID()),linkId:id,linkVer:r.ver,v:{时间:r.v.时间,发生日期:d.date,原因:r.v.简述}};
 editor(temp,true);get('景点').disabled=true;get('时间').disabled=true;status('引用原事件时间，原因请核实后再保存');return
 }
 if(a==='empty')check(main.querySelector('[data-empty]:checked'),'请勾选已核对的项目');
 if(a==='seat'&&!recapConfirm('确认 '+id+' 本班内容已核对？不会自动填写审计结果。'))return;
 await tx((x,d,u)=>{
 check(d.rev===seen.rev&&d.date===seen.date,'已有新版本，请刷新核对');
 if(a==='seat'){
 check(d.duty[id]===u&&id[2]!=='C'&&!signed(d,id)&&x.qualified.includes(u),'仅当班本人确认');
 d.signed[id]={who:u,time:now()};log(d,u,id+' 本班确认',null,d.signed[id])
 }else if(a==='empty'){
 for(const e of main.querySelectorAll('[data-empty]:checked')){
 const [k,s]=e.dataset.empty.split('|'),area=areaFor(s);
 check(can(x,d,u,area)&&!list(d,k,s).length,'内容或权限已变化');
 const r={...skeleton(k,s),by:u,who:u,time:now(),created:now(),ver:1,state:'无异常'};
 d.rows[r.id]=r;log(d,u,s+' · '+titles[k]+' 核对无记录',null,r,area)
 }
 }else if(a==='fixclose'){
 check(can(x,d,u,'FZ'),'仅 FZ 可更新');
 const old=d.rev;
 for(const [s,k,f] of [['MAZE','ops','清场'],['FZ','general','FZ 实际清场']]){
 const t=main.querySelector('[name="'+s+'close"]')?.value;if(!t)continue;
 const key=k==='ops'?'ops-MAZE':'general-FZ-'+u,prev=d.rows[key];
 const r=clone(prev||skeleton(k,k==='ops'?s:'General','FZ',key));
 check(writable(x,d,u,r),'无权更新');r.v[f]=t;r.ver++;r.by||=u;r.who=u;r.time=now();r.created||=r.time;r.state='已填写';d.rows[key]=r;log(d,u,f,prev,r,'FZ')
 }
 check(old!==d.rev,'请先填入实际时间')
 }else if(a==='pick'){
 check(canSign(x,d,u)&&!finalized(d),'仅指定汇总 MOD 在定稿前选择');
 const next=picked();log(d,u,'调整邮件交接项',d.picks,next);d.picks=next
 }
 });
 const y=scrollY,oldTop=$('.checks5')?.scrollTop;go(view);if($('.checks5'))$('.checks5').scrollTop=oldTop||0;if(view==='close')for(const [key,name,value] of draft){const el=key?main.querySelector('[data-empty="'+key+'"]'):main.querySelector('[name="'+name+'"]');if(el){if(key)el.checked=true;else el.value=value}}scrollTo(0,y);say(a==='pick'?'邮件预览已更新':'已保存')
}
document.addEventListener('click',e=>{const el=e.target.closest('[data-jump]');if(el)expandSection(el.dataset.jump)});

function formatRecap(d,h,table,line){
 const join=(...xs)=>xs.filter(Boolean).join('，'),v=(x)=>x||'未填写',state=r=>r?.state==='无异常'?'N/A':r?.state||'未填写';
 const today=(k,s)=>list(d,k,s).filter(r=>r.origin===d.date);
 h(d.date);
 for(const a of areas)line(a+' MOD: '+(headNames(d.duty,a)||'空班'));
 const selection=choices(d).filter(r=>d.picks.includes(r.id));
 if(selection.length){h('下一班先看');for(const r of selection)line('• '+join(r.s+' '+subject(r),r.v.提醒截止?'提醒至 '+r.v.提醒截止:owner(r,d),r.v.下一步,r.v.预计确认?.replace('T',' ')))}
 h('经理审计问题及反馈');
 table(['班次','安全','礼仪','D-look','现场问题','处理反馈'],dutySlots(d).flatMap(s=>{
 const rr=today('audit',s).filter(r=>r.by===d.duty[s]);return rr.length?rr.map(r=>[s,...['安全','礼仪','D-look','现场问题','处理反馈'].map(k=>r.v[k]||stateBlank(r))]):[[s,...Array(5).fill(d.duty[s]?'未填写':'空班')]]}));
 function stateBlank(r){return r.state==='已填写'?'未填写':state(r)}
 for(const [g,ss] of entries(groups)){
 h(g);for(const s of ss){
 const general=s==='General',rr=today(general?'general':'ops',s);
 if(!rr.length&&!(general&&today('event',s).length))line(s+' · 未填写');
 for(const r of rr){
 const z=r.v;
 if(general){line(join(z['FZ 实际清场']&&'FZ '+z['FZ 实际清场']+' 清场完毕',z.跨景点信息,z.临时安排,z.次日交接)||state(r));continue}
 line('• '+s+' '+(join(z.Ready&&z.Ready+' Ready',...['设备交接','投入','退出'].map(k=>z[k]&&k+z[k]),z.启动备注,z.早检&&'早检 '+z.早检,z.日常运营,z.异常,z.计划关队&&'计划关队 '+z.计划关队,z.清场&&'实际清客 '+z.清场,z.再次清客&&'再次清客 '+z.再次清客)||state(r)));
 if(r.state==='待确认')line('（待确认）')
 }
 for(const r of events10(today('event',s)))line('• '+(r.v.邮件正文||join(r.v.时间,r.v.简述,r.v.处理经过,r.v.待确认结果))+(r.v.关闭结果?' · '+r.v.关闭结果:''))
 }}
 for(const s of ['WTP','热力追踪']){
 h(s==='WTP'?'小熊VA记录':'热力VA记录');
 const rr=today('va',s);
 if(!rr.length||rr[0].state==='无异常')line(state(rr[0]));
 else table(['时间','编号','原因','备注'],rr.map(({v:z})=>[v(z.时间),v(z.编号),v(z.原因),v(join(z.备注,z['VA 状态']))]))
 }
 h('病假信息');table(['景点','今日','明日'],sickSites.map(s=>[s==='热力追踪'?'ZPD':s,...forms.sick.map(k=>v(d.rows['sick-'+s]?.v[k]))]));
 for(const k of ['signal','down']){
 h(k==='signal'?'游乐设备相关信号90汇总分享':'Downtime');
 const rr=today(k).filter(r=>r.state!=='无异常'),left=rides.filter(s=>!today(k,s).length);
 if(!rr.length&&!left.length)line('N/A');
 if(k==='signal'&&rr.length)table(['信息来源及时间','游客大致体验景点时间','景点响应时间及结果','备注'],rr.map(({v:z,s})=>[v(join(z.信息来源,z.来源时间)),v(z.大致体验时间),join(s,z.响应时间,z.响应结果),v(z.备注)]));
 if(k==='down')for(const r of rr){
 const z=r.v;
 table(['事件代码',v(z.原事件代码),'景点',r.s],[
 ['日期',v(z.发生日期),'原因',v(z.原因)],['发生时间',v(z.时间),'恢复时间',z.恢复时间||'待核'],
 ['提前下客人数 / 用时',v(z.提前下客人数)+' / '+v(z.下客用时),'疏散人数 / 用时',v(z.疏散人数)+' / '+v(z.疏散用时)],
 ['总用时',v(z.总用时),'强烈客诉',v(z.强烈客诉)],['警情通报',v(z.警情通报),'返回券',v(z.返回券)],['WO 工单',v(z['WO 工单'])]])
 }
 if(left.length)line('未核对：'+left.join('、'))
 }
 h(later(d.date));for(const a of areas)line(a+' MOD: '+(headNames(nextDuty(d),a)||'待排'));
}
