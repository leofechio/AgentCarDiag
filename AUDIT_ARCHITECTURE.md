# AUDIT_ARCHITECTURE.md — Auditoria Arquitetural Profunda do AgentCarDiag

**Repositório:** `https://github.com/leofechio/AgentCarDiag`  
**Branch de Auditoria:** `audit/architecture-refactoring-plan` (baseada em `main` @ `de96321`)  
**Data:** 2026-12-16  

---

## 1. Visão Geral e Classificação de Maturidade por Componente

Esta auditoria diferencia estritamente o que está **Implementado**, **Testado Automaticamente**, **Testado em Hardware**, **Validado em Veículo**, **Documentado** e **Experimental**.

| Componente | Arquivos Principais | Implementado | Testado Auto | Testado HW | Validado Veículo | Documentado | Status Real |
|---|---|---|---|---|---|---|---|
| **Core v2 (Plataforma Epistêmica)** | `server/app/core/*.py`, `server/app/routers/platform.py` | Sim | Parcial (`test_engineering_platform_v2.py`, sem `pytest` no env atual) | Não direto | Casos em JSON | Sim (`AGENTCARDIAG_EVOLUTION_STATUS.md`) | Implementado, mas **desconectado** do fluxo legado (`/api/diagnose/inspect`, `ai_agent.py`, `dev_agent.py`) |
| **VCI Manager (`VCIManager`)** | `server/app/core/vci_manager.py` | Sim | Parcial (`test_dbscar7_integration.py`) | Parcial (`DBScarVII`) | Parcial | Sim (`DBSCAR7_INTEGRATION_GUIDE.md`) | `VLinkerVCIAdapter` e `ESP32ScannerVCIAdapter` retornam stubs `ASYNC_BLE_BRIDGE_REQUIRED` / `WS_ASYNC_DISPATCH_REQUIRED` em `transact_readonly()` |
| **Driver Launch DBScar VII** | `dbscar7/dbscar7.py`, `dbscar7/cli.py` | Sim | Parcial (`test_dbscar7_integration.py`) | Sim (`evidence_logs/dbscar7_evidence_*.json`) | Sim (em evolução: `21 05` mode `0x002A` vs `0x002D`) | Sim (`dbscar7/OPCODES.md`) | Funcional em USB CDC e RFCOMM Ch1; BLE dependente de BlueZ; exige *warm-handoff* 12V |
| **Cliente BLE Vgate vLinker MC+** | `vlinker_diag.py`, `full_vehicle_scan.py`, `flight_recorder_3min.py` | Sim | Não (sem testes unitários) | Sim (campo) | Sim (casos em `memory.md`) | Sim (`README.md`, `CLAUDE.md`) | Funcional como CLI standalone; **não integrado** ao `VLinkerVCIAdapter` do servidor |
| **ELM327 Tools (Legado)** | `elm327_tools/elm327_core.py`, `diag_cli.py`, `bt_scanner.py`, `ws_bridge.py` | Sim | Não | Não verificado | Não verificado | Parcial | Código **duplicado** em relação a `vlinker_diag.py` |
| **Hantek 1008C (Osciloscópio)** | `hantek_tools/hantek1008_driver.py`, `hantek_live_server.py`, `hantek_widget_gen.py` | Sim | Não | Sim (campo) | Sim | Sim (`README.md`, `SKILL.md`) | Funcional standalone via HTTP `127.0.0.1:8766/live`; não integrado ao `VCIManager`/`agent_tools.py` |
| **Skill & Lookup CLI** | `.agents/skills/agentcardiag-workshop/scripts/pid_lookup.py`, `workshop_doctor.py` | Sim | Parcial (`test_proprietary_first.py`) | N/A | N/A | Sim (`SKILL.md`) | Funcional para uso humano/IDE, mas **invisível** como tool para `ai_agent.py` e `dev_agent.py` |
| **Motor Diagnóstico Legado** | `server/app/diagnostic_engine.py`, `server/app/routers/diagnosis.py` | Sim | Sim (`test_diagnosis_route.py` via `unittest`) | N/A | N/A | Sim (`docs/diagnostic_route_architecture.md`) | Ativo em `/api/diagnose/inspect`, **ignora** `KnowledgeEngine`, `EpistemicDiagnosticEngine` e `HallucinationGuard` |
| **Agente IA Nuvem (Diagnóstico)** | `server/app/ai_agent.py`, `server/app/agent_tools.py` | Sim | Não | Não | Não verificado | Não | Expõe apenas 1 ferramenta (`read_obd_live_data`) que só fala com ESP32 via `gateway_manager` |
| **Dev Agent Chat** | `server/app/routers/dev_agent.py` | Sim | Não | Não | Não verificado | Não | Modelo diferente (`gemini-2.0-flash`), ferramentas próprias sem `SafetyPolicyGuard` (`04=limparDTCs` aberto!) |
| **ECU Flasher UDS** | `server/app/routers/flasher.py`, `server/app/flasher/seed_key.py`, `uds_flasher.py` | Parcial | Não | Não | Não | Não | Prepara blocos em memória/JSON, mas não envia frames ao hardware |
| **X-PRO5 Diag Catalog** | `server/app/routers/xpro_diag.py`, `xpro5_analysis/` | Parcial (catálogo estático) | Não | Não | Não | Não | `OEM_BRANDS` hardcoded em Python; desconectado de `brand_pids_catalog.json` |
| **WebSockets & Gateway** | `server/app/routers/websockets.py`, `server/app/websocket_manager.py` | Sim | Parcial (`test_ws_definitive_closure.py`) | Sim (ESP32) | Parcial | Sim (`docs/technical_assessment_mission001.md`) | `/ws/hardware`, `/ws/node/{id}`, `/ws/esp32` autenticados; `/ws/client` e `/ws/telemetry` **sem autenticação** |
| **Gerador de PDF Pericial** | `report_pdf_generator.py` | Sim | Não | N/A | Sim | Sim (`CLAUDE.md`, `README.md`) | Funcional via Chrome/Edge headless; paralelo ao router `server/app/routers/reports.py` |

---

## 2. Achados Críticos da Auditoria (Com Evidências Reais)

### 2.1 Conhecimento Existente Não Utilizado
1. **`server/app/databases/reference_waveforms.json` (393 linhas, 22 KB)** e **`server/app/databases/workshop_repair_manuals.json` (469 linhas, 24 KB)**:
   - Apenas servidos passivamente via HTTP GET em `server/app/routers/system.py:91-119`.
   - **Nunca** são carregados por `KnowledgeEngine` (`server/app/core/knowledge_engine.py:31-48`), `EpistemicDiagnosticEngine` (`server/app/core/diagnostic_engine.py`), `DiagnosticEngine` (`server/app/diagnostic_engine.py`) ou `ai_agent.py`.
2. **`server/app/data/brand_pids_catalog.json` (2.251 linhas, 57 KB)**:
   - Usado apenas por `ProtocolEngine.resolve_vehicle_diagnostic_plan()` (`server/app/core/protocol_engine.py:309`) e por `.agents/skills/agentcardiag-workshop/scripts/pid_lookup.py:13`.
   - **Não é indexado** no `KnowledgeEngine` nem acessível ao `ai_agent.py` ou `dev_agent.py`.
3. **`server/app/static/obd_dict.js` e `server/app/static/uds_dict.js`**:
   - Dicionários estáticos apenas no frontend JS, sem sincronização com `ProtocolEngine` ou `brand_pids_catalog.json`.
4. **`workshop_data/manuais_pt/`**: Diretório vazio (`0` arquivos), embora referenciado como repositório de manuais traduzidos.
5. **`server/app/data/workshops.db`**: Arquivo de `0 bytes` não utilizado (os dados reais estão em `server/data/cardiag.db` tabela `workshops` com 12 linhas).

### 2.2 Conhecimento e Estruturas Duplicadas
1. **WMI e Decodificação de VIN duplicados em 2 locais:**
   - `server/app/vin_decoder.py:19-151` (`WMI_DATABASE` e `YEAR_CODES` — inclusive com a chave `"WBA"` duplicada nas linhas `130` e `132`).
   - `server/app/core/protocol_engine.py:315-359` (`_infer_year_from_vin` e `_infer_brand_from_vin` com `vin_year_map` e `wmi_map` independentes).
2. **Catálogos de Montadoras e Módulos duplicados em 4 locais:**
   - `server/app/data/brand_pids_catalog.json`
   - `server/app/routers/xpro_diag.py:13` (`OEM_BRANDS` hardcoded)
   - `full_vehicle_scan.py:25-87` (`MODULE_CATALOG_11BIT`)
   - `vlinker_diag.py:56` (`KLINE_PIN_TOPOLOGY`)
3. **Matriz `OBD_PIN_TO_LAUNCH_IO` duplicada em 3 locais:**
   - `server/app/core/protocol_engine.py:13-27`
   - `dbscar7/dbscar7.py`
   - `.agents/skills/agentcardiag-workshop/scripts/pid_lookup.py:15-17`
4. **`memory.md` (1.402 linhas) vs `memory_parts/memory_parte_01..09.md` (1.181 linhas):**
   - `memory_parts/` está defasada em relação ao `memory.md` principal.
5. **Bancos SQLite duplicados:**
   - `server/data/cardiag.db` (184 MB, 1.033.282 linhas em `can_logs`) vs `server/cardiag.db` (cópia/resíduo na raiz de `server/`).

### 2.3 Instruções Contraditórias
1. **`Scope.exe` (Hantek 1008C):**
   - `README.md:147`: *"NUNCA abra o `Scope.exe`!"*
   - `README.md:86`, `CLAUDE.md:52`, `PROMPT_PADRAO_UNIVERSAL_AGENTCARDIAG.txt:21` e `.agents/rules/diagnosticador.md` (Regra 4): *"Se o usuário disser que vai usar o `Scope.exe` e mandar print, NUNCA o impeça! Pare o `hantek_live_server.py`..."*
2. **Primeiro Handshake (`vlinker_diag.py` vs `ProtocolEngine.recommend_adapter`):**
   - `PROMPT_PADRAO_UNIVERSAL_AGENTCARDIAG.txt:38` e `README.md:144` ordenam executar `python vlinker_diag.py --handshake` imediatamente ao iniciar.
   - `server/app/core/protocol_engine.py:586-625` e `SKILL.md` determinam resolver o veículo/ano primeiro e escolher `DBSCAR7` antes de qualquer tentativa quando for K-Line multiplexada, Mercedes W639 (<=2009), VAG KWP1281 (<=2004) ou CAN-FD (2021+).
3. **Modelo Gemini divergente:**
   - `server/app/ai_agent.py:22` usa `gemini-3.1-flash-lite`.
   - `server/app/routers/dev_agent.py:193` usa `gemini-2.0-flash`.

### 2.4 Funções e Módulos Duplicados
1. **Dois Motores de Diagnóstico em paralelo:**
   - Legado: `server/app/diagnostic_engine.py` (`DiagnosticEngine.cross_validate`) usado por `POST /api/diagnose/inspect` (`server/app/routers/diagnosis.py:16`).
   - Novo: `server/app/core/diagnostic_engine.py` (`EpistemicDiagnosticEngine.analyze_and_record`) usado por `POST /api/platform/epistemic/analyze` (`server/app/routers/platform.py:227`).
2. **Dois Clientes ELM327/vLinker independentes:**
   - `vlinker_diag.py` (`VLinkerBLE`, `parse_kwp_or_can_pid_bytes`) vs `elm327_tools/elm327_core.py` (`ELM327Connection`) + `elm327_tools/diag_cli.py` (`extract_hex_bytes_from_elm_lines`, `decode_dtc_2bytes`).
3. **Duas Camadas de Segurança para Comandos:**
   - `SafetyPolicyGuard.validate_command_safety()` em `server/app/core/device_manager.py:173`.
   - `validate_safe_vehicle_payload()` em `dbscar7/dbscar7.py:319`.
4. **Dois Builders de Frame DBScar VII:**
   - `ProtocolEngine.build_dbscar7_frame()` em `server/app/core/protocol_engine.py:203`.
   - `build_packet()` em `dbscar7/dbscar7.py:153`.
5. **Dois Testes `test_modular_api.py`:**
   - `server/tests/test_modular_api.py` e `server/app/tests/test_modular_api.py`.

### 2.5 Ferramentas Existentes Indisponíveis ao Agente de IA
Em `server/app/ai_agent.py:35-52`, `TOOL_DECLARATION` expõe **apenas 1 função**: `read_obd_live_data(pid)`, que em `server/app/agent_tools.py:15` só consulta `gateway_manager.request_pid_from_esp32(pid)`.
O agente de IA em nuvem **não tem acesso** a:
- `VCIManager` (`dbscar7_usb`, `dbscar7_ble`, `vlinker_ble`)
- `KnowledgeEngine` (`search_cases`, `correlate_telemetry`, `dtc_dict`, `oem_knowledge`)
- `ProtocolEngine` (`resolve_vehicle_diagnostic_plan`, `recommend_adapter`, `build_vlinker_init_plan`, `decode_obd_pid`)
- `EpistemicDiagnosticEngine` e `EvidenceEngine`
- `reference_waveforms.json` e `workshop_repair_manuals.json`
- `Hantek 1008C` (`hantek_live_server.py` / `hantek1008_driver.py`)
- `report_pdf_generator.py`

### 2.6 Funcionalidades Implementadas Parcialmente (Stubs / Desconectadas)
1. **`VLinkerVCIAdapter.transact_readonly()`** (`server/app/core/vci_manager.py:511-524`): retorna erro fixo `ASYNC_BLE_BRIDGE_REQUIRED` em vez de executar BLE GATT real via `VLinkerBLE`.
2. **`ESP32ScannerVCIAdapter.transact_readonly()`** (`server/app/core/vci_manager.py:591-605`): retorna erro fixo `WS_ASYNC_DISPATCH_REQUIRED` em vez de despachar via `gateway_manager.request_pid_from_esp32`.
3. **`VLinkerVCIAdapter.detect()` e `DBScarVIIVCIAdapter` (BLE) `detect()`**: verificam apenas a existência de arquivos JSON locais (`vlinker_bluetooth_config.json` / `dbscar7_ble_config.json`), reportando `available=True` mesmo sem adaptador físico ligado/alcançável (observado na execução real: `recommended=dbscar7_ble` sem hardware conectado).
4. **`server/app/routers/flasher.py`**: gera pacotes JSON de blocos `0x34/0x36/0x37`, sem integração com `VCIManager` ou barramento real.
5. **Scripts de patch na raiz de `server/`**: existem ~40 scripts `patch_*.py`, `fix_*.py`, `update_*.py` soltos em `server/` que poluem a manutenção.

### 2.7 Chamadas de LLM Desnecessárias
1. `POST /api/diagnose/inspect` (`server/app/routers/diagnosis.py:31-52`): só evita chamada ao Gemini para 3 sistemas (`SINCRONISMO_DISTRIBUICAO`, `AIRBAG_SRS`, `DPF_SATURACAO`). Casos de `DPF_EXAUSTAO`, `CLIMATIZACAO_HVAC`, `P0171`, `P0016+C12080`, `B1C1E-13`, `P0251-13` e `PID 010B 255 kPa` — já resolvidos deterministicamente pelo `EpistemicDiagnosticEngine` — ainda caem no `query_gemini_diagnostician()`.
2. `POST /api/reports/generate` (`server/app/routers/reports.py:494-504`): chama `query_gemini_diagnostician()` diretamente quando `generate_ai_verdict=True`, sem consultar antes `EpistemicDiagnosticEngine` ou `KnowledgeEngine` (zero-token).

### 2.8 Problemas de Segurança
1. **WebSockets sem autenticação (`server/app/routers/websockets.py`):**
   - `/ws/client` (linha 244) aceita qualquer conexão anônima e permite enviar `can_start`, `can_stop`, `osc_capture`, `osc_stop`, `set_protocol`, `set_module_pin`, `set_obd_pin`, `obd_send`, `start_live_stream`, `stop_live_stream`.
   - `/ws/telemetry` (linha 504) aceita qualquer conexão anônima e roteia `clear_dtc`, `obd_send`, `set_protocol`, `set_module_pin`, `set_obd_pin`, `abort_all` diretamente para `gateway_manager.route_to_esp32()`, **contornando `SafetyPolicyGuard`**.
2. **`dev_agent.py` sem `SafetyPolicyGuard`:**
   - `server/app/routers/dev_agent.py:47` instrui o Gemini que `04=limparDTCs` está disponível via `send_obd_query`, e `execute_tool` (linha 128) envia qualquer comando para `Scanner_CAN` sem validação.
3. **Leitura manual de `.env` duplicada:**
   - `server/app/ai_agent.py:9-15` re-lê `.env` manualmente no import além de `server/app/config.py:18-33`.
4. **`config.py` lança `RuntimeError` no import se `ADMIN_PASSWORD`, `WS_TOKEN` ou `SECRET_KEY` faltarem** (`server/app/config.py:46-78`), acoplando testes unitários ao arquivo `.env` local.

### 2.9 Gargalos de Desempenho e Escalabilidade
1. **Acoplamento de importação em `server/app/core/__init__.py`:** importar qualquer módulo de `app.core` carrega todos os 11 módulos + `dbscar7` + `websocket_manager` + `database` + `ai_agent` + `config` (**1.158 ms** medidos apenas para importar `KnowledgeEngine`).
2. **Leitura repetida de JSON do disco em runtime:**
   - `ProtocolEngine._load_brand_catalog()` (`protocol_engine.py:305-312`) lê e faz `json.loads()` de 57 KB (`brand_pids_catalog.json`) a cada chamada (**2.85 ms/chamada**).
   - `system.py` lê `dtc_database.json` (117 KB), `reference_waveforms.json` (22 KB) e `workshop_repair_manuals.json` (24 KB) do disco a cada requisição HTTP.
3. **Commit SQLite por artefato em loop:**
   - `EpistemicDiagnosticEngine.analyze_and_record()` (`core/diagnostic_engine.py:396-446`) chama `await evidence_engine.record_artifact(...)` em 6 loops sequenciais; cada chamada abre e fecha uma conexão `aiosqlite.connect(DB_PATH)` no banco de **184 MB** (**115.9 ms** com persistência vs **1.57 ms** sem persistência — **73x mais lento**).
4. **Crescimento sem retenção de `can_logs`:** `server/data/cardiag.db` já acumula **1.033.282 linhas** (184 MB).
5. **Ausência de `pytest` no ambiente Python padrão do sistema** (`python3 -m pytest` indisponível; apenas `unittest` disponível nativamente), dificultando CI local reprodutível.
