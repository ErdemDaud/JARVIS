package com.higgsoft.jarvis

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import android.speech.RecognizerIntent
import android.speech.tts.TextToSpeech
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.drawIntoCanvas
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.core.view.WindowCompat
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning
import androidx.compose.ui.graphics.toArgb
import kotlinx.coroutines.android.awaitFrame
import kotlinx.coroutines.launch
import org.json.JSONObject
import java.util.Locale

/**
 * The phone half of JARVIS.
 *
 * One screen: the sphere, a transcript and a way to speak or type. Pairing
 * takes over the screen when the phone has no token, because nothing else can
 * work until it does.
 */
class MainActivity : ComponentActivity() {

    private lateinit var store: Store
    private lateinit var link: Link
    private var tts: TextToSpeech? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        WindowCompat.setDecorFitsSystemWindows(window, false)
        store = Store(this)
        link = Link(this, store)
        tts = TextToSpeech(this) { status ->
            if (status == TextToSpeech.SUCCESS) tts?.language = Locale.UK
        }

        setContent { JarvisApp(store, link, ::speak) }
    }

    private fun speak(text: String) {
        if (!store.speakReplies || text.isBlank()) return
        tts?.speak(text, TextToSpeech.QUEUE_FLUSH, null, "jarvis")
    }

    override fun onDestroy() {
        tts?.shutdown()
        super.onDestroy()
    }
}

private data class Line(val who: String, val text: String)

@Composable
fun JarvisApp(store: Store, link: Link, speak: (String) -> Unit) {
    var paired by remember { mutableStateOf(store.isPaired) }
    var palette by remember { mutableStateOf(Palettes.byId(store.palette)) }

    MaterialTheme(colorScheme = darkColorScheme(background = Color(palette.bg))) {
        if (!paired) {
            PairScreen(link, palette) { paired = true }
        } else {
            MainScreen(store, link, palette, speak, onPalette = {
                palette = it
                store.palette = it.id
            }, onUnpair = {
                store.forget()
                paired = false
            })
        }
    }
}

/* ─────────────────────────────── pairing ─────────────────────────────── */

@Composable
private fun PairScreen(link: Link, palette: Palette, onPaired: () -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var host by remember { mutableStateOf("") }
    var code by remember { mutableStateOf("") }
    var status by remember { mutableStateOf("Open Settings ▸ Phone on the desktop and show the pairing code.") }
    var busy by remember { mutableStateOf(false) }

    fun attempt(address: String, port: Int, pin: String) {
        busy = true
        status = "Pairing…"
        scope.launch {
            val result = link.pair(address, port, pin, android.os.Build.MODEL ?: "Phone")
            busy = false
            result.fold(
                onSuccess = { onPaired() },
                onFailure = { status = it.message ?: "That did not work." },
            )
        }
    }

    fun scan() {
        val scanner = GmsBarcodeScanning.getClient(
            context,
            GmsBarcodeScannerOptions.Builder()
                .setBarcodeFormats(Barcode.FORMAT_QR_CODE)
                .enableAutoZoom()
                .build(),
        )
        scanner.startScan()
            .addOnSuccessListener { barcode ->
                // The desktop encodes {"v":1,"host":…,"port":…,"code":…}, so a
                // successful scan carries everything needed to pair outright.
                val payload = runCatching { JSONObject(barcode.rawValue.orEmpty()) }.getOrNull()
                if (payload == null) {
                    status = "That QR is not a JARVIS pairing code."
                    return@addOnSuccessListener
                }
                host = payload.optString("host")
                code = payload.optString("code")
                val port = payload.optInt("port", 8765)
                if (host.isBlank() || code.isBlank()) {
                    status = "That QR is missing the address or the code."
                } else {
                    attempt(host, port, code)
                }
            }
            .addOnCanceledListener { status = "Scan cancelled." }
            .addOnFailureListener { status = it.message ?: "The scanner could not start." }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(Color(palette.bg))
            .systemBarsPadding()
            .imePadding()
            .verticalScroll(rememberScrollState())
            .padding(28.dp),
        verticalArrangement = Arrangement.Center,
    ) {
        Text("J.A.R.V.I.S.", color = Color(palette.acc), fontSize = 26.sp,
            fontWeight = FontWeight.Bold, letterSpacing = 6.sp)
        Text("HIGGSOFT INDUSTRIES", color = Color(palette.dim), fontSize = 11.sp, letterSpacing = 3.sp)
        Spacer(Modifier.height(30.dp))

        Button(
            onClick = { scan() },
            enabled = !busy,
            colors = ButtonDefaults.buttonColors(containerColor = Color(palette.acc)),
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text("SCAN THE QR", color = Color(palette.bg),
                fontWeight = FontWeight.Bold, letterSpacing = 2.sp)
        }

        Spacer(Modifier.height(20.dp))
        Text("OR ENTER IT BY HAND", color = Color(palette.dim), fontSize = 9.sp, letterSpacing = 2.5.sp)
        Spacer(Modifier.height(12.dp))

        Field("Machine address", host, palette, "192.168.2.125") { host = it }
        Spacer(Modifier.height(14.dp))
        Field("Pairing code", code, palette, "8 digits") { code = it.filter(Char::isDigit).take(8) }

        Spacer(Modifier.height(22.dp))
        Button(
            onClick = {
                val parts = host.trim().split(":")
                attempt(parts[0], parts.getOrNull(1)?.toIntOrNull() ?: 8765, code)
            },
            enabled = !busy && code.length == 8 && host.isNotBlank(),
            colors = ButtonDefaults.buttonColors(containerColor = Color(0x22FFFFFF)),
            modifier = Modifier.fillMaxWidth(),
        ) { Text("PAIR", color = Color(palette.acc), fontWeight = FontWeight.Bold, letterSpacing = 2.sp) }

        Spacer(Modifier.height(16.dp))
        Text(status, color = Color(palette.dim), fontSize = 12.sp)
    }
}

@Composable
private fun Field(
    label: String,
    value: String,
    palette: Palette,
    hint: String,
    onChange: (String) -> Unit,
) {
    Column {
        Text(label.uppercase(), color = Color(palette.dim), fontSize = 10.sp, letterSpacing = 2.sp)
        Spacer(Modifier.height(6.dp))
        Box(
            Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(10.dp))
                .background(Color(0x14FFFFFF))
                .padding(horizontal = 14.dp, vertical = 12.dp)
        ) {
            if (value.isEmpty()) Text(hint, color = Color(palette.dim), fontSize = 15.sp)
            BasicTextField(
                value = value,
                onValueChange = onChange,
                singleLine = true,
                textStyle = androidx.compose.ui.text.TextStyle(
                    color = Color(palette.hot), fontSize = 15.sp, fontFamily = FontFamily.Monospace,
                ),
                cursorBrush = androidx.compose.ui.graphics.SolidColor(Color(palette.acc)),
                modifier = Modifier.fillMaxWidth(),
            )
        }
    }
}

/* ──────────────────────────────── main ───────────────────────────────── */

@Composable
private fun MainScreen(
    store: Store,
    link: Link,
    palette: Palette,
    speak: (String) -> Unit,
    onPalette: (Palette) -> Unit,
    onUnpair: () -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val sphere = remember { Sphere(quality = 0.42f) }

    var connected by remember { mutableStateOf(false) }
    var status by remember { mutableStateOf("Looking for JARVIS…") }
    var draft by remember { mutableStateOf("") }
    val lines = remember { mutableStateListOf<Line>() }
    var busy by remember { mutableStateOf(false) }

    sphere.theme = palette
    sphere.density = LocalDensity.current.density

    // Find the machine, then keep an eye on whether it is still there.
    LaunchedEffect(Unit) {
        val found = link.locate()
        connected = found != null
        status = if (found != null) "Connected to ${found.removePrefix("http://")}"
        else "JARVIS is not on this network."
        sphere.mode = if (connected) "idle" else "offline"
    }

    // One animation loop, driven by the display's own frame clock.
    var frame by remember { mutableStateOf(0L) }
    LaunchedEffect(Unit) {
        var last = 0L
        while (true) {
            val now = awaitFrame()
            val dt = if (last == 0L) 0.016f else ((now - last) / 1_000_000_000f).coerceIn(0.001f, 0.05f)
            last = now
            sphere.step(dt)
            frame++
        }
    }

    fun answer(text: String) {
        lines.add(Line("YOU", text))
        busy = true
        sphere.mode = "thinking"
        sphere.pulse(0.8f)
        scope.launch {
            val reply = link.ask(text)
            busy = false
            sphere.mode = "idle"
            reply.fold(
                onSuccess = { lines.add(Line("JARVIS", it)); speak(it) },
                onFailure = { lines.add(Line("FAULT", it.message ?: "no reply")) },
            )
        }
    }

    val listening = remember { Listening(context) }
    var hearing by remember { mutableStateOf(false) }
    DisposableEffect(Unit) { onDispose { listening.stop() } }

    val micPermission = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        if (!granted) lines.add(Line("FAULT", "Microphone permission was refused."))
    }

    fun listen() {
        if (hearing) {
            listening.cancel()
            hearing = false
            sphere.level = 0f
            sphere.mode = "idle"
            return
        }
        if (ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO)
            != PackageManager.PERMISSION_GRANTED
        ) {
            micPermission.launch(Manifest.permission.RECORD_AUDIO)
            return
        }
        hearing = true
        sphere.pulse(0.5f)
        listening.start(
            onState = { state ->
                sphere.mode = state
                if (state != "listening") { hearing = false; sphere.level = 0f }
            },
            onLevel = { sphere.level = it },
            onText = { hearing = false; answer(it) },
            onError = { hearing = false; lines.add(Line("FAULT", it)) },
        )
    }

    val picker = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        uri ?: return@rememberLauncherForActivityResult
        scope.launch {
            val resolver = context.contentResolver
            val name = uri.lastPathSegment?.substringAfterLast('/') ?: "document"
            val mime = resolver.getType(uri) ?: "application/octet-stream"
            val bytes = runCatching { resolver.openInputStream(uri)?.use { it.readBytes() } }.getOrNull()
            if (bytes == null) {
                lines.add(Line("FAULT", "Could not read that file."))
                return@launch
            }
            sphere.pulse(0.6f)
            link.upload(name, mime, bytes).fold(
                onSuccess = { lines.add(Line("DOC", it)) },
                onFailure = { lines.add(Line("FAULT", it.message ?: "upload failed")) },
            )
        }
    }

    Column(
        Modifier
            .fillMaxSize()
            .background(Color(palette.bg))
            // Without these the keyboard slides over the composer and shoves
            // the sphere off the top of the screen.
            .systemBarsPadding()
            .imePadding()
    ) {
        // ── title bar ──
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 18.dp, vertical = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f)) {
                Text("HIGGSOFT INDUSTRIES", color = Color(palette.acc),
                    fontSize = 12.sp, fontWeight = FontWeight.Bold, letterSpacing = 2.5.sp)
                Text(status, color = Color(palette.dim), fontSize = 9.5.sp,
                    letterSpacing = 1.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            Palettes.all.forEach { option ->
                Box(
                    Modifier
                        .padding(start = 8.dp)
                        .size(if (option.id == palette.id) 15.dp else 11.dp)
                        .clip(RoundedCornerShape(50))
                        .background(Color(option.acc))
                        .clickableNoRipple { onPalette(option) }
                )
            }
        }

        // ── the sphere ──
        Box(
            Modifier
                .fillMaxWidth()
                .weight(1f)
                .pointerInput(Unit) {
                    detectDragGestures { change, drag ->
                        change.consume()
                        sphere.drag(drag.x, drag.y)
                    }
                },
            contentAlignment = Alignment.Center,
        ) {
            Canvas(Modifier.fillMaxSize()) {
                frame  // read so the canvas redraws every frame
                drawIntoCanvas { canvas ->
                    sphere.draw(canvas.nativeCanvas, size.width, size.height)
                }
            }
            if (lines.isEmpty()) {
                Text(
                    if (connected) "Standing by, sir." else "Cannot find JARVIS on this network.",
                    color = Color(palette.dim), fontSize = 13.sp, letterSpacing = 1.5.sp,
                )
            }
        }

        // ── transcript ──
        if (lines.isNotEmpty()) {
            Column(
                Modifier
                    .fillMaxWidth()
                    .heightIn(max = 210.dp)
                    .verticalScroll(rememberScrollState())
                    .padding(horizontal = 18.dp),
            ) {
                lines.takeLast(12).forEach { line ->
                    Text(
                        line.who, color = Color(palette.acc),
                        fontSize = 9.sp, letterSpacing = 2.sp, fontWeight = FontWeight.Bold,
                    )
                    Text(
                        line.text, color = Color(palette.hot),
                        fontSize = 14.sp, lineHeight = 19.sp,
                        modifier = Modifier.padding(bottom = 12.dp),
                    )
                }
            }
        }

        // ── composer ──
        Row(
            Modifier.fillMaxWidth().padding(14.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            RoundButton(if (hearing) "■" else "◉", palette, enabled = connected && !busy) { listen() }
            Spacer(Modifier.width(8.dp))
            RoundButton("🖇", palette, enabled = connected) { picker.launch("*/*") }
            Spacer(Modifier.width(8.dp))

            Box(
                Modifier
                    .weight(1f)
                    .clip(RoundedCornerShape(22.dp))
                    .background(Color(0x14FFFFFF))
                    .padding(horizontal = 16.dp, vertical = 13.dp)
            ) {
                if (draft.isEmpty()) {
                    Text("Speak, or type a command…", color = Color(palette.dim), fontSize = 14.sp)
                }
                BasicTextField(
                    value = draft,
                    onValueChange = { draft = it },
                    textStyle = androidx.compose.ui.text.TextStyle(color = Color(palette.hot), fontSize = 14.sp),
                    cursorBrush = androidx.compose.ui.graphics.SolidColor(Color(palette.acc)),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            Spacer(Modifier.width(8.dp))
            RoundButton("▸", palette, enabled = connected && draft.isNotBlank() && !busy) {
                val text = draft.trim()
                draft = ""
                answer(text)
            }
        }
    }
}

@Composable
private fun RoundButton(glyph: String, palette: Palette, enabled: Boolean, onClick: () -> Unit) {
    Box(
        Modifier
            .size(46.dp)
            .clip(RoundedCornerShape(50))
            .background(if (enabled) Color(palette.acc).copy(alpha = 0.16f) else Color(0x0DFFFFFF))
            .clickableNoRipple(enabled, onClick),
        contentAlignment = Alignment.Center,
    ) {
        Text(glyph, color = if (enabled) Color(palette.acc) else Color(palette.dim), fontSize = 17.sp)
    }
}

/** A tap with no ripple, so the chrome stays as quiet as the desktop's. */
private fun Modifier.clickableNoRipple(enabled: Boolean = true, onClick: () -> Unit): Modifier =
    this.then(
        Modifier.pointerInput(enabled) {
            if (!enabled) return@pointerInput
            detectTapGestures { onClick() }
        }
    )
