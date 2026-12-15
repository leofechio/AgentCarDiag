---
name: agentcardiag-workshop
description: >-
  Complete automotive workshop diagnostic skill for AgentCarDiag. Use whenever
  performing live vehicle diagnostics, hardware detection, OBD-II/UDS/KWP2000
  scans, pin multiplexing with LAUNCH DBScar VII, Bluetooth LE diagnostics with
  Vgate vLinker MC+, live oscilloscope probing with Hantek 1008C, ESP32-S3
  telemetry, brand PID/DID lookup, or generating workshop PDF forensic reports.
---

# AgentCarDiag Workshop Diagnostic Skill

Use this skill to run end-to-end automotive diagnostics in a real workshop using **LAUNCH DBScar VII**, **Vgate vLinker MC+**, **Hantek 1008C (8-ch oscilloscope)**, and **ESP32-S3** hardware with strict safety guardrails.

---

## Step 1 — Sync & Check Connected Workshop Hardware

1. Sync repository updates before any session:
   ```bash
   git fetch origin main && git pull --rebase --autostash origin main
   ```
2. Run the one-command workshop hardware check ([workshop_doctor.py](./scripts/workshop_doctor.py)):
   ```bash
   .venv/bin/python .agents/skills/agentcardiag-workshop/scripts/workshop_doctor.py
   ```
   This verifies DBScar VII USB (`03EB:2404`), Hantek 1008C (`0783:5725`), ADB Android tablet, Vgate vLinker BLE config, local Ollama AI, and `workshop_profile.json`.

---

## Step 2 — Look Up Brand PIDs, UDS DIDs, CAN IDs & OBD Pins

Before sending any command to a vehicle, look up verified TX/RX CAN IDs, K-Line OBD pins, DBScar VII multiplexer codes (`60 1E`), and PID/DID formulas using [pid_lookup.py](./scripts/pid_lookup.py) or [PID_CATALOG_BY_BRAND.md](./references/PID_CATALOG_BY_BRAND.md):

```bash
# List all supported brands
.venv/bin/python .agents/skills/agentcardiag-workshop/scripts/pid_lookup.py --list-brands

# Inspect a brand's modules, PIDs/DIDs, protocols, and DBScar VII mux pin commands
.venv/bin/python .agents/skills/agentcardiag-workshop/scripts/pid_lookup.py --brand vw
.venv/bin/python .agents/skills/agentcardiag-workshop/scripts/pid_lookup.py --brand mercedes

# Search across all standard OBD-II PIDs, UDS DIDs, and OEM catalogs
.venv/bin/python .agents/skills/agentcardiag-workshop/scripts/pid_lookup.py --search dpf
.venv/bin/python .agents/skills/agentcardiag-workshop/scripts/pid_lookup.py --mux-pin 8
```

---

## Step 3 — Select & Operate Diagnostic Hardware Safely

See [HARDWARE_RUNBOOK.md](./references/HARDWARE_RUNBOOK.md) for full connection details, protocols, and troubleshooting.

### Quick Command Reference

| Hardware | Primary Use | Command |
|---|---|---|
| **LAUNCH DBScar VII (USB/BLE)** | Multiplexed OBD-II pins (`60 1E`), KWP1281, CAN/CAN-FD | `.venv/bin/python dbscar7/cli.py --handshake` |
| **Vgate vLinker MC+ (BLE)** | Fast CAN 11/29-bit & Pin-7 K-Line OBD/UDS/KWP scans | `.venv/bin/python vlinker_diag.py --handshake` |
| **Multi-Module Scan** | Full CAN/K-Line topology scan with evidence logs | `.venv/bin/python full_vehicle_scan.py --profile powertrain` |
| **Hantek 1008C (8-Ch Scope)** | Live physical waveform proof (CKP/CMP, HPFP, injectors, CAN) | `.venv/bin/python hantek_tools/hantek_live_server.py --port 8766 --ch 1 2` |
| **Unified VCI Server API** | Auto/manual switching (`dbscar7_usb` / `vlinker_ble` / `esp32_scanner`) | `GET /api/platform/vci/discover` & `POST /api/platform/vci/select` |

### Mandatory Bus & Safety Rules

1. **Read-Only First:** Never execute DTC clear (`04`, `14`, `1804`), coding/write (`2E`, `3B`, `3D`), actuator control (`2F`), routines (`31`), or flashing (`34`–`37`, `24 xx`) without explicit operator authorization.
2. **Anti-`BUFFER FULL` (CAN):** Never open `ATCM 000` on active CAN buses; always apply physical filters (`ATSH <TX>`, `ATCRA <RX>`, `ATFCSH <TX>`, `ATFCSD 300000`, `ATFCSM 1`) and restore defaults after each module.
3. **Strict CAN vs. K-Line Separation:** Never send 11-bit CAN headers (`7E0`, `7DF`) on K-Line (`ATSP 3/4/5`). Remember Vgate vLinker MC+ K-Line operates **only on Pin 7**; use **LAUNCH DBScar VII (`60 1E`)** for multiplexed Pins `1, 3, 8, 9, 11, 12, 13`.
4. **Never Bypass Security/Licensing:** On DBScar VII FW `V20.61`, `21 01 -> 0x00` / `67 04` indicates cold-boot standby; use the legitimate 12V OBD-II *warm-handoff* documented in [HARDWARE_RUNBOOK.md](./references/HARDWARE_RUNBOOK.md).

---

## Step 4 — Escalate Digital Findings to Live Oscilloscope Proof

When scanner DTCs/PIDs identify a suspect sensor, actuator, or wiring circuit:
1. Start `hantek_tools/hantek_live_server.py --port 8766 --ch 1 2` in the background (or stop it to free USB if the technician explicitly requests `Scope.exe` + screenshots).
2. Generate a guided inline live scope widget with `hantek_tools/hantek_widget_gen.py` (`--probe-guide`, `--expected`) and read live metrics from `http://127.0.0.1:8766/live`.

---

## Step 5 — Generate Single Workshop Forensic PDF Report

Generate **exclusively 1 A4 PDF** directly inside `Desktop/informa/` using `report_pdf_generator.py`:
```bash
.venv/bin/python report_pdf_generator.py --json spec.json --out-name Informe_Vehiculo_ES.pdf
```

---

## Validation Checklist

Verify everything is healthy after changes or before fieldwork:
```bash
.venv/bin/pytest server/tests/test_dbscar7_integration.py server/tests/test_engineering_platform_v2.py -v
```
