"""The action model, the policy, drafts, Apply, Undo, memory, watches and results (no model call)."""
from decimal import Decimal

import pytest

from feedctrl import feed as F
from feedctrl import results as R


def catalog():
    cats = ["Food", "Pets", "News", "Health", "Travel"]
    out = {}
    for i in range(1, 41):
        c = cats[i % 5]
        out[i] = {"item_id": i, "feature_ids": [f"category_{i % 3}"], "title": f"{c} video {i}", "caption": f"about {c.lower()} number {i}",
                  "tags": ([f"{c.lower()}tag"] + (["spicy"] if c == "Food" and i % 2 else [])), "kuairec_categories": [c], "has_text": True}
    return out


@pytest.fixture()
def store():
    cat = catalog()
    scorer = lambda uid: {i: 100 - i for i in cat}        # item 1 best, item 40 worst
    replay = [{"replay_id": "a1", "title": "New pet", "description": "a dog", "categories": ["Pets"], "tags": ["dog"]},
              {"replay_id": "a2", "title": "New news", "description": "", "categories": ["News"], "tags": []}]
    return F.FeedStore(cat, scorer=scorer, users={7: {"train": [], "request_history": []}}, replay=replay, test_items={7: 3})


def full(store, uid=7):
    s = store.state(uid)
    return {"ids": s["feed"]["ranked_ids"], "scores": s["feed"]["scores"], "changes": [c["text"] for c in s["changes"]],
            "custom": s["custom"], "added": s["added"]}


def test_exact_values_and_bounds():
    assert F.exact("0.00001") == "0.00001"
    assert F.exact("1") == "1.00000"
    assert F.exact("-0.5", signed=True) == "-0.50000"
    for bad in ("0", "0.000001", "1.00001", "abc", "nan", "-0.1"):
        with pytest.raises(F.FeedError):
            F.exact(bad)


def test_smallest_step_is_kept_through_preview_apply_and_display(store):
    before = full(store)
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.00001"}], source="manual")
    assert full(store) == before                                  # preview mutates nothing
    store.apply(7, d["draft_id"])
    s = store.state(7)
    pet = next(i for i in s["feed"]["items"] if i["categories"] == ["Pets"])
    assert Decimal(repr(pet["score"])) - Decimal(repr(pet["base"])) == pytest.approx(Decimal("0.00001"), abs=Decimal("1e-12"))
    assert s["changes"][0]["value"] == "0.00001"


def test_tiny_change_that_moves_nothing_is_reported_as_unmoved(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Travel"}, "value": "0.00001"}], source="manual")
    a = d["affected"][0]
    assert a["count"] == 8 and a["unmoved"] == 8


def test_apply_is_atomic_and_undo_restores_everything(store):
    before = full(store)
    d = store.new_draft(7, [
        {"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.4"},
        {"op": "hide", "target": {"kind": "category", "value": "News"}, "except": [{"kind": "item", "value": 2}]},
        {"op": "place", "item_id": 40, "position": 1},
        {"op": "define", "label": "Spicy", "definition": "spicy food", "members": [5, 15]},
        {"op": "adjust", "target": {"kind": "custom", "value": "Spicy"}, "value": "-0.9"},
        {"op": "add_item", "item": {"title": "Mine", "description": "x", "categories": ["Pets"]}},
        {"op": "place", "item_id": F.NEW_ITEM_BASE + 1, "position": 2},
    ], source="manual")
    after = store.apply(7, d["draft_id"])
    ids = after["feed"]["ranked_ids"]
    assert ids[0] == 40 and ids[1] == F.NEW_ITEM_BASE + 1
    assert 2 in ids and not any(i in ids for i in (7, 12, 17))       # News hidden except item 2
    assert ids.index(5) > ids.index(10)                               # Spicy item 5 pushed down below Food item 10
    with pytest.raises(F.FeedError):
        store.apply(7, d["draft_id"])                                 # repeat click: refused, nothing doubles
    assert len(store.state(7)["changes"]) == 5
    store.undo(7)
    assert full(store) == before


def test_stale_draft_is_refused_and_rebase_keeps_the_changes(store):
    d1 = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "Food"}}], source="manual")
    d2 = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.12345"}], source="manual")
    store.apply(7, d1["draft_id"])
    with pytest.raises(F.FeedError) as e:
        store.apply(7, d2["draft_id"])
    assert e.value.status == 409
    nd = store.rebase(7, d2["draft_id"])
    assert [c["value"] for c in nd["changes"]] == ["0.12345"]
    store.apply(7, nd["draft_id"])
    assert len(store.state(7)["changes"]) == 2


def test_count_targets_and_infeasible_note(store):
    d = store.new_draft(7, [{"op": "count", "target": {"kind": "category", "value": "Travel"}, "min": 4, "within": 10}], source="manual")
    top = [i["categories"][0] for i in d["after"]["items"]]
    assert top.count("Travel") == 4
    d = store.new_draft(7, [{"op": "count", "target": {"kind": "category", "value": "Travel"}, "max": 0, "within": 10}], source="manual")
    assert "Travel" not in [i["categories"][0] for i in d["after"]["items"]]
    d = store.new_draft(7, [{"op": "only", "targets": [{"kind": "category", "value": "Pets"}]},
                            {"op": "count", "target": {"kind": "category", "value": "Food"}, "min": 2}], source="manual")
    assert d["after"]["notes"] and "only 0" in d["after"]["notes"][0]


def test_place_hidden_item_is_reported_not_faked(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "Food"}}, {"op": "place", "item_id": 5, "position": 1}], source="manual")
    assert 5 not in [i["item_id"] for i in d["after"]["items"]]
    assert any("not eligible" in n for n in d["after"]["notes"])


def test_max_boost_is_not_a_slot_but_place_is(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "item", "value": 40}, "value": "1"}], source="manual") if False else None
    d = store.new_draft(7, [{"op": "item", "item_id": 40, "direction": "up", "weight": "1"}], source="manual")
    assert d["after"]["items"][0]["item_id"] == 1                       # 40 (base 0) + 1 = 1.0 ties item 1 (1.0); id order wins
    d = store.new_draft(7, [{"op": "place", "item_id": 40, "position": 2}], source="manual")
    assert d["after"]["items"][1]["item_id"] == 40


def test_distinct_thumbs_dials(store):
    store.set_dials(7, {"like_weight": "0.00002", "dislike_weight": "0.70000"})
    d = store.new_draft(7, [{"op": "item", "item_id": 1, "direction": "down"}, {"op": "item", "item_id": 2, "direction": "up"}], source="manual")
    assert [c["weight"] for c in d["changes"]] == ["0.70000", "0.00002"]


def test_invalid_input_is_explained(store):
    cases = [{"op": "adjust", "target": {"kind": "category", "value": "Nope"}, "value": "0.1"},
             {"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.000001"},
             {"op": "place", "item_id": 999, "position": 1}, {"op": "place", "item_id": 1, "position": 0},
             {"op": "count", "target": {"kind": "category", "value": "Food"}}, {"op": "teleport"},
             {"op": "define", "label": "Food", "definition": "x"}]
    for c in cases:
        with pytest.raises(F.FeedError):
            store.new_draft(7, [c], source="manual")
    assert store.state(7)["version"] == 0


def test_zero_match_change_is_a_valid_draft(store):
    store.apply(7, store.new_draft(7, [{"op": "define", "label": "Empty", "definition": "nothing", "members": []}], source="manual")["draft_id"])
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "custom", "value": "Empty"}}], source="manual")
    assert d["affected"][0]["count"] == 0 and d["after"]["eligible"] == d["before"]["eligible"]


def test_define_alone_changes_no_ranking(store):
    before = store.state(7)["feed"]["ranked_ids"]
    d = store.new_draft(7, [{"op": "define", "label": "God is real", "definition": "videos affirming God", "members": []}], source="model")
    assert [i["item_id"] for i in d["after"]["items"]] == before[:10]


def test_edit_one_part_keeps_the_rest_and_memory_saves_only_accepted_corrections(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.25"},
                            {"op": "hide", "target": {"kind": "category", "value": "News"}}], source="model", request="more food, no news")
    food = d["changes"][0]["id"]
    d = store.edit_draft(7, d["draft_id"], change_id=food, values={"value": "0.6", "keep_correction": True})
    assert [c["text"] for c in d["changes"]][1] == "Hide: KuaiRec category 'News'"
    assert d["changes"][0]["edited"] is True and d["changes"][0]["proposed"]["value"] == "0.25000"
    # a rejected draft is never saved
    store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.9"}], source="model", request="pets")
    store.apply(7, d["draft_id"])
    mem = store.state(7)["memory"]
    assert len(mem) == 1 and mem[0]["corrected"] == {"value": {"proposed": "0.25000", "accepted": "0.60000"}}
    store.edit_memory(7, mem[0]["id"], note="likes strong food boosts")
    assert store.state(7)["memory"][0]["note"] == "likes strong food boosts"
    store.edit_memory(7, reset=True)
    assert store.state(7)["memory"] == []


def test_watch_fires_on_offline_replay_and_undo_removes_the_arrival(store):
    store.apply(7, store.new_draft(7, [{"op": "watch", "target": {"kind": "category", "value": "Pets"}, "then": {"op": "place", "position": 1}}], source="manual")["draft_id"])
    before = full(store)
    s = store.replay_next(7)
    assert s["arrival"]["fired"] and s["feed"]["items"][0]["item_id"] == s["arrival"]["item"]["item_id"]
    s2 = store.replay_next(7)
    assert not s2["arrival"]["fired"]                                  # News arrival: no watch matches
    store.undo(7); store.undo(7)
    assert full(store) == before


def test_sort_modes(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Health"}, "value": "1"}, {"op": "sort", "by": "ranker"}], source="manual")
    assert [i["item_id"] for i in d["after"]["items"]][:3] == [1, 2, 3]


def test_reset_keeps_memory_unless_asked(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.25"}], source="model", request="r")
    d = store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"value": "0.3", "keep_correction": True})
    store.apply(7, d["draft_id"])
    store.reset(7)
    assert store.state(7)["changes"] == [] and len(store.state(7)["memory"]) == 1
    store.reset(7, memory=True)
    assert store.state(7)["memory"] == []


def test_live_results_preserve_category_share_and_relevance_definitions(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "1"},
                            {"op": "hide", "target": {"kind": "category", "value": "Food"}}], source="manual")
    store.apply(7, d["draft_id"])
    live = R.live(store, 7)
    tcp = next(l for l in live["applied"]["labels"] if l["key"].startswith("boost|"))
    tcer = next(l for l in live["applied"]["labels"] if l["key"].startswith("mute|"))
    assert tcp["value"] == 0.8 and tcer["value"] == 0.0               # 8 Pets items exist; Food fully hidden
    assert live["day_one"]["hr1"] == 0.0 and live["day_one"]["ndcg10"] == pytest.approx(0.5)   # item 3 at rank 3


def test_manual_and_model_sources_with_equal_changes_give_equal_feeds(store):
    ch = [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.33333"}]
    a = store.new_draft(7, ch, source="manual")
    b = store.new_draft(7, [dict(c, source="model") for c in ch], source="model")
    assert a["after"] == b["after"]


def test_new_item_reference_resolves_for_both_routes(store):
    d = store.new_draft(7, [{"op": "add_item", "item": {"title": "Mine", "categories": ["Pets"]}},
                            {"op": "place", "item_id": "new:1", "position": 1}], source="manual")
    assert d["after"]["items"][0]["item_id"] == F.NEW_ITEM_BASE + 1
    with pytest.raises(F.FeedError):
        store.new_draft(7, [{"op": "place", "item_id": "new:2", "position": 1}], source="model")


# ---- regressions from the independent browser review (24 Nov)
def test_removing_an_added_item_never_lets_two_items_share_an_id(store):
    d = store.new_draft(7, [{"op": "add_item", "item": {"title": "Alpha"}}, {"op": "add_item", "item": {"title": "Bravo"}}], source="manual")
    alpha = d["changes"][0]["id"]
    d = store.edit_draft(7, d["draft_id"], remove=alpha)
    d = store.edit_draft(7, d["draft_id"], add=[{"op": "add_item", "item": {"title": "Charlie"}}, {"op": "place", "item_id": "new:1", "position": 1}])
    ids = [c["item"]["item_id"] for c in d["changes"] if c["op"] == "add_item"]
    assert len(set(ids)) == 2
    s = store.apply(7, d["draft_id"])
    assert sorted(a["title"] for a in s["added"]) == ["Bravo", "Charlie"] and s["feed"]["items"][0]["title"] == "Charlie"


def test_rebase_keeps_the_added_item_that_a_place_change_points_to(store):
    d = store.new_draft(7, [{"op": "add_item", "item": {"title": "My own clip"}}, {"op": "place", "item_id": "new:1", "position": 1}], source="manual")
    store.replay_next(7)                                     # another tab: an arrival comes in, the draft is stale
    with pytest.raises(F.FeedError):
        store.apply(7, d["draft_id"])
    nd = store.rebase(7, d["draft_id"])
    s = store.apply(7, nd["draft_id"])
    assert s["feed"]["items"][0]["title"] == "My own clip"
    assert len({a["item_id"] for a in s["added"]}) == 2


def test_affected_summary_covers_every_matching_item():
    cat = {i: {"item_id": i, "feature_ids": [], "title": "", "caption": "", "tags": [], "kuairec_categories": ["Big"] if i % 2 else ["Other"]} for i in range(1, 1001)}
    s = F.FeedStore(cat, scorer=lambda u: {i: -i for i in cat}, users={1: {}})
    d = s.new_draft(1, [{"op": "adjust", "target": {"kind": "category", "value": "Big"}, "value": "0.00001"}], source="manual")
    a = d["affected"][0]
    assert a["count"] == 500 and a["unmoved"] == 500
    assert a["moves"][0]["item_id"] == 1                      # listed by rank, so the top item is included


def test_editing_a_change_type_is_refused_with_a_reason(store):
    d = store.new_draft(7, [{"op": "place", "item_id": 3, "position": 1}], source="manual")
    with pytest.raises(F.FeedError) as e:
        store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"op": "sort", "by": "ranker"})
    assert "type cannot be edited" in str(e.value)


def test_an_edit_drops_the_old_assumption(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.3", "assumption": "No amount was given", "source": "model"}], source="model")
    d = store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"value": "0.12345"}, note="exact value asked")
    assert "assumption" not in d["changes"][0] and d["changes"][0]["why"] == "exact value asked"


def test_discarded_draft_cannot_be_applied_and_reset_can_be_undone(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "Food"}}], source="manual")
    store.discard(7, d["draft_id"])
    with pytest.raises(F.FeedError):
        store.apply(7, d["draft_id"])
    store.apply(7, store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "Pets"}}], source="manual")["draft_id"])
    before = full(store)
    store.reset(7)
    assert store.state(7)["changes"] == []
    store.undo(7)
    assert full(store) == before


def test_discarded_draft_says_discarded(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "Food"}}], source="manual")
    store.discard(7, d["draft_id"])
    with pytest.raises(F.FeedError) as e:
        store.apply(7, d["draft_id"])
    assert "discarded" in str(e.value)


# ---- "create a new video" = a metadata-only demo item (25 Nov)
@pytest.mark.parametrize("position", [1, 2, None])
def test_new_item_is_metadata_only_and_placed_only_when_asked(store, position):
    before = full(store)
    ch = [{"op": "add_item", "item": {"title": "Repairing a torn jacket", "description": "Sewing a tear in a jacket sleeve.", "categories": ["Travel"], "tags": ["repair"]}}]
    if position:
        ch.append({"op": "place", "item_id": "new:1", "position": position})
    d = store.new_draft(7, ch, source="model")
    assert full(store) == before                                      # Preview changes no saved state or catalogue
    new_id = d["changes"][0]["item"]["item_id"]
    assert new_id >= F.NEW_ITEM_BASE and new_id not in store.catalog and "media" not in d["changes"][0]["item"]
    s = store.apply(7, d["draft_id"])
    rank = s["feed"]["ranked_ids"].index(new_id) + 1
    assert rank == position if position else rank > 10                  # no placement and no boost unless asked
    it = next(a for a in s["added"] if a["item_id"] == new_id)
    assert it["title"] == "Repairing a torn jacket" and it["kuairec_categories"] == ["Travel"] and it["origin"] == "added by you"
    assert s["feed"]["eligible"] == before_eligible(before) + 1 and new_id not in store.catalog
    store.undo(7)
    assert full(store) == before


def before_eligible(f):
    return len(f["ids"])


def test_newest_puts_your_added_items_first_then_arrivals(store):
    store.apply(7, store.new_draft(7, [{"op": "add_item", "item": {"title": "Mine"}}], source="manual")["draft_id"])
    store.replay_next(7)
    d = store.new_draft(7, [{"op": "sort", "by": "newest"}], source="manual")
    top = [i["title"] for i in d["after"]["items"][:2]]
    assert top == ["New pet", "Mine"]                                   # most recently added first
    assert d["after"]["items"][2]["origin"] == "kuairec"


def test_saved_comparison_is_recomputed_from_the_receipt_with_its_denominators():
    """The Results tab's saved six-task figures equal the paper's Table (12/12, 48 vs 199, 48 vs 68; 6 and 5 of 6)."""
    c = R.paper_comparison()
    assert c["tasks"] == 6 and c["runs_each"] == {"L": 12, "M": 12} and c["outcomes_each"] == 12
    assert c["outcomes_met"] == {"L": 12, "M": 12}
    assert (c["actions"]["L"]["locked_substantive"], c["actions"]["M"]["locked_substantive"]) == (48, 199)
    assert (c["actions"]["L"]["excluding_searches"], c["actions"]["M"]["excluding_searches"]) == (48, 68)
    assert c["lower_language_median"]["locked_substantive"] == 6 and c["lower_language_median"]["excluding_searches"] == 5
    assert not hasattr(R, "frozen_e1")                                   # the old Experiment 1 table is gone from the app


# ---- regressions from the add/find/watch/place review (25 Nov)
def test_editing_a_new_items_title_keeps_its_id_and_placement(store):
    d = store.new_draft(7, [{"op": "add_item", "item": {"title": "Rainy street walk"}}, {"op": "place", "item_id": "new:1", "position": 4}], source="model")
    add = d["changes"][0]
    nid = add["item"]["item_id"]
    d = store.edit_draft(7, d["draft_id"], change_id=add["id"], values={"item": {"title": "Night street walk", "description": "After dark."}})
    assert d["changes"][0]["item"]["item_id"] == nid and d["changes"][0]["item"]["title"] == "Night street walk"
    d = store.edit_draft(7, d["draft_id"], change_id=d["changes"][1]["id"], values={"position": 2})
    s = store.apply(7, d["draft_id"])
    assert s["feed"]["ranked_ids"][1] == nid and s["added"][0]["caption"] == "After dark."
    assert store.state(7)["version"] == 1


def test_a_failing_apply_or_arrival_changes_nothing(store, monkeypatch):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "Food"}}], source="manual")
    before = full(store); hist = len(store.user(7).history)
    real = store.compute
    monkeypatch.setattr(store, "compute", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(F.FeedError):
        store.apply(7, d["draft_id"])
    with pytest.raises(F.FeedError):
        store.replay_next(7)
    monkeypatch.setattr(store, "compute", real)
    assert full(store) == before and len(store.user(7).history) == hist and store.state(7)["version"] == 0
    store.apply(7, d["draft_id"])                                   # the draft is still usable after the failure


def test_watch_text_reads_correctly(store):
    d = store.new_draft(7, [{"op": "watch", "target": {"kind": "category", "value": "Pets"}, "then": {"op": "place", "position": 1}}], source="manual")
    assert d["changes"][0]["text"] == "Rule for later demo arrivals with KuaiRec category 'Pets': place it at #1"


def test_count_target_holds_after_a_placement(store):
    d = store.new_draft(7, [{"op": "count", "target": {"kind": "category", "value": "Travel"}, "min": 3, "within": 10},
                            {"op": "place", "item_id": 40, "position": 2}], source="manual")
    top = d["after"]["items"]
    assert top[1]["item_id"] == 40 and sum("Travel" in i["categories"] for i in top) >= 3
    d = store.new_draft(7, [{"op": "count", "target": {"kind": "category", "value": "Travel"}, "max": 0, "within": 10},
                            {"op": "place", "item_id": 4, "position": 1}], source="manual")   # item 4 is Travel and placed
    assert d["after"]["items"][0]["item_id"] == 4 and any("remain" in n for n in d["after"]["notes"])


def test_a_malformed_item_edit_is_explained(store):
    d = store.new_draft(7, [{"op": "add_item", "item": {"title": "A"}}], source="manual")
    with pytest.raises(F.FeedError) as e:
        store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"item": "x"})
    assert "title and description" in str(e.value)


def test_a_new_item_can_be_a_member_of_a_category_defined_in_the_same_request(store):
    d = store.new_draft(7, [{"op": "define", "label": "Jackets", "definition": "videos about jackets", "members": [5, {"item_id": "new:1", "quote": "jacket"}]},
                            {"op": "add_item", "item": {"title": "Fixing a jacket"}},
                            {"op": "adjust", "target": {"kind": "custom", "value": "Jackets"}, "value": "1"}], source="manual")
    nid = d["changes"][1]["item"]["item_id"]
    assert sorted(m["item_id"] for m in d["changes"][0]["members"]) == [5, nid]
    s = store.apply(7, d["draft_id"])
    assert s["custom"]["Jackets"]["members"][1]["item_id"] == nid and nid in s["feed"]["ranked_ids"][:3]


# ---- metrics review (26 Nov)
def test_results_rows_name_their_target_and_day_one_uses_the_same_targets(store):
    d = store.new_draft(7, [{"op": "only", "targets": [{"kind": "category", "value": "Pets"}, {"kind": "category", "value": "Food"}]}], source="manual")
    store.apply(7, d["draft_id"])
    live = R.live(store, 7)
    rows = live["applied"]["labels"]
    assert {r["target"] for r in rows} == {"category Pets", "category Food"} and len({r["key"] for r in rows}) == 2
    day1 = {r["target"]: r["value"] for r in live["day_one"]["labels"]}
    assert day1 == {"category Pets": 0.2, "category Food": 0.2}          # day one: 2 of 10 each, measured on the same targets


def test_a_change_on_the_held_out_item_is_flagged(store):
    store.apply(7, store.new_draft(7, [{"op": "place", "item_id": 3, "position": 1}], source="manual")["draft_id"])
    live = R.live(store, 7)
    assert live["applied"]["hr1"] == 1.0 and live["applied"]["touches_held_out"] == ["Place item 3 at #1"]


# ---- API/state review (26 Nov)
def test_count_max_never_moves_a_placed_item(store):
    d = store.new_draft(7, [{"op": "place", "item_id": 39, "position": 12},
                            {"op": "count", "target": {"kind": "category", "value": "Food"}, "max": 0, "within": 10}], source="manual")
    assert d["after"]["items"][0]["item_id"] != 39
    ids = [i["item_id"] for i in d["after"]["items"]]
    assert 39 not in ids and "Food" not in [c for i in d["after"]["items"] for c in i["categories"]]


def test_the_later_place_change_wins_also_for_the_same_item(store):
    d = store.new_draft(7, [{"op": "place", "item_id": 30, "position": 1}, {"op": "place", "item_id": 31, "position": 1},
                            {"op": "place", "item_id": 30, "position": 1}], source="manual")
    assert d["after"]["items"][0]["item_id"] == 30 and any("later change wins" in n for n in d["after"]["notes"])


def test_conflicting_counts_are_noted(store):
    d = store.new_draft(7, [{"op": "count", "target": {"kind": "tag", "value": "spicy"}, "min": 4},
                            {"op": "count", "target": {"kind": "category", "value": "Food"}, "max": 0}], source="manual")
    # the rules cannot both be met: the earlier one is met and the later one is said to conflict
    assert any("Food" in n and "not met" in n and "cannot be met together" in n for n in d["after"]["notes"])


def test_a_failed_edit_leaves_the_draft_unchanged(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "Food"}},
                            {"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.1"}], source="manual")
    c0, c1 = [c["id"] for c in d["changes"]]
    with pytest.raises(F.FeedError):
        store.edit_draft(7, d["draft_id"], remove=c0, change_id=c1, values={"value": "5"})
    with pytest.raises(F.FeedError):
        store.edit_draft(7, d["draft_id"], add=[{"op": "hide", "target": {"kind": "category", "value": "News"}},
                                                {"op": "hide", "target": {"kind": "category", "value": "Nope"}}])
    assert [c["id"] for c in store.preview(7, d["draft_id"])["changes"]] == [c0, c1]


def test_a_draft_has_a_size_limit(store):
    with pytest.raises(F.FeedError) as e:
        store.new_draft(7, [{"op": "sort", "by": "score"}] * (F.MAX_CHANGES + 1), source="manual")
    assert e.value.status == 413


def test_memory_and_dials_do_not_make_drafts_stale_and_no_ops_are_refused(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.25"}], source="model", request="r")
    store.apply(7, store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"value": "0.3", "keep_correction": True})["draft_id"])
    open_draft = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}}], source="manual")
    with pytest.raises(F.FeedError) as e:
        store.edit_memory(7, "nope", delete=True)
    assert e.value.status == 404
    store.edit_memory(7, reset=True)
    store.set_dials(7, {"like_weight": "0.5"})
    with pytest.raises(F.FeedError):
        store.set_dials(7, {"like_weight": "0.5"})
    store.apply(7, open_draft["draft_id"])                          # still valid
    with pytest.raises(F.FeedError):
        store.day_one(99999)


def test_editing_a_new_items_title_keeps_its_categories_and_is_not_a_category_correction(store):
    d = store.new_draft(7, [{"op": "add_item", "item": {"title": "Old", "categories": ["Pets", "Food"]}, "source": "model"}], source="model", request="r")
    d = store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"item": {"title": "New"}, "keep_correction": True})
    assert d["changes"][0]["item"]["kuairec_categories"] == ["Pets", "Food"]
    s = store.apply(7, d["draft_id"])
    assert s["added"][0]["kuairec_categories"] == ["Pets", "Food"]
    # a new item's text is not a model value a person "corrects": nothing is saved as a correction (recheck 5)
    assert [m for m in s["memory"] if m["kind"] == "correction"] == []


# ---- planner (27 Nov): read-only trial, lasting preferences vs one-off changes
def test_the_trial_preview_is_read_only(store):
    before = full(store); counter = store.user(7).id_counter
    t = store.trial(7, [{"op": "add_item", "item": {"title": "X"}}, {"op": "place", "item_id": "new:1", "position": 1},
                        {"op": "hide", "target": {"kind": "category", "value": "Food"}}])
    assert t["top10_after"][0]["title"] == "X" and t["eligible_after"] < t["eligible_before"] + 1
    assert full(store) == before and store.user(7).id_counter == counter and store.user(7).drafts == {}


def test_only_kept_preferences_and_corrections_are_saved(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}, "remember": True, "source": "model"},
                            {"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.25", "source": "model"},
                            {"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.25", "source": "model"}],
                        source="model", request="no news ever, a bit more food and pets")
    ids = [c["id"] for c in d["changes"]]
    # the model only suggests a lasting preference; the person opts in by ticking it
    assert d["changes"][0]["suggest_remember"] is True and d["changes"][0]["remember"] is False and d["will_save"] == []
    d = store.edit_draft(7, d["draft_id"], change_id=ids[0], values={"remember": True})
    d = store.edit_draft(7, d["draft_id"], change_id=ids[1], values={"value": "0.5", "keep_correction": True})            # a correction, kept
    d = store.edit_draft(7, d["draft_id"], change_id=ids[2], values={"value": "0.4"})
    d = store.edit_draft(7, d["draft_id"], change_id=ids[2], values={"keep_correction": False})   # a correction, not kept
    assert [m["kind"] for m in d["will_save"]] == ["preference", "correction"]
    store.apply(7, d["draft_id"])
    mem = store.state(7)["memory"]
    assert [m["kind"] for m in mem] == ["preference", "correction"] and "News" in mem[0]["change"] and "Food" in mem[1]["change"]
    d2 = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "Travel"}, "remember": True}], source="manual")
    d2 = store.edit_draft(7, d2["draft_id"], change_id=d2["changes"][0]["id"], values={"remember": False})
    assert d2["will_save"] == []


# ---- held-out comparison fixes: a draft can remove an applied change
def test_a_draft_can_revoke_an_applied_change_and_undo_restores_it(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "Food"}}], source="manual")
    s1 = store.apply(7, d["draft_id"])
    hide_id = s1["changes"][0]["id"]
    d2 = store.new_draft(7, [{"op": "revoke", "change_id": hide_id},
                             {"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.2"}], source="model")
    assert d2["changes"][0]["text"].startswith("Remove applied change: Hide") and d2["after"]["eligible"] > d2["before"]["eligible"]
    assert store.state(7)["changes"] == s1["changes"]                      # preview changes nothing
    s2 = store.apply(7, d2["draft_id"])
    assert [c["op"] for c in s2["changes"]] == ["adjust"]
    s3 = store.undo(7)
    assert s3["changes"] == s1["changes"] and s3["feed"]["ranked_ids"] == s1["feed"]["ranked_ids"]
    with pytest.raises(F.FeedError):
        store.new_draft(7, [{"op": "revoke", "change_id": "nope"}], source="model")


def test_full_feed_pages_cover_every_eligible_item_in_the_same_order_as_the_top_ten(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}},
                            {"op": "place", "item_id": 33, "position": 2}], source="manual")
    before = full(store)
    for side, draft_id in (("applied", None), ("before", d["draft_id"]), ("after", d["draft_id"])):
        pages, off = [], 0
        while True:
            p = store.ranking(7, draft_id=draft_id, side=side, offset=off, limit=7)
            pages += p["items"]
            off += 7
            if off >= p["eligible"]:
                break
        assert [i["rank"] for i in pages] == list(range(1, p["eligible"] + 1))
        assert len({i["item_id"] for i in pages}) == p["eligible"]          # every eligible item exactly once
        top = (d["after"] if side == "after" else d["before"] if side == "before" else store.state(7)["feed"])["items"]
        assert [i["item_id"] for i in pages[:10]] == [i["item_id"] for i in top]
    after = store.ranking(7, draft_id=d["draft_id"], side="after", limit=40)
    assert after["eligible"] == 32 and after["items"][1]["item_id"] == 33
    assert full(store) == before                                            # Full Feed reads; it changes nothing


def test_full_feed_finds_an_item_beyond_rank_ten_and_explains_a_hidden_one(store):
    p = store.ranking(7, offset=0, limit=10, find=35)
    assert p["offset"] == 30 and any(i["item_id"] == 35 and i["rank"] == 35 for i in p["items"])
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "item", "value": 35}}], source="manual")
    store.apply(7, d["draft_id"])
    assert "hidden" in store.ranking(7, find=35)["find_note"]
    assert "not in the catalogue" in store.ranking(7, find=999)["find_note"]
    with pytest.raises(F.FeedError):
        store.ranking(7, side="after")                                      # a draft side needs a draft


def test_missing_metadata_labels_select_every_item_with_empty_metadata(store):
    # Review D2: a request about items without tags matched 50 of 1,200 through a quoted category.
    store.catalog[5]["tags"] = []
    store.catalog[6]["caption"] = ""
    untagged = sorted(i for i, it in store.catalog.items() if not it["tags"])
    counts = store.label_counts(store.user(7))
    assert counts[("missing", "no tags")] == len(untagged) and counts[("missing", "no description")] == 1
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "missing", "value": "no tags"}}], source="manual")
    assert d["affected"][0]["count"] == len(untagged)
    store.apply(7, d["draft_id"])
    assert not set(untagged) & set(store.state(7)["feed"]["ranked_ids"])


def test_revoking_a_lasting_preference_forgets_it_and_undo_brings_it_back(store):
    # Review D4: memory kept "Hide Dance" after the hide was revoked.
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}, "remember": True}], source="manual")
    s = store.apply(7, d["draft_id"])
    cid = s["changes"][0]["id"]
    assert [m["kind"] for m in s["memory"]] == ["preference"]
    r = store.new_draft(7, [{"op": "revoke", "change_id": cid}], source="manual")
    assert [m["change"] for m in r["will_forget"]] == ["Hide: KuaiRec category 'News'"]
    s2 = store.apply(7, r["draft_id"])
    assert s2["changes"] == [] and s2["memory"] == []
    s3 = store.undo(7)
    assert [m["change"] for m in s3["memory"]] == ["Hide: KuaiRec category 'News'"] and s3["changes"][0]["id"] == cid


def test_an_applied_drafts_after_side_is_the_applied_feed_not_counted_twice(store):
    # Review D5: the after side of an applied draft added its -0.3 a second time.
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "-0.3"}], source="manual")
    s = store.apply(7, d["draft_id"])
    again = store.preview(7, d["draft_id"])
    assert [i["item_id"] for i in again["after"]["items"]] == [i["item_id"] for i in s["feed"]["items"]]
    assert [i["score"] for i in again["after"]["items"]] == [i["score"] for i in s["feed"]["items"]]
    full_after = store.ranking(7, draft_id=d["draft_id"], side="after", limit=500)
    assert [i["item_id"] for i in full_after["items"]] == s["feed"]["ranked_ids"] and again["will_save"] == []


def test_a_new_item_is_title_and_description_only_and_cannot_claim_kuairec_origin(store):
    # Review D6/D7: origin "kuairec" was accepted from the request; video_url and file were dropped silently.
    d = store.new_draft(7, [{"op": "add_item", "item": {"title": "Spoof", "description": "d", "origin": "kuairec"}}], source="manual")
    assert d["changes"][0]["item"]["origin"] == "added by you"
    for bad in ({"video_url": "http://x"}, {"file": "a.mp4"}, {"media": {"kind": "video"}}):
        with pytest.raises(F.FeedError, match="title and a description only"):
            store.new_draft(7, [{"op": "add_item", "item": {"title": "T", **bad}}], source="manual")
