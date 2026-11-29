# PDF Deskew · PDF 批量倾斜校正工具

A free, open-source Windows desktop app to automatically deskew scanned PDF pages, with batch processing and manual angle adjustment. Runs locally without uploading your files.

免费开源的 Windows PDF 校正工具，支持扫描 PDF 自动纠偏、批量校正和手动微调角度。离线运行，无需上传文件。

**[下载 Windows 便携版](https://github.com/JasmineHeart/pdf-deskew/releases/latest)** · [所有版本](https://github.com/JasmineHeart/pdf-deskew/releases) · [反馈问题](https://github.com/JasmineHeart/pdf-deskew/issues)

## 功能

- 自动识别页面倾斜角度，支持单份及多份 PDF 批量处理。
- 支持 **±15°** 页内倾斜校正，可按 **0.01°** 手动微调。
- 提供原图、校正、并排预览，以及可拖动的水平、垂直参考线。
- 可选择垂直优先或水平优先；文件栏和页面栏可分别调宽、收起。
- 校正后保持每页原尺寸。旋转后的内容按需等比缩入，预览与导出使用相同的比例。
- 导出保留原有图像、矢量和可搜索文字层。
- 软件在本地处理文件。

## 下载和使用

支持 **Windows 10/11 x64**。

1. 打开上方「下载 Windows 便携版」，下载 Assets 中的 `PDF-Deskew-Windows-x64*.zip`。
2. 完整解压 ZIP，双击内层 `PDF-Deskew/PDF-Deskew.exe`，保留同目录的 `_internal` 文件夹。
3. 打开或拖入 PDF，也可以选择「导入 → 导入文件夹」。程序会逐页分析并应用校正角度。
4. 用「原图」「校正」或「并排」检查结果；按需要切换校正方向、拖动参考线或微调角度。
5. 点击「导出 PDF」另存当前文件，或用「批量导出」处理队列。同名批量输出自动编号，原文件保留。

快捷键：`Ctrl+O` 打开，`Ctrl+S` 导出，`Page Up` / `Page Down` 切页。

## 校正范围

本工具处理页面内容的倾斜，不提供拍照文档的透视矫正，也不新增 OCR 文字层。

含批注、链接、表单或某些文档内跳转目标的页面会按原样导出。加密、已签名或受文档权限保护的 PDF 不处理。

## 常见问题

### PDF 文件需要上传吗？

不需要。PDF 在本机分析和导出。


### 如何校正扫描歪斜的 PDF？

导入扫描 PDF，等待自动分析，通过并排预览检查校正结果，再导出。复杂版式可尝试切换校正方向或手动微调角度。

## 从源码构建

使用带 Tcl/Tk 的 Windows x64 CPython 3.14：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt pyinstaller==6.22.3
.\.venv\Scripts\python.exe -m unittest -v
.\build.ps1
```

便携包输出为 `dist/PDF-Deskew-Windows-x64.zip`。构建包含 `assets/blank.ico`，请保留此资源。

## English overview

PDF Deskew corrects tilted pages in scanned PDFs on Windows. Import PDFs, review automatic corrections side by side, adjust the angle if needed, and export new files. Features include batch PDF deskew, horizontal/vertical guides and manual rotation. Rotated content is scaled to fit each page's original dimensions. It preserves existing page content and searchable text where supported; it does not add OCR or correct perspective distortion.

## 许可证

项目源码采用 [MIT 许可证](LICENSE)。第三方组件按各自许可分发，许可文本随便携包提供。
