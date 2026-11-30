# AGENTCARDIAG — RELATÓRIO DE EVOLUÇÃO INTEGRAL DA PLATAFORMA (`AGENTCARDIAG_EVOLUTION_STATUS.md`)

**Repositório Oficial:** `https://github.com/leofechio/AgentCarDiag`  
**Responsável pelo Projeto:** Leonardo Fechio  
**Data de Execução:** 30 de Novembro de 2026  

---

## 1. Estado Inicial (Etapa 1 — Baseline)

- **Branch & Commit Inicial:** `main` @ `f4285f0` (`feat(onboarding): add first-run workshop_setup.py profile and keep Leonardo Fechio credit exclusively in PDF footer without top repetition`).
- **Alterações Locais Preexistentes:** Arquivo não rastreado `CASOS_REAIS_E_INFORMES_DE_CAMPO_PARA_CHATGPT.txt` (22.346 bytes) contendo o dossiê técnico completo dos 10 casos reais periciados em campo.
- **Ambiente & Dependências:** Python 3.14 em `.venv` com `fastapi 0.144.0`, `aiosqlite 0.22.1`, `uvicorn 0.54.0`, `websockets 17.2`, `bleak 3.1.0`, `pyserial 3.5`, `pyusb 1.3.1`, `fpdf2 2.8.8`, `pytest 9.2.0`, `pytest-asyncio 1.5.0`.
- **Execução Inicial de Testes (Baseline Puro):**
  - Resultado: `108 passed, 5 failed, 5 warnings in 9.68s`.
  - **Problemas Preexistentes Identificados:**
    1. 4 testes WebSocket em `server/tests/test_audit_complete.py` (`test_websocket_esp32_scanner_handshake_and_queries`, `test_websocket_esp32_oscilloscope_burst`, `test_websocket_virtual_car_node`, `test_websocket_resilience_and_reconnection`) falhavam com `ConnectionRefusedError: [Errno 111] Connect call failed ('127.0.0.1', 8001)` quando executados sem um servidor Uvicorn externo pré-iniciado na porta 8001.
    2. `server/test_verification_suite.py::test_all` falhava na coleta do `pytest` por ausência do decorador `@pytest.mark.asyncio` e dependência de servidor externo na porta 8001.
    3. Avisos de depreciação Pydantic V2 em `server/app/routers/auth.py` (`min_items`/`max_items` substituídos por `min_length`/`max_length`) e `server/app/routers/fleet.py` (`payload.dict()` substituído por `payload.model_dump()`).

---

## 2. Arquitetura Identificada e Evoluída (Etapa 2)

A plataforma foi estruturada em uma arquitetura modular de engenharia diagnóstica em `server/app/core/`, integrando-se sem quebras aos módulos existentes (`websocket_manager.py`, `database.py`, `diagnostic_engine.py`, `ai_agent.py`):

1. **Device Manager (`server/app/core/device_manager.py`):**
   - Catálogo verificado de capacidades físicas (`VERIFIED_CAPABILITY_PROFILES`) para **Vgate vLinker MC+**, **Launch DBScar VII**, **Hantek 1008C** e **ESP32-S3 (`Scanner_CAN`, `Osciloscopio`, `AguiaCar_4G`)**.
   - Verificação determinística de compatibilidade entre equipamento, protocolo e pino físico do conector OBD-II (`verify_pin_and_protocol_capability`).
   - Guarda de segurança de barramento (`SafetyPolicyGuard`) que bloqueia qualquer escrita em ECU (`0x2E`, `0x34`, `0x36`, `0x37`), acesso de segurança (`0x27`), limpeza de DTCs (`04`, `14 FF FF FF`, `18 04`) ou teste ativo de atuadores (`0x2F`) sem token de autorização explícita.
2. **Connection Manager & Gateway (`server/app/websocket_manager.py` & `server/app/core/health_monitor.py`):**
   - Isolamento estrito de dispositivos por serial, proteção anti-takeover, revogação imediata com código WebSocket `1008`, roteamento direcionado sem fallback acidental para broadcast e filtragem por classe de equipamento (`SCANNER_COMMANDS` vs `OSCILLOSCOPE_COMMANDS`).
3. **Session Manager (`server/app/core/health_monitor.py` & `server/app/database.py`):**
   - Gestão do ciclo de vida das sessões diagnósticas, vinculação com eventos do `EventBus`, recuperação de Flight Recorder e persistência SQLite WAL.
4. **Event Bus (`server/app/core/event_bus.py`):**
   - Barramento assíncrono pub/sub com numeração sequencial monotônica (`seq_id`), hash de integridade SHA-256 (`integrity_hash`), isolamento de assinantes (falha em um subscriber não interrompe os demais) e spool durável em disco (`event_bus_spool.jsonl`) garantindo zero descarte silencioso.
5. **Protocol Engine (`server/app/core/protocol_engine.py`):**
   - Separação estrita entre transporte, inicialização, serviços e decodificação:
     - `ISO_15765_4_CAN_11B_500K` com sequência anti-`BUFFER FULL` (`ATSH` -> `ATCRA` -> `ATFCSH` -> `ATFCSD 300000` -> `ATFCSM 1` e teardown `ATAR` -> `ATSH 7DF`).
     - `ISO_9141_2_5BAUD` (`ATSP3`, `ATSH 68 6A F1`).
     - `ISO_14230_4_KWP_5BAUD` (`ATSP4`, `ATSH C2 33 F1`).
     - `ISO_14230_4_KWP_FAST` & `VAG_KWP_NATIVE` (`ATSP5`, `ATSH 81 <addr> F1`, `81`, sessão `10 89` + `18 00 FF 00`).
     - `KWP2000_ON_CAN_10C0` Renault (`ATSP6`, `10 C0`, `21 80`, `17 FF 00` + decodificador hexadecimal de intervalo de revisão `21 11` / `21 12`).
     - `LAUNCH_DBSCAR7_55AA_BINARY` (`55 AA F0 F8`, checksum XOR seed `0x08`, matriz `OBD_PIN_TO_LAUNCH_IO`).
     - Detecção automática da armadilha de saturação de 1 byte (255 kPa) no PID `010B`.
6. **Evidence Engine (`server/app/core/evidence_engine.py`):**
   - Ledger forense encadeado por hash SHA-256 (`prev_hash` -> `artifact_hash`) persistido na tabela SQLite `epistemic_artifacts`.
7. **Epistemic Diagnostic Engine (`server/app/core/diagnostic_engine.py`):**
   - Motor de raciocínio automotivo que diferencia formalmente:
     1. `OBSERVATION` (Observações e sintomas)
     2. `EVIDENCE` (Evidências técnicas com proveniência, valor medido e faixa de referência)
     3. `HYPOTHESIS` (Hipóteses concorrentes com probabilidade e status `ACTIVE` / `CONFIRMED` / `REFUTED`)
     4. `DISCRIMINATORY_TEST` (Testes discriminatórios instrumentados para separar hipóteses)
     5. `CONFIRMATION` (Confirmações experimentais)
     6. `CONCLUSION` (Conclusões periciais fundamentadas)
   - Modela grafos causais entre módulos, DTCs raiz vs. DTCs em cascata CAN, PIDs, DIDs e sintomas.
8. **Knowledge Engine (`server/app/core/knowledge_engine.py` & `server/app/data/field_cases_knowledge.json`):**
   - Base estruturada e anonimizada dos 10 casos reais de campo com pesquisa multi-critério por veículo, módulo, DTC, protocolo, sintoma, PID/DID e procedimento, além de construção de grafo relacional (`build_relational_graph`).
9. **Hybrid AI Orchestrator (`server/app/core/ai_orchestrator.py`):**
   - Orquestração híbrida combinando motor determinístico local, Knowledge Engine e modelo externo sob demanda, protegida pelo **`HallucinationGuard`** (remove frames hexadecimais inventados não presentes nas evidências, bloqueia afirmações falsas de pinagem K-Line no vLinker MC+ e barra comandos de escrita/limpeza não autorizados).
10. **Adaptive Flight Recorder & Temporal Sync (`server/app/core/flight_recorder.py` & `flight_recorder_3min.py`):**
    - Aquisição adaptativa (`NORMAL_ADAPTIVE` 500 ms -> `FAST_TRANSIENT` 100 ms em transientes de corte de torque, underboost, saturação de 255 kPa, colapso de pressão GDI ou saturação de Fuel Trim).
    - Buffer circular (`ring_capacity=600`), marcadores de evento automáticos e manuais, recuperação de sessão pós-falha via `.jsonl` + SQLite (`flight_recordings`), replay determinístico e sincronização temporal entre OBD/CAN e osciloscópio Hantek 1008C (`TemporalSyncEngine`).
11. **Operational Dashboard Console (`server/app/routers/platform.py`, `server/app/static/platform.js`, `server/app/static/index.html`):**
    - Aba operacional **🧠 Engenharia & Casos Reais** integrada ao dashboard web.

---

## 3. Arquivos Criados e Afetados

- **Criados:**
  - `server/app/data/field_cases_knowledge.json`
  - `server/app/core/__init__.py`
  - `server/app/core/event_bus.py`
  - `server/app/core/device_manager.py`
  - `server/app/core/protocol_engine.py`
  - `server/app/core/evidence_engine.py`
  - `server/app/core/knowledge_engine.py`
  - `server/app/core/diagnostic_engine.py`
  - `server/app/core/flight_recorder.py`
  - `server/app/core/ai_orchestrator.py`
  - `server/app/core/health_monitor.py`
  - `server/app/routers/platform.py`
  - `server/app/static/platform.js`
  - `server/tests/test_engineering_platform_v2.py`
  - `AGENTCARDIAG_EVOLUTION_STATUS.md`
- **Atualizados:**
  - `server/app/main.py` (registro do `platform_router` e inicialização das tabelas `epistemic_artifacts` e `flight_recordings` no lifespan)
  - `server/app/routers/auth.py` (correção de depreciação Pydantic V2 `min_length`/`max_length`)
  - `server/app/routers/fleet.py` (correção de depreciação Pydantic V2 `model_dump()`)
  - `server/tests/test_audit_complete.py` (fixture automática de servidor Uvicorn em background quando a porta 8001 não está ativa externamente)
  - `server/test_verification_suite.py` (suporte nativo a `pytest-asyncio` com inicialização automática do servidor de teste local)
  - `flight_recorder_3min.py` (aquisição adaptativa, buffer circular, marcadores automáticos de transientes, preservação de `raw_hex` e modo `--replay`)
  - `server/app/static/index.html` & `server/app/static/app.js` (integração da aba operacional `Engenharia & Casos Reais`)

---

## 4. Testes Executados e Resultados Reais

- **Suíte Completa (`./.venv/bin/pytest server/tests server/app/tests server/test_*.py -v`):**
  - Baseline inicial: `108 passed, 5 failed, 5 warnings`
  - Pós-correção de confiabilidade (Etapa 3): `113 passed, 0 failed`
  - Pós-implementação integral (Etapas 2 a 9): **`126 passed, 0 failed`** (113 testes preexistentes + 13 testes abrangentes de engenharia em `test_engineering_platform_v2.py`).

---

## 5. Limitações e Próximas Tarefas

- **Limitações Físicas Documentadas e Protegidas por Código:**
  - O transceiver K-Line do **Vgate vLinker MC+** opera fisicamente apenas no **Pino 7** (com Pino 15 para L-Line). Qualquer tentativa de leitura K-Line nos pinos `1, 3, 8, 9, 11, 12, 13` via vLinker é sinalizada automaticamente pelo `DeviceManager` e pelo `HallucinationGuard`, recomendando o uso da matriz multipinos do **Launch DBScar VII** (Opcode `60 1E`) ou cabo adaptador físico.
  - Operações de escrita em ECU, codificação, limpeza de DTCs e testes ativos permanecem bloqueadas por padrão pelo `SafetyPolicyGuard` até que o operador forneça autorização explícita.
  - Os testes automatizados da suíte validam a lógica determinística, persistência, WebSockets e emulação de hardware em loopback; testes físicos em veículo real dependem da conexão física Bluetooth/USB dos equipamentos de campo (`vLinker MC+`, `Launch DBScar VII`, `Hantek 1008C`, `ESP32-S3`).
- **Próximas Tarefas Recomendadas:**
  - Expandir a captura sincronizada automática entre `vlinker_diag.py` e `hantek_live_server.py` em campo para anexar automaticamente bursts `.json` do Hantek 1008C aos marcadores `AUTO_ANOMALY` do Flight Recorder.

---

## 6. Commits de Referência

- **Baseline Inicial:** `f4285f0` — `feat(onboarding): add first-run workshop_setup.py profile and keep Leonardo Fechio credit exclusively in PDF footer without top repetition`
- **Evolução Integral da Plataforma (Etapas 1 a 10):** `ae8fd03` — `feat(platform): evolve AgentCarDiag into integrated epistemic automotive engineering platform (Etapas 1-10)`
- **Registro de Checkpoint:** `9d6c5a2` — `docs(status): record checkpoint commit reference in AGENTCARDIAG_EVOLUTION_STATUS.md`
- **Anonimização de Identificadores e Remoção de `git reset --hard`:** `34690da` — `fix(security): remove git reset --hard from sync docs and anonymize hardware MACs/serials/VINs before publication`
