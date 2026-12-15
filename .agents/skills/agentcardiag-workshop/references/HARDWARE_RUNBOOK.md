# Hardware Runbook — Oficina AgentCarDiag

Guia operacional direto para os 4 hardwares integrados no AgentCarDiag.

---

## 1. LAUNCH DBScar VII (`VID 03EB:2404` / BLE `DC:0D:30:4E:5D:FE`)

- **Identidade verificada:** SN `988430843570` | Chip ID `59384b323230383134343038` | FW `V20.61` (Boot `V1.22.004`, App `V02.24`, HW `V03.00`).
- **USB CDC Linux/Windows:** Driver nativo `cdc_acm` (`/dev/ttyACM0` @ `115200 8N1`). Funciona para `21 01`/`21 03`/`21 05` mesmo só com 5V USB.
- **BLE ISSC UART:** Service `49535343-fe7d-4ae5-8fa9-9fafd205e455` (Notify `...49616`, Write `...29bb3`). **Exige 12V no Pino 16 OBD-II** para expor o perfil GATT. Driver já inclui correção Linux BlueZ `org.bluez.Bearer.LE1`.
- **Cold-Boot (`21 01 -> 0x00` / `67 04`):** Em FW `V20.61`, plugar na tomada OBD-II 12V, abrir sessão breve pelo app oficial Launch no tablet, desconectar o Bluetooth do tablet **sem desplugar do 12V** e assumir pelo notebook.
- **Matriz Interna do Multiplexador (`27 01 | 60 1E <mode> <count> <io_ids...>`):**
  - Pino 1→`0x04` | Pino 2→`0x0B` | Pino 3→`0x05` | Pino 4→`0x09` | Pino 6→`0x01` | Pino 7→`0x02` | Pino 8→`0x03` | Pino 9→`0x0C` | Pino 10→`0x06` | Pino 11→`0x08` | Pino 12→`0x07` | Pino 13→`0x0A` | Pino 14→`0x0D`.
- **Guia detalhado:** [docs/DBSCAR7_INTEGRATION_GUIDE.md](../../../../docs/DBSCAR7_INTEGRATION_GUIDE.md).

---

## 2. Vgate vLinker MC+ (Bluetooth LE `vLinker MC-IOS`)

- **GATT UUIDs:** Service `000018f0-...`, Notify `00002af0-...`, Write `00002af1-...` (MAC configurado em `vlinker_bluetooth_config.json`).
- **Protocolos nativos:** CAN 11/29-bit (`ATSP 6/7/8/9`), SW-CAN Pino 1, MS-CAN Pinos 3/11, ISO 9141-2 (`ATSP3`), KWP2000 5-Baud (`ATSP4`) e KWP2000 Fast (`ATSP5`).
- **Limite físico K-Line:** Transceiver K-Line conectado **exclusivamente no Pino 7** (com pulso L-Line no Pino 15). Para K-Line nos pinos `1, 3, 8, 9, 11, 12, 13`, usar o **DBScar VII** ou cabo adaptador físico.
- **Comandos principais:**
  - Handshake cirúrgico: `.venv/bin/python vlinker_diag.py --handshake`
  - Teste isolado CAN / K-Line: `--test-can` ou `--test-kline --kline-addr 10 --kline-pin 7`
  - Varredura multi-módulos: `.venv/bin/python full_vehicle_scan.py --profile vag_porsche | mercedes_w910 | ford | renault_psa | vag_b6_kline | bmw_e46_kline`

---

## 3. Osciloscópio Automotivo Hantek 1008C (`USB 0783:5725` / 8 Canais)

- **Modo Ao Vivo no Chat (Padrão):**
  ```bash
  .venv/bin/python hantek_tools/hantek_live_server.py --port 8766 --ch 1 2
  ```
  - Endpoint ao vivo: `http://127.0.0.1:8766/live`
  - Mini-tela guiada inline: `hantek_tools/hantek_widget_gen.py --out-html ... --probe-guide "..." --expected "..."`
- **Modo `Scope.exe` (Windows quando solicitado pelo técnico):** Encerrar `hantek_live_server.py` para liberar a porta USB e analisar prints normalmente.
- **Permissão Linux:** `/etc/udev/rules.d/99-hantek1008.rules` (`MODE="0666"` para `0783:5725`).

---

## 4. ESP32-S3 AgentCar Scanner & Osciloscópio (`s2001` / `o2001`)

- **Transporte:** WebSocket `/ws/esp32` no servidor FastAPI (`server/app/main.py`) ou USB CDC `/dev/ttyACM*`.
- **Hardware embarcado:** CAN TWAI (`SN65HVD230`, GPIO 4/5), K-Line (`L9637D`, GPIO 16/17), MUX CD4051 (`GPIO 18/19/21/22`).
- **Seleção unificada na API:** `POST /api/platform/vci/select` com `{"adapter_id": "auto" | "dbscar7_usb" | "dbscar7_ble" | "vlinker_ble" | "esp32_scanner"}`.
