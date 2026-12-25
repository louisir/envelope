allprojects {
    repositories {
        google()
        mavenCentral()
    }
}

val newBuildDir: Directory =
    rootProject.layout.buildDirectory
        .dir("../../build")
        .get()
rootProject.layout.buildDirectory.value(newBuildDir)

subprojects {
    val newSubprojectBuildDir: Directory = newBuildDir.dir(project.name)
    project.layout.buildDirectory.value(newSubprojectBuildDir)
}

// webview_flutter_android 4.13 declares its namespace in Gradle and repeats
// it in an otherwise empty manifest. AGP no longer supports the latter. Only
// redirect that exact empty manifest so a future plugin can add declarations.
project(":webview_flutter_android") {
    pluginManager.withPlugin("com.android.library") {
        val manifest = file("src/main/AndroidManifest.xml")
        val old = "<manifest package=\"io.flutter.plugins.webviewflutter\">\n</manifest>"
        if (manifest.isFile && manifest.readText().replace("\r\n", "\n").trim() == old) {
            extensions.configure<com.android.build.api.dsl.LibraryExtension> {
                sourceSets.getByName("main").manifest.srcFile(
                    rootProject.file("gradle/webview/AndroidManifest.xml")
                )
            }
        }
    }
}

subprojects {
    project.evaluationDependsOn(":app")
}

tasks.register<Delete>("clean") {
    delete(rootProject.layout.buildDirectory)
}
