# LVS Mask Gallery
---

An interactive desktop review gallery and computer vision matching pipeline for aligning AI-generated segmentation masks with source photographs.

```
┌─────────────────────────────────────────────────────────────┐
│   lvs_mask_gallery.py       [User Interface Layer]          │
│   ─────────────────────────────────────────────────────────  │
│   Catppuccin GUI • Drag-and-Drop Editor • Interactive Grid  │
└──────────────────────────┬──────────────────────────────────┘
                              │
   ┌──────────────────────────▼──────────────────────────────────┐
   │   matcher_core.py           [Computer Vision Layer]         │
   │   ─────────────────────────────────────────────────────────  │
   │   Multi-Metric Alignments • pHash Clustering • Confidence   │
   └──────────────────────────┬──────────────────────────────────┘
                              │
   ┌──────────────────────────▼──────────────────────────────────┐
   │   watermark_remover.py / state_manager.py [Utilities]      │
   │   ─────────────────────────────────────────────────────────  │
   │   Google Logo Stripper • Path Healing • Downstream Handoff   │
   └─────────────────────────────────────────────────────────────┘
```

---

| Phase | Process | Component | Responsibility |
|---|---|---|---|
| **1. Detect & Load** | Auto-detects workspace directories | `state_manager` | Resolves database & file paths |
| **2. Clean Logos** | Strips Google watermarks from masks | `watermark_remover` | Pre-processes raw mask files |
| **3. Match Core** | Aligns masks with photos using edges & SSIM | `matcher_core` | Calculates confidence assignments |
| **4. Visual Review** | Displays matched grid rows & orphan trays | `lvs_mask_gallery` | Manual corrections via drag-and-drop |
| **5. Save & Commit** | Renames matches & writes records to edit DB | `state_manager` | Renames files in-place & updates `edit.db` |

---

### Core Capabilities

- **Log-Free Interactive Verification** — Replaces tedious log parsing with a clean Catppuccin-themed GUI showing reference photos, HED edge maps, and edits side-by-side with matched masks.
- **Multi-Metric CV Matching** — Combines preview edge alignment, Holistically-Nested Edge Detection (HED) chamfer scores, structural similarity (SSIM), aspect-ratio compatibility, and time consensus to yield high-confidence matches.
- **Mandatory Watermark Obliteration** — Automatically runs a multi-scale Normalized Cross-Correlation (NCC) search and reverse-alpha blend to strip embedded Google watermarks from Gemini-generated masks.
- **Visual Reassignment & Orphan Management** — Unmatched masks gather in a scrollable bottom Orphan Tray. Move masks between source rows and the tray using intuitive click-and-assign actions.
- **Diagnostic Reports & Atlases** — Generates plain text diagnostics tracking low-confidence, ambiguous, or overflow assignments, and builds aspect-ratio-preserving composite JPEG gallery grids.

---

### Workspace Directory Layout

LVS Mask Gallery operates relative to your active LVS workspace folder:

```
workspace/
├── ingest.db              # Ingested metadata (HED edge maps, reference stems)
├── select/                # Source photographs (required reference targets)
├── edits/output/          # Edited outputs (optional tertiary verification)
├── masks/                 # Input Gemini masks (targets for matcher & renames)
│   ├── .lvs_state.json    # Saved session matching state (relative paths)
│   ├── _diagnostics/      # Diagnostics output reports (.txt + .json)
│   └── gallery/           # Output composite JPEG grid atlases
└── edit.db                # Downstream database (holds final mask match records)
```

---

### System Requirements

#### Minimum
- Python 3.9+
- 4 GB RAM
- 1080p display resolution (for comfortable multi-column layout)

#### Recommended
- SSD storage (improves matching phase image read times)
- Modern multi-core CPU (for parallelized edge detection and watermark cleaning)

---

### Dependencies

Requires standard scientific python and image libraries:
```bash
pip install opencv-python numpy Pillow
```

---

### Installation & Launch

```bash
# 1. Navigate to the gallery directory
cd /home/user/Documents/new/LVS_mask_gallery

# 2. Set up virtual environment and install dependencies
python3 -m venv venv
source venv/bin/activate
pip install opencv-python numpy Pillow

# 3. Launch the matching GUI
python lvs_mask_gallery.py
```

#### Headless Execution (CI/Automation)
If you want to run the matching pipeline, strip watermarks, output diagnostics, and commit renames without opening the graphical interface:
```bash
python lvs_mask_gallery.py --headless
```

---

### Keyboard & Mouse Interactions

| Action | Control / Gesture | Description |
|---|---|---|
| **Select Mask** | Left Click | Selects a mask cell in a source row or the Orphan Tray |
| **Move/Assign** | Left Click Row Header | Assigns the currently selected mask(s) to that source row |
| **Orphan Mask** | Second Left Click | Clicking an already-selected assigned mask moves it to the Orphan Tray |
| **Multi-Select** | `Ctrl` + Left Click | Selects multiple separate mask cells |
| **Range-Select** | `Shift` + Left Click | Selects a range of mask cells in a container |
| **Zoom View** | Double Click Mask | Opens a standalone Zoom window |
| **Zoom Level** | Mouse Scroll Wheel | Adjusts zoom scale in the Zoom window |

---

### Developer Gotchas & Architectural Rules

> [!IMPORTANT]
> Keep these structural constraints in mind before modifying or refactoring the gallery modules:

1. **Source Preview Requirement**: A stem *must* have an image file inside the `select/` directory to receive masks. Stems without previews are excluded from match targets, even if HED or edit records exist.
2. **Watermark Hygiene Guard**: The "♻ Obliterate Google" checkbox is a mandatory safety step. If unchecked in the UI, a warning is shown and the setting is automatically restored to enabled.
3. **No Orphan Subdirectories**: Unlike older iterations, matched orphans remain inside the `masks/` root directory under their original filenames. Only confirmed matches are renamed to `{stem}_mask_{N}.png` in-place.
4. **Workspace Portability**: Stored state paths in `.lvs_state.json` are written relative to the `masks/` folder. The state manager implements a multi-strategy "Path Healing" routine to automatically resolve absolute paths when workspaces are moved across systems.
5. **Mask Limit per Source**: The matcher and state logic enforces a strict cardinality limit of **12** masks per source photo. Excess masks are automatically sent back to the orphan list.

---

### License
```
AGPLv3 — GNU Affero General Public License v3
Copyright (C) 2026 ArcticWinter
```
