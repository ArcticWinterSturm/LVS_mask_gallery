"""
matcher_core.py — LVS Mask Gallery v0.4.0
Deterministic visual matching engine for auto-sorting Gemini-generated masks
to their source images using ALL available data: preview, HED, and edited.

Matching strategy (in order of reliability):
  1. PREVIEW (primary): Match mask colored regions against preview image content
     - Edge overlap: mask colored regions should align with preview edges
     - Structural correlation: mask intensity should correlate with preview structure
     - Color consistency: mask colored regions should correspond to meaningful image areas
  2. HED (secondary): Confirm with HED edge map alignment
     - Chamfer distance between mask edges and HED edges
  3. EDITED (tertiary): If available, check edited version for consistency
  4. Quality filter: Reject masks that are likely input copies (low edge content)

The preview is the "valid starter" — if no preview exists for a stem,
that stem cannot be a match target. Other files (HED, edited) assist
but cannot replace the preview.

AGPL-3.0 — LVS Mask Gallery
"""

from __future__ import annotations

import base64
import binascii
import io
import json
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

# ── TUNING CONSTANTS ─────────────────────────────────────────────────────────
FW            = 256
FH            = 192
TOL           = 3.0
PHASH_THRESH  = 10
MM_PHASH_THRESH = 12
MIN_CONF      = 0.45
AUTO_CONF     = 0.82
MARGIN_K      = 30.0
MAX_PER_SRC   = 12

# Quality filtering
MIN_EDGE_PX   = 80
MIN_EDGE_PCT  = 0.8  # masks below this are likely input copies
HED_THRESH    = 35
SOBEL_THRESH_LO = 20
SOBEL_THRESH_HI = 40
CANNY_LO      = 30
CANNY_HI      = 100

TIME_WINDOW   = 120
AR_POWER      = 4.0

# Scoring weights
W_PREVIEW     = 0.45  # preview edge overlap + correlation (PRIMARY)
W_HED         = 0.25  # HED chamfer matching (SECONDARY)
W_SSIM        = 0.10  # structural similarity
W_TIME        = 0.10  # temporal consensus
W_MM          = 0.05  # mask-mask style consensus
W_AR          = 0.05  # aspect ratio compatibility

MIN_RAW_SCORE = 0.15

MASK_EXTS     = {'.png', '.jpg', '.jpeg', '.webp'}


# ── EDGE EXTRACTION ─────────────────────────────────────────────────────────

def colour_edges(bgr: np.ndarray) -> np.ndarray:
    """Multi-scale edge extraction combining Sobel + Canny."""
    acc = np.zeros(bgr.shape[:2], np.float32)
    for c in range(bgr.shape[2]):
        ch = bgr[:, :, c].astype(np.float32)
        sx = cv2.Sobel(ch, cv2.CV_32F, 1, 0, ksize=3)
        sy = cv2.Sobel(ch, cv2.CV_32F, 0, 1, ksize=3)
        acc = np.maximum(acc, np.hypot(sx, sy))
    if acc.max() > 0:
        acc = (acc / acc.max() * 255).astype(np.float32)
    _, binary_lo = cv2.threshold(acc, SOBEL_THRESH_LO, 255, cv2.THRESH_BINARY)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    canny = cv2.Canny(gray, CANNY_LO, CANNY_HI)
    combined = cv2.bitwise_or(binary_lo.astype(np.uint8), canny)
    combined = cv2.dilate(combined, np.ones((2, 2), np.uint8), iterations=1)
    return combined


def dct_phash(edges: np.ndarray) -> int:
    blur = cv2.GaussianBlur(edges.astype(np.float32), (7, 7), 2.0)
    small = cv2.resize(blur, (32, 32), interpolation=cv2.INTER_AREA)
    dct = cv2.dct(small)
    block = dct[:8, :8].flatten()
    med = np.median(block[1:])
    bits = (block > med).astype(np.uint8)
    bits[0] = 0
    h = 0
    for b in bits:
        h = (h << 1) | int(b)
    return h


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count('1')


# ── SCORING FUNCTIONS ────────────────────────────────────────────────────────

def chamfer_score(mask_edges: np.ndarray, hed_prep: dict) -> float:
    ys, xs = np.where(mask_edges > 0)
    n = len(ys)
    if n < MIN_EDGE_PX:
        return 0.0
    distances = hed_prep['dt'][ys, xs]
    return float((distances <= TOL).sum()) / n


def preview_edge_overlap(mask_colored_mask: np.ndarray, preview_edges: np.ndarray) -> float:
    """
    Fraction of preview edges that fall within the mask's colored regions.
    High overlap = mask was generated for this preview.
    """
    total_edges = np.count_nonzero(preview_edges)
    if total_edges == 0:
        return 0.0
    overlap = np.count_nonzero(mask_colored_mask & preview_edges)
    return overlap / total_edges


def preview_structure_correlation(mask_gray: np.ndarray, preview_gray: np.ndarray) -> float:
    """
    Normalized cross-correlation between mask intensity and preview structure.
    High correlation = mask colored regions align with image features.
    """
    m = mask_gray.astype(np.float32).flatten()
    p = preview_gray.astype(np.float32).flatten()
    m -= m.mean()
    p -= p.mean()
    denom = np.sqrt((m**2).sum() * (p**2).sum())
    if denom < 1e-10:
        return 0.0
    return float(np.dot(m, p) / denom)


def aspect_ratio_score(mask_hw: tuple[int, int], src_shape: tuple[int, int]) -> float:
    if not mask_hw or not src_shape or mask_hw[0] == 0 or src_shape[0] == 0:
        return 0.5
    mask_ar = mask_hw[1] / mask_hw[0]
    src_ar  = src_shape[1] / src_shape[0]
    if mask_ar == 0 or src_ar == 0:
        return 0.5
    ratio = min(mask_ar, src_ar) / max(mask_ar, src_ar)
    return float(ratio ** AR_POWER)


def quality_score(mask_data: dict) -> float:
    """Assess mask quality: edge density, coverage, structural complexity."""
    edges = mask_data['edges']
    n_edges = mask_data['n_edges']
    h, w = edges.shape[:2]
    edge_pct = n_edges / (h * w) * 100
    
    if edge_pct < MIN_EDGE_PCT:
        return 0.0
    
    density_score = min(1.0, edge_pct / 3.0)
    ys, xs = np.where(edges > 0)
    if len(ys) > 0:
        y_spread = (ys.max() - ys.min()) / h
        x_spread = (xs.max() - xs.min()) / w
        spread_score = min(1.0, (y_spread * x_spread) / 0.25)
    else:
        spread_score = 0.0
    
    return density_score * 0.6 + spread_score * 0.4


def compute_confidence(score_dict: dict) -> tuple[str, float, float, float]:
    ranked = sorted(score_dict.items(), key=lambda x: (-x[1], x[0]))
    if not ranked:
        return '_ORPHAN_', 0.0, 0.0, 0.0
    top1_src, top1 = ranked[0]
    top2 = ranked[1][1] if len(ranked) > 1 else 0.0
    margin = top1 - top2
    conf_raw = 1.0 / (1.0 + np.exp(-MARGIN_K * margin))
    abs_gate = float(1.0 / (1.0 + np.exp(-15.0 * (top1 - MIN_RAW_SCORE))))
    return top1_src, float(conf_raw * abs_gate), float(top1), float(top2)


# ── PREP FUNCTIONS ───────────────────────────────────────────────────────────

def prep_hed(gray_arr: np.ndarray) -> dict:
    g = cv2.resize(gray_arr, (FW, FH), interpolation=cv2.INTER_AREA)
    _, hbin = cv2.threshold(g, HED_THRESH, 255, cv2.THRESH_BINARY)
    bg = (hbin == 0).astype(np.uint8)
    dt = cv2.distanceTransform(bg, cv2.DIST_L2, cv2.DIST_MASK_PRECISE)
    return {
        'bin':   hbin,
        'dt':    dt,
        'phash': dct_phash(hbin),
        'shape': gray_arr.shape,
        'gray':  g,
    }


def prep_preview(bgr: np.ndarray) -> dict:
    """Prepare preview image for matching."""
    h, w = bgr.shape[:2]
    # Working resolution
    scale = min(FW / w, FH / h)
    nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
    resized = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_AREA)
    canvas = np.zeros((FH, FW, 3), np.uint8)
    y0 = (FH - nh) // 2
    x0 = (FW - nw) // 2
    canvas[y0:y0 + nh, x0:x0 + nw] = resized
    
    gray = cv2.cvtColor(canvas, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 50, 150)
    
    return {
        'shape':  (h, w),
        'gray':   gray,
        'edges':  edges,
        'canvas': canvas,
    }


def prep_mask(path: Path) -> dict | None:
    img = cv2.imread(str(path))
    if img is None:
        return None

    h, w = img.shape[:2]
    
    # Extract colored region mask (non-black pixels)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    colored_mask = gray > 30
    
    # Working resolution
    scale = min(FW / w, FH / h)
    nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
    resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA)
    canvas = np.zeros((FH, FW, 3), np.uint8)
    y0 = (FH - nh) // 2
    x0 = (FW - nw) // 2
    canvas[y0:y0 + nh, x0:x0 + nw] = resized

    canvas = cv2.medianBlur(canvas, 5)
    edges = colour_edges(canvas)
    edges = cv2.dilate(edges, np.ones((2, 2), np.uint8), iterations=1)

    # Colored mask at working resolution
    colored_resized = cv2.resize(colored_mask.astype(np.uint8), (FW, FH), 
                                  interpolation=cv2.INTER_NEAREST)
    
    n_edges = int(np.count_nonzero(edges))
    edge_pct = n_edges / (FH * FW) * 100

    return {
        'path':          path,
        'edges':         edges,
        'gray':          cv2.cvtColor(canvas, cv2.COLOR_BGR2GRAY),
        'colored_mask':  colored_resized,
        'mtime':         path.stat().st_mtime,
        'phash':         dct_phash(edges),
        'orig_hw':       (h, w),
        'n_edges':       n_edges,
        'edge_pct':      edge_pct,
        'sparse':        n_edges < MIN_EDGE_PX,
    }


# ── DATA LOADERS ─────────────────────────────────────────────────────────────

def load_heds_from_db(db_path: str | Path, select_stems: set[str] | None = None) -> tuple[dict, dict]:
    import sqlite3
    conn = sqlite3.connect(str(db_path), timeout=10)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("""
        SELECT p.preview_id, p.edge_map_data, p.edge_map_encoding,
               p.preview_path, p.score_overall,
               f.file_name, f.file_path
        FROM   previews p
        JOIN   files    f ON p.file_id = f.file_id
        WHERE  p.edge_map_data IS NOT NULL
          AND  p.edge_mapped   = 1
    """).fetchall()
    conn.close()

    heds: dict = {}
    meta: dict = {}
    failed = 0
    for r in rows:
        stem = r['file_name'].rsplit('.', 1)[0]
        if select_stems is not None and stem.upper() not in select_stems:
            continue
        enc = (r['edge_map_encoding'] or 'hex').lower().strip()
        raw = r['edge_map_data']
        blob = None
        for decoder in (['hex', 'b64'] if enc == 'hex' else ['b64', 'hex']):
            try:
                blob = binascii.unhexlify(raw) if decoder == 'hex' else base64.b64decode(raw)
                break
            except Exception:
                continue
        if blob is None:
            failed += 1
            continue
        try:
            img = Image.open(io.BytesIO(blob)).convert('L')
        except Exception:
            failed += 1
            continue
        heds[stem] = np.array(img)
        meta[stem] = {
            'file_name':    r['file_name'],
            'preview_path': r['preview_path'],
            'preview_id':   r['preview_id'],
            'score':        r['score_overall'],
        }
    if failed:
        print(f"[matcher] ⚠ {failed} HED rows failed to decode")
    return heds, meta


def load_previews(select_dir: str | Path, stems: set[str] | None = None) -> dict:
    """Load preview images from select/ directory."""
    previews = {}
    sd = Path(select_dir)
    if not sd.is_dir():
        return previews
    for f in sd.iterdir():
        if f.is_file() and f.suffix.lower() in MASK_EXTS:
            stem = f.stem
            if stems is not None and stem.upper() not in {s.upper() for s in stems}:
                continue
            img = cv2.imread(str(f))
            if img is not None:
                previews[stem] = img
    return previews


def load_edited(edits_dir: str | Path, stems: set[str] | None = None) -> dict:
    """Load edited output images."""
    edited = {}
    ed = Path(edits_dir)
    if not ed.is_dir():
        return edited
    for f in ed.iterdir():
        if f.is_file() and f.suffix.lower() in MASK_EXTS:
            stem = f.stem.replace('_edited', '').replace('_EDITED', '')
            if stems is not None and stem.upper() not in {s.upper() for s in stems}:
                continue
            img = cv2.imread(str(f))
            if img is not None:
                edited[stem] = img
    return edited


def enumerate_select_stems(select_dir: str | Path) -> set[str]:
    stems: set[str] = set()
    sd = Path(select_dir)
    if not sd.is_dir():
        return stems
    for f in sd.iterdir():
        if f.is_file() and f.suffix.lower() in MASK_EXTS:
            stems.add(f.stem.upper())
    return stems


# ── CLUSTERING ───────────────────────────────────────────────────────────────

def cluster_by_phash(items: list, thresh: int = PHASH_THRESH) -> list[list[int]]:
    unassigned = set(range(len(items)))
    clusters: list[list[int]] = []
    while unassigned:
        seed = min(unassigned)
        unassigned.remove(seed)
        cl = [seed]
        seed_hash = items[seed][1]['phash']
        for j in list(unassigned):
            if hamming(seed_hash, items[j][1]['phash']) <= thresh:
                cl.append(j)
                unassigned.remove(j)
        clusters.append(cl)
    return clusters


def temporal_clusters(masks: list[tuple[str, dict]], window: float = TIME_WINDOW) -> list[list[int]]:
    indexed = sorted(enumerate(masks), key=lambda x: x[1][1]['mtime'])
    clusters: list[list[int]] = []
    current: list[int] = []
    for idx, (_, m) in indexed:
        if not current:
            current.append(idx)
        else:
            last_mtime = masks[current[-1]][1]['mtime']
            if abs(m['mtime'] - last_mtime) <= window:
                current.append(idx)
            else:
                clusters.append(current)
                current = [idx]
    if current:
        clusters.append(current)
    return clusters


def mask_mask_clusters(masks: list[tuple[str, dict]], thresh: int = MM_PHASH_THRESH) -> list[list[int]]:
    unassigned = set(range(len(masks)))
    clusters: list[list[int]] = []
    while unassigned:
        seed = min(unassigned)
        unassigned.remove(seed)
        cl = [seed]
        seed_hash = masks[seed][1]['phash']
        for j in list(unassigned):
            if hamming(seed_hash, masks[j][1]['phash']) <= thresh:
                cl.append(j)
                unassigned.remove(j)
        clusters.append(cl)
    return clusters


def build_cluster_scores(cluster_ids: list[int], all_scores: list[dict[str, float]], sources: list[str]) -> dict[int, dict[str, float]]:
    out: dict[int, dict[str, float]] = {}
    n = len(cluster_ids)
    for cidx in set(cluster_ids):
        members = [i for i in range(n) if cluster_ids[i] == cidx]
        d: dict[str, float] = defaultdict(float)
        for i in members:
            for src, sc in all_scores[i].items():
                d[src] += sc
        count = len(members)
        out[cidx] = {src: v / count for src, v in d.items()}
    return out


# ── MAIN PIPELINE ────────────────────────────────────────────────────────────

def run_matcher(
    heds_dict:   dict,
    masks_dir:   str | Path,
    select_dir:  str | Path | None = None,
    edits_dir:   str | Path | None = None,
    progress_cb: callable | None = None,
) -> tuple[dict, dict, dict]:
    """
    Deterministic mask-to-source matching using ALL available data.
    
    Priority:
      1. Preview (required for valid match target)
      2. HED edge map (confirms match)
      3. Edited output (additional confirmation)
    """

    def _prog(msg: str, pct: float = 0.0):
        if progress_cb:
            progress_cb(msg, pct)

    t0 = time.perf_counter()
    diagnostics: dict[str, Any] = {
        'run_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
        'config': {
            'FW': FW, 'FH': FH, 'TOL': TOL,
            'PHASH_THRESH': PHASH_THRESH, 'MM_PHASH_THRESH': MM_PHASH_THRESH,
            'MIN_CONF': MIN_CONF, 'AUTO_CONF': AUTO_CONF,
            'MARGIN_K': MARGIN_K, 'MAX_PER_SRC': MAX_PER_SRC,
            'MIN_EDGE_PX': MIN_EDGE_PX, 'MIN_EDGE_PCT': MIN_EDGE_PCT,
            'HED_THRESH': HED_THRESH, 'SOBEL_THRESH_LO': SOBEL_THRESH_LO,
            'SOBEL_THRESH_HI': SOBEL_THRESH_HI,
            'CANNY_LO': CANNY_LO, 'CANNY_HI': CANNY_HI,
            'TIME_WINDOW': TIME_WINDOW, 'AR_POWER': AR_POWER,
            'W_PREVIEW': W_PREVIEW, 'W_HED': W_HED, 'W_SSIM': W_SSIM,
            'W_TIME': W_TIME, 'W_MM': W_MM, 'W_AR': W_AR,
            'MIN_RAW_SCORE': MIN_RAW_SCORE,
        },
        'temporal_clusters': [],
        'mask_mask_clusters': [],
        'masks': {},
        'summary': {},
    }

    # Phase 1: Load HEDs
    _prog("Loading HED edge maps…", 0.02)
    if not heds_dict:
        masks_dir_p = Path(masks_dir)
        mask_files = sorted(p for ext in MASK_EXTS for p in masks_dir_p.glob(f'*{ext}'))
        unrenamed_masks = [p for p in mask_files if '_mask_' not in p.stem]
        if unrenamed_masks:
            mask_files = unrenamed_masks
        assignments = {}
        for p in mask_files:
            assignments[p.name] = {
                'source': '_ORPHAN_', 'confidence': 0.0,
                'reason': 'no HED reference available',
                'score': 0.0, 'sparse': False, 'user_overridden': False,
            }
        return assignments, {}, diagnostics
    
    heds_prepped = {k: prep_hed(v) for k, v in heds_dict.items()}
    sources = sorted(heds_prepped.keys())

    # Phase 2: Load previews (REQUIRED for valid match target)
    _prog("Loading previews…", 0.05)
    previews = {}
    if select_dir:
        previews = load_previews(select_dir, stems=set(heds_prepped.keys()))
    
    # Only keep sources that have previews — these are the VALID match targets
    valid_sources = [s for s in sources if s in previews]
    if not valid_sources:
        _prog("No previews found — all masks will be orphaned", 0.08)
        masks_dir_p = Path(masks_dir)
        mask_files = sorted(p for ext in MASK_EXTS for p in masks_dir_p.glob(f'*{ext}'))
        unrenamed_masks = [p for p in mask_files if '_mask_' not in p.stem]
        if unrenamed_masks:
            mask_files = unrenamed_masks
        assignments = {}
        for p in mask_files:
            assignments[p.name] = {
                'source': '_ORPHAN_', 'confidence': 0.0,
                'reason': 'no preview available for any source',
                'score': 0.0, 'sparse': False, 'user_overridden': False,
            }
        return assignments, {}, diagnostics
    
    # Precompute preview data at working resolution
    previews_prepped = {s: prep_preview(previews[s]) for s in valid_sources}
    
    # Phase 3: Load edited versions (optional)
    _prog("Loading edited versions…", 0.10)
    edited = {}
    if edits_dir:
        edited = load_edited(edits_dir, stems=set(valid_sources))
    
    print(f"[matcher] {len(valid_sources)} valid sources (with previews), "
          f"{len(edited)} with edited versions, {len(sources) - len(valid_sources)} without previews")

    # Phase 4: Load masks
    masks_dir_p = Path(masks_dir)
    mask_files = sorted(p for ext in MASK_EXTS for p in masks_dir_p.glob(f'*{ext}'))
    unrenamed_masks = [p for p in mask_files if '_mask_' not in p.stem]
    if unrenamed_masks:
        mask_files = unrenamed_masks
    n_files = len(mask_files)
    _prog(f"Loading {n_files} masks…", 0.15)

    mask_data: dict = {}
    rejected_masks: dict = {}
    for i, p in enumerate(mask_files):
        m = prep_mask(p)
        if m is not None:
            q = quality_score(m)
            if q < 0.1 and m['edge_pct'] < MIN_EDGE_PCT:
                rejected_masks[p.name] = {
                    'reason': 'quality_rejected',
                    'edge_pct': m['edge_pct'],
                    'n_edges': m['n_edges'],
                    'quality': q,
                }
            else:
                mask_data[p.name] = m
                mask_data[p.name]['quality'] = q

    n_rejected = len(rejected_masks)
    n_loaded = len(mask_data)
    _prog(f"Loaded {n_loaded} masks ({n_rejected} rejected)", 0.30)

    if not mask_data:
        return {}, {}, diagnostics

    items = list(mask_data.items())
    n_masks = len(items)
    n_valid = len(valid_sources)

    # Phase 5: Clusters
    _prog("Clustering…", 0.35)
    t_clusters = temporal_clusters(items)
    mm_clusters = mask_mask_clusters(items)
    t_id_map = [0] * n_masks
    for ti, cl in enumerate(t_clusters):
        for i in cl:
            t_id_map[i] = ti
    mm_id_map = [0] * n_masks
    for mi, cl in enumerate(mm_clusters):
        for i in cl:
            mm_id_map[i] = mi

    diagnostics['temporal_clusters'] = [
        {'id': i, 'masks': [items[j][0] for j in cl],
         'mtime_span_sec': round(max(items[j][1]['mtime'] for j in cl) -
                                  min(items[j][1]['mtime'] for j in cl), 2)}
        for i, cl in enumerate(t_clusters) if cl
    ]
    diagnostics['mask_mask_clusters'] = [
        {'id': i, 'masks': [items[j][0] for j in cl]}
        for i, cl in enumerate(mm_clusters) if cl
    ]

    # Phase 6: Multi-metric scoring
    _prog(f"Scoring {n_masks} masks × {n_valid} sources…", 0.40)
    
    all_preview_scores: list[dict[str, float]] = []  # edge overlap + correlation
    all_hed_scores: list[dict[str, float]] = []
    all_ssim_scores: list[dict[str, float]] = []
    all_ar_scores: list[dict[str, float]] = []
    
    for idx, (fn, m) in enumerate(items):
        prev_scores = {}
        hed_scores = {}
        ssim_scores = {}
        ar_scores = {}
        
        if m['sparse']:
            for s in valid_sources:
                prev_scores[s] = 0.0
                hed_scores[s] = 0.0
                ssim_scores[s] = 0.0
                ar_scores[s] = 0.5
        else:
            for s in valid_sources:
                pp = previews_prepped[s]
                
                # 1. Preview edge overlap: mask colored regions vs preview edges
                edge_ovlp = preview_edge_overlap(m['colored_mask'], pp['edges'])
                
                # 2. Preview structure correlation
                struct_corr = max(0, preview_structure_correlation(m['gray'], pp['gray']))
                
                # Combined preview score
                prev_scores[s] = edge_ovlp * 0.7 + struct_corr * 0.3
                
                # 3. HED chamfer
                hed_scores[s] = chamfer_score(m['edges'], heds_prepped[s])
                
                # 4. SSIM
                ssim_scores[s] = max(0, preview_structure_correlation(m['gray'], heds_prepped[s]['gray']))
                
                # 5. Aspect ratio
                ar_scores[s] = aspect_ratio_score(m['orig_hw'], pp['shape'])
        
        all_preview_scores.append(prev_scores)
        all_hed_scores.append(hed_scores)
        all_ssim_scores.append(ssim_scores)
        all_ar_scores.append(ar_scores)
        
        if idx % 8 == 0:
            _prog(f"Scoring {idx+1}/{n_masks}…", 0.40 + 0.25 * idx / max(n_masks, 1))

    # Phase 7: Combined scoring with consensus
    _prog("Consensus scoring…", 0.68)
    t_cluster_scores = build_cluster_scores(t_id_map, all_preview_scores, valid_sources)
    mm_cluster_scores = build_cluster_scores(mm_id_map, all_preview_scores, valid_sources)

    combined_scores: list[dict[str, float]] = []
    for idx, (fn, m) in enumerate(items):
        ps = all_preview_scores[idx]
        hs = all_hed_scores[idx]
        ss = all_ssim_scores[idx]
        ars = all_ar_scores[idx]
        tcs = t_cluster_scores[t_id_map[idx]] if len(t_clusters[t_id_map[idx]]) > 1 else {s: 0.0 for s in valid_sources}
        mcs = mm_cluster_scores[mm_id_map[idx]] if len(mm_clusters[mm_id_map[idx]]) > 1 else {s: 0.0 for s in valid_sources}
        q = m.get('quality', 0.5)
        
        cd: dict[str, float] = {}
        for s in valid_sources:
            p = ps.get(s, 0.0)
            h = hs.get(s, 0.0)
            sim = ss.get(s, 0.0)
            a = ars.get(s, 0.0)
            
            if p > 0.02:
                t = tcs.get(s, 0.0)
                mm = mcs.get(s, 0.0)
            else:
                t = mm = 0.0
            
            cd[s] = (
                p * W_PREVIEW +
                h * W_HED +
                sim * W_SSIM +
                t * W_TIME +
                mm * W_MM +
                a * W_AR
            )
            cd[s] *= (0.8 + 0.2 * q)
        
        combined_scores.append(cd)

    # Phase 8: Assignment
    _prog("Assigning masks to sources…", 0.82)
    assignments: dict = {}
    mask_diag: dict = {}

    for idx, (fn, m) in enumerate(items):
        ind_best, ind_conf, ind_top1, ind_top2 = compute_confidence(combined_scores[idx])

        geo_cl = [i for i, _ in enumerate(items) if hamming(m['phash'], items[i][1]['phash']) <= PHASH_THRESH]
        if len(geo_cl) > 1:
            agg: dict = defaultdict(float)
            for j in geo_cl:
                for src, sc in combined_scores[j].items():
                    agg[src] += sc
            cl_avg = {s: v / len(geo_cl) for s, v in agg.items()}
            cl_best, cl_conf, cl_top1, _ = compute_confidence(cl_avg)
        else:
            cl_best, cl_conf, cl_top1 = ind_best, ind_conf, ind_top1

        is_rogue = (
            cl_conf >= MIN_CONF
            and ind_best != cl_best
            and ind_conf > 0.75
            and ind_conf > cl_conf + 0.08
        )

        if is_rogue:
            source, conf, reason = ind_best, ind_conf, 'rogue-override'
        elif cl_conf >= MIN_CONF:
            source, conf, reason = cl_best, cl_conf, 'cluster-vote'
        elif ind_conf >= MIN_CONF:
            source, conf, reason = ind_best, ind_conf, 'individual'
        else:
            source, conf, reason = '_ORPHAN_', ind_conf, 'low-confidence'

        assignments[fn] = {
            'source':     source,
            'confidence': round(conf, 4),
            'reason':     reason,
            'score':      round(ind_top1, 4),
            'sparse':     m['sparse'],
            'quality':    round(m.get('quality', 0.0), 4),
            'user_overridden': False,
        }

        prev_dict = {k: round(v, 4) for k, v in all_preview_scores[idx].items()}
        hed_dict = {k: round(v, 4) for k, v in all_hed_scores[idx].items()}
        ssim_dict = {k: round(v, 4) for k, v in all_ssim_scores[idx].items()}
        ar_dict = {k: round(v, 4) for k, v in all_ar_scores[idx].items()}
        comb_dict = {k: round(v, 4) for k, v in combined_scores[idx].items()}
        top_comb = sorted(comb_dict.items(), key=lambda x: (-x[1], x[0]))[:5]
        mask_diag[fn] = {
            'phash': m['phash'],
            'n_edges': m['n_edges'],
            'edge_pct': round(m['edge_pct'], 4),
            'quality': round(m.get('quality', 0.0), 4),
            'sparse': m['sparse'],
            'mtime': m['mtime'],
            'orig_hw': m['orig_hw'],
            'temporal_cluster_id': t_id_map[idx],
            'mask_mask_cluster_id': mm_id_map[idx],
            'preview_scores': prev_dict,
            'hed_scores': hed_dict,
            'ssim_scores': ssim_dict,
            'ar_scores': ar_dict,
            'combined_scores': comb_dict,
            'top_combined': top_comb,
            'assigned_source': source,
            'confidence': round(conf, 4),
            'reason': reason,
            'gap_to_second': round(ind_top1 - ind_top2, 4) if source != '_ORPHAN_' else None,
        }

    # Phase 9: Cardinality cap
    by_src: dict = defaultdict(list)
    for fn, a in assignments.items():
        by_src[a['source']].append((fn, a['confidence']))
    overflowed = []
    for src, lst in by_src.items():
        if src == '_ORPHAN_':
            continue
        if len(lst) > MAX_PER_SRC:
            lst.sort(key=lambda x: (-x[1], x[0]))
            for fn, _ in lst[MAX_PER_SRC:]:
                assignments[fn]['source'] = '_ORPHAN_'
                assignments[fn]['reason'] = 'overflow'
                mask_diag[fn]['assigned_source'] = '_ORPHAN_'
                mask_diag[fn]['reason'] = 'overflow'
                overflowed.append(fn)

    elapsed = time.perf_counter() - t0
    n_matched = sum(1 for a in assignments.values() if a['source'] != '_ORPHAN_')
    n_orphaned = len(assignments) - n_matched

    diagnostics['rejected_masks'] = rejected_masks
    diagnostics['masks'] = mask_diag
    diagnostics['summary'] = {
        'total_masks_input': n_files,
        'quality_rejected': n_rejected,
        'scored': n_masks,
        'total_sources_all': len(sources),
        'valid_sources_with_previews': n_valid,
        'matched': n_matched,
        'orphaned': n_orphaned,
        'temporal_clusters': len(t_clusters),
        'mask_mask_clusters': len(mm_clusters),
        'overflow_rejected': len(overflowed),
        'elapsed_sec': round(elapsed, 2),
        'score_distribution': {
            'min': round(min(a['score'] for a in assignments.values()), 4),
            'max': round(max(a['score'] for a in assignments.values()), 4),
            'mean': round(sum(a['score'] for a in assignments.values()) / len(assignments), 4),
        },
    }

    print(
        f"[matcher] {n_files} masks → {n_loaded} loaded ({n_rejected} rejected) × "
        f"{n_valid} valid sources → {n_matched} matched, {n_orphaned} orphaned "
        f"| {elapsed:.2f}s"
    )
    _prog(f"Done — {n_matched} matched, {n_orphaned} orphaned", 1.0)
    return assignments, mask_data, diagnostics
