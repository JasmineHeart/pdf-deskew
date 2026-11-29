"""Windows desktop interface for PDF 校正."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from io import BytesIO
from itertools import count
from math import ceil, isfinite
from pathlib import Path
import sys
import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.font import Font, families, nametofont
from time import monotonic

from PIL import Image, ImageDraw, ImageTk
from tkinterdnd2 import DND_FILES, TkinterDnD

from deskew import (
    Directions, Estimate, MAX_ANGLE, PdfReader, SourceChangedError, analyze_directions,
    corrected_preview, export_pdf, fitted_rotation, inspect_document, pdfium, render, source_version,
)
from window_layout import WindowLayout

from workspace_ui import (
    ACCENT, AMBER, BORDER, DIVIDER, GUIDE, HOVER, INK, MUTED, OverflowScrollbar,
    PAPER_EDGE, SCROLLBAR_GUTTER, SELECTED, SELECTED_HOVER, SHADOW, SURFACE, WHITE, install_chrome, scroll_position,
)
ALIGNMENTS = {"vertical": "垂直优先", "horizontal": "水平优先"}
PREVIEW_MIN = 208
WINDOW_MIN = 668
RAIL_WIDTH = 48
PANEL_HEADER_HEIGHT = 42
SPLIT_MIN = 620
VIEW_MODES = ("原图", "校正", "并排")
THUMBNAIL_MAX = 264


@dataclass
class PageState:
    directions: Directions | None = None
    alignment: str = "vertical"
    angle: float = 0
    manual: bool = False
    blocked: str = ""

    @property
    def estimate(self):
        return self.directions.choose(self.alignment) if self.directions else None

    def apply_automatic(self):
        if not self.manual and not self.blocked and self.directions:
            self.angle = self.estimate.angle or 0


@dataclass(eq=False)
class DocumentTask:
    path: Path
    pages: list[PageState] | None = None
    index: int = 0
    analyzed: int = 0
    analysis_cursor: int = 0
    version: tuple | None = None
    changed: bool = False
    thumbnails: dict = field(default_factory=dict)
    scroll: float = 0.0
    import_error: str = ""
    export_status: str = ""
    export_detail: str = ""
    exported_angles: tuple | None = None

    def angles(self):
        return tuple(0 if page.blocked else page.angle for page in self.pages)

    @property
    def settled(self):
        return self.ready or self.changed or bool(self.import_error)

    @property
    def ready(self):
        return bool(self.pages) and not self.changed and self.analyzed == len(self.pages)

    @property
    def status(self):
        if self.changed:
            return "文件已变更"
        if self.import_error:
            return "无法打开"
        if self.export_status == "已导出" and self.angles() != self.exported_angles:
            return "有改动"
        if self.export_status:
            return self.export_status
        if self.pages is None:
            return "等待打开"
        if self.ready:
            return "就绪"
        return f"分析 {self.analyzed}/{len(self.pages)} 页"


@dataclass
class Sidebar:
    frame: tk.Frame
    content: tk.Frame
    rail: ttk.Button
    handle: tk.Canvas
    title: str
    width: int
    minimum: int
    maximum: int
    open: bool
    manually_toggled: bool = False
    actual: int = 0


def pdf_inputs(paths):
    for path in map(Path, paths):
        if path.is_dir():
            yield from sorted((entry for entry in path.iterdir() if entry.is_file() and entry.suffix.lower() == ".pdf"),
                              key=lambda entry: entry.name.casefold())
        elif path.suffix.lower() == ".pdf":
            yield path


def export_unique(source, folder, angles, *, reserved=(), version=None):
    stem = source.stem + "_已校正"
    for number in count(1):
        name = stem if number == 1 else f"{stem} ({number})"
        target = folder / f"{name}.pdf"
        if target in reserved or target.exists():
            continue
        try:
            _, blocked = export_pdf(source, target, angles, overwrite=False, version=version)
        except FileExistsError:
            continue
        return target, blocked


def read_document(path):
    version = source_version(path)
    reader = PdfReader(path)
    blocked = inspect_document(reader)
    with pdfium.PdfDocument(path) as document:
        if not len(document):
            raise ValueError("PDF 没有页面")
        source_version(path, version)
        return len(document), blocked, version


def read_page(path, index, version):
    source_version(path, version)
    with pdfium.PdfDocument(path) as document:
        page = document[index]
        try:
            image = render(page, 2000)
            source_version(path, version)
            return image, page.get_size()
        finally:
            page.close()


class App:
    def __init__(self, root):
        self.root = root
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.documents = {}
        self.active = None
        self.image = None
        self.page_size_points = None
        self.corrected_image = None
        self.corrected_angle = None
        self.thumbnails = {}
        self.thumbnail_width = None
        self.list_scrollbars = {}
        self.thumbnail_job = None
        self.photos = []
        self.zoom = self.display_zoom = None
        self.pan = (0, 0)
        self.preview_extent = ((0, 0), (0, 0))
        self.drag = None
        self.guide_position = {"vertical": .075, "horizontal": .25}
        self.guide_panes = []
        self.guide_drag = None
        self.sidebars = {}
        self.sidebar_drag = None
        self.body_width = 0
        self.toolbar_width = 0
        self.can_split = False
        self.tooltip = self.tooltip_job = None
        self.tooltip_item = None
        self.busy = False
        self.loading_page = False
        self.analyzing = False
        self.analysis_times = deque(maxlen=8)
        self.analysis_page_started = None
        self.analysis_progress_mode = None
        self.analysis_progress_job = None
        self.closing = False
        self.paint_job = None
        self.syncing = False
        self.displayed_angle = "0.00"
        self.root.title("PDF 校正")
        assets = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)) / "assets"
        self.root.iconbitmap(default=str(assets / "blank.ico"))
        self.root.configure(background=SURFACE)
        self.root.withdraw()
        self.window_layout = WindowLayout(root, self.rescale_ui)
        self.dp = self.window_layout.scale
        self.root.tk.call("tk", "scaling", self.dp * 96 / 72)
        installed = set(families(root))
        self.font_ui = ("Microsoft YaHei UI" if "Microsoft YaHei UI" in installed
                        else nametofont("TkDefaultFont", root=root).actual("family"))
        self.font_latin = "Segoe UI" if "Segoe UI" in installed else self.font_ui
        self.root.option_add("*Font", self.font())
        self.build()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.window_layout.start()

    def rescale_ui(self, scale):
        """Rescale existing widgets without replacing documents or active jobs."""
        ratio = scale / self.dp
        self.hide_tooltip()
        self.dp = scale
        self.root.tk.call("tk", "scaling", scale * 96 / 72)
        self.root.option_add("*Font", self.font())

        def numbers(value):
            values = self.root.tk.splitlist(value) if isinstance(value, str) else value
            if not isinstance(values, (tuple, list)):
                values = (values,)
            return tuple(round(float(item) * ratio) for item in values)

        def visit(widget):
            keys = widget.keys()
            for key in ("padx", "pady", "padding", "borderwidth", "highlightthickness", "wraplength", "length"):
                if key in keys:
                    try:
                        widget.configure(**{key: numbers(widget.cget(key))})
                    except (tk.TclError, ValueError, TypeError):
                        pass
            if isinstance(widget, (tk.Frame, tk.Canvas)):
                for key in ("width", "height"):
                    value = float(widget.cget(key))
                    if value > 0:
                        widget.configure(**{key: round(value * ratio)})
            if "font" in keys and widget.cget("font"):
                parts = self.root.tk.splitlist(widget.cget("font"))
                if len(parts) >= 2:
                    try:
                        widget.configure(font=(parts[0], round(int(parts[1])*ratio), *parts[2:]))
                    except (ValueError, tk.TclError):
                        pass
            manager = widget.winfo_manager()
            if manager in ("grid", "pack", "place"):
                info = getattr(widget, manager + "_info")()
                options = {}
                for key in (("padx", "pady", "ipadx", "ipady") if manager != "place" else ("x", "y", "width", "height")):
                    if info.get(key) not in (None, ""):
                        options[key] = numbers(info[key]) if manager != "place" else numbers(info[key])[0]
                if options:
                    getattr(widget, manager + "_configure")(**options)
            columns, rows = widget.grid_size()
            for count, configure in ((columns, widget.columnconfigure), (rows, widget.rowconfigure)):
                for index in range(count):
                    options = configure(index)
                    configure(index, minsize=round(float(options['minsize'])*ratio),
                              pad=round(float(options['pad'])*ratio))
            for child in widget.winfo_children():
                visit(child)

        visit(self.root)
        self.configure_styles()
        for key, sidebar in self.sidebars.items():
            sidebar.actual = round(sidebar.actual*ratio)
            sidebar.rail.configure(image=self.sidebar_icons[key])
        tile = Image.new("RGBA", (self.px(66), self.px(124)))
        ImageDraw.Draw(tile).rectangle((self.px(6), self.px(22), self.px(59), self.px(101)), outline=BORDER)
        self.page_placeholder = ImageTk.PhotoImage(tile)
        self.body_width = self.toolbar_width = 0
        self.thumbnail_width = None
        for item in self.tree.get_children():
            self.tree.item(item, image=self.page_placeholder)
        self.thumbnails.clear()
        self.layout_sidebars()
        self.update_controls()
        self.queue_thumbnails()
        self.schedule_paint()

    def px(self, value):
        return round(value * self.dp)

    def font(self, size=14, bold=False, latin=False):
        return (self.font_latin if latin else self.font_ui, -self.px(size), "bold" if bold else "normal")

    @property
    def pages(self):
        return (self.active.pages or []) if self.active else []

    @property
    def source(self):
        return self.active.path if self.active else None

    @property
    def index(self):
        return self.active.index if self.active else 0

    def configure_styles(self):
        style = ttk.Style(self.root)
        theme = f"Workbench{round(self.dp * 1000)}"
        if theme in style.theme_names():
            style.theme_use(theme)
            self.chrome_images, self.sidebar_icons, self.guide_images = self.dpi_assets[theme]
            return
        style.theme_create(theme, parent="clam")
        style.theme_use(theme)
        style.configure(".", font=self.font(), foreground=INK, background=SURFACE)
        style.configure("TButton", padding=(self.px(11), self.px(5)), background=SURFACE,
                        bordercolor=BORDER, focuscolor=ACCENT)
        style.map("TButton", background=[("active", SELECTED)],
                  bordercolor=[("focus", ACCENT)])
        style.configure("Primary.TButton", background=ACCENT, foreground=WHITE, bordercolor=ACCENT)
        style.map("Primary.TButton", background=[("disabled", "#E7E4DA"), ("active", "#345744")],
                  foreground=[("disabled", MUTED)], bordercolor=[("focus", INK)])
        style.configure("TSpinbox", padding=(self.px(9), self.px(9)), fieldbackground=WHITE,
                        background=SURFACE, arrowcolor=INK, bordercolor=BORDER)
        style.map("TSpinbox", bordercolor=[("focus", ACCENT)])
        style.configure("TCombobox", padding=self.px(5), fieldbackground=WHITE, background=SURFACE,
                        bordercolor=BORDER, arrowcolor=MUTED)
        style.map("TCombobox", fieldbackground=[("readonly", WHITE)],
                  selectbackground=[("readonly", WHITE)], selectforeground=[("readonly", INK)],
                  bordercolor=[("focus", ACCENT)])
        style.configure("Pages.Treeview", rowheight=self.px(143), background=SURFACE,
                        fieldbackground=SURFACE, borderwidth=0, font=self.font(12, latin=True))
        style.layout("Pages.Treeview.Item", [("Treeitem.padding", {"sticky": "nsew", "children": [
            ("Treeitem.text", {"side": "bottom", "sticky": ""}),
            ("Treeitem.image", {"sticky": ""}),
        ]})])
        style.map("Pages.Treeview", background=[("selected", "focus", SELECTED_HOVER), ("selected", SELECTED)],
                  foreground=[("selected", INK)])
        style.configure("Files.Treeview", rowheight=self.px(42), background=SURFACE, fieldbackground=SURFACE,
                        borderwidth=0, relief="flat")
        style.map("Files.Treeview", background=[("selected", "focus", SELECTED_HOVER), ("selected", SELECTED)],
                  foreground=[("selected", INK)])
        for name in ("Pages.Treeview", "Files.Treeview"):
            style.layout(name, [("Treeview.treearea", {"sticky": "nswe"})])
        style.configure("TCheckbutton", background=SURFACE, focuscolor=ACCENT)
        self.style_guide_checkbox(style)
        style.layout("View.TRadiobutton", style.layout("TButton"))
        style.configure("View.TRadiobutton", background=SURFACE, bordercolor=BORDER, focuscolor=ACCENT,
                        padding=(self.px(9), self.px(6)))
        style.map("View.TRadiobutton", background=[("disabled", SURFACE), ("selected", SELECTED),
                                                   ("active", HOVER)],
                  foreground=[("disabled", "#817E74"), ("selected", ACCENT)],
                  bordercolor=[("focus", ACCENT), ("selected", "#BDCDBC")])
        style.configure("Direction.View.TRadiobutton", font=self.font(13), padding=(self.px(2), self.px(7)),
                        background=SURFACE)
        style.configure("Quiet.TButton", padding=(self.px(6), self.px(5)))
        style.configure("Compact.TButton", font=self.font(12))
        style.configure("Import.TMenubutton", padding=(self.px(8), self.px(6)),
                        background=SURFACE, bordercolor=BORDER, arrowcolor=MUTED, focuscolor=ACCENT)
        style.map("Import.TMenubutton", background=[("active", SELECTED)], bordercolor=[("focus", ACCENT)])
        compact_padding = (self.px(5), self.px(5))
        for name in ("TButton", "Primary.TButton", "Import.TMenubutton", "Toolbar.Import.TMenubutton"):
            style.configure(f"ToolbarCompact.{name}", padding=compact_padding)
        self.chrome_images, self.sidebar_icons = install_chrome(style, self.px)
        self.dpi_assets[theme] = self.chrome_images, self.sidebar_icons, self.guide_images

    def build(self):
        self.dpi_assets = {}
        self.configure_styles()
        tile = Image.new("RGBA", (self.px(66), self.px(124)))
        ImageDraw.Draw(tile).rectangle((self.px(6), self.px(22), self.px(59), self.px(101)), outline=BORDER)
        self.page_placeholder = ImageTk.PhotoImage(tile)
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)

        self.build_toolbar()

        body = tk.Frame(self.root, bg=SURFACE)
        body.grid(row=1, column=0, sticky="nsew")
        body.columnconfigure(3, weight=1)
        body.rowconfigure(0, weight=1)
        self.body = body
        self.sidebar_rail = tk.Frame(body, bg=SURFACE, width=self.px(RAIL_WIDTH))
        self.sidebar_rail.grid(row=0, column=0, sticky="ns")
        tk.Frame(self.sidebar_rail, bg=DIVIDER, width=self.px(1)).place(relx=1, relheight=1, anchor="ne")
        files = self.build_sidebar("files", "文件", 1, 148, 118, 320, opened=False)
        pages = self.build_sidebar("pages", "页面", 2, 148, 94, 240, opened=True)
        self.file_tree = self.build_list(files, "Files.Treeview")
        self.tree = self.build_list(pages, "Pages.Treeview", self.queue_thumbnails)
        self.file_tree.bind("<<TreeviewSelect>>", self.select_document)
        self.file_tree.tag_configure("error", foreground=AMBER)
        self.file_detail = self.label(files, "", size=12, color=MUTED, justify="left")
        self.file_detail.grid(row=2, column=0, columnspan=2, sticky="ew", padx=self.px(8), pady=(0, self.px(8)))
        self.file_detail.grid_remove()
        self.file_menu = tk.Menu(files, tearoff=False)
        self.file_menu.add_command(label="重新载入", command=self.reload_document)
        self.file_menu.add_command(label="从队列移除", command=self.remove_document, accelerator="Delete")
        self.file_tree.bind("<Button-3>", self.show_file_menu)
        self.file_tree.bind("<Shift-F10>", self.show_file_menu)
        self.file_tree.bind("<Delete>", self.remove_document)
        self.file_tree.bind("<Motion>", self.file_hover)
        self.file_tree.bind("<Leave>", self.hide_tooltip)
        self.file_tree.bind("<FocusOut>", self.hide_tooltip)
        self.file_tree.bind("<FocusIn>", self.focused_file_tooltip)
        self.tree.bind("<<TreeviewSelect>>", self.select_page)

        center = tk.Frame(body, bg=SURFACE)
        center.grid(row=0, column=3, sticky="nsew", padx=self.px(1))
        center.columnconfigure(0, weight=1)
        center.rowconfigure(0, weight=1)
        center.columnconfigure(1, minsize=self.px(SCROLLBAR_GUTTER))
        center.rowconfigure(1, minsize=self.px(SCROLLBAR_GUTTER))
        self.canvas = tk.Canvas(center, bg=SURFACE, highlightthickness=0)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.preview_scrollbars = (
            OverflowScrollbar(center, lambda *args: self.scroll_preview(0, *args),
                              row=1, column=0, orient="horizontal"),
            OverflowScrollbar(center, lambda *args: self.scroll_preview(1, *args),
                              row=0, column=1),
        )
        self.canvas.bind("<Configure>", self.schedule_paint)
        self.canvas.bind("<MouseWheel>", self.zoom_at_pointer)
        self.canvas.bind("<Button-1>", self.pointer_down)
        self.canvas.bind("<B1-Motion>", self.pointer_move)
        self.canvas.bind("<ButtonRelease-1>", self.pointer_up)
        self.placeholder = tk.Frame(self.canvas, bg=SURFACE, padx=self.px(24), pady=self.px(20))
        self.label(self.placeholder, "拖入 PDF", size=18, bold=True).pack(pady=(0, self.px(12)))
        ttk.Button(self.placeholder, text="打开 PDF", style="Primary.TButton",
                   command=self.open_dialog).pack()

        panel = tk.Frame(body, bg=SURFACE, width=self.px(212))
        self.inspector = panel
        panel.grid(row=0, column=4, sticky="ns")
        panel.pack_propagate(False)
        panel.columnconfigure(0, weight=1)
        panel.columnconfigure(1, minsize=self.px(SCROLLBAR_GUTTER))
        panel.rowconfigure(2, weight=1)
        panel.grid_propagate(False)
        panel_header = tk.Frame(panel, bg=SURFACE, height=self.px(PANEL_HEADER_HEIGHT))
        panel_header.grid(row=0, column=0, columnspan=2, sticky="ew")
        panel_header.pack_propagate(False)
        self.label(panel_header, "页面校正", bold=True).pack(side="left", padx=self.px(12))
        panel_view = tk.Canvas(panel, bg=SURFACE, highlightthickness=0, borderwidth=0,
                               yscrollincrement=self.px(16))
        self.inspector_canvas = panel_view
        panel_view.grid(row=2, column=0, sticky="nsew")
        self.inspector_scrollbar = OverflowScrollbar(panel, panel_view.yview, row=2, column=1)
        controls = tk.Frame(panel_view, bg=SURFACE, padx=self.px(8), pady=self.px(8))
        panel_window = panel_view.create_window(0, 0, window=controls, anchor="nw")

        def panel_geometry(event):
            width = event.width if event.widget is panel_view else panel_view.winfo_width()
            panel_view.itemconfigure(panel_window, width=width)
            height = max(panel_view.winfo_height(), controls.winfo_reqheight())
            panel_view.configure(scrollregion=(0, 0, width, height))

        panel_view.configure(yscrollcommand=self.inspector_scrollbar.set)
        panel_view.bind("<Configure>", panel_geometry)
        controls.bind("<Configure>", panel_geometry)
        self.alignment = tk.StringVar(value=ALIGNMENTS["vertical"])
        directions = tk.Frame(controls, bg=SURFACE)
        directions.pack(fill="x")
        directions.columnconfigure((0, 1), weight=1, uniform="direction")
        self.direction_buttons = []
        for column, name in enumerate(ALIGNMENTS.values()):
            button = ttk.Radiobutton(directions, text=name, value=name, variable=self.alignment,
                                     style="Direction.View.TRadiobutton", command=self.change_alignment)
            button.grid(row=0, column=column, sticky="ew", padx=(0, 2) if not column else 0)
            button.bind("<Left>", lambda _: self.select_direction(0))
            button.bind("<Right>", lambda _: self.select_direction(1))
            self.direction_buttons.append(button)
        self.guide = tk.BooleanVar(value=True)
        self.guide_control = ttk.Checkbutton(controls, text="参考线", variable=self.guide,
                                            command=self.schedule_paint, style="Guide.TCheckbutton", takefocus=True)
        self.guide_control.pack(fill="x", pady=(self.px(4), 0))
        self.label(controls, "当前角度（°）", size=12, color=MUTED).pack(anchor="w", pady=(self.px(16), self.px(4)))
        self.angle = tk.StringVar(value="0.00")
        self.input = ttk.Spinbox(controls, textvariable=self.angle, from_=-MAX_ANGLE, to=MAX_ANGLE,
                                 increment=0.01, format="%.2f", command=self.commit_angle,
                                 font=self.font(12, latin=True), style="Angle.TSpinbox")
        self.input.pack(fill="x")
        self.input.bind("<Return>", self.commit_angle)
        self.input.bind("<FocusOut>", self.commit_angle)
        self.suggestion = self.label(controls, "", size=12, color=MUTED, justify="left")
        self.suggestion.pack(anchor="w", pady=(self.px(4), 0))
        self.content_scale = self.label(controls, "", size=12, color=MUTED)
        self.reason = self.label(controls, "", size=12, color=AMBER, wraplength=self.px(150), justify="left")
        page_actions = tk.Frame(controls, bg=SURFACE)
        self.page_actions = page_actions
        page_actions.pack(fill="x", pady=(self.px(8), 0))
        page_actions.columnconfigure((0, 1), weight=1)
        self.apply_suggestion = ttk.Button(page_actions, text="采用建议角度", command=self.use_suggestion,
                                           style="Compact.TButton", width=0, padding=(0, self.px(6)))
        self.apply_suggestion.grid(row=0, column=0, sticky="ew", padx=(0, self.px(4)))
        self.reset_button = ttk.Button(page_actions, text="重置角度", command=lambda: self.set_angle(0),
                                       style="Compact.TButton", width=0, padding=(0, self.px(6)))
        self.reset_button.grid(row=0, column=1, sticky="ew")

        def show_focused(event):
            position = event.widget.winfo_rooty() - panel_view.winfo_rooty()
            height = event.widget.winfo_height()
            if position < 0 or position + height > panel_view.winfo_height():
                offset = panel_view.canvasy(0) + position
                panel_view.yview_moveto(max(0, (offset - self.px(8)) / controls.winfo_height()))

        def scroll_inspector(event):
            first, last = panel_view.yview()
            if first > 0 or last < 1:
                panel_view.yview_scroll(-round(event.delta / 120 * 3), "units")
            return "break"

        for widget in [*controls.winfo_children(), *page_actions.winfo_children(),
                       *self.direction_buttons, panel_view]:
            widget.bind("<MouseWheel>", scroll_inspector)
            widget.bind("<FocusIn>", show_focused)

        tk.Frame(panel, width=self.px(1), bg=DIVIDER).place(relheight=1)
        footer = tk.Frame(self.root, bg=SURFACE, padx=self.px(12), pady=self.px(5))
        footer.grid(row=2, column=0, sticky="ew")
        self.status = self.label(footer, "", size=12, color=MUTED)
        self.status.pack(side="left")
        self.progress = ttk.Progressbar(footer, length=self.px(96), style="Footer.Horizontal.TProgressbar")
        self.page_count = self.label(footer, "", size=12, color=MUTED)
        self.page_count.pack(side="right")
        tk.Frame(footer, height=self.px(1), bg=DIVIDER).place(relwidth=1, bordermode="ignore")
        for widget in (self.root, self.canvas, self.placeholder):
            widget.drop_target_register(DND_FILES)
            widget.dnd_bind("<<Drop>>", self.drop)
        self.root.bind("<Control-o>", lambda _: self.open_dialog())
        self.root.bind("<Control-s>", lambda _: self.export_dialog())
        self.root.bind("<Prior>", lambda _: self.move_page(-1))
        self.root.bind("<Next>", lambda _: self.move_page(1))
        body.bind("<Configure>", self.layout_sidebars)
        self.update_controls()

    def label(self, parent, text, size=14, bold=False, color=INK, **options):
        return tk.Label(parent, text=text, font=self.font(size, bold),
                        fg=color, bg=parent.cget("bg"), **options)

    def style_guide_checkbox(self, style):
        size, multiplier = self.px(16), 4
        images = {}
        for disabled in (False, True):
            for selected in (False, True):
                factor = size * multiplier / 16
                image = Image.new("RGBA", (size * multiplier, size * multiplier))
                draw = ImageDraw.Draw(image)
                fill = ("#D7D5CA" if disabled else ACCENT) if selected else (SURFACE if disabled else WHITE)
                outline = "#CCC8BE" if disabled else ACCENT if selected else "#867F72"
                draw.rounded_rectangle((factor, factor, 15*factor, 15*factor),
                                       radius=3*factor, fill=fill, outline=outline, width=round(factor))
                if selected:
                    draw.line(tuple(round(point*factor) for point in (4.4, 8.2, 6.8, 10.7, 11.8, 5.4)),
                              fill=WHITE if not disabled else MUTED, width=round(1.6*factor), joint="curve")
                padded = Image.new("RGBA", (size + self.px(7), size))
                padded.paste(image.resize((size, size), Image.Resampling.LANCZOS))
                images[disabled, selected] = ImageTk.PhotoImage(padded)
        self.guide_images = images
        style.element_create("Guide.indicator", "image", images[False, False],
                             ("disabled", "selected", images[True, True]), ("disabled", images[True, False]),
                             ("selected", images[False, True]), sticky="w")
        style.layout("Guide.TCheckbutton", [
            ("Checkbutton.border", {"sticky": "nswe", "children": [
                ("Checkbutton.padding", {"sticky": "nswe", "children": [
                    ("Guide.indicator", {"side": "left", "sticky": "w"}),
                    ("Checkbutton.label", {"side": "left", "sticky": "w"}),
                ]}),
            ]}),
        ])
        style.configure("Guide.TCheckbutton", padding=(self.px(9), self.px(7)), font=self.font(13),
                        borderwidth=self.px(1), relief="solid",
                        background=SURFACE, bordercolor=BORDER, lightcolor=SURFACE, darkcolor=SURFACE)
        guide_colors = [("disabled", SURFACE), ("pressed", SELECTED_HOVER), ("active", HOVER)]
        style.map("Guide.TCheckbutton", background=guide_colors, lightcolor=guide_colors, darkcolor=guide_colors,
                  foreground=[("disabled", "#817E74"), ("selected", ACCENT)],
                  bordercolor=[("focus", ACCENT), ("disabled", DIVIDER)])

    def build_toolbar(self):
        toolbar = tk.Frame(self.root, bg=SURFACE, padx=self.px(12), pady=self.px(9))
        toolbar.grid(row=0, column=0, sticky="ew")
        tk.Frame(toolbar, height=self.px(1), bg=DIVIDER).place(rely=1, relwidth=1, anchor="sw", bordermode="ignore")
        toolbar.columnconfigure((0, 2), weight=1)
        imports, preview, exports = (tk.Frame(toolbar, bg=SURFACE) for _ in range(3))
        self.import_group = imports
        imports.grid(row=0, column=0, sticky="w")
        preview.grid(row=0, column=1, padx=self.px(8))
        exports.grid(row=0, column=2, sticky="e")
        imports.columnconfigure((0, 1), minsize=self.px(104), uniform="import")
        self.open_button = ttk.Button(imports, text="打开 PDF", command=self.open_dialog,
                                      width=0, padding=(self.px(8), self.px(5)))
        self.open_button.grid(row=0, column=0, sticky="nsew", padx=(0, self.px(3)))
        self.import_menu = tk.Menu(imports, tearoff=False)
        self.import_menu.add_command(label="导入文件夹", command=self.open_folder)
        self.folder_button = ttk.Menubutton(imports, text="导入", width=0, menu=self.import_menu,
                                           style="Toolbar.Import.TMenubutton", takefocus=True)
        self.folder_button.grid(row=0, column=1, sticky="nsew", padx=(self.px(3), 0))

        self.mode = tk.StringVar(value="校正")
        self.view_slot = tk.Frame(preview, bg=SURFACE)
        self.view_slot.pack(side="left")
        self.view_segments = tk.Frame(self.view_slot, bg=SURFACE, highlightthickness=0)
        self.view_buttons = {}
        self.view_menu = tk.Menu(self.view_slot, tearoff=False)
        for mode in VIEW_MODES:
            self.view_menu.add_radiobutton(label=mode, variable=self.mode, value=mode, command=self.schedule_paint)
            button = ttk.Radiobutton(self.view_segments, text=mode, value=mode, variable=self.mode, width=7,
                                     style="Segment.View.TRadiobutton", command=self.schedule_paint)
            button.pack(side="left", padx=(0, self.px(2)))
            self.view_buttons[mode] = button
            button.bind("<Left>", lambda event, direction=-1: self.move_view(direction))
            button.bind("<Right>", lambda event, direction=1: self.move_view(direction))
        self.view_dropdown = ttk.Menubutton(self.view_slot, text="视图", width=4, menu=self.view_menu,
                                            style="Import.TMenubutton")
        self.view_segments.pack()
        self.zoom_separator = tk.Frame(preview, bg=DIVIDER, width=self.px(1))
        self.zoom_separator.pack(side="left", fill="y", padx=self.px(8), pady=self.px(4))
        self.zoom_out = ttk.Button(preview, text="−", width=2, style="Quiet.TButton",
                                   command=lambda: self.scale(1/1.15))
        self.zoom_out.pack(side="left")
        self.zoom_label = tk.Label(preview, text="—", width=6, bg=SURFACE, fg=INK, font=self.font(latin=True))
        self.zoom_label.pack(side="left")
        self.zoom_in = ttk.Button(preview, text="+", width=2, style="Quiet.TButton",
                                  command=lambda: self.scale(1.15))
        self.zoom_in.pack(side="left")
        self.fit_button = ttk.Button(preview, text="适合窗口", command=self.fit)
        self.fit_button.pack(side="left", padx=(self.px(6), 0))

        self.batch_button = ttk.Button(exports, text="批量导出", style="Primary.TButton", command=self.batch_dialog)
        self.export_button = ttk.Button(exports, text="导出 PDF", command=self.export_dialog, style="Primary.TButton")
        self.export_button.pack(side="right")
        self.export_menu = tk.Menu(exports, tearoff=False)
        self.export_menu.add_command(label="导出当前 PDF", command=self.export_dialog)
        self.export_dropdown = ttk.Menubutton(exports, text="导出", width=4, menu=self.export_menu,
                                              style="Import.TMenubutton")
        toolbar.bind("<Configure>", self.layout_toolbar)

    def layout_toolbar(self, event):
        if event.width == self.toolbar_width:
            return
        self.toolbar_width = event.width
        compact = self.toolbar_width < self.px(1050)
        prefix = "ToolbarCompact." if compact else ""
        self.import_group.columnconfigure((0, 1), minsize=self.px(86 if compact else 104))
        self.open_button.configure(padding=(self.px(5 if compact else 8), self.px(5)))
        self.folder_button.configure(style=f"{prefix}Toolbar.Import.TMenubutton")
        self.view_dropdown.configure(style=f"{prefix}Import.TMenubutton")
        self.zoom_separator.pack_configure(padx=self.px(4 if compact else 8))
        self.zoom_label.configure(width=4 if compact else 6)
        for button in (self.zoom_out, self.zoom_in):
            button.configure(padding=(self.px(3 if compact else 6), self.px(5)))
        self.fit_button.configure(width=0 if compact else 11, style=f"{prefix}TButton")
        if self.toolbar_width < self.px(920):
            self.view_segments.pack_forget()
            self.view_dropdown.pack()
        else:
            self.view_dropdown.pack_forget()
            self.view_segments.pack()
        self.update_export_button()

    def move_view(self, direction):
        available = VIEW_MODES if self.can_split else VIEW_MODES[:2]
        if self.image is not None:
            current = self.mode.get() if self.mode.get() in available else "校正"
            index = (available.index(current) + direction) % len(available)
            self.view_buttons[available[index]].invoke()
            self.view_buttons[available[index]].focus_set()
        return "break"

    def build_sidebar(self, key, title, column, width, minimum, maximum, *, opened):
        frame = tk.Frame(self.body, bg=SURFACE, width=self.px(width))
        frame.grid(row=0, column=column, sticky="ns")
        frame.grid_propagate(False)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        content = tk.Frame(frame, bg=SURFACE)
        content.columnconfigure(0, weight=1)
        content.rowconfigure(1, weight=1)
        header = tk.Frame(content, bg=SURFACE, height=self.px(PANEL_HEADER_HEIGHT))
        header.grid(row=0, column=0, columnspan=2, sticky="ew")
        header.pack_propagate(False)
        self.label(header, title, bold=True).pack(side="left", padx=self.px(10))
        rail = ttk.Button(self.sidebar_rail, image=self.sidebar_icons[key], style="Rail.TButton",
                          compound="none", command=lambda: self.toggle_sidebar(key), takefocus=True)
        rail.place(x=self.px(2), y=self.px(6 + (column - 1) * 50), width=self.px(44), height=self.px(44))
        rail.bind("<Return>", lambda _: self.toggle_sidebar(key))
        for sequence in ("<Enter>", "<FocusIn>"):
            rail.bind(sequence, lambda _: self.schedule_sidebar_tooltip(key))
        for sequence in ("<Leave>", "<FocusOut>"):
            rail.bind(sequence, self.hide_tooltip)
        handle = tk.Canvas(frame, width=self.px(4), bg=SURFACE, highlightthickness=0,
                           cursor="sb_h_double_arrow", takefocus=True)
        divider = handle.create_line(self.px(2), 0, self.px(2), 1, fill=DIVIDER, width=self.px(1))
        handle.bind("<Configure>", lambda event: handle.coords(divider, self.px(2), 0, self.px(2), event.height))
        handle.bind("<Button-1>", lambda event: self.start_sidebar_drag(key, event))
        handle.bind("<B1-Motion>", self.drag_sidebar)
        handle.bind("<ButtonRelease-1>", lambda _: setattr(self, "sidebar_drag", None))
        handle.bind("<Left>", lambda _: self.resize_sidebar(key, self.sidebars[key].actual - self.px(12)))
        handle.bind("<Right>", lambda _: self.resize_sidebar(key, self.sidebars[key].actual + self.px(12)))
        handle.bind("<FocusIn>", lambda _: handle.itemconfigure(divider, fill=ACCENT, width=self.px(2)))
        handle.bind("<FocusOut>", lambda _: handle.itemconfigure(divider, fill=DIVIDER, width=self.px(1)))
        handle.bind("<Enter>", lambda _: handle.itemconfigure(divider, fill=ACCENT, width=self.px(2)))
        handle.bind("<Leave>", lambda _: handle.itemconfigure(
            divider, fill=ACCENT if handle.focus_get() == handle else DIVIDER,
            width=self.px(2 if handle.focus_get() == handle else 1)))
        self.sidebars[key] = Sidebar(frame, content, rail, handle, title, width, minimum, maximum, opened)
        self.show_sidebar(key)
        return content

    def build_list(self, content, style, on_scroll=None):
        tree = ttk.Treeview(content, show="tree", selectmode="browse", style=style, height=1)
        tree.column("#0", width=1, minwidth=1, stretch=True)
        tree.grid(row=1, column=0, sticky="nsew", padx=(self.px(6), 0), pady=(0, self.px(6)))
        content.columnconfigure(1, minsize=self.px(SCROLLBAR_GUTTER))
        scroll = OverflowScrollbar(content, tree.yview, row=1, column=1)
        self.list_scrollbars[tree] = scroll

        def scroll_position(first, last):
            scroll.set(first, last)
            if on_scroll:
                on_scroll()

        tree.configure(yscrollcommand=scroll_position)
        if on_scroll:
            tree.bind("<Configure>", on_scroll)
        return tree

    def show_sidebar(self, key):
        sidebar = self.sidebars[key]
        sidebar.rail.configure(text=f"{'收起' if sidebar.open else '展开'}{sidebar.title}栏")
        sidebar.rail.state(["selected" if sidebar.open else "!selected"])
        if sidebar.open:
            sidebar.frame.grid()
            sidebar.content.grid(row=0, column=0, sticky="nsew")
            sidebar.handle.grid(row=0, column=1, sticky="ns")
        else:
            sidebar.frame.grid_remove()

    def toggle_sidebar(self, key):
        sidebar = self.sidebars[key]
        sidebar.manually_toggled = True
        sidebar.open = not sidebar.open
        self.hide_tooltip()
        self.show_sidebar(key)
        self.layout_sidebars()
        sidebar.rail.focus_set()
        self.schedule_sidebar_tooltip(key)
        self.queue_thumbnails()
        return "break"

    def layout_sidebars(self, event=None):
        if event:
            if event.width == self.body_width:
                return
            self.body_width = event.width
        width = max(self.body_width, self.px(WINDOW_MIN))
        panel_width = self.px(212 if width >= self.px(980) else 180)
        wanted = {key: self.px(sidebar.width) if sidebar.open else 0 for key, sidebar in self.sidebars.items()}
        available = self.sidebar_budget(width, panel_width)
        # Shrink the file column first in a narrow window, then the thumbnail column.
        for key, sidebar in self.sidebars.items():
            if not sidebar.open:
                continue
            excess = max(0, sum(wanted.values()) - available)
            wanted[key] = max(self.px(sidebar.minimum), wanted[key] - excess)
        self.inspector.configure(width=panel_width)
        angle_style = "Angle.TSpinbox" if width >= self.px(980) else "Compact.Angle.TSpinbox"
        if self.input.cget("style") != angle_style:
            self.input.configure(style=angle_style)
        for key, sidebar in self.sidebars.items():
            self.set_sidebar_width(key, wanted[key])
        self.file_detail.configure(wraplength=max(1, wanted["files"] - self.px(24)))

    def sidebar_budget(self, width, panel_width):
        return (width - panel_width - self.px(RAIL_WIDTH) - self.px(PREVIEW_MIN)
                - self.px(SCROLLBAR_GUTTER) - 2*self.px(1))

    def set_sidebar_width(self, key, expanded):
        sidebar = self.sidebars[key]
        sidebar.actual = expanded if sidebar.open else 0
        if sidebar.open:
            sidebar.frame.configure(width=sidebar.actual)

    def start_sidebar_drag(self, key, event):
        self.sidebar_drag = (key, event.x_root, self.sidebars[key].actual)
        self.hide_tooltip()

    def drag_sidebar(self, event):
        if self.sidebar_drag:
            key, origin, width = self.sidebar_drag
            self.resize_sidebar(key, width + event.x_root - origin)

    def resize_sidebar(self, key, proposed):
        sidebar = self.sidebars[key]
        used = sum(other.actual for other in self.sidebars.values() if other is not sidebar)
        maximum = self.sidebar_budget(self.body_width, self.inspector.winfo_width()) - used
        width = max(self.px(sidebar.minimum), min(proposed, maximum, self.px(sidebar.maximum)))
        sidebar.width = round(width / self.dp)
        self.set_sidebar_width(key, width)
        if key == "files":
            self.file_detail.configure(wraplength=max(1, width - self.px(24)))
        return "break"

    def show_file_menu(self, event):
        item = self.file_tree.identify_row(event.y) if event.num == 3 else self.file_tree.focus()
        if item:
            self.file_tree.selection_set(item)
            self.select_document()
            for index in (0, 1):
                self.file_menu.entryconfigure(index, state="disabled" if self.busy else "normal")
            self.hide_tooltip()
            x, y = ((event.x_root, event.y_root) if event.num == 3 else
                    (self.file_tree.winfo_rootx(), self.file_tree.winfo_rooty()))
            self.file_menu.tk_popup(x, y)
        return "break"

    def file_hover(self, event):
        self.schedule_file_tooltip(self.file_tree.identify_row(event.y))

    def focused_file_tooltip(self, _=None):
        if self.file_tree.focus_get() == self.file_tree:
            self.schedule_file_tooltip(self.file_tree.focus() or next(iter(self.file_tree.selection()), ""))

    def schedule_file_tooltip(self, item):
        if item == self.tooltip_item:
            return
        self.hide_tooltip()
        if item:
            self.tooltip_item = item
            self.tooltip_job = self.root.after(550, lambda: self.show_file_tooltip(item))

    def schedule_sidebar_tooltip(self, key):
        self.hide_tooltip()
        self.tooltip_job = self.root.after(550, lambda: self.show_sidebar_tooltip(key))

    def show_sidebar_tooltip(self, key):
        self.tooltip_job = None
        button = self.sidebars[key].rail
        self.show_tooltip(button.cget("text"), button.winfo_rootx() + button.winfo_width() + self.px(6),
                          button.winfo_rooty() + self.px(8))

    def show_file_tooltip(self, item):
        self.tooltip_job = None
        rect = self.file_tree.bbox(item)
        if not rect or not self.sidebars["files"].open:
            return
        path = self.documents[item].path
        same_name = sum(job.path.name.casefold() == path.name.casefold() for job in self.documents.values()) > 1
        text_width = Font(root=self.root, font=self.font()).measure(path.name)
        if not same_name and text_width + self.px(12) <= rect[2]:
            return
        self.show_tooltip(str(path), self.file_tree.winfo_rootx() + self.px(12),
                          self.file_tree.winfo_rooty() + rect[1] + rect[3])

    def show_tooltip(self, text, x, y):
        tip = self.tooltip = tk.Toplevel(self.root)
        tip.overrideredirect(True)
        tip.transient(self.root)
        field = self.label(tip, text, size=12, padx=self.px(8), pady=self.px(5),
                           wraplength=self.px(380), justify="left")
        field.configure(bg=WHITE, highlightthickness=1, highlightbackground=BORDER)
        field.pack()
        tip.update_idletasks()
        self.window_layout.place_popup(tip, x, y)

    def hide_tooltip(self, _=None):
        self.tooltip_item = None
        if self.tooltip_job is not None:
            self.root.after_cancel(self.tooltip_job)
            self.tooltip_job = None
        if self.tooltip is not None:
            self.tooltip.destroy()
            self.tooltip = None

    def run(self, task, done, failed):
        future = self.executor.submit(task)

        def poll():
            if not future.done():
                self.root.after(35, poll)
                return
            try:
                result = future.result()
            except Exception as error:
                failed(error)
            else:
                done(result)

        self.root.after(10, poll)

    def open_dialog(self):
        if self.busy:
            return
        paths = filedialog.askopenfilenames(title="打开 PDF", filetypes=[("PDF 文件", "*.pdf")])
        if paths:
            self.add_paths(paths)

    def open_folder(self):
        if self.busy:
            return
        path = filedialog.askdirectory(title="导入 PDF 文件夹", mustexist=True)
        if path:
            self.add_paths((path,))

    def drop(self, event):
        self.add_paths(self.root.tk.splitlist(event.data))

    def add_paths(self, paths):
        if self.busy:
            return
        added = []
        was_batch = len(self.documents) > 1
        try:
            for path in pdf_inputs(paths):
                resolved = path.resolve()
                key = os.path.normcase(str(resolved))
                if key not in self.documents:
                    job = DocumentTask(resolved)
                    self.documents[key] = job
                    self.update_file(job)
                    added.append(key)
        except (OSError, RuntimeError) as error:
            self.show_error("导入失败", error)
        if added:
            files = self.sidebars["files"]
            if not was_batch and len(self.documents) > 1 and not files.manually_toggled and not files.open:
                files.open = True
                self.show_sidebar("files")
                self.layout_sidebars()
            if self.active is None:
                self.file_tree.selection_set(added[0])
                self.select_document()
            self.update_export_button()
            self.refresh_analysis_progress()
            self.next_analysis()
        elif not self.analysis_progress_mode:
            self.status.configure(text="没有可添加的 PDF")

    def update_file(self, job):
        key = os.path.normcase(str(job.path))
        filename = job.path.name
        if job.status != "就绪":
            filename += f"\n{job.status}"
        options = {"text": filename,
                   "tags": ("error",) if job.changed or job.import_error or job.export_status == "导出失败" else ()}
        if self.file_tree.exists(key):
            self.file_tree.item(key, **options)
        else:
            self.file_tree.insert("", "end", iid=key, **options)
        if job is self.active:
            detail = ("文件已变更。请重新载入。" if job.changed else
                      job.import_error or (job.export_detail if job.status != "有改动" else ""))
            self.file_detail.configure(text=detail[:170], fg=AMBER if options["tags"] else MUTED)
            if detail:
                self.file_detail.grid()
            else:
                self.file_detail.grid_remove()

    def reload_document(self):
        if self.busy or not self.active:
            return
        key = os.path.normcase(str(self.active.path))
        self.documents[key] = self.active = DocumentTask(self.active.path)
        self.update_file(self.active)
        self.show_document()

    def remove_document(self, _=None):
        selection = self.file_tree.selection()
        if self.busy or not selection:
            return "break"
        key = selection[0]
        index = list(self.documents).index(key)
        job = self.documents.pop(key)
        self.hide_tooltip()
        self.file_tree.delete(key)
        if job is self.active:
            self.active = None
            if self.documents:
                remaining = list(self.documents)
                replacement = remaining[min(index, len(remaining)-1)]
                self.file_tree.selection_set(replacement)
                self.file_tree.focus(replacement)
                self.select_document()
            else:
                self.file_detail.grid_remove()
                self.show_document()
        self.update_export_button()
        self.refresh_analysis_progress()
        self.next_analysis()
        return "break"

    def mark_source_changed(self, job):
        job.changed = True
        self.update_file(job)
        if self.active is job:
            self.loading_page = False
            self.image = None
            self.corrected_image = None
            self.update_controls()
            self.schedule_paint()

    def select_document(self, _=None):
        selected = self.file_tree.selection()
        if not selected:
            return
        job = self.documents[selected[0]]
        if self.active is job:
            self.focused_file_tooltip()
            return
        self.commit_angle()
        if self.active and self.tree.get_children():
            self.active.scroll = self.tree.yview()[0]
        self.active = job
        self.update_file(job)
        self.show_document()
        self.focused_file_tooltip()

    def show_document(self):
        self.thumbnails.clear()
        self.tree.delete(*self.tree.get_children())
        for index in range(len(self.pages)):
            self.update_row(index)
        if self.pages:
            self.tree.selection_set(str(self.index))
            self.tree.yview_moveto(self.active.scroll)
        self.load_preview()
        self.queue_thumbnails()

    def update_row(self, index):
        options = {"text": str(index + 1), "image": self.thumbnails.get(index, self.page_placeholder)}
        if self.tree.exists(str(index)):
            self.tree.item(str(index), **options)
        else:
            self.tree.insert("", "end", iid=str(index), **options)

    def remember_thumbnail(self, job, index, image):
        limit = self.px(THUMBNAIL_MAX)
        image.thumbnail((limit, limit), Image.Resampling.LANCZOS)
        with BytesIO() as compressed:
            image.save(compressed, format="JPEG", quality=87)
            job.thumbnails[index] = compressed.getvalue()
        if job is self.active:
            self.queue_thumbnails()

    def queue_thumbnails(self, _=None):
        if self.thumbnail_job is None:
            self.thumbnail_job = self.root.after_idle(self.show_thumbnails)

    def show_thumbnails(self):
        self.thumbnail_job = None
        if not self.pages or not self.sidebars["pages"].open:
            return
        width = max(1, self.tree.winfo_width() - self.px(8))
        height = min(self.px(THUMBNAIL_MAX), round(width * 1.42))
        if self.thumbnail_width != width:
            ttk.Style(self.tree).configure("Pages.Treeview", rowheight=height + self.px(24))
            for index in self.thumbnails:
                self.tree.item(str(index), image=self.page_placeholder)
            self.thumbnails.clear()
            self.thumbnail_width = width
        first, last = self.tree.yview()
        start = max(0, int(first * len(self.pages)) - 1)
        stop = min(len(self.pages), int(last * len(self.pages)) + 2)
        counts = range(start, stop)
        for index in tuple(self.thumbnails):
            if index not in counts:
                self.tree.item(str(index), image=self.page_placeholder)
                del self.thumbnails[index]
        for index in counts:
            image = self.active.thumbnails.get(index)
            if image is not None and index not in self.thumbnails:
                with Image.open(BytesIO(image)) as paper:
                    paper.thumbnail((max(1, width - 2), height), Image.Resampling.LANCZOS)
                    tile = Image.new("RGBA", (paper.width + 2, paper.height + 2), PAPER_EDGE)
                    tile.paste(paper, (1, 1))
                self.thumbnails[index] = ImageTk.PhotoImage(tile)
                self.update_row(index)

    def load_preview(self):
        self.image = None
        self.page_size_points = None
        self.corrected_image = None
        self.loading_page = bool(self.pages) and not self.active.changed
        self.fit()
        self.pointer_up()
        self.update_controls()
        self.next_analysis()

    def next_analysis(self):
        if self.closing or self.analyzing or self.busy:
            return
        self.refresh_analysis_progress()
        active = self.active
        if self.loading_page:
            self.run_preview(active, active.index)
            return
        pending = [job for job in self.documents.values() if not job.settled]
        if not pending:
            self.update_export_button()
            return
        unopened = [job for job in pending if job.pages is None]
        if unopened:
            self.run_import(active if active in unopened else unopened[0])
            return
        job = active if active in pending else pending[0]
        while job.pages[job.analysis_cursor].directions is not None:
            job.analysis_cursor += 1
        index = job.index if job.pages[job.index].directions is None else job.analysis_cursor
        self.run_page_analysis(job, index)

    def set_analysis_progress_mode(self, mode):
        if mode == self.analysis_progress_mode:
            return
        if self.analysis_progress_mode == "indeterminate":
            self.progress.stop()
        self.analysis_progress_mode = mode
        if mode is None:
            self.progress.pack_forget()
            if self.analysis_progress_job is not None:
                self.root.after_cancel(self.analysis_progress_job)
                self.analysis_progress_job = None
            return
        self.progress.configure(mode=mode, value=0)
        self.progress.pack(side="left", padx=self.px(10))
        if mode == "indeterminate":
            self.progress.start(50)

    def refresh_analysis_progress(self):
        if self.busy or self.closing:
            return
        jobs = tuple(self.documents.values())
        if not any(not job.settled for job in jobs):
            was_analyzing = self.analysis_progress_mode is not None
            self.set_analysis_progress_mode(None)
            self.analysis_times.clear()
            if not jobs:
                self.status.configure(text="")
            elif was_analyzing:
                failures = sum(bool(job.import_error) for job in jobs)
                message = f"分析完成 · {failures} 份无法打开" if failures else "分析完成"
                self.status.configure(text=message)
            return
        if any(job.pages is None and not job.settled for job in jobs):
            self.set_analysis_progress_mode("indeterminate")
            self.status.configure(text="正在读取页数")
        else:
            self.set_analysis_progress_mode("determinate")
            counted = [job for job in jobs if job.pages and not job.changed and not job.import_error]
            total = sum(len(job.pages) for job in counted)
            done = sum(job.analyzed for job in counted)
            self.progress.configure(maximum=total, value=done)
            message = f"正在分析 · {done}/{total} 页"
            if self.analysis_times:
                remaining = (total - done) * sum(self.analysis_times) / len(self.analysis_times)
                if self.analysis_page_started is not None:
                    remaining -= monotonic() - self.analysis_page_started
                seconds = max(1, ceil(remaining))
                duration = f"{seconds} 秒" if seconds < 60 else f"{seconds // 60} 分 {seconds % 60:02d} 秒"
                message += f" · 预计剩余 {duration}"
            self.status.configure(text=message)
        if self.analysis_progress_job is None:
            self.analysis_progress_job = self.root.after(1000, self.tick_analysis_progress)

    def tick_analysis_progress(self):
        self.analysis_progress_job = None
        self.refresh_analysis_progress()

    def run_analysis_task(self, job, task, done, failed):
        self.analyzing = True

        def finish(callback, result):
            self.analysis_page_started = None
            if self.closing:
                self.finish_close()
                return
            try:
                if self.documents.get(os.path.normcase(str(job.path))) is job:
                    callback(result)
            finally:
                self.analyzing = False
                self.update_export_button()
                self.root.after_idle(self.next_analysis)

        self.run(task, lambda value: finish(done, value), lambda error: finish(failed, error))

    def run_import(self, job):
        def loaded(result):
            count, blocked, job.version = result
            job.pages = [PageState(blocked=blocked.get(index, "")) for index in range(count)]
            self.update_file(job)
            if self.active is job:
                self.show_document()

        def failed(error):
            if isinstance(error, SourceChangedError):
                self.mark_source_changed(job)
                return
            job.import_error = f"无法打开：{error}"
            self.update_file(job)
            if self.active is job:
                self.schedule_paint()

        self.run_analysis_task(job, lambda: read_document(job.path), loaded, failed)

    def run_preview(self, job, index):
        def loaded(result):
            if job is self.active and index == self.index:
                self.image, self.page_size_points = result
                self.loading_page = False
                if index not in job.thumbnails:
                    self.remember_thumbnail(job, index, self.image.copy())
                self.update_controls(preserve_input=True)
                self.schedule_paint()

        def failed(error):
            if isinstance(error, SourceChangedError):
                self.mark_source_changed(job)
                return
            if job is self.active and index == self.index:
                self.loading_page = False
                self.schedule_paint()

        self.run_analysis_task(job, lambda: read_page(job.path, index, job.version), loaded, failed)

    def run_page_analysis(self, job, index):
        def finish(result):
            image, directions, elapsed = result
            if elapsed is not None:
                self.analysis_times.append(elapsed)
            page = job.pages[index]
            page.directions = directions
            page.apply_automatic()
            job.analyzed += 1
            if image is not None and index not in job.thumbnails:
                self.remember_thumbnail(job, index, image)
            self.update_file(job)
            if job is self.active:
                self.update_row(index)
                if self.index == index:
                    self.update_controls(preserve_input=True)
                    self.schedule_paint()

        def work():
            started = monotonic()
            source_version(job.path, job.version)
            with pdfium.PdfDocument(job.path) as document:
                page = document[index]
                try:
                    image, directions = render(page, thumbnail_size), analyze_directions(page)
                    source_version(job.path, job.version)
                    return image, directions, monotonic() - started
                finally:
                    page.close()

        unavailable = Estimate(None, True, "无法自动分析此页")

        def failed(error):
            if isinstance(error, SourceChangedError):
                self.mark_source_changed(job)
            else:
                finish((None, Directions(unavailable, unavailable), None))

        thumbnail_size = self.px(THUMBNAIL_MAX)
        self.analysis_page_started = monotonic()
        self.run_analysis_task(job, work, finish, failed)

    def select_page(self, _):
        selection = self.tree.selection()
        if selection and int(selection[0]) != self.index:
            self.commit_angle()
            self.active.index = int(selection[0])
            self.load_preview()

    def move_page(self, direction):
        if self.pages:
            index = min(max(self.index + direction, 0), len(self.pages) - 1)
            self.tree.selection_set(str(index))
            self.tree.see(str(index))
        return "break"

    def update_controls(self, preserve_input=False):
        page = self.pages[self.index] if self.pages else None
        self.syncing = True
        if not (preserve_input and self.input.focus_get() == self.input and self.angle.get() != self.displayed_angle):
            self.displayed_angle = f"{page.angle if page else 0:.2f}"
            self.angle.set(self.displayed_angle)
        self.alignment.set(ALIGNMENTS[page.alignment if page else "vertical"])
        self.syncing = False
        active = bool(page and not page.blocked and not self.busy and not self.active.changed)
        for widget in (self.input, self.reset_button):
            widget.configure(state="normal" if active else "disabled")
        for button in self.direction_buttons:
            button.configure(state="normal" if active else "disabled")
        estimate = page.estimate if page else None
        self.apply_suggestion.configure(state="normal" if active and estimate and estimate.angle is not None else "disabled")
        if page and active and estimate and estimate.angle is not None:
            self.suggestion.configure(text=f"建议 {estimate.angle:+.2f}°")
            self.suggestion.pack(anchor="w", pady=(self.px(4), 0), before=self.page_actions)
        else:
            self.suggestion.pack_forget()
        if page and page.angle and not page.blocked and self.image is not None:
            _, _, scale = fitted_rotation(*self.page_size_points, page.angle)
            self.content_scale.configure(text=f"内容缩放 {scale:.2%}")
            self.content_scale.pack(anchor="w", pady=(self.px(4), 0), before=self.page_actions)
        else:
            self.content_scale.pack_forget()
        reason = page.blocked if page else ""
        if self.active and self.active.changed:
            reason = "右键文件并重新载入。"
        if reason:
            self.reason.configure(text=reason)
            self.reason.pack(anchor="w", pady=(self.px(4), 0), before=self.page_actions)
        else:
            self.reason.pack_forget()
        self.guide_control.configure(state="normal" if page and not self.active.changed else "disabled")
        self.page_count.configure(text=f"{self.index + 1} / {len(self.pages)} 页" if page else "")
        self.update_export_button()

    def ready_to_export(self):
        return bool(self.active and self.active.ready and not self.busy)

    def ready_to_batch(self):
        jobs = list(self.documents.values())
        return (not self.busy and any(job.ready for job in jobs)
                and all(job.settled for job in jobs))

    def update_export_button(self):
        multiple = len(self.documents) > 1
        small = 0 < self.toolbar_width < self.px(1050)
        prefix = "ToolbarCompact." if small else ""
        export_state = "normal" if self.ready_to_export() else "disabled"
        self.export_button.configure(state=export_state, width=0 if small else 11,
                                     style=f"{prefix}{'TButton' if multiple else 'Primary.TButton'}",
                                     text="导出当前 PDF" if multiple else "导出 PDF")
        self.batch_button.configure(state="normal" if self.ready_to_batch() else "disabled",
                                    width=0 if small else 11,
                                    style=f"{prefix}{'Primary.TButton' if multiple else 'TButton'}")
        self.export_dropdown.configure(state=export_state, style=f"{prefix}Import.TMenubutton")
        self.export_menu.entryconfigure(0, state=export_state)
        compact = multiple and 0 < self.toolbar_width < self.px(760)
        if multiple:
            if not self.batch_button.winfo_manager():
                self.batch_button.pack(side="right")
        else:
            self.batch_button.pack_forget()
        secondary, hidden = (self.export_dropdown, self.export_button) if compact else (self.export_button, self.export_dropdown)
        hidden.pack_forget()
        secondary.pack(side="right", padx=(0, self.px(6)) if multiple else 0)
        if multiple and self.batch_button.winfo_manager():
            self.batch_button.pack_configure(before=secondary)
        for widget in (self.open_button, self.folder_button):
            widget.configure(state="disabled" if self.busy else "normal")

    def change_alignment(self, _=None):
        page = self.pages[self.index]
        page.alignment = next(key for key, label in ALIGNMENTS.items() if label == self.alignment.get())
        page.apply_automatic()
        self.pointer_up()
        self.update_file(self.active)
        self.update_row(self.index)
        self.update_controls()
        self.schedule_paint()

    def select_direction(self, index):
        button = self.direction_buttons[index]
        if not button.instate(["disabled"]):
            button.invoke()
            button.focus_set()
        return "break"

    def use_suggestion(self):
        estimate = self.pages[self.index].estimate
        if estimate and estimate.angle is not None:
            self.set_angle(estimate.angle, manual=False)

    def commit_angle(self, _=None):
        if self.syncing or not self.pages or self.input.cget("state") == "disabled":
            return
        try:
            value = float(self.angle.get())
            if not isfinite(value) or abs(value) > MAX_ANGLE:
                raise ValueError
        except ValueError:
            self.status.configure(text=f"请输入 −{MAX_ANGLE}° 到 +{MAX_ANGLE}° 的角度")
            self.update_controls()
            return
        if round(value, 2) != self.pages[self.index].angle:
            self.set_angle(value)

    def set_angle(self, value, manual=True):
        page = self.pages[self.index]
        if not page.blocked and not self.busy and not self.active.changed:
            page.angle = round(value, 2)
            page.manual = manual
            self.update_file(self.active)
            self.update_row(self.index)
            self.update_controls()
            self.schedule_paint()

    def fit(self):
        self.zoom, self.pan = None, (0, 0)
        self.schedule_paint()

    def zoom_at_pointer(self, event):
        width = self.canvas.winfo_width()
        if self.mode.get() == "并排":
            pane = width / 2
            center_x = pane * (.5 if event.x < pane else 1.5)
        else:
            center_x = width / 2
        self.scale(1.15 ** (event.delta / 120), (event.x - center_x, event.y - self.canvas.winfo_height() / 2))
        return "break"

    def scale(self, factor, anchor=(0, 0)):
        current = self.zoom if self.zoom is not None else self.display_zoom
        if self.image is not None and current:
            self.zoom = min(8, max(0.05, current * factor))
            ratio = self.zoom / current
            self.pan = tuple(point + (offset - point) * ratio for offset, point in zip(self.pan, anchor))
            self.schedule_paint()

    def sync_preview_scroll(self, content, viewport):
        self.preview_extent = tuple(zip(content, viewport))
        pan = []
        for scrollbar, (length, available), offset in zip(self.preview_scrollbars, self.preview_extent, self.pan):
            offset, first, last = scroll_position(length, available, offset)
            pan.append(offset)
            scrollbar.set(first, last)
        self.pan = tuple(pan)

    def scroll_preview(self, axis, action, value, unit=None):
        content, viewport = self.preview_extent[axis]
        travel = max(0, content - viewport)
        if travel <= 1:
            return
        pan = list(self.pan)
        if action == "moveto":
            pan[axis] = travel / 2 - float(value) * content
        elif action == "scroll":
            step = viewport * .85 if unit == "pages" else self.px(28)
            pan[axis] -= int(value) * step
        self.pan = tuple(pan)
        self.schedule_paint()

    def update_preview_toolbar(self, width):
        self.can_split = width >= self.px(SPLIT_MIN)
        if not self.can_split and self.mode.get() == "并排":
            self.mode.set("校正")
        ready = self.image is not None
        state = "normal" if ready else "disabled"
        for i, (mode, button) in enumerate(self.view_buttons.items()):
            choice = state if mode != "并排" or self.can_split else "disabled"
            button.configure(state=choice)
            self.view_menu.entryconfigure(i, state=choice)
        for control in (self.view_dropdown, self.fit_button, self.zoom_in, self.zoom_out):
            control.configure(state=state)

    def schedule_paint(self, _=None):
        if self.paint_job is None:
            self.paint_job = self.root.after(24, self.paint)

    def paint(self):
        self.paint_job = None
        canvas = self.canvas
        canvas.delete("all")
        self.photos.clear()
        self.guide_panes.clear()
        width, height = canvas.winfo_width(), canvas.winfo_height()
        self.update_preview_toolbar(width)
        if self.image is None:
            self.sync_preview_scroll((0, 0), (width, height))
            self.display_zoom = None
            self.zoom_label.configure(text="—")
            if self.source:
                text = ("文件已变更" if self.active.changed else
                        "页面预览不可用" if self.active.import_error or self.pages else "等待打开 PDF…")
                canvas.create_text(width/2, height/2, text="正在载入页面…" if self.loading_page else text,
                                   fill=MUTED, font=self.font())
            else:
                canvas.create_window(width/2, height/2, window=self.placeholder)
            return
        page = self.pages[self.index]
        angle = 0 if page.blocked else page.angle
        modes = ("原图", "校正") if self.mode.get() == "并排" else (self.mode.get(),)
        part = width / len(modes)
        if self.corrected_image is None or self.corrected_angle != angle:
            self.corrected_angle = angle
            self.corrected_image = corrected_preview(self.image, self.page_size_points, angle)
        correction = self.corrected_image
        reference = self.image if modes == ("原图",) else correction
        margin = self.px(30)
        fit = max(0.01, min((part - margin) / reference.width, (height - margin*2) / reference.height))
        physical_scale = self.page_size_points[0] * (96 / 72) * self.dp / self.image.width
        scale = fit if self.zoom is None else physical_scale * self.zoom
        self.display_zoom = scale / physical_scale
        self.zoom_label.configure(text=f"{self.display_zoom:.0%}")
        self.sync_preview_scroll((round(reference.width * scale), round(reference.height * scale)),
                                 (int(part), height))
        for position, mode in enumerate(modes):
            image = self.image if mode == "原图" else correction
            w, h = max(1, round(image.width * scale)), max(1, round(image.height * scale))
            x = round((position + 0.5) * part + self.pan[0] - w/2)
            y = round(height/2 + self.pan[1] - h/2)
            left, right = round(position * part), round((position + 1) * part)
            xa, ya, xb, yb = max(left, x), max(0, y), min(right, x+w), min(height, y+h)
            if xb > xa and yb > ya:
                offset = self.px(2)
                canvas.create_rectangle(xa, ya, min(right, xb+offset), min(height, yb+offset),
                                        fill=SHADOW, outline="")
                box = ((xa-x)*image.width/w, (ya-y)*image.height/h, (xb-x)*image.width/w, (yb-y)*image.height/h)
                visible = image.resize((xb-xa, yb-ya), Image.Resampling.BILINEAR, box=box)
                photo = ImageTk.PhotoImage(visible)
                self.photos.append(photo)
                canvas.create_image(xa, ya, anchor="nw", image=photo)
                if xa == x:
                    canvas.create_line(xa, ya, xa, yb, fill=PAPER_EDGE)
                if ya == y:
                    canvas.create_line(xa, ya, xb, ya, fill=PAPER_EDGE)
                if xb == x+w:
                    canvas.create_line(xb, ya, xb, yb, fill=PAPER_EDGE)
                if yb == y+h:
                    canvas.create_line(xa, yb, xb, yb, fill=PAPER_EDGE)
            if len(modes) == 2:
                label_x = (left+right)/2
                canvas.create_text(label_x, self.px(24), text=mode, fill=INK, font=self.font())
            if self.guide.get():
                self.draw_guide(page.alignment, left, right, height)
        if len(modes) == 2:
            canvas.create_line(part, 0, part, height, fill=DIVIDER, width=self.px(1))

    def draw_guide(self, mode, left, right, height):
        top = self.px(36)
        vertical = mode == "vertical"
        start, end = (left, right) if vertical else (top, height)
        position = start + self.guide_position[mode] * (end - start)
        self.guide_panes.append((mode, left, right, start, end, position))
        line = (position, top, position, height) if vertical else (left, position, right, position)
        x, y = (position, top) if vertical else (left + self.px(10), position)
        radius = self.px(3)
        self.canvas.create_line(*line, fill=GUIDE, width=self.px(1), dash=(self.px(5), self.px(4)), tags="guide")
        self.canvas.create_oval(x-radius, y-radius, x+radius, y+radius, fill=ACCENT, outline=WHITE, tags="guide")

    def pointer_down(self, event):
        for mode, left, right, start, end, position in self.guide_panes:
            vertical = mode == "vertical"
            cursor = event.x if vertical else event.y
            if left <= event.x < right and event.y >= self.px(20) and abs(cursor - position) <= self.px(8):
                self.guide_drag = (mode, start, end, cursor - position)
                self.canvas.configure(cursor="sb_h_double_arrow" if vertical else "sb_v_double_arrow")
                return
        self.drag = (event.x, event.y, *self.pan)

    def pointer_up(self, _=None):
        self.guide_drag = self.drag = None
        self.canvas.configure(cursor="")

    def pointer_move(self, event):
        if self.guide_drag is not None:
            mode, start, end, offset = self.guide_drag
            coordinate = event.x if mode == "vertical" else event.y
            self.guide_position[mode] = min(.98, max(.02, (coordinate - start - offset) / (end - start)))
            self.schedule_paint()
        elif self.drag and self.image is not None:
            x, y, old_x, old_y = self.drag
            self.pan = (old_x + event.x - x, old_y + event.y - y)
            self.schedule_paint()

    def export_dialog(self):
        if not self.ready_to_export():
            return
        self.commit_angle()
        path = filedialog.asksaveasfilename(title="导出 PDF", initialdir=self.source.parent,
                                           initialfile=self.source.stem + "_已校正.pdf", defaultextension=".pdf",
                                           filetypes=[("PDF 文件", "*.pdf")])
        if path:
            self.export_to(Path(path))

    def export_to(self, target):
        if not self.ready_to_export():
            return
        try:
            if any(target.resolve() == job.path or (target.exists() and job.path.exists() and target.samefile(job.path))
                   for job in self.documents.values()):
                raise ValueError("请选择与导入的 PDF 不同的保存位置。")
        except (OSError, ValueError) as error:
            self.show_error("导出失败", error)
            return
        self.export_jobs([self.active], target, batch=False)

    def batch_dialog(self):
        if not self.ready_to_batch():
            return
        self.commit_angle()
        path = filedialog.askdirectory(title="选择批量导出文件夹", mustexist=True,
                                       initialdir=self.source.parent if self.source else None)
        if path:
            self.export_batch(Path(path))

    def export_batch(self, folder):
        if self.ready_to_batch():
            self.export_jobs([job for job in self.documents.values() if job.ready], folder, batch=True)

    def export_jobs(self, jobs, destination, *, batch):
        items = iter((job, job.angles()) for job in jobs)
        reserved = {job.path for job in self.documents.values()}
        total = len(jobs)
        completed = succeeded = 0
        self.set_analysis_progress_mode(None)
        self.busy = True
        for job in jobs:
            job.export_status = "等待导出"
            job.export_detail = ""
            self.update_file(job)
        self.update_controls()
        self.progress.configure(maximum=total, value=0)
        self.progress.pack(side="left", padx=self.px(12))

        def next_export():
            nonlocal completed, succeeded
            item = next(items, None)
            if item is None:
                errors = total - succeeded
                self.status.configure(text=f"已导出 {succeeded} 份 · {errors} 份失败" if errors else "导出完成")
                self.progress.pack_forget()
                folder = destination if batch else destination.parent
                self.completion_dialog(succeeded > 0, folder, None if batch else destination)
                self.busy = False
                self.update_controls()
                self.next_analysis()
                return

            job, angles = item
            job.export_status = "正在导出"
            self.update_file(job)
            self.status.configure(text=f"正在导出 · {completed}/{total} 份")

            def work():
                if batch:
                    return export_unique(job.path, destination, angles, reserved=reserved, version=job.version)
                _, blocked = export_pdf(job.path, destination, angles, version=job.version)
                return destination, blocked

            def finished(result):
                nonlocal succeeded
                target, blocked = result
                succeeded += 1
                job.export_status = "已导出"
                job.exported_angles = angles
                job.export_detail = target.name
                if blocked:
                    job.export_detail += f" · {len(blocked)} 页保留原样"
                advance()

            def failed(error):
                job.export_status = "导出失败"
                job.export_detail = f"导出失败：{error}"
                if isinstance(error, SourceChangedError):
                    self.mark_source_changed(job)
                advance()

            def advance():
                nonlocal completed
                completed += 1
                self.update_file(job)
                self.progress.configure(value=completed)
                self.root.after_idle(next_export)

            self.run(work, finished, failed)

        next_export()

    def completion_dialog(self, success, folder, target):
        window = tk.Toplevel(self.root)
        window.title("PDF 校正")
        window.transient(self.root)
        window.resizable(False, False)
        panel = tk.Frame(window, bg=SURFACE, padx=self.px(20), pady=self.px(16))
        panel.pack(fill="both", expand=True)
        self.label(panel, "导出完成" if success else "导出失败", size=16, bold=True).pack(anchor="w")
        buttons = tk.Frame(panel, bg=SURFACE)
        buttons.pack(fill="x", pady=(self.px(16), 0))

        def open_path(path):
            try:
                os.startfile(path)
            except OSError as error:
                messagebox.showerror("无法打开", str(error), parent=window)
            else:
                window.destroy()

        if success and target is not None:
            ttk.Button(buttons, text="打开文件", command=lambda: open_path(target)).pack(side="left")
        if success:
            ttk.Button(buttons, text="打开文件夹", command=lambda: open_path(folder)).pack(side="left", padx=(0, self.px(6)))
        ok = ttk.Button(buttons, text="确定", style="Primary.TButton", command=window.destroy)
        ok.pack(side="right")
        window.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - window.winfo_reqwidth()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - window.winfo_reqheight()) // 2
        self.window_layout.place_popup(window, x, y)
        window.bind("<Return>", lambda _: window.destroy())
        window.bind("<Escape>", lambda _: window.destroy())
        window.grab_set()
        ok.focus_set()
        self.root.wait_window(window)

    def show_error(self, title, error):
        self.status.configure(text=title)
        messagebox.showerror(title, str(error), parent=self.root)

    def close(self):
        if self.busy or self.closing:
            return
        self.closing = True
        self.window_layout.save()
        self.root.withdraw()
        if not self.analyzing:
            self.finish_close()

    def finish_close(self):
        self.executor.shutdown(wait=True, cancel_futures=True)
        for pending in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(pending)
        self.root.destroy()


def main():
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    root = TkinterDnD.Tk()
    app = App(root)
    if len(sys.argv) > 1:
        root.after(10, lambda: app.add_paths(sys.argv[1:]))
    root.mainloop()


if __name__ == "__main__":
    main()
