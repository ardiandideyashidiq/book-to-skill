import json

from tools.prepare_evidence import prepare
from tools.survey_sources import apply_reviews, survey
from tools.validate_research_skill import main, validate_research_skill


def build_valid_skill(tmp_path):
    source_path = tmp_path / "source.md"
    source_path.write_text("# Contents\nChapter I\n# Chapter I\nRule A applies.\nException B holds.\n")
    catalog = survey([source_path], tmp_path / "survey")
    source = catalog["sources"][0]
    apply_reviews(catalog, {"reviews": [{
        "source_id": source["id"], "sha256": source["sha256"],
        "status": "body-verified", "decision": "selected", "reviewer": "fixture",
        "reason": "Covers Rule A and Exception B",
        "contents_or_heading_spans": [{"start_line": 1, "end_line": 2}],
        "body_spans": [{"start_line": 3, "end_line": 5}],
    }]})
    selection = {
        "coverage": {"mode": "full"},
        "sections": [{"id": "E01", "chapter": "01", "source_id": source["id"],
                      "start_line": 3, "end_line": 5}],
    }
    evidence_dir = tmp_path / "evidence"
    prepare(catalog, selection, evidence_dir)

    skill_dir = tmp_path / "skill"
    (skill_dir / "chapters").mkdir(parents=True)
    (skill_dir / "sources").mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: legal-sample\ndescription: Test skill\n---\n"
        "- Use when analyzing Rule A -> [ch01-rule-a.md](chapters/ch01-rule-a.md)\n"
    )
    (skill_dir / "chapters" / "ch01-rule-a.md").write_text(
        "# Rule A\n\nRule A applies (C01.1) with Exception B (C01.2).\n"
    )
    (skill_dir / "sources" / "claims.json").write_text(json.dumps({
        "version": 1,
        "claims": [
            {
                "id": "C01.1", "text": "Rule A applies.", "kind": "author_position",
                "chapter": "01", "review_status": "pending",
                "evidence": [{"source_id": source["id"], "section_id": "E01",
                              "start_line": 4, "end_line": 4}],
            },
            {
                "id": "C01.2", "text": "Exception B holds.", "kind": "author_position",
                "chapter": "01", "review_status": "pending",
                "evidence": [{"source_id": source["id"], "section_id": "E01",
                              "start_line": 5, "end_line": 5}],
            },
        ],
    }))
    catalog_path = tmp_path / "survey" / "catalog.json"
    catalog_path.write_text(json.dumps(catalog))
    return source_path, catalog, catalog_path, evidence_dir, skill_dir


def test_valid_research_skill_passes_without_claiming_semantic_review(tmp_path):
    _, catalog, _, evidence_dir, skill_dir = build_valid_skill(tmp_path)
    result = validate_research_skill(skill_dir, catalog, evidence_dir)
    assert result["passed"] is True
    assert result["checks"]["security_scan"] == "passed"
    assert result["checks"]["coverage"] == "passed"
    assert result["checks"]["evidence_integrity"] == "passed"
    assert result["checks"]["links_and_routing"] == "passed"
    assert result["checks"]["claims"] == "passed"
    assert result["checks"]["semantic_review"] == "not-performed-by-validator"


def test_validator_catches_broken_route_and_undefined_claim(tmp_path):
    _, catalog, _, evidence_dir, skill_dir = build_valid_skill(tmp_path)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: legal-sample\ndescription: Test skill\n---\n"
        "- Broken -> [missing.md](chapters/missing.md)\n"
    )
    (skill_dir / "chapters" / "ch01-rule-a.md").write_text(
        "# Rule A\n\nSee C01.9.\n"
    )
    result = validate_research_skill(skill_dir, catalog, evidence_dir)
    assert result["passed"] is False
    categories = {f["category"] for f in result["findings"]}
    assert "links_and_routing" in categories
    assert "claims" in categories


def test_validator_catches_tampered_source_and_out_of_bounds_claim(tmp_path):
    source_path, catalog, _, evidence_dir, skill_dir = build_valid_skill(tmp_path)
    claims_path = skill_dir / "sources" / "claims.json"
    claims = json.loads(claims_path.read_text())
    claims["claims"][0]["evidence"][0]["start_line"] = 1
    claims_path.write_text(json.dumps(claims))
    source_path.write_text("tampered\n")
    result = validate_research_skill(skill_dir, catalog, evidence_dir)
    assert result["passed"] is False
    assert result["checks"]["evidence_integrity"] == "failed"
    assert result["checks"]["claims"] == "failed"


def test_cli_json_exit_codes(tmp_path, capsys):
    _, _, catalog_path, evidence_dir, skill_dir = build_valid_skill(tmp_path)
    code = main([str(skill_dir), "--catalog", str(catalog_path),
                 "--evidence", str(evidence_dir), "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["checks"]["semantic_review"] == "not-performed-by-validator"
    assert payload["summary"]["provenance_present"] is False


def test_grounding_integration_and_supporting_file_routing(tmp_path, capsys):
    _, catalog, catalog_path, evidence_dir, skill_dir = build_valid_skill(tmp_path)
    evidence = json.loads((evidence_dir / "evidence.json").read_text())
    grounding_path = evidence_dir / "grounding.json"
    grounding_path.write_text(json.dumps({
        "chapters": evidence["chapters"],
        "claims": [{"id": "g01", "chapter": "01", "claim": "Rule A", "terms": ["Rule A"]}],
    }))

    # Unrouted patterns.md must be flagged under links_and_routing
    (skill_dir / "patterns.md").write_text("# Patterns\n- Pattern 1\n")
    (skill_dir / "provenance.json").write_text("{}")
    fail_res = validate_research_skill(
        skill_dir, catalog, evidence_dir, grounding_path=grounding_path,
    )
    assert fail_res["passed"] is False
    assert fail_res["checks"]["links_and_routing"] == "failed"
    assert fail_res["checks"]["grounding"] == "passed"
    assert fail_res["summary"]["provenance_present"] is True

    # Route patterns.md in SKILL.md and introduce an ungrounded term in grounding.json
    (skill_dir / "SKILL.md").write_text(
        "---\nname: legal-sample\ndescription: Test skill\n---\n"
        "- Use when analyzing Rule A -> [ch01-rule-a.md](chapters/ch01-rule-a.md)\n"
        "- Decision patterns -> [patterns.md](patterns.md)\n"
    )
    grounding_path.write_text(json.dumps({
        "chapters": evidence["chapters"],
        "claims": [{"id": "g01", "chapter": "01", "claim": "Missing", "terms": ["Phantom Term"]}],
    }))
    code = main([
        str(skill_dir), "--catalog", str(catalog_path),
        "--evidence", str(evidence_dir), "--grounding", str(grounding_path), "--json",
    ])
    assert code == 1
    out = json.loads(capsys.readouterr().out)
    assert out["checks"]["links_and_routing"] == "passed"
    assert out["checks"]["grounding"] == "failed"


def test_alphanumeric_claim_ref_checked(tmp_path):
    _, catalog, _, evidence_dir, skill_dir = build_valid_skill(tmp_path)
    (skill_dir / "chapters" / "ch01-rule-a.md").write_text(
        "# Rule A\n\nSee C01.9b.\n"
    )
    res = validate_research_skill(skill_dir, catalog, evidence_dir)
    assert res["passed"] is False
    assert any(
        f["category"] == "claims" and "C01.9b" in f["message"]
        for f in res["findings"]
    )
