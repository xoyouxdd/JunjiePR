'use strict';
// 历史查询只读。时间一律使用工作日零点起的秒数，核查点不随回放移动。
const rotationReview = (() => {
  const daySeconds = 86400;
  const names = {occupied:'在岗', planned:'预排', closed:'未开岗', empty:'空岗', unknown:'待核实', absent:'无此岗位'};
  const pools = { ...STATE_NAME, pending:'待确定休息', ready:'可上岗', away:'圈外', exception:'异常池',
    other:'其他人员', sick:'病假', op:'OP', notyet:'未到班次' };
  const events = {pool_move:'人员转区', manual_forecast_complete:'人工安排', manual_swap:'人工换岗',
    shift_edit:'调整班次', sort_time:'调整排序时间', line_change:'调整线路', post_schedule:'计划开撤岗',
    mode101_start:'开启 101', mode101_end:'结束 101', mode101_swap:'101 换人', mode101_target:'调整 101 应到岗位',
    request_out:'申请出圈', request_sick:'病假待接替', cancel_fixed_absence:'取消出圈', depart:'确认上岗'};
  const purpose = {push:'普通顺推', off:'推下班', push7:'推7点', opening:'加岗', vacancy:'补空岗', out:'推出圈', sick:'病假接替'};
  const s = {active:false, generation:0, date:'', data:null, loading:false, error:'', span:900, pin:0,
    at:0, start:0, end:0, line:'', key:'', query:'', pid:'', allLogs:false};
  const root = () => document.querySelector('[data-review-root]');
  const header = text => {document.getElementById('rtReviewClock').textContent='历史回放 · '+text;};
  let timer=null;
  function pause(){
    clearInterval(timer);timer=null;
    const btn=root()?.querySelector('[data-play]');
    if(btn)btn.textContent='按变化播放';
  }
  function togglePlay(){
    if(timer){pause();return;}
    const player=root();
    if(!s.data.changes.some(v=>v>s.at&&v<=s.end))seek(s.start);
    player.querySelector('[data-play]').textContent='暂停回放';
    timer=setInterval(()=>{
      if(!player.isConnected||document.hidden){pause();return;}
      const next=s.data.changes.find(v=>v>s.at&&v<=s.end);
      if(next===undefined){pause();return;}
      seek(next);
      if(!s.data.changes.some(v=>v>next&&v<=s.end))pause();
    },1500);
  }
  const display = t => (t >= daySeconds ? (t >= 2*daySeconds ? '后日 ' : '次日 ') : '') + clock(t);
  const clock = t => [Math.floor(t/3600)%24, Math.floor(t/60)%60, t%60].map(pad2).join(':');
  const duration = t => (t>=3600?Math.floor(t/3600)+'时':'') + (t>=60?Math.floor(t/60)%60+'分':'') + (t%60||!t?t%60+'秒':'');
  const who = pid => esc((s.data?.names[pid] || pid)+(s.data?.duplicateNames.has(pid)?'（'+pid+'）':''));
  const opt = (id, text, selected) => `<option value="${esc(id)}" ${String(id)===String(selected)?'selected':''}>${esc(text)}</option>`;
  const bound = t => Math.min(s.end, Math.max(s.start, t));
  const current = (array, t) => {
    let lo=0, hi=array.length;
    while(lo<hi){const mid=(lo+hi)>>1;if(array[mid].at<=t)lo=mid+1;else hi=mid;}
    return array[lo-1];
  };

  // Expand the changed lines once. Unchanged positions share their saved objects.
  function prepare(data) {
    const frames=[], catalog=new Map(), changes=new Set(), lines=new Set();
    let people={}, layout=new Map();
    for(const [index,patch] of data.frames.entries()){
      if(patch.missing){
        people={}; layout=new Map();
      }else{
        if(patch.order)layout=new Map(patch.order.map(id=>[id,layout.get(id)||[]]));
        for(const [id,posts] of Object.entries(patch.lines)){
          lines.add(id);
          layout.set(id,posts.map(p=>{
            if(!catalog.has(p.key))catalog.set(p.key,{labels:new Set(),lines:new Set()});
            const item=catalog.get(p.key);item.labels.add(p.name);item.lines.add(id);
            return {...p,line:id};
          }));
        }
        people={...people,...patch.people};
        for(const [id,value] of Object.entries(patch.people))if(value===null)delete people[id];
      }
      if(patch.missing||patch.order||Object.keys(patch.lines).length||Object.keys(patch.people).length)changes.add(patch.at);
      const frame={at:patch.at, saved:patch.at, missing:patch.missing, ended:patch.ended, people, layout:new Map(layout)};
      if(frames.at(-1)?.at===patch.at)frames.pop();
      frames.push(frame);
      // An executed batch has a saved effective time, unlike a tentative forecast.
      const next=data.frames[index+1]?.at??(data.until+1);
      const boundaries=new Set([...layout.values()].flat().map(p=>p.effectiveAt).filter(t=>t>patch.at&&t<next));
      for(const at of [...boundaries].sort((a,b)=>a-b)){
        for(const [id,posts] of layout){
          if(posts.some(p=>p.effectiveAt===at))layout.set(id,posts.map(p=>p.effectiveAt===at?{...p,status:'occupied'}:p));
        }
        changes.add(at);
        frames.push({...frame,at,layout:new Map(layout)});
      }
    }
    const seen=new Map(),duplicateNames=new Set();
    for(const [pid,name] of Object.entries(data.names)){
      if(seen.has(name)){duplicateNames.add(pid);duplicateNames.add(seen.get(name));}
      seen.set(name,pid);
    }
    data.events.forEach(e=>changes.add(e.at));
    return {...data,frames,catalog,duplicateNames,lines:[...lines],changes:[...changes].sort((a,b)=>a-b)};
  }

  function postAt(frame,key) {
    if(!frame || frame.missing)return {status:'unknown'};
    for(const row of frame.layout.values()){
      const post=row.find(p=>p.key===key);
      if(post)return post;
    }
    return {status:'absent'};
  }
  function runs(project) {
    const rows=[];
    for(const frame of s.data.frames){
      const item=project(frame), last=rows.at(-1);
      if(last && ['pid','name','line','status','key','hold'].every(k=>item[k]===last[k]))continue;
      if(last)last.end=frame.at;
      rows.push({...item,at:frame.at,end:s.data.until});
    }
    return rows;
  }
  function choosePost(){
    const fits=p=>!s.line||p.line===s.line;
    const frame=current(s.data.frames,s.pin);
    const posts=frame?[...frame.layout.values()].flat().filter(fits):[];
    const picked=posts.find(p=>p.status==='occupied'&&(!s.pid||p.pid===s.pid)) ||
      posts.find(p=>p.status==='empty') || posts[0];
    return picked?.key||[...s.data.catalog].find(([,p])=>!s.line||p.lines.has(s.line))?.[0]||'';
  }
  function setRange(){
    if(s.span===-1)return;
    s.start=s.span?Math.max(0,s.pin-s.span):s.data.frames[0].at;
    s.end=s.span?Math.min(s.data.until,s.pin+s.span):s.data.until;
    s.at=bound(s.pin);
  }
  function label(post){
    return post.status==='occupied'?who(post.pid):esc(names[post.status])+(post.status==='planned'&&post.pid?' · '+who(post.pid):'');
  }
  function buildTrace(){
    s.trace=runs(f=>postAt(f,s.key));
    s.personTrace=s.pid?runs(frame=>{
      if(frame.missing||!frame.people[s.pid])return {status:'unknown'};
      for(const row of frame.layout.values()){
        const p=row.find(x=>x.pid===s.pid && ['planned','occupied'].includes(x.status));
        if(p)return p;
      }
      const status=frame.people[s.pid];
      return {status:status==='onpost'?'unknown':status};
    }):[];
  }
  function timeInput(k,t,title){
    const d=Math.floor(t/daySeconds);
    const offsets=s.data.until>=daySeconds?`<select aria-label="${title}日期" name="${k}Day">${['当日','次日','后日'].slice(0,1+Math.floor(s.data.until/daySeconds)).map((v,i)=>opt(i,v,d)).join('')}</select>`:'';
    return `<div class="rr-field"><span>${title}</span><div>${offsets}<input type="time" step="1" aria-label="${title}" name="${k}" required value="${clock(t)}"></div></div>`;
  }
  function controls(){
    const posts=[...s.data.catalog].filter(([,p])=>!s.line||p.lines.has(s.line));
    const options=posts.map(([id,p])=>opt(id,[...p.lines].join('/')+'线 · '+[...p.labels].join(' → '),s.key)).join('');
    const spans=[[300,'前后 5 分钟'],[900,'前后 15 分钟'],[1800,'前后 30 分钟'],[3600,'前后 60 分钟'],[0,'整个工作日'],[-1,'自定义时段']];
    return `<form class="rr-filters" data-review-form>
      ${timeInput('pin',s.pin,'核查点')}
      <label>查询范围<select name="span">${spans.map(([n,v])=>opt(n,v,s.span)).join('')}</select></label>
      <div class="rr-custom" ${s.span!==-1?'hidden':''}>${timeInput('start',s.start,'开始时间')}${timeInput('end',s.end,'结束时间')}</div>
      <label>线路<select name="line">${opt('','全部线路',s.line)}${s.data.lines.map(l=>opt(l,l+'线',s.line)).join('')}</select></label>
      <label>岗位<select name="post">${options||opt('','暂无岗位','')}</select></label>
      <label>人员（可选）<input name="person" type="search" placeholder="姓名或工号" autocomplete="off" value="${esc(s.query)}"></label>
      <button class="primary" type="submit">查询</button></form>
      <div data-review-message role="alert"></div><div data-review-hits></div>`;
  }
  function showPeople(){
    const box=root().querySelector('[data-review-hits]');
    const q=s.query.trim().toLowerCase();
    if(!q){box.innerHTML='';return;}
    const hits=Object.entries(s.data.names).filter(([pid,n])=>(pid+' '+n).toLowerCase().includes(q));
    box.innerHTML=hits.length?`<div class="rr-hits">${hits.map(([pid,n])=>`<button type="button" class="secondary" data-review-person="${esc(pid)}" aria-pressed="${pid===s.pid}">${esc(n)} · ${esc(pid)}</button>`).join('')}</div>`:'<p class="field-hint">该工作日没有匹配人员</p>';
  }

  function selectionMarkup(){
    return `<div class="rr-player">
        <div class="rr-tools"><div class="rr-stamp" aria-live="polite"></div>
          <div class="rr-skip"><button type="button" class="primary" data-play>按变化播放</button>
          <button type="button" class="secondary" data-step="-1">‹ 上一变化</button>
          <button type="button" class="secondary" data-return>回核查点</button>
          <button type="button" class="secondary" data-step="1">下一变化 ›</button></div>
        </div>
        <input type="range" data-review-slider aria-label="回放时刻" min="${s.start}" max="${s.end}" step="1" value="${s.at}">
        <div class="rr-scale"><span>${display(s.start)}</span><strong>核查点 ${display(s.pin)}</strong><span>${display(s.end)}</span></div>
      </div>
      <div data-review-board></div><div data-review-person-trace></div>
      <div class="rr-duo"><section data-review-trace></section><section data-review-summary></section></div>
      <section class="rr-log" data-review-log></section>`;
  }
  function board(frame){
    if(!frame||frame.missing)return '<p class="rt-warn">此时没有可用快照，站位待核实。</p>';
    const byKey=postAt(frame,s.key);
    const html=[...frame.layout].filter(([id])=>!s.line||s.line===id||byKey.line===id).map(([id,posts])=>
      `<div class="rr-lane"><b class="rr-lid" data-lane="${esc(id)}">${esc(id)}线</b><div class="rr-seats">${posts.map(p=>
        `<button type="button" class="rr-seat" data-review-post="${esc(p.key)}" data-kind="${p.status}" aria-pressed="${p.key===s.key}">
          <span>${esc(p.name)}${p.hold?' · '+esc(p.hold):''}</span><strong>${label(p)}</strong>${p.pid&&p.pid===s.pid?'<small>查询人员</small>':''}</button>`).join('')}</div></div>`).join('');
    const groups=new Map();
    for(const [pid,status] of Object.entries(frame.people)){
      if(status==='onpost')continue;
      const group=pools[status]||'其他';
      if(!groups.has(group))groups.set(group,[]);
      groups.get(group).push(who(pid));
    }
    return (frame.ended?'<p class="field-hint">该工作日已结束</p>':'')+html+(groups.size?
      `<details class="rr-pools" ${s.expanded?'open':''}><summary>人员分区 · ${[...groups].map(([k,v])=>esc(k)+' '+v.length).join('　')}</summary>${[...groups].map(([k,v])=>`<p><b>${esc(k)}</b>　${v.join('、')}</p>`).join('')}</details>`:'');
  }
  function jumpRow(r,person){
    const from=Math.max(s.start,r.at), to=Math.min(s.end,r.end);
    if(to<=from)return '';
    const where=[r.line?r.line+'线':'',r.name].filter(Boolean).map(esc).join(' · ');
    const value=person?(where?(r.status==='planned'?'预排 · ':'')+where:esc(pools[r.status]||'待核实')):label(r);
    const spec=s.data.catalog.get(s.key);
    const changed=spec&&(spec.lines.size>1||spec.labels.size>1);
    const extra=person?'':[changed?where:'',esc(r.hold)].filter(Boolean).join(' · ');
    return `<button type="button" data-seek="${from}" data-to="${to}" class="rr-interval" data-kind="${r.status}">
      <time>${display(from)} – ${display(to)}</time><span><b>${value}</b>${extra?`<small>${extra}</small>`:''}</span>
      <span>${['absent','unknown'].includes(r.status)?'—':duration(to-from)}</span></button>`;
  }
  function summary(){
    const frame=current(s.data.frames,s.pin), post=postAt(frame,s.key);
    const specs=s.data.catalog.get(s.key);
    const heading=post.name || (specs?[...specs.labels].at(-1):'未选择岗位');
    const position=post.line?post.line+'线 · '+heading:heading;
    const segment=current(s.trace,s.pin);
    const index=s.trace.indexOf(segment);
    function neighbor(dir){
      let previous=post.status==='occupied'?post.pid:null;
      for(let n=index+dir;n>=0&&n<s.trace.length;n+=dir){
        const v=s.trace[n];
        if(['absent','unknown'].includes(v.status))return '待核实';
        if(v.status==='occupied'&&v.pid!==previous)return who(v.pid);
        if(v.status!=='occupied')previous=null;
      }
      return '未记录';
    }
    const row=frame?.layout.get(post.line)||[], idx=row.findIndex(p=>p.key===s.key);
    const side=idx>=0?[row[idx-1],row[idx+1]].filter(Boolean).map(p=>esc(p.name)+' '+label(p)).join('、'):'';
    const empty=s.trace.filter(r=>r.status==='empty').reduce((sum,r)=>sum+Math.max(0,Math.min(s.end,r.end)-Math.max(s.start,r.at)),0);
    const missing=s.start<s.data.frames[0].at||s.trace.some(r=>r.status==='unknown'&&r.at<s.end&&r.end>s.start);
    const field=(k,v)=>`<div class="rr-pair"><span>${k}</span><b>${v}</b></div>`;
    const valid=frame&&!frame.missing&&post.name&&post.status!=='unknown';
    const visitors=[...new Set(s.trace.filter(r=>r.status==='occupied'&&r.at<s.end&&r.end>s.start).map(r=>r.pid))];
    root().querySelector('[data-review-trace]').innerHTML=`<h3>岗位追溯 <small>${esc(position)}</small></h3><p class="field-hint">时段内记录 ${visitors.length} 人${visitors.length?' · '+visitors.map(who).join('、'):''}</p>
      <div class="rr-list">${s.trace.map(r=>jumpRow(r,false)).join('')||'<p class="field-hint">无可核对的时间段</p>'}</div>`;
    root().querySelector('[data-review-summary]').innerHTML=`<h3>事件核查 <small>${display(s.pin)}</small></h3>
      <p class="field-hint">${frame&&!frame.missing?'依据 '+display(frame.saved)+' 保存的记录':'暂无对应快照'}</p>`+
      field(esc(position),label(post))+
      field('上一位 / 下一位', valid?neighbor(-1)+' / '+neighbor(1):'待核实')+
      field('同线相邻岗位',side||'—')+field('时段内记录空岗',(empty?duration(empty):'未见空岗')+(missing?' · 部分待核实':''));
    root().querySelector('[data-review-person-trace]').innerHTML=s.pid?
      `<section class="rr-person"><h3>${who(s.pid)} <small>${esc(s.pid)} · 时段内轨迹</small></h3><div class="rr-list">${s.personTrace.map(r=>jumpRow(r,true)).join('')||'暂无轨迹'}</div></section>`:'';
  }

  function logList(){
    const lineIds=new Set(s.trace.filter(r=>r.line&&r.at<=s.end&&r.end>=s.start).map(r=>r.line));
    const visitors=new Set(s.trace.filter(r=>r.status==='occupied'&&r.at<s.end&&r.end>s.start).map(r=>r.pid));
    const filtered=s.data.events.filter(e=>{
      if(e.at<s.start || e.at>s.end)return false;
      if(s.allLogs)return true;
      if(s.pid&&e.people.includes(s.pid))return true;
      if(['forecast_timeout','exception_report'].includes(e.type)&&visitors.has(e.pid))return true;
      if(e.keys.includes(s.key)||e.lines.some(l=>lineIds.has(l)))return true;
      return !e.lines.length && (!e.people.length||e.people.some(pid=>visitors.has(pid)));
    });
    const rows=filtered.map(e=>{
      const origin={automatic:'系统转区',confirmation:'确认餐休',self_recovery:'本人恢复轮岗',adjustment:'人工转区',batch:'批量排岗'};
      const exchange=e.type==='review_exchange';
      const swap=e.mode==='swap'&&e.type==='manual_forecast_complete';
      const op=exchange?'人工互换':swap?(e.people.length===1?'人工补岗':'人工替换'):
        origin[e.origin]||events[e.type]||EVENT_NAME[e.type]||'其他操作';
      const where=e.lines.map(l=>l+'线').join(exchange?' ↔ ':' → ');
      const more=[where,e.post,!swap&&!exchange&&purpose[e.purpose],pools[e.pool]].filter(Boolean).map(esc);
      if(exchange)more.push(e.people.map(who).join(' ↔ '));
      else if(e.pid)more.push(who(e.pid));
      const others=exchange?[]:e.people.filter(pid=>pid!==e.pid);
      if(others.length)more.push('涉及 '+others.map(who).join('、'));
      return `<button type="button" class="rr-event" data-seek="${e.at}"><time>${display(e.at)}</time>
        <span><b>${esc(op)}</b> ${more.join(' · ')}</span><small>${esc(e.actor||'系统')}　›</small></button>`;
    }).join('');
    root().querySelector('[data-review-log]').innerHTML=`<div class="rr-tools"><h3>关联操作 <small>${filtered.length} 条</small></h3>
      <button class="secondary" type="button" data-review-scope>${s.allLogs?'仅看关联记录':'查看时段内全部操作'}</button></div>
      <p class="field-hint">${s.allLogs?'全部线路': '含同线、相关人员及全局操作，超时按原预计线路归类'}</p>
      <div class="rr-list">${rows||'<p class="field-hint">该时段没有匹配的操作记录</p>'}</div>`;
  }
  function seek(t){
    s.at=bound(t);
    header(s.date+'  '+display(s.at));
    const host=root(),frame=current(s.data.frames,s.at);
    const slider=host.querySelector('[data-review-slider]');
    slider.value=s.at;slider.setAttribute('aria-valuetext',display(s.at));
    host.querySelector('.rr-stamp').innerHTML=`<strong>${display(s.at)}</strong> <span>${!frame||frame.missing?'暂无可用快照':'最近快照 '+display(frame.saved)}</span>`;
    host.querySelector('[data-return]').disabled=s.at===s.pin;
    host.querySelector('[data-play]').disabled=!s.data.changes.some(t=>t>s.start&&t<=s.end);
    for(const btn of host.querySelectorAll('[data-step]')){
      const sign=Number(btn.dataset.step);
      const times=s.data.changes;
      const next=sign===1?times.find(v=>v>s.at&&v<=s.end):times.findLast(v=>v<s.at&&v>=s.start);
      btn.disabled=next===undefined;
      btn.dataset.seek=next??'';
    }
    host.querySelector('[data-review-board]').innerHTML=board(frame);
    for(const el of host.querySelectorAll('.rr-list [data-seek]')){
      const a=Number(el.dataset.seek),b=Number(el.dataset.to);
      const match=Number.isFinite(b)?a<=s.at&&s.at<b:a===s.at;
      el.setAttribute('aria-current',String(match));
    }
  }
  function paint(){
    if(!root())return;
    pause();
    buildTrace();
    const body=root().querySelector('[data-review-body]');
    body.innerHTML=s.data.warnings.map(v=>`<p class="rt-warn">${esc(v)}</p>`).join('')+controls()+selectionMarkup();
    showPeople();summary();logList();seek(s.at);
  }
  function applyForm(form,change){
    const msg=root().querySelector('[data-review-message]');
    const read=k=>{
      const time=form.elements[k].value.match(/^([01]\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?$/);
      if(!time)return NaN;
      return Number(time[1])*3600+Number(time[2])*60+Number(time[3]||0)+Number(form.elements[k+'Day']?.value||0)*daySeconds;
    };
    const span=Number(form.elements.span.value);
    let pin=read('pin'),start=read('start'),end=read('end');
    if(span===-1){
      if(!Number.isFinite(start+end)||start>=end){msg.textContent='结束时间必须晚于开始时间，跨夜请选择次日。';return;}
      if(start>s.data.until){msg.textContent='开始时间已超出记录范围。';return;}
      if(pin<start||pin>end)pin=start;
      end=Math.min(s.data.until,end);
    }
    if(!Number.isFinite(pin)||pin>s.data.until){msg.textContent='核查点超出记录范围，最晚可以查看 '+display(s.data.until)+'。';return;}
    const old=s.line,previousPerson=s.pid;
    s.span=span;s.pin=s.at=pin;s.start=start;s.end=end;s.line=form.elements.line.value;
    s.query=form.elements.person.value.trim();
    const q=s.query.toLowerCase();
    const hits=q?Object.entries(s.data.names).filter(([pid,n])=>(pid+' '+n).toLowerCase().includes(q)):[];
    s.pid=hits.find(([pid])=>pid===s.query)?.[0]||(hits.length===1?hits[0][0]:'');
    s.key=old!==s.line||s.pid&&s.pid!==previousPerson&&change==='search'?choosePost():form.elements.post.value;
    setRange();paint();
  }
  function content(){
    if(!root())return;
    header(s.date);
    const host=root().querySelector('[data-review-body]');
    if(s.loading)host.innerHTML='<p role="status">正在读取当日记录…</p>';
    else if(s.error)host.innerHTML=`<p role="alert" class="rt-warn">${esc(s.error)}</p>`;
    else if(!s.data?.frames.length)host.innerHTML='<p class="field-hint">此工作日没有保存运行快照，无法还原站位。可在操作日志中核对已有记录。</p>';
    else paint();
  }
  async function load(date,line=''){
    if(!date||!me?.capabilities.can_records||!root())return;
    pause();
    const generation=++s.generation;
    const jump=s.jump;s.jump=null;
    const keep=s.date===date&&s.data?.frames.length&&!line&&!jump;
    s.loading=true;s.error='';s.date=date;content();
    try{
      const raw=await rtApi('/api/rotation-board/review?date='+encodeURIComponent(date),{timeoutMs:30000,cache:'no-store'});
      if(generation!==s.generation||!root())return;
      s.data=prepare(raw);
      if(s.data.frames.length){
        if(!keep){
          const first=s.data.frames[0], last=s.data.frames.at(-1);
          s.pin=last.ended?Math.max(first.at,last.at-1):s.data.until;
          s.line=line;s.span=900;s.query=s.pid='';s.expanded=s.allLogs=false;
          s.key=choosePost();
        }else {
          s.pin=Math.min(s.pin,s.data.until);
          if(!s.data.catalog.has(s.key))s.key=choosePost();
          if(s.span===-1&&s.end>s.data.until)s.span=900;
        }
        if(jump){
          s.pin=Math.min(s.data.until,jump.at);
          s.pid=jump.pid&&s.data.names[jump.pid]?jump.pid:'';
          s.query=s.pid;
          if(!s.data.lines.includes(s.line))s.line='';
          s.key=s.data.catalog.has(jump.key)?jump.key:choosePost();
        }
        setRange();s.at=s.pin;
      }
    }catch(e){
      if(generation===s.generation){s.error=e.message;s.data=null;}
    }finally{
      if(generation===s.generation){s.loading=false;content();}
    }
  }
  function nav(){
    const analytics=rotationAnalytics.active();
    return `<div class="rr-view-nav" aria-label="轮岗记录"><button type="button" class="${s.active||analytics?'secondary':'primary'}" data-review-view="records">轮岗记录</button>
      <button type="button" class="${s.active?'primary':'secondary'}" data-review-view="review">轮岗复盘</button>
      <button type="button" class="${analytics?'primary':'secondary'}" data-review-view="analytics">数据分析</button></div>`;
  }
  function panel(){
    return `<section class="panel rr-panel" data-review-root>
      <div class="rr-tools"><div><h2>现场核查 <small>历史只读</small></h2><p class="field-hint">按工作日查询系统记录，预排不计在岗。保存时间与现场交接时间可能不同。</p></div>
      <div class="rr-review-date"><input type="date" aria-label="轮岗工作日" data-review-date value="${esc(s.date||RT.data.clock.date)}"><button type="button" class="secondary" data-review-reload>刷新记录</button></div></div>
      <div data-review-body></div></section>`;
  }
  function bind(){
    for(const btn of $app.querySelectorAll('[data-review-view]'))btn.onclick=()=>{
      const active=btn.dataset.reviewView==='review';
      const analytics=btn.dataset.reviewView==='analytics';
      if(active===s.active&&analytics===rotationAnalytics.active())return;
      rotationAnalytics.select(analytics);
      ++s.generation;s.active=active;
      if(!active){pause();s.data=null;s.loading=false;root()?.remove();}
      void openRotationRecords();
    };
    const host=root();
    if(!host)return;
    if(!document.getElementById('rtReviewClock')){
      const clock=document.createElement('div');
      clock.id='rtReviewClock';
      document.getElementById('rtClock').before(clock);
    }
    host.onsubmit=e=>{e.preventDefault();applyForm(e.target,'search');};
    host.oninput=e=>{
      if(e.target.matches('[data-review-slider]')){pause();seek(Number(e.target.value));}
      if(e.target.name==='person'){
        s.query=e.target.value;s.pid='';showPeople();
      }
    };
    host.onchange=e=>{
      const el=e.target;
      if(el.matches('[data-review-date]')){
        if(el.value)void load(el.value);else el.value=s.date;
      }
      if(el.name==='span'&&el.value==='-1'){host.querySelector('.rr-custom').hidden=false;return;}
      if(['span','line','post'].includes(el.name))applyForm(el.form,el.name);
    };
    host.addEventListener('toggle',e=>{if(e.target.matches('.rr-pools')&&e.target.isConnected)s.expanded=e.target.open;},true);
    host.onclick=e=>{
      const b=e.target.closest('button');
      if(!b||b.disabled)return;
      if(b.hasAttribute('data-review-reload')){void load(host.querySelector('[data-review-date]').value);return;}
      if(!s.data)return;
      const d=b.dataset;
      if(d.play!==undefined){togglePlay();return;}
      pause();
      if(d.seek!==undefined)seek(Number(d.seek));
      if(d.return!==undefined)seek(s.pin);
      if(d.reviewPost!==undefined){
        s.key=d.reviewPost;
        if(s.line&&!s.data.catalog.get(s.key).lines.has(s.line))s.line='';
        paint();
      }
      if(d.reviewPerson!==undefined){
        s.pid=d.reviewPerson;s.query=s.pid;s.line='';
        const seat=[...current(s.data.frames,s.at)?.layout.values()||[]].flat().find(p=>p.pid===s.pid&&p.status==='occupied');
        if(seat)s.key=seat.key;
        paint();
      }
      if(d.reviewScope!==undefined){s.allLogs=!s.allLogs;logList();seek(s.at);}
    };
    void load(s.date||RT.data.clock.date,s.initialLine||'');
    s.initialLine='';
  }
  function openLine(line){
    if(!me?.capabilities.can_records)return;
    rotationAnalytics.select(false);
    s.active=true;s.date=RT.data.clock.date;s.initialLine=line;
  }
  function jumpTo(item){
    if(!me?.capabilities.can_records)return;
    rotationAnalytics.select(false);
    s.active=true;s.date=item.date;s.jump=item;s.initialLine=item.line||'';
    void openRotationRecords();
  }
  function revoke(){
    pause();
    ++s.generation;
    Object.assign(s,{active:false,data:null,trace:[],personTrace:[],pid:'',query:'',key:'',line:'',loading:false});
    root()?.remove();
  }
  return {nav,panel,bind,openLine,jumpTo,revoke,active:()=>s.active};
})();
