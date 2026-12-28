// Shared session and page state. DOM roots are resolved after the module entry is deferred by the browser.


const app = document.getElementById('app');

const tabs = document.getElementById('tabs');

const state = { me: null, options: null, tab: null, actionBadgeTotal: 0, homeMonth: null, activityDestination: null, hrReportRecovery: null };

const has = p => state.me.permissions.includes(p);
export const videoFilters={keyword:'',circle:'',tab:'all',offset:0};
export const defaultVideoLibrary=()=>videoFilters.tab==='all'&&!videoFilters.keyword&&!videoFilters.circle&&!videoFilters.offset;
const canMakeHrReport = () => has('HR_MONTHLY_REPORT') &&
  ['GSM','AM','OM','SYSTEM_ADMIN','ADMIN'].includes(state.me.role_code);

// The same account-scoped defaults drive both the first read and the visible form.
export function monthCloseScope(defaultMonth){
  const isCircleHr=state.me.role_code==='HR_CIRCLE',ownId=Number(state.me.attraction_id||0);
  const available=(state.options.employee_circles||state.options.attractions||[])
    .filter(row=>row.employee_circle!==false&&(!isCircleHr||Number(row.id)===ownId));
  const filterOwner=`${state.me.employee_no}:${state.me.role_code}`;
  const saved=state.monthCloseFilters?.owner===filterOwner ? state.monthCloseFilters : null;
  const all=state.me.role_code==='SYSTEM_ADMIN'||state.me.admin_circles===null;
  const valid=saved&&(all&&saved.circle===''||available.some(c=>String(c.id)===saved.circle));
  const circle=isCircleHr?String(ownId):valid?saved.circle:all?'':String(available[0]?.id);
  return {available,isCircleHr,ownId,filterOwner,all,circle,month:saved?saved.month:defaultMonth};
}

export function monthCloseUrl(month,circle){
  return '/api/month-closes/'+month+(circle===''?'':'?attraction_id='+Number(circle));
}

export function rankingScope(){
  const scopedHr=state.me.role_code==='HR_CIRCLE',selectedCircle=String(state.me.attraction_id||'');
  const circles=(state.options.employee_circles||state.options.attractions||[]).filter(row=>!scopedHr||String(row.id)===selectedCircle);
  const all=!scopedHr&&!state.me.admin_circles;
  const circle=circles.some(c=>String(c.id)===selectedCircle)?selectedCircle:all?'':String(circles[0]?.id??'');
  return {scopedHr,circles,all,circle};
}

export function rankingQuery(fields,category,population,sortBy,page,subtype){
  const qs=new URLSearchParams([...fields].filter(([,value])=>value));
  qs.set('category',category);qs.set('population',population);qs.set('sort_by',sortBy);
  qs.set('page',String(page));qs.set('page_size','20');
  if(subtype)qs.set('subtype_id',subtype);
  return qs;
}

export function declarationQuery(focus,month){
  const params=new URLSearchParams({month:focus?.month||month,status:focus?'':'current'});
  if(focus)params.set('keyword','#'+focus.id);
  return '/api/declaration-statistics?'+params;
}

export { app, canMakeHrReport, has, state, tabs };
