// Saved preferences in a real browser, against the no-cost test provider (--provider mock): a change kept as a lasting
// preference is saved on Apply only, survives a reload, belongs to its user only, is forgotten on request, and Undo
// brings it back; a one-off change and a discarded draft save nothing.
//   node tests/browser/preferences.cjs http://127.0.0.1:8995 [path/to/playwright]
const assert = require('node:assert/strict');
const {chromium} = require(process.argv[3] || 'playwright');
const base = process.argv[2];
if (!base) throw new Error('Pass the loopback URL of a mock-mode app');

(async () => {
  const browser = await chromium.launch({channel: 'chrome', headless: true});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(20000);
    const get = async p => { const r = await page.request.get(base + '/api/' + p); assert.ok(r.ok(), await r.text()); return r.json(); };
    const users = (await get('users')).map(u => u.user_id);
    const U = users[6], OTHER = users[7];
    const memory = page.getByRole('region', {name: 'Memory'});
    const toUser = async u => { await page.locator('label.user select').selectOption(String(u)); await page.getByRole('heading', {name: /^(Your feed|Feed after Apply \(preview\))$/}).first().waitFor(); };
    const tick = async () => {   // the box saves through the server and re-renders: click, then wait until it reads ticked
      const cb = page.getByRole('checkbox', {name: /Save as a lasting preference/}); await cb.click();
      for (let i = 0; i < 50 && !(await cb.isChecked()); i++) await page.waitForTimeout(200);
      assert.ok(await cb.isChecked(), 'the lasting-preference box is ticked'); };
    const draftText = async text => { await page.getByRole('textbox', {name: 'Your request'}).fill(text); await page.getByRole('button', {name: 'Draft from text', exact: true}).click();
      await page.getByRole('heading', {name: 'Feed after Apply (preview)', exact: true}).waitFor(); };
    for (const u of [U, OTHER]) {       // a clean start for both users (changes, memory, open draft)
      const st = await get('state?user_id=' + u);
      if (st.latest_draft) await page.request.post(base + '/api/draft/discard', {data: {user_id: u, draft_id: st.latest_draft}});
      const r = await page.request.post(base + '/api/reset', {data: {user_id: u, memory: true}}); assert.ok(r.ok(), await r.text());
    }
    await page.goto(base);
    await toUser(U);
    const m0 = (await get('state?user_id=' + U)).memory.length;
    assert.equal(m0, 0);
    // a discarded draft saves nothing, even with the box ticked
    await draftText('more Pets');
    await tick();
    await page.getByRole('button', {name: 'Discard', exact: true}).click();
    await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor();
    assert.equal((await get('state?user_id=' + U)).memory.length, m0, 'Discard saves nothing');
    // a one-off change applied saves nothing
    await draftText('hide Social incident');
    await page.getByRole('button', {name: 'Apply', exact: true}).click(); await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor();
    assert.equal((await get('state?user_id=' + U)).memory.length, m0, 'a one-off change saves nothing');
    // a lasting preference is saved on Apply
    await draftText('more Pets');
    await tick();
    await page.getByRole('button', {name: 'Apply', exact: true}).click(); await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor();
    let s = await get('state?user_id=' + U);
    assert.equal(s.memory.length, m0 + 1); assert.equal(s.memory.at(-1).kind, 'preference');
    await memory.locator('.badge', {hasText: 'Lasting preference'}).first().waitFor();
    // reload: still there; the other user has nothing of it
    await page.reload(); await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor();
    assert.equal(await page.locator('label.user select').inputValue(), String(U));
    await memory.locator('.badge', {hasText: 'Lasting preference'}).first().waitFor();
    await toUser(OTHER);
    assert.ok(!(await get('state?user_id=' + OTHER)).memory.some(m => m.change === s.memory.at(-1).change), 'other user untouched');
    assert.equal(await memory.locator('.badge', {hasText: 'Lasting preference'}).count(), 0, 'other user shows no saved preference');
    await toUser(U);
    // forget it, then Undo brings it back
    await memory.getByRole('button', {name: 'Forget', exact: true}).last().click();
    await page.waitForFunction(async ([u, n]) => (await (await fetch('/api/state?user_id=' + u)).json()).memory.length === n, [U, m0]);
    await page.getByRole('button', {name: 'Undo the last change', exact: true}).click();
    await page.waitForFunction(async ([u, n]) => (await (await fetch('/api/state?user_id=' + u)).json()).memory.length === n, [U, m0 + 1]);
    // clean up: undo the applied preference and the one-off change
    for (let i = 0; i < 2; i++) { await page.getByRole('button', {name: 'Undo the last change', exact: true}).click(); await page.waitForTimeout(800); }
    s = await get('state?user_id=' + U);
    assert.equal(s.changes.length, 0, 'back to no applied changes');
    console.log('PASS preferences: saved on Apply only, survives reload, per user, Forget and Undo');
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
