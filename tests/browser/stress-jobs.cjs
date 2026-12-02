// Background requests in a real browser on http://127.0.0.1:8995/, through the real wrapper and the dedicated tmux
// session with a fake Claude CLI (no account, no model, no cost). The fake CLI reads test hooks from the request text:
// [[fake-delay:N]] makes the first call take N seconds, [[fake-crash]] exits without an answer, [[fake-context]] reports
// a context-window refusal. Checked: visible progress and Cancel; reload, a dropped connection, switching views and a
// duplicate submit never send the request again; an old reply never overwrites newer state (it arrives stale); a crash
// and a context refusal are named and change nothing; a ~10,000-word request is accepted; the main workflow by keyboard;
// and (with --long N) a controlled job of N seconds (1,260 for the 20-minute gate) is not cut off by the app.
//
//   node tests/browser/stress-jobs.cjs <playwright module path> <out dir> [--long 1260]
// It starts the server itself (port 8995 must be free).
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {chromium} = require(process.argv[2] || 'playwright');
const out = process.argv[3] || '.';
const LONG = process.argv.includes('--long') ? Number(process.argv[process.argv.indexOf('--long') + 1]) : 0;
const ROOT = path.resolve(__dirname, '..', '..');
const PORT = 8995, base = `http://127.0.0.1:${PORT}`;
const PY = path.join(ROOT, process.platform === 'win32' ? '.venv/Scripts/python.exe' : '.venv/bin/python');
const SERVER = ['scripts/run_app.py', '--port', String(PORT), '--provider', 'claude-cli', '--model', 'claude-opus-5-5',
  '--effort', 'medium', '--claude-terminal', 'feedctrl-claude', '--fake-claude-cli'];
const rows = [];
const row = (control, initial, expected, actual, ok) => { rows.push({control, initial, expected, actual, ok, evidence: 'simulated (fake CLI in tmux)'}); console.log(`${ok ? 'PASS' : 'FAIL'} ${control}: ${actual}`); if (!ok) process.exitCode = 1; };
let server = null;
const sleep = ms => new Promise(r => setTimeout(r, ms));

async function startServer() {
  const logFile = fs.openSync(path.join(out, 'server.log'), 'w');
  server = spawn(PY, SERVER, {cwd: ROOT, stdio: ['ignore', logFile, logFile]});
  for (let i = 0; i < 240; i++) {
    if (server.exitCode != null) throw new Error(`server exited (${server.exitCode})`);
    try { const r = await fetch(base + '/api/status'); if (r.ok) return r.json(); } catch { /* not yet */ }
    await sleep(500);
  }
  throw new Error('server did not start');
}
async function stopServer() {
  if (!server || server.exitCode != null) return;
  const done = new Promise(r => server.once('exit', r));
  if (process.platform === 'win32') spawn('taskkill', ['/PID', String(server.pid), '/T', '/F'], {stdio: 'ignore'}); else server.kill();
  await done;
}
const get = async p => (await fetch(base + '/api/' + p, {cache: 'no-store'})).json();
const post = async (p, body) => { const r = await fetch(base + '/api/' + p, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)}); return {status: r.status, body: await r.json().catch(() => null)}; };
const calls = async () => (await get('status')).provider.calls;

(async () => {
  try { await fetch(base + '/api/status'); throw new Error(`port ${PORT} is already in use; stop that server first`); }
  catch (e) { if (e.message.includes('already in use')) throw e; }
  fs.mkdirSync(out, {recursive: true});
  const st0 = await startServer();
  assert.equal(st0.provider.provider, 'claude-cli'); assert.equal(st0.provider.max_calls, null); assert.equal(st0.provider.call_timeout_s, null);
  const users = (await get('users')).map(u => u.user_id);
  const [UA, UB, UC, UD, UE, ULONG] = users.slice(40, 46);
  for (const u of [UA, UB, UC, UD, UE, ULONG]) await post('reset', {user_id: u, memory: true});
  const browser = await chromium.launch({channel: 'chrome', headless: true});
  const ctx = await browser.newContext();
  let longJob = null, longStart = 0;
  try {
    // ---------------------------------------------------------------- controlled long job (runs while the rest goes on)
    if (LONG) {
      const route = (await get('status')).provider.route;
      const r = await post('propose', {user_id: ULONG, request: `[[fake-delay:${LONG}]] more Pets`, route, background: true});
      assert.equal(r.status, 202, JSON.stringify(r.body)); longJob = r.body.job; longStart = Date.now();
      console.log(`long job ${longJob.job_id} started for user ${ULONG}: first call takes ${LONG} s`);
    }
    const page = await ctx.newPage(); page.setDefaultTimeout(60000);
    const toUser = async u => { await page.locator('label.user select').selectOption(String(u)); await page.getByRole('heading', {name: /^(Your feed|Feed after Apply \(preview\))$/}).first().waitFor(); };
    const box = () => page.getByRole('textbox', {name: 'Your request'});
    const progress = () => page.getByRole('status', {name: 'Request progress'});
    const draftHeading = () => page.getByRole('heading', {name: 'Feed after Apply (preview)', exact: true});
    const ranked = async u => (await get(`state?user_id=${u}`)).feed.ranked_ids.slice(0, 10).join(',');
    await page.goto(base);

    // ---------------------------------------------------------------- 1. progress, elapsed time, call count, Cancel
    await toUser(UA);
    const feedA = await ranked(UA), c1 = await calls();
    await box().fill('[[fake-delay:12]] more Pets');
    await page.getByRole('button', {name: 'Draft from text', exact: true}).click();
    await progress().waitFor();
    await sleep(3000);
    const pText = await progress().innerText();
    row('Progress panel', `user ${UA}, known feed`, 'phase, elapsed time and call count shown while running',
      pText.replace(/\s+/g, ' ').slice(0, 140), /Reading your request/.test(pText) && /\d+ s/.test(pText) && /model calls: 0 finished, 1 running/.test(pText));
    await page.getByRole('button', {name: 'Cancel request', exact: true}).click();
    await page.getByRole('status').filter({hasText: 'Cancelled'}).first().waitFor();
    const cancelNote = await page.locator('.notice').innerText();
    const sA = await get(`state?user_id=${UA}`), term = await get('terminal');
    row('Cancel request', 'a 12 s call running', 'notice says nothing changed; feed, draft unchanged; tmux window closed (the controlled long call, if running, is the only window left)',
      `${cancelNote.slice(0, 90)} | running windows ${term.running_drafts}`,
      /Nothing was changed/.test(cancelNote) && (await ranked(UA)) === feedA && !sA.latest_draft && term.running_drafts === (longJob ? 1 : 0) && !sA.language_running);
    row('Request text kept after Cancel', 'cancelled request', 'the typed request stays for a retry', await box().inputValue(), (await box().inputValue()).includes('more Pets'));

    // ---------------------------------------------------------------- 2. reload mid-run resumes the same job, no resend
    const c2 = await calls();
    await box().fill('[[fake-delay:10]] more Pets');
    await page.getByRole('button', {name: 'Draft from text', exact: true}).click();
    await progress().waitFor();
    const jobBefore = (await get(`state?user_id=${UA}`)).job.job_id;
    await sleep(2000);
    await page.reload();
    await progress().waitFor();
    const jobAfter = (await get(`state?user_id=${UA}`)).job.job_id;
    await draftHeading().waitFor({timeout: 120000});
    const c2b = await calls();
    row('Reload while running', 'a 10 s request running', 'the page follows the same job and shows its draft; no second request',
      `job ${jobBefore} -> ${jobAfter}; model calls this request ${c2b - c2}`, jobBefore === jobAfter && c2b - c2 === 2);
    await page.getByRole('button', {name: 'Discard', exact: true}).click(); await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor();

    // ---------------------------------------------------------------- 3. duplicate submit
    const c3 = await calls();
    await box().fill('[[fake-delay:4]] more Pets');
    await box().press('Control+Enter'); await box().press('Control+Enter');
    await page.getByRole('button', {name: 'Draft from text', exact: true}).click({force: true, timeout: 2000}).catch(() => {});
    const dup = await post('propose', {user_id: UA, request: 'more Pets', background: true, route: (await get('status')).provider.route});
    await draftHeading().waitFor({timeout: 120000});
    row('Duplicate submit', 'Ctrl+Enter twice, a click on the disabled button, a second API post',
      'one request runs; the second post is refused (409)', `second post ${dup.status}; model calls ${(await calls()) - c3}`, dup.status === 409 && (await calls()) - c3 === 2);
    await page.getByRole('button', {name: 'Discard', exact: true}).click(); await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor();

    // ---------------------------------------------------------------- 4. switch to Results mid-run
    await box().fill('[[fake-delay:8]] more Pets');
    await page.getByRole('button', {name: 'Draft from text', exact: true}).click();
    await progress().waitFor();
    await page.getByRole('tab', {name: 'Results'}).click();
    await page.getByRole('heading', {name: "This user's feed"}).waitFor();
    const progressOnResults = await progress().isVisible();
    await page.getByRole('tab', {name: 'Feed'}).click();
    await draftHeading().waitFor({timeout: 120000});
    row('Switch views mid-run', 'request running, Results opened, then Feed', 'progress stays visible on Results; the draft arrives on Feed',
      `progress on Results: ${progressOnResults}`, progressOnResults);
    await page.getByRole('button', {name: 'Discard', exact: true}).click(); await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor();

    // ---------------------------------------------------------------- 5. lost connection
    const c5 = await calls();
    await box().fill('[[fake-delay:14]] more Pets');
    await page.getByRole('button', {name: 'Draft from text', exact: true}).click();
    await progress().waitFor();
    await ctx.setOffline(true);
    await page.getByText('Lost contact with the app server', {exact: false}).waitFor({timeout: 30000});
    await sleep(3000);
    await ctx.setOffline(false);
    await draftHeading().waitFor({timeout: 180000});
    row('Lost connection', 'browser offline for a few seconds mid-run', 'banner names it; the job finishes once back; nothing re-sent',
      `model calls ${(await calls()) - c5}`, (await calls()) - c5 === 2);
    await page.getByRole('button', {name: 'Discard', exact: true}).click(); await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor();

    // ---------------------------------------------------------------- 6. an old reply never overwrites newer state
    await box().fill('[[fake-delay:25]] more Pets');
    await page.getByRole('button', {name: 'Draft from text', exact: true}).click();
    await progress().waitFor();
    // another tab (here its API calls) applies a manual change while the request runs
    const top = (await get(`state?user_id=${UA}`)).feed.ranked_ids[0];
    const md = await post('draft', {user_id: UA, changes: [{op: 'hide', target: {kind: 'item', value: top}}]});
    const ap = await post('apply', {user_id: UA, draft_id: md.body.draft_id, draft_rev: md.body.rev});
    const stillRunning = (await get(`state?user_id=${UA}`)).language_running;
    const other = await ctx.newPage(); await other.goto(base); await other.close();
    await draftHeading().waitFor({timeout: 120000});
    const staleAlert = await page.getByText('The feed changed after this draft was made', {exact: false}).isVisible();
    const applyDisabled = await page.getByRole('button', {name: 'Apply', exact: true}).isDisabled();
    const applied = await get(`state?user_id=${UA}`);
    row('Old reply vs newer state', 'request running; another tab applies "hide the top item"', 'the reply arrives stale; Apply is blocked until Recompute; the hide stays applied',
      `stale shown ${staleAlert}, Apply disabled ${applyDisabled}, applied changes ${applied.changes.length}`, ap.status === 200 && stillRunning && staleAlert && applyDisabled && applied.changes.length === 1);
    await page.getByRole('button', {name: 'Recompute on the current feed'}).click();
    await page.getByText('The feed changed after this draft was made', {exact: false}).waitFor({state: 'detached'});
    await page.waitForFunction(() => [...document.querySelectorAll('button')].some(b => b.textContent.trim() === 'Apply' && !b.disabled));
    row('Recompute a stale draft', 'stale draft', 'Recompute makes it applicable on the current feed', 'Apply enabled', !(await page.getByRole('button', {name: 'Apply', exact: true}).isDisabled()));
    await page.getByRole('button', {name: 'Discard', exact: true}).click(); await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor();

    // ---------------------------------------------------------------- 7. failed process and context limit
    await toUser(UB);
    const feedB = await ranked(UB);
    await box().fill('[[fake-crash]] more Pets');
    await page.getByRole('button', {name: 'Draft from text', exact: true}).click();
    await page.getByRole('alert').filter({hasText: 'exit 139'}).first().waitFor({timeout: 120000});
    row('Failed CLI process', `user ${UB}`, 'the error names the failed process; nothing changed', (await page.getByRole('alert').filter({hasText: 'exit 139'}).first().innerText()).slice(0, 120),
      (await ranked(UB)) === feedB && !(await get(`state?user_id=${UB}`)).latest_draft);
    await box().fill('[[fake-context]] more Pets');
    await page.getByRole('button', {name: 'Draft from text', exact: true}).click();
    await page.getByRole('alert').filter({hasText: 'context window'}).first().waitFor({timeout: 120000});
    row('Model context limit', `user ${UB}`, 'the error says the request does not fit the context window; nothing changed',
      (await page.getByRole('alert').filter({hasText: 'context window'}).first().innerText()).slice(0, 140), (await ranked(UB)) === feedB);

    // ---------------------------------------------------------------- 7b. a question with option buttons
    await box().fill('[[fake-options]] something');
    await page.getByRole('button', {name: 'Draft from text', exact: true}).click();
    await page.getByText('The model asks:').waitFor({timeout: 120000});
    await page.locator('.assumption .buttons button', {hasText: 'More Pets'}).click();
    await draftHeading().waitFor({timeout: 120000});
    const optDraft = await get(`draft?user_id=${UB}&draft_id=${(await get(`state?user_id=${UB}`)).latest_draft}`);
    row('Question option button', `user ${UB}`, 'clicking an offered option makes its draft; the question closes',
      optDraft.changes.map(c => c.text).join(' ; '), /Pets/.test(optDraft.changes[0]?.text || '') && !(await get(`state?user_id=${UB}`)).pending_question);
    await page.getByRole('button', {name: 'Discard', exact: true}).click(); await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor();
    // ---------------------------------------------------------------- 8. long requests
    const words = Array.from({length: 10000}, (_, i) => ['please', 'consider', 'my', 'feed', 'and', 'the', 'videos', 'I', 'enjoy', 'watching'][i % 10]).join(' ');
    const longText = `more Pets ${words}`.slice(0, 399000);
    await box().fill(`more Pets`);
    await page.evaluate(t => { const el = document.querySelector('textarea[aria-label="Your request"]'); const set = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set; set.call(el, t); el.dispatchEvent(new Event('input', {bubbles: true})); }, longText);
    const typed = (await box().inputValue()).length;
    await page.getByRole('button', {name: 'Draft from text', exact: true}).click();
    await page.waitForFunction(() => !document.querySelector('[aria-label="Request progress"]'), null, {timeout: 300000});
    const longOut = await get(`state?user_id=${UB}`);
    row('~10,000-word request', `user ${UB}, ${typed.toLocaleString()} characters`, 'accepted whole and answered (no length refusal, nothing cut)',
      longOut.last_language_error ? `error: ${longOut.last_language_error.slice(0, 100)}` : `reply received (${longOut.latest_draft ? 'draft' : 'no draft'})`,
      typed === longText.length && !longOut.last_language_error);
    const tooLong = await post('propose', {user_id: UB, request: 'x'.repeat(400001), background: true, route: (await get('status')).provider.route});
    row('Over-long request', '400,001 characters by API', 'refused before any model call, with words', `${tooLong.status}: ${tooLong.body?.detail?.slice(0, 80)}`, tooLong.status === 400);
    if (await draftHeading().isVisible().catch(() => false)) { await page.getByRole('button', {name: 'Discard', exact: true}).click(); await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor(); }

    // ---------------------------------------------------------------- 9. main workflow by keyboard
    await toUser(UC);
    const feedC = await ranked(UC);
    await box().focus();
    await page.keyboard.type('more Pets');
    await page.keyboard.press('Control+Enter');
    await draftHeading().waitFor({timeout: 120000});
    const focused = await page.evaluate(() => document.activeElement?.textContent || '');
    let reached = false;
    for (let i = 0; i < 200 && !reached; i++) { await page.keyboard.press('Tab'); reached = await page.evaluate(() => document.activeElement?.tagName === 'BUTTON' && document.activeElement.textContent.trim() === 'Apply'); }
    await page.keyboard.press('Enter');
    await page.getByRole('heading', {name: 'Your feed', exact: true}).waitFor();
    const appliedC = (await get(`state?user_id=${UC}`)).changes.length;
    let toUndo = false;
    for (let i = 0; i < 200 && !toUndo; i++) { await page.keyboard.press('Tab'); toUndo = await page.evaluate(() => document.activeElement?.textContent?.trim() === 'Undo the last change'); }
    await page.keyboard.press('Enter');
    await page.waitForFunction(async u => (await (await fetch('/api/state?user_id=' + u)).json()).changes.length === 0, UC);
    row('Keyboard workflow', `user ${UC}`, 'type, Ctrl+Enter drafts, focus moves to the draft, Tab to Apply + Enter applies, Tab to Undo + Enter restores',
      `focus after draft: "${focused.slice(0, 40)}", Apply reached ${reached}, applied ${appliedC}, Undo reached ${toUndo}`,
      reached && appliedC === 1 && toUndo && (await ranked(UC)) === feedC);

    // ---------------------------------------------------------------- 10. the controlled long job
    if (longJob) {
      const p2 = await ctx.newPage(); p2.setDefaultTimeout(60000); await p2.goto(base);
      await p2.locator('label.user select').selectOption(String(ULONG));
      await p2.getByRole('status', {name: 'Request progress'}).waitFor();
      let last = '';
      for (;;) {
        const v = await get(`job?user_id=${ULONG}&job_id=${longJob.job_id}`);
        if (v.status !== 'running') { last = v.status; break; }
        await sleep(15000);
      }
      const secs = Math.round((Date.now() - longStart) / 1000);
      await p2.getByRole('heading', {name: 'Feed after Apply (preview)', exact: true}).waitFor({timeout: 120000});
      row(`Controlled ${LONG} s job`, `user ${ULONG}, first call sleeps ${LONG} s in the tmux window`, 'not cut off by the app; the draft arrives and the page shows it',
        `status ${last} after ${secs} s`, last === 'done' && secs >= LONG);
      await p2.close();
    }
  } finally {
    fs.writeFileSync(path.join(out, 'stress-jobs.json'), JSON.stringify(rows, null, 1));
    await browser.close();
    await stopServer();
  }
})().catch(async e => { console.error(e); process.exitCode = 1; try { fs.writeFileSync(path.join(out, 'stress-jobs.json'), JSON.stringify(rows, null, 1)); } catch {} await stopServer(); });
