import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

supabase_datas, supabase_binaries, supabase_hiddenimports = collect_all("supabase")
python3t_dll = Path(sys.prefix) / "abi3t-compat" / "python3t.dll"
if not python3t_dll.is_file():
    raise FileNotFoundError(f"Python compatibility DLL not found: {python3t_dll}")

a = Analysis(
    ["run.py"],
    pathex=[],
    binaries=[
        *supabase_binaries,
        (str(python3t_dll), "."),
    ],
    datas=[
        ("app/templates", "app/templates"),
        ("app/static", "app/static"),
        *supabase_datas,
    ],
    hiddenimports=supabase_hiddenimports,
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
    name="VibeFashion",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
