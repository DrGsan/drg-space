import test from 'node:test';
import assert from 'node:assert/strict';
import {catalogPage} from '../web/core/catalog-page.js';

const rows = Array.from({length: 25}, (_, id) => ({id}));

test('empty catalogs and exact page boundaries disable further navigation', () => {
  assert.deepEqual(catalogPage([], 4), {
    page: 0, start: 0, end: 0, items: [], hasPrevious: false, hasNext: false
  });
  const first = rows.slice(0, 10);
  assert.deepEqual(catalogPage(first), {
    page: 0, start: 0, end: 10, items: first, hasPrevious: false, hasNext: false
  });
  assert.deepEqual(catalogPage(rows.slice(0, 20), 2), {
    page: 1, start: 10, end: 20, items: rows.slice(10, 20), hasPrevious: true, hasNext: false
  });
});

test('catalog navigation keeps item order and covers every row once', () => {
  const first = catalogPage(rows);
  const middle = catalogPage(rows, 1);
  const last = catalogPage(rows, 2);
  assert.equal(first.hasNext, true);
  assert.equal(middle.hasPrevious && middle.hasNext, true);
  assert.deepEqual(last, {
    page: 2, start: 20, end: 25, items: rows.slice(20), hasPrevious: true, hasNext: false
  });
  assert.deepEqual([...first.items, ...middle.items, ...last.items], rows);
});

test('a shorter filtered list clamps the saved page and preserves row identities', () => {
  const filtered = rows.filter(row => row.id % 2 === 0);
  const current = catalogPage(filtered, 2);
  assert.equal(current.page, 1);
  assert.deepEqual(current.items.map(row => row.id), [20, 22, 24]);
  assert.equal(current.items[0], rows[20]);
  assert.equal(current.end, filtered.length);
  assert.equal(current.hasNext, false);
  assert.deepEqual(catalogPage(filtered, -1), catalogPage(filtered));
});
