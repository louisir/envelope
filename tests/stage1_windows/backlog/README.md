# D4 独立工作和分批补收

复用 [D3 的隔离存储、离屏客户端和局域网中继](../sync/README.md)。每次使用全新测试账户和证据目录。USB 只传实验命令与本机观测结果。正式账户、系统账户、日常桌面和已中断的现场均不参与。先阅读[设备保护](../../../docs/acceptance-lab.md)、[现场接续](../../../docs/acceptance-live.md)和[七天计划](../../../docs/acceptance-7days.md)。

## 测试入口

摩托罗拉全天按[共享队列与设备保护](../../../docs/acceptance-lab.md)交接。每批单独申请，含实机零发送预检。在排队前和获得使用权后分别检查 LG 工作日打卡时段及整批时长。只有队列确认 `active` 且原保护条件全部满足后才能使用手机。清退、确认执行锁已释放后立即归还队列，再离线验签。

使用独立的 `Envelope-D4-*` 临时目录。按 D3 的文件布局构建当前源码的 Windows 测试输出和 `ha_runtime`，Android 临时副本改用 `python -B tests/stage1_windows/net01/android/prepare.py $work --backlog`。只有四端专用的 MD-18 测试中继将超时延长到 45 分钟。原生库与 APK 内副本需逐字节核对。新包仅能在零发送预检阶段安装，已有隔离包须先核对旧 SHA-256，在预检参数指定 `--previous`。禁止覆盖未知安装。

性能专项的测试中继使用与发布服务相同的 Rust Release 配置。指定当前工作目录下的输出，不再回退到未优化的 debug 测试程序。APK、客户端文件、构建模式和中继二进制分别冻结。旧版候选仍按原来的清单核验。

```powershell
$env:CARGO_TARGET_DIR = "$work/win/rust"
cargo test --release --offline --locked -p envelope-server --test ha_runtime --no-run
if ($LASTEXITCODE) { throw 'relay build' }
$m = 'tests/stage1_windows/backlog'
python -B -X utf8 "$m/backlog.py" $work "$out/host" --host --offline U-W --md18 restart
if ($LASTEXITCODE) { throw 'host' }
python -B -X utf8 "$m/check/verify.py" "$out/host" "$work/win/worker/envelope_ffi.dll"
```

`--host` 仅使用本机四个 Windows 进程，MD-15 每方向 2+1 条，MD-18 发送 120 条但不等待 30 分钟。实机参数为 `--vm <未使用编号>`，新候选先使用 `--probe` 和新的输出子目录。四端全部通过零发送预检、清退及候选文件冻结后才能在同一父目录下新开业务批次。每次使用独立 VM 编号。实机启动前检查完整窗口，MD-15 预留 30 分钟，MD-18 预留 50 分钟，另须核对当天总预算。共享作业优先，任何中断都单独清退和对账。

| 参数 | 业务步骤 |
|---|---|
| `--offline U-W` 等单端名 | MD-15 仅该端退出。其同伴与对方同平台端各发送 100 条，重启后各 10 条。另一在线设备正常签收。恢复端补 110 条来信及 110 条自身镜像 |
| `--offline A` 或 `--offline W` | 两个账户同时退出同平台端的变体，单独列账 |
| `--offline U-W --md18 automatic` | MD-18 一个目标端退出，对方两端各发 50 条，本账户同伴发 20 条。实机从预热结束且所有进程退出后计算至少 1,800 秒，期间保持同一中继。恢复后调用客户端自动同步入口 |
| `--md18 manual` | 新一批调用手动同步入口。最后自动空拉用于核对已无待收 |
| `--md18 restart` | Windows 在持久化第一页后、下一次请求前取消同步。Android 在首轮最多两页返回后退出。同一存储重启，先比对历史和签收记录，再继续拉取 |

## 判定

四端恢复前为同机的客户端、中继与 etcd 预留计算资源。连续 3 个 5 秒 CPU 样本均低于 55% 才进入完整恢复检查，最多等待 120 秒。等待计入实际离线时长。设备锁和预约始终优先。原签收、事务期限、选主和保护条件不变。可用 `python -B tests/stage1_windows/backlog/check/test_hold.py` 离线复核。

MD-18 积压已保存、四端进程均已退出的静置期，若主机持续满载，仅在原地退让最多 180 秒。退让时每 5 秒本机检查保护时段、手机预约和共享锁，不访问手机。负载回落后重新执行完整检查。离线计时从原起点连续计算。设备占用、存储不足、网络或校时异常均直接退出。实际收发与恢复阶段仍执行原有负载限制。

- 每批先各发一条预热，共 4 条。每条正文有唯一标记，投向三个独立设备。中继预期签收数含预热，MD-15 实机为 672，MD-18 为 372。
- `expected-设备.json` 保存恢复前的方向、文本及应收投递 ID。`trace.jsonl` 记录启动、退出、拉取、游标、进程内入库时间和控制器耗时。Windows 在请求下一页前读取已提交数，Android 记录导入回调。重启轮不评首百条连续耗时。
- 检查器独立读取原始记录和两个中继数据库，核对身份、投递集合、签名、分页、恢复进度、退出状态。仅写入新建的 `verified.json`。重复核查可直接调用 `verify(Path(...), Path(...))`。
- Windows 在完成业务入库后仍可能分多轮提交签收。每轮单列重新拉取的未签收信封数，要求没有新业务记录、没有消息变动、签收持续推进，直到再次拉取返回零条。初始补收的分页与后续签收阶段的分页独立检查。
- 同步接口由控制器触发。重启或补收实测不等于前台自动调度、用户点按、可见消息展示或 N3 时延验证。此处的 100 条耗时从同步接口起算。控制器累计耗时包括读取状态及命令传输。首百条目标为 10 秒，签收完整性与性能分开判定。
- 性能专项的 `catchup` 结果分别记录首百条入库观测 `first100_ms`、是否满足 10 秒目标 `within_10s`、得到全部消息的同步调用返回时间 `elapsed_ms`、最终空拉返回时间 `empty_ms` 和已签收份数 `acknowledged`。Windows 在第三页请求前读数，Android 使用应用入库回调。断点批次不评连续首百条耗时。自动补收按负载调整单轮签收数，未完成的签收仍需跟踪到清零。

## 长批次的签收审计

仅 D4 私有中继设置 `ENVELOPE_D4_AUDIT=1`。约每 30 秒从控制存储读取一次签收记录，以原始字节摘要关联首次观察到该版本的服务端时刻。结束时按同一摘要匹配，未采样到的记录仍使用当前时间。保留原请求验签、300 秒时钟容差和双库一致性检查。输出 `guard-times.json` 仅包含已采样的摘要和时间，实际验签总数看 `host-inventory.json`。

针对曾在长批次结束时报告 `expired or not yet valid` 的 MD-15 Windows 补收记录，可在本机重做归档核对。使用编译本轮中继的 Rust 工具链与同一依赖目录，`$case` 指向原始证据目录，`$work` 为对应的隔离构建目录，`$deps` 指向匹配的 Rust debug/deps。检查器只读原始记录，首次运行生成独立的 `archive-check.json`。后续复核可直接调用 `archived` 函数。

```powershell
$libs = foreach ($name in 'anyhow','envelope_server_core','serde_json') {
    $lib = Get-ChildItem "$deps/lib$name-*.rlib"
    if ($lib.Count -ne 1) { throw "Ambiguous library $name" }
    '--extern'
    "$name=$($lib.FullName)"
}
rustc --edition=2024 -L "dependency=$deps" @libs "$m/check/archive.rs" -o "$work/archive.exe"
if ($LASTEXITCODE) { throw 'archive verifier build' }
python -B -X utf8 "$m/check/archive.py" $case "$work/win/worker/envelope_ffi.dll" "$work/archive.exe"
```

归档检查按同一设备的提交顺序和成功响应顺序配对，在对应主机响应观测时刻调用原生校验。若重试导致这两个集合无法一一对应，则不出具此项证明。报告保留实时控制记录检查失败的事实，不能代替 `verified.json`。
