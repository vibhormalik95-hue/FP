// Review B3-F4: "Draft it again" recreates what a lasting preference needs after a Reset.
import test from 'node:test';
import assert from 'node:assert/strict';
import { reapply } from '../src/model.js';

test('a preference on a category and an added item is drafted again with both', () => {
  const m = {spec: {op: 'adjust', target: {kind: 'custom', value: 'Mine'}, value: '0.3', except: [{kind: 'item', value: 9000001}]},
             needs: [{op: 'define', label: 'Mine', definition: 'my clips', members: [5, 9000001]},
                     {op: 'add_item', item: {title: 'My clip', description: 'd'}, was: 9000001}]};
  const out = reapply(m, [], []);
  assert.deepEqual(out.map(c => c.op), ['define', 'add_item', 'adjust']);
  assert.deepEqual(out[0].members, [5, 'new:1']);
  assert.deepEqual(out[2].except, [{kind: 'item', value: 'new:1'}]);
  assert.equal(out[2].remember, true);
  assert.equal(out[1].was, 9000001);      // the new item records which item it recreates
});

test('what still exists is not drafted again', () => {
  const m = {spec: {op: 'hide', target: {kind: 'custom', value: 'Mine'}}, needs: [{op: 'define', label: 'Mine', definition: 'x', members: [1]}]};
  assert.deepEqual(reapply(m, ['Mine'], []).map(c => c.op), ['hide']);
});

test('an item already drafted again is used, not added a second time (review B6-F1)', () => {
  const m = {id: 'm2', spec: {op: 'item', item_id: 9000001, direction: 'up'},
             needs: [{op: 'add_item', item: {title: 'Mine', description: 'd'}, was: 9000001}]};
  const out = reapply(m, [], [{item_id: 9000007, was: 9000001}]);
  assert.deepEqual(out.map(c => c.op), ['item']);
  assert.equal(out[0].item_id, 9000007);
});
