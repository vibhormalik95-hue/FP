import React, { useEffect, useRef, useState } from 'react';
import { MIN, MAX, OPS, KIND_WORDS, SOURCE_WORDS, blankChange, editableFields, editedFields, editValues, fieldValue, exactValue, fmtPct, fmtScore, formToChanges, moveWords, reapply, scoreLine, targetText } from './model.js';

async function api(path, body, {form} = {}) {
  let res;
  try {
    res = await fetch('/api/' + path, body === undefined ? {cache: 'no-store'} : form ? {method: 'POST', body} :
      {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  } catch (e) {
    throw new Error('The page cannot reach the server. Check that it is running, then press Retry.');
  }
  let data = null;
  try { data = await res.json(); } catch (e) { /* not JSON */ }
  if (!res.ok) throw Object.assign(new Error(data?.detail || `The server answered ${res.status}.`), {status: res.status});
  return data;
}

// ---------------------------------------------------------------- label and item search (every source together)
function Search({user, onPick, kinds, placeholder, items = true, draftId}) {
  const [q, setQ] = useState(''), [res, setRes] = useState(null);
  useEffect(() => {
    let live = true;
    const t = setTimeout(() => api(`search?user_id=${user}&q=${encodeURIComponent(q)}&limit=25${kinds ? `&kinds=${kinds}` : ''}${draftId ? `&draft_id=${encodeURIComponent(draftId)}` : ''}`).then(r => live && setRes({...r, q})).catch(() => {}), 200);
    return () => { live = false; clearTimeout(t); };
  }, [q, user, kinds, draftId]);
  const current = res && res.q === q;      // results of an earlier query are never shown or picked (review R16)
  // A source badge is shown only when two sources share the same name (it then changes which items match).
  const names = {};
  (res?.labels || []).forEach(l => { names[l.value.toLowerCase()] = (names[l.value.toLowerCase()] || 0) + 1; });
  return <div className="search">
    <input value={q} onChange={e => setQ(e.target.value)} placeholder={placeholder || 'Search labels and items'} aria-label={placeholder || 'Search labels and items'}
      onKeyDown={e => { const first = current ? e.currentTarget.parentElement.querySelector('.search-list button') : null; if (e.key === 'Enter') e.preventDefault(); if (!first) return;
        if (e.key === 'ArrowDown') { e.preventDefault(); first.focus(); } else if (e.key === 'Enter') { e.preventDefault(); first.click(); } }}/>
    {q && <ul className="search-list" onKeyDown={e => { if (!['ArrowDown', 'ArrowUp'].includes(e.key)) return; e.preventDefault();
      const bs = [...e.currentTarget.querySelectorAll('button')], i = bs.indexOf(document.activeElement);
      const n = e.key === 'ArrowDown' ? Math.min(i + 1, bs.length - 1) : i - 1;
      if (n < 0) e.currentTarget.parentElement.querySelector('input')?.focus(); else bs[n]?.focus(); }}>
      {(current ? res.labels : []).map(l => <li key={l.kind + l.value}><button type="button" onClick={e => { const box = e.currentTarget.closest('.search')?.querySelector('input'); onPick({kind: l.kind, value: l.value}); setQ(''); setTimeout(() => box?.focus(), 0); }}>
        {l.value}{(names[l.value.toLowerCase()] > 1 || l.kind === 'custom' || l.kind === 'feature') && <small className="src"> {KIND_WORDS[l.kind]}{l.in_draft ? ' (in this draft)' : ''}</small>}<small> · {l.items} items</small></button></li>)}
      {items && current && res.items.map(i => <li key={'i' + i.item_id}><button type="button" onClick={() => { onPick({kind: 'item', value: i.item_id}); setQ(''); }}>
        Item {i.item_id}: {i.title || '(no text)'}<small> · {i.in_draft ? 'new, in this draft' : i.origin === 'kuairec' ? i.categories.slice(0, 2).join(', ') : i.origin}</small></button></li>)}
      {!current && <li className="help" role="status">Searching…</li>}{current && !res.labels.length && !(items && res.items.length) && <li className="help">Nothing matches “{q}”.</li>}
    </ul>}
  </div>;
}

function Chip({t, onRemove}) {
  return <span className="chip">{targetText(t)}{onRemove && <button type="button" aria-label={`Remove ${targetText(t)}`} onClick={onRemove}>×</button>}</span>;
}

function ValueInput({value, onChange, signed = false, label}) {
  const v = exactValue(value, {signed});
  const n = v.ok ? Math.abs(Number(v.text)) : 0;
  return <div className="value-input">
    <label>{label}<input inputMode="decimal" value={value} onChange={e => onChange(e.target.value)} aria-invalid={!v.ok} /></label>
    <input type="range" min={MIN} max={MAX} step={MIN} value={n} aria-label={`${label} slider`} onChange={e => onChange((signed && String(value).startsWith('-') ? '-' : '') + Number(e.target.value).toFixed(5))}/>
    {!v.ok && <span className="field-error">{v.error}</span>}
  </div>;
}

// ---------------------------------------------------------------- manual builder: same changes as the language route
function ManualBuilder({user, dials, onAdd, busy, onEdit, draftId, modelReady}) {
  const [op, setOp] = useState('adjust'), [f, setF] = useState(blankChange('adjust', dials)), [error, setError] = useState(''), [formKey, setFormKey] = useState(0);
  const set = patch => { setF(x => ({...x, ...patch})); setError(''); onEdit?.(); };   // an edit clears old messages
  const pick = t => {
    if (['adjust', 'count', 'watch'].includes(op) && t.kind === 'item') return setError('This change takes a label. To change one item, use Thumbs or Place.');
    if (op === 'only') set({targets: f.targets.some(x => x.kind === t.kind && x.value === t.value) ? f.targets : [...f.targets, t]});
    else if (op === 'place' || op === 'item') set({item_id: t.kind === 'item' ? t.value : f.item_id});
    else if (op === 'add_item' && t.kind === 'custom') set({item: {...f.item, your_categories: [...new Set([...(f.item.your_categories || []), t.value])]}});
    else if (op === 'add_item' && t.kind !== 'category') return setError('A new item takes a KuaiRec category or one of your categories.');
    else if (op === 'add_item') set({item: {...f.item, categories: !f.item.categories.includes(t.value) ? [...f.item.categories, t.value] : f.item.categories}});
    else if (op === 'define' && t.kind === 'item') set({members: f.members.includes(t.value) ? f.members : [...f.members, t.value]});
    else set({target: t});
    setError('');
  };
  const submit = e => {
    e.preventDefault();
    const r = formToChanges(f, 'new:1');
    if (r.error) return setError(r.error);
    setError(''); onAdd(r.changes, true).then(ok => { if (ok) { setF(blankChange(op, dials)); } });
  };
  const labelOps = ['adjust', 'hide', 'only', 'count', 'watch'];
  return <form className="panel" onSubmit={submit} aria-label="Change by hand">
    <h3>By hand</h3>
    <label>Change<select value={op} onChange={e => { setOp(e.target.value); setF(blankChange(e.target.value, dials)); setError(''); }}>
      {Object.entries(OPS).map(([k, w]) => <option key={k} value={k}>{w}</option>)}</select></label>
    {labelOps.includes(op) && <>
      <Search user={user} draftId={draftId} onPick={pick} items={op === 'hide'} placeholder={op === 'hide' ? 'Search a label or an item' : 'Search a label'}/>
      {op === 'only' ? <div className="chips">{f.targets.map((t, i) => <Chip key={i} t={t} onRemove={() => set({targets: f.targets.filter((_, j) => j !== i)})}/>)}</div>
        : f.target && <div className="chips"><Chip t={f.target} onRemove={() => set({target: null})}/></div>}</>}
    {op === 'adjust' && <><label>Direction<select value={f.direction} onChange={e => set({direction: e.target.value})}><option value="more">Show more</option><option value="less">Show less</option></select></label>
      <ValueInput label="Amount (0.00001 to 1)" value={f.value} onChange={v => set({value: v})}/></>}
    {op === 'count' && <div className="row"><label>In the first<input type="number" min="1" max="100" value={f.within} onChange={e => set({within: e.target.value})}/></label>
      <label>At least<input type="number" min="0" value={f.min} onChange={e => set({min: e.target.value})}/></label>
      <label>At most<input type="number" min="0" value={f.max} onChange={e => set({max: e.target.value})}/></label></div>}
    {['adjust', 'hide', 'only', 'count'].includes(op) && <details className="except"><summary>Exceptions ({f.except.length})</summary>
      <Search user={user} draftId={draftId} onPick={t => set({except: [...f.except, t]})} placeholder="Search a label or an item to exempt"/>
      <div className="chips">{f.except.map((t, i) => <Chip key={i} t={t} onRemove={() => set({except: f.except.filter((_, j) => j !== i)})}/>)}</div></details>}
    {(op === 'place' || op === 'item') && <>
      <Search user={user} draftId={draftId} onPick={pick} placeholder="Search an item by id or text" />
      <label>Item id<input inputMode="numeric" value={f.item_id} onChange={e => set({item_id: e.target.value})}/></label>
      {op === 'place' ? <label>Rank<input type="number" min="1" max="100" value={f.position} onChange={e => set({position: e.target.value})}/></label>
        : <><label>Thumbs<select value={f.direction} onChange={e => set({direction: e.target.value, weight: e.target.value === 'up' ? dials.like_weight : dials.dislike_weight})}><option value="up">Up</option><option value="down">Down</option></select></label>
          <ValueInput label="Weight" value={f.weight} onChange={v => set({weight: v})}/></>}</>}
    {op === 'sort' && <label>Order<select value={f.by} onChange={e => set({by: e.target.value})}><option value="score">Score (ranker plus changes)</option><option value="ranker">Ranker score only</option><option value="newest">Added demo items first (KuaiRec items have no date)</option></select></label>}
    {op === 'define' && <><label>Label<input value={f.label} onChange={e => set({label: e.target.value})} maxLength={80}/></label>
      <label>Definition<textarea rows={3} value={f.definition} onChange={e => set({definition: e.target.value})}/></label>
      <p className="help">Members: add items one by one.{modelReady ? ' The language box can find members across the whole catalogue.' : ''}</p>
      <Search user={user} draftId={draftId} onPick={t => t.kind === 'item' && set({members: f.members.includes(t.value) ? f.members : [...f.members, t.value]})} placeholder="Search an item to add as a member"/>
      <div className="chips">{f.members.map(m => <Chip key={m} t={{kind: 'item', value: m}} onRemove={() => set({members: f.members.filter(x => x !== m)})}/>)}</div></>}
    {op === 'add_item' && <><p className="help">A new item in the demo catalogue: a title and a description only. No video is made or attached, and KuaiRec data is not changed.</p><label>Title<input value={f.item.title} onChange={e => set({item: {...f.item, title: e.target.value}})} maxLength={120}/></label>
      <label>Description<textarea rows={2} value={f.item.description} onChange={e => set({item: {...f.item, description: e.target.value}})}/></label>
      <Search user={user} draftId={draftId} onPick={t => t.kind === 'custom' ? set({item: {...f.item, your_categories: [...new Set([...(f.item.your_categories || []), t.value])]}}) : pick(t)} items={false} kinds="category,custom" placeholder="Search KuaiRec categories, or a new category of this draft"/>
      <div className="chips">{f.item.categories.map(c => <Chip key={c} t={{kind: 'category', value: c}} onRemove={() => set({item: {...f.item, categories: f.item.categories.filter(x => x !== c)}})}/>)}
        {(f.item.your_categories || []).map(c => <Chip key={'y' + c} t={{kind: 'custom', value: c}} onRemove={() => set({item: {...f.item, your_categories: f.item.your_categories.filter(x => x !== c)}})}/>)}</div>
      <label>Place at rank (optional)<input type="number" min="1" max="100" value={f.position} onChange={e => set({position: e.target.value})}/></label></>}
    {op === 'watch' && <><p className="help">A rule for later arrivals. Here the arrivals come from an offline replay, not a live platform.</p>
      <label>For each arrival<select value={f.then.op} onChange={e => set({then: e.target.value === 'place' ? {op: 'place', position: 1} : e.target.value === 'adjust' ? {op: 'adjust', value: '0.25000'} : {op: 'hide'}})}><option value="place">Place it at rank</option><option value="adjust">Change its score</option><option value="hide">Hide it</option></select></label>
      {f.then.op === 'place' && <label>Rank<input type="number" min="1" max="100" value={f.then.position} onChange={e => set({then: {...f.then, position: e.target.value}})}/></label>}
      {f.then.op === 'adjust' && <ValueInput signed label="Score change (negative shows less)" value={f.then.value} onChange={v => set({then: {...f.then, value: v}})}/>}</>}
    {error && <p className="field-error" role="alert">{error}</p>}
    <button className="secondary" disabled={busy}>Add to draft</button>
  </form>;
}

// ---------------------------------------------------------------- one renderer for every change (manual or model)
const plain = t => String(t ?? '').replace(/\*\*(.+?)\*\*/g, '$1').replace(/__(.+?)__/g, '$1');

function AddMember({c, busy, onEdit, onDirty}) {
  const [id, setId] = useState('');
  useEffect(() => { onDirty?.(`${c.id}-member`, id.trim() !== ''); return () => onDirty?.(`${c.id}-member`, false); }, [id, c.id]);
  return <div className="edit-row"><label>Add an item by id<input value={id} onChange={e => setId(e.target.value)} inputMode="numeric"/></label>
    <button type="button" className="secondary" disabled={busy || !/^\d+$/.test(id.trim())} onClick={() => { onEdit(c.id, {members: [...c.members, Number(id.trim())]}); setId(''); }}>Add member</button></div>;
}

function ExceptEditor({c, busy, onEdit, titleOf, onDirty}) {
  const [id, setId] = useState('');
  useEffect(() => { onDirty?.(`${c.id}-except`, id.trim() !== ''); return () => onDirty?.(`${c.id}-except`, false); }, [id, c.id]);
  const ex = c.except || [];
  const label = t => t.kind === 'item' ? titleOf(t.value) : targetText(t);
  const send = list => onEdit(c.id, {except: list});
  return <div className="edit-row" aria-label="Exceptions">
    <span className="help">Exceptions: {ex.length ? '' : 'none'}</span>
    {ex.map((t, i) => <span key={i} className="chip">{label(t)} <button type="button" className="text-button" disabled={busy} onClick={() => send(ex.filter((_, j) => j !== i))} aria-label={`Remove exception ${label(t)}`}>×</button></span>)}
    <label>Add item id<input value={id} onChange={e => setId(e.target.value)} inputMode="numeric"/></label>
    <button type="button" className="secondary" disabled={busy || !/^\d+$/.test(id.trim())} onClick={() => { send([...ex, {kind: 'item', value: Number(id.trim())}]); setId(''); }}>Add exception</button></div>;
}

function ChangeRow({c, affected, onEdit, onRemove, busy, applied, titles, onDirty, saved}) {
  const titleOf = iid => { const t = titles?.[iid]; return t ? `${t} (item ${iid})` : `Item ${iid}`; };
  const [vals, setVals] = useState({});
  const own = JSON.stringify(editableFields(c.op).map(f => fieldValue(c, f)));
  useEffect(() => setVals({}), [own]);               // only when this change's own values change
  useEffect(() => { onDirty?.(c.id, Object.keys(vals).length > 0); }, [vals, c.id]);
  useEffect(() => () => onDirty?.(c.id, false), [c.id]);     // a removed change leaves nothing typed behind
  const fields = editableFields(c.op), edited = editedFields(c);
  const val = f => vals[f] ?? fieldValue(c, f) ?? '';
  const save = () => { const v = {...vals}; if (Object.keys(v).length) onEdit(c.id, editValues(c, v)); };
  return <li className={`change ${c.source}`}>
    <div className="change-head"><span className={`badge ${c.source}`}>{SOURCE_WORDS[c.source] || c.source}</span><b>{c.text}</b>
      {onRemove && <button type="button" className="text-button" disabled={busy} onClick={() => onRemove(c.id)} aria-label={`Remove ${c.text}`}>Remove</button>}</div>
    {c.why && <p className="help">{c.why}</p>}{c.assumption && <p className="assumption">Assumption: {c.assumption}</p>}
    {c.matches_note && <p className="help">{c.matches_note}</p>}
    {!applied && onEdit && c.op !== 'add_item' && c.op !== 'revoke' && <label className="inline"><input type="checkbox" checked={Boolean(c.remember)} disabled={busy}
      onChange={e => onEdit(c.id, {remember: e.target.checked})}/> Save as a lasting preference (otherwise this change is one-off){c.suggest_remember && !c.remember ? ' · the model suggests saving it (you said this should last); tick to save' : ''}</label>}
    {applied && saved && <p className="help">Saved as a lasting preference.</p>}
    {!applied && fields.length > 0 && <div className="edit-row">
      {fields.map(f => f === 'value' || f === 'weight'
        ? <ValueInput key={f} signed={f === 'value'} label={f === 'value' ? 'Value (+ shows more, - shows less)' : 'Weight'} value={val(f)} onChange={x => setVals(v => ({...v, [f]: x}))}/>
        : f === 'direction' ? <label key={f}>Thumbs<select value={val(f)} onChange={e => setVals(v => ({...v, [f]: e.target.value}))}><option value="up">Up</option><option value="down">Down</option></select></label>
        : f === 'by' ? <label key={f}>Order<select value={val(f)} onChange={e => setVals(v => ({...v, by: e.target.value}))}><option value="score">Score</option><option value="ranker">Ranker only</option><option value="newest">Added demo items first</option></select></label>
        : f === 'definition' || f === 'description' ? <label key={f}>{f === 'definition' ? 'Definition' : 'Description'}<textarea rows={2} value={val(f)} onChange={e => setVals(v => ({...v, [f]: e.target.value}))}/></label>
        : <label key={f}>{{position: 'Rank', within: 'In the first', min: 'At least', max: 'At most', label: 'Label', title: 'Title'}[f]}<input value={val(f) ?? ''} onChange={e => setVals(v => ({...v, [f]: e.target.value}))}/></label>)}
      <button type="button" className="secondary" disabled={busy || !Object.keys(vals).length} onClick={save}>Update</button></div>}
    {c.source === 'model' && edited.length > 0 && <p className="help">Edited by you: {edited.map(f => `${f} ${JSON.stringify(fieldValue(c, f, true))} → ${JSON.stringify(fieldValue(c, f))}`).join('; ')}.
      {!applied && onEdit && c.correctable?.length > 0 && <label className="inline"><input type="checkbox" checked={c.keep_correction === true} disabled={busy} onChange={e => onEdit(c.id, {keep_correction: e.target.checked})}/> Save this correction ({c.correctable.join(', ')}) to memory (off unless you tick it)</label>}</p>}
    {!applied && onEdit && c.op === 'define' && c.members?.length > 0 && <details className="affected"><summary>Members ({c.members.length}): remove any that do not belong</summary>
      <ul>{c.members.map(m => <li key={m.item_id}>{titleOf(m.item_id)}{m.quote ? ` · “${m.quote.slice(0, 80)}”` : ''} <button type="button" className="text-button" disabled={busy}
        onClick={() => onEdit(c.id, {members: c.members.filter(x => x.item_id !== m.item_id)})} aria-label={`Remove member ${m.item_id}`}>Remove</button></li>)}</ul>
      <AddMember c={c} busy={busy} onEdit={onEdit} onDirty={onDirty}/></details>}
    {!applied && onEdit && ['adjust', 'hide', 'only', 'count'].includes(c.op) && <ExceptEditor c={c} busy={busy} onEdit={onEdit} titleOf={titleOf} onDirty={onDirty}/>}
    {affected && <details className="affected"><summary>{affected.count} item{affected.count === 1 ? '' : 's'} match this change · {affected.count - (affected.unmoved || 0)} change rank</summary>
      <ul>{affected.moves.map(m => <li key={m.item_id}>{titleOf(m.item_id)}: {moveWords(m)}</li>)}</ul>{affected.count > affected.moves.length && <p className="help">First {affected.moves.length} shown.</p>}</details>}
  </li>;
}

function DraftPanel({draft, busy, onEdit, onRemove, onApply, onDiscard, onRebase, onAlternative, side, setSide, onOpen}) {
  if (!draft) return null;
  const byChange = Object.fromEntries((draft.affected || []).map(a => [a.change_id, a]));
  const [dirty, setDirty] = useState({});
  const onDirty = (id, on) => setDirty(x => (x[id] === on ? x : {...x, [id]: on}));
  const unsaved = Object.values(dirty).some(Boolean);
  return <section className="panel draft" aria-label="Draft" id="draft-panel">
    <div className="draft-head"><h3>Draft · not applied</h3><a href="#feed-column" className="text-button">See the preview of the feed</a>
      <div className="seg" role="group" aria-label="Feed shown"><button className={side === 'before' ? 'on' : ''} onClick={() => setSide('before')}>Before</button><button className={side === 'after' ? 'on' : ''} onClick={() => setSide('after')}>After</button></div></div>
    {draft.request && <p className="help">Request: “{draft.request}”{draft.followups?.length ? ` · follow-ups: ${draft.followups.map(f => `“${f}”`).join(', ')}` : ''}</p>}
    {draft.facts?.length > 0 && <div className="facts" aria-label="What the preview shows"><b>What the preview shows</b> (computed by the app):<ul>{draft.facts.map((f, i) => <li key={i}>{f}</li>)}</ul></div>}
    {draft.source === 'model' && draft.notes?.length > 0 ? <details className="note"><summary>The model's explanation (where it differs from "What the preview shows", the preview is right){draft.words_rev != null && draft.rev !== draft.words_rev ? '; written before your later edits' : ''}</summary>{draft.notes.map((n, i) => <p key={i}>{plain(n)}</p>)}</details>
      : draft.notes?.map((n, i) => <p key={i} className="note">{plain(n)}</p>)}
    {draft.assumptions?.length > 0 && <div className="assumption">Assumptions{draft.words_rev != null && draft.rev !== draft.words_rev ? ' (written before your later edits)' : ''}: <ul>{draft.assumptions.map((a, i) => <li key={i}>{a}</li>)}</ul></div>}
    {draft.goal_checks?.length > 0 && <div className="goal-checks" aria-label="What the request asks for"><b>What your request asks for, checked on this preview</b> ({draft.goal_checks.filter(g => g.ok).length} of {draft.goal_checks.filter(g => !g.void).length} hold; {draft.goal_checks.filter(g => g.ok && !g.already).length} of them by this draft's changes){draft.words_rev != null && draft.rev !== draft.words_rev ? ' (the checks are in the words of your request; you edited the draft since)' : ''}:
      <ul>{draft.goal_checks.map((g, i) => <li key={i} className={g.ok ? 'met' : 'unmet'}>{g.void ? '– checks nothing' : g.ok && g.already ? '= already so before this draft (shows no change)' : g.ok ? '✓ met' : g.what === 'unsupported' ? '✗ cannot be done' : '✗ not met'}: {g.says || g.what}{' '}<span className="help">[{({count: 'how many', rank: 'rank', keep: 'kept from now', eligible: 'still in the feed', gone: g.observed && /^rank \d+/.test(g.observed) ? 'out of the first ranks' : 'gone', unsupported: 'not possible'})[g.what] || g.what}]</span> <span className="help">({g.observed})</span></li>)}</ul></div>}
    {draft.stale && <div className="alert warn" role="alert">The feed changed after this draft was made. <button className="text-button" onClick={onRebase} disabled={busy}>Recompute on the current feed</button></div>}
    <ul className="changes">{draft.changes.map(c => <ChangeRow key={c.id} c={c} affected={byChange[c.id]} onEdit={onEdit} onRemove={onRemove} busy={busy} titles={draft.titles} onDirty={onDirty}/>)}</ul>
    {!draft.changes.length && <p className="help">The draft is empty. Add a change, or discard it.</p>}
    {draft.parent && <p className="help"><button type="button" className="text-button" disabled={busy} onClick={() => onOpen(draft.parent)}>Back to the earlier reading</button> (it stays open until you apply one of them)</p>}
    {draft.alternatives?.length > 0 && <details className="alternatives" open><summary>Other readings ({draft.alternatives.length})</summary>
      {draft.alternatives.map((a, i) => <div key={i} className="alt"><p>{a.summary}</p><button className="text-button" disabled={busy} onClick={() => onAlternative(a, i)}>Use this reading instead</button></div>)}</details>}
    <p className="help">Eligible items: {draft.before.eligible} → {draft.after.eligible}. Top ten: {draft.entered.length} enter, {draft.left.length} leave.</p>
    <div className="will-save" aria-label="Saved on Apply"><b>Saved to memory on Apply:</b> {draft.will_save?.length
      ? <ul>{draft.will_save.map((m, i) => <li key={i}>{m.kind === 'preference' ? 'Lasting preference' : 'Correction'}: {m.change}{m.needs?.length ? ` (with what it needs: ${m.needs.map(n => n.op === 'define' ? `your category '${n.label}' (${n.members.length} items)` : `new item '${n.item.title}'`).join(', ')})` : ''}</li>)}</ul>
      : <span> nothing; every change here is one-off.</span>}
      {draft.will_forget?.length > 0 && <p><b>Forgotten on Apply</b> (the change it was saved with is removed): {draft.will_forget.map(m => m.change).join('; ')}</p>}</div>
    {draft.after.notes?.map((n, i) => <p key={i} className="note">{n}</p>)}
    {draft.calls?.length > 0 && <p className="help">Model: {[...new Set(draft.calls.map(c => `${c.served_by || c.model} · ${c.effort ? 'effort ' + c.effort + ' sent' : 'no effort sent'}`))].join(', ')} · {draft.calls.length} calls for this draft (all its requests), estimated cost ${draft.calls.filter(c => c.cost_known !== false).reduce((s, c) => s + (c.cost_usd || 0), 0).toFixed(2)}{draft.calls.some(c => c.cost_known === false) ? ` (plus ${draft.calls.filter(c => c.cost_known === false).length} failed call(s) of unknown cost)` : ''}{draft.elapsed_s != null ? ` · the last request took ${Math.round(draft.elapsed_s)} s` : ''}{draft.calls_this_request ? ` (${draft.calls_this_request} calls, about $${(draft.cost_usd_this_request || 0).toFixed(2)})` : ''}.{draft.calls_this_request && draft.calls.slice(-draft.calls_this_request).some(c => c.task === 'classify') ? ' A new category is checked against the whole catalogue, which takes longer.' : ''}</p>}
    {draft.empty && <p className="field-error" role="alert">This draft would leave no item in the feed, so Apply is off. Change or remove the change that filters everything out.</p>}
    <div className="buttons"><button className="primary" disabled={busy || !draft.applicable || draft.stale || unsaved} onClick={onApply}>Apply</button>
      {unsaved && <span className="help" role="status">A value you typed is not used yet: press Update on that change (or clear it) before Apply.</span>}
      <button className="secondary" disabled={busy} onClick={onDiscard}>Discard</button></div>
  </section>;
}

// ---------------------------------------------------------------- feed
function Card({item, marks, onThumb, onPlace, onHide, busy, dials}) {
  const [pos, setPos] = useState('');
  return <article className={`card ${marks || ''}`} data-item={item.item_id}>
    <div className="card-head"><b>#{item.rank}</b><span>Item {item.item_id}{item.origin !== 'kuairec' ? ` · ${item.origin}` : ''}{item.placed ? ' · placed' : ''}</span><em>{scoreLine(item)}</em></div>
    <p className="text">{(item.caption && item.title && item.caption.startsWith(item.title) ? item.caption : [item.title, item.caption].filter(Boolean).join(' · ')) || '(no text in KuaiRec)'}</p>
    <div className="pills">{item.categories.map(c => <span key={c}>{c}</span>)}{(item.your_categories || []).map(c => <span key={`y-${c}`} className="mine">your: {c}</span>)}{item.tags.slice(0, 3).map(t => <span key={t} className="tag">#{t}</span>)}</div>
    {item.changes.length > 0 && <p className="ctl">{item.changes.join(' · ')}</p>}
    <div className="card-tools">
      <button type="button" disabled={busy} onClick={() => onThumb(item, 'up')} title={`Thumbs up +${dials.like_weight}`} aria-label={`Thumbs up item ${item.item_id}`}>👍</button>
      <button type="button" disabled={busy} onClick={() => onThumb(item, 'down')} title={`Thumbs down -${dials.dislike_weight}`} aria-label={`Thumbs down item ${item.item_id}`}>👎</button>
      <button type="button" disabled={busy} onClick={() => onHide(item)} aria-label={`Hide item ${item.item_id}`}>Hide</button>
      <form onSubmit={e => { e.preventDefault(); if (pos) onPlace(item, pos); setPos(''); }}><input inputMode="numeric" value={pos} onChange={e => setPos(e.target.value.replace(/\D/g, ''))} placeholder="#" aria-label={`Rank for item ${item.item_id}`}/><button disabled={busy || !pos}>Place</button></form>
    </div>
  </article>;
}

const PAGE = 50;

// Full Feed: every eligible item, a page at a time, from the same ranking as the top ten (rank n is rank n in both).
function FullFeed({user, state, draft, side, marks, ...rest}) {
  const [offset, setOffset] = useState(0), [page, setPage] = useState(null), [error, setError] = useState(''), [go, setGo] = useState(''), [find, setFind] = useState('');
  const which = draft ? side : 'applied';
  const key = `${user}|${draft?.draft_id || ''}|${draft?.rev ?? ''}|${which}|${state?.version}|${draft?.changes?.length || 0}|${JSON.stringify(draft?.changes?.map(c => c.text) || [])}`;
  const load = (o, f) => api(`ranking?user_id=${user}&side=${which}&offset=${o}&limit=${PAGE}${draft ? `&draft_id=${encodeURIComponent(draft.draft_id)}` : ''}${f ? `&find=${encodeURIComponent(f)}` : ''}`)
    .then(r => { setPage(r); setOffset(r.offset); setError(''); }).catch(e => setError(e.message));
  useEffect(() => { load(offset); }, [key]);
  useEffect(() => { setOffset(0); setPage(null); load(0); }, [user]);
  if (error) return <div className="alert" role="alert">{error}</div>;
  if (!page) return <p className="empty" role="status">Loading the full ranking…</p>;
  const last = Math.max(0, Math.floor((page.eligible - 1) / PAGE) * PAGE);
  const nav = <div className="pager" role="group" aria-label="Full feed pages">
    <button type="button" className="secondary" disabled={offset === 0} onClick={() => load(0)}>First</button>
    <button type="button" className="secondary" disabled={offset === 0} onClick={() => load(Math.max(0, offset - PAGE))}>Previous</button>
    <span>Ranks {page.eligible ? offset + 1 : 0}–{Math.min(offset + PAGE, page.eligible)} of {page.eligible}</span>
    <button type="button" className="secondary" disabled={offset >= last} onClick={() => load(offset + PAGE)}>Next</button>
    <button type="button" className="secondary" disabled={offset >= last} onClick={() => load(last)}>Last</button>
  </div>;
  return <>
    <div className="pager-tools">
      <form onSubmit={e => { e.preventDefault(); const n = Number(go); if (n >= 1) load(Math.floor((n - 1) / PAGE) * PAGE); }}><input inputMode="numeric" value={go} onChange={e => setGo(e.target.value.replace(/\D/g, ''))} placeholder="Rank" aria-label="Go to rank"/><button className="secondary" disabled={!go}>Go to rank</button></form>
      <form onSubmit={e => { e.preventDefault(); if (find) load(offset, find); }}><input inputMode="numeric" value={find} onChange={e => setFind(e.target.value.replace(/\D/g, ''))} placeholder="Item id" aria-label="Find item by id"/><button className="secondary" disabled={!find}>Find item</button></form>
    </div>
    {page.find_note && <p className="note" role="status">{page.find_note}</p>}
    {nav}
    <div className="cards">{page.items.map(i => <Card key={i.item_id} item={i} marks={marks(i.item_id)} dials={state?.dials} {...rest}/>)}</div>
    {page.items.length > 12 && nav}
  </>;
}

function FeedColumn({user, state, draft, side, view, setView, ...rest}) {
  const showing = draft ? draft[side] : state?.feed;
  const marks = id => draft && side === 'after' ? (draft.entered.includes(id) ? 'entered' : '') : draft && side === 'before' && draft.left.includes(id) ? 'left' : '';
  return <section className="feed" aria-label="Feed" id="feed-column">
    <div className="feed-head"><h2>{draft ? (side === 'after' ? 'Feed after Apply (preview)' : 'Feed now (before the draft)') : 'Your feed'}</h2>{draft && <a href="#draft-panel" className="text-button">Back to the draft</a>}
      <div className="tabs small" role="tablist" aria-label="Feed view">{[['top', 'Top 10'], ['full', 'Full feed']].map(([k, w]) => <button key={k} type="button" role="tab" aria-selected={view === k} className={view === k ? 'on' : ''} onClick={() => setView(k)}>{w}</button>)}</div>
      {showing && <p className="help">{showing.eligible} of {showing.catalogue} items eligible</p>}</div>
    {showing?.notes?.map((n, i) => <p key={i} className="note">{n}</p>)}
    {!showing && <p className="empty" role="status">Loading the feed…</p>}
    {showing && !showing.items.length && <div className="empty"><b>No eligible items.</b> The changes hide every item. Undo, remove a change, or reset.</div>}
    {view === 'full' && showing?.items.length > 0 ? <FullFeed user={user} state={state} draft={draft} side={side} marks={marks} {...rest}/>
      : <div className="cards">{showing?.items.map(i => <Card key={i.item_id} item={i} marks={marks(i.item_id)} dials={state?.dials} {...rest}/>)}</div>}
  </section>;
}

// ---------------------------------------------------------------- side panels
function Applied({state, busy, onUndo, onReset, onRemove}) {
  const [confirm, setConfirm] = useState(false);
  if (!state) return null;
  return <section className="panel" aria-label="Applied changes"><h3>Applied now</h3>
    {state.changes.length ? <ul className="changes">{state.changes.map(c => <ChangeRow key={c.id} c={c} applied busy={busy} onRemove={onRemove} saved={(state.memory || []).some(m => m.kind === 'preference' && m.change_id === c.id)}/>)}</ul>
      : <p className="help">Nothing applied. The feed is the trained recommender's ranking.</p>}
    {Object.values(state.custom).map(c => <p key={c.label} className="help"><b>{c.label}</b>: {c.members.length} members. {c.definition}</p>)}
    {state.added.length > 0 && <p className="help">Demo catalogue: {state.added.map(a => `${a.item_id} ${a.title} (${a.origin})`).join(' · ')}</p>}
    <div className="buttons"><button className="secondary" disabled={busy || !state.can_undo} onClick={onUndo}>Undo the last change</button>
      {confirm ? <span role="group" aria-label="Confirm reset">Remove every change, category, added item and the dials?{(() => { const n = state.memory.filter(m => m.kind === 'preference' && state.changes.some(c => c.id === m.change_id)).length; return n ? ` ${n} lasting preference${n === 1 ? '' : 's'} will stop acting (memory keeps ${n === 1 ? 'it' : 'them'}; "Draft it again" brings ${n === 1 ? 'it' : 'them'} back).` : ''; })()} Saved memory is kept. Undo can bring everything back. <button className="text-button" onClick={() => { setConfirm(false); onReset(); }}>Yes, reset</button> <button className="text-button" onClick={() => setConfirm(false)}>Cancel</button></span>
        : <button className="text-button" disabled={busy} onClick={() => setConfirm(true)}>Reset this user</button>}</div>
  </section>;
}

function Dials({state, busy, onSave}) {
  const [d, setD] = useState(state?.dials);
  useEffect(() => setD(state?.dials), [state?.dials]);
  if (!d || !state) return null;             // between users the old dials are not shown against the new user
  const ok = exactValue(d.like_weight).ok && exactValue(d.dislike_weight).ok;
  return <form className="panel" onSubmit={e => { e.preventDefault(); onSave(d); }} aria-label="Thumbs dials"><h3>Thumbs dials</h3>
    <p className="help">The score change of one thumbs up or down. Exact to 0.00001; at most 1.</p>
    <ValueInput label="Thumbs up adds" value={d.like_weight} onChange={v => setD({...d, like_weight: v})}/>
    <ValueInput label="Thumbs down subtracts" value={d.dislike_weight} onChange={v => setD({...d, dislike_weight: v})}/>
    <button className="secondary" disabled={busy || !ok || (d.like_weight === state.dials.like_weight && d.dislike_weight === state.dials.dislike_weight)}>Save dials</button></form>;
}

function Memory({state, busy, onEdit, onReapply, draft}) {
  const [confirm, setConfirm] = useState(false);
  if (!state) return null;
  return <section className="panel" aria-label="Memory"><h3>Memory</h3>
    {state.memory.length ? <ul className="memory">{state.memory.map(m => <li key={m.id}><span className="badge">{m.kind === 'preference' ? 'Lasting preference' : 'Correction'}</span> <b>{m.change}</b>{m.request && <> · from “{m.request}”</>}
      {m.corrected && <p className="help">{Object.entries(m.corrected).map(([k, v]) => k === 'item' ? 'title or description edited' : `${k}: model ${JSON.stringify(v.proposed)} → you ${JSON.stringify(v.accepted)}`).join('; ')}</p>}
      {m.kind === 'preference' && !state.changes.some(c => c.id === m.change_id) && <p className="help"><b>Not in force:</b> its change is no longer applied (removed, or Reset). {m.spec && !(draft?.changes || []).some(c => c.replaces_memory === m.id) && <button type="button" className="text-button" disabled={busy} onClick={() => onReapply(m)}>Draft it again</button>}
        {(draft?.changes || []).some(c => c.replaces_memory === m.id) && <span> It is in the open draft.</span>}</p>}
      <MemoryNote m={m} busy={busy} onSave={note => onEdit({memory_id: m.id, note})}/>
      <button className="text-button" disabled={busy} onClick={() => onEdit({memory_id: m.id, delete: true})}>Forget</button></li>)}</ul>
      : <p className="help">Nothing saved. Lasting preferences you keep in a draft and corrections you make to model values are saved here on Apply and used for related requests only. One-off changes and rejected drafts are never saved.</p>}
    {state.memory.length > 0 && (confirm ? <span role="group" aria-label="Confirm forgetting">{`Forget all ${state.memory.length} saved ${state.memory.length === 1 ? 'entry' : 'entries'} (${state.memory.filter(m => m.kind === 'preference').length} lasting preferences, ${state.memory.filter(m => m.kind !== 'preference').length} corrections)? Undo can bring them back.`} <button className="text-button" onClick={() => { setConfirm(false); onEdit({reset: true}); }}>Yes, forget</button> <button className="text-button" onClick={() => setConfirm(false)}>Cancel</button></span>
      : <button className="text-button" disabled={busy} onClick={() => setConfirm(true)}>Forget everything</button>)}
  </section>;
}

function MemoryNote({m, busy, onSave}) {
  const [v, setV] = useState(m.note || '');
  useEffect(() => setV(m.note || ''), [m.note]);
  return <form onSubmit={e => { e.preventDefault(); onSave(v); }} className="row"><input value={v} maxLength={300} onChange={e => setV(e.target.value)} placeholder="Note for the model (up to 300 characters)" aria-label="Memory note"/><small>{v.length}/300</small><button className="text-button" disabled={busy || v === (m.note || '')}>Save note</button></form>;
}

function Arrivals({state, busy, onReplay}) {
  if (!state) return null;
  return <section className="panel" aria-label="Later arrivals"><h3>Later arrivals (offline replay)</h3>
    <p className="help">Invented demo items arrive one at a time from a replay file, to test watch rules. This is not live platform monitoring.</p>
    <button className="secondary" disabled={busy || !state.replay_left} onClick={onReplay}>Bring in the next arrival ({state.replay_left} left)</button>
    {state.watch_log.length > 0 && <ul className="memory">{state.watch_log.slice().reverse().map(w => <li key={w.item_id}>Item {w.item_id} “{w.title}”: {w.fired.length ? w.fired.map(f => f.change).join('; ') : 'no watch rule matched'}</li>)}</ul>}
  </section>;
}

// ---------------------------------------------------------------- results
function Metric({v, pct = true}) { return <td>{v == null ? 'n/a' : pct ? fmtPct(v) : v.toFixed(5)}</td>; }

function Results({user, draft, version}) {
  const draftId = draft?.draft_id, draftRev = draft?.rev;
  const query = user == null || version == null ? null : 'results?' + new URLSearchParams(
    {user_id: user, ...(draftId ? {draft_id: draftId, draft_rev: draftRev} : {})});
  const requestKey = query == null ? null : query + '|' + version;
  const [response, setResponse] = useState(null);
  useEffect(() => {
    if (!query) return;
    let live = true;
    api(query).then(data => live && setResponse({key: requestKey, data})).catch(e => live && setResponse({key: requestKey, error: e.message}));
    return () => { live = false; };
  }, [query, requestKey]);
  if (requestKey == null || response?.key !== requestKey) return <p className="empty" role="status">Computing.</p>;
  if (response.error) return <div className="alert" role="alert">{response.error}</div>;
  const {live, comparison} = response.data;
  const cols = [['Day one', live.day_one], ['Applied', live.applied], ...(live.preview ? [['Preview (not applied)', live.preview]] : [])];
  const labels = [...new Map(cols.flatMap(([, s]) => s.labels.map(l => [l.key + '|' + l.change, l]))).values()];
  return <div className="results">
    <section className="panel" aria-label="Live feed results"><h3>This user's feed</h3>
      <p className="help">Day one is the starting feed. Applied shows the current feed. Preview shows what the open draft would change, without applying it. HR@1 and NDCG@10 are based on the {live.applied.relevance}.</p>
      {live.preview_state === 'stale' && <p className="note" role="note">This preview is no longer current. Return to Feed to review the latest draft.</p>}
      {[live.applied, live.preview].some(s => s?.touches_held_out?.length) && <p className="note" role="note">A change touches the held-out item itself ({[...new Set([live.applied, live.preview].flatMap(s => s?.touches_held_out || []))].join('; ')}). This directly affects HR@1 and NDCG@10.</p>}
      <div className="table-wrap"><table><thead><tr><th>Metric</th>{cols.map(([n]) => <th key={n}>{n}</th>)}</tr></thead><tbody>
        <tr><th>Eligible items</th>{cols.map(([n, s]) => <td key={n}>{s.eligible}</td>)}</tr>
        <tr><th>Fill rate</th>{cols.map(([n, s]) => <Metric key={n} v={s.fill_rate}/>)}</tr>
        <tr><th>HR@1</th>{cols.map(([n, s]) => <Metric key={n} v={s.hr1} pct={false}/>)}</tr>
        <tr><th>NDCG@10</th>{cols.map(([n, s]) => <Metric key={n} v={s.ndcg10} pct={false}/>)}</tr>
        <tr><th>Demo items in the top ten</th>{cols.map(([n, s]) => <td key={n}>{s.demo_items_in_top}</td>)}</tr>
        {labels.map(row => <tr key={row.key + '|' + row.change}><th>{row.metric}<small> {row.target} ({row.change})</small></th>{cols.map(([n, s]) => { const l = s.labels.find(x => x.key === row.key && x.change === row.change); return l ? <Metric key={n} v={l.value}/> : <td key={n}>-</td>; })}</tr>)}
      </tbody></table></div>
      <Movements title="Applied item movements since day one" moves={live.movements} prior="rank_day_one"/>
      {live.preview && <Movements title="Preview item movements (not applied)" moves={live.preview_movements} prior="rank_before"/>}
    </section>
    {comparison && <section className="panel" aria-label="Paper comparison"><h3>Saved study: manual vs language controls</h3>
      <p className="help">Saved results of the paper's {comparison.tasks} tasks ({comparison.runs_each.M} runs per interface: each task twice), recomputed from <code>{comparison.source}</code> when this server started. They were measured on an earlier build{comparison.measured_build ? ` (${comparison.measured_build.slice(0, 7)})` : ''}, not on this feed, and nothing you do here changes them.</p>
      <div className="table-wrap"><table><thead><tr><th>Measure (all runs)</th><th>Manual</th><th>Language</th></tr></thead>
      <tbody><tr><th>Runs that met the final feed criteria</th>{['M', 'L'].map(k => <td key={k}>{comparison.outcomes_met[k]} / {comparison.runs_each[k]}</td>)}</tr>
      <tr><th>Recorded actions, with searches</th>{['M', 'L'].map(k => <td key={k}>{comparison.actions[k].locked_substantive}</td>)}</tr>
      <tr><th>Recorded actions, without searches</th>{['M', 'L'].map(k => <td key={k}>{comparison.actions[k].excluding_searches}</td>)}</tr></tbody></table></div>
      <p className="help">Language needed fewer median actions on {comparison.lower_language_median.locked_substantive} of {comparison.tasks} tasks with searches counted and on {comparison.lower_language_median.excluding_searches} of {comparison.tasks} without them.</p>
    </section>}
  </div>;
}

function Movements({title, moves, prior}) {
  const rank = value => value == null ? 'not ranked' : '#' + value;
  return <section aria-label={title}><h4>{title}</h4>{moves.length ?
    <ul className="moves">{moves.map(m => <li key={m.item_id}>Item {m.item_id}: {rank(m[prior])} → {rank(m.rank_now)}</li>)}</ul> :
    <p className="help">No item moved in the top ten or by a direct item change.</p>}</section>;
}


// ---------------------------------------------------------------- model setup (the person's own key)
// The key is held in this component's state only while it is typed, sent once to this local server (which keeps it in
// memory for the chosen provider only), then cleared. It is never put in localStorage, the URL, Results or exports.
const PROVIDER_NAMES = {openai: 'OpenAI API', anthropic: 'Anthropic API', 'claude-cli': 'Claude CLI (subscription)'};

function routeName(p) { return p.provider === 'claude-cli' ? 'Claude CLI (subscription)' : PROVIDER_NAMES[p.provider] || p.label || p.provider; }

function effortWords(p) {
  if (p.provider === 'claude-cli') return p.effort ? `effort ${p.effort}` : 'no effort setting';
  return p.effort ? `effort ${p.effort} (sent with each request)` : 'no effort setting (this model takes none, so none is sent)';
}

function ModelSetup({status, busy, onStatus}) {
  const setup = status.model_setup || {}, p = status.provider;
  const cli = setup.server_default?.provider === 'claude-cli' ? setup.server_default : null;
  const active = p.source && !p.error ? (p.provider === 'claude-cli' ? 'claude-cli' : p.source === 'page' ? p.provider : null) : null;
  const [provider, setProvider] = useState(active || (cli ? 'claude-cli' : 'openai'));
  const [model, setModel] = useState(''), [effort, setEffort] = useState('');
  const [catalog, setCatalog] = useState([]), [cannot, setCannot] = useState({}), [usable, setUsable] = useState([]);
  const [options, setOptions] = useState(null), [optFor, setOptFor] = useState('');
  const [key, setKey] = useState(''), [error, setError] = useState(''), [working, setWorking] = useState(false);
  const isCli = provider === 'claude-cli', usingPage = p.source === 'page';
  const reset = () => { setModel(''); setEffort(''); setCatalog([]); setCannot({}); setUsable([]); setOptions(null); setOptFor(''); setError(''); };
  const choose = kind => { setProvider(kind); setKey(''); reset(); };     // browsing only: the active route does not change
  const loadOptions = async (m, k = key) => {      // what this model supports, asked of the provider (no text generated)
    setOptions(null); setOptFor(''); setEffort(''); setError('');
    if (!m) return;
    setWorking(true);
    try {
      const o = await api('model-setup/options', {provider, model: m, api_key: k});
      setOptions(o); setOptFor(m);
      setEffort(o.efforts.includes('medium') ? 'medium' : o.efforts[0] || '');
      if (o.draft) setError(`${m} cannot draft feed changes: ${o.draft}.`);
    } catch (err) { setError(err.message); }
    finally { setWorking(false); }
  };
  const submit = async e => {
    e.preventDefault(); setError(''); setWorking(true);
    try {
      if (isCli) {
        onStatus(await api('model-setup/clear', {}));
      } else if (!catalog.length) {
        const data = await api('model-setup/models', {provider, api_key: key});
        if (!data.models.length) { setError('This key did not return any models.'); return; }
        const ok = data.usable || data.models.filter(m => !(data.cannot_draft || {})[m]);
        setCatalog(data.models); setCannot(data.cannot_draft || {}); setUsable(ok);
        const first = ok.find(m => m === (setup.models?.[provider] || [])[0]) || ok[0] || '';
        setModel(first);
        if (!ok.length) { setError('None of the models this key can use can draft feed changes.'); return; }
        setWorking(false); await loadOptions(first);
      } else {
        onStatus(await api('model-setup', {provider, model, effort: effort || null, api_key: key}));
        setKey(''); reset();
      }
    } catch (err) { setKey(''); reset(); setError(err.message); }
    finally { setWorking(false); }
  };
  const forget = async () => {
    setKey(''); reset();
    try { onStatus(await api('model-setup/clear', {})); } catch (e) { setError(e.message); }
  };
  const hidden = catalog.filter(m => cannot[m]);
  const ready = catalog.length > 0 && model && optFor === model && options && !options.draft;
  const selectedDiffers = isCli ? active !== 'claude-cli'
    : provider !== active || (ready && (model !== p.model || (effort || null) !== (p.effort || null)));
  return <form className="panel setup" onSubmit={submit} aria-label="Model setup" autoComplete="off">
    <p className="route" aria-label="Active route" data-route={p.route}>
      <b>Active route:</b>{' '}
      {active ? <><span className="route-name">{routeName(p)} · {p.model}</span>{' · '}<span className="effort" aria-label="Active effort">{effortWords(p)}</span>{' · '}
        <span className="ready">{p.provider === 'claude-cli' ? (p.terminal ? `ready (runs in tmux session ${p.terminal})` : 'ready') : 'ready (key checked)'}</span></>
        : <span className="route-name">Manual only (no language model)</span>}
      {' · '}<span>Manual controls: always available</span>
    </p>
    <div className="setup-row">
      <b>Model setup</b>
      <label>Provider<select value={provider} disabled={busy || working} onChange={e => choose(e.target.value)} aria-label="Provider">
        {Object.entries(PROVIDER_NAMES).map(([k, name]) => <option key={k} value={k}>{name}</option>)}</select></label>
      {isCli ? <label>Model<output aria-label="Claude CLI model">{cli ? `${cli.model} · effort ${cli.effort || 'not set'}` : 'not configured on this server'}</output></label> : <>
        <label className="key">{PROVIDER_NAMES[provider]} key<input type="password" value={key} onChange={e => { setKey(e.target.value); reset(); }}
          autoComplete="off" spellCheck={false} autoCapitalize="off" data-lpignore="true" data-1p-ignore="true" name="fc-provider-key"
          aria-label={PROVIDER_NAMES[provider] + ' key'} disabled={busy || working}/></label>
        <label>Model<select value={catalog.length ? model : ''} disabled={busy || working || !usable.length} onChange={e => { setModel(e.target.value); loadOptions(e.target.value); }} aria-label="Model">
          {!catalog.length && <option value="">{usingPage && p.provider === provider ? p.model : 'Load models first'}</option>}
          {usable.map(m => <option key={m} value={m}>{m}</option>)}</select></label>
        {ready && options.efforts.length > 0 && <label>Effort<select value={effort} disabled={busy || working} onChange={e => setEffort(e.target.value)} aria-label="Effort">
          {options.efforts.map(x => <option key={x} value={x}>{x}</option>)}</select></label>}
        {ready && !options.efforts.length && <span className="help" aria-label="Effort">Effort: not supported by this model (none is sent)</span>}
      </>}
      <button className="primary" disabled={busy || working || (isCli ? !cli || active === 'claude-cli' : !key.trim() || catalog.length > 0 && !ready)}>
        {working ? 'Checking…' : isCli ? 'Use Claude CLI' : catalog.length ? 'Use this model' : 'Load models'}
      </button>
    </div>
    {selectedDiffers && (isCli ? cli : ready || !catalog.length) && <p className="help pending-route" role="status" aria-label="Selected route">
      <b>Selected, not active yet:</b> {PROVIDER_NAMES[provider]}{isCli ? ` · ${cli?.model || ''} · effort ${cli?.effort || 'not set'}` : ready ? ` · ${model} · ${effort ? 'effort ' + effort : 'no effort setting'}` : ''}.
      {' '}Drafts still use {active ? `${routeName(p)} · ${p.model}` : 'no model (manual only)'} until you press {isCli ? 'Use Claude CLI' : catalog.length ? 'Use this model' : 'Load models, then Use this model'}.</p>}
    <p className="help" role="status">
      {catalog.length > 0 && <>{catalog.length} model IDs for this key: {usable.length} can draft feed changes and are offered above. </>}
      {ready && options.note && <>{options.note} </>}
      {isCli ? (cli ? 'Claude runs headlessly through the subscription signed in on this computer (no API key, no project call cap).' : 'Start the demo server with --provider claude-cli to enable this route.') :
        'Load models lists every model ID available to your API key, and choosing a model asks the provider which effort levels it accepts; neither generates text. A draft can incur provider charges; a failed call is never re-sent automatically.'}
      {usingPage && <> The active API key stays in server memory only. <button type="button" className="text-button" disabled={busy || working} onClick={forget}>Forget the key</button></>}
      {setup.test_transport && <b className="test-mode"> TEST MODE: this server uses a fake API.</b>}
    </p>
    {hidden.length > 0 && <details className="help" aria-label="Models that cannot draft"><summary>{hidden.length} model ID{hidden.length === 1 ? '' : 's'} not offered: they cannot draft feed changes</summary>
      <ul>{hidden.map(m => <li key={m}><code>{m}</code>: {cannot[m]}</li>)}</ul></details>}
    {error && <p className="field-error" role="alert">{error}</p>}
  </form>;
}

function ClaudeTerminalPanel({calls}) {
  const [t, setT] = useState(null), [checking, setChecking] = useState(false);
  const check = async () => { setChecking(true); try { setT(await api('terminal')); } catch (e) { setT({blocker: e.message}); } finally { setChecking(false); } };
  useEffect(() => { check(); }, [calls]);
  return <section className="panel terminal" aria-label="Headless Claude terminal">
    <p className="help"><b>Headless Claude terminal</b>{' · '}
      {!t ? 'checking…' : !t.configured ? <>not configured. {t.blocker}</> : <>
        tmux session <code>{t.session}</code> in {t.where}{t.tmux ? ` (${t.tmux})` : ''}:{' '}
        <b className={t.ready ? 'ok' : 'bad'}>{t.ready ? 'ready' : 'not ready'}</b>
        {t.exists && <> · {t.running_drafts} draft call{t.running_drafts === 1 ? '' : 's'} running · {t.runs_this_server} run{t.runs_this_server === 1 ? '' : 's'} since this server started{t.last_run ? ` (last ${t.last_run})` : ''}</>}
        {t.signed_in != null && <> · Claude CLI {t.signed_in ? `signed in${t.plan ? ` (${t.plan} plan)` : ''}` : 'not signed in'}</>}
        {!t.cli_route && <> · the Claude CLI route is not configured, so drafts do not run here</>}
        {t.blocker && <> · <span className="bad">{t.blocker}</span></>}</>}
      {' '}<button type="button" className="text-button" disabled={checking} onClick={check}>{checking ? 'Checking…' : 'Check again'}</button>
    </p>
    <p className="help">Status of this one session only; no shell, pane contents or logs are shown here.</p>
  </section>;
}

const clock = s => s < 90 ? `${s} s` : `${Math.floor(s / 60)} min ${String(s % 60).padStart(2, '0')} s`;

// Small per-browser conveniences: the chosen user and the open draft survive a reload. Never required.
const remember = (k, v) => { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, String(v)); } catch (e) { /* storage off */ } };
const recall = k => { try { return localStorage.getItem(k); } catch (e) { return null; } };

// ---------------------------------------------------------------- page
export default function App() {
  const [status, setStatus] = useState(null), [users, setUsers] = useState([]), [user, setUser] = useState(null);
  const [tab, setTab] = useState('feed'), [view, setView] = useState('top'), [state, setState] = useState(null);
  const [draft, setDraft] = useState(null), [side, setSide] = useState('after'), [busy, setBusy] = useState(false);
  const [stage, setStage] = useState(null), [error, setError] = useState(''), [notice, setNotice] = useState('');
  const [request, setRequest] = useState(''), [revise, setRevise] = useState(true), [loadError, setLoadError] = useState('');
  const timer = useRef(null), inflight = useRef(false), restoring = useRef(false);
  const [job, setJob] = useState(null), [lost, setLost] = useState(false), jobRef = useRef(null);

  const boot = async () => {
    setLoadError('');
    try {
      const [s, u] = await Promise.all([api('status'), api('users')]);
      const saved = Number(recall('fc.user'));
      setStatus(s); setUsers(u); setUser(x => x ?? (u.some(v => v.user_id === saved) ? saved : u[0].user_id));
    } catch (e) { setLoadError(e.message); }
  };
  useEffect(() => { boot(); }, []);
  useEffect(() => {       // the active route can change in another tab: keep the shown route current
    const refresh = () => { if (!inflight.current) api('status').then(setStatus).catch(() => {}); };
    const t = setInterval(refresh, 5000); window.addEventListener('focus', refresh);
    return () => { clearInterval(t); window.removeEventListener('focus', refresh); };
  }, []);
  const loadDraft = async (u, id, canRestore) => { if (!id || !canRestore()) return false; try { const x = await api(`draft?user_id=${u}&draft_id=${encodeURIComponent(id)}`); if (!canRestore()) return false; if (!x.used) { setDraft(x); return true; } } catch (e) { /* gone */ } remember(`fc.draft.${u}`, null); return false; };
  useEffect(() => { if (user == null) return; let live = true; const savedDraft = recall(`fc.draft.${user}`);   // read before anything clears it
    restoring.current = true; setDraft(null); setState(null); setNotice(''); setError(''); setRequest(''); remember('fc.user', user);   // the previous user's notice is not about this one
    (async () => {
      let s = await api(`state?user_id=${user}`).catch(e => { setError(e.message); return null; });
      if (!s || !live) return; setState(s);
      // A language request still running (for example started before a reload): follow the same request (progress,
      // Cancel) instead of sending it again; its reply replaces the draft when it ends.
      const running = s.job && s.job.status === 'running' ? s.job : null;
      while (live && s && s.language_running && !running) { setStage({label: 'A language request for this user is still running', s: 0}); await new Promise(r => setTimeout(r, 3000)); s = await api(`state?user_id=${user}`).catch(() => null); if (s && live) setState(s); }
      if (live) setStage(null);
      if (live && running) { restoring.current = false; resumeRef.current?.(running, user); }
      if (live && s && s.latest_draft && await loadDraft(user, s.latest_draft, () => live)) { /* the newest draft */ }
      else if (live && await loadDraft(user, savedDraft, () => live)) { /* the draft this page had open */ }
      else if (live && s && s.last_language_error) setError(`The last language request failed: ${s.last_language_error}`);
      if (live) restoring.current = false;
    })();
    return () => { live = false; }; }, [user]);
  useEffect(() => { if (user != null && !restoring.current) remember(`fc.draft.${user}`, draft && !draft.used ? draft.draft_id : null); }, [draft?.draft_id, user]);
  useEffect(() => () => clearInterval(timer.current), []);

  const showCurrentRef = useRef(null), resumeRef = useRef(null);
  // A background request: poll it until it ends. A lost connection only pauses the polling (the request keeps running
  // on the server and is never sent again); a server restart (404) is reported as such.
  async function follow(j, u) {
    jobRef.current = j.job_id; setJob(j); setLost(false);
    let wait = 1000;
    for (;;) {
      await new Promise(r => setTimeout(r, wait));
      let v;
      try { v = await api(`job?user_id=${u}&job_id=${encodeURIComponent(j.job_id)}`); setLost(false); wait = 1000; }
      catch (e) {
        if (e.status === 404) { jobRef.current = null; setJob(null); setLost(false); throw Object.assign(new Error(e.message), {status: 404, refreshed: true}); }
        setLost(true); wait = Math.min(wait * 2, 8000); continue;
      }
      if (jobRef.current !== j.job_id) return null;
      if (v.status === 'running') { setJob(v); continue; }
      jobRef.current = null; setJob(null);
      if (v.status === 'done') return v.result;
      if (v.status === 'cancelled') return {cancelled: true, message: [v.error, v.cancel_note].filter(Boolean).join(' ')};
      throw Object.assign(new Error(v.error || 'The request failed.'), {status: v.http_status});
    }
  }
  const cancelJob = () => { const j = job; if (!j) return; setJob({...j, cancel_requested: true});
    api('job/cancel', {user_id: j.user_id, job_id: j.job_id}).then(v => setJob(x => x && x.job_id === v.job_id && v.status === 'running' ? v : x)).catch(e => setError(e.message)); };
  async function run(label, fn) {
    if (inflight.current) return null;          // a second click while a request runs does nothing
    inflight.current = true;
    setBusy(true); setError(''); setNotice('');
    const started = Date.now(); setStage(label ? {label, s: 0} : null);
    if (label) timer.current = setInterval(() => setStage({label, s: Math.round((Date.now() - started) / 1000)}), 1000);
    try { return await fn(); }
    catch (e) { setError(e.message); if ((e.status === 409 || e.status === 404) && !e.refreshed) { try { await showCurrentRef.current?.(); } catch { /* the message stays */ } } return null; }
    finally { inflight.current = false; clearInterval(timer.current); setStage(null); setBusy(false); api('status').then(setStatus).catch(() => {}); }
  }
  const afterState = s => { if (s) { setState(s); } };
  const addChanges = (changes, focus = false) => run(null, async () => {
    if (draft && draft.stale) throw new Error('The open draft is out of date (the feed changed). Press "Recompute on the current feed" or Discard it first; nothing was changed.');
    const d = draft ? await api('draft/edit', {user_id: user, draft_id: draft.draft_id, add: changes}) : await api('draft', {user_id: user, changes});
    setDraft(d); setSide('after');
    if (focus) setTimeout(() => { const h = document.querySelector('section[aria-label="Draft"] h3'); if (h) { h.setAttribute('tabindex', '-1'); h.scrollIntoView({block: 'center'}); h.focus(); } }, 50);
    return true;
  });
  const takeReply = async r => {
    const s = await api(`state?user_id=${user}`).catch(() => null); if (s) setState(s);   // the open question is kept on the server
    if (r.cancelled) { setNotice(r.message); return; }
    if (!r.draft) {
      const cost = r.calls_this_request ? `(${r.calls_this_request} model call${r.calls_this_request === 1 ? '' : 's'}${r.calls_this_request > (r.calls_cost_unknown || 0) ? `, about $${(r.cost_usd_this_request || 0).toFixed(2)}` : ''}${r.calls_cost_unknown ? `, ${r.calls_cost_unknown} failed call(s) of unknown cost` : ''}, ${Math.round(r.elapsed_s || 0)} s)` : '';
      setNotice(r.status === 'needs_input' || r.alternatives?.length ? cost : [r.message, cost].filter(Boolean).join('\n'));   // with readings, the reply is shown with its options
      if (r.status === 'needs_input') setRequest('');
      return;
    }
    setDraft(r.draft); setSide('after'); setRequest('');
    setTimeout(() => { const h = document.querySelector('section[aria-label="Draft"] h3'); if (h) { h.setAttribute('tabindex', '-1'); h.scrollIntoView({block: 'start'}); h.focus(); } }, 50);
  };
  const propose = e => { e.preventDefault(); run('Sending your request', async () => {
    let r;
    try { r = await api('propose', {user_id: user, route: status.provider.route, request, background: true, answer: Boolean(state?.pending_question), ...(draft && revise && !draft.stale ? {draft_id: draft.draft_id, draft_rev: draft.rev} : {})}); }
    catch (err) { if (err.status === 409) await showCurrent(); throw err; }
    if (r.job) r = await follow(r.job, user);
    if (r) await takeReply(r);
  }); };
  resumeRef.current = (j, u) => run('Following the running request', async () => { const r = await follow(j, u); if (r) await takeReply(r); });
  const showCurrent = async () => {   // (also called by run() for any refused stale action)   // stale: show its status; replaced or applied elsewhere: show the draft that is open now
    const x = draft ? await api(`draft?user_id=${user}&draft_id=${draft.draft_id}`).catch(() => null) : null;
    const st = await api(`state?user_id=${user}`).catch(() => null); if (st) setState(st);
    if (x && !x.used) setDraft(x);
    else if (st?.latest_draft && st.latest_draft !== draft?.draft_id) setDraft(await api(`draft?user_id=${user}&draft_id=${st.latest_draft}`).catch(() => null));
    else setDraft(null);
  };
  showCurrentRef.current = showCurrent;
  const apply = () => run('Applying', async () => {
    try { afterState(await api('apply', {user_id: user, draft_id: draft.draft_id, draft_rev: draft.rev, expect: state?.history_rev, forget: (draft.will_forget || []).map(m => m.id)})); setDraft(null); setNotice('Applied.');
      setTimeout(() => { const h = document.querySelector('section[aria-label="Applied changes"] h3'); if (h) { h.setAttribute('tabindex', '-1'); h.focus(); } }, 50); }
    catch (e) {   // stale or used: show the draft's current status so the page offers the right next step
      if (e.status === 409) await showCurrent();
      throw e;
    }
  });
  const editChange = (change_id, values) => run(null, async () => setDraft(await api('draft/edit', {user_id: user, draft_id: draft.draft_id, change_id, values})));
  const removeChange = change_id => run(null, async () => setDraft(await api('draft/edit', {user_id: user, draft_id: draft.draft_id, remove: change_id})));
  // A reading or option may make a new category (model calls to find its members): it runs as a background job.
  const viaJob = async body => { let r = await api('draft', {...body, background: true}); if (r && r.job) r = await follow(r.job, user); return r; };
  const useAlternative = (a, i) => run('Preparing that reading', async () => { const r = await viaJob({user_id: user, alternative_of: draft.draft_id, alternative_index: i, summary: a.summary, draft_rev: draft.rev});
    if (r?.cancelled) setNotice(r.message); else if (r) setDraft(r); });
  const useOption = (a, i) => run('Preparing that option', async () => { try { const r = await viaJob({user_id: user, from_question: true, alternative_index: i, summary: a.summary, question_id: state?.pending_question?.id});
    if (r?.cancelled) setNotice(r.message); else if (r?.draft_id) { setDraft(r); setSide('after'); } else if (r) { setNotice(r.message || 'Nothing changed.'); } } finally { setState(await api(`state?user_id=${user}`)); } });
  const dropQuestion = () => run(null, async () => { await api('question/clear', {user_id: user}); setState(await api(`state?user_id=${user}`)); });
  const versioned = async (path, body) => {    // Undo, Reset and Remove name the step they act on; another tab's change is refused
    try { return await api(path, {user_id: user, expect: state.history_rev, ...body}); }
    catch (e) { if (e.status === 409) setState(await api(`state?user_id=${user}`)); throw e; }
  };
  const rebase = () => run(null, async () => setDraft(await api('draft/rebase', {user_id: user, draft_id: draft.draft_id})));
  const undo = () => run(null, async () => { const s = await versioned('undo', {}); afterState(s); setNotice(`Undone: ${s.undone}.`); if (draft) setDraft(await api(`draft?user_id=${user}&draft_id=${draft.draft_id}`).catch(() => null)); });
  const reset = () => run(null, async () => { afterState(await versioned('reset', {}));
    if (draft) { const d = await api(`draft?user_id=${user}&draft_id=${draft.draft_id}`).catch(() => null); setDraft(d && !d.used ? d : null); }
    setNotice(draft ? 'Reset. Undo brings everything back. Your open draft is kept; it is now out of date (Recompute or Discard it).' : 'Reset. Undo brings everything back.'); });
  const removeApplied = change_id => run(null, async () => afterState(await versioned('change/remove', {change_id})));
  const saveDials = dials => run(null, async () => { afterState(await api('dials', {user_id: user, dials, expect: state?.history_rev})); setNotice('Dials saved. New thumbs use them.'); });
  const editMemory = body => run(null, async () => afterState(await api('memory', {user_id: user, ...body, expect: state?.history_rev})));
  const replay = () => run(null, async () => { const s = await api('replay', {user_id: user, expect: state?.history_rev}); afterState(s); setNotice(`Arrived: item ${s.arrival.item.item_id} “${s.arrival.item.title}”. ${s.arrival.fired.length ? 'Watch: ' + s.arrival.fired.map(f => f.change).join('; ') : 'No watch rule matched.'}`); });
  const cardTools = {busy, onThumb: (item, direction) => addChanges([{op: 'item', item_id: item.item_id, direction, weight: direction === 'up' ? state.dials.like_weight : state.dials.dislike_weight}], true),
    onPlace: (item, position) => addChanges([{op: 'place', item_id: item.item_id, position: Number(position)}], true),
    onHide: item => addChanges([{op: 'hide', target: {kind: 'item', value: item.item_id}}], true)};
  const pq = state?.pending_question;

  if (loadError) return <main className="page"><div className="alert" role="alert">{loadError} <button className="secondary" onClick={boot}>Retry</button></div></main>;
  if (!status) return <main className="page"><p className="empty" role="status">Loading…</p></main>;
  const p = status.provider, modelReady = p.is_ai !== false && !p.error && p.provider !== 'mock';
  return <main className="page">
    <header className="top"><h1>Feed Control</h1>
      <label className="user">User<select value={user ?? ''} disabled={busy} onChange={e => setUser(Number(e.target.value))}>{users.map(u => <option key={u.user_id} value={u.user_id}>User {u.user_id} · {u.history} history items</option>)}</select></label>
      <nav className="tabs" role="tablist">{[['feed', 'Feed'], ['results', 'Results']].map(([k, w]) => <button key={k} role="tab" aria-selected={tab === k} className={tab === k ? 'on' : ''} onClick={() => setTab(k)}>{w}</button>)}</nav></header>
    <ModelSetup status={status} busy={busy} onStatus={setStatus}/>
    <ClaudeTerminalPanel calls={`${p.route}|${p.calls}`}/>
    <p className="status">KuaiRec · {status.catalogue} items · {status.users} users · ranked by {status.ranker} · text: {status.text}. Model: {p.error ? (p.source == null && !status.model_setup?.server_default ? 'none yet (see Model setup)' : `none (${p.error})`) : `${p.label || p.provider} · ${p.model}${p.effort ? ' · effort ' + p.effort : ''}`}{p.provider === 'mock' ? ' (literal word matching for tests, not a language model)' : ''} · {p.calls} calls this session.</p>
    {job && <div className="stage job" role="status" aria-label="Request progress">
          <p><b>{job.phase}</b> · {clock(Math.max(0, Math.round(Date.now() / 1000 - job.started)))} · model calls: {job.calls_done} finished{job.calls_running ? `, ${job.calls_running} running` : ''}{job.calls_failed ? `, ${job.calls_failed} failed` : ''}</p>
          {lost && <p className="bad" role="alert">Lost contact with the app server; retrying. The request keeps running on the server and is not sent again.</p>}
          <button type="button" className="secondary" disabled={job.cancel_requested} onClick={cancelJob}>{job.cancel_requested ? 'Cancelling…' : 'Cancel request'}</button>
          <p className="help">No time limit: the request runs until it finishes or you cancel it. Results stays available meanwhile, and a reload follows this request without sending it again.</p></div>}
    {tab === 'results' ? <Results user={user} draft={state?.user_id === user ? draft : null} version={state?.user_id === user ? state.version : null}/> : <div className="grid">
      <div className="side">
        <form className="panel ask" onSubmit={propose} aria-label="Change in your own words">
          <h3>In your own words</h3>
          {modelReady && <p className="help" aria-label="Drafts use">Drafts use: <b>{routeName(p)} · {p.model} · {p.effort ? 'effort ' + p.effort : 'no effort setting'}</b></p>}
          <textarea rows={3} value={request} disabled={!modelReady && p.provider !== 'mock'} maxLength={400000} onChange={e => setRequest(e.target.value)} placeholder={modelReady || p.provider === 'mock' ? 'For example: more cooking videos but not the spicy ones, and put item 918 second' : 'Set up a model at the top first (or use the controls by hand below).'}
            onKeyDown={e => { if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); const b = e.currentTarget.form.querySelector('button.primary'); if (b && !b.disabled) e.currentTarget.form.requestSubmit(); } }} aria-label="Your request"/>
          {draft && !draft.stale && (modelReady || p.provider === 'mock') && <label className="inline"><input type="checkbox" checked={revise} onChange={e => setRevise(e.target.checked)}/> Revise the current draft (keeps its other changes)</label>}
          {pq && <div className="assumption" role="status"><p style={{whiteSpace: 'pre-line'}}><b>{pq.status && pq.status !== 'needs_input' ? 'The model says:' : 'The model asks:'}</b> {plain(pq.reply)}</p>
            {pq.alternatives?.length > 0 && <div className="buttons">{pq.alternatives.map((a, i) => <button type="button" key={i} className="secondary" disabled={busy} onClick={() => useOption(a, i)}>{a.summary}</button>)}</div>}
            <p className="help">Type your answer, or pick an option. <button type="button" className="text-button" disabled={busy} onClick={dropQuestion}>Start over instead</button></p></div>}
          {!modelReady && <p className="help">{p.provider === 'mock' ? 'The test provider matches literal label names only.' : 'No language model yet: choose a provider and enter your key in Model setup at the top. The controls below make every change by hand.'}</p>}
          <button className="primary" disabled={busy || !request.trim() || (!modelReady && p.provider !== 'mock')}>{draft && revise && !draft.stale && (modelReady || p.provider === 'mock') ? 'Revise draft' : 'Draft from text'}</button>
        </form>
        {stage && !job && <div className="stage" role="status">{stage.label}… <b>{stage.s}s</b></div>}
        {error && <div className="alert" role="alert">{error}</div>}
        {notice && <div className="notice" role="status" style={{whiteSpace: 'pre-line'}}>{plain(notice)}</div>}
        {user != null && state && <ManualBuilder user={user} dials={state.dials} onAdd={addChanges} busy={busy} onEdit={() => error && setError('')} draftId={draft && !draft.stale ? draft.draft_id : null} modelReady={modelReady}/>}
        <DraftPanel draft={draft} busy={busy} side={side} setSide={setSide} onEdit={editChange} onRemove={removeChange} onApply={apply}
          onDiscard={() => run(null, async () => { await api('draft/discard', {user_id: user, draft_id: draft.draft_id, draft_rev: draft.rev}); setDraft(null); setState(await api(`state?user_id=${user}`)); })} onRebase={rebase} onAlternative={useAlternative}
          onOpen={id => run(null, async () => { const d = await api('draft/open', {user_id: user, draft_id: id}); setDraft(d); setSide('after'); })}/>
        <Applied state={state} busy={busy} onUndo={undo} onReset={reset} onRemove={removeApplied}/>
        <Dials state={state} busy={busy} onSave={saveDials}/>
        <Memory state={state} busy={busy} draft={draft} onEdit={editMemory} onReapply={m => addChanges(reapply(m, [...(state.custom ? Object.keys(state.custom) : []), ...((draft && !draft.stale ? draft.changes : []).filter(c => c.op === 'define').map(c => c.label))],
                                   [...(state.added || []), ...((draft && !draft.stale ? draft.changes : []).filter(c => c.op === 'add_item').map(c => c.item))]), true)}/>
        <Arrivals state={state} busy={busy} onReplay={replay}/>
      </div>
      <FeedColumn user={user} state={state} draft={draft} side={side} view={view} setView={setView} {...cardTools}/>
    </div>}
  </main>;
}
