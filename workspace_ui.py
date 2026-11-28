"""Shared desktop chrome and responsive scrollbars for the PDF workbench."""

from tkinter import ttk

from PIL import Image, ImageDraw, ImageTk


WHITE = "#FFFFFF"
SURFACE = "#F1EFEA"
INK = "#28332C"
MUTED = "#4E5A50"
BORDER = "#D6D2C9"
DIVIDER = "#DDDAD2"
ACCENT = "#3F6553"
SELECTED = "#E4EBE2"
SELECTED_HOVER = "#DDE7DD"
HOVER = "#EAE7E0"
AMBER = "#875000"
GUIDE = "#37705A"
SHADOW = "#E4E0D7"
PAPER_EDGE = "#CDC8BF"
SCROLLBAR_GUTTER = 14


def install_chrome(style, px):
    """Draw compact control and scrollbar assets at Tk's display scale."""
    images = []

    def rounded(size, rectangle, radius, fill, outline=None, *, rail_marker=False, background=None):
        oversample = 4
        image = Image.new("RGBA", tuple(length * oversample for length in size), background)
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle(tuple(value * oversample for value in rectangle),
            radius=radius * oversample, fill=fill, outline=outline, width=max(1, px(1) * oversample))
        if rail_marker:
            draw.rounded_rectangle(tuple(px(value) * oversample for value in (3, 13, 5, 31)),
                                   radius=px(1) * oversample, fill=ACCENT)
        photo = ImageTk.PhotoImage(image.resize(size, Image.Resampling.LANCZOS))
        images.append(photo)
        return photo

    def button(name, default, hover, pressed, style_name, *, accent=False, quiet=False):
        side = px(20)

        def surface(fill, stroke):
            return rounded((side, side), (1, 1, side-2, side-2), px(5), fill, stroke, background=SURFACE)

        border = ACCENT if accent else default if quiet else BORDER
        styles = [
            ("disabled", surface("#EAE7DF", "#EAE7DF")),
            ("pressed", "focus", surface(pressed, INK if accent else ACCENT)),
            ("pressed", surface(pressed, border)),
            ("focus", "active", surface(hover, INK if accent else ACCENT)),
            ("focus", surface(default, INK if accent else ACCENT)),
            ("active", surface(hover, border)),
        ]
        element = f"Workbench.{name}.border"
        style.element_create(element, "image", surface(default, border), *styles,
                             border=px(6), sticky="nswe")
        style.layout(style_name, [(element, {"sticky": "nswe", "children": [
            ("Button.padding", {"sticky": "nswe", "children": [
                ("Button.label", {"sticky": "nswe"}),
            ]}),
        ]})])

    button("action", SURFACE, HOVER, SELECTED, "TButton")
    button("primary", ACCENT, "#355748", "#2D4C3E", "Primary.TButton", accent=True)
    button("quiet", SURFACE, HOVER, SELECTED, "Quiet.TButton", quiet=True)
    style.layout("Toolbar.Import.TMenubutton", [("Workbench.action.border", {"sticky": "nswe", "children": [
        ("Menubutton.padding", {"sticky": "", "children": [
            ("Menubutton.label", {"side": "left"}),
            ("Menubutton.indicator", {"side": "right"}),
        ]}),
    ]})])

    def segment(fill, outline=None):
        side = px(18)
        return rounded((side, side), (0, 0, side-1, side-1), px(5), fill, outline, background=SURFACE)

    style.element_create("Segment.surface", "image", segment(SURFACE),
                         ("disabled", segment(SURFACE)),
                         ("selected", "focus", segment(SELECTED, ACCENT)),
                         ("focus", segment(SURFACE, ACCENT)),
                         ("selected", segment(SELECTED)), ("active", segment(HOVER)),
                         border=px(6), sticky="nswe")
    style.layout("Segment.View.TRadiobutton", [("Segment.surface", {"sticky": "nswe", "children": [
        ("Button.padding", {"sticky": "nswe", "children": [("Button.label", {"sticky": "nswe"})]}),
    ]})])
    style.configure("Segment.View.TRadiobutton", padding=(px(5), px(4)), anchor="center")

    def stepper_arrow(width, upper, fill, color):
        size = (px(width), px(21))
        scale = 4
        image = Image.new("RGB", tuple(length * scale for length in size), fill)
        draw = ImageDraw.Draw(image)
        w, h = image.size
        divider = px(1) * scale
        draw.rectangle((0, 0, divider-1, h-1), fill=DIVIDER)
        if not upper:
            draw.rectangle((0, 0, w-1, divider-1), fill=DIVIDER)
        x, y = w // 2, h // 2
        half_span, rise = px(5) * scale, px(2) * scale
        off = rise if upper else -rise
        draw.line(((x-half_span, y+off), (x, y-off), (x+half_span, y+off)),
                  fill=color, width=px(1.5)*scale, joint="curve")
        photo = ImageTk.PhotoImage(image.resize(size, Image.Resampling.LANCZOS))
        images.append(photo)
        return photo

    for variant, width in (("Angle", 38), ("Compact.Angle", 32)):
        arrows = []
        for upper, direction in ((True, "uparrow"), (False, "downarrow")):
            element = f"{variant}.{direction}"
            style.element_create(element, "image", stepper_arrow(width, upper, SURFACE, INK),
                                 ("disabled", stepper_arrow(width, upper, SURFACE, "#817E74")),
                                 ("pressed", stepper_arrow(width, upper, SELECTED_HOVER, ACCENT)),
                                 sticky="nswe")
            arrows.append((element, {"side": "top" if upper else "bottom", "sticky": "nswe"}))
        style.layout(f"{variant}.TSpinbox", [("Spinbox.field", {"sticky": "nswe", "children": [
            ("null", {"side": "right", "sticky": "ns", "children": arrows}),
            ("Spinbox.padding", {"sticky": "nswe", "children": [("Spinbox.textarea", {"sticky": "nswe"})]}),
        ]})])

    for element, color in (("trough", BORDER), ("pbar", ACCENT)):
        size = (px(9), px(4))
        photo = ImageTk.PhotoImage(Image.new("RGB", size, color))
        images.append(photo)
        style.element_create(f"Footer.{element}", "image", photo, sticky="nswe")
    style.layout("Footer.Horizontal.TProgressbar", [("Footer.trough", {"sticky": "nswe", "children": [
        ("Footer.pbar", {"side": "left", "sticky": "ns"}),
    ]})])

    for direction in ("Vertical", "Horizontal"):
        vertical = direction == "Vertical"
        thickness, minimum = px(SCROLLBAR_GUTTER), px(32)
        gap = px(4)
        size = (thickness, minimum) if vertical else (minimum, thickness)
        rect = (gap, px(2), thickness-gap-1, minimum-px(2)-1)
        if not vertical:
            rect = (rect[1], rect[0], rect[3], rect[2])

        def thumb(fill):
            return rounded(size, rect, px(3), fill)

        element = f"Workbench.{direction}.thumb"
        style.element_create(element, "image", thumb("#828478"),
                             ("pressed", thumb(ACCENT)), ("active", thumb("#7A8578")),
                             ("focus", thumb(ACCENT)), border=px(6), sticky="nswe")
        name = f"{direction}.TScrollbar"
        style.layout(name, [(f"{direction}.Scrollbar.trough", {"sticky": "nswe", "children": [
            (element, {"sticky": "nswe"}),
        ]})])
        style.configure(name, troughcolor=SURFACE, bordercolor=SURFACE, lightcolor=SURFACE,
                        darkcolor=SURFACE, troughrelief="flat", borderwidth=0)
    def rail_surface(fill, *, opened=False, focused=False):
        side = px(44)
        return rounded((side, side), (0, 0, side-1, side-1), px(6), fill, ACCENT if focused else None,
                       rail_marker=opened, background=SURFACE)

    style.element_create("Rail.border", "image", rail_surface(SURFACE),
                         ("selected", "focus", rail_surface(SELECTED, opened=True, focused=True)),
                         ("focus", rail_surface(SURFACE, focused=True)),
                         ("selected", "active", rail_surface(SELECTED_HOVER, opened=True)),
                         ("selected", rail_surface(SELECTED, opened=True)),
                         ("active", rail_surface(HOVER)), sticky="nswe")
    style.layout("Rail.TButton", [("Rail.border", {"sticky": "nswe", "children": [
        ("Button.label", {"sticky": ""}),
    ]})])
    style.configure("Rail.TButton", background=SURFACE)

    size = px(20)
    scale = size * 4 / 20

    def icon(strokes):
        image = Image.new("RGBA", (size*4, size*4))
        draw = ImageDraw.Draw(image)
        for stroke in strokes:
            draw.line([(round(x*scale), round(y*scale)) for x, y in stroke],
                      fill=INK, width=round(1.55*scale), joint="curve")
        return ImageTk.PhotoImage(image.resize((size, size), Image.Resampling.LANCZOS))

    icons = {
        "files": icon([[(4, 15), (2, 15), (2, 3), (10, 3)],
                       [(6, 6), (14, 6), (18, 10), (18, 18), (6, 18), (6, 6)],
                       [(14, 6), (14, 10), (18, 10)]]),
        "pages": icon([[(2, 2), (8, 2), (8, 8), (2, 8), (2, 2)],
                       [(12, 2), (18, 2), (18, 8), (12, 8), (12, 2)],
                       [(2, 12), (8, 12), (8, 18), (2, 18), (2, 12)],
                       [(12, 12), (18, 12), (18, 18), (12, 18), (12, 12)]]),
    }
    return images, icons


class OverflowScrollbar(ttk.Scrollbar):
    """Show a native Tk scrollbar only while its viewport has hidden content."""

    def __init__(self, parent, command, *, row, column, orient="vertical"):
        super().__init__(parent, orient=orient, command=command,
                         style=f"{orient.title()}.TScrollbar", takefocus=True)
        self.visible = False
        self.grid(row=row, column=column, sticky="ns" if orient == "vertical" else "ew")
        self.grid_remove()
        keys = ("Up", "Down") if orient == "vertical" else ("Left", "Right")
        for key, distance in zip(keys, (-1, 1)):
            self.bind(f"<{key}>", lambda _, step=distance: self.scroll(command, step, "units"))
        self.bind("<Prior>", lambda _: self.scroll(command, -1, "pages"))
        self.bind("<Next>", lambda _: self.scroll(command, 1, "pages"))

    @staticmethod
    def scroll(command, distance, unit):
        command("scroll", distance, unit)
        return "break"

    def set(self, first, last):
        super().set(first, last)
        visible = float(first) > 0.00001 or float(last) < 0.99999
        if visible == self.visible:
            return
        self.visible = visible
        if visible:
            self.grid()
        else:
            self.grid_remove()


def scroll_position(content, viewport, offset):
    """Translate a center-relative offset into a scrollbar position and range."""
    travel = max(0, content - viewport)
    if travel <= 1:
        return 0.0, 0.0, 1.0
    offset = min(travel / 2, max(-travel / 2, offset))
    first = (travel / 2 - offset) / content
    return offset, first, first + viewport / content
