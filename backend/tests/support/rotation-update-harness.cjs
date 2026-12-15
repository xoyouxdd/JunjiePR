// Browser primitives only: tests execute the real notification module in each tab.
const fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../../app/static/js/app/rotation-updates.js'),'utf8')
  .replace(/^import .*;\r?\n/gm,'').replace(/export function /g,'function ');
function environment(){
  const streams=[],channels=new Set(),held=new Set();
  let now=0;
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
  function surface(){
    const events=new Map(),pageEvents=new Map(),timers=new Map();let timerId=0;
    const document={hidden:false,addEventListener:(k,fn)=>events.set(k,fn),removeEventListener:(k,fn)=>{if(events.get(k)===fn)events.delete(k);}};
    const ctx={document,EventSource,BroadcastChannel,navigator:{locks},portalPath:p=>p,Date:{now:()=>now},
      addEventListener:(k,fn)=>pageEvents.set(k,fn),removeEventListener:(k,fn)=>{if(pageEvents.get(k)===fn)pageEvents.delete(k);},
      setInterval:fn=>{timers.set(++timerId,fn);return timerId;},clearInterval:id=>timers.delete(id)};
    vm.createContext(ctx);vm.runInContext(source,ctx);return {ctx,events,pageEvents,timers};
  }
  return {surface,streams,channels,held,advance:ms=>{now+=ms;}};
}
module.exports={environment,flush:()=>new Promise(setImmediate)};
