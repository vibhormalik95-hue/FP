// Review A4-F4: a new item has no ranker score; the card says where its score comes from.
import test from 'node:test';
import assert from 'node:assert/strict';
import { scoreLine } from '../src/model.js';

test('a new item is not shown with a ranker score', () => {
  const s = scoreLine({score: 0.48499, base: 0.48499, origin: 'added by you'});
  assert.ok(!s.includes('ranker 0.48499') && s.includes('no ranker score'), s);
});

test('a KuaiRec item keeps its ranker score line', () => {
  assert.match(scoreLine({score: 0.9, base: 0.7, origin: 'kuairec'}), /ranker 0\.70000 \+ 0\.20000/);
});
