// Demo acceptance on the one demo URL (http://127.0.0.1:8995/), in a real browser, for all four routes on one page:
// MANUAL (by hand), Claude CLI (subscription; here a fake CLI run in the dedicated tmux session), OpenAI API and
// Anthropic API (dummy keys; the server's fake API). For each route: known user and feed -> draft -> the previewed feed
// and the Results Preview column agree while Applied is unchanged -> Discard -> switch users with a preview open ->
// Apply -> Undo back to the baseline. Then provider switching (explicit, checked before drafting), key errors, a page
// reload and a server restart on the same URL with the terminal status checked again. Model setup: only models that
// can draft are offered; the effort choices are the ones the (fake) provider reports or accepts for that model, and the
// outbound requests carry exactly the chosen model and effort, with no SDK retry. A compound and a vague request go
// through the (literal) fake API. No network, no account, no cost.
//
//   node tests/browser/demo-acceptance.cjs <playwright module path> <out dir>
// It starts and restarts the server itself (port 8995 must be free); see SERVER below.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {chromium} = require(process.argv[2] || 'playwright');
const out = process.argv[3] || '.';
const ROOT = path.resolve(__dirname, '..', '..');
const PORT = 8995, base = `http://127.0.0.1:${PORT}`;
const PY = path.join(ROOT, process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python');
const SERVER = ['scripts/run_app.py', '--port', String(PORT), '--provider', 'claude-cli', '--model', 'claude-opus-5-5',
  '--effort', 'medium', '--claude-terminal', 'feedctrl-claude', '--fake-provider-api', '--fake-claude-cli'];
const KEYS = {
  openai: {valid: 'sk-test-valid-browser-0123456789', bad: 'sk-test-wrong-browser-0123456789', quota: 'sk-test-quota-browser-0123456789',
    name: 'OpenAI API', model: 'gpt-5-mini', all: 7, cannot: 3, efforts: ['minimal', 'low', 'medium', 'high'], effort: 'low',
    noEffort: 'gpt-4.1-mini', field: 'reasoning_effort'},
  anthropic: {valid: 'sk-ant-test-valid-browser-0123456789', bad: 'sk-ant-test-wrong-browser-0123456789', quota: 'sk-ant-test-quota-browser-0123456789',
    name: 'Anthropic API', model: 'claude-opus-5-5', all: 5, cannot: 1, efforts: ['low', 'medium', 'high', 'xhigh', 'max'], effort: 'high',
    noEffort: 'claude-haiku-5-5', field: 'effort'},
};
const log = [];
const note = s => { log.push(s); console.log(s); };
let server = null;

async function startServer(tag) {
  const logFile = fs.openSync(path.join(out, `server-${tag}.log`), 'w');
  server = spawn(PY, SERVER, {cwd: ROOT, stdio: ['ignore', logFile, logFile]});
  for (let i = 0; i < 240; i++) {
    if (server.exitCode != null) throw new Error(`server exited (${server.exitCode}); see server-${tag}.log`);
    try { const r = await fetch(base + '/api/status'); if (r.ok) return r.json(); } catch { /* not yet */ }
    await new Promise(r => setTimeout(r, 500));
  }
  throw new Error('server did not start');
}
async function stopServer() {
  if (!server || server.exitCode != null) return;
  const done = new Promise(r => server.once('exit', r));
  // Windows: the venv python.exe is a launcher with a child process; end the whole tree.
  if (process.platform === 'win32') spawn('taskkill', ['/PID', String(server.pid), '/T', '/F'], {stdio: 'ignore'}); else server.kill();
  await done;
  for (let i = 0; i < 40; i++) { try { await fetch(base + '/api/status'); } catch { return; } await new Promise(r => setTimeout(r, 250)); }
}

(async () => {
  try { await fetch(base + '/api/status'); throw new Error(`port ${PORT} is already in use; stop that server first`); }
  catch (e) { if (e.message.includes('already in use')) throw e; }
  fs.mkdirSync(out, {recursive: true});
  const st0 = await startServer('1');
  note(`server 1: pid ${st0.server?.pid}, route ${st0.provider.route}, ${st0.provider.provider} · ${st0.provider.model}`);
  const browser = await chromium.launch({channel: 'chrome', headless: true});
  const page = await browser.newPage({viewport: {width: 1400, height: 1000}});
  page.setDefaultTimeout(30000);
  const shot = name => page.screenshot({path: path.join(out, name + '.png')});
  try {
    const api = async (p, body) => {
      const r = body ? await page.request.post(base + '/api/' + p, {data: body}) : await page.request.get(base + '/api/' + p);
      assert.ok(r.ok(), await r.text()); return r.json();
    };
    const setup = page.getByRole('form', {name: 'Model setup'});
    const activeRoute = setup.getByLabel('Active route');
    const termPanel = page.getByRole('region', {name: 'Headless Claude terminal'});
    const feedTab = page.getByRole('tab', {name: 'Feed', exact: true}), resultsTab = page.getByRole('tab', {name: 'Results', exact: true});
    const live = page.getByRole('region', {name: 'Live feed results'});
    const previewCol = live.locator('thead th', {hasText: /^Preview \(not applied\)$/});
    const userSel = page.locator('label.user select');
    const cell = async (row, col) => {
      const heads = await live.locator('thead th').allInnerTexts();
      const tr = live.locator('tbody tr', {has: page.locator('th', {hasText: row})}).first();
      return (await tr.locator('td').nth(heads.indexOf(col) - 1).innerText()).trim();
    };
    const state = u => api('state?user_id=' + u);
    const openDraft = async u => {
      await page.waitForFunction(x => localStorage.getItem('fc.draft.' + x), u);
      return api(`draft?user_id=${u}&draft_id=${await page.evaluate(x => localStorage.getItem('fc.draft.' + x), u)}`);
    };
    const toUser = async u => { await feedTab.click(); await userSel.selectOption(String(u)); await page.waitForFunction(x => document.querySelector('label.user select').value === x, String(u));
      await page.getByRole('heading', {name: /^(Your feed|Feed after Apply \(preview\))$/}).first().waitFor(); };
    const results = async () => { await resultsTab.click(); await live.waitFor(); };
    const noPreview = async () => { await live.waitFor(); await page.waitForTimeout(300); assert.equal(await previewCol.count(), 0, 'stale preview column'); };
    const appliedMatches = async (u, baseline) => {      // Results Applied = the applied feed (and = baseline if given)
      const s = await state(u), r = await api('results?user_id=' + u);
      assert.deepEqual(r.live.applied.ranking_top, s.feed.ranked_ids.slice(0, 10), 'Results applied = feed');
      assert.equal(await cell('Eligible items', 'Applied'), String(r.live.applied.eligible), 'Applied cell');
      if (baseline) { assert.deepEqual(r.live.applied, baseline.applied, 'Applied = baseline'); assert.deepEqual(s.feed.ranked_ids, baseline.feed, 'feed = baseline'); }
      return r;
    };
    const previewAgrees = async (u, d) => {   // the previewed feed on the page = the Results Preview column = the draft
      await feedTab.click(); await page.getByRole('heading', {name: 'Feed after Apply (preview)', exact: true}).waitFor();
      const cards = (await page.locator('article.card').evaluateAll(a => a.map(x => Number(x.getAttribute('data-item'))))).slice(0, 10);
      const draftTop = d.after.items.map(i => i.item_id);
      assert.deepEqual(cards, draftTop.slice(0, cards.length), 'previewed feed cards = draft after');
      await results(); await previewCol.waitFor();
      const r = await api(`results?user_id=${u}&draft_id=${d.draft_id}&draft_rev=${d.rev}`);
      assert.deepEqual(r.live.preview.ranking_top, draftTop, 'Results preview ranking = previewed feed');
      assert.equal(await cell('Eligible items', 'Preview (not applied)'), String(d.after.eligible), 'Preview eligible count');
      assert.equal(r.live.preview.eligible, d.after.eligible);
      return {r, cards};
    };
    const makeDraft = async (kind, u) => {
      await feedTab.click();
      if (kind === 'manual') {
        const card = page.locator('article.card').nth(2), item = Number(await card.getAttribute('data-item'));
        await card.getByRole('button', {name: `Hide item ${item}`}).click();
      } else {
        await page.getByLabel('Drafts use').waitFor();
        await page.getByRole('textbox', {name: 'Your request'}).fill('hide Social incident');
        await page.getByRole('button', {name: 'Draft from text', exact: true}).click();
      }
      await page.getByRole('heading', {name: 'Feed after Apply (preview)', exact: true}).waitFor();
      const d = await openDraft(u);
      if (kind !== 'manual') {
        assert.equal(d.source, 'model'); assert.ok(d.calls.length && d.calls.every(c => c.provider === kind), `calls went to ${kind}`);
        const want = kind === 'claude-cli' ? 'medium' : KEYS[kind].effort;
        assert.ok(d.calls.every(c => c.effort === want), `every call records the effort sent (${want})`);
        await page.getByText(`effort ${want} sent`, {exact: false}).first().waitFor();
        if (kind !== 'claude-cli') {      // what actually left the server (the fake API's record; never a key)
          const sent = (await api('test/outbound')).requests.filter(x => x.method === 'POST' && x.host === (kind === 'openai' ? 'api.openai.com' : 'api.anthropic.com')).slice(-d.calls.length);
          assert.ok(sent.length && sent.every(x => x.model === KEYS[kind].model && x[KEYS[kind].field] === want && x.retry_count === '0' && !x.fallbacks && x.format === 'json_schema'),
            JSON.stringify(sent));
          note(`${kind} outbound: ${sent.length} request(s), model ${sent[0].model}, ${KEYS[kind].field}=${sent[0][KEYS[kind].field]}, format ${sent[0].format}, SDK retry count ${sent[0].retry_count}, fallbacks ${sent[0].fallbacks}`);
        }
      }
      return d;
    };
    const use = async kind => {           // explicit switch, verified before any draft
      const before = (await api('status')).provider.route, wasActive = (await api('status')).provider.provider === kind;
      await setup.getByLabel('Provider', {exact: true}).selectOption(kind);
      assert.equal((await api('status')).provider.route, before, 'selecting a provider alone changes nothing');
      if (kind === 'claude-cli') {
        if ((await api('status')).provider.provider !== 'claude-cli') await setup.getByRole('button', {name: 'Use Claude CLI'}).click();
      } else {
        const K = KEYS[kind], box = setup.getByLabel(`${K.name} key`, {exact: true});
        await setup.getByLabel('Selected route').getByText(`Selected, not active yet: ${K.name}`, {exact: false}).waitFor();
        await box.fill(K.bad); await setup.getByRole('button', {name: 'Load models'}).click();
        const a1 = (await setup.getByRole('alert').filter({hasText: 'rejected the key (401)'}).innerText()).trim();
        assert.equal(await box.inputValue(), '', 'typed key cleared after a refusal');
        await box.fill(K.quota); await setup.getByRole('button', {name: 'Load models'}).click();
        const a2 = (await setup.getByRole('alert').filter({hasText: /quota|credit/}).innerText()).trim();
        await box.fill(kind === 'openai' ? KEYS.anthropic.valid : KEYS.openai.valid); await setup.getByRole('button', {name: 'Load models'}).click();
        const a3 = (await setup.getByRole('alert').filter({hasText: 'was not sent anywhere'}).innerText()).trim();
        note(`${kind} key errors: invalid -> "${a1}" | quota -> "${a2}" | other provider's key -> "${a3}"`);
        await shot(`${kind}-0-invalid-key-errors`);
        await box.fill(K.valid); await setup.getByRole('button', {name: 'Load models'}).click();
        const modelSel = setup.getByLabel('Model', {exact: true}), effortSel = setup.getByRole('combobox', {name: 'Effort'});
        await modelSel.locator('option', {hasText: K.model}).first().waitFor({state: 'attached'});
        const offered = await modelSel.locator('option').count();
        assert.equal(offered, K.all - K.cannot, 'only models that can draft are offered');
        await setup.getByText(`${K.all} model IDs for this key: ${K.all - K.cannot} can draft`, {exact: false}).waitFor();
        const hidden = setup.getByRole('group', {name: 'Models that cannot draft'});
        await hidden.locator('summary').click();
        assert.equal(await hidden.locator('li').count(), K.cannot, 'the hidden models are listed with reasons');
        note(`${kind} model discovery: ${K.all} IDs, ${offered} offered, ${K.cannot} not offered (${(await hidden.locator('li').allInnerTexts()).join('; ')})`);
        assert.equal((await api('status')).provider.route, before, 'Load models changes nothing');
        // a model without effort support shows no effort choice; the default model shows exactly the levels it accepts
        await modelSel.selectOption(K.noEffort);
        await setup.getByText('Effort: not supported by this model', {exact: false}).waitFor();
        assert.equal(await effortSel.count(), 0, 'no effort choice for a model without effort support');
        await modelSel.selectOption(K.model);
        await effortSel.waitFor();
        assert.deepEqual(await effortSel.locator('option').allInnerTexts(), K.efforts, 'effort levels = what the provider reports');
        await effortSel.selectOption(K.effort);
        await setup.getByLabel('Selected route').getByText(`${K.model} · effort ${K.effort}`, {exact: false}).waitFor();
        assert.equal((await api('status')).provider.route, before, 'choosing a model and effort changes nothing');
        note(`${kind} effort: ${K.noEffort} offers none; ${K.model} offers ${K.efforts.join('/')}; chose ${K.effort} (selected, not active yet)`);
        await setup.getByRole('button', {name: 'Use this model'}).click();
      }
      const name = kind === 'claude-cli' ? 'Claude CLI (subscription)' : KEYS[kind].name;
      await activeRoute.getByText(name, {exact: false}).waitFor();
      const s = (await api('status')).provider;
      assert.equal(s.provider, kind); if (!wasActive) assert.notEqual(s.route, before, 'a new route id');
      if (kind !== 'claude-cli') { assert.equal(s.effort, KEYS[kind].effort); await activeRoute.getByText(`effort ${KEYS[kind].effort} (sent with each request)`).waitFor(); }
      else assert.equal(s.effort, 'medium');
      assert.equal(await activeRoute.getAttribute('data-route'), s.route, 'the page shows the active route');
      assert.equal(await page.locator('input[type=password]').count() ? await page.locator('input[type=password]').inputValue() : '', '');
      note(`switch to ${kind}: active route ${s.route} shown before drafting (${(await activeRoute.innerText()).trim()})`);
    };

    await page.goto(base + '/');
    await setup.waitFor();
    assert.equal(page.url(), base + '/');
    await activeRoute.getByText('Claude CLI (subscription) · claude-opus-5-5', {exact: false}).waitFor();
    await termPanel.getByText('ready', {exact: true}).waitFor();
    note(`page: ${page.url()} active route "${(await activeRoute.innerText()).trim()}"`);
    note(`terminal panel: "${(await termPanel.locator('p').first().innerText()).trim()}"`);
    await shot('00-start');
    const all = (await api('users')).map(u => u.user_id);
    const USERS = {manual: all[0], 'claude-cli': all[1], openai: all[2], anthropic: all[3]}, OTHER = all[4];

    for (const kind of ['manual', 'claude-cli', 'openai', 'anthropic']) {
      const u = USERS[kind];
      if (kind !== 'manual') await use(kind);
      await toUser(u);
      const s0 = await state(u); const r0 = await api('results?user_id=' + u);
      const baseline = {feed: s0.feed.ranked_ids, applied: r0.live.applied};
      const other0 = await api('results?user_id=' + OTHER);
      await results(); await noPreview(); await appliedMatches(u, baseline);
      note(`${kind}: user ${u} baseline: applied eligible ${baseline.applied.eligible}, top ${baseline.feed.slice(0, 3).join(',')}..., no preview`);
      // draft -> preview agrees, Applied unchanged
      let d = await makeDraft(kind, u);
      let {r, cards} = await previewAgrees(u, d);
      await appliedMatches(u, baseline);
      await shot(`${kind}-1-preview-results`);
      note(`${kind} draft: previewed feed top ${cards.length} = Results preview ranking; preview eligible ${r.live.preview.eligible}, Applied unchanged (${r.live.applied.eligible})`);
      // Discard: Applied unchanged, Preview cleared
      await feedTab.click(); await page.getByRole('button', {name: 'Discard', exact: true}).click();
      await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor();
      await results(); await noPreview(); await appliedMatches(u, baseline);
      note(`${kind} Discard: Preview cleared, Applied unchanged`);
      // switch users with a preview open: nothing leaks to the other user; back again shows it
      d = await makeDraft(kind, u);
      await results(); await previewCol.waitFor();
      await toUser(OTHER); await results(); await noPreview();
      assert.deepEqual((await api('results?user_id=' + OTHER)).live.applied, other0.live.applied, 'other user applied unchanged');
      assert.equal(await cell('Eligible items', 'Applied'), String(other0.live.applied.eligible));
      await toUser(u); await results(); await previewCol.waitFor();
      note(`${kind} user switch with preview open: user ${OTHER} shows no preview and its own Applied; back to ${u} the preview returns`);
      // Apply: Results Applied = the prior preview, Preview cleared
      ({r} = await previewAgrees(u, d));
      const prior = r.live.preview;
      await feedTab.click(); await page.getByRole('button', {name: 'Apply', exact: true}).click();
      await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor();
      await results(); await noPreview(); r = await appliedMatches(u);
      assert.deepEqual(r.live.applied.ranking_top, prior.ranking_top); assert.equal(r.live.applied.eligible, prior.eligible);
      await shot(`${kind}-2-applied-results`);
      note(`${kind} Apply: Results Applied = prior preview (eligible ${r.live.applied.eligible}), Preview cleared`);
      // Undo: feed and Results back to the baseline
      await feedTab.click(); await page.getByRole('button', {name: 'Undo the last change', exact: true}).click();
      await page.waitForFunction(async ([x, n]) => (await (await fetch('/api/state?user_id=' + x)).json()).feed.ranked_ids[0] === n, [u, baseline.feed[0]]);
      await results(); await noPreview(); await appliedMatches(u, baseline);
      note(`${kind} Undo: feed and Results equal the baseline exactly`);
      if (kind === 'claude-cli') {
        await termPanel.getByRole('button', {name: 'Check again'}).click();
        await termPanel.getByText(/[1-9]\d* runs? since this server started/).waitFor();
        note(`terminal after CLI drafts: "${(await termPanel.locator('p').first().innerText()).trim()}"`);
      }
      const page_ = await page.evaluate(() => JSON.stringify({...localStorage}) + JSON.stringify({...sessionStorage}) + document.documentElement.outerHTML + location.href);
      for (const K of Object.values(KEYS)) for (const k of [K.valid, K.bad, K.quota]) assert.ok(!page_.includes(k), 'key in browser storage or page');
    }
    // a compound and a vague request on the language route (the fake API answers literally, so this is plumbing)
    {
      const u = USERS.anthropic; await toUser(u); const s0 = await state(u);
      await page.getByRole('textbox', {name: 'Your request'}).fill('make my feed better');
      await page.getByRole('button', {name: 'Draft from text', exact: true}).click();
      await page.getByText('The model asks:', {exact: false}).waitFor();
      assert.equal((await state(u)).version, s0.version, 'a vague request changes nothing');
      assert.equal(await page.getByRole('heading', {name: 'Feed after Apply (preview)', exact: true}).count(), 0, 'no draft from a vague request');
      note('vague request: the route answers with a question, no draft, the feed unchanged');
      await page.getByRole('button', {name: 'Start over instead'}).click();
      await page.getByRole('textbox', {name: 'Your request'}).fill('more Pets and hide Social incident');
      await page.getByRole('button', {name: 'Draft from text', exact: true}).click();
      await page.getByRole('heading', {name: 'Feed after Apply (preview)', exact: true}).waitFor();
      const d = await openDraft(u);
      assert.deepEqual(d.changes.map(c => c.op).sort(), ['adjust', 'hide'], 'both parts of the compound request are drafted');
      await previewAgrees(u, d); await appliedMatches(u, {feed: s0.feed.ranked_ids, applied: (await api('results?user_id=' + u)).live.applied});
      await feedTab.click(); await page.getByRole('button', {name: 'Discard', exact: true}).click();
      await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor();
      note(`compound request: one draft with ${d.changes.map(c => c.text).join(' + ')}; preview agrees; discarded`);
    }
    // a page showing an old route cannot draft on the new one
    const stale = (await api('status')).provider.route;
    await api('model-setup/clear', {});
    const refused = await page.request.post(base + '/api/propose', {data: {user_id: USERS.openai, request: 'hide Social incident', route: stale}});
    assert.equal(refused.status(), 409); note(`stale route: ${refused.status()} "${(await refused.json()).detail}"`);
    await activeRoute.getByText('Claude CLI (subscription) · claude-opus-5-5', {exact: false}).waitFor({timeout: 15000});
    note('route changed outside this page: the page shows the new active route within 5 s');
    // reload: same URL, the server's active route shown, no key on the page
    await use('anthropic');
    await page.reload(); await setup.waitFor();
    await activeRoute.getByText('Anthropic API · claude-opus-5-5', {exact: false}).waitFor();
    assert.equal(page.url(), base + '/'); assert.equal(await setup.getByLabel('Provider', {exact: true}).inputValue(), 'anthropic');
    note(`reload: ${page.url()} still shows the active route "${(await activeRoute.innerText()).trim()}"; key field empty`);
    await shot('90-after-reload');
    // restart the server on the same URL: page keys are gone (memory only); the CLI route and terminal status return
    const statusText = JSON.stringify(await api('status')) + JSON.stringify(await api('calls?all=1')) + JSON.stringify(await api('terminal'));
    for (const K of Object.values(KEYS)) for (const k of [K.valid, K.bad, K.quota]) assert.ok(!statusText.includes(k), 'key in status');
    await stopServer();
    const st1 = await startServer('2');
    assert.notEqual(st1.server?.pid, st0.server?.pid);
    await page.reload(); await setup.waitFor();
    assert.equal(page.url(), base + '/');
    await activeRoute.getByText('Claude CLI (subscription) · claude-opus-5-5', {exact: false}).waitFor();
    await termPanel.getByText('ready', {exact: true}).waitFor();
    await termPanel.getByText('0 runs since this server started', {exact: false}).waitFor();
    for (const u of Object.values(USERS)) { await toUser(u); await results(); await noPreview(); }
    note(`restart: new pid ${st1.server?.pid}, same URL ${page.url()}, active route "${(await activeRoute.innerText()).trim()}", no preview for the four users`);
    note(`terminal after restart: "${(await termPanel.locator('p').first().innerText()).trim()}"`);
    await shot('91-after-restart');
    fs.writeFileSync(path.join(out, 'browser-log.txt'), log.join('\n') + '\nPASS\n');
    console.log('PASS demo acceptance: manual, Claude CLI, OpenAI API, Anthropic API; reload; restart');
  } catch (e) {
    await page.screenshot({path: path.join(out, 'FAIL.png'), fullPage: true}).catch(() => {});
    fs.writeFileSync(path.join(out, 'browser-log.txt'), log.join('\n') + '\nFAIL ' + e.stack + '\n');
    throw e;
  } finally { await browser.close(); await stopServer(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
