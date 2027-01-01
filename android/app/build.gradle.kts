plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

val copyWebAssets = tasks.register<Copy>("copyRedVaultWebAssets") {
    val rootRepo = rootProject.projectDir.parentFile
    from(rootRepo) {
        include(
            "manifest.json",
            "index.html",
            "style.css",
            "app.js",
            "browse.js",
            "publish.js",
            "engine.py",
            "publisher.py",
            "studio.py",
            "icon.png"
        )
    }
    into(layout.projectDirectory.dir("src/main/assets/www"))
    filesMatching(listOf("index.html", "app.js")) {
        filter { line ->
            line.replace("/_antigem/ui.css", "/_rv/ui.css")
                .replace("window.AntiGem", "window.RVHost")
        }
    }
}

val copyLauncherIcon = tasks.register<Copy>("copyLauncherIcon") {
    from(rootProject.projectDir.parentFile.resolve("icon.png"))
    into(layout.projectDirectory.dir("src/main/res/mipmap-xxxhdpi"))
    rename { "ic_launcher.png" }
}

tasks.named("preBuild") {
    dependsOn(copyWebAssets, copyLauncherIcon)
}

android {
    namespace = "com.redvault.app"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.redvault.app"
        minSdk = 24
        targetSdk = 34
        versionCode = 2002001
        versionName = "2.2.1"

        ndk {
            abiFilters += listOf("arm64-v8a")
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
        debug {
            applicationIdSuffix = ""
            isDebuggable = true
        }
    }

    packaging {
        jniLibs {
            useLegacyPackaging = true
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
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.activity:activity-ktx:1.9.3")
    implementation("androidx.webkit:webkit:1.12.1")
    implementation("androidx.work:work-runtime-ktx:2.10.0")
    implementation("io.github.junkfood02.youtubedl-android:library:0.18.1")
    implementation("io.github.junkfood02.youtubedl-android:ffmpeg:0.18.1")
}
