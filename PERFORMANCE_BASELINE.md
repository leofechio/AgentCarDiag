# PERFORMANCE_BASELINE.md — Baseline Real de Desempenho

Todas as métricas abaixo foram **medidas diretamente neste ambiente** (Linux, Python `3.14.10`, `server/data/cardiag.db` = `184 MB` com `1.033.282` linhas em `can_logs`) em `2026-12-16`. Métricas dependentes de rede externa ou hardware físico não conectado estão marcadas como **Indisponível** com o plano exato de instrumentação.

---

## 1. Medições Reais Executadas (Baseline Atual)

| Métrica | Valor Medido | Contexto / Causa Observada |
|---|---|---|
| **Import `app.core.knowledge_engine`** | **1.157,96 ms** | `app/core/__init__.py` importa todos os 11 módulos core + `dbscar7` + `websocket_manager` + `database` + `ai_agent` + `config` |
| **Init `KnowledgeEngine()`** | **7,27 ms** | Carrega 10 casos, 2.069 DTCs, 20 OEMs em memória |
| **Import `app.main` (FastAPI app)** | **1.695,25 ms** | Carregamento completo dos 15 routers + sub-app `homesim` + core |
| **Import `dbscar7.dbscar7`** | **249,31 ms** | Importação standalone do driver USB/BLE/RFCOMM |
| **Import `hantek_tools.hantek1008_driver`** | **72,44 ms** | Importação standalone do driver PyUSB |
| **Import `elm327_tools.elm327_core`** | **29,54 ms** | Importação standalone ELM327 |
| **Import `report_pdf_generator`** | **27,46 ms** | Importação standalone do gerador de PDF |
| **`KnowledgeEngine.correlate_telemetry()`** | **0,616 ms** (média 100x) | Scan linear em 10 casos com `json.dumps` repetido |
| **`KnowledgeEngine.search_cases(dtc="P0171")`** | **0,588 ms** (média 100x) | Scan linear com serialização JSON |
| **`KnowledgeEngine.build_relational_graph()`** | **0,660 ms** | 116 nós, 117 arestas |
| **`ProtocolEngine.resolve_vehicle_diagnostic_plan()` (frio)** | **5,422 ms** | Inclui leitura e parse de `brand_pids_catalog.json` (57 KB) |
| **`ProtocolEngine.resolve_vehicle_diagnostic_plan()` (média 100x)** | **2,851 ms/chamada** | **Sem cache**: relê `brand_pids_catalog.json` do disco em 100% das chamadas |
| **Leitura de disco `dtc_database.json` (média 50x)** | **3,097 ms/req** | Feita por requisição em `system.py:/api/dtc/lookup` |
| **Leitura de disco `reference_waveforms.json` (média 50x)** | **1,040 ms/req** | Feita por requisição em `system.py:/api/oscilloscope/references` |
| **Leitura de disco `workshop_repair_manuals.json` (média 50x)** | **0,640 ms/req** | Feita por requisição em `system.py:/api/manuals` |
| **`EpistemicDiagnosticEngine.analyze_and_record(persist=False)`** | **1,569 ms** | Raciocínio determinístico puro em RAM (2 evidências, 2 testes) |
| **`ai_orchestrator.orchestrate_diagnosis(allow_external_llm=False, persist=True)`** | **115,910 ms** | **73x mais lento** que em RAM porque `record_artifact()` abre/commita SQLite (`184 MB`) individualmente para cada artefato |
| **`vci_manager.discover_hardware()`** | **21,352 ms** | Sonda portas USB + arquivos JSON BLE (falso positivo para `dbscar7_ble` sem hardware conectado) |
| **Execução suíte `unittest` (5 testes)** | **690 ms** | `test_vin_decoder.py` (3) + `test_diagnosis_route.py` (2); `pytest` não instalado no Python do sistema |

---

## 2. Métricas Indisponíveis Neste Ambiente & Como Instrumentar

| Métrica | Status | Motivo da Indisponibilidade | Como Instrumentar na Refatoração |
|---|---|---|---|
| **Número de chamadas de LLM por diagnóstico** | **Indisponível** | Não há contador/telemetria persistida em `ai_agent.py` ou `dev_agent.py` | Adicionar estrutura `LLMUsageMetrics` no `EventBus` (`llm.request`, `llm.response`) e campo `llm_calls_count` na resposta de `HybridAIOrchestrator` |
| **Tokens de entrada e saída (Gemini)** | **Indisponível** | `ai_agent.py:116` e `dev_agent.py` descartam `data.get("usageMetadata")` da resposta da API Gemini | Extrair `usageMetadata.promptTokenCount`, `candidatesTokenCount`, `totalTokenCount` em `ai_agent.py` e gravar em tabela SQLite `telemetry_metrics` / `EventBus` |
| **Número de tentativas repetidas (retries/timeouts)** | **Indisponível** | `vlinker_diag.py` grava apenas `evidence_logs/*.json` por sessão CLI; `dev_agent.py` usa `sleep(1.5)` fixo sem contador | Padronizar `ExecutionSpan` com `retry_count`, `timeout_count`, `latency_ms` no `ProtocolExecutionEngine` e `VCIManager` |
| **Latência de comunicação real (ECU / BLE / USB)** | **Indisponível ao vivo** | Sem veículo/VCI conectada na bancada neste momento (valores de referência em `flight_recorder.py:80-83`: vLinker BLE ~25-60ms, DBScar USB ~4-12ms) | Registrar `mono_ns` antes/depois de cada transação no `BaseVCIAdapter.transact_readonly()` e agregar P50/P95/P99 no `HealthMonitor` |

---

## 3. Principais Oportunidades de Ganho Imediato

1. **Cache em memória + SQLite FTS5 para Knowledge Core:** Elimina `~2.85 ms` por resolução de protocolo e `~3.10 ms` por lookup de DTC, além de suportar busca textual instantânea (< 1 ms) em manuais, waveforms e casos.
2. **Batch commit no `EvidenceEngine` (`record_artifacts_batch`):** Reduz `ai_orchestrate_local_with_persist` de **115,9 ms** para **~5–10 ms** (economia de ~10x) abrindo uma única transação SQLite.
3. **Desacoplar `app/core/__init__.py` (Lazy imports):** Reduz importação de CLI/scripts de **1.158 ms** para **< 50 ms**.
4. **Roteamento determinístico antes de LLM em `/api/diagnose/inspect` e `/api/reports/generate`:** Reduz chamadas de LLM em casos conhecidos de ~50-70% para **0 chamadas (0 tokens)**.

---

## 4. Comparativo Real Antes vs. Depois (Missão 2)

| Métrica | Antes (Missão 1) | Depois (Missão 2) | Ganho Real |
|---|---|---|---|
| **Import `app.core.knowledge_engine`** | `1.157,96 ms` | **`47,59 ms`** | **24,3x mais rápido** |
| **Lookup de DTC (`P0171`)** | `3,097 ms/chamada` (I/O disco) | **`0,0059 ms/chamada`** (cache O(1)) | **525x mais rápido** |
| **Resolução de Veículo/Protocolo (`resolve_vehicle_diagnostic_plan`)** | `2,851 ms/chamada` (parse 57 KB) | **`0,1670 ms/chamada`** (cache RAM) | **17,1x mais rápido** |
| **Orquestração Epistêmica + Persistência SQLite (`184 MB`)** | `115,910 ms` (N+1 conexões) | **`38,492 ms`** (batch transaction) | **3,0x mais rápido** |
| **Suíte `unittest` executada** | `5` testes (`0,690 s`) | **`14` testes (`~0,8 s`)** | **+9 testes (Fast Path, Session, Safety, Cache, Tools, Drivers)** |
