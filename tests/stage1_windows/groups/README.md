# 四端群组通信验收

从仓库根目录执行。先读[实验保护规则](../../../docs/acceptance-lab.md)和[现场接续](../../../docs/acceptance-live.md)。每批四个独立身份。手机用隔离包内的 Flutter 处理器，Windows 用客户端引擎。ADB 和 SSH 只负责控制与取证。消息通过局域网发送，使用实验中继和独立存储。没有桌面操作。

## 准备

- 在本机临时目录新建 `Envelope-D2-*` 作为 `$work`。运行 `python -B tests/stage1_windows/net01/android/prepare.py $work --groups`，仅向副本注入群组入口，包名为 `com.iamlouis.envelope.grp02`。沿用 NET-01 实验配置构建 arm64 profile APK，保留打包时的原生库副本 `$work/stripped.so`。不使用正式签名。
- Windows 发布入口为 `tests/stage1_windows/net01/Net01.csproj`。将隔离发布结果和本次构建的 `envelope_ffi.dll` 放入 `$work/win/worker`。按 [bundle](../net01/four.py) 放置同源的 Windows Rust release 库、debug 下唯一的 ha_runtime 测试程序及仓库工具目录的 etcd。不要带入生产配置。
- 每个候选在 `artifacts/acceptance` 下新建空父目录 `$root`。先检查实时预约、进程、设备锁、容量及时间预算。示例中的两个 VM 编号是两个未用过的正整数，不能复用历史现场。若已有实验包，只能在确认旧包来源后用 `--previous` 指定旧哈希。

## 运行

```powershell
$groups = 'tests/stage1_windows/groups'
python -X utf8 -B "$groups/groups.py" $work "$root/zero" A normal --vm $probeNumber --probe
if ($LASTEXITCODE) { throw 'preflight' }
python -X utf8 -B "$groups/groups.py" $work "$root/normalA" A normal --vm $runNumber
if ($LASTEXITCODE) { throw 'preserve incomplete run' }
python -X utf8 -B "$groups/check/verify.py" "$root/normalA" "$work/win/worker/envelope_ffi.dll"
```

零发送预检清退后才写入 `freeze.json`。其后每个场景单独使用新目录和新编号。A 为 LG 建群，W 为 Windows 实机建群。主场景选择 normal、verified 或 consensus。追加 `--lifecycle` 时一次覆盖三种群的拒邀、资料变更和群主退群，位置参数仍填 normal。仅限本机的 `--host` 不计实机结果。

中断时保留已发信封和现场记录，先清退对账，不重放。离线检查会新建 `verified.json`，不覆盖已有文件。只读复核可导入 `check/verify.py` 中的 `check(folder, library)`，传入两个 Path 对象。原始跟踪、联系人、数据库和实验凭据仅限受保护的本地证据目录。
