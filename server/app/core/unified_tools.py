"""
unified_tools.py — Unified Agent Tool Registry
Exposes standardized, discoverable, safety-guarded tools across:
- Vehicle tools
- ECU tools
- Protocol tools
- VCI tools
- Diagnostic tools
- Knowledge tools
- Evidence tools
- Research (Oscilloscope) tools
Consumed by AI Agent, Hybrid AI Orchestrator, Dev Agent, and CLI.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
import inspect
import json
import logging
import time
import urllib.request
from typing import Any, Callable, Dict, List, Optional

from app.core.device_manager import capability_registry, safety_guard
from app.core.evidence_engine import evidence_engine
from app.core.fast_execution import fast_engine
from app.core.knowledge_engine import knowledge_engine
from app.core.protocol_engine import protocol_engine
from app.core.session_manager import comm_session_manager
from app.core.vci_manager import vci_manager

logger = logging.getLogger("cardiag.core.unified_tools")


@dataclass
class ToolSpec:
    name: str
    category: str  # vehicle | ecu | protocol | vci | diagnostic | knowledge | evidence | research
    description: str
    parameters_schema: Dict[str, Any]
    safety_level: str  # READ_ONLY | SESSION_SAFE | RESTRICTED_AUTH_REQUIRED
    handler: Callable[..., Any]

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "category": self.category,
            "description": self.description,
            "parameters": self.parameters_schema,
            "safety_level": self.safety_level,
        }

    def to_gemini_declaration(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters_schema,
        }


class UnifiedToolRegistry:
    """Single standardized tool registry for all AgentCarDiag AI agents and orchestrators."""

    def __init__(self) -> None:
        self._tools: Dict[str, ToolSpec] = {}
        self._register_builtin_tools()

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def list_tools(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
        specs = self._tools.values()
        if category:
            specs = [s for s in specs if s.category == category]
        return [s.to_public_dict() for s in specs]

    def get_tool(self, name: str) -> Optional[ToolSpec]:
        return self._tools.get(name)

    def to_gemini_function_declarations(self, categories: Optional[List[str]] = None) -> Dict[str, Any]:
        decls = []
        for s in self._tools.values():
            if categories and s.category not in categories:
                continue
            decls.append(s.to_gemini_declaration())
        return {"functionDeclarations": decls}

    async def invoke(self, name: str, args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        spec = self._tools.get(name)
        if not spec:
            return {"ok": False, "error": f"Ferramenta desconhecida: '{name}'"}
        t0 = time.perf_counter()
        try:
            call_args = args or {}
            res = spec.handler(**call_args)
            if inspect.isawaitable(res):
                res = await res
            lat_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            if isinstance(res, dict):
                return {**res, "_tool": name, "_latency_ms": lat_ms}
            return {"ok": True, "result": res, "_tool": name, "_latency_ms": lat_ms}
        except Exception as exc:
            lat_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            logger.error(f"[UnifiedTools] Error executing {name}: {exc}")
            return {"ok": False, "error": str(exc), "_tool": name, "_latency_ms": lat_ms}

    def _register_builtin_tools(self) -> None:
        # 1. VEHICLE TOOLS
        self.register(
            ToolSpec(
                name="resolve_vehicle",
                category="vehicle",
                description="Identifica montadora, ano, barramento primário, pinos OBD permitidos, comandos proprietários e adaptador recomendado a partir de texto, marca, ano ou VIN.",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {
                        "vehicle_text": {"type": "STRING", "description": "Ex: 'BMW E46 2002' ou 'VW Golf MK7'"},
                        "brand": {"type": "STRING", "description": "Marca opcional"},
                        "year": {"type": "INTEGER", "description": "Ano modelo opcional"},
                        "vin": {"type": "STRING", "description": "VIN de 17 caracteres opcional"},
                    },
                },
                safety_level="READ_ONLY",
                handler=lambda vehicle_text="", brand="", year=None, vin="": fast_engine.identify_vehicle(
                    vehicle_text=vehicle_text, brand=brand, year=year, vin=vin
                ),
            )
        )

        # 2. VCI TOOLS
        self.register(
            ToolSpec(
                name="vci_discover",
                category="vci",
                description="Descobre interfaces VCI disponíveis (DBScar VII USB/BLE, vLinker BLE, ESP32-S3) e recomenda a prioritária.",
                parameters_schema={"type": "OBJECT", "properties": {}},
                safety_level="READ_ONLY",
                handler=lambda: vci_manager.discover_hardware(),
            )
        )
        self.register(
            ToolSpec(
                name="vci_select",
                category="vci",
                description="Seleciona a VCI ativa ('auto', 'dbscar7_usb', 'dbscar7_ble', 'vlinker_ble', 'esp32_scanner').",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {"adapter_id": {"type": "STRING"}},
                    "required": ["adapter_id"],
                },
                safety_level="SESSION_SAFE",
                handler=lambda adapter_id="auto": vci_manager.select_vci(adapter_id),
            )
        )
        self.register(
            ToolSpec(
                name="vci_capabilities",
                category="vci",
                description="Consulta capacidades validadas vs teóricas, pinos, protocolos e limitações dos equipamentos (DBScar VII, vLinker MC+, ESP32-S3, Hantek 1008C).",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {"device_family": {"type": "STRING"}},
                },
                safety_level="READ_ONLY",
                handler=lambda device_family="": (
                    capability_registry.get_profile(device_family).to_dict()
                    if device_family and capability_registry.get_profile(device_family)
                    else capability_registry.list_profiles()
                ),
            )
        )
        self.register(
            ToolSpec(
                name="vci_session_state",
                category="vci",
                description="Retorna o estado persistente da sessão de comunicação atual (VCI, protocolo, pino, latência, reuso).",
                parameters_schema={"type": "OBJECT", "properties": {}},
                safety_level="READ_ONLY",
                handler=lambda: comm_session_manager.get_state().to_dict(),
            )
        )

        # 3. PROTOCOL TOOLS
        self.register(
            ToolSpec(
                name="protocol_plan",
                category="protocol",
                description="Gera plano de inicialização protocolo-consciente (CAN 11-bit anti-BUFFER FULL, ISO9141, KWP 5-Baud, KWP Fast, Renault 10 C0).",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {
                        "mode": {"type": "STRING"},
                        "tx_id": {"type": "STRING"},
                        "rx_id": {"type": "STRING"},
                        "kline_target_addr": {"type": "STRING"},
                    },
                    "required": ["mode"],
                },
                safety_level="READ_ONLY",
                handler=lambda mode="CAN_11B", tx_id="7E0", rx_id="7E8", kline_target_addr="10": (
                    protocol_engine.build_vlinker_init_plan(
                        mode=mode, tx_id=tx_id, rx_id=rx_id, kline_target_addr=kline_target_addr
                    ).to_dict()
                ),
            )
        )
        self.register(
            ToolSpec(
                name="protocol_decode_pid",
                category="protocol",
                description="Decodifica bytes de PID OBD-II Modo 01 com detecção automática de armadilhas (ex: saturação 255 kPa no PID 010B).",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {
                        "pid": {"type": "STRING"},
                        "data_bytes": {"type": "ARRAY", "items": {"type": "INTEGER"}},
                    },
                    "required": ["pid", "data_bytes"],
                },
                safety_level="READ_ONLY",
                handler=lambda pid, data_bytes: protocol_engine.decode_obd_pid(pid, data_bytes),
            )
        )

        # 4. ECU TOOLS (all protected by SafetyPolicyGuard + SessionManager)
        self.register(
            ToolSpec(
                name="ecu_read_pid",
                category="ecu",
                description="Lê e decodifica um PID OBD-II em tempo real através da VCI ativa (com reuso de sessão e recuperação).",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {
                        "pid": {"type": "STRING", "description": "Código HEX do PID, ex: '010C', '010B', '0114'"},
                        "tx_id": {"type": "STRING"},
                        "rx_id": {"type": "STRING"},
                    },
                    "required": ["pid"],
                },
                safety_level="READ_ONLY",
                handler=lambda pid, tx_id="7E0", rx_id="7E8": fast_engine.read_pid(pid, tx_id=tx_id, rx_id=rx_id),
            )
        )
        self.register(
            ToolSpec(
                name="ecu_read_dtcs",
                category="ecu",
                description="Lê códigos de falha (DTCs) armazenados na ECU sem apagar memória, já enriquecidos com descrição da base local.",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {"tx_id": {"type": "STRING"}, "rx_id": {"type": "STRING"}},
                },
                safety_level="READ_ONLY",
                handler=lambda tx_id="7E0", rx_id="7E8": fast_engine.read_dtcs(tx_id=tx_id, rx_id=rx_id),
            )
        )
        self.register(
            ToolSpec(
                name="ecu_read_vin",
                category="ecu",
                description="Lê o VIN de 17 caracteres da ECU (OBD Modo 09 PID 02 / fallback Launch 62 15).",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {"tx_id": {"type": "STRING"}, "rx_id": {"type": "STRING"}},
                },
                safety_level="READ_ONLY",
                handler=lambda tx_id="7E0", rx_id="7E8": fast_engine.read_vin(tx_id=tx_id, rx_id=rx_id),
            )
        )
        self.register(
            ToolSpec(
                name="ecu_read_did",
                category="ecu",
                description="Lê um DID UDS/KWP somente leitura (serviço 22/21/1A) respeitando SafetyPolicyGuard.",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {
                        "did_hex": {"type": "STRING"},
                        "tx_id": {"type": "STRING"},
                        "rx_id": {"type": "STRING"},
                    },
                    "required": ["did_hex"],
                },
                safety_level="READ_ONLY",
                handler=lambda did_hex, tx_id="7E0", rx_id="7E8": fast_engine.read_did(did_hex, tx_id=tx_id, rx_id=rx_id),
            )
        )
        self.register(
            ToolSpec(
                name="ecu_send_readonly",
                category="ecu",
                description="Envia payload HEX somente-leitura para a VCI ativa após validação contextualizada no SafetyPolicyGuard.",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {
                        "payload_hex": {"type": "STRING"},
                        "tx_id": {"type": "STRING"},
                        "rx_id": {"type": "STRING"},
                    },
                    "required": ["payload_hex"],
                },
                safety_level="READ_ONLY",
                handler=self._handle_ecu_send_readonly,
            )
        )

        # 5. KNOWLEDGE TOOLS
        self.register(
            ToolSpec(
                name="knowledge_lookup_dtc",
                category="knowledge",
                description="Consulta descrição de DTC em cache (2.069+ códigos) e casos reais relacionados sem I/O de disco.",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {"code": {"type": "STRING"}},
                    "required": ["code"],
                },
                safety_level="READ_ONLY",
                handler=lambda code: knowledge_engine.lookup_dtc(code),
            )
        )
        self.register(
            ToolSpec(
                name="knowledge_search_all",
                category="knowledge",
                description="Busca em memória por termo livre nos casos reais, DTCs, catálogo de PIDs/DIDs e formas de onda de referência.",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {"query": {"type": "STRING"}},
                    "required": ["query"],
                },
                safety_level="READ_ONLY",
                handler=lambda query: knowledge_engine.search_all(query),
            )
        )
        self.register(
            ToolSpec(
                name="knowledge_correlate",
                category="knowledge",
                description="Correlaciona DTCs, PIDs/DIDs, sintomas e dica de veículo com casos reais validados em campo.",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {
                        "dtcs": {"type": "ARRAY", "items": {"type": "STRING"}},
                        "symptoms": {"type": "ARRAY", "items": {"type": "STRING"}},
                        "vehicle_hint": {"type": "STRING"},
                    },
                },
                safety_level="READ_ONLY",
                handler=lambda dtcs=None, symptoms=None, vehicle_hint=None: knowledge_engine.correlate_telemetry(
                    dtcs=dtcs, symptoms=symptoms, vehicle_hint=vehicle_hint
                ),
            )
        )
        self.register(
            ToolSpec(
                name="knowledge_get_manual",
                category="knowledge",
                description="Consulta manuais técnicos de oficina em cache (torques, fluidos, sincronismo).",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {"vehicle_id": {"type": "STRING"}},
                },
                safety_level="READ_ONLY",
                handler=lambda vehicle_id=None: knowledge_engine.get_manuals(vehicle_id=vehicle_id),
            )
        )
        self.register(
            ToolSpec(
                name="kc_search_fts",
                category="knowledge",
                description="Busca textual indexada SQLite FTS5 no Automotive Knowledge Core (veículos, ECUs, protocolos, parâmetros, DTCs, playbooks).",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {"query": {"type": "STRING"}, "limit": {"type": "INTEGER"}},
                    "required": ["query"],
                },
                safety_level="READ_ONLY",
                handler=self._handle_kc_search_fts,
            )
        )
        self.register(
            ToolSpec(
                name="kc_query_ecu",
                category="knowledge",
                description="Consulta ECUs por nome, referência de hardware, TX ID ou protocolo no Knowledge Core.",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {
                        "ecu_name": {"type": "STRING"},
                        "hw_ref": {"type": "STRING"},
                        "tx_id": {"type": "STRING"},
                        "protocol_id": {"type": "STRING"},
                    },
                },
                safety_level="READ_ONLY",
                handler=self._handle_kc_query_ecu,
            )
        )
        self.register(
            ToolSpec(
                name="kc_query_playbook",
                category="knowledge",
                description="Consulta playbooks diagnósticos estruturados por DTC ou ID.",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {"dtc": {"type": "STRING"}, "playbook_id": {"type": "STRING"}},
                },
                safety_level="READ_ONLY",
                handler=self._handle_kc_query_playbook,
            )
        )
        self.register(
            ToolSpec(
                name="kc_correlate_cascade",
                category="knowledge",
                description="Correlaciona falhas raiz vs. falhas em cascata na rede CAN entre módulos e DTCs.",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {"dtcs": {"type": "ARRAY", "items": {"type": "STRING"}}},
                    "required": ["dtcs"],
                },
                safety_level="READ_ONLY",
                handler=self._handle_kc_correlate_cascade,
            )
        )

        # 6. DIAGNOSTIC TOOLS
        self.register(
            ToolSpec(
                name="fast_diagnose",
                category="diagnostic",
                description="Executa análise epistêmica determinística (zero-LLM) cruzando DTCs, telemetria CAN/osciloscópio e casos reais.",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {
                        "session_id": {"type": "STRING"},
                        "vehicle_profile": {"type": "STRING"},
                        "symptoms": {"type": "ARRAY", "items": {"type": "STRING"}},
                        "dtcs": {"type": "ARRAY", "items": {"type": "STRING"}},
                        "can_telemetry": {"type": "OBJECT"},
                        "scope_telemetry": {"type": "OBJECT"},
                    },
                },
                safety_level="READ_ONLY",
                handler=lambda session_id="fast_diag", vehicle_profile="generic", symptoms=None, dtcs=None, can_telemetry=None, scope_telemetry=None: (
                    fast_engine.select_procedure_and_diagnose(
                        session_id=session_id,
                        vehicle_profile=vehicle_profile,
                        symptoms=symptoms,
                        dtcs=dtcs,
                        can_telemetry=can_telemetry,
                        scope_telemetry=scope_telemetry,
                        persist_to_ledger=False,
                    )
                ),
            )
        )

        # 7. EVIDENCE TOOLS
        self.register(
            ToolSpec(
                name="evidence_get_ledger",
                category="evidence",
                description="Recupera o ledger forense encadeado por SHA-256 de uma sessão diagnóstica.",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {"session_id": {"type": "STRING"}},
                    "required": ["session_id"],
                },
                safety_level="READ_ONLY",
                handler=lambda session_id: evidence_engine.get_session_epistemic_state(session_id),
            )
        )

        # 8. RESEARCH / OSCILLOSCOPE TOOLS
        self.register(
            ToolSpec(
                name="scope_get_live_metrics",
                category="research",
                description="Consulta métricas físicas ao vivo do servidor Hantek 1008C (http://127.0.0.1:8766/live) quando ativo.",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {"url": {"type": "STRING"}},
                },
                safety_level="READ_ONLY",
                handler=self._handle_scope_live_metrics,
            )
        )
        self.register(
            ToolSpec(
                name="discover_gaps",
                category="research",
                description="Identifica lacunas de conhecimento local para um veículo, ECU ou DTC antes de pesquisar externamente.",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {
                        "vehicle_text": {"type": "STRING"},
                        "brand": {"type": "STRING"},
                        "year": {"type": "INTEGER"},
                        "dtc": {"type": "STRING"},
                        "ecu_name": {"type": "STRING"},
                    },
                },
                safety_level="READ_ONLY",
                handler=self._handle_discover_gaps,
            )
        )
        self.register(
            ToolSpec(
                name="web_research",
                category="research",
                description="Pesquisa documentação técnica externa com escopo restrito ao veículo e ECU, armazenando URL, título, data e trecho como DOCUMENTED.",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {
                        "topic": {"type": "STRING"},
                        "brand": {"type": "STRING"},
                        "model": {"type": "STRING"},
                        "year": {"type": "INTEGER"},
                        "ecu": {"type": "STRING"},
                    },
                    "required": ["topic"],
                },
                safety_level="READ_ONLY",
                handler=self._handle_web_research,
            )
        )
        self.register(
            ToolSpec(
                name="plan_experiment",
                category="research",
                description="Cria plano experimental seguro (somente-leitura primeiro) com hipótese, risco, critérios de sucesso e interrupção.",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {
                        "objective": {"type": "STRING"},
                        "hypothesis": {"type": "STRING"},
                        "proposed_commands": {"type": "ARRAY", "items": {"type": "STRING"}},
                    },
                    "required": ["objective", "hypothesis"],
                },
                safety_level="READ_ONLY",
                handler=self._handle_plan_experiment,
            )
        )
        self.register(
            ToolSpec(
                name="fallback_analyze",
                category="vci",
                description="Analisa falha de VCI/protocolo (bateria, pinos, hardware, endereçamento) e escolhe alternativa compatível sem repetir erros.",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {
                        "failed_vci": {"type": "STRING"},
                        "failed_protocol": {"type": "STRING"},
                        "obd_pin": {"type": "INTEGER"},
                        "battery_voltage": {"type": "NUMBER"},
                        "error_reason": {"type": "STRING"},
                    },
                    "required": ["failed_vci", "failed_protocol"],
                },
                safety_level="READ_ONLY",
                handler=self._handle_fallback_analyze,
            )
        )
        self.register(
            ToolSpec(
                name="learning_record_candidate",
                category="evidence",
                description="Registra nova descoberta técnica como candidato EXPERIMENTAL com hash de evidência para validação futura.",
                parameters_schema={
                    "type": "OBJECT",
                    "properties": {
                        "vehicle": {"type": "STRING"},
                        "ecu": {"type": "STRING"},
                        "hardware": {"type": "STRING"},
                        "protocol": {"type": "STRING"},
                        "command": {"type": "STRING"},
                        "raw_response": {"type": "STRING"},
                        "decoded_value": {"type": "STRING"},
                    },
                    "required": ["vehicle", "ecu", "hardware", "protocol", "command", "raw_response"],
                },
                safety_level="SESSION_SAFE",
                handler=self._handle_learning_record,
            )
        )

    def _handle_ecu_send_readonly(self, payload_hex: str, tx_id: str = "7E0", rx_id: str = "7E8") -> Dict[str, Any]:
        decision = safety_guard.evaluate_command(payload_hex, protocol="AUTO", module_id=tx_id, context="DIAGNOSTIC_READ")
        if not decision.allowed:
            return {"ok": False, "error_code": "SAFETY_BLOCKED", "error": decision.reason, "safety": decision.to_dict()}
        adapter = vci_manager.get_active_adapter()
        return comm_session_manager.execute_with_recovery(
            adapter=adapter,
            fn=lambda: adapter.transact_readonly(payload_hex, tx_id=tx_id, rx_id=rx_id),
            command_label=payload_hex,
            tx_id=tx_id,
            rx_id=rx_id,
        )

    def _handle_scope_live_metrics(self, url: str = "http://127.0.0.1:8766/live") -> Dict[str, Any]:
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return {"ok": True, "live": data}
        except Exception as exc:
            return {"ok": False, "error": f"Hantek live server indisponível em {url}: {exc}"}

    def _handle_kc_search_fts(self, query: str, limit: int = 25) -> Dict[str, Any]:
        from app.core.knowledge_core import knowledge_core
        return knowledge_core.search_fts(query=query, limit=limit)

    def _handle_kc_query_ecu(
        self,
        ecu_name: Optional[str] = None,
        hw_ref: Optional[str] = None,
        tx_id: Optional[str] = None,
        protocol_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        from app.core.knowledge_core import knowledge_core
        return knowledge_core.query_ecus(ecu_name=ecu_name, hw_ref=hw_ref, tx_id=tx_id, protocol_id=protocol_id)

    def _handle_kc_query_playbook(self, dtc: Optional[str] = None, playbook_id: Optional[str] = None) -> Dict[str, Any]:
        from app.core.knowledge_core import knowledge_core
        return knowledge_core.query_playbooks(dtc=dtc, playbook_id=playbook_id)

    def _handle_kc_correlate_cascade(self, dtcs: List[str]) -> Dict[str, Any]:
        from app.core.knowledge_core import knowledge_core
        return knowledge_core.correlate_cascade(dtcs=dtcs)

    def _handle_discover_gaps(
        self, vehicle_text: str = "", brand: str = "", year: Optional[int] = None, dtc: Optional[str] = None, ecu_name: Optional[str] = None
    ) -> Dict[str, Any]:
        from app.core.discovery_engine import discovery_engine
        return discovery_engine.identify_knowledge_gap(vehicle_text=vehicle_text, brand=brand, year=year, dtc=dtc, ecu_name=ecu_name)

    def _handle_web_research(
        self, topic: str, brand: str = "", model: str = "", year: Optional[int] = None, ecu: str = ""
    ) -> Dict[str, Any]:
        from app.core.discovery_engine import discovery_engine
        return discovery_engine.research.search_and_store(topic=topic, brand=brand, model=model, year=year, ecu=ecu)

    def _handle_plan_experiment(
        self, objective: str, hypothesis: str, proposed_commands: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        from app.core.discovery_engine import discovery_engine
        return discovery_engine.planner.create_plan(objective=objective, hypothesis=hypothesis, proposed_commands=proposed_commands).to_dict()

    def _handle_fallback_analyze(
        self, failed_vci: str, failed_protocol: str, obd_pin: int = 7, battery_voltage: Optional[float] = None, error_reason: str = ""
    ) -> Dict[str, Any]:
        from app.core.discovery_engine import discovery_engine
        return discovery_engine.fallback.analyze_failure(
            failed_vci=failed_vci, failed_protocol=failed_protocol, obd_pin=obd_pin, battery_voltage=battery_voltage, error_reason=error_reason
        )

    def _handle_learning_record(
        self, vehicle: str, ecu: str, hardware: str, protocol: str, command: str, raw_response: str, decoded_value: str = ""
    ) -> Dict[str, Any]:
        from app.core.self_learning import self_learning_engine
        return self_learning_engine.record_candidate(
            vehicle=vehicle, ecu=ecu, hardware=hardware, protocol=protocol, command=command, raw_response=raw_response, decoded_value=decoded_value
        )


tool_registry = UnifiedToolRegistry()
