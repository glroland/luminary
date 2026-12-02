package com.glroland.luminary.slideshow.data

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.AEADBadTagException
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** What came of decrypting the stored token. */
sealed interface Decrypted {
    data class Ok(val token: String) : Decrypted

    /** Can never be decrypted (the Keystore key is gone or changed, or the value is damaged): ask for the token again. */
    data object Unrecoverable : Decrypted

    /** Failed this time (e.g. the Keystore isn't ready yet just after boot); worth trying again. */
    data class Failed(val reason: String) : Decrypted
}

/** Reversible protection for the display token at rest. */
interface TokenCipher {
    /** Throws when the value can't be encrypted. */
    fun encrypt(plain: String): String

    /** Never throws. */
    fun decrypt(encoded: String): Decrypted
}

/** AES-256-GCM with a non-exportable Android Keystore key. Output is Base64(iv || ciphertext). */
class KeystoreTokenCipher(private val alias: String = "luminary_display_token_key") : TokenCipher {

    private fun keyStore(): KeyStore = KeyStore.getInstance(PROVIDER).apply { load(null) }

    private fun existingKey(): SecretKey? = keyStore().getKey(alias, null) as? SecretKey

    private fun keyForEncrypt(): SecretKey {
        existingKey()?.let { return it }
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, PROVIDER)
        generator.init(
            KeyGenParameterSpec.Builder(
                alias,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build()
        )
        return generator.generateKey()
    }

    override fun encrypt(plain: String): String {
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.ENCRYPT_MODE, keyForEncrypt())
        val out = cipher.iv + cipher.doFinal(plain.toByteArray(Charsets.UTF_8))
        return Base64.encodeToString(out, Base64.NO_WRAP)
    }

    override fun decrypt(encoded: String): Decrypted {
        val data = try {
            Base64.decode(encoded, Base64.NO_WRAP)
        } catch (e: IllegalArgumentException) {
            return Decrypted.Unrecoverable
        }
        if (data.size <= IV_SIZE) return Decrypted.Unrecoverable
        // Decrypting never creates a key: a missing one means the old key is gone for good.
        val key = try {
            existingKey() ?: return Decrypted.Unrecoverable
        } catch (e: Exception) {
            return Decrypted.Failed("Key store unavailable: ${e.javaClass.simpleName}: ${e.message}")
        }
        return try {
            val cipher = Cipher.getInstance(TRANSFORMATION)
            cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, data, 0, IV_SIZE))
            Decrypted.Ok(String(cipher.doFinal(data, IV_SIZE, data.size - IV_SIZE), Charsets.UTF_8))
        } catch (e: AEADBadTagException) {
            Decrypted.Unrecoverable // encrypted with a different key, or damaged
        } catch (e: Exception) {
            Decrypted.Failed("Couldn't decrypt the token: ${e.javaClass.simpleName}: ${e.message}")
        }
    }

    private companion object {
        const val PROVIDER = "AndroidKeyStore"
        const val TRANSFORMATION = "AES/GCM/NoPadding"
        const val IV_SIZE = 12
    }
}
