package com.agentcardiag.bridge

import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothGatt
import android.bluetooth.BluetoothGattCallback
import android.bluetooth.BluetoothGattCharacteristic
import android.bluetooth.BluetoothGattDescriptor
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothProfile
import android.bluetooth.le.ScanCallback
import android.bluetooth.le.ScanResult
import android.bluetooth.le.ScanSettings
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import androidx.core.app.NotificationCompat
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.net.URLEncoder
import java.util.UUID
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

class VlinkerBridgeService : Service() {

    companion object {
        const val ACTION_START = "com.agentcardiag.bridge.START"
        const val ACTION_STOP = "com.agentcardiag.bridge.STOP"
        const val ACTION_STATUS_UPDATE = "com.agentcardiag.bridge.STATUS_UPDATE"

        const val EXTRA_SERVER_URL = "server_url"
        const val EXTRA_TOKEN = "token"
        const val EXTRA_BLE_MAC = "ble_mac"
        const val EXTRA_DEVICE_ID = "device_id"
        const val EXTRA_SESSION_ID = "session_id"

        const val EXTRA_WS_STATE = "ws_state"
        const val EXTRA_BLE_STATE = "ble_state"
        const val EXTRA_LOG_LINE = "log_line"

        private const val CHANNEL_ID = "vlinker_bridge_channel"
        private const val NOTIF_ID = 1001

        private val SERVICE_UUID = UUID.fromString("000018f0-0000-1000-8000-00805f9b34fb")
        private val RX_NOTIFY_UUID = UUID.fromString("00002af0-0000-1000-8000-00805f9b34fb")
        private val TX_WRITE_UUID = UUID.fromString("00002af1-0000-1000-8000-00805f9b34fb")
        private val CCCD_UUID = UUID.fromString("00002902-0000-1000-8000-00805f9b34fb")
    }

    private val mainHandler = Handler(Looper.getMainLooper())
    private val isStopping = AtomicBoolean(false)

    private var serverUrl: String = ""
    private var authToken: String = ""
    private var bleMac: String = "C0:25:E8:5A:95:ED"
    private var deviceId: String = "default_vlinker"
    private var sessionId: String = ""

    private var wsState: String = "Desconectado"
    private var bleState: String = "disconnected"
    private var pendingRecoveryNonce: String? = null
    private var blePromptConfirmedSinceDrop: Boolean = false

    private var wakeLock: PowerManager.WakeLock? = null
    private val httpClient = OkHttpClient.Builder()
        .pingInterval(15, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()

    private var webSocket: WebSocket? = null
    private var wsReconnectDelayMs: Long = 2000L

    private var bluetoothGatt: BluetoothGatt? = null
    private var txCharacteristic: BluetoothGattCharacteristic? = null
    private var rxCharacteristic: BluetoothGattCharacteristic? = null

    private val rxBuffer = ByteArrayOutputStream()
    private val cmdLock = Any()
    private var activeReqId: String? = null
    private var activeCmdStartMs: Long = 0L
    private var activeTimeoutRunnable: Runnable? = null

    private val heartbeatRunnable = object : Runnable {
        override fun run() {
            if (!isStopping.get()) {
                webSocket?.send(JSONObject().put("type", "ping").toString())
                mainHandler.postDelayed(this, 10_000L)
            }
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        createNotificationChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopBridge()
            return START_NOT_STICKY
        }

        serverUrl = intent?.getStringExtra(EXTRA_SERVER_URL)?.trim().orEmpty()
        authToken = intent?.getStringExtra(EXTRA_TOKEN)?.trim().orEmpty()
        bleMac = intent?.getStringExtra(EXTRA_BLE_MAC)?.trim()?.uppercase().orEmpty().ifEmpty { "C0:25:E8:5A:95:ED" }
        deviceId = intent?.getStringExtra(EXTRA_DEVICE_ID)?.trim().orEmpty().ifEmpty { "default_vlinker" }
        sessionId = intent?.getStringExtra(EXTRA_SESSION_ID)?.trim().orEmpty()

        isStopping.set(false)
        startForegroundCompat("Conectando ao vLinker ($bleMac)...")
        acquireWakeLock()

        emitLog("Iniciando ponte: device_id=$deviceId mac=$bleMac")
        connectBle()
        connectWebSocket()
        mainHandler.removeCallbacks(heartbeatRunnable)
        mainHandler.postDelayed(heartbeatRunnable, 10_000L)

        return START_STICKY
    }

    override fun onDestroy() {
        stopBridge()
        super.onDestroy()
    }

    private fun startForegroundCompat(text: String) {
        val notif = buildNotification(text)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(NOTIF_ID, notif, ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE)
        } else {
            startForeground(NOTIF_ID, notif)
        }
    }

    private fun buildNotification(text: String): Notification {
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("AgentCarDiag Bridge")
            .setContentText(text)
            .setSmallIcon(android.R.drawable.stat_sys_data_bluetooth)
            .setOngoing(true)
            .build()
    }

    private fun updateNotification(text: String) {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.notify(NOTIF_ID, buildNotification(text))
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val ch = NotificationChannel(
                CHANNEL_ID,
                "AgentCarDiag vLinker Bridge",
                NotificationManager.IMPORTANCE_LOW
            )
            val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            nm.createNotificationChannel(ch)
        }
    }

    private fun acquireWakeLock() {
        if (wakeLock == null) {
            val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
            wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "AgentCarDiag::VlinkerBridgeWakeLock")
            wakeLock?.setReferenceCounted(false)
            wakeLock?.acquire(60 * 60 * 1000L)
        }
    }

    private fun releaseWakeLock() {
        try {
            if (wakeLock?.isHeld == true) wakeLock?.release()
        } catch (_: Exception) {
        }
        wakeLock = null
    }

    @SuppressLint("MissingPermission")
    private fun stopBridge() {
        if (!isStopping.compareAndSet(false, true)) return
        mainHandler.removeCallbacksAndMessages(null)
        try {
            webSocket?.close(1000, "Stopped by user")
        } catch (_: Exception) {
        }
        webSocket = null
        try {
            bluetoothGatt?.disconnect()
            bluetoothGatt?.close()
        } catch (_: Exception) {
        }
        bluetoothGatt = null
        txCharacteristic = null
        rxCharacteristic = null
        bleState = "disconnected"
        wsState = "Desconectado"
        emitLog("Ponte encerrada.")
        releaseWakeLock()
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    // -------------------------------------------------------------------------
    // WebSocket Client (/ws/vlinker-phone)
    // -------------------------------------------------------------------------
    private fun buildWsUrl(): String {
        val base = serverUrl.trimEnd('/')
            .replace("https://", "wss://")
            .replace("http://", "ws://")
        val encDev = URLEncoder.encode(deviceId, "UTF-8")
        val encSess = URLEncoder.encode(sessionId, "UTF-8")
        val sb = StringBuilder("$base/ws/vlinker-phone?device_id=$encDev")
        if (sessionId.isNotEmpty()) sb.append("&session_id=$encSess")
        if (authToken.isNotEmpty()) sb.append("&token=${URLEncoder.encode(authToken, "UTF-8")}")
        return sb.toString()
    }

    private fun connectWebSocket() {
        if (isStopping.get() || serverUrl.isEmpty()) return
        val fullUrl = buildWsUrl()
        wsState = "Conectando..."
        emitStatusOnly()

        val reqBuilder = Request.Builder().url(fullUrl)
        if (authToken.isNotEmpty()) {
            reqBuilder.addHeader("x-device-token", authToken)
        }

        webSocket = httpClient.newWebSocket(reqBuilder.build(), object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                wsReconnectDelayMs = 2000L
                wsState = "Conectado"
                emitLog("WebSocket conectado ao PC.")
                sendBleStatusToServer(recovered = false)
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                handleServerMessage(text)
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                wsState = "Fechando ($code)"
                emitLog("WebSocket fechando: $code $reason")
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                wsState = "Desconectado ($code)"
                scheduleWsReconnect()
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                wsState = "Erro WS"
                emitLog("Falha WS: ${t.message} (BLE mantido: $bleState)")
                scheduleWsReconnect()
            }
        })
    }

    private fun scheduleWsReconnect() {
        if (isStopping.get()) return
        emitStatusOnly()
        val delay = wsReconnectDelayMs
        wsReconnectDelayMs = (wsReconnectDelayMs * 2).coerceAtMost(15_000L)
        mainHandler.postDelayed({ connectWebSocket() }, delay)
    }

    private fun handleServerMessage(text: String) {
        val msg = try {
            JSONObject(text)
        } catch (_: Exception) {
            return
        }
        when (msg.optString("type")) {
            "bridge_ack" -> {
                val needsRec = msg.optBoolean("needs_recovery", false)
                val nonce = msg.optString("recovery_nonce", "").ifEmpty { null }
                pendingRecoveryNonce = if (needsRec) nonce else null
                if (needsRec && nonce != null) {
                    val canConfirmNow = synchronized(cmdLock) { activeReqId == null } &&
                        (bleState == "ready" || bleState == "idle")
                    if (canConfirmNow || blePromptConfirmedSinceDrop) {
                        blePromptConfirmedSinceDrop = false
                        sendBleStatusToServer(recovered = true, recoveryNonce = nonce)
                    } else {
                        emitLog("Aguardando prompt '>' do BLE para confirmar recuperação...")
                    }
                } else {
                    sendBleStatusToServer(recovered = false)
                }
            }
            "cmd" -> {
                val reqId = msg.optString("req_id")
                val cmdText = msg.optString("cmd")
                val timeoutMs = msg.optLong("timeout_ms", 5500L)
                if (reqId.isNotEmpty() && cmdText.isNotEmpty()) {
                    executeBleCommand(reqId, cmdText, timeoutMs)
                }
            }
            "pong" -> Unit
            "error" -> {
                emitLog("Erro do servidor: ${msg.optString("error")} ${msg.optString("detail")}")
            }
        }
    }

    private fun sendBleStatusToServer(recovered: Boolean, recoveryNonce: String? = null) {
        val obj = JSONObject()
            .put("type", "ble_status")
            .put("ble_state", bleState)
        if (recovered) {
            obj.put("recovered", true)
            obj.put("ble_prompt_confirmed", true)
            if (!recoveryNonce.isNullOrEmpty()) {
                obj.put("recovery_nonce", recoveryNonce)
            }
        }
        webSocket?.send(obj.toString())
    }

    // -------------------------------------------------------------------------
    // BLE GATT Client (Vgate vLinker MC+ 18f0 / 2af0 / 2af1)
    // -------------------------------------------------------------------------
    @SuppressLint("MissingPermission")
    private fun connectBle() {
        val bm = getSystemService(Context.BLUETOOTH_SERVICE) as BluetoothManager
        val adapter: BluetoothAdapter? = bm.adapter
        if (adapter == null || !adapter.isEnabled) {
            bleState = "error"
            emitLog("Bluetooth desligado ou indisponível.")
            return
        }

        bleState = "connecting"
        val scanner = adapter.bluetoothLeScanner
        if (scanner == null) {
            connectDirectGatt(adapter)
            return
        }

        emitLog("Buscando vLinker BLE ($bleMac)...")
        var connectedStarted = false
        val scanCb = object : ScanCallback() {
            override fun onScanResult(callbackType: Int, result: ScanResult) {
                val addr = result.device.address?.uppercase().orEmpty()
                val name = result.device.name.orEmpty()
                if (!connectedStarted && (addr == bleMac || name.contains("vLinker", ignoreCase = true))) {
                    connectedStarted = true
                    try {
                        scanner.stopScan(this)
                    } catch (_: Exception) {
                    }
                    emitLog("Encontrado $addr ($name). Abrindo GATT...")
                    bluetoothGatt = result.device.connectGatt(this@VlinkerBridgeService, false, gattCallback, BluetoothDevice.TRANSPORT_LE)
                }
            }

            override fun onScanFailed(errorCode: Int) {
                if (!connectedStarted) {
                    connectedStarted = true
                    emitLog("Scan BLE falhou ($errorCode), tentando conexão direta...")
                    connectDirectGatt(adapter)
                }
            }
        }

        val settings = ScanSettings.Builder()
            .setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY)
            .build()
        scanner.startScan(null, settings, scanCb)

        mainHandler.postDelayed({
            if (!connectedStarted && !isStopping.get()) {
                connectedStarted = true
                try {
                    scanner.stopScan(scanCb)
                } catch (_: Exception) {
                }
                emitLog("Scan sem resposta direta; tentando MAC $bleMac...")
                connectDirectGatt(adapter)
            }
        }, 4500L)
    }

    @SuppressLint("MissingPermission")
    private fun connectDirectGatt(adapter: BluetoothAdapter) {
        val device: BluetoothDevice = try {
            adapter.getRemoteDevice(bleMac)
        } catch (e: Exception) {
            bleState = "error"
            emitLog("MAC BLE inválido ($bleMac): ${e.message}")
            return
        }
        emitLog("Conectando BLE GATT direto em $bleMac...")
        bluetoothGatt = device.connectGatt(this, false, gattCallback, BluetoothDevice.TRANSPORT_LE)
    }

    private val gattCallback = object : BluetoothGattCallback() {
        @SuppressLint("MissingPermission")
        override fun onConnectionStateChange(gatt: BluetoothGatt, status: Int, newState: Int) {
            if (newState == BluetoothProfile.STATE_CONNECTED) {
                emitLog("BLE conectado. Solicitando MTU 247 e descobrindo serviços...")
                gatt.requestMtu(247)
                gatt.discoverServices()
            } else if (newState == BluetoothProfile.STATE_DISCONNECTED) {
                bleState = "disconnected"
                txCharacteristic = null
                rxCharacteristic = null
                emitLog("BLE desconectado (status=$status).")
                updateNotification("BLE desconectado | WS: $wsState")
                sendBleStatusToServer(recovered = false)
                if (!isStopping.get()) {
                    mainHandler.postDelayed({
                        try {
                            gatt.close()
                        } catch (_: Exception) {
                        }
                        connectBle()
                    }, 3000L)
                }
            }
        }

        @SuppressLint("MissingPermission")
        override fun onServicesDiscovered(gatt: BluetoothGatt, status: Int) {
            if (status != BluetoothGatt.GATT_SUCCESS) {
                bleState = "error"
                emitLog("Falha ao descobrir serviços GATT: $status")
                return
            }
            val svc = gatt.getService(SERVICE_UUID)
            if (svc == null) {
                bleState = "error"
                emitLog("Serviço GATT 000018f0 não encontrado no dispositivo.")
                return
            }
            txCharacteristic = svc.getCharacteristic(TX_WRITE_UUID)
            rxCharacteristic = svc.getCharacteristic(RX_NOTIFY_UUID)
            val rx = rxCharacteristic
            if (txCharacteristic == null || rx == null) {
                bleState = "error"
                emitLog("Características 2af0/2af1 ausentes.")
                return
            }

            gatt.setCharacteristicNotification(rx, true)
            val cccd = rx.getDescriptor(CCCD_UUID)
            if (cccd != null) {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    gatt.writeDescriptor(cccd, BluetoothGattDescriptor.ENABLE_NOTIFICATION_VALUE)
                } else {
                    @Suppress("DEPRECATION")
                    cccd.value = BluetoothGattDescriptor.ENABLE_NOTIFICATION_VALUE
                    @Suppress("DEPRECATION")
                    gatt.writeDescriptor(cccd)
                }
            } else {
                bleState = "ready"
                updateNotification("vLinker BLE Pronto | WS: $wsState")
                sendBleStatusToServer(recovered = false)
            }
        }

        override fun onDescriptorWrite(gatt: BluetoothGatt, descriptor: BluetoothGattDescriptor, status: Int) {
            if (status == BluetoothGatt.GATT_SUCCESS) {
                bleState = "ready"
                emitLog("vLinker BLE pronto (notificações 2af0 ativas).")
                updateNotification("vLinker BLE Pronto | WS: $wsState")
                sendBleStatusToServer(recovered = false)
            } else {
                bleState = "error"
                emitLog("Erro ao ativar notificações CCCD: $status")
            }
        }

        @Deprecated("Deprecated in API 33")
        override fun onCharacteristicChanged(gatt: BluetoothGatt, characteristic: BluetoothGattCharacteristic) {
            @Suppress("DEPRECATION")
            val data = characteristic.value ?: return
            handleBleRxChunk(data)
        }

        override fun onCharacteristicChanged(
            gatt: BluetoothGatt,
            characteristic: BluetoothGattCharacteristic,
            value: ByteArray
        ) {
            handleBleRxChunk(value)
        }
    }

    @SuppressLint("MissingPermission")
    private fun executeBleCommand(reqId: String, cmdText: String, timeoutMs: Long) {
        val gatt = bluetoothGatt
        val tx = txCharacteristic
        if (gatt == null || tx == null || (bleState != "ready" && bleState != "idle")) {
            val errObj = JSONObject()
                .put("type", "cmd_result")
                .put("req_id", reqId)
                .put("raw", "")
                .put("ble_ms", 0.0)
                .put("error", "BLE_NOT_READY:$bleState")
            webSocket?.send(errObj.toString())
            return
        }

        synchronized(cmdLock) {
            rxBuffer.reset()
            activeReqId = reqId
            activeCmdStartMs = SystemClock.elapsedRealtime()
            activeTimeoutRunnable?.let { mainHandler.removeCallbacks(it) }

            val timeoutRun = Runnable {
                synchronized(cmdLock) {
                    if (activeReqId == reqId) {
                        val partial = rxBuffer.toString(Charsets.US_ASCII.name())
                        activeReqId = null
                        val res = JSONObject()
                            .put("type", "cmd_result")
                            .put("req_id", reqId)
                            .put("raw", partial)
                            .put("ble_ms", timeoutMs.toDouble())
                            .put("error", "TIMEOUT")
                        webSocket?.send(res.toString())
                        emitLog("Timeout BLE em [$cmdText]")
                    }
                }
            }
            activeTimeoutRunnable = timeoutRun
            mainHandler.postDelayed(timeoutRun, timeoutMs)
        }

        val payload = (cmdText.trim() + "\r").toByteArray(Charsets.US_ASCII)
        val writeType = if ((tx.properties and BluetoothGattCharacteristic.PROPERTY_WRITE_NO_RESPONSE) != 0) {
            BluetoothGattCharacteristic.WRITE_TYPE_NO_RESPONSE
        } else {
            BluetoothGattCharacteristic.WRITE_TYPE_DEFAULT
        }

        val ok = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            gatt.writeCharacteristic(tx, payload, writeType) == BluetoothGatt.GATT_SUCCESS || true
        } else {
            @Suppress("DEPRECATION")
            tx.writeType = writeType
            @Suppress("DEPRECATION")
            tx.value = payload
            @Suppress("DEPRECATION")
            gatt.writeCharacteristic(tx)
        }
        emitLog("TX [$cmdText] (ok=$ok)")
    }

    private fun handleBleRxChunk(data: ByteArray) {
        synchronized(cmdLock) {
            rxBuffer.write(data)
            val currentBytes = rxBuffer.toByteArray()
            if (currentBytes.contains('>'.code.toByte())) {
                val rawStr = String(currentBytes, Charsets.US_ASCII)
                val elapsedMs = (SystemClock.elapsedRealtime() - activeCmdStartMs).toDouble()
                val reqId = activeReqId
                activeTimeoutRunnable?.let { mainHandler.removeCallbacks(it) }
                activeTimeoutRunnable = null
                activeReqId = null
                rxBuffer.reset()
                bleState = "idle"

                if (reqId != null) {
                    val res = JSONObject()
                        .put("type", "cmd_result")
                        .put("req_id", reqId)
                        .put("raw", rawStr)
                        .put("ble_ms", elapsedMs)
                        .put("error", JSONObject.NULL)
                        .put("ble_idle", true)
                        .put("ble_prompt_confirmed", true)
                    val sent = webSocket?.send(res.toString()) == true
                    if (!sent) {
                        blePromptConfirmedSinceDrop = true
                        emitLog("BLE concluiu '>' com WS caído (req=$reqId); pronto para recuperação.")
                    } else {
                        emitLog("RX OK (${elapsedMs.toInt()} ms): ${rawStr.replace("\r", " ").take(48)}")
                    }
                }
                pendingRecoveryNonce?.let { nonce ->
                    pendingRecoveryNonce = null
                    blePromptConfirmedSinceDrop = false
                    sendBleStatusToServer(recovered = true, recoveryNonce = nonce)
                }
            }
        }
    }

    private fun emitStatusOnly() {
        val intent = Intent(ACTION_STATUS_UPDATE)
            .setPackage(packageName)
            .putExtra(EXTRA_WS_STATE, wsState)
            .putExtra(EXTRA_BLE_STATE, bleState)
        sendBroadcast(intent)
    }

    private fun emitLog(line: String) {
        val intent = Intent(ACTION_STATUS_UPDATE)
            .setPackage(packageName)
            .putExtra(EXTRA_WS_STATE, wsState)
            .putExtra(EXTRA_BLE_STATE, bleState)
            .putExtra(EXTRA_LOG_LINE, line)
        sendBroadcast(intent)
    }
}
