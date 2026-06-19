"""
gallery_diagnostic.py — LVS Mask Gallery v0.3.2
Maximally-informative single-file plain-text match report.

Every matcher run writes a JSON diagnostic dump; this module renders it
to a single self-contained .txt file with everything — no HTML bloat.
Also accepts optional watermark-removal results to include in report.

AGPL-3.0 — LVS Mask Gallery
"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from pathlib import Path
from typing import Any


def write_json(diagnostics: dict, out_path: Path | str):
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, 'w', encoding='utf-8') as f:
        json.dump(diagnostics, f, indent=2)


def _fmt_score(v: float | None) -> str:
    if v is None:
        return '?'
    try:
        return f"{v:.4f}"
    except (TypeError, ValueError):
        return str(v)


def build_report(
    diagnostics: dict,
    wm_results: dict | None = None,
) -> str:
    """
    Return a single maximally-informative plain-text string.
    Everything the user could want to know — no truncation.
    Optionally include watermark-removal results.
    """
    s = diagnostics.get('summary', {})
    cfg = diagnostics.get('config', {})
    lines: list[str] = []
    sep = "═" * 78
    dash = "─" * 78

    # ── Header ──────────────────────────────────────────────────────────
    lines.append(sep)
    lines.append(f"  LVS MASK GALLERY — MATCH DIAGNOSTIC  {diagnostics.get('run_at','')}")
    lines.append(f"  report generated  {time.strftime('%Y-%m-%dT%H:%M:%S')}")
    lines.append(sep)

    # ── Watermark removal report ────────────────────────────────────────
    if wm_results:
        lines.append("")
        lines.append("  WATERMARK REMOVAL")
        lines.append(dash)
        lines.append(f"    scan attempted       : {wm_results.get('attempted', False)}")
        lines.append(f"    masks sampled        : {wm_results.get('sampled', 0)}")
        lines.append(f"    positive detections  : {wm_results.get('hits', 0)}")
        lines.append(f"    trigger threshold    : {wm_results.get('threshold', 2)} hits")
        lines.append(f"    removal fired        : {wm_results.get('fired', False)}")
        lines.append(f"    masks cleaned        : {wm_results.get('cleaned', 0)}")
        lines.append(f"    error                : {wm_results.get('error', 'none')}")
        lines.append("")

    # ── Summary block ───────────────────────────────────────────────────
    lines.append("  SUMMARY")
    lines.append(dash)
    lines.append(f"    masks loaded          : {s.get('scored', s.get('total_masks_input',0))}")
    lines.append(f"    HED sources           : {s.get('total_sources_all', s.get('valid_sources_with_previews',0))}")
    lines.append(f"    matched (non-orphan)  : {s.get('matched',0)}")
    lines.append(f"    orphaned              : {s.get('orphaned',0)}")
    lines.append(f"    overflow-rejected     : {s.get('overflow_rejected',0)}")
    lines.append(f"    temporal clusters     : {s.get('temporal_clusters',0)}")
    lines.append(f"    mask-mask clusters    : {s.get('mask_mask_clusters',0)}")
    lines.append(f"    elapsed               : {s.get('elapsed_sec',0)} s")
    sd = s.get('score_distribution', {})
    if sd:
        lines.append(f"    score range           : {sd.get('min','?')}  …  {sd.get('max','?')}  (mean {sd.get('mean','?')})")
    lines.append("")

    # ── Config ──────────────────────────────────────────────────────────
    if cfg:
        lines.append("  MATCHER CONFIG")
        lines.append(dash)
        for k in sorted(cfg.keys()):
            lines.append(f"    {k:20s}  =  {cfg[k]}")
        lines.append("")

    # ── Temporal clusters ───────────────────────────────────────────────
    tcs = diagnostics.get('temporal_clusters', [])
    if tcs:
        lines.append(f"  TEMPORAL CLUSTERS  ({len(tcs)} total)")
        lines.append(dash)
        for tc in tcs:
            masks = tc.get('masks', [])
            span = tc.get('mtime_span_sec', 0)
            lines.append(f"    cluster #{tc['id']:3d}  |  {len(masks):3d} masks  |  span {span:6.1f}s")
            for m in masks:
                lines.append(f"        {m}")
        lines.append("")

    # ── Mask-mask clusters ──────────────────────────────────────────────
    mmcs = diagnostics.get('mask_mask_clusters', [])
    if mmcs:
        lines.append(f"  MASK-MASK (STYLE) CLUSTERS  ({len(mmcs)} total)")
        lines.append(dash)
        for cl in mmcs:
            masks = cl.get('masks', [])
            lines.append(f"    cluster #{cl['id']:3d}  |  {len(masks):3d} masks")
            for m in masks:
                lines.append(f"        {m}")
        lines.append("")

    # ── Per-mask diagnostics ────────────────────────────────────────────
    all_masks = diagnostics.get('masks', {})
    if all_masks:
        # Sort by assigned source, then by confidence descending
        def _sort_key(item):
            fn, d = item
            src = d.get('assigned_source', '_ORPHAN_')
            conf = d.get('confidence', 0)
            return (src == '_ORPHAN_', src, -conf)

        sorted_masks = sorted(all_masks.items(), key=_sort_key)

        lines.append(f"  PER-MASK DIAGNOSTICS  ({len(sorted_masks)} masks)")
        lines.append(dash)

        for fn, d in sorted_masks:
            assigned = d.get('assigned_source', '?')
            conf     = d.get('confidence', 0.0)
            reason   = d.get('reason', '?')
            gap      = d.get('gap_to_second', '?')
            sparse   = d.get('sparse', False)
            n_edges  = d.get('n_edges', 0)
            mtime    = d.get('mtime', 0)
            orig_hw  = d.get('orig_hw', (0, 0))
            phash    = d.get('phash', 0)
            t_cid    = d.get('temporal_cluster_id', '?')
            mm_cid   = d.get('mask_mask_cluster_id', '?')

            marker = "⚠" if assigned == '_ORPHAN_' else "✓"
            sp_mark = " [SPARSE]" if sparse else ""
            lines.append(f"")
            lines.append(f"  {marker} {fn}{sp_mark}")
            lines.append(f"      assigned to : {assigned}")
            lines.append(f"      confidence  : {_fmt_score(conf)}")
            lines.append(f"      reason      : {reason}")
            if isinstance(d.get('score'), str):
                lines.append(f"      raw score   : {d['score']:>8s}")
            else:
                lines.append(f"      raw score   : {_fmt_score(d.get('score',0))}")
            if gap != '?' and gap is not None:
                lines.append(f"      gap→2nd     : {_fmt_score(gap)}")
            lines.append(f"      edges       : {n_edges} px")
            lines.append(f"      orig size   : {orig_hw[0]}×{orig_hw[1]}")
            lines.append(f"      pHash       : {phash}")
            lines.append(f"      mtime       : {mtime:.1f}")
            lines.append(f"      t-cluster   : {t_cid}  |  mm-cluster : {mm_cid}")

            # Combined scores (top 5)
            comb = d.get('combined_scores', {})
            if comb:
                top5 = sorted(comb.items(), key=lambda x: -x[1])[:5]
                parts = [f"{src}={_fmt_score(sc)}" for src, sc in top5]
                lines.append(f"      top comb    :  {'  '.join(parts)}")
                if len(comb) > 5:
                    lines.append(f"      (…{len(comb)-5} more sources not shown)")

            # Aspect-ratio scores
            ar = d.get('ar_scores', {})
            if ar:
                top_ar = sorted(ar.items(), key=lambda x: -x[1])[:3]
                parts = [f"{src}={_fmt_score(sc)}" for src, sc in top_ar]
                lines.append(f"      top AR      :  {'  '.join(parts)}")

            # HED chamfer scores
            hed = d.get('hed_scores', {})
            if hed:
                top_hed = sorted(hed.items(), key=lambda x: -x[1])[:3]
                parts = [f"{src}={_fmt_score(sc)}" for src, sc in top_hed]
                lines.append(f"      top HED     :  {'  '.join(parts)}")

            # User override
            if d.get('user_overridden'):
                lines.append(f"      ★ USER-OVERRIDDEN")

        lines.append("")

    # ── Ranked problem lists ────────────────────────────────────────────
    lines.append(sep)
    lines.append("  PROBLEM REVIEW")
    lines.append(dash)

    # Worst orphans (highest score orphans — these are suspicious)
    orphans = [(fn, d) for fn, d in all_masks.items() if d.get('assigned_source') == '_ORPHAN_']
    orphans.sort(key=lambda x: -x[1].get('score', 0))
    if orphans:
        lines.append(f"")
        lines.append(f"  WORST ORPHANS  (highest raw score — most suspicious)")
        lines.append(f"  ─" * 30)
        for fn, d in orphans[:20]:
            lines.append(f"    {fn:40s}  raw={_fmt_score(d.get('score',0))}  reason={d.get('reason','')}  edges={d.get('n_edges',0)}")
        if len(orphans) > 20:
            lines.append(f"    … and {len(orphans)-20} more orphans")

    # Ambiguous masks (top two sources very close)
    ambig = []
    for fn, d in all_masks.items():
        comb = d.get('combined_scores', {})
        top2 = sorted(comb.items(), key=lambda x: -x[1])[:2]
        if len(top2) == 2 and top2[0][1] > 0.01 and (top2[0][1] - top2[1][1]) < 0.03:
            ambig.append((fn, top2[0], top2[1]))
    ambig.sort(key=lambda x: x[1][1] - x[2][1])  # smallest gap first
    if ambig:
        lines.append(f"")
        lines.append(f"  AMBIGUOUS ASSIGNMENTS  (gap between top two sources < 0.03)")
        lines.append(f"  ─" * 30)
        for fn, t1, t2 in ambig[:15]:
            lines.append(f"    {fn:40s}  {t1[0]}={_fmt_score(t1[1])}  vs  {t2[0]}={_fmt_score(t2[1])}  (Δ={_fmt_score(t1[1]-t2[1])})")

    # Low-confidence matches
    low_conf = [(fn, d) for fn, d in all_masks.items()
                if d.get('assigned_source') != '_ORPHAN_' and d.get('confidence', 1) < 0.60]
    low_conf.sort(key=lambda x: x[1].get('confidence', 0))
    if low_conf:
        lines.append(f"")
        lines.append(f"  LOW-CONFIDENCE MATCHES  (confidence < 0.60)")
        lines.append(f"  ─" * 30)
        for fn, d in low_conf[:15]:
            lines.append(f"    {fn:40s}  conf={_fmt_score(d.get('confidence',0))}  → {d.get('assigned_source','?')}  reason={d.get('reason','')}")

    # Overflowed
    overflowed = [(fn, d) for fn, d in all_masks.items() if d.get('reason') == 'overflow']
    if overflowed:
        lines.append(f"")
        lines.append(f"  OVERFLOW-REJECTED  (kicked from full rows)")
        lines.append(f"  ─" * 30)
        for fn, d in overflowed:
            lines.append(f"    {fn:40s}  was → {d.get('assigned_source','?')}")

    # Sparse masks
    sparse = [(fn, d) for fn, d in all_masks.items() if d.get('sparse')]
    if sparse:
        lines.append(f"")
        lines.append(f"  SPARSE MASKS  (< {cfg.get('MIN_EDGE_PX',80)} edge pixels)")
        lines.append(f"  ─" * 30)
        for fn, d in sparse[:15]:
            lines.append(f"    {fn:40s}  edges={d.get('n_edges',0)}  assigned={d.get('assigned_source','?')}")

    lines.append("")
    lines.append(sep)
    lines.append("  END OF DIAGNOSTIC REPORT")
    lines.append(sep)

    return "\n".join(lines)


def save_report(
    diagnostics: dict,
    out_dir: str | Path,
    wm_results: dict | None = None,
) -> Path | None:
    """
    Write a single .txt report plus the raw .json to out_dir.
    Returns the .txt Path on success, None on failure.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = diagnostics.get('run_at', time.strftime('%Y%m%d_%H%M%S'))
    # Sanitise for filename
    ts_safe = ts.replace(':', '-').replace('T', '_')

    # Write raw JSON (needed for state-machine resumes)
    json_path = out_dir / f"match_diag_{ts_safe}.json"
    write_json(diagnostics, json_path)

    # Write the single maximal .txt report
    txt_path = out_dir / f"match_diag_{ts_safe}.txt"
    report = build_report(diagnostics, wm_results)
    txt_path.write_text(report, encoding='utf-8')

    return txt_path
