"""Contract regressions, not measurements of agent compliance."""

import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]


def test_profile_is_loaded_before_mode_routing():
    skill = (ROOT / "SKILL.md").read_text()
    modes = skill.index("## Modes of Operation")
    local = skill.index("### 1. Full Conversion")
    assert "references/legal-academic.md" in skill[modes:local]
    assert "skip the" in skill[skill.index("## Step 1.5"):skill.index("## Step 2 —")]
    assert "full-inventory contents survey" in skill


def test_legal_fixture_routes_resolve_and_hold_distinct_evidence():
    root = ROOT / "evals/fixtures/legal-academic/after"
    entry = (root / "SKILL.md").read_text()
    links = re.findall(r"\]\((chapters/[^)]+)\)", entry)
    assert len(links) == 2
    payloads = [(root / link).read_text() for link in links]
    assert all("Evidence:" in payload for payload in payloads)
    assert "Exception:" in payloads[0]
    assert "distinct position" in payloads[1]
    assert "Exception:" not in entry
    assert "Use when" in entry


def test_generation_does_not_license_core_only_answers():
    generation = (ROOT / "GENERATION.md").read_text()
    assert "topic not covered in Core Frameworks" not in generation
    assert "even when the topic appears in Core Frameworks" in generation
    assert "For comparisons, consult each" in generation
    assert "Step 9.5b to every affected chapter" in generation


def test_eval_manifest_does_not_claim_live_results():
    manifest = json.loads((ROOT / "evals/legal-academic.json").read_text())
    assert manifest["status"] == "planned-live-evaluation"
    assert len(manifest["evals"]) == 3
    for case in manifest["evals"]:
        assert case["assertions"]
        for filename in case.get("files", []):
            assert (ROOT / filename).is_file()


def test_legal_profile_wires_deterministic_helpers_and_fail_closed_gate():
    profile = (ROOT / "references/legal-academic.md").read_text()
    generation = (ROOT / "GENERATION.md").read_text()
    assert "tools/survey_sources.py" in profile
    assert "tools/prepare_evidence.py" in profile
    assert "tools/validate_research_skill.py" in profile
    assert "tools/write_skill_provenance.py" in profile
    assert "--grounding" in profile
    assert "sources/claims.json" in profile
    assert "semantic_review: not-performed-by-validator" in profile
    assert "tools/validate_research_skill.py" in generation
    assert "tools/write_skill_provenance.py" in generation
    assert "--grounding" in generation
    assert "Do not clean up or report success if `validate_research_skill.py` exits non-zero." in generation
