"""
state_manager.py — LVS Mask Gallery  v0.3.2
Session persistence, rename commit, idempotent re-run.

Changes from v0.2/v0.3:
  - stores full diagnostics dict in state so it survives resume
  - tracks match_version so re-runs with new matcher_core are obvious

State file: <masks_dir>/.lvs_state.json
Format v3:
{
  "version": 3,
  "match_version": "0.4.0",
  "db_path": "…",
  "masks_dir": "…",
  "select_dir": "…",
  "assignments": { … },
  "diagnostics": { … },           # ← full per-run diagnostics
  "last_diagnostics": "<path>.json",
  "committed": false,
  "committed_at": null
}

AGPL-3.0 — LVS Mask Gallery
"""

from __future__ import annotations

import json
import re
import shutil
import time
from collections import defaultdict
from pathlib import Path

STATE_FILE = '.lvs_state.json'
VERSION    = 3
MATCH_VER  = '0.4.0'


def state_path(masks_dir: str | Path) -> Path:
    return Path(masks_dir) / STATE_FILE


def load_state(masks_dir: str | Path) -> dict | None:
    p = state_path(masks_dir)
    if not p.exists():
        return None
    try:
        with open(p, 'r', encoding='utf-8') as f:
            s = json.load(f)
        if s.get('version') not in (2, 3):
            return None

        # Dynamic Path Healing (Relative/Moved Workspace Support)
        actual_masks = Path(masks_dir).resolve()

        def resolve_path(stored_path_str: str) -> str:
            if not stored_path_str:
                return ''
            stored_path = Path(stored_path_str)
            # If stored as relative, resolve against current masks_dir
            if not stored_path.is_absolute():
                return str((actual_masks / stored_path).resolve())
            
            # If absolute and exists, use it
            if stored_path.exists():
                return str(stored_path.resolve())
            
            # If absolute and does not exist, try to reconstruct relative to the old masks_dir
            old_masks_str = s.get('masks_dir', '')
            if old_masks_str:
                old_masks = Path(old_masks_str)
                try:
                    rel = stored_path.relative_to(old_masks)
                    healed = (actual_masks / rel).resolve()
                    if healed.exists():
                        return str(healed)
                except ValueError:
                    try:
                        rel = stored_path.relative_to(old_masks.parent)
                        healed = (actual_masks.parent / rel).resolve()
                        if healed.exists():
                            return str(healed)
                    except ValueError:
                        pass
            
            # Direct sibling fallback
            name = stored_path.name
            if name:
                direct_sibling = (actual_masks.parent / name).resolve()
                if direct_sibling.exists():
                    return str(direct_sibling)
            
            return str(stored_path.resolve())

        s['masks_dir'] = str(actual_masks)
        s['db_path'] = resolve_path(s.get('db_path', ''))
        if 'select_dir' in s:
            s['select_dir'] = resolve_path(s.get('select_dir', ''))
            
        return s
    except Exception:
        return None


def save_state(masks_dir: str | Path, state: dict):
    state['version'] = VERSION
    state['match_version'] = MATCH_VER
    p = state_path(masks_dir)
    tmp = p.with_suffix('.tmp')
    
    # Save with relative paths to make the state file portable
    save_dict = dict(state)
    actual_masks = Path(masks_dir).resolve()
    
    def make_relative(path_str: str) -> str:
        if not path_str:
            return ''
        path = Path(path_str).resolve()
        try:
            return str(path.relative_to(actual_masks))
        except ValueError:
            try:
                rel = path.relative_to(actual_masks.parent)
                return str(Path('..') / rel)
            except ValueError:
                return str(path)

    save_dict['masks_dir'] = '.'
    save_dict['db_path'] = make_relative(state.get('db_path', ''))
    if 'select_dir' in state:
        save_dict['select_dir'] = make_relative(state.get('select_dir', ''))
        
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(save_dict, f, indent=2)
        tmp.replace(p)
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise


def build_fresh_state(
    db_path: str | Path,
    masks_dir: str | Path,
    select_dir: str | Path,
    assignments: dict,
    diagnostics: dict | None = None,
    diagnostics_path: str | Path = '',
    wm_results: dict | None = None,
) -> dict:
    return {
        'version':           VERSION,
        'match_version':     MATCH_VER,
        'db_path':           str(db_path),
        'masks_dir':         str(masks_dir),
        'select_dir':        str(select_dir),
        'assignments':       dict(assignments),
        'diagnostics':       diagnostics or {},
        'last_diagnostics':  str(diagnostics_path) if diagnostics_path else '',
        'wm_results':        wm_results or {},
        'committed':         False,
        'committed_at':      None,
    }


def reassign(state: dict, filename: str, new_source: str,
             masks_dir: str | Path):
    a = state['assignments'].get(filename)
    if a is None:
        return
    a['source'] = new_source
    a['user_overridden'] = True
    a['confidence'] = 1.0 if new_source != '_ORPHAN_' else a.get('confidence', 0.0)
    save_state(masks_dir, state)


# ── COMMIT ───────────────────────────────────────────────────────────────────

def commit_renames(
    state: dict,
    masks_dir: str | Path,
    orphan_subdir: str = '_orphans',
    skip_orphan_move: bool = True,
) -> dict[str, list[Path]]:
    masks_dir  = Path(masks_dir)
    if not skip_orphan_move:
        orphan_dir = masks_dir / orphan_subdir
        orphan_dir.mkdir(parents=True, exist_ok=True)

    assignments = state['assignments']
    _RENAMED_RE = re.compile(r'^(.+)_mask_(\d+)\.png$', re.IGNORECASE)
    already_renamed: dict[str, tuple[str, int]] = {}
    for p in masks_dir.glob('*_mask_*.png'):
        m = _RENAMED_RE.match(p.name)
        if m:
            already_renamed[p.name] = (m.group(1), int(m.group(2)))

    by_src: dict[str, list[tuple[str, dict]]] = defaultdict(list)
    for fn, a in assignments.items():
        by_src[a['source']].append((fn, a))

    source_mask_map: dict[str, list[Path]] = {}

    for src, entries in by_src.items():
        if src == '_ORPHAN_':
            if skip_orphan_move:
                continue
            for fn, _ in entries:
                renamed_to = assignments[fn].get('renamed_to')
                candidates = [masks_dir / renamed_to] if renamed_to else []
                candidates += [masks_dir / fn]
                src_file = None
                for c in candidates:
                    if c.exists():
                        src_file = c
                        break
                if src_file:
                    dest = orphan_dir / src_file.name
                    if not dest.exists():
                        shutil.move(str(src_file), str(dest))
            continue

        def _key(entry):
            fn, a = entry
            renamed = a.get('renamed_to')
            for candidate in ([masks_dir / renamed] if renamed else []) + [masks_dir / fn]:
                if candidate.exists():
                    return candidate.stat().st_mtime
            return 0.0

        entries_sorted = sorted(entries, key=_key)
        renamed_paths: list[Path] = []

        for idx, (fn, a) in enumerate(entries_sorted[:12], start=1):
            new_name = f"{src}_mask_{idx}.png"
            new_path = masks_dir / new_name

            orig = masks_dir / fn
            renamed_to = a.get('renamed_to')
            src_file = None
            if renamed_to:
                c = masks_dir / renamed_to
                if c.exists():
                    src_file = c
            if src_file is None and orig.exists():
                src_file = orig

            if new_path.exists() and src_file and new_path.resolve() != src_file.resolve():
                a['renamed_to'] = new_name
                renamed_paths.append(new_path)
            elif src_file and src_file.exists():
                if new_path.resolve() != src_file.resolve():
                    src_file.rename(new_path)
                a['renamed_to'] = new_name
                renamed_paths.append(new_path)
            elif new_path.exists():
                a['renamed_to'] = new_name
                renamed_paths.append(new_path)

        source_mask_map[src] = renamed_paths

    state['committed']    = True
    state['committed_at'] = time.strftime('%Y-%m-%dT%H:%M:%S')
    save_state(masks_dir, state)
    return source_mask_map


def get_source_mask_map(
    state: dict,
    masks_dir: str | Path,
) -> dict[str, list[Path]]:
    """
    Build a map of source stems to their committed mask paths.
    """
    masks_dir = Path(masks_dir)
    by_src: dict[str, list[tuple[Path, int, float]]] = defaultdict(list)

    for fn, a in state['assignments'].items():
        src = a.get('source', '_ORPHAN_')
        if src == '_ORPHAN_':
            continue
        renamed = a.get('renamed_to')
        if renamed:
            p = masks_dir / renamed
            try:
                idx = int(renamed.rsplit('_mask_', 1)[1].split('.')[0])
            except (IndexError, ValueError):
                idx = 9999
            mtime = p.stat().st_mtime if p.exists() else 0.0
        else:
            p = masks_dir / fn
            idx = 9999
            mtime = p.stat().st_mtime if p.exists() else 0.0
        if p.exists():
            by_src[src].append((p, idx, mtime))

    result: dict[str, list[Path]] = {}
    for src, entries in by_src.items():
        entries.sort(key=lambda x: (x[1], x[2]))
        result[src] = [e[0] for e in entries]
    return result


def save_match_records(
    state:       dict,
    diagnostics: dict,
    masks_dir:   str | Path,
    edit_db_path: str | Path = '/home/user/agentic_edit/edit.db',
) -> int:
    """
    Write committed mask match records to edit.db.
    Only writes if edit.db exists (created by agentic_edit pipeline).
    Returns number of records written, or -1 if edit.db not found.
    """
    db_p = Path(edit_db_path)
    if not db_p.exists():
        diag_path = Path(masks_dir) / '_diagnostics'
        diag_path.mkdir(parents=True, exist_ok=True)
        skip_file = diag_path / 'match_records_skipped.txt'
        skip_file.write_text(
            f"edit.db not found at {db_p}\n"
            f"Match records not written. Only agentic_edit creates edit.db.\n"
            f"Run the photo edit pipeline first to initialize the database.\n"
        )
        return -1

    import sqlite3
    conn = sqlite3.connect(str(db_p))

    # Ensure table exists (idempotent)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS mask_matches (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at      TEXT NOT NULL,
            source_stem     TEXT NOT NULL,
            mask_name       TEXT NOT NULL,
            original_name   TEXT NOT NULL,
            confidence      REAL NOT NULL,
            match_method    TEXT NOT NULL,
            preview_score   REAL NOT NULL,
            hed_score       REAL NOT NULL,
            ssim_score      REAL NOT NULL,
            ar_score        REAL NOT NULL,
            quality         REAL NOT NULL,
            has_preview     INTEGER NOT NULL,
            has_hed         INTEGER NOT NULL,
            has_edited      INTEGER NOT NULL,
            match_version   TEXT NOT NULL,
            UNIQUE(source_stem, mask_name)
        )
    """)

    mask_diag = diagnostics.get('masks', {})
    match_version = state.get('match_version', 'unknown')
    created_at    = time.strftime('%Y-%m-%dT%H:%M:%S')
    written = 0

    for fn, a in state.get('assignments', {}).items():
        src = a.get('source', '_ORPHAN_')
        if src == '_ORPHAN_':
            continue

        # Resolve final mask name
        mask_name = a.get('renamed_to') or fn
        original_name = fn

        # Per-mask diagnostics
        md = mask_diag.get(fn, {})
        conf = md.get('confidence', a.get('confidence', 0))
        reason = md.get('reason', a.get('reason', ''))

        ps = md.get('preview_scores', {})
        hs = md.get('hed_scores', {})
        ss = md.get('ssim_scores', {})

        preview_score = ps.get(src, 0)
        hed_score     = hs.get(src, 0)
        ssim_score    = ss.get(src, 0)

        ar_dict = md.get('ar_scores', {})
        ar_score = ar_dict.get(src, 0)

        quality = md.get('quality', 0)

        # Which data sources were available?
        cfg = diagnostics.get('config', {})
        has_preview = 1  # preview is always required for valid match
        has_hed     = 1  # HED is loaded from DB
        has_edited  = 1 if cfg.get('W_AR', 0) > 0 else 0  # proxy

        try:
            conn.execute("""
                INSERT OR REPLACE INTO mask_matches
                    (created_at, source_stem, mask_name, original_name,
                     confidence, match_method,
                     preview_score, hed_score, ssim_score, ar_score,
                     quality, has_preview, has_hed, has_edited, match_version)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                created_at, src, mask_name, original_name,
                conf, reason,
                round(preview_score, 4), round(hed_score, 4),
                round(ssim_score, 4), round(ar_score, 4),
                round(quality, 4),
                has_preview, has_hed, has_edited,
                match_version,
            ))
            written += 1
        except sqlite3.Error as e:
            print(f"[mask_match] DB write error for {mask_name}: {e}")

    conn.commit()
    conn.close()
    print(f"[mask_match] Wrote {written} records to {db_p}")
    return written
