// Browser acceptance of the one-feed app. A clean browser, no saved state. Each step checks the server state
// (item ids, order, scores, eligibility, changes) before Preview, after Apply and after Undo; a banner is not proof.
//   node tests/browser/acceptance.cjs --url http://127.0.0.1:8993 --user 21 --out runs/acceptance [--live] [--nomodel-url URL]
//   (--live sends paid model requests: start that server with --max-calls 60; the full live run used 57 calls)
// Needs Playwright (npm install --no-save playwright@1.56.1) and a Chrome or Chromium.
const fs = require('fs'), path = require('path');
const arg = (k, d) => { const i = process.argv.indexOf('--' + k); return i > 0 ? process.argv[i + 1] : d; };
const BASE = arg('url', null), USER = String(arg('user', '21')), OUT = arg('out', 'runs/acceptance');
const LIVE = process.argv.includes('--live'), NOMODEL = arg('nomodel-url', null);
if (!BASE) { console.error('--url is required (no default), e.g. --url http://127.0.0.1:8993' + (LIVE ? '; with --live use the capped live server, e.g. http://127.0.0.1:8991' : '')); process.exit(2); }
let chromium; try { ({ chromium } = require('playwright')); } catch (e) { ({ chromium } = require(arg('playwright', 'playwright'))); }
fs.mkdirSync(OUT, {recursive: true});
const results = [];
const check = (name, ok, detail) => { results.push({name, ok: !!ok, detail}); console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${ok ? '' : '  ' + String(JSON.stringify(detail)).slice(0, 400)}`); };

(async () => {
  const browser = await chromium.launch({channel: arg('channel', 'chrome'), headless: true});
  const ctx = await browser.newContext({viewport: {width: 1400, height: 1000}});
  const page = await ctx.newPage();
  const errors = []; page.on('pageerror', e => errors.push(String(e)));
  const api = (p, body) => page.evaluate(async ([p, body]) => { const r = await fetch('/api/' + p, body ? {method: 'POST', headers: {'content-type': 'application/json'}, body: JSON.stringify(body)} : {}); return {status: r.status, body: await r.json().catch(() => null)}; }, [p, body]);
  const state = async () => (await api(`state?user_id=${USER}`)).body;
  const sig = s => JSON.stringify({ids: s.feed.ranked_ids, scores: s.feed.scores, eligible: s.feed.eligible, changes: s.changes.map(c => c.text), custom: s.custom, added: s.added.map(a => a.item_id), dials: s.dials, memory: s.memory});
  const shot = n => page.screenshot({path: path.join(OUT, n + '.png'), fullPage: true});
  const wait = ms => page.waitForTimeout(ms);
  const idle = async (ms = 900000) => { const t = Date.now(); await wait(300); while (await page.locator('.stage').count()) { if (Date.now() - t > ms) throw new Error('timeout'); await wait(300); } await wait(400); };
  const draftTexts = () => page.locator('section[aria-label="Draft"] .change-head b').allInnerTexts();
  const cardIds = () => page.locator('.feed .card').evaluateAll(cs => cs.map(c => Number(c.dataset.item)));
  const by = page.locator('form[aria-label="Change by hand"]');
  const pickSearch = async (scope, q, text) => { await scope.locator('.search input').first().fill(q); await wait(600); await scope.locator('.search-list button', {hasText: text}).first().click(); };
  const applyAndCheck = async (name, expectFn) => {
    const s0 = await state();
    await page.getByRole('button', {name: 'After'}).click();
    const s1 = await state(); check(`${name}: Preview leaves the state unchanged`, sig(s0) === sig(s1));
    await page.getByRole('button', {name: 'Apply', exact: true}).dblclick(); await idle();   // a double click must apply once
    const s2 = await state(); check(`${name}: Apply commits once`, s2.version === s0.version + 1, {v0: s0.version, v2: s2.version});
    if (expectFn) await expectFn(s2);
    return s0;
  };
  const undoAndCheck = async (name, s0) => {
    await page.getByRole('button', {name: 'Undo the last change'}).click(); await idle();
    const s3 = await state(); check(`${name}: Undo restores ids, order, scores, eligibility and changes`, sig(s3) === sig(s0));
  };

  // 1. load, defaults
  await page.goto(BASE, {waitUntil: 'networkidle'});
  await page.locator('label.user select').selectOption(USER); await wait(1500);
  const st = (await api('status')).body;
  check('status line names the ranker and the model', (await page.locator('.status').innerText()).includes(st.ranker));
  const s0 = await state();
  check('default: nothing applied, neutral memory, default dials 0.25000', s0.changes.length === 0 && s0.memory.length === 0 && s0.dials.like_weight === '0.25000' && s0.dials.dislike_weight === '0.25000');
  check('day one shows ten cards', (await cardIds()).length === 10);
  check('memory shows its neutral state', (await page.locator('section[aria-label="Memory"]').innerText()).includes('Nothing saved'));
  await shot('01-load');

  // 2. smallest step by hand
  await by.locator('select').first().selectOption('adjust');
  await pickSearch(by, 'Health', 'Health');
  await by.getByRole('textbox', {name: 'Amount (0.00001 to 1)', exact: true}).fill('0.00001');
  await by.getByRole('button', {name: 'Add to draft'}).click(); await idle();
  check('manual 0.00001 appears in the draft exactly', (await draftTexts()).includes("Show more +0.00001: KuaiRec category 'Health'"));
  check('the draft says what Apply will save (nothing for a one-off change)', /Saved to memory on Apply:\s*nothing/.test(await page.locator('section[aria-label="Draft"]').innerText()));
  const aff = await page.locator('section[aria-label="Draft"] .affected summary').first().innerText();
  { const m = /(\d+) items? match this change · (\d+) change rank/.exec(aff || ''); check('a tiny change reports items that keep their rank (matched minus moved)', Boolean(m) && Number(m[2]) < Number(m[1]), aff); }
  let base0 = await applyAndCheck('0.00001 boost', async s => {
    const ch = s.changes[0]; check('stored value is "0.00001"', ch.value === '0.00001', ch);
    const it = s.feed.items.find(i => i.categories.includes('Health')) || null;
    if (it) check('score = ranker + 0.00001 exactly (display 5 dp)', Math.abs(it.score - it.base - 0.00001) < 1e-9, it);
  });
  await undoAndCheck('0.00001 boost', base0);

  // 3. invalid input in the manual form
  await by.locator('select').first().selectOption('adjust');
  await pickSearch(by, 'Health', 'Health');
  await by.getByRole('textbox', {name: 'Amount (0.00001 to 1)', exact: true}).fill('0.000001');
  await by.getByRole('button', {name: 'Add to draft'}).click(); await wait(300);
  check('invalid value is explained and nothing is drafted', (await by.locator('.field-error').count()) > 0 && (await page.locator('section[aria-label="Draft"]').count()) === 0);
  await by.getByRole('textbox', {name: 'Amount (0.00001 to 1)', exact: true}).fill('0.25');

  // 4. card tools: thumbs (dials), place, hide, then compounded Apply and Undo
  await page.locator('form[aria-label="Thumbs dials"]').getByRole('textbox', {name: 'Thumbs up adds', exact: true}).fill('0.00002');
  await page.locator('form[aria-label="Thumbs dials"]').getByRole('textbox', {name: 'Thumbs down subtracts', exact: true}).fill('0.70000');
  await page.getByRole('button', {name: 'Save dials'}).click(); await idle();
  check('distinct thumbs dials stored', JSON.stringify((await state()).dials) === JSON.stringify({like_weight: '0.00002', dislike_weight: '0.70000'}));
  const ids = await cardIds();
  await page.getByRole('button', {name: `Thumbs down item ${ids[0]}`}).click(); await idle();
  await page.getByRole('button', {name: `Thumbs up item ${ids[5]}`}).click(); await idle();
  await page.getByLabel(`Rank for item ${ids[9]}`).fill('2'); await page.locator(`.card[data-item="${ids[9]}"] form button`).click(); await idle();
  await page.getByRole('button', {name: `Hide item ${ids[1]}`}).click(); await idle();
  const dt = await draftTexts();
  check('card tools add to one draft with the dial weights', dt.includes(`Thumbs down -0.70000: item ${ids[0]}`) && dt.includes(`Thumbs up +0.00002: item ${ids[5]}`) && dt.includes(`Place item ${ids[9]} at #2`) && dt.includes(`Hide: item ${ids[1]}`), dt);
  const preview = await cardIds(); check('preview shows the placed item at #2', preview[1] === ids[9], preview);
  base0 = await applyAndCheck('card tools', async s => {
    check('applied feed: placed #2, hidden gone', s.feed.ranked_ids[1] === ids[9] && !s.feed.ranked_ids.includes(ids[1]), s.feed.ranked_ids.slice(0, 10));
  });
  // compounded: a second Apply on top, then two Undos
  await by.locator('select').first().selectOption('count');
  await pickSearch(by, 'Travel', 'Travel / Tourism');
  await by.getByLabel('At least').fill('3');
  await by.getByRole('button', {name: 'Add to draft'}).click(); await idle();
  const mid = await applyAndCheck('count target on top of card tools', async s => {
    const n = s.feed.items.filter(i => i.categories.includes('Travel / Tourism')).length; check('count target met in the top ten', n >= 3, n);
  });
  await undoAndCheck('compounded Undo 1 of 2', mid);
  await undoAndCheck('compounded Undo 2 of 2', base0);
  await page.locator('form[aria-label="Thumbs dials"]').getByRole('textbox', {name: 'Thumbs up adds', exact: true}).fill('0.25');
  await page.locator('form[aria-label="Thumbs dials"]').getByRole('textbox', {name: 'Thumbs down subtracts', exact: true}).fill('0.25');
  await page.getByRole('button', {name: 'Save dials'}).click(); await idle();

  // 4b. Full Feed: same ranking as the top ten, every eligible item reachable, card tools work beyond rank 10
  {
    const sF = await state();
    await page.getByRole('tab', {name: 'Full feed'}).click(); await wait(1200);
    const first = await cardIds();
    check('Full feed ranks 1-10 = Top 10', JSON.stringify(first.slice(0, 10)) === JSON.stringify(sF.feed.ranked_ids.slice(0, 10)), first.slice(0, 10));
    check('Full feed page 1 = full ranking 1-50', JSON.stringify(first) === JSON.stringify(sF.feed.ranked_ids.slice(0, 50)));
    await page.getByRole('button', {name: 'Last', exact: true}).first().click(); await wait(1200);
    const last = await cardIds();
    check('last Full feed page ends with the last eligible item', last[last.length - 1] === sF.feed.ranked_ids[sF.feed.eligible - 1] && (await page.locator('.pager span').first().innerText()).includes(`of ${sF.feed.eligible}`), {last: last.slice(-1), want: sF.feed.ranked_ids[sF.feed.eligible - 1]});
    const deep = sF.feed.ranked_ids[499];
    await page.getByLabel('Find item by id').fill(String(deep)); await page.getByRole('button', {name: 'Find item'}).click(); await wait(1200);
    check('Find item reaches rank 500', (await page.locator(`.card[data-item="${deep}"] .card-head b`).innerText()) === '#500');
    await page.getByLabel(`Rank for item ${deep}`).fill('3'); await page.locator(`.card[data-item="${deep}"] form button`).click(); await idle();
    check('a card at rank 500 can be placed by hand', (await draftTexts()).includes(`Place item ${deep} at #3`), await draftTexts());
    const bF = await applyAndCheck('place an item from rank 500', async s => check('item from rank 500 is at #3', s.feed.ranked_ids[2] === deep, s.feed.ranked_ids.slice(0, 5)));
    await page.getByRole('button', {name: 'First', exact: true}).first().click(); await wait(1200);
    check('Full feed after Apply shows it at #3', (await cardIds())[2] === deep);
    await undoAndCheck('place from rank 500', bF);
    // switching user: the previous user's notice is not shown for the next user, and each user keeps its own state
    check('the Undo notice is shown for this user', (await page.locator('.notice').count()) === 1);
    const other = (await api('users')).body.map(u => String(u.user_id)).find(u => u !== USER);
    const otherBefore = (await api(`state?user_id=${other}`)).body;
    if (await page.getByLabel('Your request').isEnabled()) await page.getByLabel('Your request').fill('typed for this user, not sent');   // disabled without a model
    await page.locator('label.user select').selectOption(other); await wait(1500);
    check('after switching user no notice from the previous user remains', (await page.locator('.notice').count()) === 0);
    check('after switching user the unsent request text is not carried over', (await page.getByLabel('Your request').inputValue()) === '');
    check('the other user is untouched', JSON.stringify((await api(`state?user_id=${other}`)).body.feed.ranked_ids) === JSON.stringify(otherBefore.feed.ranked_ids) && otherBefore.changes.length === 0);
    await page.locator('label.user select').selectOption(USER); await wait(1500);
    check('switching back shows this user unchanged', sig(await state()) === sig(bF));
    await page.getByRole('tab', {name: 'Top 10'}).click(); await wait(800);
    check('Top 10 view is back', (await cardIds()).length === 10);
  }

  // 5. exception, new category by hand, hide it
  await by.locator('select').first().selectOption('hide');
  await pickSearch(by, 'Social incident', 'Social incident');
  const keep = (await state()).feed.items.find(i => i.categories.includes('Social incident'));
  if (keep) {
    await by.locator('details.except summary').click();
    await by.locator('details.except .search input').fill(String(keep.item_id)); await wait(600);
    await by.locator('details.except .search-list button', {hasText: `Item ${keep.item_id}`}).first().click();
  }
  await by.getByRole('button', {name: 'Add to draft'}).click(); await idle();
  base0 = await applyAndCheck('hide with an exception', async s => {
    const left = s.feed.items.filter(i => i.categories.includes('Social incident')).map(i => i.item_id);
    check('only the excepted item of the hidden category remains', keep ? left.length === 1 && left[0] === keep.item_id : left.length === 0, left);
  });
  await undoAndCheck('hide with an exception', base0);

  // 6. new items are a title and a description only: no file control anywhere on the page
  check('no file picker or upload control on the page', (await page.locator('input[type=file]').count()) === 0);
  await by.locator('select').first().selectOption('add_item');
  check('the new-item form says title and description only', /title and a description only/.test(await by.innerText()));

  // 7. a new item with metadata only (no file), placed at #2: unique id, metadata, availability, rank, Undo
  await by.locator('select').first().selectOption('add_item');
  await by.getByRole('textbox', {name: 'Title', exact: true}).fill('Bike chain');
  await by.getByRole('textbox', {name: 'Description', exact: true}).fill('A chain.');
  await by.getByLabel('Place at rank (optional)').fill('2');
  await by.getByRole('button', {name: 'Add to draft'}).click(); await idle();
  const pre7 = await state();
  const row7 = page.locator('section[aria-label="Draft"] li.change').first();
  await row7.getByRole('textbox', {name: 'Title', exact: true}).fill('Mending a bike chain');   // edit in the draft, then Update
  await row7.getByRole('textbox', {name: 'Description', exact: true}).fill('Fixing a broken bike chain at the roadside with a chain tool.');
  await row7.getByRole('button', {name: 'Update'}).click(); await idle();
  check('the drafted item can be edited and keeps its placement', (await draftTexts()).some(t => /^Place item 9\d{6} at #2$/.test(t)) && (await draftTexts()).includes("Add item 'Mending a bike chain' to the demo catalogue"), await draftTexts());
  base0 = await applyAndCheck('metadata-only item at #2', async s => {
    const it = s.feed.items[1];
    const ids = new Set([...s.feed.ranked_ids]);
    check('metadata-only item is #2 with its title and description', it.title === 'Mending a bike chain' && /chain tool/.test(it.caption) && it.origin === 'added by you', it);
    check('it has a new unique id outside KuaiRec and is eligible', it.item_id >= 9000000 && ids.size === s.feed.ranked_ids.length && s.feed.eligible === pre7.feed.eligible + 1 && s.feed.catalogue === st.catalogue + 1);
  });
  await undoAndCheck('metadata-only item', base0);
  check('Undo removes the item', !(await state()).feed.ranked_ids.some(i => i >= 9000000));
  check('the page has no video-generation control', !(await by.locator('select').first().innerText()).toLowerCase().includes('generat'));

  // 8. watch rule and the offline replay
  await by.locator('select').first().selectOption('watch');
  await pickSearch(by, 'Pets', 'Pets');
  await by.getByRole('spinbutton', {name: 'Rank', exact: true}).fill('1');
  await by.getByRole('button', {name: 'Add to draft'}).click(); await idle();
  base0 = await applyAndCheck('watch rule');
  let fired = null;
  for (let k = 0; k < 4 && !fired; k++) {
    await page.getByRole('button', {name: /Bring in the next arrival/}).click(); await idle();
    const s = await state(); const last = s.watch_log.at(-1); if (last.fired.length) fired = {s, last};
  }
  check('a matching later arrival is placed at #1 by the watch rule', fired && fired.s.feed.ranked_ids[0] === fired.last.item_id, fired && fired.last);
  await page.getByRole('button', {name: 'Reset this user'}).click(); await page.getByRole('button', {name: 'Yes, reset'}).click(); await idle();
  const sr = await state(); check('Reset clears changes, categories, arrivals', sr.changes.length === 0 && sr.added.length === 0 && Object.keys(sr.custom).length === 0);
  check('Reset restores the day-one ranking', JSON.stringify(sr.feed.ranked_ids) === JSON.stringify(s0.feed.ranked_ids));
  await page.getByRole('button', {name: 'Undo the last change'}).click(); await idle();
  check('Undo after Reset brings the arrivals and the watch back', (await state()).added.length > 0);
  await page.getByRole('button', {name: 'Reset this user'}).click(); await page.getByRole('button', {name: 'Yes, reset'}).click(); await idle();

  // 9. stale draft: refused with a reason, recomputed on request; reload keeps the server state
  await by.locator('select').first().selectOption('hide'); await pickSearch(by, 'Pets', 'Pets');
  await by.getByRole('button', {name: 'Add to draft'}).click(); await idle();
  const other = (await api('draft', {user_id: Number(USER), changes: [{op: 'sort', by: 'ranker'}]})).body;
  await api('apply', {user_id: Number(USER), draft_id: other.draft_id});      // another tab applies first
  const sStale = await state();
  await page.getByRole('button', {name: 'Apply', exact: true}).click(); await idle();
  check('stale draft: Apply is refused and explained, state unchanged', (await page.locator('.alert').first().innerText()).includes('feed changed') && sig(sStale) === sig(await state()));
  check('stale draft: the page offers to recompute', (await page.getByRole('button', {name: 'Recompute on the current feed'}).count()) === 1);
  {   // a hand change while the open draft is stale does not silently replace the draft (recheck 6)
    const before9 = await draftTexts();
    await by.locator('select').first().selectOption('sort'); await by.getByRole('button', {name: 'Add to draft'}).click(); await idle();
    check('stale draft: a hand change is refused with a reason and the draft is kept',
      (await page.locator('.alert').first().innerText()).includes('out of date') && JSON.stringify(await draftTexts()) === JSON.stringify(before9), await draftTexts());
  }
  await page.getByRole('button', {name: 'Recompute on the current feed'}).click(); await idle();
  const b9 = await applyAndCheck('recomputed draft');
  check('recomputed draft applied on top of the other change', (await state()).changes.map(c => c.text).join('|') === "Sort by the ranker's score only|Hide: KuaiRec category 'Pets'");
  await by.locator('select').first().selectOption('sort');
  await by.getByRole('button', {name: 'Add to draft'}).click(); await idle();        // an open draft during the reload
  await page.reload({waitUntil: 'networkidle'}); await wait(1500);
  check('reload keeps the chosen user', (await page.locator('label.user select').inputValue()) === USER);
  check('reload shows the applied state from the server', (await page.locator('section[aria-label="Applied changes"]').innerText()).includes("Sort by the ranker"));
  check('reload brings back the open draft', (await page.locator('section[aria-label="Draft"]').count()) === 1);
  {
    const s9 = await state();
    const openId = s9.latest_draft || (await page.evaluate(u => localStorage.getItem(`fc.draft.${u}`), USER) || '').replace(/"/g, '');
    const deepItem = s9.feed.ranked_ids[30];
    const ed = await api('draft/edit', {user_id: Number(USER), draft_id: openId, add: [{op: 'place', item_id: deepItem, position: 2}]});   // another tab edits it
    check('another tab can edit the open draft', ed.status === 200, ed.body);
    await page.getByRole('button', {name: 'Apply', exact: true}).click(); await idle();
    check('a draft edited in another tab: Apply is refused and explained, state unchanged',
      (await page.locator('.alert').first().innerText()).includes('changed after this page showed it') && sig(s9) === sig(await state()));
    check('a draft edited in another tab: the page now shows the edited draft', (await draftTexts()).includes(`Place item ${deepItem} at #2`), await draftTexts());
  }
  const dv = (await state()).version;
  await page.getByRole('button', {name: 'Discard'}).click(); await idle();
  check('Discard changes no state', (await state()).version === dv && (await page.locator('section[aria-label="Draft"]').count()) === 0);
  await undoAndCheck('recomputed draft', b9);
  await page.getByRole('button', {name: 'Undo the last change'}).click(); await idle();
  check('back at day one after the Undos', JSON.stringify((await state()).feed.ranked_ids) === JSON.stringify(s0.feed.ranked_ids));

  // 10. keyboard and narrow layout
  await page.setViewportSize({width: 390, height: 844}); await wait(500);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check('narrow layout has no sideways scroll', overflow <= 0, overflow); await shot('10-narrow');
  await page.keyboard.press('Tab'); await page.keyboard.press('Tab');
  check('keyboard focus is visible on controls', await page.evaluate(() => !!document.activeElement && document.activeElement !== document.body));
  await page.setViewportSize({width: 1400, height: 1000});

  // 11. Results tab
  await page.getByRole('tab', {name: 'Results'}).click(); await wait(1500);
  const rt = await page.locator('.results').innerText();
  check('Results shows day one and applied with the study metrics', /Day one/.test(rt) && /HR@1/.test(rt) && /NDCG@10/.test(rt) && /Fill rate/.test(rt));
  check('Results keeps the saved study apart from this feed, with its denominators', /Saved study: manual vs language controls/.test(rt)
    && /12 \/ 12/.test(rt) && /\b199\b/.test(rt) && /\b68\b/.test(rt) && /\b48\b/.test(rt) && /6 of 6 tasks/.test(rt) && /5 of 6/.test(rt)
    && /not on this feed/.test(rt) && !/Experiment 1|Frozen study/.test(rt), rt.slice(-600));
  await shot('11-results');
  await page.getByRole('tab', {name: 'Feed'}).click(); await wait(800);

  // 12. language route (live model only)
  if (LIVE) {
    const ask = async (text, revise = false) => {
      const box = page.getByLabel('Your request'); await box.fill(text);
      const cb = page.getByLabel(/Revise the current draft/); if (await cb.count()) { if (revise !== await cb.isChecked()) await cb.click(); }
      await box.press('Control+Enter'); await idle();
    };
    const sG = await state();
    await ask('God is real');
    let t = await draftTexts();
    // A statement, not a change: either a category draft (members found) or no draft with a plain reply (nothing
    // matches). Never a guessed feed action, never a silent change.
    if (t.length) {
      check('“God is real”: a category draft and no guessed feed action', t.every(x => x.startsWith('New category')), t);
      const s1 = await state(); await page.getByRole('button', {name: 'Discard'}).click();
      check('discarding saves nothing to memory', (await state()).memory.length === 0 && sig(s1) === sig(await state()));
    } else {
      // the reply is a notice, or (when it offers options) the "The model says:" panel with them (review D3)
      const note = (await page.locator('.notice').count()) ? await page.locator('.notice').innerText()
        : (await page.locator('form[aria-label="Change in your own words"] .assumption').count()) ? await page.locator('form[aria-label="Change in your own words"] .assumption').innerText() : '';
      check('“God is real”: no draft, a plain reply, nothing changed or saved', note.length > 20 && sig(sG) === sig(await state()) && (await state()).memory.length === 0, note);
    }
    await ask('fraud, scam videos');
    t = await draftTexts();
    check('“fraud, scam videos”: draft shown; any action is explicit, never an unasked Show only', t.length >= 1 && !t.some(x => x.startsWith('Show only')), t);
    const cat = await page.locator('section[aria-label="Draft"]').innerText();
    check('new category shows how many items match and how', /Members: \d+ items? \(of \d+ items with text\)/.test(cat), cat.slice(0, 300));
    await page.getByRole('button', {name: 'Discard'}).click();
    await ask('A bit more pets, and hide cosplay.');
    t = await draftTexts();
    const pets = t.find(x => /Show more .*Pets/.test(x));
    check('compound request drafts both parts', pets && t.some(x => /Hide: .*Cosplay/i.test(x)), t);
    await ask('Make the pets part stronger, 0.5 exactly.', true);
    const t2 = await draftTexts();
    check('follow-up edits one part and keeps the rest', t2.some(x => /Show more \+0\.50000: .*Pets/.test(x)) && t2.some(x => /Hide: .*Cosplay/i.test(x)), t2);
    const b0 = await applyAndCheck('language draft');
    await undoAndCheck('language draft', b0);
    await ask('Hide videos about underwater basket weaving championships.');
    const z = await page.locator('section[aria-label="Draft"], .notice').first().innerText().catch(() => '');
    check('no-match request: a draft with zero matches or a clear explanation', /0 of|0 items|no |zero|not/i.test(z), z.slice(0, 300));
    if (await page.getByRole('button', {name: 'Discard'}).count()) await page.getByRole('button', {name: 'Discard'}).click();

    // New items from language: metadata only, placed only when a rank is asked for (unfamiliar wording)
    const asks = [['Create a video about repairing a torn jacket and put it first', 1, /jacket/i],
                  ['Could you add a little clip where someone teaches folding paper cranes? Slot it in at number two.', 2, /crane/i],
                  ['Add a new video of a street musician playing the erhu in a subway station.', null, /erhu|musician/i]];
    for (const [text, want, word] of asks) {
      const s0n = await state();
      await ask(text);
      const dd = (await api(`draft?user_id=${USER}&draft_id=${await page.evaluate(u => localStorage.getItem('fc.draft.' + u), USER)}`)).body;
      const ops = (dd?.changes || []).map(c => c.op);
      const add = (dd?.changes || []).find(c => c.op === 'add_item');
      const place = (dd?.changes || []).find(c => c.op === 'place');
      const touches = (dd?.changes || []).filter(c => (c.op === 'item' || c.op === 'adjust') && add && c.item_id === add.item.item_id);
      check(`“${text.slice(0, 40)}…”: one add_item with matching metadata`, add && word.test(add.item.title + ' ' + add.item.caption) , dd?.changes?.map(c => c.text));
      check(`“${text.slice(0, 40)}…”: no category or tag the request did not ask for`, add && !(add.item.kuairec_categories || []).length && !(add.item.tags || []).length, add && [add.item.kuairec_categories, add.item.tags]);
      check(`“${text.slice(0, 40)}…”: placement ${want ? '#' + want : 'none'} and no substituted boost`, (want ? place && place.item_id === add.item.item_id && place.position === want : !place) && touches.length === 0, ops);
      check(`“${text.slice(0, 40)}…”: Preview leaves the saved state unchanged`, sig(s0n) === sig(await state()));
      if (want === 1) {   // a follow-up renames the drafted item; its id and placement must stay
        await ask('Rename that new video to "Patching a jacket elbow" and keep everything else.', true);
        const dr = (await api(`draft?user_id=${USER}&draft_id=${await page.evaluate(u => localStorage.getItem('fc.draft.' + u), USER)}`)).body;
        const a2 = dr.changes.find(c => c.op === 'add_item'), p2 = dr.changes.find(c => c.op === 'place');
        check('follow-up rename keeps the item id and its placement', a2 && /elbow/i.test(a2.item.title) && a2.item.item_id === add.item.item_id && p2 && p2.item_id === add.item.item_id && p2.position === 1, dr.changes.map(c => c.text));
        check('follow-up rename: Preview leaves the saved state unchanged', sig(s0n) === sig(await state()));
      }
      if (add) {
        await page.getByRole('button', {name: 'Apply', exact: true}).click(); await idle();
        const s1n = await state();
        const r = s1n.feed.ranked_ids.indexOf(add.item.item_id) + 1;
        check(`“${text.slice(0, 40)}…”: after Apply the item is available at ${want ? '#' + want : 'its ranker position'}`, want ? r === want : r > 0 && r !== 1 && s1n.added.some(a => a.item_id === add.item.item_id), r);
        await page.getByRole('button', {name: 'Undo the last change'}).click(); await idle();
        check(`“${text.slice(0, 40)}…”: Undo removes the item and restores ids, order, scores and controls`, sig(s0n) === sig(await state()));
      } else if (await page.getByRole('button', {name: 'Discard'}).count()) await page.getByRole('button', {name: 'Discard'}).click();
    }
    // "newest": items added to the demo catalogue first; no invented KuaiRec dates
    await by.locator('select').first().selectOption('add_item');
    await by.getByRole('textbox', {name: 'Title', exact: true}).fill('Older own item'); await by.getByRole('button', {name: 'Add to draft'}).click(); await idle();
    await page.getByRole('button', {name: 'Apply', exact: true}).click(); await idle();
    await page.getByRole('button', {name: /Bring in the next arrival/}).click(); await idle();
    const sNew = await state();
    await ask('Show me the newest videos first.');
    const dn = (await api(`draft?user_id=${USER}&draft_id=${await page.evaluate(u => localStorage.getItem('fc.draft.' + u), USER)}`)).body;
    const tops = (dn?.after?.items || []).slice(0, 3).map(i => i.origin);
    check('“newest”: a sort by newest, with the added demo items first', dn?.changes?.some(c => c.op === 'sort' && c.by === 'newest') && tops[0] === 'arrival (offline replay)' && tops[1] === 'added by you' && tops[2] === 'kuairec', {changes: dn?.changes?.map(c => c.text), tops});
    const words = [dn?.notes, dn?.assumptions, dn?.changes?.map(c => [c.why, c.assumption])].flat(3).filter(Boolean).join(' ');
    check('“newest”: no upload date is claimed for KuaiRec items', !/\b(19|20)\d\d-\d\d-\d\d\b|uploaded on|upload date of/i.test(words) || /no (upload )?date/i.test(words), words.slice(0, 400));
    check('“newest”: Preview leaves the saved state unchanged', sig(sNew) === sig(await state()));
    if (await page.getByRole('button', {name: 'Discard'}).count()) await page.getByRole('button', {name: 'Discard'}).click();
    await page.getByRole('button', {name: 'Reset this user'}).click(); await page.getByRole('button', {name: 'Yes, reset'}).click(); await idle();
  }
  if (NOMODEL) {
    const p2 = await ctx.newPage(); await p2.goto(NOMODEL, {waitUntil: 'networkidle'}); await p2.waitForTimeout(1500);
    const txt = await p2.locator('form[aria-label="Change in your own words"]').innerText();
    check('no model: the page says why and points to the manual controls', /No language model/.test(txt) && await p2.getByRole('button', {name: 'Draft from text'}).isDisabled(), txt);
  }
  check('no page errors', errors.length === 0, errors);
  fs.writeFileSync(path.join(OUT, 'acceptance.json'), JSON.stringify({url: BASE, user: USER, live: LIVE, status: st, results}, null, 1));
  await browser.close();
  const failed = results.filter(r => !r.ok).length;
  console.log(`${results.length - failed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
})().catch(e => { console.error(e); fs.writeFileSync(path.join(OUT, 'acceptance.json'), JSON.stringify({error: String(e), results}, null, 1)); process.exit(2); });
