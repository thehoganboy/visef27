plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

val depthManifestDir = layout.buildDirectory.dir("generated/depthManifest/assets")
val depthManifestAssets by tasks.registering(Copy::class) {
    from(rootProject.file("../models/manifest.json"))
    rename { "depth-model-manifest.json" }
    into(depthManifestDir)
}
tasks.named("preBuild") { dependsOn(depthManifestAssets) }

android {
    namespace = "com.horuseyes.app"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.horuseyes.app"
        minSdk = 26
        targetSdk = 34
        versionCode = 1
        versionName = "2.0"

        testInstrumentationRunner = "com.horuseyes.app.vision.DepthSmokeInstrumentation"
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }
        debug {
            isDebuggable = true
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    buildFeatures {
        viewBinding = true
    }

    androidResources {
        noCompress.add("onnx")
    }

    sourceSets.getByName("main").assets.srcDir(depthManifestDir)
    sourceSets.getByName("test").resources.srcDir(rootProject.file("../tests"))
    sourceSets.getByName("androidTest").assets.srcDir(rootProject.file("../tests/fixtures/he003"))
    // The JVM tests exercise the coordinator and PCM writer with an injected sink.
    testOptions.unitTests.isReturnDefaultValues = true
}

dependencies {
    testImplementation("junit:junit:4.13.2")
    testImplementation("com.google.code.gson:gson:2.10.1")

    // CameraX 1.3.4
    val cameraxVersion = "1.3.4"
    implementation("androidx.camera:camera-core:$cameraxVersion")
    implementation("androidx.camera:camera-camera2:$cameraxVersion")
    implementation("androidx.camera:camera-lifecycle:$cameraxVersion")
    implementation("androidx.camera:camera-view:$cameraxVersion")

    // ONNX Runtime Mobile
    implementation("com.microsoft.onnxruntime:onnxruntime-android:1.17.0")

    // Kotlin Coroutines
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.7.3")

    // AndroidX & UI Components
    implementation("androidx.core:core-ktx:1.12.0")
    implementation("androidx.appcompat:appcompat:1.6.1")
    implementation("com.google.android.material:material:1.11.0")
    implementation("androidx.constraintlayout:constraintlayout:2.1.4")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.7.0")
}

// The offline replay is explicit and is an input to the test cache key.
tasks.withType<org.gradle.api.tasks.testing.Test>().configureEach {
    inputs.property("he008RunReplay", System.getenv("HE008_RUN_REPLAY") ?: "0")
    if (System.getenv("HE008_RUN_REPLAY") == "1") testLogging.showStandardStreams = true
}
