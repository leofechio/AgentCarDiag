package com.agentcardiag.bridge

import android.Manifest
import android.annotation.SuppressLint
import android.app.DownloadManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.PowerManager
import android.provider.Settings
import android.text.method.ScrollingMovementMethod
import android.view.View
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

class MainActivity : AppCompatActivity() {

    private lateinit var tvStatusSummary: TextView
    private lateinit var tvLogs: TextView
    private lateinit var etServerUrl: EditText
    private lateinit var etToken: EditText
    private lateinit var etBleMac: EditText
    private lateinit var etDeviceId: EditText
    private lateinit var etSessionId: EditText

    private lateinit var bridgeContainer: ScrollView
    private lateinit var chatContainer: LinearLayout
    private lateinit var webViewChat: WebView
    private lateinit var btnTabBridge: Button
    private lateinit var btnTabChat: Button

    private var filePathCallback: ValueCallback<Array<Uri>>? = null
    private var chatLoaded = false

    private val prefs by lazy { getSharedPreferences("agentcardiag_bridge_prefs", Context.MODE_PRIVATE) }
    private val logLines = ArrayDeque<String>()

    private val permLauncher = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { results ->
        val denied = results.filterValues { !it }.keys
        if (denied.isEmpty()) {
            appendLog("Todas as permissões BLE/Notificação concedidas.")
        } else {
            appendLog("Permissões negadas: ${denied.joinToString()}")
        }
    }

    private val fileChooserLauncher = registerForActivityResult(
        ActivityResultContracts.GetMultipleContents()
    ) { uris ->
        filePathCallback?.onReceiveValue(uris.toTypedArray())
        filePathCallback = null
    }

    private val statusReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            if (intent?.action != VlinkerBridgeService.ACTION_STATUS_UPDATE) return
            val ws = intent.getStringExtra(VlinkerBridgeService.EXTRA_WS_STATE) ?: "?"
            val ble = intent.getStringExtra(VlinkerBridgeService.EXTRA_BLE_STATE) ?: "?"
            tvStatusSummary.text = "WS: $ws | BLE: $ble"
            intent.getStringExtra(VlinkerBridgeService.EXTRA_LOG_LINE)?.let { appendLog(it) }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        tvStatusSummary = findViewById(R.id.tvStatusSummary)
        tvLogs = findViewById(R.id.tvLogs)
        tvLogs.movementMethod = ScrollingMovementMethod()
        etServerUrl = findViewById(R.id.etServerUrl)
        etToken = findViewById(R.id.etToken)
        etBleMac = findViewById(R.id.etBleMac)
        etDeviceId = findViewById(R.id.etDeviceId)
        etSessionId = findViewById(R.id.etSessionId)

        bridgeContainer = findViewById(R.id.bridgeContainer)
        chatContainer = findViewById(R.id.chatContainer)
        webViewChat = findViewById(R.id.webViewChat)
        btnTabBridge = findViewById(R.id.btnTabBridge)
        btnTabChat = findViewById(R.id.btnTabChat)

        loadSavedFields()
        setupWebView()

        btnTabBridge.setOnClickListener { showBridgeTab() }
        btnTabChat.setOnClickListener { showChatTab() }

        findViewById<Button>(R.id.btnChatReload).setOnClickListener {
            webViewChat.loadUrl("${httpBaseUrl()}/chat")
        }
        findViewById<Button>(R.id.btnOpenReports).setOnClickListener {
            val tok = etToken.text.toString().trim()
            val url = if (tok.isNotEmpty()) "${httpBaseUrl()}/api/remote/reports?token=$tok" else "${httpBaseUrl()}/api/remote/reports"
            webViewChat.loadUrl(url)
        }

        findViewById<Button>(R.id.btnPresetExternal).setOnClickListener {
            etServerUrl.setText("wss://diag.anality.me")
            saveFields()
        }

        findViewById<Button>(R.id.btnPresetLocal).setOnClickListener {
            etServerUrl.setText("ws://192.168.0.50:8000")
            saveFields()
        }

        findViewById<Button>(R.id.btnPermissions).setOnClickListener {
            requestAllPermissionsAndBattery()
        }

        findViewById<Button>(R.id.btnStart).setOnClickListener {
            saveFields()
            if (!hasBlePermissions()) {
                requestAllPermissionsAndBattery()
                return@setOnClickListener
            }
            val i = Intent(this, VlinkerBridgeService::class.java).apply {
                action = VlinkerBridgeService.ACTION_START
                putExtra(VlinkerBridgeService.EXTRA_SERVER_URL, etServerUrl.text.toString().trim())
                putExtra(VlinkerBridgeService.EXTRA_TOKEN, etToken.text.toString().trim())
                putExtra(VlinkerBridgeService.EXTRA_BLE_MAC, etBleMac.text.toString().trim())
                putExtra(VlinkerBridgeService.EXTRA_DEVICE_ID, etDeviceId.text.toString().trim())
                putExtra(VlinkerBridgeService.EXTRA_SESSION_ID, etSessionId.text.toString().trim())
            }
            ContextCompat.startForegroundService(this, i)
        }

        findViewById<Button>(R.id.btnStop).setOnClickListener {
            val i = Intent(this, VlinkerBridgeService::class.java).apply {
                action = VlinkerBridgeService.ACTION_STOP
            }
            startService(i)
        }
    }

    private fun httpBaseUrl(): String {
        return etServerUrl.text.toString().trim().trimEnd('/')
            .replace("wss://", "https://")
            .replace("ws://", "http://")
            .ifEmpty { "https://diag.anality.me" }
    }

    private fun showBridgeTab() {
        bridgeContainer.visibility = View.VISIBLE
        chatContainer.visibility = View.GONE
        btnTabBridge.backgroundTintList = ContextCompat.getColorStateList(this, android.R.color.holo_blue_light)
        btnTabChat.backgroundTintList = ContextCompat.getColorStateList(this, android.R.color.darker_gray)
    }

    private fun showChatTab() {
        saveFields()
        bridgeContainer.visibility = View.GONE
        chatContainer.visibility = View.VISIBLE
        btnTabChat.backgroundTintList = ContextCompat.getColorStateList(this, android.R.color.holo_blue_light)
        btnTabBridge.backgroundTintList = ContextCompat.getColorStateList(this, android.R.color.darker_gray)
        if (!chatLoaded) {
            chatLoaded = true
            webViewChat.loadUrl("${httpBaseUrl()}/chat")
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun setupWebView() {
        webViewChat.settings.javaScriptEnabled = true
        webViewChat.settings.domStorageEnabled = true
        webViewChat.settings.allowFileAccess = true

        webViewChat.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView?, url: String?): Boolean {
                if (url != null && url.lowercase(Locale.ROOT).endsWith(".pdf")) {
                    downloadOrOpenPdf(url)
                    return true
                }
                return false
            }
        }

        webViewChat.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(
                webView: WebView?,
                filePathCallback: ValueCallback<Array<Uri>>?,
                fileChooserParams: FileChooserParams?
            ): Boolean {
                this@MainActivity.filePathCallback?.onReceiveValue(null)
                this@MainActivity.filePathCallback = filePathCallback
                fileChooserLauncher.launch("image/*")
                return true
            }
        }

        webViewChat.setDownloadListener { url, _, _, mimeType, _ ->
            if (mimeType == "application/pdf" || url.lowercase(Locale.ROOT).contains(".pdf")) {
                downloadOrOpenPdf(url)
            }
        }
    }

    private fun downloadOrOpenPdf(url: String) {
        try {
            val req = DownloadManager.Request(Uri.parse(url))
                .setTitle("Laudo AgentCarDiag.pdf")
                .setDescription("Baixando informe pericial em PDF")
                .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                .setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, "AgentCarDiag_Laudo_${System.currentTimeMillis()}.pdf")
            val dm = getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
            dm.enqueue(req)
            Toast.makeText(this, "Baixando PDF para Downloads...", Toast.LENGTH_SHORT).show()
        } catch (e: Exception) {
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
        }
    }

    override fun onStart() {
        super.onStart()
        val filter = IntentFilter(VlinkerBridgeService.ACTION_STATUS_UPDATE)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            registerReceiver(statusReceiver, filter, Context.RECEIVER_NOT_EXPORTED)
        } else {
            @Suppress("DEPRECATION")
            registerReceiver(statusReceiver, filter)
        }
    }

    override fun onStop() {
        super.onStop()
        try {
            unregisterReceiver(statusReceiver)
        } catch (_: Exception) {
        }
    }

    private fun loadSavedFields() {
        val saved = prefs.getString("server_url", "") ?: ""
        val effectiveUrl = if (saved.isEmpty() || saved == "ws://192.168.1.100:8000" || saved == "ws://127.0.0.1:8000") {
            "wss://diag.anality.me"
        } else {
            saved
        }
        etServerUrl.setText(effectiveUrl)
        etToken.setText(prefs.getString("token", ""))
        etBleMac.setText(prefs.getString("ble_mac", "C0:25:E8:5A:95:ED"))
        etDeviceId.setText(prefs.getString("device_id", "default_vlinker"))
        etSessionId.setText(prefs.getString("session_id", ""))
    }

    private fun saveFields() {
        prefs.edit()
            .putString("server_url", etServerUrl.text.toString().trim())
            .putString("token", etToken.text.toString().trim())
            .putString("ble_mac", etBleMac.text.toString().trim())
            .putString("device_id", etDeviceId.text.toString().trim())
            .putString("session_id", etSessionId.text.toString().trim())
            .apply()
    }

    private fun requiredPermissions(): Array<String> {
        val list = mutableListOf<String>()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            list.add(Manifest.permission.BLUETOOTH_SCAN)
            list.add(Manifest.permission.BLUETOOTH_CONNECT)
        } else {
            list.add(Manifest.permission.ACCESS_FINE_LOCATION)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            list.add(Manifest.permission.POST_NOTIFICATIONS)
        }
        return list.toTypedArray()
    }

    private fun hasBlePermissions(): Boolean {
        return requiredPermissions().all {
            ContextCompat.checkSelfPermission(this, it) == PackageManager.PERMISSION_GRANTED
        }
    }

    @SuppressLint("BatteryLife")
    private fun requestAllPermissionsAndBattery() {
        val missing = requiredPermissions().filter {
            ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED
        }
        if (missing.isNotEmpty()) {
            permLauncher.launch(missing.toTypedArray())
        }
        val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
        if (!pm.isIgnoringBatteryOptimizations(packageName)) {
            try {
                val intent = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS).apply {
                    data = Uri.parse("package:$packageName")
                }
                startActivity(intent)
            } catch (_: Exception) {
            }
        }
    }

    private fun appendLog(line: String) {
        val ts = SimpleDateFormat("HH:mm:ss", Locale.getDefault()).format(Date())
        logLines.addLast("[$ts] $line")
        while (logLines.size > 120) logLines.removeFirst()
        tvLogs.text = logLines.joinToString("\n")
    }
}
