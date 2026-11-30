# -*- mode: python ; coding: utf-8 -*-

import os
import re
import sys


def _read_app_version() -> tuple[int, int, int, int]:
    init_path = os.path.join('src', '__init__.py')
    ver_str = '1.0.0'
    if os.path.exists(init_path):
        with open(init_path, encoding='utf-8') as fh:
            match = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', fh.read())
            if match:
                ver_str = match.group(1)
    nums = [int(p) for p in ver_str.split('-')[0].split('.') if p.isdigit()]
    while len(nums) < 4:
        nums.append(0)
    return tuple(nums[:4])


_ver_tuple = _read_app_version()
_ver_dot = '.'.join(str(n) for n in _ver_tuple[:3])
_version_info = None
if sys.platform == 'win32':
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo,
        StringFileInfo,
        StringStruct,
        StringTable,
        VarFileInfo,
        VarStruct,
        VSVersionInfo,
    )

    _version_info = VSVersionInfo(
        ffi=FixedFileInfo(
            filevers=_ver_tuple,
            prodvers=_ver_tuple,
            mask=0x3F,
            flags=0x0,
            OS=0x40004,
            fileType=0x1,
            subtype=0x0,
            date=(0, 0),
        ),
        kids=[
            StringFileInfo(
                [
                    StringTable(
                        '040704B0',
                        [
                            StringStruct('CompanyName', 'WhiteSephi'),
                            StringStruct('FileDescription', 'TrafficBox – Live-Desktop-Widget'),
                            StringStruct('FileVersion', _ver_dot),
                            StringStruct('InternalName', 'TrafficBox'),
                            StringStruct('LegalCopyright', 'MIT License – WhiteSephi'),
                            StringStruct('OriginalFilename', 'TrafficBox.exe'),
                            StringStruct('ProductName', 'TrafficBox'),
                            StringStruct('ProductVersion', _ver_dot),
                        ],
                    )
                ]
            ),
            VarFileInfo([VarStruct('Translation', [0x0407, 1200])]),
        ],
    )

a = Analysis(
    ['src/main.py'],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'tkinter', 'unittest', 'test',
        'decimal', '_decimal', 'lzma', '_lzma', 'bz2', '_bz2', 'sqlite3', '_sqlite3',
        'PySide6.QtQuick', 'PySide6.QtQml', 'PySide6.QtPdf',
        'PySide6.QtNetwork', 'PySide6.QtOpenGL', 'PySide6.QtVirtualKeyboard',
        'PySide6.QtWebEngine', 'PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets',
        'PySide6.QtSvg', 'PySide6.QtXml', 'PySide6.QtSql', 'PySide6.QtMultimedia'
    ],
    noarchive=False,
    optimize=2,
)

# Strip unused heavy DLLs and software renderers
excluded_binaries = {
    'opengl32sw.dll',
    'qt6quick.dll',
    'qt6pdf.dll',
    'qt6qml.dll',
    'qt6qmlmodels.dll',
    'qt6qmlmeta.dll',
    'qt6qmlworkerscript.dll',
    'qt6network.dll',
    'qt6virtualkeyboard.dll',
    'qt6opengl.dll',
    'qt6svg.dll',
    'qtvirtualkeyboardplugin.dll',
    'qdirect2d.dll',
    'qoffscreen.dll',
    'qminimal.dll',
    'qnetworklistmanager.dll',
    'qcertonlybackend.dll',
    'qopensslbackend.dll',
    'qschannelbackend.dll',
    'qtiff.dll',
    'qwebp.dll',
    'qjpeg.dll',
    'qpdf.dll',
    'qsvg.dll',
    'qtga.dll',
    'qwbmp.dll',
    'qicns.dll',
    'qgif.dll',
    'qsvgicon.dll',
    'qtuiotouchplugin.dll',
}

a.binaries = [x for x in a.binaries if not any(ex in x[0].lower() for ex in excluded_binaries)]

# Strip unused language files from Qt (we only need German and English, no help translations)
a.datas = [
    x for x in a.datas
    if not (
        x[0].replace('\\', '/').startswith('PySide6/translations/')
        and (
            'qt_help_' in x[0]
            or not any(k in x[0] for k in ['_de.', '_en.'])
        )
    )
]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='TrafficBox',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=_version_info,
    icon=['assets/app_icon.ico'] if os.path.exists('assets/app_icon.ico') else None,
)
