const fixtures9=[["08:25 矿车 Ready，投入 3","08:36 HPS Ready，投入 8","小熊今天病假0人，明日1人","罐子今天没有病假，明天两个","09:30 矿车出口摆了两块临时提示牌","10:15 刚才那两块已经撤了"],["10:25 WTP VA 03，原因设备检查，10:36已恢复","11:25 迷宫入口地面有积水，已通知保洁","11:40 之前那个已经处理好了","12:10 SDMT 101，12:25 恢复，WO TEST-03","12:38 小熊信号90，来源对讲，12:40 响应，结果现场已反馈","13:00 ZHP 入口临时调整"],["15:20 矿车入口指示牌还没修好，明早再看","15:45 矿车出口指示牌松动，已报修","16:10 HPS 入口调整，已安排现场引导","16:10 HPS 入口调整，已安排现场引导","17:00 矿车入口指示牌已修复，明早 FZO 再复查","18:10 罐子入口已恢复，现场引导已撤除"],["19:00 MOD-0001 已通知下一班复查","19:10 FZC 审计 安全:通道已查看，礼仪:已观察","迷宫预计21:10清客，实际时间稍后报","21:30 FZ 还没清完，先别写清场完毕","MAZE 21:32 清客完毕，FZ 21:45 清场完毕","收到，谢谢"]];
let mode9='web',worker9
function header9(z,d){return '<div id="intake7" class="intake7"><div class="spread"><strong>微信整理</strong>'+b('v8start','整理消息','link')+'</div>'}
function action9(a,id){
 const z=draft7();if(z.busy8)return say('请等本批整理结束，或清空草稿')
 if(a==='v9oral'){z.src=[z.src,'大家辛苦啦，15:45 矿车出口指示牌松动，已经通知维修啦，麻烦明早 FZO 复查一下，谢谢大家！','16:30 罐子入口临时调整，已经安排引导啦，谢谢！','17:05 罐子入口已恢复，现场引导已撤除，谢谢！','21:30 FZ 还没清完，先别写清场完毕'].filter(Boolean).join('\n');return process9(z)}
 if(a==='v9day'){const existing=new Set(lines7(z.src).map(canon7));z.src=[z.src,...fixtures9[id].filter(t=>!existing.has(canon7(t)))].filter(Boolean).join('\n');return process9(z)}
 const next='web';if(next===mode9)return;mode9=next;sessionStorage.setItem('engine-v9',next);refresh7();health8();if(z.src.trim())return process9(z)
}
function summary9(z){
 const a=z.report8
 return report8(z).replace('Qwen3-VL','浏览器 MiniLM').replace('本机实际返回',a?.web?'浏览器语义匹配 · 分数为相似度':'本机实际返回')+(a?'<p class="tip9">合并进展 '+a.joined+' 条　·　跳过 '+z.items.filter(r=>r.skip).length+' 条　·　待核对 '+z.items.filter(r=>!r.skip&&!r.selected).length+' 项</p>':'')
}
function checkVisual9(e,guard,verify,send,p){
 guard.hidden=false;verify.onchange=()=>send.disabled=!verify.checked
 e.oninput=()=>{verify.checked=false;send.disabled=true}
 if(/断裂|损坏|危险|倾倒|故障|事故|受伤/.test(e.value))guard.prepend('含推测性结论，请删除未经证实的判断。')
}
function classify9(lines,id){return new Promise((resolve,reject)=>{
 const w=worker9??=new Worker('/worker9.js',{type:'module'})
 const timer=setTimeout(()=>fail('模型加载超时'),90000)
 function fail(msg){clearTimeout(timer);w.terminate();worker9=null;reject(Error(msg))}
 w.onerror=e=>fail(e.message);w.onmessage=({data})=>{if(data.id===id){clearTimeout(timer);if(data.error)fail(data.error);else resolve(data.out)}}
 w.postMessage({id,lines})
})}
const block9=t=>/预计|还没|没清|别写|尚未|未完|未清|待确认|未结束|计划|不要|取消|未修复|暂未|没有|不算|还在|稍后|未能|尚在|未实际|估计|未到|没完|[?？]/.test(t)
const place9=t=>t.match(/入口|出口|东侧|西侧|南侧|北侧|上客|下客/)?.[0]
const thing9=t=>t.match(/指示牌|提示牌|标识|护栏|积水|路牌|围挡|广播|闸机|引导/)?.[0]
function parse9(t,m,d,refs,out){
 const stamp=canon7(t),s=source8(t),where=place9(t),obj=thing9(t)
 const issue=why=>({t,stamp,why,selected:false,k:'event',s,v:{}})
 if(/^(收到|好的|谢谢|辛苦了|OK)[！!。]*$/i.test(t))return {...issue('寒暄'),skip:true}
 if(/清场|清客/.test(t)&&(block9(t)||!/完毕|完成|已清|结束|清空/.test(t)))return issue('尚无实际完成依据，不写入清场时间')
 if(/之前那个|刚才那个|上一条|那个事/.test(t)&&!s&&!obj)return issue('没有明确对象，请补充景点或事项编号')
 let norm=t.replace(/七矿/g,'矿车').replace(/没有病假|无病假/g,'病假0人').replace(/[零一二两三四五六七八九](?=个|人)/g,c=>'零一二三四五六七八九'.indexOf(c==='两'?'二':c))
 const prior=out.filter(r=>r.k==='event'&&r.target&&!r.carry)
 const progress=/撤|还没|修好|修复|复查|恢复|已处理|已经固定|未修|已完成|已跟进/.test(t)&&!/病假|清场|清客|Ready|信号|审计|VA|停运|Downtime|MOD-|10[014]\b/i.test(t)
 const compatible=x=>(!where||x.includes(where))&&(!obj||x.includes(obj))
 if(progress&&!s&&/牌子|刚才那/.test(t)&&!prior.length){
 const options=refs.filter(r=>r.origin===d.date&&/牌/.test(r.v.简述)&&compatible(r.v.简述))
 if(options.length===1&&/牌子/.test(t)){
 const old=options[0],v=old.v
 return {t,stamp,s:old.s,k:'event',old,target:old.id,area:old.area,v:{处理经过:[v.处理经过,t].filter(Boolean).join('；'),邮件正文:[v.邮件正文||[v.时间,v.简述,v.处理经过].filter(Boolean).join('，'),t].join('；')},selected:false,why:'仅有一项相关标牌记录，核实后追加'}
 }
 return issue('请指明是哪块牌子')
 }
 if(progress){
 const matches=prior.filter(r=>(s?r.s===s&&!!(where||obj):/刚才|那/.test(t)&&(/两块/.test(t)&&/两块/.test(r.t)||obj))&&compatible(r.t))
 if(matches.length===1){
 if(where&&!obj&&!/引导|动线|调整|恢复/.test(t))return issue('请补充进展所指对象')
 const r=matches[0];r.stamps9=[...(r.stamps9||[r.stamp]),stamp];r.t+='\n'+t
 r.v.处理经过=[r.v.处理经过,t].filter(Boolean).join('；');r.v.邮件正文=[r.v.邮件正文,t].filter(Boolean).join('；')
 if(/明早|明日|次日|下一班|明天/.test(t)){r.follow=t;const slot=t.match(/\b(?:FZ|ZT)(?:O|M[14]?|C)\b/i)?.[0];if(slot)r.slot='次日 '+slot.toUpperCase()}
 risk8(r,'同批进展已合并，请核对原文');return null
 }
 if(matches.length>1)return issue('多项进展相似，请补充编号')
 const hits=refs.filter(r=>r.s===s&&obj&&compatible(r.v.简述)&&r.origin===d.date)
 if(hits.length===1&&where){
 const old=hits[0],v=old.v
 return {t,stamp,s,k:'event',old,target:old.id,area:old.area,v:{处理经过:[v.处理经过,t].filter(Boolean).join('；'),邮件正文:[v.邮件正文||[v.时间,v.简述,v.处理经过].filter(Boolean).join('，'),t].join('；')},follow:/明早|明日|次日|下一班|明天/.test(t)?t:'',selected:false,why:'同位置、同对象，建议追加原记录'}
 }
 }
 let r=find7(norm,d)
 if(!s&&!r.target&&m.site&&sites.includes(m.site)&&!alias.some(([re])=>re.test(t))&&!/清场|清客|病假|审计|信号|MOD-|Ready|VA|之前|刚才|那个|牌子/i.test(t)&&m.site!=='General'){
 const guess=find7(m.site+' '+norm,d);if(guess.target&&guess.k==='event'&&!guess.old)r=risk8(guess,'景点来自模型推断，请核实')
 }
 r.t=t;r.stamp=stamp
 if(r.target&&r.k==='event'&&!r.carry){
 if(r.old&&(!compatible(r.old.v.简述)||(!obj&&!where)))return issue('原记录对象不确定，补充具体位置或编号')
 if(!r.old){
 const kind=m.kind==='安全'?'安全/AOR':m.kind
 if(cats.includes(kind)&&(!m.score||m.score>.38)&&r.v.分类==='其他'){r.v.分类=kind;risk8(r,'建议分类，请核对')}
 if(/积水|湿滑|绊倒/.test(t))r.v.分类='安全/AOR'
 if(/报修|松动|故障/.test(t))r.v.分类='维修'
 if(/调整|临时提示牌/.test(t)&&r.v.分类==='其他')r.v.分类='现场变化'
 if(r.why==='暂归其他，请核对'&&r.v.分类!=='其他')r.why='请核对推断分类'
 r.v.邮件正文=t
 }
 }
 if(r.target&&r.k==='va'&&/恢复/.test(t))risk8(r,'请核对恢复时间和状态')
 if(r.target&&norm!==t)risk8(r,'已转换口语数字，请核实')
 return r
}

async function process9(z){
 clearTimeout(inputTimer7);if(z!==draft7())return;
 const id=crypto.randomUUID(),src=z.src,d=day(),key=key7(),lines=lines7(src);
 Object.assign(z,{ticket8:id,items:[],report8:'',rule8:false,done:'',error:'',busy8:false});keep7(z);
 const show=()=>{if(key===key7()&&$('#results7')){const foot=$('.foot7');if(foot&&z.src&&!foot.querySelector('[data-a=v7clear]'))foot.insertAdjacentHTML('beforeend',b('v7clear','清空草稿','link'));const btn=main.querySelector('[data-a=v8start]');if(btn)btn.disabled=!!z.busy8;$('#results7').innerHTML=result7(z);if($('#paste7').value!==z.src)$('#paste7').value=z.src;$('.done7')?.remove()}};
 if(!lines.length){show();focus7();return}
 if(private5(src)||lines.length>24||src.length>3600||lines.some(t=>t.length>550)){z.error='请使用虚构内容，移除号码、邮箱和链接。每批最多 24 行，单行 550 字，总计 3600 字。';show();return}
 const references=rows(d).filter(r=>r.k==='event'&&!r.source&&r.v.进度!=='已完成'&&writable(db,d,me,r)&&can(db,d,me,r.area));
 const seen=new Set(d.stamps7||[]),targets=new Set(),out=[],output=[],ctx=[],active=()=>z.ticket8===id&&src===z.src;
 let seconds=0;
 try{

 const quick=true,web=true,start=performance.now(),unique=[...new Set(lines.filter(t=>!seen.has(canon7(t))).map(canon7))].map(h=>lines.find(t=>canon7(t)===h));
 z.busy8=web?'在浏览器加载 MiniLM 并分类':'正在核对已有记录';show()
 const predictions=quick?unique.map(text=>({kind:'',text,site:''})):web&&unique.length?await classify9(unique,id):[]
 let joined=0
 for(const t of lines){
 if(!active())return
 const stamp=canon7(t)
 if(seen.has(stamp)){out.push({t,skip:true,why:'已整理'});continue}
 seen.add(stamp)
 const specific=/病假|清场|清客|Ready|信号|审计|VA|停运|Downtime|10[014]\b/i.test(t)
 const refs=specific?[]:[...references,...out.filter(r=>r.target&&r.k==='event'&&!r.carry)].filter(r=>(!source8(t)||r.s===source8(t))&&(!place9(t)||!place9(r.t||r.v.简述)||place9(t)===place9(r.t||r.v.简述))&&(!thing9(t)||!thing9(r.t||r.v.简述)||thing9(t)===thing9(r.t||r.v.简述))).slice(-8)
 const context=refs.map((r,i)=>[101+i,r.s,[r.num,r.v.时间,r.v.简述||r.t].filter(Boolean).join(' ').slice(0,85)])
 z.busy8='整理 '+(output.length+1)+' / '+unique.length;show()
 const site=source8(t),input=site&&!t.includes(site)?site+' '+t:t
 const m=predictions[output.length];if(!active())return
 if(!m)throw Error('未返回建议')
 output.push({...m,ref:m.ref?ctx.length+m.ref-100:0,site:web?'相似度 '+m.score:m.site});ctx.push(...context)
 const r=parse9(t,m,d,references,out)
 const linked=refs[m.ref-101]
 if(r&&linked&&r.target&&r.old?.id===linked.id&&linked.id)r.ai8='模型与原记录匹配一致，请核对进展'
 if(r&&r.target&&!r.old&&r.k==='event'&&m.text&&m.text!==t&&m.text.length<t.length&&m.text.length>8&&t.includes(m.text)&&numeric8(t).join()===numeric8(m.text).join()&&!/没|未|不|明早|明天|下一班|预计|待|计划/.test(t)){
 r.v.邮件正文=m.text;risk8(r,'模型删减了口语，请核对原文')
 }
 if(!r){joined++;continue}
 if(r.target&&targets.has(r.target)){delete r.target;risk8(r,'字段有多次更新，请核对后分批写入')}
 if(r.target){targets.add(r.target);r.dayRev8=d.rev}
 out.push(r)
 }
 out.forEach(shorten10);z.items=out;if(output.length&&!quick)z.report8={output,ctx,n:output.length,joined,web,seconds:((performance.now()-start)/1000).toFixed(1)};
 if(d.rev!==day().rev)z.items.filter(r=>changed13(day(),r)).forEach(r=>risk8(r,'相关记录有更新，请重新核对'))
 }catch(e){if(active())z.error='网页整理未完成 · '+e.message+'。草稿仍在，可重试或选择快速规则对照。'}
 finally{if(active()){z.busy8=false;prep15(z);keep7(z);show()}}
}
