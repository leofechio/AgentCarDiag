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


protocol_engine = ProtocolEngine()
