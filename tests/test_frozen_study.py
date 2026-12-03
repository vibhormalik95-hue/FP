"""Check the retained Experiment 1 evidence and asset hashes."""
import shutil

from scripts.verify_frozen import check


def test_frozen_study_and_inputs_match():
    result = check()
    assert result["problems"] == []
    assert result["study_files"] == 1


def test_tampered_summary_is_rejected(tmp_path):
    shutil.copytree("study", tmp_path / "study")
    target = tmp_path / "study/e1/combined-summary.json"
    target.write_bytes(target.read_bytes() + b" ")
    assert "hash differs: study/e1/combined-summary.json" in check(tmp_path)["problems"]
