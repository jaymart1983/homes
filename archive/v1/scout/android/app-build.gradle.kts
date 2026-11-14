// Dependency SNIPPET for the nav/relay scaffold. Merge into your module build.gradle.kts.
dependencies {
    // Android Auto: car notifications (CarAppExtender) + optional templated POI app
    implementation("androidx.car.app:app:1.4.0")
    implementation("androidx.car.app:app-projected:1.4.0") // Android Auto host

    // Location (FusedLocationProvider) for arrival detection
    implementation("com.google.android.gms:play-services-location:21.3.0")

    // Networking + JSON for BackendClient
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.7.3")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.9.0")

    // Google Navigation SDK (in-app phone turn-by-turn) — add per Google's setup:
    //   https://developers.google.com/maps/documentation/navigation/android-sdk
    // implementation("com.google.android.libraries.navigation:navigation:6.0.0")

    // Compose UI for the phone split-screen map/list lives in the app module.
}
