"""
protocol_engine.py — Separation of Transport, Initialization, Diagnostic Services & Decoding
AgentCarDiag Core Engineering Platform (Etapas 2, 4 & 6)
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any, Dict, List, Optional, Tuple


# OBD-II Pin -> Launch DBScar VII internal IO line ID (from libCOMM_ABSTRACT_LAYER.so SetMultiPinComm)
OBD_PIN_TO_LAUNCH_IO: Dict[int, int] = {
    1: 4,
    2: 11,
    3: 5,
    4: 9,
    6: 1,
    7: 2,
    8: 3,
    9: 12,
    10: 6,
    11: 8,
    12: 7,
    13: 10,
    14: 13,
}

# Mercedes W910 EZS167 3-Subnet Routing Map
MERCEDES_W910_SUBNETS: Dict[str, Dict[str, Any]] = {
    "powertrain": {
        "rule": "RX = TX + 0x08",
        "nodes": {
            "ECM_CRD3": {"tx": "7E0", "rx": "7E8", "requires_physical_addressing": True},
            "CPC_NG": {"tx": "7E2", "rx": "7EA"},
            "SCR_ADBLUE": {"tx": "7E3", "rx": "7EB"},
            "FSCM_FUEL": {"tx": "7E5", "rx": "7ED"},
        },
    },
    "gateway_column": {
        "rule": "RX = TX - 0x20",
        "nodes": {
            "EZS167_GATEWAY": {"tx": "745", "rx": "725"},
            "SCM_STEERING_COLUMN": {"tx": "742", "rx": "722"},
        },
    },
    "body_srs_ipc": {
        "rule": "RX = TX - 0x80",
        "nodes": {
            "SRS_ORC177": {"tx": "645", "rx": "5C5"},
            "IPC_IC907": {"tx": "641", "rx": "5C1"},
            "SAM_BCM": {"tx": "609", "rx": "589"},
            "MBUX_HU": {"tx": "638", "rx": "5B8"},
        },
    },
}


@dataclass
class ProtocolInitPlan:
    protocol_id: str
    family: str  # 'CAN_11B', 'CAN_29B', 'KLINE', 'LAUNCH_BINARY'
    obd_pin: int
    init_commands: List[str]
    teardown_commands: List[str]
    notes: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class ProtocolEngine:
    """
    Strictly separates:
    1. Transport Framing (ELM/STN AT, Launch 55 AA binary, WebSocket JSON)
    2. Bus Initialization (ISO 9141-2 5-Baud, KWP 5-Baud, KWP Fast, CAN 11/29-bit)
    3. Service Execution (OBD Mode 01..0A, UDS 10/19/22, VAG KWP 10 89/18/21, Renault KWP-on-CAN 10 C0/17/21)
    4. Payload Decoding & Trap Detection (e.g., 8-bit 255 kPa saturation on PID 010B)
    """

    @staticmethod
    def build_vlinker_init_plan(
        mode: str,
        tx_id: str = "7E0",
        rx_id: str = "7E8",
        kline_target_addr: str = "10",
    ) -> ProtocolInitPlan:
        m = mode.strip().upper()

        if m in ("ISO9141", "ISO_9141_2", "ATSP3", "3"):
            return ProtocolInitPlan(
                protocol_id="ISO_9141_2_5BAUD",
                family="KLINE",
                obd_pin=7,
                init_commands=["ATE0", "ATL0", "ATS0", "ATH1", "ATSP3", "ATIIA 33", "ATSH 68 6A F1", "0100"],
                teardown_commands=["ATPC"],
                notes="ISO 9141-2 5-Baud Init no Pino 7. Proibido enviar ATSH 7E0/7DF ou ATCRA 7E8 em K-Line.",
            )

        if m in ("KWP_5BAUD", "ISO_14230_4_5BAUD", "ATSP4", "4"):
            return ProtocolInitPlan(
                protocol_id="ISO_14230_4_KWP_5BAUD",
                family="KLINE",
                obd_pin=7,
                init_commands=["ATE0", "ATL0", "ATS0", "ATH1", "ATSP4", f"ATSH C2 33 F1", "0100"],
                teardown_commands=["ATPC"],
                notes="KWP2000 5-Baud Init no Pino 7.",
            )

        if m in ("KWP_FAST", "ISO_14230_4_FAST", "ATSP5", "5", "VAG_KWP_NATIVE"):
            commands = [
                "ATE0",
                "ATL0",
                "ATS0",
                "ATH1",
                "ATSP5",
                f"ATSH 81 {kline_target_addr} F1",
                "81",
            ]
            if m == "VAG_KWP_NATIVE":
                commands.extend(["1089", "1800FF00"])
            return ProtocolInitPlan(
                protocol_id="ISO_14230_4_KWP_FAST",
                family="KLINE",
                obd_pin=7,
                init_commands=commands,
                teardown_commands=["82", "ATPC"],
                notes="KWP2000 Fast Init com header físico 81 <addr> F1 (suporta sessão nativa VAG 10 89 + 18 00 FF 00).",
            )

        if m in ("RENAULT_KWP_ON_CAN", "KWP_ON_CAN_10C0"):
            return ProtocolInitPlan(
                protocol_id="KWP2000_ON_CAN_10C0",
                family="CAN_11B",
                obd_pin=6,
                init_commands=[
                    "ATE0",
                    "ATL0",
                    "ATS0",
                    "ATH1",
                    "ATSP6",
                    f"ATSH {tx_id}",
                    f"ATCRA {rx_id}",
                    f"ATFCSH {tx_id}",
                    "ATFCSD 300000",
                    "ATFCSM 1",
                    "10C0",
                    "2180",
                    "17FF00",
                ],
                teardown_commands=["ATAR", "ATSH 7DF"],
                notes="KWP2000-on-CAN Renault (Sessão 10 C0 + ID 21 80 + DTCs 17 FF 00) com filtro anti-BUFFER FULL.",
            )

        # Default: Physical CAN 11-bit 500 kbps with strict anti-BUFFER FULL flow control
        return ProtocolInitPlan(
            protocol_id="ISO_15765_4_CAN_11B_500K",
            family="CAN_11B",
            obd_pin=6,
            init_commands=[
                "ATE0",
                "ATL0",
                "ATS0",
                "ATH1",
                "ATSP6",
                f"ATSH {tx_id}",
                f"ATCRA {rx_id}",
                f"ATFCSH {tx_id}",
                "ATFCSD 300000",
                "ATFCSM 1",
            ],
            teardown_commands=["ATAR", "ATSH 7DF"],
            notes="Filtro CAN físico estrito anti-saturação (previne BUFFER FULL em consultas UDS multi-frame).",
        )

    @staticmethod
    def validate_protocol_command_compatibility(protocol_family: str, command: str) -> Tuple[bool, str]:
        """
        Enforces Bus Golden Rules:
        1. Never open ATCM 000 on active CAN buses (causes instant BUFFER FULL).
        2. Never send 11-bit CAN headers (ATSH 7E0, ATSH 7DF, ATCRA 7E8) when operating on K-Line.
        """
        cmd_clean = command.strip().upper()
        if cmd_clean.replace(" ", "") in ("ATCM000", "ATCM00000000"):
            return False, "GOLDEN_RULE_VIOLATION: Proibido abrir máscara 'ATCM 000' em rede CAN ativa (causa BUFFER FULL)."

        if protocol_family.upper() == "KLINE":
            if cmd_clean.startswith("ATCRA") or cmd_clean.startswith("ATFCS"):
                return (
                    False,
                    f"GOLDEN_RULE_VIOLATION: Comando CAN '{command}' é incompatível com barramento K-Line (ATSP 3/4/5).",
                )
            if cmd_clean.startswith("ATSH"):
                arg = cmd_clean[4:].strip().replace(" ", "")
                if arg in ("7DF", "7E0", "7E1", "7E2", "713", "714", "645"):
                    return (
                        False,
                        f"GOLDEN_RULE_VIOLATION: Header CAN de 11 bits '{command}' proibido em K-Line. Use 3 bytes (ex: 68 6A F1, C2 33 F1 ou 81 10 F1).",
                    )
        return True, "OK"

    @staticmethod
    def build_dbscar7_frame(cmd_word: bytes, payload: bytes = b"", counter: int = 1) -> bytes:
        """Builds Launch DBScar VII 55 AA F0 F8 binary packet with XOR seed 0x08 checksum."""
        if len(cmd_word) != 2:
            raise ValueError("DBScar VII command word must be 2 bytes.")
        length_int = 1 + 2 + len(payload)
        length_bytes = length_int.to_bytes(2, "big")
        xor_val = 0x08
        for b in length_bytes:
            xor_val ^= b
        xor_val ^= (counter & 0xFF)
        for b in cmd_word:
            xor_val ^= b
        for b in payload:
            xor_val ^= b
        checksum = xor_val & 0xFF
        return b"\x55\xAA\xF0\xF8" + length_bytes + bytes([counter & 0xFF]) + cmd_word + payload + bytes([checksum])

    @staticmethod
    def decode_obd_pid(pid: str, data_bytes: List[int]) -> Dict[str, Any]:
        """
        Decodes standard OBD-II Mode 01 PIDs and flags critical engineering traps
        (such as the 8-bit 255 kPa saturation ceiling on PID 010B).
        """
        p = pid.strip().upper()
        if not data_bytes:
            return {"pid": p, "value": None, "unit": "", "warning": "NO_DATA"}

        warning: Optional[str] = None
        val: Optional[float] = None
        unit = ""

        if p == "010C" and len(data_bytes) >= 2:
            val = round((data_bytes[0] * 256 + data_bytes[1]) / 4.0, 1)
            unit = "RPM"
        elif p == "010D":
            val = float(data_bytes[0])
            unit = "km/h"
        elif p == "0104":
            val = round(data_bytes[0] * 100.0 / 255.0, 1)
            unit = "%"
        elif p in ("0105", "010F", "0146", "015C"):
            val = float(data_bytes[0] - 40)
            unit = "°C"
        elif p in ("0106", "0107", "0108", "0109"):
            val = round((data_bytes[0] - 128) * 100.0 / 128.0, 2)
            unit = "%"
            if val >= 24.2:
                warning = "FUEL_TRIM_LEAN_SATURATION (+25% ceiling reached)"
        elif p == "010B":
            val = float(data_bytes[0])
            unit = "kPa"
            if data_bytes[0] == 255:
                warning = (
                    "SATURATION_TRAP_8BIT_255KPA: PID 010B atingiu o limite máximo de 1 byte (255 kPa). "
                    "Qualquer overboost > +1.64 bar fica oculto! Consulte PID 0170 (16-bit) e DID UDS 22 20 BD (posição G581 mV)."
                )
        elif p == "0133":
            val = float(data_bytes[0])
            unit = "kPa"
        elif p == "0110" and len(data_bytes) >= 2:
            val = round((data_bytes[0] * 256 + data_bytes[1]) / 100.0, 2)
            unit = "g/s"
        elif p in ("0111", "0149", "014A", "014C"):
            val = round(data_bytes[0] * 100.0 / 255.0, 1)
            unit = "%"
        elif p == "0123" and len(data_bytes) >= 2:
            val = round(((data_bytes[0] * 256 + data_bytes[1]) * 10.0) / 100.0, 1)
            unit = "bar"
        elif p == "0142" and len(data_bytes) >= 2:
            val = round((data_bytes[0] * 256 + data_bytes[1]) / 1000.0, 2)
            unit = "V"
        else:
            val = float(data_bytes[0])
            unit = "raw"

        return {
            "pid": p,
            "value": val,
            "unit": unit,
            "raw_bytes": data_bytes,
            "warning": warning,
        }

    @staticmethod
    def decode_renault_service_interval(block_2111_hex: str, block_2112_hex: str) -> Dict[str, Any]:
        """Decodes Renault X84 Instrument Cluster (743->763) hexadecimal service interval blocks 21 11 and 21 12."""
        b11 = [int(x, 16) for x in block_2111_hex.strip().split() if len(x) == 2]
        b12 = [int(x, 16) for x in block_2112_hex.strip().split() if len(x) == 2]
        configured_km = (b11[0] * 1000) if len(b11) >= 1 else None
        configured_months = b11[1] if len(b11) >= 2 else None
        remaining_km = (b12[0] * 256 + b12[1]) if len(b12) >= 2 else None
        remaining_days = (b12[2] * 256 + b12[3]) if len(b12) >= 4 else None
        return {
            "configured_ceiling_km": configured_km,
            "configured_ceiling_months": configured_months,
            "remaining_km": remaining_km,
            "remaining_days": remaining_days,
            "service_overdue": (remaining_km is not None and remaining_km <= 0)
            or (remaining_days is not None and remaining_days <= 0),
        }

    _BRAND_CATALOG_CACHE: Optional[Dict[str, Any]] = None

    @classmethod
    def _load_brand_catalog(cls) -> Dict[str, Any]:
        if cls._BRAND_CATALOG_CACHE is not None:
            return cls._BRAND_CATALOG_CACHE
        import json
        from pathlib import Path

        catalog_path = Path(__file__).resolve().parents[1] / "data" / "brand_pids_catalog.json"
        if not catalog_path.exists():
            cls._BRAND_CATALOG_CACHE = {"brands": {}}
        else:
            cls._BRAND_CATALOG_CACHE = json.loads(catalog_path.read_text(encoding="utf-8"))
        return cls._BRAND_CATALOG_CACHE

    @staticmethod
    def _infer_year_from_vin(vin: str) -> Optional[int]:
        if len(vin) < 10:
            return None
        code = vin[9].upper()
        vin_year_map = {
            "Y": 2000, "1": 2001, "2": 2002, "3": 2003, "4": 2004,
            "5": 2005, "6": 2006, "7": 2007, "8": 2008, "9": 2009,
            "A": 2010, "B": 2011, "C": 2012, "D": 2013, "E": 2014,
            "F": 2015, "G": 2016, "H": 2017, "J": 2018, "K": 2019,
            "L": 2020, "M": 2021, "N": 2022, "P": 2023, "R": 2024,
            "S": 2025, "T": 2026, "V": 2027, "W": 2028, "X": 2029,
        }
        return vin_year_map.get(code)

    @staticmethod
    def _infer_brand_from_vin(vin: str) -> Optional[str]:
        if len(vin) < 3:
            return None
        wmi = vin[:3].upper()
        wmi_map = {
            "WVW": "vw_audi_porsche", "WV1": "vw_audi_porsche", "WV2": "vw_audi_porsche",
            "9BW": "vw_audi_porsche", "8AW": "vw_audi_porsche", "3VW": "vw_audi_porsche",
            "WAU": "vw_audi_porsche", "WA1": "vw_audi_porsche", "TRU": "vw_audi_porsche",
            "TMB": "vw_audi_porsche", "TMP": "vw_audi_porsche", "VSS": "vw_audi_porsche",
            "WP0": "vw_audi_porsche", "WP1": "vw_audi_porsche",
            "WDB": "mercedes_benz", "WDF": "mercedes_benz", "WDD": "mercedes_benz",
            "W1V": "mercedes_benz", "W1N": "mercedes_benz", "W1K": "mercedes_benz",
            "VSA": "mercedes_benz", "8AC": "mercedes_benz",
            "WBA": "bmw_mini", "WBS": "bmw_mini", "WMW": "bmw_mini", "WBX": "bmw_mini",
            "WF0": "ford", "1FA": "ford", "1FM": "ford", "1FT": "ford",
            "9BF": "ford", "8AF": "ford", "MAJ": "ford",
            "VF1": "renault_dacia", "UU1": "renault_dacia", "93Y": "renault_dacia", "8A1": "renault_dacia",
            "VF3": "psa_stellantis", "VF7": "psa_stellantis", "VR3": "psa_stellantis", "VR7": "psa_stellantis",
            "936": "psa_stellantis", "8AD": "psa_stellantis", "953": "psa_stellantis", "8A7": "psa_stellantis",
            "W0L": "psa_stellantis",
            "ZFA": "fiat_alfa_jeep", "ZAR": "fiat_alfa_jeep", "9BD": "fiat_alfa_jeep",
            "8AP": "fiat_alfa_jeep", "1J4": "fiat_alfa_jeep", "1C4": "fiat_alfa_jeep", "988": "fiat_alfa_jeep",
            "JT1": "toyota_lexus", "JTD": "toyota_lexus", "9BR": "toyota_lexus",
            "8AJ": "toyota_lexus", "4T1": "toyota_lexus", "SB1": "toyota_lexus",
            "KMH": "hyundai_kia", "KM8": "hyundai_kia", "9BH": "hyundai_kia", "TMA": "hyundai_kia",
            "5NP": "hyundai_kia", "KNA": "hyundai_kia", "KND": "hyundai_kia", "KNM": "hyundai_kia", "U5Y": "hyundai_kia",
            "JHM": "asian_other", "JN1": "asian_other", "JMZ": "asian_other", "JA3": "asian_other", "JS1": "asian_other",
            "YV1": "volvo_jlr_gm", "SAL": "volvo_jlr_gm", "SAJ": "volvo_jlr_gm", "1G1": "volvo_jlr_gm", "9BG": "volvo_jlr_gm",
        }
        return wmi_map.get(wmi)

    @classmethod
    def resolve_vehicle_diagnostic_plan(
        cls,
        vehicle_text: str = "",
        brand: str = "",
        year: Optional[int] = None,
        vin: str = "",
    ) -> Dict[str, Any]:
        """
        Interprets vehicle data (brand, model/chassis, year, VIN) FIRST before touching OBD-II/multiplexer:
        1. Identifies brand group & model/era (2000..present).
        2. Locks exact bus & allowed OBD pins (prevents pointless multiplexer switching).
        3. Orders Proprietary OEM communication FIRST, with generic OBD-II strictly as fallback.
        """
        import re

        catalog = cls._load_brand_catalog()
        brands = catalog.get("brands", {})
        blob = f"{brand} {vehicle_text}".strip().lower()

        # 1. Extract year from text or VIN if not explicitly given
        resolved_year = year
        if resolved_year is None and blob:
            m_year = re.search(r"\b(20[0-3][0-9])\b", blob)
            if m_year:
                resolved_year = int(m_year.group(1))
        if resolved_year is None and vin:
            resolved_year = cls._infer_year_from_vin(vin.strip())

        # Chassis/platform heuristics when year is omitted
        if resolved_year is None:
            if any(k in blob for k in ("e46", "e39", "e53", "r50", "mk4", "golf 4", "b5", "w203", "w211", "w901", "w903", "punto 188", "stilo", "clio 2")):
                resolved_year = 2003
            elif any(k in blob for k in ("w910", "mqb", "mk7", "mk8", "g20", "f30", "megane 4", "clio 5", "renegade", "compass")):
                resolved_year = 2018

        # 2. Resolve brand_key from VIN WMI or aliases/model keywords
        brand_key = None
        if vin:
            brand_key = cls._infer_brand_from_vin(vin.strip())

        model_brand_hints = {
            "vw_audi_porsche": ["golf", "polo", "passat", "tiguan", "jetta", "amarok", "taos", "a3", "a4", "a6", "q5", "leon", "ibiza", "octavia", "cayenne", "macan", "911", "mqb", "dcm6.2v", "dq500", "dq200"],
            "mercedes_benz": ["sprinter", "vito", "viano", "w639", "w910", "w906", "w903", "w203", "w204", "w211", "w212", "cla", "gla", "glc", "om651", "om646", "crd3"],
            "bmw_mini": ["bmw", "mini", "e46", "e39", "e53", "e90", "f30", "g20", "ms43", "dme", "dde", "cooper"],
            "ford": ["ford", "focus", "fiesta", "mondeo", "ranger", "transit", "duratorq", "ecosport", "ka", "mustang", "kuga", "ecoboost"],
            "renault_dacia": ["renault", "dacia", "megane", "clio", "scenic", "captur", "kangoo", "trafic", "master", "duster", "sandero", "logan"],
            "psa_stellantis": ["peugeot", "citroen", "citroën", "ds", "opel", "vauxhall", "206", "207", "208", "307", "308", "3008", "partner", "berlingo", "boxer", "jumper", "corsa", "astra", "puretech", "bluehdi"],
            "fiat_alfa_jeep": ["fiat", "alfa", "jeep", "ducato", "punto", "palio", "uno", "argo", "cronos", "toro", "strada", "renegade", "compass", "500", "stilo", "147", "giulietta"],
            "toyota_lexus": ["toyota", "lexus", "corolla", "hilux", "yaris", "rav4", "prius", "camry", "sw4", "auris"],
            "hyundai_kia": ["hyundai", "kia", "genesis", "i30", "tucson", "santa fe", "hb20", "creta", "sportage", "sorento", "ceed", "picanto"],
            "asian_other": ["honda", "nissan", "mazda", "mitsubishi", "suzuki", "civic", "hr-v", "qashqai", "x-trail", "cx-5", "l200", "swift", "vitara"],
            "volvo_jlr_gm": ["volvo", "land rover", "range rover", "l494", "jaguar", "chevrolet", "gm", "xc60", "xc90", "evoque", "onix", "cruze", "s10"],
        }

        if not brand_key and blob:
            if blob in brands:
                brand_key = blob
            else:
                for bkey, binfo in brands.items():
                    if any(re.search(rf"\b{re.escape(a.lower())}\b", blob) for a in binfo.get("aliases", [])):
                        brand_key = bkey
                        break
            if not brand_key:
                for bkey, hints in model_brand_hints.items():
                    if any(h in blob for h in hints):
                        brand_key = bkey
                        break

        if not brand_key or brand_key not in brands:
            return {
                "resolved": False,
                "brand_key": None,
                "brand_name": "Unknown / Generic",
                "year": resolved_year,
                "era_label": "Generic Fallback",
                "primary_bus": "AUTO",
                "allowed_obd_pins": [6, 14, 7],
                "blocked_mux_pins": [1, 2, 3, 8, 9, 10, 11, 12, 13],
                "protocol_priority": ["UDS_10_03", "KWP2000_FAST", "OBD2_FALLBACK"],
                "proprietary_commands": ["10 03", "22 F1 90", "22 F1 87", "19 02 FF"],
                "obd2_fallback_commands": ["09 02", "03", "01 00"],
                "modules": [],
                "pids_dids": [],
                "notes": "Montadora nao identificada no texto/VIN; tentar UDS/KWP proprietario no barramento padrao antes de OBD-2.",
            }

        binfo = brands[brand_key]
        era_profiles = binfo.get("era_profiles", [])
        selected_era = None
        if era_profiles:
            target_year = resolved_year if resolved_year is not None else 2016
            for ep in era_profiles:
                y0, y1 = ep.get("years", [2000, 2030])
                if y0 <= target_year <= y1:
                    selected_era = ep
                    break
            if selected_era is None:
                selected_era = era_profiles[-1]

        primary_bus = selected_era["primary_bus"] if selected_era else "CAN_11B_500K"
        allowed_pins = selected_era["allowed_obd_pins"] if selected_era else [6, 14]
        all_mux_pins = sorted(OBD_PIN_TO_LAUNCH_IO.keys())
        blocked_pins = [p for p in all_mux_pins if p not in allowed_pins and p != 4]

        # Filter modules relevant to the resolved bus (prevents sending CAN IDs on K-Line era or vice-versa)
        is_kline_era = primary_bus.startswith("KLINE")
        filtered_modules = []
        for m in binfo.get("modules", []):
            if is_kline_era:
                if "kline_addr" in m or "kline_pin" in m:
                    filtered_modules.append(m)
            else:
                if "tx" in m and "rx" in m:
                    filtered_modules.append(m)
        if not filtered_modules:
            filtered_modules = binfo.get("modules", [])

        # Filter proprietary PIDs/DIDs relevant to the era
        all_pids = binfo.get("pids_dids", [])
        if is_kline_era:
            era_pids = [p for p in all_pids if p.get("session", "").startswith(("10 89", "10 C0", "KWP", "DS2")) or p.get("cmd", "").startswith(("18", "21", "1A", "17"))]
        else:
            era_pids = [p for p in all_pids if not p.get("session", "").startswith("10 89")]
        if not era_pids:
            era_pids = all_pids

        # Build proprietary-first command sequence
        if primary_bus == "J1850_PWM_SCP":
            prop_cmds = ["ATSH C4 10 F1", "13 FF 00", "22 02 00", "22 11 72", "22 11 65"]
        elif is_kline_era:
            prop_cmds = ["10 89", "1A 90", "1A 9B", "18 00 FF 00"] if brand_key == "vw_audi_porsche" else ["1A 90", "1A 80", "18 00 FF 00", "17 FF 00"]
        elif brand_key == "renault_dacia" and (resolved_year or 2010) <= 2013:
            prop_cmds = ["10 C0", "21 80", "17 FF 00", "10 03", "22 F1 90", "19 02 FF"]
        else:
            prop_cmds = ["10 03", "22 F1 90", "22 F1 87", "19 02 FF"]

        return {
            "resolved": True,
            "brand_key": brand_key,
            "brand_name": binfo.get("display_name", brand_key),
            "year": resolved_year,
            "era_label": selected_era.get("label", "") if selected_era else "",
            "primary_bus": primary_bus,
            "allowed_obd_pins": allowed_pins,
            "blocked_mux_pins": blocked_pins,
            "protocol_priority": selected_era.get("proprietary_priority", ["UDS_10_03", "OBD2_FALLBACK"]) if selected_era else ["UDS_10_03", "OBD2_FALLBACK"],
            "proprietary_commands": prop_cmds,
            "obd2_fallback_commands": ["09 02", "03", "01 00"],
            "modules": filtered_modules,
            "pids_dids": era_pids,
            "notes": selected_era.get("notes", "") if selected_era else "",
            "engineering_notes": binfo.get("engineering_notes", []),
        }

    @classmethod
    def check_vlinker_limitations(
        cls,
        vehicle_plan: Dict[str, Any],
        target_pin: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Enforces exact hardware limits of Vgate vLinker MC+ BLE (ELM327/STN):
        - K-Line transceiver exists ONLY on OBD-II Pin 7 (no K-Line multiplexer).
        - No VAG KWP1281, no Mercedes W639/EDC16 proprietary CDI/DPF KW2000, no J2534 PassThru, no CAN-FD/DoIP.
        Returns whether vLinker is blocked/limited and which adapter to use instead.
        """
        bkey = vehicle_plan.get("brand_key")
        year = vehicle_plan.get("year")
        primary_bus = vehicle_plan.get("primary_bus", "")
        allowed_pins = vehicle_plan.get("allowed_obd_pins", [])
        era_label = vehicle_plan.get("era_label", "")

        warnings: List[str] = []
        blocked = False
        recommended_adapter = None

        # 1. Explicit target_pin outside Pin 7 on K-Line
        if target_pin is not None and target_pin != 7 and primary_bus.startswith("KLINE"):
            blocked = True
            recommended_adapter = "Launch DBScar VII (dbscar7/cli.py --pin {pin}) ou cabo ponte/DS150E".format(pin=target_pin)
            warnings.append(
                f"vLinker MC+ possui transceiver K-Line APENAS no Pino 7 (não multiplexa Pino {target_pin})."
            )

        # 2. K-Line Multiplexed Era (BMW E46 Pin 8, Fiat Pins 1/3/9/12/13, Mercedes W203/W211/W901-904 Pins 9/11/12/13)
        non_pin7_kline = [p for p in allowed_pins if p not in (6, 14, 7, 2, 10)]
        if primary_bus == "KLINE_MUX" and non_pin7_kline:
            warnings.append(
                f"{vehicle_plan.get('brand_name')} ({era_label}): vLinker MC+ lê APENAS módulos no Pino 7 (Motor/Câmbio). "
                f"Módulos nos pinos {non_pin7_kline} (ABS/Airbag/Carroceria) são inacessíveis no vLinker — use Launch DBScar VII (60 1E)."
            )
            recommended_adapter = "Launch DBScar VII (multiplexador físico 60 1E)"

        # 3. Mercedes W639 / Vito / Sprinter pre-2010 EDC16 proprietary CDI/DPF limitation
        if bkey == "mercedes_benz" and year is not None and year <= 2009:
            warnings.append(
                "Mercedes W639 / Vito / Sprinter (<=2009): vLinker MC+ lê apenas OBD-II genérico (7E0->7E8) e módulo 784->785; "
                "NÃO acessa leitura proprietária CDI/DPF (mbar/fuligem/regeneração). Não desperdice varredura — use Launch DBScar VII (ou SM2 Pro/Xentry)."
            )
            recommended_adapter = "Launch DBScar VII (dbscar7/cli.py) ou SM2 Pro / Xentry J2534"

        # 4. VAG 2000-2004 KWP1281 legacy modules
        if bkey == "vw_audi_porsche" and year is not None and year <= 2004:
            warnings.append(
                "VAG 2000-2004: vLinker MC+ suporta apenas KWP2000 (ATSP4/5) no Pino 7; módulos legados em KWP1281 exigem Launch DBScar VII (60 09) ou cabo KKL/VCDS."
            )
            if not recommended_adapter:
                recommended_adapter = "Launch DBScar VII (60 09 KWP1281)"

        # 5. CAN-FD / DoIP modern vehicles (2021+)
        if year is not None and year >= 2021 and bkey in ("vw_audi_porsche", "bmw_mini", "mercedes_benz", "volvo_jlr_gm"):
            warnings.append(
                "Veículo 2021+: vLinker MC+ não suporta CAN-FD nem DoIP Ethernet; se módulos mais novos não responderem em CAN 500k, use Launch DBScar VII (CAN-FD) ou interface DoIP/J2534."
            )

        return {
            "vlinker_supported": not blocked,
            "blocked": blocked,
            "partial_coverage": bool(warnings) and not blocked,
            "warnings": warnings,
            "recommended_adapter": recommended_adapter,
        }

    @classmethod
    def recommend_adapter(
        cls,
        vehicle_plan: Dict[str, Any],
        target_pin: Optional[int] = None,
        needs_flight_recorder: bool = False,
    ) -> Dict[str, Any]:
        """
        Compares BOTH workshop adapters (Vgate vLinker MC+ BLE vs Launch DBScar VII)
        against the resolved vehicle plan to pick the fastest capable adapter immediately.
        """
        vlim = cls.check_vlinker_limitations(vehicle_plan, target_pin=target_pin)
        bkey = vehicle_plan.get("brand_key")
        year = vehicle_plan.get("year")
        primary_bus = vehicle_plan.get("primary_bus", "")

        dbscar7_limitations = [
            "Exige 12V no conector OBD-II (warm-handoff) para sair do standby cold-boot (21 01 -> 0x00 / 67 04).",
            "Não é interface J2534 PassThru (para Xentry/ODIS nativo) nem DoIP Ethernet.",
        ]

        # Decide primary winner
        if vlim["blocked"] or (bkey == "mercedes_benz" and year is not None and year <= 2009):
            primary = "DBSCAR7"
            reason = "Exige multiplexação física de pinos (60 1E) ou protocolo proprietário Mercedes/KWP1281 não suportado pelo vLinker MC+."
        elif primary_bus == "KLINE_MUX" and not needs_flight_recorder:
            primary = "DBSCAR7"
            reason = "Veículo com K-Line multiplexada: DBScar VII acessa todos os módulos (Pino 7 + pinos extras); vLinker MC+ fica restrito ao Pino 7."
        elif bkey == "vw_audi_porsche" and year is not None and year <= 2004:
            primary = "DBSCAR7"
            reason = "VAG 2000-2004 usa KWP1281 em vários módulos; DBScar VII (60 09) cobre tudo, enquanto vLinker MC+ só lê KWP2000 no Pino 7."
        elif year is not None and year >= 2021 and bkey in ("vw_audi_porsche", "bmw_mini", "mercedes_benz", "volvo_jlr_gm"):
            primary = "DBSCAR7"
            reason = "Veículo 2021+ pode exigir CAN-FD (suportado pelo DBScar VII, não pelo vLinker MC+); testar vLinker primeiro apenas se for CAN 500k padrão."
        else:
            primary = "VLINKER_MC"
            reason = (
                "CAN UDS / KWP-on-CAN / Ford SCP (J1850 PWM) / K-Line Pino 7: "
                "vLinker MC+ BLE é mais rápido para handshake, varredura multi-módulo e gravação de voo em movimento."
            )

        return {
            "primary_adapter": primary,
            "reason": reason,
            "vlinker_mc": {
                "capable": not vlim["blocked"],
                "partial": vlim["partial_coverage"],
                "best_for": [
                    "CAN 11/29-bit UDS e KWP-on-CAN (2006+)",
                    "Ford SCP J1850 PWM (ATSP1 C4 10 F1) e MS-CAN (3/11)",
                    "GM SW-CAN (Pino 1) e K-Line Pino 7 (ISO9141/KWP2000)",
                    "Gravação de voo BLE em movimento (flight_recorder_3min.py)",
                ],
                "limitations": vlim["warnings"] or [
                    "K-Line apenas no Pino 7 (sem mux)",
                    "Sem KWP1281, sem Mercedes W639 CDI/DPF, sem CAN-FD/DoIP/J2534",
                ],
            },
            "dbscar7": {
                "capable": True,
                "best_for": [
                    "K-Line multiplexada (BMW Pino 8, Fiat 1/3/9/12/13, Mercedes 7/8/9/11/12/13)",
                    "Mercedes W639 / Vito / Sprinter (<=2009) CDI/DPF",
                    "VAG KWP1281 legado (2000-2004) e CAN-FD (2021+)",
                ],
                "limitations": dbscar7_limitations,
            },
        }


protocol_engine = ProtocolEngine()

