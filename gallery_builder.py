"""
gallery_builder.py — LVS Mask Gallery  v0.3.2
Composite JPEG atlas builder for each source image.

Grid layout:
  1  → 1×1      5-6 → 3×2     10-12 → 4×3
  2  → 2×1      7-9 → 3×3
  3-4 → 2×2

Canvas: CANVAS_W × CANVAS_H (portrait default), auto-rotates to landscape
if the source image is wider than tall.

v0.3.2 changes:
  - Grey 18% background (#2e2e2e / rgb(46,46,46))
  - No frame outlines around cells, only gaps (GUTTER_PX) between items
  - Cell fill same as BG so items appear to float with only shadows/gaps

Output: gallery/<stem>_gallery.jpg, JPEG q=85, shrunk if > MAX_MB.

AGPL-3.0 — LVS Mask Gallery
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

# ── CONFIG ───────────────────────────────────────────────────────────────────
CANVAS_W     = 2048
CANVAS_H     = 1536
JPEG_QUALITY = 85
MAX_MB       = 6
GUTTER_PX    = 8          # gap between cells — no visible borders
BG           = (46, 46, 46)   # 18% grey
CELL_BG      = (46, 46, 46)   # same as BG — no visible cell frame, just gap


def _grid_dims(n: int) -> tuple[int, int]:
    if n <= 1:  return 1, 1
    if n <= 2:  return 2, 1
    if n <= 4:  return 2, 2
    if n <= 6:  return 3, 2
    if n <= 9:  return 3, 3
    return 4, 3


def build_gallery(
    source_stem: str,
    mask_paths:  list[Path],
    out_dir:     Path,
    source_path: Path | None = None,
    canvas_w:    int  = CANVAS_W,
    canvas_h:    int  = CANVAS_H,
    quality:     int  = JPEG_QUALITY,
    max_mb:      int  = MAX_MB,
) -> Path | None:
    """
    Build one gallery JPEG for source_stem.
    mask_paths: ordered list (already sorted by caller).
    source_path: if provided and landscape, canvas is rotated to landscape.
    Returns output Path on success, None on failure.
    """
    if not mask_paths:
        return None

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Determine mask aspect ratio from first loaded mask
    mask_ar = 2 / 3  # default portrait (2:3)
    for mp in mask_paths:
        try:
            with Image.open(mp) as img:
                mask_ar = img.width / img.height
                break
        except Exception:
            pass

    cols, rows = _grid_dims(len(mask_paths))

    # 2. Setup max canvas limit
    max_canvas_dim = max(canvas_w, canvas_h, 2048)

    # 3. Calculate cell dimensions such that cells perfectly match mask_ar
    h_cell = min(
        (max_canvas_dim - (rows + 1) * GUTTER_PX) / rows,
        (max_canvas_dim - (cols + 1) * GUTTER_PX) / (cols * mask_ar)
    )
    w_cell = h_cell * mask_ar

    cell_w = max(1, int(w_cell))
    cell_h = max(1, int(h_cell))

    # 4. Dynamically size canvas to perfectly wrap the grid with uniform gutter on all sides
    final_canvas_w = int(cols * cell_w + (cols + 1) * GUTTER_PX)
    final_canvas_h = int(rows * cell_h + (rows + 1) * GUTTER_PX)

    canvas = Image.new('RGB', (final_canvas_w, final_canvas_h), BG)
    draw   = ImageDraw.Draw(canvas)

    for idx, mp in enumerate(mask_paths[: cols * rows]):
        col_i = idx % cols
        row_i = idx // cols
        cx = GUTTER_PX + col_i * (cell_w + GUTTER_PX)
        cy = GUTTER_PX + row_i * (cell_h + GUTTER_PX)

        draw.rectangle([cx, cy, cx + cell_w - 1, cy + cell_h - 1], fill=CELL_BG)

        try:
            img = Image.open(mp).convert('RGB')
        except Exception:
            draw.rectangle([cx, cy, cx + cell_w - 1, cy + cell_h - 1], fill=(60, 20, 20))
            continue

        img = img.resize((cell_w, cell_h), Image.LANCZOS)
        canvas.paste(img, (cx, cy))

    import io
    out_path = out_dir / f"{source_stem}_gallery.jpg"
    q = quality
    buf = io.BytesIO()
    while q >= 50:
        buf.seek(0); buf.truncate()
        canvas.save(buf, 'JPEG', quality=q, optimize=True, progressive=True)
        if buf.tell() <= max_mb * 1024 * 1024:
            break
        q -= 10
    else:
        half = canvas.resize((final_canvas_w // 2, final_canvas_h // 2), Image.LANCZOS)
        buf.seek(0); buf.truncate()
        half.save(buf, 'JPEG', quality=60)

    out_path.write_bytes(buf.getvalue())
    return out_path


def build_all_galleries(
    source_mask_map: dict[str, list[Path]],
    base_dir:        Path,
    source_paths:    dict[str, Path] | None = None,
    progress_cb:     callable | None = None,
) -> list[Path]:
    """
    Build gallery for every source in source_mask_map.
    source_mask_map: {stem: [Path, …]}   from state_manager.get_source_mask_map()
    source_paths:    {stem: Path}         optional lookup for source images
    Returns list of written gallery Paths.
    """
    out_dir = Path(base_dir) / 'gallery'
    results: list[Path] = []
    items = [(s, ps) for s, ps in source_mask_map.items() if ps]
    total = len(items)
    for i, (stem, paths) in enumerate(items):
        if progress_cb:
            progress_cb(f"Gallery {i+1}/{total}: {stem}…", i / max(total, 1))
        src_path = source_paths.get(stem) if source_paths else None
        p = build_gallery(stem, paths, out_dir, source_path=src_path)
        if p:
            results.append(p)
    if progress_cb:
        progress_cb(f"Galleries done ({len(results)} built).", 1.0)
    return results
