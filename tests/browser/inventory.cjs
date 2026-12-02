// Inventory of every visible control (button, field, menu, toggle, tab, link) of the page, in every state it has:
// the start page, each "By hand" operation, a draft (label change, item change, placement, hide, new category, new item),
// the edited draft, a stale draft, an error, Applied, Memory, the confirmation prompts, Results, the full feed and
// Model setup before a key. Each control is exercised here (clicked, typed into or toggled) unless it would call a model
// or send a key; those are mapped to the browser test that exercises them. Writes <out>/inventory.json and
// inventory.md. Makes no model call and sends no key: safe on the live demo server with a disposable user.
//
//   node tests/browser/inventory.cjs http://127.0.0.1:8995 <playwright module path> <out dir> [user index]
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const {chromium} = require(process.argv[3] || 'playwright');
const base = process.argv[2], out = process.argv[4] || '.', UIDX = Number(process.argv[5] || 300);
fs.mkdirSync(out, {recursive: true});
const sleep = ms => new Promise(r => setTimeout(r, ms));
const get = async p => (await fetch(base + '/api/' + p, {cache: 'no-store'})).json();
const post = async (p, body) => (await fetch(base + '/api/' + p, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)})).json();
const seen = new Map();          // key -> {state, kind, name, exercised}
const errors = [];

// Where each control that calls a model or needs a key is exercised (the rest are exercised in this script).
const ELSEWHERE = [
  [/^Draft from text$|^Your request$|^Revise draft$/, 'live-stress.cjs L01-L22, F01-F03, S1-S6, G01-G03 (live); stress-jobs.cjs (fake CLI)'],
  [/^Cancel request$/, 'stress-jobs.cjs "Cancel request" (fake CLI); live-stress.cjs O01 (live)'],
  [/^Revise the current draft/, 'acceptance.cjs "follow-up edits one part and keeps the rest"; live-stress.cjs S2'],
  [/^Provider$|API key|^Load models$|^Model$|^Effort$|^Use this model$|^Forget the key$|Models that cannot draft/, 'demo-acceptance.cjs model setup (fake OpenAI/Anthropic API): discovery, effort, activation, forget'],
  [/^Use the Claude CLI|Claude CLI/, 'demo-acceptance.cjs route switching'],
  [/^Use this reading instead$|^Back to the earlier reading$/, 'live-extras (live): alternatives'],
  [/^Start over instead$/, 'live-extras (live): question state'],
];

async function collectX(page, state) { const r = await collect(page, state); await exercise(page); return r; }
async function collect(page, state) {
  const found = await page.evaluate(() => {
    const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el); return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
    const name = el => {
      const a = el.getAttribute('aria-label'); if (a) return a;
      if (el.labels && el.labels[0]) return el.labels[0].textContent.replace(el.labels[0].querySelector('select,input,textarea')?.textContent || '', '').trim();
      if (el.placeholder) return el.placeholder;
      return (el.textContent || el.value || '').trim();
    };
    return [...document.querySelectorAll('button, input, select, textarea, summary, a[href], [role="tab"]')].filter(vis).map(el => ({
      kind: el.getAttribute('role') === 'tab' ? 'tab' : el.tagName === 'INPUT' ? `input:${el.type}` : el.tagName.toLowerCase(),
      name: name(el).replace(/\s+/g, ' ').slice(0, 80), disabled: Boolean(el.disabled)}));
  });
  for (const c of found) {
    const norm = c.name.replace(/\d+/g, 'N').replace(/“.*”/g, '“…”');
    const key = c.kind + '|' + norm;
    if (!seen.has(key)) seen.set(key, {state, kind: c.kind, name: norm, exercised: null});
  }
  return found;
}
async function exercise(page) {
  const hs = await page.$$('input, select, textarea, summary, [role="tab"]');
  for (const h of hs) {
    const info = await h.evaluate(el => {
      const r = el.getBoundingClientRect(); if (!(r.width > 0 && r.height > 0) || el.disabled) return null;
      const a = el.getAttribute('aria-label');
      const name = a || (el.labels && el.labels[0] ? el.labels[0].textContent.replace(el.labels[0].querySelector('select,input,textarea')?.textContent || '', '').trim() : el.placeholder || (el.textContent || el.value || '').trim());
      return {kind: el.getAttribute('role') === 'tab' ? 'tab' : el.tagName === 'INPUT' ? `input:${el.type}` : el.tagName.toLowerCase(), name: name.replace(/\s+/g, ' ').slice(0, 80)};
    }).catch(() => null);
    if (!info) continue;
    const key = info.kind + '|' + info.name.replace(/\d+/g, 'N').replace(/“.*”/g, '“…”');
    const v = seen.get(key); if (!v || v.exercised) continue;
    try {
      if (info.kind === 'select') { const vals = await h.evaluate(el => [...el.options].map(o => o.value)); const cur = await h.inputValue(); for (const x of vals) await h.selectOption(x); await h.selectOption(cur); v.exercised = `every option chosen (${vals.length})`; }
      else if (info.kind === 'input:checkbox') { continue; }
      else if (info.kind === 'input:range') { const cur = await h.inputValue(); await h.fill(cur); v.exercised = 'moved and restored'; }
      else if (info.kind.startsWith('input') || info.kind === 'textarea') { const cur = await h.inputValue(); await h.fill(info.kind === 'input:number' ? '3' : 'x'); await h.fill(cur); v.exercised = 'typed into and restored'; }
      else if (info.kind === 'summary') { await h.click(); await h.click(); v.exercised = 'opened and closed'; }
      else if (info.kind === 'tab') { await h.click(); v.exercised = 'chosen'; }
    } catch (e) { /* left unexercised: reported */ }
  }
}
const mark = (kind, re, how) => { let n = 0; for (const v of seen.values()) if ((kind === '*' || v.kind === kind) && re.test(v.name) && !v.exercised) { v.exercised = how; n++; } return n; };

(async () => {
  const users = (await get('users')).map(u => u.user_id);
  const U = users[UIDX], U2 = users[UIDX + 1];
  for (const u of [U, U2]) { const s = await get(`state?user_id=${u}`); if (s.latest_draft) await post('draft/discard', {user_id: u, draft_id: s.latest_draft}); await post('reset', {user_id: u, memory: true}); }
  const browser = await chromium.launch({channel: 'chrome', headless: true}); globalThis.__browser = browser;
  const page = await browser.newPage({viewport: {width: 1400, height: 1000}}); page.setDefaultTimeout(30000);
  page.on('pageerror', e => errors.push(e.message));
  await page.goto(base);
  await page.locator('label.user select').selectOption(String(U)); await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor();
  mark('*', /x/, null);
  await collectX(page, 'start');
  mark('select', /^User$|User N/, 'switched users (this script)');
  console.log('step: header, tabs, terminal panel');
  // header, tabs, terminal panel
  await page.getByRole('button', {name: 'Check again'}).click(); await sleep(1500); mark('button', /^Check again|^Checking/, 'clicked: terminal status refreshed');
  await page.getByRole('tab', {name: 'Results'}).click(); await page.getByRole('heading', {name: "This user's feed"}).waitFor(); await collectX(page, 'Results');
  mark('tab', /^Results$/, 'opened Results'); await page.getByRole('tab', {name: 'Feed'}).click(); mark('tab', /^Feed$/, 'back to Feed');
  await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor();
  console.log('step: Model setup before a key: provider menu only (no key is typed or sent here)');
  // Model setup before a key: provider menu only (no key is typed or sent here)
  const prov = page.getByRole('combobox', {name: 'Provider'});
  if (await prov.isVisible().catch(() => false)) {
    const opts = await prov.locator('option').allInnerTexts();
    for (const o of opts) { await prov.selectOption({label: o}); await sleep(300); await collectX(page, `Model setup: ${o}`); }
    await prov.selectOption({index: 0});
  }
  console.log('step: feed views: Top 10 / Full feed / find');
  // feed views: Top 10 / Full feed / find
  await page.getByRole('tab', {name: 'Full feed'}).click(); await sleep(1000); await collectX(page, 'Full feed');
  for (const n of ['Next', 'Last', 'Previous', 'First']) { const bt = page.getByRole('button', {name: n, exact: true}).first(); if (await bt.isEnabled().catch(() => false)) { await bt.click(); await sleep(600); mark('button', new RegExp(`^${n}$`), 'paged'); } }
  for (const [n, v] of [['Go to rank', '500'], ['Find item', null]]) { const bt = page.getByRole('button', {name: n, exact: true}); const form = bt.locator('xpath=ancestor::form[1]'); const inp = form.locator('input').first();
    if (await inp.isVisible().catch(() => false)) { const ids = await page.locator('button[aria-label^="Thumbs up item "]').evaluateAll(bs => bs.map(x => x.getAttribute('aria-label').split(' ').pop())); await inp.fill(v || ids[3]); await bt.click(); await sleep(800); mark('button', new RegExp(`^${n}$`), `used (${v || 'an item id'})`); } }
  await page.getByRole('tab', {name: 'Top 10'}).click(); await sleep(500);
  console.log('step: every "By hand" operation');
  // every "By hand" operation
  const opSel = page.locator('form[aria-label="Change by hand"] select').first();
  const ops = await opSel.locator('option').evaluateAll(os => os.map(o => ({v: o.value, t: o.textContent})));
  for (const o of ops) { await opSel.selectOption(o.v); await sleep(300);
    const ex = page.locator('form[aria-label="Change by hand"] details.except summary'); if (await ex.isVisible().catch(() => false)) { await ex.click(); mark('summary', /^Exceptions/, 'opened'); }
    await collectX(page, `By hand: ${o.t}`); }
  mark('select', /^Change/, `all ${ops.length} operations chosen`);
  console.log('step: error state: an invalid value is explained');
  // error state: an invalid value is explained
  await opSel.selectOption('adjust');
  const search = page.locator('form[aria-label="Change by hand"]').getByRole('textbox').first();
  await search.fill('Pets'); await page.locator('form[aria-label="Change by hand"] li button', {hasText: 'Pets'}).first().click();
  const amount = page.getByRole('textbox', {name: /Amount/}); await amount.fill('2'); await page.getByRole('button', {name: 'Add to draft'}).click();
  await page.locator('form[aria-label="Change by hand"] [role="alert"]').waitFor(); await collectX(page, 'error: invalid value');
  mark('*', /Search a label|Amount|Direction/, 'typed / chosen');
  await amount.fill('0.20000'); await page.getByRole('button', {name: 'Add to draft'}).click(); await page.getByRole('heading', {name: 'Feed after Apply (preview)', exact: true}).waitFor();
  mark('button', /^Add to draft$/, 'added a change');
  console.log('step: card tools add to the same draft');
  // card tools add to the same draft
  const st = await get(`state?user_id=${U}`);
  const shown = await page.locator('button[aria-label^="Thumbs up item "]').evaluateAll(bs => bs.map(x => Number(x.getAttribute('aria-label').split(' ').pop())));
  const [a, b, c] = shown.slice(2, 5).map(id => ({item_id: id}));
  await page.getByRole('button', {name: `Thumbs up item ${a.item_id}`}).click(); await sleep(800);
  await page.getByRole('button', {name: `Hide item ${b.item_id}`}).click(); await sleep(800);
  await page.getByRole('textbox', {name: `Rank for item ${c.item_id}`}).fill('1'); await page.locator('.card form button', {hasText: 'Place'}).first().click().catch(async () => { await page.getByRole('textbox', {name: `Rank for item ${c.item_id}`}).press('Enter'); }); await sleep(1000);
  mark('button', /^Thumbs up item/, 'clicked'); mark('button', /^Hide item/, 'clicked'); mark('*', /^Rank for item|^Place$/, 'placed at #1');
  console.log('step: a manual new category with one member, and a new item');
  // a manual new category with one member, and a new item
  await opSel.selectOption('define'); await page.getByRole('textbox', {name: 'Label'}).fill('Inventory test group'); await page.getByRole('textbox', {name: 'Definition'}).fill('items added by the inventory test');
  const ms = page.locator('form[aria-label="Change by hand"]').getByPlaceholder('Search an item to add as a member'); await ms.fill(String(a.item_id)); await sleep(800);
  await page.locator('form[aria-label="Change by hand"] li button').first().click().catch(() => {}); await page.getByRole('button', {name: 'Add to draft'}).click(); await sleep(1000);
  mark('*', /^Label$|^Definition$|member/i, 'typed');
  await opSel.selectOption('add_item'); await page.getByRole('textbox', {name: 'Title'}).fill('Inventory test clip'); await page.getByRole('textbox', {name: 'Description'}).fill('A metadata-only demo item.');
  await page.getByRole('spinbutton', {name: /Place at rank/}).fill('4'); await page.getByRole('button', {name: 'Add to draft'}).click(); await sleep(1000);
  mark('*', /^Title$|^Description$|Place at rank/, 'typed');
  await collectX(page, 'draft (label, item, hide, place, category, new item)');
  const pv = page.getByRole('link', {name: 'See the preview of the feed'}).first(); if (await pv.isVisible().catch(() => false)) { await pv.click(); mark('a', /See the preview/, 'followed'); }
  const td = page.locator('button[aria-label^="Thumbs down item "]').nth(6); if (await td.isVisible().catch(() => false)) { await td.click(); await sleep(1000); mark('button', /^Thumbs down item/, 'clicked'); }
  console.log('step: draft controls: before/after, edit a value, exceptions, lasting preference, remove a change');
  // draft controls: before/after, edit a value, exceptions, lasting preference, remove a change
  const draft = page.locator('section[aria-label="Draft"]');
  for (const n of ['Before', 'After']) { const t = page.getByRole('button', {name: new RegExp(`^${n}`)}).first(); if (await t.isVisible().catch(() => false)) { await t.click(); await sleep(300); mark('button', new RegExp(`^${n}`), 'toggled'); } }
  const back = page.getByRole('link', {name: 'Back to the draft'}); if (await back.isVisible().catch(() => false)) { await back.click(); mark('a', /Back to the draft/, 'followed'); }
  const valueBox = draft.getByRole('textbox').first();
  if (await valueBox.isVisible().catch(() => false)) { await valueBox.fill('0.15000'); await draft.getByRole('button', {name: 'Update'}).first().click(); await sleep(800); mark('button', /^Update$/, 'edited a value'); mark('input:text', /./, null); }
  const exc = draft.getByRole('textbox', {name: 'Add item id'}).first();
  if (await exc.isVisible().catch(() => false)) { await exc.fill(String(c.item_id)); await draft.getByRole('button', {name: 'Add exception'}).first().click(); await sleep(800); mark('button', /^Add exception$/, 'added'); await collectX(page, 'draft with an exception');
    const rm = draft.getByRole('button', {name: /^Remove exception/}).first(); if (await rm.isVisible().catch(() => false)) { await rm.click(); await sleep(800); mark('button', /^Remove exception/, 'removed'); } }
  const mem = draft.getByRole('checkbox', {name: /Save as a lasting preference/}).first(); await mem.click(); for (let i = 0; i < 30 && !(await mem.isChecked()); i++) await sleep(200); mark('input:checkbox', /lasting preference/i, 'ticked');
  const members = draft.locator('details', {hasText: /Members/}).first(); if (await members.isVisible().catch(() => false)) { await members.locator('summary').click(); await collectX(page, 'draft: category members'); mark('summary', /Members/, 'opened');
    const am = members.getByRole('textbox').first(); if (await am.isVisible().catch(() => false)) { await am.fill(String(b.item_id)); await members.getByRole('button', {name: 'Add member'}).click(); await sleep(800); mark('button', /^Add member$/, 'added'); } }
  await collectX(page, 'draft edited');
  const rmChange = draft.getByRole('button', {name: /^Remove Thumbs|^Remove .*Thumbs/}).first();
  if (await rmChange.isVisible().catch(() => false)) { await collectX(page, 'draft before remove'); await rmChange.click(); await sleep(800); mark('button', /^Remove /, 'removed a change'); }
  console.log('step: stale draft: another change applied meanwhile');
  // stale draft: another change applied meanwhile
  const d = await get(`state?user_id=${U}`);
  const other = await post('draft', {user_id: U, changes: [{op: 'item', item_id: st.feed.items[7].item_id, direction: 'down', weight: '0.25000'}]});
  await post('apply', {user_id: U, draft_id: other.draft_id, draft_rev: other.rev});
  await page.getByRole('tab', {name: 'Results'}).click(); await page.getByRole('tab', {name: 'Feed'}).click(); await page.reload(); await page.getByRole('heading', {name: /Feed after Apply \(preview\)|Your feed/}).first().waitFor(); await sleep(1500);
  await collectX(page, 'stale draft');
  const re = page.getByRole('button', {name: 'Recompute on the current feed'}); if (await re.isVisible().catch(() => false)) { await re.click(); await sleep(1500); mark('button', /^Recompute/, 'recomputed'); }
  await page.getByRole('button', {name: 'Apply', exact: true}).click(); await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor(); mark('button', /^Apply$/, 'applied');
  await collectX(page, 'applied + memory');
  console.log('step: Memory: note, forget, forget everything (cancel), dials, arrivals, applied remove, reset (cancel + confirm), undo');
  // Memory: note, forget, forget everything (cancel), dials, arrivals, applied remove, reset (cancel + confirm), undo
  const note = page.getByRole('textbox', {name: 'Memory note'}).first(); if (await note.isVisible().catch(() => false)) { await note.fill('inventory note'); await page.getByRole('button', {name: 'Save note'}).first().click(); await sleep(800); mark('*', /Memory note|Save note/, 'saved a note'); }
  const fe = page.getByRole('button', {name: 'Forget everything'}); if (await fe.isVisible().catch(() => false)) { await fe.click(); await collectX(page, 'confirm: forget everything'); const no = page.getByRole('button', {name: /^(Cancel|Keep|No)/}).first(); if (await no.isVisible().catch(() => false)) { await no.click(); mark('button', /^(Cancel|Keep|No)/, 'cancelled'); } mark('button', /^Forget everything$/, 'opened the prompt'); }
  const fg = page.locator('section[aria-label="Memory"]').getByRole('button', {name: 'Forget', exact: true}).first(); if (await fg.isVisible().catch(() => false)) { await fg.click(); await sleep(800); mark('button', /^Forget$/, 'forgot one'); await collectX(page, 'memory: not in force'); }
  const again = page.getByRole('button', {name: 'Draft it again'}).first(); if (await again.isVisible().catch(() => false)) { await again.click(); await sleep(1000); mark('button', /^Draft it again$/, 'drafted again'); await page.getByRole('button', {name: 'Discard', exact: true}).click(); await sleep(800); mark('button', /^Discard$/, 'discarded'); }
  const dials = page.locator('form', {hasText: 'Save dials'}); const dl = dials.getByRole('textbox').first(); if (await dl.isVisible().catch(() => false)) { await dl.fill('0.30000'); await page.getByRole('button', {name: 'Save dials'}).click(); await sleep(800); mark('*', /dial|weight|Save dials/i, 'saved dials'); }
  const arr = page.getByRole('button', {name: /Bring in the next arrival/}); await arr.click(); await sleep(1000); mark('button', /Bring in the next arrival/, 'one arrival');
  const ra = page.locator('section[aria-label="Applied changes"]').getByRole('button', {name: /^Remove /}).first(); if (await ra.isVisible().catch(() => false)) { await ra.click(); await sleep(800); }
  const reset = page.getByRole('button', {name: 'Reset this user'}); await reset.click(); await collectX(page, 'confirm: reset');
  const yes = page.getByRole('button', {name: /^(Yes|Reset)/}).first(); if (await yes.isVisible().catch(() => false)) { await yes.click(); await sleep(1000); mark('button', /^(Yes|Reset)/, 'reset confirmed'); }
  mark('button', /^Reset this user$/, 'opened the prompt');
  await page.getByRole('button', {name: 'Undo the last change'}).click(); await sleep(1000); mark('button', /^Undo the last change$/, 'undid the reset');
  await collectX(page, 'after reset + undo');
  console.log('step: Discard and Check again');
  { const sh = await page.locator('button[aria-label^="Thumbs up item "]').first(); await sh.click(); await page.getByRole('button', {name: 'Discard', exact: true}).waitFor();
    await page.getByRole('button', {name: 'Discard', exact: true}).click(); await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor(); mark('button', /^Discard$/, 'discarded a draft');
    await page.getByRole('button', {name: 'Check again'}).click(); await sleep(1500); mark('button', /^Check again$/, 'clicked'); }
  console.log('step: a pending question state without a model call: the server keeps none, so its controls are mapped to the live runs');
  // a pending question state without a model call: the server keeps none, so its controls are mapped to the live runs
  for (const v of seen.values()) if (!v.exercised) { const m = ELSEWHERE.find(([re]) => re.test(v.name)); if (m) v.exercised = 'elsewhere: ' + m[1]; }
  const list = [...seen.values()];
  fs.writeFileSync(path.join(out, 'inventory.json'), JSON.stringify({user: U, errors, controls: list}, null, 1));
  fs.writeFileSync(path.join(out, 'inventory.md'), ['| Control | Kind | First seen in state | Exercised |', '|---|---|---|---|',
    ...list.map(v => `| ${v.name.replace(/\|/g, '\\|') || '(no name)'} | ${v.kind} | ${v.state} | ${v.exercised || '**NOT EXERCISED**'} |`)].join('\n'));
  const missing = list.filter(v => !v.exercised);
  console.log(`${list.length} controls; ${missing.length} not exercised; page errors ${errors.length}`);
  for (const m of missing) console.log('  not exercised:', m.kind, '|', m.name, '|', m.state);
  await browser.close();
  await post('reset', {user_id: U, memory: true});
  if (errors.length) process.exitCode = 1;
})().catch(async e => { console.error(e); process.exitCode = 1; await globalThis.__browser?.close().catch(() => {}); });
