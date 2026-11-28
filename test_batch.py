"""Batch file discovery, collision handling and source preservation."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app import DocumentTask, PageState, export_unique, pdf_inputs
from deskew import SourceChangedError, export_pdf, PdfReader, PdfWriter, source_version


class BatchTests(unittest.TestCase):
    def test_changed_source_and_export_state(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "source.pdf"
            replacement = folder / "replacement.pdf"
            target = folder / "target.pdf"
            for path, width in ((source, 200), (replacement, 400)):
                pdf = PdfWriter()
                pdf.add_blank_page(width, 300)
                pdf.write(path)
            version = source_version(source)
            task = DocumentTask(source, [PageState(angle=.2)], analyzed=1)
            export_pdf(source, target, task.angles(), version=version)
            task.exported_angles = task.angles()
            task.export_status = "已导出"
            self.assertEqual(task.status, "已导出")
            task.pages[0].angle = .25
            self.assertEqual(task.status, "有改动")
            task.pages[0].angle = .2
            self.assertEqual(task.status, "已导出")

            original = target.read_bytes()
            replacement.replace(source)
            self.assertEqual(len(PdfReader(source).pages), 1)
            with self.assertRaises(SourceChangedError):
                export_pdf(source, target, task.angles(), version=version)
            self.assertEqual(target.read_bytes(), original)

    def test_folder_and_non_overwriting_export(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            paths = [root / name for name in ("甲", "乙", "结果")]
            for path in paths:
                path.mkdir()
            first, second = (path / "同名.PDF" for path in paths[:2])
            pdf = PdfWriter()
            pdf.add_blank_page(200, 300)
            for source in (first, second):
                pdf.write(source)
            (paths[0] / "其他.txt").touch()
            (paths[0] / "嵌套").mkdir()
            (paths[0] / "嵌套" / "子页.pdf").touch()
            self.assertEqual(list(pdf_inputs([paths[0], second])), [first, second])

            folder = paths[2]
            existing = folder / "同名_已校正.pdf"
            existing.write_bytes(b"keep")
            with self.assertRaises(FileExistsError):
                export_pdf(first, existing, [.2], overwrite=False)
            one, _ = export_unique(first, folder, [.2])
            two, _ = export_unique(second, folder, [.3])
            self.assertEqual(one.name, "同名_已校正 (2).pdf")
            self.assertEqual(two.name, "同名_已校正 (3).pdf")
            self.assertEqual(existing.read_bytes(), b"keep")
            self.assertEqual(float(PdfReader(first).pages[0].mediabox.width), 200)
            self.assertGreater(float(PdfReader(two).pages[0].mediabox.width), 200)
            self.assertEqual(len(list(folder.iterdir())), 3)
            reserved = folder / "同名_已校正 (4).pdf"
            three, _ = export_unique(first, folder, [.1], reserved={reserved})
            self.assertFalse(reserved.exists())
            self.assertEqual(three.name, "同名_已校正 (5).pdf")
