# Fix APEX v3 EXE folder detection
# Run from the clean release folder, for example:
#   C:\Users\Sasa Gavrilovic\Desktop\Trading_bot_v3\APEX_v3_RELEASE
#
# Command:
#   python fix_exe_folder_detection.py

from pathlib import Path
import shutil
import datetime
import py_compile
import re

ROOT_DIR = Path.cwd()
APP = ROOT_DIR / "apex_control_center_v3.py"

if not APP.exists():
    raise SystemExit("ERROR: apex_control_center_v3.py not found. Run this inside the APEX_v3 release folder.")

backup_dir = ROOT_DIR / "patch_backups"
backup_dir.mkdir(exist_ok=True)
backup = backup_dir / f"apex_control_center_v3.py.exe_root_fix.{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.bak"
shutil.copy2(APP, backup)

src = APP.read_text(encoding="utf-8", errors="ignore")

if "import sys" not in src:
    src = re.sub(r"(^import .*$)", r"\1\nimport sys", src, count=1, flags=re.M)

root_helper = '''def app_base_dir() -> Path:
    try:
        if getattr(sys, "frozen", False):
            return Path(sys.executable).resolve().parent
    except Exception:
        pass
    return Path(__file__).resolve().parent

'''

if "def app_base_dir() -> Path:" not in src:
    idx = src.find("ROOT")
    if idx == -1:
        raise SystemExit("ERROR: could not find ROOT definition.")
    src = src[:idx] + root_helper + "\n" + src[idx:]

src = re.sub(
    r"ROOT\s*=\s*Path\(__file__\)\.resolve\(\)\.parent",
    "ROOT = app_base_dir()",
    src,
    count=1,
)
src = re.sub(
    r"ROOT\s*=\s*Path\.cwd\(\)",
    "ROOT = app_base_dir()",
    src,
    count=1,
)

if "ROOT = app_base_dir()" not in src:
    src = re.sub(r"^ROOT\s*=.*$", "ROOT = app_base_dir()", src, count=1, flags=re.M)

APP.write_text(src, encoding="utf-8")

try:
    py_compile.compile(str(APP), doraise=True)
except Exception as e:
    shutil.copy2(backup, APP)
    raise SystemExit(f"ERROR: syntax failed, restored backup. {e}")

print("=" * 70)
print("EXE folder detection fixed")
print("=" * 70)
print(f"Backup: {backup}")
print()
print("Now rebuild EXE:")
print("  build_apex_v3_exe.bat")
print()
print("Important:")
print("  Keep APEX_v3.exe in the SAME folder as bot_server.py and apex_trading_engine_v8.py")
