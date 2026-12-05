pluginManagement {
    repositories {
        google {
            content {
                includeGroupByRegex("com\\.android.*")
                includeGroupByRegex("com\\.google.*")
                includeGroupByRegex("androidx.*")
            }
        }
        mavenCentral()
        gradlePluginPortal()
    }
}

dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
        // WebRTC SDK（io.github.webrtc-sdk）通过 mavenCentral 分发，
        // 若公司网络被墙，换成下面的 jitpack 备用源。
        // maven { url = uri("https://jitpack.io") }
    }
}

rootProject.name = "stxdesk"
include(":app")
