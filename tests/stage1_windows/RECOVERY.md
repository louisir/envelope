# 第一阶段异常恢复专项

本轮基准在 [恢复报告](../../docs/validation/RECOVERY-20261230.md)。测试使用现有 D7 隔离 APK、同版原生库、Windows 后台程序、临时双副本及独立 etcd。任何测试都不能改动系统网络、用户账户、日常应用或正式中继。手机操作须遵守[设备规则](../../docs/acceptance-lab.md)。不启动可见窗口或输入模拟。

## 当前修正版的两个续测

本轮完整结果采用 busy_301710 与 groups_301719。groups_301711 和 groups_301718 已中断，不能计入。文中编号是本轮证据定位，设备复测另选新编号。回放可直接引用已完成目录。

在仓库根目录使用 Python 3.13。只读核对可在 LG 避让期间执行。

```powershell
python -B tests/stage1_windows/finish/resume_recovery.py busy 301710 --check-only
python -B tests/stage1_windows/finish/converge_gate.py groups 301719 --check-only
```

续测使用 `%LOCALAPPDATA%\Temp\Envelope-D7-301705`。输出在 `artifacts/acceptance/Recovery-20261230-1657/retry`。核对当前指令、实时预约、前批进程和设备可用时段。工作日 LG 07:45–09:15 和 17:45–20:15 避让，开批前留足整个 30 分钟窗口。只有满足使用条件后才可以去掉上述命令的 `--check-only`，按顺序逐批执行。每个命令会自行取得摩托罗拉队列票并检查交接，控制器持有实验执行锁，沿用实验包和所有设备检查。不要在外层重复领票。不能在本轮机器配置外直接运行。等待期间保留同一个进程。只向用户报告票号及状态，不输出令牌、身份材料或轨迹。

每轮结束先核实客户端进程退出、原锁可用与票据释放。清退检查失败时保留票据，查清本轮实际状态后仅按共享队列的本角色恢复流程处理。使用未用过的编号续测，不能覆盖旧结果。已核实的同类真机批次自动跳过后续执行。更改程序时重新生成并验证候选，不能更改原有证据或直接使用不同源码对应的测试包。

- `busy` 在写入前返回一次带 1 秒等待时间的 503。核对四端各自的原操作号和正文摘要不变、请求随机数刷新。操作完成后继续反向发送。双副本、内容和签收全部核实，另检查 `verified.json` 中四端等待，入口观测至少 990 毫秒，保留 10 毫秒测量容差。
- `groups` 每个群包含两组双设备账户和一个隔离辅助成员。两平台各建普通、验证、共识群。非群主不得改名、修改头像或移除成员。每次让另一账户两端离线，群主给三种群连续改名、改头像，另外在线的成员及群主关联端先补齐。核对离线账户的 12 个子信封未提前送达。在线端和重连端均验证补收。Android 每次通过 automatic 模式拉取，若有前置项未到，保存原始延迟编号并确认无提前签收。允许再等待 1、2、4 秒分别触发下一次同步，不重发群操作。必须原编号逐个补齐、队列归零，核对群版本、日志和后续文本。验证群只信任群主，辅助成员不应收到这条文本。两方向一共 6 个群、18 次拒绝、24 份延后投递、142 份最终签收。
- 每批必须有自己的原始目录、`retired.json`、`audit.json`、两个数据库和成功的 `verified.json`。宿主预演 `real=false` 不计入。先核实本批原始签收集合与此前的唯一编号无交集，再单独登记本批。不能合并中断的片段。

## 回放

```powershell
$work = Join-Path $env:LOCALAPPDATA 'Temp/Envelope-D7-301705'
python -B tests/stage1_windows/finish/resilience_ledger.py "$work/win/worker/envelope_ffi.dll"
```

此程序固定复核最初五个真实批次和 305 条原台账，不会把续跑、预演或失败结果当作原始批次。初始证据已写出，无需再次指定 `--write`。后续批次另行补录。
## 续测后独立合并证据

在两批都已结束并核实已清退之后，使用以下入口。目录如因前批中断使用了新编号，按本次完整通过的目录名传入。第二次运行去掉 `--write` 回读。

```powershell
python -B tests/stage1_windows/finish/recovery_followup.py "$work/win/worker/envelope_ffi.dll" busy_301710 groups_301719 --write
```

只允许两批都是实际设备且成员、签收、编号、时序与冻结清单通过时新增 `review/followup.json`。若用 `busy_host2 groups_host2 --rehearse`，只在内存中验证两份本机预演，不能写出四端结果。

## 同版联验

不使用手机的[专项记录](../../docs/validation/OFFLINE-20261230.md)单列。Windows 控制台测试用 `--verify-portable` 打印 Exchange 路径，保持测试目录隔离。在已配置项目 Flutter、Git 和 Python 的环境运行 `python -B tests/stage1_windows/finish/portable_read.py EXCHANGE FFI_DLL`。仅复制解码入口到临时 Flutter 工程，不挂载页面。运行 Rust 测试时只选定用例，排除常驻的 `acceptance_fixture::serve` 和 `tcp_interop::host`。

晚间先按上文运行 busy 和 groups，完成后使用 recovery_followup.py 录入并回读。随后分批处理下列六项。入口沿用相同候选、执行锁、预约、领票、核退和清退机制，另校验各自增加的测试文件。下方只做摘要检查。实际占用设备前重新检查时段和授权，去掉单个命令的 `--check-only`，一次只运行一个。已用编号不得重用，只有新的完整通过批次能登记。

```powershell
$f = "tests/stage1_windows/finish"
python -B "$f/epochs_gate.py" epochs 301712 --check-only
python -B "$f/joined_gate.py" same_restore 301713 --check-only
python -B "$f/joined_gate.py" readscope 301714 --check-only
python -B "$f/joined_gate.py" pieces 301715 --check-only
python -B "$f/joined_gate.py" legacy 301716 --check-only
python -B "$f/snapshot100_gate.py" snapshot100 301717 --check-only
```

- epochs 在普通、验证、共识三类群内检查待接受时发送被拒绝、全员接受后文本和文件送达、成员被移除后重启再打开旧包和新包、群日志及实际收件集合。两个独立辅助账户都在本机。总计 246 份签收、24 个密封包，合法打开 36 次、按预期拒绝 96 次。
- same_restore 保留原有 6 个群和私聊，两个新目录分别恢复、拒绝无效输入、重复导入、撤销旧设备、检查重新收发及重启。readscope 区分两段会话的已读状态。pieces 先到尾片，再重复尾片，最后补足。legacy 先确认旧版单设备样本自身可用，再验多设备格式隔离和新通信。
- snapshot100 将每个主账户的联系人增加到 101，再删除 1 个。绑定前两端实际互发文字和附件，绑定后比较 100 个联系人和备注，旧历史和附件仍保留在原来的两端，重启再双向发送。
- 隔离预演可在本机使用各自运行器的 `--host` 模式。复核必须独立运行，不能把预演标成设备结果。

八批均有真实完整结果后，按实际文件夹名联合复核并在首次运行加 `--write` 写入独立索引，再去掉该选项回读。两个前置批次仅在原基础上计一次。

```powershell
python -B "$f/joined_ledger.py" "$work/win/worker/envelope_ffi.dll" busy_301710 groups_301719 epochs_301712 same_restore_301713 readscope_301714 pieces_301715 legacy_301716 snapshot100_301717 --write
```

## 20:16 之后的复核

第 212、214 票保留原始记录，未合并。两端延期恢复用第 215 票 `groups_301719`。以下命令在仓库根目录执行，只读已完成的本地证据，无需占用设备。最后三个脚本在首次生成时附加 `--write`，已有结果不覆盖。

```powershell
$f = "tests/stage1_windows/finish"
$work = "$env:LOCALAPPDATA/Temp/Envelope-D7-301705"
$lib = "$work/win/worker/envelope_ffi.dll"
python -B "$f/joined_ledger.py" $lib busy_301710 groups_301719 epochs_301712 same_restore_301713 readscope_301714 pieces_301715 legacy_301716 snapshot100_301717
python -B "$f/evening_ledger.py" $lib 301721 301722 301723
python -B "$f/evening_scope.py"
python -B "$f/evening_markers.py"
```

第一个命令核对原八批和 19106 份既有编号。第二个命令在已校验的 19800 个唯一编号上追加独立批次。运行目录是 `artifacts/acceptance/Recovery-20261230-1657/retry`，邀请补测另在其中的 `observe2` 子目录。第三个命令保留原 305 个实例和原始备注，按新增证据附上当前复核重点。最后一个命令只查测试中继留存文件中的已知样本，不输出正文或身份信息。

### 待处理观测

原 Android 测试入口 `gap=true` 已返回待处理编号。原 Windows 测试入口仅能断言恰好 0 或 1 条。新增 Windows 观测程序放在独立的 `Envelope-D7-301721` 目录，使用先前生成的 guard-runner 源码，直接引用原冻结的 Envelope.Windows.dll 和 Envelope.Windows.Core.dll，只更换测试程序集。变更限于 Sync.cs 的观测输出。

1. 没有 gap 标记时仍要求待处理为零。指定 gap 时列出全部持久化待处理编号，逐条要求非空负载。始终要求隔离为零。
2. 单列结果 outbox 中每个编号的 Outcome，仅 Delivered 进入 received 集合。延期必须精确匹配画面之外的持久化队列，下一轮用相同编号核对。重拉数不能超过前次待处理数，最终群事件和正文各自核对。
3. 以 `observe2/observer.json` 核对观测源码，以 `observe2/freeze.json` 核对运行文件。与原包逐项比较，仅允许观测 DLL 不同。此前八批仍用原测试程序复核。
4. `invite_late_gate.py`、`offline_book_gate.py`、`declines_gate.py` 分开核对脚本清单。已成功的批次不得再占用设备重跑。设备侧验证和本机 `--host` 预演分开记录。

第 224 票在前三项追加之后单独复核。先运行前面的只读复核命令，再执行以下命令。首次建立 returning.json 和 rechecked.csv 时才附加 `--write`。

```powershell
python -B "$f/returning_ledger.py" $lib 301724
```

[晚间汇总](../../docs/validation/EVENING-20261230.md)附有原表到最终复核的关系、候选及各份摘要。

在最终复核后执行 `python -B "$f/pairing_inventory.py"` 重查申请、批准、公开结构和关联角色。首次写入 pairing.json 时才加 `--write`。只检查测试轨迹中已公开的字段和角色标记。
