"""Monitor-aware window placement. Stored dimensions are device independent."""
import ctypes as c
from ctypes import wintypes as w
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path


@dataclass(frozen=True)
class Monitor:
    name: str
    work: tuple
    scale: float


def fitted(monitor, saved=None):
    """Return an outer window rectangle, bounded by this monitor's work area."""
    left, top, right, bottom = monitor.work
    width, height = right-left, bottom-top
    if saved is None:
        ww = min(round(1360*monitor.scale), round(width*.9))
        hh = min(round(790*monitor.scale), round(height*.9))
        x, y = left+(width-ww)//2, top+(height-hh)//2
    else:
        ww = min(width, max(1, round(saved['width']*monitor.scale)))
        hh = min(height, max(1, round(saved['height']*monitor.scale)))
        x = left+round(saved['x']*monitor.scale)
        y = top+round(saved['y']*monitor.scale)
    return max(left, min(x, right-ww)), max(top, min(y, bottom-hh)), ww, hh


def valid_saved(value):
    if not isinstance(value, dict) or not isinstance(value.get('monitor'), str):
        return False
    for key in ('x', 'y', 'width', 'height'):
        number = value.get(key)
        if type(number) not in (int, float) or not math.isfinite(number) or abs(number) > 1000000:
            return False
    return value['width'] > 0 and value['height'] > 0 and type(value.get('maximized')) is bool


class Desktop:
    def __init__(self):
        self.user = c.windll.user32
        self.user.GetParent.argtypes = [w.HWND]
        self.user.GetParent.restype = w.HWND
        self.user.GetWindowRect.argtypes = [w.HWND, c.POINTER(w.RECT)]
        self.user.SetWindowPos.argtypes = [w.HWND, w.HWND, c.c_int, c.c_int, c.c_int, c.c_int, w.UINT]
        self.user.GetMonitorInfoW.argtypes = [w.HANDLE, c.c_void_p]
        self.callback = c.WINFUNCTYPE(w.BOOL, w.HANDLE, w.HDC, c.POINTER(w.RECT), w.LPARAM)
        self.user.EnumDisplayMonitors.argtypes = [w.HDC, c.c_void_p, self.callback, w.LPARAM]
        self.dpi = c.windll.shcore.GetDpiForMonitor
        self.dpi.argtypes = [w.HANDLE, c.c_int, c.POINTER(w.UINT), c.POINTER(w.UINT)]

    def monitors(self):
        class Info(c.Structure):
            _fields_ = [('size', w.DWORD), ('bounds', w.RECT), ('work', w.RECT),
                        ('flags', w.DWORD), ('device', w.WCHAR*32)]
        result = []
        @self.callback
        def collect(handle, dc, rect, data):
            info = Info()
            info.size = c.sizeof(info)
            if self.user.GetMonitorInfoW(handle, c.byref(info)):
                dx, dy = w.UINT(96), w.UINT(96)
                self.dpi(handle, 0, c.byref(dx), c.byref(dy))
                r = info.work
                result.append(Monitor(info.device, (r.left, r.top, r.right, r.bottom), dx.value/96))
            return True
        self.user.EnumDisplayMonitors(None, None, collect, 0)
        return result

    def cursor_monitor(self, monitors):
        point = w.POINT()
        self.user.GetCursorPos(c.byref(point))
        return self.nearest(monitors, (point.x, point.y, point.x+1, point.y+1))

    @staticmethod
    def nearest(monitors, rect):
        x, y, right, bottom = rect
        def score(monitor):
            a, b, d, e = monitor.work
            overlap = max(0, min(right, d)-max(x, a))*max(0, min(bottom, e)-max(y, b))
            cx, cy = (x+right)/2, (y+bottom)/2
            distance = max(a-cx, 0, cx-d)**2+max(b-cy, 0, cy-e)**2
            return overlap, -distance
        return max(monitors, key=score)

    def handle(self, window):
        return self.user.GetParent(window.winfo_id()) or window.winfo_id()

    def rectangle(self, window):
        rect = w.RECT()
        self.user.GetWindowRect(self.handle(window), c.byref(rect))
        return rect.left, rect.top, rect.right, rect.bottom

    def place(self, window, rectangle):
        window.update_idletasks()
        x, y, width, height = rectangle
        left, top, right, bottom = self.rectangle(window)
        frame_x = max(0, right-left-window.winfo_width())
        frame_y = max(0, bottom-top-window.winfo_height())
        window.geometry(f'{max(1, width-frame_x)}x{max(1, height-frame_y)}')
        window.update_idletasks()
        self.user.SetWindowPos(self.handle(window), None, *rectangle, 0x14)


class WindowLayout:
    def __init__(self, root, rescale):
        self.root, self.rescale = root, rescale
        self.desktop = Desktop()
        self.path = Path(os.environ.get('LOCALAPPDATA', str(Path.home())))/'PDF-Deskew'/'window.json'
        self.saved = None
        try:
            value = json.loads(self.path.read_text(encoding='utf-8'))
            if valid_saved(value):
                self.saved = value
        except (OSError, ValueError, RecursionError):
            pass
        monitors = self.desktop.monitors()
        cursor = self.desktop.cursor_monitor(monitors)
        self.monitor = next((m for m in monitors if self.saved and m.name == self.saved['monitor']), cursor)
        self.restoring = bool(self.saved and self.monitor.name == self.saved['monitor'])
        self.normal = self.saved if self.restoring else None
        self.scale = self.monitor.scale
        self.signature = tuple(monitors)
        self.job = None
        self.stopped = False

    def start(self):
        self.root.update_idletasks()
        self.minimum()
        self.desktop.place(self.root, fitted(self.monitor, self.normal))
        if self.saved and self.saved['maximized']:
            self.root.state('zoomed')
        self.root.deiconify()
        self.capture()
        self.job = self.root.after(300, self.poll)

    def minimum(self):
        # Tk minsize is client-sized; reserve native frame/titlebar space.
        left, top, right, bottom = self.desktop.rectangle(self.root)
        frame_x = max(0, right-left-self.root.winfo_width())
        frame_y = max(0, bottom-top-self.root.winfo_height())
        a, b, d, e = self.monitor.work
        self.root.minsize(max(1, min(round(668*self.scale), d-a-frame_x)),
                          max(1, min(round(464*self.scale), e-b-frame_y)))

    def capture(self):
        if self.root.state() != 'normal':
            return
        x, y, right, bottom = self.desktop.rectangle(self.root)
        m = self.monitor
        self.normal = dict(monitor=m.name, x=(x-m.work[0])/self.scale,
                           y=(y-m.work[1])/self.scale, width=(right-x)/self.scale,
                           height=(bottom-y)/self.scale, maximized=False)

    def poll(self):
        if self.stopped:
            return
        try:
            monitors = self.desktop.monitors()
            if monitors and self.root.state() != 'iconic':
                rect = self.desktop.rectangle(self.root)
                target = self.desktop.nearest(monitors, rect)
                changed = tuple(monitors) != self.signature
                dpi_changed = abs(target.scale-self.scale) > .01
                self.monitor = target
                if dpi_changed:
                    old_scale = self.scale
                    self.scale = target.scale
                    self.rescale(self.scale)
                    self.minimum()
                    if self.root.state() == 'normal':
                        x, y, r, b = rect
                        proposed = dict(x=(x-target.work[0])/target.scale,
                                        y=(y-target.work[1])/target.scale,
                                        width=self.normal['width'] if self.normal else (r-x)/old_scale,
                                        height=self.normal['height'] if self.normal else (b-y)/old_scale)
                        self.desktop.place(self.root, fitted(target, proposed))
                elif changed:
                    self.minimum()
                    if self.root.state() == 'normal':
                        x, y, r, b = rect
                        proposed = dict(x=(x-target.work[0])/self.scale, y=(y-target.work[1])/self.scale,
                                        width=(r-x)/self.scale, height=(b-y)/self.scale)
                        self.desktop.place(self.root, fitted(target, proposed))
                if self.root.state() == 'zoomed' and self.normal and self.normal['monitor'] != target.name:
                    x, y, width, height = fitted(target, self.normal)
                    self.normal = dict(monitor=target.name, x=(x-target.work[0])/self.scale,
                                       y=(y-target.work[1])/self.scale, width=width/self.scale,
                                       height=height/self.scale, maximized=False)
                self.signature = tuple(monitors)
                self.capture()
        finally:
            if not self.stopped:
                self.job = self.root.after(300, self.poll)

    def save(self):
        if self.job:
            self.root.after_cancel(self.job)
        # Account for a move immediately followed by Close, between poll ticks.
        self.poll()
        self.stopped = True
        if self.job:
            self.root.after_cancel(self.job)
        self.capture()
        if self.normal is None:
            x, y, width, height = fitted(self.monitor)
            self.normal = dict(monitor=self.monitor.name, x=(x-self.monitor.work[0])/self.scale,
                               y=(y-self.monitor.work[1])/self.scale,
                               width=width/self.scale, height=height/self.scale)
        value = dict(self.normal, maximized=self.root.state() == 'zoomed')
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix('.tmp')
            temporary.write_text(json.dumps(value), encoding='utf-8')
            temporary.replace(self.path)
        except OSError:
            pass

    def place_popup(self, window, x, y):
        window.update_idletasks()
        monitor = self.desktop.nearest(self.desktop.monitors(), (x, y, x+1, y+1))
        left, top, right, bottom = monitor.work
        # Include native decorations in the fit calculation.
        a, b, d, e = self.desktop.rectangle(window)
        width, height = min(d-a, right-left), min(e-b, bottom-top)
        self.desktop.place(window, (max(left, min(x, right-width)),
                                    max(top, min(y, bottom-height)), width, height))
