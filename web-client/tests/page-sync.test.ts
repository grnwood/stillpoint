import { test } from 'node:test';
import assert from 'node:assert/strict';
import { hasPageEdits, reconcilePageContent } from '../src/lib/page-sync.ts';

test('opening or refreshing unchanged content does not schedule a save', () => {
  const initial = reconcilePageContent(null, null, 'original');
  assert.deepEqual(initial, { content: 'original', conflict: false });
  assert.equal(hasPageEdits(initial.content, 'original'), false);
  const refreshed = reconcilePageContent('original', 'original', 'changed on server');
  assert.deepEqual(refreshed, { content: 'changed on server', conflict: false });
  assert.equal(hasPageEdits(refreshed.content, 'changed on server'), false);
});

test('real edits are saved against their original server version', () => {
  const draft = reconcilePageContent('local draft', 'original', 'original');
  assert.deepEqual(draft, { content: 'local draft', conflict: false });
  assert.equal(hasPageEdits(draft.content, 'original'), true);
  assert.equal(hasPageEdits(draft.content, 'local draft'), false);
});

test('matching local and remote content is clean even if metadata changed', () => {
  const matching = reconcilePageContent('same text', 'original', 'same text');
  assert.deepEqual(matching, { content: 'same text', conflict: false });
  assert.equal(hasPageEdits(matching.content, 'same text'), false);
});

test('only a divergent draft and server change produce a conflict', () => {
  assert.deepEqual(reconcilePageContent('local draft', 'original', 'remote draft'), {
    content: 'local draft', conflict: true,
  });
  assert.equal(hasPageEdits('unverified cache', null), false);
});
