// node --test web/tests
import test from 'node:test';
import assert from 'node:assert/strict';
import { exactValue, formToChanges, moveWords, scoreLine, editedFields, blankChange } from '../src/model.js';

test('exact values keep five decimals and reject out-of-range input', () => {
  assert.deepEqual(exactValue('0.00001'), {ok: true, text: '0.00001'});
  assert.deepEqual(exactValue('1'), {ok: true, text: '1.00000'});
  assert.deepEqual(exactValue('-0.5', {signed: true}), {ok: true, text: '-0.50000'});
  for (const bad of ['0', '0.000001', '1.00001', 'abc', '', '-0.1', '1e-5']) assert.equal(exactValue(bad).ok, false, bad);
});

test('the manual form makes the same change objects the server validates', () => {
  const t = {kind: 'category', value: 'Health'};
  assert.deepEqual(formToChanges({...blankChange('adjust'), target: t, value: '0.12345', direction: 'less'}, 'new:1'),
    {changes: [{op: 'adjust', target: t, value: '-0.12345', except: []}]});
  assert.deepEqual(formToChanges({...blankChange('add_item'), item: {title: 'X', description: '', categories: [], tags: []}, position: '1'}, 'new:1').changes[1],
    {op: 'place', item_id: 'new:1', position: 1});
  assert.ok(formToChanges(blankChange('hide'), 'new:1').error);
  assert.ok(formToChanges({...blankChange('count'), target: t}, 'new:1').error);
});

test('an unmoved item says so instead of claiming a move', () => {
  assert.match(moveWords({rank_before: 4, rank_after: 4, score_before: 0.5, score_after: 0.50001}), /stays #4 \(score \+0\.00001 does not change its rank\)/);
  assert.equal(moveWords({rank_before: 3, rank_after: null}), '#3 → hidden');
  assert.equal(moveWords({rank_before: null, rank_after: 1}), 'new → #1');
});

test('score line shows the exact difference', () => {
  assert.equal(scoreLine({score: 0.77318, base: 0.77317}), 'score 0.77318 (ranker 0.77317 + 0.00001)');
  assert.equal(scoreLine({score: 0.5, base: 0.5}), 'score 0.50000');
});

test('edited fields compare the proposal with the current value', () => {
  assert.deepEqual(editedFields({op: 'adjust', value: '0.60000', proposed: {value: '0.25000'}}), ['value']);
  assert.deepEqual(editedFields({op: 'adjust', value: '0.25000', proposed: {value: '0.25000'}}), []);
});

test('a new item\'s title and description are editable in the draft', async () => {
  const { editableFields, fieldValue, editValues, editedFields } = await import('../src/model.js');
  const c = {op: 'add_item', item: {item_id: 9000001, title: 'B', caption: 'd2'}, proposed: {item: {item_id: 9000001, title: 'A', caption: 'd'}}};
  assert.deepEqual(editableFields('add_item'), ['title', 'description']);
  assert.equal(fieldValue(c, 'description'), 'd2');
  assert.deepEqual(editValues(c, {title: 'X'}), {item: {title: 'X'}});
  assert.deepEqual(editedFields(c), ['title', 'description']);
});
