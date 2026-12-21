# -*- mode: python ; coding: utf-8 -*-


import os

_HERE = os.path.abspath(SPECPATH)
_REPO = os.path.dirname(_HERE)

_LICENSES_DIR = os.path.join(_REPO, 'THIRD_PARTY_LICENSES')
_NOTICES = os.path.join(_REPO, 'THIRD_PARTY_NOTICES.md')
for _required in (_LICENSES_DIR, _NOTICES):
    if not os.path.exists(_required):
        raise SystemExit('缺少第三方许可证文件: %s' % _required)

# 允许用外部 pyte 源码重新构建（LGPL 替换/重链接）：
# ENSP_PYTE_SOURCE 可指向包含 pyte/ 包的目录，或直接指向 pyte 包目录。
_PYTE_EXTRA_PATH = []
_PYTE_SOURCE = os.environ.get('ENSP_PYTE_SOURCE', '').strip()
if _PYTE_SOURCE:
    _P = os.path.abspath(_PYTE_SOURCE)
    if os.path.isfile(os.path.join(_P, 'pyte', '__init__.py')):
        _PYTE_EXTRA_PATH.append(_P)
    elif os.path.isfile(os.path.join(_P, '__init__.py')):
        _PYTE_EXTRA_PATH.append(os.path.dirname(_P))
    else:
        raise SystemExit('ENSP_PYTE_SOURCE 未找到 pyte 包: %s' % _PYTE_SOURCE)

a = Analysis(
    [os.path.join(_HERE, 'ensp_app.py')],
    pathex=[_HERE] + _PYTE_EXTRA_PATH,
    binaries=[],
    datas=[(os.path.join(_HERE, 'assets'), 'assets'),
           (os.path.join(_HERE, 'print_job.ps1'), '.'),
           (os.path.join(_HERE, 'offline_profiles.json'), '.'),
           (_NOTICES, 'licenses'),
           (_LICENSES_DIR, os.path.join('licenses', 'THIRD_PARTY_LICENSES'))],
    hiddenimports=['websocket'],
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
    a.binaries,
    a.datas,
    [],
    name='eNSP-Clone',
    icon=os.path.join(_HERE, 'assets', 'app_icon.ico'),
    version=os.path.join(_HERE, 'version_info.txt'),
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
)
