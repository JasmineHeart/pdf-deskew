param(
    [string]$Python = "$PSScriptRoot\.venv\Scripts\python.exe",
    [string]$Staging = 'build/portable',
    [string]$ArchiveName = 'PDF-Deskew-Windows-x64.zip'
)

$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    $Bundle = Join-Path $Staging 'PDF-Deskew'
    & $Python -m PyInstaller --noconfirm --onedir --windowed --name PDF-Deskew --add-data "assets/blank.ico;assets" --distpath $Staging app.py
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed.' }
    Copy-Item -LiteralPath 'README.md' -Destination (Join-Path $Bundle '使用说明.md') -Force
    Copy-Item -LiteralPath 'LICENSE' -Destination (Join-Path $Bundle 'LICENSE') -Force
    $Site = & $Python -X utf8 -c "import sysconfig; print(sysconfig.get_path('purelib'))"
    $Base = & $Python -X utf8 -c "import sys; print(sys.base_prefix)"
    $Licenses = New-Item -ItemType Directory -Force (Join-Path $Bundle 'licenses')
    foreach ($Package in @('numpy', 'opencv_python_headless', 'pillow', 'pypdf', 'pypdfium2', 'tkinterdnd2', 'pyinstaller')) {
        $Metadata = Get-ChildItem -LiteralPath $Site -Filter "$Package-*.dist-info" -Directory | Select-Object -First 1
        $PackageLicenses = Join-Path $Metadata.FullName 'licenses'
        if (Test-Path -LiteralPath $PackageLicenses) {
            Copy-Item -LiteralPath $PackageLicenses -Destination (Join-Path $Licenses.FullName $Package) -Recurse
        } else {
            $NoticeFiles = Get-ChildItem -LiteralPath $Metadata.FullName -File | Where-Object Name -Match 'LICENSE|NOTICE|COPYING'
            if ($NoticeFiles) {
                $Destination = New-Item -ItemType Directory -Force (Join-Path $Licenses.FullName $Package)
                $NoticeFiles | Copy-Item -Destination $Destination.FullName
            }
        }
    }
    Copy-Item -LiteralPath (Join-Path $Base 'LICENSE.txt') -Destination (Join-Path $Licenses.FullName 'Python.txt')
    Copy-Item -LiteralPath (Join-Path $Base 'tcl/tk8.6/license.terms') -Destination (Join-Path $Licenses.FullName 'Tcl-Tk.txt')
    New-Item -ItemType Directory -Force 'dist' | Out-Null
    $Archive = Join-Path $Staging $ArchiveName
    Compress-Archive -LiteralPath $Bundle -DestinationPath $Archive -Force
    Move-Item -LiteralPath $Archive -Destination (Join-Path 'dist' $ArchiveName) -Force
}
finally {
    Pop-Location
}
