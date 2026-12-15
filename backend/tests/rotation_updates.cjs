const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const streams=[],channels=new Set(),held=new Set();
class EventSource{
  constructor(url){this.url=url;streams.push(this);}
  close(){this.closed=true;}
}
class BroadcastChannel{
  constructor(name){this.name=name;channels.add(this);}
  postMessage(data){for(const c of channels)if(c!==this&&c.name===this.name)queueMicrotask(()=>{if(channels.has(c))c.onmessage?.({data});});}
  close(){channels.delete(this);}
}
const locks={request:(name,options,callback)=>Promise.resolve().then(()=>{
  if(held.has(name))return callback(null);
  held.add(name);return Promise.resolve().then(()=>callback({name})).finally(()=>held.delete(name));
})};
const source=fs.readFileSync(path.join(__dirname,'../app/static/js/app/rotation-updates.js'),'utf8')
  .replace(/^import .*;\r?\n/gm,'').replace(/export function /g,'function ');
function surface(){
  const events=new Map(),timers=new Map();let timerId=0;
  const document={hidden:false,addEventListener:(k,fn)=>events.set(k,fn),removeEventListener:(k,fn)=>{if(events.get(k)===fn)events.delete(k);}};
  const ctx={document,EventSource,BroadcastChannel,navigator:{locks},portalPath:p=>p,
    setInterval:fn=>{timers.set(++timerId,fn);return timerId;},clearInterval:id=>timers.delete(id)};
  vm.createContext(ctx);vm.runInContext(source,ctx);return {ctx,events,timers};
}
const flush=()=>new Promise(setImmediate);
(async()=>{
  const {ctx,events,timers}=surface();let reads=0,release;
  const refresh=ctx.coalescedRefresh(async()=>{reads++;if(reads===1)await new Promise(r=>release=r);});
  const first=refresh();refresh();refresh();assert.equal(reads,1);
  release();await first;assert.equal(reads,2,'An update during a read causes one final read');
  await refresh();assert.equal(reads,3);
  const value=ctx.coalescedRefresh(async()=>({total:7}));assert.equal((await value()).total,7);
  let recovery=0;const errors=ctx.coalescedRefresh(async()=>{if(++recovery===1)throw Error('offline');});
  await errors();await errors();assert.equal(recovery,2);
  let badge=0,task=0;
  const a=ctx.subscribeRotationUpdates(()=>badge++),b=ctx.subscribeRotationUpdates(()=>task++);
  await flush();assert.equal(streams.length,1,'Tasks and badge share one connection');
  assert.equal(streams[0].url,'/api/rotation-board/stream?personal=1');
  streams[0].onmessage({data:'10'});assert.equal(badge,1);assert.equal(task,1);
  for(const fn of timers.values())fn();assert.equal(task,1,'No fallback poll while connected');
  streams[0].onerror();for(const fn of timers.values())fn();assert.equal(task,2);
  streams[0].onmessage({data:'1'});assert.equal(task,3,'Restart/lower version triggers reread');
  ctx.document.hidden=true;streams[0].onmessage({data:'2'});assert.equal(task,3);
  ctx.document.hidden=false;events.get('visibilitychange')();assert.equal(task,4);
  a();assert(!streams[0].closed);b();b();await flush();
  assert(streams[0].closed);assert.equal(timers.size,0);assert.equal(events.size,0);
  ctx.EventSource=undefined;
  const c=ctx.subscribeRotationUpdates(()=>task++);
  for(const fn of timers.values())fn();assert.equal(task,5,'Unsupported sharing falls back to polling');c();await flush();

  const left=surface(),right=surface();let l=0,r=0;const before=streams.length;
  const stopLeft=left.ctx.subscribeRotationUpdates(()=>l++),stopRight=right.ctx.subscribeRotationUpdates(()=>r++);
  await flush();assert.equal(streams.length,before+1,'Two tabs share exactly one stream');
  streams.at(-1).onmessage({data:'100'});await flush();assert.equal(l,1);assert.equal(r,1);
  stopLeft();await flush();assert(streams[before].closed);
  [...right.timers.values()][0]();await flush();
  assert.equal(streams.length,before+2,'A remaining tab takes over when the owner closes');
  streams.at(-1).onmessage({data:'1'});await flush();assert.equal(r,2);
  stopRight();await flush();assert.equal(held.size,0);assert.equal(channels.size,0);

  const duplicate=surface();let dup=0;const callback=()=>dup++;
  const x=duplicate.ctx.subscribeRotationUpdates(callback),y=duplicate.ctx.subscribeRotationUpdates(callback);
  await flush();x();streams.at(-1).onmessage({data:'5'});assert.equal(dup,1,'Each subscription has independent lifetime');y();await flush();
  console.log('Rotation updates: shared tabs, ownership handoff, coalescing, summary result, restart, polling and cleanup OK');
})().catch(e=>{console.error(e);process.exitCode=1;});
