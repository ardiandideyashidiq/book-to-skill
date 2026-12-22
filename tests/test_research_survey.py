"""Behavioral tests for corpus completeness, resume, and explicit review."""
from pathlib import Path

import pytest

from tools.research_common import load_json
from tools.survey_sources import apply_reviews, survey


def receipt(source, **changes):
    result = {
        "source_id": source["id"], "sha256": source["sha256"],
        "status": "body-verified", "decision": "selected",
        "reviewer": "fixture-reviewer", "reason": "body supports the task",
        "contents_or_heading_spans": [{"start_line": 1, "end_line": 2}],
        "body_spans": [{"start_line": 3, "end_line": 4}],
    }
    result.update(changes)
    return result


def test_inventory_and_late_contents_do_not_depend_on_filename(tmp_path):
    corpus = tmp_path / "books"
    corpus.mkdir()
    text = "\n" * 160 + "# DAFTAR ISI\nBAB I .... 3\nBAB II .... 5\n# BAB I\nBody\n"
    (corpus / "gardening.md").write_text(text)
    (corpus / "research.md").write_text("# Different subject\nNothing relevant\n")
    (corpus / "broken.md").write_bytes(b"\xff")
    result = survey([corpus], tmp_path / "work", packet_chars=512)
    assert result["counts"]["inventoried"] == 3
    assert result["counts"]["contents_reviewed"] == 0
    assert result["counts"]["pending"] == 3
    source = next(s for s in result["sources"] if s["path"].endswith("gardening.md"))
    assert source["structure"]["contents"][0]["start_line"] == 161
    assert any(s["inventory_status"] == "unreadable" for s in result["sources"])
    packet_text = "".join(Path(p).read_text() for p in result["packets"])
    assert "DAFTAR ISI" in packet_text
    assert all(len(Path(p).read_text()) <= 512 for p in result["packets"])


def test_review_resume_change_removal_and_identical_copy(tmp_path):
    corpus = tmp_path / "books"
    corpus.mkdir()
    a, b = corpus / "a.md", corpus / "b.md"
    a.write_text("# Contents\nChapter I\n# Chapter I\nBody\n")
    b.write_bytes(a.read_bytes())
    work = tmp_path / "work"
    result = survey([corpus], work)
    assert len(result["identical_copies"]) == 1
    from tools.research_common import write_json
    apply_reviews(result, {"reviews": [receipt(result["sources"][0])]})
    write_json(work / "catalog.json", result)
    cached = survey([corpus], work)
    assert cached["counts"]["body_verified"] == 1
    assert all(s["cache_reused"] for s in cached["sources"])
    a.write_text("# Contents\nChapter I\n# Chapter I\nChanged body\n")
    b.unlink()
    changed = survey([corpus], work)
    assert changed["counts"]["inventoried"] == 1
    assert changed["counts"]["body_verified"] == 0
    assert any(s["inventory_status"] == "removed" for s in changed["sources"])
    with pytest.raises(ValueError, match="stale"):
        apply_reviews(changed, {"reviews": [receipt(result["sources"][0])]})


def test_no_selection_from_detection_or_without_body_read(tmp_path):
    path = tmp_path / "a.md"
    path.write_text("# Contents\nChapter I\n# Chapter I\nBody\n")
    result = survey([path], tmp_path / "work")
    with pytest.raises(ValueError, match="body verification"):
        apply_reviews(result, {"reviews": [
            receipt(result["sources"][0], status="contents-inspected", body_spans=[])
        ]})
    with pytest.raises(ValueError, match="span"):
        apply_reviews(result, {"reviews": [
            receipt(result["sources"][0], body_spans=[{"start_line": 3, "end_line": 99}])
        ]})


def test_snapshot_sanitized_and_cache_repaired(tmp_path):
    source = tmp_path / "a.md"
    source.write_text("# BAB I\nZero\u200bwidth\n")
    result = survey([source], tmp_path / "work")
    snapshot = Path(result["sources"][0]["snapshot"])
    assert snapshot.read_text() == "# BAB I\nZerowidth\n"
    snapshot.unlink()
    result = survey([source], tmp_path / "work")
    assert result["sources"][0]["inventory_status"] == "readable"
    assert not result["sources"][0]["cache_reused"]
    assert load_json(tmp_path / "work/catalog.json")["counts"]["pending"] == 1


def test_symlink_source_visible_as_unreadable(tmp_path):
    corpus = tmp_path / "books"
    corpus.mkdir()
    source = tmp_path / "outside.md"
    source.write_text("outside")
    (corpus / "linked.md").symlink_to(source)
    result = survey([corpus], tmp_path / "work")
    assert result["counts"]["inventoried"] == 1
    assert result["sources"][0]["inventory_status"] == "unreadable"


def test_detects_inline_bold_ocr_toc_and_non_markdown_headings(tmp_path):
    source = tmp_path / "ocr.md"
    source.write_text(
        "**KATA PENGANTAR** **DAFTAR ISi** v\n"
        "**BAB V**\n"
        "**C. Jenis Pendekatan**\n"
        "Body text explaining statute approach.\n"
    )
    result = survey([source], tmp_path / "work")
    structure = result["sources"][0]["structure"]
    assert structure["status"] == "toc-candidate"
    assert structure["contents"][0]["start_line"] == 1
    assert structure["headings"] == [2, 3]
