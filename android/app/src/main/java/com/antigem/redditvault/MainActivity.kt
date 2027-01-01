package com.antigem.redditvault

import android.Manifest
import android.annotation.SuppressLint
import android.app.DatePickerDialog
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.TimePickerDialog
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.provider.Settings
import android.util.Base64
import android.webkit.ConsoleMessage
import android.webkit.JavascriptInterface
import android.webkit.MimeTypeMap
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.EditText
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.core.view.WindowCompat
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayInputStream
import java.io.File
import java.io.FileInputStream
import java.net.URLDecoder
import java.util.Calendar
import java.util.concurrent.Executors

class MainActivity : AppCompatActivity() {

    private lateinit var webView: WebView
    private val ioPool = Executors.newCachedThreadPool()
    private val prefs by lazy { getSharedPreferences("redvault_kv", Context.MODE_PRIVATE) }
    private var pendingPickCallbackId: String? = null
    private var pendingShareText: String? = null

    private val pickFileLauncher = registerForActivityResult(ActivityResultContracts.GetContent()) { uri: Uri? ->
        val cbId = pendingPickCallbackId ?: return@registerForActivityResult
        pendingPickCallbackId = null
        if (uri == null) {
            resolveJs(cbId, "[]")
            return@registerForActivityResult
        }
        ioPool.execute {
            try {
                val dest = File(cacheDir, "picked_${System.currentTimeMillis()}.txt")
                contentResolver.openInputStream(uri)?.use { input ->
                    dest.outputStream().use { output -> input.copyTo(output) }
                }
                val arr = JSONArray().put(
                    JSONObject().put("name", dest.name).put("path", dest.absolutePath)
                )
                runOnUiThread { resolveJs(cbId, arr.toString()) }
            } catch (e: Throwable) {
                runOnUiThread { rejectJs(cbId, e.message ?: "File pick failed") }
            }
        }
    }

    private val notifPermLauncher = registerForActivityResult(ActivityResultContracts.RequestPermission()) { _ ->
        emitEvent("permission", "{}")
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        createNotificationChannel()
        pendingShareText = extractShareText(intent)

        webView = WebView(this)
        setContentView(webView)
        applySystemThemeBars()

        val ws: WebSettings = webView.settings
        ws.javaScriptEnabled = true
        ws.domStorageEnabled = true
        ws.allowFileAccess = false
        ws.allowContentAccess = false
        ws.mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
        ws.mediaPlaybackRequiresUserGesture = false

        webView.addJavascriptInterface(NativeBridge(), "RedVaultNative")
        webView.webChromeClient = object : WebChromeClient() {
            override fun onConsoleMessage(msg: ConsoleMessage): Boolean {
                return super.onConsoleMessage(msg)
            }
        }
        webView.webViewClient = object : WebViewClient() {
            override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse? {
                val uri = request.url
                if (uri.host != "appassets.androidplatform.net") return null
                val rawPath = uri.path ?: "/"

                if (rawPath == "/_antigem/ui.css") {
                    return assetResponse("text/css", "_antigem/ui.css")
                }
                if (rawPath == "/_antigem/sdk.js") {
                    return assetResponse("application/javascript", "_antigem/sdk.js")
                }
                if (rawPath == "/_ag_fs") {
                    val filePath = uri.getQueryParameter("path") ?: return notFound()
                    return serveLocalFile(filePath, request.requestHeaders["Range"])
                }

                val rel = rawPath.removePrefix("/").ifEmpty { "index.html" }
                if (rel == "index.html") {
                    return try {
                        val rawHtml = assets.open("www/index.html").bufferedReader().use { it.readText() }
                        val dark = isDarkTheme()
                        val themeAttr = if (dark) "dark" else "light"
                        val patched = rawHtml
                            .replace("<html lang=\"en\">", "<html lang=\"en\" data-theme=\"$themeAttr\">")
                            .replace(
                                "<head>",
                                "<head><meta name=\"viewport\" content=\"width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover\"><script src=\"/_antigem/sdk.js\"></script>"
                            )
                        WebResourceResponse("text/html", "utf-8", ByteArrayInputStream(patched.toByteArray(Charsets.UTF_8)))
                    } catch (_: Throwable) {
                        notFound()
                    }
                }
                return assetResponse(guessMime(rel), "www/$rel")
            }

            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val u = request.url
                if (u.host == "appassets.androidplatform.net") return false
                try {
                    startActivity(Intent(Intent.ACTION_VIEW, u))
                } catch (_: Throwable) {}
                return true
            }
        }

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                webView.evaluateJavascript("window.__rvHandleBack ? window.__rvHandleBack() : false") { res ->
                    if (res != "true") {
                        isEnabled = false
                        onBackPressedDispatcher.onBackPressed()
                        isEnabled = true
                    }
                }
            }
        })

        webView.loadUrl("https://appassets.androidplatform.net/index.html")
        ioPool.execute { RuntimeSetup.ensureInitialized(this) }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        val txt = extractShareText(intent)
        if (!txt.isNullOrBlank()) {
            pendingShareText = txt
            val json = JSONObject().put("text", txt).toString()
            emitEvent("intent", json)
        }
    }

    override fun onResume() {
        super.onResume()
        emitEvent("resume", "{}")
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        applySystemThemeBars()
        val dark = isDarkTheme()
        webView.evaluateJavascript(
            "document.documentElement.setAttribute('data-theme','${if (dark) "dark" else "light"}')",
            null
        )
        emitEvent("theme", JSONObject().put("dark", dark).toString())
    }

    private fun extractShareText(intent: Intent?): String? {
        if (intent?.action == Intent.ACTION_SEND && intent.type == "text/plain") {
            return intent.getStringExtra(Intent.EXTRA_TEXT)
        }
        return null
    }

    private fun isDarkTheme(): Boolean {
        val mode = resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK
        return mode == Configuration.UI_MODE_NIGHT_YES
    }

    private fun applySystemThemeBars() {
        val dark = isDarkTheme()
        val bg = if (dark) Color.parseColor("#141218") else Color.parseColor("#FEF7FF")
        window.statusBarColor = bg
        window.navigationBarColor = bg
        val ctrl = WindowCompat.getInsetsController(window, window.decorView)
        ctrl.isAppearanceLightStatusBars = !dark
        ctrl.isAppearanceLightNavigationBars = !dark
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val ch = NotificationChannel("redvault_jobs", "RedVault Jobs", NotificationManager.IMPORTANCE_DEFAULT)
            (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager).createNotificationChannel(ch)
        }
    }

    private fun hasStorageAccess(): Boolean {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            Environment.isExternalStorageManager()
        } else {
            ContextCompat.checkSelfPermission(this, Manifest.permission.WRITE_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED
        }
    }

    private fun assetResponse(mime: String, assetPath: String): WebResourceResponse {
        return try {
            val stream = assets.open(assetPath)
            WebResourceResponse(mime, "utf-8", stream)
        } catch (_: Throwable) {
            notFound()
        }
    }

    private fun notFound(): WebResourceResponse =
        WebResourceResponse("text/plain", "utf-8", 404, "Not Found", emptyMap(), ByteArrayInputStream(ByteArray(0)))

    private fun guessMime(path: String): String {
        val ext = path.substringAfterLast('.', "").lowercase()
        return when (ext) {
            "html" -> "text/html"
            "css" -> "text/css"
            "js", "mjs" -> "application/javascript"
            "json" -> "application/json"
            "png" -> "image/png"
            "jpg", "jpeg" -> "image/jpeg"
            "webp" -> "image/webp"
            "gif" -> "image/gif"
            "mp4", "m4v" -> "video/mp4"
            "webm" -> "video/webm"
            "mov" -> "video/quicktime"
            "mkv" -> "video/x-matroska"
            "py" -> "text/plain"
            else -> MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext) ?: "application/octet-stream"
        }
    }

    private fun serveLocalFile(rawPath: String, rangeHeader: String?): WebResourceResponse {
        val decoded = try { URLDecoder.decode(rawPath, "UTF-8") } catch (_: Throwable) { rawPath }
        val f = File(decoded).canonicalFile
        val allowedRoots = listOf(
            File(RuntimeSetup.OUT_ROOT).canonicalPath,
            filesDir.canonicalPath,
            cacheDir.canonicalPath
        )
        if (!f.exists() || !f.isFile || allowedRoots.none { f.path == it || f.path.startsWith("$it/") }) {
            return notFound()
        }
        val mime = guessMime(f.name)
        val total = f.length()
        if (total <= 0L) {
            return WebResourceResponse(mime, null, 200, "OK", mapOf("Content-Length" to "0"), ByteArrayInputStream(ByteArray(0)))
        }
        if (rangeHeader != null && rangeHeader.startsWith("bytes=")) {
            val parts = rangeHeader.removePrefix("bytes=").split("-")
            val start = parts.getOrNull(0)?.toLongOrNull() ?: 0L
            val end = parts.getOrNull(1)?.toLongOrNull() ?: (total - 1)
            val safeEnd = end.coerceAtMost(total - 1).coerceAtLeast(start)
            val len = safeEnd - start + 1
            val fis = FileInputStream(f)
            fis.skip(start)
            val headers = mapOf(
                "Content-Range" to "bytes $start-$safeEnd/$total",
                "Accept-Ranges" to "bytes",
                "Content-Length" to len.toString()
            )
            return WebResourceResponse(mime, null, 206, "Partial Content", headers, fis)
        }
        val headers = mapOf(
            "Accept-Ranges" to "bytes",
            "Content-Length" to total.toString()
        )
        return WebResourceResponse(mime, null, 200, "OK", headers, FileInputStream(f))
    }

    private fun resolveJs(cbId: String, jsonExpr: String) {
        runOnUiThread {
            webView.evaluateJavascript("window.__rvResolve && window.__rvResolve('$cbId', $jsonExpr);", null)
        }
    }

    private fun rejectJs(cbId: String, err: String) {
        val q = JSONObject.quote(err)
        runOnUiThread {
            webView.evaluateJavascript("window.__rvReject && window.__rvReject('$cbId', $q);", null)
        }
    }

    private fun emitEvent(name: String, jsonPayload: String) {
        runOnUiThread {
            webView.evaluateJavascript("window.__rvEmit && window.__rvEmit('$name', $jsonPayload);", null)
        }
    }

    inner class NativeBridge {
        @JavascriptInterface
        fun kvGet(key: String, fallbackJson: String): String =
            prefs.getString(key, fallbackJson) ?: fallbackJson

        @JavascriptInterface
        fun kvSet(key: String, valueJson: String) {
            prefs.edit().putString(key, valueJson).apply()
        }

        @JavascriptInterface
        fun queryPermission(name: String): String {
            return when {
                name == "network" || name == "clipboard" || name == "mcp:terminal_mcp" -> "granted"
                name.startsWith("storage:") -> if (hasStorageAccess()) "granted" else "prompt"
                name == "notifications" -> {
                    if (Build.VERSION.SDK_INT < 33 ||
                        ContextCompat.checkSelfPermission(this@MainActivity, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
                    ) "granted" else "prompt"
                }
                else -> "granted"
            }
        }

        @JavascriptInterface
        fun requestPermission(cbId: String, name: String) {
            runOnUiThread {
                when {
                    name.startsWith("storage:") -> {
                        if (hasStorageAccess()) {
                            resolveJs(cbId, "\"granted\"")
                        } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                            try {
                                val intent = Intent(
                                    Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
                                    Uri.parse("package:$packageName")
                                )
                                startActivity(intent)
                            } catch (_: Throwable) {
                                startActivity(Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION))
                            }
                            resolveJs(cbId, "\"prompt\"")
                        } else {
                            resolveJs(cbId, "\"granted\"")
                        }
                    }
                    name == "notifications" && Build.VERSION.SDK_INT >= 33 -> {
                        notifPermLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
                        resolveJs(cbId, "\"prompt\"")
                    }
                    else -> resolveJs(cbId, "\"granted\"")
                }
            }
        }

        @JavascriptInterface
        fun getInitialIntent(): String {
            val txt = pendingShareText ?: return "null"
            pendingShareText = null
            return JSONObject().put("text", txt).toString()
        }

        @JavascriptInterface
        fun isDark(): Boolean = isDarkTheme()

        @JavascriptInterface
        fun toast(text: String, isLong: Boolean) {
            runOnUiThread {
                Toast.makeText(this@MainActivity, text, if (isLong) Toast.LENGTH_LONG else Toast.LENGTH_SHORT).show()
            }
        }

        @JavascriptInterface
        fun haptic(kind: String) {
            try {
                val vib = if (Build.VERSION.SDK_INT >= 31) {
                    (getSystemService(Context.VIBRATOR_MANAGER_SERVICE) as VibratorManager).defaultVibrator
                } else {
                    @Suppress("DEPRECATION")
                    getSystemService(Context.VIBRATOR_SERVICE) as Vibrator
                }
                if (Build.VERSION.SDK_INT >= 26) {
                    val ms = if (kind == "medium" || kind == "heavy") 28L else 14L
                    vib.vibrate(VibrationEffect.createOneShot(ms, VibrationEffect.DEFAULT_AMPLITUDE))
                } else {
                    @Suppress("DEPRECATION")
                    vib.vibrate(18L)
                }
            } catch (_: Throwable) {}
        }

        @JavascriptInterface
        fun copy(text: String) {
            runOnUiThread {
                val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                cm.setPrimaryClip(ClipData.newPlainText("RedVault", text))
            }
        }

        @JavascriptInterface
        fun paste(): String {
            return try {
                val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                cm.primaryClip?.getItemAt(0)?.coerceToText(this@MainActivity)?.toString() ?: ""
            } catch (_: Throwable) {
                ""
            }
        }

        @JavascriptInterface
        fun openUrl(url: String) {
            runOnUiThread {
                try {
                    startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
                } catch (_: Throwable) {}
            }
        }

        @JavascriptInterface
        fun shareFile(cbId: String, path: String, title: String) {
            runOnUiThread {
                try {
                    val f = isAllowedPath(path)
                    if (f == null || !f.exists()) {
                        rejectJs(cbId, "File not found")
                        return@runOnUiThread
                    }
                    val uri = FileProvider.getUriForFile(this@MainActivity, "$packageName.fileprovider", f)
                    val send = Intent(Intent.ACTION_SEND).apply {
                        type = guessMime(f.name)
                        putExtra(Intent.EXTRA_STREAM, uri)
                        if (title.isNotEmpty()) putExtra(Intent.EXTRA_SUBJECT, title)
                        addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                    }
                    startActivity(Intent.createChooser(send, title.ifEmpty { "Share" }))
                    resolveJs(cbId, "true")
                } catch (e: Throwable) {
                    rejectJs(cbId, e.message ?: "Share failed")
                }
            }
        }

        @JavascriptInterface
        fun notify(title: String, body: String) {
            try {
                val n = NotificationCompat.Builder(this@MainActivity, "redvault_jobs")
                    .setSmallIcon(R.mipmap.ic_launcher)
                    .setContentTitle(title)
                    .setContentText(body)
                    .setAutoCancel(true)
                    .build()
                (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager).notify(101, n)
            } catch (_: Throwable) {}
        }

        @JavascriptInterface
        fun dialogConfirm(cbId: String, title: String, message: String, okText: String, cancelText: String) {
            runOnUiThread {
                AlertDialog.Builder(this@MainActivity)
                    .setTitle(title.ifEmpty { "Confirm" })
                    .setMessage(message)
                    .setPositiveButton(okText.ifEmpty { "OK" }) { _, _ -> resolveJs(cbId, "true") }
                    .setNegativeButton(cancelText.ifEmpty { "Cancel" }) { _, _ -> resolveJs(cbId, "false") }
                    .setOnCancelListener { resolveJs(cbId, "false") }
                    .show()
            }
        }

        @JavascriptInterface
        fun dialogPrompt(cbId: String, title: String, message: String, value: String, placeholder: String, okText: String) {
            runOnUiThread {
                val input = EditText(this@MainActivity).apply {
                    setText(value)
                    hint = placeholder
                    setSingleLine(true)
                }
                AlertDialog.Builder(this@MainActivity)
                    .setTitle(title.ifEmpty { "Input" })
                    .setMessage(message)
                    .setView(input)
                    .setPositiveButton(okText.ifEmpty { "OK" }) { _, _ ->
                        resolveJs(cbId, JSONObject.quote(input.text.toString()))
                    }
                    .setNegativeButton("Cancel") { _, _ -> resolveJs(cbId, "null") }
                    .setOnCancelListener { resolveJs(cbId, "null") }
                    .show()
            }
        }

        @JavascriptInterface
        fun dialogSheet(cbId: String, title: String, itemsJson: String) {
            runOnUiThread {
                val arr = JSONArray(itemsJson)
                val labels = Array(arr.length()) { i -> arr.getJSONObject(i).optString("label") }
                val ids = Array(arr.length()) { i -> arr.getJSONObject(i).optString("id") }
                AlertDialog.Builder(this@MainActivity)
                    .setTitle(title)
                    .setItems(labels) { _, which -> resolveJs(cbId, JSONObject.quote(ids[which])) }
                    .setOnCancelListener { resolveJs(cbId, "null") }
                    .show()
            }
        }

        @JavascriptInterface
        fun pickDate(cbId: String, initial: String) {
            runOnUiThread {
                val cal = Calendar.getInstance()
                if (Regex("""\d{4}-\d{2}-\d{2}""").matches(initial)) {
                    val p = initial.split("-")
                    cal.set(p[0].toInt(), p[1].toInt() - 1, p[2].toInt())
                }
                val dlg = DatePickerDialog(
                    this@MainActivity,
                    { _, y, m, d ->
                        val str = String.format("%04d-%02d-%02d", y, m + 1, d)
                        resolveJs(cbId, JSONObject.quote(str))
                    },
                    cal.get(Calendar.YEAR),
                    cal.get(Calendar.MONTH),
                    cal.get(Calendar.DAY_OF_MONTH)
                )
                dlg.setOnCancelListener { resolveJs(cbId, "null") }
                dlg.show()
            }
        }

        @JavascriptInterface
        fun pickTime(cbId: String, initial: String) {
            runOnUiThread {
                val cal = Calendar.getInstance()
                if (Regex("""\d{2}:\d{2}""").matches(initial)) {
                    val p = initial.split(":")
                    cal.set(Calendar.HOUR_OF_DAY, p[0].toInt())
                    cal.set(Calendar.MINUTE, p[1].toInt())
                }
                val dlg = TimePickerDialog(
                    this@MainActivity,
                    { _, h, min ->
                        val str = String.format("%02d:%02d", h, min)
                        resolveJs(cbId, JSONObject.quote(str))
                    },
                    cal.get(Calendar.HOUR_OF_DAY),
                    cal.get(Calendar.MINUTE),
                    android.text.format.DateFormat.is24HourFormat(this@MainActivity)
                )
                dlg.setOnCancelListener { resolveJs(cbId, "null") }
                dlg.show()
            }
        }

        @JavascriptInterface
        fun pickFile(cbId: String, accept: String) {
            runOnUiThread {
                pendingPickCallbackId = cbId
                pickFileLauncher.launch(accept.ifEmpty { "*/*" })
            }
        }

        private fun isAllowedPath(rawPath: String): File? {
            return try {
                val f = File(rawPath).canonicalFile
                val roots = listOf(
                    File(RuntimeSetup.OUT_ROOT).canonicalPath,
                    filesDir.canonicalPath,
                    cacheDir.canonicalPath
                )
                if (roots.any { f.path == it || f.path.startsWith("$it/") }) f else null
            } catch (_: Throwable) {
                null
            }
        }

        @JavascriptInterface
        fun fsExists(path: String): Boolean = isAllowedPath(path)?.exists() == true

        @JavascriptInterface
        fun fsMkdir(path: String): Boolean = isAllowedPath(path)?.let { it.exists() || it.mkdirs() } == true

        @JavascriptInterface
        fun fsRead(path: String): String = isAllowedPath(path)?.readText(Charsets.UTF_8) ?: ""

        @JavascriptInterface
        fun fsWrite(path: String, text: String): Boolean {
            val f = isAllowedPath(path) ?: return false
            f.parentFile?.mkdirs()
            f.writeText(text, Charsets.UTF_8)
            return true
        }

        @JavascriptInterface
        fun fsDelete(path: String): Boolean {
            val f = isAllowedPath(path) ?: return false
            return if (f.isDirectory) f.deleteRecursively() else f.delete()
        }

        @JavascriptInterface
        fun fsList(path: String): String {
            val arr = JSONArray()
            val dir = isAllowedPath(path) ?: return "[]"
            val entries = dir.listFiles() ?: return "[]"
            for (e in entries) {
                arr.put(
                    JSONObject()
                        .put("name", e.name)
                        .put("path", e.absolutePath)
                        .put("type", if (e.isDirectory) "dir" else "file")
                        .put("size", if (e.isFile) e.length() else 0)
                        .put("mtime", e.lastModified())
                )
            }
            return arr.toString()
        }

        @JavascriptInterface
        fun runShellAsync(cbId: String, commandB64: String) {
            val cmd = String(Base64.decode(commandB64, Base64.DEFAULT), Charsets.UTF_8)
            ioPool.execute {
                val (rc, out) = RuntimeSetup.runShellCommand(this@MainActivity, cmd, timeoutSec = 240)
                val res = JSONObject()
                    .put("isError", rc != 0 && !cmd.contains("done_"))
                    .put("content", JSONArray().put(JSONObject().put("type", "text").put("text", out)))
                resolveJs(cbId, res.toString())
            }
        }
    }
}
