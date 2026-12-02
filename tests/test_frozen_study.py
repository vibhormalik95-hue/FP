"""The frozen study files match their manifest (82 byte-identical, 4 redacted copies tied to the frozen hashes) and hold
the reported Experiment 1 means."""
from scripts.verify_frozen import check


def test_frozen_study_and_inputs_match():
    r = check()
    assert r["problems"] == []
    assert r["study_files"] == 86
    assert r["redacted"] == 4


def test_redacted_copy_must_match_its_entry(tmp_path):
    import shutil
    shutil.copytree("study", tmp_path / "study")
    shutil.copytree("scripts", tmp_path / "scripts")
    target = tmp_path / "study/e3/eval-set/README.md"
    target.write_bytes(target.read_bytes() + b"x")
    assert any("redacted copy" in p for p in check(tmp_path)["problems"])


def test_redaction_entry_must_name_the_frozen_hash(tmp_path):
    import json
    import shutil
    shutil.copytree("study", tmp_path / "study")
    shutil.copytree("scripts", tmp_path / "scripts")
    f = tmp_path / "study/REDACTIONS.json"
    d = json.loads(f.read_text(encoding="utf-8"))
    d["files"]["study/e3/eval-set/README.md"]["original_sha256"] = "0" * 64
    f.write_text(json.dumps(d), encoding="utf-8")
    assert any("does not name the frozen hash" in p for p in check(tmp_path)["problems"])
