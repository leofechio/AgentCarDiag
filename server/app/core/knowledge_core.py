"""
knowledge_core.py — SQLite + FTS5 Automotive Knowledge Core
Migrates, normalizes, indexes, and serves structured automotive knowledge with
full provenance and strict validation states (VERIFIED | DOCUMENTED | EXPERIMENTAL | REJECTED).

Tables:
- vehicles      (Manufacturer -> Model -> Generation -> Year -> Engine -> Transmission -> Arch -> ECU -> SW)
- ecus          (ECU modules, HW/SW refs, TX/RX/K-Line addr, pins, init, sessions, services, DIDs/PIDs)
- protocols     (Official standard vs OEM implementation vs observed behavior, init, timings, recovery)
- parameters    (OBD PIDs, UDS DIDs, KWP blocks with formula, scale, resolution, endianness, bytes, ref range)
- dtcs          (DTCs with separated possible_causes vs proven_causes, relations, OEM particularities)
- playbooks     (Reusable diagnostic playbooks with preconditions, tools, sequence, expected, safety, recovery)
- relations     (Relational knowledge graph edges: Vehicle/ECU/DTC/Parameter/Symptom/Playbook/Case & cascades)
- knowledge_fts (SQLite FTS5 full-text search index across all entities)
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from app.config import (
    DATA_DIR,
    DTC_DATABASE_PATH,
    REFERENCE_WAVEFORMS_PATH,
    WORKSHOP_MANUALS_PATH,
)

logger = logging.getLogger("cardiag.core.knowledge_core")

APP_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
BRAND_CATALOG_PATH = APP_DATA_DIR / "brand_pids_catalog.json"
OEM_KNOWLEDGE_PATH = APP_DATA_DIR / "oem_knowledge.json"
FIELD_CASES_PATH = APP_DATA_DIR / "field_cases_knowledge.json"
DEFAULT_KC_DB_PATH = DATA_DIR / "knowledge_core.db"

VALID_STATES = {"VERIFIED", "DOCUMENTED", "EXPERIMENTAL", "REJECTED"}

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS kb_metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS vehicles (
    vehicle_id TEXT PRIMARY KEY,
    manufacturer TEXT NOT NULL,
    brand_key TEXT DEFAULT '',
    model TEXT NOT NULL,
    generation TEXT DEFAULT '',
    year_from INTEGER,
    year_to INTEGER,
    engine TEXT DEFAULT '',
    transmission TEXT DEFAULT '',
    electronic_arch TEXT DEFAULT '',
    vin_wmi_json TEXT DEFAULT '[]',
    vin_masked TEXT DEFAULT '',
    ecu_refs_json TEXT DEFAULT '[]',
    sw_variants_json TEXT DEFAULT '[]',
    source TEXT NOT NULL,
    validation_status TEXT NOT NULL CHECK(validation_status IN ('VERIFIED','DOCUMENTED','EXPERIMENTAL','REJECTED'))
);
CREATE INDEX IF NOT EXISTS idx_veh_brand ON vehicles(manufacturer, model);
CREATE INDEX IF NOT EXISTS idx_veh_engine ON vehicles(engine);

CREATE TABLE IF NOT EXISTS ecus (
    ecu_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    function_desc TEXT DEFAULT '',
    compatible_vehicles_json TEXT DEFAULT '[]',
    ecu_manufacturer TEXT DEFAULT '',
    hw_refs_json TEXT DEFAULT '[]',
    sw_refs_json TEXT DEFAULT '[]',
    tx_id TEXT DEFAULT '',
    rx_id TEXT DEFAULT '',
    kline_addr TEXT DEFAULT '',
    protocol_id TEXT DEFAULT '',
    bus TEXT DEFAULT '',
    obd_pins_json TEXT DEFAULT '[]',
    addressing TEXT DEFAULT 'PHYSICAL',
    init_sequence TEXT DEFAULT '',
    sessions_json TEXT DEFAULT '[]',
    services_json TEXT DEFAULT '[]',
    did_refs_json TEXT DEFAULT '[]',
    pid_refs_json TEXT DEFAULT '[]',
    limitations_json TEXT DEFAULT '[]',
    procedures_json TEXT DEFAULT '[]',
    sources_json TEXT DEFAULT '[]',
    validation_status TEXT NOT NULL CHECK(validation_status IN ('VERIFIED','DOCUMENTED','EXPERIMENTAL','REJECTED'))
);
CREATE INDEX IF NOT EXISTS idx_ecu_tx ON ecus(tx_id, rx_id);
CREATE INDEX IF NOT EXISTS idx_ecu_proto ON ecus(protocol_id);

CREATE TABLE IF NOT EXISTS protocols (
    protocol_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL CHECK(category IN ('OFFICIAL_STANDARD','OEM_IMPLEMENTATION','OBSERVED_BEHAVIOR')),
    init_method TEXT DEFAULT '',
    addressing_mode TEXT DEFAULT '',
    services_json TEXT DEFAULT '[]',
    response_rules TEXT DEFAULT '',
    timings_json TEXT DEFAULT '{}',
    error_handling TEXT DEFAULT '',
    recovery_strategy TEXT DEFAULT '',
    limitations TEXT DEFAULT '',
    sources_json TEXT DEFAULT '[]',
    validation_status TEXT NOT NULL CHECK(validation_status IN ('VERIFIED','DOCUMENTED','EXPERIMENTAL','REJECTED'))
);

CREATE TABLE IF NOT EXISTS parameters (
    param_id TEXT PRIMARY KEY,
    identifier TEXT NOT NULL,
    param_type TEXT NOT NULL,
    service TEXT DEFAULT '',
    module TEXT DEFAULT '',
    protocol_id TEXT DEFAULT '',
    formula TEXT DEFAULT '',
    unit TEXT DEFAULT '',
    scale REAL,
    resolution REAL,
    data_type TEXT DEFAULT 'unsigned',
    endianness TEXT DEFAULT 'big',
    byte_length INTEGER,
    read_conditions TEXT DEFAULT '',
    reference_range TEXT DEFAULT '',
    limitations TEXT DEFAULT '',
    applications_json TEXT DEFAULT '[]',
    source TEXT NOT NULL,
    validation_status TEXT NOT NULL CHECK(validation_status IN ('VERIFIED','DOCUMENTED','EXPERIMENTAL','REJECTED'))
);
CREATE INDEX IF NOT EXISTS idx_param_ident ON parameters(identifier);
CREATE INDEX IF NOT EXISTS idx_param_mod ON parameters(module);

CREATE TABLE IF NOT EXISTS dtcs (
    code TEXT PRIMARY KEY,
    description TEXT NOT NULL,
    system TEXT DEFAULT 'POWERTRAIN',
    occurrence_conditions TEXT DEFAULT '',
    status_notes TEXT DEFAULT '',
    possible_causes_json TEXT DEFAULT '[]',
    proven_causes_json TEXT DEFAULT '[]',
    related_params_json TEXT DEFAULT '[]',
    discriminatory_tests_json TEXT DEFAULT '[]',
    oem_particularities_json TEXT DEFAULT '[]',
    related_dtcs_json TEXT DEFAULT '[]',
    references_json TEXT DEFAULT '[]',
    validation_status TEXT NOT NULL CHECK(validation_status IN ('VERIFIED','DOCUMENTED','EXPERIMENTAL','REJECTED'))
);

CREATE TABLE IF NOT EXISTS playbooks (
    playbook_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    applicability_json TEXT DEFAULT '{}',
    preconditions_json TEXT DEFAULT '[]',
    tools_json TEXT DEFAULT '[]',
    sequence_json TEXT DEFAULT '[]',
    expected_responses_json TEXT DEFAULT '[]',
    decoding_rules_json TEXT DEFAULT '[]',
    interpretation_rules_json TEXT DEFAULT '[]',
    error_handling TEXT DEFAULT '',
    recovery TEXT DEFAULT '',
    safety_rules_json TEXT DEFAULT '[]',
    evidence_requirements_json TEXT DEFAULT '[]',
    tests_json TEXT DEFAULT '[]',
    source TEXT NOT NULL,
    validation_status TEXT NOT NULL CHECK(validation_status IN ('VERIFIED','DOCUMENTED','EXPERIMENTAL','REJECTED'))
);

CREATE TABLE IF NOT EXISTS relations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_type TEXT NOT NULL,
    source_id TEXT NOT NULL,
    relation TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    mechanism TEXT DEFAULT '',
    confidence REAL DEFAULT 1.0,
    source TEXT NOT NULL,
    validation_status TEXT NOT NULL CHECK(validation_status IN ('VERIFIED','DOCUMENTED','EXPERIMENTAL','REJECTED'))
);
CREATE INDEX IF NOT EXISTS idx_rel_src ON relations(source_type, source_id);
CREATE INDEX IF NOT EXISTS idx_rel_tgt ON relations(target_type, target_id);
CREATE INDEX IF NOT EXISTS idx_rel_type ON relations(relation);

CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
    entity_type,
    entity_id,
    title,
    body,
    validation_status
);
"""


# Curated official + OEM + observed protocol knowledge (no fabricated timings)
CURATED_PROTOCOLS: List[Dict[str, Any]] = [
    {
        "protocol_id": "OBD2_SAE_J1979",
        "name": "OBD-II SAE J1979 (Modos 01..0A)",
        "category": "OFFICIAL_STANDARD",
        "init_method": "Herda do barramento físico ativo (CAN 15765-4, KWP 14230-4, ISO 9141-2 ou J1850)",
        "addressing_mode": "Funcional 7DF (CAN) / 68 6A F1 (ISO9141) / C2 33 F1 (KWP)",
        "services": ["01 Current Data", "02 Freeze Frame", "03 Stored DTCs", "04 Clear DTCs (RESTRICTED)", "07 Pending DTCs", "09 Vehicle Info (VIN 0902)", "0A Permanent DTCs"],
        "response_rules": "Eco positivo SID + 0x40 (ex: 01 -> 41, 03 -> 43, 09 -> 49)",
        "timings": {"p2_max_ms": 50, "elm_default_timeout_ms": 200},
        "error_handling": "NO DATA ou 7F <SID> <NRC> (11=ServiceNotSupported, 12=SubFuncNotSupported)",
        "recovery_strategy": "Em ECUs Delphi DCM6.2V, sair da sessão estendida UDS (10 03 -> 10 01) antes de consultar Modo 01.",
        "limitations": "PID 010B satura em 1 byte (255 kPa = +1.64 bar relativo). Usar PID 0170 ou DID proprietário.",
        "sources": ["SAE J1979", "memory.md", "protocol_engine.py"],
        "validation_status": "VERIFIED",
    },
    {
        "protocol_id": "ISO_9141_2_5BAUD",
        "name": "ISO 9141-2 (5-Baud Init 10.4 kbaud)",
        "category": "OFFICIAL_STANDARD",
        "init_method": "ATSP3 -> ATIIA 33 -> ATSH 68 6A F1 -> 0100 (pulso 5-baud endereço 0x33, sync 0x55, keywords KW1/KW2, ~KW2)",
        "addressing_mode": "Header 3 bytes (68 6A F1 funcional; 48 <target> F1 físico)",
        "services": ["01", "02", "03", "04 (RESTRICTED)", "09"],
        "response_rules": "Header 48 6B <addr> + dados + checksum 1 byte",
        "timings": {"baudrate": 10400, "w1_max_ms": 300, "w4_min_ms": 25, "p2_max_ms": 50, "p3_min_ms": 55},
        "error_handling": "BUS INIT: ERROR se Pino 7 sem pull-up 12V ou módulo em pino multiplexado (ex: Pino 8 BMW)",
        "recovery_strategy": "ATPC -> aguardar P3 (55 ms) -> re-executar 5-baud init no Pino 7 (ou comutar pino via DBScar VII 60 1E).",
        "limitations": "Transceiver do vLinker MC+ opera exclusivamente no Pino 7. Proibido enviar ATSH 7E0/ATCRA 7E8.",
        "sources": ["ISO 9141-2", "vlinker_diag.py", "protocol_engine.py"],
        "validation_status": "VERIFIED",
    },
    {
        "protocol_id": "ISO_14230_4_KWP2000",
        "name": "ISO 14230-4 KWP2000 (5-Baud ATSP4 & Fast Init ATSP5)",
        "category": "OFFICIAL_STANDARD",
        "init_method": "5-Baud: ATSP4 ATSH C2 33 F1 | Fast Init: ATSP5 ATSH 81 <addr> F1 + pulso 25ms low / 25ms high + 0x81 StartCommunication",
        "addressing_mode": "Header 3 bytes: C1/C2 33 F1 (funcional) ou 81 <target_addr> F1 (físico)",
        "services": ["81 StartComm", "82 StopComm", "10 StartDiagSession", "18 ReadDTCByStatus", "1A ReadECUId", "21 ReadDataByLocalId", "3E TesterPresent"],
        "response_rules": "Positivo: 0xC1 (para 81), 0x50 (para 10), 0x58 (para 18), 0x5A (para 1A), 0x61 (para 21)",
        "timings": {"baudrate": 10400, "tiniL_ms": 25, "twup_ms": 50, "p3_min_ms": 55},
        "error_handling": "7F <SID> 78 (ResponsePending) ou perda de keep-alive após ~5s sem 3E",
        "recovery_strategy": "Enviar 82 StopCommunication -> ATPC -> reiniciar Fast Init 81.",
        "limitations": "vLinker MC+ restrito ao Pino 7; módulos em pinos 1/3/8/9/11/12/13 exigem DBScar VII (60 1E).",
        "sources": ["ISO 14230-4", "vlinker_diag.py", "protocol_engine.py"],
        "validation_status": "VERIFIED",
    },
    {
        "protocol_id": "ISO_15765_4_CAN_ISOTP",
        "name": "ISO 15765-4 CAN & ISO-TP (11-bit / 29-bit, 250/500 kbps)",
        "category": "OFFICIAL_STANDARD",
        "init_method": "ATSP6 (11b 500k) / ATSP7 (29b 500k) + filtro físico estrito ATSH <TX> / ATCRA <RX> / ATFCSH <TX> / ATFCSD 300000 / ATFCSM 1",
        "addressing_mode": "11-bit CAN IDs (ex: 7E0->7E8, 645->5C5) ou 29-bit (18DAxxF1)",
        "services": ["ISO-TP Single Frame (0x0N)", "First Frame (0x1NNN)", "Consecutive Frame (0x2N)", "Flow Control (0x30 00 00)"],
        "response_rules": "Multi-frame exige Flow Control 0x30 enviado pelo tester no ID físico TX",
        "timings": {"n_as_ms": 1000, "n_bs_ms": 1000, "st_min_ms": 0},
        "error_handling": "BUFFER FULL se ATCM 000 estiver aberto em barramento ativo!",
        "recovery_strategy": "ATAR + ATSH 7DF -> aplicar filtro físico ATCRA <RX> antes de novas consultas multi-frame.",
        "limitations": "Nunca usar ATCM 000 em redes CAN ativas.",
        "sources": ["ISO 15765-2/4", "CLAUDE.md", "protocol_engine.py"],
        "validation_status": "VERIFIED",
    },
    {
        "protocol_id": "UDS_ISO_14229",
        "name": "UDS ISO 14229-1 (Unified Diagnostic Services)",
        "category": "OFFICIAL_STANDARD",
        "init_method": "Sobre ISO 15765-4 CAN (ou KWP-on-CAN). Sessão padrão 10 01; estendida 10 03; programação 10 02 (RESTRICTED)",
        "addressing_mode": "Físico (TX->RX por módulo) ou Funcional (7DF)",
        "services": ["10 SessionControl", "19 ReadDTCInfo (19 02 FF / 19 02 AF)", "22 ReadDataById", "27 SecurityAccess (RESTRICTED)", "2E WriteDID (RESTRICTED)", "2F IOControl (RESTRICTED)", "31 RoutineControl (RESTRICTED)", "3E TesterPresent"],
        "response_rules": "Positivo SID+0x40; Negativo 7F <SID> <NRC> (22=ConditionsNotCorrect, 31=RequestOutOfRange, 33=SecurityAccessDenied, 78=ResponsePending)",
        "timings": {"p2_server_ms": 50, "p2_star_ms": 5000, "s3_server_ms": 5000},
        "error_handling": "NRC 0x78 exige aguardar resposta final; NRC 0x33 indica necessidade de sessão/seed-key.",
        "recovery_strategy": "Enviar 10 01 para retornar à sessão padrão caso Modo 01 pare de responder.",
        "limitations": "Operações 10 02, 11, 14, 27, 28, 2E, 2F, 31, 34-37, 3D bloqueadas pelo SafetyPolicyGuard sem autorização.",
        "sources": ["ISO 14229-1", "device_manager.py", "field_cases_knowledge.json"],
        "validation_status": "VERIFIED",
    },
    {
        "protocol_id": "VAG_KWP1281",
        "name": "VAG KWP1281 (Protocolo Proprietário VW/Audi 1996-2004)",
        "category": "OEM_IMPLEMENTATION",
        "init_method": "5-Baud Init endereço físico VAG (01=Motor, 02=TCM, 03=ABS, 15=Airbag, 17=Kombi) via DBScar VII Opcode 60 09",
        "addressing_mode": "ACK/Complemento byte-a-byte com contador de blocos",
        "services": ["0x00 End", "0x05 ClearFaults (RESTRICTED)", "0x07 ReadFaults", "0x29 GroupReading"],
        "response_rules": "Cada byte recebido é confirmado pelo complemento (~byte) até fim do bloco 0x03",
        "timings": {"baudrate_range": "1200..9600..10400"},
        "error_handling": "Dessincronização de contador de bloco derruba a sessão imediatamente",
        "recovery_strategy": "Fechar canal e re-executar 5-baud init via DBScar VII (60 09).",
        "limitations": "NÃO suportado pelo Vgate vLinker MC+ (ELM327/STN). Exige Launch DBScar VII ou cabo KKL/VCDS.",
        "sources": ["protocol_engine.py", "dbscar7/OPCODES.md"],
        "validation_status": "DOCUMENTED",
    },
    {
        "protocol_id": "VAG_KWP2000_NATIVE",
        "name": "VAG KWP2000 / TP2.0 (10 89 + 18 00 FF 00)",
        "category": "OEM_IMPLEMENTATION",
        "init_method": "K-Line Fast Init ATSP5 ATSH 81 <addr> F1 -> 81 -> 10 89 -> 18 00 FF 00",
        "addressing_mode": "Endereçamento físico K-Line 81 <addr> F1",
        "services": ["10 89 VAG Extended Session", "1A 90 VIN", "1A 9B PartNumber", "18 00 FF 00 ReadAllDTCsWithStatus", "21 MeasuringBlocks"],
        "response_rules": "18 00 FF 00 retorna 58 <count> (<2-byte DTC> <1-byte status>)*",
        "timings": {"baudrate": 10400},
        "error_handling": "7F 18 12 se subfunção não suportada; fallback para 18 02 FF 00",
        "recovery_strategy": "Enviar 82 + ATPC antes de mudar de módulo.",
        "limitations": "Módulos secundários VAG em K2-Line (Pino 15) exigem ponte/multiplexador.",
        "sources": ["protocol_engine.py", "vlinker_diag.py"],
        "validation_status": "VERIFIED",
    },
    {
        "protocol_id": "RENAULT_KWP_ON_CAN_10C0",
        "name": "Renault KWP2000-on-CAN (Sessão 10 C0)",
        "category": "OEM_IMPLEMENTATION",
        "init_method": "ATSP6 + ATSH <TX> + ATCRA <RX> + Flow Control -> 10 C0 -> 21 80 / 17 FF 00",
        "addressing_mode": "CAN 11-bit físico (ex: IPC 743->763, UCH 745->765, ABS 740->760)",
        "services": ["10 C0 StartRenaultDiag", "21 80 ReadSystemID", "21 11 / 21 12 ServiceInterval", "17 FF 00 ReadDTCs"],
        "response_rules": "Blocos 21 11 (teto km/meses) e 21 12 (km/dias restantes) decodificados em hex big-endian",
        "timings": {"can_kbps": 500},
        "error_handling": "Timeout se Flow Control ATFCSH/ATCRA não estiver configurado para o par TX/RX do módulo",
        "recovery_strategy": "ATAR + ATSH 7DF ao finalizar consulta ao módulo.",
        "limitations": "Modelos Renault >= 2014 migraram para UDS 10 03 / 19 02 FF / 22 F1 90.",
        "sources": ["protocol_engine.py", "field_cases_knowledge.json"],
        "validation_status": "VERIFIED",
    },
    {
        "protocol_id": "MERCEDES_W910_3SUBNET_CAN",
        "name": "Mercedes-Benz Sprinter W910 (EZS167 3-Subnet CAN)",
        "category": "OBSERVED_BEHAVIOR",
        "init_method": "ATSP6 + filtro físico obrigatório por sub-rede (Powertrain RX=TX+0x08; Gateway RX=TX-0x20; Body/SRS RX=TX-0x80)",
        "addressing_mode": "Assimétrico em 3 sub-redes via Gateway EZS167 (745->725)",
        "services": ["10 03", "19 02 AF", "22 01 00 (Squibs)", "22 02 05 (Tapete Ocupação)"],
        "response_rules": "SRS ORC177 (645->5C5) propaga B1C1E-13 em cascata como U0452-FA no CPC_NG (7E2->7EA)",
        "timings": {"can_kbps": 500},
        "error_handling": "Sem ATCRA físico para 5C5/725, o scanner não recebe a resposta assimétrica do gateway",
        "recovery_strategy": "Aplicar sempre ATCRA <RX_EXATO> conforme tabela de sub-rede.",
        "limitations": "Sprinter/Vito W639 (<=2009) usa K-Line multiplexada/CDI proprietário não coberto pelo vLinker MC+.",
        "sources": ["protocol_engine.py", "field_cases_knowledge.json", "memory.md"],
        "validation_status": "VERIFIED",
    },
    {
        "protocol_id": "LAUNCH_DBSCAR7_55AA_BINARY",
        "name": "Launch DBScar VII Protocolo Binário (55 AA F0 F8)",
        "category": "OBSERVED_BEHAVIOR",
        "init_method": "USB CDC 115200 bps / RFCOMM Ch1 / BLE ISSC UART -> 21 01 (Auth/Standby check) -> 40 01 (Vbat)",
        "addressing_mode": "Frame: 55 AA <dir> <len_be16> <counter> <cmd_2B> <payload> <xor_chk_seed_08>",
        "services": ["21 01 Status", "21 05 ModeDetect (0x002A vs 0x002D)", "40 01 ReadVoltage", "60 1E SetMultiIoLine", "60 09 KWP1281", "62 15 AutoVIN"],
        "response_rules": "VCI->Host usa header 55 AA F8 F0; checksum XOR seed 0x08 sobre len+counter+cmd+payload",
        "timings": {"usb_baud": 115200, "default_timeout_s": 1.5},
        "error_handling": "21 01 -> 0x00 ou 67 04 indica cold-boot standby sem 12V OBD-II (exige warm-handoff 12V)",
        "recovery_strategy": "Conectar 12V no Pino 16 / warm-handoff antes de comandos de barramento.",
        "limitations": "Não é J2534 PassThru nem DoIP Ethernet.",
        "sources": ["dbscar7/dbscar7.py", "dbscar7/OPCODES.md", "docs/DBSCAR7_INTEGRATION_GUIDE.md"],
        "validation_status": "VERIFIED",
    },
]


class AutomotiveKnowledgeCore:
    """
    SQLite + FTS5 Automotive Knowledge Core with in-memory caching,
    hierarchical vehicle/ECU/protocol/parameter/DTC/playbook lookup,
    and relational cascade graph correlation.
    """

    def __init__(self, db_path: Optional[Path] = None, auto_migrate: bool = True) -> None:
        self.db_path = Path(db_path) if db_path else DEFAULT_KC_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._cache: Dict[str, Any] = {}
        self._query_count: int = 0
        self._total_query_ms: float = 0.0
        self._init_schema()
        if auto_migrate:
            self.ensure_migrated()

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            conn.commit()

    def ensure_migrated(self, force: bool = False) -> Dict[str, int]:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM kb_metadata WHERE key='schema_version'").fetchone()
            if row and not force:
                return self.get_stats()
        return self.migrate_all_sources()

    def migrate_all_sources(self) -> Dict[str, int]:
        """Migrates all existing JSON/Python sources into SQLite + FTS5 preserving provenance."""
        self._cache.clear()
        brand_cat = self._load_json(BRAND_CATALOG_PATH, {"brands": {}, "standard_obd2_mode01": [], "standard_uds_dids": []})
        oem_know = self._load_json(OEM_KNOWLEDGE_PATH, {})
        field_cases = self._load_json(FIELD_CASES_PATH, {"cases": []})
        dtc_dict = self._load_json(DTC_DATABASE_PATH, {})
        manuals_doc = self._load_json(WORKSHOP_MANUALS_PATH, {"vehicles": []})
        waveforms_doc = self._load_json(REFERENCE_WAVEFORMS_PATH, {"waveforms": []})

        with self._connect() as conn:
            for tbl in ("vehicles", "ecus", "protocols", "parameters", "dtcs", "playbooks", "relations", "knowledge_fts"):
                conn.execute(f"DELETE FROM {tbl}")

            # 1. Protocols
            for pr in CURATED_PROTOCOLS:
                conn.execute(
                    """INSERT OR REPLACE INTO protocols VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        pr["protocol_id"], pr["name"], pr["category"], pr["init_method"],
                        pr["addressing_mode"], json.dumps(pr["services"], ensure_ascii=False),
                        pr["response_rules"], json.dumps(pr["timings"], ensure_ascii=False),
                        pr["error_handling"], pr["recovery_strategy"], pr["limitations"],
                        json.dumps(pr["sources"], ensure_ascii=False), pr["validation_status"],
                    ),
                )
                self._fts_insert(conn, "PROTOCOL", pr["protocol_id"], pr["name"], f"{pr['category']} {pr['init_method']} {pr['limitations']}", pr["validation_status"])

            # 2. Brand Catalog -> Vehicles (era profiles), ECUs, Parameters, Relations
            for bkey, binfo in brand_cat.get("brands", {}).items():
                bname = binfo.get("display_name", bkey)
                for idx, ep in enumerate(binfo.get("era_profiles", [])):
                    yrs = ep.get("years", [None, None])
                    vid = f"VEH:{bkey}:era_{idx}"
                    conn.execute(
                        """INSERT OR REPLACE INTO vehicles VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            vid, bname, bkey, ep.get("label", bname), ep.get("label", ""),
                            yrs[0], yrs[1], "", "", ep.get("primary_bus", ""),
                            json.dumps(binfo.get("aliases", []), ensure_ascii=False), "",
                            json.dumps([m.get("id") for m in binfo.get("modules", [])], ensure_ascii=False),
                            "[]", "brand_pids_catalog.json", "DOCUMENTED",
                        ),
                    )
                    self._fts_insert(conn, "VEHICLE", vid, f"{bname} {ep.get('label', '')}", f"{ep.get('primary_bus','')} {ep.get('notes','')}", "DOCUMENTED")

                for m in binfo.get("modules", []):
                    eid = f"ECU:{bkey}:{m.get('id', m.get('name'))}"
                    pins = [m["kline_pin"]] if "kline_pin" in m else ([6, 14] if "tx" in m else [])
                    bus = m.get("bus") or ("KLINE" if "kline_pin" in m or "kline_addr" in m else "CAN_11B")
                    proto = "ISO_14230_4_KWP_FAST" if "kline_addr" in m else "ISO_15765_4_CAN_11B_500K"
                    conn.execute(
                        """INSERT OR IGNORE INTO ecus VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            eid, m.get("name", m.get("id", "")), m.get("id", ""),
                            json.dumps([bname], ensure_ascii=False), "", "[]", "[]",
                            m.get("tx", ""), m.get("rx", ""), m.get("kline_addr", ""),
                            proto, bus, json.dumps(pins), "PHYSICAL", "", "[]", "[]", "[]", "[]",
                            "[]", "[]", json.dumps(["brand_pids_catalog.json"]), "DOCUMENTED",
                        ),
                    )
                    self._fts_insert(conn, "ECU", eid, f"{bname} {m.get('name','')}", f"{m.get('id','')} TX={m.get('tx','')} RX={m.get('rx','')} {bus}", "DOCUMENTED")

                for p in binfo.get("pids_dids", []):
                    cmd = p.get("cmd", "")
                    pid_id = f"PARAM:{bkey}:{cmd.replace(' ', '')}:{p.get('module', 'ECM')}"
                    ptype = "UDS_DID" if cmd.startswith("22") else ("KWP_BLOCK" if cmd.startswith(("21", "1A")) else "OBD_PID")
                    vstate = "VERIFIED" if p.get("verified") else "DOCUMENTED"
                    conn.execute(
                        """INSERT OR REPLACE INTO parameters VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            pid_id, cmd, ptype, cmd.split()[0] if cmd else "", p.get("module", ""),
                            p.get("session", ""), p.get("formula", ""), p.get("unit", ""),
                            None, None, "unsigned", "big", None,
                            f"Sessão {p.get('session', '')}".strip(), p.get("reference", ""),
                            "", json.dumps([bname], ensure_ascii=False), "brand_pids_catalog.json", vstate,
                        ),
                    )
                    self._fts_insert(conn, "PARAMETER", pid_id, f"{cmd} {p.get('name','')}", f"{bname} {p.get('module','')} {p.get('unit','')}", vstate)

            # Standard OBD-II Mode 01 & UDS DIDs
            for p in brand_cat.get("standard_obd2_mode01", []):
                pid_id = f"PARAM:STD:{p['pid']}"
                conn.execute(
                    """INSERT OR REPLACE INTO parameters VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        pid_id, p["pid"], "OBD_PID", "01", "ECM", "OBD2_SAE_J1979",
                        p.get("formula", ""), p.get("unit", ""), None, None, "unsigned", "big", None,
                        "Sessão 10 01 (Padrão)", "", p.get("trap", ""), json.dumps(["Universal OBD-II"]),
                        "brand_pids_catalog.json", "VERIFIED",
                    ),
                )
                self._fts_insert(conn, "PARAMETER", pid_id, f"{p['pid']} {p['name']}", f"{p.get('category','')} {p.get('trap','')}", "VERIFIED")

            for d in brand_cat.get("standard_uds_dids", []):
                did_id = f"PARAM:UDS:{d['did'].replace(' ', '')}"
                conn.execute(
                    """INSERT OR REPLACE INTO parameters VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        did_id, d["did"], "UDS_DID", "22", "ANY_UDS", "UDS_ISO_14229",
                        "", d.get("unit", ""), None, None, "ascii/hex", "big", None,
                        "Sessão 10 01 ou 10 03", "", "", json.dumps(["Universal ISO 14229"]),
                        "brand_pids_catalog.json", "VERIFIED",
                    ),
                )

            # 3. DTC Database (2069+ codes)
            dtc_rows = [
                (
                    code.upper(), desc, self._infer_dtc_system(code), "", "",
                    "[]", "[]", "[]", "[]", "[]", "[]",
                    json.dumps(["dtc_database.json"]), "DOCUMENTED",
                )
                for code, desc in dtc_dict.items()
            ]
            conn.executemany("INSERT OR REPLACE INTO dtcs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", dtc_rows)
            for code, desc in dtc_dict.items():
                self._fts_insert(conn, "DTC", code.upper(), f"{code.upper()} {desc}", self._infer_dtc_system(code), "DOCUMENTED")

            # 4. Field Cases -> Vehicles (exact), ECUs (with HW/SW refs), Proven DTC causes, Relations
            for c in field_cases.get("cases", []):
                cid = c["case_id"]
                veh = c.get("vehicle", {})
                v_id = f"VEH:{cid}"
                v_title = f"{veh.get('brand','')} {veh.get('model','')} ({veh.get('year','')})".strip()
                conn.execute(
                    """INSERT OR REPLACE INTO vehicles VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        v_id, veh.get("brand", ""), "", veh.get("model", ""), "",
                        veh.get("year"), veh.get("year"), veh.get("engine_code", ""),
                        "", ", ".join(c.get("protocols", [])),
                        json.dumps([veh.get("vin_masked", "")[:3]] if veh.get("vin_masked") else []),
                        veh.get("vin_masked", ""),
                        json.dumps([m.get("name") for m in c.get("modules", [])], ensure_ascii=False),
                        json.dumps([m.get("sw_version") for m in c.get("modules", []) if m.get("sw_version")], ensure_ascii=False),
                        f"field_cases_knowledge.json:{cid}", "VERIFIED",
                    ),
                )
                self._fts_insert(conn, "CASE", cid, c.get("title", ""), f"{v_title} {' '.join(c.get('symptoms', []))} {c.get('procedure', '')}", "VERIFIED")

                for m in c.get("modules", []):
                    eid = f"ECU:{cid}:{m.get('role','')}:{m.get('part_number') or m.get('name','')}"
                    conn.execute(
                        """INSERT OR REPLACE INTO ecus VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            eid, m.get("name", ""), m.get("role", ""),
                            json.dumps([v_title], ensure_ascii=False), "",
                            json.dumps([m["part_number"]] if m.get("part_number") else []),
                            json.dumps([m["sw_version"]] if m.get("sw_version") else []),
                            m.get("tx_id", ""), m.get("rx_id", ""), "",
                            ", ".join(c.get("protocols", [])), "CAN_11B",
                            json.dumps([m.get("obd_pin", 6)]), "PHYSICAL", "",
                            "[]", "[]", "[]", "[]", "[]",
                            json.dumps([c.get("procedure", "")], ensure_ascii=False),
                            json.dumps([f"field_cases_knowledge.json:{cid}"]), "VERIFIED",
                        ),
                    )
                    conn.execute(
                        "INSERT INTO relations (source_type, source_id, relation, target_type, target_id, mechanism, confidence, source, validation_status) VALUES (?,?,?,?,?,?,?,?,?)",
                        ("VEHICLE", v_id, "HAS_ECU", "ECU", eid, "", 1.0, cid, "VERIFIED"),
                    )

                for d in c.get("dtcs", []):
                    dcode = d["code"].upper()
                    proven = [c.get("epistemic_chain", {}).get("conclusion", "")] if d.get("is_root", True) else []
                    tests = c.get("epistemic_chain", {}).get("discriminatory_tests", [])
                    rel_params = [pd["id"] for pd in c.get("pids_and_dids", [])]
                    existing = conn.execute("SELECT description, proven_causes_json, related_params_json, discriminatory_tests_json, references_json FROM dtcs WHERE code=?", (dcode,)).fetchone()
                    if existing:
                        prev_proven = json.loads(existing["proven_causes_json"] or "[]")
                        prev_params = json.loads(existing["related_params_json"] or "[]")
                        prev_tests = json.loads(existing["discriminatory_tests_json"] or "[]")
                        prev_refs = json.loads(existing["references_json"] or "[]")
                        conn.execute(
                            """UPDATE dtcs SET proven_causes_json=?, related_params_json=?, discriminatory_tests_json=?, references_json=?, validation_status='VERIFIED' WHERE code=?""",
                            (
                                json.dumps(list(dict.fromkeys(prev_proven + [p for p in proven if p])), ensure_ascii=False),
                                json.dumps(list(dict.fromkeys(prev_params + rel_params)), ensure_ascii=False),
                                json.dumps(list(dict.fromkeys(prev_tests + tests)), ensure_ascii=False),
                                json.dumps(list(dict.fromkeys(prev_refs + [cid])), ensure_ascii=False),
                                dcode,
                            ),
                        )
                    else:
                        conn.execute(
                            """INSERT OR REPLACE INTO dtcs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (
                                dcode, d.get("description", ""), d.get("module", "POWERTRAIN"),
                                "", d.get("status", ""), "[]",
                                json.dumps([p for p in proven if p], ensure_ascii=False),
                                json.dumps(rel_params, ensure_ascii=False),
                                json.dumps(tests, ensure_ascii=False),
                                "[]",
                                json.dumps([d["caused_by"]] if d.get("caused_by") else []),
                                json.dumps([f"field_cases_knowledge.json:{cid}"]), "VERIFIED",
                            ),
                        )
                    conn.execute(
                        "INSERT INTO relations (source_type, source_id, relation, target_type, target_id, mechanism, confidence, source, validation_status) VALUES (?,?,?,?,?,?,?,?,?)",
                        ("CASE", cid, "REPORTS_DTC", "DTC", dcode, d.get("status", ""), 1.0, cid, "VERIFIED"),
                    )
                    if d.get("caused_by"):
                        conn.execute(
                            "INSERT INTO relations (source_type, source_id, relation, target_type, target_id, mechanism, confidence, source, validation_status) VALUES (?,?,?,?,?,?,?,?,?)",
                            ("DTC", d["caused_by"].upper(), "CAUSES_CASCADE_DTC", "DTC", dcode, c.get("epistemic_chain", {}).get("conclusion", ""), 0.96, cid, "VERIFIED"),
                        )

                for sym in c.get("symptoms", []):
                    conn.execute(
                        "INSERT INTO relations (source_type, source_id, relation, target_type, target_id, mechanism, confidence, source, validation_status) VALUES (?,?,?,?,?,?,?,?,?)",
                        ("SYMPTOM", sym, "OBSERVED_IN_CASE", "CASE", cid, "", 1.0, cid, "VERIFIED"),
                    )

            # 5. Manuals & Waveforms -> FTS5
            for man in manuals_doc.get("vehicles", []):
                mid = man.get("id", "")
                if mid:
                    self._fts_insert(conn, "MANUAL", mid, man.get("model_name", mid), f"{man.get('engine_code','')} {man.get('ecu_system','')}", "DOCUMENTED")
            for wf in waveforms_doc.get("waveforms", []):
                wid = wf.get("id", "")
                if wid:
                    self._fts_insert(conn, "WAVEFORM", wid, wf.get("name", wid), f"{wf.get('category','')} {wf.get('system','')} {wf.get('description','')}", "DOCUMENTED")

            # 6. Diagnostic Playbooks (migrating hardcoded rules A-F + field procedures)
            for pb in self._build_builtin_playbooks():
                conn.execute(
                    """INSERT OR REPLACE INTO playbooks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        pb["playbook_id"], pb["title"],
                        json.dumps(pb["applicability"], ensure_ascii=False),
                        json.dumps(pb["preconditions"], ensure_ascii=False),
                        json.dumps(pb["tools"], ensure_ascii=False),
                        json.dumps(pb["sequence"], ensure_ascii=False),
                        json.dumps(pb["expected_responses"], ensure_ascii=False),
                        json.dumps(pb["decoding_rules"], ensure_ascii=False),
                        json.dumps(pb["interpretation_rules"], ensure_ascii=False),
                        pb["error_handling"], pb["recovery"],
                        json.dumps(pb["safety_rules"], ensure_ascii=False),
                        json.dumps(pb["evidence_requirements"], ensure_ascii=False),
                        json.dumps(pb["tests"], ensure_ascii=False),
                        pb["source"], pb["validation_status"],
                    ),
                )
                self._fts_insert(conn, "PLAYBOOK", pb["playbook_id"], pb["title"], json.dumps(pb["applicability"], ensure_ascii=False), pb["validation_status"])

            conn.execute("INSERT OR REPLACE INTO kb_metadata VALUES ('schema_version', '3.0.0')")
            conn.commit()

        return self.get_stats()

    @staticmethod
    def _load_json(path: Path, default: Any) -> Any:
        if not path.exists():
            return default
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning(f"[KnowledgeCore] Failed to load {path}: {exc}")
            return default

    @staticmethod
    def _fts_insert(conn: sqlite3.Connection, etype: str, eid: str, title: str, body: str, status: str) -> None:
        conn.execute(
            "INSERT INTO knowledge_fts (entity_type, entity_id, title, body, validation_status) VALUES (?,?,?,?,?)",
            (etype, eid, title, body, status),
        )

    @staticmethod
    def _infer_dtc_system(code: str) -> str:
        c = code.strip().upper()
        if c.startswith("P"):
            return "POWERTRAIN"
        if c.startswith("C"):
            return "CHASSIS_ABS_ESP"
        if c.startswith("B"):
            return "BODY_SRS_COMFORT"
        if c.startswith("U"):
            return "NETWORK_CAN"
        return "UNKNOWN"

    @staticmethod
    def _build_builtin_playbooks() -> List[Dict[str, Any]]:
        return [
            {
                "playbook_id": "PB-CAN-CASCADE-P0016",
                "title": "Isolamento de Cascata CAN P0016 (DME) -> C12080 (PSM+) / C12097 (PASM)",
                "applicability": {"dtcs": ["P0016", "C12080", "C12097"], "brands": ["Porsche", "VAG"]},
                "preconditions": ["Ignição ON / Motor em marcha lenta ou partida a frio"],
                "tools": ["vLinker MC+ / DBScar VII", "Hantek 1008C (CH1 CKP, CH2 CMP)"],
                "sequence": ["Ler DTCs DME (7E0->7E8), PSM+ (713->77D) e PASM (755->7BF)", "Ler Freeze Frame Modo 02 do P0016 (ECT e RPM)", "Comparar fase CKP vs CMP na partida a frio no Hantek 1008C"],
                "expected_responses": ["P0016 ativo no DME enquanto PDK (7E1->7E9) tem 0 DTCs"],
                "decoding_rules": ["C12080 e C12097 são consequência da invalidação do flag de torque pelo DME"],
                "interpretation_rules": ["Se Freeze Frame ocorrer em partida a frio (~20°C), confirma falha mecânica/hidráulica de variador VVT no Banco 1"],
                "error_handling": "BUFFER FULL se ATCM 000 aberto; usar filtro físico ATCRA",
                "recovery": "ATAR + ATSH 7DF ao trocar de módulo",
                "safety_rules": ["Somente leitura (proibido apagar DTCs antes de gravar Freeze Frame)"],
                "evidence_requirements": ["Freeze Frame Modo 02", "Captura CKP/CMP Hantek"],
                "tests": ["TEST-P0016-FREEZE-FRAME-AND-SCOPE"],
                "source": "field_cases_knowledge.json:CASE-003",
                "validation_status": "VERIFIED",
            },
            {
                "playbook_id": "PB-W910-SRS-MAT-VS-SQUIB",
                "title": "Mercedes Sprinter W910: Tapete Ocupação (300-400 Ω) vs Squib (2.4 Ω) e Cascata U0452-FA",
                "applicability": {"dtcs": ["B1C1E-13", "U0452-FA"], "brands": ["Mercedes-Benz"], "models": ["Sprinter W910"]},
                "preconditions": ["Ignição ON", "Filtro físico assimétrico SRS ORC177 (645->5C5)"],
                "tools": ["vLinker MC+ / DBScar VII", "Resistor de precisão 330 Ω"],
                "sequence": ["Configurar ATSH 645 / ATCRA 5C5", "Ler 19 02 AF, DID 22 01 00 (Squibs) e DID 22 02 05 (Tapete)", "Aplicar resistor 330 Ω no conector do tapete e reler status do B1C1E-13"],
                "expected_responses": ["Squibs ~2.4 Ω (OK)", "Status do B1C1E-13 transita de 0x29 (Ativo) para 0x28 (Histórico) com 330 Ω"],
                "decoding_rules": ["Squibs normais: 2.2..3.3 Ω; Tapete W910: 300..400 Ω"],
                "interpretation_rules": ["U0452-FA no CPC_NG (7E2->7EA) é cascata do ORC177 via Gateway EZS167 (745->725)"],
                "error_handling": "Sem resposta do ORC177 se ATCRA 5C5 não for aplicado",
                "recovery": "ATAR + ATSH 7DF",
                "safety_rules": ["NUNCA medir resistência de espoleta com multímetro comum conectado"],
                "evidence_requirements": ["DID 22 01 00", "DID 22 02 05", "Status 0x29 -> 0x28"],
                "tests": ["TEST-330OHM-MAT-SIMULATION"],
                "source": "field_cases_knowledge.json:CASE-005",
                "validation_status": "VERIFIED",
            },
            {
                "playbook_id": "PB-VAG-BOOST-16BIT-255KPA",
                "title": "Detecção de Armadilha 8-bit 255 kPa (PID 010B) & Overboost VNT G581",
                "applicability": {"dtcs": ["P00AF", "P0234"], "pids": ["010B"]},
                "preconditions": ["Motor em carga / aceleração"],
                "tools": ["vLinker MC+ / DBScar VII"],
                "sequence": ["Monitorar PID 010B vs PID 0170 (16-bit Boost)", "Em sessão 10 03 ler DID 22 20 BD (posição mV G581)"],
                "expected_responses": ["PID 010B trava em 255 kPa enquanto PID 0170 revela pico real > 255 kPa"],
                "decoding_rules": ["010B é 1 byte (teto 255 kPa = +1.64 bar relativo)"],
                "interpretation_rules": ["Excursão travada em mV no DID 22 20 BD confirma travamento mecânico das aletas VNT"],
                "error_handling": "Lembrar de voltar para 10 01 antes de ler Modo 01 em DCM6.2V",
                "recovery": "10 01",
                "safety_rules": ["Somente leitura"],
                "evidence_requirements": ["PID 0170 > 255 kPa", "DID 22 20 BD mV"],
                "tests": ["TEST-16BIT-BOOST-0170-AND-DID-2220BD"],
                "source": "core/diagnostic_engine.py:RuleC",
                "validation_status": "VERIFIED",
            },
            {
                "playbook_id": "PB-P0171-STATIC-RAMP-35S",
                "title": "Teste de Rampa Estática P0171 (750 RPM vs 3400 RPM: Vácuo vs MAF/Combustível)",
                "applicability": {"dtcs": ["P0171"]},
                "preconditions": ["Motor aquecido (ECT > 80°C)"],
                "tools": ["vLinker MC+ (flight_recorder_3min.py)"],
                "sequence": ["Gravar STFT (0106), LTFT (0107) e MAF (0110) por 15s a 750 RPM", "Manter 3400 RPM constantes sem carga por 20s"],
                "expected_responses": ["Vazamento de vácuo: (STFT+LTFT) cai para ~0% a 3400 RPM", "Déficit proporcional (MAF/Bomba): (STFT+LTFT) sobe > +25% a 3400 RPM"],
                "decoding_rules": ["Fuel Trim = (byte - 128) * 100 / 128 %"],
                "interpretation_rules": ["Separa deterministicamente entrada falsa de ar de déficit de vazão/MAF"],
                "error_handling": "Repetir se motor frio (malha aberta)",
                "recovery": "N/A",
                "safety_rules": ["Veículo estacionado em P/N com freio de estacionamento"],
                "evidence_requirements": ["Série temporal STFT/LTFT 750 vs 3400 RPM"],
                "tests": ["TEST-STATIC-RAMP-P0171"],
                "source": "core/diagnostic_engine.py:RuleD",
                "validation_status": "VERIFIED",
            },
            {
                "playbook_id": "PB-HPFP-DUAL-SCOPE-MOSFET",
                "title": "HPFP GDI P0251-13 / P0087: Prova Física 2 Canais Hantek 1008C (MOSFET ECU)",
                "applicability": {"dtcs": ["P0251", "P0251-13", "P0087"], "brands": ["Ford", "VAG", "PSA"]},
                "preconditions": ["Conector da válvula dosadora HPFP acessível"],
                "tools": ["Hantek 1008C (CH1 +V, CH2 Retorno Low-Side PWM, 5 V/div, 10 ms/div)", "Lâmpada de carga"],
                "sequence": ["Conectar lâmpada de carga nos 2 pinos da válvula HPFP", "Capturar pulso de partida em CH1 e CH2 simultaneamente"],
                "expected_responses": ["Normal: CH2 aterra a ~0V (ΔV ~ 11.5V)", "MOSFET aberto na ECU: CH1 e CH2 sobem juntos para +11.5V (ΔV = 0V)"],
                "decoding_rules": ["ΔV = V_ch1_peak - V_ch2_min_during_pulse"],
                "interpretation_rules": ["ΔV < 1.0V comprova queima interna do transistor MOSFET low-side dentro da ECM"],
                "error_handling": "Parar hantek_live_server.py se operador preferir Scope.exe",
                "recovery": "N/A",
                "safety_rules": ["Não injetar +12V direto no pino da ECM"],
                "evidence_requirements": ["Captura dual-channel Hantek 1008C"],
                "tests": ["TEST-HANTEK-DUAL-CH-HPFP-LOAD"],
                "source": "core/diagnostic_engine.py:RuleE",
                "validation_status": "VERIFIED",
            },
        ]

    # ── Fast Structured Query API ────────────────────────────────────────────

    def _track(self, t0: float) -> float:
        ms = (time.perf_counter() - t0) * 1000.0
        self._query_count += 1
        self._total_query_ms += ms
        return round(ms, 4)

    def query_dtc(self, code: str) -> Dict[str, Any]:
        t0 = time.perf_counter()
        clean = code.split("(", 1)[0].strip().upper()
        cache_key = f"dtc:{clean}"
        if cache_key in self._cache:
            return {**self._cache[cache_key], "_latency_ms": self._track(t0), "_cache_hit": True}

        with self._db() as conn:
            row = conn.execute(
                "SELECT * FROM dtcs WHERE code=? OR code=? OR code=? LIMIT 1",
                (clean, clean[:5], clean[:4]),
            ).fetchone()
            rels = conn.execute(
                "SELECT * FROM relations WHERE (source_type='DTC' AND source_id=?) OR (target_type='DTC' AND target_id=?)",
                (clean, clean),
            ).fetchall()

        if not row:
            res = {
                "code": clean,
                "found": False,
                "description": None,
                "system": self._infer_dtc_system(clean),
                "possible_causes": [],
                "proven_causes": [],
                "related_params": [],
                "discriminatory_tests": [],
                "cascade_relations": [dict(r) for r in rels],
                "references": [],
                "source": None,
                "validation_status": "UNKNOWN",
            }
        else:
            refs = json.loads(row["references_json"] or "[]")
            res = {
                "code": row["code"],
                "found": True,
                "description": row["description"],
                "system": row["system"],
                "possible_causes": json.loads(row["possible_causes_json"] or "[]"),
                "proven_causes": json.loads(row["proven_causes_json"] or "[]"),
                "related_params": json.loads(row["related_params_json"] or "[]"),
                "discriminatory_tests": json.loads(row["discriminatory_tests_json"] or "[]"),
                "oem_particularities": json.loads(row["oem_particularities_json"] or "[]"),
                "related_dtcs": json.loads(row["related_dtcs_json"] or "[]"),
                "references": refs,
                "source": refs[0] if refs else None,
                "cascade_relations": [dict(r) for r in rels],
                "validation_status": row["validation_status"],
            }
        self._cache[cache_key] = res
        return {**res, "_latency_ms": self._track(t0), "_cache_hit": False}

    def query_vehicles(
        self,
        manufacturer: Optional[str] = None,
        model: Optional[str] = None,
        engine: Optional[str] = None,
        vin_wmi: Optional[str] = None,
        validation_status: Optional[str] = None,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        clauses, params = [], []
        if manufacturer:
            clauses.append("(LOWER(manufacturer) LIKE ? OR LOWER(brand_key) LIKE ?)")
            params.extend([f"%{manufacturer.lower()}%", f"%{manufacturer.lower()}%"])
        if model:
            clauses.append("LOWER(model) LIKE ?")
            params.append(f"%{model.lower()}%")
        if engine:
            clauses.append("LOWER(engine) LIKE ?")
            params.append(f"%{engine.lower()}%")
        if vin_wmi:
            clauses.append("(LOWER(vin_masked) LIKE ? OR LOWER(vin_wmi_json) LIKE ?)")
            params.extend([f"{vin_wmi[:3].lower()}%", f"%{vin_wmi[:3].lower()}%"])
        if validation_status:
            clauses.append("validation_status = ?")
            params.append(validation_status.strip().upper())

        sql = "SELECT * FROM vehicles"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " LIMIT 50"
        with self._db() as conn:
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        return {"count": len(rows), "vehicles": rows, "_latency_ms": self._track(t0)}

    def query_ecus(
        self,
        ecu_name: Optional[str] = None,
        hw_ref: Optional[str] = None,
        tx_id: Optional[str] = None,
        protocol_id: Optional[str] = None,
        validation_status: Optional[str] = None,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        clauses, params = [], []
        if ecu_name:
            clauses.append("(LOWER(name) LIKE ? OR LOWER(ecu_id) LIKE ?)")
            params.extend([f"%{ecu_name.lower()}%", f"%{ecu_name.lower()}%"])
        if hw_ref:
            clauses.append("LOWER(hw_refs_json) LIKE ?")
            params.append(f"%{hw_ref.lower()}%")
        if tx_id:
            clauses.append("UPPER(tx_id) = ?")
            params.append(tx_id.strip().upper())
        if protocol_id:
            clauses.append("LOWER(protocol_id) LIKE ?")
            params.append(f"%{protocol_id.lower()}%")
        if validation_status:
            clauses.append("validation_status = ?")
            params.append(validation_status.strip().upper())
        sql = "SELECT * FROM ecus"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " LIMIT 50"
        with self._db() as conn:
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        return {"count": len(rows), "ecus": rows, "_latency_ms": self._track(t0)}

    def query_parameters(self, identifier: Optional[str] = None, module: Optional[str] = None, validation_status: Optional[str] = None) -> Dict[str, Any]:
        t0 = time.perf_counter()
        clauses, params = [], []
        if identifier:
            clean = identifier.strip().upper().replace(" ", "")
            clauses.append("REPLACE(UPPER(identifier), ' ', '') LIKE ?")
            params.append(f"%{clean}%")
        if module:
            clauses.append("LOWER(module) LIKE ?")
            params.append(f"%{module.lower()}%")
        if validation_status:
            clauses.append("validation_status = ?")
            params.append(validation_status.strip().upper())
        sql = "SELECT * FROM parameters"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " LIMIT 50"
        with self._db() as conn:
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        return {"count": len(rows), "parameters": rows, "_latency_ms": self._track(t0)}

    def query_protocols(self, protocol_id: Optional[str] = None) -> Dict[str, Any]:
        t0 = time.perf_counter()
        with self._db() as conn:
            if protocol_id:
                rows = [dict(r) for r in conn.execute("SELECT * FROM protocols WHERE LOWER(protocol_id) LIKE ? OR LOWER(name) LIKE ?", (f"%{protocol_id.lower()}%", f"%{protocol_id.lower()}%")).fetchall()]
            else:
                rows = [dict(r) for r in conn.execute("SELECT * FROM protocols").fetchall()]
        return {"count": len(rows), "protocols": rows, "_latency_ms": self._track(t0)}

    def query_playbooks(self, dtc: Optional[str] = None, playbook_id: Optional[str] = None) -> Dict[str, Any]:
        t0 = time.perf_counter()
        with self._db() as conn:
            if playbook_id:
                rows = [dict(r) for r in conn.execute("SELECT * FROM playbooks WHERE playbook_id=?", (playbook_id,)).fetchall()]
            elif dtc:
                rows = [dict(r) for r in conn.execute("SELECT * FROM playbooks WHERE UPPER(applicability_json) LIKE ?", (f"%{dtc.strip().upper()}%",)).fetchall()]
            else:
                rows = [dict(r) for r in conn.execute("SELECT * FROM playbooks").fetchall()]
        return {"count": len(rows), "playbooks": rows, "_latency_ms": self._track(t0)}

    def search_fts(
        self,
        query: str,
        limit: int = 25,
        validation_status: Optional[str] = None,
        entity_type: Optional[str] = None,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        tokens = [t.strip() for t in query.replace("-", " ").split() if t.strip()]
        if not tokens:
            return {"query": query, "count": 0, "hits": [], "_latency_ms": self._track(t0)}
        fts_expr = " AND ".join(f'"{t}"*' for t in tokens)
        sql = "SELECT entity_type, entity_id, title, body, validation_status FROM knowledge_fts WHERE knowledge_fts MATCH ?"
        params: List[Any] = [fts_expr]
        if validation_status:
            sql += " AND validation_status = ?"
            params.append(validation_status.strip().upper())
        if entity_type:
            sql += " AND entity_type = ?"
            params.append(entity_type.strip().upper())
        sql += " LIMIT ?"
        params.append(limit)
        with self._db() as conn:
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        return {"query": query, "count": len(rows), "hits": rows, "_latency_ms": self._track(t0)}

    def correlate_cascade(self, dtcs: List[str]) -> Dict[str, Any]:
        t0 = time.perf_counter()
        norm = [d.strip().upper() for d in dtcs if d]
        if not norm:
            return {"cascades": [], "_latency_ms": self._track(t0)}
        placeholders = ",".join("?" for _ in norm)
        with self._db() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    f"SELECT * FROM relations WHERE relation='CAUSES_CASCADE_DTC' AND (source_id IN ({placeholders}) OR target_id IN ({placeholders}))",
                    norm + norm,
                ).fetchall()
            ]
        return {"cascades": rows, "count": len(rows), "_latency_ms": self._track(t0)}

    def get_stats(self) -> Dict[str, Any]:
        with self._db() as conn:
            counts = {}
            for tbl in ("vehicles", "ecus", "protocols", "parameters", "dtcs", "playbooks", "relations"):
                counts[tbl] = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            counts["avg_query_ms"] = round(self._total_query_ms / self._query_count, 4) if self._query_count else 0.0
            counts["total_queries"] = self._query_count
            return counts


knowledge_core = AutomotiveKnowledgeCore()
