// Narrow Results regression against the built app and its no-cost mock provider.
// node tests/browser/results-preview.cjs http://127.0.0.1:PORT [path/to/playwright]
const assert = require('node:assert/strict');
const {chromium} = require(process.argv[3] || 'playwright');
const base = process.argv[2];
if (!base) throw new Error('Pass the loopback URL of an isolated mock-mode app');
const user = '3332';

(async () => {
  const browser = await chromium.launch({channel: 'chrome', headless: true});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(18000);
    const get = async (path, body) => {
      const r = body ? await page.request.post(base + '/api/' + path, {data: body}) : await page.request.get(base + '/api/' + path);
      assert.ok(r.ok(), await r.text());
      return r.json();
    };
    const state = () => get('state?user_id=' + user);
    const feedTab = page.getByRole('tab', {name: 'Feed', exact: true});
    const resultsTab = page.getByRole('tab', {name: 'Results', exact: true});
    const live = page.getByRole('region', {name: 'Live feed results'});
    const preview = live.locator('thead th', {hasText: /^Preview \(not applied\)$/});   // (a role lookup of th never matched)
    const previewMoves = page.getByRole('region', {name: 'Preview item movements (not applied)'});
    const onResults = async () => { await resultsTab.click(); await live.waitFor(); };
    const noPreview = async () => { await live.waitFor(); assert.equal(await preview.count(), 0); };
    await page.goto(base);
    await page.locator('label.user select').selectOption(user);
    await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor();
    const before = (await state()).feed.ranked_ids;
    assert.equal(before.length, 2593);
    const firstNamed = 'hide Social incident';
    const draftLanguage = async () => {
      await page.getByPlaceholder('For example:', {exact: false}).fill(firstNamed);
      await page.getByRole('button', {name: 'Draft from text', exact: true}).click();
      await page.getByRole('heading', {name: 'Feed after Apply (preview)', exact: true}).waitFor();
    };
    await draftLanguage();
    const initial = await state();
    assert.deepEqual(initial.feed.ranked_ids, before);
    const draft = await get('draft?user_id=' + user + '&draft_id=' + initial.latest_draft);
    await onResults();
    await preview.waitFor();
    const res = await get('results?user_id=' + user + '&draft_id=' + draft.draft_id + '&draft_rev=' + draft.rev);
    assert.deepEqual(res.live.preview.ranking_top, draft.after.items.map(i => i.item_id));
    assert.deepEqual(res.live.applied.ranking_top, before.slice(0, 10));
    assert.ok(await previewMoves.locator('li').count());
    assert.equal(await page.getByText(/Experiment 1|historical receipt/i).count(), 0);
    await page.getByRole('region', {name: 'Paper comparison'}).waitFor();
    const switchTo = (await get('users')).find(u => String(u.user_id) !== user).user_id;
    await page.locator('label.user select').selectOption(String(switchTo));
    await noPreview();
    await page.locator('label.user select').selectOption(user);
    await preview.waitFor();
    assert.deepEqual((await state()).feed.ranked_ids, before);
    await feedTab.click();
    await page.getByRole('button', {name: 'Discard', exact: true}).click();
    await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor();
    await onResults();
    await noPreview();

    // Superseded from a different tab/client: the exact draft revision no longer matches.
    await feedTab.click();
    await draftLanguage();
    const pending = await state();
    const stale = await get('draft?user_id=' + user + '&draft_id=' + pending.latest_draft);
    const competitor = await get('draft', {user_id: Number(user), changes: [{op: 'place', item_id: before[4], position: 1}]});
    await get('apply', {user_id: Number(user), draft_id: competitor.draft_id, draft_rev: competitor.rev});
    await onResults();
    await page.getByText('This preview is no longer current.', {exact: false}).waitFor();
    assert.equal(await preview.count(), 0);
    const staleRes = await get('results?user_id=' + user + '&draft_id=' + stale.draft_id + '&draft_rev=' + stale.rev);
    assert.equal(staleRes.live.preview_state, 'stale');

    // Reload to synchronize the foreground tab, then exercise Apply and Undo via the UI.
    await page.reload();
    await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor();
    await page.getByRole('button', {name: 'Undo the last change', exact: true}).click();
    await page.waitForFunction(async ([u, n]) => {
      const s = await (await fetch('/api/state?user_id=' + u)).json(); return s.feed.ranked_ids[0] === n;
    }, [user, before[0]]);
    await draftLanguage();
    const current = await state();
    const toApply = await get('draft?user_id=' + user + '&draft_id=' + current.latest_draft);
    const expected = toApply.after.items.map(i => i.item_id);
    await page.getByRole('button', {name: 'Apply', exact: true}).click();
    await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor();
    await onResults();
    await noPreview();
    assert.deepEqual((await state()).feed.ranked_ids.slice(0, 10), expected);
    await feedTab.click();
    await page.getByRole('button', {name: 'Undo the last change', exact: true}).click();
    await page.waitForFunction(async ([u, n]) => {
      const s = await (await fetch('/api/state?user_id=' + u)).json(); return s.feed.ranked_ids[0] === n;
    }, [user, before[0]]);
    await onResults();
    await noPreview();
    assert.deepEqual((await state()).feed.ranked_ids, before);
    console.log('PASS Results: language preview, actual ranking and movement, user switch, Discard, stale draft, Apply and Undo');
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
