# Guia Técnico e Relatório de Integração — LAUNCH DBScar VII no AgentCarDiag

**Equipamento periciado:** LAUNCH DBScar VII (`SN: 988430843570`, Chip ID `59384b323230383134343038`)  
**Firmware verificado:** Bootloader `V1.22.004` | Firmware `V20.61` | App `V02.24` | Hardware `V03.00`  
**Ambiente Linux testado:** BigLinux (base Arch/Manjaro), kernel `7.3.4-3-MANJARO`, Python `3.14.10` (`.venv`), Ollama `qwen2.5:1.5b` (`http://127.0.0.1:11434`)

---

## 1. Como Conectar o DBScar VII ao Notebook Linux

### Via USB (Recomendado em Bancada e Diagnóstico com Cabo)
1. Conecte o cabo USB-C/USB-A de dados (não apenas carga) do DBScar VII diretamente a uma porta USB do notebook Linux.
2. O controlador Atmel interno enumera imediatamente como dispositivo **USB CDC ACM** (`VID 0x03EB`, `PID 0x2404`, `ATMEL ASF / USBToSerial`, High Speed 480 Mbps).
3. O kernel Linux carrega automaticamente o módulo `cdc_acm`, criando `/dev/ttyACM0` (ou `/dev/ttyACM*`).
4. **Atenção:** Caso o tablet Samsung (`VID 0x04E8`, `PID 0x6860`, Serial `R9YT20J0Z9D`) também esteja conectado por USB, o Linux criará um segundo dispositivo CDC ACM (`/dev/ttyACM1`) pertencente ao modem do tablet. O AgentCarDiag separa os equipamentos deterministicamente pelo par `VID=0x03EB` / `PID=0x2404` (`find_dbscar_port()`), nunca confundindo o tablet com a VCI.

### Via Bluetooth LE (Sem Fio no Veículo)
- Endereço MAC BLE: `DC:0D:30:4E:5D:FE` | Nome: `988430843570`.
- Serviço ISSC Transparent UART: `49535343-fe7d-4ae5-8fa9-9fafd205e455` (Notify `...49616`, Write `...29bb3`).
- **Pré-requisito elétrico confirmado em bancada:** Sem alimentação **12V no Pino 16 da tomada OBD-II**, o chip Bluetooth anuncia em modo dual (`BREDR` + `LE`), mas **não expõe os serviços GATT** (`UUIDs = []`). O perfil ISSC GATT só sobe quando a VCI está alimentada com 12V no OBD-II.
- **Correção Linux BlueZ Dual-Mode:** Em kernels Linux com BlueZ moderno, `BleakClient.connect()` pode falhar com `org.bluez.Error.BREDR.ProfileUnavailable`. O driver [`dbscar7/dbscar7.py`](../dbscar7/dbscar7.py) implementa fallback automático via D-Bus `org.bluez.Bearer.LE1.Connect()`.

---

## 2. Como Verificar se Foi Reconhecido

### Comandos de Sistema Linux
```bash
lsusb -d 03eb:2404
ls -la /dev/ttyACM*
udevadm info -q property -n /dev/ttyACM0 | grep -E "ID_VENDOR_ID|ID_MODEL_ID|ID_VENDOR=|ID_MODEL="
```

### Via CLI do AgentCarDiag
```bash
.venv/bin/python dbscar7/cli.py --detect
```
Saída esperada:
```text
FOUND USB DBScar VII: /dev/ttyACM0 (0x03EB:0x2404) ATMEL ASF / USBToSerial
```

### Via API REST do Servidor AgentCarDiag
```bash
curl -s http://127.0.0.1:8000/api/platform/vci/discover
```

---

## 3. Como Inicializar a VCI

### Via CLI (com Registro Forense em `evidence_logs/`)
```bash
.venv/bin/python dbscar7/cli.py --handshake
```
O handshake executa estritamente comandos não-destrutivos de leitura:
1. `21 01` → Consulta o modo de trabalho / estado da sessão em RAM (`61 01 <mode>`).
2. `21 03` → Lê Chip ID (`59384b323230383134343038`) e Número de Série (`988430843570`).
3. `21 05` → Lê versões (`V1.22.004`, `V20.61`, `V02.24`, `V03.00`).
4. `27 01 40 01` → Verifica se o barramento automotivo está pronto (lendo tensão do Pino 16 OBD-II em mV) ou se está em estado *cold-boot* (`67 04`).

### Procedimento de Sessão Ativa (Sem Contornar Segurança)
Quando o DBScar VII FW `V20.61` liga a frio (ou recebe apenas 5V USB), `21 01` retorna `0x00` e comandos `27 01` retornam `67 04` (`VCI_SESSION_NOT_AUTHENTICATED`).  
**Não contornamos nem falsificamos autenticação/licenciamento.** O procedimento legítimo com o equipamento do próprio usuário é:
1. Plugar o DBScar VII na tomada OBD-II 12V do veículo.
2. Conectar brevemente o aplicativo oficial Launch no tablet para inicializar a sessão legítima em RAM.
3. Desconectar o Bluetooth do tablet **sem desplugar o DBScar VII do conector OBD-II 12V**.
4. Assumir o controle pelo AgentCarDiag no notebook via USB (`/dev/ttyACM0`) ou BLE (`DC:0D:30:4E:5D:FE`).

---

## 4. Como Executar um Diagnóstico (Somente Leitura)

### Via CLI Direto
```bash
# Ler tensão da bateria (Pino 16 OBD-II)
.venv/bin/python dbscar7/cli.py --voltage

# Comutar matriz interna de pinos OBD-II (ex: Pino 7 K-Line ou Pino 8 BMW E46)
.venv/bin/python dbscar7/cli.py --pin 7 --baud 10400

# Inicialização 5-Baud K-Line (ex: 0x33 OBD-II ou 0x01 Motor VAG)
.venv/bin/python dbscar7/cli.py --kline-5baud 33

# Leitura somente-leitura OBD-II (RPM, VIN, DTCs)
.venv/bin/python dbscar7/cli.py --read-pid 010C
.venv/bin/python dbscar7/cli.py --read-vin
.venv/bin/python dbscar7/cli.py --read-dtcs
```

### Via API Unificada do AgentCarDiag
```bash
# 1. Selecionar automaticamente (ou manualmente "dbscar7_usb")
curl -X POST http://127.0.0.1:8000/api/platform/vci/select \
  -H "Content-Type: application/json" -d '{"adapter_id": "auto"}'

# 2. Conectar e inicializar a VCI
curl -X POST http://127.0.0.1:8000/api/platform/vci/connect

# 3. Configurar protocolo e pino físico
curl -X POST http://127.0.0.1:8000/api/platform/vci/protocol \
  -H "Content-Type: application/json" \
  -d '{"protocol": "ISO_15765_4_CAN_11B_500K", "obd_pin": 6}'

# 4. Executar leitura segura (PID / VIN / DTCs)
curl -X POST http://127.0.0.1:8000/api/platform/vci/obd/read \
  -H "Content-Type: application/json" \
  -d '{"operation": "pid", "payload_hex": "010C"}'
```

---

## 5. Como Selecionar o DBScar VII no AgentCarDiag

A camada de abstração [`server/app/core/vci_manager.py`](../server/app/core/vci_manager.py) unifica todas as interfaces sob o contrato [`BaseVCIAdapter`](../server/app/core/vci_manager.py):

| `adapter_id` | Hardware | Transporte | Prioridade `auto` |
|---|---|---|---|
| `dbscar7_usb` | LAUNCH DBScar VII (`03EB:2404`) | USB CDC (`/dev/ttyACM*`) | 1ª |
| `esp32_scanner` | ESP32-S3 AgentCar (`s2001`) | WebSocket `/ws/esp32` | 2ª |
| `dbscar7_ble` | LAUNCH DBScar VII (`DC:0D:30:4E:5D:FE`) | BLE ISSC UART | 3ª |
| `vlinker_ble` | Vgate vLinker MC+ (`C0:25:E8:5A:95:ED`) | BLE GATT (`18F0`) | 4ª |

- **Seleção Automática:** `POST /api/platform/vci/select` com `{"adapter_id": "auto"}`.
- **Seleção Manual:** `POST /api/platform/vci/select` com `{"adapter_id": "dbscar7_usb"}` ou `"vlinker_ble"` ou `"esp32_scanner"`.
- A troca de hardware **não altera nenhuma linha** da lógica diagnóstica (`ProtocolEngine`, `DiagnosticEngine`, `SafetyPolicyGuard`, `EvidenceEngine`).

---

## 6. Como Verificar a Comunicação

- **Verificação de enquadramento e checksum:** Todo pacote usa `55 AA F0 F8` (Host → VCI) e `55 AA F8 F0` (VCI → Host) com checksum XOR semente `0x08`. O driver valida estritamente o checksum e rejeita quadros corrompidos (`DBScarChecksumError`) ou truncados (`DBScarProtocolError`).
- **Registro pericial:** Cada transação gera um `EvidenceRecord` gravado em `evidence_logs/dbscar7_evidence_*.json`.
- **Status em tempo real:** `GET /api/platform/vci/status` e `GET /api/platform/devices`.

---

## 7. Protocolos Efetivamente Validados vs. Pendentes de Teste em Veículo

| Camada / Protocolo | Estado Atual | Evidência Real |
|---|---|---|
| USB CDC `03EB:2404` (`/dev/ttyACM0`, `115200 8N1`) | **Validado em Hardware Real** | `lsusb -v`, `udevadm`, `cli.py --handshake` |
| Enquadramento `55 AA` + Checksum XOR seed `0x08` | **Validado em Hardware Real** | `21 01`, `21 03`, `21 05` com `checksum_ok=True` |
| Identificação VCI (`21 01`, `21 03`, `21 05`) | **Validado em Hardware Real** | SN `988430843570`, FW `V20.61`, Modo `0x00` |
| Detecção Cold-Boot `67 04` | **Validado em Hardware Real** | `27 01 40 01` → `55 AA F8 F0 00 03 03 67 04 6B` |
| BLE Discovery & BlueZ `Bearer.LE1` | **Validado em Hardware Real** | `DC:0D:30:4E:5D:FE` (`RSSI -62`), GATT ausente sem 12V |
| K-Line 5-Baud Init (`60 09`), Matriz de Pinos (`60 1E`), Tensão (`40 01`) | **Validado em Campo Prévio (VW Multivan T5)** + Simulado | `memory.md` §46.2 (`EF 8F` / `08 08`) + `pytest` |
| ISO 15765-4 CAN (`62 2A`), OBD-II Mode `01`/`03`/`09` (`010C`, `03`, `0902`), Comparativo vs vLinker | **Implementado e Validado em Simulador; Pendente de Veículo Físico com Sessão 12V Ativa** | `server/tests/test_dbscar7_integration.py` (24/24 passando) |

---

## 8. Funções Intencionalmente Não Implementadas (Segurança)

Em conformidade estrita com as regras de segurança da missão:
- **Nenhuma operação de escrita em ECU:** `04` (Clear OBD DTC), `14` (Clear UDS DTC), `2E` (Write DID), `2F` (IO Control), `31` (Routine Control), `34/35/36/37` (Flash Download/Upload), `3B`, `3D` são **bloqueados** pelo `SafetyPolicyGuard` e pelo driver (`DBScarSafetyBlockedError` / HTTP `403`).
- **Nenhuma rotina de flash de firmware da VCI (`24 xx`)** — bloqueio permanente no driver.
- **Nenhum contorno de autenticação/licenciamento (`60 28`)** — bloqueio permanente no driver.

---

## 9. Limitações Identificadas

1. **Bloqueio de Sessão Cold-Boot (`21 01 -> 0x00` / `67 04`):** O firmware oficial `V20.61` do DBScar VII não libera opcodes de barramento `27 01` a frio sem autenticação de sessão em RAM pela pilha oficial Launch. Como não contornamos mecanismos de segurança/licenciamento, a operação em veículo requer o *warm-handoff* com 12V contínuo no OBD-II.
2. **BLE GATT dependente de 12V OBD-II:** Alimentado apenas por 5V USB, o rádio BLE conecta em nível `Bearer.LE1` mas expõe `UUIDs=[]`.
3. **Inspeção ADB do Tablet Samsung SM-X200 (`R9YT20J0Z9D`, Android 14 / API 34) concluída (somente leitura):**
   - Pacotes identificados: `com.cnlaunch.x431.xpro5` (`v8.00.223`, ABI `armeabi`), `com.cnlaunch.DiagBaseService` (`v1.00.024`) e `com.cnlaunch.x431pro.scanner.vin`.
   - Camada de transporte confirmada no app: permissões Bluetooth/BLE completas (`BLUETOOTH_CONNECT`/`SCAN`/`ADVERTISE`), `DiagnoseDeviceConnectManager`, `LaunchDeviceReceiver` e bibliotecas nativas de transporte `libserial_port.so`, `libSocket.so` e `libStdBusiness.so`, que despacham os quadros binários `55 AA F0 F8` gerados por `libCOMM_ABSTRACT_LAYER.so` / `libSTD.so`.
   - `persist.bluetooth.btsnooplogmode` está desligado no momento (pronto para futura captura HCI limpa quando o usuário estiver com o veículo, se desejar confirmar os bytes exatos de `60 1E <mode>` e `62 2A` em carro real).
4. **Validação de payload `62 2A` / `63 xx` (ISO 15765 CAN / PassThru) em veículo real:** A estrutura de chamada está integrada e coberta por testes simulados, mas exige captura/validação final em um veículo físico conectado (com sessão 12V ativa) para confirmar 100% os bytes de resposta da ECU e comparar com o Vgate vLinker MC+.

---

## 10. Evidências dos Testes Realizados

- **Log forense de handshake real em USB:** `evidence_logs/dbscar7_evidence_20261215_210939.json`
- **Suíte automatizada executada (`pytest`):**
  ```bash
  .venv/bin/pytest server/tests/test_dbscar7_integration.py server/tests/test_engineering_platform_v2.py -v
  ```
  Resultado verificado: **24 passed, 0 failed** (incluindo `test_real_dbscar7_usb_hardware_when_connected` contra `/dev/ttyACM0`).
- **Teste ponta-a-ponta da API FastAPI (`/api/platform/vci/*`):**
  - `GET /api/platform/vci/discover` → detectou `/dev/ttyACM0` (`0x03EB:0x2404`) e recomendou `dbscar7_usb`.
  - `POST /api/platform/vci/select` (`auto`) → selecionou `dbscar7_usb`.
  - `POST /api/platform/vci/connect` → executou handshake real (`SN 988430843570`, `FW V20.61`, `WorkMode 0x00`, `67 04` reportado com clareza).
  - `POST /api/platform/vci/disconnect` → liberou `/dev/ttyACM0` limpo.
