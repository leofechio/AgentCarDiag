#!/usr/bin/env python3
"""Instant Workshop PID, UDS DID, CAN Topology & DBScar VII Multiplexer Lookup CLI."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parents[4]
CATALOG_PATH = REPO_ROOT / "server" / "app" / "data" / "brand_pids_catalog.json"

OBD_PIN_TO_LAUNCH_IO: Dict[int, int] = {
    1: 4, 2: 11, 3: 5, 4: 9, 6: 1, 7: 2, 8: 3, 9: 12, 10: 6, 11: 8, 12: 7, 13: 10, 14: 13,
}


def load_catalog() -> Dict[str, Any]:
    return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))


def find_brand_key(catalog: Dict[str, Any], query: str) -> str | None:
    q = query.strip().lower()
    brands = catalog.get("brands", {})
    if q in brands:
        return q
    for key, info in brands.items():
        if q in [a.lower() for a in info.get("aliases", [])] or q in info.get("display_name", "").lower():
            return key
    return None


def print_brand(catalog: Dict[str, Any], brand_key: str) -> None:
    b = catalog["brands"][brand_key]
    print(f"\n=== {b['display_name']} ({brand_key}) ===")
    print("Protocolos :", " | ".join(b.get("protocols", [])))
    print("Pinos OBD  :", json.dumps(b.get("obd_pins", {}), ensure_ascii=False))

    print("\n[Módulos CAN / K-Line]")
    for m in b.get("modules", []):
        extra = f" | K-Line Pin {m['kline_pin']}" if "kline_pin" in m else ""
        if "kline_addr" in m:
            extra += f" (Addr {m['kline_addr']})"
        if "bus" in m:
            extra += f" [{m['bus']}]"
        print(f"  - {m['id']:<10} TX={m.get('tx','-'):<9} RX={m.get('rx','-'):<9} {m['name']}{extra}")

    print("\n[PIDs / UDS DIDs / Blocos KWP]")
    for p in b.get("pids_dids", []):
        badge = "VERIFIED" if p.get("verified") else "STD"
        print(f"  - {p['cmd']:<12} [{p['session']:<6}] ({p['module']}) -> {p['name']} [{p['unit']}] ({badge})")

    if b.get("engineering_notes"):
        print("\n[Notas Periciais de Oficina]")
        for note in b["engineering_notes"]:
            print(f"  * {note}")


def search_catalog(catalog: Dict[str, Any], term: str) -> List[Dict[str, Any]]:
    q = term.strip().lower()
    hits: List[Dict[str, Any]] = []
    for p in catalog.get("standard_obd2_mode01", []):
        blob = f"{p['pid']} {p['name']} {p.get('category','')} {p.get('trap','')}".lower()
        if q in blob:
            hits.append({"scope": "OBD2_MODE01", "cmd": p["pid"], "name": p["name"], "detail": p.get("formula", "")})
    for d in catalog.get("standard_uds_dids", []):
        if q in f"{d['did']} {d['name']}".lower():
            hits.append({"scope": "UDS_STD", "cmd": d["did"], "name": d["name"], "detail": d.get("unit", "")})
    for bkey, b in catalog.get("brands", {}).items():
        for p in b.get("pids_dids", []):
            blob = f"{bkey} {b['display_name']} {p['cmd']} {p['module']} {p['name']}".lower()
            if q in blob:
                hits.append({"scope": bkey, "cmd": p["cmd"], "name": p["name"], "detail": f"{p['module']} ({p['unit']})"})
    return hits


def main() -> int:
    parser = argparse.ArgumentParser(description="AgentCarDiag Multi-Brand PID/DID/Pinout Lookup")
    parser.add_argument("--list-brands", action="store_true", help="List all cataloged brand groups")
    parser.add_argument("--brand", help="Show modules, PIDs/DIDs, protocols, and pins for a brand (e.g. vw, mercedes, bmw, ford, renault)")
    parser.add_argument("--vehicle", help="Resolve brand, era (2000+), allowed OBD pins, and proprietary-first plan (e.g. 'BMW E46 2002')")
    parser.add_argument("--year", type=int, help="Vehicle model year (2000+) used with --brand or --vehicle")
    parser.add_argument("--vin", help="17-char VIN to resolve WMI brand and model year")
    parser.add_argument("--obd-std", action="store_true", help="Print standard SAE J1979 Mode 01 PID table")
    parser.add_argument("--uds-std", action="store_true", help="Print standard ISO 14229 UDS DID table")
    parser.add_argument("--search", help="Keyword search across all PIDs, DIDs, and brands (e.g. dpf, turbo, airbag, rail, vin)")
    parser.add_argument("--mux-pin", type=int, nargs="+", help="Generate DBScar VII 60 1E multiplexer payload for OBD-II pin(s)")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args()

    catalog = load_catalog()

    if args.vehicle or args.vin or (args.brand and args.year):
        sys.path.insert(0, str(REPO_ROOT / "server"))
        from app.core.protocol_engine import ProtocolEngine

        plan = ProtocolEngine.resolve_vehicle_diagnostic_plan(
            vehicle_text=args.vehicle or "",
            brand=args.brand or "",
            year=args.year,
            vin=args.vin or "",
        )
        vlim = ProtocolEngine.check_vlinker_limitations(plan)
        rec = ProtocolEngine.recommend_adapter(plan)
        plan["vlinker_limitations"] = vlim
        plan["adapter_recommendation"] = rec
        if args.json:
            print(json.dumps(plan, indent=2, ensure_ascii=False))
        else:
            print(f"\n=== Plano Proprietario-First: {plan['brand_name']} ({plan.get('year') or 'Ano N/I'}) ===")
            print(f"Era / Plataforma   : {plan['era_label']}")
            print(f"Barramento Primario: {plan['primary_bus']}")
            print(f"Pinos Permitidos   : {plan['allowed_obd_pins']} (Mux bloqueado p/ {plan['blocked_mux_pins']})")
            print(f"Prioridade         : {' -> '.join(plan['protocol_priority'])}")
            print(f"Adaptador Ideal    : {rec['primary_adapter']} — {rec['reason']}")
            print(f"Comandos 1o (OEM)  : {' | '.join(plan['proprietary_commands'])}")
            print(f"Fallback OBD-2     : {' | '.join(plan['obd2_fallback_commands'])}")
            if plan.get("notes"):
                print(f"Nota Tecnica       : {plan['notes']}")
            for w in vlim["warnings"]:
                print(f"⚠️  [vLinker MC+]    : {w}")
            if vlim["recommended_adapter"]:
                print(f"🔁 [Usar Adaptador]: {vlim['recommended_adapter']}")
            if plan.get("modules"):
                print("\n[Modulos Aplicaveis]")
                for m in plan["modules"]:
                    print(f"  - {m['id']:<10} TX={m.get('tx','-'):<6} RX={m.get('rx','-'):<6} {m['name']}")
            if plan.get("pids_dids"):
                print("\n[PIDs / DIDs Proprietarios Prioritarios]")
                for p in plan["pids_dids"]:
                    print(f"  - {p['cmd']:<12} [{p['session']:<6}] ({p['module']}) -> {p['name']} [{p['unit']}]")
        return 0

    if args.mux_pin:
        unknown = [p for p in args.mux_pin if p not in OBD_PIN_TO_LAUNCH_IO]
        if unknown:
            print(f"Unsupported OBD pins for Launch IO matrix: {unknown}")
            return 2
        ios = [OBD_PIN_TO_LAUNCH_IO[p] for p in args.mux_pin]
        sub = bytes([0x60, 0x1E, 0x00, len(ios)] + ios)
        out = {
            "obd_pins": args.mux_pin,
            "launch_io_ids": ios,
            "dbscar7_subpayload_hex": sub.hex(" ").upper(),
            "cli_example": f".venv/bin/python dbscar7/cli.py --pin {args.mux_pin[0]}",
        }
        print(json.dumps(out, indent=2) if args.json else f"OBD Pins {args.mux_pin} -> Launch IO {ios} | 27 01 | {out['dbscar7_subpayload_hex']}")
        return 0

    if args.list_brands:
        brands = {k: {"display_name": v["display_name"], "aliases": v["aliases"], "pids_count": len(v["pids_dids"])} for k, v in catalog["brands"].items()}
        if args.json:
            print(json.dumps(brands, indent=2, ensure_ascii=False))
        else:
            for k, v in brands.items():
                print(f"  {k:<18} | {v['display_name']} (aliases: {', '.join(v['aliases'])})")
        return 0

    if args.obd_std:
        if args.json:
            print(json.dumps(catalog["standard_obd2_mode01"], indent=2, ensure_ascii=False))
        else:
            for p in catalog["standard_obd2_mode01"]:
                trap = f" [TRAP: {p['trap']}]" if p.get("trap") else ""
                print(f"  {p['pid']} | {p['name']:<46} | {p['formula']} ({p['unit']}){trap}")
        return 0

    if args.uds_std:
        if args.json:
            print(json.dumps(catalog["standard_uds_dids"], indent=2, ensure_ascii=False))
        else:
            for d in catalog["standard_uds_dids"]:
                print(f"  {d['did']} | {d['name']} ({d['unit']})")
        return 0

    if args.brand:
        bkey = find_brand_key(catalog, args.brand)
        if not bkey:
            print(f"Brand '{args.brand}' not found. Use --list-brands.")
            return 1
        if args.json:
            print(json.dumps(catalog["brands"][bkey], indent=2, ensure_ascii=False))
        else:
            print_brand(catalog, bkey)
        return 0

    if args.search:
        hits = search_catalog(catalog, args.search)
        if args.json:
            print(json.dumps({"query": args.search, "count": len(hits), "matches": hits}, indent=2, ensure_ascii=False))
        else:
            print(f"Search '{args.search}' ({len(hits)} matches):")
            for h in hits:
                print(f"  [{h['scope']:<15}] {h['cmd']:<12} -> {h['name']} ({h['detail']})")
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
