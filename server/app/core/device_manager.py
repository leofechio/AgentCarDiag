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
    "11": "UDS_ECU_RESET",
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
    "85": "UDS_CONTROL_DTC_SETTING",
    "A5": "UDS_LINK_CONTROL",
}

# Safe AT/ST commands for ELM327/STN1151 configuration (never blind-allow arbitrary AT/ST!)
SAFE_AT_PREFIXES: Tuple[str, ...] = (
    "ATZ", "ATE0", "ATE1", "ATL0", "ATL1", "ATS0", "ATS1", "ATH0", "ATH1",
    "ATDP", "ATDPN", "ATRV", "ATI", "ATKW", "ATAL", "ATNL", "ATAR", "ATPC",
    "ATFI", "ATSI", "ATSP", "ATSH", "ATCRA", "ATFCSH", "ATFCSD", "ATFCSM",
    "ATIIA", "ATWM", "ATSW", "ATTA", "ATST", "ATCAF", "ATCFC", "ATD",
    "STDI", "STIX", "STSN", "STMFR", "STPRS",
)

RESTRICTED_AT_PREFIXES: Dict[str, str] = {
    "ATPP": "ADAPTER_EEPROM_PROGRAMMING",
    "ATBRD": "ADAPTER_BAUDRATE_CHANGE",
    "STBR": "ADAPTER_BAUDRATE_CHANGE",
    "STSL": "ADAPTER_SLEEP_STATE_CHANGE",
    "STSBR": "ADAPTER_BAUDRATE_CHANGE",
}

SAFE_READ_ONLY_SIDS: Set[str] = {
    "01", "02", "03", "07", "09", "0A",
    "17", "18", "19", "1A", "21", "22", "23", "3E", "81", "82",
}


@dataclass
class SafetyDecision:
    allowed: bool
    classification: str  # READ_ONLY | BUS_CONFIG_SAFE | SESSION_SAFE | BUS_CONFIG_RESTRICTED | DESTRUCTIVE_OR_STATE_CHANGING
    potential_effect: str
    reason: str
    protocol: str = "AUTO"
    module_id: str = ""
    context: str = "DIAGNOSTIC_READ"
    requires_authorization: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class HardwareCapabilityProfile:
    device_family: str
    model_name: str
    transports: List[str]
    supported_protocols: List[str]
    buses: List[str]
    native_kline_pins: List[int]
    multiplexed_kline_pins: List[int]
    can_pins: List[int]
    has_internal_pin_matrix: bool
    supported_services: List[str]
    limitations: List[str]
    firmware: str
    validation_status: str  # VALIDATED_VEHICLE | VALIDATED_BENCH | EXPERIMENTAL | THEORETICAL
    validated_capabilities: List[str]
    theoretical_capabilities: List[str]
    supports_analog_oscilloscope: bool
    analog_channels: int
    max_sample_rate_hz: int
    notes: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# Verified hardware capability catalog — strictly separates validated vs theoretical capabilities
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
        buses=["CAN_HS_6_14", "MS_CAN_3_11", "SW_CAN_1", "KLINE_PIN7", "L_LINE_PIN15", "J1850_2_10"],
        native_kline_pins=[7],
        multiplexed_kline_pins=[],  # CRITICAL: Transceiver K-Line operates ONLY on Pin 7!
        can_pins=[6, 14, 3, 11, 1],
        has_internal_pin_matrix=False,
        supported_services=["OBD2_01_0A", "UDS_10_19_22", "KWP2000_10_17_18_1A_21", "ISO9141_2"],
        limitations=[
            "K-Line opera EXCLUSIVAMENTE no Pino 7 (sem multiplexador K-Line para pinos 1/3/8/9/11/12/13)",
            "Sem suporte a VAG KWP1281",
            "Sem suporte a Mercedes W639/EDC16 CDI/DPF proprietário (<=2009)",
            "Sem suporte a CAN-FD, DoIP Ethernet ou J2534 PassThru",
        ],
        firmware="STN1151 v4.3.2 / ELM327 v2.2",
        validation_status="VALIDATED_VEHICLE",
        validated_capabilities=[
            "CAN 11-bit UDS (VW/Audi/Porsche, Mercedes W910, Renault 10 C0, Ford)",
            "K-Line Pino 7 (ISO 9141-2, KWP 5-Baud, KWP Fast)",
            "Flight Recorder BLE em movimento",
        ],
        theoretical_capabilities=["SW-CAN Pino 1 GMLAN", "MS-CAN Pinos 3/11 Ford", "SAE J1850 PWM/VPW"],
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
        transports=["USB_CDC_SERIAL", "BLE_ISSC_UART", "BT_RFCOMM_CH1"],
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
        buses=["CAN_HS_6_14", "CAN_FD", "KLINE_MUX_ANY_PIN", "L_LINE"],
        native_kline_pins=[7],
        multiplexed_kline_pins=[1, 2, 3, 7, 8, 9, 10, 11, 12, 13, 15],
        can_pins=[6, 14, 3, 11, 1],
        has_internal_pin_matrix=True,
        supported_services=["LAUNCH_55AA_185_OPCODES", "OBD2_01_0A", "UDS_10_19_22", "KWP2000", "KWP1281_6009"],
        limitations=[
            "Cold-boot standby (21 01 -> 0x00 / 67 04) exige alimentação 12V OBD-II (warm-handoff)",
            "Não é interface J2534 PassThru nem DoIP Ethernet",
            "Modo firmware 21 05 (0x002A vs 0x002D) em validação para alguns pacotes OEM",
        ],
        firmware="FW V20.61 (55 AA F0 F8)",
        validation_status="VALIDATED_BENCH",
        validated_capabilities=[
            "USB CDC (03EB:2404) & RFCOMM Ch1 handshake/tensão (40 01)",
            "Matriz de pinos 60 1E (OBD_PIN_TO_LAUNCH_IO)",
            "Detecção modo 21 05 (0x002A vs 0x002D)",
        ],
        theoretical_capabilities=["CAN-FD multi-frame completo", "KWP1281 (60 09) em bancada/veículo"],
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
        buses=["ANALOG_8CH_DIFF_SINGLE_ENDED"],
        native_kline_pins=[],
        multiplexed_kline_pins=[],
        can_pins=[],
        has_internal_pin_matrix=False,
        supported_services=["ADC_ROLL_400KHZ", "CALIBRATED_3SCALE_GAIN"],
        limitations=[
            "Apenas medição física (não transmite comandos OBD/CAN)",
            "Disputa porta USB 0783:5725 com Scope.exe no Windows",
            "Escalas calibradas limitadas a 0.02, 0.125 e 1.0 V/div",
        ],
        firmware="STM32 + FPGA (YDJ-2088)",
        validation_status="VALIDATED_VEHICLE",
        validated_capabilities=[
            "Streaming USB 400 kHz via hantek_live_server.py",
            "Provas físicas CKP/CMP, HPFP PWM, Injetores, Ripple Alternador",
        ],
        theoretical_capabilities=["Captura sincronizada automática 8 canais simultâneos com trigger hardware"],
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
        buses=["CAN_TWAI_GPIO4_5", "KLINE_L9637D_GPIO16_17", "MUX_CD4051_GPIO18_19_21_22"],
        native_kline_pins=[7],
        multiplexed_kline_pins=[1, 3, 7, 8, 9, 12, 13],
        can_pins=[6, 14],
        has_internal_pin_matrix=True,
        supported_services=["OBD2_PID_POLL", "CAN_SNIFFER_TWAI", "KLINE_MUX_CD4051"],
        limitations=[
            "CAN apenas 11-bit/29-bit clássico (sem CAN-FD)",
            "Depende de conexão WebSocket ativa com o servidor FastAPI",
        ],
        firmware="AgentCar_Scanner.ino (ESP32-S3)",
        validation_status="VALIDATED_BENCH",
        validated_capabilities=["TWAI CAN 500 kbps", "WebSocket Gateway s2001", "Live stream OBD-II"],
        theoretical_capabilities=["K-Line L9637D + CD4051 MUX completo em todos os pinos em veículo"],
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
        buses=["ANALOG_2CH_ESP32_ADC"],
        native_kline_pins=[],
        multiplexed_kline_pins=[],
        can_pins=[],
        has_internal_pin_matrix=False,
        supported_services=["ADC_BURST_20KHZ"],
        limitations=["Taxa máxima 20 kHz (inadequado para CAN 500 kbps)", "Apenas 2 canais"],
        firmware="AgentCar_Oscilloscope.ino (o2001)",
        validation_status="EXPERIMENTAL",
        validated_capabilities=["Burst JSON via WebSocket o2001"],
        theoretical_capabilities=["Uso em bancada para sinais lentos (< 2 kHz)"],
        supports_analog_oscilloscope=True,
        analog_channels=2,
        max_sample_rate_hz=20_000,
        notes="Osciloscópio embarcado Wi-Fi WebSocket de 2 canais para telemetria rápida.",
    ),
}


class SafetyPolicyGuard:
    """
    Contextualized Safety Policy Guard:
    - Never blindly trusts AT/ST prefixes (blocks ATCM 000 bus saturation and ATPP EEPROM writes).
    - Classifies operations by protocol, service SID, module, context, and potential effect.
    - Preserves full autonomy for read-only diagnostic investigation while requiring explicit
      authorization token + scope for destructive, coding, programming, or active actuator operations.
    """

    @classmethod
    def evaluate_command(
        cls,
        raw_command: str,
        protocol: str = "AUTO",
        module_id: str = "",
        context: str = "DIAGNOSTIC_READ",
        explicit_authorization_token: Optional[str] = None,
        authorized_scope: Optional[Set[str]] = None,
    ) -> SafetyDecision:
        raw_upper = raw_command.strip().upper()
        cleaned = raw_upper.replace(" ", "")
        if not cleaned:
            return SafetyDecision(
                allowed=False,
                classification="INVALID",
                potential_effect="NONE",
                reason="EMPTY_COMMAND",
                protocol=protocol,
                module_id=module_id,
                context=context,
            )

        # 1. Contextualized AT / ST adapter commands (NO blind prefix allowance!)
        if cleaned.startswith("AT") or cleaned.startswith("ST"):
            if cleaned in ("ATCM000", "ATCM00000000"):
                return SafetyDecision(
                    allowed=False,
                    classification="BUS_CONFIG_RESTRICTED",
                    potential_effect="CAN_BUFFER_FULL_SATURATION",
                    reason="BLOCKED_BY_SAFETY_POLICY: 'ATCM 000' abre filtro CAN causando BUFFER FULL e perda de frames.",
                    protocol=protocol,
                    module_id=module_id,
                    context=context,
                    requires_authorization=True,
                )
            for prefix, op_name in RESTRICTED_AT_PREFIXES.items():
                if cleaned.startswith(prefix):
                    if explicit_authorization_token and authorized_scope and (
                        op_name in authorized_scope or "ALL_WRITE_OPERATIONS" in authorized_scope
                    ):
                        return SafetyDecision(
                            allowed=True,
                            classification="BUS_CONFIG_RESTRICTED",
                            potential_effect=op_name,
                            reason=f"AUTHORIZED_{op_name}",
                            protocol=protocol,
                            module_id=module_id,
                            context=context,
                            requires_authorization=True,
                        )
                    return SafetyDecision(
                        allowed=False,
                        classification="BUS_CONFIG_RESTRICTED",
                        potential_effect=op_name,
                        reason=f"BLOCKED_BY_SAFETY_POLICY: Comando de adaptador '{raw_command}' ({op_name}) altera estado/EEPROM do VCI e exige autorização.",
                        protocol=protocol,
                        module_id=module_id,
                        context=context,
                        requires_authorization=True,
                    )
            if cleaned.startswith(SAFE_AT_PREFIXES):
                if cleaned == "ATZ" and context.upper() in ("ACTIVE_FLASHING", "CRITICAL_ACTUATOR_TEST"):
                    return SafetyDecision(
                        allowed=False,
                        classification="BUS_CONFIG_RESTRICTED",
                        potential_effect="ADAPTER_RESET_MID_CRITICAL_SESSION",
                        reason=f"BLOCKED_BY_SAFETY_POLICY: 'ATZ' proibido no contexto '{context}'.",
                        protocol=protocol,
                        module_id=module_id,
                        context=context,
                        requires_authorization=True,
                    )
                return SafetyDecision(
                    allowed=True,
                    classification="BUS_CONFIG_SAFE",
                    potential_effect="ADAPTER_CONFIG_OR_STATUS",
                    reason="ALLOWED_AT_CONFIG",
                    protocol=protocol,
                    module_id=module_id,
                    context=context,
                )
            return SafetyDecision(
                allowed=False,
                classification="BUS_CONFIG_RESTRICTED",
                potential_effect="UNCLASSIFIED_AT_ST_COMMAND",
                reason=f"BLOCKED_BY_SAFETY_POLICY: Comando AT/ST não classificado '{raw_command}' requer autorização explícita.",
                protocol=protocol,
                module_id=module_id,
                context=context,
                requires_authorization=True,
            )

        # 2. UDS Diagnostic Session Control (0x10): 10 02 Programming Session is RESTRICTED!
        if cleaned.startswith("10") and len(cleaned) >= 4:
            subfunc = cleaned[2:4]
            if subfunc == "02":
                op_name = "UDS_PROGRAMMING_SESSION_1002"
                if explicit_authorization_token and authorized_scope and (
                    op_name in authorized_scope or "ALL_WRITE_OPERATIONS" in authorized_scope
                ):
                    return SafetyDecision(
                        allowed=True,
                        classification="DESTRUCTIVE_OR_STATE_CHANGING",
                        potential_effect=op_name,
                        reason=f"AUTHORIZED_{op_name}",
                        protocol=protocol,
                        module_id=module_id,
                        context=context,
                        requires_authorization=True,
                    )
                return SafetyDecision(
                    allowed=False,
                    classification="DESTRUCTIVE_OR_STATE_CHANGING",
                    potential_effect=op_name,
                    reason="BLOCKED_BY_SAFETY_POLICY: Sessão de programação UDS (10 02) exige autorização explícita.",
                    protocol=protocol,
                    module_id=module_id,
                    context=context,
                    requires_authorization=True,
                )
            return SafetyDecision(
                allowed=True,
                classification="SESSION_SAFE",
                potential_effect=f"DIAGNOSTIC_SESSION_{subfunc}",
                reason="ALLOWED_DIAGNOSTIC_SESSION",
                protocol=protocol,
                module_id=module_id,
                context=context,
            )

        # 3. Restricted / State-Changing / Destructive OBD, UDS, KWP SIDs
        for prefix, operation_name in RESTRICTED_UDS_SIDS.items():
            if cleaned.startswith(prefix):
                if prefix == "04" and cleaned != "04":
                    continue
                if explicit_authorization_token and authorized_scope and (
                    operation_name in authorized_scope or "ALL_WRITE_OPERATIONS" in authorized_scope
                ):
                    logger.warning(
                        f"[SafetyGuard] Authorized execution of restricted command '{raw_command}' ({operation_name}) [proto={protocol}, mod={module_id}]"
                    )
                    return SafetyDecision(
                        allowed=True,
                        classification="DESTRUCTIVE_OR_STATE_CHANGING",
                        potential_effect=operation_name,
                        reason=f"AUTHORIZED_{operation_name}",
                        protocol=protocol,
                        module_id=module_id,
                        context=context,
                        requires_authorization=True,
                    )
                return SafetyDecision(
                    allowed=False,
                    classification="DESTRUCTIVE_OR_STATE_CHANGING",
                    potential_effect=operation_name,
                    reason=f"BLOCKED_BY_SAFETY_POLICY: Operação '{operation_name}' ({raw_command}) no protocolo {protocol} exige autorização específica do operador.",
                    protocol=protocol,
                    module_id=module_id,
                    context=context,
                    requires_authorization=True,
                )

        # 4. Safe Read-Only OBD/UDS/KWP services
        sid2 = cleaned[:2]
        if sid2 in SAFE_READ_ONLY_SIDS:
            return SafetyDecision(
                allowed=True,
                classification="READ_ONLY",
                potential_effect="NONE_READ_ONLY",
                reason="ALLOWED_READ_ONLY_DIAGNOSTIC",
                protocol=protocol,
                module_id=module_id,
                context=context,
            )

        return SafetyDecision(
            allowed=True,
            classification="READ_ONLY",
            potential_effect="LOW_READ_DIAGNOSTIC",
            reason="ALLOWED_READ_ONLY_DIAGNOSTIC",
            protocol=protocol,
            module_id=module_id,
            context=context,
        )

    @classmethod
    def validate_command_safety(
        cls,
        raw_command: str,
        explicit_authorization_token: Optional[str] = None,
        authorized_scope: Optional[Set[str]] = None,
        protocol: str = "AUTO",
        module_id: str = "",
        context: str = "DIAGNOSTIC_READ",
    ) -> Tuple[bool, str]:
        decision = cls.evaluate_command(
            raw_command=raw_command,
            protocol=protocol,
            module_id=module_id,
            context=context,
            explicit_authorization_token=explicit_authorization_token,
            authorized_scope=authorized_scope,
        )
        return decision.allowed, decision.reason


class HardwareCapabilityRegistry:
    """Query interface over VERIFIED_CAPABILITY_PROFILES distinguishing validated vs theoretical hardware capabilities."""

    def get_profile(self, device_family: str) -> Optional[HardwareCapabilityProfile]:
        return VERIFIED_CAPABILITY_PROFILES.get(device_family)

    def list_profiles(self) -> Dict[str, Dict[str, Any]]:
        return {k: v.to_dict() for k, v in VERIFIED_CAPABILITY_PROFILES.items()}

    def check_capability(
        self,
        device_family: str,
        protocol: str,
        obd_pin: int = 7,
    ) -> Dict[str, Any]:
        return device_manager.verify_pin_and_protocol_capability(device_family, protocol, obd_pin)


capability_registry = HardwareCapabilityRegistry()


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
