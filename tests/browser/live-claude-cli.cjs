// LIVE integration check of the Claude Code route (real subscription, real model): in a real browser on the demo URL,
// a compound request is drafted by Claude Opus 5.5 at medium effort through the app and the dedicated tmux session; the
// draft, the Results preview, Apply and Undo are verified against the server state. Then one vague request. Each draft
// is a real model call on the signed-in Claude subscription (no API key; no automatic retry).
//   node tests/browser/live-claude-cli.cjs <url> <playwright module path> <out dir> [user]
// The server must be the real demo server (no --fake-claude-cli / --fake-provider-api):
//   .\run-app.cmd --provider claude-cli --model claude-opus-5-5 --effort medium --claude-terminal feedctrl-claude
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const base = (process.argv[2] || '').replace(/\/$/, '');
const {chromium} = require(process.argv[3] || 'playwright');
const out = process.argv[4] || '.';
const USER = process.argv[5] || '14';
const COMPOUND = 'Show me more pet videos, but not cats, and fewer social incident videos.';
const VAGUE = 'Make my feed better.';
if (!base) throw new Error('Pass the demo URL, e.g. http://127.0.0.1:8995');
const log = [], note = s => { log.push(s); console.log(s); };

(async () => {
  fs.mkdirSync(out, {recursive: true});
  const browser = await chromium.launch({channel: 'chrome', headless: true});
  const page = await browser.newPage({viewport: {width: 1400, height: 1000}});
  page.setDefaultTimeout(30000);
  const shot = n => page.screenshot({path: path.join(out, n + '.png'), fullPage: true});
  const api = async (p, body) => { const r = body ? await page.request.post(base + '/api/' + p, {data: body}) : await page.request.get(base + '/api/' + p);
    assert.ok(r.ok(), await r.text()); return r.json(); };
  const state = () => api('state?user_id=' + USER);
  const feedTab = page.getByRole('tab', {name: 'Feed', exact: true}), resultsTab = page.getByRole('tab', {name: 'Results', exact: true});
  const live = page.getByRole('region', {name: 'Live feed results'});
  const previewCol = live.locator('thead th', {hasText: /^Preview \(not applied\)$/});
  const term = page.getByRole('region', {name: 'Headless Claude terminal'});
  const results = async () => { await resultsTab.click(); await live.waitFor(); };
  const waitIdle = async () => { const t = Date.now(); await page.waitForTimeout(500);
    while (await page.locator('.stage').count()) { if (Date.now() - t > 960000) throw new Error('no answer within 16 min'); await page.waitForTimeout(1000); } };
  const ask = async text => {
    await feedTab.click(); await page.getByRole('textbox', {name: 'Your request'}).fill(text);
    const t0 = Date.now(); await page.getByRole('button', {name: 'Draft from text', exact: true}).click(); await waitIdle();
    return (Date.now() - t0) / 1000;
  };
  const record = {url: base, user: USER, steps: []};
  try {
    // 1. the real route, checked before any call
    const st = await api('status'), t0 = await api('terminal');
    const head = execFileSync('git', ['rev-parse', 'HEAD'], {cwd: path.resolve(__dirname, '..', '..')}).toString().trim();
    assert.equal(st.provider.provider, 'claude-cli'); assert.equal(st.provider.model, 'claude-opus-5-5'); assert.equal(st.provider.effort, 'medium');
    assert.equal(st.provider.terminal, 'feedctrl-claude'); assert.equal(st.model_setup.test_transport, false, 'not a test server');
    assert.equal(st.provider.max_calls, null, 'no project call cap on the subscription route');
    assert.equal(st.provider.call_timeout_s, null, 'no app time limit on a model call');
    assert.ok(t0.configured && t0.ready && t0.signed_in === true, JSON.stringify(t0));
    assert.ok(!/fake/i.test(String(t0.plan)), 'a real CLI (not the fake test CLI)');
    assert.equal(st.server.commit, head, 'the server runs this checkout');
    record.server = {pid: st.server.pid, commit: st.server.commit, clean: st.server.worktree_clean, route: st.provider.route};
    record.terminal_before = {session: t0.session, tmux: t0.tmux, runs: t0.runs_this_server, plan: t0.plan};
    note(`server pid ${st.server.pid} commit ${st.server.commit.slice(0, 7)} clean ${st.server.worktree_clean}; route ${st.provider.route}; terminal ${t0.session} ready, signed in (${t0.plan}), ${t0.runs_this_server} runs`);
    await page.goto(base + '/');
    await page.getByLabel('Active route').getByText('Claude CLI (subscription) · claude-opus-5-5 · effort medium', {exact: false}).waitFor();
    await page.locator('label.user select').selectOption(USER);
    await page.getByRole('heading', {name: /^(Your feed|Feed after Apply \(preview\))$/}).first().waitFor();
    let s = await state();
    if (s.latest_draft) { await api('draft/discard', {user_id: Number(USER), draft_id: s.latest_draft}); await page.reload(); await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor(); s = await state(); }
    const baseline = {feed: s.feed.ranked_ids, version: s.version, applied: (await api('results?user_id=' + USER)).live.applied};
    await shot('live-0-start');
    // 2. compound request -> a real Opus 5.5 medium draft through the tmux session
    let secs = await ask(COMPOUND);
    if (await page.getByText('The model asks:', {exact: false}).count()) {
      const opt = page.locator('.assumption .buttons button').first();
      note(`the model asked first: "${(await page.locator('.assumption p').first().innerText()).slice(0, 300)}"`);
      if (await opt.count()) { await opt.click(); await waitIdle(); }
    }
    await page.getByRole('heading', {name: 'Feed after Apply (preview)', exact: true}).waitFor({timeout: 60000});
    await page.waitForFunction(x => localStorage.getItem('fc.draft.' + x), USER);
    const d = await api(`draft?user_id=${USER}&draft_id=${await page.evaluate(x => localStorage.getItem('fc.draft.' + x), USER)}`);
    assert.equal(d.source, 'model'); assert.ok(d.changes.length >= 2, 'a compound draft');
    assert.ok(d.calls.length && d.calls.every(c => c.provider === 'claude-cli' && c.effort === 'medium' && !c.error), JSON.stringify(d.calls));
    assert.ok(d.calls.every(c => /claude-opus-5-5/.test(c.served_by || '')), 'served by Claude Opus 5.5: ' + d.calls.map(c => c.served_by).join(','));
    await page.getByText('effort medium sent', {exact: false}).first().waitFor();
    const t1 = await api('terminal');
    assert.ok(t1.runs_this_server >= t0.runs_this_server + d.calls.length, 'each call ran in the tmux session');
    assert.equal((await state()).version, baseline.version, 'a draft applies nothing');
    record.steps.push({step: 'compound draft', request: COMPOUND, seconds: secs, changes: d.changes.map(c => c.text),
      calls: d.calls.map(c => ({task: c.task, served_by: c.served_by, effort: c.effort, latency_s: c.latency_s, cost_usd_reported: c.cost_usd})),
      terminal_runs: [t0.runs_this_server, t1.runs_this_server]});
    note(`compound draft in ${secs.toFixed(0)} s: ${d.changes.map(c => c.text).join(' | ')}; ${d.calls.length} call(s) served by ${[...new Set(d.calls.map(c => c.served_by))]} at effort medium; terminal runs ${t0.runs_this_server} -> ${t1.runs_this_server}`);
    await shot('live-1-draft');
    // 3. Results: preview column = the previewed feed; Applied unchanged
    const cards = (await page.locator('article.card').evaluateAll(a => a.map(x => Number(x.getAttribute('data-item'))))).slice(0, 10);
    assert.deepEqual(cards, d.after.items.map(i => i.item_id).slice(0, cards.length), 'previewed feed = draft');
    await results(); await previewCol.waitFor();
    const r1 = await api(`results?user_id=${USER}&draft_id=${d.draft_id}&draft_rev=${d.rev}`);
    assert.deepEqual(r1.live.preview.ranking_top, d.after.items.map(i => i.item_id)); assert.equal(r1.live.preview.eligible, d.after.eligible);
    // Applied unchanged: the same feed and metrics (its label rows now also measure the preview's targets, by design)
    const core = a => ({ranking_top: a.ranking_top, eligible: a.eligible, fill_rate: a.fill_rate, hr1: a.hr1, ndcg10: a.ndcg10});
    assert.deepEqual(core(r1.live.applied), core(baseline.applied), 'Applied unchanged by the preview');
    assert.deepEqual((await state()).feed.ranked_ids, baseline.feed, 'applied feed unchanged by the preview');
    await shot('live-2-results-preview');
    note(`Results: preview eligible ${r1.live.preview.eligible} (applied ${r1.live.applied.eligible}, unchanged); preview top 10 = previewed feed`);
    // reload with the preview open: the same draft and preview come back
    await page.reload(); await page.getByRole('heading', {name: 'Feed after Apply (preview)', exact: true}).waitFor();
    await results(); await previewCol.waitFor();
    // 4. Apply: Applied = the prior preview, Preview cleared
    await feedTab.click(); await page.getByRole('button', {name: 'Apply', exact: true}).click();
    await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor();
    await results(); await page.waitForTimeout(500); assert.equal(await previewCol.count(), 0, 'preview cleared after Apply');
    const r2 = await api('results?user_id=' + USER), s2 = await state();
    assert.deepEqual(r2.live.applied.ranking_top, r1.live.preview.ranking_top); assert.equal(r2.live.applied.eligible, r1.live.preview.eligible);
    assert.equal(s2.version, baseline.version + 1);
    await shot('live-3-applied');
    note(`Apply: Applied = prior preview (eligible ${r2.live.applied.eligible}); version ${baseline.version} -> ${s2.version}`);
    // 5. Undo: back to the baseline exactly
    await feedTab.click(); await page.getByRole('button', {name: 'Undo the last change', exact: true}).click();
    await page.waitForFunction(async ([u, n]) => (await (await fetch('/api/state?user_id=' + u)).json()).feed.ranked_ids[0] === n, [USER, baseline.feed[0]]);
    const s3 = await state(), r3 = await api('results?user_id=' + USER);
    assert.deepEqual(s3.feed.ranked_ids, baseline.feed); assert.deepEqual(r3.live.applied, baseline.applied);
    await results(); await page.waitForTimeout(500); assert.equal(await previewCol.count(), 0);
    note('Undo: feed and Results equal the baseline exactly');
    // 6. a vague request: a question or a draft with stated assumptions; the feed is unchanged either way
    const v0 = (await state()).version;
    secs = await ask(VAGUE);
    const asked = await page.getByText(/The model (asks|says):/).count();
    const drafted = await page.getByRole('heading', {name: 'Feed after Apply (preview)', exact: true}).count();
    const err = await page.locator('.alert[role=alert]').count() ? await page.locator('.alert[role=alert]').innerText() : '';
    assert.ok(asked || drafted, 'the vague request gets a question or a draft: ' + err);
    assert.equal((await state()).version, v0, 'nothing applied by the vague request');
    assert.deepEqual((await state()).feed.ranked_ids, baseline.feed, 'the feed is unchanged by the vague request');
    const words = asked ? await page.locator('.assumption p').first().innerText() : '';
    record.steps.push({step: 'vague request', request: VAGUE, seconds: secs, outcome: asked ? 'question' : 'draft', reply: words.slice(0, 600)});
    note(`vague request in ${secs.toFixed(0)} s: ${asked ? 'the model asked: "' + words.slice(0, 200) + '"' : 'a draft (discarded)'}`);
    await shot('live-4-vague');
    if (drafted) { await page.getByRole('button', {name: 'Discard', exact: true}).click(); await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor(); }
    else if (asked) await page.getByRole('button', {name: 'Start over instead'}).click();
    const t2 = await api('terminal');
    record.terminal_after = {runs: t2.runs_this_server, running: t2.running_drafts, ready: t2.ready};
    assert.equal(t2.running_drafts, 0, 'no draft window left running');
    note(`terminal after: ${t2.runs_this_server} runs, ${t2.running_drafts} running, ready ${t2.ready}`);
    record.pass = true;
    console.log('PASS live Claude Code route: Opus 5.5 medium draft through the tmux session; Results, Apply, Undo; vague request');
  } catch (e) {
    record.pass = false; record.error = String(e.stack || e);
    await shot('live-FAIL').catch(() => {});
    throw e;
  } finally {
    fs.writeFileSync(path.join(out, 'live-claude-cli.json'), JSON.stringify(record, null, 1));
    fs.writeFileSync(path.join(out, 'live-claude-cli-log.txt'), log.join('\n') + (record.pass ? '\nPASS\n' : '\nFAIL\n'));
    await browser.close();
  }
})().catch(e => { console.error(e); process.exitCode = 1; });
