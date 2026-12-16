# EXECUTION_FLOW_MAP.md — Mapeamento de Todos os Fluxos de Execução

Este documento rastreia os fluxos reais ponta-a-ponta do AgentCarDiag, apontando reprocessamento, carregamentos repetidos, reconexões e chamadas de IA evitáveis.

---

## Fluxo 1: Diagnóstico via API Legada (`POST /api/diagnose/inspect`)

```
Cliente (app.js / HTTP)
  └─> FastAPI router: server/app/routers/diagnosis.py::inspect_telemetry() [L19]
        ├─> DiagnosticEngine.cross_validate() [server/app/diagnostic_engine.py:11]
        │     └─ Usa APENAS self.knowledge (oem_knowledge.json carregado no __init__)
        │     └─ Regras limitadas: tooth_offset, DPF diff/soot, HVAC, Airbag squib
        ├─> Filtro local [diagnosis.py:31]: apenas {SINCRONISMO_DISTRIBUICAO, AIRBAG_SRS, DPF_SATURACAO}
        │     ├─ Se match -> retorna LOCAL_DETERMINISTIC (0 tokens)
        │     └─ Caso contrário -> query_gemini_diagnostician() [server/app/ai_agent.py:70]
        │           └─ Chama Gemini 3.1 Flash Lite (HTTP POST síncrono em executor)
        │           └─ Tool loop (até 5 turnos): SOMENTE read_obd_live_data(pid)
        │                 └─> agent_tools.py::read_obd_live_data() [L6]
        │                       └─> gateway_manager.request_pid_from_esp32(pid)
        └─> Retorna SEM passar por HallucinationGuard nem EvidenceEngine
```

**Ineficiências identificadas:**
- **Chamada de IA evitável:** Ignora `EpistemicDiagnosticEngine` e `KnowledgeEngine` (10 casos reais + 2069 DTCs).
- **Ferramenta cega:** Se o usuário estiver usando `vLinker MC+` ou `DBScar VII` (sem ESP32 conectado), `read_obd_live_data` sempre falha por timeout.
- **Sem rastreabilidade:** Nada é gravado em `epistemic_artifacts` nem validado contra alucinação de hex/pinout.

---

## Fluxo 2: Diagnóstico Epistêmico v2 (`POST /api/platform/epistemic/analyze`)

```
Dashboard (platform.js) / API
  └─> server/app/routers/platform.py::run_epistemic_diagnosis() [L225]
        └─> ai_orchestrator.orchestrate_diagnosis() [server/app/core/ai_orchestrator.py:143]
              ├─> epistemic_diagnostic_engine.analyze_and_record() [core/diagnostic_engine.py:44]
              │     ├─ Regras A..F (P0016 cascata, W910 B1C1E-13, PID 010B 255 kPa, P0171 rampa, P0251 HPFP, tooth_offset)
              │     ├─ knowledge_engine.correlate_telemetry() [core/knowledge_engine.py:197]
              │     └─ Persistência: 6 loops chamando evidence_engine.record_artifact()
              │           └─ CADA chamada abre/commita/fecha aiosqlite.connect(DB_PATH) (~114 ms overhead!)
              ├─> Se allow_external_llm=True e confidence_pct < 90:
              │     └─> query_gemini_diagnostician() [server/app/ai_agent.py:70]
              └─> HallucinationGuard.validate_and_sanitize_recommendation() [ai_orchestrator.py:76]
                    └─> Recolhe hexes de live_evidence + knowledge_engine.list_cases() (re-converte cada caso para str(case) a cada chamada!)
        └─> event_bus.publish("diagnostic.completed", persist_critical=True)
```

**Ineficiências identificadas:**
- **I/O SQLite N+1:** 10 a 20 conexões/commits individuais ao SQLite (`184 MB`) por requisição.
- **Reprocessamento:** `HallucinationGuard.collect_allowed_hex_corpora()` itera e serializa todos os casos de `knowledge_engine.list_cases()` com regex a cada resposta.

---

## Fluxo 3: Seleção de Protocolo e Adaptador (`ProtocolEngine.resolve_vehicle_diagnostic_plan`)

```
CLI (pid_lookup.py --vehicle / --vin) ou API
  └─> ProtocolEngine.resolve_vehicle_diagnostic_plan() [core/protocol_engine.py:362]
        ├─> _load_brand_catalog() [L305] -> LÊ E PARSEIA brand_pids_catalog.json (57 KB) DO DISCO A CADA CHAMADA!
        ├─> _infer_year_from_vin() / _infer_brand_from_vin() [L315-359] (duplica vin_decoder.py)
        ├─> Seleciona era_profile, filtra módulos e PIDs, ordena comandos proprietários primeiro
        └─> check_vlinker_limitations() / recommend_adapter() [L517-652]
```

**Ineficiências identificadas:**
- **Carregamento repetido de arquivo:** Sem cache em memória para `brand_pids_catalog.json` (~2.85 ms desperdiçados por chamada).
- **Não exposto no agente:** `ai_agent.py` e `dev_agent.py` não possuem ferramenta para invocar este resolvedor antes de consultar o carro.

---

## Fluxo 4: Execução VCI Unificada (`/api/platform/vci/*` vs CLIs de Campo)

```
Caminho A (API Unificada - Parcial):
  HTTP POST /api/platform/vci/obd/read [routers/platform.py:425]
    └─> vci_manager.get_active_adapter() [core/vci_manager.py:680]
          ├─ DBScarVIIVCIAdapter -> dbscar7.dbscar7.DBScarVII (USB CDC / RFCOMM / BLE) -> FUNCIONA
          ├─ VLinkerVCIAdapter -> transact_readonly() retorna ASYNC_BLE_BRIDGE_REQUIRED -> STUB!
          └─ ESP32ScannerVCIAdapter -> transact_readonly() retorna WS_ASYNC_DISPATCH_REQUIRED -> STUB!

Caminho B (Campo - Vgate vLinker MC+):
  Operador/Agente IDE -> python vlinker_diag.py --handshake (ou full_vehicle_scan.py)
    └─> VLinkerBLE (bleak GATT) -> ATZ/ATSP/ATSH/ATCRA -> ECU -> evidence_logs/vlinker_*.json
    └─> NÃO passa por VCIManager, SafetyPolicyGuard nem EvidenceEngine (SQLite)

Caminho C (Campo - Launch DBScar VII):
  Operador/Agente IDE -> python dbscar7/cli.py --handshake / --pin / --read-pid
    └─> DBScarVII / DBScarVIIRFCOMM / DBScarVIIBLE -> 55 AA F0 F8 -> ECU -> evidence_logs/dbscar7_*.json
```

**Ineficiências identificadas:**
- **Fragmentação de execução:** 3 caminhos paralelos sem sessão compartilhada; `vlinker_diag.py` e `dbscar7/cli.py` reconectam BLE/Serial do zero a cada invocação CLI.

---

## Fluxo 5: Osciloscópio Hantek 1008C (`vLinker` -> Prova Física)

```
Agente IDE detecta componente suspeito via vLinker/DBScar
  └─> Inicia daemon em background: python hantek_tools/hantek_live_server.py --port 8766 --ch 1 2
  └─> Gera HTML inline: python hantek_tools/hantek_widget_gen.py --out-html <artifact>/hantek_guided_probe.html
  └─> Embute <agent-embed> no chat e consulta GET http://127.0.0.1:8766/live
  └─> Se usuário pedir Scope.exe: encerra daemon para liberar USB 0783:5725
```

**Ineficiências identificadas:**
- O `TemporalSyncEngine` (`core/flight_recorder.py:77`) já existe para correlacionar amostras OBD com bursts do Hantek, mas `hantek_live_server.py` e `flight_recorder_3min.py` operam de forma isolada sem publicar eventos no `EventBus` ou `POST /api/platform/flight/sync`.

---

## Fluxo 6: WebSocket ESP32 & Dashboard (`/ws/esp32`, `/ws/telemetry`, `/ws/client`)

```
Browser (app.js / scanner.js / telemetry.js)
  ├─> WS /ws/telemetry [routers/websockets.py:504] (SEM AUTENTICAÇÃO!)
  │     └─> gateway_manager.route_to_esp32(payload) -> envia clear_dtc / obd_send direto ao ESP32
  └─> WS /ws/client [routers/websockets.py:244] (SEM AUTENTICAÇÃO!)
        └─> manager.route_command_to_hardware() / gateway_manager.route_to_esp32()

Hardware ESP32-S3
  └─> WS /ws/esp32 [routers/websockets.py:299] (Autenticado por token/handshake)
        └─> Persistência: can_frame -> db.persist_can_frame() (buffer em lote para cardiag.db)
        └─> Relay para web clients via gateway_manager.handle_esp32_message()
```

---

## Fluxo 7: Dev Agent Chat (`POST /api/dev-agent/chat` em `routers/dev_agent.py`)

```
Browser (dev_agent.js)
  └─> POST /api/dev-agent/chat [routers/dev_agent.py]
        └─> _call_gemini(history, api_key) -> Gemini 2.0 Flash [L193]
        └─> TOOLS locais [L35-113]: get_hardware_status, send_obd_query, start_live_stream, stop_live_stream, set_protocol, set_obd_module
              └─> execute_tool() [L116] -> envia direto para gw.nodes["Scanner_CAN"]["ws"]
              └─> IGNORA SafetyPolicyGuard (permite 04=limparDTCs!)
              └─> sleep fixo de 1.5s em send_obd_query [L135] em vez de asyncio.Future/Event!
```
