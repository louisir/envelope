# D7 四端安全与中断恢复

本目录仅供隔离实验。两个账户的管理端是 LG 和 Windows 虚拟机，关联端分别为 Windows 实机和摩托罗拉。身份、数据库、存储和双副本测试服务每批独立。Android 包名为 `com.iamlouis.envelope.sec07`，只提供 instrumentation，无启动页。Windows 不打开界面。

## 前置准备

- 按[现场规约](../../../docs/acceptance-lab.md)核实设备、排队、预约、锁、进程、磁盘和负载。每批手机操作前领取并开始 Envelope 票，确认剩余窗口足够。退出并核查手机、两端 Windows 及中继后放票。不要复用旧批次、业务账户、生产服务或在用户目录制造磁盘满。
- 使用全新的 `%LOCALAPPDATA%/Temp/Envelope-D7-*` 工作目录。按同一版本准备 arm64 Rust 动态库、去符号后的校验副本、Windows FFI 及带审计的独立 HA 实验程序，布局同 [D5](../history/README.md)。用项目锁定的 Flutter、.NET 8 和已配置的本地测试工具链。
- 用 `python -B tests/stage1_windows/security/build.py $work` 生成临时源码与 MSBuild targets。发布 `tests/stage1_windows/net01/Net01.csproj` 时指定 `-c Release -r win-x64 --no-self-contained "-p:CustomAfterMicrosoftCommonTargets=$work/probe.targets" --artifacts-path "$work/netobj" -o "$work/win/worker"`，复制匹配的 FFI 到 worker。故障点只编入临时副本。
- 用 `python -B tests/stage1_windows/net01/android/prepare.py $work --security` 生成手机工程。在该副本获取锁定依赖并构建 `flutter build apk --profile --no-pub --target-platform android-arm64 --dart-define=ENVELOPE_PRIVATE_LAB=true --dart-define=ENVELOPE_ADB_BRIDGE=false`。不得将实验包作为交付版本。

## 执行与复核

`security.py WORK OUT --host` 先跑四个 Windows 后台进程。实测先使用同级的全新输出目录和未用 VM 编号执行 `--vm NUMBER --probe`，如升级已有专用包，只能指定实测原包哈希 `--previous HASH`。核对冻结清单后，另取新编号和目录执行 `--vm NUMBER`。这两个入口均需在外层持有摩托罗拉队列票。控制器使用 sync 的现场保护和独立测试中继。测试不得触碰系统网络、时钟、生产 APK 或个人资料。

1. 双方向绑定，验证两台关联端不能批准其他设备。每轮每端发一条文本，每条三份独立投递。
2. 对真实 SQLCipher 库设置页上限，触发写入失败并恢复。对 Windows 在临时文件关闭后、替换前注入磁盘满 HRESULT。重新打开，核对旧数据并再发。
3. Android 在事务内删除一条测试记录并写入屏障，仅强停本次专用包。Windows 在加密替换前以 71 退出。重启后核对全量身份、名单、联系人、消息及方向。再发并重开，验证诊断导出和临时文件。
4. 清退后执行 `python -B check/review.py OUT WORK/win/worker/envelope_ffi.dll`，用匹配的原生库独立验签并核对双库。只生成新文件，不覆盖已留档结果。复核已有结果可直接调用模块的 `review(path, lib)`。原始命令日志包含合成测试正文，只在本地核验。
5. `check/ledger.py D7_ROOT` 只适用于本次记录，要求原始 catalog.json、首批 four、retest/four、各自冻结清单和独立核验结果。输出 JSON、CSV 及供 docs/validation 放置的 Markdown。它是分范围的历史证据索引，不替代统一候选的正式判分。

诊断宿主回归使用 Flutter 的 diagnostic_log_test、android_secure_store_test 以及 Windows.Tests 的 `--verify-vault`。不要调用会请求本人认证的解锁测试。
