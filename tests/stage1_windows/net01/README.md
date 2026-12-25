# NET-01 实机通信入口

供已授权的四端隔离实验使用，依赖 Windows、ADB、两台指定手机和既有的 VM 管理通道。先读[七天计划](../../../docs/acceptance-7days.md)和[现场约束](../../../docs/acceptance-live.md)。旧现场、生产中继及生产身份不得接入。不要重放历史命令目录。

## 工作副本与预检

- 在当前用户的本地临时目录建立独立的 `Envelope-D1-*` 目录。按项目工具链编译同源的 Windows 与 Android arm64 FFI，准备 `win/worker`（本目录项目发布的白名单文件）、`win/rust/release`、`win/rust/debug/deps`（仅一个 ha_runtime 测试程序）和 `rust/aarch64-linux-android/release/libenvelope_ffi.so`。用本轮 NDK 的 llvm-strip 对后者的副本执行 --strip-unneeded，输出 `stripped.so`。勿使用发布密钥。
- 从仓库根目录运行 `python -B tests/stage1_windows/net01/android/prepare.py $work`。它在全新 `$work/phone` 中复制并精确检查源文件，创建独立调试签名包 `com.iamlouis.envelope.net01`。没有启动 Activity、导出控制服务或共享存储入口。身份用 Android Keystore 保护，每次初始化使用独立 SQLCipher 库。
- 在该副本使用仓库的 Flutter 运行 `flutter pub get --offline`，再运行 `flutter build apk --profile --no-pub --target-platform android-arm64 --dart-define=ENVELOPE_PRIVATE_LAB=true --dart-define=ENVELOPE_ADB_BRIDGE=false`。核对包名、隔离标志、原生库、控制器、Windows 工作文件、中继和 etcd 的哈希。当前设备及局域网地址为实验白名单，网络变化先重新审查，勿放宽为任意地址。
- 在新证据目录冻结清单和计划。每次运行都使用 `artifacts/acceptance` 下尚不存在的子目录。切勿覆盖旧计划或混用不同候选。Windows 无窗口运行，手机不需要点屏。手机安装子命令为 `mixed.py <work> <新目录> install`。升级本实验包时用 `--previous-hash` 指定已核对的旧包 SHA-256。它先确认进程空闲，校验安装结果，在空库运行本地样本并检查文本与画面。样本不计投递。

## 分批与复核

| 程序 | 参数及作用 |
|---|---|
| run.py | `<work>/win <新目录> --vm-run <新编号>`，VM 发往物理机。省略 VM 只做宿主诊断，不能算实机通过 |
| mixed.py | `<work> <新目录> <方向> <路径...>`，W-A 为物理机到 LG，A-W 为 LG 到物理机，A-A 为 LG 到摩托罗拉 |
| verify.py | `<已退场的批次目录> <本轮 Windows envelope_ffi.dll>`，只读核对，输出 JSON |

手机方向分三批，依次为 `mailbox direct`、`ackloss route`、`recovery`。每批独立启动私有中继，每条新消息使用独立身份。任一异常即停，先查验原始记录，再按七天计划决定是否允许复测。控制器通过 ADB 传递实验参数和同步命令，业务消息使用产品协议。直连使用限定来源的局域网 TCP，Windows 监听前有本机字节转发器。中继使用临时固定证书的 TLS 连接。故障仅注入本次实验连接，未模拟整机断网、掉电或故障域切换。

独立核对会重新验签、核对原密文摘要、检查每端重启后的记录、离屏消息组件和两份 SQLite 业务库。Android 额外检查文本在滚动视口内，记录像素摘要。接收端的离屏记录不覆盖人工触屏、前台可见性或系统通知。控制器按用例触发收取和重试检查，不覆盖系统后台定时唤醒。正式验收仍需按清单审查。

## 多设备与同伴镜像

每项使用两个独立实验账号，每个账号各有一台 Windows 和一部 Android。V-W 是虚拟机，V-A 是摩托罗拉，U-W 是物理机，U-A 是 LG。方向的首字母选 V 的发端，尾字母选 U 的主测目标。另一台 U 也收件，另一台 V 只显示同一条发件。私有中继测试程序提供一次性已绑定名册，绑定交互另验。

1. 在新批次上级目录冻结 `client-pair.json` 和对应的 `plan.json`。清单的 `worker`、`apk`、`etcd`、`relay`、`instrumentation` 分别记录工作文件、安装包、etcd、中继及本目录控制器源文件的 SHA-256。核对安装版本并先做空库离屏预检。
2. 每次只运行一项。用 `python -B tests/stage1_windows/net01/four.py <work> <新子目录> <方向> <路径> --vm-run <新编号>`，方向取 W-W、W-A、A-W 或 A-A，路径取 mailbox、direct、route、ackloss 或 recovery。先检查保护时段、共享任务、执行锁和空间。以 `--local-only` 代替 VM 参数时只能做本机诊断。
3. 发送前冻结三份独立信封。只给主测目标预置已签名的地址，其余目标独立查址。控制器并行通知全部目标，再收集结果。恢复用例只阻断主测目标的提交，保留另外两份的复制状态，重启发端后继续检查原件。
4. 退场后用 `python -B tests/stage1_windows/net01/verify_four.py <子目录> <同版 Windows envelope_ffi.dll>` 生成一次性 `verified.json`。核对三份收据与原件、名册、重启复读、方向和展示次数、双库水位。通过项保留原始记录，失败项和发送前中断单列。不可在原目录重新发件或覆盖证据。

### 并发签收

四端入口在私有测试中继设置 `ENVELOPE_NET01_CONCURRENT`。仅限本机双账号测试程序，生产服务没有该同步逻辑。direct 和 route 要求两份并发邮箱签收，另一份走 TCP。mailbox、ackloss 和 recovery 要求三份并发邮箱签收。接收端第一次请求到达后，测试中继最多等 4 秒让其他接收端到齐，随后交给原服务处理。超时的请求依然交给服务处理，但该项不能通过。

复核时检查 `candidate.json` 中的 `concurrent_receipts` 标志以及 `verified.json` 内同名字段。缺少该字段的历史用例不作为并发证据。`relay.log` 中每条 `NET01_RESULT` 含同一单调时钟下的到达、进入处理、返回时间。最早返回减去最晚进入必须大于零，等候放行的时间不计。核对服务端和客户端的设备路径与次数，每个目标只允许一次签收请求且必须为 200，其他请求出现 5xx 也拒绝通过。该指标只证明请求处理时间重叠，不衡量无同步等待时的自然到达率或性能。
