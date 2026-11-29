"""Page analysis and content-preserving PDF export."""

from dataclasses import dataclass
from math import atan2, cos, degrees, isfinite, radians, sin
from pathlib import Path
import os
import tempfile

import cv2
import numpy as np
import pypdfium2 as pdfium
import pypdfium2.raw as raw
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, NameObject, NullObject

MAX_ANGLE = 15


class SourceChangedError(ValueError):
    pass


def source_version(path, expected=None):
    try:
        stat = Path(path).stat()
    except FileNotFoundError:
        if expected is not None:
            raise SourceChangedError("文件已变更") from None
        raise
    version = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
    if expected is not None and version != expected:
        raise SourceChangedError("文件已变更")
    return version


@dataclass(frozen=True)
class Estimate:
    angle: float | None
    review: bool
    reason: str


@dataclass(frozen=True)
class Directions:
    horizontal: Estimate
    vertical: Estimate

    def choose(self, mode="vertical"):
        primary, fallback = ((self.vertical, self.horizontal) if mode == "vertical"
                             else (self.horizontal, self.vertical))
        if primary.angle is not None and not primary.review:
            return primary
        if fallback.angle is not None and not fallback.review:
            missing = "竖线" if mode == "vertical" else "水平线索"
            return Estimate(fallback.angle, False, f"缺少可靠{missing}，{fallback.reason}")
        for estimate in (primary, fallback):
            if estimate.angle is not None:
                return Estimate(estimate.angle, True, "估角置信度较低")
        return Estimate(None, True, "未找到可靠方向，已保留原角度")


def render(page, max_side):
    scale = min(4, max_side / max(page.get_size()))
    bitmap = page.render(scale=scale)
    try:
        return bitmap.to_pil().convert("RGB")
    finally:
        bitmap.close()


def dominant_images(page):
    left, bottom, right, top = page.get_bbox()
    area = (right - left) * (top - bottom)
    for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE]):
        x0, y0, x1, y1 = obj.get_bounds()
        overlap = max(0, min(right, x1) - max(left, x0)) * max(0, min(top, y1) - max(bottom, y0))
        if overlap >= area * 0.55:
            yield obj, overlap / area, overlap / max(1, (x1 - x0) * (y1 - y0))


def baseline_angle(page):
    if next(dominant_images(page), None) is not None:
        return None
    text = page.get_textpage()
    try:
        angles = []
        for index in range(min(text.count_chars(), 12000)):
            char = raw.FPDFText_GetUnicode(text, index)
            angle = raw.FPDFText_GetCharAngle(text, index)
            if 0 < char <= 0x10FFFF and chr(char).isalnum() and angle >= 0:
                # PDFium returns a clockwise text angle in PDF coordinates.
                direction = (degrees(angle) + page.get_rotation() + 90) % 180 - 90
                if abs(direction) <= MAX_ANGLE:
                    angles.append(direction)
        if len(angles) >= max(12, text.count_chars() * 0.30):
            middle = float(np.median(angles))
            if np.mean(np.abs(np.asarray(angles) - middle) <= 0.08) >= 0.85:
                return round(middle, 2)
    finally:
        text.close()
    return None


def projection(mask, center=0.0, radius=MAX_ANGLE):
    y, x = np.nonzero(mask)
    if len(x) < 400 or np.ptp(x) < 140:
        return None
    weights = mask[y, x].astype(np.float64)
    x = x.astype(np.float64) - x.mean()
    y = y.astype(np.float64) + mask.shape[1]

    def score(angle, stride=1):
        rows = y[::stride] - np.tan(np.deg2rad(angle)) * x[::stride]
        indices = rows.astype(np.int32)
        fraction = rows - indices
        sampled = weights[::stride]
        histogram = np.bincount(indices, sampled * (1 - fraction), minlength=mask.shape[0] + 2 * mask.shape[1])
        # Spread each foreground pixel over adjacent rows for subpixel scoring.
        histogram += np.bincount(indices + 1, sampled * fraction, minlength=len(histogram))
        smooth = cv2.GaussianBlur(histogram[None, :], (13, 1), 2.1)[0]
        delta = smooth[2:] - smooth[:-2]
        return float(np.sum(delta ** 2))

    def search(angles, stride=1):
        return max(((float(angle), score(angle, stride)) for angle in angles), key=lambda item: item[1])

    low, high = max(-MAX_ANGLE, center - radius), min(MAX_ANGLE, center + radius)
    center, _ = search(np.arange(low, high + 0.001, 0.5), 5)
    center, _ = search(np.arange(max(low, center - 0.5), min(high, center + 0.5) + 0.001, 0.10), 2)
    center, strength = search(np.arange(max(low, center - 0.10), min(high, center + 0.10) + 0.001, 0.01))
    shoulder = max(score(center - 0.35), score(center + 0.35))
    if strength <= 1.08 * shoulder or min(center - low, high - center) < 0.02:
        return None
    return round(center, 2)


def vertical_estimate(gray, placement=0.0):
    height, width = gray.shape
    if min(height, width) < 100:
        return Estimate(None, True, "竖线太短")
    edges = cv2.Canny(gray, 45, 130)
    margin = max(8, round(width * 0.055))
    # Thin scans can leave a dark strip extending inwards from the image edge.
    dark = np.mean(gray < 100, axis=0) > 0.68
    left, right = margin, width - margin
    for extent, direction in ((range(margin, round(width * .12)), 1),
                              (range(width - margin - 1, round(width * .88), -1), -1)):
        if dark[margin - 1 if direction == 1 else width - margin]:
            for column in extent:
                if not dark[column]:
                    break
                if direction == 1:
                    left = column + 4
                else:
                    right = column - 3
    edges[:, :left] = 0
    edges[:, right:] = 0
    detect = edges.copy()
    lines = cv2.HoughLinesP(detect, 1, np.pi / 3600, max(44, height // 13),
                            minLineLength=height * 0.26, maxLineGap=max(7, height // 70))
    if lines is None:
        return Estimate(None, True, "未找到可靠竖线")
    gradient = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    candidates = []
    for x0, y0, x1, y1 in lines[:, 0].tolist():
        if y1 < y0:
            x0, y0, x1, y1 = x1, y1, x0, y0
        length = y1 - y0
        if length < height * 0.25 or abs(x1 - x0) > length * 0.28:
            continue
        extension = round(height * .38)
        rows = np.arange(max(0, y0 - extension), min(height, y1 + extension + 1))
        centers = x0 + (rows - y0) * ((x1 - x0) / length)
        columns = np.rint(centers).astype(int).clip(3, width - 4)[:, None] + np.arange(-3, 4)
        strength = gradient[rows[:, None], columns]
        # Follow one edge polarity so lines of nonzero width don't bias the slope.
        seed = strength[(rows >= y0) & (rows <= y1)]
        polarity = 1 if np.max(seed, axis=1).sum() > -np.min(seed, axis=1).sum() else -1
        strength *= polarity
        positions = np.argmax(strength, axis=1).clip(1, 5)
        before = strength[np.arange(len(rows)), positions - 1]
        middle = strength[np.arange(len(rows)), positions]
        after = strength[np.arange(len(rows)), positions + 1]
        curvature = 2 * middle - before - after
        subpixel = np.divide((after - before) * .5, curvature,
                             out=np.zeros_like(middle), where=curvature > 1).clip(-.5, .5)
        xs = columns[np.arange(len(rows)), positions] + subpixel
        valid = (middle >= 22) & (np.abs(xs - centers) <= 2.8) & (xs >= left) & (xs < right)
        # Extend fragmented Hough detections along the same continuous edge.
        connected = cv2.morphologyEx(valid.astype(np.uint8)[None, :], cv2.MORPH_CLOSE,
                                     np.ones((1, max(9, height // 55) | 1), np.uint8))[0]
        gaps = rows[connected == 0]
        middle_row = (y0 + y1) / 2
        start = max(gaps[gaps < middle_row], default=rows[0] - 1) + 1
        stop = min(gaps[gaps >= middle_row], default=rows[-1] + 1)
        if stop - start < length:
            start, stop = y0, y1 + 1
        length = stop - start
        valid &= (rows >= start) & (rows < stop)
        if np.count_nonzero(valid) < .62 * length:
            continue
        yy, xx = rows[valid] - height / 2, xs[valid]
        slope, intercept = np.polyfit(yy, xx, 1)
        error = np.abs(xx - (slope * yy + intercept))
        inliers = error <= 1.25
        if np.count_nonzero(inliers) < .60 * length:
            continue
        slope, intercept = np.polyfit(yy[inliers], xx[inliers], 1)
        angle = degrees(atan2(-slope, 1)) + placement
        if abs(angle) <= MAX_ANGLE:
            candidates.append((int(np.count_nonzero(inliers)), intercept, angle, length / height))
    distinct = []
    for evidence in sorted(candidates, reverse=True):
        if all(abs(evidence[1] - other[1]) > max(6, width * .008) for other in distinct):
            distinct.append(evidence)
    if not distinct:
        return Estimate(None, True, "未找到可靠竖线")
    groups = [[other for other in distinct if line[2] <= other[2] <= line[2] + .10] for line in distinct]
    group = max(groups, key=lambda lines: (len(lines), sum(line[0] for line in lines)))
    support = sum(line[0] for line in group)
    # Reject two comparably strong, incompatible directions instead of averaging them.
    conflict = any(all(line not in group for line in other) and sum(line[0] for line in other) >= support * .60
                   for other in groups)
    if len(group) == 1:
        _, position, angle, span = group[0]
        side = "左侧" if position < width * .32 else "右侧" if position > width * .68 else ""
        return Estimate(round(angle, 2) or 0.0, conflict or span < .48, f"已按{side}竖线校正")
    angle = np.average([line[2] for line in group], weights=[line[0] for line in group])
    return Estimate(round(float(angle), 2) or 0.0, conflict, "已按多条竖线校正")


def horizontal_estimate(gray, placement):
    height, width = gray.shape
    gray = gray[height // 25: height - height // 25, width // 25: width - width // 25]
    _, ink = cv2.threshold(gray, 0, 1, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    if not 0.002 <= np.mean(ink) <= 0.48:
        return Estimate(None, True, "缺少可识别的正文方向")
    _, labels, stats, _ = cv2.connectedComponentsWithStats(ink)
    height, width = ink.shape
    w, h, area = stats[:, 2:].T
    keep = ((area >= 3) & (w <= width * 0.15) & (h <= height * 0.08)).astype(np.uint8)
    keep[0] = 0
    text = cv2.dilate(keep[labels], np.ones((3, 3), np.uint8))
    text *= 255 - gray
    text[text < 12] = 0
    angle = projection(text)
    if angle is None:
        return Estimate(None, True, "未找到可信的正文方向")
    bands = [projection(text[start:end], center=angle, radius=1)
             for start, end in [(0, height // 2), (height // 4, height * 3 // 4), (height // 2, height)]]
    valid = [value for value in bands if value is not None]
    combined = round(angle + placement, 2) or 0.0
    if abs(combined) > MAX_ANGLE:
        return Estimate(None, True, "估计角度超出可校正范围")
    if len(valid) < 2 or max(abs(value - angle) for value in valid) > 0.14:
        return Estimate(combined, True, "不同正文区域的方向不一致")
    return Estimate(combined, False, "已按正文校正")


def image_directions(image, placement=0.0, native=None):
    gray = np.asarray(image.convert("L"))
    return Directions(
        horizontal_estimate(gray, placement) if native is None else Estimate(native, False, "已按原生文字基线校正"),
        vertical_estimate(gray, placement),
    )


def analyze_directions(page):
    images = list(dominant_images(page))
    if len(images) == 1 and page.get_rotation() in (0, 180):
        image, coverage, visible = images[0]
        if coverage >= 0.85 and visible >= 0.96 and image.level == 0:
            matrix = image.get_matrix()
            heading = degrees(atan2(matrix.b, matrix.a))
            perpendicular = degrees(atan2(matrix.d, matrix.c))
            skew = (perpendicular - heading) % 360 - 90
            width, height = image.get_px_size()
            scale_x = (matrix.a ** 2 + matrix.b ** 2) ** 0.5 / max(1, width)
            scale_y = (matrix.c ** 2 + matrix.d ** 2) ** 0.5 / max(1, height)
            if abs(skew) < 0.05 and abs(scale_x - scale_y) <= 0.015 * max(scale_x, scale_y):
                placement = (-heading + 90) % 180 - 90
                if abs(placement) <= MAX_ANGLE and width * height <= 32_000_000:
                    # PDFium may round very small image placement rotations when rasterizing.
                    # Measure the scan itself, then account for the placement matrix analytically.
                    try:
                        bitmap = image.get_bitmap()
                        try:
                            pixels = bitmap.to_pil().convert("L")
                            pixels.thumbnail((1800, 1800))
                            return image_directions(pixels, placement)
                        finally:
                            bitmap.close()
                    except pdfium.PdfiumError:
                        pass
    angle = baseline_angle(page)
    return image_directions(render(page, 1800), native=angle)


def analyze(page):
    return analyze_directions(page).choose()


def inspect_document(reader):
    """Detect protected documents and pages whose interactive geometry is left intact."""
    if reader.is_encrypted:
        raise ValueError("第一版暂不处理加密 PDF。")
    if reader.root_object.get("/Perms") or any(
        field.get("/FT") == "/Sig" and field.get("/V") is not None
        for field in (reader.get_fields() or {}).values()
    ):
        raise ValueError("此 PDF 已签名或带有文档权限保护。")
    blocked = {}

    def mark_destination(destination):
        if isinstance(destination, str):
            named = reader.named_destinations.get(destination)
            if named is not None:
                mark_destination(named.dest_array)
        elif isinstance(destination, ArrayObject) and len(destination) >= 2 and destination[1] != "/Fit":
            ref = destination[0]
            for index, page in enumerate(reader.pages):
                if ref == page.indirect_reference:
                    blocked.setdefault(index, "含带位置的文档跳转目标")
                    break

    def mark_outline(items):
        for item in items:
            if isinstance(item, list):
                mark_outline(item)
            elif hasattr(item, "dest_array"):
                mark_destination(item.dest_array)

    mark_outline(reader.outline)
    for item in reader.named_destinations.values():
        mark_destination(item.dest_array)
    opening = reader.root_object.get("/OpenAction")
    if opening is not None:
        opening = opening.get_object()
        mark_destination(opening.get("/D") if hasattr(opening, "get") else opening)
    for index, page in enumerate(reader.pages):
        annotations = page.get("/Annots")
        if not annotations or not annotations.get_object():
            continue
        blocked[index] = "含批注、链接或表单"
        for annotation in annotations.get_object():
            obj = annotation.get_object()
            if obj.get("/Subtype") == "/Widget" and obj.get("/FT") == "/Sig" and obj.get("/V"):
                raise ValueError("此 PDF 已签名。")
            mark_destination(obj.get("/Dest"))
            action = obj.get("/A")
            if action is not None and action.get_object().get("/S") == "/GoTo":
                mark_destination(action.get_object().get("/D"))
    return blocked


def fitted_rotation(width, height, angle):
    """Return the rotation coefficients and uniform scale for the original page size."""
    c, s = cos(radians(angle)), sin(radians(angle))
    rotated_width = width * abs(c) + height * abs(s)
    rotated_height = width * abs(s) + height * abs(c)
    return c, s, min(1.0, width / rotated_width, height / rotated_height)


def corrected_preview(image, page_size, angle):
    if not angle:
        return image
    c, s, scale = fitted_rotation(*page_size, angle)
    # Pillow maps output pixels back to the source, with the y-axis pointing down.
    # Account for each rendered dimension being rounded independently to pixels.
    x_density, y_density = image.width / page_size[0], image.height / page_size[1]
    a = c / scale
    b = -s / scale * x_density / y_density
    d = s / scale * y_density / x_density
    cx, cy = image.width / 2, image.height / 2
    inverse = (a, b, cx - a * cx - b * cy, d, a, cy - d * cx - a * cy)
    return image.transform(image.size, Image.Transform.AFFINE, inverse,
                           resample=Image.Resampling.BICUBIC, fillcolor="white")


def rotate_content(writer, page, angle):
    media = page["/MediaBox"]
    crop = page.get("/CropBox", NullObject()).get_object()
    media = tuple(map(float, media))
    crop = media if isinstance(crop, NullObject) else tuple(map(float, crop))
    left, bottom = max(media[0], crop[0]), max(media[1], crop[1])
    right, top = min(media[2], crop[2]), min(media[3], crop[3])
    width, height = right - left, top - bottom
    if width <= 0 or height <= 0:
        raise ValueError("页面可见区域无效。")
    c, s, scale = fitted_rotation(width, height, angle)
    c, s = c * scale, s * scale
    cx, cy = (left + right) / 2, (bottom + top) / 2
    tx, ty = cx - c * cx + s * cy, cy - s * cx - c * cy
    original = page.raw_get("/Contents") if "/Contents" in page else None
    items = [] if original is None else (
        list(original.get_object()) if isinstance(original.get_object(), ArrayObject) else [original]
    )

    def stream(data):
        obj = DecodedStreamObject()
        obj.set_data(data.encode("ascii"))
        return writer._add_object(obj)

    matrix = " ".join(f"{v:.12f}" for v in (c, s, -s, c, tx, ty))
    clip = " ".join(f"{v:.12f}" for v in (left, bottom, width, height))
    page[NameObject("/Contents")] = ArrayObject([stream(f"q\n{matrix} cm\n{clip} re W n\n"), *items, stream("\nQ\n")])


def export_pdf(source, target, angles, *, overwrite=True, version=None):
    source, target = Path(source), Path(target)
    if version is not None:
        source_version(source, version)
    if source.resolve() == target.resolve() or (target.exists() and source.samefile(target)):
        raise ValueError("请选择与原文件不同的保存位置。")
    temporary = None
    try:
        reader = PdfReader(source)
        blocked = inspect_document(reader)
        if len(angles) != len(reader.pages):
            raise ValueError("页数已变化，请重新打开原文件。")
        writer = PdfWriter(clone_from=reader)
        changed = 0
        for index, angle in enumerate(angles):
            if not isfinite(angle) or abs(angle) > MAX_ANGLE:
                raise ValueError("页面角度必须在 ±15° 以内。")
            if angle and index not in blocked:
                rotate_content(writer, writer.pages[index], angle)
                changed += 1
        with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".pdf", delete=False) as handle:
            temporary = Path(handle.name)
            writer.write(handle)
        with pdfium.PdfDocument(temporary) as result:
            if len(result) != len(angles):
                raise ValueError("导出的 PDF 页数不一致。")
        if version is not None:
            source_version(source, version)
        if overwrite:
            os.replace(temporary, target)
        elif os.name == "nt":
            os.rename(temporary, target)
        else:
            os.link(temporary, target)
        return changed, blocked
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
