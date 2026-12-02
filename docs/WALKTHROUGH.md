# One change through the code

Input (manual or text) → proposal → validation → Preview → Apply → Undo → Results and memory.

| Step | File and function | What happens |
|---|---|---|
| Manual input | `web/src/App.jsx` `ManualBuilder`, `web/src/model.js` `formToChanges`, `exactValue` | The form becomes change objects (`{op, target, value, ...}`). Values are checked as exact decimals with at most five places. Card buttons (thumbs, Hide, Place) make the same objects. |
| Text input | `App.jsx` `propose` → `POST /api/propose` → `feedctrl/app.py` `propose` | One request at a time. With "Revise the current draft" the draft id is sent too. |
| Evidence for the model | `feedctrl/feed_llm.py` `evidence` | The feed's top 20 with scores, applied changes, dials, memory, every label of every source with counts, items whose text shares words with the request (and with the model's own search queries, one round). |
| Proposal | `feed_llm.propose`, `call_model`, `PROPOSE_PROMPT`, `PROPOSAL_SCHEMA` | One model call returns changes, edits to the current draft, assumptions, alternatives, or a question (`needs_input`). Provider errors and timeouts are reported as such; there is no substitute answer. The reply is checked against the schema (`validate_reply`). |
| Plan check | `feed_llm.propose` (`CHECK_PROMPT`), `FeedStore.trial` | A plan the application rejects goes back to the model once with the exact error. The valid plan is then run through `trial` (read-only: top ten after, matches per change, entries and exits, notes) and the model keeps or revises it once; a revision the application rejects falls back to the first plan. Nothing is stored. |
| New category | `feed_llm.classify` | A `define` without members is classified over the whole catalogue: sparse batches list matches with a quote, the quote must occur in the item, and a verdict-blind check of the same model must support it. No feed action is added unless asked. |
| Validation | `feedctrl/feed.py` `validate` (called by `FeedStore._extend`) | The same function for both routes: known op, existing labels and items, exact values in [0.00001, 1], whole-number ranks and counts, a category label that is not already taken. An invented label or item is refused with the reason. |
| Draft | `FeedStore.new_draft`, `edit_draft`, `rebase` | A draft keeps each change with `proposed` and `edited` values and its source. Editing one change re-validates it and keeps the rest. A stale draft is recomputed by `rebase`. |
| Preview | `FeedStore.preview` → `compute` → `rank` | The deterministic policy: normalized ranker scores, decimal score changes (adjust, thumbs), hide and only with exceptions, sort, count targets, exact placement last. Infeasible counts or placements are listed as notes. It returns the feed before and after and, per change, the affected items with their rank moves (including "keeps its rank"). Nothing is stored. |
| Apply | `FeedStore.apply` | Refuses a used draft (repeat click) and a stale one (409). Takes a snapshot, then commits every change, category and added item together, and bumps the version. Model proposals that you edited are saved by `_remember`. |
| Remove an applied change | `revoke` in a draft (`FeedStore._policy_with`); `remove_change` by hand | A draft can remove an applied change (for example an earlier hide that blocks what is now wanted); it is previewed with the rest and applied atomically; Undo restores it. |
| Undo / Reset | `FeedStore.undo`, `reset`, `remove_change` | Undo restores the last snapshot exactly (changes, categories, added items, arrivals, dials, memory). Reset empties the user's state and keeps the memory unless asked. |
| Later arrivals | `FeedStore.replay_next` | The next item of `demo/later-arrivals.json` joins the demo catalogue; each `watch` rule whose label it carries adds its change. Undoable. |
| New items | `feed.validate` (`add_item`), `FeedStore._extend` (`new:N`) | "Create a video about ..." becomes an `add_item` with a title and a description (no footage, no file); a `place` on `new:1` is added only when a rank is asked for, and the draft notes it. New items get ids from 9000001 and never enter the KuaiRec data or the study results. |
| Results | result summaries in feedctrl/results.py | Compare the starting feed, applied changes, and pending preview. Target shares and rank movements belong to the selected snapshot. The saved paper comparison is separate from the live feed. |
| Memory | `FeedStore.to_save`, `_remember`, `edit_memory`; `App.jsx` `Memory` | A change is one-off unless `remember` is set (the model sets it only for stated lasting wishes; a checkbox per change). `to_save` lists what Apply will save: kept lasting preferences, and corrections of model values (each switchable). Memory entries go to later requests with their kind; the prompt limits them to related requests. Inspect, annotate, forget, reset. |

## Key source lines

### Manual input

[web/src/model.js:104](../web/src/model.js#L104-L108)

```javascript
case 'adjust': {
  if (!f.target) return err('Choose a label.');
  const v = exactValue(f.value);
  if (!v.ok) return err(v.error);
  return {changes: [{op: 'adjust', target: f.target, value: (f.direction === 'less' ? '-' : '') + v.text, except: f.except}]};
```

The form requires a known label and validates the amount. The last line keeps the target and exceptions together and uses a negative amount for “less.”

### Shared ranking

[feedctrl/feed.py:898](../feedctrl/feed.py#L898-L899)

```python
res = rank(base, items, changes, custom, feed_size=self.feed_size,
           arrival_order=list(u.arrivals) + [i for i in (added or {}) if i not in u.arrivals])
```

Both input routes reach this line. The base scores and catalogue stay the same; the requested rules change the ranking.

### Draft preview

[feedctrl/feed.py:1467](../feedctrl/feed.py#L1467-L1475)

```python
def preview(self, user_id, draft_id):
    """Feed before and after the draft. Changes no applied state."""
    u, d = self.draft(user_id, draft_id)
    with self._lk(user_id):
        custom, added = self._draft_effects(u, d)
        before = self.compute(user_id, u, u.changes)
        after = self.compute(user_id, u, self._policy_with(u, d), custom=custom, added=added)
        items = self.items_for(u, added)
        affected = []
```

The preview computes with the draft’s temporary items and category definitions. It returns before/after feeds without committing the draft.

### Apply on the right feed

[feedctrl/feed.py:1829](../feedctrl/feed.py#L1829-L1831)

```python
if not d["used"] and not d.get("discarded") and d["base_version"] != u.version:
    raise FeedError("The feed changed after this draft was made (another Apply, Undo or Reset). "
                    "Press \"Recompute on the current feed\": it keeps your changes and recomputes the preview.", 409)
```

If another action has changed the feed since the draft was made, Apply stops. Recompute shows what the draft would do to the new feed.

### Undo

[feedctrl/feed.py:2149](../feedctrl/feed.py#L2149-L2153)

```python
snap = u.history.pop()
u.history_rev += 1
ranking_before = copy.deepcopy((u.changes, u.custom, u.added, u.arrivals))
u.changes, u.custom, u.added = snap["changes"], snap["custom"], snap["added"]
u.arrivals, u.watch_log, u.dials, u.memory = snap["arrivals"], snap["watch_log"], snap["dials"], snap["memory"]
```

Undo restores the stored changes, category definitions, items, arrivals, feedback settings and memory. It restores more than the list of visible videos.

### Results for a pending draft

[feedctrl/results.py:139](../feedctrl/results.py#L139-L141)

```python
if preview_changes is not None:
    after = store.compute(user_id, u, preview_changes, custom=p_custom, added=p_added)
    out["preview"] = summarize(store, user_id, preview_changes, custom=p_custom, added=p_added, measure=wanted, feed=after)
```

Results runs the pending rules through the same ranking code and reports their metrics separately. The applied column changes only after Apply.
