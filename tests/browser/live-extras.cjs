// LIVE: the controls that only appear after a model reply, on the running demo server (Claude Code route):
// a question's option buttons and "Start over instead", "Use this reading instead" / "Back to the earlier reading",
// a corrected model value saved with "Save this correction", and "Revise the current draft" turned off.
//   node tests/browser/live-extras.cjs http://127.0.0.1:8995 <playwright module path> <out dir>
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require(process.argv[3] || 'playwright');
const base = process.argv[2], out = process.argv[4] || '.';
fs.mkdirSync(out, {recursive: true});
const rows = [];
const sleep = ms => new Promise(r => setTimeout(r, ms));
const get = async p => (await fetch(base + '/api/' + p, {cache: 'no-store'})).json();
const post = async (p, body) => (await fetch(base + '/api/' + p, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)})).json();
const rec = (id, control, request, expected, actual, ok) => { rows.push({id, control, request, expected, actual, ok, evidence: 'LIVE claude-opus-5-5/medium via tmux'}); console.log(`${ok ? 'PASS' : ok === null ? 'N/A ' : 'FAIL'} [${id}] ${control}: ${String(actual).slice(0, 220)}`); fs.writeFileSync(path.join(out, 'live-extras.json'), JSON.stringify(rows, null, 1)); if (ok === false) process.exitCode = 1; };

(async () => {
  const users = (await get('users')).map(u => u.user_id);
  let n = 260;
  const fresh = async () => { const u = users[n++]; const s = await get(`state?user_id=${u}`); if (s.latest_draft) await post('draft/discard', {user_id: u, draft_id: s.latest_draft}); await post('question/clear', {user_id: u}); await post('reset', {user_id: u, memory: true}); return u; };
  const browser = await chromium.launch({channel: 'chrome', headless: true});
  const page = await browser.newPage({viewport: {width: 1400, height: 1000}}); page.setDefaultTimeout(60000);
  await page.goto(base);
  const toUser = async u => { await page.locator('label.user select').selectOption(String(u)); await page.getByRole('heading', {name: /^(Your feed|Feed after Apply \(preview\))$/}).first().waitFor(); };
  const idle = async () => { await sleep(800); await page.waitForFunction(() => !document.querySelector('[aria-label="Request progress"]') && !document.querySelector('.stage'), null, {timeout: 0}); await sleep(800); };
  const send = async text => { await page.getByRole('textbox', {name: 'Your request'}).fill(text); await page.getByRole('button', {name: /^(Draft from text|Revise draft)$/}).click(); await idle(); };
  try {
    // X1: a question, then an option button (or a typed answer), then a second question dropped with Start over
    { const u = await fresh(); await toUser(u);
      await send('Show me more of that one.');
      const q = (await get(`state?user_id=${u}`)).pending_question;
      const opts = page.locator('.assumption .buttons button');
      if (q && await opts.count()) { const label = await opts.first().innerText(); await opts.first().click(); await idle();
        const s = await get(`state?user_id=${u}`); const d = s.latest_draft ? await get(`draft?user_id=${u}&draft_id=${s.latest_draft}`) : null;
        rec('X1', 'question option button', 'Show me more of that one. -> first option', 'the chosen option becomes a draft (or its stated reply)', `option "${label.slice(0, 80)}" -> ${d ? d.changes.map(c => c.text).join(' ; ') : 'reply: ' + (await page.locator('.notice').allInnerTexts()).join(' ')}`, Boolean(d) || !s.pending_question); }
      else if (q) { await send('The first one in my feed.'); const s = await get(`state?user_id=${u}`); const d = s.latest_draft ? await get(`draft?user_id=${u}&draft_id=${s.latest_draft}`) : null;
        rec('X1', 'answer to a question (typed)', 'Show me more of that one. -> The first one in my feed.', 'the answer is read with the question; a draft about item #1', d ? d.changes.map(c => c.text).join(' ; ') : 'no draft', Boolean(d)); }
      else rec('X1', 'question', 'Show me more of that one.', 'a question', 'no question asked', false);
      if (await page.getByRole('button', {name: 'Discard', exact: true}).isVisible().catch(() => false)) { await page.getByRole('button', {name: 'Discard', exact: true}).click(); await sleep(800); }
      await send('Show me more of that one.');
      const q2 = (await get(`state?user_id=${u}`)).pending_question;
      if (q2) { await page.getByRole('button', {name: 'Start over instead'}).click(); await sleep(1500); const s = await get(`state?user_id=${u}`);
        rec('X2', 'Start over instead', 'Show me more of that one. -> Start over instead', 'the question is dropped; nothing changed', `pending question ${s.pending_question ? 'still there' : 'cleared'}; applied ${s.changes.length}`, !s.pending_question && s.changes.length === 0); }
      else rec('X2', 'Start over instead', 'Make my feed better.', 'a question to drop', 'the model drafted instead of asking; control not reachable this run', null); }
    // X3: other readings
    { let done = false;
      for (const text of ['Less news.', 'More funny stuff.', 'Show me more animal videos.', 'I want more kids content.']) {
        const u = await fresh(); await toUser(u); await send(text);
        const s = await get(`state?user_id=${u}`); const d = s.latest_draft ? await get(`draft?user_id=${u}&draft_id=${s.latest_draft}`) : null;
        if (!d?.alternatives?.length) { if (d) { await page.getByRole('button', {name: 'Discard', exact: true}).click(); await sleep(800); } continue; }
        await page.getByRole('button', {name: 'Use this reading instead'}).first().click(); await idle();
        const s2 = await get(`state?user_id=${u}`); const d2 = await get(`draft?user_id=${u}&draft_id=${s2.latest_draft}`);
        const switched = d2.draft_id !== d.draft_id && d2.parent === d.draft_id;
        await page.getByRole('button', {name: 'Back to the earlier reading'}).click(); await sleep(1500);
        const back = (await page.locator('section[aria-label="Draft"]').innerText()).includes(d.changes[0].text.slice(0, 30));
        rec('X3', 'Use this reading instead / Back to the earlier reading', text, 'the other reading becomes the open draft; Back returns to the first', `first: ${d.changes.map(c => c.text).join(' ; ').slice(0, 120)} | other: ${d2.changes.map(c => c.text).join(' ; ').slice(0, 120)} | back shown ${back}`, switched && back);
        await page.getByRole('button', {name: 'Discard', exact: true}).click(); await sleep(800); done = true; break;
      }
      if (!done) rec('X3', 'Use this reading instead', '3 requests tried', 'a draft with other readings', 'the model offered no other reading in these runs', null); }
    // X4: edit a model value, save the correction, apply
    { const u = await fresh(); await toUser(u); await send('Show me more pet videos.');
      const row = page.locator('section[aria-label="Draft"] ul.changes > li').filter({hasText: /pet/i}).first();
      const box = row.getByRole('textbox').first(); await box.fill('0.12345'); await row.getByRole('button', {name: 'Update'}).click(); await sleep(1500);
      const keep = page.getByRole('checkbox', {name: /Save this correction/}).first(); const shown = await keep.isVisible().catch(() => false);
      if (shown) { await keep.click(); for (let i = 0; i < 30 && !(await keep.isChecked()); i++) await sleep(200); }
      await page.getByRole('button', {name: 'Apply', exact: true}).click(); await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor(); await sleep(800);
      const s = await get(`state?user_id=${u}`);
      rec('X4', 'edit a model value + Save this correction', 'Show me more pet videos. -> value edited to 0.12345', 'the applied change has 0.12345; the correction is saved to Memory', `applied: ${s.changes.map(c => c.text).join(' ; ')}; memory: ${s.memory.map(m => m.kind).join(',')}`, shown && s.changes.some(c => c.text.includes('0.12345')) && s.memory.some(m => m.kind !== 'preference'));
      // X5: revise box off -> a separate new draft instead of a revision
      await send('More travel videos.');
      const s1 = await get(`state?user_id=${u}`);
      await page.getByRole('checkbox', {name: /Revise the current draft/}).uncheck();
      await send('More dance videos.');
      const s2 = await get(`state?user_id=${u}`); const d2 = await get(`draft?user_id=${u}&draft_id=${s2.latest_draft}`);
      rec('X5', '"Revise the current draft" off', 'More travel videos. then (box off) More dance videos.', 'a new draft about dance only; the travel draft is not revised', `new draft ${d2.draft_id !== s1.latest_draft}: ${d2.changes.map(c => c.text).join(' ; ').slice(0, 160)}`, d2.draft_id !== s1.latest_draft && !d2.changes.some(c => /travel/i.test(c.text)));
      await page.getByRole('button', {name: 'Discard', exact: true}).click(); await sleep(800); }
    // X6: a question with option buttons: click one
    { let done = false;
      for (const text of ['Put 15 cat videos in my top 10.', 'Show me more cooking videos and hide all cooking videos.', 'Put the funny one first.']) {
        const u = await fresh(); await toUser(u); await send(text);
        const opts = page.locator('.assumption .buttons button');
        if (!(await opts.count())) { if (await page.getByRole('button', {name: 'Discard', exact: true}).isVisible().catch(() => false)) { await page.getByRole('button', {name: 'Discard', exact: true}).click(); await sleep(800); } continue; }
        const label = await opts.first().innerText(); await opts.first().click(); await idle();
        const s = await get(`state?user_id=${u}`); const d = s.latest_draft ? await get(`draft?user_id=${u}&draft_id=${s.latest_draft}`) : null;
        rec('X6', 'question option button', `${text} -> first option`, 'the option becomes a draft (or its reply); the question is closed', `option "${label.slice(0, 90)}" -> ${d ? d.changes.map(c => c.text).join(' ; ').slice(0, 160) : 'reply: ' + (await page.locator('.notice').allInnerTexts()).join(' ').slice(0, 160)}`, !s.pending_question);
        if (d) { await page.getByRole('button', {name: 'Discard', exact: true}).click(); await sleep(800); } done = true; break; }
      if (!done) rec('X6', 'question option button', '3 requests tried', 'a question with options', 'no question with option buttons in these runs', null); }
  } catch (e) { console.error(e); rec('XE', 'test error', '', '', e.message.slice(0, 200), false); }
  await browser.close();
})();
