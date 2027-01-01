"""
teltonika_fmc650.py — Decodificador Teltonika FMC650 (Codec 8 Extended 0x8E) + FMS / SAE J1939 (DM1/DM2 & Telltales)
Projetado para caminhões pesados europeus (Volvo, Scania, Mercedes Actros, MAN, DAF, Iveco, Renault Trucks)
com foco em prevenção de danos graves de motor para frotas de logística.
"""

from __future__ import annotations

import re
import struct
from typing import Any, Dict, List, Optional, Tuple


# ─── AVL IDs Oficiais do Teltonika FMC650 (Codec 8 Extended — 2 bytes) ────────
AVL_IDS = {
    10349: "mil_indicator",
    10428: "telltale_block_0",
    10429: "telltale_block_1",
    10430: "telltale_block_2",
    10431: "telltale_block_3",
    10455: "adblue_level_pct",
    10493: "dtc_dm1_count",
    10494: "dtc_dm1_list",
    10495: "dtc_dm2_count",
    10496: "dtc_dm2_list",
    # Parâmetros FMS / CAN comuns
    81: "wheel_speed_kmh",
    85: "engine_rpm",
    115: "coolant_temp_c",
    200: "oil_pressure_kpa",
    66: "external_voltage_mv",
}

# Estados FMS Telltale (3 bits por indicador no padrão FMS / PGN 0x00FD7D)
TELLTALE_STATES = {
    0: "OFF",
    1: "RED",
    2: "YELLOW",
    3: "INFO",
    7: "NOT_AVAILABLE",
}

# Mapeamento simplificado dos indicadores críticos nos blocos FMS 0 e 1
FMS_BLOCK0_LAMPS = {
    0: "cooling_air_conditioning",
    1: "high_beam",
    2: "low_beam",
    3: "turn_signals",
    4: "hazard_warning",
    5: "engine_coolant_temperature",
    6: "engine_oil_pressure",
    7: "battery_alternator",
    8: "brake_failure_ebs",
    9: "parking_brake",
}

FMS_BLOCK1_LAMPS = {
    0: "engine_mil",
    1: "dpf_exhaust_filter",
    2: "adblue_scr_emissions",
    3: "retarder_active",
    4: "abs_warning",
    5: "transmission_fault",
    6: "engine_coolant_level",
}

FMS_BLOCK2_LAMPS = {
    0: "fuel_level_low",
    1: "air_filter_clogged",
    2: "brake_pad_wear",
    3: "cab_tilt_warning",
    4: "suspension_fault",
}

FMS_BLOCK3_LAMPS = {
    0: "tire_pressure_tpms",
    1: "tachograph_fault",
    2: "trailer_abs_warning",
    3: "lane_departure_adas",
}
OPERATIONAL_TAGS: Dict[str, Dict[str, Any]] = {
    "VERMELHA": {
        "code": "VERMELHA",
        "emoji": "🔴",
        "color_hex": "#ef4444",
        "label": "ETIQUETA VERMELHA — PARAR IMEDIATAMENTE",
        "decision": "PARAR O VEÍCULO IMEDIATAMENTE em local seguro e desligar o motor por risco de romper o motor ou falha grave de segurança.",
        "must_stop_immediately": True,
        "authorized_workshop_required": True,
        "can_finish_shift": False,
    },
    "LARANJA": {
        "code": "LARANJA",
        "emoji": "🟠",
        "color_hex": "#f97316",
        "label": "ETIQUETA LARANJA — IR DIRETO AO TALLER AUTORIZADO",
        "decision": "CONTINUAR COM PRECAUÇÃO DIRETO PARA UM TALLER AUTORIZADO pela empresa cliente (não iniciar nova entrega nem forçar o motor).",
        "must_stop_immediately": False,
        "authorized_workshop_required": True,
        "can_finish_shift": False,
    },
    "AMARELA": {
        "code": "AMARELA",
        "emoji": "🟡",
        "color_hex": "#eab308",
        "label": "ETIQUETA AMARELA — TERMINAR TURNO E LEVAR AO TALLER",
        "decision": "PODE TERMINAR O TURNO com o caminhão normalmente e levar ao taller ao concluir a rota.",
        "must_stop_immediately": False,
        "authorized_workshop_required": False,
        "can_finish_shift": True,
    },
    "VERDE": {
        "code": "VERDE",
        "emoji": "🟢",
        "color_hex": "#10b981",
        "label": "ETIQUETA VERDE — OPERAÇÃO NORMAL",
        "decision": "Operação normal — nenhuma intervenção necessária.",
        "must_stop_immediately": False,
        "authorized_workshop_required": False,
        "can_finish_shift": True,
    },
}

_ORANGE_YELLOW_LAMPS = {
    "brake_failure_ebs",
    "transmission_fault",
    "abs_warning",
    "battery_alternator",
    "engine_coolant_temperature",
    "engine_oil_pressure",
    "engine_coolant_level",
}

J1939_SPN_CATALOG: Dict[int, Dict[str, Any]] = {
    100: {
        "name": "Pressão de Óleo do Motor (Engine Oil Pressure)",
        "critical_fmis": {1, 18, 4},
        "severity": "CRITICO_PARADA",
        "tag": "VERMELHA",
        "damage_prevented_eur": "15.000 € – 35.000 € (motor fundido / bronzinas / virabrequim)",
        "driver_action": "PARADA IMEDIATA em local seguro e desligar o motor! Não continuar rodando.",
        "workshop_action": "Verificar nível/bomba de óleo, válvula de alívio, filtro e sensor de pressão com manômetro mecânico.",
    },
    110: {
        "name": "Temperatura do Líquido de Arrefecimento (Engine Coolant Temp)",
        "critical_fmis": {0, 16},
        "severity": "CRITICO_PARADA",
        "tag": "VERMELHA",
        "damage_prevented_eur": "8.000 € – 22.000 € (junta queimada / cabeçote empenado)",
        "driver_action": "PARAR imediatamente, aguardar resfriamento sem abrir o reservatório e acionar assistência.",
        "workshop_action": "Inspecionar vazamento, válvula termostática, bomba d'água, visco-embreagem/ventoinha e radiador.",
    },
    111: {
        "name": "Nível do Líquido de Arrefecimento (Engine Coolant Level)",
        "critical_fmis": {1, 18},
        "severity": "CRITICO_PARADA",
        "tag": "VERMELHA",
        "damage_prevented_eur": "8.000 € – 20.000 € (superaquecimento por falta de líquido)",
        "driver_action": "PARAR o caminhão imediatamente e verificar vazamento visível no sistema de arrefecimento.",
        "workshop_action": "Teste de estanqueidade sob pressão, mangueiras, vaso de expansão e trocador EGR.",
    },
    117: {
        "name": "Pressão de Ar do Freio Primário (Brake Primary Air Pressure)",
        "critical_fmis": {1, 18},
        "severity": "CRITICO_PARADA",
        "tag": "VERMELHA",
        "damage_prevented_eur": "Acidente grave / perda total de frenagem",
        "driver_action": "PARADA IMEDIATA em área segura! Risco crítico de perda de freios.",
        "workshop_action": "Inspecionar compressor de ar, válvula secadora APU, reservatórios e vazamento de linhas pneumáticas.",
    },
    118: {
        "name": "Pressão de Ar do Freio Secundário (Brake Secondary Air Pressure)",
        "critical_fmis": {1, 18},
        "severity": "CRITICO_PARADA",
        "tag": "VERMELHA",
        "damage_prevented_eur": "Acidente grave / perda de frenagem",
        "driver_action": "PARADA IMEDIATA em área segura! Pressão pneumática crítica.",
        "workshop_action": "Verificar circuito pneumático secundário, válvulas de proteção e vazamentos.",
    },
    157: {
        "name": "Pressão da Linha Common Rail (Injector Metering Rail 1)",
        "critical_fmis": {0, 1, 16, 18},
        "severity": "CRITICO_PARADA",
        "tag": "VERMELHA",
        "damage_prevented_eur": "4.000 € – 12.000 € (bomba de alta pressão / bicos injetores)",
        "driver_action": "PARAR em área segura imediatamente se houver perda de potência ou ruído metálico.",
        "workshop_action": "Verificar filtro de diesel, limalha na bomba de alta, válvula IMV/DRV e retorno dos injetores.",
    },
    102: {
        "name": "Pressão do Coletor de Admissão / Turbo (Boost Pressure)",
        "critical_fmis": {0, 1, 16, 18},
        "severity": "PREVENTIVA",
        "tag": "LARANJA",
        "damage_prevented_eur": "2.500 € – 6.000 € (turbocompressor / intercooler)",
        "driver_action": "Seguir com precaução DIRETO ao taller autorizado evitando carga máxima e subidas fortes.",
        "workshop_action": "Testar vazamento no intercooler/mangueiras, atuador VGT e sensor MAP.",
    },
    168: {
        "name": "Tensão de Bateria / Alternador (Battery Potential)",
        "critical_fmis": {0, 1, 3, 4},
        "severity": "PREVENTIVA",
        "tag": "LARANJA",
        "damage_prevented_eur": "800 € – 3.000 € (pane elétrica em rota / danos a ECUs por sobretensão)",
        "driver_action": "Seguir DIRETO ao taller autorizado; se tensão > 29.5V ou < 22V (24V), parar com segurança.",
        "workshop_action": "Testar alternador 24V, regulador, baterias e pontos de aterramento do chassi.",
    },
    651: {
        "name": "Injetor Diesel Cilindro 1 (Injector Cylinder 1)",
        "critical_fmis": {3, 4, 5, 7},
        "severity": "PREVENTIVA",
        "tag": "LARANJA",
        "damage_prevented_eur": "4.500 € – 12.000 € (pistão furado / cilindro lavado / DPF derretido)",
        "driver_action": "Evitar alta carga e seguir DIRETO ao taller autorizado para não danificar pistão/DPF.",
        "workshop_action": "Teste de balanço/retorno de injetores e chicote elétrico do cilindro 1.",
    },
    652: {
        "name": "Injetor Diesel Cilindro 2 (Injector Cylinder 2)",
        "critical_fmis": {3, 4, 5, 7},
        "severity": "PREVENTIVA",
        "tag": "LARANJA",
        "damage_prevented_eur": "4.500 € – 12.000 € (pistão furado / cilindro lavado / DPF derretido)",
        "driver_action": "Evitar alta carga e seguir DIRETO ao taller autorizado.",
        "workshop_action": "Teste de balanço/retorno de injetores e chicote elétrico do cilindro 2.",
    },
    653: {
        "name": "Injetor Diesel Cilindro 3 (Injector Cylinder 3)",
        "critical_fmis": {3, 4, 5, 7},
        "severity": "PREVENTIVA",
        "tag": "LARANJA",
        "damage_prevented_eur": "4.500 € – 12.000 € (pistão furado / cilindro lavado / DPF derretido)",
        "driver_action": "Evitar alta carga e seguir DIRETO ao taller autorizado.",
        "workshop_action": "Teste de balanço/retorno de injetores e chicote elétrico do cilindro 3.",
    },
    654: {
        "name": "Injetor Diesel Cilindro 4 (Injector Cylinder 4)",
        "critical_fmis": {3, 4, 5, 7},
        "severity": "PREVENTIVA",
        "tag": "LARANJA",
        "damage_prevented_eur": "4.500 € – 12.000 € (pistão furado / cilindro lavado / DPF derretido)",
        "driver_action": "Evitar alta carga e seguir DIRETO ao taller autorizado.",
        "workshop_action": "Teste de balanço/retorno de injetores e chicote elétrico do cilindro 4.",
    },
    655: {
        "name": "Injetor Diesel Cilindro 5 (Injector Cylinder 5)",
        "critical_fmis": {3, 4, 5, 7},
        "severity": "PREVENTIVA",
        "tag": "LARANJA",
        "damage_prevented_eur": "4.500 € – 12.000 € (pistão furado / cilindro lavado / DPF derretido)",
        "driver_action": "Evitar alta carga e seguir DIRETO ao taller autorizado.",
        "workshop_action": "Teste de balanço/retorno de injetores e chicote elétrico do cilindro 5.",
    },
    656: {
        "name": "Injetor Diesel Cilindro 6 (Injector Cylinder 6)",
        "critical_fmis": {3, 4, 5, 7},
        "severity": "PREVENTIVA",
        "tag": "LARANJA",
        "damage_prevented_eur": "4.500 € – 12.000 € (pistão furado / cilindro lavado / DPF derretido)",
        "driver_action": "Evitar alta carga e seguir DIRETO ao taller autorizado.",
        "workshop_action": "Teste de balanço/retorno de injetores e chicote elétrico do cilindro 6.",
    },
    3251: {
        "name": "Pressão Diferencial do DPF (Aftertreatment DPF Diff Pressure)",
        "critical_fmis": {0, 16, 15},
        "severity": "PREVENTIVA",
        "tag": "LARANJA",
        "damage_prevented_eur": "3.000 € – 7.500 € (filtro DPF saturado / contrapressão no turbo)",
        "driver_action": "Seguir DIRETO ao taller autorizado antes do bloqueio de velocidade (limp-mode).",
        "workshop_action": "Checar saturação de fuligem, regeneração forçada, sensor diferencial e tubulações.",
    },
    3719: {
        "name": "Carga de Fuligem no DPF (DPF Soot Load)",
        "critical_fmis": {0, 15, 16},
        "severity": "PREVENTIVA",
        "tag": "LARANJA",
        "damage_prevented_eur": "3.000 € – 7.500 € (entupimento irreversível do DPF)",
        "driver_action": "Seguir DIRETO ao taller autorizado antes de entrar em modo de emergência severo.",
        "workshop_action": "Executar regeneração assistida ou limpeza térmica do DPF e checar injetor dosador.",
    },
    4364: {
        "name": "Eficiência do Catalisador SCR / AdBlue (SCR Conversion Efficiency)",
        "critical_fmis": {1, 18},
        "severity": "PREVENTIVA",
        "tag": "LARANJA",
        "damage_prevented_eur": "2.000 € – 5.000 € (guincho por limitação de 20 km/h em rota)",
        "driver_action": "Seguir DIRETO ao taller autorizado antes da limitação severa de velocidade.",
        "workshop_action": "Testar injetor de ureia, bomba AdBlue, sensores NOx e qualidade do reagente.",
    },
    1761: {
        "name": "Nível / Qualidade de AdBlue (SCR DEF Tank)",
        "critical_fmis": {1, 18, 17},
        "severity": "PREVENTIVA",
        "tag": "AMARELA",
        "damage_prevented_eur": "1.200 € – 3.500 € (guincho por bloqueio de velocidade 20 km/h em rota)",
        "driver_action": "Pode terminar o turno; reabastecer AdBlue certificado e revisar no taller ao finalizar.",
        "workshop_action": "Verificar sensor de nível/qualidade SCR, injetor de ureia e cristalização.",
    },
    27: {
        "name": "Válvula EGR — Posição (EGR Valve Position)",
        "critical_fmis": {2, 7, 16},
        "severity": "PREVENTIVA",
        "tag": "AMARELA",
        "damage_prevented_eur": "900 € – 2.200 € (carbonização / perda de rendimento)",
        "driver_action": "Pode terminar o turno e levar ao taller ao finalizar a rota.",
        "workshop_action": "Limpar/testar válvula EGR e atuador.",
    },
    3226: {
        "name": "Sensor NOx Saída (Aftertreatment Outlet NOx)",
        "critical_fmis": {2, 4, 16},
        "severity": "PREVENTIVA",
        "tag": "AMARELA",
        "damage_prevented_eur": "800 € – 1.800 € (consumo excessivo de AdBlue / derate futuro)",
        "driver_action": "Pode terminar o turno e agendar revisão no taller ao concluir a rota.",
        "workshop_action": "Verificar leitura em tempo real do sensor NOx e chicote.",
    },
}

J1939_FMI_DESC: Dict[int, str] = {
    0: "Acima da faixa normal — mais severo",
    1: "Abaixo da faixa normal — mais severo",
    2: "Dados erráticos/intermitentes/incorretos",
    3: "Tensão acima do normal ou curto ao positivo",
    4: "Tensão abaixo do normal ou curto à massa",
    5: "Corrente abaixo do normal ou circuito aberto",
    7: "Sistema mecânico não responde",
    15: "Acima da faixa normal — menos severo",
    16: "Acima da faixa normal — moderadamente severo",
    17: "Abaixo da faixa normal — menos severo",
    18: "Abaixo da faixa normal — moderadamente severo",
}


def decode_dm_list(raw_value: Any) -> List[Dict[str, Any]]:
    """
    Decodifica AVL ID 10494 (DM1 List) ou 10496 (DM2 List).
    Aceita string ASCII ('100:1:3,110:0:1') ou HEX-encoded ASCII ('3130303A313A33').
    """
    if not raw_value:
        return []
    text = str(raw_value).strip()
    # Se parecer HEX puro (par de dígitos hexadecimais representando ASCII), converte
    if len(text) >= 6 and len(text) % 2 == 0 and re.fullmatch(r"[0-9A-Fa-f]+", text):
        try:
            decoded = bytes.fromhex(text).decode("ascii")
            if ":" in decoded or any(ch.isdigit() for ch in decoded):
                text = decoded
        except Exception:
            pass

    results: List[Dict[str, Any]] = []
    for match in re.finditer(r"(\d+)\s*[:/\-]\s*(\d+)(?:\s*[:/\-]\s*(\d+))?", text):
        spn = int(match.group(1))
        fmi = int(match.group(2))
        oc = int(match.group(3)) if match.group(3) else 1
        meta = J1939_SPN_CATALOG.get(spn)
        results.append({
            "spn": spn,
            "fmi": fmi,
            "oc": oc,
            "code": f"SPN {spn} FMI {fmi}",
            "spn_name": meta["name"] if meta else f"SPN {spn} (J1939)",
            "fmi_description": J1939_FMI_DESC.get(fmi, f"FMI {fmi}"),
            "severity": meta["severity"] if meta else "PREVENTIVA",
        })
    return results


def decode_telltale_block(block_value: int, block_index: int) -> List[Dict[str, Any]]:
    """Decodifica blocos FMS Telltale 0..3 (3 bits por lâmpada: 0=OFF, 1=RED, 2=YELLOW, 3=INFO, 7=N/A)."""
    lamp_maps = {0: FMS_BLOCK0_LAMPS, 1: FMS_BLOCK1_LAMPS, 2: FMS_BLOCK2_LAMPS, 3: FMS_BLOCK3_LAMPS}
    lamp_map = lamp_maps.get(block_index, {})
    active: List[Dict[str, Any]] = []
    for idx, lamp_name in lamp_map.items():
        state_code = (int(block_value) >> (idx * 3)) & 0x07
        state_name = TELLTALE_STATES.get(state_code, "UNKNOWN")
        if state_name in ("RED", "YELLOW", "INFO"):
            active.append({
                "block": block_index,
                "lamp": lamp_name,
                "state": state_name,
                "state_code": state_code,
            })
    return active


def _unpack_checked(buf: bytes, pos: int, fmt: str) -> Tuple[Tuple[Any, ...], int]:
    size = struct.calcsize(fmt)
    if pos + size > len(buf):
        raise ValueError(f"Pacote Codec 8E truncado no offset {pos} (esperados {size} bytes).")
    return struct.unpack(fmt, buf[pos : pos + size]), pos + size


def parse_codec8e_packet(raw_hex: str) -> Dict[str, Any]:
    """
    Parser binário Teltonika Codec 8 Extended (Codec ID = 0x8E) com validação estrita de limites.
    Extrai os registros AVL com coordenadas GPS e elementos IO de 2 bytes (AVL IDs > 255).
    """
    clean = (raw_hex or "").strip().replace(" ", "")
    try:
        buf = bytes.fromhex(clean)
    except ValueError as exc:
        raise ValueError("Hexadecimal inválido no pacote Codec 8E.") from exc

    if len(buf) < 40:
        raise ValueError("Pacote Codec 8E muito curto.")
    if buf[0:4] != b"\x00\x00\x00\x00":
        raise ValueError("Preâmbulo Teltonika inválido (esperado 00 00 00 00).")

    (data_len,), _ = _unpack_checked(buf, 4, ">I")
    if data_len <= 0 or 8 + data_len + 4 > len(buf):
        raise ValueError(f"Tamanho declarado ({data_len}) incompatível com buffer ({len(buf)} bytes).")

    codec_id = buf[8]
    if codec_id != 0x8E:
        raise ValueError(f"Codec ID inválido: 0x{codec_id:02X} (esperado 0x8E / Codec 8 Extended).")

    num_records = buf[9]
    if num_records <= 0 or num_records > 100:
        raise ValueError(f"Número de registros inválido: {num_records}.")

    pos = 10
    records: List[Dict[str, Any]] = []

    for _ in range(num_records):
        (timestamp_ms,), pos = _unpack_checked(buf, pos, ">Q")
        (priority,), pos = _unpack_checked(buf, pos, ">B")
        (lon_raw, lat_raw, alt, angle, sats, speed), pos = _unpack_checked(buf, pos, ">iiHHBH")
        (event_io_id, total_io), pos = _unpack_checked(buf, pos, ">HH")

        io_elements: Dict[int, Any] = {}
        for byte_size, fmt in ((1, ">B"), (2, ">H"), (4, ">I"), (8, ">Q")):
            (count,), pos = _unpack_checked(buf, pos, ">H")
            if count > 512:
                raise ValueError(f"Contagem de elementos IO suspeita ({count}).")
            for _ in range(count):
                (avl_id,), pos = _unpack_checked(buf, pos, ">H")
                (val,), pos = _unpack_checked(buf, pos, fmt)
                io_elements[avl_id] = val

        (nx_count,), pos = _unpack_checked(buf, pos, ">H")
        if nx_count > 128:
            raise ValueError(f"Contagem de elementos NX suspeita ({nx_count}).")
        for _ in range(nx_count):
            (avl_id, val_len), pos = _unpack_checked(buf, pos, ">HH")
            if pos + val_len > len(buf):
                raise ValueError(f"Elemento NX (AVL {avl_id}) truncado (val_len={val_len}).")
            raw_bytes = buf[pos : pos + val_len]
            pos += val_len
            try:
                io_elements[avl_id] = raw_bytes.decode("ascii")
            except UnicodeDecodeError:
                io_elements[avl_id] = raw_bytes.hex().upper()

        records.append({
            "timestamp_ms": timestamp_ms,
            "priority": priority,
            "gps": {
                "lat": round(lat_raw / 1e7, 6),
                "lon": round(lon_raw / 1e7, 6),
                "altitude_m": alt,
                "angle": angle,
                "satellites": sats,
                "speed_kmh": speed,
            },
            "event_io_id": event_io_id,
            "total_io": total_io,
            "io": io_elements,
        })

    return {
        "codec": "CODEC_8_EXTENDED",
        "codec_id": "0x8E",
        "data_length": data_len,
        "records_count": len(records),
        "records": records,
    }


def evaluate_truck_telemetry(
    io_elements: Dict[Any, Any],
    truck_info: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Motor de Prevenção de Danos Graves para Caminhões Europeus (Teltonika FMC650).
    Combina J1939 DM1/DM2 + Telltales FMS (luzes do painel) + métricas de motor (AdBlue, temp, óleo).
    """
    io: Dict[int, Any] = {}
    for k, v in (io_elements or {}).items():
        try:
            io[int(k)] = v
        except (ValueError, TypeError):
            continue

    active_dm1 = decode_dm_list(io.get(10494))
    stored_dm2 = decode_dm_list(io.get(10496))

    active_lamps: List[Dict[str, Any]] = []
    for idx, avl_id in ((0, 10428), (1, 10429), (2, 10430), (3, 10431)):
        if avl_id in io:
            active_lamps.extend(decode_telltale_block(int(io[avl_id]), idx))

    mil_code = int(io.get(10349, 0))
    mil_state = TELLTALE_STATES.get(mil_code, "OFF")
    if mil_state in ("RED", "YELLOW"):
        active_lamps.append({"block": "MIL", "lamp": "malfunction_indicator_lamp", "state": mil_state, "state_code": mil_code})

    adblue_pct = float(io[10455]) if 10455 in io else None
    coolant_c = float(io[115]) if 115 in io else None
    ext_v: Optional[float] = None
    if 66 in io:
        v_raw = float(io[66])
        ext_v = round(v_raw / 1000.0, 2) if v_raw > 100 else v_raw

    severity = "SAUDAVEL"
    alerts: List[Dict[str, Any]] = []
    driver_actions: List[str] = []
    workshop_actions: List[str] = []
    damage_prevented: List[str] = []
    risk_score = 0

    # 1. Avaliação de códigos DM1 ativos (J1939)
    for fault in active_dm1:
        spn = fault["spn"]
        meta = J1939_SPN_CATALOG.get(spn)
        if meta:
            is_crit = meta["severity"] == "CRITICO_PARADA" and (
                fault["fmi"] in meta["critical_fmis"] or not meta["critical_fmis"]
            )
            lvl = "CRITICO_PARADA" if is_crit else "PREVENTIVA"
            tag = "VERMELHA" if is_crit else meta.get("tag", "AMARELA")
            risk_score += 55 if tag == "VERMELHA" else (35 if tag == "LARANJA" else 20)
            alerts.append({
                "source": "J1939_DM1",
                "code": fault["code"],
                "severity": lvl,
                "tag": tag,
                "title": meta["name"],
                "detail": fault["fmi_description"],
            })
            driver_actions.append(meta["driver_action"])
            workshop_actions.append(meta["workshop_action"])
            damage_prevented.append(meta["damage_prevented_eur"])
        else:
            risk_score += 18
            alerts.append({
                "source": "J1939_DM1",
                "code": fault["code"],
                "severity": "PREVENTIVA",
                "tag": "AMARELA",
                "title": fault["spn_name"],
                "detail": fault["fmi_description"],
            })
            workshop_actions.append(f"Diagnosticar código ativo {fault['code']} ao finalizar o turno no taller.")

    # 2. Avaliação das luzes do painel (FMS Telltales)
    for lamp in active_lamps:
        if lamp["state"] == "RED":
            risk_score += 45
            alerts.append({
                "source": "FMS_TELLTALE",
                "code": f"LAMP_{lamp['lamp'].upper()}_RED",
                "severity": "CRITICO_PARADA",
                "tag": "VERMELHA",
                "title": f"Luz VERMELHA acesa no painel: {lamp['lamp']}",
                "detail": "Alerta crítico imediato no painel do caminhão — parar imediatamente.",
            })
            driver_actions.append(f"Luz vermelha ativa ({lamp['lamp']}): PARAR imediatamente em local seguro e acionar central da frota.")
        elif lamp["state"] == "YELLOW":
            is_orange_lamp = lamp["lamp"] in _ORANGE_YELLOW_LAMPS
            lamp_tag = "LARANJA" if is_orange_lamp else "AMARELA"
            risk_score += 25 if is_orange_lamp else 15
            alerts.append({
                "source": "FMS_TELLTALE",
                "code": f"LAMP_{lamp['lamp'].upper()}_YELLOW",
                "severity": "PREVENTIVA",
                "tag": lamp_tag,
                "title": f"Luz AMARELA acesa no painel: {lamp['lamp']}",
                "detail": "Seguir direto ao taller autorizado." if is_orange_lamp else "Pode terminar o turno e levar ao taller.",
            })

    # 3. Limiares físicos diretos (Temperatura de arrefecimento, AdBlue e Tensão 24V/12V)
    if coolant_c is not None:
        if coolant_c >= 105.0:
            risk_score += 50
            alerts.append({
                "source": "FMS_TELEMETRY",
                "code": "COOLANT_OVERHEAT",
                "severity": "CRITICO_PARADA",
                "tag": "VERMELHA",
                "title": f"Superaquecimento crítico ({coolant_c}°C)",
                "detail": "Temperatura do líquido de arrefecimento acima do limite seguro (>= 105°C).",
            })
            driver_actions.append("PARADA IMEDIATA: temperatura do motor crítica (>= 105°C).")
            damage_prevented.append("8.000 € – 22.000 € (junta/cabeçote)")
        elif coolant_c >= 99.0:
            risk_score += 35
            alerts.append({
                "source": "FMS_TELEMETRY",
                "code": "COOLANT_HIGH_WARNING",
                "severity": "PREVENTIVA",
                "tag": "LARANJA",
                "title": f"Temperatura de motor elevada ({coolant_c}°C)",
                "detail": "Zona de risco (99–104°C) — seguir com baixa carga DIRETO ao taller autorizado.",
            })
            driver_actions.append(f"Temperatura elevada ({coolant_c}°C): reduzir carga e ir DIRETO ao taller autorizado.")
            damage_prevented.append("8.000 € – 22.000 € (prevenção de superaquecimento)")
        elif coolant_c >= 95.0:
            risk_score += 18
            alerts.append({
                "source": "FMS_TELEMETRY",
                "code": "COOLANT_ELEVATED",
                "severity": "PREVENTIVA",
                "tag": "AMARELA",
                "title": f"Temperatura acima da faixa ideal ({coolant_c}°C)",
                "detail": "Pode terminar o turno monitorando o painel e levar ao taller ao finalizar.",
            })
            driver_actions.append(f"Temperatura em atenção ({coolant_c}°C): pode terminar o turno e levar ao taller.")

    if adblue_pct is not None:
        if adblue_pct <= 5.0:
            risk_score += 32
            alerts.append({
                "source": "FMS_TELEMETRY",
                "code": "ADBLUE_CRITICAL_LOW",
                "severity": "PREVENTIVA",
                "tag": "LARANJA",
                "title": f"Nível crítico de AdBlue ({adblue_pct}%)",
                "detail": "Risco iminente de bloqueio a 20 km/h — ir DIRETO abastecer/taller autorizado.",
            })
            driver_actions.append(f"AdBlue crítico ({adblue_pct}%): ir DIRETO abastecer ou ao taller autorizado.")
        elif adblue_pct <= 15.0:
            risk_score += 18
            alerts.append({
                "source": "FMS_TELEMETRY",
                "code": "ADBLUE_LOW",
                "severity": "PREVENTIVA",
                "tag": "AMARELA",
                "title": f"Nível baixo de AdBlue ({adblue_pct}%)",
                "detail": "Pode terminar o turno e reabastecer/revisar antes do próximo serviço.",
            })
            driver_actions.append(f"Reabastecer AdBlue ({adblue_pct}%) ao terminar o turno.")

    if ext_v is not None:
        is_24v = ext_v >= 18.0
        bad_v = (ext_v < 24.5 or ext_v > 29.5) if is_24v else (ext_v < 12.2 or ext_v > 15.2)
        if bad_v:
            risk_score += 32
            alerts.append({
                "source": "FMS_TELEMETRY",
                "code": "BATTERY_ALTERNATOR_OUT_OF_RANGE",
                "severity": "PREVENTIVA",
                "tag": "LARANJA",
                "title": f"Tensão elétrica fora de faixa ({ext_v}V)",
                "detail": "Alternador/bateria fora do normal — seguir DIRETO ao taller autorizado antes de pane elétrica.",
            })
            driver_actions.append(f"Tensão anormal ({ext_v}V): ir DIRETO ao taller autorizado.")
            damage_prevented.append("1.200 € – 3.000 € (pane elétrica/guincho pesado)")

    risk_score = min(100, risk_score)
    alert_tags = {a.get("tag", "AMARELA") for a in alerts}
    if "VERMELHA" in alert_tags or any(a["severity"] == "CRITICO_PARADA" for a in alerts):
        severity = "CRITICO_PARADA"
        op_tag_code = "VERMELHA"
    elif "LARANJA" in alert_tags or len(alerts) >= 3:
        severity = "PREVENTIVA"
        op_tag_code = "LARANJA"
        risk_score = min(max(risk_score, 40), 75)
    elif alerts:
        severity = "PREVENTIVA"
        op_tag_code = "AMARELA"
        risk_score = min(risk_score, 39)
    else:
        severity = "SAUDAVEL"
        op_tag_code = "VERDE"

    tag_meta = OPERATIONAL_TAGS[op_tag_code]

    return {
        "tracker": "Teltonika FMC650",
        "truck": truck_info or {},
        "severity": severity,
        "operational_tag": op_tag_code,
        "operational_tag_emoji": tag_meta["emoji"],
        "operational_tag_color": tag_meta["color_hex"],
        "operational_tag_label": tag_meta["label"],
        "operational_decision": tag_meta["decision"],
        "must_stop_immediately": tag_meta["must_stop_immediately"],
        "authorized_workshop_required": tag_meta["authorized_workshop_required"],
        "can_finish_shift": tag_meta["can_finish_shift"],
        "engine_risk_score": risk_score,
        "health_score": max(0, 100 - risk_score),
        "active_dm1": active_dm1,
        "stored_dm2": stored_dm2,
        "active_telltales": active_lamps,
        "mil_state": mil_state,
        "adblue_level_pct": adblue_pct,
        "coolant_temp_c": coolant_c,
        "external_voltage_v": ext_v,
        "alerts": alerts,
        "estimated_damage_prevented": list(dict.fromkeys(damage_prevented)),
        "driver_actions": list(dict.fromkeys(driver_actions)) or [tag_meta["decision"]],
        "workshop_actions": list(dict.fromkeys(workshop_actions)) or ["Manter plano regular de manutenção."],
    }


def get_fmc650_reference() -> Dict[str, Any]:
    return {
        "device": "Teltonika FMC650 (4G Heavy-Duty / European Trucks)",
        "required_protocol": "Codec 8 Extended (0x8E) — obrigatório para AVL IDs > 255",
        "supported_brands_europe": ["Volvo", "Scania", "Mercedes-Benz Actros/Arocs", "MAN", "DAF", "Iveco", "Renault Trucks"],
        "verification_command_sms_gprs": "scanfms",
        "capture_rule": "Ignição ligada >= 14s com CAN1/CAN2 habilitados na aba DM1/DM2 do Teltonika Configurator.",
        "operational_tags": OPERATIONAL_TAGS,
        "key_avl_ids": AVL_IDS,
        "monitored_critical_spns": {str(k): f"[{v.get('tag', 'AMARELA')}] {v['name']}" for k, v in J1939_SPN_CATALOG.items()},
    }
