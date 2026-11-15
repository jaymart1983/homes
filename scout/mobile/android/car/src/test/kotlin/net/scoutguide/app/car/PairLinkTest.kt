package net.scoutguide.app.car

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** PairLink: only a Scout car code, or one of the two pair links with the code in the fragment. */
class PairLinkTest {
    private val token = "sgd_" + "aB3_-".repeat(8) + "xyz"

    @Test
    fun acceptsThePlainCode() {
        assertEquals(43 + 4, token.length)
        assertEquals(token, PairLink.tokenFrom(token))
        assertEquals(token, PairLink.tokenFrom("  $token \n"))
    }

    @Test
    fun acceptsTheQrLinkAndThePhoneLink() {
        assertEquals(token, PairLink.tokenFrom("https://app.scoutguide.net/car/pair#$token"))
        assertEquals(token, PairLink.tokenFrom("net.scoutguide.app.car://pair#$token"))
    }

    @Test
    fun refusesOtherHostsSchemesAndPaths() {
        val bad = listOf(
            "http://app.scoutguide.net/car/pair#$token",
            "https://app.scoutguide.net.evil.example/car/pair#$token",
            "https://evil.example/car/pair#$token",
            "https://app.scoutguide.net:8443/car/pair#$token",
            "https://user@app.scoutguide.net/car/pair#$token",
            "https://app.scoutguide.net/car/pair/x#$token",
            "https://app.scoutguide.net/car/pair?next=1#$token",
            "https://app.scoutguide.net/car/pair?token=$token",
            "https://app.scoutguide.net/l/1#$token",
            "net.scoutguide.app.car://other#$token",
            "net.scoutguide.app.car://pair/x#$token",
            "intent://pair#$token",
            "javascript:$token",
        )
        for (text in bad) assertNull(text, PairLink.tokenFrom(text))
    }

    @Test
    fun refusesATextThatIsNotACode() {
        val bad = listOf(
            null, "", "   ", "sgd_", "sgd_short", token + "x", token.dropLast(1), "SGD_" + token.drop(4),
            token.replace('a', '!'), "Bearer $token", "$token $token",
            "https://app.scoutguide.net/car/pair#", "https://app.scoutguide.net/car/pair#$token#x",
            "x".repeat(5000),
        )
        for (text in bad) assertNull(text ?: "null", PairLink.tokenFrom(text))
    }
}
