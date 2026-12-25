# Envelope App / 信封 App

Envelope / 信封的 Flutter 客户端。

Flutter client for Envelope.

当前角色 / Current roles:

```text
Android: current product client, using Rust C ABI, Android Keystore, SQLCipher,
QR intro bundles, P2P, multi-entry Envelope Server route retry / mailbox,
offline sealing, file preview / cache cleanup, local backup and recovery,
auto backup settings, release signing / update manifests, group flows, durable
fan-out outbox (including membership control events), persistent unread state,
and bounded mailbox poison quarantine / causal deferral.

Windows desktop: current WPF product client using the same Rust C ABI and wire
formats, with DPAPI-protected identity slots, encrypted state, P2P / mailbox,
offline sealing, group flows, durable fan-out outbox, and persistent unread
state. It does not proxy cryptography through envelope-cli.
```

Android mailbox reliability follows the Windows client policy: unknown senders
and deterministic authentication / payload failures are retained only as
bounded audit metadata and ACKed, while authenticated future-epoch group events
are durably retained in SQLCipher and retried after causal predecessors arrive.
The deferred raw queue is limited to 256 envelopes, 12 MiB per envelope,
64 MiB total, and seven days. Group membership-control fan-out uses stable
`group-event:<event_id>` logical IDs and stages the group mutation, event, and
all recipient ciphertext children in one transaction before network delivery.
Incoming group state, membership, event messages, and replay counters also
commit atomically; a failed database write leaves the event safe to retry.
Control recipients include pending / accepted invitees as well as active
members, so they do not miss the intervening epochs needed by causal retry.

`test/android_db_reliability_integration_test.dart` exercises the actual schema
and transactions with SQLite FFI: v11 / v13 migrations, injected write failures,
partial fan-out restart, replay rejection, deferred recovery, and queue pruning.
These host-side tests do not replace Android SQLCipher / device interruption
acceptance tests.

Android 构建使用 Flutter 3.50.3、Dart 3.14.3 和 JDK 21。项目锁定 Gradle 9.9.4、
AGP 9.5.3 和 Kotlin 2.4.20，编译平台为 Android API 37。可将 Flutter SDK 解压到仓库的
`.build/toolchains/flutter`，或向构建脚本传入 `-FlutterSdkRoot`。
直接使用 Flutter 时，请将这一版 SDK 的 `bin` 目录放在 PATH 最前面。
发布构建必须提供 `android/key.properties`，仅调试构建可使用调试签名。

The Android build uses Flutter 3.50.3, Dart 3.14.3 and JDK 21.
The wrapper uses Gradle 9.9.4 with AGP 9.5.3 and Kotlin 2.4.20. Install Android
SDK Platform 37 for compilation. The target SDK remains 36. Install the
SDK in `.build/toolchains/flutter` at the repository root or pass
`-FlutterSdkRoot` to the APK script. Put the same SDK's `bin` first on PATH
for direct Flutter commands. Release variants require `android/key.properties`.

`android/settings.gradle.kts` compiles isolated copies of the Flutter 3.50.3
Gradle plugin and the SQLCipher 3.4 Android module under `android/.gradle`.
It checks the affected source hashes before adapting Kotlin annotation targets,
Gradle property access, the NDK fallback and Groovy assignment syntax. The
WebView module uses a local empty manifest when its original manifest only
repeats the namespace. The SDK and Pub cache remain unchanged. Recheck these
workarounds when upgrading the dependencies.

每个 APK 只包含一个 ABI。构建脚本默认 `android-arm64`，可显式选择
`-TargetPlatform android-x64`。Gradle 会检查对应 Rust 库的 ELF 架构。
直接运行 `flutter build apk` 时，Flutter 默认会同时请求 ARM32、ARM64 和 x86_64。
项目识别这一默认组合时沿用单 ARM64 包并输出所选架构，其余多架构组合会被拒绝。
需要 x86_64 时必须传入 `--target-platform android-x64`。请先生成对应原生库。

Each APK targets one ABI. The build script defaults to `android-arm64`.
Pass `-TargetPlatform android-x64` to target x86_64. Gradle checks the ELF
architecture of the matching Rust library. When invoking Flutter directly,
build the native library first. Flutter's default three-platform list retains
the single ARM64 APK and logs its architecture. Other combinations are
rejected. For x86_64 use `--target-platform android-x64`.

常用命令从仓库根目录运行 / Common commands from the repository root:

```powershell
.\scripts\build-android-ffi.ps1
.\scripts\build-android-apk.ps1
.\scripts\build-android-apk.ps1 -TargetPlatform android-x64
.\scripts\build-android-apk.ps1 -Mode release
.\scripts\build-android-apk.ps1 -Mode release -EnableAdbBridge
.\scripts\verify-client-parity.ps1
.\scripts\build-client-pair.ps1
```

正式发布包使用 `-Mode release`，不要启用 ADB bridge；测试机自动化和 USB 调试包可以加 `-EnableAdbBridge`。

Official release packages use `-Mode release` without ADB bridge. Test-device automation and USB debugging builds may add `-EnableAdbBridge`.

APK 版本由构建脚本自动生成，格式为 `0.<构建次数>.<yyMMdd.HHmmss.fff>`，例如
`0.113.261009.114119.037`。时间戳使用北京时间，毫秒固定为三位。
Android 与 Windows 分别计数，本规则下的首次构建分别为 Android `113`、Windows `13`。
计数状态保存在仓库根目录的 `.build/client-version.json`，构建失败也保留已分配次数。
成对构建使用相同时间戳和各自的平台计数；APK 内部版本、界面版本、文件名和更新清单
包含完整版本号。Android `versionCode` 独立递增，以保持旧版 APK 的安装升级兼容性。

The build scripts generate versions as `0.<build_times>.<yyMMdd.HHmmss.fff>`;
for example, `0.113.261009.114119.037`. Timestamps use Asia/Shanghai time with
three millisecond digits. Android and Windows keep separate counters, with the
first builds under this scheme numbered `113` and `13` respectively. The state is stored in the
repository's `.build/client-version.json`; failed build attempts retain their
reserved counts. Paired builds share a timestamp and use each platform's own
count. APK versionName, displayed version, filename and update manifest retain
the full version. Android versionCode increases separately so older APKs can
still be upgraded.

直接使用 Flutter 时从本目录运行 / Run from this directory when using Flutter directly:

```powershell
flutter build apk --debug --target-platform android-arm64
flutter build apk --debug --target-platform android-x64
flutter run -d android
flutter test
flutter analyze
```

Windows 产品客户端是相邻目录中的 WPF 应用，应从仓库根目录使用
`.\scripts\build-windows-wpf.ps1` 构建；本 Flutter 工程的桌面分支仅保留为开发兼容代码，不代表 Windows 发布版。

The Windows product client is the WPF application in the sibling directory and
is built from the repository root with `.\scripts\build-windows-wpf.ps1`. The
desktop branch in this Flutter project remains development compatibility code,
not the Windows release client.

Android 恢复流程围绕“恢复词 + 本地备份文件”一次完成；本地备份文件保存在 `Download/Envelope/backups`，新备份由本机身份自加密，自动备份策略可在设置页配置。

Android recovery is centered on a single recovery phrase plus local backup file flow. Local backup files are stored under `Download/Envelope/backups`; new backups are self-encrypted with the local identity, and auto-backup policy is configurable in Settings.

Android 声明 `envelope://yourturn/open` 深链，并以 `application/vnd.westwardsoft.envelope`（兼容 `application/envelope`）接收系统文件 Intent。深链会打开“拆封”页；从文件管理器打开 `.envelope` 时会直接导入该 URI。尚未建立身份时，导入请求会保留到创建或恢复身份完成后再处理。

Android declares the `envelope://yourturn/open` deep link and accepts system file intents with `application/vnd.westwardsoft.envelope` (plus the legacy `application/envelope`). The deep link opens the Open tab; opening an `.envelope` file from a file manager imports that URI. If no identity exists yet, the import remains pending until identity creation or recovery finishes.

项目级状态和产品边界见 `../../README.md` 和 `../../docs/design.md`。

The project-level status and product boundaries are documented in `../../README.md` and `../../docs/design.md`.
