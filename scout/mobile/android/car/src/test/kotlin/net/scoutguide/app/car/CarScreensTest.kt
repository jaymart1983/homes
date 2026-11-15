// The tests read the title that the screens set with the old setTitle function (see CarScreens.kt).
@file:Suppress("DEPRECATION")

package net.scoutguide.app.car

import android.Manifest
import android.app.Application
import android.content.Intent
import android.net.Uri
import androidx.car.app.CarContext
import androidx.car.app.OnDoneCallback
import androidx.car.app.model.Action
import androidx.car.app.model.Distance
import androidx.car.app.model.ListTemplate
import androidx.car.app.model.MessageTemplate
import androidx.car.app.model.PaneTemplate
import androidx.car.app.model.PlaceListMapTemplate
import androidx.car.app.model.Row
import androidx.car.app.testing.TestCarContext
import androidx.test.core.app.ApplicationProvider
import java.util.concurrent.Executor
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowAlertDialog

/**
 * The car screens with the test car context of the Car App Library (Robolectric, no phone).
 * Each template builder checks the Android Auto limits of its template. A broken limit fails the test.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class CarScreensTest {
    private val token = "sgd_" + "a".repeat(43)
    private lateinit var app: Application
    private lateinit var carContext: TestCarContext
    private val direct = Executor { it.run() }
    private var now = 1_000_000L
    private var answer: () -> HttpResult = { HttpResult(200, CarControllerTest.body((1..8).toList()), null) }
    private val done = object : OnDoneCallback {}

    private class Store(var value: String?) : TokenSource {
        override fun get() = value
        override fun put(token: String) = true
        override fun clear() = Unit
    }

    private class Memory : CarMemory {
        override var layerKey: String? = null
        override var alertedIds: String? = null
    }

    @Before
    fun setUp() {
        app = ApplicationProvider.getApplicationContext()
        carContext = TestCarContext.createCarContext(app)
        ItemCache.clear()
    }

    /** A timer that never runs. The screen tests do not test the retry. */
    private object NoTimer : RetryTimer {
        override fun set(delayMs: Long, task: Runnable) = Unit
        override fun cancel() = Unit
    }

    private fun controller(code: String? = token): CarController =
        CarController(Store(code), NearClient { _, _ -> answer() }, Memory(), { now }, direct, direct, NoTimer) {}

    private fun nearby(c: CarController) =
        NearbyScreen(carContext, c, CarNotifier(carContext), CarLocationSource(carContext) { _, _ -> })

    private fun click(action: Action) = action.onClickDelegate!!.sendClick(done)

    @Test
    fun loadingState() {
        val c = controller()
        c.start(true)
        val template = nearby(c).onGetTemplate() as PlaceListMapTemplate
        assertTrue(template.isLoading)
        assertEquals("Listings", template.title.toString())
        assertNotNull(template.onContentRefreshDelegate)
        assertTrue(template.isCurrentLocationEnabled)
    }

    @Test
    fun listHasSixRowsAtMostWithMarkerAndDistance() {
        val c = controller()
        c.start(true)
        c.onLocation(40.57, -111.86)
        val template = nearby(c).onGetTemplate() as PlaceListMapTemplate
        assertFalse(template.isLoading)
        val rows = template.itemList!!.items.map { it as Row }
        assertEquals(6, rows.size)
        assertEquals("$601k · 4 bd · 2.5 ba", rows[0].title.toString())
        assertTrue(rows[0].texts[0].toString().endsWith("1 Car St"))
        val place = rows[0].metadata!!.place!!
        assertEquals(40.57, place.location.latitude, 1e-9)
        assertEquals("601", place.marker!!.label.toString())
        assertNotNull(rows[0].onClickDelegate)
        // No row has an image. Android Auto permits no photo in this list.
        assertTrue(rows.all { it.image == null })
        assertEquals(1, template.actionStrip!!.actions.size)
    }

    @Test
    fun rowTapOpensTheDetailScreen() {
        val c = controller()
        c.start(true)
        c.onLocation(40.57, -111.86)
        val screen = nearby(c)
        carContext.getCarService(androidx.car.app.testing.TestScreenManager::class.java).push(screen)
        val row = (screen.onGetTemplate() as PlaceListMapTemplate).itemList!!.items[1] as Row
        row.onClickDelegate!!.sendClick(done)
        val top = carContext.getCarService(androidx.car.app.testing.TestScreenManager::class.java).top
        assertTrue(top is DetailScreen)
    }

    @Test
    fun emptyAndErrorStatesKeepTheListTemplate() {
        answer = { HttpResult(200, """{"layer":"listings","items":[]}""", null) }
        val c = controller()
        c.start(true)
        c.onLocation(40.57, -111.86)
        val empty = nearby(c).onGetTemplate() as PlaceListMapTemplate
        assertEquals(0, empty.itemList!!.items.size)
        assertEquals("Nothing nearby", empty.itemList!!.noItemsMessage.toString())

        answer = { throw java.io.IOException("offline") }
        val failed = controller()
        failed.start(true)
        failed.onLocation(40.57, -111.86)
        val error = nearby(failed).onGetTemplate() as PlaceListMapTemplate
        assertEquals("Scout has no connection.", error.itemList!!.noItemsMessage.toString())
    }

    @Test
    fun noCodeShowsTheSetupMessage() {
        val c = controller(code = null)
        c.start(true)
        val template = nearby(c).onGetTemplate() as MessageTemplate
        assertTrue(template.message.toString().contains("Settings"))
        assertEquals(2, template.actions.size)
        assertEquals("Set up on phone", template.actions[0].title.toString())
        // The setup action works only while the car is parked.
        assertTrue(template.actions[0].onClickDelegate!!.isParkedOnly)
    }

    @Test
    fun noPermissionShowsThePermissionMessage() {
        val c = controller()
        c.start(false)
        val template = nearby(c).onGetTemplate() as MessageTemplate
        assertEquals("Allow on phone", template.actions[0].title.toString())
        assertTrue(template.actions[0].onClickDelegate!!.isParkedOnly)
    }

    @Test
    fun noCurrentLocationWithoutThePermission() {
        val c = controller()
        c.start(true)
        c.start(false)
        c.start(true)
        assertTrue((nearby(c).onGetTemplate() as PlaceListMapTemplate).isCurrentLocationEnabled)
    }

    @Test
    fun layersScreenSelectsOneLayer() {
        val c = controller()
        c.start(true)
        val manager = carContext.getCarService(androidx.car.app.testing.TestScreenManager::class.java)
        manager.push(nearby(c))
        // The test does not push the layers screen. The test screen manager cannot pop a screen that
        // has no started lifecycle. The pop of the real screen manager returns to the list.
        val screen = LayersScreen(carContext, c)
        val template = screen.onGetTemplate() as ListTemplate
        val list = template.singleList!!
        assertEquals(listOf("Listings", "Events", "Campgrounds", "Places"), list.items.map { (it as Row).title.toString() })
        assertEquals(0, list.selectedIndex)
        list.onSelectedDelegate!!.sendSelected(2, done)
        assertEquals(Layer.CAMPGROUNDS, c.layer)
        assertTrue(manager.top is NearbyScreen)
    }

    @Test
    fun detailScreenHasFourRowsAtMostAndStartsNavigation() {
        val item = NearParser.parse(CarControllerTest.body(listOf(7))).items[0]
        val screen = DetailScreen(carContext, item, CarNotifier(carContext))
        val template = screen.onGetTemplate() as PaneTemplate
        val pane = template.pane
        assertTrue(pane.rows.size in 1..4)
        assertEquals("7 Car St", template.title.toString())
        assertEquals(listOf("Navigate", "Later"), pane.actions.map { it.title.toString() })
        click(pane.actions[0])
        val intents = carContext.startCarAppIntents
        assertEquals(1, intents.size)
        assertEquals(CarContext.ACTION_NAVIGATE, intents[0].action)
        assertEquals(Uri.parse("geo:40.570000,-111.860000"), intents[0].data)
    }

    @Test
    fun laterPostsAPhoneNotificationWithTheAppLink() {
        shadowOf(app).grantPermissions(Manifest.permission.POST_NOTIFICATIONS)
        val item = NearParser.parse(CarControllerTest.body(listOf(7))).items[0]
        val notifier = CarNotifier(carContext)
        assertTrue(notifier.later(item))
        val manager = app.getSystemService(android.app.NotificationManager::class.java)
        val posted = shadowOf(manager).allNotifications
        assertEquals(1, posted.size)
        val intent = shadowOf(posted[0].contentIntent).savedIntent
        assertEquals(Uri.parse("https://app.scoutguide.net/l/7"), intent.data)
        assertEquals(app.packageName, intent.`package`)
        assertNotNull(manager.getNotificationChannel("scout_car"))
    }

    @Test
    fun alertTapFindsTheCachedRow() {
        val item = NearParser.parse(CarControllerTest.body(listOf(7))).items[0]
        val intent = Intent(Intent.ACTION_VIEW).setData(CarNotifier.itemUri(item))
        assertNull(CarNotifier.itemFrom(intent))
        ItemCache.put(listOf(item))
        assertEquals(item, CarNotifier.itemFrom(intent))
        assertNull(CarNotifier.itemFrom(Intent(Intent.ACTION_VIEW).setData(Uri.parse("scoutcar://item/mail/7"))))
        assertNull(CarNotifier.itemFrom(Intent(Intent.ACTION_VIEW).setData(Uri.parse("https://app.scoutguide.net/l/7"))))
        assertNull(CarNotifier.itemFrom(Intent(Intent.ACTION_VIEW)))
    }

    @Test
    fun distanceUnits() {
        assertEquals(Distance.UNIT_FEET, carDistance(30).displayUnit)
        assertEquals(100.0, carDistance(30).displayDistance, 0.001)
        assertEquals(10.0, carDistance(0).displayDistance, 0.001)
        assertEquals(Distance.UNIT_MILES_P1, carDistance(1609).displayUnit)
        assertEquals(1.0, carDistance(1609).displayDistance, 0.01)
    }

    @Test
    fun pairLinkAsksBeforeItStoresACode() {
        val link = Intent(Intent.ACTION_VIEW, Uri.parse("https://app.scoutguide.net/car/pair#$token"))
        Robolectric.buildActivity(PairActivity::class.java, link).setup()
        assertNotNull(ShadowAlertDialog.getLatestAlertDialog())
        assertNull(app.getSharedPreferences("scout_car", 0).getString("code_sealed", null))
    }

    @Test
    fun pairLinkWithABadCodeShowsNoDialog() {
        ShadowAlertDialog.reset()
        val link = Intent(Intent.ACTION_VIEW, Uri.parse("https://evil.example/car/pair#$token"))
        Robolectric.buildActivity(PairActivity::class.java, link).setup()
        assertNull(ShadowAlertDialog.getLatestAlertDialog())
    }
}
