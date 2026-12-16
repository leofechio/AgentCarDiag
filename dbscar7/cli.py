"""CLI for inspecting, initializing, and testing Launch DBScar VII over USB and BLE."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys

# Support both `python3 dbscar7/cli.py` and `python3 -m dbscar7.cli`
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from dbscar7.dbscar7 import (  # noqa: E402
    DBSCAR_BLE_MAC,
    DBScarAuthRequiredError,
    DBScarError,
    DBScarVII,
    DBScarVIIBLE,
    DBScarVIIRFCOMM,
    decode_obd2_dtcs,
    decode_vin_bytes,
    find_dbscar_port,
    list_dbscar_usb_devices,
    parse_voltage_mv,
)


async def run_ble(mac: str) -> int:
    try:
        async with DBScarVIIBLE(mac=mac) as vci:
            mode = await vci.get_work_mode()
            info = await vci.get_adapter_info()
            fw = await vci.get_firmware_versions()
            print(f"Connected via BLE to DBScar VII ({mac})")
            print(f"Serial Number : {info['serial_number']}")
            print(f"Chip ID       : {info['chip_id']}")
            print(f"Versions      : {', '.join(fw['versions'])}")
            print(f"Work Mode     : {mode['mode_hex']} (authenticated={mode['authenticated_session_active']})")
            try:
                mv = await vci.read_voltage_mv()
                print(f"OBD Voltage   : {mv / 1000:.2f} V ({mv} mV)" if mv is not None else "OBD Voltage   : N/A")
            except DBScarAuthRequiredError as exc:
                print(f"Bus Status    : {exc}")
            print(f"Checksums OK  : {info['checksum_ok'] and fw['checksum_ok']}")
        return 0
    except DBScarError as exc:
        print(f"BLE Error: {exc}")
        return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Launch DBScar VII USB/RFCOMM/BLE Diagnostic Tool (AgentCarDiag)")
    parser.add_argument("--detect", action="store_true", help="Detect connected DBScar VII USB interfaces")
    parser.add_argument("--handshake", action="store_true", help="Run full non-destructive handshake & save evidence JSON")
    parser.add_argument("--rfcomm", action="store_true", help="Connect via Bluetooth Classic SPP RFCOMM Ch 1 (Linux native, zero pairing)")
    parser.add_argument("--ble", action="store_true", help="Connect via Bluetooth LE (requires 12V OBD-II power)")
    parser.add_argument("--mac", default=DBSCAR_BLE_MAC, help=f"Bluetooth MAC address (default: {DBSCAR_BLE_MAC})")
    parser.add_argument("--port", help="Serial port (default: auto-detect VID_03EB&PID_2404)")
    parser.add_argument("--voltage", action="store_true", help="Read OBD-II Pin 16 battery voltage (27 01 40 01)")
    parser.add_argument("--pin", type=int, help="Select OBD-II multiplexed pin via 60 1E (e.g. 7, 8, 1, 3)")
    parser.add_argument("--baud", type=int, help="Set ECU baudrate via 60 02 (e.g. 10400, 500000)")
    parser.add_argument("--kline-5baud", help="Execute 5-baud K-Line init via 60 09 <hex addr> (e.g. 33 or 01)")
    parser.add_argument("--kline", help="Send read-only K-Line hex payload via 61 2F")
    parser.add_argument("--read-pid", help="Read OBD-II Mode 01 PID via ISO 15765 CAN (e.g. 010C, 0105)")
    parser.add_argument("--read-vin", action="store_true", help="Read vehicle VIN (Proprietary UDS 22 F1 90 first, OBD-II 09 02 fallback)")
    parser.add_argument("--read-dtcs", action="store_true", help="Read DTCs (Proprietary UDS 19 02 FF first, OBD-II Mode 03 fallback)")
    parser.add_argument("--vehicle", default="", help="Vehicle info (e.g. 'BMW E46 2002', 'VW Golf 2016') to resolve brand/era/allowed pins first")
    parser.add_argument("--brand", default="", help="Explicit brand (e.g. vw, mercedes, bmw, renault, ford)")
    parser.add_argument("--year", type=int, default=None, help="Vehicle model year (2000+)")
    parser.add_argument("--vin", default="", help="17-char VIN")
    parser.add_argument("--raw", help="Send read-only Launch hex command+data (e.g. '2101', '2103', '2105')")
    parser.add_argument("--json", action="store_true", help="Print structured JSON output")
    args = parser.parse_args()

    vehicle_plan = None
    if args.vehicle or args.brand or args.vin:
        from pathlib import Path
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
        from app.core.protocol_engine import ProtocolEngine
        vehicle_plan = ProtocolEngine.resolve_vehicle_diagnostic_plan(
            vehicle_text=args.vehicle,
            brand=args.brand,
            year=args.year,
            vin=args.vin,
        )
        print(f"🧭 [PRÉ-ANÁLISE] {vehicle_plan['brand_name']} ({vehicle_plan.get('year') or 'Ano N/I'}) -> {vehicle_plan['era_label']}")
        print(f"   Barramento: {vehicle_plan['primary_bus']} | Pinos permitidos: {vehicle_plan['allowed_obd_pins']} (Mux bloqueado: {vehicle_plan['blocked_mux_pins']})")
        if args.pin is not None and args.pin in vehicle_plan.get("blocked_mux_pins", []):
            print(f"🛑 BLOQUEIO DE MULTIPLEXADOR: Pino {args.pin} não existe/não é usado em {vehicle_plan['brand_name']} ({vehicle_plan['era_label']}). Pinos válidos: {vehicle_plan['allowed_obd_pins']}")
            return 2

    if args.detect:
        devices = list_dbscar_usb_devices()
        if args.json:
            print(json.dumps({"usb_devices": devices, "bt_mac_configured": args.mac}, indent=2))
        else:
            if devices:
                for dev in devices:
                    print(f"FOUND USB DBScar VII: {dev['port']} ({dev['vid']}:{dev['pid']}) {dev['manufacturer']} / {dev['product']}")
            else:
                print(f"No DBScar VII USB CDC device detected. Use --rfcomm to connect via Bluetooth SPP ({args.mac} ch 1).")
        return 0 if devices else 1

    if args.ble:
        return asyncio.run(run_ble(args.mac))

    if args.rfcomm:
        vci_ctx = DBScarVIIRFCOMM(mac=args.mac, channel=1, read_only=True)
    else:
        port = args.port or find_dbscar_port()
        if not port:
            print(f"DBScar VII USB not detected. Tip: use --rfcomm to connect via Bluetooth SPP ({args.mac} ch 1).")
            return 1
        vci_ctx = DBScarVII(port=port, read_only=True)

    try:
        with vci_ctx as vci:
            if args.handshake:
                result = vci.initialize()
                ev_path = vci.save_evidence_log()
                result["evidence_log_path"] = str(ev_path)
                if args.json:
                    print(json.dumps(result, indent=2, ensure_ascii=False))
                else:
                    print(f"DBScar VII Handshake ({vci.port_name} @ {vci.baudrate} bps)")
                    print(f"  Serial Number : {result['serial_number']}")
                    print(f"  Chip ID       : {result['chip_id']}")
                    print(f"  Versions      : {', '.join(result['firmware_versions'] or [])}")
                    print(f"  Work Mode     : {result['work_mode']['mode_hex']} (auth={result['work_mode']['authenticated_session_active']})")
                    print(f"  Bus Ready     : {result['bus_ready']} — {result['bus_status_note']}")
                    if result["battery_voltage_v"] is not None:
                        print(f"  OBD Voltage   : {result['battery_voltage_v']:.2f} V ({result['battery_voltage_mv']} mV)")
                    print(f"  Evidence Log  : {ev_path}")
                return 0

            print(f"Connected to DBScar VII on {vci.port_name} @ {vci.baudrate} bps")

            if args.pin is not None:
                resp = vci.select_multi_io_pins([args.pin])
                print(f"Select OBD Pin {args.pin}:", resp.raw.hex(" ").upper() if resp else "No response")

            if args.baud:
                resp = vci.set_ecu_baudrate(args.baud)
                print(f"Set baud {args.baud}:", resp.raw.hex(" ").upper() if resp else "No response")

            if args.voltage:
                resp = vci.read_voltage()
                mv = parse_voltage_mv(resp)
                if resp and resp.is_error:
                    print(f"Voltage Error: {resp.error_message}")
                    return 2
                print(f"OBD Voltage: {mv / 1000:.2f} V ({mv} mV)" if mv is not None else "OBD Voltage: N/A")
                return 0

            if args.kline_5baud:
                addr = int(args.kline_5baud.replace("0x", ""), 16)
                res = vci.send_address_code_get_keyword(addr)
                print(json.dumps(res, indent=2))
                return 0 if res.get("ok") else 1

            if args.kline:
                kdata = bytes.fromhex(args.kline.replace(" ", ""))
                resp = vci.kline_send_recv(kdata)
                print("K-Line RX:", resp.raw.hex(" ").upper() if resp else "No response")
                return 0 if resp else 1

            if args.read_pid:
                pid_hex = args.read_pid.strip().upper().replace(" ", "")
                if len(pid_hex) == 2:
                    pid_hex = "01" + pid_hex
                resp = vci.iso15765_send_recv(0x7E0, 0x7E8, bytes.fromhex(pid_hex))
                print(f"PID {pid_hex} RX:", resp.raw.hex(" ").upper() if resp else "No response")
                return 0 if resp else 1

            if args.read_vin:
                # 1º: Tentativa proprietária UDS (10 03 + 22 F1 90)
                vci.iso15765_send_recv(0x7E0, 0x7E8, b"\x10\x03")
                resp_uds = vci.iso15765_send_recv(0x7E0, 0x7E8, b"\x22\xF1\x90")
                vin = decode_vin_bytes(resp_uds.data) if resp_uds and not resp_uds.is_error else None
                source = "UDS_22F190"
                # 2º: Fallback OBD-II (get_vin_auto / 09 02)
                if not vin:
                    source = "OBD2_FALLBACK"
                    vin = vci.get_vin_auto()
                if not vin:
                    resp = vci.iso15765_send_recv(0x7E0, 0x7E8, b"\x09\x02")
                    vin = decode_vin_bytes(resp.data) if resp else None
                print(f"VIN ({source}): {vin or 'NOT_AVAILABLE'}")
                return 0 if vin else 1

            if args.read_dtcs:
                # 1º: Tentativa proprietária UDS (10 03 + 19 02 FF)
                vci.iso15765_send_recv(0x7E0, 0x7E8, b"\x10\x03")
                resp_uds = vci.iso15765_send_recv(0x7E0, 0x7E8, b"\x19\x02\xFF")
                if resp_uds and not resp_uds.is_error and resp_uds.data and resp_uds.data[0] == 0x59:
                    print(f"DTCs Proprietários UDS (19 02 FF): {resp_uds.data.hex(' ').upper()}")
                    return 0
                # 2º: Fallback OBD-II Modo 03
                resp = vci.iso15765_send_recv(0x7E0, 0x7E8, b"\x03")
                dtcs = decode_obd2_dtcs(resp.data) if resp else []
                print(f"DTCs [Fallback OBD-2 Modo 03] ({len(dtcs)}): {dtcs}")
                return 0

            if args.raw:
                raw_bytes = bytes.fromhex(args.raw.replace(" ", ""))
                if len(raw_bytes) < 2:
                    print("--raw requires at least 2 command bytes (e.g. 2103).")
                    return 2
                resp = vci.send_command(raw_bytes[:2], raw_bytes[2:])
                if not resp:
                    print("No response.")
                    return 1
                print(f"RX cmd={resp.cmd.hex(' ').upper()} checksum_ok={resp.checksum_ok}")
                print(f"RX data={resp.data.hex(' ').upper()}")
                print(f"RX raw ={resp.raw.hex(' ').upper()}")
                if resp.is_error:
                    print(f"VCI Status: {resp.error_message}")
                return 0

            # Default summary
            result = vci.initialize()
            print(f"Serial Number : {result['serial_number']}")
            print(f"Chip ID       : {result['chip_id']}")
            print(f"Versions      : {', '.join(result['firmware_versions'] or [])}")
            print(f"Work Mode     : {result['work_mode']['mode_hex']} (bus_ready={result['bus_ready']})")
            print(f"Checksums OK  : {result['checksums_ok']}")
            return 0
    except DBScarError as exc:
        print(f"DBScar VII Error: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
