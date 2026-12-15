"""Launch DBScar VII USB/Serial & BLE (`55 AA` binary protocol) Hardware Driver.

Implements the low-level transport, streaming binary framing (`55 AA F0 F8` /
`55 AA F8 F0` with XOR seed `0x08`), work-mode / session verification (`21 01`),
multiplexed OBD-II pin switching (`60 1E`), safety guardrails (blocking flash
and write/clear operations by default), and forensic evidence logging.

Hardware verified on:
- LAUNCH DBScar VII (SN 988430843570, Chip ID 59384b323230383134343038)
- Firmware: Bootloader V1.22.004, FW V20.61, App V02.24, HW V03.00
- USB CDC: VID 0x03EB, PID 0x2404 (ATMEL ASF USBToSerial -> /dev/ttyACM* / COM*)
- BLE UART: ISSC Transparent UART (49535343-fe7d-4ae5-8fa9-9fafd205e455)
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import socket
import time
from typing import Any, Dict, List, Optional, Protocol, Tuple

try:
    from bleak import BleakClient, BleakScanner
except ImportError:  # pragma: no cover - optional in minimal test envs
    BleakClient = None  # type: ignore
    BleakScanner = None  # type: ignore

import serial
import serial.tools.list_ports

LAUNCH_VID = 0x03EB
LAUNCH_PID = 0x2404

DBSCAR_BLE_MAC = "DC:0D:30:4E:5D:FE"
DBSCAR_BLE_SERVICE = "49535343-fe7d-4ae5-8fa9-9fafd205e455"
DBSCAR_BLE_NOTIFY = "49535343-1e4d-4bd9-ba61-23c647249616"
DBSCAR_BLE_WRITE = "49535343-8841-43f4-a8d4-ecbe34729bb3"

HOST_TO_VCI_HEADER = b"\x55\xAA\xF0\xF8"
VCI_TO_HOST_HEADER = b"\x55\xAA\xF8\xF0"

EVIDENCE_DIR = Path(__file__).resolve().parent.parent / "evidence_logs"

# OBD-II pin -> Launch internal IO line ID (from libCOMM_ABSTRACT_LAYER.so SetMultiPinComm)
OBD_PIN_TO_LAUNCH_IO: dict[int, int] = {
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

# Known Launch VCI error response codes for 27 01 (note: 67 01 is the POSITIVE response!)
LAUNCH_ERROR_CODES: dict[bytes, str] = {
    b"\x67\x04": (
        "VCI_SESSION_NOT_AUTHENTICATED (67 04): Firmware V20.61 em estado cold-boot "
        "(21 01 -> 00). Comandos de barramento 27 01 exigem sessão ativa em RAM "
        "(conectar brevemente o app Launch oficial com 12V no OBD-II e assumir via USB/BLE "
        "sem desplugar o adaptador do 12V)."
    ),
    b"\x67\x02": "VCI_INVALID_PARAM (67 02): Parâmetro ou tamanho inválido no subcomando 27 01.",
    b"\x67\x03": "VCI_BUS_TIMEOUT (67 03): Sem resposta da ECU no barramento selecionado.",
    b"\x67\x05": "VCI_EXECUTION_ERROR (67 05): Erro interno na execução do subcomando 27 01.",
}

# Permanently blocked top-level Launch commands (firmware flashing / destructive boot ops)
BLOCKED_TOPLEVEL_PREFIXES = (
    b"\x24",  # Firmware download / flash memory write routines
)

# Permanently blocked 27 01 sub-opcodes (security cert injection / write-only routines)
BLOCKED_LEGACY_SUBOPCODES = (
    b"\x60\x28",  # DBSCarSecurCertf (never spoof or bypass licensing/authentication)
    b"\x61\x22",  # Mabco_Abs_Clean (write/clear routine)
)

# Restricted OBD/UDS/KWP service IDs blocked in read-only mode
RESTRICTED_VEHICLE_SIDS: dict[str, str] = {
    "04": "OBD_CLEAR_DTC",
    "14": "UDS_CLEAR_DIAGNOSTIC_INFORMATION",
    "1804": "KWP_CLEAR_DIAGNOSTIC_INFORMATION",
    "27": "UDS_SECURITY_ACCESS",
    "28": "UDS_COMMUNICATION_CONTROL",
    "2E": "UDS_WRITE_DATA_BY_IDENTIFIER",
    "2F": "UDS_IO_CONTROL",
    "31": "UDS_ROUTINE_CONTROL",
    "34": "UDS_REQUEST_DOWNLOAD",
    "35": "UDS_REQUEST_UPLOAD",
    "36": "UDS_TRANSFER_DATA",
    "37": "UDS_REQUEST_TRANSFER_EXIT",
    "3B": "KWP_WRITE_DATA_BY_LOCAL_ID",
    "3D": "UDS_WRITE_MEMORY_BY_ADDRESS",
}


# ─── Exceptions ───────────────────────────────────────────────────────────────

class DBScarError(RuntimeError):
    """Base error for Launch DBScar VII driver operations."""


class DBScarConnectionError(DBScarError):
    """Raised when the VCI cannot be found, opened, or loses connectivity."""


class DBScarTimeoutError(DBScarError):
    """Raised when the VCI does not respond within the configured timeout."""


class DBScarChecksumError(DBScarError):
    """Raised when a received `55 AA F8 F0` frame fails XOR seed `0x08` verification."""


class DBScarProtocolError(DBScarError):
    """Raised on malformed frames or unexpected VCI protocol error responses."""


class DBScarAuthRequiredError(DBScarProtocolError):
    """Raised when VCI returns `67 04` (cold-boot unauthenticated RAM session)."""


class DBScarSafetyBlockedError(DBScarError):
    """Raised when a flash, security-bypass, or write/clear command is blocked."""


# ─── Pure Framing, Checksum & Payload Decoders ────────────────────────────────

def calc_checksum(length_bytes: bytes, counter: int, cmd: bytes, data: bytes) -> int:
    """Compute Launch `packVerify` XOR checksum starting from seed 0x08."""
    xor_val = 0x08
    for byte in length_bytes:
        xor_val ^= byte
    xor_val ^= counter & 0xFF
    for byte in cmd:
        xor_val ^= byte
    for byte in data:
        xor_val ^= byte
    return xor_val & 0xFF


def build_packet(cmd: bytes, data: bytes = b"", counter: int = 0x01) -> bytes:
    """Build a complete Launch `55 AA F0 F8` frame."""
    if len(cmd) != 2:
        raise ValueError("Command word must be exactly 2 bytes.")
    payload_len = 1 + len(cmd) + len(data)  # counter + cmd + data
    if payload_len > 0xFFFF:
        raise ValueError("Payload length exceeds uint16 maximum.")
    length_bytes = payload_len.to_bytes(2, "big")
    checksum = calc_checksum(length_bytes, counter, cmd, data)
    return HOST_TO_VCI_HEADER + length_bytes + bytes([counter & 0xFF]) + cmd + data + bytes([checksum])


def _extract_length_prefixed_strings(payload: bytes) -> list[str]:
    """Parse 2-byte big-endian length-prefixed ASCII strings from response payload."""
    items: list[str] = []
    idx = 0
    while idx + 2 <= len(payload):
        slen = int.from_bytes(payload[idx : idx + 2], "big")
        idx += 2
        if slen == 0 or idx + slen > len(payload):
            break
        raw = payload[idx : idx + slen].rstrip(b"\x00")
        text = raw.decode("ascii", errors="replace")
        if text:
            items.append(text)
        idx += slen
    return items


@dataclass
class DBScarResponse:
    counter: int
    cmd: bytes
    data: bytes
    raw: bytes
    checksum_ok: bool

    @property
    def is_error(self) -> bool:
        return self.cmd in LAUNCH_ERROR_CODES

    @property
    def error_message(self) -> Optional[str]:
        return LAUNCH_ERROR_CODES.get(self.cmd)


@dataclass
class EvidenceRecord:
    timestamp_utc: str
    transport: str
    command_hex: str
    response_hex: str
    checksum_ok: Optional[bool]
    latency_ms: float
    protocol: str
    obd_pin: Optional[int]
    result: str
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def parse_packet(raw: bytes) -> Optional[DBScarResponse]:
    """Parse a `55 AA F8 F0` response frame from a byte buffer."""
    start = raw.find(VCI_TO_HOST_HEADER)
    if start == -1 or len(raw) < start + 10:
        return None
    frame = raw[start:]
    length_bytes = frame[4:6]
    payload_len = int.from_bytes(length_bytes, "big")
    if payload_len < 3:
        return None
    total_len = 6 + payload_len + 1
    if len(frame) < total_len:
        return None
    counter = frame[6]
    cmd = frame[7:9]
    data = frame[9 : 6 + payload_len]
    rx_checksum = frame[6 + payload_len]
    expected = calc_checksum(length_bytes, counter, cmd, data)
    return DBScarResponse(
        counter=counter,
        cmd=cmd,
        data=data,
        raw=frame[:total_len],
        checksum_ok=(rx_checksum == expected),
    )


def parse_voltage_mv(resp: Optional[DBScarResponse]) -> Optional[int]:
    """Extract battery voltage in millivolts from a `27 01 40 01` response."""
    if not resp or resp.is_error or len(resp.data) < 2:
        return None
    return int.from_bytes(resp.data[-2:], "big")


def parse_kline_5baud_keywords(resp: Optional[DBScarResponse]) -> Dict[str, Any]:
    """Decode `60 09 <addr>` response (e.g. `00 02 02 EF 8F 2E 9F` -> KW EF 8F, 11935 mV)."""
    if not resp or resp.is_error:
        return {"ok": False, "keywords": None, "protocol_hint": None, "voltage_mv": None}
    data = resp.data
    keywords = None
    voltage_mv = None
    protocol_hint = "UNKNOWN"
    if len(data) >= 5 and data[0] == 0x00:
        kw_len = data[2]
        if kw_len >= 2 and len(data) >= 3 + kw_len:
            kw_bytes = data[3 : 3 + kw_len]
            keywords = kw_bytes.hex(" ").upper()
            if kw_bytes[:2] == b"\xEF\x8F":
                protocol_hint = "VAG_KWP2000"
            elif kw_bytes[:2] == b"\x08\x08":
                protocol_hint = "ISO_9141_2"
            elif kw_bytes[:2] in (b"\x01\x8A", b"\x01\x8B"):
                protocol_hint = "VAG_KWP1281"
            else:
                protocol_hint = "ISO_14230_KWP"
            if len(data) >= 3 + kw_len + 2:
                voltage_mv = int.from_bytes(data[3 + kw_len : 5 + kw_len], "big")
    return {
        "ok": keywords is not None,
        "keywords": keywords,
        "protocol_hint": protocol_hint,
        "voltage_mv": voltage_mv,
        "raw_data_hex": data.hex(" ").upper(),
    }


def decode_obd2_dtcs(raw_bytes: bytes) -> List[str]:
    """Decode SAE J2012 / ISO 15031-6 2-byte OBD-II DTC pairs from Mode 03/07/0A payload."""
    prefix_map = {0: "P", 1: "C", 2: "B", 3: "U"}
    data = raw_bytes
    # Strip Mode 03/07/0A positive response header (0x43/0x47/0x4A) and optional count byte
    if data and data[0] in (0x43, 0x47, 0x4A):
        data = data[1:]
        if len(data) % 2 == 1:
            data = data[1:]
    dtcs: List[str] = []
    for i in range(0, len(data) - 1, 2):
        b1, b2 = data[i], data[i + 1]
        if b1 == 0x00 and b2 == 0x00:
            continue
        letter = prefix_map[(b1 >> 6) & 0x03]
        d1 = (b1 >> 4) & 0x03
        d2 = b1 & 0x0F
        d3 = (b2 >> 4) & 0x0F
        d4 = b2 & 0x0F
        dtcs.append(f"{letter}{d1}{d2:X}{d3:X}{d4:X}")
    return dtcs


def decode_vin_bytes(raw_bytes: bytes) -> Optional[str]:
    """Extract a valid 17-character ISO 3779 VIN from a Mode 09 PID 02 or 62 15 payload."""
    # Strip leading 49 02 01 header if present
    cleaned = bytearray()
    for b in raw_bytes:
        if 48 <= b <= 57 or 65 <= b <= 90:  # 0-9, A-Z
            if chr(b) not in ("I", "O", "Q"):
                cleaned.append(b)
    text = cleaned.decode("ascii", errors="ignore")
    if len(text) >= 17:
        return text[-17:] if text.startswith("4902") else text[:17]
    return None


def validate_safe_vehicle_payload(payload_hex: str, allow_write: bool = False) -> Tuple[bool, str]:
    """Enforce read-only safety policy on vehicle OBD/UDS/KWP service requests."""
    cleaned = payload_hex.strip().upper().replace(" ", "")
    if not cleaned:
        return False, "EMPTY_PAYLOAD"
    if len(cleaned) % 2 != 0:
        return False, "ODD_HEX_LENGTH"
    try:
        bytes.fromhex(cleaned)
    except ValueError:
        return False, "INVALID_HEX_CHARACTERS"

    if allow_write:
        return True, "WRITE_EXPLICITLY_AUTHORIZED"

    for prefix, op_name in RESTRICTED_VEHICLE_SIDS.items():
        if cleaned.startswith(prefix):
            if prefix == "04" and cleaned != "04":
                continue
            return (
                False,
                f"BLOCKED_READ_ONLY_POLICY: Serviço '{op_name}' ({payload_hex}) bloqueado em modo somente leitura.",
            )
    return True, "ALLOWED_READ_ONLY"


# ─── Hardware Discovery ───────────────────────────────────────────────────────

def list_dbscar_usb_devices() -> List[Dict[str, Any]]:
    """Return detailed metadata for every connected Launch DBScar VII USB CDC device."""
    found: List[Dict[str, Any]] = []
    for port in serial.tools.list_ports.comports():
        if port.vid == LAUNCH_VID and port.pid == LAUNCH_PID:
            found.append(
                {
                    "port": port.device,
                    "vid": f"0x{port.vid:04X}",
                    "pid": f"0x{port.pid:04X}",
                    "manufacturer": port.manufacturer or "ATMEL ASF",
                    "product": port.product or "USBToSerial",
                    "description": port.description,
                    "hwid": port.hwid,
                }
            )
    return found


def find_dbscar_port() -> Optional[str]:
    """Auto-detect the DBScar VII COM/ttyACM port by USB VID/PID."""
    devices = list_dbscar_usb_devices()
    return devices[0]["port"] if devices else None


def load_ble_config() -> Dict[str, str]:
    """Load persisted BLE configuration from dbscar7_ble_config.json if available."""
    cfg_path = Path(__file__).resolve().parent / "dbscar7_ble_config.json"
    if cfg_path.exists():
        try:
            return json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "name": "988430843570",
        "mac": DBSCAR_BLE_MAC,
        "service_uuid": DBSCAR_BLE_SERVICE,
        "notify_uuid": DBSCAR_BLE_NOTIFY,
        "write_uuid": DBSCAR_BLE_WRITE,
    }


# ─── Transport Protocol (enables clean mocking in unit tests) ─────────────────

class SerialLike(Protocol):
    is_open: bool
    in_waiting: int
    dtr: bool
    rts: bool

    def write(self, data: bytes) -> int: ...
    def flush(self) -> None: ...
    def read(self, size: int = 1) -> bytes: ...
    def reset_input_buffer(self) -> None: ...
    def close(self) -> None: ...


# ─── USB CDC Client ───────────────────────────────────────────────────────────

class DBScarVII:
    """Serial client for Launch DBScar VII over USB CDC (`VID_03EB&PID_2404`)."""

    def __init__(
        self,
        port: Optional[str] = None,
        baudrate: int = 115200,
        timeout: float = 1.5,
        serial_factory: Optional[Any] = None,
        strict_checksum: bool = True,
        read_only: bool = True,
    ) -> None:
        self.port_name = port or find_dbscar_port()
        if not self.port_name and serial_factory is None:
            raise DBScarConnectionError("DBScar VII (VID_03EB&PID_2404) not found on any serial port.")
        self.port_name = self.port_name or "SIMULATED_USB"
        self.baudrate = baudrate
        self.timeout = timeout
        self._serial_factory = serial_factory
        self.strict_checksum = strict_checksum
        self.read_only = read_only

        self._ser: Optional[SerialLike] = None
        self._counter = 0
        self.active_protocol: str = "LAUNCH_55AA_USB"
        self.active_pin: Optional[int] = None
        self.last_work_mode: Optional[int] = None
        self.adapter_info: Dict[str, Any] = {}
        self.firmware_info: Dict[str, Any] = {}
        self.evidence_log: List[EvidenceRecord] = []

    def __enter__(self) -> "DBScarVII":
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    @property
    def is_connected(self) -> bool:
        return bool(self._ser and self._ser.is_open)

    def open(self) -> None:
        try:
            if self._serial_factory is not None:
                self._ser = self._serial_factory(
                    port=self.port_name,
                    baudrate=self.baudrate,
                    timeout=min(0.05, self.timeout),
                )
            else:
                self._ser = serial.Serial(
                    port=self.port_name,
                    baudrate=self.baudrate,
                    bytesize=serial.EIGHTBITS,
                    parity=serial.PARITY_NONE,
                    stopbits=serial.STOPBITS_ONE,
                    timeout=min(0.05, self.timeout),
                )
            self._ser.dtr = True
            self._ser.rts = True
            time.sleep(0.08 if self._serial_factory is None else 0.0)
            self._ser.reset_input_buffer()
        except Exception as exc:
            raise DBScarConnectionError(f"Falha ao abrir porta serial {self.port_name}: {exc}") from exc

    def close(self) -> None:
        if self._ser and self._ser.is_open:
            try:
                self._ser.close()
            finally:
                self._ser = None

    def reconnect(self, retries: int = 2, delay_s: float = 0.2) -> None:
        """Close and re-establish USB CDC connection with bounded retries."""
        self.close()
        last_err: Optional[Exception] = None
        for attempt in range(retries + 1):
            try:
                if self._serial_factory is None:
                    detected = find_dbscar_port()
                    if detected:
                        self.port_name = detected
                self.open()
                return
            except Exception as exc:
                last_err = exc
                if attempt < retries:
                    time.sleep(delay_s)
        raise DBScarConnectionError(f"Falha ao reconectar DBScar VII após {retries + 1} tentativas: {last_err}")

    def _guard_command(self, cmd: bytes, data: bytes) -> None:
        if any(cmd.startswith(prefix) for prefix in BLOCKED_TOPLEVEL_PREFIXES):
            raise DBScarSafetyBlockedError(
                f"Comando bloqueado por política de segurança (proibido flash/escrita firmware): {cmd.hex(' ').upper()}"
            )
        if cmd == b"\x27\x01" and len(data) >= 2:
            sub = data[:2]
            if sub in BLOCKED_LEGACY_SUBOPCODES:
                raise DBScarSafetyBlockedError(
                    f"Subcomando 27 01 bloqueado por segurança/integridade: {sub.hex(' ').upper()}"
                )

    def _read_frame(self, timeout_s: float) -> Tuple[Optional[DBScarResponse], bytes]:
        """Stream bytes until a complete `55 AA F8 F0` frame arrives or timeout expires."""
        if not self._ser or not self._ser.is_open:
            raise DBScarConnectionError("Serial port is not open.")

        buf = bytearray()
        deadline = time.monotonic() + max(0.05, timeout_s)
        expected_total: Optional[int] = None

        while time.monotonic() < deadline:
            waiting = getattr(self._ser, "in_waiting", 0)
            chunk = self._ser.read(waiting if waiting > 0 else 1)
            if chunk:
                buf.extend(chunk)
                # Synchronize to response header `55 AA F8 F0`
                idx = buf.find(VCI_TO_HOST_HEADER)
                if idx > 0:
                    del buf[:idx]
                elif idx == -1 and len(buf) > 4:
                    # Keep last 3 bytes in case header spans read boundary
                    del buf[:-3]
                    continue

                if len(buf) >= 6 and buf[:4] == VCI_TO_HOST_HEADER:
                    payload_len = int.from_bytes(buf[4:6], "big")
                    if payload_len < 3:
                        return None, bytes(buf)
                    expected_total = 6 + payload_len + 1
                    if len(buf) >= expected_total:
                        raw_frame = bytes(buf[:expected_total])
                        return parse_packet(raw_frame), raw_frame
            else:
                time.sleep(0.005)

        if buf:
            return parse_packet(bytes(buf)), bytes(buf)
        return None, b""

    def _record_evidence(
        self,
        pkt: bytes,
        resp: Optional[DBScarResponse],
        raw_rx: bytes,
        latency_ms: float,
        result: str,
        note: str = "",
    ) -> None:
        self.evidence_log.append(
            EvidenceRecord(
                timestamp_utc=datetime.now(timezone.utc).isoformat(),
                transport=f"USB_CDC:{self.port_name}",
                command_hex=pkt.hex(" ").upper(),
                response_hex=(resp.raw if resp else raw_rx).hex(" ").upper(),
                checksum_ok=resp.checksum_ok if resp else None,
                latency_ms=round(latency_ms, 2),
                protocol=self.active_protocol,
                obd_pin=self.active_pin,
                result=result,
                note=note,
            )
        )

    def save_evidence_log(self, filename: Optional[str] = None) -> Path:
        """Persist forensic evidence records as JSON in evidence_logs/."""
        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        out_path = EVIDENCE_DIR / (filename or f"dbscar7_evidence_{ts}.json")
        payload = {
            "device": "LAUNCH DBScar VII",
            "port": self.port_name,
            "adapter_info": self.adapter_info,
            "firmware_info": self.firmware_info,
            "work_mode": self.last_work_mode,
            "records": [r.to_dict() for r in self.evidence_log],
        }
        out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return out_path

    def send_command(
        self,
        cmd: bytes,
        data: bytes = b"",
        wait_s: Optional[float] = None,
        raise_on_timeout: bool = False,
        raise_on_vci_error: bool = False,
    ) -> Optional[DBScarResponse]:
        """Transmit a Launch `55 AA F0 F8` frame and stream the `55 AA F8 F0` response."""
        if not self.is_connected or self._ser is None:
            raise DBScarConnectionError("Serial port is not open.")

        self._guard_command(cmd, data)
        self._counter = (self._counter + 1) & 0xFF
        pkt = build_packet(cmd, data, counter=self._counter)
        effective_timeout = self.timeout if wait_s is None else wait_s

        t0 = time.monotonic()
        self._ser.reset_input_buffer()
        self._ser.write(pkt)
        self._ser.flush()

        resp, raw_rx = self._read_frame(effective_timeout)
        latency_ms = (time.monotonic() - t0) * 1000.0

        if resp is None:
            result = "INVALID_PACKET" if raw_rx else "TIMEOUT"
            self._record_evidence(pkt, None, raw_rx, latency_ms, result)
            if raw_rx and self.strict_checksum:
                raise DBScarProtocolError(f"Pacote incompleto/inválido recebido da VCI: {raw_rx.hex(' ').upper()}")
            if raise_on_timeout:
                raise DBScarTimeoutError(f"Timeout ({effective_timeout:.2f}s) aguardando resposta ao comando {cmd.hex(' ').upper()}.")
            return None

        if not resp.checksum_ok:
            self._record_evidence(pkt, resp, raw_rx, latency_ms, "CHECKSUM_ERROR")
            if self.strict_checksum:
                raise DBScarChecksumError(f"Checksum XOR inválido no quadro: {resp.raw.hex(' ').upper()}")
            return resp

        if resp.is_error:
            err_msg = resp.error_message or f"Erro VCI {resp.cmd.hex(' ').upper()}"
            self._record_evidence(pkt, resp, raw_rx, latency_ms, f"VCI_ERROR_{resp.cmd.hex().upper()}", err_msg)
            if raise_on_vci_error:
                if resp.cmd == b"\x67\x04":
                    raise DBScarAuthRequiredError(err_msg)
                raise DBScarProtocolError(err_msg)
            return resp

        self._record_evidence(pkt, resp, raw_rx, latency_ms, "POSITIVE_RESPONSE")
        return resp

    # ─── Core VCI Identification & Session Inspection ─────────────────────────

    def get_work_mode(self) -> Dict[str, Any]:
        """Query `21 01` (VCI Work Mode / RAM Session Status)."""
        resp = self.send_command(b"\x21\x01", raise_on_timeout=True)
        assert resp is not None
        mode_byte = resp.data[0] if resp.data else None
        self.last_work_mode = mode_byte
        return {
            "mode_byte": mode_byte,
            "mode_hex": f"0x{mode_byte:02X}" if mode_byte is not None else None,
            "authenticated_session_active": (mode_byte is not None and mode_byte != 0x00),
            "raw_hex": resp.raw.hex(" ").upper(),
            "checksum_ok": resp.checksum_ok,
        }

    def get_adapter_info(self) -> dict[str, Any]:
        """Query command `21 03` (AdapterVerInfo: Chip ID & Serial Number)."""
        resp = self.send_command(b"\x21\x03", raise_on_timeout=True)
        assert resp is not None
        strings = _extract_length_prefixed_strings(resp.data)
        info = {
            "chip_id": strings[0] if len(strings) > 0 else None,
            "serial_number": strings[1] if len(strings) > 1 else None,
            "raw_hex": resp.raw.hex(" ").upper(),
            "checksum_ok": resp.checksum_ok,
        }
        self.adapter_info = info
        return info

    def get_firmware_versions(self) -> dict[str, Any]:
        """Query command `21 05` (AdapterVer: Bootloader / Firmware / App / HW versions)."""
        resp = self.send_command(b"\x21\x05", raise_on_timeout=True)
        assert resp is not None
        strings = _extract_length_prefixed_strings(resp.data)
        payload_len = int.from_bytes(resp.raw[4:6], "big")
        handler_mode = (
            "ACTIVE_DIAG_FIRMWARE (0x002A)"
            if payload_len == 0x002A
            else "COLD_BOOT_SUPERVISOR (0x002D)"
            if payload_len == 0x002D
            else f"OTHER (0x{payload_len:04X})"
        )
        fw = {
            "versions": strings,
            "bootloader": strings[0] if len(strings) > 0 else None,
            "firmware": strings[1] if len(strings) > 1 else None,
            "app": strings[2] if len(strings) > 2 else None,
            "hardware": strings[3] if len(strings) > 3 else None,
            "payload_len": payload_len,
            "handler_mode": handler_mode,
            "raw_hex": resp.raw.hex(" ").upper(),
            "checksum_ok": resp.checksum_ok,
        }
        self.firmware_info = fw
        return fw

    def initialize(self) -> Dict[str, Any]:
        """Execute full non-destructive DBScar VII handshake (`21 01`, `21 03`, `21 05`, optional `40 01`)."""
        if not self.is_connected:
            self.open()
        work_mode = self.get_work_mode()
        info = self.get_adapter_info()
        fw = self.get_firmware_versions()

        voltage_mv: Optional[int] = None
        bus_ready = False
        bus_status_note = ""

        # Probe `40 01` safely to confirm whether `27 01` bus execution is unlocked in RAM
        v_resp = self.read_voltage()
        if v_resp and not v_resp.is_error:
            voltage_mv = parse_voltage_mv(v_resp)
            bus_ready = True
            bus_status_note = "Sessão VCI 27 01 ativa e pronta para comunicação automotiva."
        elif v_resp and v_resp.cmd == b"\x67\x04":
            bus_ready = False
            bus_status_note = LAUNCH_ERROR_CODES[b"\x67\x04"]
        else:
            bus_ready = False
            bus_status_note = "Sem resposta válida ao comando 27 01 40 01."

        return {
            "connected": True,
            "transport": "USB_CDC_SERIAL",
            "port": self.port_name,
            "baudrate": self.baudrate,
            "serial_number": info.get("serial_number"),
            "chip_id": info.get("chip_id"),
            "firmware_versions": fw.get("versions"),
            "work_mode": work_mode,
            "bus_ready": bus_ready,
            "bus_status_note": bus_status_note,
            "battery_voltage_mv": voltage_mv,
            "battery_voltage_v": round(voltage_mv / 1000.0, 2) if voltage_mv is not None else None,
            "checksums_ok": bool(work_mode["checksum_ok"] and info["checksum_ok"] and fw["checksum_ok"]),
        }

    # ─── Legacy / Vehicle Bus Encapsulation (`27 01`) ─────────────────────────

    def send_legacy_cmd(
        self,
        payload: bytes,
        wait_s: Optional[float] = None,
        raise_on_vci_error: bool = False,
    ) -> Optional[DBScarResponse]:
        """Send a Launch diagnostic bus command wrapped in `27 01` (SendRecvOldCommand)."""
        return self.send_command(
            b"\x27\x01",
            payload,
            wait_s=wait_s if wait_s is not None else max(self.timeout, 0.8),
            raise_on_vci_error=raise_on_vci_error,
        )

    def read_voltage(self) -> Optional[DBScarResponse]:
        """Read OBD-II battery voltage (`40 01` via `27 01`)."""
        return self.send_legacy_cmd(b"\x40\x01")

    def read_voltage_mv(self) -> Optional[int]:
        """Return OBD-II Pin 16 battery voltage in millivolts, or raise if 67 04 when requested."""
        resp = self.send_legacy_cmd(b"\x40\x01", raise_on_vci_error=True)
        return parse_voltage_mv(resp)

    def get_box_info(self) -> Optional[DBScarResponse]:
        """Read VCI box info (`60 20` via `27 01`)."""
        return self.send_legacy_cmd(b"\x60\x20")

    def get_dbscar_type(self) -> Optional[DBScarResponse]:
        """Read DBScar hardware type (`60 27` via `27 01`)."""
        return self.send_legacy_cmd(b"\x60\x27")

    def reset_comm(self) -> Optional[DBScarResponse]:
        """Reset active ECU communication channel (`62 1A` via `27 01`)."""
        return self.send_legacy_cmd(b"\x62\x1A")

    def select_multi_io_pins(self, pins: list[int], mode: int = 0) -> Optional[DBScarResponse]:
        """Multiplex OBD-II pins using `OBD_PIN_TO_LAUNCH_IO` (`60 1E` via `27 01`)."""
        unknown = [p for p in pins if p not in OBD_PIN_TO_LAUNCH_IO]
        if unknown:
            raise ValueError(f"Pinos OBD-II não suportados na matriz Launch: {unknown}")
        mapped = bytes([OBD_PIN_TO_LAUNCH_IO[p] for p in pins])
        payload = b"\x60\x1E" + bytes([mode & 0xFF, len(mapped)]) + mapped
        resp = self.send_legacy_cmd(payload, raise_on_vci_error=True)
        if pins:
            self.active_pin = pins[0]
        return resp

    def set_ecu_baudrate(self, baud: int = 10400, voltage_logic: int = 3) -> Optional[DBScarResponse]:
        """Configure VCI ECU baudrate (`60 02 <uint32 BE baud> <logic>` via `27 01`)."""
        payload = b"\x60\x02" + int(baud).to_bytes(4, "big") + bytes([voltage_logic & 0xFF])
        return self.send_legacy_cmd(payload, raise_on_vci_error=True)

    def send_address_code_get_keyword(self, ecu_addr: int = 0x33) -> Dict[str, Any]:
        """Execute 5-baud K-Line init (`60 09 <addr>` via `27 01`) and decode ECU keywords."""
        self.active_protocol = "KLINE_5BAUD"
        payload = b"\x60\x09" + bytes([ecu_addr & 0xFF])
        resp = self.send_legacy_cmd(payload, wait_s=3.5, raise_on_vci_error=True)
        return parse_kline_5baud_keywords(resp)

    def kline_send_recv(self, data: bytes, flags: int = 0, wait_s: float = 1.0) -> Optional[DBScarResponse]:
        """Send/receive raw K-Line frame (`61 2F <uint16 BE flags> <data>` via `27 01`)."""
        if self.read_only:
            ok, reason = validate_safe_vehicle_payload(data.hex(), allow_write=False)
            if not ok:
                raise DBScarSafetyBlockedError(reason)
        self.active_protocol = "KLINE_RAW"
        payload = b"\x61\x2F" + (flags & 0xFFFF).to_bytes(2, "big") + data
        return self.send_legacy_cmd(payload, wait_s=wait_s, raise_on_vci_error=True)

    def kwp_send_recv(self, data: bytes, flags: int = 0, wait_s: float = 1.2) -> Optional[DBScarResponse]:
        """Send/receive KWP2000 frame (`61 09` via `27 01`)."""
        if self.read_only:
            ok, reason = validate_safe_vehicle_payload(data.hex(), allow_write=False)
            if not ok:
                raise DBScarSafetyBlockedError(reason)
        self.active_protocol = "ISO_14230_4_KWP"
        payload = b"\x61\x09" + (flags & 0xFFFF).to_bytes(2, "big") + bytes([len(data) & 0xFF]) + data
        return self.send_legacy_cmd(payload, wait_s=wait_s, raise_on_vci_error=True)

    def iso9141_send_recv(self, data: bytes, flags: int = 0, wait_s: float = 1.2) -> Optional[DBScarResponse]:
        """Send/receive ISO 9141-2 frame (`61 10` via `27 01`)."""
        if self.read_only:
            ok, reason = validate_safe_vehicle_payload(data.hex(), allow_write=False)
            if not ok:
                raise DBScarSafetyBlockedError(reason)
        self.active_protocol = "ISO_9141_2"
        payload = b"\x61\x10" + (flags & 0xFFFF).to_bytes(2, "big") + bytes([len(data) & 0xFF]) + data
        return self.send_legacy_cmd(payload, wait_s=wait_s, raise_on_vci_error=True)

    def iso15765_send_recv(
        self,
        tx_id: int,
        rx_id: int,
        data: bytes,
        wait_s: float = 1.5,
    ) -> Optional[DBScarResponse]:
        """Send/receive ISO 15765-4 CAN multi-frame (`62 2A` via `27 01`)."""
        if self.read_only:
            ok, reason = validate_safe_vehicle_payload(data.hex(), allow_write=False)
            if not ok:
                raise DBScarSafetyBlockedError(reason)
        self.active_protocol = "ISO_15765_4_CAN_11B_500K"
        self.active_pin = 6
        tx_bytes = tx_id.to_bytes(4, "big")
        rx_bytes = rx_id.to_bytes(4, "big")
        payload = b"\x62\x2A" + tx_bytes + rx_bytes + len(data).to_bytes(2, "big") + data
        return self.send_legacy_cmd(payload, wait_s=wait_s, raise_on_vci_error=True)

    def get_vin_auto(self, wait_s: float = 3.0) -> Optional[str]:
        """Request automatic VIN scan via Launch opcode `62 15` (`GetVINCodeAuto`)."""
        resp = self.send_legacy_cmd(b"\x62\x15\x00", wait_s=wait_s, raise_on_vci_error=True)
        if not resp:
            return None
        return decode_vin_bytes(resp.data)


# ─── BLE Client (with Linux BlueZ Dual-Mode Bearer.LE1 Support) ───────────────

class DBScarVIIBLE:
    """Async BLE client for Launch DBScar VII using ISSC Transparent UART."""

    def __init__(
        self,
        mac: Optional[str] = None,
        notify_uuid: Optional[str] = None,
        write_uuid: Optional[str] = None,
        strict_checksum: bool = True,
    ) -> None:
        cfg = load_ble_config()
        self.mac = mac or cfg.get("mac", DBSCAR_BLE_MAC)
        self.notify_uuid = notify_uuid or cfg.get("notify_uuid", DBSCAR_BLE_NOTIFY)
        self.write_uuid = write_uuid or cfg.get("write_uuid", DBSCAR_BLE_WRITE)
        self.strict_checksum = strict_checksum
        self._client: Optional[Any] = None
        self._rx_buf = bytearray()
        self._rx_event = asyncio.Event()
        self._counter = 0

    @property
    def is_connected(self) -> bool:
        return bool(self._client and self._client.is_connected)

    async def __aenter__(self) -> "DBScarVIIBLE":
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.disconnect()

    def _on_notify(self, _sender: object, data: bytearray) -> None:
        self._rx_buf.extend(data)
        self._rx_event.set()

    async def _linux_bluez_le_preconnect(self) -> None:
        """Use BlueZ `org.bluez.Bearer.LE1.Connect()` on Linux dual-mode BT chips."""
        try:
            from dbus_fast.aio import MessageBus
            from dbus_fast import BusType

            bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
            dev_path = f"/org/bluez/hci0/dev_{self.mac.upper().replace(':', '_')}"
            intro = await bus.introspect("org.bluez", dev_path)
            if any(iface.name == "org.bluez.Bearer.LE1" for iface in intro.interfaces):
                obj = bus.get_proxy_object("org.bluez", dev_path, intro)
                le = obj.get_interface("org.bluez.Bearer.LE1")
                await le.call_connect()
                await asyncio.sleep(0.5)
        except Exception:
            # Non-Linux or older BlueZ without Bearer.LE1 — continue with standard Bleak
            pass

    async def connect(self) -> None:
        if BleakClient is None or BleakScanner is None:
            raise DBScarConnectionError("Biblioteca 'bleak' não está instalada no ambiente Python.")
        device = await BleakScanner.find_device_by_address(self.mac, timeout=6.0)
        target = device if device is not None else self.mac
        self._client = BleakClient(target, timeout=15.0)
        try:
            await self._client.connect()
        except Exception as exc:
            if "BREDR.ProfileUnavailable" in str(exc):
                await self._linux_bluez_le_preconnect()
                self._client = BleakClient(target, timeout=15.0)
                await self._client.connect()
            else:
                raise DBScarConnectionError(f"Falha ao conectar BLE em {self.mac}: {exc}") from exc
        try:
            await self._client.start_notify(self.notify_uuid, self._on_notify)
        except Exception as exc:
            await self.disconnect()
            raise DBScarConnectionError(
                f"Conectado via BLE em {self.mac}, mas serviço GATT ISSC ({self.notify_uuid}) não disponível "
                f"(verifique se o DBScar VII está alimentado com 12V na tomada OBD-II): {exc}"
            ) from exc

    async def disconnect(self) -> None:
        if self._client and self._client.is_connected:
            try:
                await self._client.stop_notify(self.notify_uuid)
            except Exception:
                pass
            await self._client.disconnect()

    async def send_command(
        self,
        cmd: bytes,
        data: bytes = b"",
        timeout_s: float = 2.0,
        raise_on_vci_error: bool = False,
    ) -> Optional[DBScarResponse]:
        if not self._client or not self._client.is_connected:
            raise DBScarConnectionError("BLE client is not connected.")
        if any(cmd.startswith(prefix) for prefix in BLOCKED_TOPLEVEL_PREFIXES):
            raise DBScarSafetyBlockedError(f"Comando bloqueado por política de segurança: {cmd.hex(' ').upper()}")
        if cmd == b"\x27\x01" and len(data) >= 2 and data[:2] in BLOCKED_LEGACY_SUBOPCODES:
            raise DBScarSafetyBlockedError(f"Subcomando bloqueado: {data[:2].hex(' ').upper()}")

        self._counter = (self._counter + 1) & 0xFF
        pkt = build_packet(cmd, data, counter=self._counter)
        self._rx_buf.clear()
        self._rx_event.clear()
        await self._client.write_gatt_char(self.write_uuid, pkt, response=False)

        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            rem = max(0.05, deadline - time.monotonic())
            try:
                await asyncio.wait_for(self._rx_event.wait(), timeout=rem)
            except asyncio.TimeoutError:
                break
            self._rx_event.clear()
            parsed = parse_packet(bytes(self._rx_buf))
            if parsed is not None:
                if not parsed.checksum_ok and self.strict_checksum:
                    raise DBScarChecksumError(f"Checksum BLE inválido: {parsed.raw.hex(' ').upper()}")
                if parsed.is_error and raise_on_vci_error:
                    if parsed.cmd == b"\x67\x04":
                        raise DBScarAuthRequiredError(parsed.error_message or "67 04")
                    raise DBScarProtocolError(parsed.error_message or parsed.cmd.hex(" ").upper())
                return parsed
        return parse_packet(bytes(self._rx_buf))

    async def get_work_mode(self) -> Dict[str, Any]:
        resp = await self.send_command(b"\x21\x01")
        if not resp:
            raise DBScarTimeoutError("No BLE response to 21 01.")
        mode_byte = resp.data[0] if resp.data else None
        return {
            "mode_byte": mode_byte,
            "mode_hex": f"0x{mode_byte:02X}" if mode_byte is not None else None,
            "authenticated_session_active": (mode_byte is not None and mode_byte != 0x00),
            "checksum_ok": resp.checksum_ok,
        }

    async def get_adapter_info(self) -> dict[str, Any]:
        resp = await self.send_command(b"\x21\x03")
        if not resp:
            raise DBScarTimeoutError("No BLE response to 21 03.")
        strings = _extract_length_prefixed_strings(resp.data)
        return {
            "chip_id": strings[0] if len(strings) > 0 else None,
            "serial_number": strings[1] if len(strings) > 1 else None,
            "checksum_ok": resp.checksum_ok,
        }

    async def get_firmware_versions(self) -> dict[str, Any]:
        resp = await self.send_command(b"\x21\x05")
        if not resp:
            raise DBScarTimeoutError("No BLE response to 21 05.")
        return {"versions": _extract_length_prefixed_strings(resp.data), "checksum_ok": resp.checksum_ok}

    async def read_voltage_mv(self) -> Optional[int]:
        resp = await self.send_command(b"\x27\x01", b"\x40\x01", raise_on_vci_error=True)
        return parse_voltage_mv(resp)


# ─── Bluetooth Classic RFCOMM SPP Client (Linux Native Channel 1, Zero Pairing)

class RFCOMMSerialAdapter:
    """Wraps a Python AF_BLUETOOTH/BTPROTO_RFCOMM socket to satisfy SerialLike."""

    def __init__(self, mac: str, channel: int = 1, timeout: float = 3.0) -> None:
        self.mac = mac
        self.channel = channel
        self.timeout = timeout
        self.dtr = True
        self.rts = True
        self._sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
        self._sock.settimeout(timeout)
        self._sock.connect((mac, channel))
        self.is_open = True

    @property
    def in_waiting(self) -> int:
        return 0

    def write(self, data: bytes) -> int:
        self._sock.sendall(data)
        return len(data)

    def flush(self) -> None:
        pass

    def read(self, size: int = 1) -> bytes:
        try:
            self._sock.settimeout(0.05)
            return self._sock.recv(max(size, 512))
        except socket.timeout:
            return b""

    def reset_input_buffer(self) -> None:
        try:
            self._sock.settimeout(0.01)
            while True:
                chunk = self._sock.recv(512)
                if not chunk:
                    break
        except Exception:
            pass

    def close(self) -> None:
        self.is_open = False
        try:
            self._sock.close()
        except Exception:
            pass


class DBScarVIIRFCOMM(DBScarVII):
    """Bluetooth Classic SPP (RFCOMM Channel 1) client for Launch DBScar VII on Linux."""

    def __init__(
        self,
        mac: Optional[str] = None,
        channel: int = 1,
        timeout: float = 2.0,
        strict_checksum: bool = True,
        read_only: bool = True,
    ) -> None:
        cfg = load_ble_config()
        self.mac = mac or cfg.get("mac", DBSCAR_BLE_MAC)
        self.channel = channel

        def _rfcomm_factory(**_kw: Any) -> RFCOMMSerialAdapter:
            return RFCOMMSerialAdapter(self.mac, channel=self.channel, timeout=max(3.0, timeout))

        super().__init__(
            port=f"bt://{self.mac}:ch{self.channel}",
            baudrate=115200,
            timeout=timeout,
            serial_factory=_rfcomm_factory,
            strict_checksum=strict_checksum,
            read_only=read_only,
        )

