plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.serialization")
}

android {
    namespace = "com.scout.app"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.scout.app"
        minSdk = 26
        targetSdk = 34
        versionCode = 6
        versionName = "1.5"
    }

    signingConfigs {
        create("release") {
            // Persistent keystore: the android dir is mounted at /work inside the
            // build container, so the keystore lives at /work/keystore/scout.jks.
            // file() in the :app module resolves relative to app/, so use the
            // rootProject dir (the android root = /work) to reach keystore/scout.jks.
            // Sharing one signature across all builds lets updates install in place.
            storeFile = rootProject.file("keystore/scout.jks")
            storePassword = "scoutscout"
            keyAlias = "scout"
            keyPassword = "scoutscout"
        }
    }

    buildTypes {
        debug {
            isMinifyEnabled = false
            // Use the stable release key so assembleDebug also updates in place.
            signingConfig = signingConfigs.getByName("release")
        }
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.getByName("release")
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")

    // Android Auto: car notifications (CarAppExtender) + optional templated POI app
    implementation("androidx.car.app:app:1.4.0")
    implementation("androidx.car.app:app-projected:1.4.0") // Android Auto host

    // Location (FusedLocationProvider) for arrival detection
    implementation("com.google.android.gms:play-services-location:21.3.0")

    // Networking + JSON for BackendClient
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.7.3")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.9.0")

    // Google Navigation SDK (in-app phone turn-by-turn) — intentionally NOT
    // included: the map is the web UI's Leaflet map inside the WebView, and the
    // car leg uses the google.navigation: handoff (NavHandoff). GoogleNavProvider
    // remains a stub.
}
