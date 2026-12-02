package com.higgsoft.jarvis

import android.content.Context
import android.content.SharedPreferences
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * What the phone remembers between runs.
 *
 * The token is the whole of this phone's authority over the machine, so it is
 * encrypted with a key held in the Android Keystore — hardware-backed where the
 * device has it. Preferences on their own are readable by anyone with the file;
 * the key never leaves the secure element, so the stored blob is useless
 * without this device.
 */
class Store(context: Context) {

    private val prefs: SharedPreferences =
        context.getSharedPreferences("jarvis", Context.MODE_PRIVATE)

    var token: String?
        get() = decrypt(prefs.getString(KEY_TOKEN, null))
        set(value) {
            if (value == null) prefs.edit().remove(KEY_TOKEN).apply()
            else prefs.edit().putString(KEY_TOKEN, encrypt(value)).apply()
        }

    var lastAddress: String?
        get() = prefs.getString(KEY_ADDRESS, null)
        set(value) = prefs.edit().putString(KEY_ADDRESS, value).apply()

    var lastPort: Int
        get() = prefs.getInt(KEY_PORT, 8765)
        set(value) = prefs.edit().putInt(KEY_PORT, value).apply()

    var palette: String
        get() = prefs.getString(KEY_PALETTE, "gold") ?: "gold"
        set(value) = prefs.edit().putString(KEY_PALETTE, value).apply()

    var speakReplies: Boolean
        get() = prefs.getBoolean(KEY_SPEAK, true)
        set(value) = prefs.edit().putBoolean(KEY_SPEAK, value).apply()

    val isPaired: Boolean get() = token != null

    fun forget() {
        prefs.edit().clear().apply()
    }

    // ── keystore-backed encryption ─────────────────────────────────────
    private fun secretKey(): SecretKey {
        val keystore = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }
        (keystore.getEntry(KEY_ALIAS, null) as? KeyStore.SecretKeyEntry)?.let { return it.secretKey }

        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, ANDROID_KEYSTORE)
        generator.init(
            KeyGenParameterSpec.Builder(
                KEY_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .build()
        )
        return generator.generateKey()
    }

    private fun encrypt(value: String): String? = runCatching {
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.ENCRYPT_MODE, secretKey())
        val body = cipher.doFinal(value.toByteArray())
        // The IV is generated per encryption and is not secret; it travels with
        // the ciphertext because decryption needs it.
        Base64.encodeToString(cipher.iv, Base64.NO_WRAP) + ":" +
            Base64.encodeToString(body, Base64.NO_WRAP)
    }.getOrNull()

    private fun decrypt(stored: String?): String? {
        if (stored == null) return null
        return runCatching {
            val (ivPart, bodyPart) = stored.split(":", limit = 2)
            val cipher = Cipher.getInstance(TRANSFORMATION)
            cipher.init(
                Cipher.DECRYPT_MODE,
                secretKey(),
                GCMParameterSpec(128, Base64.decode(ivPart, Base64.NO_WRAP)),
            )
            String(cipher.doFinal(Base64.decode(bodyPart, Base64.NO_WRAP)))
        }.getOrNull()
    }

    companion object {
        private const val ANDROID_KEYSTORE = "AndroidKeyStore"
        private const val KEY_ALIAS = "jarvis_token"
        private const val TRANSFORMATION = "AES/GCM/NoPadding"
        private const val KEY_TOKEN = "token"
        private const val KEY_ADDRESS = "address"
        private const val KEY_PORT = "port"
        private const val KEY_PALETTE = "palette"
        private const val KEY_SPEAK = "speak"
    }
}
