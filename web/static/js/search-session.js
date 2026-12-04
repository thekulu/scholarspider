/* Each tab keeps its own search. IndexedDB can hold the full list of abstracts. */

const key = "scholarspider.search-session";
let database;
let tab;

function openDatabase() {
  return new Promise((resolve, reject) => {
    tab = sessionStorage.getItem(key) || crypto.randomUUID();
    sessionStorage.setItem(key, tab);
    const request = indexedDB.open(key, 1);
    request.onupgradeneeded = () => {
      request.result.createObjectStore("views").createIndex("savedAt", "savedAt");
    };
    request.onerror = () => reject(request.error);
    request.onsuccess = () => {
      const db = request.result;
      const store = db.transaction("views", "readwrite").objectStore("views");
      const cutoff = Date.now() - 7 * 24 * 60 * 60 * 1000;
      const outdated = store.index("savedAt").openKeyCursor(IDBKeyRange.upperBound(cutoff));
      outdated.onsuccess = () => {
        const cursor = outdated.result;
        if (cursor) {
          store.delete(cursor.primaryKey);
          cursor.continue();
        }
      };
      resolve(db);
    };
  });
}

export async function readSearchView() {
  try {
    const db = await (database ??= openDatabase());
    return await new Promise((resolve, reject) => {
      const request = db.transaction("views").objectStore("views").get(tab);
      request.onsuccess = () => resolve(request.result?.view);
      request.onerror = () => reject(request.error);
    });
  } catch {
    return null;
  }
}

export async function saveSearchView(view) {
  try {
    const db = await (database ??= openDatabase());
    db.transaction("views", "readwrite").objectStore("views").put({ view, savedAt: Date.now() }, tab);
  } catch {
    // Search remains usable when the browser disables local storage.
  }
}
