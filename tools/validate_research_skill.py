#!/usr/bin/env python3
"""Validate a generated research skill against its catalog, evidence, and claim manifest."""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys
from urllib.parse import unquote

if __name__ == "__main__":
    sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.ground_check import GroundingError, ground_skill  # noqa: E402
from tools.prepare_evidence import require_coverage, snapshot_lines  # noqa: E402
from tools.research_common import (  # noqa: E402
    VERSION, digest, emit, load_json, reject_symlinks, source_bytes,
)
from tools.scan_generated_skill import (  # noqa: E402
    ScanError, _collect_skill_files, scan_generated_skill,
)
from tools.survey_sources import counts  # noqa: E402

CLAIM_KINDS = frozenset({
    "author_position",
    "secondary_citation",
    "book_account_of_law",
    "generator_synthesis",
    "methodological_recommendation",
    "external_verified_claim",
})
REVIEW_STATUSES = frozenset({"pending", "human-verified", "rejected"})
CLAIM_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
CLAIM_REF_PATTERN = re.compile(r"\bC\d{2,}\.\d+[A-Za-z]?\b")
CHAPTER_NUM_PATTERN = re.compile(r"^ch(\d{2,})\b", re.IGNORECASE)
MD_LINK_PATTERN = re.compile(r"(?<!!)\[[^\]]*\]\(([^)]+)\)")
SKIP_SCHEMES = ("http://", "https://", "mailto:")


def _finding(category: str, path: str, message: str, line: int = 0) -> dict:
    return {"category": category, "path": path, "line": line, "message": message}


def _clean_link_target(raw: str) -> str:
    target = raw.strip()
    if target.startswith("<") and ">" in target:
        return target[1:target.index(">")].strip()
    return target.split()[0] if target else ""


def _check_coverage(catalog: dict, evidence: dict) -> tuple[list[dict], dict]:
    actual = counts(catalog["sources"])
    findings: list[dict] = []
    try:
        require_coverage(catalog, evidence.get("coverage", {}))
    except ValueError as exc:
        findings.append(_finding("coverage", "evidence.json", str(exc)))
    recorded = evidence.get("survey_counts")
    if recorded != actual:
        findings.append(_finding(
            "coverage", "evidence.json",
            "survey counts in evidence.json do not match the current catalog",
        ))
    return findings, actual


def _check_evidence_integrity(
    catalog: dict, evidence: dict, evidence_dir: Path,
) -> list[dict]:
    findings: list[dict] = []
    full_text_path = evidence_dir / "full_text.txt"
    full_bytes = source_bytes(full_text_path)
    if digest(full_bytes) != evidence.get("full_text_sha256"):
        findings.append(_finding(
            "evidence_integrity", "full_text.txt",
            "full_text.txt hash does not match evidence.json",
        ))
        return findings
    full_lines = full_bytes.decode("utf-8").splitlines()
    cat_sources = {s["id"]: s for s in catalog["sources"]}
    ev_sources = evidence.get("sources") or {}

    for sid, meta in ev_sources.items():
        source = cat_sources.get(sid)
        if source is None:
            findings.append(_finding("evidence_integrity", "evidence.json",
                                     f"evidence source missing from catalog: {sid}"))
            continue
        if (source.get("sha256") != meta.get("sha256")
                or source.get("snapshot_sha256") != meta.get("snapshot_sha256")):
            findings.append(_finding("evidence_integrity", sid,
                                     "source or snapshot fingerprint differs from catalog"))
            continue
        if (source.get("inventory_status") != "readable"
                or source.get("review", {}).get("status") != "body-verified"
                or source.get("review", {}).get("decision") != "selected"):
            findings.append(_finding("evidence_integrity", sid,
                                     "source is not readable, body-verified, and selected"))
            continue
        try:
            snapshot_lines(source)
        except (OSError, ValueError) as exc:
            findings.append(_finding("evidence_integrity", sid, str(exc)))

    for eid, section in (evidence.get("sections") or {}).items():
        sid = section.get("source_id")
        source = cat_sources.get(sid)
        if source is None:
            findings.append(_finding("evidence_integrity", eid,
                                     f"section references unknown source: {sid}"))
            continue
        fs, fe = section.get("full_start_line"), section.get("full_end_line")
        if (type(fs) is not int or type(fe) is not int
                or not 1 <= fs <= fe <= len(full_lines)):
            findings.append(_finding("evidence_integrity", eid,
                                     f"invalid full_text span: {fs}..{fe}"))
            continue
        actual_hash = digest(("\n".join(full_lines[fs - 1:fe]) + "\n").encode())
        if actual_hash != section.get("slice_sha256"):
            findings.append(_finding("evidence_integrity", eid,
                                     "full_text slice hash does not match evidence.json"))
        start, end = section.get("start_line"), section.get("end_line")
        inspected = source.get("review", {}).get("body_spans", [])
        if (type(start) is not int or type(end) is not int
                or not any(s["start_line"] <= start <= end <= s["end_line"]
                           for s in inspected)):
            findings.append(_finding("evidence_integrity", eid,
                                     "evidence slice exceeds inspected body spans"))
    return findings


def _check_links_and_routing(skill_dir: Path, md_files: list[Path]) -> tuple[list[dict], int]:
    root = skill_dir.resolve()
    findings: list[dict] = []
    links_checked = 0
    skill_md_targets: set[Path] = set()

    for md_path in md_files:
        rel = md_path.relative_to(root).as_posix()
        text = md_path.read_text(encoding="utf-8-sig")
        for line_no, line in enumerate(text.splitlines(), start=1):
            for match in MD_LINK_PATTERN.finditer(line):
                target = _clean_link_target(match.group(1))
                if not target or target.startswith("#") or target.lower().startswith(SKIP_SCHEMES):
                    continue
                links_checked += 1
                raw_path = unquote(target.split("#", 1)[0])
                if not raw_path:
                    continue
                if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", raw_path) or Path(raw_path).is_absolute():
                    findings.append(_finding(
                        "links_and_routing", rel,
                        f"disallowed absolute or scheme-prefixed link target: {target}",
                        line_no,
                    ))
                    continue
                candidate = (md_path.parent / raw_path)
                try:
                    resolved = reject_symlinks(candidate)
                    resolved.relative_to(root)
                except ValueError:
                    findings.append(_finding(
                        "links_and_routing", rel,
                        f"link escapes skill directory or uses a symlink: {target}",
                        line_no,
                    ))
                    continue
                if not resolved.is_file():
                    findings.append(_finding(
                        "links_and_routing", rel,
                        f"broken local link target: {target}",
                        line_no,
                    ))
                    continue
                if rel == "SKILL.md":
                    skill_md_targets.add(resolved)

    chapters_dir = root / "chapters"
    if chapters_dir.is_dir():
        for chapter in sorted(chapters_dir.glob("*.md")):
            if chapter.resolve() not in skill_md_targets:
                findings.append(_finding(
                    "links_and_routing", "SKILL.md",
                    f"missing direct route link to {chapter.relative_to(root).as_posix()}",
                ))
    for support_name in ("glossary.md", "patterns.md", "cheatsheet.md"):
        support_path = root / support_name
        if support_path.is_file() and support_path.resolve() not in skill_md_targets:
            findings.append(_finding(
                "links_and_routing", "SKILL.md",
                f"missing direct route link to {support_name}",
            ))
    return findings, links_checked


def _check_claims(
    skill_dir: Path, evidence: dict, md_files: list[Path],
) -> tuple[list[dict], int]:
    root = skill_dir.resolve()
    claims_path = root / "sources" / "claims.json"
    if not claims_path.is_file():
        return [_finding("claims", "sources/claims.json", "missing claims manifest")], 0
    try:
        manifest = load_json(claims_path)
    except (OSError, ValueError) as exc:
        return [_finding("claims", "sources/claims.json", str(exc))], 0

    findings: list[dict] = []
    if manifest.get("version") != VERSION:
        findings.append(_finding("claims", "sources/claims.json",
                                 f"unsupported claims manifest version: {manifest.get('version')}"))
    claims = manifest.get("claims")
    if not isinstance(claims, list) or not claims:
        findings.append(_finding("claims", "sources/claims.json",
                                 "claims manifest must contain a nonempty claims list"))
        return findings, 0

    sections = evidence.get("sections") or {}
    defined_ids: set[str] = set()
    chapters_with_claims: set[str] = set()

    for idx, claim in enumerate(claims):
        label = f"claims[{idx}]"
        if not isinstance(claim, dict):
            findings.append(_finding("claims", "sources/claims.json", f"{label} must be an object"))
            continue
        cid = claim.get("id")
        if not isinstance(cid, str) or not CLAIM_ID_PATTERN.fullmatch(cid):
            findings.append(_finding("claims", "sources/claims.json",
                                     f"{label} has invalid id: {cid!r}"))
            continue
        if cid in defined_ids:
            findings.append(_finding("claims", "sources/claims.json", f"duplicate claim id: {cid}"))
        defined_ids.add(cid)

        if not isinstance(claim.get("text"), str) or not claim["text"].strip():
            findings.append(_finding("claims", "sources/claims.json", f"{cid}: empty claim text"))
        kind = claim.get("kind")
        if kind not in CLAIM_KINDS:
            findings.append(_finding("claims", "sources/claims.json",
                                     f"{cid}: invalid claim kind: {kind!r}"))
        chapter = claim.get("chapter")
        if not isinstance(chapter, str) or not re.fullmatch(r"\d{2,}", chapter):
            findings.append(_finding("claims", "sources/claims.json",
                                     f"{cid}: chapter must be a numeric string (e.g. '01')"))
        else:
            chapters_with_claims.add(chapter)

        status = claim.get("review_status")
        if status not in REVIEW_STATUSES:
            findings.append(_finding("claims", "sources/claims.json",
                                     f"{cid}: invalid review_status: {status!r}"))
        elif status == "rejected":
            findings.append(_finding("claims", "sources/claims.json",
                                     f"{cid}: rejected claim remains in manifest"))
        elif status == "human-verified" and not str(claim.get("reviewer") or "").strip():
            findings.append(_finding("claims", "sources/claims.json",
                                     f"{cid}: human-verified claim requires reviewer"))

        if kind == "external_verified_claim":
            ext = claim.get("external_evidence")
            if not isinstance(ext, list) or not ext or not all(
                isinstance(e, dict) and str(e.get("citation") or "").strip() for e in ext
            ):
                findings.append(_finding(
                    "claims", "sources/claims.json",
                    f"{cid}: external_verified_claim requires external_evidence with citation",
                ))
            continue

        ev_list = claim.get("evidence")
        if not isinstance(ev_list, list) or not ev_list:
            findings.append(_finding("claims", "sources/claims.json",
                                     f"{cid}: requires nonempty source evidence"))
            continue
        for ev in ev_list:
            if not isinstance(ev, dict):
                findings.append(_finding("claims", "sources/claims.json",
                                         f"{cid}: evidence entry must be an object"))
                continue
            section = sections.get(ev.get("section_id"))
            if section is None:
                findings.append(_finding(
                    "claims", "sources/claims.json",
                    f"{cid}: unknown evidence section_id: {ev.get('section_id')!r}",
                ))
                continue
            if ev.get("source_id") != section.get("source_id"):
                findings.append(_finding("claims", "sources/claims.json",
                                         f"{cid}: source_id does not match section"))
            if isinstance(chapter, str) and chapter != section.get("chapter"):
                findings.append(_finding("claims", "sources/claims.json",
                                         f"{cid}: claim chapter differs from evidence section"))
            s, e = ev.get("start_line"), ev.get("end_line")
            if (type(s) is not int or type(e) is not int
                    or not section["start_line"] <= s <= e <= section["end_line"]):
                findings.append(_finding(
                    "claims", "sources/claims.json",
                    f"{cid}: evidence lines {s}..{e} outside section bounds "
                    f"{section['start_line']}..{section['end_line']}",
                ))

    for md_path in md_files:
        rel = md_path.relative_to(root).as_posix()
        if rel.startswith("chapters/"):
            match = CHAPTER_NUM_PATTERN.match(md_path.name)
            if match and match.group(1) not in chapters_with_claims:
                findings.append(_finding(
                    "claims", rel,
                    f"chapter {match.group(1)} has no entries in sources/claims.json",
                ))
            text = md_path.read_text(encoding="utf-8-sig")
            for line_no, line in enumerate(text.splitlines(), start=1):
                for ref in CLAIM_REF_PATTERN.findall(line):
                    if ref not in defined_ids:
                        findings.append(_finding(
                            "claims", rel,
                            f"undefined claim reference: {ref}",
                            line_no,
                        ))
    return findings, len(claims)


def validate_research_skill(
    skill_dir: Path,
    catalog: dict,
    evidence_dir: Path,
    *,
    grounding_path: Path | None = None,
) -> dict:
    """Run all deterministic checks on a generated research skill."""
    skill_dir = reject_symlinks(skill_dir)
    evidence_dir = reject_symlinks(evidence_dir)
    evidence = load_json(evidence_dir / "evidence.json")
    md_files = _collect_skill_files(skill_dir, all_markdown=True)

    scan_findings = [
        _finding("security_scan", item.path, f"[{item.rule_id}] {item.message}", item.line)
        for item in scan_generated_skill(skill_dir, all_markdown=True)
    ]
    coverage_findings, actual_counts = _check_coverage(catalog, evidence)
    evidence_findings = _check_evidence_integrity(catalog, evidence, evidence_dir)
    link_findings, links_checked = _check_links_and_routing(skill_dir, md_files)
    claim_findings, claims_checked = _check_claims(skill_dir, evidence, md_files)

    grounding_findings: list[dict] = []
    if grounding_path is not None:
        safe_grounding = reject_symlinks(grounding_path)
        for item in ground_skill(skill_dir, evidence_dir / "full_text.txt", safe_grounding):
            grounding_findings.append(
                _finding("grounding", item.path, item.message, item.line)
            )

    findings = (
        scan_findings
        + coverage_findings
        + evidence_findings
        + link_findings
        + claim_findings
        + grounding_findings
    )
    checks = {
        "security_scan": "passed" if not scan_findings else "failed",
        "coverage": "passed" if not coverage_findings else "failed",
        "evidence_integrity": "passed" if not evidence_findings else "failed",
        "links_and_routing": "passed" if not link_findings else "failed",
        "claims": "passed" if not claim_findings else "failed",
        "semantic_review": "not-performed-by-validator",
    }
    if grounding_path is not None:
        checks["grounding"] = "passed" if not grounding_findings else "failed"

    return {
        "passed": not findings,
        "checks": checks,
        "findings": findings,
        "summary": {
            "claims_checked": claims_checked,
            "links_checked": links_checked,
            "catalog_counts": actual_counts,
            "provenance_present": (skill_dir / "provenance.json").is_file(),
        },
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("skill_dir", type=Path, help="Generated research skill directory")
    parser.add_argument("--catalog", required=True, type=Path, help="Private survey catalog.json")
    parser.add_argument("--evidence", required=True, type=Path, help="Prepared evidence directory")
    parser.add_argument(
        "--grounding",
        type=Path,
        default=None,
        help="Optional grounding.json manifest to run ground_check in the same gate",
    )
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON result")
    args = parser.parse_args(argv)
    try:
        result = validate_research_skill(
            args.skill_dir,
            load_json(args.catalog),
            args.evidence,
            grounding_path=args.grounding,
        )
    except (OSError, ValueError, KeyError, TypeError, ScanError, GroundingError) as exc:
        if args.json:
            emit({"error": str(exc)})
        else:
            print(f"ERROR research validation incomplete: {exc}", file=sys.stderr)
        return 2

    if args.json:
        emit(result)
    elif result["passed"]:
        print("Research validation passed (deterministic checks only; "
              "semantic review: not-performed-by-validator).")
    else:
        print(f"Research validation found {len(result['findings'])} finding(s):")
        for item in result["findings"]:
            loc = f"{item['path']}:{item['line']}" if item["line"] else item["path"]
            print(f"  ERROR [{item['category']}] {loc} {item['message']}")
        print("Semantic review: not-performed-by-validator.")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
