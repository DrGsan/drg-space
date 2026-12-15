import assert from 'node:assert/strict';
import test from 'node:test';
import {fileType,sortDriveItems} from '../web/modules/files/drive-ui.js';
import {locale} from '../web/core/i18n.js';

const items=Object.freeze([
  {id:'two',name:'A2.pdf',kind:'file',size:80,updated:20},
  {id:'ten',name:'A10.pdf',kind:'file',size:80,updated:20},
  {id:'folder',name:'Z',kind:'folder',size:0,updated:30},
  {id:'image',name:'B.jpg',kind:'file',mime:'image/jpeg',size:90,updated:10},
]);
const ids=rows=>rows.map(file=>file.id);

test('name and type sorting keep folders first and compare numeric parts of names',()=>{
  assert.deepEqual(ids(sortDriveItems(items,'name')),['folder','two','ten','image']);
  const imageFirst=fileType(items[3]).localeCompare(fileType(items[0]),locale())<0;
  assert.deepEqual(ids(sortDriveItems(items,'kind')),imageFirst
    ?['folder','image','two','ten']:['folder','two','ten','image']);
});

test('size and date ties retain response order for shared and secret files, name order for Drive',()=>{
  assert.deepEqual(ids(sortDriveItems(items,'size')),['image','two','ten','folder']);
  assert.deepEqual(ids(sortDriveItems(items,'updated')),['folder','two','ten','image']);
  assert.deepEqual(ids(sortDriveItems(items,'size',{nameOnTie:true})),['image','ten','two','folder']);
  assert.deepEqual(ids(sortDriveItems(items,'updated',{nameOnTie:true})),['folder','ten','two','image']);
});
