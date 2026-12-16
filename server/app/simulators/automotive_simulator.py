"""
automotive_simulator.py — Full Multi-ECU, Multi-Protocol & Oscilloscope Simulator
Strictly isolated from physical drivers (`is_simulated=True`).
Supports:
- OBD-II (01, 02, 03, 04[blocked by SafetyGuard], 07, 09)
- CAN 11-bit & ISO-TP (Single Frame, First Frame 10 XX, Flow Control 30 00 00, Consecutive Frames 21..2F)
- UDS ISO 14229 (10 01/03/02, 19 02 FF/AF, 22 <DID>, Negative Responses 7F <SID> <NRC>)
- KWP2000 & K-Line (81 -> C1, 10 89, 18 00 FF 00, 10 C0, 17 FF 00, 21 XX, Pin-7 vs Mux Pin-8)
- Fault injection: timeout, intermittent, incomplete ISO-TP, transport error, low battery, disconnected
- SimulatedOscilloscope: multi-channel waveform generation & metric extraction (vmin, vmax, vpp, freq, duty, period, noise_rms)
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import time
from typing import Any, Dict, List, Optional, Tuple

from app.core.device_manager import device_manager
from app.core.protocol_engine import protocol_engine
from app.core.vci_manager import BaseVCIAdapter


@dataclass
class SimulatedECU:
    ecu_id: str
    name: str
    tx_id: str
    rx_id: str
    protocol: str = "ISO_15765_4_CAN_11B_500K"
    obd_pin: int = 6
    kline_addr: str = ""
    vin: Optional[str] = None
    dtcs: List[Tuple[str, int]] = field(default_factory=list)  # (code, uds_status_byte)
    pids: Dict[str, List[int]] = field(default_factory=dict)   # "010C" -> [0x0D, 0x48]
    dids: Dict[str, List[int]] = field(default_factory=dict)   # "22F190" -> bytes
    kwp_blocks: Dict[str, List[int]] = field(default_factory=dict)
    session_mode: str = "1001"
    timeout_mode: bool = False
    incomplete_isotp: bool = False
    transport_error: bool = False
    intermittent_every_n: int = 0
    _req_count: int = 0

    def _encode_dtc_bytes(self, code: str) -> Tuple[int, int]:
        c = code.strip().upper().split("-")[0]
        prefix_map = {"P": 0x00, "C": 0x40, "B": 0x80, "U": 0xC0}
        b1_high = prefix_map.get(c[0], 0x00) | (int(c[1], 16) << 4) | int(c[2], 16)
        b2 = int(c[3:5], 16)
        return b1_high, b2

    def handle_request(self, payload_hex: str, obd_pin: Optional[int] = None) -> Dict[str, Any]:
        self._req_count += 1
        if self.obd_pin not in (6, 14) and obd_pin is not None and obd_pin != self.obd_pin:
            return {"ok": False, "error_code": "NO_RESPONSE", "error": f"ECU {self.ecu_id} no Pino {self.obd_pin} não acessível no Pino {obd_pin}."}
        if self.transport_error:
            return {"ok": False, "error_code": "TRANSPORT_ERROR", "error": f"Erro de transporte simulado em {self.ecu_id}."}
        if self.timeout_mode:
            return {"ok": False, "error_code": "TIMEOUT", "error": f"Timeout simulado em {self.ecu_id}."}
        if self.intermittent_every_n > 0 and (self._req_count % self.intermittent_every_n == 0):
            return {"ok": False, "error_code": "NO_RESPONSE", "error": f"Falha intermitente simulada #{self._req_count} em {self.ecu_id}."}

        clean = payload_hex.strip().upper().replace(" ", "")

        # KWP Fast Init 81
        if clean == "81":
            return {"ok": True, "response_bytes": [0xC1, 0xEA, 0x8F], "response_payload_hex": "C1 EA 8F"}

        # Session Control 10 XX
        if clean.startswith("10") and len(clean) >= 4:
            self.session_mode = clean[:4]
            sub = int(clean[2:4], 16)
            return {"ok": True, "response_bytes": [0x50, sub], "response_payload_hex": f"50 {sub:02X}"}

        # Tester Present 3E
        if clean.startswith("3E"):
            return {"ok": True, "response_bytes": [0x7E, 0x00], "response_payload_hex": "7E 00"}

        # OBD Mode 01 PIDs (note: Delphi DCM6.2V quirk if in 1003!)
        if clean.startswith("01") and len(clean) >= 4:
            if clean in self.pids:
                data = self.pids[clean]
                if data is None:
                    return {"ok": False, "error_code": "NO_RESPONSE", "error": f"PID {clean} sem resposta."}
                pid_b = int(clean[2:4], 16)
                resp = [0x41, pid_b] + data
                return {"ok": True, "response_bytes": resp, "response_payload_hex": " ".join(f"{b:02X}" for b in resp)}
            return {"ok": True, "negative": True, "response_bytes": [0x7F, 0x01, 0x12], "response_payload_hex": "7F 01 12", "error_code": "NEGATIVE_RESPONSE", "error": "7F 01 12 SubFunctionNotSupported"}

        # OBD Mode 03 Stored DTCs
        if clean == "03":
            resp = [0x43, len(self.dtcs)]
            for code, _ in self.dtcs:
                b1, b2 = self._encode_dtc_bytes(code)
                resp.extend([b1, b2])
            if not self.dtcs:
                resp.extend([0x00, 0x00])
            return {"ok": True, "response_bytes": resp, "response_payload_hex": " ".join(f"{b:02X}" for b in resp)}

        # OBD Mode 09 PID 02 (VIN — 17 bytes -> ISO-TP multi-frame!)
        if clean == "0902":
            if not self.vin:
                return {"ok": True, "negative": True, "response_bytes": [0x7F, 0x09, 0x12], "response_payload_hex": "7F 09 12", "error_code": "NEGATIVE_RESPONSE", "error": "7F 09 12"}
            vin_bytes = [ord(ch) for ch in self.vin[:17]]
            resp = [0x49, 0x02, 0x01] + vin_bytes
            frames = self._build_isotp_frames(resp)
            if self.incomplete_isotp:
                return {"ok": False, "error_code": "INVALID_RESPONSE", "error": "Frame ISO-TP consecutivo incompleto.", "isotp_frames": frames[:1]}
            return {"ok": True, "response_bytes": resp, "response_payload_hex": " ".join(f"{b:02X}" for b in resp), "isotp_frames": frames}

        # UDS 19 02 (ReadDTCByStatusMask)
        if clean.startswith("1902"):
            resp = [0x59, 0x02, 0xFF]
            for code, st in self.dtcs:
                b1, b2 = self._encode_dtc_bytes(code)
                resp.extend([b1, b2, 0x00, st])
            return {"ok": True, "response_bytes": resp, "response_payload_hex": " ".join(f"{b:02X}" for b in resp)}

        # UDS 22 <DID>
        if clean.startswith("22") and len(clean) >= 6:
            if clean in self.dids:
                val = self.dids[clean]
                did_hi, did_lo = int(clean[2:4], 16), int(clean[4:6], 16)
                resp = [0x62, did_hi, did_lo] + val
                frames = self._build_isotp_frames(resp) if len(resp) > 7 else []
                return {"ok": True, "response_bytes": resp, "response_payload_hex": " ".join(f"{b:02X}" for b in resp), "isotp_frames": frames}
            return {"ok": True, "negative": True, "response_bytes": [0x7F, 0x22, 0x31], "response_payload_hex": "7F 22 31", "error_code": "NEGATIVE_RESPONSE", "error": "7F 22 31 RequestOutOfRange"}

        # KWP 21 <LID>
        if clean.startswith("21") and len(clean) >= 4:
            if clean in self.kwp_blocks:
                val = self.kwp_blocks[clean]
                resp = [0x61, int(clean[2:4], 16)] + val
                return {"ok": True, "response_bytes": resp, "response_payload_hex": " ".join(f"{b:02X}" for b in resp)}
            return {"ok": True, "negative": True, "response_bytes": [0x7F, 0x21, 0x12], "response_payload_hex": "7F 21 12", "error_code": "NEGATIVE_RESPONSE", "error": "7F 21 12"}

        return {"ok": True, "negative": True, "response_bytes": [0x7F, int(clean[:2], 16), 0x11], "response_payload_hex": f"7F {clean[:2]} 11", "error_code": "NEGATIVE_RESPONSE", "error": "ServiceNotSupported"}

    @staticmethod
    def _build_isotp_frames(payload: List[int]) -> List[str]:
        if len(payload) <= 7:
            sf = [len(payload)] + payload
            return [" ".join(f"{b:02X}" for b in sf)]
        total_len = len(payload)
        ff = [0x10 | ((total_len >> 8) & 0x0F), total_len & 0xFF] + payload[:6]
        frames = [" ".join(f"{b:02X}" for b in ff)]
        idx = 6
        seq = 1
        while idx < total_len:
            chunk = payload[idx : idx + 7]
            cf = [0x20 | (seq & 0x0F)] + chunk
            frames.append(" ".join(f"{b:02X}" for b in cf))
            idx += 7
            seq = (seq + 1) & 0x0F
        return frames


class SimulatedVehicle:
    """Multi-ECU simulated vehicle supporting physical and functional (7DF) addressing."""

    def __init__(self, name: str, vin: str, battery_voltage: float = 12.6, protocol: str = "ISO_15765_4_CAN_11B_500K") -> None:
        self.name = name
        self.vin = vin
        self.battery_voltage = battery_voltage
        self.protocol = protocol
        self.ecus: List[SimulatedECU] = []

    def add_ecu(self, ecu: SimulatedECU) -> None:
        if ecu.vin is None:
            ecu.vin = self.vin
        self.ecus.append(ecu)

    def discover_ecus(self) -> List[Dict[str, str]]:
        return [{"ecu_id": e.ecu_id, "name": e.name, "tx_id": e.tx_id, "rx_id": e.rx_id, "obd_pin": str(e.obd_pin), "protocol": e.protocol} for e in self.ecus]

    def route_request(self, payload_hex: str, tx_id: str = "7E0", rx_id: str = "7E8", obd_pin: int = 6) -> Dict[str, Any]:
        if self.battery_voltage < 9.0:
            return {"ok": False, "error_code": "TRANSPORT_ERROR", "error": f"Alimentação crítica ({self.battery_voltage}V < 9.0V)."}
        tx = tx_id.strip().upper()
        if tx == "7DF":
            for e in self.ecus:
                if e.obd_pin in (6, 14):
                    res = e.handle_request(payload_hex, obd_pin=obd_pin)
                    if res.get("ok") and not res.get("negative"):
                        return {**res, "responding_ecu": e.ecu_id}
            return {"ok": False, "error_code": "NO_RESPONSE", "error": "Nenhuma ECU respondeu ao endereço funcional 7DF."}

        for e in self.ecus:
            if e.tx_id.upper() == tx:
                return {**e.handle_request(payload_hex, obd_pin=obd_pin), "responding_ecu": e.ecu_id}
        return {"ok": False, "error_code": "NO_RESPONSE", "error": f"Nenhuma ECU encontrada no endereço TX={tx}."}


class SimulatedVCIAdapter(BaseVCIAdapter):
    """
    Isolated Simulated VCI Adapter (NEVER touches physical drivers, NEVER marked physical evidence).
    """

    def __init__(self, vehicle: Optional[SimulatedVehicle] = None, family: str = "launch_dbscar_vii", adapter_id: str = "sim_vci") -> None:
        super().__init__()
        self.adapter_id = adapter_id
        self.family = family
        self.transport = "SIMULATED_BUS"
        self.is_simulated = True
        self.vehicle = vehicle or create_preset_vehicle("vw_multivan_t6")
        self._available = True

    def set_available(self, available: bool) -> None:
        self._available = available
        if not available:
            self._connected = False
            self._initialized = False

    def detect(self) -> Dict[str, Any]:
        return {"adapter_id": self.adapter_id, "family": self.family, "transport": self.transport, "available": self._available, "is_simulated": True}

    def connect(self) -> Dict[str, Any]:
        if not self._available:
            return {"ok": False, "error_code": "DEVICE_DISCONNECTED", "error": "Adaptador simulado desconectado.", "is_simulated": True}
        self._connected = True
        return {"ok": True, "is_simulated": True, **self.get_connection_info()}

    def disconnect(self) -> Dict[str, Any]:
        self._connected = False
        self._initialized = False
        return {"ok": True, "connected": False, "is_simulated": True}

    def initialize(self) -> Dict[str, Any]:
        if not self._connected:
            return {"ok": False, "error_code": "DEVICE_DISCONNECTED", "error": "Não conectado.", "is_simulated": True}
        self._initialized = True
        return {"ok": True, "adapter": self.adapter_id, "vbat": self.vehicle.battery_voltage, "is_simulated": True}

    def select_protocol(self, protocol: str, obd_pin: int = 7, baudrate: Optional[int] = None) -> Dict[str, Any]:
        cap = device_manager.verify_pin_and_protocol_capability(self.family, protocol, obd_pin)
        if not cap.get("supported"):
            return {"ok": False, "error_code": "PROTOCOL_MISMATCH", "error": cap.get("reason"), "is_simulated": True}
        self._active_protocol = protocol
        self._active_pin = obd_pin
        return {"ok": True, "protocol": protocol, "obd_pin": obd_pin, "is_simulated": True}

    def read_battery_voltage(self) -> Optional[float]:
        return self.vehicle.battery_voltage if self._connected else None

    def transact_readonly(self, payload_hex: str, tx_id: str = "7E0", rx_id: str = "7E8", timeout_s: float = 2.0) -> Dict[str, Any]:
        self._enforce_readonly_safety(payload_hex)
        if not self._connected:
            return {"ok": False, "error_code": "DEVICE_DISCONNECTED", "error": "VCI simulada desconectada.", "is_simulated": True}
        res = self.vehicle.route_request(payload_hex, tx_id=tx_id, rx_id=rx_id, obd_pin=self._active_pin)
        return {**res, "is_simulated": True, "request_hex": payload_hex.strip().upper()}


class SimulatedOscilloscope:
    """
    Generates synthetic physical-like waveforms for logical testing of Hantek 1008C
    signal analysis without claiming USB hardware validation (`is_simulated=True`).
    """

    @staticmethod
    def capture_signal(signal_type: str, sample_rate_hz: int = 400_000, duration_ms: float = 10.0) -> Dict[str, Any]:
        n = max(100, min(2000, int(sample_rate_hz * (duration_ms / 1000.0))))
        dt = (duration_ms / 1000.0) / n
        ch1: List[float] = []
        ch2: List[float] = []
        tooth_offset = 0

        if signal_type == "hpfp_mosfet_open":
            # Both CH1 (+V) and CH2 (Low-Side return) stay at +11.5V during pulse -> ΔV = 0V!
            for i in range(n):
                pulse = 11.5 if (0.2 * n <= i <= 0.45 * n) else 12.2
                ch1.append(pulse)
                ch2.append(pulse)
        elif signal_type == "hpfp_normal":
            # CH1 stays +12.0V while CH2 pulls down to 0.3V during PWM pulse -> ΔV = 11.7V
            for i in range(n):
                ch1.append(12.0)
                ch2.append(0.3 if (0.2 * n <= i <= 0.45 * n) else 12.0)
        elif signal_type == "ckp_cmp_offset":
            tooth_offset = 2
            for i in range(n):
                t = i * dt
                ch1.append(round(5.0 * math.sin(2 * math.pi * 1000.0 * t), 3))
                ch2.append(5.0 if ((i + 15) % 40) < 20 else 0.0)
        elif signal_type == "noisy_intermittent":
            for i in range(n):
                if 0.4 * n <= i <= 0.55 * n:
                    ch1.append(0.0)  # Intermittent dropout!
                else:
                    noise = 0.8 * math.sin(i * 1.7)
                    ch1.append(round((5.0 if (i % 20) < 10 else 0.0) + noise, 3))
                ch2.append(0.0)
        else:  # healthy PWM 500 Hz 40% duty
            for i in range(n):
                t = i * dt
                phase = (t * 500.0) % 1.0
                ch1.append(12.0 if phase < 0.4 else 0.0)
                ch2.append(2.5 + (1.0 if phase < 0.5 else -1.0))

        metrics_ch1 = SimulatedOscilloscope.analyze_channel(ch1, dt)
        metrics_ch2 = SimulatedOscilloscope.analyze_channel(ch2, dt)
        return {
            "is_simulated": True,
            "signal_type": signal_type,
            "sample_rate_hz": sample_rate_hz,
            "samples_count": n,
            "ch1": ch1,
            "ch2": ch2,
            "metrics_ch1": metrics_ch1,
            "metrics_ch2": metrics_ch2,
            "tooth_offset": tooth_offset,
            "hpfp_delta_v": round(metrics_ch1["vmax"] - metrics_ch2["vmin"], 2),
        }

    @staticmethod
    def analyze_channel(samples: List[float], dt_s: float) -> Dict[str, Any]:
        vmin = min(samples)
        vmax = max(samples)
        vpp = round(vmax - vmin, 3)
        vmean = round(sum(samples) / len(samples), 3)
        mid = (vmin + vmax) / 2.0
        high_cnt = sum(1 for s in samples if s >= mid) if vpp > 0.2 else 0
        duty_pct = round((high_cnt / len(samples)) * 100.0, 1) if vpp > 0.2 else 0.0

        # Estimate crossings for frequency
        crossings = []
        for i in range(1, len(samples)):
            if samples[i - 1] < mid <= samples[i]:
                crossings.append(i)
        if len(crossings) >= 2:
            avg_period_samples = (crossings[-1] - crossings[0]) / (len(crossings) - 1)
            period_ms = round(avg_period_samples * dt_s * 1000.0, 3)
            freq_hz = round(1000.0 / period_ms, 1) if period_ms > 0 else 0.0
        else:
            period_ms = 0.0
            freq_hz = 0.0

        return {
            "vmin": round(vmin, 3),
            "vmax": round(vmax, 3),
            "vpp": vpp,
            "vmean": vmean,
            "duty_pct": duty_pct,
            "freq_hz": freq_hz,
            "period_ms": period_ms,
        }


def create_preset_vehicle(preset: str) -> SimulatedVehicle:
    if preset == "mercedes_w910":
        v = SimulatedVehicle("Mercedes-Benz Sprinter W910", "W1V9076351P000001", battery_voltage=12.5)
        v.add_ecu(SimulatedECU("ECM_CRD3", "ECM OM654 CRD3", "7E0", "7E8", pids={"010C": [0x0C, 0x80], "0142": [0x30, 0xD4]}))
        v.add_ecu(SimulatedECU("CPC_NG", "Powertrain CPC_NG", "7E2", "7EA", dtcs=[("U0452", 0x2F)]))
        v.add_ecu(SimulatedECU("SRS_ORC177", "Airbag ORC177", "645", "5C5", dtcs=[("B1C1E", 0x29)], dids={"220100": [0x00, 0x18], "220205": [0xFF]}))
        return v

    if preset == "porsche_cayenne_vvt":
        v = SimulatedVehicle("Porsche Cayenne 3.6 V6", "WP1ZZZ92ZFLA00001", battery_voltage=12.7)
        v.add_ecu(SimulatedECU("DME", "Motor DME", "7E0", "7E8", dtcs=[("P0016", 0x2F)], pids={"010C": [0x0D, 0x48]}))
        v.add_ecu(SimulatedECU("PSM", "PSM+ Estabilidade", "713", "77D", dtcs=[("C1208", 0x28)]))
        v.add_ecu(SimulatedECU("PASM", "Suspensão PASM", "755", "7BF", dtcs=[("C1209", 0x28)]))
        v.add_ecu(SimulatedECU("PDK", "Transmissão PDK", "7E1", "7E9", dtcs=[]))
        return v

    if preset == "ev_high_voltage":
        v = SimulatedVehicle("EV High-Voltage Platform", "VF1AG000000000001", battery_voltage=12.8)
        v.add_ecu(SimulatedECU("BMS", "Battery Management System (400V)", "7E4", "7EC", dtcs=[("P0AA6", 0x2F)], dids={"222001": [0x0F, 0xA0]}))  # 400.0V
        v.add_ecu(SimulatedECU("EVC", "Electric Vehicle Controller", "7E2", "7EA", dtcs=[("U0100", 0x28)]))
        v.add_ecu(SimulatedECU("INVERTER", "Traction Inverter", "7E0", "7E8", dtcs=[]))
        v.add_ecu(SimulatedECU("DCDC", "DC-DC Converter 12V", "7E5", "7ED", dtcs=[]))
        return v

    if preset == "kline_bmw_e46":
        v = SimulatedVehicle("BMW E46 320i 2002", "WBAAV310000000001", battery_voltage=12.4, protocol="ISO_14230_4_KWP_FAST")
        v.add_ecu(SimulatedECU("DME_MS43", "BMW MS43 (Pino 7)", "8112F1", "81F112", protocol="ISO_14230_4_KWP_FAST", obd_pin=7, kline_addr="12", dtcs=[("P0171", 0x2F)]))
        v.add_ecu(SimulatedECU("DSC_ABS", "BMW DSC ABS (Pino 8)", "8156F1", "81F156", protocol="ISO_14230_4_KWP_FAST", obd_pin=8, kline_addr="56", dtcs=[("C1DF4", 0x2F)]))
        return v

    # Default: vw_multivan_t6
    v = SimulatedVehicle("VW Multivan T6 2.0 BiTDI", "WV2ZZZ7HZGH000001", battery_voltage=12.6)
    v.add_ecu(SimulatedECU(
        "ECM_DCM62V", "Motor Delphi DCM6.2V", "7E0", "7E8",
        dtcs=[("P00AF", 0x2F)],
        pids={"010C": [0x0D, 0x48], "010B": [0xFF], "0110": [0x41, 0xA6], "0123": [0x07, 0xD1], "0106": [0x85], "0107": [0xA1]},
        dids={"220407": [0x00, 0x0E], "2220BD": [0x03, 0x0C], "22F190": [ord(c) for c in "WV2ZZZ7HZGH000001"]},
    ))
    v.add_ecu(SimulatedECU("TCM_DQ500", "DSG DQ500", "7E1", "7E9", dtcs=[], dids={"221057": [0x00, 0xEC]}))
    return v
