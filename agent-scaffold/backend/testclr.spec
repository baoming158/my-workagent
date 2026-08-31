# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['test_clr.py'],
    pathex=[],
    binaries=[('D:/git_work/my-workagent/agent-scaffold/backend/.venv/Lib/site-packages/pythonnet/runtime', 'pythonnet/runtime')],
    datas=[],
    hiddenimports=['clr', 'pythonnet', 'webview', 'webview.platforms.edgechromium', 'webview.platforms.mshtml', 'webview.platforms.winforms', 'bottle', 'cffi', 'clr_loader', 'proxy_tools'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='testclr',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='testclr',
)
