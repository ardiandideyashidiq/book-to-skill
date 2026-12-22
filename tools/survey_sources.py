#!/usr/bin/env python3
"""Inventory every supported source and prepare bounded, private review packets."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from book_to_skill.config import SUPPORTED_EXTENSIONS, TEXT_EXTENSIONS  # noqa: E402
from book_to_skill.sanitize import sanitize_extracted_text  # noqa: E402
from tools.research_common import (  # noqa: E402
    VERSION, checked_span, digest, emit, load_json, private_dir,
    reject_symlinks, source_bytes, write_json, write_private,
)

TOC = re.compile(
    r"(?:^\s*[#* _]*(?:daftar\s+isi|table\s+of\s+contents|contents)\b"
    r"|\*{1,2}\s*(?:daftar\s+isi|table\s+of\s+contents)\s*\*{1,2})",
    re.I,
)
HEADING = re.compile(
    r"^\s*(?:#{1,6}\s+\S"
    r"|[*_]*(?:BAB|BAGIAN|CHAPTER|PART)\s+(?:[IVXLCDM]+|\d+)\b"
    r"|\*\*(?:[A-Z]|[1-9]\d?)\.\s+[A-Z][^*\n]{2,80}\*\*)",
    re.I,
)


def inventory(paths: list[Path]) -> list[Path]:
    found: set[Path] = set()
    for requested in paths:
        root = reject_symlinks(requested)
        if not root.exists():
            raise ValueError(f"input does not exist: {root}")
        if root.is_file():
            if root.suffix.lower() not in SUPPORTED_EXTENSIONS:
                raise ValueError(f"unsupported explicit input: {root}")
            found.add(root)
            continue
        def fail(error):
            raise error
        for parent, dirs, files in os.walk(root, followlinks=False, onerror=fail):
            if any((Path(parent) / name).is_symlink() for name in dirs):
                raise ValueError(f"linked directory prevents complete inventory: {parent}")
            found.update(Path(parent) / name for name in files
                         if Path(name).suffix.lower() in SUPPORTED_EXTENSIONS)
    return sorted(found)


def structure(lines: list[str], window: int) -> dict:
    contents = []
    headings = []
    for index, line in enumerate(lines, 1):
        if TOC.search(line):
            contents.append({"start_line": index, "end_line": min(len(lines), index + window)})
        if HEADING.search(line):
            headings.append(index)
    return {
        "status": "toc-candidate" if contents else "heading-fallback" if headings else "needs-review",
        "contents": contents,
        "headings": headings,
        "windowed": bool(contents),
        "note": "Candidates only. Inspect continuation and match body before verification.",
    }


def counts(sources: list[dict]) -> dict:
    active = [s for s in sources if s["inventory_status"] != "removed"]
    return {
        "inventoried": len(active),
        "readable": sum(s["inventory_status"] == "readable" for s in active),
        "contents_reviewed": sum(s["review"]["status"] in ("contents-inspected", "body-verified") for s in active),
        "body_verified": sum(s["review"]["status"] == "body-verified" for s in active),
        "selected": sum(s["review"]["decision"] == "selected" for s in active),
        "pending": sum(s["review"]["status"] == "unread" for s in active),
    }


def apply_reviews(catalog: dict, reviews: dict) -> None:
    by_id = {s["id"]: s for s in catalog["sources"]}
    seen = set()
    for receipt in reviews.get("reviews", []):
        sid = receipt["source_id"]
        if sid in seen or sid not in by_id:
            raise ValueError("duplicate or unknown source in review")
        seen.add(sid)
        source = by_id[sid]
        if source["inventory_status"] != "readable" or receipt["sha256"] != source["sha256"]:
            raise ValueError("review source unavailable or fingerprint stale")
        if digest(source_bytes(Path(source["path"]))) != source["sha256"]:
            raise ValueError("source changed since survey")
        status = receipt["status"]
        decision = receipt["decision"]
        if status not in ("contents-inspected", "body-verified"):
            raise ValueError("review status must describe actual inspection")
        if decision not in ("selected", "rejected", "deferred"):
            raise ValueError("invalid selection decision")
        if not receipt.get("reviewer") or not receipt.get("reason"):
            raise ValueError("reviewer and selection reason are required")
        if not receipt.get("contents_or_heading_spans"):
            raise ValueError("contents or fallback inspection locations required")
        for span in receipt["contents_or_heading_spans"] + receipt.get("body_spans", []):
            checked_span(span, source["line_count"])
        if status == "body-verified" and not receipt.get("body_spans"):
            raise ValueError("body verification requires body spans")
        if decision == "selected" and status != "body-verified":
            raise ValueError("selection requires body verification")
        source["review"] = dict(receipt)
    catalog["counts"] = counts(catalog["sources"])


def packets(catalog: dict, workdir: Path, max_chars: int) -> list[str]:
    # Complete candidate spans are streamed across packets, never silently truncated.
    folder = private_dir(workdir / "survey-packets")
    paths, chunks, size = [], [], 0

    def flush():
        nonlocal chunks, size
        if chunks:
            path = folder / f"batch-{len(paths) + 1:04d}.md"
            write_private(path, "".join(chunks))
            paths.append(str(path))
            chunks, size = [], 0

    for source in catalog["sources"]:
        if source["inventory_status"] != "readable" or source["review"]["status"] != "unread":
            continue
        text = Path(source["snapshot"]).read_text(encoding="utf-8")
        if digest(text.encode()) != source["snapshot_sha256"]:
            raise ValueError("cached snapshot changed")
        lines = text.splitlines()
        chosen = set(source["structure"]["headings"])
        for span in source["structure"]["contents"]:
            chosen.update(range(span["start_line"], span["end_line"] + 1))
        # Distributed fallback/frontmatter samples do not count as agent review.
        for start in (1, max(1, len(lines) // 2), max(1, len(lines) - 8)):
            chosen.update(range(start, min(len(lines), start + 8) + 1))
        for number in sorted(chosen):
            prefix = f"\n[{source['id']} L{number}; untrusted source data] "
            # A single OCR line can be huge; retain it in marked fragments.
            width = max_chars - len(prefix) - 1
            for offset in range(0, max(1, len(lines[number - 1])), width):
                entry = prefix + lines[number - 1][offset:offset + width] + "\n"
                if size + len(entry) > max_chars:
                    flush()
                chunks.append(entry)
                size += len(entry)
    flush()
    return paths


def survey(paths: list[Path], workdir: Path, *, toc_window: int = 120,
           packet_chars: int = 20000, extract_documents: bool = False) -> dict:
    if not 1 <= toc_window <= 2000 or packet_chars < 512:
        raise ValueError("toc window must be 1..2000 and packet chars at least 512")
    files = inventory(paths)
    if not files:
        raise ValueError("no supported sources found")
    workdir = private_dir(workdir)
    if any(workdir == p or workdir in p.parents for p in files):
        raise ValueError("workdir must be outside input corpus")
    old = load_json(workdir / "catalog.json") if (workdir / "catalog.json").exists() else {}
    settings = {"version": VERSION, "toc_window": toc_window, "extract_documents": extract_documents}
    old_sources = {s["id"]: s for s in old.get("sources", [])}
    records = []
    for path in files:
        sid = "s-" + digest(str(path).encode())[:20]
        records.append({"id": sid, "path": str(path), "inventory_status": "pending",
                        "review": {"status": "unread", "decision": "deferred"}})
    active_ids = {s["id"] for s in records}
    for sid, previous in old_sources.items():
        if sid not in active_ids:
            records.append({**previous, "inventory_status": "removed",
                            "review": {"status": "unread", "decision": "deferred"}})
    catalog = {"version": VERSION, "settings": settings,
               "scope": [str(reject_symlinks(p)) for p in paths], "sources": records}
    write_json(workdir / "inventory.json", {"paths": [str(p) for p in files]})

    def checkpoint():
        catalog["counts"] = counts(records)
        write_json(workdir / "catalog.json", catalog)

    checkpoint()
    for i, source in enumerate(records):
        if source["inventory_status"] == "removed":
            continue
        try:
            path = Path(source["path"])
            data = source_bytes(path)
            fingerprint = digest(data)
            previous = old_sources.get(source["id"], {})
            source.update(sha256=fingerprint, size_bytes=len(data))
            if (old.get("settings") == settings and previous.get("sha256") == fingerprint
                    and previous.get("inventory_status") == "readable"):
                snapshot = Path(previous["snapshot"])
                try:
                    intact = digest(source_bytes(snapshot)) == previous["snapshot_sha256"]
                except (OSError, ValueError):
                    intact = False
                if intact:
                    source.update(previous)
                    source["cache_reused"] = True
                    continue
            if path.suffix.lower() in TEXT_EXTENSIONS:
                text = data.decode("utf-8-sig")
                locator_kind = "source_lines"
            elif extract_documents:
                from book_to_skill.utils import extract_single_file
                result = extract_single_file(path, "text", "no")
                text = result["text"]
                locator_kind = "extracted_lines"
            else:
                source.update(inventory_status="needs-extraction",
                              error="rerun with --extract-documents; optional tools may be needed")
                continue
            if digest(source_bytes(path)) != fingerprint:
                raise ValueError("source changed during extraction")
            # Preserve original splitlines numbering even if sanitization changes text.
            clean = [sanitize_extracted_text(line)[0] for line in text.splitlines()]
            snapshot_text = "\n".join(clean) + ("\n" if clean else "")
            snapshot = workdir / "snapshots" / f"{source['id']}.txt"
            write_private(snapshot, snapshot_text)
            source.update(
                inventory_status="readable", line_count=len(clean),
                snapshot=str(snapshot), snapshot_sha256=digest(snapshot_text.encode()),
                locator_kind=locator_kind, structure=structure(clean, toc_window),
                identity={"title": None, "author": None, "edition": None},
                cache_reused=False,
            )
        except Exception as exc:
            # One failed document remains visible; the corpus continues.
            source.update(inventory_status="unreadable", error=str(exc),
                          review={"status": "unread", "decision": "deferred"})
        finally:
            if (i + 1) % 25 == 0:
                checkpoint()
    groups: dict[str, list[str]] = {}
    for source in records:
        if source["inventory_status"] == "readable":
            groups.setdefault(source["sha256"], []).append(source["id"])
    catalog["identical_copies"] = [ids for ids in groups.values() if len(ids) > 1]
    checkpoint()
    catalog["packets"] = packets(catalog, workdir, packet_chars)
    checkpoint()
    write_json(workdir / "survey-state.json", {
        "settings": settings, "counts": catalog["counts"], "packets": catalog["packets"],
        "note": "Only listed packets are current. Machine detection is not agent review.",
    })
    return catalog


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", type=Path)
    parser.add_argument("--workdir", required=True, type=Path)
    parser.add_argument("--toc-window", type=int, default=120)
    parser.add_argument("--packet-chars", type=int, default=20000)
    parser.add_argument("--extract-documents", action="store_true")
    parser.add_argument("--review", type=Path, help="Apply fingerprint-bound agent inspection receipts")
    args = parser.parse_args(argv)
    try:
        if args.review:
            catalog = load_json(args.workdir / "catalog.json")
            apply_reviews(catalog, load_json(args.review))
            write_json(args.workdir / "catalog.json", catalog)
        else:
            if not args.paths:
                raise ValueError("source paths required")
            catalog = survey(args.paths, args.workdir, toc_window=args.toc_window,
                             packet_chars=args.packet_chars, extract_documents=args.extract_documents)
        emit({"catalog": str(args.workdir / "catalog.json"), "counts": catalog["counts"]})
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        emit({"error": str(exc)})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
