# ARCHITECTURE_TARGET.md — Arquitetura de Destino do AgentCarDiag

**Princípio Central:** A inteligência artificial NÃO deve gastar raciocínio, tokens ou tempo redescobrindo procedimentos já conhecidos. Tarefas rotineiras rodam em **execução determinística instantânea (zero-token)**; a IA concentra-se em problemas desconhecidos, hipóteses concorrentes, interpretação de evidências cruzadas e aprendizado contínuo.

---

## 1. Visão Arquitetural em Camadas

```
┌──────────────────────────────────────────────────────────────────────────────┐
│  CAMADA DE INTERAÇÃO (API REST / WebSockets Autenticados / CLI / IDE Skill)  │
└───────────────┬──────────────────────────────────────────┬───────────────────┘
                │                                          │
                ▼                                          ▼
┌───────────────────────────────┐        ┌─────────────────────────────────────┐
│  A. Fast Execution Engine     │        │  I. Discovery & Research Engine     │
│  (Zero-LLM Playbook Runner)   │◄──────►│  (LLM + Unified Agent Tools + Scope)│
└───────────────┬───────────────┘        └─────────────────┬───────────────────┘
                │                                          │
                ▼                                          ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│  E. Unified Agent Tools (Contrato Único para Agente IA, Dev Bot e CLI)       │
├──────────────────┬───────────────────┬──────────────────┬────────────────────┤
│ B. Automotive    │ C. Vehicle & ECU  │ H. Diagnostic    │ J. Self-Learning   │
│ Knowledge Core   │ Resolver          │ Playbooks        │ Engine             │
│ (SQLite+FTS5+RAM)│ (VIN+WMI+Era+Bus) │ (YAML/JSON Ver.) │ (Candidatos->KB)   │
└────────┬─────────┴─────────┬─────────┴────────┬─────────┴─────────┬──────────┘
         │                   │                  │                   │
         ▼                   ▼                  ▼                   ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│  F. Session Manager  │  K. Evidence & Provenance Engine (Batch Hash Ledger)  │
│  L. Safety & Authorization Engine (Único Gate para ALL VCIs & WebSockets)    │
└──────────────────────────────────┬───────────────────────────────────────────┘
                                   │
                                   ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│  D. Protocol Execution Engine   │   G. Hardware Capability Registry          │
│  (CAN/UDS/KWP/ISO9141/55AA)     │   (vLinker BLE / DBScar7 / Hantek / ESP32) │
├──────────────────────────────────────────────────────────────────────────────┤
│  DRIVERS PRESERVADOS: dbscar7/dbscar7.py, vlinker_diag.py (VLinkerBLE),      │
│  hantek_tools/hantek1008_driver.py, ESP32-S3 WebSocket Gateway               │
└──────────────────────────────────────────────────────────────────────────────┘
```

---

## 2. Especificação dos 12 Componentes (A–L)

### A. Fast Execution Engine
- **Papel:** Executor determinístico de playbooks e rotinas conhecidas (handshake, varredura multi-módulo, leitura de DTC + Freeze Frame + PIDs críticos) **sem chamar LLM**.
- **Aproveita:** `EpistemicDiagnosticEngine` (`server/app/core/diagnostic_engine.py`), `ProtocolEngine` (`server/app/core/protocol_engine.py`).
- **Comportamento:** Recebe `(vehicle_hint / vin, symptoms, dtcs, telemetry)` -> executa regras locais + correlação de casos -> se `confidence >= 0.90` ou playbook aplicável, retorna imediatamente com `0` tokens gastos.

### B. Automotive Knowledge Core
- **Papel:** Fonte única de verdade indexada para todo o conhecimento automotivo, com **cache em memória** e **SQLite FTS5** (busca textual < 1 ms).
- **Consolida:**
  - `field_cases_knowledge.json` (10+ casos reais)
  - `dtc_database.json` (2.069+ DTCs com `lookup_dtc()` direto)
  - `brand_pids_catalog.json` (PIDs, DIDs, módulos, eras)
  - `oem_knowledge.json` (limites OEM)
  - `reference_waveforms.json` (Known Good Waveforms Hantek)
  - `workshop_repair_manuals.json` (torques, fluidos, procedimentos)
- **Versionamento:** Cada registro carrega `knowledge_version` e `source_provenance` (`FIELD_VALIDATED`, `OEM_SPEC`, `EXPERIMENTAL`).

### C. Vehicle and ECU Resolver
- **Papel:** Serviço único de identificação veicular (`VIN -> WMI + Ano + Montadora + Era -> Barramento + Pinos Permitidos + Módulos`).
- **Consolida:** `server/app/vin_decoder.py` (`WMI_DATABASE` sem duplicação de `"WBA"`) + `ProtocolEngine.resolve_vehicle_diagnostic_plan()` (`core/protocol_engine.py:362`), eliminando a duplicação atual.

### D. Protocol Execution Engine
- **Papel:** Separa estritamente **Framing/Transporte**, **Inicialização de Barramento**, **Serviço UDS/KWP/OBD** e **Decodificação**.
- **Aproveita:** `ProtocolEngine` + `VLinkerBLE` (`vlinker_diag.py`) + `DBScarVII` (`dbscar7/dbscar7.py`) + `gateway_manager` (`websocket_manager.py`).
- **Melhoria chave:** `VLinkerVCIAdapter` e `ESP32ScannerVCIAdapter` passam a executar transações reais (ponte async BLE e `asyncio.Future` no WebSocket, eliminando os stubs e o `sleep(1.5)` de `dev_agent.py`).

### E. Unified Agent Tools
- **Papel:** Registro único de ferramentas estruturadas expostas tanto ao `ai_agent.py` (diagnóstico) quanto ao `dev_agent.py` (dev bot) e CLI:
  1. `resolve_vehicle(vin, vehicle_text, brand, year)`
  2. `lookup_knowledge(query, dtc, pid_did, vehicle)` (busca em casos, DTCs, manuais e waveforms)
  3. `run_diagnostic_playbook(playbook_id, vci_id)`
  4. `vci_read_pid(pid, tx_id, rx_id)` / `vci_read_dtcs(tx_id, rx_id)` / `vci_read_raw_readonly(payload_hex, tx_id, rx_id)`
  5. `scope_get_live_metrics()` / `scope_capture_burst()` (Hantek 1008C)
  6. `record_epistemic_finding(...)`
- **Impacto:** O agente deixa de ter apenas `read_obd_live_data(pid)` preso ao ESP32.

### F. Session Manager
- **Papel:** Ciclo de vida unificado de sessões (Web UI, CLI `vlinker_diag.py`, CLI `dbscar7/cli.py`, `flight_recorder_3min.py`), mantendo estado ativo de `vehicle_plan`, `active_vci`, `protocol_state` e políticas de retenção/limpeza do `cardiag.db`.
- **Aproveita:** `SessionManagerFacade` (`core/health_monitor.py:26`) e `database.py`.

### G. Hardware Capability Registry
- **Papel:** Fonte única de verdade de capacidades físicas (pinos K-Line, multiplexação `60 1E`, CAN-FD, osciloscópio) + detecção física real (diferenciando `CONFIGURED_NOT_CONNECTED` de `PHYSICALLY_PRESENT`).
- **Aproveita:** `VERIFIED_CAPABILITY_PROFILES` (`core/device_manager.py:55`) + `workshop_doctor.py`.

### H. Diagnostic Playbooks
- **Papel:** Procedimentos declarativos versionados e reutilizáveis (ex: `handshake_protocol_aware`, `p0171_static_ramp_35s`, `vag_vnt_overboost_16bit`, `mercedes_w910_srs_vs_mat`, `hpfp_dual_channel_scope`).
- **Benefício:** Transforma conhecimento hoje espalhado em prose (`memory.md`, `SKILL.md`) e `if/elif` hardcoded (`core/diagnostic_engine.py`) em playbooks versionados, testáveis e executáveis deterministicamente.

### I. Discovery and Research Engine
- **Papel:** Camada de raciocínio IA acionada **somente quando** o `Fast Execution Engine` não atinge confiança suficiente (`< 90%`) ou encontra comportamento atípico/protocolo novo.
- **Aproveita:** `HybridAIOrchestrator` + `HallucinationGuard` (`core/ai_orchestrator.py`) + instrumentação de `usageMetadata` (tokens e contagem de chamadas).

### J. Self-Learning Engine
- **Papel:** Pipeline estruturado de evolução contínua:
  1. Ao concluir uma sessão com `CONCLUSION` confirmada no `EvidenceEngine`, gera um `KnowledgeCandidate` em SQLite (`status = PENDING_REVIEW`).
  2. Registra novos DIDs/PIDs descobertos, assinaturas de DTC raiz/cascata e formas de onda validadas.
  3. Após validação automática (schema + `HallucinationGuard` + testes) ou aprovação do operador, promove para o **Automotive Knowledge Core** e atualiza `knowledge_version`.

### K. Evidence and Provenance Engine
- **Papel:** Ledger forense encadeado por SHA-256 (`epistemic_artifacts`) com **gravação em lote (`record_artifacts_batch`)** para eliminar o gargalo N+1 de SQLite, unificando `evidence_logs/*.json` de campo com `cardiag.db`.
- **Aproveita:** `EvidenceEngine` (`core/evidence_engine.py`).

### L. Safety and Authorization Engine
- **Papel:** Gate único e intransponível para **todas** as entradas (REST, `VCIManager`, `ai_agent.py`, `dev_agent.py`, `/ws/telemetry`, `/ws/client`, CLIs).
- **Aproveita:** `SafetyPolicyGuard` (`core/device_manager.py:164`) unificado com `validate_safe_vehicle_payload()` (`dbscar7/dbscar7.py:319`) e `ProtocolEngine.validate_protocol_command_compatibility()` (`core/protocol_engine.py:177`).
- **Regra:** Operações restritas (`04`, `14`, `1804`, `27`, `28`, `2E`, `2F`, `31`, `34`–`37`, `3B`, `3D`) exigem token de autorização explícito e escopo validado, inclusive via WebSocket.
