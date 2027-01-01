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
J1939_SPN_CATALOG: Dict[int, Dict[str, Any]] = {
    100: {
        "name": "Pressão de Óleo do Motor (Engine Oil Pressure)",
        "critical_fmis": {1, 18, 4},
        "severity": "CRITICO_PARADA",
        "damage_prevented_eur": "15.000 € – 35.000 € (motor fundido / bronzinas / virabrequim)",
        "driver_action": "PARADA IMEDIATA em local seguro e desligar o motor! Não continuar rodando.",
        "workshop_action": "Verificar nível/bomba de óleo, válvula de alívio, filtro e sensor de pressão com manômetro mecânico.",
    },
    110: {
        "name": "Temperatura do Líquido de Arrefecimento (Engine Coolant Temp)",
        "critical_fmis": {0, 16},
        "severity": "CRITICO_PARADA",
        "damage_prevented_eur": "8.000 € – 22.000 € (junta queimada / cabeçote empenado)",
        "driver_action": "PARAR imediatamente, aguardar resfriamento sem abrir o reservatório e acionar assistência.",
        "workshop_action": "Inspecionar vazamento, válvula termostática, bomba d'água, visco-embreagem/ventoinha e radiador.",
    },
    111: {
        "name": "Nível do Líquido de Arrefecimento (Engine Coolant Level)",
        "critical_fmis": {1, 18},
        "severity": "CRITICO_PARADA",
        "damage_prevented_eur": "8.000 € – 20.000 € (superaquecimento por falta de líquido)",
        "driver_action": "PARAR o caminhão o quanto antes e verificar vazamento visível no sistema de arrefecimento.",
        "workshop_action": "Teste de estanqueidade sob pressão, mangueiras, vaso de expansão e trocador EGR.",
    },
    157: {
        "name": "Pressão da Linha Common Rail (Injector Metering Rail 1)",
        "critical_fmis": {0, 1, 16, 18},
        "severity": "CRITICO_PARADA",
        "damage_prevented_eur": "4.000 € – 12.000 € (bomba de alta pressão / bicos injetores)",
        "driver_action": "Reduzir carga e encostar em área segura se houver perda de potência ou ruído metálico.",
        "workshop_action": "Verificar filtro de diesel, limalha na bomba de alta, válvula IMV/DRV e retorno dos injetores.",
    },
    102: {
        "name": "Pressão do Coletor de Admissão / Turbo (Boost Pressure)",
        "critical_fmis": {0, 1, 16, 18},
        "severity": "PREVENTIVA",
        "damage_prevented_eur": "2.500 € – 6.000 € (turbocompressor / intercooler)",
        "driver_action": "Seguir com cautela evitando carga máxima até a base/oficina mais próxima.",
        "workshop_action": "Testar vazamento no intercooler/mangueiras, atuador VGT e sensor MAP.",
    },
    1761: {
        "name": "Nível / Qualidade de AdBlue (SCR DEF Tank)",
        "critical_fmis": {1, 18, 17},
        "severity": "PREVENTIVA",
        "damage_prevented_eur": "1.200 € – 3.500 € (guincho por bloqueio de velocidade 20 km/h em rota)",
        "driver_action": "Abastecer AdBlue certificado na próxima parada antes da limitação de torque/velocidade.",
        "workshop_action": "Verificar sensor de nível/qualidade SCR, injetor de ureia e cristalização.",
    },
    3251: {
        "name": "Pressão Diferencial do DPF (Aftertreatment DPF Diff Pressure)",
        "critical_fmis": {0, 16, 15},
        "severity": "PREVENTIVA",
        "damage_prevented_eur": "3.000 € – 7.500 € (filtro DPF saturado / contrapressão no turbo)",
        "driver_action": "Permitir regeneração em estrada; se luz ficar vermelha, encostar e avisar a logística.",
        "workshop_action": "Checar saturação de fuligem, regeneração forçada, sensor diferencial e tubulações.",
    },
    3719: {
        "name": "Carga de Fuligem no DPF (DPF Soot Load)",
        "critical_fmis": {0, 15, 16},
        "severity": "PREVENTIVA",
        "damage_prevented_eur": "3.000 € – 7.500 € (entupimento irreversível do DPF)",
        "driver_action": "Agendar regeneração/oficina antes de entrar em modo de emergência severo.",
        "workshop_action": "Executar regeneração assistida ou limpeza térmica do DPF e checar injetor dosador.",
    },
    168: {
        "name": "Tensão de Bateria / Alternador (Battery Potential)",
        "critical_fmis": {0, 1, 3, 4},
        "severity": "PREVENTIVA",
        "damage_prevented_eur": "800 € – 3.000 € (pane elétrica em rota / danos a ECUs por sobretensão)",
        "driver_action": "Monitorar painel; se tensão passar de 29.5V (sistema 24V) ou cair abaixo de 22V, parar com segurança.",
        "workshop_action": "Testar alternador 24V, regulador, baterias e pontos de aterramento do chassi.",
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
            risk_score += 55 if is_crit else 25
            alerts.append({
                "source": "J1939_DM1",
                "code": fault["code"],
                "severity": lvl,
                "title": meta["name"],
                "detail": fault["fmi_description"],
            })
            driver_actions.append(meta["driver_action"])
            workshop_actions.append(meta["workshop_action"])
            damage_prevented.append(meta["damage_prevented_eur"])
        else:
            risk_score += 20
            alerts.append({
                "source": "J1939_DM1",
                "code": fault["code"],
                "severity": "PREVENTIVA",
                "title": fault["spn_name"],
                "detail": fault["fmi_description"],
            })
            workshop_actions.append(f"Diagnosticar código ativo {fault['code']} na próxima parada da frota.")

    # 2. Avaliação das luzes do painel (FMS Telltales)
    for lamp in active_lamps:
        if lamp["state"] == "RED":
            risk_score += 45
            alerts.append({
                "source": "FMS_TELLTALE",
                "code": f"LAMP_{lamp['lamp'].upper()}_RED",
                "severity": "CRITICO_PARADA",
                "title": f"Luz VERMELHA acesa no painel: {lamp['lamp']}",
                "detail": "Alerta crítico imediato no painel do caminhão.",
            })
            driver_actions.append(f"Luz vermelha ativa ({lamp['lamp']}): encostar em local seguro e acionar central da frota.")
        elif lamp["state"] == "YELLOW":
            risk_score += 15
            alerts.append({
                "source": "FMS_TELLTALE",
                "code": f"LAMP_{lamp['lamp'].upper()}_YELLOW",
                "severity": "PREVENTIVA",
                "title": f"Luz AMARELA acesa no painel: {lamp['lamp']}",
                "detail": "Manutenção preventiva recomendada.",
            })

    # 3. Limiares físicos diretos (Temperatura de arrefecimento & AdBlue)
    if coolant_c is not None and coolant_c >= 105.0:
        risk_score += 50
        alerts.append({
            "source": "FMS_TELEMETRY",
            "code": "COOLANT_OVERHEAT",
            "severity": "CRITICO_PARADA",
            "title": f"Superaquecimento detectado ({coolant_c}°C)",
            "detail": "Temperatura do líquido de arrefecimento acima do limite seguro de motor pesado.",
        })
        driver_actions.append("PARADA IMEDIATA: temperatura do motor crítica (>= 105°C).")
        damage_prevented.append("8.000 € – 22.000 € (junta/cabeçote)")

    if adblue_pct is not None and adblue_pct <= 12.0:
        risk_score += 20
        alerts.append({
            "source": "FMS_TELEMETRY",
            "code": "ADBLUE_LOW",
            "severity": "PREVENTIVA",
            "title": f"Nível baixo de AdBlue ({adblue_pct}%)",
            "detail": "Risco de limitação de velocidade (20 km/h) se zerar em rota.",
        })
        driver_actions.append(f"Reabastecer AdBlue ({adblue_pct}%) na próxima parada.")

    risk_score = min(100, risk_score)
    if any(a["severity"] == "CRITICO_PARADA" for a in alerts):
        severity = "CRITICO_PARADA"
    elif alerts:
        severity = "PREVENTIVA"
        # Mantém score preventivo limitado a 59 para não confundir com parada de emergência
        risk_score = min(risk_score, 59)
    else:
        severity = "SAUDAVEL"

    return {
        "tracker": "Teltonika FMC650",
        "truck": truck_info or {},
        "severity": severity,
        "engine_risk_score": risk_score,
        "health_score": max(0, 100 - risk_score),
        "active_dm1": active_dm1,
        "stored_dm2": stored_dm2,
        "active_telltales": active_lamps,
        "mil_state": mil_state,
        "adblue_level_pct": adblue_pct,
        "coolant_temp_c": coolant_c,
        "alerts": alerts,
        "estimated_damage_prevented": list(dict.fromkeys(damage_prevented)),
        "driver_actions": list(dict.fromkeys(driver_actions)) or ["Operação normal — nenhuma ação necessária."],
        "workshop_actions": list(dict.fromkeys(workshop_actions)) or ["Manter plano regular de manutenção."],
    }


def get_fmc650_reference() -> Dict[str, Any]:
    return {
        "device": "Teltonika FMC650 (4G Heavy-Duty / European Trucks)",
        "required_protocol": "Codec 8 Extended (0x8E) — obrigatório para AVL IDs > 255",
        "supported_brands_europe": ["Volvo", "Scania", "Mercedes-Benz Actros/Arocs", "MAN", "DAF", "Iveco", "Renault Trucks"],
        "verification_command_sms_gprs": "scanfms",
        "capture_rule": "Ignição ligada >= 14s com CAN1/CAN2 habilitados na aba DM1/DM2 do Teltonika Configurator.",
        "key_avl_ids": AVL_IDS,
        "monitored_critical_spns": {str(k): v["name"] for k, v in J1939_SPN_CATALOG.items()},
    }
