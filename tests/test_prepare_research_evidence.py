import pytest

from tools.prepare_evidence import prepare
from tools.survey_sources import apply_reviews, survey


def sample(tmp_path):
    path = tmp_path / "book.md"
    path.write_text("# Contents\nChapter I\n# Chapter I\nAn\u200b exception\nFinal line\n")
    catalog = survey([path], tmp_path / "survey")
    source = catalog["sources"][0]
    apply_reviews(catalog, {"reviews": [{
        "source_id": source["id"], "sha256": source["sha256"],
        "status": "body-verified", "decision": "selected", "reviewer": "fixture",
        "reason": "Relevant exception", "contents_or_heading_spans": [
            {"start_line": 1, "end_line": 2}
        ], "body_spans": [{"start_line": 3, "end_line": 5}],
    }]})
    selection = {
        "coverage": {"mode": "full"},
        "sections": [{"id": "E01", "chapter": "01", "source_id": source["id"],
                      "start_line": 3, "end_line": 5}],
    }
    return path, catalog, selection


def test_sanitized_offsets_and_reconstruction(tmp_path):
    _, catalog, selection = sample(tmp_path)
    output = tmp_path / "evidence"
    result = prepare(catalog, selection, output)
    text = (output / "full_text.txt").read_text().splitlines()
    span = result["sections"]["E01"]
    assert text[span["full_start_line"] - 1:span["full_end_line"]] == [
        "# Chapter I", "An exception", "Final line"
    ]
    assert span["start_line"] == 3
    (output / "full_text.txt").unlink()
    assert prepare(catalog, result["selection"], output) == result


def test_reject_changed_source_before_writing(tmp_path):
    path, catalog, selection = sample(tmp_path)
    path.write_text("Changed")
    with pytest.raises(ValueError, match="source changed"):
        prepare(catalog, selection, tmp_path / "evidence")
    assert not (tmp_path / "evidence").exists()


def test_refuse_uninspected_ranges_and_false_full_coverage(tmp_path):
    _, catalog, selection = sample(tmp_path)
    selection["sections"][0]["start_line"] = 1
    with pytest.raises(ValueError, match="inspected"):
        prepare(catalog, selection, tmp_path / "evidence")
    selection["sections"][0]["start_line"] = 3
    catalog["sources"].append({
        "id": "other", "path": str(tmp_path / "other.md"), "inventory_status": "unreadable",
        "review": {"status": "unread", "decision": "deferred"}
    })
    with pytest.raises(ValueError, match="full coverage"):
        prepare(catalog, selection, tmp_path / "evidence")
    selection["coverage"] = {"mode": "partial", "approved_by": "fixture-user",
                             "reason": "Approve this selected source only"}
    result = prepare(catalog, selection, tmp_path / "evidence")
    assert result["survey_counts"]["pending"] == 1
