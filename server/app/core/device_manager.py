"""
device_manager.py — Unified Device Manager, Capability Verifier & ECU Safety Guard
AgentCarDiag Core Engineering Platform (Etapas 2, 3 & 6)
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
import logging
from typing import Any, Dict, List, Optional, Set, Tuple

logger = logging.getLogger("cardiag.core.device_manager")


# Prohibited or restricted operations without explicit authorization (Mission Safety Limits)
RESTRICTED_UDS_SIDS: Dict[str, str] = {
    "04": "OBD_CLEAR_DTC",
    "14": "UDS_CLEAR_DIAGNOSTIC_INFORMATION",
    "1804": "KWP_CLEAR_DIAGNOSTIC_INFORMATION",
    "27": "UDS_SECURITY_ACCESS_SEED_KEY",
    "28": "UDS_COMMUNICATION_CONTROL",
    "2E": "UDS_WRITE_DATA_BY_IDENTIFIER",
    "2F": "UDS_INPUT_OUTPUT_CONTROL_BY_IDENTIFIER",
    "31": "UDS_ROUTINE_CONTROL",
    "34": "UDS_REQUEST_DOWNLOAD",
    "35": "UDS_REQUEST_UPLOAD",
    "36": "UDS_TRANSFER_DATA",
    "37": "UDS_REQUEST_TRANSFER_EXIT",
    "3B": "KWP_WRITE_DATA_BY_LOCAL_IDENTIFIER",
    "3D": "UDS_WRITE_MEMORY_BY_ADDRESS",
}


@dataclass
class HardwareCapabilityProfile:
    device_family: str
    model_name: str
    transports: List[str]
    supported_protocols: List[str]
    native_kline_pins: List[int]
    multiplexed_kline_pins: List[int]
    can_pins: List[int]
    has_internal_pin_matrix: bool
    supports_analog_oscilloscope: bool
    analog_channels: int
    max_sample_rate_hz: int
    notes: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# Verified hardware capability catalog — never assume capabilities without physical evidence
VERIFIED_CAPABILITY_PROFILES: Dict[str, HardwareCapabilityProfile] = {
    "vlinker_mc_plus": HardwareCapabilityProfile(
        device_family="vlinker_mc_plus",
        model_name="Vgate vLinker MC+ (BLE 4.0+ / STN1151 v4.3.2)",
        transports=["BLE_GATT", "BT_RFCOMM"],
        supported_protocols=[
            "ISO_15765_4_CAN_11B_500K",
            "ISO_15765_4_CAN_29B_500K",
            "ISO_15765_4_CAN_11B_250K",
            "ISO_15765_4_CAN_29B_250K",
            "ISO_14230_4_KWP_FAST",
            "ISO_14230_4_KWP_5BAUD",
            "ISO_9141_2_5BAUD",
            "SAE_J1850_PWM",
            "SAE_J1850_VPW",
            "SW_CAN_GMLAN_PIN1",
            "MS_CAN_FORD_PIN3_11",
        ],
        native_kline_pins=[7],
        multiplexed_kline_pins=[],  # CRITICAL: Transceiver K-Line operates ONLY on Pin 7!
        can_pins=[6, 14, 3, 11, 1],
        has_internal_pin_matrix=False,
        supports_analog_oscilloscope=False,
        analog_channels=0,
        max_sample_rate_hz=0,
        notes=(
            "Transceiver K-Line ISO 9141/KWP2000 opera EXCLUSIVAMENTE no Pino 7 (com Pino 15 para pulso L-Line). "
            "Pino 1 é SW-CAN e Pinos 3/11 são MS-CAN. Para K-Line nos pinos 1, 3, 8, 9, 11, 12, 13 exige Launch DBScar VII ou cabo adaptador físico."
        ),
    ),
    "launch_dbscar_vii": HardwareCapabilityProfile(
        device_family="launch_dbscar_vii",
        model_name="Launch DBScar VII VCI Multiplexada (FW V20.61)",
        transports=["USB_CDC_SERIAL", "BLE_ISSC_UART"],
        supported_protocols=[
            "LAUNCH_55AA_BINARY",
            "ISO_15765_4_CAN_11B_500K",
            "ISO_15765_4_CAN_29B_500K",
            "CAN_FD",
            "ISO_14230_4_KWP_5BAUD",
            "ISO_14230_4_KWP_FAST",
            "ISO_9141_2_5BAUD",
            "VAG_KWP1281",
            "VAG_KWP2000",
        ],
        native_kline_pins=[7],
        multiplexed_kline_pins=[1, 2, 3, 7, 8, 9, 10, 11, 12, 13, 15],
        can_pins=[6, 14, 3, 11, 1],
        has_internal_pin_matrix=True,
        supports_analog_oscilloscope=False,
        analog_channels=0,
        max_sample_rate_hz=0,
        notes=(
            "Possui matriz interna de comutação física (Opcode 60 1E SelectMultiIoLine) capaz de rotear K-Line "
            "para qualquer pino do conector OBD-II (Pinos 1, 3, 7, 8, 9, 11, 12, 13) e ler tensão do Pino 16 (Opcode 40 01)."
        ),
    ),
    "hantek_1008c": HardwareCapabilityProfile(
        device_family="hantek_1008c",
        model_name="Hantek 1008C 8-Channel Automotive Oscilloscope (USB 0783:5725)",
        transports=["USB_BULK_LIBUSB"],
        supported_protocols=["HANTEK_1008C_RAW_ADC_BURST", "HANTEK_1008C_ROLL_STREAM"],
        native_kline_pins=[],
        multiplexed_kline_pins=[],
        can_pins=[],
        has_internal_pin_matrix=False,
        supports_analog_oscilloscope=True,
        analog_channels=8,
        max_sample_rate_hz=400_000,
        notes=(
            "Osciloscópio físico de 8 canais com escalas 0.02, 0.125 e 1.0 V/div, ganho calibrado 0.010179 V/count "
            "e operação dual (Mini-Tela Ao Vivo via hantek_live_server.py ou liberação USB para Scope.exe)."
        ),
    ),
    "esp32s3_scanner": HardwareCapabilityProfile(
        device_family="esp32s3_scanner",
        model_name="ESP32-S3 AgentCar Scanner (TWAI CAN + L9637D K-Line + CD4051 MUX)",
        transports=["WEBSOCKET_ESP32", "USB_CDC_JTAG"],
        supported_protocols=[
            "ISO_15765_4_CAN_11B_500K",
            "ISO_14230_4_KWP_FAST",
            "ISO_9141_2_5BAUD",
        ],
        native_kline_pins=[7],
        multiplexed_kline_pins=[1, 3, 7, 8, 9, 12, 13],
        can_pins=[6, 14],
        has_internal_pin_matrix=True,
        supports_analog_oscilloscope=False,
        analog_channels=0,
        max_sample_rate_hz=0,
        notes="Hardware ESP32-S3 com transceiver CAN SN65HVD230 (GPIO 4/5), K-Line L9637D (GPIO 16/17) e MUX CD4051 (GPIO 18/19/21/22).",
    ),
    "esp32s3_oscilloscope": HardwareCapabilityProfile(
        device_family="esp32s3_oscilloscope",
        model_name="ESP32-S3 AgentCar Dual-Channel Edge Oscilloscope (o2001)",
        transports=["WEBSOCKET_ESP32"],
        supported_protocols=["ESP32_ADC_BURST_JSON"],
        native_kline_pins=[],
        multiplexed_kline_pins=[],
        can_pins=[],
        has_internal_pin_matrix=False,
        supports_analog_oscilloscope=True,
        analog_channels=2,
        max_sample_rate_hz=20_000,
        notes="Osciloscópio embarcado Wi-Fi WebSocket de 2 canais para telemetria rápida.",
    ),
}


class SafetyPolicyGuard:
    """
    Enforces the strict operational safety boundaries of the mission:
    - No ECU memory writing / flashing without explicit authorization.
    - No module coding / programming without explicit authorization.
    - No DTC clearing or active actuator tests without explicit authorization.
    """

    @staticmethod
    def validate_command_safety(
        raw_command: str,
        explicit_authorization_token: Optional[str] = None,
        authorized_scope: Optional[Set[str]] = None,
    ) -> Tuple[bool, str]:
        cleaned = raw_command.strip().upper().replace(" ", "")
        if not cleaned:
            return False, "EMPTY_COMMAND"

        # Allow standard AT configuration commands and read-only OBD/UDS/KWP services
        if cleaned.startswith("AT") or cleaned.startswith("ST"):
            return True, "ALLOWED_AT_CONFIG"

        # Check restricted services
        for prefix, operation_name in RESTRICTED_UDS_SIDS.items():
            if cleaned.startswith(prefix):
                # Exception: 18 00 FF 00 is VAG KWP2000 read DTCs by status, whereas 18 04 / 14 / 04 clear DTCs
                if prefix == "04" and cleaned != "04":
                    continue
                if explicit_authorization_token and authorized_scope and (
                    operation_name in authorized_scope or "ALL_WRITE_OPERATIONS" in authorized_scope
                ):
                    logger.warning(
                        f"[SafetyGuard] Authorized execution of restricted command '{raw_command}' ({operation_name})"
                    )
                    return True, f"AUTHORIZED_{operation_name}"
                return (
                    False,
                    f"BLOCKED_BY_SAFETY_POLICY: Operação '{operation_name}' ({raw_command}) exige autorização específica do operador.",
                )

        return True, "ALLOWED_READ_ONLY_DIAGNOSTIC"


class DeviceManager:
    """
    Centralized manager for all diagnostic hardware interfaces with capability verification,
    pin routing validation, and device isolation.
    """

    def __init__(self) -> None:
        self._registered_devices: Dict[str, Dict[str, Any]] = {}
        self._init_default_catalog()

    def _init_default_catalog(self) -> None:
        now = datetime.now(timezone.utc).isoformat()
        defaults = [
            {
                "device_id": "vlinker_mc_plus_ble",
                "family": "vlinker_mc_plus",
                "identifier": "BLE:vLinker-MC-Plus (config: vlinker_bluetooth_config.json)",
                "transport": "BLE_GATT",
                "status": "STANDBY",
                "active_protocol": None,
                "active_pin": 7,
                "last_seen": now,
            },
            {
                "device_id": "launch_dbscar_vii_vci",
                "family": "launch_dbscar_vii",
                "identifier": "USB:VID_03EB&PID_2404 / BLE:DBScar-VII-VCI",
                "transport": "USB_CDC_SERIAL",
                "status": "STANDBY",
                "active_protocol": None,
                "active_pin": 7,
                "last_seen": now,
            },
            {
                "device_id": "hantek_1008c_scope",
                "family": "hantek_1008c",
                "identifier": "USB:0783:5725",
                "transport": "USB_BULK_LIBUSB",
                "status": "STANDBY",
                "active_protocol": "HANTEK_1008C_RAW_ADC_BURST",
                "active_pin": None,
                "last_seen": now,
            },
            {
                "device_id": "s2001",
                "family": "esp32s3_scanner",
                "identifier": "ESP32-S3-SCANNER-s2001",
                "transport": "WEBSOCKET_ESP32",
                "status": "STANDBY",
                "active_protocol": "ISO_15765_4_CAN_11B_500K",
                "active_pin": 7,
                "last_seen": now,
            },
            {
                "device_id": "o2001",
                "family": "esp32s3_oscilloscope",
                "identifier": "ESP32-S3-SCOPE-o2001",
                "transport": "WEBSOCKET_ESP32",
                "status": "STANDBY",
                "active_protocol": "ESP32_ADC_BURST_JSON",
                "active_pin": None,
                "last_seen": now,
            },
        ]
        for dev in defaults:
            profile = VERIFIED_CAPABILITY_PROFILES[dev["family"]]
            dev["capabilities"] = profile.to_dict()
            self._registered_devices[dev["device_id"]] = dev

    def verify_pin_and_protocol_capability(
        self,
        device_family: str,
        protocol: str,
        obd_pin: int = 7,
    ) -> Dict[str, Any]:
        """
        Deterministically verifies if a hardware family can physically talk a protocol on a specific OBD-II pin.
        Never presumes non-Pin-7 K-Line capability on vLinker MC+ without multiplexer evidence!
        """
        profile = VERIFIED_CAPABILITY_PROFILES.get(device_family)
        if not profile:
            return {
                "supported": False,
                "reason": f"Família de hardware '{device_family}' desconhecida.",
                "recommended_device": "launch_dbscar_vii",
            }

        is_kline = any(k in protocol.upper() for k in ("KLINE", "KWP", "9141", "14230", "DS2"))
        if is_kline and obd_pin != 7:
            if obd_pin not in profile.multiplexed_kline_pins:
                return {
                    "supported": False,
                    "device_family": device_family,
                    "obd_pin": obd_pin,
                    "protocol": protocol,
                    "reason": (
                        f"O equipamento '{profile.model_name}' possui transceiver K-Line nativo APENAS nos pinos "
                        f"{profile.native_kline_pins}. O Pino {obd_pin} exige comutação física via matriz de relés "
                        "(Launch DBScar VII Opcode 60 1E) ou cabo adaptador externo para o Pino 7."
                    ),
                    "recommended_device": "launch_dbscar_vii",
                    "dbscar_opcode_suggestion": f"60 1E (SelectMultiIoLine Pino {obd_pin})",
                }

        return {
            "supported": True,
            "device_family": device_family,
            "obd_pin": obd_pin,
            "protocol": protocol,
            "has_internal_pin_matrix": profile.has_internal_pin_matrix,
            "notes": profile.notes,
        }

    def update_device_state(
        self,
        device_id: str,
        status: Optional[str] = None,
        active_protocol: Optional[str] = None,
        active_pin: Optional[int] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        clean_id = device_id.strip()
        now = datetime.now(timezone.utc).isoformat()
        if clean_id not in self._registered_devices:
            family = "esp32s3_scanner"
            if "osc" in clean_id.lower() or clean_id.lower().startswith("o"):
                family = "esp32s3_oscilloscope"
            elif "vlinker" in clean_id.lower():
                family = "vlinker_mc_plus"
            elif "dbscar" in clean_id.lower():
                family = "launch_dbscar_vii"
            elif "hantek" in clean_id.lower():
                family = "hantek_1008c"
            profile = VERIFIED_CAPABILITY_PROFILES[family]
            self._registered_devices[clean_id] = {
                "device_id": clean_id,
                "family": family,
                "identifier": clean_id,
                "transport": profile.transports[0],
                "status": status or "ONLINE",
                "active_protocol": active_protocol,
                "active_pin": active_pin or 7,
                "last_seen": now,
                "capabilities": profile.to_dict(),
            }
        entry = self._registered_devices[clean_id]
        if status is not None:
            entry["status"] = status
        if active_protocol is not None:
            entry["active_protocol"] = active_protocol
        if active_pin is not None:
            entry["active_pin"] = active_pin
        if metadata:
            entry.setdefault("metadata", {}).update(metadata)
        entry["last_seen"] = now
        return entry

    def list_devices(self) -> List[Dict[str, Any]]:
        return list(self._registered_devices.values())

    def get_device(self, device_id: str) -> Optional[Dict[str, Any]]:
        return self._registered_devices.get(device_id)


device_manager = DeviceManager()
safety_guard = SafetyPolicyGuard()
