# 单设备补测入口

参见[当日记录](../../docs/validation/STREAM-20261230.md)及[四端实验约束](../../docs/acceptance-lab.md)。

## 设备及程序

使用 Windows 11 实机 U-W、Windows 11 虚拟机 V-W、LG U-A 和摩托罗拉 V-A。四个身份独立，不加入多设备账户。只使用独立的 `com.iamlouis.envelope.fil05` 包、私有临时根和空的实验双副本。Android 使用无 Launcher 的 instrumentation，Windows 运行无界面 worker。禁止指向真实聊天库、生产服务或其他应用的存储。

每一票开始前按项目流程检查队列状态、LG 整批时间、空闲进程、磁盘余量、负载、虚拟机身份和未使用的测试编号。摩托罗拉在队列确认交接后才允许操作。一票一批，包含单独预检。退出后查验所有工作进程，完成清退并立即归还票据。遇到设备争用或资源不足时让行。运行器不会替使用者领取票据。

- `stream/prepare.py` 和 `introductions/prepare.py` 各自需要新的私有 `Envelope-D5-*` 工作目录。以现有 D5 的 ARM64 和 Windows 原生库、私有中继、etcd 构建环境为前提。前者仅在实验包中用 seek 和限长读替换旧测试存储的整文件读取。后者不预填联系人，测试公开的临时介绍载荷。两个项目分别构建，不能混用候选哈希。
- Windows 构建 `guard-runner/Net01.csproj`，发布 win-x64 框架依赖版到该工作目录的 `win/worker`。Android 使用项目 Flutter 缓存，profile、arm64、`ENVELOPE_PRIVATE_LAB=true` 和 `ENVELOPE_ADB_BRIDGE=false`，核对 APK 中实际的原生库。测试程序不分发。
- 每个新候选新建输出父目录。参数按 `<工作目录> <新批目录> W normal --vm <新编号>`，预检另加 `--probe`，覆盖旧实验包时仅接受来源已核实的旧包哈希 `--previous`。候选与预检冻结记录不一致时重新预检。纯本机 `--host` 仅调试。
- `stream/streams.py` 以环境变量 `ENVELOPE_STREAM_MIB` 指定 64 或 256。1 GiB 选 `confirmed_streams.py` 及 1024。在线阶段每端发送一份 8 KiB 附件，核对清单、分片、落地 SHA-256 和重启后签收。离线阶段 LG 或摩托罗拉与 Windows 实机交换流式密封文件，只经 USB 传送测试密封件。1 GiB 回送采用每 16 MiB 一段的写入确认，整件仍需两端哈希相等。
- `introductions/introductions.py` 在四种方向各验证新会话、空轮询、回传通道中断、恢复、重复响应、过期载荷拒绝、重启联系人及传送附件。中断在隔离传输层注入，未更改系统网络。该入口不替代本人看清二维码或核对指纹。
- `replacement/replace.py` 先完成四端的小文件投递，再分别用可丢弃的四个账户留下待发件，确认之前和之后均冷重启检查数据库。Android 使用独立包的加密测试槽和 SQLCipher，Windows 经引擎恢复。Android 只模拟取消，未操作确认窗。
- 长批次使用既有 `ENVELOPE_D4_AUDIT=1` 采样。隔离中继首次观察的服务端时间仅供历史签收复核，仍核对原始记录摘要、签名及 300 秒时间限制。停机后执行 `retain_observations.py <工作目录> <成功批目录>`，只复制与同一私有集群和最终清单匹配的时间证据。

## 只读核对

用 `python -B tests/stage1_windows/check_supplement.py <实验原生库> <成功批目录> ...` 核对原始事件、固定候选、客户端状态和双副本。只接受已清退的四端批次，扫描两份 SQLite 的对应签收并用本批原生库验证签名。中途退出、诊断复算和单机预演不能替代完整结果。

`supplement_report.py` 在 13:08 台账的基础上读取五个批次，并与旧编号全集去重。第一次使用 `--write` 创建独立目录，复核时不带该参数。旧台账继续绑定原始版本，旧版 main.dart 的原始字节留在对应输出根的 `before-v13`。新旧客户端与测试入口分别记录，不能据此宣布统一发布候选通过。
