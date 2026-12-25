pluginManagement {
    val flutterSdkPath =
        run {
            val properties = java.util.Properties()
            // Flutter's Windows writer escapes backslashes but leaves drive colons
            // unescaped, which causes Android Lint PropertyEscape errors.
            val local = file("local.properties")
            val raw = local.readText()
            val escaped = Regex("(?m)^(?:sdk\\.dir|flutter\\.sdk)=[A-Za-z]:")
                .replace(raw) { it.value.dropLast(1) + "\\:" }
            if (raw != escaped) local.writeText(escaped)
            local.inputStream().use { properties.load(it) }
            val flutterSdkPath = properties.getProperty("flutter.sdk")
            require(flutterSdkPath != null) { "flutter.sdk not set in local.properties" }
            flutterSdkPath
        }

    val plugin = file("$flutterSdkPath/packages/flutter_tools/gradle")
    val sdk = groovy.json.JsonSlurper().parse(file("$flutterSdkPath/bin/cache/flutter.version.json")) as Map<*, *>
    if (sdk["frameworkVersion"] == "3.50.3" &&
        sdk["frameworkRevision"] == "493b58a7f990b9f69491a0116208c713946ece77"
    ) {
        // Flutter 3.50.3's Gradle plugin predates Kotlin's annotation target
        // migration and checks a non-null NDK fallback for null. Compile an
        // isolated copy, keeping the installed Flutter SDK intact.
        val localPlugin = file(".gradle/flutter-3.50.3/gradle")
        val hashes = mapOf(
            "src/main/kotlin/Deeplink.kt" to
                "5640A2F351C3130DA1C8D89A584F8503A9F163BC9DF2FD2F9EB28838C9FFE55C",
            "src/main/kotlin/FlutterPluginUtils.kt" to
                "D01C913F00E35277BBE32D531C46DEFEBC24DCE35CE95AFCA648DFC54D06951B",
            "src/main/kotlin/FlutterPlugin.kt" to
                "D1C7288FC4F90562CDD119D8EAAA1EB15E2FCA1FEB7B52E68A3AD1AA89439A9F",
            "src/main/kotlin/VersionFetcher.kt" to
                "D4445384754508A5E3E9758996DCC69969D63FDDA0F44409DC6C1F13915CAEF4",
            "src/main/kotlin/plugins/PluginHandler.kt" to
                "33F5F2172D80B7E6B2A2C0A35A925DB894965DA20FC61DAB4FECBCA70D0C94A8",
        )
        val inputs = listOf("build.gradle.kts", "settings.gradle.kts", "src")
        for (input in inputs) {
            for (source in plugin.resolve(input).walkTopDown().filter { it.isFile }) {
                val path = source.relativeTo(plugin).invariantSeparatorsPath
                val destination = localPlugin.resolve(path)
                val expected = hashes[path]
                var bytes = source.readBytes()
                if (expected != null) {
                    val original = bytes.decodeToString().replace("\r\n", "\n")
                    val hash = java.security.MessageDigest.getInstance("SHA-256")
                        .digest(original.encodeToByteArray())
                    check(java.util.HexFormat.of().withUpperCase().formatHex(hash) == expected) {
                        "Unexpected Flutter 3.50.3 source: $path. Verify the SDK before building."
                    }
                    val corrected = when (source.name) {
                        "Deeplink.kt" -> original.replace("@VisibleForTesting", "@param:VisibleForTesting")
                        "FlutterPluginUtils.kt" -> original.replace(
                            "if (ndkVersion != null) {\n                            pluginNdksMap[name] = ndkVersion\n                        }",
                            "pluginNdksMap[name] = ndkVersion"
                        )
                        // Gradle 9.9 deprecates enumerating all project properties.
                        // Read each existing option by name, including the SDK's
                        // dependency check flag, without changing any defaults.
                        "FlutterPlugin.kt", "VersionFetcher.kt" ->
                            Regex("""project\.properties\[([^\]]+)\]""").replace(original) {
                                "project.findProperty(${it.groupValues[1]})"
                            }
                        "PluginHandler.kt" -> original
                            .replace("Api\", pluginProject)", "Api\", project.dependencies.project(pluginProject.path))")
                            .replace(
                                "\"implementation\", dependencyProject)",
                                "\"implementation\", pluginProject.dependencies.project(dependencyProject.path))"
                            )
                        else -> error("Unhandled Flutter plugin source: $path")
                    }
                    check(corrected != original) { "Flutter plugin correction failed: $path" }
                    bytes = corrected.encodeToByteArray()
                }
                if (!destination.isFile || !destination.readBytes().contentEquals(bytes)) {
                    destination.parentFile.mkdirs()
                    destination.writeBytes(bytes)
                }
            }
        }
        includeBuild(localPlugin.absolutePath)
    } else {
        includeBuild(plugin.absolutePath)
    }

    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
}

plugins {
    id("dev.flutter.flutter-plugin-loader") version "1.0.0"
    id("com.android.application") version "9.5.3" apply false
    id("org.jetbrains.kotlin.android") version "2.4.20" apply false
}

include(":app")

// The Android build scripts in sqflite_sqlcipher 3.4.0 and 3.4.1 still use
// Groovy's deprecated space assignment. Adapt only that exact script, leaving
// the Pub cache, Java sources and SQLCipher dependencies unchanged.
val cipher = project(":sqflite_sqlcipher")
val upstream = cipher.projectDir
val script = upstream.resolve("build.gradle").readText().replace("\r\n", "\n")
val digest = java.security.MessageDigest.getInstance("SHA-256").digest(script.encodeToByteArray())
if (java.util.HexFormat.of().withUpperCase().formatHex(digest) ==
    "4B01F37E8576C358C5FF44382DFBBA81004DA1A0CBD6807DE86CAB604E637E9A"
) {
    val local = file(".gradle/sqflite_sqlcipher-3.4")
    val corrected = script.replace("group '", "group = '")
        .replace("version '", "version = '")
        .replace("namespace '", "namespace = '")
    local.mkdirs()
    val buildFile = local.resolve("build.gradle")
    if (!buildFile.exists() || buildFile.readText() != corrected) {
        buildFile.writeText(corrected)
    }
    for (source in upstream.resolve("src").walkTopDown().filter { it.isFile }) {
        val target = local.resolve(source.relativeTo(upstream))
        if (!target.exists() || !target.readBytes().contentEquals(source.readBytes())) {
            source.copyTo(target, overwrite = true)
        }
    }
    cipher.projectDir = local
}
