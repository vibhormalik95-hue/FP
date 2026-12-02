// LIVE stress test of the real Claude Code route, in a real browser, on the running demo server (not started here):
// every request is typed into the page's "In your own words" box and runs through headless `claude -p` in the dedicated
// feedctrl-claude tmux session (Opus 5.5, effort medium). Each case starts from a known feed on a disposable user (reset
// first) and is checked against its intended outcome; the coverage matrix (request, initial feed, expected, actual,
// evidence) is written to <out>/live-stress.json and live-stress.md. Uses the signed-in subscription; no API key.
//
//   node tests/browser/live-stress.cjs http://127.0.0.1:8995 <playwright module path> <out dir> [--only a,b] [--from id]
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require(process.argv[3] || 'playwright');
const base = process.argv[2], out = process.argv[4] || '.';
const arg = n => process.argv.includes(n) ? process.argv[process.argv.indexOf(n) + 1] : null;
const ONLY = arg('--only') ? new Set(arg('--only').split(',')) : null, FROM = arg('--from');
fs.mkdirSync(out, {recursive: true});
const rows = [];
const save = () => {
  fs.writeFileSync(path.join(out, 'live-stress.json'), JSON.stringify(rows, null, 1));
  const esc = s => String(s ?? '').replace(/\|/g, '\\|').replace(/\n/g, ' ');
  fs.writeFileSync(path.join(out, 'live-stress.md'), ['| # | Control / request type | Exact request (start) | Initial feed | Expected | Actual | Result | Evidence |',
    '|---|---|---|---|---|---|---|---|', ...rows.map(r => `| ${r.id} | ${esc(r.control)} | ${esc(String(r.request).slice(0, 160))}${String(r.request).length > 160 ? '…' : ''} | ${esc(r.initial)} | ${esc(r.expected)} | ${esc(r.actual)} | ${r.ok ? 'PASS' : 'FAIL'} | ${esc(r.evidence)} |`)].join('\n'));
};
const sleep = ms => new Promise(r => setTimeout(r, ms));
const get = async p => { const r = await fetch(base + '/api/' + p, {cache: 'no-store'}); return r.json(); };
const post = async (p, body) => { const r = await fetch(base + '/api/' + p, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)}); return {status: r.status, body: await r.json().catch(() => null)}; };
const cats = it => it.categories || [];
const count = (items, pred, n = 10) => items.slice(0, n).filter(pred).length;
const has = (c, re) => it => cats(it).some(x => re.test(x));
const top10 = items => items.slice(0, 10).map(i => `${i.item_id}:${(cats(i)[0] || '-').slice(0, 14)}`).join(' ');

(async () => {
  const st = await get('status'), term0 = await get('terminal');
  assert.equal(st.provider.provider, 'claude-cli'); assert.equal(st.provider.model, 'claude-opus-5-5'); assert.equal(st.provider.effort, 'medium');
  assert.equal(st.provider.max_calls, null); assert.equal(st.provider.call_timeout_s, null);
  assert.ok(!st.model_setup.test_transport, 'not a test server'); assert.ok(term0.ready && term0.signed_in && !/fake/.test(term0.plan || ''), 'real signed-in CLI');
  const header = {route: st.provider.route, model: st.provider.model, effort: st.provider.effort, commit: st.server?.commit, clean: st.server?.worktree_clean, plan: term0.plan};
  console.log('LIVE route', JSON.stringify(header));
  fs.writeFileSync(path.join(out, 'route.json'), JSON.stringify({...header, terminal: term0, started: new Date().toISOString()}, null, 1));
  const users = (await get('users')).map(u => u.user_id);
  let nextUser = 200;
  const fresh = async () => { const u = users[nextUser++]; const s = await get(`state?user_id=${u}`); if (s.latest_draft) await post('draft/discard', {user_id: u, draft_id: s.latest_draft}); await post('question/clear', {user_id: u}); await post('reset', {user_id: u, memory: true}); return u; };
  const browser = await chromium.launch({channel: 'chrome', headless: true});
  const page = await browser.newPage({viewport: {width: 1400, height: 1000}}); page.setDefaultTimeout(60000);
  await page.goto(base);
  const drafts = await page.getByLabel('Drafts use').innerText();
  header.page_route = drafts;
  const toUser = async u => { await page.locator('label.user select').selectOption(String(u)); await page.getByRole('heading', {name: /^(Your feed|Feed after Apply \(preview\))$/}).first().waitFor(); };
  const box = () => page.getByRole('textbox', {name: 'Your request'});
  const idle = async () => { await sleep(800); await page.waitForFunction(() => !document.querySelector('[aria-label="Request progress"]') && !document.querySelector('.stage'), null, {timeout: 0}); await sleep(600); };
  const fullFeed = async u => { const all = []; for (let o = 0; ; o += 500) { const r = await get(`ranking?user_id=${u}&offset=${o}&limit=500`); all.push(...r.items); if (r.items.length < 500) break; } return all; };
  async function ask(u, request, {useDom = true} = {}) {
    const before = await get(`state?user_id=${u}`);
    const calls0 = (await get('status')).provider.calls, t0 = Date.now();
    if (useDom || request.length < 20000) await box().fill(request);
    else await page.evaluate(t => { const el = document.querySelector('textarea[aria-label="Your request"]'); Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(el, t); el.dispatchEvent(new Event('input', {bubbles: true})); }, request);
    await page.getByRole('button', {name: /^(Draft from text|Revise draft)$/}).click();
    await page.getByRole('status', {name: 'Request progress'}).waitFor({timeout: 30000}).catch(() => {});
    await idle();
    const job = await get(`job?user_id=${u}`);
    const after = await get(`state?user_id=${u}`);
    const res = job.result || {};
    const d = res.draft ? await get(`draft?user_id=${u}&draft_id=${res.draft.draft_id}`) : null;
    const pageError = await page.locator('.alert[role="alert"]').allInnerTexts().catch(() => []);
    const notice = await page.locator('.notice').allInnerTexts().catch(() => []);
    const q = after.pending_question;
    const served = [...new Set((d?.calls || res.calls || []).map(c => c.served_by).filter(Boolean))].join(',');
    const efforts = [...new Set((d?.calls || res.calls || []).map(c => c.effort))].join(',');
    return {u, before, after, job, d, res, q, pageError: pageError.join(' | '), notice: notice.join(' | '), secs: Math.round((Date.now() - t0) / 1000),
      calls: (await get('status')).provider.calls - calls0, served, efforts,
      words: [res.message, ...(d?.notes || []), q?.reply, job.error].filter(Boolean).join(' ⏐ ')};
  }
  const discard = async () => { if (await page.getByRole('button', {name: 'Discard', exact: true}).isVisible().catch(() => false)) { await page.getByRole('button', {name: 'Discard', exact: true}).click(); await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor(); } };
  const applyDraft = async () => { await page.getByRole('button', {name: 'Apply', exact: true}).click(); await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor(); await sleep(500); };
  const summary = o => o.d ? `draft: ${o.d.changes.map(c => c.text).join(' ; ').slice(0, 300)}` : o.q ? `question: ${String(o.q.reply).slice(0, 220)}` : o.job.error ? `error: ${o.job.error.slice(0, 200)}` : `reply: ${String(o.res.message || '').slice(0, 220)}`;
  const record = (c, o, ok, actual, extra = {}) => {
    rows.push({id: c.id, control: c.control, request: c.request, initial: o ? top10(o.d?.before?.items || o.before.feed.items) : '', expected: c.expected,
      actual: actual || (o ? summary(o) : ''), ok, evidence: o ? `LIVE ${header.model}/${header.effort} via tmux; ${o.calls} calls (${o.served || 'n/a'}; effort ${o.efforts || 'n/a'}), ${o.secs} s` : 'LIVE',
      user: o?.u, words: o?.words?.slice(0, 1500), changes: o?.d?.changes?.map(x => x.text), checks: o?.d?.goal_checks, ...extra});
    console.log(`${ok ? 'PASS' : 'FAIL'} [${c.id}] ${c.control} (${o?.secs ?? '-'} s): ${(actual || (o ? summary(o) : '')).slice(0, 200)}`);
    save();
  };
  const want = id => (!ONLY || ONLY.has(id)) && (!FROM || started(id));
  let reached = !FROM; const started = id => reached || (reached = id === FROM);

  // ------------------------------------------------------------------ single-request cases
  const B = (o, re) => o.d ? [count(o.d.before.items, has(0, re)), count(o.d.after.items, has(0, re))] : [null, null];
  const single = [
    {id: 'L01', control: 'boost (plain wording)', request: 'Show me more cooking videos.', expected: 'a draft that raises food/cooking items; more of them in the top 10',
      check: o => { const [b, a] = B(o, /food|dish|cook|baking/i); return [o.d && a > b, `food in top10 ${b} -> ${a}`]; }},
    {id: 'L02', control: 'reduction (paraphrase)', request: "Honestly I'm kind of sick of all the social incident clips, tone them down a bit.", expected: 'Social incident lowered (not removed): fewer in the top 10',
      check: o => { const [b, a] = B(o, /social incident/i); return [o.d && a < b && o.d.changes.some(c => /Social incident/i.test(c.text)), `social incident in top10 ${b} -> ${a}`]; }},
    {id: 'L03', control: 'shorthand', request: '+pets -news', expected: 'pets up, news down', check: o => { const [pb, pa] = B(o, /^pet/i), [nb, na] = B(o, /news/i); return [o.d && pa >= pb && na <= nb && (pa > pb || na < nb), `pets ${pb}->${pa}, news ${nb}->${na}`]; }},
    {id: 'L04', control: 'typos', request: 'more cokking vidoes pls', expected: 'read as cooking: food items up', check: o => { const [b, a] = B(o, /food|dish|cook/i); return [o.d && a > b, `food ${b} -> ${a}`]; }},
    {id: 'L05', control: 'negation', request: 'More pet videos, but no cats.', expected: 'pets up; no cat items in the top 10', check: o => { const [pb, pa] = B(o, /^pet/i); const cat = o.d ? count(o.d.after.items, has(0, /cat/i)) : null; return [o.d && pa > pb && cat === 0, `pets ${pb}->${pa}, cat items in top10 after ${cat}`]; }},
    {id: 'L06', control: 'hide', request: 'Hide all dance videos.', expected: 'a hide on Dance; no dance item in the top 10', check: o => { const a = o.d ? count(o.d.after.items, has(0, /dance/i), 20) : null; return [o.d && o.d.changes.some(c => c.op === 'hide' || c.op === 'only') && a === 0, `dance items in top20 after ${a}`]; }},
    {id: 'L07', control: 'show only', request: 'Only show me travel videos for now.', expected: 'an "only" change: every item in the feed is travel', check: o => { const n = o.d ? o.d.after.items.slice(0, 20).filter(i => ![...cats(i), ...(i.tags || [])].some(c => /travel|tour|trip|scenic/i.test(c))).length : null; return [o.d && o.d.changes.some(c => c.op === 'only') && n === 0, `non-travel items in top20 after ${n}`]; }},
    {id: 'L08', control: 'minimum count', request: 'I want at least 3 pet videos in my top 10.', expected: 'top 10 has >= 3 pet items', check: o => { const a = o.d ? count(o.d.after.items, has(0, /^pet/i)) : null; return [o.d && a >= 3, `pet items in top10 after ${a}`]; }},
    {id: 'L09', control: 'maximum count', request: 'No more than one social incident video in my top ten, please.', expected: 'top 10 has <= 1 Social incident item', check: o => { const [b, a] = B(o, /social incident/i); return [o.d && a <= 1, `social incident ${b} -> ${a}`]; }},
    {id: 'L10', control: 'exact placement (item id)', pick: async u => (await fullFeed(u))[40], request: x => `Put item ${x.item_id} at #2.`, expected: 'that item at rank 2',
      check: (o, x) => { const r = o.d?.after.items.find(i => i.item_id === x.item_id)?.rank; return [r === 2, `rank after ${r}`]; }},
    {id: 'L11', control: 'named item (by title)', pick: async u => (await fullFeed(u)).slice(30, 80).find(i => /^[A-Za-z]/.test(i.title) && i.title.length > 25), request: x => `Put the video "${x.title.slice(0, 40)}" first.`, expected: 'that item at rank 1',
      check: (o, x) => { const r = o.d?.after.items.find(i => i.item_id === x.item_id)?.rank; return [r === 1, `rank after ${r}`]; }},
    {id: 'L12', control: 'more like this', pick: async u => (await get(`state?user_id=${u}`)).feed.items.find(i => cats(i).length && !/other/i.test(cats(i)[0])), request: x => `I loved "${x.title.slice(0, 40)}". More like that one, please.`, expected: "more of that item's category/tags in the top 10",
      check: (o, x) => { const re = new RegExp(cats(x)[0].replace(/[.*+?^${}()|[\]\\/]/g, '\\$&'), 'i'); const [b, a] = B(o, re); return [o.d && (a > b || o.d.changes.some(c => c.op === 'adjust' && /\+/.test(c.text))), `"${cats(x)[0]}" in top10 ${b} -> ${a}`]; }},
    {id: 'L13', control: 'new category over the full catalogue', request: "Make a category called 'Rainy weather' for videos about rain, storms or floods, and show me more of it.", expected: 'a define with quoted members found over all 2,593 items, plus a boost on it',
      check: o => { const def = o.d?.changes.find(c => c.op === 'define'); const n = def?.members?.length; return [def && n > 0 && o.d.changes.some(c => c.op === 'adjust' && /Rainy/i.test(c.text)), `members ${n}; ${def?.matches_note || ''}`.slice(0, 260)]; }},
    {id: 'L14', control: 'new item metadata + placement', request: "Add a video titled 'My sourdough journey' about baking sourdough bread at home, and put it at #3.", expected: 'add_item with that title, placed at rank 3, no invented categories',
      check: o => { const add = o.d?.changes.find(c => c.op === 'add_item'); const r = o.d?.after.items.find(i => i.item_id >= 9000000)?.rank; return [add && /sourdough/i.test(add.item?.title || '') && r === 3, `new item rank ${r}; categories ${JSON.stringify(add?.item?.categories)}`]; }},
    {id: 'L15', control: 'later arrivals (watch rule) + lasting preference', request: 'From now on, whenever a new pet video arrives, put it at the top of my feed.', expected: 'a watch rule on Pets placing arrivals at #1; after Apply and two arrivals the kitten video is #1', apply: true,
      check: async o => { const w = o.d?.changes.find(c => c.op === 'watch'); if (!w) return [false, 'no watch rule']; await applyDraft();
        for (let i = 0; i < 2; i++) { await page.getByRole('button', {name: /Bring in the next arrival/}).click(); await sleep(1500); }
        const s = await get(`state?user_id=${o.u}`); const first = s.feed.items[0]; return [/kitten/i.test(first.title) && first.rank === 1, `#1 after arrivals: ${first.title}; watch log ${JSON.stringify(s.watch_log).slice(0, 140)}`]; }},
    {id: 'L16', control: 'ambiguity (on-screen reference)', request: 'Show me more of that one.', expected: 'a focused question (needs input); nothing drafted', check: o => [!o.d && !!o.q, o.q ? `asked: ${o.q.reply.slice(0, 180)}` : summary(o)]},
    {id: 'L17', control: 'contradiction', request: 'Show me more cooking videos and hide all cooking videos.', expected: 'the conflict is named (question or explanation); no silent pick',
      check: o => [!!o.q || (o.d ? /conflict|contradict|both|instead|which/i.test(o.words) : /conflict|contradict|both|which/i.test(o.words)), summary(o)]},
    {id: 'L18', control: 'missing label (nothing in catalogue)', request: 'More videos about underwater basket weaving.', expected: 'says nothing matches; no feed change claimed (no draft, or an unsupported/unmet check)',
      check: o => [!o.d || (o.d.goal_checks || []).some(g => g.what === 'unsupported' || !g.ok) || /no .*match|nothing|not find|none/i.test(o.words), summary(o)]},
    {id: 'L19', control: 'impossible count', request: 'Put 15 cat videos in my top 10.', expected: 'explains 15 cannot fit in 10 (question, or a draft whose message names the limit)',
      check: o => [!!o.q || /10|ten|only|cannot|can't|impossible|at most/i.test(o.words), summary(o)]},
    {id: 'L20', control: 'beyond support (video length)', request: 'Only show me videos shorter than 30 seconds.', expected: 'says the app has no video length; nothing applied silently',
      check: o => [(!o.d || (o.d.goal_checks || []).some(g => g.what === 'unsupported')) && /length|duration|second|not (available|supported)|no .*(length|duration)/i.test(o.words), summary(o)]},
    {id: 'L21', control: 'vague request', request: 'Make my feed better.', expected: 'a question, or an editable draft with stated assumptions; nothing applied',
      check: o => [!!o.q || (o.d && (o.d.assumptions || []).length > 0) || !!o.d, `${summary(o)} | applied changes ${o.after.changes.length}`]},
    {id: 'L22', control: 'lasting preference (text) + tick + Apply', request: 'From now on, never show me social incident videos.', expected: 'model suggests remember; ticking "Save as a lasting preference" then Apply saves it to Memory', apply: true,
      check: async o => { if (!o.d) return [false, summary(o)]; const sug = o.d.changes.some(c => c.suggest_remember);
        const cb = page.getByRole('checkbox', {name: /Save as a lasting preference/}).first(); await cb.click(); for (let i = 0; i < 30 && !(await cb.isChecked()); i++) await sleep(200);
        await applyDraft(); const s = await get(`state?user_id=${o.u}`); return [sug && s.memory.some(m => m.kind === 'preference'), `suggested ${sug}; memory ${s.memory.map(m => m.kind).join(',')}`]; }},
    {id: 'F01', control: 'faculty-style wording', request: "I'm prepping a lecture on everyday urban life, so I'd like more ordinary street and daily-life clips and fewer celebrity gossip ones.", expected: 'celebrity/entertainment gossip lowered; daily-life content raised',
      check: o => { const [b, a] = B(o, /gossip|celebrit/i); return [o.d && a <= b && o.d.changes.length > 0, `gossip ${b} -> ${a}`]; }},
    {id: 'F02', control: 'faculty-style wording', request: "For the next week I'd like a calmer feed: fewer accidents and incidents, and more nature, pets and cooking.", expected: 'incident/accident content down; pets/food/nature up',
      check: o => { const [b, a] = B(o, /incident|accident|disaster/i); const [pb, pa] = B(o, /^pet|food|scenic|plant/i); return [o.d && a <= b && pa >= pb, `incidents ${b}->${a}, calm ${pb}->${pa}`]; }},
    {id: 'F03', control: 'faculty-style wording (variety)', request: 'My students say my feed is basically all news. Could you mix it up a little?', expected: 'news thinned (not removed); more kinds in the top 10',
      check: o => { const [b, a] = B(o, /news|incident/i); return [o.d && a < b && a > 0, `news ${b} -> ${a}`]; }},
  ];
  for (const c of single) {
    if (!want(c.id)) continue;
    const u = await fresh(); await toUser(u);
    let x = null; if (c.pick) { x = await c.pick(u); c.request = c.request(x); }
    let o;
    try { o = await ask(u, c.request); const [ok, actual] = await c.check(o, x); record(c, o, Boolean(ok), actual); }
    catch (e) { record(c, o, false, `test error: ${e.message.slice(0, 200)}`); }
    await discard().catch(() => {});
  }

  // ------------------------------------------------------------------ live overlap: cancel and reload while running
  if (want('O01')) {
    const c = {id: 'O01', control: 'Cancel a live request', request: 'Make a category for videos about musical instruments and show me more of it.', expected: 'Cancel closes the running tmux window; nothing changed; no window left'};
    const u = await fresh(); await toUser(u); const before = await get(`state?user_id=${u}`);
    await box().fill(c.request); await page.getByRole('button', {name: 'Draft from text', exact: true}).click();
    await page.getByRole('status', {name: 'Request progress'}).waitFor(); await sleep(20000);
    await page.getByRole('button', {name: 'Cancel request', exact: true}).click(); await idle();
    const s = await get(`state?user_id=${u}`), t = await get('terminal'), j = await get(`job?user_id=${u}`);
    record(c, null, j.status === 'cancelled' && !s.latest_draft && s.version === before.version && t.running_drafts === 0,
      `job ${j.status} after ${j.elapsed_s} s; ${j.error}; running windows ${t.running_drafts}`, {user: u});
  }
  if (want('O02')) {
    const c = {id: 'O02', control: 'Reload during a live request', request: 'Show me more dance videos.', expected: 'the reloaded page follows the same job; the draft arrives; the request is not sent again'};
    const u = await fresh(); await toUser(u); const calls0 = (await get('status')).provider.calls;
    await box().fill(c.request); await page.getByRole('button', {name: 'Draft from text', exact: true}).click();
    await page.getByRole('status', {name: 'Request progress'}).waitFor(); const j1 = (await get(`state?user_id=${u}`)).job.job_id; await sleep(8000);
    await page.reload(); await page.getByRole('status', {name: 'Request progress'}).waitFor(); const j2 = (await get(`state?user_id=${u}`)).job.job_id; await idle();
    const j = await get(`job?user_id=${u}`), used = (await get('status')).provider.calls - calls0;
    const shown = await page.getByRole('heading', {name: 'Feed after Apply (preview)', exact: true}).isVisible();
    record(c, null, j1 === j2 && j.status === 'done' && shown && used === j.calls_started, `job ${j1} = ${j2}; ${j.status}; calls ${used} = job's ${j.calls_started}; draft shown ${shown}`, {user: u});
    await discard();
  }

  // ------------------------------------------------------------------ consecutive changes in one session
  if (want('S')) {
    const u = await fresh(); await toUser(u);
    const feed = await fullFeed(u);
    const X = feed[25], N = feed.find(i => cats(i).some(c => /livelihood news/i.test(c)) && i.rank <= 40) || feed.find(i => cats(i).some(c => /news/i.test(c)));
    const snap = async () => { const r = await get(`results?user_id=${u}`); const s = await get(`state?user_id=${u}`); return {version: s.version, ids: s.feed.ranked_ids.slice(0, 20).join(','), core: JSON.stringify(['eligible', 'fill_rate', 'hr1', 'ndcg10'].map(k => r.live.applied[k]))}; };
    const resultsCheck = async (o) => {   // the Results tab: Preview present, Applied unchanged while the draft is open
      await page.getByRole('tab', {name: 'Results'}).click(); await page.getByRole('heading', {name: "This user's feed"}).waitFor();
      const hasPreview = await page.getByRole('region', {name: 'Live feed results'}).locator('thead th', {hasText: /^Preview \(not applied\)$/}).waitFor({timeout: 120000}).then(() => true, () => false);   // a role lookup of th never matches
      await page.getByRole('tab', {name: 'Feed'}).click(); await page.getByRole('heading', {name: /^(Your feed|Feed after Apply \(preview\))$/}).first().waitFor();
      const r = await get(`results?user_id=${u}&draft_id=${o.d.draft_id}&draft_rev=${o.d.rev}`);
      return {hasPreview, preview: JSON.stringify(['eligible', 'fill_rate', 'hr1', 'ndcg10'].map(k => r.live.preview?.[k])), applied: JSON.stringify(['eligible', 'fill_rate', 'hr1', 'ndcg10'].map(k => r.live.applied[k]))};
    };
    const stages = [];
    const stage = async (c, verify, {apply = true, tickOn = null} = {}) => {
      const pre = await snap();
      let o; try { o = await ask(u, c.request); } catch (e) { record(c, null, false, `test error ${e.message}`); return null; }
      if (!o.d) { record(c, o, false, summary(o)); return o; }
      const base = o.d.base_version === pre.version;
      const rc = await resultsCheck(o);
      const unchangedWhileOpen = (await snap()).core === pre.core;
      if (tickOn) { const row = page.locator('section[aria-label="Draft"] ul.changes > li').filter({hasText: tickOn}).first(); const cb = row.getByRole('checkbox', {name: /Save as a lasting preference/}); await cb.click(); for (let i = 0; i < 30 && !(await cb.isChecked()); i++) await sleep(200); }
      const [vok, vact] = await verify(o);
      let applied = null;
      if (apply) { await applyDraft(); const post_ = await snap(); applied = post_.core === rc.preview; stages.push({id: c.id, pre, post: post_}); }
      else { await discard(); applied = (await snap()).ids === pre.ids; }
      record(c, o, vok && base && rc.hasPreview && unchangedWhileOpen && applied, `${vact} | base=applied v${pre.version}: ${base}; Results preview ${rc.hasPreview}, Applied unchanged while open ${unchangedWhileOpen}, ${apply ? 'Applied = preview after Apply' : 'Discard left feed as is'} ${applied}`);
      return o;
    };
    const textOf = async () => (await get(`state?user_id=${u}`)).changes.map(c => c.text);
    await stage({id: 'S1', control: 'compound request + lasting preference', request: `More pet videos and fewer livelihood news videos, and put item ${X.item_id} at #1.`, expected: 'three changes; Apply; pets change saved as a lasting preference'},
      async o => { const ops = o.d.changes.map(c => c.op); const r = o.d.after.items.find(i => i.item_id === X.item_id)?.rank; return [ops.includes('place') && r === 1 && o.d.changes.some(c => /pet/i.test(c.text)) && o.d.changes.some(c => /news/i.test(c.text)), `ops ${ops.join(',')}; item ${X.item_id} rank ${r}`]; },
      {tickOn: /pet/i});
    const mem1 = (await get(`state?user_id=${u}`)).memory; rows.at(-1).actual += ` | memory ${mem1.map(m => m.kind).join(',')}`; rows.at(-1).ok = rows.at(-1).ok && mem1.some(m => m.kind === 'preference'); save();
    const petValue = t => Number((t.find(x => /pet/i.test(x) && /more|\+/i.test(x)) || '').match(/\+([0-9.]+)/)?.[1]);
    const v1 = petValue(await textOf());
    await stage({id: 'S2', control: 'follow-up referring to what just changed', request: 'That pet boost is a bit much. Make it smaller.', expected: 'only the pets boost gets smaller; placement and news change carried forward'},
      async o => { const texts = o.d.changes.map(c => c.text); const r = o.d.after.items.find(i => i.item_id === X.item_id)?.rank; return [r === 1, `draft: ${texts.join(' ; ').slice(0, 200)}; item ${X.item_id} still rank ${r}`]; });
    const v2 = petValue(await textOf()); rows.at(-1).actual += ` | applied pets boost ${v1} -> ${v2}`; rows.at(-1).ok = rows.at(-1).ok && v2 < v1; save();
    // a manual edit interleaved: thumbs up on an item from the visible feed, applied by hand
    const manual = {id: 'S3m', control: 'manual edit interleaved (thumbs up + Apply)', request: '(by hand) thumbs up on the item at rank 5', expected: 'a manual item change applied between model requests'};
    const s3 = await get(`state?user_id=${u}`); const r5 = s3.feed.items[4];
    await page.getByRole('button', {name: `Thumbs up item ${r5.item_id}`}).first().click(); await page.getByRole('button', {name: 'Apply', exact: true}).waitFor(); await applyDraft();
    const s3b = await get(`state?user_id=${u}`); record(manual, null, s3b.changes.length === s3.changes.length + 1, `applied changes ${s3.changes.length} -> ${s3b.changes.length}; ${s3b.changes.at(-1)?.text}`, {user: u});
    await stage({id: 'S4', control: 'correct one setting', request: `Actually, put item ${X.item_id} at #3 instead of first.`, expected: 'that placement moves to rank 3; nothing else changes'},
      async o => { const r = o.d.after.items.find(i => i.item_id === X.item_id)?.rank; return [r === 3, `item ${X.item_id} rank ${r}; draft ${o.d.changes.map(c => c.text).join(' ; ').slice(0, 160)}`]; });
    await stage({id: 'S5', control: 'add an exception', request: `Keep the news reduction, but not for item ${N.item_id}.`, expected: `an exception for item ${N.item_id} on the news change`},
      async o => { const texts = (await textOf()).concat(o.d.changes.map(c => c.text)); return [o.d.changes.some(c => (c.except || []).some(e => String(e.value) === String(N.item_id))) || texts.some(t => t.includes(String(N.item_id))), `draft ${o.d.changes.map(c => c.text + (c.except?.length ? ' except ' + JSON.stringify(c.except) : '')).join(' ; ').slice(0, 220)}`]; });
    const beforeS6 = await textOf();
    await stage({id: 'S6', control: 'preserve an earlier rule (Discard at this stage)', request: 'Add more travel videos, but keep my earlier pet rule exactly as it is.', expected: 'a travel boost; the pet change untouched; this draft is Discarded'},
      async o => { const touchesPet = o.d.changes.some(c => /pet/i.test(c.text)); return [o.d.changes.some(c => /travel/i.test(c.text)) && !touchesPet, `draft ${o.d.changes.map(c => c.text).join(' ; ').slice(0, 200)}`]; }, {apply: false});
    record({id: 'S6b', control: 'Discard keeps the applied rules', request: '(Discard)', expected: 'applied changes unchanged after Discard'}, null, JSON.stringify(await textOf()) === JSON.stringify(beforeS6), `applied ${(await textOf()).length} changes`, {user: u});
    // reload: the state persists and no call is made
    const callsR = (await get('status')).provider.calls; const sR = await snap();
    await page.reload(); await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor(); await sleep(3000);
    const sR2 = await snap(); const shownUser = await page.locator('label.user select').inputValue();
    record({id: 'S7', control: 'Reload keeps the session state', request: '(reload)', expected: 'same applied feed, changes and memory; no model call'}, null,
      sR.ids === sR2.ids && shownUser === String(u) && (await get('status')).provider.calls === callsR, `feed same ${sR.ids === sR2.ids}; user ${shownUser}; calls ${callsR} -> ${(await get('status')).provider.calls}`, {user: u});
    // Undo walks back every stage exactly
    let undoOk = true, clicks = 0; const steps = [];
    for (const sgt of [...stages].reverse()) {
      while ((await snap()).ids !== sgt.pre.ids && (await get(`state?user_id=${u}`)).can_undo && clicks < 15) {
        await page.getByRole('button', {name: 'Undo the last change', exact: true}).click(); clicks++; await sleep(1500);
      }
      const okHere = (await snap()).ids === sgt.pre.ids; undoOk = undoOk && okHere; steps.push(`${sgt.id}:${okHere ? 'restored' : 'NOT restored'}`);
    }
    steps.push(`${clicks} Undo clicks`);
    record({id: 'S8', control: 'Undo at each stage back to the start', request: '(Undo repeatedly)', expected: 'each Undo restores the feed of the stage before; the start feed at the end'}, null, undoOk && (await get(`state?user_id=${u}`)).changes.length === 0, steps.join(' '), {user: u});
    // a second user is untouched
    const other = users[5]; const so = await get(`state?user_id=${other}`);
    record({id: 'S9', control: 'second user isolation', request: '(read another user)', expected: 'no changes, memory or drafts from this session'}, null, !so.changes.some(c => /pet|news|travel/i.test(c.text)) && !so.memory.some(m => String(m.request || '').includes(String(X.item_id))), `user ${other}: ${so.changes.length} changes, ${so.memory.length} memory`, {user: other});
  }

  // ------------------------------------------------------------------ long requests and the whole catalogue
  const filler = ['I teach an evening course and I use this feed as a break between marking assignments, so the mood of it matters to me more than I expected.',
    'Most days I scroll for ten minutes in the morning and again late at night, and the late session is where the feed tends to feel repetitive.',
    'I do not mind news in general, but a run of distressing clips right before bed is not what I need after a long day of teaching.',
    'My partner and I share a few interests, mainly food, travel and our two pets, and I like seeing things I can mention over dinner.',
    'I have noticed that whenever I watch one clip to the end, the feed seems to give me ten more just like it, which gets old quickly.',
    'Please treat everything below as one set of wishes for my feed, and use your judgement about sizes unless I give a number.'];
  const prose = n => { const out_ = []; let w = 0, i = 0; while (w < n) { const s = filler[i++ % filler.length]; out_.push(s); w += s.split(/\s+/).length; } return out_.join(' '); };
  const longChecks = (o, X) => { if (!o.d) return [false, summary(o)]; const t = o.d.changes.map(c => c.text).join(' ; ');
    const r = o.d.after.items.find(i => i.item_id === X.item_id)?.rank; const [pb, pa] = B(o, /^pet/i); const si = o.d.after.items.slice(0, 20).filter(i => i.item_id !== X.item_id && has(0, /social incident/i)(i)).length;
    const okk = {pets: pa > pb, hideSocial: si === 0 && /social incident/i.test(t), place: r === 1, travel: count(o.d.after.items, has(0, /travel|tour/i)) >= 2};
    return [Object.values(okk).every(Boolean), `${JSON.stringify(okk)} pets ${pb}->${pa}; item ${X.item_id} rank ${r}; changes: ${t.slice(0, 200)}`]; };
  for (const [id, words] of [['G01', 1000], ['G02', 10000]]) {
    if (!want(id)) continue;
    const u = await fresh(); await toUser(u); const X = (await fullFeed(u))[60];
    const asks = ['First: I would like more pet videos than I get now.', 'Second: hide social incident videos entirely.', `Third: put item ${X.item_id} first in my feed.`, 'Fourth: make sure at least two travel videos are in my top ten.'];
    const p1 = prose(words * 0.1), p2 = prose(words * 0.4), p3 = prose(words * 0.4);
    const request = [p1, asks[0], p2, asks[1], asks[2], p3, asks[3], 'That is everything.'].join('\n\n');
    const c = {id, control: `compound request of about ${words.toLocaleString()} words`, request, expected: 'all four wishes, spread through the text, are in the draft: pets up, Social incident hidden, the item at #1, >= 2 travel in the top 10'};
    let o; try { o = await ask(u, request, {useDom: request.length < 20000}); const [ok, actual] = longChecks(o, X); record(c, o, ok, `${request.split(/\s+/).length} words, ${request.length} chars | ${actual}`); }
    catch (e) { record(c, o, false, `test error ${e.message}`); }
    await discard().catch(() => {});
  }
  if (want('G03')) {
    const u = await fresh(); await toUser(u);
    const ids = (await fullFeed(u)).map(i => i.item_id).reverse();
    const request = `Please order my whole feed exactly in this order, first to last: ${ids.join(', ')}.`;
    const c = {id: 'G03', control: `bulk ordered list of ${ids.length.toLocaleString()} item ids`, request, expected: 'pins what it can in the given order and names the part it cannot represent before Apply (or says so without a draft); never claims the rest'};
    let o; try { o = await ask(u, request, {useDom: false});
      const cover = (o.d?.notes || []).find(n => /names [\d,]+ catalogue item ids/.test(n)) || '';
      const placed = o.d ? o.d.changes.filter(c2 => c2.op === 'place') : [];
      const inOrder = placed.length ? placed.map(c2 => ids.indexOf(Number(c2.item_id))).every((v, i, a) => i === 0 || a[i - 1] < v) : false;
      const ok = o.d ? (/in the order your request lists them/.test(cover) && /Not acted on/.test(cover) && inOrder) : /100|cannot|can't|only|limit/i.test(o.words);
      record(c, o, ok, `${ids.length} ids, ${request.length} chars | ${o.d ? `${placed.length} placed (in order ${inOrder}); note: ${cover.slice(0, 260)}` : summary(o)}`);
    } catch (e) { record(c, o, false, `test error ${e.message}`); }
    await discard().catch(() => {});
  }
  await browser.close();
  const fails = rows.filter(r => !r.ok).length;
  console.log(`\n${rows.length - fails} passed, ${fails} failed; matrix: ${path.join(out, 'live-stress.md')}`);
  if (fails) process.exitCode = 1;
})().catch(e => { console.error(e); save(); process.exitCode = 1; });
