// stxdesk 控制端 app 模块
//
// 签名配置：
//   开发用 debug.keystore（自动生成）
//   发布用 app/stxdesk-release.jks —— 不存在时自动跳过，不会阻塞 debug 构建。
//   ★ 密钥库不进版本控制（.gitignore 已排除 *.jks）。
plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
    // ★ 序列化编译器插件 —— 之前漏了这个！
    //
    // 症状：release 构建里点连接崩溃，日志是
    //   Serializer for class 'b' is not found.
    //   Please ensure that class is marked as '@Serializable'
    //   and that the serialization compiler plugin is applied.
    //
    // 根因：只有 kotlinx-serialization-json **运行时依赖**，
    // 没应用**编译器插件**。@Serializable 注解被完全忽略，
    // 编译器不会生成 serializer() 方法。
    // 运行时靠反射找 serializer，R8 把 DeviceRecord 混淆成 'b'
    // 之后自然找不到。
    id("org.jetbrains.kotlin.plugin.serialization")
}

import java.util.Properties

android {
    namespace = "com.stxdesk.remote"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.stxdesk.remote"
        minSdk = 24                 // WebRTC + Compose 的下限，覆盖到 Android 7
        targetSdk = 34
        versionCode = 110
        versionName = "0.1.10"

        // 默认信令地址，可在首页"高级设置"里覆盖（存 DataStore）
        buildConfigField("String", "DEFAULT_SIGNAL_HOST", "\"\"")  // 空：必须由用户在设置页填写
        buildConfigField("boolean", "DEFAULT_SIGNAL_TLS", "true")
        buildConfigField("int", "DEFAULT_SIGNAL_PORT", "443")

        ndk {
            // WebRTC 只提供 arm64-v8a / armeabi-v7a / x86_64
            abiFilters += listOf("arm64-v8a", "armeabi-v7a")
        }
    }

    // ---------- 签名 ----------
    //
    // ★ storeFile 的路径基准是 **app 模块目录**（client-android/app/），
    //   因为 Gradle 在这里用 file() 解析。写 "app/xxx.jks" 会变成
    //   client-android/app/app/xxx.jks（实测踩过，validateSigningRelease 报错）。
    val keystoreProps = rootProject.file("keystore.properties")
    val hasKeystore = keystoreProps.exists() &&
        runCatching {
            val p = Properties()
            keystoreProps.inputStream().use { p.load(it) }
            val f = file(p.getProperty("storeFile", "stxdesk-release.jks"))
            f.exists()
        }.getOrDefault(false)

    if (keystoreProps.exists()) {
        val props = Properties().apply { keystoreProps.inputStream().use { load(it) } }
        val ksFile = file(props.getProperty("storeFile", "stxdesk-release.jks"))
        signingConfigs {
            create("release") {
                storeFile = ksFile
                storePassword = props.getProperty("storePassword", "")
                keyAlias = props.getProperty("keyAlias", "stxdesk")
                keyPassword = props.getProperty("keyPassword", "")
                enableV1Signing = true      // Android 6 及以下
                enableV2Signing = true      // Android 7+
                enableV3Signing = true      // Android 9+
            }
        }
        println("[stxdesk] release signing: ${ksFile.path} (exists=${ksFile.exists()})")
    } else {
        println("[stxdesk] WARN: keystore.properties not found, release will be unsigned")
    }

    buildFeatures {
        compose = true
        buildConfig = true
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
            if (keystoreProps.exists() && hasKeystore) {
                signingConfig = signingConfigs.getByName("release")
            }
        }
        debug {
            isMinifyEnabled = false
            applicationIdSuffix = ".debug"
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
        isCoreLibraryDesugaringEnabled = true
    }

    kotlinOptions {
        jvmTarget = "17"
        freeCompilerArgs += listOf(
            "-opt-in=androidx.compose.foundation.ExperimentalFoundationApi",
            "-opt-in=androidx.compose.material3.ExperimentalMaterial3Api",
            "-opt-in=androidx.compose.animation.ExperimentalAnimationApi",
        )
    }

    packaging {
        resources {
            excludes += setOf(
                "META-INF/AL2.0",
                "META-INF/LGPL2.1",
                "META-INF/DEPENDENCIES",
                "META-INF/*.kotlin_module"
            )
        }
    }

    // 防止 WebRTC 的 .so 被压缩导致加载失败
    androidResources {
        noCompress += listOf("so", "dat", "bin")
    }

    lint {
        abortOnError = false
        checkReleaseBuilds = false
    }
}

dependencies {
    // ---------- Compose ----------
    val composeBom = platform("androidx.compose:compose-bom:2024.09.03")
    implementation(composeBom)
    androidTestImplementation(composeBom)

    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-graphics")
    implementation("androidx.compose.ui:ui-tooling-preview")
    implementation("androidx.compose.foundation:foundation")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-extended")
    implementation("androidx.activity:activity-compose:1.9.2")
    implementation("androidx.navigation:navigation-compose:2.8.0")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.8.6")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.8.6")
    debugImplementation("androidx.compose.ui:ui-tooling")

    // ---------- 核心 ----------
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.datastore:datastore-preferences:1.1.1")
    implementation("com.google.android.material:material:1.12.0")

    // ---------- WebRTC（官方预编译，含 SurfaceViewRenderer）----------
    // 125.6422.03 = Chromium M125 分支，Android 7+ 可用，含 H.264 硬解
    implementation("io.github.webrtc-sdk:android:125.6422.03")

    // ---------- 信令 WebSocket ----------
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("com.squareup.okhttp3:logging-interceptor:4.12.0")

    // ---------- JSON ----------
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.7.3")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")

    // ---------- 扫码（CameraX + ZXing core，无 WebView）----------
    val cameraX = "1.3.4"
    implementation("androidx.camera:camera-core:$cameraX")
    implementation("androidx.camera:camera-camera2:$cameraX")
    implementation("androidx.camera:camera-lifecycle:$cameraX")
    implementation("androidx.camera:camera-view:$cameraX")
    implementation("com.google.zxing:core:3.5.3")

    // ---------- 工具 ----------
    implementation("com.jakewharton.timber:timber:5.0.1")
    coreLibraryDesugaring("com.android.tools:desugar_jdk_libs:2.0.4")

    testImplementation("junit:junit:4.13.2")
    androidTestImplementation("androidx.test.ext:junit:1.2.1")
    androidTestImplementation("androidx.test.espresso:espresso-core:3.6.1")
}
