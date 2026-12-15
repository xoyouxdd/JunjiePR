// Drafts are private to the active account and browser. Files never leave this device when saving.
const DATABASE = 'fz-hr-monthly-report';
const STORE = 'drafts';
const RECOVERY_PREFIX = 'report-export:';
const RECOVERY_LIFETIME = 2 * 60 * 60 * 1000;
const recoveryChanges = new EventTarget();

async function draftOperation(mode, operation) {
  const db = await new Promise((resolve, reject) => {
    const request = indexedDB.open(DATABASE, 1);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE);
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
  try {
    return await new Promise((resolve, reject) => {
      const transaction = db.transaction(STORE, mode);
      const result = operation(transaction.objectStore(STORE));
      transaction.oncomplete = () => resolve(result.result);
      transaction.onabort = () => reject(transaction.error);
      transaction.onerror = () => reject(transaction.error);
    });
  } finally {
    db.close();
  }
}

export const readReportDraft = key => draftOperation('readonly', store => store.get(key));
export const saveReportDraft = (key, draft) => draftOperation('readwrite', store => store.put(draft, key));
export const removeReportDraft = key => draftOperation('readwrite', store => store.delete(key));

const recoveryKey = (owner, id) => `${RECOVERY_PREFIX}${owner}:${id}`;
const lastRecoveryKey = owner => `report-export-last:${owner}`;
const recoveryIdPattern = /^[a-f0-9]{32}$/;

function notifyRecoveryChange(owner) {
  recoveryChanges.dispatchEvent(new CustomEvent('change', {detail: owner}));
}

export function watchReportRecovery(owner, onChange) {
  const changed = event => { if (event.detail === owner) onChange(); };
  const visible = () => { if (!document.hidden) onChange(); };
  recoveryChanges.addEventListener('change', changed);
  document.addEventListener('visibilitychange', visible);
  return () => {
    recoveryChanges.removeEventListener('change', changed);
    document.removeEventListener('visibilitychange', visible);
  };
}

export async function saveReportRecovery(owner, config, files) {
  const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), part => part.toString(16).padStart(2,'0')).join('');
  const now = Date.now();
  await draftOperation('readwrite', store => {
    const expired = store.openCursor(IDBKeyRange.bound(RECOVERY_PREFIX, `${RECOVERY_PREFIX}\uffff`));
    expired.onsuccess = () => {
      const cursor = expired.result;
      if (!cursor) return;
      if (cursor.value.expiresAt <= now) cursor.delete();
      cursor.continue();
    };
    store.put({owner, config, files, expiresAt:now + RECOVERY_LIFETIME}, recoveryKey(owner,id));
    return store.put(id, lastRecoveryKey(owner));
  });
  notifyRecoveryChange(owner);
  return id;
}

export async function readReportRecovery(owner, id = null) {
  const recoveryId = id ?? await readReportDraft(lastRecoveryKey(owner));
  if (!recoveryIdPattern.test(recoveryId || '')) return null;
  const key = recoveryKey(owner,recoveryId);
  const record = await readReportDraft(key);
  if (!record || record.owner !== owner) return null;
  if (record.expiresAt > Date.now()) return record;
  await clearReportRecovery(owner, recoveryId);
  return null;
}

export async function clearReportRecovery(owner, id) {
  if (!recoveryIdPattern.test(id || '')) return;
  await draftOperation('readwrite', store => {
    const pointer = lastRecoveryKey(owner);
    const latest = store.get(pointer);
    latest.onsuccess = () => { if (latest.result === id) store.delete(pointer); };
    return store.delete(recoveryKey(owner,id));
  });
  notifyRecoveryChange(owner);
}
