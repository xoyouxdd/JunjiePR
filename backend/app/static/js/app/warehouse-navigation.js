import {registerPageCleanup, unregisterPageCleanup} from './context.js';

// Keep the browser stack in sync with the workbench. Never replay a form or a
// submit on history traversal. Only a query can be restored after a reload.
export function warehouseNavigation({owner, active, capture, restore, busy, onError, cleanup}) {
  const previous = history.state?.warehouse;
  const resumeKey = 'fz-warehouse-query';
  let reload;
  try {
    const saved = JSON.parse(sessionStorage.getItem(resumeKey));
    sessionStorage.removeItem(resumeKey);
    if (saved && previous?.scope === saved.scope && previous.owner === owner &&
        performance.getEntriesByType('navigation')[0]?.type === 'reload') reload = saved.query;
  } catch { /* Navigation also works without session storage. */ }
  const scope = reload ? previous.scope : crypto.randomUUID?.() ?? String(Date.now());
  const layers = [];
  // Reloading with a dialog open or traversing forward can leave history slots
  // with no live form. Remember the physical position of each safe return.
  let cursor = reload ? previous.depth : 0;
  const originalScroll = history.scrollRestoration;
  const originalUrl = location.href;
  const queryUrl = new URL(originalUrl);
  queryUrl.searchParams.set('view','warehouse');
  const events = new AbortController();
  const {signal} = events;
  let pending;
  let supported = true;

  function write(push, url = location.href) {
    if (!supported) return;
    const warehouse = {scope,owner,depth:cursor + Number(push)};
    try {
      history[push ? 'pushState' : 'replaceState']({...history.state,warehouse},'',url);
      cursor = warehouse.depth;
      history.scrollRestoration = 'manual';
    } catch {
      // Embedded browsers can disable History API writes. In-app back still works.
      supported = false;
    }
  }

  function enter(kind, destination) {
    if (kind === 'page' && top() === 'dialog') {
      layers.at(-1).kind = kind;
      return;
    }
    layers.push({kind,from:capture(),index:cursor});
    write(true,destination === 'query' ? queryUrl.href : location.href);
  }

  function top() { return layers.at(-1)?.kind; }
  function parent() { return layers.at(-1)?.from.view; }

  async function unwind(depth) {
    const [target] = layers.splice(depth);
    if (target && active()) await restore(target);
  }

  function back(count = 1) {
    if (pending) return pending.promise;
    const depth = Math.max(0,layers.length - count);
    if (!supported || history.state?.warehouse?.scope !== scope || !layers.length) return unwind(depth);
    let done;
    const promise = new Promise(resolve => { done = resolve; });
    pending = {promise,done};
    try { history.go(layers[depth].index - cursor); }
    catch {
      supported = false;
      pending = null;
      return unwind(depth);
    }
    return promise;
  }

  window.addEventListener('popstate', async event => {
    const entry = event.state?.warehouse;
    if (!active() || entry?.scope !== scope) return;
    const backwards = entry.depth < cursor;
    cursor = entry.depth;
    if (!backwards || !layers.length) return;
    const waiting = pending;
    pending = null;
    try {
      if (!waiting && busy()) {
        write(true);
      } else if (cursor > layers.at(-1).index) {
        history.go(layers.at(-1).index - cursor);
      } else {
        await unwind(layers.findIndex(layer => layer.index >= cursor));
      }
    } catch (error) { onError(error); }
    finally { waiting?.done(); }
  },{signal});

  window.addEventListener('pagehide',() => {
    if (!active()) return;
    const current = capture();
    if (current.view === 'query') {
      try { sessionStorage.setItem(resumeKey,JSON.stringify({scope,query:current})); }
      catch { /* Private browsing may disable storage. */ }
    }
  },{signal});
  const dispose = registerPageCleanup(() => {
    unregisterPageCleanup(dispose);
    events.abort();
    pending?.done();
    cleanup();
    if (history.state?.warehouse?.scope === scope) {
      const {warehouse,...rest} = history.state;
      history.replaceState(rest,'',originalUrl);
    }
    history.scrollRestoration = originalScroll;
  });
  if (reload) layers.push({kind:'page',from:{view:'home'},index:0});
  write(false);
  return {enter,back,top,parent,dispose,initial:reload};
}
