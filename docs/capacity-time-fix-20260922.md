# 2026-09-22 并发配置、Windows 本地时间与发布

本次承接 [互加与同步修复](ha-sync-fix-20260922.md)，统一版本 `v1.0.1.20260922184500.000`。源码保持 master；未切换正在运行的用户客户端。

## 原因与修改

- 原公共 HTTP 并发 4 是代码硬编码的保护值，不是在线人数或服务器硬件极限。前一版已分离业务与发现，但两组仍各为 4。本次默认每业务节点 **16 个业务请求 + 8 个发现请求**，`runtime.json` 的 `public_concurrency` 可覆盖；范围分别为 1–64、1–32，拒绝零值、超界和拼错的字段。修改后重启业务进程生效。繁忙仍有上限并返回 Retry-After。
- Nginx 公共 `/v2/` 入口连接上限从 8 增到 32，避免入口成为更低的瓶颈。现有每秒 30 请求/突发 60 保持；S2 的既有 stream 代理使 HTTP 层看到共享来源，32 是共享入口额度，不能称为每真实公网 IP 独立额度。
- 现场两节点均为 2 核；S1 内存 1608 MiB，S2 1019 MiB。修改前可用约 981/618 MiB。因此先四倍提高业务入口，复制准备仍单独限制 4 个操作、32 MiB 载荷预算；这不意味着仅 4 人能聊天，也不构成最大吞吐承诺。
- Windows 原 XAML 使用 `StringFormat={}{0:t}`，直接格式化从 Unix 毫秒恢复的 UTC `DateTimeOffset`，没有本地时区转换，并跟随系统短时间格式显示 AM/PM。现在统一先按操作系统本地时区转换，只改展示，不改存储时间和排序。
- 与 Android 聊天气泡规则对齐：当天 `HH:mm:ss.fff`；同年跨天 `MM-dd HH:mm:ss.fff`；跨年 `yyyy-MM-dd HH:mm:ss.fff`。空时间保持空白。消息和会话列表共用格式器，会话时间另起一行，避免挤压联系人名称。

## 验证

- 真实 HTTP 中间件测试 3/3：16 个业务请求同时在途，第 17 个返回 429；配置/状态/健康发现仍成功；发现满载不占业务名额；可配置值及边界验证通过。
- 真实三 etcd、双 HTTP/SQLite 集成 2/2（明确 include-ignored）：自动接管、提交、读取、结果与无多数拒绝通过。
- Windows Core 全部验证组通过；WPF 225 项通过，包含 UTC→UTC+8、已带偏移不重复转换、跨天/跨年、跨本地午夜、毫秒补零、英文区域以及两种实际 XAML 模板在常规/紧凑窗口下的显示检查。使用隔离示例数据，不访问用户的真实账户。
- Android release APK 重新编译并验证 APK 签名、更新清单签名。前一轮 Android HA 8 项测试已通过；本轮未修改 Dart 代码。两端 24 项 FFI 导入及协议对齐检查通过。
- 使用最终 Windows 包中同 SHA-256 的 Core/FFI 完成真实公网注册→发布互加→回应→取回→双方验签，并发发出 8 个取回请求，全部身份和签名验证通过，总流程约 20.3 秒。
- 升级前测试信封 `9a985ced-31aa-48a6-bed1-2ca5e1ab7be6` 在 commit 222 双副本保存；升级后读取同一密文并解密，再验证收件方签名 Delivered。独立 Rust 探针第一次提交回执遇到 HTTP 503；服务日志明确为 `NOT_READY: result changed concurrently`，随后重试成功。原始业务防并发守卫保留；客户端已有 NOT_READY 重发现重试。短时测试不替代长期负载验收。

## 部署

2026-09-22 18:51–18:52（UTC+8）先更新备用 S2，再更新主节点 S1。只重启 `envelope-ha.service`、语法检查后平滑重载 Nginx；etcd 和 Q 节点未变更。保留运行配置的原权限，服务仍以 envelope 用户运行。

- 版本目录：两台 `/opt/envelope-ha/releases/20260922-capacity`；`current` 指向此版本。
- 二进制 SHA-256：`7d161fdb0843159e77fc072fc42c6411c0fc4891f901525ba9e389f5a505696e`。
- 两台均读回 `business=16, discovery=8`、入口连接 32，日志确认新并发值。公网最终检查 S1/S2 均为新版本，applied=commit=227、持久性与控制面正常；后续写入会推进水位。
- 一致快照、旧指针、旧 runtime.json 和 Nginx 配置保存在两台 `/var/backups/envelope-ha/20260922-capacity/`。旧版 `/opt/envelope-ha/releases/20260922-ha-busy` 保留。回退必须同时恢复旧运行配置（旧程序拒绝新增配置字段），逐节点恢复旧链接和配置、检查 Nginx 后重载并启动；正常软件回退不覆盖数据库。
- 更新脚本包含失败自动回退；证据在 `artifacts/releases/v1.0.1.20260922184500.000/`。部署期间的合成身份私钥仅保存于忽略的 keys 目录，不进入包或源代码归档。

## 交付文件

- Windows 自包含 ZIP：`target/portable/Envelope-win-x64-20260922184500.000.zip`。
  SHA-256：`e5db9efc43b0a53822a68979ce8be75f1164f907cb201d0848bfaba2cd983aa8`。
- Android release APK：`apps/envelope_app/build/app/outputs/flutter-apk/envelope-v1.0.1.20260922184500.000-release.apk`。
  SHA-256：`69a0bf1ac41cd49c4690a1364c185288778c87feedb1f4865baf912ce5c6cf26`。
- 新 Windows 解压目录：`D:\portable\Envelope-win-x64-1.0.1.20260922184500.000`。用户当前运行的旧程序尚未关闭或替换；真实账户在新客户端中的界面体验仍需使用新版本确认。
