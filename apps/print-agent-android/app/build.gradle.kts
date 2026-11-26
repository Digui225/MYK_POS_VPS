plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.osisgroup.printagent"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.osisgroup.printagent"
        minSdk = 24 // Android 7.0 (Ciontek Z100C)
        targetSdk = 34
        versionCode = 4
        versionName = "1.0.3"
        // La bibliothèque du fabricant n'existe qu'en 32 bits dans son SDK de démonstration
        ndk { abiFilters += listOf("armeabi-v7a") }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            // Signée avec la clé de debug tant qu'il n'y a pas de clé de publication
            signingConfig = signingConfigs.getByName("debug")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
    buildFeatures { buildConfig = true }
}

dependencies {
    testImplementation("junit:junit:4.13.2")
}
