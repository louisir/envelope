import java.io.FileInputStream
import java.util.Base64
import java.util.Properties

plugins {
    id("com.android.application")
    // AGP 9 supplies Kotlin directly. Apply Flutter after the Android plugin.
    id("dev.flutter.flutter-gradle-plugin")
}

val releaseSigningPropertiesFile = rootProject.file("key.properties")
val releaseSigningProperties = Properties()
if (releaseSigningPropertiesFile.exists()) {
    FileInputStream(releaseSigningPropertiesFile).use {
        releaseSigningProperties.load(it)
    }
}
val hasReleaseSigningConfig = releaseSigningPropertiesFile.exists()
val dartDefines = (project.findProperty("dart-defines") as? String)
    ?.split(",")
    ?.mapNotNull { encoded ->
        runCatching {
            String(Base64.getDecoder().decode(encoded), Charsets.UTF_8)
        }.getOrNull()
    }
    ?.toSet()
    ?: emptySet()
val adbBridgeEnabled = "ENVELOPE_ADB_BRIDGE=true" in dartDefines
val labEnabled = "ENVELOPE_PRIVATE_LAB=true" in dartDefines
val secondLab = "ENVELOPE_SECOND_LAB=true" in dartDefines
val thirdLab = "ENVELOPE_THIRD_LAB=true" in dartDefines
val fourthLab = "ENVELOPE_FOURTH_LAB=true" in dartDefines
val fifthLab = "ENVELOPE_FIFTH_LAB=true" in dartDefines
val sixthLab = "ENVELOPE_SIXTH_LAB=true" in dartDefines
val seventhLab = "ENVELOPE_SEVENTH_LAB=true" in dartDefines
val eighthLab = "ENVELOPE_EIGHTH_LAB=true" in dartDefines
val ninthLab = "ENVELOPE_NINTH_LAB=true" in dartDefines
val selectedLabs = listOf(secondLab, thirdLab, fourthLab, fifthLab, sixthLab, seventhLab, eighthLab, ninthLab).count { it }
if (labEnabled || selectedLabs > 0) {
    // A repeated key with different values can make the Dart compiler
    // disagree with the native package or bridge selected here.
    val conflicting = dartDefines.map { it.substringBefore('=') }
        .filter { it.endsWith("_LAB") || it == "ENVELOPE_ADB_BRIDGE" }
        .groupingBy { it }.eachCount().any { it.value > 1 }
    if (conflicting) throw GradleException("Conflicting private lab definitions")
}
if (selectedLabs > 1) {
    throw GradleException("Private lab selectors are mutually exclusive")
}
if (selectedLabs > 0 && !labEnabled) {
    throw GradleException("Lab selection requires ENVELOPE_PRIVATE_LAB")
}
val labPackage = when {
    ninthLab -> "com.iamlouis.envelope.lab9"
    eighthLab -> "com.iamlouis.envelope.lab8"
    seventhLab -> "com.iamlouis.envelope.lab7"
    sixthLab -> "com.iamlouis.envelope.lab6"
    fifthLab -> "com.iamlouis.envelope.lab5"
    fourthLab -> "com.iamlouis.envelope.lab4"
    thirdLab -> "com.iamlouis.envelope.lab3"
    secondLab -> "com.iamlouis.envelope.lab2"
    else -> "com.iamlouis.envelope.lab"
}
if (labEnabled && adbBridgeEnabled) {
    throw GradleException("The private lab cannot expose the public ADB bridge")
}
val nativeAbi = when (val target = providers.gradleProperty("target-platform").orElse("android-arm64").get()) {
    "android-arm64" -> "arm64-v8a"
    "android-x64" -> "x86_64"
    "android-arm,android-arm64,android-x64" -> {
        logger.lifecycle("Flutter requested its default multi-ABI set. Envelope builds a single ARM64 APK.")
        "arm64-v8a"
    }
    else -> throw GradleException(
        "Unsupported Envelope target '$target'. Select --target-platform android-arm64 or android-x64."
    )
}

android {
    namespace = "com.iamlouis.envelope"
    compileSdk = 37
    buildToolsVersion = "36.1.0"
    ndkVersion = flutter.ndkVersion

    buildFeatures {
        buildConfig = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    defaultConfig {
        applicationId = if (labEnabled) labPackage else "com.iamlouis.envelope"
        // You can update the following values to match your application needs.
        // For more information, see: https://flutter.dev/to/review-gradle-config.
        minSdk = 24
        targetSdk = flutter.targetSdkVersion
        versionCode = flutter.versionCode
        versionName = flutter.versionName
        ndk {
            // Match the Rust FFI and Flutter engine, excluding dependency-only ABIs.
            abiFilters.clear()
            abiFilters.add(nativeAbi)
        }
        buildConfigField("boolean", "ENVELOPE_ADB_BRIDGE", adbBridgeEnabled.toString())
        buildConfigField("boolean", "ENVELOPE_PRIVATE_LAB", labEnabled.toString())
    }

    signingConfigs {
        create("release") {
            if (hasReleaseSigningConfig) {
                val storeFileValue = releaseSigningProperties["storeFile"]?.toString()
                    ?: throw GradleException("Missing storeFile in android/key.properties")
                storeFile = rootProject.file(storeFileValue)
                storePassword = releaseSigningProperties["storePassword"]?.toString()
                    ?: throw GradleException("Missing storePassword in android/key.properties")
                keyAlias = releaseSigningProperties["keyAlias"]?.toString()
                    ?: throw GradleException("Missing keyAlias in android/key.properties")
                keyPassword = releaseSigningProperties["keyPassword"]?.toString()
                    ?: throw GradleException("Missing keyPassword in android/key.properties")
            }
        }
    }

    buildTypes {
        if (labEnabled) {
            getByName("profile") {
                isDebuggable = true
                signingConfig = signingConfigs.getByName("debug")
            }
        }
        release {
            signingConfig = signingConfigs.getByName("release")
        }
    }
}

val nativeLibrary = layout.projectDirectory.file("src/main/jniLibs/$nativeAbi/libenvelope_ffi.so")
if (labEnabled) {
    tasks.matching { it.name == "preReleaseBuild" }.configureEach {
        doFirst { throw GradleException("Private lab builds cannot use release signing") }
    }
}
tasks.named("preBuild") {
    doFirst {
        val file = nativeLibrary.asFile
        if (!file.isFile) throw GradleException("Missing Envelope native library: $file")
        val header = file.inputStream().use { it.readNBytes(20) }
        val machine = if (nativeAbi == "arm64-v8a") 183 else 62
        if (header.size != 20 ||
            !header.copyOfRange(0, 6).contentEquals(byteArrayOf(0x7f, 69, 76, 70, 2, 1)) ||
            header[18].toInt() and 0xff != machine || header[19].toInt() != 0
        ) {
            throw GradleException("Invalid $nativeAbi ELF header: $file")
        }
    }
}

// A generic assemble/build invocation also selects release variants. Never
// infer signing policy from the command line or fall back to the debug key.
if (!hasReleaseSigningConfig) {
    tasks.matching { it.name == "preReleaseBuild" }.configureEach {
        doFirst {
            throw GradleException(
                "Missing Android release signing config. Run scripts/init-android-release-signing.ps1 first."
            )
        }
    }
}

dependencies {
    implementation("androidx.biometric:biometric:1.4.0")
}

kotlin {
    compilerOptions {
        jvmTarget = org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17
    }
}

flutter {
    source = "../.."
}
