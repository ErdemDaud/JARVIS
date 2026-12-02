package com.higgsoft.jarvis

import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer

/**
 * Listening without leaving the app.
 *
 * The obvious way to take dictation on Android is RecognizerIntent, which hands
 * the user to Google's own microphone sheet. That works, but it puts a second
 * assistant's interface in front of this one — and the whole point of the
 * sphere is that it *is* the interface. So this drives SpeechRecognizer
 * directly: no window of its own, and the loudness it reports feeds the sphere,
 * which is what makes the orbits react to a voice.
 *
 * End of speech is the recogniser's own judgement, the same as the desktop
 * leaves it to the VAD: the user speaks, stops, and the turn goes on by itself.
 */
class Listening(private val context: Context) {

    private var recognizer: SpeechRecognizer? = null
    private var active = false

    val available: Boolean
        get() = SpeechRecognizer.isRecognitionAvailable(context)

    fun start(
        onState: (String) -> Unit,
        onLevel: (Float) -> Unit,
        onText: (String) -> Unit,
        onError: (String) -> Unit,
    ) {
        if (active) return
        if (!available) {
            onError("This phone has no speech recogniser.")
            return
        }

        stop()
        val engine = SpeechRecognizer.createSpeechRecognizer(context)
        recognizer = engine
        active = true

        engine.setRecognitionListener(object : RecognitionListener {
            override fun onReadyForSpeech(params: Bundle?) = onState("listening")
            override fun onBeginningOfSpeech() = onState("listening")

            override fun onRmsChanged(rmsdB: Float) {
                // The recogniser reports roughly -2..10 dB. Normalised here so
                // the sphere gets the same 0..1 it gets from the desktop.
                onLevel(((rmsdB + 2f) / 12f).coerceIn(0f, 1f))
            }

            override fun onBufferReceived(buffer: ByteArray?) {}

            override fun onEndOfSpeech() {
                active = false
                onState("thinking")
            }

            override fun onError(error: Int) {
                active = false
                onLevel(0f)
                // A silent tap is not worth an error message; the rest are.
                when (error) {
                    SpeechRecognizer.ERROR_NO_MATCH,
                    SpeechRecognizer.ERROR_SPEECH_TIMEOUT -> onState("idle")
                    else -> {
                        onState("idle")
                        onError(describe(error))
                    }
                }
            }

            override fun onResults(results: Bundle?) {
                active = false
                onLevel(0f)
                val said = results
                    ?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                    ?.firstOrNull()
                    .orEmpty()
                if (said.isBlank()) onState("idle") else onText(said)
            }

            override fun onPartialResults(partial: Bundle?) {}
            override fun onEvent(eventType: Int, params: Bundle?) {}
        })

        engine.startListening(
            Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
                putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                putExtra(RecognizerIntent.EXTRA_LANGUAGE, "en-GB")
                putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, false)
                putExtra(RecognizerIntent.EXTRA_CALLING_PACKAGE, context.packageName)
                // Roughly the desktop's 1.5 second end-of-speech pause, so a
                // thought with a comma in it does not get cut in half.
                putExtra(RecognizerIntent.EXTRA_SPEECH_INPUT_COMPLETE_SILENCE_LENGTH_MILLIS, 1500L)
                putExtra(RecognizerIntent.EXTRA_SPEECH_INPUT_POSSIBLY_COMPLETE_SILENCE_LENGTH_MILLIS, 1500L)
            }
        )
    }

    fun cancel() {
        active = false
        runCatching { recognizer?.cancel() }
    }

    fun stop() {
        active = false
        runCatching { recognizer?.destroy() }
        recognizer = null
    }

    private fun describe(error: Int): String = when (error) {
        SpeechRecognizer.ERROR_AUDIO -> "The microphone could not be read."
        SpeechRecognizer.ERROR_CLIENT -> "The recogniser stopped unexpectedly."
        SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS -> "Microphone permission is not granted."
        SpeechRecognizer.ERROR_NETWORK,
        SpeechRecognizer.ERROR_NETWORK_TIMEOUT -> "Speech recognition needs a network connection."
        SpeechRecognizer.ERROR_RECOGNIZER_BUSY -> "The recogniser is busy."
        SpeechRecognizer.ERROR_SERVER -> "The speech service refused the request."
        else -> "Speech recognition failed."
    }
}
