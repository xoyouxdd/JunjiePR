import { state } from './state.js';

const tabs = {
  home:'home', inboxList:'home', inboxLetter:'home',
  guestList:'guestLetters', guestLetter:'guestLetters',
  activities:'activities', activityDetail:'activities', activityExpanded:'activities',
};
let displayedKey;
let bound = false;
let returning = false;

export function personalEntry() {
  const entry = globalThis.history?.state?.personal;
  return entry && entry.owner === state.me?.id && Object.hasOwn(tabs, entry.screen) ? entry : null;
}

function write(entry, push) {
  const url = new URL(location.href);
  url.searchParams.set('view', tabs[entry.screen]);
  const next = {personal:entry};
  history[push ? 'pushState' : 'replaceState'](next, '', url);
  displayedKey = entry.key;
}

export function updatePersonal(screen, fields) {
  const entry = personalEntry();
  if (entry?.screen !== screen || history.state?.materialPreview) return;
  if (Object.keys(fields).some(key => JSON.stringify(entry[key]) !== JSON.stringify(fields[key]))) {
    write({...entry, ...fields}, false);
  }
}

export function pushPersonal(screen, fields = {}) {
  let parent = personalEntry();
  if (state.tab === 'home' && (!parent || parent.screen === 'home')) {
    const points = document.getElementById('activityPoints');
    parent = {
      screen:'home', depth:0, key:parent?.key || Math.random().toString(36).slice(2),
      owner:state.me.id, month:state.homeMonth, pointsPage:Number(points?.dataset.page) || 1,
      pointsOpen:Boolean(points?.querySelector('.points-detail')?.open),
    };
    write(parent, false);
  }
  if (!parent || tabs[parent.screen] !== state.tab) return;
  const depth = parent.depth + 1;
  write({...fields, screen, depth, parent:parent.screen, owner:parent.owner, month:parent.month,
    key:parent.key + '/' + depth}, true);
}

// Both native Back and the in-page buttons traverse the same entries.
export function backPersonal(screen) {
  const entry = personalEntry();
  if (!entry?.depth || (screen !== 'home' && entry.parent !== screen)) return false;
  if (!returning) {
    returning = true;
    history.go(screen === 'home' ? -entry.depth : -1);
  }
  return true;
}

export function syncPersonalHistory(tab, restore) {
  if (!globalThis.history?.replaceState) return;
  if (!bound) {
    bound = true;
    window.addEventListener('popstate', event => {
      returning = false;
      if (event.state?.materialPreview) return;
      const entry = personalEntry();
      // An attachment preview shares the entry of the letter underneath it.
      if (entry && entry.key !== displayedKey) restore(tabs[entry.screen]);
      else if (!entry && displayedKey && event.state?.personalExit?.owner === state.me?.id) {
        const target = new URL(location.href).searchParams.get('view');
        if (target && target !== state.tab) restore(target);
      }
    });
  }
  const entry = personalEntry();
  if (entry && tabs[entry.screen] === tab) {
    if (entry.key !== displayedKey) state.homeMonth = entry.month;
    displayedKey = entry.key;
  } else {
    displayedKey = null;
    if (entry || (history.state?.personalExit && new URL(location.href).searchParams.get('view')!==tab)) {
      const url = new URL(location.href);
      url.searchParams.set('view', tab);
      const next = {...history.state, personalExit:{owner:state.me.id}};
      delete next.personal;
      history.replaceState(next, '', url);
    }
  }
}
