# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs
from pathlib import PurePath


a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=collect_dynamic_libs('pypdfium2_raw'),
    datas=[('assets', 'assets')] + collect_data_files('tkinterdnd2') + collect_data_files('pypdfium2_raw') + collect_data_files('psd_tools'),
    hiddenimports=['PIL.ImageCms', 'PIL.ImageWin', 'win32timezone'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
# The one-file bootloader writes each data file before starting Python.
# Windows x64, Tcl 8.6: keep native DnD, encodings and both UI locales.
def desktop_data(name):
    parts = PurePath(name).parts
    if parts[:2] == ('tkinterdnd2', 'tkdnd'):
        return parts[2] == 'win-x64'
    if parts[:2] == ('_tcl_data', 'tzdata'):
        return False  # No Tcl named-zone clock operations in the desktop app.
    if parts[0] in ('_tcl_data', '_tk_data') and parts[1] == 'msgs':
        return parts[-1].split('.')[0].split('_')[0] in ('en', 'ru')
    return True


a.datas = [item for item in a.datas if desktop_data(item[0])]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='OttiskPhoto',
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
    version='tools/version_info.txt',
    icon=['assets/logo.ico'],
)
