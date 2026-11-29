"""Acceptance checks for small rotations and retained PDF objects."""

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from pypdf.annotations import Text
from pypdf.generic import DictionaryObject, Fit, NumberObject, RectangleObject

from app import read_page
from deskew import (
    DecodedStreamObject, NameObject, PdfReader, PdfWriter,
    Directions, Estimate, analyze, baseline_angle, corrected_preview, export_pdf, fitted_rotation,
    inspect_document, pdfium, render, rotate_content, source_version, vertical_estimate,
)


ANGLES = (0, .10, -.10, .25, -.25, .50, -.50, .90, -.90)


def add_text(writer, page, hidden=False):
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                             NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    resources = page["/Resources"]
    resources[NameObject("/Font")] = DictionaryObject({NameObject("/F1"): writer._add_object(font)})
    content = DecodedStreamObject()
    invisible = "3 Tr" if hidden else ""
    content.set_data(f"BT /F1 14 Tf {invisible} 32 155 Td (Searchable PDF text) Tj ET".encode())
    ref = writer._add_object(content)
    if "/Contents" in page:
        from pypdf.generic import ArrayObject
        page[NameObject("/Contents")] = ArrayObject([page.raw_get("/Contents"), ref])
    else:
        page[NameObject("/Contents")] = ref


def fixture(kind, angle):
    writer = PdfWriter()
    if kind in ("scan", "ocr"):
        image = Image.new("L", (1150, 1500), 255)
        draw = ImageDraw.Draw(image)
        font = ImageFont.load_default(size=25)
        for index in range(29):
            text = ("The quick brown fox jumps over the lazy dog. PDF documents preserve geometry. "
                    "Small angles remain visible.")[:88 + index % 13]
            draw.text((83, 125 + index * 42), text, font=font, fill=0)
        if kind == "scan" and angle:
            rotation = cv2.getRotationMatrix2D((575, 750), angle, 1)
            image = Image.fromarray(cv2.warpAffine(
                np.asarray(image), rotation, image.size, flags=cv2.INTER_CUBIC, borderValue=255
            ))
        data = BytesIO()
        image.save(data, "PDF", resolution=144)
        data.seek(0)
        writer.append(PdfReader(data))
        page = writer.pages[0]
    else:
        page = writer.add_blank_page(575, 750)
    if kind in ("native", "ocr"):
        add_text(writer, page, hidden=kind == "ocr")
    if angle and kind != "scan":
        rotate_content(writer, page, angle)
    data = BytesIO()
    writer.write(data)
    return data.getvalue()


class DeskewTests(unittest.TestCase):
    def test_vertical_evidence_and_fallback(self):
        def borders(*lines, dark_edge=False):
            image = np.full((1300, 950), 255, np.uint8)
            if dark_edge:
                image[:, :78] = 35
            for x, angle in lines:
                run = 980
                end = x - run * np.tan(np.deg2rad(angle))
                cv2.line(image, (round(x * 16), 150 * 16), (round(end * 16), (150 + run) * 16),
                         45, 2, cv2.LINE_AA, shift=4)
            return vertical_estimate(image)

        horizontal = Estimate(.26, False, "已按正文校正")
        for vertical in (borders((110, .43)), borders((110, .43), (800, .44), dark_edge=True)):
            with self.subTest(vertical=vertical):
                self.assertAlmostEqual(vertical.angle, .43, delta=.03)
                result = Directions(horizontal, vertical)
                self.assertEqual(result.choose().angle, vertical.angle)
                self.assertEqual(result.choose("horizontal").angle, .26)
        for vertical in (borders(dark_edge=True), borders((110, .43), (800, -.35))):
            with self.subTest(vertical=vertical):
                self.assertTrue(vertical.review)
                self.assertEqual(Directions(horizontal, vertical).choose().angle, .26)
        unavailable = Estimate(None, True, "没有正文")
        self.assertAlmostEqual(Directions(unavailable, borders((110, .43))).choose("horizontal").angle,
                               .43, delta=.03)

    def test_review_angles_auto_apply_after_reliable_options(self):
        horizontal = Estimate(.24, True, "弱水平")
        vertical = Estimate(.43, True, "弱垂直")
        directions = Directions(horizontal, vertical)
        self.assertEqual(directions.choose().angle, .43)
        self.assertTrue(directions.choose().review)
        self.assertEqual(directions.choose("horizontal").angle, .24)
        self.assertEqual(Directions(Estimate(None, True, ""), vertical).choose("horizontal").angle, .43)
        self.assertEqual(Directions(Estimate(.22, False, ""), vertical).choose().angle, .22)

    def test_small_angle_matrix(self):
        for kind in ("native", "scan", "ocr"):
            for angle in ANGLES:
                with self.subTest(kind=kind, angle=angle):
                    with pdfium.PdfDocument(fixture(kind, angle)) as doc:
                        result = analyze(doc[0])
                    self.assertFalse(result.review, result)
                    self.assertAlmostEqual(result.angle or 0, -angle, delta=0.05)

    def test_blank(self):
        with pdfium.PdfDocument(fixture("blank", 0)) as doc:
            self.assertTrue(analyze(doc[0]).review)

    def test_rotated_view(self):
        reader = PdfReader(BytesIO(fixture("native", .50)))
        writer = PdfWriter(clone_from=reader)
        writer.pages[0][NameObject("/Rotate")] = NumberObject(180)
        data = BytesIO()
        writer.write(data)
        with pdfium.PdfDocument(data.getvalue()) as doc:
            self.assertAlmostEqual(baseline_angle(doc[0]), -.50, delta=0.01)

    def test_export_preserves_text_images_crop_and_annotations(self):
        writer = PdfWriter()
        for kind in ("native", "ocr", "scan", "blank"):
            writer.append(PdfReader(BytesIO(fixture(kind, -.50))))
        writer.pages[0].cropbox = RectangleObject((12, 12, 550, 730))
        writer.add_annotation(3, Text(rect=(20, 20, 45, 45), text="Keep me"))
        writer.add_outline_item(title="Positioned destination", page_number=2, fit=Fit.xyz(20, 40))
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.pdf"
            target = Path(directory) / "corrected.pdf"
            writer.write(source)
            changed, blocked = export_pdf(source, target, [.50, .50, .50, .50])
            self.assertEqual(changed, 2)
            self.assertEqual(set(blocked), {2, 3})
            original, output = PdfReader(source), PdfReader(target)
            self.assertEqual(len(output.pages), 4)
            self.assertEqual(output.pages[3]["/Annots"][0].get_object()["/Contents"], "Keep me")
            self.assertEqual(output.pages[2].get_contents().get_data(), original.pages[2].get_contents().get_data())
            self.assertEqual(output.pages[1].images[0].data, original.pages[1].images[0].data)
            for index in (0, 1):
                self.assertEqual(output.pages[index].extract_text(), original.pages[index].extract_text())
            with pdfium.PdfDocument(target) as doc:
                self.assertEqual(baseline_angle(doc[0]), 0)
                text = doc[1].get_textpage()
                self.assertIn("Searchable PDF text", text.get_text_bounded())
                x0, y0, _, _ = text.get_charbox(0)
                x1, y1, _, _ = text.get_charbox(1)
                self.assertGreater(x1, x0)
                self.assertLess(abs(y1-y0), 3)
                self.assertGreater(render(doc[0], 800).width, 0)

    def test_fixed_page_boxes_and_shared_preview_geometry(self):
        writer = PdfWriter()
        colors = ("1 0 0", "0 1 0", "0 0 1", "1 0 1")
        for width, height, crop, rotation in (
            (601.1, 846, None, 0),
            (648, 900, (26, 18, 618, 862), 90),
            (792, 612, (-12, 14, 760, 600), 270),
        ):
            page = writer.add_blank_page(width, height)
            left, bottom, right, top = crop or (0, 0, width, height)
            if crop:
                page.cropbox = RectangleObject(crop)
                page.bleedbox = RectangleObject((14, 12, width - 14, height - 12))
                page.trimbox = RectangleObject((17, 15, width - 17, height - 15))
                page.artbox = RectangleObject((35, 33, width - 35, height - 33))
                page.rotate(rotation)
            left = max(left, 0)
            marks = ((left, bottom), (right - 14, bottom), (left, top - 14), (right - 14, top - 14))
            operations = [f"{color} rg {x} {y} 14 14 re f" for color, (x, y) in zip(colors, marks)]
            if crop:
                operations.append(f"0 g {right + 1} {bottom} 10 {top - bottom} re f")
            stream = DecodedStreamObject()
            stream.set_data("\n".join(operations).encode("ascii"))
            page[NameObject("/Contents")] = writer._add_object(stream)

        self.assertAlmostEqual(fitted_rotation(601.1, 846, .4)[2], .990294, places=6)
        angles = (.4, -15, 12)
        boxes = ("/MediaBox", "/CropBox", "/BleedBox", "/TrimBox", "/ArtBox", "/Rotate")
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.pdf"
            target = Path(directory) / "corrected.pdf"
            writer.write(source)
            self.assertEqual(export_pdf(source, target, angles), (3, {}))
            original, output = PdfReader(source), PdfReader(target)
            version = source_version(source)
            with pdfium.PdfDocument(target) as document:
                for index, angle in enumerate(angles):
                    with self.subTest(page=index):
                        for box in boxes:
                            self.assertEqual(output.pages[index].get(box), original.pages[index].get(box), box)
                        image, size = read_page(source, index, version)
                        preview = corrected_preview(image, size, angle)
                        page = document[index]
                        try:
                            self.assertEqual(page.get_size(), size)
                            exported = render(page, 2000)
                        finally:
                            page.close()
                        self.assertEqual(preview.size, image.size)
                        self.assertEqual(exported.size, preview.size)
                        original_pixels, preview_pixels, output_pixels = map(np.asarray, (image, preview, exported))
                        self.assertFalse(np.any(np.all(output_pixels < 32, axis=2)))
                        for color in ((255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 0, 255)):
                            original_count = None
                            centers = []
                            for pixels in (original_pixels, preview_pixels, output_pixels):
                                low = np.array(color) - 40
                                high = np.array(color) + 40
                                points = np.argwhere(np.all((pixels >= low) & (pixels <= high), axis=2))
                                if original_count is None:
                                    original_count = len(points)
                                self.assertGreater(len(points), original_count * .45)
                                centers.append(points.mean(axis=0))
                            np.testing.assert_allclose(centers[1], centers[2], atol=1.5)

    def test_rejects_encrypted(self):
        writer = PdfWriter()
        writer.add_blank_page(100, 100)
        writer.encrypt("password")
        data = BytesIO()
        writer.write(data)
        data.seek(0)
        with self.assertRaises(ValueError):
            inspect_document(PdfReader(data))


if __name__ == "__main__":
    unittest.main()
