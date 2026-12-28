// Owns page generations, latest-request guards, cancellation, timers and registered page rendering.
import { esc } from './format.js';
import { app, state } from './state.js';

let renderGeneration=0;

let viewRequestId=0;

let renderAbortController=null;

// Capture the owner before an await; a completed write must not repaint a newer view.
function captureViewContext(root=app,{latest=true}={}){
  const generation=renderGeneration,tab=state.tab,id=viewRequestId;
  return {
    isCurrent(){return generation===renderGeneration&&tab===state.tab&&(!latest||id===viewRequestId)&&(root===app||app.contains(root));},
    refresh(view,...args){if(!this.isCurrent())return;return view(...args);}
  };
}

function beginViewRequest(){
  ++viewRequestId;
  const context=captureViewContext();
  return {
    ...context,
    write(html){if(!this.isCurrent())return false;app.innerHTML=html;return true;}
  };
}

const activePageTimers=new Set();

const activePageCleanups=new Set();

function pageTimeout(callback,delay){const timer=setTimeout(()=>{activePageTimers.delete(timer);callback();},delay);activePageTimers.add(timer);return timer;}

function registerPageCleanup(callback){activePageCleanups.add(callback);return callback;}
function unregisterPageCleanup(callback){activePageCleanups.delete(callback);}

function clearPageResources(){activePageTimers.forEach(clearTimeout);activePageTimers.clear();activePageCleanups.forEach(callback=>{try{callback();}catch(_){}});activePageCleanups.clear();}

// Keep literal imports visible to version-map checks. Share pending and successful
// imports, but use a new URL on retry for browsers that cache a failed module.
export function deferredModule(name,firstImport,select=value=>value){
  let pending,failures=0;
  function retry(){
    const url=new URL(`./${name}.js`,import.meta.url);
    url.search=new URL(import.meta.url).search;
    url.searchParams.set('retry',String(failures));
    return import(url.href);
  }
  return ()=>{
    if(!pending)pending=(failures?retry():firstImport()).then(select).catch(cause=>{
      pending=null;
      ++failures;
      throw new Error(failures===1?'页面资源加载失败，请检查网络后重新加载。':'页面资源仍无法加载，请刷新工作台后再试。',{cause});
    });
    return pending;
  };
}

async function render(){
  const generation=++renderGeneration;
  clearPageResources();
  renderAbortController?.abort();
  const controller=new AbortController();
  renderAbortController=controller;
  const shell=document.querySelector?.('.app-shell');
  if(shell&&typeof shell.scrollTop==='number')shell.scrollTop=0;
  if(typeof window!=='undefined'&&typeof window.scrollTo==='function')window.scrollTo(0,0);
  app.innerHTML='<section class="empty skeleton" aria-busy="true">正在加载…</section>';
  const view=registeredViews[state.tab] || registeredViews.home;
  const owner=captureViewContext(),account=state.me?.id,revision=state.me?.admin_revision;
  // Keep a one-shot destination with this visit (including a manual retry).
  // Leaving while the module loads must not leak a draft into a future visit.
  const key=view.destination,destination=key && state[key];
  if(key)state[key]=null;
  let viewContext=owner;
  try {
    // Only a committed page visit may start a read. It belongs to this
    // generation and is never shared with another visit or a module warmup.
    if(view.allowed&&!view.allowed())throw new Error('当前账号无权访问此页面。');
    const firstRead=view.start?.(destination);
    (firstRead?.read??firstRead)?.catch(()=>{});
    let display;
    try{display=view.load ? await view.load() : view;}
    catch(error){if(firstRead)controller.abort();throw error;}
    if(!owner.isCurrent()||account!==state.me?.id)return;
    if(view.allowed&&(!view.allowed()||revision!==state.me?.admin_revision)){
      controller.abort();
      throw new Error('访问权限已更新，请刷新工作台。');
    }
    if(key)state[key]=destination;
    const pending=firstRead ? display(firstRead) : display();
    // The feature starts its own request synchronously, after the import.
    viewContext=captureViewContext();
    await pending;
    if(generation!==renderGeneration) return;
  } catch(e) {
    if(!viewContext.isCurrent()||account!==state.me?.id||e?.name==='AbortError') return;
    app.innerHTML=`<section class="panel"><div class="error" role="alert">${esc(e.message)}</div><button type="button" class="primary" data-retry-page>重新加载</button></section>`;
    app.querySelector('[data-retry-page]').onclick=()=>{
      if(!viewContext.isCurrent()||account!==state.me?.id)return;
      if(key)state[key]=destination;
      return render();
    };
  }
}

// Composition owns the page table; feature modules never import the entry point.
let registeredViews=Object.freeze({});
function configureViews(views){registeredViews=Object.freeze({...views});}
function getViewSignal(){return renderAbortController?.signal;}

export { beginViewRequest, captureViewContext, clearPageResources, configureViews, getViewSignal, pageTimeout, registerPageCleanup, unregisterPageCleanup, render };
