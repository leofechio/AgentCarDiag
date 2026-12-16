"""
vci_manager.py — Unified VCI Hardware Abstraction & Execution Layer
AgentCarDiag Core Engineering Platform

Separates Hardware Execution (VCI detection, connection, initialization, framing,
timeouts, reconnect) from Diagnostic Intelligence (ProtocolEngine, SafetyPolicyGuard,
DiagnosticEngine, EvidenceEngine).

Supported Hardware Executors under a single contract (`BaseVCIAdapter`):
1. Launch DBScar VII (`dbscar7_usb` via USB CDC 03eb:2404, `dbscar7_ble` via ISSC UART)
2. Vgate vLinker MC+ (`vlinker_ble` via BLE GATT 18f0/2af0/2af1)
3. ESP32-S3 AgentCar Scanner (`esp32_scanner` via WebSocket Gateway / USB CDC)
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional

from app.core.device_manager import device_manager, safety_guard, VERIFIED_CAPABILITY_PROFILES
from app.core.protocol_engine import protocol_engine

# Ensure repository root is importable for dbscar7/ and vlinker_diag.py
_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from dbscar7.dbscar7 import (  # noqa: E402
    DBScarAuthRequiredError,
    DBScarChecksumError,
    DBScarConnectionError,
    DBScarError,
    DBScarProtocolError,
    DBScarSafetyBlockedError,
    DBScarTimeoutError,
    DBScarVII,
    DBScarVIIBLE,
    decode_obd2_dtcs,
    decode_vin_bytes,
    find_dbscar_port,
    list_dbscar_usb_devices,
    load_ble_config as load_dbscar_ble_config,
)

logger = logging.getLogger("cardiag.core.vci_manager")


class BaseVCIAdapter(ABC):
    """Common Hardware Executor contract for all automotive VCIs in AgentCarDiag."""

    adapter_id: str
    family: str
    transport: str

    def __init__(self) -> None:
        self._connected: bool = False
        self._initialized: bool = False
        self._active_protocol: Optional[str] = None
        self._active_pin: int = 7
        self._last_error: Optional[str] = None
        self._last_init_info: Dict[str, Any] = {}

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def supported_protocols(self) -> List[str]:
        profile = VERIFIED_CAPABILITY_PROFILES.get(self.family)
        return list(profile.supported_protocols) if profile else []

    @abstractmethod
    def detect(self) -> Dict[str, Any]:
        """Probe whether this hardware interface is physically available."""

    @abstractmethod
    def connect(self) -> Dict[str, Any]:
        """Open transport link to the VCI hardware."""

    @abstractmethod
    def disconnect(self) -> Dict[str, Any]:
        """Close transport link cleanly."""

    def reconnect(self) -> Dict[str, Any]:
        """Disconnect and re-establish VCI transport connection."""
        self.disconnect()
        return self.connect()

    @abstractmethod
    def initialize(self) -> Dict[str, Any]:
        """Run VCI handshake, read firmware/identity, and report bus readiness."""

    @abstractmethod
    def select_protocol(
        self,
        protocol: str,
        obd_pin: int = 7,
        baudrate: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Configure physical pins, baudrate, and active vehicle bus protocol."""

    @abstractmethod
    def read_battery_voltage(self) -> Optional[float]:
        """Read OBD-II Pin 16 battery voltage in Volts when supported."""

    @abstractmethod
    def transact_readonly(
        self,
        payload_hex: str,
        tx_id: str = "7E0",
        rx_id: str = "7E8",
        timeout_s: float = 2.0,
    ) -> Dict[str, Any]:
        """Send a read-only OBD-II / UDS / KWP request and return raw response metadata."""

    def _enforce_readonly_safety(self, payload_hex: str) -> None:
        allowed, reason = safety_guard.validate_command_safety(payload_hex)
        if not allowed:
            raise DBScarSafetyBlockedError(reason)

    def read_pid(self, pid_hex: str, tx_id: str = "7E0", rx_id: str = "7E8") -> Dict[str, Any]:
        """Read and decode a standard OBD-II Mode 01 PID using AgentCarDiag ProtocolEngine."""
        clean_pid = pid_hex.strip().upper().replace(" ", "")
        if len(clean_pid) == 2:
            clean_pid = "01" + clean_pid
        self._enforce_readonly_safety(clean_pid)
        tx_res = self.transact_readonly(clean_pid, tx_id=tx_id, rx_id=rx_id)
        if not tx_res.get("ok"):
            return {"ok": False, "pid": clean_pid, **tx_res}

        raw_bytes = bytes.fromhex(tx_res.get("response_payload_hex", "").replace(" ", ""))
        # Strip Mode 01 positive response echo (41 <PID>) when present
        data_bytes = list(raw_bytes)
        if len(data_bytes) >= 2 and data_bytes[0] == 0x41 and data_bytes[1] == int(clean_pid[2:4], 16):
            data_bytes = data_bytes[2:]
        decoded = protocol_engine.decode_obd_pid(clean_pid, data_bytes)
        return {"ok": True, "adapter_id": self.adapter_id, "is_simulated": bool(getattr(self, "is_simulated", False)), "decoded": decoded, "transaction": tx_res}

    def read_vin(self, tx_id: str = "7E0", rx_id: str = "7E8") -> Dict[str, Any]:
        """Read 17-character vehicle VIN (OBD Mode 09 PID 02)."""
        self._enforce_readonly_safety("0902")
        tx_res = self.transact_readonly("0902", tx_id=tx_id, rx_id=rx_id, timeout_s=3.0)
        if not tx_res.get("ok"):
            return {"ok": False, "vin": None, **tx_res}
        raw_bytes = bytes.fromhex(tx_res.get("response_payload_hex", "").replace(" ", ""))
        vin = decode_vin_bytes(raw_bytes)
        return {"ok": vin is not None, "vin": vin, "adapter_id": self.adapter_id, "is_simulated": bool(getattr(self, "is_simulated", False)), "transaction": tx_res}

    def read_dtcs(self, tx_id: str = "7E0", rx_id: str = "7E8") -> Dict[str, Any]:
        """Read stored OBD-II Mode 03 DTCs without modifying vehicle state."""
        self._enforce_readonly_safety("03")
        tx_res = self.transact_readonly("03", tx_id=tx_id, rx_id=rx_id, timeout_s=3.0)
        if not tx_res.get("ok"):
            return {"ok": False, "dtcs": [], **tx_res}
        raw_bytes = bytes.fromhex(tx_res.get("response_payload_hex", "").replace(" ", ""))
        dtcs = decode_obd2_dtcs(raw_bytes)
        return {"ok": True, "dtcs": dtcs, "count": len(dtcs), "adapter_id": self.adapter_id, "is_simulated": bool(getattr(self, "is_simulated", False)), "transaction": tx_res}

    def get_connection_info(self) -> Dict[str, Any]:
        return {
            "adapter_id": self.adapter_id,
            "family": self.family,
            "transport": self.transport,
            "connected": self._connected,
            "initialized": self._initialized,
            "active_protocol": self._active_protocol,
            "active_pin": self._active_pin,
            "supported_protocols": self.supported_protocols,
            "last_error": self._last_error,
            "init_info": self._last_init_info,
        }


# ─── 1. Launch DBScar VII Adapter (USB CDC & BLE) ─────────────────────────────

class DBScarVIIVCIAdapter(BaseVCIAdapter):
    """Hardware Executor for LAUNCH DBScar VII (USB CDC 03eb:2404 & BLE ISSC UART)."""

    def __init__(
        self,
        adapter_id: str = "dbscar7_usb",
        transport: str = "USB_CDC_SERIAL",
        port: Optional[str] = None,
        baudrate: int = 115200,
        timeout: float = 1.5,
        serial_factory: Optional[Any] = None,
    ) -> None:
        super().__init__()
        self.adapter_id = adapter_id
        self.family = "launch_dbscar_vii"
        self.transport = transport
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self._serial_factory = serial_factory
        self._driver: Optional[DBScarVII] = None

    def detect(self) -> Dict[str, Any]:
        if self.transport == "USB_CDC_SERIAL":
            usb_devs = list_dbscar_usb_devices()
            available = bool(usb_devs) or (self._serial_factory is not None)
            return {
                "adapter_id": self.adapter_id,
                "family": self.family,
                "transport": self.transport,
                "available": available,
                "usb_devices": usb_devs,
                "port": self.port or (usb_devs[0]["port"] if usb_devs else None),
            }
        ble_cfg = load_dbscar_ble_config()
        return {
            "adapter_id": self.adapter_id,
            "family": self.family,
            "transport": self.transport,
            "available": bool(ble_cfg.get("mac")),
            "ble_config": ble_cfg,
            "note": "BLE GATT ISSC (49535343-...) exige alimentação 12V no conector OBD-II Pino 16.",
        }

    def connect(self) -> Dict[str, Any]:
        if self.transport != "USB_CDC_SERIAL":
            self._last_error = "Use CLI --ble ou fluxo assíncrono DBScarVIIBLE para transporte BLE."
            return {"ok": False, "error": self._last_error, **self.get_connection_info()}
        try:
            target_port = self.port or find_dbscar_port()
            self._driver = DBScarVII(
                port=target_port,
                baudrate=self.baudrate,
                timeout=self.timeout,
                serial_factory=self._serial_factory,
                strict_checksum=True,
                read_only=True,
            )
            self._driver.open()
            self._connected = True
            self._last_error = None
            self.port = self._driver.port_name
            device_manager.update_device_state(
                "launch_dbscar_vii_vci",
                status="ONLINE",
                active_protocol="LAUNCH_55AA_USB",
                metadata={"port": self.port, "transport": self.transport},
            )
            return {"ok": True, **self.get_connection_info()}
        except Exception as exc:
            self._connected = False
            self._last_error = str(exc)
            return {"ok": False, "error": self._last_error, **self.get_connection_info()}

    def disconnect(self) -> Dict[str, Any]:
        if self._driver is not None:
            try:
                self._driver.close()
            finally:
                self._driver = None
        self._connected = False
        self._initialized = False
        device_manager.update_device_state("launch_dbscar_vii_vci", status="STANDBY")
        return {"ok": True, "connected": False, "adapter_id": self.adapter_id}

    def reconnect(self) -> Dict[str, Any]:
        if self._driver is not None:
            try:
                self._driver.reconnect()
                self._connected = True
                self._last_error = None
                return {"ok": True, **self.get_connection_info()}
            except Exception as exc:
                self._connected = False
                self._last_error = str(exc)
                return {"ok": False, "error": self._last_error, **self.get_connection_info()}
        return super().reconnect()

    def initialize(self) -> Dict[str, Any]:
        if not self._connected or self._driver is None:
            conn_res = self.connect()
            if not conn_res.get("ok"):
                return conn_res
        assert self._driver is not None
        try:
            init_data = self._driver.initialize()
            self._initialized = True
            self._last_init_info = init_data
            self._last_error = None if init_data.get("bus_ready") else init_data.get("bus_status_note")
            device_manager.update_device_state(
                "launch_dbscar_vii_vci",
                status="ONLINE" if init_data.get("bus_ready") else "STANDBY_COLD_BOOT",
                active_protocol=self._active_protocol or "LAUNCH_55AA_BINARY",
                metadata={
                    "serial_number": init_data.get("serial_number"),
                    "firmware_versions": init_data.get("firmware_versions"),
                    "bus_ready": init_data.get("bus_ready"),
                    "work_mode": init_data.get("work_mode", {}).get("mode_hex"),
                },
            )
            return {"ok": True, **init_data}
        except Exception as exc:
            self._initialized = False
            self._last_error = str(exc)
            return {"ok": False, "error": self._last_error, **self.get_connection_info()}

    def select_protocol(
        self,
        protocol: str,
        obd_pin: int = 7,
        baudrate: Optional[int] = None,
    ) -> Dict[str, Any]:
        if not self._connected or self._driver is None:
            return {"ok": False, "error": "DBScar VII não conectado."}

        cap = device_manager.verify_pin_and_protocol_capability(
            device_family=self.family,
            protocol=protocol,
            obd_pin=obd_pin,
        )
        if not cap.get("supported"):
            return {"ok": False, "error": cap.get("reason"), "capability": cap}

        proto_upper = protocol.strip().upper()
        try:
            self._driver.reset_comm()
            if "CAN" in proto_upper or "15765" in proto_upper:
                pins = [6, 14] if obd_pin in (6, 7, 14) else [obd_pin]
                target_baud = baudrate or (250000 if "250" in proto_upper else 500000)
                self._driver.select_multi_io_pins(pins)
                self._driver.set_ecu_baudrate(target_baud, voltage_logic=3)
                self._active_pin = pins[0]
            else:
                target_baud = baudrate or 10400
                self._driver.select_multi_io_pins([obd_pin])
                self._driver.set_ecu_baudrate(target_baud, voltage_logic=3)
                self._active_pin = obd_pin

            self._active_protocol = proto_upper
            self._driver.active_protocol = proto_upper
            device_manager.update_device_state(
                "launch_dbscar_vii_vci",
                active_protocol=proto_upper,
                active_pin=self._active_pin,
            )
            return {
                "ok": True,
                "protocol": proto_upper,
                "obd_pin": self._active_pin,
                "baudrate": target_baud,
            }
        except DBScarAuthRequiredError as exc:
            self._last_error = str(exc)
            return {"ok": False, "error_code": "VCI_AUTH_REQUIRED_6704", "error": str(exc)}
        except Exception as exc:
            self._last_error = str(exc)
            return {"ok": False, "error": str(exc)}

    def read_battery_voltage(self) -> Optional[float]:
        if not self._connected or self._driver is None:
            return None
        try:
            mv = self._driver.read_voltage_mv()
            return round(mv / 1000.0, 2) if mv is not None else None
        except DBScarError as exc:
            self._last_error = str(exc)
            return None

    def transact_readonly(
        self,
        payload_hex: str,
        tx_id: str = "7E0",
        rx_id: str = "7E8",
        timeout_s: float = 2.0,
    ) -> Dict[str, Any]:
        self._enforce_readonly_safety(payload_hex)
        if not self._connected or self._driver is None:
            return {"ok": False, "error": "DBScar VII não conectado."}

        clean_hex = payload_hex.strip().upper().replace(" ", "")
        payload_bytes = bytes.fromhex(clean_hex)
        proto = (self._active_protocol or "ISO_15765_4_CAN_11B_500K").upper()

        try:
            if "KWP" in proto or "14230" in proto:
                resp = self._driver.kwp_send_recv(payload_bytes, wait_s=timeout_s)
            elif "9141" in proto:
                resp = self._driver.iso9141_send_recv(payload_bytes, wait_s=timeout_s)
            elif "KLINE" in proto:
                resp = self._driver.kline_send_recv(payload_bytes, wait_s=timeout_s)
            else:
                tx_int = int(tx_id, 16)
                rx_int = int(rx_id, 16)
                resp = self._driver.iso15765_send_recv(tx_int, rx_int, payload_bytes, wait_s=timeout_s)

            if resp is None:
                return {"ok": False, "error_code": "TIMEOUT", "error": "Sem resposta da VCI/ECU."}

            return {
                "ok": True,
                "protocol": proto,
                "tx_id": tx_id,
                "rx_id": rx_id,
                "request_hex": clean_hex,
                "response_cmd_hex": resp.cmd.hex(" ").upper(),
                "response_payload_hex": resp.data.hex(" ").upper(),
                "raw_frame_hex": resp.raw.hex(" ").upper(),
                "checksum_ok": resp.checksum_ok,
            }
        except DBScarAuthRequiredError as exc:
            self._last_error = str(exc)
            return {"ok": False, "error_code": "VCI_AUTH_REQUIRED_6704", "error": str(exc)}
        except DBScarTimeoutError as exc:
            self._last_error = str(exc)
            return {"ok": False, "error_code": "TIMEOUT", "error": str(exc)}
        except (DBScarChecksumError, DBScarProtocolError) as exc:
            self._last_error = str(exc)
            return {"ok": False, "error_code": "PROTOCOL_ERROR", "error": str(exc)}
        except DBScarSafetyBlockedError as exc:
            self._last_error = str(exc)
            return {"ok": False, "error_code": "SAFETY_BLOCKED", "error": str(exc)}

    def read_vin(self, tx_id: str = "7E0", rx_id: str = "7E8") -> Dict[str, Any]:
        """Read VIN via OBD Mode 09 PID 02 (with fallback to Launch 62 15 auto-VIN)."""
        res = super().read_vin(tx_id=tx_id, rx_id=rx_id)
        if res.get("ok") or res.get("error_code") == "VCI_AUTH_REQUIRED_6704":
            return res
        if self._driver is not None:
            try:
                vin = self._driver.get_vin_auto()
                if vin:
                    return {"ok": True, "vin": vin, "adapter_id": self.adapter_id, "method": "LAUNCH_6215"}
            except DBScarError:
                pass
        return res


# ─── 2. Vgate vLinker MC+ Adapter Wrapper ─────────────────────────────────────

class VLinkerVCIAdapter(BaseVCIAdapter):
    """Unified VCI wrapper exposing Vgate vLinker MC+ BLE alongside DBScar VII."""

    def __init__(self) -> None:
        super().__init__()
        self.adapter_id = "vlinker_ble"
        self.family = "vlinker_mc_plus"
        self.transport = "BLE_GATT"
        self._config_path = _REPO_ROOT / "vlinker_bluetooth_config.json"

    def _load_cfg(self) -> Dict[str, Any]:
        if self._config_path.exists():
            try:
                return json.loads(self._config_path.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {}

    def detect(self) -> Dict[str, Any]:
        cfg = self._load_cfg()
        return {
            "adapter_id": self.adapter_id,
            "family": self.family,
            "transport": self.transport,
            "available": bool(cfg.get("ble_mac_address")),
            "ble_mac": cfg.get("ble_mac_address"),
            "service_uuid": cfg.get("gatt_service_uuid"),
        }

    def connect(self) -> Dict[str, Any]:
        cfg = self._load_cfg()
        if not cfg.get("ble_mac_address"):
            self._last_error = "vlinker_bluetooth_config.json não configurado."
            return {"ok": False, "error": self._last_error}
        self._connected = True
        self._last_error = None
        device_manager.update_device_state("vlinker_mc_plus_ble", status="STANDBY")
        return {"ok": True, "note": "Operações BLE assíncronas executadas via vlinker_diag.py", **self.get_connection_info()}

    def disconnect(self) -> Dict[str, Any]:
        self._connected = False
        self._initialized = False
        return {"ok": True, "connected": False, "adapter_id": self.adapter_id}

    def initialize(self) -> Dict[str, Any]:
        cfg = self._load_cfg()
        self._initialized = bool(cfg.get("ble_mac_address"))
        self._last_init_info = {
            "adapter": "Vgate vLinker MC+ (STN1151 BLE)",
            "ble_mac": cfg.get("ble_mac_address"),
            "cli_entrypoint": "python3 vlinker_diag.py --handshake",
        }
        return {"ok": self._initialized, **self._last_init_info}

    def select_protocol(
        self,
        protocol: str,
        obd_pin: int = 7,
        baudrate: Optional[int] = None,
    ) -> Dict[str, Any]:
        cap = device_manager.verify_pin_and_protocol_capability(self.family, protocol, obd_pin)
        if not cap.get("supported"):
            return {"ok": False, "error": cap.get("reason"), "capability": cap}
        plan = protocol_engine.build_vlinker_init_plan(protocol)
        self._active_protocol = plan.protocol_id
        self._active_pin = plan.obd_pin
        return {"ok": True, "init_plan": plan.to_dict()}

    def read_battery_voltage(self) -> Optional[float]:
        return None

    def transact_readonly(
        self,
        payload_hex: str,
        tx_id: str = "7E0",
        rx_id: str = "7E8",
        timeout_s: float = 2.0,
    ) -> Dict[str, Any]:
        self._enforce_readonly_safety(payload_hex)
        return {
            "ok": False,
            "error_code": "ASYNC_BLE_BRIDGE_REQUIRED",
            "error": "Use vlinker_diag.py para transporte BLE GATT em tempo real com Vgate vLinker MC+.",
            "request_hex": payload_hex.strip().upper(),
        }


# ─── 3. ESP32-S3 Scanner Adapter Wrapper ──────────────────────────────────────

class ESP32ScannerVCIAdapter(BaseVCIAdapter):
    """Unified VCI wrapper for the AgentCarDiag ESP32-S3 TWAI/K-Line Scanner."""

    def __init__(self) -> None:
        super().__init__()
        self.adapter_id = "esp32_scanner"
        self.family = "esp32s3_scanner"
        self.transport = "WEBSOCKET_ESP32"

    def detect(self) -> Dict[str, Any]:
        node_online = False
        try:
            from app.websocket_manager import gateway_manager

            scanner_node = gateway_manager.nodes.get("scanner", {})
            node_online = bool(scanner_node.get("ws"))
        except Exception:
            node_online = False
        return {
            "adapter_id": self.adapter_id,
            "family": self.family,
            "transport": self.transport,
            "available": node_online,
            "node_id": "s2001",
        }

    def connect(self) -> Dict[str, Any]:
        det = self.detect()
        self._connected = bool(det.get("available"))
        if not self._connected:
            self._last_error = "Nó WebSocket ESP32-S3 (s2001) offline no momento."
            return {"ok": False, "error": self._last_error, **self.get_connection_info()}
        self._last_error = None
        return {"ok": True, **self.get_connection_info()}

    def disconnect(self) -> Dict[str, Any]:
        self._connected = False
        self._initialized = False
        return {"ok": True, "connected": False, "adapter_id": self.adapter_id}

    def initialize(self) -> Dict[str, Any]:
        det = self.detect()
        self._initialized = bool(det.get("available"))
        self._last_init_info = {"node_id": "s2001", "ws_online": self._initialized}
        return {"ok": self._initialized, **self._last_init_info}

    def select_protocol(
        self,
        protocol: str,
        obd_pin: int = 7,
        baudrate: Optional[int] = None,
    ) -> Dict[str, Any]:
        cap = device_manager.verify_pin_and_protocol_capability(self.family, protocol, obd_pin)
        if not cap.get("supported"):
            return {"ok": False, "error": cap.get("reason"), "capability": cap}
        self._active_protocol = protocol.upper()
        self._active_pin = obd_pin
        return {"ok": True, "protocol": self._active_protocol, "obd_pin": self._active_pin}

    def read_battery_voltage(self) -> Optional[float]:
        return None

    def transact_readonly(
        self,
        payload_hex: str,
        tx_id: str = "7E0",
        rx_id: str = "7E8",
        timeout_s: float = 2.0,
    ) -> Dict[str, Any]:
        self._enforce_readonly_safety(payload_hex)
        if not self.detect().get("available"):
            return {"ok": False, "error_code": "NODE_OFFLINE", "error": "ESP32-S3 Scanner (s2001) não conectado via WebSocket."}
        return {
            "ok": False,
            "error_code": "WS_ASYNC_DISPATCH_REQUIRED",
            "error": "Envie via barramento WebSocket /ws/esp32 para o nó s2001.",
        }


# ─── Unified VCI Manager (Auto-Detection + Manual Selection) ──────────────────

class VCIManager:
    """Orchestrates VCI hardware discovery, automatic/manual selection, and read-only queries."""

    AUTO_PRIORITY = ("dbscar7_usb", "esp32_scanner", "dbscar7_ble", "vlinker_ble")

    def __init__(self) -> None:
        self._adapters: Dict[str, BaseVCIAdapter] = {
            "dbscar7_usb": DBScarVIIVCIAdapter(adapter_id="dbscar7_usb", transport="USB_CDC_SERIAL"),
            "dbscar7_ble": DBScarVIIVCIAdapter(adapter_id="dbscar7_ble", transport="BLE_ISSC_UART"),
            "vlinker_ble": VLinkerVCIAdapter(),
            "esp32_scanner": ESP32ScannerVCIAdapter(),
        }
        self._active_adapter_id: Optional[str] = None
        self._selection_mode: str = "auto"

    def register_adapter(self, adapter: BaseVCIAdapter) -> None:
        self._adapters[adapter.adapter_id] = adapter

    def discover_hardware(self) -> Dict[str, Any]:
        discovered = {aid: adapter.detect() for aid, adapter in self._adapters.items()}
        recommended = None
        for candidate in self.AUTO_PRIORITY:
            if candidate in discovered and discovered[candidate].get("available"):
                recommended = candidate
                break
        return {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "active_adapter_id": self._active_adapter_id,
            "selection_mode": self._selection_mode,
            "recommended_adapter_id": recommended,
            "interfaces": discovered,
        }

    def select_vci(self, adapter_id: str = "auto") -> Dict[str, Any]:
        choice = adapter_id.strip().lower()
        if choice == "auto":
            self._selection_mode = "auto"
            disc = self.discover_hardware()
            selected = disc.get("recommended_adapter_id")
            if not selected:
                return {"ok": False, "error": "Nenhuma interface VCI física detectada automaticamente.", "discovery": disc}
            self._active_adapter_id = selected
            return {
                "ok": True,
                "selection_mode": "auto",
                "active_adapter_id": selected,
                "adapter": self._adapters[selected].get_connection_info(),
            }

        if choice not in self._adapters:
            return {
                "ok": False,
                "error": f"Interface VCI desconhecida '{choice}'. Opções válidas: {list(self._adapters.keys())}",
            }

        # Disconnect previously active adapter if switching hardware
        if self._active_adapter_id and self._active_adapter_id != choice:
            prev = self._adapters[self._active_adapter_id]
            if prev.is_connected:
                prev.disconnect()

        self._selection_mode = "manual"
        self._active_adapter_id = choice
        return {
            "ok": True,
            "selection_mode": "manual",
            "active_adapter_id": choice,
            "adapter": self._adapters[choice].get_connection_info(),
        }

    def get_active_adapter(self) -> BaseVCIAdapter:
        if not self._active_adapter_id:
            res = self.select_vci("auto")
            if not res.get("ok"):
                raise DBScarConnectionError(res.get("error", "Nenhuma VCI selecionada."))
        assert self._active_adapter_id is not None
        return self._adapters[self._active_adapter_id]

    def get_status(self) -> Dict[str, Any]:
        active = self._adapters.get(self._active_adapter_id) if self._active_adapter_id else None
        return {
            "selection_mode": self._selection_mode,
            "active_adapter_id": self._active_adapter_id,
            "active_adapter": active.get_connection_info() if active else None,
            "available_adapters": list(self._adapters.keys()),
        }


vci_manager = VCIManager()
