from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from silence_filler.icon import save_icon  # noqa: E402


if __name__ == "__main__":
    target = ROOT / "assets" / "silence-filler.ico"
    save_icon(target)
    print(f"Wrote {target}")

    disabled = ROOT / "assets" / "silence-filler-off.ico"
    save_icon(disabled, enabled=False)
    print(f"Wrote {disabled}")
