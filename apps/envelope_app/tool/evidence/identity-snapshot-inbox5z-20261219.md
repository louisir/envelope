# Android inbox5z 身份读取离线验证

2026 年 12 月 19 日 21:03（北京时间）。以下结论限于 Dart 主机测试和独立 JVM 回归。此次检查没有构建 APK、访问手机、调用真实 Android Keystore、连接验收集群或测量收发速度。

## 变更范围

同步刷新先读取恢复日志，完成待安装的账户恢复，再通过同一版本 Android 宿主的 `readIdentitySnapshot` 读取两份状态。保留单独读取接口供其他调用者使用。任一槽出错即中断，缺少宿主处理器也不自动重读。原有证书核验、身份修复、旧聊天迁移与数据库写入顺序保留。

同一次同步调用中的两个读取仅在别名、算法、密钥长度、分组模式和填充全相同时可复用一个 Keystore 句柄。每份记录仍单独解析、创建 Cipher、初始化并执行 doFinal。方法退出时解除局部句柄引用。没有跨调用复用。

## 验证结果

| 检查 | 结果 |
| --- | --- |
| Flutter 3.50.3、Dart 3.14.3，`flutter --no-version-check test --no-pub --reporter expanded --concurrency=1` | 203/203 通过。新增 4 项通道测试 |
| `flutter --no-version-check analyze --no-pub` | 首次提示测试文件有一处多余导入。移除该导入后复查无问题 |
| 同样的单并发参数，仅运行 [android_secure_store_test.dart](../../test/android_secure_store_test.dart) | 清理导入后 11/11 通过。包括空槽组合、通道错误、缺失处理器、计时白名单和原有单读接口 |
| Kotlin 2.4.21、JRE 21.0.10、JVM 目标 17、单处理器 | [IdentityReadCheck.kt](../../android/app/src/test/kotlin/com/iamlouis/envelope/IdentityReadCheck.kt) 对 [IdentityRead.kt](../../android/app/src/main/kotlin/com/iamlouis/envelope/IdentityRead.kt) 的 14 组组合检查全部通过，进程退出码 0 |
| Git 差异空白检查 | 已跟踪的 Android 源码及测试无报错 |

JVM 检查以无密钥材料的测试句柄验证同参数及五种单参数差异、四种空槽组合、跨调用隔离与三个故障位置。测试使用项目现有 Gradle 9.9.4 工具链配套的 Kotlin 编译器和标准库，独立编译上述两个 Kotlin 文件，再运行 `com.iamlouis.envelope.IdentityReadCheckKt`。Android 宿主的构建、设备提供程序行为和实际耗时仍需另验。

## 实测读数约定

私有实验包在在线自动同步的 `stored` 行附加匿名持续时间，单位为微秒。同一次同步内多条入库可共享计时。首轮加入启动时身份读取、非同步调用或缺测时不补值。

- `identity_recovery_us` 计恢复日志读取及需要执行的恢复。
- `identity_snapshot_us` 计合并调用的总耗时，包含平台通道和返回值处理。
- `identity_slot_us` 与 `identity_state_slot_us` 分别计宿主读取身份和多设备状态。两者已包含在合并调用中。`identity_key_lookup_us` 是上述两槽内加载句柄耗时之和，不应再次累加。
- `identity_apply_us` 计状态解析、必要修复与状态更新。`identity_legacy_us` 计数据库打开检查及旧存储处理。

## 源文件 SHA-256

以下路径相对于 `apps/envelope_app`，记录于 21:03:47。

| 文件 | SHA-256 |
| --- | --- |
| `android/app/src/main/kotlin/com/iamlouis/envelope/IdentityRead.kt` | `3A4095CB1338C670CEFD74450D841EEC60962A046CF7D134E0FFD801A2675E7D` |
| `android/app/src/main/kotlin/com/iamlouis/envelope/MainActivity.kt` | `7B323C428FE75F43A84B1F6C8DFDA6A0D10E1DCD27D9DB89B7568613F76DD5B8` |
| `android/app/src/test/kotlin/com/iamlouis/envelope/IdentityReadCheck.kt` | `77CEE23021C490A718AF1953266434D5DAFD163E7B5FBA64662A7BF65C496531` |
| `lib/android_secure_store.dart` | `6D2DB402C39E76EF723AE84105E9167C3C736076F865F659BD7A7FE1F4701295` |
| `lib/main.dart` | `468A4DECFE58ABDCBAAFD36051137796BEDE0871652712C1F5C1D1BCAFF4A32A` |
| `lib/private_lab.dart` | `275EE2BAF5C5EECCCF44CA1316ABBCDB088850F1B2F80FBF272B61EB958C2800` |
| `test/android_secure_store_test.dart` | `F98415339BDF8FE233039B8A7F66DE7B0B36A6EC0434E05CA869DD3ADC05EED7` |
