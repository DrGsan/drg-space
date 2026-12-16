import {connectionLost} from './storage-read.js';

// Keep the initial reads scoped to one verified session. Slow collections must
// not prevent unrelated sections from opening or appear to be empty lists.
export function workspaceData(read, apply, signal) {
  const pending = new Map();
  function start(key) {
    const item = {};
    pending.set(key,item);
    item.promise = Promise.resolve().then(() => {
      signal.throwIfAborted();
      return read(key);
    }).then(value => {
      signal.throwIfAborted();
      apply(key,value);
      pending.delete(key);
    }).catch(error => {
      item.failed = true;
      throw error;
    });
    return item.promise;
  }
  return {
    async prime(keys, grace = 900) {
      let timer;
      const all = Promise.all(keys.map(key => start(key).catch(error => {
        // A network outage affects the corresponding pane. Authentication
        // and server errors still follow the normal startup error path.
        if (!connectionLost(error)) throw error;
      })));
      try {
        await Promise.race([all, new Promise(resolve => {timer = setTimeout(resolve,grace);})]);
      } finally { clearTimeout(timer); }
      signal.throwIfAborted();
    },
    wait(keys, retry = false) {
      const work = keys.filter(key => pending.has(key)).map(key => {
        const item = pending.get(key);
        return retry && item.failed ? start(key) : item.promise;
      });
      return work.length ? Promise.all(work) : null;
    }
  };
}
