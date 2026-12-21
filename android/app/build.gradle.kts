plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.android)
    alias(libs.plugins.kotlin.compose)
    alias(libs.plugins.chaquopy)
}

// One stable CI signing key for both debug and release so device updates install in place.
// Set through the SOLUS_KEYSTORE/SOLUS_STORE_PASSWORD/SOLUS_KEY_ALIAS/SOLUS_KEY_PASSWORD env vars (repo secrets in CI);
// local builds without them fall back to the default debug key.
val ciKeystore = providers.environmentVariable("SOLUS_KEYSTORE").orNull?.takeIf { it.isNotEmpty() }

android {
    namespace = "dev.solus.app"
    compileSdk = 35

    defaultConfig {
        applicationId = "dev.solus.app"
        minSdk = 30
        targetSdk = 34
        versionCode = 2
        versionName = "0.2.0"
        ndk { abiFilters += setOf("arm64-v8a") } // phone-only build; keeps the embedded Python small
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    signingConfigs {
        if (ciKeystore != null) {
            create("ci") {
                storeFile = file(ciKeystore!!)
                storePassword = providers.environmentVariable("SOLUS_STORE_PASSWORD").orNull
                keyAlias = providers.environmentVariable("SOLUS_KEY_ALIAS").orNull
                keyPassword = providers.environmentVariable("SOLUS_KEY_PASSWORD").orNull
            }
        }
    }

    buildTypes {
        debug {
            if (ciKeystore != null) signingConfig = signingConfigs.getByName("ci")
        }
        release {
            // Sideload build: shrunk, signed with the stable CI key when present, else the local debug key.
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            signingConfig = if (ciKeystore != null) signingConfigs.getByName("ci") else signingConfigs.getByName("debug")
        }
    }

    buildFeatures { compose = true }
}

kotlin { jvmToolchain(17) }

// The agent's Python package is the repo's solus/ directory; copy it in at build time so there is one source of truth.
val copyAgent = tasks.register<Copy>("copyAgent") {
    from("../../solus") { into("solus") }
    into(layout.buildDirectory.dir("pysrc"))
}
tasks.matching { it.name.endsWith("PythonSources") || it.name.endsWith("PythonRequirements") }.configureEach { dependsOn(copyAgent) }

// Chaquopy installs the app's Python requirements with a HOST interpreter, and
// fpdf2 needs 3.11 or newer. The default is whatever `python3` is on PATH, so
// on a box whose system Python is 3.10 the build dies inside pip with
//   ERROR: Package 'fpdf2' requires a different Python: 3.10.12 not in '>=3.11'
// which never says where the interpreter came from. Point SOLUS_BUILD_PYTHON
// at a 3.11+ interpreter to choose it; a wrong one fails here, with the reason,
// instead of there with a pip trace. Unset is fine and is what CI does: it
// keeps the default and prints what that default needs.
val buildPythonPath = providers.environmentVariable("SOLUS_BUILD_PYTHON").orNull
val buildPythonChecked: String? = buildPythonPath?.let { path ->
    if (!file(path).canExecute()) {
        throw GradleException(
            "SOLUS_BUILD_PYTHON=$path is not an executable file. Point it at " +
                "a Python 3.11+ interpreter: Chaquopy runs the build-time pip " +
                "with it and fpdf2 requires 3.11+.")
    }
    // plain ProcessBuilder: Gradle's exec provider will not let a script
    // capture the output of a command it runs at configuration time
    val proc = ProcessBuilder(path, "-c",
        "import sys; print('%d.%d' % sys.version_info[:2])")
        .redirectErrorStream(true).start()
    val shown = proc.inputStream.bufferedReader().readText().trim()
    val rc = proc.waitFor()
    val major = shown.substringBefore('.').toIntOrNull() ?: 0
    val minor = shown.substringAfter('.', "").toIntOrNull() ?: 0
    if (rc != 0 || major < 3 || (major == 3 && minor < 11)) {
        throw GradleException(
            "SOLUS_BUILD_PYTHON=$path is Python $shown, and Chaquopy's " +
                "build-time pip needs 3.11 or newer because fpdf2 requires " +
                "it. Unset SOLUS_BUILD_PYTHON to use the python3 on PATH, or " +
                "point it at a 3.11+ interpreter.")
    }
    path
}
if (buildPythonChecked == null) {
    logger.lifecycle(
        "chaquopy: SOLUS_BUILD_PYTHON is unset, so the host pip uses the " +
            "python3 on PATH. That interpreter must be 3.11+ or newer " +
            "(fpdf2 requires it); set SOLUS_BUILD_PYTHON to choose one.")
}

chaquopy {
    defaultConfig {
        version = "3.12"
        buildPythonChecked?.let { buildPython = listOf(it) }
        pip {
            install("httpx>=0.27")
            install("PyYAML>=6.0")
            install("fpdf2>=2.7")
            install("pypdf>=4.0")
            // FreeType at 16 KB page alignment (#37). Pillow's Android wheel requires
            // chaquopy-freetype, and Chaquopy's published 2.9.1-2 links libfreetype.so
            // at 4 KB, which an Android 15+ device on 16 KB pages refuses to load. The
            // wheel in android/wheels/ is the same 2.9.1 source rebuilt with
            // -Wl,-z,max-page-size=16384; docs/ANDROID-BUILD.md says how it is built,
            // checked and licensed, and backend/tests/test_android_16kb.py holds the pin.
            options("--find-links", rootProject.file("wheels").absolutePath)
            install("chaquopy-freetype==2.9.1.post3")
        }
    }
    sourceSets {
        getByName("main") { srcDir(layout.buildDirectory.dir("pysrc")) }
    }
}

dependencies {
    implementation(project(":core"))
    implementation(platform(libs.compose.bom))
    implementation(libs.compose.ui)
    implementation(libs.compose.material3)
    implementation(libs.androidx.activity.compose)
    implementation(libs.kotlinx.coroutines.android)
    implementation(libs.okhttp)
    implementation(libs.commonmark)
    implementation(libs.commonmark.ext.gfm.tables)
    implementation(libs.commonmark.ext.gfm.strikethrough)
}
