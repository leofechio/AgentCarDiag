# REFACTORING_ROADMAP.md — Plano de Refatoração Executável em Fases

Cada proposta abaixo especifica: **Problema**, **Causa**, **Solução**, **Arquivos envolvidos**, **Dependências**, **Testes necessários** e **Critério de aceitação**.

---

## Fase 1 — Segurança Crítica & Higienização de Ambiente (Prioridade Máxima)

### P1.1 Autenticação e Safety Guard nos WebSockets `/ws/client` e `/ws/telemetry`
- **Problema:** `/ws/client` (`server/app/routers/websockets.py:244`) e `/ws/telemetry` (`server/app/routers/websockets.py:504`) aceitam conexões anônimas e encaminham comandos como `clear_dtc`, `obd_send`, `set_protocol`, `set_module_pin` diretamente para o ESP32.
- **Causa:** A autenticação de handshake foi aplicada apenas a `/ws/hardware`, `/ws/node/{id}` e `/ws/esp32`.
- **Solução:** Exigir sessão autenticada (cookie de sessão válido ou header/handshake `WS_TOKEN`) em `/ws/client` e `/ws/telemetry`, e validar todo payload de comando com `SafetyPolicyGuard.validate_command_safety()` antes de chamar `gateway_manager.route_to_esp32()`.
- **Arquivos envolvidos:** `server/app/routers/websockets.py`, `server/app/core/device_manager.py`, `server/app/static/app.js` (envio de token/sessão se necessário).
- **Dependências:** Nenhuma.
- **Testes necessários:** Teste automatizado verificando rejeição (`code=1008`) de cliente anônimo em `/ws/client` e `/ws/telemetry`, bloqueio de `clear_dtc` sem autorização e permissão de leitura com sessão válida.
- **Critério de aceitação:** 0 endpoints WebSocket mutáveis sem autenticação; comandos de escrita/limpeza bloqueados sem token explícito.

### P1.2 Aplicar `SafetyPolicyGuard` e unificar modelo no `dev_agent.py`
- **Problema:** `server/app/routers/dev_agent.py:47,128` permite `04=limparDTCs` sem autorização, usa `sleep(1.5)` bloqueante em `send_obd_query`, e usa modelo divergente (`gemini-2.0-flash`).
- **Causa:** `dev_agent.py` foi criado antes de `core/device_manager.py` e não foi migrado.
- **Solução:** Validar `send_obd_query` com `SafetyPolicyGuard.validate_command_safety()`, substituir `sleep(1.5)` por `gateway_manager.request_pid_from_esp32()` (Event/Future), e centralizar chamada Gemini em um cliente único com instrumentação de tokens.
- **Arquivos envolvidos:** `server/app/routers/dev_agent.py`, `server/app/ai_agent.py`.
- **Dependências:** Nenhuma.
- **Testes necessários:** Teste unitário garantindo que `execute_tool("send_obd_query", {"query": "04"}, gw)` retorna `BLOCKED_BY_SAFETY_POLICY`.
- **Critério de aceitação:** `dev_agent.py` protegido pelo mesmo `SafetyPolicyGuard` do Core.

### P1.3 Ambiente de Testes Reprodutível & Remoção de Coupling de `.env` nos Testes
- **Problema:** `pytest` não está instalado no Python do sistema e `server/app/config.py:46-78` lança `RuntimeError` no import se `ADMIN_PASSWORD`, `WS_TOKEN` ou `SECRET_KEY` faltarem.
- **Causa:** Falta de configuração de teste isolada e dependência estrita de `.env` no nível de módulo.
- **Solução:** Criar `pyproject.toml` / `requirements-dev.txt` com `pytest` e `pytest-asyncio`, suportar `CARDIAG_TEST_MODE=1` ou defaults efêmeros apenas em modo de teste explicitamente isolado, e consolidar `server/tests/test_modular_api.py` vs `server/app/tests/test_modular_api.py`.
- **Arquivos envolvidos:** `server/app/config.py`, `server/requirements.txt`, `server/tests/test_modular_api.py`, `server/app/tests/test_modular_api.py`.
- **Dependências:** Nenhuma.
- **Testes necessários:** Execução completa de `unittest` e `pytest` com banco SQLite temporário (`tmp_path`) sem tocar em `server/data/cardiag.db`.
- **Critério de aceitação:** Suíte inteira executável em 1 comando sem depender de `.env` ou dados locais.

---

## Fase 2 — Desempenho, Cache & Automotive Knowledge Core (Ganho 10x–70x)

### P2.1 Cache em Memória + SQLite FTS5 no `KnowledgeEngine`
- **Problema:** `ProtocolEngine._load_brand_catalog()` (`core/protocol_engine.py:305`) relê `brand_pids_catalog.json` do disco a cada chamada (~2,85 ms); `system.py` relê `dtc_database.json`, `reference_waveforms.json` e `workshop_repair_manuals.json` a cada requisição HTTP; `KnowledgeEngine` não expõe `lookup_dtc()` nem indexa waveforms/manuais.
- **Causa:** Carregamento ad-hoc via `Path.read_text()` espalhado por routers e helpers.
- **Solução:** Centralizar o carregamento com cache em memória (`@lru_cache` / singleton com `reload()`) no `KnowledgeEngine`, criar índice SQLite FTS5 para busca textual rápida (`search_all(query)`), e adicionar `lookup_dtc()`, `get_waveforms()`, `get_manuals()` consumidos por `system.py` e `EpistemicDiagnosticEngine`.
- **Arquivos envolvidos:** `server/app/core/knowledge_engine.py`, `server/app/core/protocol_engine.py`, `server/app/routers/system.py`.
- **Dependências:** Fase 1 concluída.
- **Testes necessários:** Testes de unidade para `lookup_dtc`, `search_all` (FTS5), e benchmark confirmando < 0,1 ms para `resolve_vehicle_diagnostic_plan()` em cache.
- **Critério de aceitação:** Zero `json.loads()` de arquivos estáticos por requisição HTTP/chamada de protocolo.

### P2.2 Batch Persistence no `EvidenceEngine` & Retenção de `can_logs`
- **Problema:** `EpistemicDiagnosticEngine.analyze_and_record()` abre/commita `aiosqlite.connect(DB_PATH)` em loop (115,9 ms vs 1,57 ms em RAM). `cardiag.db` tem 184 MB (1.033.282 linhas em `can_logs`).
- **Causa:** `record_artifact()` executa 1 conexão + `commit()` por artefato; `can_logs` não tem política de retenção/arquivamento.
- **Solução:** Implementar `EvidenceEngine.record_artifacts_batch(artifacts)` usando uma única transação SQLite; adicionar tarefa/endpoint de rotação/retenção para `can_logs` antigos e remover arquivos órfãos (`server/cardiag.db` duplicado se não referenciado, `server/app/data/workshops.db` de 0 bytes).
- **Arquivos envolvidos:** `server/app/core/evidence_engine.py`, `server/app/core/diagnostic_engine.py`, `server/app/database.py`.
- **Dependências:** P2.1.
- **Testes necessários:** Teste de integridade da cadeia SHA-256 (`prev_hash` -> `artifact_hash`) após gravação em lote; benchmark comprovando redução de 115 ms para < 15 ms.
- **Critério de aceitação:** Integridade criptográfica preservada com redução >= 5x na latência de persistência.

### P2.3 Lazy Imports em `server/app/core/__init__.py`
- **Problema:** Importar um módulo isolado de `app.core` leva `1.158 ms` porque `__init__.py` importa todos os 11 módulos e drivers.
- **Causa:** Imports ansiosos no `__init__.py`.
- **Solução:** Usar `__getattr__` (PEP 562) em `server/app/core/__init__.py` para lazy loading dos singletons, preservando 100% de compatibilidade retroativa (`from app.core import ...`).
- **Arquivos envolvidos:** `server/app/core/__init__.py`.
- **Dependências:** Nenhuma.
- **Testes necessários:** Teste de import isolado de `knowledge_engine` e `protocol_engine` medindo tempo < 100 ms e compatibilidade com todos os imports existentes.
- **Critério de aceitação:** Tempo de import de módulo único reduzido em > 80% sem quebrar imports existentes.

---

## Fase 3 — Unificação de Motores, Drivers & Ferramentas do Agente

### P3.1 Unificar `DiagnosticEngine` Legado no `EpistemicDiagnosticEngine` + `Fast Execution Engine`
- **Problema:** `/api/diagnose/inspect` (`routers/diagnosis.py`) usa o motor legado (`server/app/diagnostic_engine.py`) e chama Gemini diretamente sem `KnowledgeEngine` nem `HallucinationGuard`. `/api/reports/generate` (`routers/reports.py:496`) também chama Gemini diretamente.
- **Causa:** Evolução paralela da plataforma v2 (`core/`) sem migrar os routers antigos.
- **Solução:** Manter o contrato HTTP de `/api/diagnose/inspect` (`source`, `tokens_used`, `local_analysis`, `ai_verdict`) por compatibilidade retroativa com `app.js`, mas rotear internamente pelo `ai_orchestrator.orchestrate_diagnosis()` (Fast Execution determinístico primeiro, Gemini só se confiança < 90% + `HallucinationGuard`).
- **Arquivos envolvidos:** `server/app/routers/diagnosis.py`, `server/app/routers/reports.py`, `server/app/diagnostic_engine.py`, `server/app/core/diagnostic_engine.py`.
- **Dependências:** Fase 2.
- **Testes necessários:** `test_diagnosis_route.py` passando integralmente + novos testes validando 0 chamadas de LLM para casos P0171, P0016+C12080, B1C1E-13 e PID 010B 255 kPa.
- **Critério de aceitação:** Zero rotas chamando `query_gemini_diagnostician()` diretamente fora do `HybridAIOrchestrator`.

### P3.2 Unificar `Vehicle & ECU Resolver` e Eliminar Duplicações
- **Problema:** WMI/VIN duplicado em `vin_decoder.py` (com chave `"WBA"` repetida) e `core/protocol_engine.py`; `OBD_PIN_TO_LAUNCH_IO` duplicado em 3 arquivos; `validate_safe_vehicle_payload` duplicado com `SafetyPolicyGuard`; `build_dbscar7_frame` duplicado com `dbscar7.build_packet`.
- **Causa:** Desenvolvimento rápido em scripts standalone antes da criação de `server/app/core/`.
- **Solução:** Tornar `vin_decoder.py` + `ProtocolEngine.resolve_vehicle_diagnostic_plan()` um serviço único sem chaves duplicadas; importar `OBD_PIN_TO_LAUNCH_IO` e `build_packet` de uma única fonte (`dbscar7` ou `core/protocol_engine.py`).
- **Arquivos envolvidos:** `server/app/vin_decoder.py`, `server/app/core/protocol_engine.py`, `dbscar7/dbscar7.py`, `.agents/skills/agentcardiag-workshop/scripts/pid_lookup.py`.
- **Dependências:** P2.1.
- **Testes necessários:** `test_vin_decoder.py` + `test_proprietary_first.py` + `test_dbscar7_integration.py`.
- **Critério de aceitação:** Fonte única para WMI/VIN, pinout `60 1E`, checksum `55 AA` e regras de segurança.

### P3.3 Eliminar Stubs do `VCIManager` e Unificar `Unified Agent Tools`
- **Problema:** `VLinkerVCIAdapter.transact_readonly()` e `ESP32ScannerVCIAdapter.transact_readonly()` retornam erros stub; `detect()` de BLE reporta `available=True` sem hardware físico; `ai_agent.py` só enxerga `read_obd_live_data(pid)` via ESP32.
- **Causa:** `VCIManager` foi estruturado primeiro para `DBScarVII`, deixando `vLinker` e `ESP32` com stubs síncronos.
- **Solução:** Implementar bridge assíncrona real para `VLinkerBLE` e `gateway_manager` no `VCIManager`, distinguir `configured` vs `physically_reachable` em `detect()`, e expor o conjunto completo de **Unified Agent Tools** (Vehicle Resolver, Knowledge Core, VCIManager, Hantek Live Server) para o `ai_agent.py` e `dev_agent.py`.
- **Arquivos envolvidos:** `server/app/core/vci_manager.py`, `vlinker_diag.py`, `server/app/agent_tools.py`, `server/app/ai_agent.py`.
- **Dependências:** P3.1, P3.2.
- **Testes necessários:** Testes com mocks de transporte BLE/WebSocket validando `transact_readonly()`, `read_pid()`, `read_dtcs()` e despacho das novas tools do agente.
- **Critério de aceitação:** Agente IA capaz de consultar conhecimento, resolver veículo/protocolo e ler dados via qualquer VCI ativa (`DBScar VII`, `vLinker MC+`, `ESP32-S3`) ou `Hantek 1008C`.

---

## Fase 4 — Playbooks, Instrumentação LLM, Self-Learning & Limpeza Documental

### P4.1 Instrumentação de Métricas de LLM, Latência e Retries
- **Problema:** Não há medição de tokens de entrada/saída (`usageMetadata`), número de chamadas de LLM ou taxa de retries.
- **Causa:** `ai_agent.py` e `dev_agent.py` descartam `usageMetadata` do Gemini.
- **Solução:** Capturar `usageMetadata` em toda chamada Gemini, publicar métricas no `EventBus` (`llm.usage`) e expor contadores agregados em `/api/platform/health`.
- **Arquivos envolvidos:** `server/app/ai_agent.py`, `server/app/routers/dev_agent.py`, `server/app/core/health_monitor.py`.
- **Dependências:** P3.1.
- **Testes necessários:** Teste com resposta mockada do Gemini contendo `usageMetadata`, validando registro no `EventBus` e `/api/platform/health`.
- **Critério de aceitação:** 100% das chamadas de LLM contabilizadas (chamadas, tokens in/out, latência).

### P4.2 Diagnostic Playbooks Declarativos & Self-Learning Engine
- **Problema:** Regras diagnósticas estão hardcoded em `if/elif` (`core/diagnostic_engine.py:78-370`) e novos casos exigem edição manual de arquivos.
- **Causa:** Ausência de formato declarativo para playbooks e de pipeline de promoção de conhecimento.
- **Solução:** Extrair as regras A–F para playbooks declarativos versionados (`server/app/data/playbooks/*.json`) e implementar `SelfLearningEngine` que converte sessões confirmadas no `EvidenceEngine` em `KnowledgeCandidate` (`PENDING_REVIEW` -> validação -> promoção ao Knowledge Core).
- **Arquivos envolvidos:** `server/app/core/diagnostic_engine.py`, `server/app/core/knowledge_engine.py`, novo `server/app/core/self_learning.py`.
- **Dependências:** P2.1, P3.1.
- **Testes necessários:** Testes executando cada playbook declarativo contra fixtures dos 10 casos reais e teste de ciclo completo `Sessão -> Candidato -> Promoção`.
- **Critério de aceitação:** Novos casos diagnósticos adicionáveis via playbook/candidato sem alterar código Python do motor.

### P4.3 Alinhamento Documental & Arquivamento de Scripts Legados
- **Problema:** Contradições entre `README.md:147`, `PROMPT_PADRAO_UNIVERSAL_AGENTCARDIAG.txt:38`, `SKILL.md` e `memory_parts/` defasada; ~40 scripts `patch_*.py` soltos em `server/`.
- **Causa:** Acúmulo histórico de patches e prompts de sessões anteriores.
- **Solução:** Resolver contradições (`Scope.exe` sob demanda do operador; `resolve_vehicle_diagnostic_plan` antes de escolher `vLinker` vs `DBScar VII`), regenerar ou arquivar `memory_parts/`, e mover scripts `patch_*.py`/`fix_*.py` antigos para `server/scripts_legacy/` (preservando histórico sem apagar).
- **Arquivos envolvidos:** `README.md`, `PROMPT_PADRAO_UNIVERSAL_AGENTCARDIAG.txt`, `memory_parts/`, `server/patch_*.py`.
- **Dependências:** Fases 1–3.
- **Testes necessários:** Verificação de links e comandos documentados.
- **Critério de aceitação:** Documentação 100% consistente com o comportamento real do código.
