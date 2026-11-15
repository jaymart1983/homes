package net.scoutguide.app.car

import android.content.Context
import android.content.SharedPreferences
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import android.util.Log
import java.security.GeneralSecurityException
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

internal const val TAG = "ScoutCar"
private const val PREFS = "scout_car"

/**
 * Stores the car code. An AES-256-GCM key in the Android Keystore encrypts it.
 * The key does not leave the Keystore. The preferences file holds only the nonce and the ciphertext.
 * The app has no backup (allowBackup is false), so the file stays on the phone.
 */
class KeystoreTokenStore private constructor(context: Context) : TokenSource {
    private val prefs: SharedPreferences = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    private var cached: String? = null
    private var loaded = false

    @Synchronized
    override fun get(): String? {
        if (!loaded) {
            cached = read()
            loaded = true
        }
        return cached
    }

    @Synchronized
    override fun put(token: String): Boolean {
        if (!PairLink.isToken(token)) return false
        return try {
            val cipher = Cipher.getInstance(TRANSFORMATION)
            cipher.init(Cipher.ENCRYPT_MODE, key())
            val sealed = cipher.doFinal(token.toByteArray(Charsets.UTF_8))
            prefs.edit()
                .putString(KEY_NONCE, Base64.encodeToString(cipher.iv, Base64.NO_WRAP))
                .putString(KEY_SEALED, Base64.encodeToString(sealed, Base64.NO_WRAP))
                .apply()
            cached = token
            loaded = true
            true
        } catch (e: GeneralSecurityException) {
            Log.w(TAG, "The phone could not store the car code.")
            false
        }
    }

    @Synchronized
    override fun clear() {
        prefs.edit().remove(KEY_NONCE).remove(KEY_SEALED).apply()
        cached = null
        loaded = true
    }

    private fun read(): String? {
        val nonce = prefs.getString(KEY_NONCE, null) ?: return null
        val sealed = prefs.getString(KEY_SEALED, null) ?: return null
        return try {
            val cipher = Cipher.getInstance(TRANSFORMATION)
            cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, Base64.decode(nonce, Base64.NO_WRAP)))
            String(cipher.doFinal(Base64.decode(sealed, Base64.NO_WRAP)), Charsets.UTF_8).takeIf { PairLink.isToken(it) }
        } catch (e: GeneralSecurityException) {
            Log.w(TAG, "The phone could not read the car code.")
            null
        } catch (e: IllegalArgumentException) {
            null
        }
    }

    private fun key(): SecretKey {
        val store = KeyStore.getInstance(KEYSTORE).apply { load(null) }
        (store.getKey(KEY_ALIAS, null) as? SecretKey)?.let { return it }
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE)
        generator.init(
            KeyGenParameterSpec.Builder(KEY_ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build(),
        )
        return generator.generateKey()
    }

    companion object {
        private const val KEYSTORE = "AndroidKeyStore"
        private const val KEY_ALIAS = "scout_car_code_v1"
        private const val TRANSFORMATION = "AES/GCM/NoPadding"
        private const val KEY_NONCE = "code_nonce"
        private const val KEY_SEALED = "code_sealed"

        @Volatile
        private var instance: KeystoreTokenStore? = null

        /** One store for the process. The setup screen and the car session use the same one. */
        fun of(context: Context): KeystoreTokenStore =
            instance ?: synchronized(this) {
                instance ?: KeystoreTokenStore(context.applicationContext).also { instance = it }
            }
    }
}

/** Plain values of the car app. None of them is a secret. */
class CarPrefs(context: Context) : CarMemory {
    private val prefs: SharedPreferences =
        context.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    override var layerKey: String?
        get() = prefs.getString("layer", null)
        set(value) = prefs.edit().putString("layer", value).apply()

    override var alertedIds: String?
        get() = prefs.getString("alerted", null)
        set(value) = prefs.edit().putString("alerted", value).apply()

    /**
     * The last result of the host test (row AA-01): the host package, the Car API level and the
     * result of isAppDrivenRefreshEnabled(). The setup screen shows this text.
     */
    var hostRecord: String?
        get() = prefs.getString("host_record", null)
        set(value) = prefs.edit().putString("host_record", value).apply()
}
