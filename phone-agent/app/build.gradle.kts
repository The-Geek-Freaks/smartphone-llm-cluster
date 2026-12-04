import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins { id("com.android.application"); id("org.jetbrains.kotlin.android") }
android {
    namespace = "com.herd.phoneagent"
    compileSdk = 36
    defaultConfig { applicationId = "com.herd.phoneagent"; minSdk = 24; targetSdk = 36; versionCode = 9; versionName = "9.0-p2p" }
}
kotlin { compilerOptions { jvmTarget.set(JvmTarget.JVM_1_8) } }
dependencies { testImplementation("junit:junit:4.13.2") }
