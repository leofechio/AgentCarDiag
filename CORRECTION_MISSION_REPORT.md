# CORRECTION_MISSION_REPORT.md — Relatório Integral da Missão de Correção e Validação

**Branch:** `audit/architecture-refactoring-plan` (`main` preservada em `de96321`)  
**Data:** 2026-12-16  
**Status dos Dispositivos Físicos na Bancada:** Nenhum adaptador OBD/osciloscópio conectado via USB/BLE no momento desta execução (`lsusb` verificado -> `NOT_TESTED` em hardware físico nesta sessão).

---

## 1. Problemas Críticos Encontrados e Corrigidos

| Criticidade | Arquivo(s) | Problema Encontrado | Solução Aplicada |
|---|---|---|---|
| **Crítico (Integridade Diagnóstica)** | `server/app/core/diagnostic_engine.py` | Valores presumidos usados como medições reais: Airbag `~2.4 Ω` / `0xFF Circuito Aberto`; HPFP `11.5V` em ambos canais (`ΔV = 0V`) confirmando queima de MOSFET com 99% sem osciloscópio; P0171 `25.0%`/`0.0%` default; P0016 confirmado sem medição CKP/CMP. | Implementado `_extract_measurement()` (retorna `MISSING`/`INVALID`/`OUT_OF_RANGE`/`UNIT_MISMATCH` sem defaults numéricos), estados epistêmicos (`UNASSESSED`, `POSSIBLE`, `SUPPORTED`, `CONFIRMED`, `REJECTED`, `INSUFFICIENT_DATA`), separação estrita de fatos/cálculos/inferências/confirmações e detecção de contradições. |
| **Crítico (Governança Self-Learning)** | `server/app/core/self_learning.py`, `server/app/routers/platform.py` | Endpoint `/learning/promote/{id}` aceitava `regression_passed=True` e `reviewer` arbitrários sem autenticação; `ALTER TABLE` causou deslocamento de colunas no `INSERT`; `BEGIN IMMEDIATE` causava `database is locked` ao chamar `_run_internal_regression()`. | Regressão interna executada exclusivamente no servidor (`_run_internal_regression` compartilhando a transação `conn`), `Depends(verify_credentials)` obrigatório, `INSERT` com colunas explícitas, bloqueio de `SIMULATED`/`EXTERNAL_REFERENCE`/`REJECTED`, hash encadeado de evidência e histórico, e lock + `BEGIN IMMEDIATE`. |
| **Crítico (Segurança Rotas/WS)** | `server/app/routers/websockets.py`, `server/app/routers/platform.py` | `/ws/client` e `/ws/telemetry` aceitavam conexões remotas anônimas; `/api/platform/observability` sem auth. | Adicionado `_authorize_client_ws()` (cookie `cardiag_session` / `WS_TOKEN` / loopback direto sem proxy), limite `16 KB`, `SafetyPolicyGuard` em `obd_send` e `clear_dtc`, e `Depends(verify_credentials)` em `/observability` e `/learning/*`. |
| **Alto (Knowledge Core)** | `server/app/core/knowledge_core.py`, `knowledge_engine.py` | DTCs inexistentes retornavam `validation_status="DOCUMENTED"` e descrição genérica; conexões `sqlite3` sem `close()` explícito geravam `ResourceWarning`. | DTCs inexistentes agora retornam `found=False`, `validation_status="UNKNOWN"`, `description=None`, `source=None`; adicionado `_db()` contextmanager fechando conexões e filtros `validation_status` / `entity_type` na busca FTS5. |
| **Alto (Session Manager)** | `server/app/core/session_manager.py` | Sem isolamento estrito por veículo (`vehicle_id`), sem persistência em disco e sem política explícita de não-repetição de escrita. | Adicionado isolamento por `vehicle_id`, persistência SQLite (`comm_sessions`), `classify_comm_error()` com 10 classes e política de retry restrita a operações somente leitura. |
| **Médio (Observabilidade)** | `server/app/core/observability.py`, `ai_agent.py`, `evidence_engine.py` | `record_llm_usage()` e `record_evidence()` não estavam conectados; tokens ausentes eram reportados como `0`. | Conectados em `ai_agent.py` e `evidence_engine.py`; eventos persistidos em `observability_events` com `correlation_id` e `execution_mode`; tokens ausentes reportados como `None` (`tokens_status="UNAVAILABLE"`). |

---

## 2. Testes Executados (Reais)

```bash
PYTHONPATH=server python3 -m unittest \
  server/app/tests/test_vin_decoder.py \
  server/tests/test_diagnosis_route.py \
  server/tests/test_honeypot_auth.py \
  server/tests/test_modular_api.py \
  server/tests/test_fast_execution_mission2.py \
  server/tests/test_knowledge_core_mission3.py \
  server/tests/test_discovery_self_learning_mission4.py \
  server/tests/test_correction_validation_mission.py -v
```

- **Resultado:** **`52` testes executados, `52` aprovados, `0` falhas, `0` erros (`OK` em `9,350s`)**.
- **Testes não executados neste ambiente:** Suítes exclusivas de `pytest` (`test_audit_complete.py`, `test_can_crc.py`, `test_can_telemetry.py`, `test_dbscar7_integration.py`, `test_engineering_platform_v2.py`, `test_proprietary_first.py`, `test_ws_definitive_closure.py`) porque `pytest` não está instalado no Python `3.14.10` do sistema.

---

## 3. Matriz de Validação Real vs. Simulada

| Componente / Integração | Estado Real Atual |
|---|---|
| `EpistemicDiagnosticEngine` (integridade, sem defaults) | **Integrado em código & Testado unitariamente** |
| `SelfLearningEngine` (governança, hash, concorrência) | **Integrado em código & Testado em SQLite real** |
| `AutomotiveKnowledgeCore` (SQLite + FTS5 + `UNKNOWN`) | **Integrado em código & Testado em SQLite real** |
| `CommunicationSessionManager` (isolamento, recovery) | **Testado com adaptador simulado (`_FakeVCIAdapter`)** |
| `FastExecutionEngine` & `UnifiedToolRegistry` | **Integrado em código & Testado com mocks** |
| `DiscoveryEngine` & `WebResearchClient` | **Testado com *fetcher* HTTP simulado** |
| `Launch DBScar VII`, `vLinker MC+`, `ESP32-S3`, `Hantek 1008C` | **`NOT_TESTED` fisicamente nesta sessão** (nenhum dispositivo plugado via `lsusb`) |

---

## 4. Riscos Residuais & Próxima Etapa Prioritária

1. **Instalar `pytest` + `pytest-asyncio` no `.venv`** para rodar integralmente os 7 arquivos `pytest` legados de `server/tests/`.
2. **Validação física em bancada/veículo** com `DBScar VII`, `vLinker MC+` e `Hantek 1008C` para elevar os adaptadores de `SIMULATED` para `COMMUNICATION_VALIDATED` / `HARDWARE_VALIDATED`.
3. **Implementar ponte assíncrona real** em `VLinkerVCIAdapter.transact_readonly()` e `ESP32ScannerVCIAdapter.transact_readonly()` no `vci_manager.py`.
4. **Política de retenção/limpeza de `can_logs`** em `server/data/cardiag.db` (184 MB).
