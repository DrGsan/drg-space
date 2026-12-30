import test from 'node:test';
import assert from 'node:assert/strict';
import {setImmediate} from 'node:timers/promises';
import {connectRoom} from '../web/core/realtime.js';
import {abortable} from '../web/core/request.js';

function setup(t, path, options = {}, api = async () => {}) {
  t.mock.timers.enable({apis: ['Date', 'setInterval', 'setTimeout'], now: 1000});
  const sockets = [], statuses = [], errors = [], events = [];
  class Socket {
    static OPEN = 1;
    readyState = Socket.OPEN;
    sent = [];
    constructor() { sockets.push(this); }
    send(text) { this.sent.push(JSON.parse(text).type); }
    close() { this.readyState = 3; this.onclose({code: 1000}); }
    receive(type) { this.onmessage({data: JSON.stringify({type})}); }
  }
  for (const [key, value] of Object.entries({
    WebSocket: Socket, location: {protocol: 'https:', host: 'space.test'}, document: {cookie: ''},
  })) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, {configurable: true, value});
    t.after(() => previous ? Object.defineProperty(globalThis, key, previous) : delete globalThis[key]);
  }
  const room = connectRoom(path, {api}, {
    onStatus: status => statuses.push(status),
    onError: error => errors.push(error.status),
    onMessage: message => events.push(message.type),
    ...options,
  });
  t.after(() => room.destroy());
  const tick = async ms => { t.mock.timers.tick(ms); await setImmediate(); };
  return {room, sockets, statuses, events, errors, tick};
}

test('a chat handshake can stall without close and stale frames cannot revive it', async t => {
  const {room, sockets, events, statuses, tick} = setup(t, 'chat/demo');
  await tick(0);
  sockets[0].onopen();
  await tick(15000);
  assert.deepEqual(statuses, ['offline']);
  await tick(500);
  sockets[0].receive('ready');
  assert.equal(room.online, false);
  assert.deepEqual(events, []);
  sockets[1].receive('ready');
  assert.deepEqual(statuses, ['offline', 'online']);
  room.destroy();
  await tick(60000);
  assert.equal(sockets.length, 2);
});

test('an inbox reconnects on lost responses and stays connected with regular pongs', async t => {
  const {room, sockets, statuses, tick} = setup(t, 'inbox', {pingInterval: 10000});
  await tick(0);
  sockets[0].receive('ready');
  for (let i = 0; i < 4; i++) {
    await tick(10000);
    sockets[0].receive('pong');
  }
  assert.equal(sockets[0].sent.length, 4);
  assert.deepEqual(statuses, ['online']);
  await tick(30000);
  assert.equal(room.online, false);
  await tick(500);
  sockets[1].receive('ready');
  assert.deepEqual(statuses, ['online', 'offline', 'online']);
});

test('a stalled session check times out and a subsequent access denial stops retries', async t => {
  let reads = 0;
  const {sockets, errors, tick} = setup(t, 'chat/demo', {}, async (path, method, body, retry, headers, options) => {
    assert.equal(path, '/me');
    if (++reads === 1) return abortable(() => new Promise(() => {}), options);
    throw Object.assign(new Error('Access revoked'), {status: 403});
  });
  await tick(0);
  await tick(15000);
  await tick(5000);
  await tick(60000);
  assert.equal(reads, 2);
  assert.deepEqual(errors, [403]);
  assert.equal(sockets.length, 0);
});
