# 本机四端验收集群

使用 Windows、PowerShell 7 和项目锁定的离线 Cargo 环境。脚本在调用它的后台任务中前台运行，负责两个真实 HTTP/SQLite 业务副本、三个独立 etcd 进程和四个短期设备身份。服务仅绑定本机回环，最长约 24 小时。它只提供本机集成证据，跨主机容灾需另测。

## 新建

在仓库根目录执行。每次使用新编号。下方 `$newRunId` 表示已在控制器和安装脚本中分配全新身份及独立应用包的编号。命令示例针对默认存储路径，采用分盘布局时还应指定下文的构建和哈希。预检只核对目录和工具路径，不建目录、不启动进程。

```powershell
& ./scripts/start-acceptance-cluster.ps1 -RunId $newRunId -CheckOnly
& ./scripts/start-acceptance-cluster.ps1 -RunId $newRunId
```

启动命令会一直运行到关闭。调用方保留任务会话，另用独立受控任务检查就绪并运行 TLS 前端。

```powershell
$run = Join-Path $env:LOCALAPPDATA "EnvelopeAcceptance\$newRunId"
$ready = Join-Path $run 'cluster\ready.json'
if (-not (Test-Path -LiteralPath $ready -PathType Leaf)) { throw 'Fixture is not ready' }
python -B scripts/acceptance_tls.py $run
```

`ready.json` 在 S1 当选、S2 追平、两个签名名单复制完成和四端查询通过后生成。TLS 前端占用本机 38443、38444，写入 `config.json` 供客户端固定证书。旧前端仍在运行时不要启动第二份。手机、虚拟机和代理转发由外层调度器管理，启动集群本身不会访问设备。

运行目录仅允许当前用户、SYSTEM 和管理员访问。设备文件 `cluster/U-A.json` 等包含各自私钥，`lab.key` 为临时 TLS 私钥。不要输出、提交或归档这些文件。禁止把运行目录整体打包。账户根私钥和节点签名私钥不会写入设备文件。

## 分盘对照

2026-12-19 的 live04 复用了 live03 的同一个服务端测试程序。桌面状态、设备身份和 TLS 仍在本机私有目录。两个 SQLite 副本和三个 etcd 成员在仓库所在的另一块物理盘。这样可以观察服务端与本机全量存储同时写盘时的延迟，仍保持所有刷盘和复制要求。

同日下午的 live05 保持上述服务端程序与数据盘不变。这一轮的本机离屏客户端在仓库所在盘的 `.local-secrets/windows-live05` 从空库开始，包含进程事件、命令和加密状态。私有运行目录仍在原位置。启动脚本对两个目录限制访问权限并写入对应标记，控制器通过 `local_state(root)` 核对路径和标记。任一处缺失或不一致应停止，不得复制旧库、创建替代目录或回退读取其他轮次。不要归档该目录。虚拟机和产品默认路径不变。

2026-12-20 的 live06 首次使用 `cargo-contact-v1`，新建两个副本、三个控制成员、两套账户、四个设备身份与证书。启动器将本机离屏状态限制在 D 盘仓库的 `.local-secrets/windows-live06`。Android 用 `apps/envelope_app/tool/build-private-lab.ps1 -Mode profile -Offline -SixthLab` 构建 `com.iamlouis.envelope.lab6`，禁止借用旧包。见[本轮启动对账](../artifacts/acceptance/FOUR-20261220-AM/live06-init.json)。live01 至 live06 编号均已用过。

2026-12-21 的 live07 沿用固定哈希的 `cargo-contact-v1`。本机状态绑定 D 盘仓库下的 `.local-secrets/windows-live07`。使用 `-Mode profile -Offline -SeventhLab` 构建独立的 `com.iamlouis.envelope.lab7`。两个副本的初始水位均为 2，业务库存为零。live07 编号已用。旧 live06 配置已过期，历史时间点的签名复核仅用来核对[旧环境终态](../artifacts/acceptance/FOUR-20261221-AM/live06-offline.json)，不得用它恢复服务。

前台断网诊断沿用原有 TLS 证书、主机名和双端口。由 `acceptance_live.py --outage` 在本轮专属转发中断开指定来源的现有流并拒绝新连接。只切实验链路，不更改系统网络。针对 U-W，v22 验收程序仅在本次进程开启 `ENVELOPE_LAB_LOCAL_N3` 时将两个 TCP 连接改走本机回环 38445、38446，分别到原 TLS 的 38443、38444。其他设备仍走原端口。端口占用、就绪标志不符或转发提前退出必须停止。结束后检查两处专用回环和 LAN 转发均已退出。

新建时使用 `-SplitDiskFixtureHash` 和明确的构建目录。默认的 `cargo-live03` 对应 live04 与 live05 的历史版本，`-FixtureBuild cargo-contact-v1` 选择[已做首次并发回归的候选](../apps/envelope-server/tests/evidence/first-sender-contact-release-20261219.md)。启动器只从对应目录的 release/deps 选择唯一哈希匹配的 ha_runtime 程序。不得在已启动的轮次切换服务端。SHA-256 要和来源记录逐字一致。若服务端源码或目标版本变化，先独立构建和验证新产物。不要复用旧哈希声称新服务端已上线。

```powershell
# 复核历史版本时使用以下哈希。先选择从未使用的 $newRun，并独立核对 Android 包、客户端与身份隔离
$hash = 'F385003A68A5376B392BE2D64F47E6617FFAA6BE2B72F243C6FED0FCE8F45C7E'
& ./scripts/start-acceptance-cluster.ps1 -RunId $newRun -SplitDiskFixtureHash $hash -CheckOnly
# 预检通过且无冲突后，在单独的后台会话执行
& ./scripts/start-acceptance-cluster.ps1 -RunId $newRun -SplitDiskFixtureHash $hash
```

下一轮若需新建集群，使用下列命令预检候选。预检不建立目录，也不启动集群。正式新建前须满足上文身份、包和目录隔离条件。新建时在独立后台会话使用相同参数去掉 `-CheckOnly`。主程序或构建目录变化后重新核对来源和哈希。

```powershell
$hash = '201D41B0AB8FDCB0B49ECD846AA2569DF320572D057D463658F25D5E92518527'
& ./scripts/start-acceptance-cluster.ps1 -RunId $newRun -FixtureBuild cargo-contact-v1 -SplitDiskFixtureHash $hash -CheckOnly
```


启动器核对两盘的磁盘号，拒绝已有目录、重解析点和不匹配的程序。数据目录 `target/private-acceptance-<RunId>/ha-runtime-test/<数字>` 继承独立访问控制。该目录含实验数据库，保留用于离线对账。运行时禁止清理 target，交付报告只导出脱敏统计。检查 ready.json 的 db_root、两端 HTTP、回环 TLS、两份实际库存和各进程退出记录。分盘仍然共用同一台主机，不能用来证明跨主机容灾。

### live09 离线预备

12 月 22 日 [live08 实测](../artifacts/acceptance/FOUR-20261222-AM/README.md)已完成本轮速度诊断。退出四端后应用更新中断了回环服务，未生成正常停止记录。[独立复核](../artifacts/acceptance/FOUR-20261222-AM/after-update.json)确认原 PID 和监听已消失，双副本签收 3,132 份，未结 0。独立身份与实验密钥不可从旧目录恢复运行。保留 live08 原库、证据及 [inbox8b 与 Windows v28](../artifacts/acceptance/CLIENTS-20261222-DYNAMIC/candidate-inbox8b.json)，禁止用原编号重启或复制身份。

12 月 22 日下午的[候选清单](../artifacts/acceptance/PARALLEL-20261222-PM/candidate-inbox9a-v2.json)沿用 v28，手机使用独立包 `com.iamlouis.envelope.lab9`，由 `build-private-lab.ps1 -Mode profile -Offline -NinthLab -MaxWorkers 2` 构建。服务端更新为 `cargo-stage1-v2`，已通过[隔离运行时回归](../artifacts/acceptance/PARALLEL-20261222-PM/server-runtime-01.json)、[工具回归和启动器预检](../artifacts/acceptance/PARALLEL-20261222-PM/tool-review-live09-v2.json)。上午[原候选](../artifacts/acceptance/FOUR-20261222-AM/candidate-inbox9a.json)对应旧服务，仅供复核。[下午实测](../artifacts/acceptance/FOUR-20261222-PM/README.md)已完成 live09 建立、部署与零发送重启。CHECK87 后须按[最新现场](acceptance-live.md#现场与接续)复核原服务和原身份。以下是启用前的历史预检，已有目录会被拒绝，不得重跑。

```powershell
$manifest = Get-Content -Raw -LiteralPath artifacts/acceptance/PARALLEL-20261222-PM/candidate-inbox9a-v2.json | ConvertFrom-Json
$apk = Join-Path "$env:LOCALAPPDATA\EnvelopeAcceptance" $manifest.android
if ((Get-FileHash -LiteralPath $apk).Hash -ne $manifest.apk_sha256) { throw 'Unexpected APK' }
if ((Get-FileHash -LiteralPath ./scripts/start-acceptance-cluster.ps1).Hash -ne $manifest.cluster_launcher_sha256) { throw 'Unexpected launcher' }
& ./scripts/start-acceptance-cluster.ps1 -RunId live09 -FixtureBuild cargo-stage1-v2 -SplitDiskFixtureHash $manifest.server_sha256 -CheckOnly
```

本轮已执行以下步骤。启用前按[现场规则](acceptance-live.md#现场与接续)核实工作时间、预约、任务锁、空间、各端进程队列和端口，重新核对两台 Windows 完整部署清单及当前用户的 DPAPI 往返、两手机签名、包名和 USB 标识。确认新目录、实验包和标签均未占用。满足这些条件且有新测试目标时，才通过独立后台会话启动服务和回环 TLS。核实两个空库存、四个独立身份，执行 `live09 --four --prepare`，核清零发送和重启复读后才准备两手机积压。

## 对账和关闭

在发消息前、发送与回执排空后分别读取快照。四个发送端各发送一条文字会产生 12 个目标信封。

```powershell
$native = 'target/release/envelope_ffi.dll'
python -B scripts/acceptance_replica_audit.py --ready $ready --native $native --out "$run/baseline.json"
# 四端发送并收齐后执行，按实际规模调整预期信封数
python -B scripts/acceptance_replica_audit.py --ready $ready --native $native --baseline "$run/baseline.json" --expected-count 12 --out "$run/audit.json"
```

空基线应为两副本对齐且新增 0，退出码 1，不能计为验收通过。正式对账要求退出码 0，逐端检查签名、数量、来信和自身镜像。客户端的入库和可见时延另按 [性能计划](acceptance-latency.md) 取证。

短暂停测可退出测试客户端，保留本机集群会话。不要写入停止信号。恢复前确认在同一生存期内、进程仍存活、两副本状态可用并核对各端身份和计数器。暂停时间仍计入 24 小时。

决定结束时先停止发送并完成最终对账，在独立任务执行以下命令。

```powershell
& ./scripts/start-acceptance-cluster.ps1 -RunId $newRunId -Stop
```

停止命令只写指定集群的 `cluster/stop`，最多等 60 秒核对 `stopped.json` 的集群标识和最终复制水位。确认原启动任务成功退出。SQLite 与 etcd 文件保留在 `ready.json` 的 `db_root`，供离线复核。正常关闭或超时后签名材料随进程释放，旧数据库无法直接重启还原同一信任链。新轮次使用新目录、信任配置、设备身份和基线，不混用旧账户状态。
