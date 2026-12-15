# Catálogo Rápido de PIDs, UDS DIDs, Blocos KWP2000 e Pinagem por Marca — AgentCarDiag

> **Base limpa e verificada:** Normas abertas **SAE J1979 / ISO 15031-5** (OBD-II), **ISO 14229-1** (UDS) e **ISO 14230** (KWP2000) combinadas com todos os DIDs, blocos de medição, topologias CAN e pinagens K-Line multiplexadas comprovadas em oficina no `AgentCarDiag`.  
> **Consulta instantânea no terminal:** `python3 .agents/skills/agentcardiag-workshop/scripts/pid_lookup.py --brand vw` ou `--search dpf`.

---

## 1. Tabela Universal OBD-II — Modo `01` (SAE J1979)

| PID | Parâmetro | Fórmula | Unidade | Alerta Pericial |
|---|---|---|---|---|
| `0101` | Status MIL & Contagem de DTCs | `bit7(A)=MIL`, `A & 0x7F` | flags | — |
| `0104` | Carga Calculada do Motor | `A * 100 / 255` | `%` | Em BMW MS43 *Alpha-N* trava em `0.0%` |
| `0105` | Temperatura Líquido Arrefecimento (ECT) | `A - 40` | `°C` | — |
| `0106` / `0108` | STFT Banco 1 / Banco 2 | `(A - 128) * 100 / 128` | `%` | `>= +24.2%` = saturação mistura pobre |
| `0107` / `0109` | LTFT Banco 1 / Banco 2 | `(A - 128) * 100 / 128` | `%` | Teste de rampa 3500 RPM p/ `P0171` |
| `010B` | Pressão Absoluta Coletor (MAP) | `A` | `kPa` | **ARMADILHA 8-BIT:** satura em `255 kPa`! Cruzar com `0170` ou UDS VNT |
| `010C` | Rotação do Motor | `(256*A + B) / 4` | `RPM` | — |
| `010D` | Velocidade do Veículo | `A` | `km/h` | — |
| `010F` | Temperatura Ar Admissão (IAT) | `A - 40` | `°C` | — |
| `0110` | Fluxo de Massa de Ar (MAF) | `(256*A + B) / 100` | `g/s` | — |
| `0111` | Posição Borboleta (TPS / TVA) | `A * 100 / 255` | `%` | — |
| `0123` | Pressão do Rail (Common Rail / GDI) | `(256*A + B) * 10` (`÷100` bar) | `kPa` / `bar` | `~7 bar` em GDI = só bomba de baixa (HPFP parada) |
| `012C` / `012D` | EGR Comandada / Erro EGR | `A*100/255` / `(A-128)*100/128` | `%` | — |
| `0133` | Pressão Barométrica Absoluta | `A` | `kPa` | `Boost Relativo = MAP - Baro` |
| `0142` | Tensão da ECU (Bateria) | `(256*A + B) / 1000` | `V` | — |
| `0149` / `014A` | Posição Pedal Acelerador D / E | `A * 100 / 255` | `%` | — |
| `015C` | Temperatura do Óleo do Motor | `A - 40` | `°C` | — |
| `0170` | Controle Pressão Turbo (16-bit) | Target & Actual `kPa` | `kPa` | Enxerga *overboost* acima de `255 kPa` |
| `017A` / `017C` | Pressão Diferencial e Temp. DPF | Bloco ISO 15031-5 | `kPa` / `°C` | — |
| `03` / `07` / `0A` | DTCs Confirmados / Pendentes / Permanentes | Pares 2 bytes SAE J2012 | códigos | Somente leitura |
| `0902` / `0904` | VIN (17 chars) / Calibration ID | ASCII | texto | Somente leitura |

---

## 2. Tabela Universal UDS — ISO 14229-1 (Todas as Marcas CAN Modernas)

| Comando | Função | Observação |
|---|---|---|
| `10 01` / `10 03` | Sessão Padrão / Sessão Estendida | Voltar a `10 01` p/ Modo `01` em DCM6.2V |
| `19 02 FF` | Ler todos os DTCs UDS com Status Byte | Padrão multi-módulo |
| `22 F1 87` / `22 F1 89` | Part Number OEM / Versão Software | Identificação de ECU |
| `22 F1 90` / `22 F1 97` | VIN / Nome do Sistema | Identificação |
| `3E 00` | TesterPresent (manter sessão ativa) | — |

---

## 3. Tabelas Rápidas por Marca (Topologia + PIDs/DIDs + Pino OBD / DBScar VII `60 1E`)

### Volkswagen / Audi / SEAT / Škoda / Porsche (Grupo VAG)
- **CAN 11-bit (`6/14`):** `01-ECM` (`7E0→7E8`), `02-DSG/PDK` (`7E1→7E9`), `19-GW` (`710→77A`), `44-EPS` (`712→77C`), `03-ABS/PSM+` (`713→77D`), `17-IPC` (`714→77E`), `15-Airbag` (`715→77F`), `09-BCM/Clima` (`746→7B0`), `53-EPB` (`752→7BC`), `PASM` (`755→7BF`).
- **UDS DIDs Verificados (`10 03`):**
  - Motor (`7E0`): `22 04 07` (Flash Counter), `22 F1 5B` (Fingerprint Remap), `22 11 4F` (Pressão Dif. DPF), `22 11 50` (Fuligem DPF g), `22 20 BD` (Posição G581 Turbo VNT mV), `22 20 89` (Sensor Cápsula), `22 20 38` (Desvio Malha Turbo).
  - DSG DQ500 (`7E1`): `22 10 1A` / `22 10 4F` (Odômetro real câmbio), `22 10 1B` (Km última adaptação), `22 10 02` (Estado embreagem), `22 10 03` (Marcha), `22 10 57`/`5B` (K1 Kiss/Máx bar), `22 10 59`/`5D` (K2 Kiss/Máx bar), `22 10 58` (Pressão hidráulica atual).
- **K-Line VAG (`Pino 7`, KWP2000 `10 89`):** `18 00 FF 00` (DTCs VAG completos), `21 0E` (Misfire Total Grp 14), `21 0F` (Cil 1–3), `21 10` (Cil 4–6), `21 11` (Cil 7–8), `21 20` (LTFT B1/B2 Grp 32). KWP1281 legado via DBScar VII (`60 09 01`).

### Mercedes-Benz (Sprinter W910 / W906 / Classe C & E)
- **3 Sub-redes CAN W910 (Gateway `EZS167`):**
  - Powertrain (`RX = TX + 0x08`, exigir físico `7E0`): `7E0→7E8` ECM CRD3, `7E1→7E9` TCM, `7E2→7EA` CPC_NG, `7E3→7EB` SCR AdBlue, `7E5→7ED` FSCM.
  - Gateway/Coluna (`RX = TX - 0x20`): `745→725` EZS167, `742→722` Coluna.
  - Carroceria/SRS (`RX = TX - 0x80`): `645→5C5` Airbag ORC177, `641→5C1` Painel IC907, `609→589` SAM, `638→5B8` MBUX.
- **DIDs Daimler Verificados:** `22 F1 11` (HW Part No), `22 F1 21` (SW Part No), `22 01 00` (Resistência espoletas SRS `2.2–3.3 Ω`), `22 02 05`/`02 06` (Tapete ocupação `300–400 Ω` e fivela).
- **Sprinter/W203/W211 K-Line Multiplexada (DBScar VII `60 1E`):** Pino 7 ECM (`IO 0x02`), **Pino 9** ESP/ABS (`IO 0x0C`), **Pino 11** WSP (`IO 0x08`), **Pino 12** Ar (`IO 0x07`), **Pino 13** Airbag (`IO 0x0A`).

### BMW / MINI
- **CAN:** `DME/DDE` (`7E0/6F1→7E8`), `EGS` (`7E1→7E9`), `DSC` (`7B0/7E2→7B8/7EA`), `BDC/FEM` (`7E3/7E4→7EB/7EC`).
- **E46/E39/E53 Separação de Pinos:** Pino 7 (`IO 0x02`) fala **apenas** com Motor (`12`) e Câmbio (`18`); **Pino 8 (`DBScar VII 60 1E 00 01 03`)** acessa DSC (`56`), Airbag MRS (`C0`), IKE (`80`), ZKE/GM5 (`00`) e EWS (`44`).

### Ford (HS-CAN `6/14` + MS-CAN `3/11`)
- **Módulos:** `PCM` (`7E0→7E8`), `TCM` (`7E1→7E9`), `IPC` (`720→728`), **`BCMii` (`726→72E` MS-CAN Pinos 3/11 — DBScar VII `IO 0x05/0x08`)**, `PSCM` (`730→738`), `RCM` (`737→73F`), `ABS` (`760→768`).
- **Comandos:** `01 23` (Rail GDI/TDCi), `22 F1 88` (Estratégia PCM), `19 02 8F` (DTCs UDS Ford).

### Renault / Dacia (KWP2000-on-CAN `10 C0` + UDS)
- **Módulos X84/X95:** `ECM` (`7E0→7E8`), `ABS` (`740→760`), `EPS` (`742→762`), `Painel TDB` (`743→763`), `HVAC` (`744→764`), `UCH` (`745→765`), `Airbag UDS` (`752→772`), `EPB` (`757→777`).
- **Comandos:** `10 C0` (Sessão), `21 80` (ID ECU), `17 FF 00` (DTCs KWP), `21 11` / `21 12` (Revisão km/dias no `743→763`), `19 02 FF` (Airbag `752→772`).

### Peugeot / Citroën / DS / Opel (PSA / Stellantis)
- **Módulos:** `CMM/ECM` (`7E0→7E8`), `ABS/ESP` (`7E1/7E2→7E9/7EA`), `BSI` (`7E3/7E4→7EB/7EC`), `BSM` (`752→7D2`), `Airbag` (`7E2/7E5`).
- **Comandos:** `10 03`, `22 F1 87`, `22 F1 89`, `19 02 FF`, `01 7A` (FAP/DPF).

### Fiat / Alfa Romeo / Jeep (Stellantis FCA)
- **CAN (`6/14`):** `ECM` (`7E0`), `ABS` (`7E1/7E2`), `BCM` (`7E3/7E4`), `SRS` (`7E5`). Pós-2018 possui **SGW** (leitura livre; escrita bloqueada sem auth SGW).
- **K-Line Multiplexada Legada (DBScar VII `60 1E` — NUNCA fechar curto entre Pinos 1 e 9!):** Pino 7 ECM (`IO 0x02`), **Pino 1** ABS (`IO 0x04`), **Pino 3** Airbag (`IO 0x05`), **Pinos 9/12/13** Direção/Xenon/Clima (`IO 0x0C`/`0x07`/`0x0A`).

### Toyota / Lexus, Hyundai / Kia, Honda / Nissan / Mazda / Mitsubishi, Volvo / JLR / GM
- **Toyota/Lexus:** `ECM` (`7E0`), `ECT` (`7E1`), `HV-BMS Híbrido` (`7E2→7EA`), `SRS` (`780→788`), `ABS/VSC` (`7B0→7B8`).
- **Hyundai/Kia:** `ECM` (`7E0`), `TCU` (`7E1`), `ESC/ABS` (`7D1→7D9`), `SRS` (`7E5`).
- **Mazda/Nissan/Honda/Mitsubishi:** `ABS/DSC` (`760→768`), Mazda `BCM` (`726→72E`, MS-CAN `3/11`), Mitsubishi `ETACS` (`7A0→7A8`).
- **GM/Chevrolet:** `SW-CAN 33.3 kbps` no **Pino 1** (DBScar VII `IO 0x04` ou vLinker Pino 1).
