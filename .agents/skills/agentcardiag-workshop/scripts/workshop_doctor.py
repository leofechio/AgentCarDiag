#!/usr/bin/env python3
"""One-command AgentCarDiag Workshop Hardware & Environment Doctor."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
import urllib.request

REPO_ROOT = Path(__file__).resolve().parents[4]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _check_http(url: str, timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def main() -> int:
    report = {
        "dbscar7_usb": {"detected": False, "devices": []},
        "vlinker_ble_config": {"configured": False, "mac": None},
        "hantek_1008c_usb": {"detected": False},
        "adb_devices": [],
        "ollama_local": {"online": False, "url": "http://127.0.0.1:11434"},
        "agentcardiag_server": {"online": False, "url": "http://127.0.0.1:8000/health"},
        "workshop_profile_configured": (REPO_ROOT / "workshop_profile.json").exists(),
    }

    # 1. DBScar VII USB CDC (03EB:2404)
    try:
        from dbscar7.dbscar7 import list_dbscar_usb_devices

        devs = list_dbscar_usb_devices()
        report["dbscar7_usb"] = {"detected": bool(devs), "devices": devs}
    except Exception as exc:
        report["dbscar7_usb"]["error"] = str(exc)

    # 2. Vgate vLinker MC+ BLE config
    vl_cfg = REPO_ROOT / "vlinker_bluetooth_config.json"
    if vl_cfg.exists():
        try:
            data = json.loads(vl_cfg.read_text(encoding="utf-8"))
            report["vlinker_ble_config"] = {"configured": True, "mac": data.get("ble_mac_address")}
        except Exception:
            pass

    # 3. Hantek 1008C USB (0783:5725)
    if shutil.which("lsusb"):
        out = subprocess.run(["lsusb", "-d", "0783:5725"], capture_output=True, text=True)
        report["hantek_1008c_usb"] = {"detected": out.returncode == 0 and bool(out.stdout.strip())}

    # 4. ADB Tablet
    if shutil.which("adb"):
        out = subprocess.run(["adb", "devices", "-l"], capture_output=True, text=True)
        lines = [ln.strip() for ln in out.stdout.splitlines()[1:] if ln.strip()]
        report["adb_devices"] = lines

    # 5. Ollama & AgentCarDiag Server
    report["ollama_local"]["online"] = _check_http("http://127.0.0.1:11434/api/tags")
    report["agentcardiag_server"]["online"] = _check_http("http://127.0.0.1:8000/health")

    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
