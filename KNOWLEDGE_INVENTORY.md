# KNOWLEDGE_INVENTORY.md — Inventário Completo de Conhecimento Automotivo

Inventário consolidado de todas as fontes de conhecimento existentes no repositório, seu uso atual e lacunas.

---

## 1. Fontes Estruturadas (JSON / SQLite / Python)

| Fonte | Caminho | Tamanho / Volume | Consumidores Atuais | Status de Uso |
|---|---|---|---|---|
| **Casos Reais de Campo (10 casos)** | `server/app/data/field_cases_knowledge.json` | 581 linhas (49 KB) | `KnowledgeEngine` (`core/knowledge_engine.py`), `platform.py`, `HallucinationGuard` | **Ativo no Core v2**, ausente no `/api/diagnose/inspect` e `ai_agent.py` |
| **Parâmetros OEM** | `server/app/data/oem_knowledge.json` | 272 linhas (11 KB), 20 chaves OEM | `DiagnosticEngine` legado (`diagnostic_engine.py`), `KnowledgeEngine` (carrega mas **não indexa/busca**!) | **Subutilizado** no `KnowledgeEngine` |
| **Catálogo Multi-Marcas PIDs/DIDs/Eras** | `server/app/data/brand_pids_catalog.json` | 2.251 linhas (57 KB), 11 grupos de marcas | `ProtocolEngine.resolve_vehicle_diagnostic_plan()`, `pid_lookup.py` | **Lido do disco a cada chamada**; ausente no `KnowledgeEngine` e `ai_agent.py` |
| **Banco de DTCs** | `server/app/databases/dtc_database.json` | 2.070 linhas (117 KB), 2.069 códigos | `KnowledgeEngine` (carrega no `__init__` mas **não expõe método de busca**), `system.py:/api/dtc/lookup` (lê do disco por request!), `elm327_tools/diag_cli.py` | **Duplicado e sem cache** nas rotas HTTP |
| **Formas de Onda de Referência** | `server/app/databases/reference_waveforms.json` | 393 linhas (22 KB) | `system.py:/api/oscilloscope/references` (lê do disco por request!) | **Não utilizado** por nenhum motor diagnóstico ou IA |
| **Manuais de Oficina** | `server/app/databases/workshop_repair_manuals.json` | 469 linhas (24 KB) | `system.py:/api/manuals` (lê do disco por request!) | **Não utilizado** por nenhum motor diagnóstico ou IA |
| **Base WMI / VIN** | `server/app/vin_decoder.py` (`WMI_DATABASE`) & `core/protocol_engine.py` (`wmi_map`) | ~60 WMIs | `vin_decoder.py`, `ProtocolEngine` | **Duplicado** (inclusive chave `"WBA"` repetida em `vin_decoder.py:130,132`) |
| **Catálogo X-PRO5** | `server/app/routers/xpro_diag.py` (`OEM_BRANDS`) | 423 linhas | Apenas `/api/xpro/*` e `xpro.js` | **Isolado** do `brand_pids_catalog.json` e `KnowledgeEngine` |
| **Topologia CAN / K-Line CLI** | `full_vehicle_scan.py` (`MODULE_CATALOG_11BIT`), `vlinker_diag.py` (`KLINE_PIN_TOPOLOGY`) | ~140 linhas | Apenas CLIs standalone | **Duplicado** fora do `brand_pids_catalog.json` |
| **Dicionários Frontend JS** | `server/app/static/obd_dict.js`, `uds_dict.js` | Estático JS | Apenas UI Web | **Desincronizado** do backend |
| **Banco SQLite Principal** | `server/data/cardiag.db` | 184 MB (19 tabelas; `epistemic_artifacts`: 368, `can_logs`: 1.033.282) | `database.py`, `evidence_engine.py`, `flight_recorder.py` | **Sem política de retenção/vacuum** para `can_logs` |

---

## 2. Fontes Documentais e Engenharia Reversa

| Fonte | Caminho | Conteúdo | Observação |
|---|---|---|---|
| **Memória Mestre** | `memory.md` | 1.402 linhas (~50+ seções de campo, pinouts, protocolos, casos reais) | Fonte de verdade documental, mas não estruturada para consulta programática |
| **Partes da Memória** | `memory_parts/memory_parte_01..09.md` | 1.181 linhas | **Defasada** em relação a `memory.md` |
| **Dossiê de Casos Reais** | `CASOS_REAIS_E_INFORMES_DE_CAMPO_PARA_CHATGPT.txt` | 22 KB (10 casos) | Já estruturado em `field_cases_knowledge.json` |
| **Opcodes DBScar VII** | `dbscar7/OPCODES.md` | 185 opcodes mapeados (`55 AA F0 F8`) | Documentado e parcialmente implementado em `dbscar7/dbscar7.py` |
| **Referências da Skill** | `.agents/skills/agentcardiag-workshop/references/HARDWARE_RUNBOOK.md`, `PID_CATALOG_BY_BRAND.md` | Runbook de hardware e tabelas por marca | Derivadas de `memory.md` e `brand_pids_catalog.json` |
| **Engenharia Reversa X-PRO5** | `xpro5_analysis/` (`DiagBaseService.apk`, `libDIAG.so`, `TOYOTA.INI`, `FUNCDATA_EU.BIN`, `SYSLIST_EU.BIN`) | Binários e `.so` extraídos | Material bruto de pesquisa (não carregado em runtime) |
| **Manuais a Traduzir / PT** | `workshop_data/a_traduzir/README_FONTES_E_TRADUCAO.md`, `workshop_data/manuais_pt/` | Pasta `manuais_pt/` vazia | Lacuna pendente |

---

## 3. Lacunas de Conhecimento Automotivo Identificadas

1. **Desconexão entre `reference_waveforms.json` e `EpistemicDiagnosticEngine`:** Quando um teste discriminatório sugere osciloscópio (ex: CKP/CMP, HPFP, Injetores, CAN), o motor não anexa automaticamente os parâmetros esperados (`vpp`, `freq`, `duty`, `pinout`) de `reference_waveforms.json`.
2. **Desconexão entre `workshop_repair_manuals.json` e Laudos/Orquestrador:** Torques, fluidos e procedimentos de oficina existem no JSON mas não são consultados durante o diagnóstico.
3. **DTC Lookup ausente no `KnowledgeEngine`:** `KnowledgeEngine` carrega `dtc_database.json` em `self.dtc_dict` (`core/knowledge_engine.py:35`), mas **não possui método `lookup_dtc(code)`** — obrigando `system.py` e `diag_cli.py` a lerem o JSON do disco repetidamente.
4. **Cobertura de Protocolos Legados no vLinker vs DBScar VII:** VAG KWP1281 (`60 09`), Mercedes W639 CDI/DPF (`<=2009`), e BMW E46 K-Bus Pino 8 estão documentados em `ProtocolEngine.check_vlinker_limitations()`, mas falta catálogo de DIDs/blocos específicos validados para KWP1281 e Mercedes CDI antigo no `brand_pids_catalog.json`.
5. **Aprendizado Contínuo (Self-Learning):** Hoje novos casos descobertos exigem edição manual de `memory.md` e `field_cases_knowledge.json` por um humano/agente IDE; não existe pipeline automatizado `Sessão Confirmada (EvidenceEngine) -> Candidato a Caso/PID -> Validação -> Knowledge Core`.

---

## 4. Cobertura Migrada no Automotive Knowledge Core (Missão 3 — `server/data/knowledge_core.db`)

| Tabela / Índice | Registros Migrados | Proveniência & Estados | Latência Real Medida |
|---|---|---|---|
| `vehicles` | **35** | `brand_pids_catalog.json` (`DOCUMENTED`), `field_cases_knowledge.json` (`VERIFIED`) | — |
| `ecus` | **122** | Módulos CAN/K-Line + refs HW/SW reais (ex: `04L906056AF`) | `1,7897 ms` (`query_ecus(hw_ref)`) |
| `protocols` | **10** | `OFFICIAL_STANDARD` vs `OEM_IMPLEMENTATION` vs `OBSERVED_BEHAVIOR` | — |
| `parameters` | **121** | OBD-II Modo 01, UDS DIDs, KWP blocos proprietários | — |
| `dtcs` | **2.085** | `dtc_database.json` + causas comprovadas separadas (`field_cases_knowledge.json`) | `1,8147 ms` (frio) / **`0,0083 ms`** (cache) |
| `playbooks` | **5** | Playbooks reutilizáveis extraídos das regras A–E (`VERIFIED`) | `1,5251 ms` (`query_playbooks`) |
| `relations` | **98** | Grafo relacional + cascatas CAN (`P0016->C12080/C12097`, `B1C1E-13->U0452-FA`) | `1,3337 ms` (`correlate_cascade`) |
| `knowledge_fts` | **SQLite FTS5** | Índice textual completo unificado | `1,6272 ms` (`search_fts`) |

**Lacunas Remanescentes Documentadas (sem preenchimento artificial):**
- `workshop_data/manuais_pt/` permanece vazio.
- Alguns blocos KWP1281 e DIDs específicos de Mercedes W639 CDI (`<=2009`) ainda aguardam captura real em veículo antes de promoção para `VERIFIED`.
