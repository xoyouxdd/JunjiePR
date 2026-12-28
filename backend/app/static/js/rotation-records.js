'use strict';

const EVENT_NAME = {
  roster_import:'导入班表',config_save:'保存轮岗设置',contacts_save:'保存通讯录',
  draft_generate:'生成预排',draft_regenerate:'重新生成预排',draft_reopen:'重新开班',draft_discard:'撤销预排',draft_list:'调整预排名单',draft_close:'调整预排闭园时间',
  manual_swap:'人员换岗',manual_forecast_complete:'现场安排上岗',pool_move:'移入人员池',shift_edit:'调整班次',
  timeout_case_open:'异常个案开启',timeout_case_resolved:'异常个案处理完成',
  sort_time:'调整表头时间',mode101_start:'开启 101',mode101_end:'结束 101',mode101_swap:'101 换人',mode101_target:'调整 101 接替岗',
  request_out:'申请出圈',request_sick:'申请病假',cancel_pending_away:'取消等待接替出圈',cancel_pending_sick:'取消等待接替休病假',cancel_fixed_absence:'取消固定出圈',post_schedule:'设置加撤岗时间',line_change:'调整线路状态',
  plan_place:'安排预排岗位',draft_person:'调整预排人员',draft_swap_people:'预排人员换岗',draft_swap_posts:'预排岗位互换',
  draft_set:'调整预排站位',draft_role:'修改预排角色',draft_post:'调整预排岗位',draft_rename_post:'预排岗位改名',
  post_transfer:'跨线移岗',draft_post_transfer:'预排跨线移岗',post_create:'新建岗位',post_delete:'删除岗位',draft_post_create:'预排新建岗位',draft_post_delete:'预排删除岗位',
  batch_check_in:'班前签到',correct_check_in:'补记已到',
  draft_fill_spares: '补齐备用岗位',draft_line:'预排线路启停',opening_tr:'指定早班 TR',opening_op:'调整早班 OP / TR',
  workflow_checkpoint:'操作恢复点',workflow_restore:'恢复线路上一步',rename_post:'岗位改名',hold101:'101定岗',resume101:'取消101定岗',delete_day_note:'删除当日备注',exception_report:'异常处理原因',forecast_timeout:'上岗超时',task_timeout:'任务超时',task_transfer:'任务转接',task_refresh:'任务刷新',
  force_place:'强制安排上岗',entry_group:'整组上岗',entry_ready:'本人确认到位',entry_solo:'调整单人上岗',entry_adjust:'调整协同组合',entry_return:'本人到场重新领取安排',
  post_hold:'设置持续定岗',post_resume:'结束定岗', publish: '发布', crew_start: '开园上岗', push: '推岗进线', push7: '推 7 点', chain_out: '推下班/推出圈', pushed_off: '下线', pushed_out: '被推出',
  arrive: '去休息', arrive_done: '去休息后下班', arrive_away: '去休息后转暂离', depart: '去轮岗', undo_arrive: '撤回去休息', away: '暂离/出圈', back: '回池',
  initial_rest:'班次开始自动休息', reassign: '改派', leave: '离岗', flag: '标记', move:'现场人员调整',post_order:'岗位顺序调整',post_schedule_close:'计划撤岗',post_open: '开岗', post_close: '撤岗', line_on: '启用线', line_off: '停用线', set_close: '改闭园时间',
  fix_undo_depart: '更正：撤销出发', fix_remove: '更正：移出岗位', fix_place: '更正：放入岗位', add_person: '临时加人', shift_end: '下班', shift_end_onpost: '在岗到点下班',
  shift_end_unconfirmed: '未到大屏确认即下班', park_close: '闭园', absence_missed: '错过出圈', assign_cleared: '去向作废', target_gone: '替换对象已离开',
  push7_substitute: '补选推 7 点', day_end: '当天收尾',
};

function detailText(item) {
  const d = item.detail || {};
  const parts = [];
  if (d.reason) parts.push(d.reason);
  if (item.type === 'pushed_off' || item.type === 'pushed_out') {
    const outcome = {walkback:'回休息室确认', done:'结束当日轮岗', away:'出圈'}[d.outcome];
    if (outcome) parts.push(outcome);
  }
  if (d.kind==='meal'||d.kind==='rest') parts.push(d.kind==='meal'?'吃饭':'休息');
  if (d.why) parts.push(d.why);
  if (d.line && item.type === 'depart') parts.push(`去 ${d.line}`);
  if (d.close) parts.push(`闭园 ${d.close}`);
  if (d.flag) parts.push(`${d.on ? '标记' : '取消'}${d.flag}`);
  if(item.type==='force_place'&&d.previous)parts.push(`${({meal:'吃饭',meal_rest:'饭后休息',rest:'休息'})[d.previous.kind]||'休息'}中断，剩余 ${Math.ceil(d.previous.remaining||0)} 分钟${d.replaced?'，原人员下线待确认休息':''}`);
  if(item.type==='post_order'&&d.target_line)parts.push(`跨线至 ${d.target_line}`);
  if(item.type==='draft_post_transfer')parts.push(d.fromLine+' 第'+d.fromPosition+'岗 → '+d.toLine+' 第'+d.toPosition+'岗');
  if(item.type==='post_transfer'){
    parts.push(`${d.fromLine} 第${d.fromPosition}岗 → ${d.toLine} 第${d.toPosition}岗`);
    if(d.targetActive===false)parts.push('目标线路未开线');
    const status={wait_line:'待开线',scheduled:`${d.openAt} 待加岗`,expired:'加岗已过时',opening:'待人员补岗',closing:'已到撤岗时间',closed:'保留撤岗状态'}[d.postStatus];
    const worker={carried:'人员随岗迁移，保留计时',reserved:'保留人员预排',unassigned:'解除原岗位预排',pending:'人员转待确定休息',done:'人员结束当日轮岗'}[d.workerOutcome];
    if(status)parts.push(status);
    if(worker||(!d.postStatus&&d.preservedClocks))parts.push(worker||'人员随岗迁移，保留计时');
  }
  if(item.type==='post_order'&&d.mode)parts.push(d.mode==='posts'?'只交换岗位':d.mode==='with_people'?'岗位和人员一起交换':'调整岗位顺序');
  if(item.type==='draft_fill_spares')parts.push(Object.entries(d.added||{}).map(([line,count])=>`${line}线新增${count}个备用岗位`).join('，'));
  if(item.type==='draft_line')parts.push(d.active?'启用预排线路':'停用预排线路');
  if(item.type==='entry_group')parts.push(`${d.participants?.length||0}人整组执行`);
  if(item.type==='pool_move'){
    const pool={rest:'休息区',pending:'待确定休息',meal:'吃饭区',away:'圈外',sick:'病假',done:'下班'};
    if(d.pool)parts.push('移至'+(pool[d.pool]||STATE_NAME[d.pool]||d.pool));
    if(Number.isFinite(d.remaining))parts.push('剩余 '+d.remaining+' 分钟');
  }
  if(item.type==='batch_check_in'||item.type==='correct_check_in'){
    if(Number.isFinite(d.start))parts.push(recordTime(d.start)+' 班');
  }
  if(item.type==='shift_edit'&&Array.isArray(d.before)&&Array.isArray(d.after)){
    parts.push(d.before.map(recordTime).join('–')+' → '+d.after.map(recordTime).join('–'));
  }
  if(item.type==='sort_time'&&Number.isFinite(d.after))parts.push(recordTime(d.before)+' → '+recordTime(d.after));
  if(['rename_post','draft_rename_post'].includes(item.type)&&d.from&&d.to)parts.push(d.from+' → '+d.to);
  if(item.type==='roster_import'){
    parts.push((d.scope==='week'?'周表':'日表')+' · '+[d.start_date,d.end_date!==d.start_date&&d.end_date].filter(Boolean).join(' 至 '));
    parts.push(d.people_count+' 人，'+d.entry_count+' 条班次记录');
    if(d.temporary_created)parts.push('新增临时账号 '+d.temporary_created+' 个');
    if(d.skipped_count)parts.push('跳过 '+d.skipped_count+' 人');
  }
  if(item.type==='config_save'){
    if(d.screenTicker)parts.push(`大屏备注保留 ${d.screenTicker.minutes} 分钟，每轮滚动 ${d.screenTicker.seconds} 秒`);
    if(d.setting_keys?.length){
      const labels=Object.fromEntries(SETTING_LABELS);
      parts.push(d.setting_keys.map(key=>labels[key]||key).join('、'));
    }
    if(d.line_count!=null)parts.push(d.line_count+' 条线路，'+d.post_count+' 个岗位');
    if('late_shifts' in d)parts.push(d.late_shifts?'晚班开班 '+d.late_shifts.map(sec=>recordTime(sec/60)).join('、'):'晚班开班恢复默认');
  }
  if(item.type==='contacts_save')parts.push(d.contact_count+' 位联系人，置顶 '+d.pinned_count+' 位');
  if(item.type==='draft_reopen'||item.type==='draft_regenerate'){
    const previous={draft:'未发布的预排',live:'运行中的轮岗',ended:'已收班的轮岗'}[d.previous_status];
    if(previous)parts.push('此前为'+previous);
  }
  if(item.type==='draft_close'&&d.after)parts.push([d.before,d.after].filter(Boolean).join(' → '));
  if(item.type==='opening_op'||item.type==='opening_tr')parts.push((d.before||'未标记')+' → '+(d.duty||'未标记'));
  if(item.type==='draft_role'){
    const roles={rotation:'轮岗',op:'OP',excluded:'不轮岗'};
    parts.push([roles[d.before],roles[d.after]].filter(Boolean).join(' → '));
  }
  if(item.type==='draft_person'){
    const adjustment={sick:'预排病假',away:'预排出圈',back:'恢复可安排'};
    if(d.operation==='shift'&&Number.isFinite(d.start)&&Number.isFinite(d.end)){
      const before=Array.isArray(d.before)?d.before.map(recordTime).join('–')+' → ':'';
      parts.push(before+[d.start,d.end].map(recordTime).join('–'));
    }else if(d.operation==='pool')parts.push('预排移入'+({pending:'待确定休息',meal:'吃饭区',rest:'休息区',away:'圈外人员',other:'其他人员'}[d.pool]||'人员池'));
    else if(adjustment[d.operation])parts.push(adjustment[d.operation]);
  }
  if(item.type==='draft_set'||(item.type==='draft_swap_people'&&'after' in d)){
    if('after' in d)parts.push((d.before||'空岗')+' → '+(d.after||'空岗'));
  }else if(d.source&&d.target&&item.type.startsWith('draft_swap')){
    if(d.swapMode)parts.push(d.swapMode==='posts'?'只交换岗位':'连人带岗');
    parts.push((d.source_label||d.source)+' ↔ '+(d.target_label||d.target));
  }
  if(item.type==='draft_list'&&Array.isArray(d.after)){
    const label=d.kind==='push7'?'推 7 点':'送失物';
    parts.push(label+' · '+(d.before||[]).length+' 人 → '+d.after.length+' 人');
    const added=d.after.filter(no=>!d.before?.includes(no)),removed=(d.before||[]).filter(no=>!d.after.includes(no));
    if(added.length)parts.push('加入 '+added.join('、'));
    if(removed.length)parts.push('移出 '+removed.join('、'));
  }
  if(item.type==='manual_swap'&&d.fromLine)parts.push('从 '+[d.fromLine,d.fromPost].filter(Boolean).join(' · '));
  if(item.type==='line_change')parts.push(d.active?'启用':'停用');
  if((item.type==='post_schedule'||item.type==='post_create')&&typeof d.open==='boolean'){
    if(Number.isFinite(d.cancelled_open_at))parts.push('取消待加岗 · 原定 '+recordTime(d.cancelled_open_at));
    else if(Number.isFinite(d.cancelled_close_at))parts.push('取消待撤岗 · 原定 '+recordTime(d.cancelled_close_at));
    else parts.push((d.open?'安排加岗':'安排撤岗')+(Number.isFinite(d.effective_at)?' · '+recordTime(d.effective_at):''));
  }
  if(item.type==='mode101_target')parts.push(d.target===null?'标记为待下线':d.target_name?'标记应到岗位：'+d.target_name:'修改应到岗位标记');
  if(item.type==='forecast_timeout')parts.push('到截止时间仍未确认上岗');
  if(item.type==='post_close'){
    const outcome={pending:'下线，待确认休息',done:'结束轮岗',sick:'进入病假区',away:'出圈',notyet:'等待班次开始',empty:'空岗撤销'}[d.workerOutcome];
    if(outcome)parts.push(outcome);
    else if(d.mode==='rest'&&!d.workerOutcome)parts.push('原岗人员进入休息区');
  }
  if(item.type==='initial_rest'&&Number.isFinite(d.until))parts.push('休息至 '+recordTime(d.until));
  return parts.join('，');
}


const recordSections={events:'当日流水',posts:'岗位交接',accounts:'账号操作',exceptions:'异常名单',history:'人员轨迹'};
const exceptionStatus={pending:'待处理',reported:'已汇报待处理',self_resolved:'本人已恢复',manager_resolved:'现场已处理',unknown:'处理结果未记录'};
const recordPageSize=30;
const recordPage={
  host:null,section:'events',day:'',followWorkday:true,filter:null,status:'',picker:null,request:null,choices:[],pendingRead:null,
  starts:[null],next:null,items:[],loading:false,error:'',total:null,peopleCount:null,
};

function recordTime(minute){
  if(!Number.isFinite(minute))return '未记录';
  const seconds=Math.round(minute*60),days=Math.floor(seconds/86400);
  const time=[Math.floor(seconds/3600)%24,Math.floor(seconds/60)%60];
  if(seconds%60)time.push(seconds%60);
  return (days===1?'次日 ':days>1?'第 '+(days+1)+' 天 ':'')+time.map(n=>String(n).padStart(2,'0')).join(':');
}
function recordHistoryActive(){
  return tab==='records'&&recordPage.section==='history'&&Boolean(recordPage.host?.isConnected);
}
function renderRecordHistory(){
  if(!recordHistoryActive())return;
  const content=recordPage.host.querySelector('[data-record-history]');
  if(!content)return;
  content.innerHTML=historyView();
  historyBind();
}
function stopRecordRead(){
  recordPage.request?.abort();
  recordPage.request=null;
  recordPage.picker?.dispose();
  recordPage.picker=null;
  if(recordPage.section==='history')historyLeave();
}
function leaveRotationRecords(){
  if(!recordPage.host)return;
  stopRecordRead();
  recordPage.host=null;
  recordPage.items=[];
}
function mountRotationRecords(host){
  recordPage.host=host;
  const workday=RT.data.day?.date||RT.data.clock.date;
  if(recordPage.followWorkday&&recordPage.day!==workday){recordPage.day=workday;recordPage.filter=null;}
  renderRecordSection();
}
function renderRecordSection(){
  const R=recordPage,isHistory=R.section==='history',account=R.section==='accounts',exceptions=R.section==='exceptions';
  const picker=isHistory||R.section==='posts'?'':recordPickerView({id:'recordFilter',label:account?'操作人':exceptions?'异常人员':'涉及人员',selected:R.filter,
    placeholder:account?'输入操作人姓名或账号':'输入员工姓名或工号'});
  R.host.innerHTML=`<section class="rr-header">
    <div class="rr-title"><h1>轮岗记录</h1>${isHistory?'':`<div class="rr-date">${account?'':`<label>工作日<input type="date" id="logDate" value="${esc(R.day)}"></label>`}<button type="button" class="secondary" id="logLoad">刷新记录</button></div>`}</div>
    <nav class="rr-nav" aria-label="记录分类">${Object.entries(recordSections).map(([key,label])=>`<button type="button" data-record-section="${key}" ${R.section===key?'aria-current="page"':''}>${label}</button>`).join('')}</nav>
  </section>
  ${isHistory?'<div data-record-history></div>':`<section class="rr-body"><div class="rr-toolbar">${picker}${exceptions?`<label class="rr-status">处理状态<select data-record-status><option value="">全部状态</option>${Object.entries(exceptionStatus).map(([key,label])=>`<option value="${key}" ${R.status===key?'selected':''}>${label}</option>`).join('')}</select></label>`:''}</div><div data-record-result></div></section>`}`;
  R.host.querySelectorAll('[data-record-section]').forEach(button=>{
    button.onclick=()=>{
      if(R.section===button.dataset.recordSection)return;
      stopRecordRead();R.section=button.dataset.recordSection;R.filter=null;R.status='';
      renderRecordSection();
    };
  });
  if(isHistory){renderRecordHistory();return;}
  if(R.section==='posts'){mountPostHistory(R);return;}
  R.picker=bindRecordPicker(R.host.querySelector('#recordFilterPicker'),{
    search:async(q,signal)=>{
      if(account)return recordActorChoices('',q,signal);
      if(!exceptions)return recordPersonChoices({start:R.day,end:R.day},q,signal);
      await R.pendingRead;
      const key=q.toLowerCase(),alias=q.replace(/^0(\d{7})$/,'$1');
      return R.choices.filter(p=>p.name.toLowerCase().includes(key)||p.pid.includes(alias)).slice(0,12)
        .map(p=>({pid:p.pid,name:p.name,meta:p.pid}));
    },
    onSelect:row=>{R.filter=row;loadRecordPage();},onClear:()=>{R.filter=null;loadRecordPage();},
  });
  R.host.querySelector('#recordFilter').addEventListener('keydown',event=>{
    if(event.key==='Enter'&&!event.isComposing&&!event.target.readOnly){event.preventDefault();void R.picker.submit();}
  });
  const dateInput=R.host.querySelector('#logDate');
  if(dateInput)dateInput.onchange=event=>{
    if(!event.target.value){event.target.value=R.day;return;}
    stopRecordRead();R.day=event.target.value;R.followWorkday=R.day===(RT.data.day?.date||RT.data.clock.date);
    R.filter=null;renderRecordSection();
  };
  R.host.querySelector('#logLoad').onclick=()=>loadRecordPage();
  if(exceptions)R.host.querySelector('[data-record-status]').onchange=event=>{R.status=event.target.value;loadRecordPage();};
  void loadRecordPage();
}
// WebKit can expose a valid time string while valueAsNumber is NaN.
function postInputMinutes(value){
  const [hours,minutes,seconds=0]=value.split(':').map(Number);
  return hours*60+minutes+seconds/60;
}
function postClock(minutes){
  const seconds=Math.round(minutes*60);
  const parts=[Math.floor(seconds/3600),Math.floor(seconds/60)%60,seconds%60];
  return parts.map(n=>String(n).padStart(2,'0')).join(':');
}

function postCells(row,asOf){
  const finish=row.ongoing?asOf:row.end;
  const duration=row.known&&finish!=null?postClock(finish-row.start):'未知';
  const entry=(row.renamed?'更名 ':row.known?'':'记录起 ')+postClock(row.start);
  let leave=row.ongoing?'在岗中':'离岗未知';
  if(row.end!=null)leave=(row.renamedEnd?'更名 ':'')+postClock(row.end);
  if(row.instant)leave='同秒转出';
  return [row.name,entry,leave,duration];
}

function mountPostHistory(R){
  const form=R.host.querySelector('.rr-toolbar');
  const result=R.host.querySelector('[data-record-result]');
  const date=R.host.querySelector('#logDate');
  const load=R.host.querySelector('#logLoad');
  load.textContent='查询交接';
  date.required=true;
  form.classList.add('rr-post-filters');
  form.innerHTML=`
    <label>线路<select data-line></select></label>
    <label>查询方式<select data-mode><option value="range">按时段</option><option value="point">按时点</option></select></label>
    <label><span data-caption>开始时间</span><input type="time" step="1" data-start></label>
    <label data-end-field>结束时间<input type="time" step="1" data-end></label>
    <button type="button" class="secondary" data-clear>全天</button>
    <button type="button" class="primary" data-export disabled>导出 PDF</button>
    <details data-choices><summary>全部岗位</summary><button type="button" class="secondary" data-all>全部岗位</button><div data-options></div></details>
    <p class="field-hint">第一岗点击上岗后，系统会更新沿线岗位。时间按系统生效记录显示，现场走动和交接会有时间差。时长按本次完整在岗时间计算，更名时分段。</p>`;
  const field=name=>form.querySelector('[data-'+name+']');
  const line=field('line'), mode=field('mode'), start=field('start'), end=field('end');
  const download=field('export'), choices=field('choices'), options=field('options');
  let data=null, report=null;
  const selected=new Set();
  const label=row=>row.line+' · '+row.post;
  const compare=(a,b)=>a.localeCompare(b,'zh-CN',{numeric:true});
  function updatePosts(){
    const labels=[...new Set(data.rows.filter(row=>!line.value||row.line===line.value).map(label))].sort(compare);
    for(const value of selected)if(!labels.includes(value))selected.delete(value);
    options.innerHTML=labels.map(value=>`<label><input type="checkbox" value="${esc(value)}" ${selected.has(value)?'checked':''}>${esc(value)}</label>`).join('');
    choices.hidden=!labels.length;
    display();
  }
  function display(){
    const point=mode.value==='point';
    field('caption').textContent=point?'查询时间':'开始时间';
    field('end-field').hidden=point;
    choices.querySelector('summary').textContent=selected.size?[...selected].join('、'):'全部岗位（可多选）';
    download.disabled=true;
    report=null;
    if(!data)return;
    const from=start.value?postInputMinutes(start.value):0;
    const until=point?from:end.value?postInputMinutes(end.value):Infinity;
    if(point&&!start.value){result.textContent='请输入要查询的具体时间';return;}
    if(!point&&from>=until){result.textContent='结束时间需晚于开始时间';return;}
    const groups=new Map();
    for(const row of data.rows){
      if(line.value&&line.value!==row.line)continue;
      const name=label(row);
      if(selected.size&&!selected.has(name))continue;
      if(row.start>until||row.cutoff<=from)continue;
      if(row.instant){
        if(point||row.start<from)continue;
      }else{
        const lastSeen=row.ongoing?data.asOf:row.lastSeen;
        if(row.end!=null?row.end<=from:lastSeen<from)continue;
      }
      if(!groups.has(name))groups.set(name,[]);
      groups.get(name).push(row);
    }
    const warning=data.incomplete?'部分记录缺失、时间回退或日志与快照不一致，请核实。':'';
    const range=point?postClock(from):[start.value||'当天开始',end.value||'当天结束'].join(' 至 ');
    const title=R.day+'  '+range+(data.asOf==null?'':' · 查询至 '+postClock(data.asOf));
    const sections=[...groups].sort(([a],[b])=>compare(a,b)).map(([name,rows])=>({
      name,rows:rows.map(row=>({pid:row.pid,cells:postCells(row,data.asOf)}))
    }));
    const headers=['在岗人员','接岗','推出 / 离岗','在岗时长'];
    const tables=sections.map(section=>{
      const body=section.rows.map(({pid,cells})=>`<tr>${cells.map((value,index)=>
        `<td>${esc(value)}${index===0?`<small>${esc(pid)}</small>`:''}</td>`).join('')}</tr>`).join('');
      return `<section><h3>${esc(section.name)}</h3><table class="rr-post-table"><thead><tr>${headers.map(h=>`<th>${h}</th>`).join('')}</tr></thead><tbody>${body}</tbody></table></section>`;
    }).join('');
    const empty=data.rows.length?'所选范围内暂无交接记录':'当天暂无岗位快照';
    result.innerHTML=`${warning?`<p role="alert">${warning}</p>`:''}
      <p class="field-hint">${esc(title)} · ${point?'交接时刻显示接班人':'含开始时已在岗和结束时接岗人员，同秒转出不计在岗'}</p>
      <div class="rr-post-groups">${tables||`<p>${empty}</p>`}</div>`;
    report={title,sections,headers,warning};
    download.disabled=!sections.length;
  }
  function reset(){
    data=report=null;
    download.disabled=choices.hidden=line.disabled=true;
    selected.clear();
    options.replaceChildren();
    line.replaceChildren(new Option('全部线路',''));
    result.textContent='选择工作日后点击「查询交接」，即可筛选线路、岗位和时段。';
  }
  reset();
  date.onchange=()=>{
    stopRecordRead();
    load.disabled=false;
    if(!date.value)date.value=R.day;
    R.day=date.value;
    R.followWorkday=false;
    reset();
  };
  load.onclick=async()=>{
    if(!date.reportValidity())return;
    const controller=new AbortController();
    R.request=controller;
    load.disabled=download.disabled=line.disabled=choices.hidden=true;
    data=report=null;
    result.textContent='正在读取当日交接记录…';
    try{
      const records=await rtApi('/api/rotation-board/records/posts?date='+encodeURIComponent(date.value),
        {signal:controller.signal,preserveBoardOnForbidden:true,timeoutMs:35000});
      if(R.request!==controller)return;
      data=records;
      const current=line.value;
      const lines=[...new Set(data.rows.map(row=>row.line))].sort(compare);
      line.replaceChildren(new Option('全部线路',''),...lines.map(value=>new Option(value,value)));
      if(lines.includes(current))line.value=current;
      line.disabled=false;
      updatePosts();
    }catch(error){
      if(R.request===controller)result.textContent=error.message;
    }finally{
      if(R.request===controller){R.request=null;load.disabled=false;}
    }
  };
  line.onchange=updatePosts;
  options.onchange=event=>{
    const input=event.target;
    if(input.checked)selected.add(input.value);
    else selected.delete(input.value);
    display();
  };
  field('all').onclick=()=>{selected.clear();updatePosts();};
  mode.onchange=start.onchange=end.onchange=display;
  start.oninput=end.oninput=display;
  field('clear').onclick=()=>{mode.value='range';start.value=end.value='';display();};
  download.onclick=async()=>{
    const current=report;
    download.disabled=true;
    try{
      await loadRotationRecordAsset('rotation-post-pdf.js');
      if(current===report&&form.isConnected)await downloadPostPdf(current,R.day,()=>current===report&&form.isConnected);
    }catch(error){
      toast('PDF 导出失败，请重试',true);
    }finally{
      if(current===report)download.disabled=false;
    }
  };
}

function loadRecordPage(starts=[null]){
  recordPage.pendingRead=readRecordPage(starts);
  return recordPage.pendingRead;
}
async function readRecordPage(starts){
  const R=recordPage;
  R.request?.abort();
  const controller=new AbortController(),exceptions=R.section==='exceptions',accounts=R.section==='accounts';
  R.request=controller;R.starts=starts;R.next=null;R.items=[];R.total=null;R.peopleCount=null;R.loading=true;R.error='';
  renderRecordResults();
  const query=new URLSearchParams({limit:String(recordPageSize)});
  if(!accounts)query.set('date',R.day);
  if(exceptions){query.set('group_people','true');R.choices=[];}
  if(!exceptions)query.set('scope',accounts?'account':'all');
  if(R.filter)query.set(accounts?'actor_key':'employee_no',R.filter.pid);
  if(exceptions&&R.status)query.set('status',R.status);
  const cursor=starts.at(-1);
  if(cursor!=null)query.set(exceptions?'offset':'before_id',cursor);
  try{
    const result=await rtApi('/api/rotation-board/records/'+(exceptions?'exceptions':'events')+'?'+query,{signal:controller.signal,preserveBoardOnForbidden:true});
    if(R.request!==controller)return;
    R.items=result.items;R.next=exceptions?result.next_offset:result.next_before_id;
    R.choices=result.choices||[];
    R.total=result.total??null;R.peopleCount=result.people_count??null;
  }catch(error){
    if(R.request!==controller||controller.signal.aborted)return;
    R.error=error.message;
  }finally{
    if(R.request===controller){R.request=null;R.loading=false;renderRecordResults();}
  }
}

function recordEmployee(item){
  const labels=item.identity_labels?.length?item.identity_labels:item.temporary?['临时']:[];
  const name=item.name||item.employee_no;
  if(!name)return '';
  const shown=name+labels.map(label=>'（'+label+'）').join('');
  return '<strong>'+esc(shown)+'</strong>'+(item.employee_no&&item.employee_no!==name?'<small>'+esc(item.employee_no)+'</small>':'');
}
function recordActor(item){
  const name=item.actor||item.actor_no||(item.actor_type==='system'?'系统':'未记录');
  return '<strong>'+esc(name+(item.actor_temporary?'（临时）':''))+'</strong>'+(item.actor_no&&item.actor_no!==name?'<small>'+esc(item.actor_no)+'</small>':'');
}
function recordEventTime(item,accounts){
  const draftWithoutClock=item.minute===0&&item.type.startsWith('draft_');
  const clock=draftWithoutClock?'预排':recordTime(item.minute);
  if(!accounts)return '<time>'+esc(clock)+'</time>';
  const [date,time]=String(item.recorded_at||'').split('T');
  const written=time?'<time datetime="'+esc(item.recorded_at)+'">'+esc(time.slice(0,8))+'</time><small>'+esc(date)+'</small>':'<small>写入时间未记录</small>';
  return written+'<small>工作日 '+esc(item.work_date)+'</small><small>'+(draftWithoutClock?'预排':'轮岗 '+esc(clock))+'</small>';
}
function recordEventsTable(items,accounts){
  const actorCell=item=>`<td data-label="操作账号">${recordActor(item)}</td>`;
  const timeLabel=accounts?'实际操作时间 ↓':'轮岗时间';
  return `<table class="rr-ledger"><thead><tr><th>${timeLabel}</th>${accounts?'<th>操作账号</th>':''}<th>操作及说明</th><th>涉及人员 / 岗位</th>${accounts?'':'<th>操作账号</th>'}</tr></thead><tbody>${items.map(item=>{
    const location=[item.line,item.post].filter(Boolean).join(' · '),person=recordEmployee(item),detail=detailText(item);
    const others=(item.detail?.involved_people||[]).filter(no=>no!==item.employee_no);
    return `<tr><td class="rr-time" data-label="${timeLabel}">${recordEventTime(item,accounts)}</td>
      ${accounts?actorCell(item):''}<td data-label="操作"><strong>${esc(EVENT_NAME[item.type]||item.type)}</strong>${item.archived_run?'<small class="rr-previous-run">先前轮次</small>':''}${detail?`<small>${esc(detail)}</small>`:''}</td>
      <td data-label="涉及对象">${person}${others.length?`<span>${esc(others.join('、'))}</span>`:''}${location?`<span>${esc(location)}</span>`:''}${person||others.length||location?'':'—'}</td>${accounts?'':actorCell(item)}</tr>`;
  }).join('')}</tbody></table>`;
}
function recordExceptionList(people){
  return people.map(person=>`<section class="rr-person-cases"><header><strong>${esc(person.name)}</strong><span>${esc(person.employee_no)} · ${person.incidents.length} 次异常</span></header><div class="rr-case-list">${person.incidents.map(item=>{
    const status=exceptionStatus[item.status]||exceptionStatus.unknown;
    const channel=item.status==='manager_resolved'||item.status==='self_resolved'?'closed':item.status==='unknown'?'unknown':'open';
    const location=[item.line,item.post].filter(Boolean).join(' · ');
    const field=(label,value)=>value==null||value===''?'':`<div><dt>${esc(label)}</dt><dd>${esc(value)}</dd></div>`;
    const timeField=(label,value)=>Number.isFinite(value)?field(label,recordTime(value)):'';
    return `<details class="rr-case"><summary><time>${esc(recordTime(item.at))}</time>
      <span class="rr-case-info"><strong>${esc(EVENT_NAME[item.type]||'轮岗异常')}</strong><small>${esc([location,item.description].filter(Boolean).join(' · '))}</small></span>
      <span class="rr-badge ${channel}">${esc(status)}</span><span class="rr-chevron" aria-hidden="true">›</span></summary>
      <dl class="rr-case-details">${field('发生时间',recordTime(item.at))}${timeField('可上岗时间',item.allowed_at)}${timeField('确认截止',item.deadline_at)}
      ${field('原安排',item.description)}${field('线路 / 岗位',location)}${field('汇报原因',item.reason||'未记录')}${timeField('汇报时间',item.reported_at)}${field('汇报人',item.reported_by)}
      ${field('处理结果',item.resolution||status)}${channel==='closed'?field('处理时间',recordTime(item.resolved_at)):timeField('处理时间',item.resolved_at)}
      ${field('处理人',[item.handler,item.handler_no].filter(Boolean).join(' · ')||(channel==='closed'?'未记录':''))}</dl></details>`;
  }).join('')}</div></section>`).join('');
}
function renderRecordResults(){
  const R=recordPage,container=R.host?.querySelector('[data-record-result]');
  if(!container)return;
  container.setAttribute('aria-busy',R.loading?'true':'false');
  if(R.loading){container.innerHTML='<p class="rr-message" role="status">正在读取记录…</p>';return;}
  if(R.error){
    container.innerHTML=`<div class="rr-message" role="alert"><p>${esc(R.error)}</p><button type="button" class="secondary" data-record-retry>重试查询</button></div>`;
    container.querySelector('[data-record-retry]').onclick=()=>loadRecordPage(R.starts);return;
  }
  const page=R.starts.length,first=(page-1)*recordPageSize+1,last=first+R.items.length-1;
  const exceptions=R.section==='exceptions';
  const context=exceptions?`${R.peopleCount??0} 人 · ${R.total??0} 次异常`:R.items.length?`第 ${first}–${last} 条`:'0 条';
  const empty=R.section==='accounts'?'没有符合条件的账号操作':exceptions?(R.filter||R.status?'没有符合筛选条件的异常人员':R.day+' 当天没有异常人员'):'没有符合条件的轮岗事件';
  const hasPages=page>1||R.next!=null;
  container.innerHTML=`<div class="rr-results-title"><h2>${R.section==='accounts'?'最近账号操作':recordSections[R.section]}</h2><span role="status">${esc(context)}</span></div>
    ${R.items.length?(exceptions?recordExceptionList(R.items):recordEventsTable(R.items,R.section==='accounts')):`<p class="rr-message">${empty}</p>`}
    ${hasPages?`<div class="rr-pages"><button type="button" class="secondary" data-record-prev ${page===1?'disabled':''}>上一页</button><span>第 ${page} 页</span><button type="button" class="secondary" data-record-next ${R.next==null?'disabled':''}>下一页</button></div>`:''}`;
  if(hasPages){
    container.querySelector('[data-record-prev]').onclick=()=>loadRecordPage(R.starts.slice(0,-1));
    container.querySelector('[data-record-next]').onclick=()=>loadRecordPage([...R.starts,R.next]);
  }
}
