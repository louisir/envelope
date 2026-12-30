# 第一阶段集中收尾运行器

仅用于项目专用实验环境。先核对[保护要求](../../../docs/acceptance-lab.md)、[窗口和设备占用](../../../docs/acceptance-live.md)和 [D7 隔离构建](../automatic/README.md)。使用 D7 已核对的 Windows 后台程序、同版 FFI、私有实验中继和三个临时 etcd。不得给正式应用或生产服务传入本目录的测试输入。

- 所有手机操作前在外层领取并开始 Envelope 的摩托罗拉票，复核整段 LG 时段、预约、任务锁、两部手机、虚拟机与本机。每票只做一个批次，退出后检查两部手机和两台 Windows 的专用进程，确认清退再释放票。实验包固定为 `com.iamlouis.envelope.ab07`。所有脚本均不申请桌面焦点。
- 工作区为本机临时目录下全新 `Envelope-D7-*`，输出目录使用 `artifacts/acceptance` 内此前不存在的目录。先按 D7 的约定准备原生依赖和三方工具。临时 Android 工程由 `python -B tests/stage1_windows/finish/prepare.py WORK` 从原实验工程生成，仅在状态观测时查询必要列，保留生产存储实现的接口边界。使用项目 Flutter、ARM64 profile 和 ENVELOPE_PRIVATE_LAB=true。
- 本次 v2 的上级目录有原 D7 冻结清单。先跑 `probe.py WORK BASE/v2/preflight --vm NUMBER --probe --previous OLD_APK_HASH`。核实旧包摘要、两部手机新包安装结果、零业务预检和清退记录。仅更新本实验包，不清数据。后续目录的上级必须有对应的 freeze.json，禁止覆盖任何批次。
- 使用 `python -B scripts/acceptance_batch.py finish/脚本.py WORK OUT --host` 本机预演。四端使用另一全新 OUT 和 `--vm NUMBER`，NUMBER 每次选择未用值。每批建新账户，重复启动只复用本批自己的状态。原始证据仅本机保留。[批次入口](../../../docs/acceptance-lab.md#第一阶段批次自动清理)在成功退场后自动回收已核对副本，不会自动预约或抢占手机。
- 消息用 rounds.py，文件分片用 files_round.py，联系人用 contact_round.py，群控用 group_round.py，撤销与备份用 backup_round.py。中断点由 barrier.py 在本次测试请求上设置，只连接本批回环服务，只停止本批专用包或本地子进程。不得中断用户应用、其他测试进程或系统网络。
- 进程退出后用 `review.py OUT WORK/win/worker/envelope_ffi.dll` 独立核验，备份改用 backup_review.py。四端结果必须 real 为真。验证库中绑定、签名、收件人集合、控制面水位、数据库完整性、重新打开的客户状态及各场景附加条件。拒绝把中断前的分片加入另一批的计数。历史清单派生脚本为 ledger.py，不修改已有核销记录。

## 64 MiB 文件的单独批次

1. 保留 v2 原始清单及原始源文件摘要，单独构建 Windows 后台程序和手机实验包。运行 `large_round.py WORK BASE/v3/host --host`，核对本机提交、接收、签收、空拉取和全部重新打开后的文件摘要。该测试会额外整库复读，需记录进程内存和磁盘余量。本次在本机测试子进程设置环境变量 `DOTNET_GCHeapHardLimit=180000000`（十六进制 6 GiB），没有修改系统配置。
2. 沿用上述外层设备保护流程，再运行 `large_round.py WORK BASE/v3/preflight --vm NUMBER --probe --previous V2_APK_SHA256`。核实原实验包、升级和冻结清单。另领新票和新编号运行 `large_round.py WORK BASE/v3/maximum --vm NUMBER`。发送前本机物理可用内存必须超过 12 GiB，虚拟机磁盘在保留最低空间后仍需有超过 768 MiB 余量。
3. 本次只让 Windows 实机发送，三个接收端依次收取。检查每个收件端分批签收累计 128 份，最后空拉取。清退后用 `large_review.py OUT WORK/win/worker/envelope_ffi.dll` 复核。完整 384 份签收、四端文件和原始字节摘要一致才可记入本项。分批签收不代表中断恢复。
4. 本次正向实测的初版复核遇到 Android 注册名单之前的查询 403，保留原脚本和观测。该批专用的 `large_recheck.py` 严格核对两次非 200 的设备、阶段、路径及后续恢复，并重新验签和校验数据，不适用于任意批次。
5. 同 v3 冻结清单的反向批次使用 `reverse_round.py WORK BASE/v3/反向批次 --vm NUMBER`。摩托罗拉发送，LG 收取第一批后只停止专用实验包，核对重启后的原签收编号和未齐时的不可见性。随后两台 Windows 收取。手机发送单命令等待上限 18 分钟，使用本会话新建的短期证书，不改系统信任设置。结束后用 `reverse_review.py OUT WORK/win/worker/envelope_ffi.dll` 独立复核。不得拿手机到手机的进程中断替代两种跨平台中断方向。


## 文件中断、边界和群轮发续测

每条命令使用独立输出目录、未使用过的虚拟机编号和单独的设备票。沿用上方锁、时段、负载、空间、安装校验及清退流程。格式为 `python -B tests/stage1_windows/finish/脚本名.py WORK BASE/版本/批次名 --vm NUMBER`。清退并确认空闲、交还设备后，使用同名加 `_review.py` 的脚本，参数为本批输出目录及冻结的 `envelope_ffi.dll`。保留原始失败批次。禁止复用原目录或混用两批签收。

| 脚本名 | 批次名前缀 | 核验内容 |
|---|---|---|
| edges | waCut | 实机发送 64 MiB，摩托罗拉首批签收后中断 |
| matrix | awCut | 摩托罗拉发送 64 MiB，实机收件进程中断 |
| matrix | waSmall、awSmall | 两个方向的 64 MiB 减 1 字节 |
| oversize | over | 两端超大文件均拒绝，重启后双向再发 1 字节 |
| rotation | rotation | 两个平台分别建三类群，三个账户轮发，关联端离线再补收 |
| sendcut | waSend、awSend | 64 MiB，发件端第 382 份到达中继前中断，核对只补交缺少的三个原编号 |

大文件发送前本机可用内存超过 12 GiB，虚拟机超过项目保留量至少 512 MiB，执行中需额外保留 256 MiB。仅本机专用后台进程设置十六进制 `DOTNET_GCHeapHardLimit=180000000`。以实际运行时日志为准，首次失败的实验现场需单独保留。

Windows 大状态修复后在独立临时目录发布后台程序与无界面测试程序。用测试程序的 `--verify-vault` 验证格式、边界、取消和清零，另用 `--verify-vault-pending` 执行高内存专项。后者会在临时目录反复写入约 472 MiB 的合成加密状态，需独立检查容量和负载。确认本地互通后，按上述保护流程运行 `state_probe.py WORK BASE/v5/preflight --vm NUMBER --probe --previous V4_APK_SHA256`。保留 v4 源文件快照、部署清单和原程序。核对两台手机已安装的同一版实验包、原生库、中继和 etcd。修复大密文读取后另存 v5 的 WindowsSecureStore.cs，在 v6 目录用 `decode_probe.py WORK BASE/v6/preflight --vm NUMBER --probe --previous V5_APK_SHA256` 复核。v7 前单独归档原有 Program.cs 和 Sync.cs，使用 `worker_probe.py WORK BASE/v7/preflight --vm NUMBER --probe --previous V6_APK_SHA256` 复核只改变验收程序。测试程序的核心 DLL 须与四端后台程序的实际 DLL 哈希一致。

最终离线复核使用 `continuation_ledger.py BASE LIBRARY v4/waCut_30 v4/awCut_30 v4/over_retest v4/waSmall_30 v4/awSmall_30 v4/rotation_30 v4/awSend_30 v7/waSend_fixed`。只有首次生成新目录时加 `--write`。核对通过的证据各自对应当时的版本，同一候选整套验收另计。

同版重复验证另用新编号和全新的 `v7/waSend_repeat` 目录运行 sendcut 与 sendcut_review。在主清单生成后执行 `repeat_review.py BASE LIBRARY`，首次生成补充索引才加 `--write`。复核两次投递 ID 无交集、输入不同、补发范围精确和每端 128 份签收。只有第二批原库重启后首次快照正好 48 份待确认时，才标记 `repeat_at_48`。

## 2026-12-30 P0 收尾

- 使用新建的本机临时 `Envelope-D7-*` 目录。沿用 D7 私有 ARM64 测试包和原生库。先保存旧版变更源文件，已完成批次使用对应的冻结版本。脚本不会自动领取手机票。预检和真机批次都要先检查当日预约、设备队列、其他进程、空间、负载及全程剩余时间，在外层取得并持有票。清退和确认空闲后释放。
- v7 同平台恢复使用 `same_restore.py`。v8 先在当时源码上依次运行 `prepare.py WORK` 和 `guard_prepare.py WORK`，用 `guarded.py`、`namesake.py`、`watermark.py` 和 `limit.py`。上限批次的输出目录名以 `limitA` 或 `limitW` 开头。不得用新代码覆盖旧包和冻结清单。
- v9 直接执行 `python -B tests/stage1_windows/finish/receipt_prepare.py WORK`，生成隔离的 Android 和 Windows 观测程序。Android 从 WORK/phone 构建 ARM64 profile，使用 `ENVELOPE_PRIVATE_LAB=true`，关闭 ADB bridge。Windows 从 WORK/guard-runner 发布 Release。测试中继从当前源码构建 `cargo test --locked --offline -p envelope-server --release --test ha_runtime --no-run`，不指向正式服务。仅明确的混合结果样本要求前 4 份签名为拒收、其余 18 份为送达。
- v9 场景使用同名入口 `unknown`、`pieces`、`causal`、`legacy`、`deadline`、`retry`、`untrust`。执行 `python -B tests/stage1_windows/finish/场景.py WORK OUT --host` 做本机预验。对应真机预检用独立 OUT 和 `--vm NUMBER --probe --previous 上一包摘要`，预检目录名为 preflight2。后续用不同新 OUT 和 `--vm NUMBER`。每次使用全新 VM 编号。复核用 `python -B tests/stage1_windows/finish/场景_review.py OUT WORK/win/worker/envelope_ffi.dll`。预验和四端结果分别存放。
- 恢复演练在 WORK/src 使用匹配的最小 Rust 工作区副本，先执行 `ops_prepare.py WORK`，再从 WORK/ops-src 生成独立 ha_runtime 测试程序，存入 WORK/dr。使用 `ops.py` 和 `ops_review.py`，单独预检、冻结。两次启动只读本次实验生成的临时配置和本机回环地址，不读取正式中继或 etcd 数据。
- 文件负例另运行 `badfiles_prepare.py WORK`。只在独立测试目录创建发送端副本，执行 `dotnet build WORK/checksum-core/Envelope.Windows.Core.csproj --artifacts-path WORK/checksum-obj -c Release -o WORK/checksum-bin`。用 `badfiles.py` 和 `badfiles_review.py` 完成本机预验，核对 `sender.json` 只有发送端 Core 不同后，保存为 `OUT父目录/checksum-freeze.json`。四端执行时校验同一份清单。不要替换任一收件端文件。
- 前六批同版复测使用 `repeat9.py` 和 `repeat9_review.py`，从新 OUT 的前缀 `guarded_`、`restore_`、`namesake_`、`watermark_`、`limitA_` 或 `limitW_` 选择原场景及原复核程序。复核时对照原批次的场景指标，剔除时间、日志位置、流量和文件摘要后比较，要求各批次的投递编号没有交集。
- 本轮离线对账执行 `python -B tests/stage1_windows/finish/p0_ledger.py WORK/win/worker/envelope_ffi.dll`。只有首次生成新目录时才加 `--write`。检查三版客户端和恢复变体、全过程签名、每份邮箱期限及两份副本。原始记录仅本地留存。具体场景、差异和未验项见[专项报告](../../../docs/validation/P0-20261230.md)。

### 10 人和 20 人群轮发

- 使用 `capacity.py` 和 `capacity_review.py`。OUT 的目录名以 `g10_normal_A_`、`g20_consensus_W_` 等开头。三个字段分别代表账户数、群策略和创建平台。策略可为 `normal`、`verified` 或 `consensus`，创建平台可为 `A` 或 `W`。本机预演与四端执行方法同上。
- 10 人群直接使用 v9。20 人群先执行 `capacity_prepare.py WORK`，从 `WORK/capacity-src` 单独构建 ha_runtime 并将测试程序存入 `WORK/cap`。该副本对测试清单按每页至多 1,000 份分批读取，总数限制为 1,260。保留客户端、服务和存储的原有配额。20 人群使用独立目录 `v9/capacity` 和独立 `preflight2`，用原 v9 APK 摘要校验预检。运行时逐项核验实际使用的客户端和中继摘要。
- 复核 `python -B tests/stage1_windows/finish/capacity_ledger.py WORK/win/worker/envelope_ffi.dll 批次...`。批次参数用相对 v9 的路径，20 人群含 `capacity/` 前缀。仅首次在新目录写补充主表时添加 `--write`。校验原 846 份、附加批次之间编号均无交集，且每份投递均有两份一致的中继记录。
- 20 人群增加 `capacity_pages.py`。仅在线成员轮发与离线补收两段，在本次拉取大于 20 且已完成至少 20 份确认时允许紧接着补签。重拉数必须完全等于待签收数，重复项新增入库和隔离数都必须为零，前后身份、联系人、消息和收件编号必须不变。其他重复按失败处理。该观测不更改客户端调度和真实签收预算。
- 建议用 `capacity_clean.py` 和 `capacity_clean_review.py` 运行需要额外检查虚拟机连接清理的四端复测。参数和原入口一致，输出目录名加 `_clean` 区分。它沿用原候选及场景，额外记录入口脚本摘要，先按原方式检查退出码，再显式关闭文件流。复核每个阶段的关闭记录和外层日志。对账时同一场景的复测放在原批之后，单列投递数量。

### 12 月 30 日续测

参见[续测记录](../../../docs/validation/CONTINUE-20261230.md)。目录名、旧包摘要和先前清单只适用于本轮追溯。后续新候选另起目录，保留失败目录。时间、设备保护、队列所有权与清退仍按四端运行规则执行。

- v9 入口为 `switchtrust`、`ballot`、`vaultdeny`、`containers`、`readscope` 和 `departure`。每个入口均可配套调用同名的 `_review.py`，参数为证据目录和本机原生 DLL。预演使用 `--host`，真实批使用 `--vm 新编号`。预演不会写入四端计数。
- `retained.py` 使用分页审计候选。必须在运行前留有至少 50 分钟完整可用时段，获得相应队列票。四端各发 100 条并退出，静置从全部关闭算起。每轮恢复在新进程启动前重新生成短期测试证书并传入匹配指纹。预演只测流程，跳过静置，结果不能替代实测。
- v10 以 `store_prepare.py WORK` 替代 `receipt_prepare.py` 生成隔离工程，沿用 D7 工具链、原生库和专用测试中继。Windows 发布入口为 `WORK/guard-runner/Net01.csproj`，将验收程序输出到 `WORK/win/worker`，回归测试输出到 `WORK/testsbin`。核对两个目录的核心 DLL 一致。手机 profile 包只使用私有实验包名。额外的数据库探针只注入临时副本。
- v10 入口为 `rollback`、`longtext`、`filenames`、`cards`、`groupbudget` 和 `lagged`。在已取得队列票和设备锁检查通过后，以 `python -B tests/stage1_windows/finish/rollback.py WORK OUT/preflight2 --vm 新编号 --probe --previous 上轮实际APK摘要` 单独预检。通过后再以 `python -B tests/stage1_windows/finish/入口名.py WORK OUT/新批次 --vm 新编号` 实测。重启、权限、设备状态检查失败时整批另开。`rollback` 仅限实机。`lagged` 输出名含 `fromphone` 时由 LG 发起，另一个方向用 `fromwin`。仅隔离测试查询会收到人为注入的 503。
- 单设备离线大文件使用 `dotnet Envelope.Windows.Tests.dll --verify-offline-size 数值`。在专属临时目录内为每个大小新启动一次无界面进程。12 表示旧容器，64、256、1024 表示单设备流式源文件 MiB 数。64 还注入源变更、中途取消并复查缓存清理。用随机测试输入，不接触实际下载目录。
- `local_1230.py WORK` 一次性核对本地回归、构建和手册摘要。`rollup_1230.py 原生DLL` 只读复核，额外指定 `--write` 时仅允许新建台账。旧版主程序按留存副本验证，复核时不能以当前源码替代旧版。

### 12 月 30 日故障与补收回归

- v11 在干净的隔离工作区运行 `store_prepare.py` 并重新构建双端。沿用 v10 原生库及 v9 分页审计中继，将后者放入 `WORK/cap`。用 `catchup.py WORK OUT --vm 新编号` 跑立即冷起。它与静置 30 分钟、单端自动恢复是三个不同场景。首轮 v11 名单查询故障暴露手机验收入口没有向产品转交响应头。保留该失败目录。
- v12 在更新后的产品源码上用 `mobile_prepare.py WORK` 生成隔离工程并构建 Android profile。Windows 与原生输入按 v11 清单逐文件回读。运行 `mobile_run.py WORK OUT 场景 --vm 新编号`。只能先在新目录做 `--probe --previous 上一实验包摘要`，成功核实四端与冻结清单之后再做真实业务批次。手机网络入口仍检查专用主机、路径与证书。对名单查询和信封存储，透传产品 HTTP 读取方法，仅附加响应头观测。所有故障限于本轮临时入口或临时文件，不改系统网络。
- `paced` 保留 `lagged` 的故障窗口。目录名含 `fromphone` 时由 LG 发起，含 `fromwin` 时由虚拟机发起。复核失败时不接受最终完成数抵消提前重试。`pressure` 在首个存储请求到达测试中继前返回 429，对比操作号、请求正文、等待时间与新随机数，再切回无注入的入口。`mutate` 在各手机读取一次后分别改写、增长、截短测试源，并在重试后跨端核对。`phone_load` 采样专用实验进程的 CPU、RSS 和数据卷可用空间。CPU 为进程累计秒数，RSS 采样可能漏掉瞬时峰值，卷变化不等于应用独占空间。


- v12 复核时，`r30_mutate_2` 用 `mutate_recheck.py` 核对已去除原文的摘要字段，`r30_load_2` 用 `phone_load_recheck.py` 核对首次建号顺序、分片待定到最终结果的顺序、独立结果编号和资源。保留初版复核代码。新建 64 MiB 场景同时检查 384 份唯一最终结果；待定结果不计入最终签收。首次失败的两个场景源文件在本轮 `attempt-167` 和 `attempt-169` 目录。
- 在仓库根目录运行 `python -B tests/stage1_windows/finish/marker_1230.py` 只读复核中继样本。其输入必须是对应的本地实验目录。不要把包含测试正文的原始轨迹当作产品日志或对外发布。台账统计包含完整的故障注入批次，另外记录注入次数、旧版本早重试及复核失败。运行 `rollup_1230.py` 会重新扫描并逐批复核。

- 最终 30 分钟静置使用 `mobile_held.py WORK OUT --vm 新编号`。与 `retained.py` 相同的时段和队列要求，逐项复核用 `retained_review.py`。它强制沿用 v12 冻结清单，不能用于预演或安装。
- 完整台账写出 `index.json`、`instances.csv` 和 `required.csv`。后者为未测、阻塞项的操作记录表，另存副本后再填。再次只读运行时将核对原件一致性。

