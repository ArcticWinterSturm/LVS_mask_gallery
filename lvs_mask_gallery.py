#!/usr/bin/env python3
"""
LVS Mask Gallery  v0.3.2
Match Gemini-generated masks to source images via HED edge maps.
Review assignments, correct mismatches, commit renames, build gallery atlas.

v0.3.2 fixes:
  • HED maps only loaded for stems that exist in select/ — no more "pulling HED
    for images that don't exist" or orphan HED decode errors.
  • Diagnostics renamed → gallery_diagnostic; single .txt file, no HTML bloat.
  • Gallery background changed to 18% grey (46,46,46), no frame outlines
    around cells — only GUTTER_PX gap separation between items.
  • cursor='no' removed (invalid on Linux/X11 — caused startup crash).
  • Diagnostics button always checks <masks_dir>/_diagnostics/ as fallback.
  • Watermark removal results tracked, stored in state, shown in diag report.
  • commit_renames no longer moves orphans to _orphans/ subdirectory.
  • State manager v0.3.2 stores wm_results.

AGPL-3.0 — LVS Mask Gallery
"""

from __future__ import annotations

import io
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path
from collections import defaultdict

import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import numpy as np
from PIL import Image, ImageTk

sys.path.insert(0, str(Path(__file__).parent))
import matcher_core as mc
import state_manager as sm
import gallery_builder as gb
import gallery_diagnostic as gd

# ── IDENTITY ─────────────────────────────────────────────────────────────────
APP_NAME  = "LVS Mask Gallery"
VERSION   = "1.0.2"
CODENAME  = "eidolon"
DEVELOPER = "ArcticWinter"

# ── CATPPUCCIN MOCHA palette ─────────────────────────────────────────────────
BG        = "#1e1e2e"
BG2       = "#2a2a3c"
BG3       = "#313244"
BG_ALT    = "#181825"
FG        = "#cdd6f4"
FG_DIM    = "#6c7086"
GREEN     = "#a6e3a1"
RED       = "#f38ba8"
YELLOW    = "#f9e2af"
BLUE      = "#89b4fa"
ORANGE    = "#fab387"
PURPLE    = "#cba6f7"
TEAL      = "#94e2d5"
LAVENDER  = "#b4befe"

ROW_BG       = BG
ROW_BG_ALT   = BG_ALT
HEADER_BG    = "#11111b"
CANVAS_BG    = "#13131f"
ORPHAN_BG    = "#1e1218"
ACCENT       = BLUE
SEL_RING     = LAVENDER
TARGET_TINT  = "#1e2a3c"
BORDER_DIM   = "#313244"
BORDER_MED   = "#45475a"

CONF_GREEN  = mc.AUTO_CONF
CONF_YELLOW = mc.MIN_CONF

THUMB_MASK_MAX  = (84, 112)
THUMB_HED_MAX   = (88, 117)
THUMB_PREV_MAX  = (100, 133)
MASKS_PER_ROW   = 6


def _conf_colour(c: float) -> str:
    if c >= CONF_GREEN:  return GREEN
    if c >= CONF_YELLOW: return YELLOW
    return RED


# ── ASPECT-PRESERVING THUMBNAIL CACHE ─────────────────────────────────────────
_thumb_cache: dict[str, ImageTk.PhotoImage] = {}


def make_aspect_thumb(path: Path | None, max_w: int, max_h: int,
                      tint_grey: bool = False) -> ImageTk.PhotoImage:
    key = f"{path}:{max_w}:{max_h}:{tint_grey}"
    if key in _thumb_cache:
        return _thumb_cache[key]
    try:
        img = Image.open(path).convert('RGB')
    except Exception:
        img = Image.new('RGB', (max_w, max_h), (45, 45, 58))
    if tint_grey:
        img = img.convert('L').convert('RGB')
    img.thumbnail((max_w, max_h), Image.LANCZOS)
    photo = ImageTk.PhotoImage(img)
    _thumb_cache[key] = photo
    return photo


def make_hed_thumb(hex_data: str, enc: str, max_w: int, max_h: int) -> ImageTk.PhotoImage:
    key = f"hed:{hex_data[:16]}:{max_w}:{max_h}"
    if key in _thumb_cache:
        return _thumb_cache[key]
    import binascii, base64 as b64mod
    try:
        raw = binascii.unhexlify(hex_data) if enc == 'hex' else b64mod.b64decode(hex_data)
        img = Image.open(io.BytesIO(raw)).convert('L').convert('RGB')
        img.thumbnail((max_w, max_h), Image.LANCZOS)
    except Exception:
        img = Image.new('RGB', (max_w, max_h), (40, 20, 20))
    photo = ImageTk.PhotoImage(img)
    _thumb_cache[key] = photo
    return photo


def clear_thumb_cache():
    _thumb_cache.clear()


# ── ZOOM DIALOG ──────────────────────────────────────────────────────────────

class ZoomDialog(tk.Toplevel):
    def __init__(self, parent: tk.Widget, path: Path, title_hint: str = ''):
        super().__init__(parent)
        self.title(f"Zoom — {title_hint or path.name}")
        self.geometry("1200x900")
        self.configure(bg=HEADER_BG)
        self.transient(parent.winfo_toplevel())
        self.path = Path(path)
        self._img: Image.Image | None = None
        self._photo: ImageTk.PhotoImage | None = None
        self._scale = 1.0
        self._fit = True
        self._build_ui()
        self._load()
        self.bind('<Configure>', lambda e: self._render())
        self.bind('<MouseWheel>', self._wheel)
        self.bind('<Button-4>', lambda e: self._zoom(0.15))
        self.bind('<Button-5>', lambda e: self._zoom(-0.15))
        self.bind('<plus>', lambda e: self._zoom(0.25))
        self.bind('<minus>', lambda e: self._zoom(-0.25))
        self.bind('<KP_Add>', lambda e: self._zoom(0.25))
        self.bind('<KP_Subtract>', lambda e: self._zoom(-0.25))
        self.bind('<Escape>', lambda e: self.destroy())

    def _build_ui(self):
        self._canvas = tk.Canvas(self, bg=CANVAS_BG, highlightthickness=0)
        self._canvas.pack(fill='both', expand=True)
        bar = tk.Frame(self, bg=HEADER_BG, padx=6, pady=4)
        bar.pack(fill='x', side='bottom')
        for txt, cmd in [
            ('−', lambda: self._zoom(-0.25)),
            ('+', lambda: self._zoom(0.25)),
            ('Fit', self._fit_view),
            ('1:1', self._one_to_one),
        ]:
            tk.Button(bar, text=txt, bg=BG3, fg=FG, relief='flat',
                      font=('Segoe UI', 10, 'bold'), command=cmd,
                      padx=10, pady=2).pack(side='left', padx=2)
        self._info = tk.StringVar(value='')
        tk.Label(bar, textvariable=self._info, bg=HEADER_BG, fg=FG_DIM,
                 font=('Segoe UI', 9)).pack(side='right', padx=8)

    def _load(self):
        try:
            self._img = Image.open(self.path)
        except Exception:
            self._img = Image.new('RGB', (400, 400), (60, 20, 20))
        self._fit = True
        self._render()

    def _zoom(self, delta: float):
        self._fit = False
        self._scale = max(0.05, min(10.0, self._scale + delta))
        self._render()

    def _fit_view(self):
        self._fit = True
        self._render()

    def _one_to_one(self):
        self._fit = False
        self._scale = 1.0
        self._render()

    def _wheel(self, event):
        if event.num == 4:
            self._zoom(0.15)
        elif event.num == 5:
            self._zoom(-0.15)
        else:
            self._zoom(0.25 if event.delta > 0 else -0.25)

    def _render(self, _event=None):
        if self._img is None:
            return
        cw = max(100, self._canvas.winfo_width())
        ch = max(100, self._canvas.winfo_height())
        if self._fit:
            scale = min(cw / self._img.width, ch / self._img.height, 5.0)
        else:
            scale = self._scale
        w = max(1, int(self._img.width * scale))
        h = max(1, int(self._img.height * scale))
        resized = self._img.resize((w, h), Image.LANCZOS)
        self._photo = ImageTk.PhotoImage(resized)
        self._canvas.delete('all')
        self._canvas.create_image(cw // 2, ch // 2, image=self._photo, anchor='center')
        self._info.set(f"{self.path.name}  |  {self._img.size[0]}×{self._img.size[1]}  |  zoom {scale:.2f}x")


# ── TOOLTIP ──────────────────────────────────────────────────────────────────

class Tooltip:
    _active: Tooltip | None = None

    def __init__(self, widget: tk.Widget, text_fn):
        self._w  = widget
        self._fn = text_fn
        self._id = None
        self._win: tk.Toplevel | None = None
        widget.bind('<Enter>', self._schedule, add='+')
        widget.bind('<Leave>', self._cancel,   add='+')
        widget.bind('<ButtonPress>', self._cancel, add='+')

    def _schedule(self, _e=None):
        self._cancel()
        self._id = self._w.after(700, self._show)

    def _cancel(self, _e=None):
        if self._id:
            self._w.after_cancel(self._id)
            self._id = None
        if self._win:
            self._win.destroy()
            self._win = None

    def _show(self):
        if self._win:
            return
        x = self._w.winfo_rootx() + 10
        y = self._w.winfo_rooty() + self._w.winfo_height() + 4
        self._win = tk.Toplevel(self._w)
        self._win.wm_overrideredirect(True)
        self._win.wm_geometry(f'+{x}+{y}')
        tk.Label(self._win, text=self._fn(), bg='#2a2a3c', fg=FG,
                 font=('Segoe UI', 8), padx=6, pady=3, relief='flat').pack()


# ── STYLE SETUP ────────────────────────────────────────────────────────────────

def apply_style(root: tk.Tk):
    s = ttk.Style(root)
    s.theme_use('clam')
    s.configure('.', background=BG, foreground=FG,
                fieldbackground=BG2, bordercolor=BG3, troughcolor=BG3,
                selectbackground=BLUE, selectforeground=BG)
    s.configure('TFrame',       background=BG)
    s.configure('TLabel',       background=BG, foreground=FG)
    s.configure('TScrollbar',   background=BG3, troughcolor=BG, arrowcolor=FG_DIM,
                bordercolor=BG3, relief='flat')
    s.map('TScrollbar', background=[('active', BORDER_MED)])
    s.configure('TProgressbar', background=BLUE, troughcolor=BG3,
                bordercolor=BG3, lightcolor=BLUE, darkcolor=BLUE)

    for name, bg_idle, fg_idle, bg_active in [
        ('Accent.TButton',  '#2a3a5c',    BLUE,   BLUE),
        ('Green.TButton',   '#1e3a24',    GREEN,  GREEN),
        ('Red.TButton',     '#3a1e22',    RED,    RED),
        ('Yellow.TButton',  '#3a3018',    YELLOW, YELLOW),
        ('Dim.TButton',     BG3,          FG_DIM, FG),
    ]:
        s.configure(name, background=bg_idle, foreground=fg_idle,
                    padding=(12, 5), borderwidth=0, focusthickness=0,
                    relief='flat', font=('Segoe UI', 9))
        s.map(name,
              background=[('active', bg_active), ('disabled', BG2)],
              foreground=[('active', BG),         ('disabled', FG_DIM)])

    s.configure('TButton', padding=(10, 4), borderwidth=0,
                relief='flat', background=BG3, foreground=FG)
    s.map('TButton', background=[('active', BG2)], foreground=[('active', FG)])


# ── ASPECT-PRESERVING MASK CELL ───────────────────────────────────────────────

class MaskCell(tk.Frame):
    def __init__(self, parent, fname: str, mask_path: Path,
                 conf: float, reason: str, on_click,
                 max_size: tuple[int, int] = THUMB_MASK_MAX,
                 bg: str = ROW_BG, is_orphan: bool = False, **kw):
        super().__init__(parent, bg=bg, **kw)
        self.fname     = fname
        self.path      = mask_path
        self.conf      = conf
        self.reason    = reason
        self.selected  = False
        self._max_w, self._max_h = max_size
        self._bg       = bg
        self._on_click = on_click
        self.is_orphan = is_orphan
        self._build()

    def _build(self):
        ring = _conf_colour(self.conf)
        self.configure(highlightthickness=2, highlightbackground=ring,
                       bd=0, relief='flat', cursor='hand2')

        self._photo = make_aspect_thumb(self.path, self._max_w, self._max_h)
        img_lbl = tk.Label(self, image=self._photo, bg=self._bg, cursor='hand2')
        img_lbl.pack(side='top', pady=(2, 0))
        img_lbl.bind('<Double-Button-1>', lambda e: ZoomDialog(self, self.path, self.fname))

        pct_text = "" if self.is_orphan else f"{self.conf*100:.0f}%"
        self._pct_lbl = tk.Label(
            self, text=pct_text,
            bg=self._bg, fg=ring, font=('Segoe UI', 7),
        )
        self._pct_lbl.pack(side='top')

        for w in (self, img_lbl, self._pct_lbl):
            w.bind('<Button-1>', self._click)

        Tooltip(self, lambda: f"{self.fname}\n{self.reason}  {self.conf*100:.0f}%")

    def _click(self, event):
        self._on_click(self, event)
        return 'break'

    def set_selected(self, on: bool):
        self.selected = on
        try:
            if on:
                self.configure(highlightbackground=SEL_RING, highlightthickness=3)
            else:
                border_color = TEAL if self.conf >= 0.999 and not self.is_orphan else _conf_colour(self.conf)
                self.configure(highlightbackground=border_color,
                               highlightthickness=2)
        except tk.TclError:
            pass

    def mark_user(self):
        pct_text = "" if self.is_orphan else f"{self.conf*100:.0f}%"
        self._pct_lbl.configure(text=pct_text, fg=TEAL)
        self.configure(highlightbackground=TEAL)


# ── SOURCE ROW ─────────────────────────────────────────────────────────────────

class SourceRow(tk.Frame):
    def __init__(self, parent, stem: str,
                 hed_data: tuple[str, str] | None,
                 select_path: Path | None,
                 masks_dir: Path,
                 assignments: dict,
                 on_cell_click, on_header_click,
                 bg: str = ROW_BG, **kw):
        super().__init__(parent, bg=bg, bd=0, relief='flat', **kw)
        self.stem           = stem
        self._masks_dir     = masks_dir
        self._assignments   = assignments
        self._on_cell_click = on_cell_click
        self._on_hdr_click  = on_header_click
        self._cells: dict[str, MaskCell] = {}
        self._hed_data      = hed_data
        self._sel_path      = select_path
        self._bg            = bg
        self._target_mode   = False
        self._build()

    def _build(self):
        self.columnconfigure(2, weight=1)

        hdr = tk.Frame(self, bg=self._bg, cursor='hand2')
        hdr.grid(row=0, column=0, rowspan=2, sticky='ns', padx=(6, 0), pady=4)
        hdr.bind('<Button-1>', lambda e: self._on_hdr_click(self.stem))

        is_first = True

        # 1. HED Display (only show if actually present)
        if self._hed_data and self._hed_data[0]:
            hex_s, enc = self._hed_data
            self._hed_photo = make_hed_thumb(hex_s, enc, *THUMB_HED_MAX)
            hed_container = tk.Frame(hdr, width=THUMB_HED_MAX[0], height=THUMB_HED_MAX[1], bg=self._bg)
            hed_container.pack_propagate(False)
            hed_container.pack(side='left', padx=0)
            
            hed_lbl = tk.Label(hed_container, image=self._hed_photo, bg=self._bg, cursor='hand2')
            hed_lbl.pack(expand=True)
            hed_lbl.bind('<Button-1>', lambda e: self._on_hdr_click(self.stem))
            
            tk.Label(hed_container, text='HED', bg=self._bg, fg=FG_DIM,
                     font=('Segoe UI', 7)).place(relx=0.0, rely=1.0, anchor='sw')
            is_first = False

        # 2. Select (Unedited) Display (only show if actually present)
        if self._sel_path:
            self._prev_photo = make_aspect_thumb(self._sel_path, *THUMB_PREV_MAX)
            prev_container = tk.Frame(hdr, width=THUMB_PREV_MAX[0], height=THUMB_PREV_MAX[1], bg=self._bg)
            prev_container.pack_propagate(False)
            
            padx = (4, 0) if not is_first else 0
            prev_container.pack(side='left', padx=padx)
            
            prev_lbl = tk.Label(prev_container, image=self._prev_photo, bg=self._bg, cursor='hand2')
            prev_lbl.pack(expand=True)
            prev_lbl.bind('<Button-1>', lambda e: self._on_hdr_click(self.stem))
            prev_lbl.bind('<Double-Button-1>', lambda e: ZoomDialog(self, self._sel_path, self.stem))
            is_first = False

        # 3. Edits/Output (Edited) Display (only show if actually present)
        masks_parent = self._masks_dir.parent if self._masks_dir else Path("/home/user/lvs_mask_gallery")
        edits_dir = masks_parent / "edits" / "output"
        if not edits_dir.exists():
            edits_dir = Path("/home/user/lvs_mask_gallery/edits/output")
            
        self.edit_path = None
        if edits_dir.exists():
            possible_exts = ['.jpg', '.jpeg', '.png', '.JPG', '.PNG']
            for ext in possible_exts:
                p = edits_dir / f"{self.stem}_edited{ext}"
                if p.exists():
                    self.edit_path = p
                    break
            if not self.edit_path:
                try:
                    for f in edits_dir.iterdir():
                        if f.is_file() and f.stem.upper() == f"{self.stem.upper()}_EDITED":
                            self.edit_path = f
                            break
                except Exception:
                    pass

        if self.edit_path:
            self._edit_photo = make_aspect_thumb(self.edit_path, *THUMB_PREV_MAX)
            edit_container = tk.Frame(hdr, width=THUMB_PREV_MAX[0], height=THUMB_PREV_MAX[1], bg=self._bg)
            edit_container.pack_propagate(False)
            
            padx = (4, 0) if not is_first else 0
            edit_container.pack(side='left', padx=padx)
            
            edit_lbl = tk.Label(edit_container, image=self._edit_photo, bg=self._bg, cursor='hand2')
            edit_lbl.pack(expand=True)
            edit_lbl.bind('<Button-1>', lambda e: self._on_hdr_click(self.stem))
            edit_lbl.bind('<Double-Button-1>', lambda e: ZoomDialog(self, self.edit_path, f"{self.stem}_edited"))

        tk.Frame(self, bg=BORDER_DIM, width=1).grid(
            row=0, column=1, rowspan=2, sticky='ns', padx=4, pady=4)

        info = tk.Frame(self, bg=self._bg, cursor='hand2')
        info.grid(row=0, column=2, sticky='ew', padx=(4, 8), pady=(6, 0))
        info.bind('<Button-1>', lambda e: self._on_hdr_click(self.stem))

        self._stem_lbl = tk.Label(
            info, text=self.stem,
            bg=self._bg, fg=FG, font=('Segoe UI', 9, 'bold'),
            cursor='hand2',
        )
        self._stem_lbl.pack(side='left')
        self._stem_lbl.bind('<Button-1>', lambda e: self._on_hdr_click(self.stem))

        self._badge = tk.Label(
            info, text='0/12',
            bg=self._bg, fg=FG_DIM, font=('Segoe UI', 8),
            cursor='hand2',
        )
        self._badge.pack(side='left', padx=(8, 0))
        self._badge.bind('<Button-1>', lambda e: self._on_hdr_click(self.stem))

        self.bind('<Button-1>', lambda e: self._on_hdr_click(self.stem))

        self._mask_frame = tk.Frame(self, bg=self._bg)
        self._mask_frame.grid(row=1, column=2, sticky='ew', padx=(4, 8), pady=(0, 6))
        self._mask_frame.bind('<Button-1>', lambda e: self._on_hdr_click(self.stem))

        self._empty_lbl = tk.Label(
            self._mask_frame, text='no masks assigned',
            bg=self._bg, fg=BORDER_MED, font=('Segoe UI', 8, 'italic'),
            cursor='hand2',
        )
        self._empty_lbl.bind('<Button-1>', lambda e: self._on_hdr_click(self.stem))

        self.refresh()

    def refresh(self):
        for c in list(self._cells.values()):
            c.destroy()
        self._cells.clear()

        mine = [
            (fn, a) for fn, a in self._assignments.items()
            if a['source'] == self.stem
        ]
        # Sort: confidence descending, then mtime ascending
        mine.sort(key=lambda x: (-x[1].get('confidence', 0.0), self._mtime(x[0], x[1])))

        n = len(mine)
        self._badge.configure(
            text=f"{n}/12",
            fg=(RED if n > 12 else (GREEN if n > 0 else FG_DIM)),
        )

        if not mine:
            self._empty_lbl.grid(row=0, column=0, padx=4, pady=4)
            return
        self._empty_lbl.grid_remove()

        for idx, (fn, a) in enumerate(mine):
            row_i = idx // MASKS_PER_ROW
            col_i = idx %  MASKS_PER_ROW
            actual_fn = a.get('renamed_to', fn)
            cell = MaskCell(
                self._mask_frame,
                fname=fn,
                mask_path=self._masks_dir / actual_fn,
                conf=a.get('confidence', 0.0),
                reason=a.get('reason', ''),
                on_click=self._on_cell_click,
                max_size=THUMB_MASK_MAX,
                bg=self._bg,
                is_orphan=False,
            )
            cell.grid(row=row_i, column=col_i, padx=2, pady=2)
            if a.get('user_overridden'):
                cell.mark_user()
            self._cells[fn] = cell

    def _mtime(self, fn: str, a: dict) -> float:
        actual_fn = a.get('renamed_to', fn)
        p = self._masks_dir / actual_fn
        try:
            return p.stat().st_mtime
        except OSError:
            return 0.0

    def set_target_mode(self, on: bool):
        self._target_mode = on
        tint = TARGET_TINT if on else self._bg
        self.configure(bg=tint)
        self._mask_frame.configure(bg=tint)
        self._stem_lbl.configure(bg=tint)
        self._badge.configure(bg=tint)
        self._empty_lbl.configure(bg=tint)

    def deselect_all(self):
        for c in self._cells.values():
            c.set_selected(False)

    @property
    def mask_count(self) -> int:
        return sum(1 for a in self._assignments.values()
                   if a['source'] == self.stem)


# ── ORPHAN TRAY ──────────────────────────────────────────────────────────────

class OrphanTray(tk.Frame):
    def __init__(self, parent, masks_dir: Path, assignments: dict,
                 on_cell_click, on_bg_click, **kw):
        super().__init__(parent, bg=ORPHAN_BG, **kw)
        self._masks_dir    = masks_dir
        self._assignments  = assignments
        self._on_cell_click = on_cell_click
        self._on_bg_click   = on_bg_click
        self._cells: dict[str, MaskCell] = {}
        self._build()

    def _build(self):
        hdr = tk.Frame(self, bg=ORPHAN_BG)
        hdr.pack(fill='x', padx=8, pady=(4, 2))

        tk.Label(hdr, text='⚠  Orphan / Unmatched',
                 bg=ORPHAN_BG, fg=YELLOW,
                 font=('Segoe UI', 9, 'bold')).pack(side='left')
        self._count_lbl = tk.Label(hdr, text='', bg=ORPHAN_BG, fg=FG_DIM,
                                   font=('Segoe UI', 8))
        self._count_lbl.pack(side='left', padx=8)
        tk.Label(hdr, text='← click here or any row header to assign',
                 bg=ORPHAN_BG, fg=FG_DIM, font=('Segoe UI', 7, 'italic')).pack(side='right', padx=6)

        scroll_frame = tk.Frame(self, bg=ORPHAN_BG)
        scroll_frame.pack(fill='both', expand=True, padx=4, pady=(0, 4))

        hbar = ttk.Scrollbar(scroll_frame, orient='horizontal')
        hbar.pack(side='bottom', fill='x')

        self._canvas = tk.Canvas(
            scroll_frame, bg=ORPHAN_BG, height=THUMB_MASK_MAX[1] + 28,
            highlightthickness=0, xscrollcommand=hbar.set,
        )
        self._canvas.pack(side='top', fill='x')
        hbar.configure(command=self._canvas.xview)

        self._inner = tk.Frame(self._canvas, bg=ORPHAN_BG)
        self._canvas_win = self._canvas.create_window((0, 0), window=self._inner,
                                                       anchor='nw')
        self._inner.bind('<Configure>', self._on_inner_configure)
        self._canvas.bind('<Button-1>', lambda e: self._on_bg_click())
        self._inner.bind('<Button-1>',  lambda e: self._on_bg_click())

        for w in (self._canvas, self._inner):
            w.bind('<MouseWheel>', self._hscroll)
            w.bind('<Button-4>',  self._hscroll)
            w.bind('<Button-5>',  self._hscroll)

        self.refresh()

    def _on_inner_configure(self, _e=None):
        self._canvas.configure(scrollregion=self._canvas.bbox('all'))

    def _hscroll(self, event):
        if event.num == 4:
            self._canvas.xview_scroll(-1, 'units')
        elif event.num == 5:
            self._canvas.xview_scroll(1, 'units')
        else:
            self._canvas.xview_scroll(int(-1 * event.delta / 120), 'units')

    def refresh(self):
        for c in list(self._cells.values()):
            c.destroy()
        self._cells.clear()

        orphans = [
            (fn, a) for fn, a in self._assignments.items()
            if a['source'] == '_ORPHAN_'
        ]
        self._count_lbl.configure(text=f"({len(orphans)} masks)")

        for col, (fn, a) in enumerate(orphans):
            actual_fn = a.get('renamed_to', fn)
            cell = MaskCell(
                self._inner,
                fname=fn,
                mask_path=self._masks_dir / actual_fn,
                conf=a.get('confidence', 0.0),
                reason=a.get('reason', ''),
                on_click=self._on_cell_click,
                max_size=(68, 90),
                bg=ORPHAN_BG,
                is_orphan=True,
            )
            cell.grid(row=0, column=col, padx=2, pady=2)
            if a.get('user_overridden'):
                cell.mark_user()
            self._cells[fn] = cell


# ── MAIN WINDOW ───────────────────────────────────────────────────────────────

class LVSMaskGallery(tk.Tk):

    def __init__(self, db_path=None, masks_dir=None, select_dir=None, force_wm=False):
        super().__init__()
        self.title(f"{APP_NAME}  v{VERSION}")
        self.geometry("1440x900")
        self.minsize(1024, 640)
        self.configure(bg=HEADER_BG)

        apply_style(self)

        self._db_path     = db_path or ''
        self._masks_dir   = masks_dir or ''
        self._select_dir  = select_dir or ''
        self._force_wm    = force_wm
        self._state: dict | None   = None
        self._assignments: dict    = {}
        self._rows: dict[str, SourceRow] = {}
        self._orphan_tray: OrphanTray | None = None
        self._hed_raw: dict[str, tuple] = {}
        self._hed_meta: dict[str, dict] = {}
        self._sel_index: dict[str, Path] = {}
        self._last_diag_dir: Path | None = None
        # Watermark removal tracking
        self._wm_results: dict = {}

        self._sel_cell: MaskCell | None = None
        self._sel_row:  SourceRow | None = None
        self._selected_fnames: list[str] = []
        self._last_clicked_fname: str | None = None

        self._build_ui()
        self.bind('<Escape>', self._escape)
        self.after(80, self._autostart)

    # ── UI construction ───────────────────────────────────────────────────────

    def _build_ui(self):
        toolbar = tk.Frame(self, bg=HEADER_BG, pady=5)
        toolbar.pack(fill='x', side='top')

        tk.Label(toolbar, text=APP_NAME,
                 font=('Segoe UI', 12, 'bold'), bg=HEADER_BG, fg=BLUE).pack(
            side='left', padx=(14, 4))
        tk.Label(toolbar, text=f"v{VERSION}",
                 bg=HEADER_BG, fg=FG_DIM, font=('Segoe UI', 8)).pack(
            side='left', pady=2)

        # Eidolon premium status indicator glow badge
        self._glow_badge = tk.Frame(toolbar, bg="#2a2a3c", padx=8, pady=2)
        self._glow_badge.pack(side='left', padx=(14, 4))
        
        self._glow_dot = tk.Label(self._glow_badge, text="●", font=('Segoe UI', 10, 'bold'), bg="#2a2a3c", fg=RED)
        self._glow_dot.pack(side='left')
        
        self._glow_text = tk.Label(self._glow_badge, text="INITIALIZING", font=('Segoe UI', 8, 'bold'), bg="#2a2a3c", fg=FG)
        self._glow_text.pack(side='left', padx=(4, 0))

        rb = tk.Frame(toolbar, bg=HEADER_BG)
        rb.pack(side='right', padx=8)

        self._btns: dict[str, ttk.Button] = {}
        spec = [
            ('rerun',    '↺ Re-match',      'Accent.TButton',  self._rerun_matcher),
            ('commit',   '💾 Commit',        'Green.TButton',   self._do_commit),
            ('gallery',  '🖼 Build Galleries','Dim.TButton',    self._do_galleries),
            ('diag',     '📋 Diagnostics',   'Dim.TButton',     self._open_diagnostics),
            ('setup',    '⚙ Paths…',        'Dim.TButton',     self._open_paths_dialog),
        ]
        for key, label, style, cmd in spec:
            b = ttk.Button(rb, text=label, style=style, command=cmd)
            b.pack(side='left', padx=3)
            self._btns[key] = b

        self._wm_var = tk.BooleanVar(value=True)
        # cursor='no' removed — invalid on Linux/X11 (TclError), causing
        # startup crash. The checkbutton is purely cosmetic anyway.
        self._wm_chk = tk.Checkbutton(
            rb, text="♻ Obliterate Google", variable=self._wm_var,
            bg=HEADER_BG, fg=FG, selectcolor=BG3,
            activebackground=HEADER_BG, activeforeground=FG,
            font=('Segoe UI', 8),
        )
        self._wm_chk.pack(side='left', padx=(10, 3))
        self._wm_var.trace_add('write', self._wm_guard)

        self._ctx_frame = tk.Frame(self, bg=BG2, pady=3)
        self._ctx_frame.pack(fill='x')

        self._ctx_lbl = tk.Label(
            self._ctx_frame,
            text='Loading…',
            bg=BG2, fg=FG_DIM, font=('Segoe UI', 8),
            anchor='w',
        )
        self._ctx_lbl.pack(side='left', padx=10)

        self._sel_lbl = tk.Label(
            self._ctx_frame, text='',
            bg=BG2, fg=TEAL, font=('Segoe UI', 8, 'bold'),
        )
        self._sel_lbl.pack(side='right', padx=10)

        status_bar = tk.Frame(self, bg='#0a0a12', pady=2)
        status_bar.pack(fill='x', side='bottom')

        self._status_var = tk.StringVar(value='Starting…')
        tk.Label(status_bar, textvariable=self._status_var,
                 bg='#0a0a12', fg=FG_DIM, font=('Segoe UI', 8),
                 anchor='w').pack(side='left', padx=10)

        self._pbar = ttk.Progressbar(status_bar, length=220, mode='determinate',
                                     maximum=100)
        self._pbar.pack(side='right', padx=10, pady=2)

        self._match_stats = tk.Label(status_bar, text='', bg='#0a0a12', fg=FG_DIM,
                                     font=('Segoe UI', 8))
        self._match_stats.pack(side='right', padx=4)

        pane = tk.PanedWindow(self, orient='vertical', bg=BG3,
                              sashwidth=5, sashrelief='flat',
                              sashpad=0)
        pane.pack(fill='both', expand=True)

        list_outer = tk.Frame(pane, bg=CANVAS_BG)
        pane.add(list_outer, stretch='always', minsize=360)

        self._canvas = tk.Canvas(list_outer, bg=CANVAS_BG, highlightthickness=0)
        vsb = ttk.Scrollbar(list_outer, orient='vertical', command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side='right', fill='y')
        self._canvas.pack(side='left', fill='both', expand=True)

        self._scroll_frame = tk.Frame(self._canvas, bg=CANVAS_BG)
        self._canvas_win = self._canvas.create_window(
            (0, 0), window=self._scroll_frame, anchor='nw')
        self._scroll_frame.bind('<Configure>', self._on_scroll_configure)
        self._canvas.bind('<Configure>', self._on_canvas_resize)
        for seq in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
            self._canvas.bind(seq, self._vscroll)
            self._scroll_frame.bind(seq, self._vscroll)

        orphan_outer = tk.Frame(pane, bg=ORPHAN_BG)
        pane.add(orphan_outer, stretch='never', minsize=136)
        self._orphan_outer = orphan_outer

    # ── scroll helpers ────────────────────────────────────────────────────────

    def _on_scroll_configure(self, _e=None):
        self._canvas.configure(scrollregion=self._canvas.bbox('all'))

    def _on_canvas_resize(self, event):
        self._canvas.itemconfig(self._canvas_win, width=event.width)

    def _vscroll(self, event):
        if event.num == 4:
            self._canvas.yview_scroll(-1, 'units')
        elif event.num == 5:
            self._canvas.yview_scroll(1, 'units')
        else:
            self._canvas.yview_scroll(int(-1 * event.delta / 120), 'units')

    # ── startup ─────────────────────────────────────────────────────────────────

    def _autostart(self):
        # If paths are pre-populated via constructor (CLI args), use them!
        if self._db_path and self._masks_dir:
            state = sm.load_state(self._masks_dir)
            if state:
                self._db_path    = state['db_path']
                self._masks_dir  = state['masks_dir']
                self._select_dir = state.get('select_dir', '')
                self._assignments = state['assignments']
                self._state = state
                self._wm_results  = state.get('wm_results', {})
                self._status(f"Session resumed — {len(self._assignments)} masks", 1.0)
                self._ctx('Session resumed. Press ↺ Re-match to start fresh.')
                self._build_select_index()
                self._load_hed_raw()
                if state.get('diagnostics'):
                    diag_dir = Path(self._masks_dir) / '_diagnostics'
                    gd.save_report(state['diagnostics'], diag_dir,
                                   wm_results=self._wm_results)
                    self._last_diag_dir = diag_dir
                    jsons = sorted(diag_dir.glob('match_diag_*.json'))
                    if jsons:
                        state['last_diagnostics'] = str(jsons[-1])
                        sm.save_state(self._masks_dir, state)
                self._populate()
            else:
                self._status('Running matcher on specified workspace…', 0.0)
                self._build_select_index()
                self._load_hed_raw()
                self._run_matcher()
            return

        detected = autodetect_workspace()

        state = None
        if detected['masks']:
            state = sm.load_state(detected['masks'])

        if state:
            self._db_path    = state['db_path']
            self._masks_dir  = state['masks_dir']
            self._select_dir = state.get('select_dir', '')
            self._assignments = state['assignments']
            self._state = state
            self._wm_results  = state.get('wm_results', {})
            self._status(f"Session resumed — {len(self._assignments)} masks", 1.0)
            self._ctx('Session resumed. Press ↺ Re-match to start fresh.')
            self._build_select_index()
            self._load_hed_raw()
            # If diagnostics are baked into state, flush them to disk
            if state.get('diagnostics'):
                diag_dir = Path(self._masks_dir) / '_diagnostics'
                gd.save_report(state['diagnostics'], diag_dir,
                               wm_results=self._wm_results)
                self._last_diag_dir = diag_dir
                jsons = sorted(diag_dir.glob('match_diag_*.json'))
                if jsons:
                    state['last_diagnostics'] = str(jsons[-1])
                    sm.save_state(self._masks_dir, state)
            self._populate()
        elif detected['db'] and detected['masks'] and detected['select']:
            self._db_path    = detected['db']
            self._masks_dir  = detected['masks']
            self._select_dir = detected['select']
            self._status('Workspace found — running matcher…', 0.0)
            self._run_matcher()
        else:
            self._ctx('Could not auto-detect complete workspace. Set paths below.')
            self._open_paths_dialog()

    # ── paths dialog ──────────────────────────────────────────────────────────

    def _open_paths_dialog(self):
        detected = autodetect_workspace()
        dlg = PathsDialog(
            self,
            db      = self._db_path     or detected['db'],
            masks   = self._masks_dir   or detected['masks'],
            select  = self._select_dir  or detected['select'],
        )
        self.wait_window(dlg)
        if not dlg.result:
            return

        self._db_path    = dlg.result['db']
        self._masks_dir  = dlg.result['masks']
        self._select_dir = dlg.result['select']

        state = sm.load_state(self._masks_dir)
        if state and state.get('assignments'):
            if messagebox.askyesno(
                'Resume session?',
                f"Found saved session ({len(state['assignments'])} masks).\n"
                'Resume it?  (No = re-run matcher)',
                parent=self,
            ):
                self._assignments = state['assignments']
                self._state = state
                self._wm_results = state.get('wm_results', {})
                self._build_select_index()
                self._load_hed_raw()
                if state.get('diagnostics'):
                    diag_dir = Path(self._masks_dir) / '_diagnostics'
                    gd.save_report(state['diagnostics'], diag_dir,
                                   wm_results=self._wm_results)
                    self._last_diag_dir = diag_dir
                self._populate()
                self._status(f'Resumed — {len(self._assignments)} masks', 1.0)
                return

        self._run_matcher()

    # ── DB / filesystem loading ────────────────────────────────────────────────

    def _load_hed_raw(self):
        """
        Load HED edge maps from the DB, restricted to stems that have a
        corresponding image in select/.  This prevents errors from trying
        to render HED thumbnails for sources that don't exist on disk.
        """
        import sqlite3
        self._hed_raw.clear()
        self._hed_meta.clear()

        # Build the set of stems that exist in select/
        if not self._select_dir:
            return
        sd = Path(self._select_dir)
        if not sd.is_dir():
            return
        IMAGE_EXTS = mc.MASK_EXTS | {'.tif', '.tiff', '.bmp'}
        select_stems: set[str] = set()
        for f in sd.iterdir():
            if f.is_file() and f.suffix.lower() in IMAGE_EXTS:
                select_stems.add(f.stem.upper())

        if not select_stems:
            return

        try:
            conn = sqlite3.connect(self._db_path, timeout=10)
            conn.row_factory = sqlite3.Row
            rows = conn.execute("""
                SELECT p.edge_map_data, p.edge_map_encoding,
                       p.preview_path, f.file_name
                FROM previews p
                JOIN files f ON p.file_id = f.file_id
                WHERE p.edge_map_data IS NOT NULL
            """).fetchall()
            conn.close()
            for r in rows:
                stem = r['file_name'].rsplit('.', 1)[0]
                # Only keep HED for stems that exist in select/
                if stem.upper() not in select_stems:
                    continue
                self._hed_raw[stem]  = (
                    r['edge_map_data'] or '',
                    (r['edge_map_encoding'] or 'hex').lower(),
                )
                self._hed_meta[stem] = {
                    'preview_path': r['preview_path'],
                    'file_name':    r['file_name'],
                }
        except Exception as e:
            self._status(f'DB read error: {e}')

    def _build_select_index(self):
        self._sel_index.clear()
        if not self._select_dir:
            return
        sd = Path(self._select_dir)
        if not sd.is_dir():
            return
        IMAGE_EXTS = mc.MASK_EXTS | {'.tif', '.tiff', '.bmp'}
        for f in sd.iterdir():
            if f.is_file() and f.suffix.lower() in IMAGE_EXTS:
                self._sel_index[f.stem.upper()] = f

    def _select_path_for(self, stem: str) -> Path | None:
        p = self._sel_index.get(stem.upper())
        if p:
            return p
        for key, path in self._sel_index.items():
            if key.startswith(stem.upper()):
                return path
        return None

    def _edited_path_for(self, stem: str) -> Path | None:
        masks_parent = Path(self._masks_dir).parent if self._masks_dir else Path("/home/user/lvs_mask_gallery")
        edits_dir = masks_parent / "edits" / "output"
        if not edits_dir.exists():
            edits_dir = Path("/home/user/lvs_mask_gallery/edits/output")
        if not edits_dir.exists():
            return None
        
        possible_exts = ['.jpg', '.jpeg', '.png', '.JPG', '.PNG']
        for ext in possible_exts:
            p = edits_dir / f"{stem}_edited{ext}"
            if p.exists():
                return p
        try:
            for f in edits_dir.iterdir():
                if f.is_file() and f.stem.upper() == f"{stem.upper()}_EDITED":
                    return f
            for f in edits_dir.iterdir():
                if f.is_file() and f.stem.upper().startswith(f"{stem.upper()}_EDITED"):
                    return f
        except Exception:
            pass
        return None

    def _update_glow_status(self):
        # 1. Check if ingest.db is absent
        db_path = Path(self._db_path) if self._db_path else None
        db_exists = db_path.exists() if db_path else False
        
        if not db_exists:
            self._glow_dot.configure(fg=RED)
            self._glow_badge.configure(bg="#3d1e26")
            self._glow_dot.configure(bg="#3d1e26")
            self._glow_text.configure(text="DATABASE ABSENT", bg="#3d1e26", fg=RED)
            return

        # 2. Calculate HED matching status
        hed_stems = list(self._hed_raw.keys())
        
        if not hed_stems:
            self._glow_dot.configure(fg=YELLOW)
            self._glow_badge.configure(bg="#3c2f1e")
            self._glow_dot.configure(bg="#3c2f1e")
            self._glow_text.configure(text="NO HED INGESTED", bg="#3c2f1e", fg=YELLOW)
            return

        all_matched = True
        some_matched = False
        
        for stem in hed_stems:
            has_select = self._select_path_for(stem) is not None
            has_edited = self._edited_path_for(stem) is not None
            
            if has_select and has_edited:
                some_matched = True
            else:
                all_matched = False

        if all_matched:
            self._glow_dot.configure(fg=GREEN)
            self._glow_badge.configure(bg="#1e3a24")
            self._glow_dot.configure(bg="#1e3a24")
            self._glow_text.configure(text="EIDOLON COMPLETE", bg="#1e3a24", fg=GREEN)
        elif some_matched:
            self._glow_dot.configure(fg=YELLOW)
            self._glow_badge.configure(bg="#3c2f1e")
            self._glow_dot.configure(bg="#3c2f1e")
            self._glow_text.configure(text="PARTIAL MATCHES", bg="#3c2f1e", fg=YELLOW)
        else:
            self._glow_dot.configure(fg=RED)
            self._glow_badge.configure(bg="#3d1e26")
            self._glow_dot.configure(bg="#3d1e26")
            self._glow_text.configure(text="NO SELECT/EDITS MATCHED", bg="#3d1e26", fg=RED)

    # ── matcher ─────────────────────────────────────────────────────────────────

    def _run_matcher(self):
        self._clear_ui()
        self._show_loading()
        threading.Thread(target=self._matcher_worker, daemon=True).start()

    def _rerun_matcher(self):
        if not self._db_path or not self._masks_dir:
            messagebox.showinfo('No workspace', 'Set paths first (⚙ Paths…).')
            return
        if self._assignments and not messagebox.askyesno(
            'Re-run matcher?',
            'This will discard all current assignments and user overrides.\n'
            'Continue?',
        ):
            return
        self._assignments.clear()
        self._state = None
        self._wm_results = {}
        self._run_matcher()

    def _matcher_worker(self):
        def prog(msg: str, pct: float):
            self.after(0, lambda: self._status(msg, pct))

        # Reset watermark results at start of run
        self._wm_results = {
            'attempted': False,
            'sampled': 0,
            'hits': 0,
            'threshold': 2,
            'fired': False,
            'cleaned': 0,
            'error': 'none',
        }

        try:
            prog('Loading HED maps from DB…', 0.02)

            # Build select index synchronously on worker thread to avoid race conditions
            self._build_select_index()
            if not self._select_dir:
                self.after(0, lambda: messagebox.showwarning(
                    'Missing select/ folder',
                    'select/ is required to restrict HED sources.\n'
                    'Set it in ⚙ Paths…',
                ))
                self.after(0, lambda: self._status('Stopped: select/ required'))
                return

            select_stems = set(self._sel_index.keys())
            if not select_stems:
                self.after(0, lambda: messagebox.showwarning(
                    'Empty select/',
                    'select/ folder exists but contains no images.',
                ))
                self.after(0, lambda: self._status('Stopped: empty select/'))
                return

            heds_dict, meta = mc.load_heds_from_db(self._db_path, select_stems)
            self._load_hed_raw()
            self._hed_meta = meta

            if not heds_dict:
                self.after(0, lambda: self._status('No HED maps found. Proceeding with manual match tray.', 0.5))

            # ── Watermark obliteration (optional but mandatory) ──
            if self._wm_var.get():
                self._wm_results['attempted'] = True
                from watermark_remover import sample_and_remove_all
                try:
                    import random
                    import cv2
                    # Count total masks
                    mask_files = [
                        p for ext in mc.MASK_EXTS
                        for p in Path(self._masks_dir).glob(f"*{ext}")
                        if "_mask_" not in p.stem
                    ]
                    total_masks = len(mask_files)
                    sample_size = min(5, total_masks)
                    sampled = mask_files[:sample_size] if total_masks <= 10 else random.sample(mask_files, sample_size)
                    self._wm_results['sampled'] = len(sampled)
                    self._wm_results['total_masks'] = total_masks

                    # Run sample detection manually so we can track hits
                    from watermark_remover import WatermarkRemover
                    engine = WatermarkRemover()
                    hits = 0
                    for p in sampled:
                        img = cv2.imread(str(p))
                        if img is not None:
                            res = engine.detect(img)
                            if res.confidence >= 0.30:
                                hits += 1
                    self._wm_results['hits'] = hits

                    if hits >= 2 or self._force_wm:
                        self._wm_results['fired'] = True
                        if self._force_wm and hits < 2:
                            prog("[wm] Watermark removal forced — cleaning all masks...", 0.08)
                        sample_and_remove_all(Path(self._masks_dir), lambda m: prog(m, 0.08), force=True)
                        # Count cleaned (re-check files after removal)
                        cleaned = 0
                        for p in mask_files:
                            img = cv2.imread(str(p))
                            if img is not None:
                                res = engine.detect(img)
                                if res.confidence < 0.30:
                                    cleaned += 1
                        self._wm_results['cleaned'] = cleaned
                        prog(f"Watermark removal: {hits}/{sample_size} detected, "
                             f"{cleaned}/{total_masks} cleaned", 0.10)
                    else:
                        self._wm_results['fired'] = False
                        prog(f"Watermark check: only {hits}/{sample_size} positive — below threshold, skipped", 0.10)
                except Exception as wm_err:
                    self._wm_results['error'] = str(wm_err)
                    import traceback
                    print(f"[wm] Watermark removal failed: {wm_err}\n{traceback.format_exc()}")

            prog(f'Loaded {len(heds_dict)} HED maps — matching…', 0.12)
            assignments, _, diagnostics = mc.run_matcher(
                heds_dict, self._masks_dir,
                select_dir=self._select_dir,
                progress_cb=prog,
            )

            # Persist diagnostics to disk (single .txt – includes watermark info)
            diag_dir = Path(self._masks_dir) / '_diagnostics'
            gd.save_report(diagnostics, diag_dir,
                           wm_results=self._wm_results)
            self._last_diag_dir = diag_dir
            diag_files = sorted(diag_dir.glob('match_diag_*.json'))
            last_diag = str(diag_files[-1]) if diag_files else ''

            self._assignments = assignments
            self._state = sm.build_fresh_state(
                self._db_path, self._masks_dir,
                self._select_dir, assignments,
                diagnostics=diagnostics,
                diagnostics_path=last_diag,
                wm_results=self._wm_results,
            )
            sm.save_state(self._masks_dir, self._state)

            n_matched = sum(1 for a in assignments.values() if a['source'] != '_ORPHAN_')
            n_orphaned = len(assignments) - n_matched

            self.after(0, self._populate)
            self.after(0, lambda: self._status(
                f'{n_matched} matched · {n_orphaned} orphaned · '
                f'{len(heds_dict)} sources', 1.0))
            self.after(0, lambda: self._update_stats(
                n_matched, n_orphaned, len(assignments)))

        except Exception as exc:
            import traceback
            tb = traceback.format_exc()
            self.after(0, lambda: self._status(f'Matcher error: {exc}'))
            self.after(0, lambda: messagebox.showerror('Matcher Error', tb))

    # ── UI population ─────────────────────────────────────────────────────────

    def _clear_ui(self):
        for w in self._scroll_frame.winfo_children():
            w.destroy()
        self._rows.clear()
        self._sel_cell = None
        self._sel_row  = None
        if self._orphan_tray:
            self._orphan_tray.destroy()
            self._orphan_tray = None

    def _show_loading(self):
        tk.Label(
            self._scroll_frame,
            text='Running matcher…',
            bg=CANVAS_BG, fg=FG_DIM, font=('Segoe UI', 11, 'italic'),
        ).pack(pady=40)

    def _ensure_all_masks_assigned(self):
        if not self._masks_dir:
            return
        md = Path(self._masks_dir)
        if not md.exists():
            return
        
        # Find all mask files using the canonical MASK_EXTS from matcher_core
        mask_files = []
        for ext in mc.MASK_EXTS:
            try:
                for p in md.glob(f"*{ext}"):
                    mask_files.append(p)
            except Exception:
                pass
                    
        unrenamed_masks = [p for p in mask_files if "_mask_" not in p.stem]
        if unrenamed_masks:
            final_files = unrenamed_masks
        else:
            final_files = mask_files

        # For any mask file not in assignments, add it as _ORPHAN_
        changed = False
        for p in final_files:
            fn = p.name
            if fn not in self._assignments:
                # Avoid duplicate mapping if it was already committed/renamed
                already_assigned = False
                for a in self._assignments.values():
                    if a.get('renamed_to') == fn:
                        already_assigned = True
                        break
                if already_assigned:
                    continue

                self._assignments[fn] = {
                    'source': '_ORPHAN_',
                    'confidence': 0.0,
                    'reason': 'unassigned',
                    'score': 0.0,
                    'sparse': False,
                    'user_overridden': False,
                }
                changed = True
        
        if changed and self._state:
            self._state['assignments'] = self._assignments
            sm.save_state(self._masks_dir, self._state)

    def _populate(self):
        self._ensure_all_masks_assigned()
        self._clear_ui()
        clear_thumb_cache()

        # Gather all possible stems from various inputs to ensure full coverage
        all_stems = set()
        
        # 1. Stems from the loaded database edge map cache
        all_stems.update(self._hed_raw.keys())
        
        # 2. Stems from the select (unedited) directory index
        all_stems.update(self._sel_index.keys())
        
        # 3. Stems from active mask assignments (to prevent any loss of context)
        for a in self._assignments.values():
            src = a.get('source', '_ORPHAN_')
            if src != '_ORPHAN_':
                all_stems.add(src)
                
        # 4. Stems from edits/output directory
        masks_parent = Path(self._masks_dir).parent if self._masks_dir else Path("/home/user/lvs_mask_gallery")
        edits_dir = masks_parent / "edits" / "output"
        if not edits_dir.exists():
            edits_dir = Path("/home/user/lvs_mask_gallery/edits/output")
            
        if edits_dir.exists():
            try:
                for f in edits_dir.iterdir():
                    if f.is_file() and "_edited" in f.name:
                        # Extract stem from file name (e.g. DSC_6843_edited.jpg -> DSC_6843)
                        stem = f.stem.replace("_edited", "")
                        all_stems.add(stem)
            except Exception:
                pass

        # Helper functions to determine match characteristics for sorting
        def has_hed_match(stem):
            return stem in self._hed_raw or self._hed_raw.get(stem) is not None

        def has_select_match(stem):
            return self._select_path_for(stem) is not None

        def has_edited_match(stem):
            return self._edited_path_for(stem) is not None

        # Tiered sorting categorization
        # Tier 1 (Priority 1): DB hit (HED exists) + 2 edits (select exists + edited output exists)
        # Tier 2 (Priority 2): 2 hits (select exists + edited output exists) but no HED
        # Tier 3 (Priority 3): Edited orphans (edited output exists, but no unedited select)
        # Tier 4 (Priority 4): Unedited no db match (unedited select exists, but no HED and no edited output)
        # Tier 5 (Priority 5): All other cases
        def sorting_key(stem):
            hed = has_hed_match(stem)
            sel = has_select_match(stem)
            edt = has_edited_match(stem)
            
            if hed and sel and edt:
                prio = 1
            elif (not hed) and sel and edt:
                prio = 2
            elif edt and (not sel):
                prio = 3
            elif sel and (not hed) and (not edt):
                prio = 4
            else:
                prio = 5
            return (prio, stem.upper())

        # Perform the tiered sorting
        sources = sorted(all_stems, key=sorting_key)

        for i, stem in enumerate(sources):
            bg = ROW_BG if i % 2 == 0 else ROW_BG_ALT
            hed = self._hed_raw.get(stem)
            sel = self._select_path_for(stem)

            row = SourceRow(
                self._scroll_frame,
                stem=stem,
                hed_data=hed,
                select_path=sel,
                masks_dir=Path(self._masks_dir),
                assignments=self._assignments,
                on_cell_click=self._on_mask_clicked,
                on_header_click=self._on_row_header_clicked,
                bg=bg,
            )
            row.pack(fill='x', padx=2, pady=1)

            for seq in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
                row.bind(seq, self._vscroll)

            self._rows[stem] = row

        self._orphan_tray = OrphanTray(
            self._orphan_outer,
            masks_dir=Path(self._masks_dir),
            assignments=self._assignments,
            on_cell_click=self._on_mask_clicked,
            on_bg_click=self._on_orphan_drop,
        )
        self._orphan_tray.pack(fill='both', expand=True)

        n_matched  = sum(1 for a in self._assignments.values() if a['source'] != '_ORPHAN_')
        n_orphaned = len(self._assignments) - n_matched
        self._update_stats(n_matched, n_orphaned, len(self._assignments))
        self._ctx('Click a mask to select it, click again to orphan. Click a row header or Orphan tray to reassign.  [Esc] = cancel.  Double-click any image to zoom.')
        
        # Update the Eidolon premium status indicator glow
        self._update_glow_status()

    # ── selection & reassignment ──────────────────────────────────────────────

    def _escape(self, _e=None):
        self._deselect()

    def _deselect(self):
        self._selected_fnames.clear()
        self._last_clicked_fname = None
        if self._sel_cell:
            try:
                self._sel_cell.set_selected(False)
            except tk.TclError:
                pass
        self._sel_cell = None
        self._sel_row  = None
        self._sel_lbl.configure(text='')
        self._ctx('Click a mask to select it, click again to orphan. Click a row header or Orphan tray to reassign.  [Esc] = cancel.  Double-click any image to zoom.')
        self._clear_target_mode()

        for row in self._rows.values():
            for cell in row._cells.values():
                try:
                    cell.set_selected(False)
                except tk.TclError:
                    pass
        if self._orphan_tray:
            for cell in self._orphan_tray._cells.values():
                try:
                    cell.set_selected(False)
                except tk.TclError:
                    pass

    def _clear_target_mode(self):
        for row in self._rows.values():
            row.set_target_mode(False)

    def _update_selection_highlights(self):
        for row in self._rows.values():
            for fn, cell in row._cells.items():
                try:
                    cell.set_selected(fn in self._selected_fnames)
                except tk.TclError:
                    pass
                
        if self._orphan_tray:
            for fn, cell in self._orphan_tray._cells.items():
                try:
                    cell.set_selected(fn in self._selected_fnames)
                except tk.TclError:
                    pass

        if not self._selected_fnames:
            self._sel_lbl.configure(text='')
            self._sel_cell = None
            self._clear_target_mode()
        else:
            active_fn = self._selected_fnames[-1]
            active_cell = None
            if self._orphan_tray and active_fn in self._orphan_tray._cells:
                active_cell = self._orphan_tray._cells[active_fn]
            else:
                for row in self._rows.values():
                    if active_fn in row._cells:
                        active_cell = row._cells[active_fn]
                        break
            self._sel_cell = active_cell
            
            if len(self._selected_fnames) == 1:
                current_src = self._assignments.get(active_fn, {}).get('source', '?')
                self._sel_lbl.configure(text=f'● {active_fn}  →  {current_src}')
            else:
                self._sel_lbl.configure(text=f'● {len(self._selected_fnames)} masks selected')
                
            self._ctx('Selected. Click a row header / Orphan tray to move.  [Esc] = cancel.')
            
            for stem, row in self._rows.items():
                row.set_target_mode(True)

    def _on_mask_clicked(self, cell: MaskCell, event=None):
        fname = cell.fname
        is_ctrl = event and (event.state & 0x0004)
        is_shift = event and (event.state & 0x0001)

        container_fnames = []
        if self._orphan_tray and fname in self._orphan_tray._cells:
            container_fnames = list(self._orphan_tray._cells.keys())
        else:
            for row in self._rows.values():
                if fname in row._cells:
                    container_fnames = list(row._cells.keys())
                    break

        if is_shift and self._last_clicked_fname and self._last_clicked_fname in container_fnames:
            idx1 = container_fnames.index(self._last_clicked_fname)
            idx2 = container_fnames.index(fname)
            start_idx = min(idx1, idx2)
            end_idx = max(idx1, idx2)
            
            range_fnames = container_fnames[start_idx:end_idx+1]
            for fn in range_fnames:
                if fn not in self._selected_fnames:
                    self._selected_fnames.append(fn)
        elif is_ctrl:
            if fname in self._selected_fnames:
                self._selected_fnames.remove(fname)
            else:
                self._selected_fnames.append(fname)
                self._last_clicked_fname = fname
        else:
            if len(self._selected_fnames) == 1 and self._selected_fnames[0] == fname:
                current_src = self._assignments.get(fname, {}).get('source', '_ORPHAN_')
                if current_src != '_ORPHAN_':
                    self._selected_fnames.clear()
                    self._last_clicked_fname = None
                    self._sel_cell = None
                    self._orphan_mask(fname, current_src)
                    return
                self._deselect()
                return
            
            self._selected_fnames = [fname]
            self._last_clicked_fname = fname

        self._update_selection_highlights()

    def _orphan_mask(self, fname: str, current_src: str):
        """Move a mask from a source row straight to orphan."""
        self._assignments[fname]['source'] = '_ORPHAN_'
        self._assignments[fname]['user_overridden'] = True

        if current_src in self._rows:
            self._rows[current_src].refresh()
        if self._orphan_tray:
            self._orphan_tray.refresh()

        if self._state:
            self._state['assignments'] = self._assignments
            sm.save_state(self._masks_dir, self._state)

        self._status(f'Orphaned {fname}')
        self._update_stats_from_assignments()
        self._deselect()

    def _on_row_header_clicked(self, stem: str):
        if not self._selected_fnames:
            return
            
        moved_any = False
        for fname in list(self._selected_fnames):
            old_src = self._assignments[fname].get('source', '_ORPHAN_')
            if old_src == stem:
                continue
                
            count = sum(1 for a in self._assignments.values() if a['source'] == stem)
            if count >= mc.MAX_PER_SRC:
                messagebox.showwarning(
                    'Row full',
                    f'{stem} already has {count} masks (max {mc.MAX_PER_SRC}). Stopping batch assignment.',
                )
                break
                
            sm.reassign(self._state or {'assignments': self._assignments},
                        fname, stem, self._masks_dir)
            self._assignments[fname]['source'] = stem
            self._assignments[fname]['user_overridden'] = True
            
            if old_src in self._rows:
                self._rows[old_src].refresh()
            if old_src == '_ORPHAN_' and self._orphan_tray:
                self._orphan_tray.refresh()
            if stem in self._rows:
                self._rows[stem].refresh()
            moved_any = True
            
        if moved_any:
            self._status(f'Moved {len(self._selected_fnames)} masks  →  {stem}')
            self._update_stats_from_assignments()
            
            if self._state:
                self._state['assignments'] = self._assignments
                sm.save_state(self._masks_dir, self._state)
                
        self._deselect()

    def _on_orphan_drop(self):
        if not self._selected_fnames:
            return
            
        moved_any = False
        for fname in list(self._selected_fnames):
            old_src = self._assignments[fname].get('source', '_ORPHAN_')
            if old_src == '_ORPHAN_':
                continue
                
            self._assignments[fname]['source'] = '_ORPHAN_'
            self._assignments[fname]['user_overridden'] = True
            
            if old_src in self._rows:
                self._rows[old_src].refresh()
            moved_any = True
            
        if moved_any:
            if self._orphan_tray:
                self._orphan_tray.refresh()
            if self._state:
                self._state['assignments'] = self._assignments
                sm.save_state(self._masks_dir, self._state)
            self._update_stats_from_assignments()
            self._status(f'Orphaned {len(self._selected_fnames)} masks')
            
        self._deselect()



    # ── diagnostics ─────────────────────────────────────────────────────────────

    def _open_diagnostics(self):
        """
        Open the most recent diagnostic .txt report.

        Strategy (in order):
          1. If _last_diag_dir is set and has .txt files, open most recent.
          2. Otherwise, check <masks_dir>/_diagnostics/ as fallback (works
             after session resume or if _last_diag_dir was transient).
          3. If nothing found, show info message.
        """
        candidates = []

        # Strategy 1: from _last_diag_dir
        if self._last_diag_dir and self._last_diag_dir.exists():
            for t in self._last_diag_dir.glob('match_diag_*.txt'):
                candidates.append(t)

        # Strategy 2: fallback to standard diagnostics dir
        if not candidates and self._masks_dir:
            fallback = Path(self._masks_dir) / '_diagnostics'
            if fallback.exists():
                for t in sorted(fallback.glob('match_diag_*.txt')):
                    candidates.append(t)

        if candidates:
            txt_path = max(candidates, key=lambda p: p.stat().st_mtime)
            try:
                if sys.platform == 'darwin':
                    os.system(f'open "{txt_path}"')
                elif sys.platform == 'win32':
                    os.startfile(str(txt_path))
                else:
                    os.system(f'xdg-open "{txt_path}"')
            except Exception:
                pass
            self._status(f'Diagnostics opened: {txt_path.name}')
        else:
            msg = ('No diagnostic report found.\n\n'
                   'Run matcher first to generate one.\n'
                   'After matching, check <masks_dir>/_diagnostics/')
            messagebox.showinfo('No diagnostics', msg)

    # ── commit ────────────────────────────────────────────────────────────────

    def _do_commit(self):
        if not self._assignments:
            messagebox.showinfo('Nothing to commit', 'Run the matcher first.')
            return

        n_orphan  = sum(1 for a in self._assignments.values()
                        if a['source'] == '_ORPHAN_')
        n_matched = len(self._assignments) - n_orphan

        if not messagebox.askyesno(
            'Commit & Rename',
            f'Rename {n_matched} masks to DSC_xxx_mask_N.png\n'
            f'{n_orphan} orphans skipped (no _orphans/ subdirectory)\n\n'
            'State file is saved so this is recoverable. Continue?',
        ):
            return

        try:
            state_dict = self._state or {'assignments': self._assignments}
            src_map = sm.commit_renames(
                state_dict,
                self._masks_dir,
                skip_orphan_move=True,
            )
            renamed = sum(len(v) for v in src_map.values())

            # Write match records to edit.db (if it exists)
            diagnostics = state_dict.get('diagnostics', {})
            n_records = sm.save_match_records(
                state=state_dict,
                diagnostics=diagnostics,
                masks_dir=self._masks_dir,
            )
            if n_records == -1:
                self._status(f'Committed — {renamed} files renamed. (edit.db not found, match records not written)')
            else:
                self._status(f'Committed — {renamed} files renamed, {n_records} match records written.')

            msg = f'{renamed} masks renamed.\n{n_orphan} orphans left in place.\n\n'
            if n_records > 0:
                msg += f'{n_records} match records written to edit.db.\n'
            elif n_records == -1:
                msg += 'Note: edit.db not found. Run photo edit pipeline first to enable match logging.\n'
            msg += '\nUse "🖼 Build Galleries" to generate atlas.'

            messagebox.showinfo('Done', msg)
        except Exception as e:
            import traceback
            messagebox.showerror('Commit Error', traceback.format_exc())

    # ── galleries ──────────────────────────────────────────────────────────────

    def _do_galleries(self):
        if not self._state and not self._assignments:
            messagebox.showinfo('No session', 'Run matcher and commit first.')
            return

        src_map = sm.get_source_mask_map(
            self._state or {'assignments': self._assignments},
            self._masks_dir,
        )
        if not src_map:
            messagebox.showinfo('Nothing to build',
                                'No matched masks found. Commit first.')
            return

        base = Path(self._masks_dir)
        # build source path lookup for orientation (case-insensitive on source stem)
        source_paths = {stem: self._select_path_for(stem) for stem in src_map}
        source_paths = {stem: p for stem, p in source_paths.items() if p}

        def _run():
            def prog(msg, pct):
                self.after(0, lambda: self._status(msg, pct))
            results = gb.build_all_galleries(src_map, base, source_paths=source_paths, progress_cb=prog)
            self.after(0, lambda: messagebox.showinfo(
                'Galleries built',
                f'{len(results)} gallery images written to:\n{base / "gallery"}',
            ))

        threading.Thread(target=_run, daemon=True).start()
        self._status('Building galleries…', 0.0)

    # ── status / context helpers ──────────────────────────────────────────────

    def _wm_guard(self, *_):
        if not self._wm_var.get():
            self._wm_var.set(True)
            self._ctx('Im sorry, I cant help that that. Permanent and irreversible obliteration of all things related to Google is MANDATORY.')
            self.after(3000, lambda: self._ctx('Click a mask to select it, click again to orphan. Click a row header or Orphan tray to reassign.  [Esc] = cancel.  Double-click any image to zoom.'))

    def _status(self, msg: str, pct: float | None = None):
        def _apply():
            self._status_var.set(msg)
            if pct is not None:
                self._pbar['value'] = int(pct * 100)
        if threading.current_thread() is threading.main_thread():
            _apply()
        else:
            self.after(0, _apply)

    def _ctx(self, msg: str):
        self._ctx_lbl.configure(text=msg)

    def _update_stats(self, matched: int, orphaned: int, total: int):
        self._match_stats.configure(
            text=f'{matched}/{total} matched · {orphaned} orphaned',
            fg=(GREEN if orphaned == 0 else YELLOW),
        )

    def _update_stats_from_assignments(self):
        n_orphan  = sum(1 for a in self._assignments.values()
                        if a['source'] == '_ORPHAN_')
        n_matched = len(self._assignments) - n_orphan
        self._update_stats(n_matched, n_orphan, len(self._assignments))


# ── WORKSPACE AUTO-DETECT ────────────────────────────────────────────────────

def autodetect_workspace(start: Path | None = None) -> dict:
    search_dirs = []
    base = start or Path(__file__).resolve().parent
    cur = base
    for _ in range(4):
        search_dirs.append(cur)
        cur = cur.parent
    search_dirs.append(Path.cwd())

    found_db = found_masks = found_select = ''
    for d in search_dirs:
        for name in ('ingest.db', 'ingest.sqlite'):
            candidate = d / name
            if candidate.is_file():
                found_db = str(candidate)
                for mname in ('masks', 'Masks', 'MASKS'):
                    mp = d / mname
                    if mp.is_dir():
                        found_masks = str(mp)
                        break
                for sname in ('select', 'Select', 'SELECT', 'selected'):
                    sp = d / sname
                    if sp.is_dir():
                        found_select = str(sp)
                        break
                break
        if found_db:
            break

    return {'db': found_db, 'masks': found_masks, 'select': found_select}


# ── PATHS DIALOG ──────────────────────────────────────────────────────────────

class PathsDialog(tk.Toplevel):
    def __init__(self, parent, db='', masks='', select=''):
        super().__init__(parent)
        self.title(f'{APP_NAME} — Paths')
        self.resizable(True, False)
        self.configure(bg=HEADER_BG)
        self.transient(parent)
        self.grab_set()
        self.result: dict | None = None
        self._vars: dict[str, tk.StringVar] = {}
        self._build(db, masks, select)
        self.after(50, self._refresh_indicators)

    def _build(self, db, masks, select):
        apply_style(self)

        tk.Label(self, text=APP_NAME, font=('Segoe UI', 13, 'bold'),
                 bg=HEADER_BG, fg=BLUE).grid(
            row=0, column=0, columnspan=3, pady=(16, 2), padx=16)
        tk.Label(self, text=f"v{VERSION}",
                 bg=HEADER_BG, fg=FG_DIM, font=('Segoe UI', 8)).grid(
            row=1, column=0, columnspan=3, pady=(0, 10))

        FIELDS = [
            ('db',     'ingest.db:',      db,     False),
            ('masks',  'masks/ folder:',  masks,  True),
            ('select', 'select/ folder:', select, True),
        ]
        self._entries: dict = {}
        for r, (key, label, val, is_dir) in enumerate(FIELDS, start=2):
            tk.Label(self, text=label, bg=HEADER_BG, fg=FG,
                     font=('Segoe UI', 9), anchor='e').grid(
                row=r, column=0, sticky='e', padx=(16, 6), pady=5)

            var = tk.StringVar(value=val)
            self._vars[key] = var
            var.trace_add('write', lambda *_: self.after(10, self._refresh_indicators))

            ent = tk.Entry(self, textvariable=var, width=52,
                           bg=BG2, fg=FG, insertbackground=FG,
                           relief='flat', bd=2,
                           highlightthickness=1, highlightbackground=BG3,
                           highlightcolor=BLUE, font=('Segoe UI', 9))
            ent.grid(row=r, column=1, sticky='ew', padx=4, pady=5, ipady=3)
            self._entries[key] = ent

            def _browse(v=var, d=is_dir):
                if d:
                    p = filedialog.askdirectory(initialdir=v.get() or str(Path.home()),
                                                parent=self)
                else:
                    p = filedialog.askopenfilename(
                        initialdir=str(Path(v.get()).parent) if v.get() else str(Path.home()),
                        filetypes=[('SQLite DB', '*.db *.sqlite'), ('All', '*')],
                        parent=self,
                    )
                if p:
                    v.set(p)
                    self._refresh_indicators()

            tk.Button(self, text='…', command=_browse,
                      bg=BG3, fg=FG, relief='flat',
                      font=('Segoe UI', 9), padx=6).grid(
                row=r, column=2, padx=(2, 16), pady=5)

        self.columnconfigure(1, weight=1)

        ttk.Button(self, text='↻ Auto-detect from DB location',
                   command=self._autodetect, style='Accent.TButton').grid(
            row=5, column=0, columnspan=3, padx=16, pady=(4, 0), sticky='ew')

        self._hint = tk.Label(self, text='', bg=HEADER_BG, fg=FG_DIM,
                              font=('Segoe UI', 8, 'italic'))
        self._hint.grid(row=6, column=0, columnspan=3, pady=(4, 0))

        btn_row = tk.Frame(self, bg=HEADER_BG)
        btn_row.grid(row=7, column=0, columnspan=3, pady=14)
        ttk.Button(btn_row, text='Start / Resume', style='Green.TButton',
                   command=self._ok).pack(side='left', padx=6)
        ttk.Button(btn_row, text='Cancel', style='Dim.TButton',
                   command=self.destroy).pack(side='left', padx=4)

    def _autodetect(self):
        db_val = self._vars['db'].get().strip()
        if db_val and Path(db_val).is_file():
            start = Path(db_val).parent
        else:
            start = None
        det = autodetect_workspace(start)
        for key in ('db', 'masks', 'select'):
            if det.get(key):
                self._vars[key].set(det[key])
        self._refresh_indicators()

    def _refresh_indicators(self):
        OK   = '#1e3a24'
        WARN = '#3a3018'
        BAD  = '#3a1e22'

        db_p    = Path(self._vars['db'].get().strip())
        masks_p = Path(self._vars['masks'].get().strip())
        sel_p   = Path(self._vars['select'].get().strip())

        self._entries['db'].configure(
            bg=OK if db_p.is_file() else (WARN if db_p.parent.is_dir() else BAD))
        self._entries['masks'].configure(
            bg=OK if masks_p.is_dir() else BAD)
        self._entries['select'].configure(
            bg=OK if sel_p.is_dir() else WARN)

        hints = []
        if not db_p.is_file():
            hints.append('ingest.db not found')
        if not masks_p.is_dir():
            hints.append('masks/ folder not found')
        if not sel_p.is_dir():
            hints.append('select/ optional — source previews will not show')
        self._hint.configure(text='  ·  '.join(hints) if hints else '✓ Paths look good')

    def _ok(self):
        db    = self._vars['db'].get().strip()
        masks = self._vars['masks'].get().strip()
        sel   = self._vars['select'].get().strip()

        errors = []
        if not db or not Path(db).is_file():
            errors.append('ingest.db path is invalid.')
        if not masks or not Path(masks).is_dir():
            errors.append('masks/ folder does not exist.')
        if errors:
            messagebox.showerror('Invalid paths', '\n'.join(errors), parent=self)
            return

        self.result = {'db': db, 'masks': masks, 'select': sel}
        self.destroy()


# ── ENTRY POINT ───────────────────────────────────────────────────────────────

def run_headless(db_path: str, masks_dir: str, select_dir: str = '',
                 do_commit: bool = False, run_wm: bool = True, force_wm: bool = False):
    import time
    from pathlib import Path
    
    print(f"[{APP_NAME} Headless] Starting...")
    print(f"  db_path    = {db_path}")
    print(f"  masks_dir  = {masks_dir}")
    print(f"  select_dir = {select_dir}")
    
    db_path = Path(db_path).resolve()
    masks_dir = Path(masks_dir).resolve()
    select_dir = Path(select_dir).resolve() if select_dir else None
    
    # 1. Build select index
    sel_index = {}
    if select_dir and select_dir.is_dir():
        IMAGE_EXTS = mc.MASK_EXTS | {'.tif', '.tiff', '.bmp'}
        for f in select_dir.iterdir():
            if f.is_file() and f.suffix.lower() in IMAGE_EXTS:
                sel_index[f.stem.upper()] = f
                
    select_stems = set(sel_index.keys())
    if not select_stems:
        print("[Error] select/ folder is required and cannot be empty in headless mode.")
        return False

    # 2. Watermark check & removal
    wm_results = {
        'attempted': False,
        'sampled': 0,
        'hits': 0,
        'threshold': 2,
        'fired': False,
        'cleaned': 0,
        'error': 'none',
    }
    
    if run_wm:
        wm_results['attempted'] = True
        try:
            import random
            import cv2
            from watermark_remover import WatermarkRemover
            
            mask_files = [
                p for ext in mc.MASK_EXTS
                for p in masks_dir.glob(f"*{ext}")
                if "_mask_" not in p.stem
            ]
            total_masks = len(mask_files)
            sample_size = min(5, total_masks)
            sampled = mask_files[:sample_size] if total_masks <= 10 else random.sample(mask_files, sample_size)
            
            wm_results['sampled'] = len(sampled)
            wm_results['total_masks'] = total_masks
            
            engine = WatermarkRemover()
            hits = 0
            for p in sampled:
                img = cv2.imread(str(p))
                if img is not None:
                    res = engine.detect(img)
                    if res.confidence >= 0.30:
                        hits += 1
            wm_results['hits'] = hits
            
            if hits >= 2 or force_wm:
                wm_results['fired'] = True
                print(f"[wm] Watermark detected ({hits}/{sample_size}) — cleaning all masks...")
                from watermark_remover import sample_and_remove_all
                sample_and_remove_all(masks_dir, lambda m: print(f"  [wm] {m}"), force=True)
                
                cleaned = 0
                for p in mask_files:
                    img = cv2.imread(str(p))
                    if img is not None:
                        res = engine.detect(img)
                        if res.confidence < 0.30:
                            cleaned += 1
                wm_results['cleaned'] = cleaned
            else:
                print(f"[wm] Only {hits}/{sample_size} watermarks detected. Skipping removal.")
        except Exception as wm_err:
            wm_results['error'] = str(wm_err)
            print(f"[wm] Error during watermark removal: {wm_err}")
            
    # 3. Load HED maps and match
    print("Loading HED maps from database...")
    heds_dict, meta = mc.load_heds_from_db(str(db_path), select_stems)
    if not heds_dict:
        print("[Warning] No HED edge maps found in database. Proceeding without HED maps...")
        
    print(f"Loaded {len(heds_dict)} HED maps. Running matcher...")
    assignments, _, diagnostics = mc.run_matcher(
        heds_dict, str(masks_dir),
        select_dir=str(select_dir) if select_dir else None,
        progress_cb=lambda msg, pct: print(f"  [matcher] {int(pct*100)}%: {msg}"),
    )
    
    # 4. Save diagnostics
    diag_dir = masks_dir / '_diagnostics'
    print(f"Saving diagnostics to {diag_dir}...")
    txt_report_path = gd.save_report(diagnostics, diag_dir, wm_results=wm_results)
    if txt_report_path:
        print(f"Diagnostic report written to: {txt_report_path}")
        
    diag_files = sorted(diag_dir.glob('match_diag_*.json'))
    last_diag = str(diag_files[-1]) if diag_files else ''
    
    # 5. Build and save state
    state = sm.build_fresh_state(
        db_path, masks_dir, select_dir, assignments,
        diagnostics=diagnostics, diagnostics_path=last_diag,
        wm_results=wm_results
    )
    sm.save_state(masks_dir, state)
    print("Session state saved successfully.")
    
    # 6. Optionally commit
    if do_commit:
        print("Committing renames (in place)...")
        src_map = sm.commit_renames(state, masks_dir, skip_orphan_move=True)
        renamed = sum(len(v) for v in src_map.values())
        print(f"Commit complete: {renamed} files renamed in-place.")
        
    print("Headless execution completed successfully!")
    return True


def main():
    import argparse
    import sys
    
    parser = argparse.ArgumentParser(description="LVS Mask Gallery — Matching, sorting and watermark removal tool.")
    parser.add_argument("--db", help="Path to sqlite/ingest.db database file.")
    parser.add_argument("--masks", help="Path to masks/ directory containing raw masks.")
    parser.add_argument("--select", help="Path to select/ directory containing source images.")
    parser.add_argument("--commit", action="store_true", help="Auto-commit renames (in-place) and exit without starting GUI.")
    parser.add_argument("--no-wm", action="store_true", help="Disable visible watermark detection & removal check.")
    parser.add_argument("--force-wm", action="store_true", help="Force watermark removal even if positive sample detections are below threshold.")
    parser.add_argument("--headless", action="store_true", help="Run completely headlessly. Requires --db and --masks.")
    
    args = parser.parse_args()
    
    # If headless is requested, or if commit is requested and paths are supplied
    if args.headless or (args.commit and args.db and args.masks):
        if not args.db or not args.masks:
            print("[Error] --db and --masks are required for headless/commit run.")
            sys.exit(1)
        success = run_headless(
            db_path=args.db,
            masks_dir=args.masks,
            select_dir=args.select or '',
            do_commit=args.commit,
            run_wm=not args.no_wm,
            force_wm=args.force_wm
        )
        sys.exit(0 if success else 1)
        
    # Standard GUI mode, optionally passing preloaded command-line paths
    app = LVSMaskGallery(
        db_path=args.db,
        masks_dir=args.masks,
        select_dir=args.select,
        force_wm=args.force_wm
    )
    # If preloaded, we can set the watermark variable
    if args.no_wm:
        app._wm_var.set(False)
    app.mainloop()


if __name__ == '__main__':
    main()
