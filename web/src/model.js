// Pure helpers shared by the page and its tests. No React here.

export const MIN = 0.00001, MAX = 1;
export const KIND_WORDS = {feature: 'KuaiRec feature', category: 'KuaiRec category', tag: 'Topic tag', custom: 'Your category', missing: 'Missing metadata', item: 'Item'};
export const OPS = {
  adjust: 'Show more or less', hide: 'Hide', only: 'Show only', count: 'Count in the top', place: 'Place an item at a rank',
  item: 'Thumbs on one item', sort: 'Sort', define: 'New category', add_item: 'Add a new item (title and description)',
  watch: 'Watch later arrivals',
};
export const SOURCE_WORDS = {manual: 'You', model: 'Model', watch: 'Watch rule'};

// An exact value with at most five decimal places, in [MIN, MAX] by size. Returns {ok, text, error}.
export function exactValue(raw, {signed = false} = {}) {
  const s = String(raw ?? '').trim();
  if (!/^[-+]?(\d+(\.\d*)?|\.\d+)$/.test(s)) return {ok: false, error: 'Enter a number such as 0.25 or 0.00001.'};
  const neg = s.startsWith('-');
  if (neg && !signed) return {ok: false, error: 'Enter a positive number.'};
  const body = s.replace(/^[-+]/, '');
  const [int, frac = ''] = body.split('.');
  if (frac.length > 5) return {ok: false, error: 'At most 5 decimal places (the smallest step is 0.00001).'};
  const scaled = BigInt((int || '0') + frac.padEnd(5, '0'));
  if (scaled < 1n || scaled > 100000n) return {ok: false, error: 'The size must be between 0.00001 and 1.'};
  const text = `${neg ? '-' : ''}${(scaled / 100000n).toString()}.${(scaled % 100000n).toString().padStart(5, '0')}`;
  return {ok: true, text};
}

export const fmtScore = v => (typeof v === 'number' ? v.toFixed(5) : '-');
export const fmtPct = v => (typeof v === 'number' ? `${(100 * v).toFixed(1)}%` : 'n/a');

export function scoreLine(item) {
  if (item.origin && item.origin !== 'kuairec') {
    return `score ${fmtScore(item.score)} (a new item has no ranker score: it starts at the middle score of your feed${Math.abs(item.score - item.base) >= 5e-7 ? `, ${item.score > item.base ? '+' : '-'} ${Math.abs(item.score - item.base).toFixed(5)} from changes` : ''})`;
  }
  const d = item.score - item.base;
  if (Math.abs(d) < 5e-7) return `score ${fmtScore(item.score)}`;
  return `score ${fmtScore(item.score)} (ranker ${fmtScore(item.base)} ${d > 0 ? '+' : '-'} ${Math.abs(d).toFixed(5)})`;
}

export function targetText(t) {
  if (!t) return '';
  return t.kind === 'item' ? `item ${t.value}` : `${KIND_WORDS[t.kind] || t.kind} '${t.value}'`;
}

// The fields of a change that a person can edit in the draft, by op.
export function editableFields(op) {
  return {adjust: ['value'], item: ['weight', 'direction'], place: ['position'], count: ['within', 'min', 'max'],
          sort: ['by'], define: ['label', 'definition'], watch: [], hide: [], only: [], add_item: ['title', 'description']}[op] || [];
}

// What changed between the model's proposal and the current value of a change.
// The current value of an editable field (a new item's title and description live inside change.item).
export function fieldValue(change, f, proposed = false) {
  const src = proposed ? change.proposed : change;
  if (!src) return undefined;
  if (change.op === 'add_item') return f === 'description' ? src.item?.caption : src.item?.[f];
  return src[f];
}

// The values to send for an edit of one field (nested for a new item).
export function editValues(change, vals) {
  if (change.op !== 'add_item') return vals;
  return {item: {...(vals.title !== undefined ? {title: vals.title} : {}), ...(vals.description !== undefined ? {description: vals.description} : {})}};
}

export function editedFields(change) {
  if (!change.proposed) return [];
  return editableFields(change.op).filter(f => JSON.stringify(fieldValue(change, f, true)) !== JSON.stringify(fieldValue(change, f)));
}

// Rank moves of one change, in words, honest about unmoved items.
export function moveWords(m) {
  if (m.rank_before == null && m.rank_after == null) return 'not eligible before or after';
  if (m.rank_after == null) return `#${m.rank_before} → hidden`;
  if (m.rank_before == null) return `new → #${m.rank_after}`;
  if (m.rank_before === m.rank_after) {
    const d = (m.score_after ?? 0) - (m.score_before ?? 0);
    return Math.abs(d) > 5e-7 ? `stays #${m.rank_after} (score ${d > 0 ? '+' : '-'}${Math.abs(d).toFixed(5)} does not change its rank)` : `stays #${m.rank_after}`;
  }
  return `#${m.rank_before} → #${m.rank_after}`;
}

// A blank manual change of one op (the form's starting values).
export function blankChange(op, dials) {
  switch (op) {
    case 'adjust': return {op, target: null, value: '0.25000', direction: 'more', except: []};
    case 'hide': return {op, target: null, except: []};
    case 'only': return {op, targets: [], except: []};
    case 'count': return {op, target: null, within: 10, min: '', max: '', except: []};
    case 'place': return {op, item_id: '', position: 1};
    case 'item': return {op, item_id: '', direction: 'up', weight: dials?.like_weight || '0.25000'};
    case 'sort': return {op, by: 'score'};
    case 'define': return {op, label: '', definition: '', members: []};
    case 'add_item': return {op, item: {title: '', description: '', categories: [], tags: []}, position: ''};
    case 'watch': return {op, target: null, then: {op: 'place', position: 1}};
    default: return {op};
  }
}

// Turn a manual form into the change(s) the server takes. Returns {changes} or {error}.
export function formToChanges(f, nextNewId) {
  const need = (cond, msg) => (cond ? null : msg);
  const err = (msg) => ({error: msg});
  switch (f.op) {
    case 'adjust': {
      if (!f.target) return err('Choose a label.');
      const v = exactValue(f.value);
      if (!v.ok) return err(v.error);
      return {changes: [{op: 'adjust', target: f.target, value: (f.direction === 'less' ? '-' : '') + v.text, except: f.except}]};
    }
    case 'hide': return f.target ? {changes: [{op: 'hide', target: f.target, except: f.except}]} : err('Choose a label or an item.');
    case 'only': return f.targets.length ? {changes: [{op: 'only', targets: f.targets, except: f.except}]} : err('Choose at least one label.');
    case 'count': {
      if (!f.target) return err('Choose a label.');
      if (f.min === '' && f.max === '') return err('Give a minimum, a maximum or both.');
      return {changes: [{op: 'count', target: f.target, within: Number(f.within), min: f.min === '' ? null : Number(f.min), max: f.max === '' ? null : Number(f.max), except: f.except}]};
    }
    case 'place': {
      const m = need(String(f.item_id).trim(), 'Choose an item.') || need(Number(f.position) >= 1, 'Give a rank of 1 or more.');
      return m ? err(m) : {changes: [{op: 'place', item_id: Number(f.item_id), position: Number(f.position)}]};
    }
    case 'item': {
      const v = exactValue(f.weight);
      if (!String(f.item_id).trim()) return err('Choose an item.');
      return v.ok ? {changes: [{op: 'item', item_id: Number(f.item_id), direction: f.direction, weight: v.text}]} : err(v.error);
    }
    case 'sort': return {changes: [{op: 'sort', by: f.by}]};
    case 'define': return f.label.trim() && f.definition.trim() ? {changes: [{op: 'define', label: f.label.trim(), definition: f.definition.trim(), members: f.members}]} : err('A category needs a label and a definition.');
    case 'add_item': {
      if (!f.item.title.trim()) return err('A new item needs a title.');
      const changes = [{op: 'add_item', item: f.item}];
      if (String(f.position).trim()) changes.push({op: 'place', item_id: nextNewId, position: Number(f.position)});
      return {changes};
    }
    case 'watch': {
      if (!f.target) return err('Choose a label to watch for.');
      const then = f.then.op === 'adjust' ? (() => { const v = exactValue(f.then.value, {signed: true}); return v.ok ? {op: 'adjust', value: v.text} : null; })()
        : f.then.op === 'place' ? {op: 'place', position: Number(f.then.position)} : {op: 'hide'};
      return then ? {changes: [{op: 'watch', target: f.target, then}]} : err('Give a value between 0.00001 and 1 in size.');
    }
    default: return err('Unknown change.');
  }
}

// A saved lasting preference drafted again, with the person's categories and added items it needs (if they are gone).
export function reapply(m, customNow, addedNow) {
  const added = Array.isArray(addedNow) ? addedNow : Object.values(addedNow);
  const renum = {}; let k = 0;
  for (const n of m.needs || []) {   // an item already drafted again (it records which item it recreates) is used, not added twice
    const again = n.op === 'add_item' && added.find(a => a.was === n.was && a.item_id !== n.was);
    if (again) renum[n.was] = again.item_id;
  }
  const addedIds = new Set(added.map(a => a.item_id));
  const needs = (m.needs || []).filter(n => n.op === 'define' ? !customNow.includes(n.label) : !addedIds.has(n.was) && renum[n.was] == null);
  const out = needs.map(n => { if (n.op === 'add_item') { renum[n.was] = `new:${++k}`; return n; } return n; });
  const fix = t => t && t.kind === 'item' && renum[t.value] ? {...t, value: renum[t.value]} : t;
  const spec = {...m.spec, remember: true, replaces_memory: m.id};
  if (spec.target) spec.target = fix(spec.target);
  for (const key of ['targets', 'except']) if (spec[key]) spec[key] = spec[key].map(fix);
  if (spec.item_id != null && renum[spec.item_id]) spec.item_id = renum[spec.item_id];
  return [...out.map(n => n.op === 'define' ? {...n, members: n.members.map(x => renum[x] || x)} : n), spec];
}

