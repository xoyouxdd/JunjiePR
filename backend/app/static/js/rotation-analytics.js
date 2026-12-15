'use strict';
// Records > Analytics. Periods use local workdates, not browser UTC dates.
const rotationAnalytics=(()=>{
  const host=()=>document.querySelector('[data-analytics-root]');
  const $=q=>host()?.querySelector(q);
  const flag=(a,b)=>a===b?'selected':'';
  const option=(id,text,v)=>`<option value="${esc(id)}" ${flag(id,v)}>${esc(text)}</option>`;
  const state={open:false,section:'overview',preset:'7',compare:'previous',range:null,custom:null,
    filters:{weekdays:[],lines:[],employees:[],shifts:[],startMinute:0,endMinute:1440,resolution:60},
    more:false,data:null,query:null,serial:0,detailSerial:0,sort:'timeout',desc:true,trend:'rate',lineTrend:'intensity',
    lineMode:'supply',visible:null,busy:false,error:''};
  const week=['一','二','三','四','五','六','日'];
  const metrics={
    opportunities:['有效上岗机会','次','opportunities'],rate:['上岗超时率','%','timeouts'],workAvg:['平均连续在岗','分','work'],
    restAvg:['平均实际休息','分','rest'],intervalAvg:['平均轮岗间隔','分','interval'],gap:['累计记录空岗','分','gap'],
    manual:['人工调整','次','manual'],late:['下班延迟','人次','late'],timeout:['超时次数','次','timeouts'],
    affected:['超时人数','人','timeouts'],repeat:['重复超时人数','人','repeat'],self:['自行恢复','次','self'],
    handled:['人工处理','次','handled'],pending:['未见处理记录','次','pending'],avgResolve:['平均处理用时','分','resolved'],
    intensity:['每百岗时接替','人次','entry'],avgPosts:['平均开放岗位','岗','open'],hours:['累计开放','岗时','open'],manualFill:['人工补岗','次','manualFill'],
    entry:['接替人次','人次','entry'],fill:['加岗及补空岗','次','fill'],push:['普通顺推','次','push'],
    pushSize:['每次顺推涉及','人','push'],move:['岗间换位','人次','move'],cross:['跨线调动','人次','cross'],
    special:['特殊接替','次','special'],walk:['预计行走合计','分','walk'],intervalMax:['最长轮岗间隔','分','interval'],
    workMax:['最长连续在岗','分','work'],returnAvg:['下线至确认餐休','分','return']};
  const overview=['opportunities','rate','workAvg','restAvg','intervalAvg','gap','manual','late'];
  const timeout=['timeout','rate','affected','repeat','self','handled','avgResolve','pending'];
  const lineModes={supply:['avgPosts','hours','entry','intensity','fill','manualFill','gap'],
    pace:['intervalAvg','intervalMax','workAvg','workMax','returnAvg'],
    moves:['push','pushSize','move','cross','special','walk']};
  const actionNames={manual_forecast_complete:'人工安排',pool_move:'人工转区',post_transfer:'跨线移岗',
    post_order:'岗位顺序调整',shift_edit:'调整班次',post_hold:'定岗',post_resume:'结束定岗',
    mode101_start:'开启 101',mode101_end:'结束 101',mode101_swap:'101 换人',mode101_target:'调整应到岗',
    sort_time:'调整排序时间',post_create:'新建岗位',post_schedule:'加撤岗',line_change:'线路启停',add_person:'新增人员'};
  const purpose={push:'普通顺推',off:'推下班',push7:'推7点',sick:'推病假',out:'推出圈',opening:'加岗',vacancy:'补空岗',exchange:'互换',fill:'补岗',replace:'直接接替'};
  const shiftDate=(d,n)=>{const x=new Date(d+'T00:00:00Z');x.setUTCDate(x.getUTCDate()+n);return x.toISOString().slice(0,10);};
  const number=(n,d=1)=>n.toLocaleString('zh-CN',{maximumFractionDigits:d});
  const known=n=>Number.isFinite(n);
  const asNumber=(key,n)=>metrics[key][1]==='分'&&key!=='walk'?n/60:n;
  const value=(key,n)=>!known(n)?'—':number(asNumber(key,n),key==='rate'||key==='intensity'?2:1);
  const unit=(key,n)=>known(n)?metrics[key][1]:'';
  const minutes=n=>pad2(Math.floor(n/60)%24)+':'+pad2(n%60);
  const instant=n=>(n>=172800?'后日 ':n>=86400?'次日 ':'')+minutes(Math.floor(n/60))+':'+pad2(n%60);
  const rangeName=r=>r.start===r.end?r.start:r.start+' 至 '+r.end;
  const localToday=()=>RT.data.clock.date;
  function preset(name){
    const today=localToday(),end=shiftDate(today,-1),first=today.slice(0,8)+'01';
    if(name==='today')return {start:today,end:today};
    if(name==='thisMonth')return {start:first,end:today};
    if(name==='lastMonth'){
      const last=shiftDate(first,-1);
      return {start:last.slice(0,8)+'01',end:last};
    }
    return {start:shiftDate(today,-Number(name)),end};
  }
  function previous(r){
    const n=Math.round((Date.parse(r.end)-Date.parse(r.start))/86400000)+1;
    return {start:shiftDate(r.start,-n),end:shiftDate(r.start,-1)};
  }
  function comparison(){
    return state.compare==='none'?null:state.compare==='custom'?state.custom:previous(state.range);
  }
  const api=body=>rtApi('/api/rotation-board/analytics',{method:'POST',timeoutMs:90000,cache:'no-store',
    headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  function closeDetail(){
    ++state.detailSerial;
    const dialog=$('dialog');
    if(dialog?.open)dialog.close();
    if(dialog)dialog.innerHTML='';
  }
  async function refresh(){
    if(!host()||!me?.capabilities.can_records)return;
    closeDetail();
    const seq=++state.serial;
    state.query={...state.filters,period:state.range,comparison:comparison()};
    state.busy=true;state.error='';state.visible=null;
    render();
    try{
      const result=await api(state.query);
      if(seq!==state.serial||!host()||!me?.capabilities.can_records)return;
      state.data=result;
    }catch(e){if(seq===state.serial){state.data=null;state.error=e.message;}}
    finally{if(seq===state.serial){state.busy=false;render();}}
  }
  // Stroke icons inherit the text color. Keep labels on icon-only controls.
  const symbols={
    overview:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
    timeout:'M21 12a9 9 0 1 1-9-9 9 9 0 0 1 9 9ZM12 7v5l3.3 2',
    line:'M5 8a2.5 2.5 0 1 1 0-5 2.5 2.5 0 0 1 0 5Zm14 13a2.5 2.5 0 1 1 0-5 2.5 2.5 0 1 1 0 5ZM7.5 5.5H17a3.25 3.25 0 0 1 0 6.5H7a3.25 3.25 0 0 0 0 6.5h9.5',
    calendar:'M4 5h16a1 1 0 0 1 1 1v14H3V6a1 1 0 0 1 1-1ZM7 3v4m10-4v4M3 10h18M7 14h2m3 0h2m-7 3h2',
    compare:'M4 7h16l-4-4m4 14H4l4 4',
    filter:'M3 7h4m4 0h10M3 17h10m4 0h4M11 7a2 2 0 1 1-4 0 2 2 0 0 1 4 0Zm6 10a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z',
    refresh:'M20 9a8.5 8.5 0 1 0-.5 7M20 4v5h-5',
    check:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM8 12l3 3 5-6',
    users:'M14 20v-1a5 5 0 0 0-5-5H7a5 5 0 0 0-5 5v1M8 11a3.6 3.6 0 1 0 0-7.2A3.6 3.6 0 0 0 8 11Zm8-7a3.6 3.6 0 0 1 0 7m2 3c2.5.7 4 2.5 4 5v1',
    opportunity:'M4 20v-8m6 8V5m6 15v-5m4-6-4 4-3-3',
    alert:'M12 3 2 20h20L12 3Zm0 6v4m0 3v.25',
    percent:'M5 19 19 5M9 7a2.5 2.5 0 1 0-5 0 2.5 2.5 0 0 0 5 0Zm11 10a2.5 2.5 0 1 0-5 0 2.5 2.5 0 0 0 5 0Z',
    work:'M3 7h18v13H3zM8 7V4h8v3M3 12c6 2 12 2 18 0m-9 0v3',
    coffee:'M3 9h14v5a6 6 0 0 1-6 6H9a6 6 0 0 1-6-6zM17 9h1a3.2 3.2 0 0 1 0 6.4h-1M6 3v2m4-2v2m4-2v2',
    rotate:'M3 11a9 9 0 0 1 16-5l2 3m0-5v5h-5M21 13a9 9 0 0 1-16 5l-2-3m0 5v-5h5',
    trend:'M3 18 9 12l4 3 8-10m-6 0h6v6',
    flag:'M5 21V4c5-4 9 3 15 0v11c-6 3-10-4-15 0',
    right:'m9 6 6 6-6 6',down:'m6 9 6 6 6-6',close:'m6 6 12 12M6 18 18 6',
    info:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM12 11v5m0-9v.3',
    list:'M8 5h13M8 12h13M8 19h13M3 5h.2M3 12h.2M3 19h.2',
    arrows:'M4 7h16l-4-4m4 4-4 4M20 17H4l4 4m-4-4 4-4',
    exit:'M10 4H4v16h6M9 12h12m-5-5 5 5-5 5',menu:'M3 6h18M3 12h18M3 18h18',
    pulse:'M2 12h5l3-8 4 16 3-8h5',clockOut:'M20 9a8 8 0 1 0-4 10M12 8v4l2 2m3 3h5m-2-2 2 2-2 2'
  };
  const icon=(key,size=18)=>`<svg width="${size}" height="${size}" class="ra-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${symbols[key]}"/></svg>`;
  const metricIcon={opportunities:'users',rate:'percent',workAvg:'work',restAvg:'coffee',intervalAvg:'rotate',gap:'alert',
    manual:'filter',late:'clockOut',timeout:'timeout',affected:'users',repeat:'rotate',entry:'line',intensity:'pulse',pushSize:'users',cross:'arrows'};
  const title=(name,text)=>`<h3 class="ra-title">${icon(name,19)}${text}</h3>`;

  // Move the existing navigation, preserving its buttons, grants and event handlers.
  let menuEvents;
  function layout(on){
    const bar=document.querySelector('.rt-top');
    if(!bar)return;
    if(!on){
      if($tabs.parentElement!==bar)return;
      menuEvents?.abort();
      document.getElementById('rtClockBar').after($tabs);
      bar.querySelector('.ra-menu')?.remove();
      bar.querySelector('.ra-mark')?.remove();
      return;
    }
    if($tabs.parentElement===bar)return;
    const brand=bar.querySelector('.rt-title');
    brand.after($tabs);
    brand.insertAdjacentHTML('beforebegin',`<span class="ra-mark">${icon('rotate',23)}</span>`);
    bar.insertAdjacentHTML('beforeend',`<button class="ra-menu" type="button" aria-label="轮岗功能菜单" aria-controls="rtTabs" aria-expanded="false">${icon('menu',21)}</button>`);
    const menu=bar.querySelector('.ra-menu');
    menuEvents=new AbortController();
    const setMenu=opened=>{
      menu.setAttribute('aria-expanded',String(opened));
      menu.innerHTML=icon(opened?'close':'menu',21);
    };
    menu.onclick=()=>setMenu(menu.getAttribute('aria-expanded')!=='true');
    document.addEventListener('click',e=>{
      if(!menu.contains(e.target)&&menu.getAttribute('aria-expanded')==='true')setMenu(false);
    },{signal:menuEvents.signal});
    document.addEventListener('keydown',e=>{
      if(e.key==='Escape'&&menu.getAttribute('aria-expanded')==='true'){setMenu(false);menu.focus();}
    },{signal:menuEvents.signal});
  }
  function dateText(range,short=false){
    const [y,m,d]=range.start.split('-').map(Number),[yy,mm,dd]=range.end.split('-').map(Number);
    const left=(short&&y===yy?'':y+'年')+m+'月'+d+'日';
    if(range.start===range.end)return left;
    return left+' – '+(y===yy?'':yy+'年')+(m===mm&&y===yy?'':mm+'月')+dd+'日';
  }

  function checklist(key,title,choices){
    const group=state.filters[key];
    const options=choices.map(([id,label])=>`<label><input type="checkbox" name="${key}" value="${esc(id)}" ${group.includes(id)?'checked':''}>${esc(label)}</label>`).join('');
    return `<fieldset><legend>${title} <small>不选即全部</small></legend>${key==='employees'?'<input type="search" placeholder="搜索姓名或工号" aria-label="搜索姓名或工号" data-find-person>':''}<div class="ra-choices">${options||'<small>本周期暂无可选记录</small>'}</div></fieldset>`;
  }
  function filters(){
    const f=state.filters,o=state.data?.options||{people:{},lines:[],shifts:[]};
    const count=f.weekdays.length+f.lines.length+f.employees.length+f.shifts.length+(f.startMinute!==0||f.endMinute!==1440?1:0);
    const dates=(id,r,label)=>`<div class="ra-dates"><label>${label}开始<input type="date" name="${id}From" required value="${r.start}"></label><label>${label}结束<input type="date" name="${id}To" required value="${r.end}"></label></div>`;
    const extra=state.more;
    const all=(key,items)=>[...new Set([...items,...f[key]])];
    const periods=[['today','今天'],['1','昨日'],['7','近7天'],['30','近30天'],['90','近90天'],['thisMonth','本月'],['lastMonth','上月'],['custom','自定义']];
    const comparisons=[['previous','对比上期'],['custom','自定义对比'],['none','不对比']];
    return `<form class="ra-filters"><div class="ra-commands">
      <label class="ra-select">${icon('calendar',17)}<select name="preset" aria-label="分析周期">${periods.map(([id,l])=>option(id,l,state.preset)).join('')}</select>${icon('down',14)}</label>
      <label class="ra-select">${icon('compare',17)}<select aria-label="对比周期" name="compare">${comparisons.map(([id,l])=>option(id,l,state.compare)).join('')}</select>${icon('down',14)}</label>
      <button type="button" data-expand aria-label="${extra?'收起筛选':'展开筛选'}" aria-expanded="${extra}">${icon('filter',17)}<span>${extra?'收起':'筛选'}</span>${count?`<b>${count}</b>`:''}</button>
      <button type="button" aria-label="刷新数据" title="刷新数据" data-refresh>${icon('refresh',17)}</button></div>
      ${extra?`<div class="ra-more"><div class="ra-datebar">
      ${dates('main',state.range,'本期')}${state.compare==='custom'?dates('ref',state.custom,'上期'):''}
      <div class="ra-dates"><label>开始时刻<input type="time" name="from" value="${minutes(f.startMinute)}" required></label>
      <label>结束时刻<input type="time" name="to" value="${minutes(f.endMinute)}" required></label></div></div>
      <div class="ra-multi">${checklist('weekdays','星期',week.map((v,i)=>[i+1,'周'+v]))}
      ${checklist('lines','线路',all('lines',o.lines).map(l=>[l,l+'线']))}
      ${checklist('shifts','班次',all('shifts',o.shifts).map(k=>[k,k]))}
      ${checklist('employees','人员',all('employees',Object.keys(o.people)).map(id=>[id,(o.people[id]||'')+' '+id]))}</div>
      <div class="ra-apply"><span>起止均为 00:00 表示全天，结束早于开始表示跨夜。</span><button type="button" class="secondary" data-clear>重置筛选</button><button type="submit" class="primary">应用筛选</button></div><div role="alert" data-invalid></div></div>`:''}
      </form>`;
  }
  function apply(form){
    const f=new FormData(form);
    const main={start:f.get('mainFrom'),end:f.get('mainTo')},ref={start:f.get('refFrom'),end:f.get('refTo')};
    const minute=k=>f.get(k).split(':').reduce((a,b)=>a*60+Number(b),0);
    const startMinute=minute('from'),endMinute=minute('to')||1440;
    if(main.start>main.end||ref.start>ref.end||startMinute===endMinute){
      $('[data-invalid]').textContent='请检查起止日期和时刻。';return;
    }
    if(rangeName(main)!==rangeName(state.range))state.preset='custom';
    state.range=main;if(state.compare==='custom')state.custom=ref;
    Object.assign(state.filters,{lines:f.getAll('lines'),employees:f.getAll('employees'),weekdays:f.getAll('weekdays').map(Number),
      shifts:f.getAll('shifts'),startMinute,endMinute});
    state.more=false;refresh();
  }
  function delta(k,v,p){
    if(!known(v)||!known(p))return '<span class="ra-muted">无可比数据</span>';
    const diff=asNumber(k,v-p);
    if(Math.abs(diff)<.005)return '<span class="ra-muted">持平</span>';
    const bad=['gap','rate','late','timeout','avgResolve','pending'].includes(k);
    return `<span class="${bad?(diff>0?'ra-rise':'ra-fall'):''}">${diff>0?'↑':'↓'} ${number(Math.abs(diff),2)}${k==='rate'?' 个百分点':metrics[k][1]}</span>`;
  }
  function sample(k,row){
    const ref={workAvg:'workN',restAvg:'restN',intervalAvg:'intervalN',returnAvg:'returnN',avgResolve:'resolved',walk:'walkN'}[k];
    if(ref&&known(row[ref]))return row[ref]+' 条记录';
    if(k==='opportunities'&&known(row.opportunities)&&known(row.confirmed))return '确认 '+number(row.confirmed)+' 次';
    if(k==='rate'&&known(row.opportunities))return row.timeout+' / '+row.opportunities+' 次';
    if(k==='rate'&&row.legacy)return '分母不完整';
    if(k==='repeat')return '至少 2 次';
    if(k==='intensity')return known(row.hours)?number(row.hours)+' 岗时':'无有效岗时';
    return '';
  }
  function datesInView(){
    const dates=[];
    for(let t=state.range.start;t<=state.range.end;t=shiftDate(t,1)){
      if(!state.filters.weekdays.length||state.filters.weekdays.includes(new Date(t).getUTCDay()||7))dates.push(t);
    }
    return dates;
  }
  function spark(k,index){
    const records=new Map(state.data.daily.map(d=>[d.date,d.total[k]]));
    const values=datesInView().map(day=>records.get(day));
    const samples=values.filter(known);
    if(samples.length<2)return '';
    const top=Math.max(...samples),bottom=Math.min(...samples);
    const x=i=>3+94*i/(values.length-1);
    const y=v=>top===bottom?22:34-27*(v-bottom)/(top-bottom);
    let path='',dots='';
    values.forEach((v,i)=>{
      if(!known(v))return;
      path+=(i&&known(values[i-1])?'L':'M')+x(i).toFixed(1)+' '+y(v).toFixed(1)+' ';
      if(i===values.length-1||(!known(values[i-1])&&!known(values[i+1])))dots+=`<circle cx="${x(i)}" cy="${y(v)}" r="2.6"/>`;
    });
    const bars=values.length<=14&&index===0;
    const marks=bars?values.map((v,i)=>{
      if(!known(v))return '';
      const width=Math.min(9,75/values.length),height=top?35*v/top:0;
      return `<rect x="${(i+.5)*100/values.length-width/2}" y="${39-height}" width="${width}" height="${height}" rx="2.5" opacity="${v===top?'1':'.52'}"/>`;
    }).join(''):`<path d="${path}" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linejoin="round" stroke-linecap="round"/>${dots}`;
    return `<svg class="ra-mini" viewBox="0 0 100 42" fill="currentColor" aria-hidden="true">${marks}</svg>`;
  }
  function tile(k,r,ref,index,small=false){
    const v=r[k],info=sample(k,r),metric=metrics[k][2];
    const detail=info?`<small class="ra-sample">${info}</small>`:'';
    return `<button type="button" class="ra-stat ra-kpi-${index}" data-drill="${metric}" ${!known(v)||k==='repeat'&&v===0?'disabled':''}>
      <span class="ra-cap"><i>${icon(metricIcon[k]||'pulse')}</i><span>${metrics[k][0]}</span>${icon('right',15)}</span>
      <span class="ra-reading"><b>${value(k,v)}<em>${unit(k,v)}</em></b>${small?detail:spark(k,index)}</span>
      <span class="ra-meta">${ref?`<span class="ra-change">${delta(k,v,ref[k])}</span><small>上期 ${value(k,ref[k])}${unit(k,ref[k])}</small>`:''}
      ${small?'':detail}</span></button>`;
  }
  function tiles(keys,small=false){
    return `<div class="${small?'ra-strip':'ra-stats'}">${keys.map((k,i)=>tile(k,state.data.total,state.data.compare?.total,i,small)).join('')}</div>`;
  }
  function trend(byLine){
    const data=state.data,k=byLine?state.lineTrend:state.trend;
    const keys=byLine?['intensity','entry','workAvg','intervalAvg','gap','cross','pushSize','rate']:overview;
    const series=byLine?data.lines.map(r=>r.line):['total'];
    const visible=byLine?state.visible||series.slice(0,4):series;
    const dates=datesInView(),days=new Map(data.daily.map(d=>[d.date,d]));
    const sets=visible.map(l=>dates.map(d=>{
      const v=(byLine?days.get(d)?.lines[l]:days.get(d)?.total)?.[k];
      return known(v)?asNumber(k,v):null;
    }));
    const peak=Math.max(.1,...sets.flat().filter(known)),step=Math.pow(10,Math.floor(Math.log10(peak))-1);
    const max=Math.ceil(peak/step/4)*4*step,width=host()?.clientWidth||1050;
    const w=Math.max(303,Math.min(1080,Math.round(width*(width<=950?1:.648))-46)),h=w<510?200:236;
    const left=w<510?34:48, right=w-26, base=h-33;
    const x=i=>dates.length===1?w/2:left+(right-left)*i/(dates.length-1), y=n=>base-(base-30)*n/max;
    const intervals=Math.max(1,Math.ceil(dates.length/(w/64)));
    const grid=[0,1,2,3,4].map(i=>`<line x1="${left}" x2="${right}" y1="${y(i*max/4)}" y2="${y(i*max/4)}" class="ra-grid"/><text x="${left-8}" y="${y(i*max/4)+4}" text-anchor="end">${number(i*max/4,2)}</text>`).join('');
    const axis=dates.map((d,i)=>i===dates.length-1||i%intervals===0&&dates.length-1-i>=intervals?`<text x="${x(i)}" y="${h-6}" text-anchor="middle">${d.slice(5).replace('-','/')}</text>`:'').join('');
    const paths=sets.map((pts,j)=>{
      let path='',fill='',dots='',run='';
      pts.forEach((v,i)=>{
        if(!known(v))return;
        const point=x(i)+' '+y(v);
        path+=(run?'L':'M')+point+' ';
        run+=run?'L'+point+' ':'M'+x(i)+' '+base+' L'+point+' ';
        if(!known(pts[i+1])){fill+=run+'L'+x(i)+' '+base+' Z ';run='';}
        const desc=dates[i]+' '+(byLine?visible[j]+'线 ':'')+number(v,2)+metrics[k][1];
        dots+=`<g data-point="${dates[i]}" data-series="${esc(visible[j])}"><circle class="ra-node" cx="${x(i)}" cy="${y(v)}" r="${dates.length>35?1.9:4}"/><circle class="ra-hit" cx="${x(i)}" cy="${y(v)}" r="${dates.length>35?4:10}"><title>${esc(desc)}</title></circle></g>`;
      });
      const best=pts.indexOf(peak),tag=number(peak,2)+metrics[k][1],tw=tag.length*7+22;
      const tx=Math.max(tw/2+1,Math.min(w-tw/2-1,x(best)));
      const tagMark=!byLine&&best>=0&&pts.filter(known).some(v=>v!==peak)?`<g class="ra-peak" transform="translate(${tx} ${y(peak)-32})"><rect x="${-tw/2}" width="${tw}" height="23" rx="6"/><text y="16" text-anchor="middle">${esc(tag)}</text></g>`:'';
      return `<g class="ra-series ra-c${series.indexOf(visible[j])%8}">${!byLine?`<path fill="url(#raWash)" d="${fill}"/>`:''}<path class="ra-stroke" d="${path}"/>${dots}${tagMark}</g>`;
    }).join('');
    const select=`<select aria-label="趋势指标" data-trend>${keys.map(key=>option(key,metrics[key][0]+'（'+metrics[key][1]+'）',k)).join('')}</select>`;
    const legend=byLine?`<div class="ra-legend">${series.map((l,i)=>`<button type="button" class="ra-c${i%8}" data-series-toggle="${esc(l)}" aria-pressed="${visible.includes(l)}">${esc(l)}线</button>`).join('')}</div>`:'';
    return `<section class="ra-card ra-trend"><div class="ra-top">${title('trend',byLine?'线路趋势':'每日趋势')}${select}</div>${legend}
      ${sets.flat().some(known)?`<svg class="ra-chart" role="img" aria-label="${metrics[k][0]}每日趋势" viewBox="0 0 ${w} ${h}"><defs><linearGradient id="raWash" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#3977ff" stop-opacity=".24"/><stop offset="1" stop-color="#3977ff" stop-opacity=".015"/></linearGradient></defs>${grid}${axis}${paths}</svg>`:'<p class="ra-empty">当前筛选下没有可绘制的记录</p>'}
      <details><summary>${icon('list',15)} 查看逐日数据 ${icon('down',14)}</summary><div class="ra-scroll"><table><thead><tr><th>日期</th>${visible.map(l=>`<th>${byLine?esc(l)+'线':metrics[k][0]}（${metrics[k][1]}）</th>`).join('')}</tr></thead>
      <tbody>${dates.map((d,i)=>`<tr><td>${d}</td>${sets.map((points,j)=>`<td>${known(points[i])?`<button data-drill="${metrics[k][2]}" data-date="${d}" data-line="${byLine?esc(visible[j]):''}">${number(points[i],2)}</button>`:'—'}</td>`).join('')}</tr>`).join('')}</tbody></table></div></details></section>`;
  }

  function concerns(){
    const d=state.data;
    const high=d.people.filter(p=>p.timeout>=3);
    const line=d.lines.filter(l=>l.gap>0).sort((a,b)=>b.gap-a.gap)[0];
    const peak=d.heat.filter(c=>c.opportunities>=5&&c.timeout>0).sort((a,b)=>b.rate-a.rate||b.timeout-a.timeout)[0];
    const worst=d.lines.filter(l=>l.workN>=3).sort((a,b)=>b.workAvg-a.workAvg)[0];
    const items=[];
    function note(action,symbol,name,text){
      items.push(`<button type="button" ${action}><i class="ra-sign ra-${symbol}">${icon(symbol,19)}</i><span><b>${name}</b><small>${text}</small></span>${icon('right',16)}</button>`);
    }
    if(peak){
      const t=peak.bucket*state.filters.resolution;
      note(`data-drill="timeouts" data-week="${peak.weekday}" data-bucket="${peak.bucket}"`,'timeout','超时集中时段',
        `周${week[peak.weekday-1]} ${minutes(t)}–${minutes(t+state.filters.resolution)}，${peak.opportunities} 次中有 <strong>${peak.timeout} 次</strong>超时`);
    }
    if(line)note(`data-drill="gap" data-line="${esc(line.line)}"`,'alert','累计空岗最长',
      `${esc(line.line)} 线本期累计空岗 <strong>${value('gap',line.gap)} 分钟</strong>`);
    if(high.length)note('data-repeated','users','重复超时',`本期有 <strong>${high.length} 人</strong>超时 3 次及以上`);
    if(worst)note(`data-drill="work" data-line="${esc(worst.line)}"`,'work','连续在岗均值最高',
      `${esc(worst.line)} 线平均 <strong>${value('workAvg',worst.workAvg)} 分钟</strong>，共 ${worst.workN} 段`);
    return `<section class="ra-card ra-notes"><div class="ra-top">${title('flag','管理关注')}<span class="ra-count">${Math.min(3,items.length)} 项</span></div>
      <div>${items.slice(0,3).join('')||'<p class="ra-empty">暂无达到样本要求的关注事项</p>'}</div></section>`;
  }
  function recovery(){
    const t=state.data.total,ref=state.data.compare?.total;
    const last=k=>ref?`<small class="ra-last">上期 ${value(k,ref[k])}${unit(k,ref[k])}</small>`:'';
    const items=['self','handled','pending'];
    let offset=0;
    const arcs=items.map((key,i)=>{
      const length=t.timeout?t[key]/t.timeout*100:0;
      const arc=length?`<circle class="ra-segment ra-r${i}" cx="84" cy="84" r="69" pathLength="100" stroke-dasharray="${Math.max(0,length-(length===100?0:0.65))} 100" stroke-dashoffset="${-offset}"/>`:'';
      offset+=length;return arc;
    }).join('');
    return `<section class="ra-card ra-recovery">${title('check','超时处理')}
      <div class="ra-donut-wrap"><div class="ra-donut"><svg viewBox="0 0 168 168" role="img" aria-label="超时处理情况"><circle cx="84" cy="84" r="69" class="ra-back"/>${arcs}</svg>
        <button type="button" data-drill="resolved"><strong>${value('avgResolve',t.avgResolve)}<em>${unit('avgResolve',t.avgResolve)}</em></strong><span>平均处理用时</span>${last('avgResolve')}</button></div>
      <div class="ra-breakdown">${items.map((k,i)=>`<button data-drill="${metrics[k][2]}" class="ra-r${i}"><i></i><span>${metrics[k][0]}${last(k)}</span>
      <b>${value(k,t[k])}次</b><small>${t.timeout?number(t[k]/t.timeout*100)+'%':'—'}</small>${icon('right',14)}</button>`).join('')}</div></div></section>`;
  }
  function intensity(){
    const d=state.data;
    const rows=d.lines.filter(l=>known(l.intensity)).sort((a,b)=>b.intensity-a.intensity);
    const max=rows[0]?.intensity||1;
    return `<section class="ra-card ra-ranking">${title('line','每百岗时接替量')}
      <div class="ra-lanes">${rows.map(r=>`<button class="ra-c${d.lines.indexOf(r)%8}" data-line="${esc(r.line)}" data-drill="entry">
      <b>${esc(r.line)}线</b><svg viewBox="0 0 100 7" preserveAspectRatio="none" aria-hidden="true"><rect width="100" height="7" rx="2"/>
      <rect width="${100*r.intensity/max}" height="7" rx="2"/></svg><strong>${value('intensity',r.intensity)}</strong></button>`).join('')||
      '<p class="ra-empty">按人员或班次筛选时，不计算每百岗时接替量。</p>'}</div></section>`;
  }

  function compact(keys,fallback){
    const selected=keys.includes(state.column)?state.column:fallback;
    return `<label class="ra-compact">显示指标<select data-column>${keys.map(k=>option(k,metrics[k][0],selected)).join('')}</select></label>`;
  }
  function lines(){
    const d=state.data,keys=lineModes[state.lineMode];
    const prev=new Map((d.compare?.lines||[]).map(v=>[v.line,v]));
    const buttons=[['supply','人力消耗'],['pace','轮动效率'],['moves','路线消耗']];
    return `<section class="ra-card"><div class="ra-top">${title('compare','线路对比')}<div class="ra-presets">${buttons.map(([id,name])=>`<button type="button" data-mode="${id}" aria-pressed="${id===state.lineMode}">${name}</button>`).join('')}</div></div>
      ${compact(keys,keys.includes("intensity")?"intensity":keys[0])}<div class="ra-scroll ra-linewrap"><table class="ra-lines"><thead><tr><th>线路</th>${keys.map(k=>`<th>${metrics[k][0]}<small>${metrics[k][1]}</small></th>`).join('')}</tr></thead><tbody>
      ${d.lines.map((row,i)=>`<tr><th><span class="ra-dot ra-c${i%8}"></span>${esc(row.line)}线</th>${keys.map(k=>{
        const old=prev.get(row.line)?.[k];
        return `<td>${known(row[k])?`<button data-drill="${metrics[k][2]}" data-line="${esc(row.line)}">${value(k,row[k])}</button>`:'—'}${d.compare?`<small>${delta(k,row[k],old)}</small>`:''}</td>`;
      }).join('')}</tr>`).join('')}</tbody></table></div>
      <p class="ra-hint">${state.lineMode==='supply'?'每百岗时接替量按接替人次 ÷ 开放岗时 × 100 计算。1 个岗位开放 1 小时计 1 岗时。':state.lineMode==='pace'?'按同一工作日、同一连续开放区间内相邻的实际进线时间计算间隔。连续在岗归到下线时所在的线路。':'普通顺推按移动链去重。跨线统计调入人次。行走时间为进线时保存的配置估算，未测量实际步行。'}${d.compare?' 数字下方为较上期变化。':''}</p></section>`;
  }
  function heat(){
    const cells=state.data.heat,minutesPer=state.filters.resolution;
    const start=Math.min(...cells.map(c=>c.bucket)),end=Math.max(...cells.map(c=>c.bucket));
    const lookup=new Map(cells.map(c=>[c.weekday+'-'+c.bucket,c]));
    const ticks=[];
    for(let i=start;i<=end;i++){
      ticks.push(`<div class="ra-hrow"><time>${minutes(i*minutesPer)}</time>${week.map((w,j)=>{
        const c=lookup.get((j+1)+'-'+i);
        if(!c)return '<span class="ra-na">—</span>';
        const low=!known(c.opportunities)||c.opportunities<5;
        const grade=low?'low':!c.timeout?'none':c.rate<3?'light':c.rate<8?'mid':'high';
        const desc='周'+w+' '+minutes(i*minutesPer)+' · '+c.timeout+' 次超时 / '+(c.opportunities??'未知')+' 次机会';
        return `<button data-drill="opportunities" data-bucket="${i}" data-week="${j+1}" aria-label="${esc(desc)}" title="${esc(desc)}" class="ra-${grade}">${low?c.timeout+'次':number(c.rate,1)+'%'}</button>`;
      }).join('')}</div>`);
    }
    return `<section class="ra-card"><div class="ra-top">${title('overview','超时分布')}<div class="ra-presets">${[30,60].map(n=>`<button data-bins="${n}" aria-pressed="${minutesPer===n}">${n} 分钟</button>`).join('')}</div></div>
      <div class="ra-scroll"><div class="ra-heat"><div class="ra-hrow"><span title="时段起点">起始</span>${week.map(w=>`<b>周${w}</b>`).join('')}</div>${ticks.join('')}</div></div>
      <p class="ra-hint">按轮岗工作日归类。灰色格表示少于 5 次机会或分母不完整，仅列超时次数。短线表示无记录。点击查看时段明细。</p></section>`;
  }
  function staff(){
    const d=state.data,ref=new Map((d.compare?.people||[]).map(p=>[p.pid,p]));
    const people=d.people.filter(p=>!state.repeated||p.timeout>=3).sort((a,b)=>{
      const k=state.sort;
      if(!known(a[k])||!known(b[k]))return Number(known(b[k]))-Number(known(a[k]));
      return (state.desc?-1:1)*(a[k]-b[k])||b.timeout-a.timeout;
    });
    const cols=['opportunities','timeout','rate','self','handled','pending','avgResolve'];
    return `<section class="ra-card"><div class="ra-top">${title('users','个人超时')}<span class="ra-count">${people.length} 人</span><button class="secondary" data-repeat aria-pressed="${!!state.repeated}">${state.repeated?'查看所有人员':'仅看超时 ≥ 3 次'}</button></div>
      ${compact(cols,"rate")}<div class="ra-scroll ra-staff"><table><thead><tr><th>姓名 / 工号</th>${cols.map(k=>`<th><button data-sort="${k}">${metrics[k][0]} ${state.sort===k?(state.desc?'↓':'↑'):'↕'}</button></th>`).join('')}</tr></thead>
      <tbody>${people.map(p=>`<tr><th><button class="ra-person" data-drill="timeouts" data-person="${esc(p.pid)}"><i aria-hidden="true">${esc(Array.from(p.name||p.pid)[0])}</i><span>${esc(p.name)}<small>${esc(p.pid)}</small></span></button></th>${cols.map(k=>`<td>${known(p[k])?`<button data-drill="${metrics[k][2]}" data-person="${esc(p.pid)}">${value(k,p[k])}${k==='rate'||k==='avgResolve'?unit(k,p[k]):''}</button>`:'—'}${k==='rate'&&d.compare?`<small>${delta(k,p[k],ref.get(p.pid)?.[k])}</small>`:''}</td>`).join('')}</tr>`).join('')}</tbody></table></div>
      ${people.length?'':'<p class="ra-empty">没有符合条件的人员</p>'}</section>`;
  }
  function updateColumns(){
    const picker=$('[data-column]');
    if(!picker)return;
    const col=picker.selectedIndex+1;
    for(const row of picker.closest('section').querySelectorAll('tr')){
      [...row.cells].forEach((cell,i)=>cell.classList.toggle('ra-secondary-col',i>0&&i!==col));
    }
  }
  function render(){
    if(!host())return;
    const d=state.data,section=state.section,compare=state.query?.comparison;
    const tabs=[['overview','综合概览'],['timeout','超时分析'],['line','线路分析']];
    const valid=d&&!state.busy&&!state.error;
    const f=state.filters;
    const filtersText=[f.weekdays.length?'周'+f.weekdays.map(n=>week[n-1]).join('、'):'',
      f.lines.length?f.lines.join('、')+'线':'',f.shifts.join('、'),f.employees.length?f.employees.length+' 人':'',
      f.startMinute||f.endMinute!==1440?minutes(f.startMinute)+'–'+minutes(f.endMinute):''].filter(Boolean).join(' · ');
    const warnings=valid?[d.live.length?'含进行中的工作日，数据截至最近保存时刻。':'',
      d.legacy.length?'部分记录无法区分批量与个人确认，超时率和有效机会数暂不计算。':'',
      d.incomplete.length?'含部分存档或不完整记录，仅统计可核实的时段。':'',
      f.shifts.length||f.employees.length?'人员或班次筛选下不计算线路开放、空岗、轮岗间隔及每百岗时接替量。':'',
      d.compare?.legacy.length?'上期有记录缺少统计依据，部分指标无法比较。':''].filter(Boolean):[];
    const body=state.busy?'<p class="ra-empty" role="status">正在核对轮岗记录…</p>':state.error?
      `<div class="ra-empty" role="alert">${esc(state.error)} <button class="secondary" data-refresh>重试</button></div>`:
      !d?.coverage.length?'<p class="ra-empty">所选范围没有可统计的记录，请调整日期或筛选条件。</p>':
      section==='overview'?tiles(overview.slice(0,4))+`<div class="ra-columns">${trend(false)}${concerns()}</div>`+tiles(overview.slice(4),true):
      section==='timeout'?tiles(timeout.slice(0,4))+`<div class="ra-columns ra-timeout-layout">${heat()}${recovery()}</div>`+staff():
      tiles(['entry','intensity','pushSize','cross'])+`<div class="ra-columns">${trend(true)}${intensity()}</div>`+lines();
    const range=state.query?.period||state.range;
    const complete=valid&&[d,d.compare].filter(Boolean).every(p=>p.coverage.length===p.requested&&!p.incomplete.length&&!p.live.length&&!p.legacy.length);
    const coverage=valid?`<div class="ra-coverage ${complete?'ra-full':'ra-partial'}">${icon(complete?'check':'alert',15)}<span>本期 ${d.coverage.length}/${d.requested} 天</span>${d.compare?`<span>上期 ${d.compare.coverage.length}/${d.compare.requested} 天</span>`:''}</div>`:'';
    $('[data-analytics-page]').innerHTML=`<section class="ra-header">
      <div class="ra-heading"><h2>轮岗数据分析</h2>
        <p class="ra-period">${dateText(range)}${compare?`<span>对比 ${dateText(compare,range.start.slice(0,4)===compare.start.slice(0,4))}</span>`:''}</p></div>
      ${filters()}
      <div class="ra-section-bar"><div class="ra-tabs">${tabs.map(([id,l])=>`<button type="button" data-area="${id}" aria-pressed="${section===id}">${icon(id,17)}${l}</button>`).join('')}</div>${coverage}</div>
      ${valid&&filtersText&&!state.more?`<div class="ra-applied">${icon('filter',15)}<span>${esc(filtersText)}</span><button type="button" data-clear>清除筛选</button></div>`:''}
      ${warnings.length?`<div class="ra-warning">${warnings.join(' ')}</div>`:''}</section>
      ${body}<details class="ra-guide"><summary>统计口径与数据说明</summary>
      <p>超时率 = 上岗超时次数 ÷（本人确认成功次数 + 上岗超时次数）。批量排岗、人工安排与重复确认分开处理。超时按原预计线路，接替按实际进线线路。重复超时指同一周期至少两次。</p>
      <p>变化量按未舍入的数值计算。均值由完整样本加权计算。实际休息含等岗，吃饭单列。连续在岗、休息和留守按结束时刻归属，下班延迟按系统记录的实际下线时间与班次结束时间比较。人工互换按一笔操作计。</p>
      <p>空岗按开放岗位的实际站位变化逐段累计，排除预排、已撤岗及待核实片段。各指标以有记录的工作日为准，缺失记录不会补零。人员筛选使用执行人或当事人，线路筛选使用事件归属线路。跨零点沿用原工作日。</p></details>`;
    updateColumns();
  }

  function eventText(r){
    const title={open:'开放时段',confirmed:'本人确认',timeout:'上岗超时',late:'下班延迟',return:'下线至确认餐休',work:'连续在岗',
      rest:'实际休息',manual:'人工调整',entry:'进线接替',interval:'轮岗间隔',gap:'空岗',move:'岗间换位',cross:'跨线调入',push:'普通顺推'};
    if(r.kind==='open')return '开放 '+number(r.seconds/r.elapsed,0)+' 岗 · 持续 '+number(r.elapsed/60,2)+' 分钟 · '+number(r.seconds/3600,2)+' 岗时';
    const result=[title[r.kind],r.post,actionNames[r.action],purpose[r.purpose],r.size?r.size+' 人':null,
      known(r.seconds)?number(r.seconds/60,2)+' 分钟':null,known(r.walk)?'预计行走 '+number(r.walk)+' 分钟':null];
    if(r.kind==='timeout'){
      result.push(({self:'本人已恢复',manual:'现场已处理',pending:'未见处理记录'})[r.status]);
      if(known(r.resolved))result.push('处理用时 '+number((r.resolved-r.at)/60,2)+' 分钟');
      if(r.destination)result.push('去向 '+(({rest:'休息',meal:'吃饭',other:'其他人员',pending:'待确定休息',away:'圈外'})[r.destination]||r.destination+'线'));
      result.push(r.reason?'原因 · '+r.reason:'未记录个人原因');
    }
    return result.filter(Boolean).map(esc).join(' · ');
  }
  async function openDetail(params){
    const dlg=$('dialog'),seq=++state.detailSerial;
    const detail={metric:params.drill,line:params.line||'',pid:params.person||'',day:params.date||'',
      bucket:Number(params.bucket??-1),weekday:Number(params.week||0),offset:Number(params.offset||0)};
    const titles={repeat:'重复超时人员的记录',manualFill:'人工补岗',open:'开放岗时明细',opportunities:'有效上岗机会',timeouts:'超时记录',work:'连续在岗',rest:'休息记录',gap:'空岗时段',interval:'轮岗间隔',
      manual:'人工调整',late:'下班延迟',entry:'接替记录',push:'普通顺推',move:'岗间换位',cross:'跨线调动',return:'餐休确认',
      special:'特殊接替',fill:'加岗及补空岗',walk:'预计行走',pending:'未见处理记录',self:'本人恢复',handled:'人工处理',resolved:'已处理记录'};
    const label=[titles[detail.metric],detail.line?detail.line+'线':'',detail.day,state.data.options.people[detail.pid],
      detail.weekday?'周'+week[detail.weekday-1]+' '+minutes(detail.bucket*state.filters.resolution):''].filter(Boolean).map(esc).join(' · ');
    dlg.innerHTML=`<div class="ra-top">${title('list',label)}<button type="button" aria-label="关闭" data-dismiss>${icon('close',18)}</button></div><div data-items role="status">加载记录…</div>`;
    if(!dlg.open)dlg.showModal();
    const body=dlg.querySelector('[data-items]');
    try{
      const data=await api({...state.query,comparison:null,detail});
      if(seq!==state.detailSerial||!dlg.isConnected||!dlg.open)return;
      state.detail=data.items;
      body.innerHTML=`<p class="ra-hint">共 ${data.count} 条 · ${rangeName(state.query.period)}</p><div class="ra-events">${data.items.map((r,i)=>
        `<article><div><strong>${esc(r.date)}　${instant(r.at)}${r.line?'　'+esc(r.line)+'线':''}　${esc(r.name||'')}</strong><p>${eventText(r)}</p></div>
        ${r.replay?`<button type="button" class="secondary" data-jump-analysis="${i}">现场复盘 ${icon('right',15)}</button>`:'<small>无可用快照</small>'}</article>`).join('')||'<p class="ra-empty">没有匹配记录</p>'}</div>
        <div class="ra-top">${detail.offset?'<button class="secondary" data-page="-50">上一页</button>':''}${detail.offset+50<data.count?'<button class="secondary" data-page="50">下一页</button>':''}</div>`;
      for(const b of body.querySelectorAll('[data-page]'))b.onclick=()=>openDetail({...params,offset:detail.offset+Number(b.dataset.page)});
    }catch(e){body.textContent=e.message;}
  }
  let sizeObserver;
  function bind(){
    const node=host();
    sizeObserver?.disconnect();
    let lastWidth=node.clientWidth;
    sizeObserver=new ResizeObserver(()=>{
      if(!node.isConnected){sizeObserver.disconnect();return;}
      if(Math.abs(node.clientWidth-lastWidth)<2)return;
      lastWidth=node.clientWidth;
      const chart=node.querySelector('.ra-trend');
      if(chart&&state.data)chart.outerHTML=trend(state.section==='line');
    });
    sizeObserver.observe(node);
    node.onsubmit=e=>{e.preventDefault();apply(e.target);};
    node.oninput=e=>{
      if(e.target.hasAttribute('data-find-person')){
        const text=e.target.value.trim().toLowerCase();
        for(const label of e.target.parentElement.querySelectorAll('label'))label.hidden=!label.textContent.toLowerCase().includes(text);
      }
    };
    node.onchange=e=>{
      const el=e.target;
      if(el.hasAttribute('data-column')){state.column=el.value;updateColumns();return;}
      if(el.name==='preset'){
        state.preset=el.value;state.more=el.value==='custom';
        if(state.more){render();return;}
        state.range=preset(el.value);refresh();return;
      }
      if(el.name==='compare'){
        state.compare=el.value;
        if(state.compare==='custom'){state.custom=state.custom||previous(state.range);state.more=true;render();}
        else refresh();
      }
      if(el.hasAttribute('data-trend')){
        state[state.section==='line'?'lineTrend':'trend']=el.value;
        render();
      }
    };
    node.onclick=e=>{
      const b=e.target.closest('button,[data-point]');
      if(!b||b.disabled)return;
      const a=b.dataset;
      if(a.dismiss!==undefined){closeDetail();return;}
      if(a.jumpAnalysis!==undefined){
        const item=state.detail[Number(a.jumpAnalysis)];
        closeDetail();rotationReview.jumpTo(item);return;
      }
      if(a.drill){openDetail({...a});return;}
      if(a.point){const line=state.section==='line';openDetail({date:a.point,line:line?a.series:'',drill:metrics[line?state.lineTrend:state.trend][2]});return;}
      if(a.area){state.section=a.area;render();return;}
      if(a.expand!==undefined){state.more=!state.more;render();return;}
      if(a.refresh!==undefined){refresh();return;}
      if(a.clear!==undefined){Object.assign(state.filters,{lines:[],employees:[],weekdays:[],shifts:[],startMinute:0,endMinute:1440});state.more=false;refresh();return;}
      if(a.bins){state.filters.resolution=Number(a.bins);refresh();return;}
      if(a.sort){state.desc=state.sort===a.sort?!state.desc:true;state.sort=a.sort;render();return;}
      if(a.mode){state.lineMode=a.mode;render();return;}
      if(a.repeat!==undefined||a.repeated!==undefined){state.section='timeout';state.repeated=a.repeated!==undefined||!state.repeated;render();$('.ra-staff')?.scrollIntoView({block:'center'});return;}
      if(a.seriesToggle){
        const id=a.seriesToggle;
        const shown=new Set(state.visible||state.data.lines.slice(0,4).map(v=>v.line));
        if(!shown.has(id))shown.add(id);else if(shown.size>1)shown.delete(id);
        state.visible=[...shown];render();
      }
    };
    if(!state.range)state.range=preset(state.preset);
    if(state.data&&!state.busy)render();else refresh();
  }
  function select(active){
    if(!active){sizeObserver?.disconnect();closeDetail();++state.serial;host()?.remove();}
    state.open=active;
  }
  function revoke(){
    select(false);state.data=null;state.detail=null;state.query=null;state.filters.employees=[];state.range=null;
    state.preset='7';state.compare='previous';state.custom=null;
  }
  return {active:()=>state.open,bind,select,revoke,layout,panel:()=>'<section data-analytics-root><div data-analytics-page></div><dialog aria-label="统计明细"></dialog></section>'};
})();
