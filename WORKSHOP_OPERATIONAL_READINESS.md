# WORKSHOP_OPERATIONAL_READINESS.md — Prontidão Operacional para Uso em Oficina

**Branch:** `audit/architecture-refactoring-plan` (`main` preservada em `de96321`)  
**Data:** 2026-12-16  
**Suíte Automatizada Executada:** **`63` testes `unittest` aprovados, `0` falhas, `0` erros (`8,506 s`)**  

---

## 1. Matriz Final de Prontidão por Subsistema

| Subsistema | Implementado | Testado em Software | Testado em Hardware | Estado |
|---|---|---|---|---|
| **Fast Execution Engine (`fast_execution.py`)** | Sim | Sim (`unittest` + Simulador) | `NOT_TESTED` (sem veículo) | **Validado com simulador** |
| **Epistemic Diagnostic Engine (`diagnostic_engine.py`)** | Sim | Sim (`63` testes, zero defaults) | N/A | **Validado por código e testes** |
| **Automotive Knowledge Core (`knowledge_core.py`)** | Sim | Sim (SQLite + FTS5 + `UNKNOWN`) | N/A | **Validado por código e testes** |
| **Discovery & Web Research (`discovery_engine.py`)** | Sim | Sim (*fetcher* HTTP simulado) | N/A | **Validado por código e testes** |
| **Self-Learning Governance (`self_learning.py`)** | Sim | Sim (hash, lock, regressão interna) | N/A | **Validado por código e testes** |
| **Communication Session Manager (`session_manager.py`)** | Sim | Sim (isolamento VIN + recovery) | `NOT_TESTED` | **Validado com simulador** |
| **Unified Agent Tools (`unified_tools.py`)** | Sim | Sim (28+ tools, 8 categorias) | `NOT_TESTED` | **Validado por código e testes** |
| **Observability & UI States (`observability.py`)** | Sim | Sim (`WAITING`..`FAILED`, SQLite) | N/A | **Validado por código e testes** |
| **Workshop Readiness Check (`/api/platform/readiness`)** | Sim | Sim (10 pontos, `READY_WITH_LIMITATIONS`) | N/A | **Validado por código e testes** |
| **Segurança (`SafetyPolicyGuard`, Auth HTTP & WebSockets)** | Sim | Sim (HTTP 401, WS 1008, HV lock) | N/A | **Validado por código e testes** |
| **Simulador Multi-ECU & Osciloscópio (`simulators/`)** | Sim | Sim (Cenários A–H completos) | N/A | **Validado com simulador** |
| **Launch DBScar VII (`dbscar7/dbscar7.py`)** | Sim | Sim (framing `55 AA`, DTCs, `60 1E`) | `NOT_TESTED` nesta bancada | **Pendente validação física** |
| **Vgate vLinker MC+ (`vlinker_diag.py`)** | Sim | Sim (planos AT/K-Line/CAN, `ATCM` bloqueado) | `NOT_TESTED` nesta bancada | **Pendente validação física** |
| **ESP32-S3 Scanner (`websockets.py` / `dev_agent.py`)** | Sim | Sim (contratos WS + `SafetyPolicyGuard`) | `NOT_TESTED` nesta bancada | **Pendente validação física** |
| **Hantek 1008C (`hantek_tools/`)** | Sim | Sim (`hantek_widget_gen` + sinal simulado) | `NOT_TESTED` nesta bancada | **Pendente validação física** |

---

## 2. Resultados dos Cenários Automotivos (A–H, via Simulador Isolado)

| Cenário | Descrição | Resultado | Evidência |
|---|---|---|---|
| **A — OBD-II Básico** | VIN (`0902`), DTC (`03`), PID (`010C`=850 RPM) com `is_simulated=True` | **APROVADO** | `test_scenario_a_basic_obd2_end_to_end` |
| **B — UDS Avançado** | Descoberta multi-ECU, ISO-TP multi-frame (`22 F1 90`), NRC `7F 22 31`, Timeout | **APROVADO** | `test_scenario_b_uds_multiframe_nrc_and_timeout` |
| **C — Falha de Comunicação** | Adaptador desconectado, erro intermitente + recovery, ISO-TP incompleto | **APROVADO** | `test_scenario_c_communication_failure_and_safe_recovery` |
| **D — Diagnóstico Elétrico** | Bateria `10.7V` (não culpa protocolo), circuito aberto tapete vs `2.4 Ω` squib | **APROVADO** | `test_scenario_d_electrical_diagnostics` |
| **E — Sensores & Atuadores** | Detecção automática de saturação 8-bit `255 kPa` no PID `010B` | **APROVADO** | `test_scenario_e_sensors_and_actuators_correlation` |
| **F — Multi-Falha & Cascata** | `P0016` + `C12080` + `C12097` + `tooth_offset=2` -> rejeita chassi, confirma VVT | **APROVADO** | `test_scenario_f_advanced_multifault_and_cascade` |
| **G — Osciloscópio (Simulado)** | HPFP MOSFET aberto (`ΔV < 1.0V`), freq/duty PWM, análise dual-channel | **APROVADO** | `test_scenario_g_oscilloscope_simulated_signal_analysis` |
| **H — Veículos Elétricos (HV)** | Leitura BMS `7E4->7EC` (`P0AA6`, DID `22 20 01`) + bloqueio escrita/atuação HV | **APROVADO** | `test_scenario_h_electric_vehicle_hv_safety_lock` |

---

## 3. Estado dos Adaptadores, Protocolos, Dashboard & Segurança

- **Adaptadores:** `Launch DBScar VII`, `Vgate vLinker MC+`, `ESP32-S3` e `Hantek 1008C` validados em contratos de software e limites de capacidade (`HardwareCapabilityRegistry`); todos marcados `NOT_TESTED` fisicamente nesta bancada por ausência de equipamento conectado via USB/BLE.
- **Protocolos:** OBD-II, CAN 11-bit, ISO-TP (SF/FF/CF), UDS (`10/19/22/7F`), KWP2000/K-Line (`81->C1`, Pino 7 vs Pino 8) e Launch `55 AA` validados via simulador; KWP1281 documentado (`DOCUMENTED`), pendente veículo VAG antigo.
- **Dashboard & Pré-Operação:** `GET /api/platform/readiness` retorna `READY_WITH_LIMITATIONS` (10 verificações reais, apontando `6_physical_devices: NOT_TESTED`); `observability.py` expõe os 9 estados explícitos (`WAITING` a `FAILED`).
- **Segurança:** `SafetyPolicyGuard` bloqueia `04`, `11`, `14`, `1804`, `27`, `28`, `2E`, `2F`, `31`, `34–37`, `3B`, `3D`, `85`, `A5`, `10 02`, `ATCM 000` e `ATPP`; rotas críticas (`/observability`, `/learning/promote|reject`) exigem `verify_credentials`; `/ws/client` e `/ws/telemetry` rejeitam proxy não autenticado com `1008`.

---

## 4. Desempenho & Estabilidade Medidos

- **Startup completo (`app.main` + `knowledge_core` + simulador):** `7.751,34 ms` (cold import + migração/verificação).
- **50 ciclos simulados (PID `010C` + `query_dtc("P0016")`):** **`24,28 ms`** (`0,49 ms/ciclo`).
- **Teste de estresse concorrente (8 threads, 40 sessões simultâneas):** **`< 5.000 ms`**, `0` erros.
- **Memória / CPU:** Pico `tracemalloc` = **`36,25 MB`**, RSS = **`105,14 MB`**, CPU usuário = **`7,523 s`**.
- **Chamadas LLM em rotinas conhecidas:** **`0` chamadas (`0` tokens)**.

---

## 5. Limitações, Dependências & Procedimento de Comissionamento na Oficina

### Pendências Exclusivamente Físicas / Externas
1. Validação física em veículo real de `DBScar VII` (USB/BLE/RFCOMM), `vLinker MC+` (BLE), `ESP32-S3` (Wi-Fi WS) e `Hantek 1008C` (USB `0783:5725`).
2. Instalação de `pytest` e `pytest-asyncio` no `.venv` para rodar também os 7 arquivos `pytest` legados.
3. Implementação da ponte assíncrona direta em `VLinkerVCIAdapter.transact_readonly()` e `ESP32ScannerVCIAdapter.transact_readonly()`.

### Checklist de Comissionamento na Oficina (1ª Conexão com Veículo)
1. Subir o servidor (`uvicorn app.main:app --port 8000`) e verificar `GET /api/platform/readiness`.
2. Conectar a VCI com ignição ON (`>= 12.0V`) e rodar `.venv/bin/python .agents/skills/agentcardiag-workshop/scripts/workshop_doctor.py`.
3. Executar handshake somente leitura (`dbscar7/cli.py --handshake` ou `vlinker_diag.py --handshake`) e validar leitura de tensão, VIN (`0902`) e DTCs (`03`).
4. Para prova física no Hantek 1008C, iniciar `hantek_tools/hantek_live_server.py --port 8766 --ch 1 2` (ou parar para liberar USB ao `Scope.exe` se solicitado pelo operador).
