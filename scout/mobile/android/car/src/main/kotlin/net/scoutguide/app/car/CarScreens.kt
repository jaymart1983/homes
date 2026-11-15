// setTitle and setHeaderAction work on each Car API level. Their replacement setHeader needs a newer host.
// The app declares minCarApiLevel 1, so it keeps the old functions.
@file:Suppress("DEPRECATION")

package net.scoutguide.app.car

import android.content.Intent
import android.net.Uri
import android.text.SpannableString
import android.text.Spanned
import androidx.car.app.CarContext
import androidx.car.app.CarToast
import androidx.car.app.HostException
import androidx.car.app.Screen
import androidx.car.app.model.Action
import androidx.car.app.model.ActionStrip
import androidx.car.app.model.CarLocation
import androidx.car.app.model.Distance
import androidx.car.app.model.DistanceSpan
import androidx.car.app.model.ItemList
import androidx.car.app.model.ListTemplate
import androidx.car.app.model.MessageTemplate
import androidx.car.app.model.Metadata
import androidx.car.app.model.Pane
import androidx.car.app.model.PaneTemplate
import androidx.car.app.model.ParkedOnlyOnClickListener
import androidx.car.app.model.Place
import androidx.car.app.model.PlaceListMapTemplate
import androidx.car.app.model.PlaceMarker
import androidx.car.app.model.Row
import androidx.car.app.model.Template
import kotlin.math.roundToInt

internal fun layerLabel(layer: Layer): Int = when (layer) {
    Layer.LISTINGS -> R.string.scout_car_layer_listings
    Layer.EVENTS -> R.string.scout_car_layer_events
    Layer.CAMPGROUNDS -> R.string.scout_car_layer_campgrounds
    Layer.PLACES -> R.string.scout_car_layer_places
}

/** Distance of a row in US units: feet below 0.1 mile, else miles with one decimal place. */
internal fun carDistance(metres: Int): Distance {
    val feet = metres * 3.28084
    return if (feet < 528.0) {
        Distance.create(((feet / 10).roundToInt() * 10).toDouble().coerceAtLeast(10.0), Distance.UNIT_FEET)
    } else {
        Distance.create(metres / 1609.344, Distance.UNIT_MILES_P1)
    }
}

/**
 * Screen 1, Nearby. A PlaceListMapTemplate: the host draws the map, the car position and one marker
 * for each row. The list has 6 rows at most. No photo, no web content.
 */
class NearbyScreen(
    carContext: CarContext,
    private val controller: CarController,
    private val notifier: CarNotifier,
    private val location: CarLocationSource,
) : Screen(carContext) {

    init {
        controller.onChange = { invalidate() }
    }

    override fun onGetTemplate(): Template = when (val state = controller.state) {
        ScreenState.NoToken -> setupMessage(R.string.scout_car_msg_no_token)
        ScreenState.TokenRefused -> setupMessage(R.string.scout_car_msg_token_refused)
        ScreenState.NoLocation -> permissionMessage()
        ScreenState.Loading -> list().setLoading(true).build()
        is ScreenState.Ready -> list().setItemList(rows(state.items, R.string.scout_car_msg_empty)).build()
        is ScreenState.Error -> list().setItemList(
            rows(
                emptyList(),
                if (state.failure == Failure.NETWORK) R.string.scout_car_msg_no_network else R.string.scout_car_msg_error,
            ),
        ).build()
    }

    private fun list(): PlaceListMapTemplate.Builder =
        PlaceListMapTemplate.Builder()
            // The title stays the same for one layer. A new title is a new template step.
            .setTitle(carContext.getString(layerLabel(controller.layer)))
            .setHeaderAction(Action.APP_ICON)
            .setActionStrip(
                ActionStrip.Builder()
                    .addAction(
                        Action.Builder()
                            .setTitle(carContext.getString(R.string.scout_car_action_layers))
                            .setOnClickListener { screenManager.push(LayersScreen(carContext, controller)) }
                            .build(),
                    )
                    .build(),
            )
            // The host draws the car position only when the app has the location permission.
            .setCurrentLocationEnabled(controller.hasLocationPermission)
            // The host shows a refresh button. A person refresh is not a template step.
            .setOnContentRefreshListener { controller.onUserRefresh() }

    private fun rows(items: List<NearItem>, emptyText: Int): ItemList {
        val builder = ItemList.Builder().setNoItemsMessage(carContext.getString(emptyText))
        for (item in items.take(MAX_ROWS)) builder.addItem(row(item))
        return builder.build()
    }

    private fun row(item: NearItem): Row {
        // The first character is a placeholder. The host draws the distance in its place.
        val tail = CarText.rowText(item)
        val text = SpannableString(if (tail.isEmpty()) " " else "  ·  $tail")
        text.setSpan(DistanceSpan.create(carDistance(item.distanceM)), 0, 1, Spanned.SPAN_INCLUSIVE_INCLUSIVE)
        val marker = PlaceMarker.Builder()
        CarText.markerLabel(item)?.let { marker.setLabel(it) }
        return Row.Builder()
            .setTitle(CarText.rowTitle(item))
            .addText(text)
            .setMetadata(
                Metadata.Builder()
                    .setPlace(Place.Builder(CarLocation.create(item.lat, item.lon)).setMarker(marker.build()).build())
                    .build(),
            )
            .setOnClickListener { screenManager.push(DetailScreen(carContext, item, notifier)) }
            .build()
    }

    private fun setupMessage(text: Int): Template =
        MessageTemplate.Builder(carContext.getString(text))
            .setTitle(carContext.getString(R.string.scout_car_app_name))
            .setHeaderAction(Action.APP_ICON)
            .addAction(
                Action.Builder()
                    .setTitle(carContext.getString(R.string.scout_car_action_setup))
                    .setOnClickListener(
                        ParkedOnlyOnClickListener.create {
                            notifier.setup()
                            CarToast.makeText(carContext, R.string.scout_car_toast_phone, CarToast.LENGTH_LONG).show()
                        },
                    )
                    .build(),
            )
            .addAction(retryAction())
            .build()

    private fun permissionMessage(): Template =
        MessageTemplate.Builder(carContext.getString(R.string.scout_car_msg_no_location))
            .setTitle(carContext.getString(R.string.scout_car_app_name))
            .setHeaderAction(Action.APP_ICON)
            .addAction(
                Action.Builder()
                    .setTitle(carContext.getString(R.string.scout_car_action_allow))
                    .setOnClickListener(
                        ParkedOnlyOnClickListener.create {
                            // The permission dialog opens on the phone, not on the car screen.
                            carContext.requestPermissions(CarLocationSource.PERMISSIONS) { _, _ -> recheck() }
                            CarToast.makeText(carContext, R.string.scout_car_toast_phone, CarToast.LENGTH_LONG).show()
                        },
                    )
                    .build(),
            )
            .addAction(retryAction())
            .build()

    private fun retryAction(): Action =
        Action.Builder()
            .setTitle(carContext.getString(R.string.scout_car_action_retry))
            .setOnClickListener { recheck() }
            .build()

    private fun recheck() {
        controller.start(location.hasPermission())
        location.start()
        invalidate()
    }

    companion object {
        /** The library default for a place list. The host ignores each row above its limit. */
        const val MAX_ROWS = 6
    }
}

/** Screen 2, Layers. One layer is active at a time. */
class LayersScreen(carContext: CarContext, private val controller: CarController) : Screen(carContext) {

    override fun onGetTemplate(): Template {
        val layers = Layer.entries
        val list = ItemList.Builder()
        for (layer in layers) {
            list.addItem(Row.Builder().setTitle(carContext.getString(layerLabel(layer))).build())
        }
        list.setSelectedIndex(layers.indexOf(controller.layer))
        list.setOnSelectedListener { index ->
            layers.getOrNull(index)?.let { controller.selectLayer(it) }
            screenManager.pop()
        }
        return ListTemplate.Builder()
            .setTitle(carContext.getString(R.string.scout_car_title_layers))
            .setHeaderAction(Action.BACK)
            .setSingleList(list.build())
            .build()
    }
}

/** Screen 3, Detail. A pane with 4 rows at most and the actions "Navigate" and "Later". */
class DetailScreen(
    carContext: CarContext,
    private val item: NearItem,
    private val notifier: CarNotifier,
) : Screen(carContext) {

    override fun onGetTemplate(): Template {
        val pane = Pane.Builder()
        for (row in CarText.detailRows(item)) {
            pane.addRow(Row.Builder().setTitle(carContext.getString(label(row.label))).addText(row.value).build())
        }
        pane.addAction(
            Action.Builder()
                .setTitle(carContext.getString(R.string.scout_car_action_navigate))
                .setOnClickListener { navigate() }
                .build(),
        )
        pane.addAction(
            Action.Builder()
                .setTitle(carContext.getString(R.string.scout_car_action_later))
                .setOnClickListener {
                    val text = if (notifier.later(item)) R.string.scout_car_toast_later else R.string.scout_car_msg_error
                    CarToast.makeText(carContext, text, CarToast.LENGTH_SHORT).show()
                }
                .build(),
        )
        return PaneTemplate.Builder(pane.build())
            .setTitle(CarText.detailTitle(item))
            .setHeaderAction(Action.BACK)
            .build()
    }

    /** Give the point to the navigation app of the car screen (Google Maps). */
    private fun navigate() {
        try {
            carContext.startCarApp(Intent(CarContext.ACTION_NAVIGATE, Uri.parse(CarText.navUri(item))))
        } catch (e: HostException) {
            CarToast.makeText(carContext, R.string.scout_car_toast_no_maps, CarToast.LENGTH_LONG).show()
        } catch (e: SecurityException) {
            CarToast.makeText(carContext, R.string.scout_car_toast_no_maps, CarToast.LENGTH_LONG).show()
        }
    }

    private fun label(label: DetailLabel): Int = when (label) {
        DetailLabel.PRICE -> R.string.scout_car_row_price
        DetailLabel.ADDRESS -> R.string.scout_car_row_address
        DetailLabel.SIZE -> R.string.scout_car_row_size
        DetailLabel.STATUS -> R.string.scout_car_row_status
        DetailLabel.PLACE -> R.string.scout_car_row_place
        DetailLabel.WHEN -> R.string.scout_car_row_when
        DetailLabel.WHERE -> R.string.scout_car_row_where
        DetailLabel.TYPE -> R.string.scout_car_row_type
    }
}
