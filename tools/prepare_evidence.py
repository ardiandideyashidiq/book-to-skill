#!/usr/bin/env python3
"""Prepare fingerprint-bound, sanitized source slices with reconstructable locators."""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.research_common import (  # noqa: E402
    VERSION, checked_span, digest, emit, load_json, private_dir,
    source_bytes, write_json, write_private,
)
from tools.survey_sources import counts  # noqa: E402

IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def snapshot_lines(source: dict) -> list[str]:
    if digest(source_bytes(Path(source["path"]))) != source["sha256"]:
        raise ValueError(f"source changed: {source['id']}; resurvey required")
    data = source_bytes(Path(source["snapshot"]))
    if digest(data) != source["snapshot_sha256"]:
        raise ValueError(f"snapshot changed: {source['id']}; resurvey required")
    lines = data.decode("utf-8").splitlines()
    if len(lines) != source["line_count"]:
        raise ValueError("snapshot line count mismatch")
    return lines


def require_coverage(catalog: dict, coverage: dict) -> None:
    current = counts(catalog["sources"])
    if coverage.get("mode") == "full":
        if current["pending"] or current["readable"] != current["inventoried"]:
            raise ValueError("full coverage requires all active contents inspected and readable")
    elif coverage.get("mode") == "partial":
        if not coverage.get("approved_by") or not coverage.get("reason"):
            raise ValueError("partial coverage requires explicit approval attribution and reason")
    else:
        raise ValueError("coverage mode must be full or explicitly approved partial")


def prepare(catalog: dict, selection: dict, output: Path) -> dict:
    sources = {s["id"]: s for s in catalog["sources"]}
    if len(sources) != len(catalog["sources"]):
        raise ValueError("duplicate catalog source IDs")
    require_coverage(catalog, selection.get("coverage", {}))
    sections = selection.get("sections")
    if not isinstance(sections, list) or not sections:
        raise ValueError("nonempty sections required")
    text_lines, evidence, chapters, used = [], {}, {}, {}
    for section in sections:
        eid, chapter = section["id"], section["chapter"]
        if not isinstance(eid, str) or not IDENTIFIER.fullmatch(eid) or eid in evidence:
            raise ValueError("section IDs must be unique safe identifiers")
        if not isinstance(chapter, str) or not re.fullmatch(r"\d{2,}", chapter) or chapter in chapters:
            raise ValueError("one unique numeric chapter per source slice required")
        source = sources[section["source_id"]]
        if (source["inventory_status"] != "readable"
                or source["review"]["status"] != "body-verified"
                or source["review"]["decision"] != "selected"):
            raise ValueError("evidence requires selected body-verified source")
        lines = snapshot_lines(source)
        start, end = checked_span(section, len(lines))
        inspected = source["review"].get("body_spans", [])
        if not any(s["start_line"] <= start <= end <= s["end_line"] for s in inspected):
            raise ValueError("evidence slice exceeds inspected body span; record further reading")
        text_lines.append(f"===== SOURCE {source['id']} SECTION {eid} =====")
        full_start = len(text_lines) + 1
        text_lines.extend(lines[start - 1:end])
        full_end = len(text_lines)
        evidence[eid] = {
            "source_id": source["id"], "chapter": chapter,
            "start_line": start, "end_line": end,
            "full_start_line": full_start, "full_end_line": full_end,
            "locator_kind": source["locator_kind"],
            "slice_sha256": digest(("\n".join(lines[start - 1:end]) + "\n").encode()),
        }
        chapters[chapter] = {"start": full_start, "end": full_end, "title": section.get("title", eid)}
        used[source["id"]] = source
    text = "\n".join(text_lines) + "\n"
    # Do not write into the corpus or over the survey cache.
    output = output.expanduser().absolute()
    for source in sources.values():
        path = Path(source["path"])
        if path == output or output in path.parents:
            raise ValueError("evidence output contains source files")
        if source.get("snapshot") and output == Path(source["snapshot"]).parent.parent:
            raise ValueError("evidence output must differ from survey workdir")
    output = private_dir(output)
    manifest = {
        "version": VERSION, "coverage": selection["coverage"], "survey_counts": counts(catalog["sources"]),
        "sections": evidence,
        "sources": {sid: {key: value for key, value in source.items()
                         if key in ("id", "path", "sha256", "snapshot_sha256", "locator_kind")}
                    for sid, source in used.items()},
        "full_text_sha256": digest(text.encode()), "chapters": chapters,
        "selection": selection,
    }
    write_private(output / "full_text.txt", text)
    write_json(output / "evidence.json", manifest)
    write_json(output / "metadata.json", {
        "workdir": str(output), "extraction_mode": "text",
        "sources": [{"filename": Path(s["path"]).name, "source_file": s["path"], "sha256": s["sha256"]}
                    for s in used.values()],
    })
    return manifest


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--selection", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = prepare(load_json(args.catalog), load_json(args.selection), args.output)
        emit({"evidence": str(args.output / "evidence.json"), "sections": len(result["sections"])})
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        emit({"error": str(exc)})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
