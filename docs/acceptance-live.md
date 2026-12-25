# 四端实机测速与续测

**2026-12-25 D1 四端续验结束。** [多设备独立选路与同伴镜像](validation/D1-20261225-NET01-MULTI.md)已完成 20/20，含 40 份对端收件和 20 份镜像。结合下方单设备记录，NET-01 的 40 个场景均已有成功证据，各候选分别记账。首批并发写签收出现 503，后续按目标依次收取，仍需专项复核并发稳定性。四端均已清退，不重放旧批次。D2 未启动。

**2026-12-25 D1 接续**。[四端局域网实测与清退](validation/D1-20261225-NET01-LAN.md)记录了四个方向各 5 条单设备通信路径及手机离屏入口。多设备 NET-01 仍有 20 项未接入。保留首败和分候选记录，旧批次均已退出，禁止重放。

**2026-12-22 起执行**。用户暂缓 N2 移动网络收发。第一阶段仅按 N1、N3 统计网络收发，手机冷启动另计。历史记录中的 N2 待验要求留作正式发布复核，当前不调度、不计入通过率、不阻塞。生成或评估第一阶段测速计划时使用 [`--stage1`](acceptance-latency.md)。单批诊断脚本 `acceptance_stage1.py` 自动标注暂缓项。

每轮先读[两阶段验收标准](acceptance-stages.md)。第一阶段使用现有四端，优先中继和 P2P 可靠送达，并行补齐三种群组和多设备功能。正式包、完整跨故障域演练、72 小时和试点在第二阶段验收。

**2026-12-25 14:38 接续**。先读 [TCP 双向丢签收、群组和多设备交接](../artifacts/acceptance/RELIABILITY-20261225-AM/tcp1416/README.md)。隔离宿主已按两个发送方向分别检查签名查址、TCP 直达、入库后丢回执和原信封经私有中继恢复。两个方向均须继续验证产品自动选择和重试、断网重启及四端展示。宿主内的同伴投递单列，不作网络样本。旧实机批次仍全部退场，禁止复开。新候选仍需外层控制器和清退审查及零发送预检。

本机仓库根目录运行 PowerShell 7。实验只用私有清单中的两部 USB 手机、本机与指定虚拟机。授权限于 Envelope 实验环境。保留两部手机的其他应用、日常计划、用户桌面、系统信任和网络安全策略。Windows 直接调用 WPF 聊天页绑定的发送命令，检查离屏渲染。手机使用隔离包内的实际输入框和发送处理器。两端均使用真实加密、持久化、网络和签收路径。首绑、真实屏幕和生产网络另验。

每次开跑、运行中和结束时执行[自动测试存储空间规则](acceptance-lab.md#自动测试存储空间规则)。低于下限或无法核实就停止新增发送、清退并对账。仅允许在停测后核验并清理可重建的实验副本。

## 现场与接续

**12 月 25 日优先级调整。** 先按 NET-01 分路径对账，并行推进 GRP-01 至 13 与 MD-31 的开发及正反用例。下方历史测速安排只约束测速支线。新实机批次须独立审查、检查时段、任务冲突、容量和清退保障。每轮先列完整性、群组和多设备证据与缺口，再报速度。

**12 月 25 日 13:31，设备查址与群成员变更。** [交接和原始日志](../artifacts/acceptance/RELIABILITY-20261225-AM/route1320/README.md)。私有中继复现并修正有效设备密钥登记另一设备标识，已按名册版本复查。Windows 完成隔离 TCP 原件回退，Android 完成路由宿主验证和三种群组出站旧版本覆盖移除的修复。合并后宿主 239 项和双向已读通过。未开放产品网络、未接入四端。后续优先双端真实 TCP 传输与接收落盘后出具签名回执、独立查址和邮箱回退。新客户端必须使用匹配源码构建的 FFI。旧实验和旧 DLL 不再作为新候选。

**12 月 25 日 12:34，撤销与补投。** [本轮交接](../artifacts/acceptance/RELIABILITY-20261225-AM/controller1220/README.md)记录双端重试修复、私有回环真实中继撤销验证、双端宿主密文互通及 100 条合成积压对账。双库签名审计和已读增量已接入证据控制器。接下来须补外层守护、独立认领和清退、分路径实证、群事件与多设备路由，核实各设备实际空间后再考虑新候选。没有实机新增、没有变更旧现场，禁止复用旧入口、标签、身份和实验数据。

**12 月 25 日 11:43，双端隔离互通。** [已读互通及账本](../artifacts/acceptance/RELIABILITY-20261225-AM/interop1130/README.md)已验 Windows 与 Flutter 宿主双向同一控制密文、乱序、重复、写失败回滚、撤销后拒收和两侧摘要一致。单独的 read-sync.jsonl 和严格对账工具已完成离线测试。下一步接入新控制器的批次增量采集与双库核对，另补多设备路由和群组。未部署、未触及四端，不改变实机结论。

**12 月 25 日 11:19，当前在隔离副本并行修复。** [本轮台账](../artifacts/acceptance/RELIABILITY-20261225-AM/README.md)记录中继、P2P、群组与多设备的首败和复测。先检查是否仍有在途测试。未部署新版本。新增同账户已读密文属于独立控制事件，须在新控制器逐份验签、单列对账，不能混入业务消息分母、当作无关写入删除或放宽未知信封检查。

**12 月 25 日 10:58，虚拟机已恢复，live11 已清退。** [中断、对账与退场](../artifacts/acceptance/NEXT-20261223-1211/return1025/README.md)取代下方旧接续安排。OFF43 第 36 条发送前，虚拟机只读校时往返 1,153 ms，超过 500 ms 即停。摩托罗拉已自动收回原件 35/35，后 65 条未发。该批作废，CHECK115 取消。两库各验签同一组 3,465 份投递，水位 6,932，未结 0，原六进程与 12 个监听全退。禁止再运行 live11 或更早轮次的控制器、服务、续测与收尾命令。

本版测速仍为 [700/800 条](../artifacts/acceptance/NEXT-20261223-1211/phones40/README.md)，缺摩托罗拉的整批 30 分钟断网补收。工作区已增加 N3 只读校时分段记录，保留首个失败、原有门槛和断网时禁止复探的规则。离线 63 项通过，未实机验证。新一轮先验证通道、负载与空间，再用独立环境按原顺序测速，禁止拼接旧记录。

### 以下均为历史记录

**12 月 25 日 09:23，原虚拟机仍未恢复。** [本机检查](../artifacts/acceptance/NEXT-20261223-1211/host0923/README.md)确认原六进程与 12 个回环监听仍在。10:20 优先核实退场条件。虚拟机未恢复时无法通过四端退场核验。未认领 OFF43 或 CHECK115，不重启虚拟机、不丢弃保存状态。

**12 月 25 日 03:25，退场前准备。** [退场记录核验与时间要求](../artifacts/acceptance/NEXT-20261223-1211/exit0324/README.md)已完成 47 个异常输入测试。10:20 优先核现场，原入口反复检查 600 秒服务余量，均须早于 12:27:26.859。虚拟机仍未恢复，尚未退场。历史记录不能用于放行。

**12 月 25 日 05:19，D 盘恢复控制器所需余量。** [02:20 清单](../artifacts/acceptance/NEXT-20261223-1211/space0220/README.md)中的两套 v26 旧实验输出经排他锁下逐文件核实后，已[清理并独立复核 946 份重复文件](../artifacts/acceptance/NEXT-20261223-1211/space0518/README.md)，共 328.40 MiB。扣除保留线和 2 GiB 预留后，从缺 113.03 MiB 恢复到余 217.09 MiB。严禁重复清理。虚拟机仍未恢复，退场前必须重新检查各端空间。

**12 月 25 日，Android 签收日志隔离测试。** 01:26 [本地文件复核](../artifacts/acceptance/NEXT-20261223-1211/sidelog0126/README.md)覆盖 26 个宿主场景，25 次模拟请求中有 10 次回写成功。20 个故意制造的缺失或错配均被识别。04:25 [增量核对](../artifacts/acceptance/NEXT-20261223-1211/window0424/README.md)在 22 个批间位置拆分日志，各段合计与整段一致，拒绝 45 个异常输入。候选未部署，实机进度和退场要求不变。

06:20 [观测开销对照](../artifacts/acceptance/NEXT-20261223-1211/overhead0618/README.md)发现逐条追加额外诊断会拖慢宿主测试。仅合并额外诊断后，8 对百条模拟签收均缩短，整批用时中位数从 699.155 降至 469.640 ms。原签收事件仍逐条记录。lab11 未启用该诊断，这组数据仅用于设计后续采集。

07:20 [交错签收回归](../artifacts/acceptance/NEXT-20261223-1211/order0719/README.md)复现并修复了上述离线候选中两个页面实例交错写日志时的乱序。四组原本均被拒绝，修复后 79 份模拟签收逐条配对，跨目录隔离和缺行拒绝仍有效。未部署，实机测速仍为 700/800 条。

08:22 [Windows 发送入队复算](../artifacts/acceptance/NEXT-20261223-1211/send0820/README.md)按原 LAN42、LAN43 的发送次序和会话逐条匹配 800 次保存。LAN43 本机、虚拟机从前段到后段的入队均值分别增加 30.76 和 36.72 ms，其中两次保存合计增加 31.09 和 36.56 ms。首条耗时另列。现有样本历史从 100 增至 500 条，仍缺约 4,900 条真实历史的同口径验证。

**12 月 25 日 00:23，复核 640 个手机签收完成事件。** [历史请求耗时分布](../artifacts/acceptance/NEXT-20261223-1211/ack0023/README.md)显示，按各轮耗时排序，较快的 95% 仍占 LG 签收请求总增量的 74.0%，摩托罗拉占 94.6%。后续按批次保留全部请求及失败记录。未新增实机样本，[退场安排](../artifacts/acceptance/NEXT-20261223-1211/exit2118/README.md)不变。

**12 月 24 日 23:25，Android 离线签收验证。** [请求分段](../artifacts/acceptance/NEXT-20261223-1211/ack2218/README.md)和[适配器回写验证](../artifacts/acceptance/NEXT-20261223-1211/adapter2325/README.md)分别通过 13 和 26 个宿主场景。模拟的 12 次 replicated 响应中，两次本地回写失败均未触发签收完成。未部署，未新增实机样本。虚拟机仍未恢复，退场要求不变。

**12 月 24 日 21:20，虚拟机仍未恢复。** [最新状态和退场前对账](../artifacts/acceptance/NEXT-20261223-1211/exit2118/README.md)。20:54 另有一次恢复失败记录，原状态时间及摘要已变，先前的 awake.py 不再适用。21:17 核实 CHECK114 水位 6,722、签收 3,360、未结 0。另对 15 份封存报告和 16 份双副本快照逐次核对，未发新消息。历史证据不能替代退场时的四端检查。

**12 月 24 日 20:40，四端预检受阻。** [主机空间、虚拟机保存状态和接续限制](../artifacts/acceptance/NEXT-20261223-1211/host2033/README.md)。D 盘回收 2.55 GiB 重复实验程序后，20:30 核实 CHECK114 未结 0。指定虚拟机处于保存状态，SSH 不可达。两次无窗口恢复均遇到 HGCM 访问被拒，保存文件仍在。未认领 OFF43 或 CHECK115，未发新消息。恢复前保持原件和队列，不得丢弃保存状态。

**12 月 24 日 19:20，离线校时取证。** [虚拟机同伴重启候选](../artifacts/acceptance/NEXT-20261223-1211/ref1918/README.md)在合成测试中保存新进程的 7 次校时，分别核对重启前 200 次与重启后 20 次发送前区间，拒绝 34 个反例。尚未接入实机。M15MO04 原记录末 20 次的新参照仍缺失，N3 接续入口不变。

**12 月 24 日 18:26，离线复核摩托罗拉 220 条自动补收。** [两轮逐条签收和入库顺序](../artifacts/acceptance/NEXT-20261223-1211/gap1822/README.md)确认第 151 条入库前已完成的签收从 150 份降到 100 份，第三批 50 份改在全部入库后完成。首条至末条入库缩短 4,356 ms，末条至最后签收延长 6,914 ms。继续分别记录入库和结清时间，优先拆分签收请求耗时。本次没有接触设备或增加 N3 样本。

**12 月 24 日 16:49，LG 可见事件核对。** [按此前固定的排序复核 OFF42](../artifacts/acceptance/NEXT-20261223-1211/rank1647/README.md)，缺少可见事件的 77 条均在入库后 360 ms 内进入列表，首次入列时按本批已进入列表的消息倒序排在第 10 位或更后。前 9 位共 23 条有可见事件。没有逐帧实屏证据，保持原缺测数。没有新增发送，现场仍以 CHECK114 为准。

**12 月 24 日 16:45，当前版本测速已完成 700/800 条。** [本轮数据、同路由对比和余项](../artifacts/acceptance/NEXT-20261223-1211/phones40/README.md)及[独立核对](../artifacts/acceptance/NEXT-20261223-1211/phones40/matrix-CHECK114.json)覆盖 N1 四源、N3 本机、虚拟机及 LG。2,100 份入库验签，零重复，客户端可见事件 2,023 份。LG 自动补收 100/100，末条上界 5,027 ms，列表 100，可见 23，最晚签收墙钟 19,987 ms。恢复时已有同步在进行，外部负载也有变化，不能据此认定版本稳定提速。[OFF40 中断与原件收回](../artifacts/acceptance/NEXT-20261223-1211/salvage40/README.md)不计测速。两 Windows 各复读 1,120 条，未结 0。

**最新接续**见 [CHECK114 交接](../artifacts/acceptance/NEXT-20261223-1211/handoff-20261224-1645.json)。只剩摩托罗拉 N3 和对应零发送复读。LG 17:45 进入保护段，当前已不足 4,900 秒完整预算。20:20 先核锁、任务、完整版本、负载和所有实际卷余量，未出现后继才可使用新入口 phones40/resumeb.py。所有已认领批次、两份初稿与旧控制器禁止重放。约 4,900 条真实历史、可见性缺口和第一阶段其他项目仍需另验。

**12 月 24 日 15:02，Windows 两端 N3 均已完成。** [本机 OFF38 和 CHECK109](../artifacts/acceptance/NEXT-20261223-1211/ack1420/README.md)已用原回执核清 64 份原件，未重发。两端各复读 820 条。[虚拟机 OFF39 和 CHECK110](../artifacts/acceptance/NEXT-20261223-1211/ack1420/virtual.md)也已核清。每端分别断开实验链路超过 30 分钟，自动补收各 100 条，最晚 3.206 秒和 3.500 秒，均在 10 秒内。虚拟机同历史下较上版入库最晚增加 251 ms，末次签收减少 2,573 ms。两批合计 600 份投递无缺重，具备离屏或应用可见事件，未核实真人屏幕。后续双 Windows 复读各 920 条，签收 2,760 份，未结 0。上述四个批次已有认领，禁止重放。

**12 月 24 日 14:17，Windows 本机 N3 已发完，待现场复核。** [两版对比和接续](../artifacts/acceptance/NEXT-20261223-1211/restore1320/README.md)记录 live11 的 OFF38。断开实验链路 30 分 6.164 秒后，100 条全部自动入库，零丢失、零重复。同为 720 条历史，复网入库单调上界中位数 2,223.5 → 2,320.5 ms，P95 3,118 → 3,107 ms，最慢 3,213 → 3,206 ms。签收墙钟最慢 13,435 → 14,087 ms。批内三端 300 份已验签，收尾时外部任务检查被拦截。[离线复算](../artifacts/acceptance/NEXT-20261223-1211/restore1320/preview-OFF38.json)仅供诊断，未替代现场复核和 CHECK109。原执行唯一，等任务释放后只读对账，严禁重发。旧 CHECK108 已有后继，不再直接调用旧入口。

**12 月 24 日中午，新一轮真实四端。** [本轮记录](../artifacts/acceptance/NEXT-20261223-1211/eleven1220/README.md)覆盖独立 live11、lab11 和 Windows v30。先完成两手机各 100 条冷收，LG 末条 7.714 秒，摩托罗拉 3.478 秒。均自动入库、签收、列表齐全，逐条可见缺 157 份。随后 [N1 单批测速](../artifacts/acceptance/NEXT-20261223-1211/eleven1220/compare-LAN43.json)四源各 100 条、1,200 份全部入库可见且验签。按本机、虚拟机、LG、摩托罗拉计，P95 为 625、599、762、743 毫秒。最大反馈 79 毫秒。与上轮相比整批最大值从 1,037 降至 850 毫秒，最高 P95 从 759 变为 762 毫秒。

[摩托罗拉单独退出后补收](../artifacts/acceptance/NEXT-20261223-1211/eleven1220/compare-M15MO04.json)从 500 条真实历史开始，220 条自动收齐，最后一条从 20.509 秒降到 16.348 秒。第 150 到 151 条之间仍停顿 5.953 秒。最早入库 100 条用 3.623 秒，按前 100 个派发 ID 全齐则为 16.328 秒。可见记录缺 193 份，虚拟机同伴重启后最后 20 条的新偏移参照未单独留存。新版 N3、其他目标和本人操作仍须独立验证，第一阶段尚未整体通过。

13:16 [CHECK108](../artifacts/acceptance/NEXT-20261223-1211/eleven1220/final-CHECK108.json) 复读双 Windows 各 720 条无重复，水位 4,322，累计 2,160 份签收，未结 0。四端测试客户端已退出，独立实验服务保留。上次 11:53 的候选准备状态已更新，所有已用批次禁止重复执行。

**12 月 24 日 11:53，新增[候选交接](../artifacts/acceptance/NEXT-20261223-1211/offline-20261224-1120.json)。** [Android lab11](../artifacts/acceptance/NEXT-20261223-1211/inbox11/README.md)与 [Windows v30](../artifacts/acceptance/NEXT-20261223-1211/win1120/README.md)已独立构建。[双端实物及服务端来源](../artifacts/acceptance/NEXT-20261223-1211/pair1120/README.md)与[128 项工具清单](../artifacts/acceptance/NEXT-20261223-1211/tools1120/README.md)核对通过。新组合在临时副本中通过 647 项，尚未部署，live11 仅为预留标识，未建立服务或测试身份。原 live10 已清退，所有旧命令失效。

新包针对手机第 150 至 151 条之间的签收等待。宿主验证不代表实机提速。下一次须先完成新控制器外层保护、时限清退和四端空库零发送核验，再按顺序验证两机各 100 份冷收、N1/N3 和单独的 MD-15。不得使用旧控制器直接部署。V-W 客户端退出期间的独立校时、MD-14 T1 非 LAB 文字输入仍未接入。收尾项目卷和系统卷分别高出保留线 30.92、90.65 GiB。部署前重新读取各端空间，虚拟机上次仅高出保留线 2.93 GiB。

**12 月 24 日 17:23，离线校时验证。** [本机单向断流复测](../artifacts/acceptance/NEXT-20261223-1211/utc1720/README.md)发现关闭响应读端后持续发送，旧原型仍能保持运行。增加逐答确认的候选在本机拒绝了错误续问。首轮首问超时差上限已留证，同一工具独立复测 11 例符合预期。尚未实测 SSH、远端退出和重启，不能接入现用控制器或计入四端成绩。

**12 月 24 日 10:31，离线准备。** [MD-14 正文映射](../artifacts/acceptance/NEXT-20261223-1211/body1020/README.md)已覆盖同正文不同 ID 的合成反例。[独立 UTC 原型](../artifacts/acceptance/NEXT-20261223-1211/utc1020/README.md)已在本机验证空闲和残缺输入自行退出，尚缺虚拟机 SSH 和实机进程监督。两项均不能放行实机或增加通过数。本机项目卷高出保留线的余量从 41.31 GiB 降到 13.32 GiB，禁止假设可沿用先前读数。

**12 月 24 日 10:26 更新，live10 已结束。** 10:21 四端读回 10,784 个事件并核实原始签收，实验服务已退出。停机后两副本复核，各 3,516 份验签一致，水位 7,034，未结 0。见[终态交接](../artifacts/acceptance/NEXT-20261223-1211/handoff-20261224-1026.json)与[退出及复核记录](../artifacts/acceptance/NEXT-20261223-1211/close1020/README.md)。下方关于旧批次接续、认领、启停和清退的操作均已失效。保留原件和认领，不重启、不重试、不补发。

本次新增发送 0。此前 N1、N3 共 800 条、2,400 份投递入库验签完整，[手机逐条可见仍缺 153 份](../artifacts/acceptance/NEXT-20261223-1211/speed21/CHECK105-b26358a8ddbf-1ae68125.md)，第一阶段未通过。下一独立候选使用新身份、空库、新批号及经验证的独立入口。先核空间和锁、时钟、双副本及冷收前置条件。虚拟机仅高出保留线 2.93 GiB，部署前重读。按[从零开始的场景预算](../artifacts/acceptance/NEXT-20261223-1211/scope0820/README.md)核算真实历史，区分虚拟机应用退出与实验链路中断。所有未上线的候选分开验证。

**12 月 24 日 09 时 31 分。** [本机交接](../artifacts/acceptance/NEXT-20261223-1211/handoff-20261224-0931.json)核实原服务和双副本，水位 7,034，签收 3,516，未结 0。10:20 先查[最新认领](../artifacts/acceptance/NEXT-20261223-1211/claims0620/README.md)、控制器与设备任务，优先按[原服务清退说明](../artifacts/acceptance/NEXT-20261223-1211/guard22/README.md)现场对账退出。

[Android 独立回归](../artifacts/acceptance/NEXT-20261223-1211/release0920/README.md)修正 6 种错误后收件未恢复却记录成功的问题，另测[地址编辑与保存](../artifacts/acceptance/NEXT-20261223-1211/draft0920/README.md)。[Windows 独立回归](../artifacts/acceptance/NEXT-20261223-1211/late0920/README.md)中晚换节点的待发请求提前 1,748 ms 进入模拟处理器，仍返回 403。未部署或新增实机证据。[虚拟机停机校时核验](../artifacts/acceptance/NEXT-20261223-1211/clock0920/README.md)未找到可直接替代逐条应用探针的既有通路。

**12 月 24 日 08 时 37 分。** [本机交接](../artifacts/acceptance/NEXT-20261223-1211/handoff-20261224-0837.json)复核原服务及双副本，水位 7,034，签收 3,516，未结 0。未新增实机样本，未部署。10:20 先查[认领和交接](../artifacts/acceptance/NEXT-20261223-1211/claims0620/README.md)、任务和控制器，再按[原服务清退规则](../artifacts/acceptance/NEXT-20261223-1211/guard22/README.md)核对现场。原身份不可复用。

[Windows 隔离回归](../artifacts/acceptance/NEXT-20261223-1211/schedule0820/README.md)复现并修正等待期间关闭自动同步后仍会拉取一次的问题。[Android 并发回归](../artifacts/acceptance/NEXT-20261223-1211/hold0820c/README.md)中，同一客户端在一秒限流期间没有再次写入请求正文，重建客户端仍会丢失等待状态。两组均采用模拟网络。[后继空库预算](../artifacts/acceptance/NEXT-20261223-1211/scope0820/README.md)列出历史差额与 V-W 退出时的校时缺口。

**12 月 24 日 07 时 34 分。** [本机交接](../artifacts/acceptance/NEXT-20261223-1211/handoff-20261224-0734.json)复核原服务和双副本，签收 3,516，未结 0。10:20 先核对[公开认领](../artifacts/acceptance/NEXT-20261223-1211/claims0620/README.md)、实际控制器和[原服务清退条件](../artifacts/acceptance/NEXT-20261223-1211/guard22/README.md)。

[Windows 换节点实验](../artifacts/acceptance/NEXT-20261223-1211/recheck0720/README.md)让一份待发请求提前 2,005 ms 进入模拟处理器，续页仍等满七秒。该待发请求返回模拟 403。[Android 短限流实验](../artifacts/acceptance/NEXT-20261223-1211/header0720/README.md)中四个提前重试例均按要求等待，极大日期仍有长期阻塞风险。候选未部署，四端验收计数不变。

**12 月 24 日 06 时 38 分。** [本机交接](../artifacts/acceptance/NEXT-20261223-1211/handoff-20261224-0638.json)复核原服务和双副本，签收 3,516，未结 0。10:20 优先复查[原有认领](../artifacts/acceptance/NEXT-20261223-1211/claims0620/README.md)和[现场清退条件](../artifacts/acceptance/NEXT-20261223-1211/guard22/README.md)。

[Windows 无界面实验](../artifacts/acceptance/NEXT-20261223-1211/align0620/README.md)在 12 秒模拟限流下将下一条入库等待从 15,032 降至 12,010 ms。[Android 传输方法实验](../artifacts/acceptance/NEXT-20261223-1211/header0620/README.md)复现服务器要求等 30 秒、正文却要求切换节点时提前重试的问题，独立修订阻止了四次提前重试。均未部署。实机是否遇到过这些响应仍未知，四端成绩和第一阶段计数不变。

**12 月 24 日 05 时 35 分。** [本机交接](../artifacts/acceptance/NEXT-20261223-1211/handoff-20261224-0535.json)复核原服务和两副本，CHECK105 签收 3,516，未结 0。未接触手机、远端或桌面，未部署，实机计数未变。10:20 优先核对[原服务清退条件](../artifacts/acceptance/NEXT-20261223-1211/guard22/README.md)。

[Windows 隔离对照](../artifacts/acceptance/NEXT-20261223-1211/pending0520/README.md)发现拉取和签收都被限流时，先签收让下一条入库多等 5,998 ms。保持先拉取顺序。该实验使用内存存储和模拟服务，未证明实机收到限流响应。[摩托罗拉旧样本](../artifacts/acceptance/NEXT-20261223-1211/mobile0520/README.md)能确认第三批 50 份签收对应的入库范围，批内次序与重试次数未知。

**12 月 24 日 04 时 36 分。** [本机交接](../artifacts/acceptance/NEXT-20261223-1211/handoff-20261224-0436.json)复核 CHECK105 的 3,516 份签收，未结 0。没有新增实机样本，10:20 优先核对[原服务清退](../artifacts/acceptance/NEXT-20261223-1211/guard22/README.md)。

[非空页隔离回归](../artifacts/acceptance/NEXT-20261223-1211/inbox0420c/README.md)验证 21 条签收分批完成，取消后可从已保存位置继续。[续页限流对照](../artifacts/acceptance/NEXT-20261223-1211/pages0420/README.md)中提前处理签收会推迟末条入库，暂不采用。[摩托罗拉旧记录](../artifacts/acceptance/NEXT-20261223-1211/mobile0420/README.md)进一步区分了两批签收之间的间隔和批内请求耗时。候选未部署，未计入实机验收。

**12 月 24 日 03 时 33 分。** [本机交接](../artifacts/acceptance/NEXT-20261223-1211/handoff-20261224-0333.json)复核 CHECK105 的 3,516 份签收，未结 0，无新增实机样本。10:20 优先核查[原服务清退](../artifacts/acceptance/NEXT-20261223-1211/guard22/README.md)。

[前台排队实验](../artifacts/acceptance/NEXT-20261223-1211/front0320b/README.md)在等待一秒后优先重查双方名单，避免自动拉取连续被限流时前台无法发起投递。[空页恢复](../artifacts/acceptance/NEXT-20261223-1211/catch0320/README.md)仍需排队约一秒，未测真实送达或界面反馈。[Android 查阅模型](../artifacts/acceptance/NEXT-20261223-1211/history0320/README.md)补查了单独清表与恢复时的会话失效。均未部署，不计入实机验收。

**12 月 24 日 02 时 39 分。** [本机交接](../artifacts/acceptance/NEXT-20261223-1211/handoff-20261224-0239.json)复核 CHECK105 原服务与库存，签收 3,516，未结 0。未接触手机或远端，实机进度未变。10:20 先核[原服务清退条件](../artifacts/acceptance/NEXT-20261223-1211/guard22/README.md)。

[一秒限流的引擎回归](../artifacts/acceptance/NEXT-20261223-1211/short0220b/README.md)确认实验冷却逻辑会让三份未发请求被误记失败。单独增加待发判断后误记降至零，冷却期保存从 4 次降至 0 次。测试主动再次轮询时三份均可提交到内存处理器，排队仍等约一秒。未验证真实送达或自动唤醒。另核对 [Android 旧会话](../artifacts/acceptance/NEXT-20261223-1211/history0220/README.md) 和 [Windows 历史位置](../artifacts/acceptance/NEXT-20261223-1211/scroll0220/README.md) 两项离线模型。候选未部署，不计入实机。

**12 月 24 日 01 时 42 分。** [交接](../artifacts/acceptance/NEXT-20261223-1211/handoff-20261224-0142.json)核对 CHECK105 原服务和库存，签收 3,516，未结 0。未接触手机或远端。10:20 先核对[原服务清退条件](../artifacts/acceptance/NEXT-20261223-1211/guard22/README.md)，认领和最终回执都在 guard22 目录。未新增实机样本。

[Windows 到期签收](../artifacts/acceptance/NEXT-20261223-1211/fair0120/README.md)已在隔离宿主验证取消、保存失败、前台让行与持续冲突。[Android 历史查询](../artifacts/acceptance/NEXT-20261223-1211/history0120b/README.md)复现查阅旧记录时新增 50 条把旧页挤出，独立续页可读到原边界之前的 50 条。[滚动合并](../artifacts/acceptance/NEXT-20261223-1211/list0120/README.md)只有模拟队列及局部编译证据。候选均未部署，实际界面与 MSG-06 仍待验，不计入 N3。

**12 月 24 日 00 时 37 分。** [本机交接](../artifacts/acceptance/NEXT-20261223-1211/handoff-20261224-0037.json)仍以 CHECK105 为准。原服务签收 3,516，未结 0，未新增实机活动。10:20 优先核最新动作和认领，按[原服务清退说明](../artifacts/acceptance/NEXT-20261223-1211/guard22/README.md)留足退出时间。

[两部手机的 153 份可见缺口](../artifacts/acceptance/NEXT-20261223-1211/mobile0020/README.md)均在首次进入数据源时的本批靠后位置。按已出现的本批消息从新到旧排列，LG 在第 9 位之后，摩托罗拉在第 10 位之后。原始记录与上一版各 100 条的复核符合相同模式。位置不能代替屏幕证据，不补时标。历史查阅按 MSG-06 独立验证。[Windows 持续来信试验](../artifacts/acceptance/NEXT-20261223-1211/fair0020/README.md)验证旧签收提前与新签收顺延的代价，[限流路径核查](../artifacts/acceptance/NEXT-20261223-1211/server0020/README.md)仅为源码与模型。新补丁未部署，第一阶段结论不变。

**12 月 23 日 23 时 39 分。** [本机交接](../artifacts/acceptance/NEXT-20261223-1211/handoff-2339.json)核对原服务与 CHECK105 库存，签收 3,516，未结 0。未动实机或远端，四端最后回读仍为 22:09。12 月 24 日 10:20 先核现场、执行锁与最新认领，按[清退规则](../artifacts/acceptance/NEXT-20261223-1211/guard22/README.md)优先保障原服务按期退出。

[Windows 26+1 对照](../artifacts/acceptance/NEXT-20261223-1211/win2320/README.md)加入未完成旧信重拉。820 条合成历史下，从首次模拟签收响应到新信入库的单场用时由 1,372.774 降到 581.553 ms，返回正文由 33 增至 46 份。100 条整批仍按原逻辑处理。[限流及重试](../artifacts/acceptance/NEXT-20261223-1211/win2320busy/after30.md)核对了 30 秒到期后的暂存恢复和重复冲突。[Android 离线回放](../artifacts/acceptance/NEXT-20261223-1211/android/trace2320/README.md)新增 5 组矛盾时序拦截。上述均未部署，实机收发计数、手机逐条可见缺口及第一阶段结论不变。

**12 月 23 日 22 时 51 分。** [交接](../artifacts/acceptance/NEXT-20261223-1211/handoff-2251.json)仍为 CHECK105。原服务与已结库存复核通过，未新增实机发送，最后一次四端事件回读为 22:09。12 月 24 日 10:20 先核最新动作和现场，依[原服务清退规则](../artifacts/acceptance/NEXT-20261223-1211/guard22/README.md)预留退出时间。无已核准且能按时完成的后继批次时优先清退。

[Windows 独立串行实验](../artifacts/acceptance/NEXT-20261223-1211/win23f/README.md)在 820 条合成历史下，首个模拟签收响应到下一条入库由 1,553.583 降至 551.623 ms。[关闭再重建引擎](../artifacts/acceptance/NEXT-20261223-1211/win23g/README.md)时由 1,337.395 降至 545.757 ms。均为一组 21+1 条的宿主对照。[积压模型](../artifacts/acceptance/NEXT-20261223-1211/win23model/README.md)表明部分规模会延后原批签收。候选保持隔离。后续应同时计时新消息入库、原批和全部签收，保留前台让行、逐份持久化及失败路径。Android 调度、下载、签收重试与多设备原记录见[分项结果](../artifacts/acceptance/NEXT-20261223-1211/README.md#实机进度)。

**12 月 23 日 22 时 17 分。** [最新交接](../artifacts/acceptance/NEXT-20261223-1211/handoff-2217.json)保持 CHECK105。[四端只读核对与清退演练](../artifacts/acceptance/NEXT-20261223-1211/guard22/README.md)中 10,784 条事件匹配，原签收 3,516，未结 0，无新增发送。仅 live10 原副本服务保留运行，清退仅离线演练。12 月 24 日 10:20 先查现场及后续交接，提前清退并核实真实退出。仅在没有新批次、没有认领且版本和所有摘要均匹配时，按该说明使用 CHECK105 专用入口。若现场已变化，则不得套用旧清退证据。

[手机](../artifacts/acceptance/NEXT-20261223-1211/android22/README.md)、[Windows](../artifacts/acceptance/NEXT-20261223-1211/win22/README.md)和[签收分段](../artifacts/acceptance/NEXT-20261223-1211/server22/README.md)复核定位了等待较长的区间，尚未确定触发原因。[Android 群密封容量补丁](../artifacts/acceptance/NEXT-20261223-1211/android/space22/README.md)只在隔离副本通过宿主回归和两个 Kotlin 方法编译，未部署。新混合场景还需独立评审后继入口与故障清退。下方已结束批次仅作历史记录。

**12 月 23 日 21 时 56 分。** [四端实机测速与接续](../artifacts/acceptance/NEXT-20261223-1211/recover21/README.md)及[完整对比](../artifacts/acceptance/NEXT-20261223-1211/speed21/CHECK105-b26358a8ddbf-1ae68125.md)已封存。Windows v29 与 Android inbox10 的 N1、N3 共 800 条，2,400 份投递均入库验签，最慢发送端 P95 上界 759 ms，反馈最大 87 ms。前台实验链路复网后 400/400 在 10 秒内自动入库，最晚 7.467 秒。两手机列表各 100 条，逐条可见共缺 153 份。中断的 OFF35 独立剔除。另有[跨重启签收记录补丁](../artifacts/acceptance/NEXT-20261223-1211/mobile21b/README.md)仅宿主通过，未部署。

本版当前以 CHECK105 为准，客户端已退出，未结 0。旧标签和观察器均不得重跑，18:00 的当日例外已结束。live10 原服务最迟 12 月 24 日 12:26:43 前清退。历史 1,172 条，仍须验证约 4,900 条长历史、真实屏幕及其余第一阶段项目。后续先离线验证对中断记录和旧签名的严格完整核对，再按独立目的分批积累，禁止重复灌库。

**12 月 23 日 17 时 18 分。** [虚拟机断网补收及重启复核](../artifacts/acceptance/NEXT-20261223-1211/recovery-1717.md)已封存。断开 1,806.375 秒，复网后 100 条自动入库，单调上界中位 1,946.5、P95 3,114、最大 3,249 ms，起始历史 820 条。已测 600/800 条、1,800 份投递，未见丢失重复或可见缺测。两副本 2,760 份签收，未结 0。手机及实验客户端已在 18:00 前退出。仅本轮应用了用户允许的当日退出期限。剩余手机两轮按[逐批复核](../artifacts/acceptance/NEXT-20261223-1211/outage/README.md)继续，OFF36 和 CHECK101 已用，禁止重跑。

**12 月 23 日 15 时 42 分。** [OFF33 认领后中止](../artifacts/acceptance/NEXT-20261223-1211/outage/aborted-OFF33.json)，安装阶段摩托罗拉空间读数未知，未启中继、未断网、未发送。该标签已用，不得重跑。15:39 [四端退出复查](../artifacts/acceptance/NEXT-20261223-1211/outage/reconciled-OFF33.json)通过。队列空闲，签收 2,460，水位 4,922，未结 0。虚拟机超出保留线 3.51 GiB，两手机超出 65.51 和 197.99 GiB。实机速度仍为 500/800 条，1,500 份送达，待验虚拟机和两手机各 100 条断网补收。15:41 新标签 OFF36 仅通过预检，此后共享任务再次出现，未认领或发送。先读[最新单批交接](../artifacts/acceptance/NEXT-20261223-1211/outage/README.md)，按实际占用、时段和余量重新检查。下方旧说明只作过程记录。

[Android 群文件复制与消息写入对照](../artifacts/acceptance/NEXT-20261223-1211/android/pending15/README.md)、[Windows 群收件人变更对照](../artifacts/acceptance/NEXT-20261223-1211/win15/host-1540.md)、[签收处理器与双库校验](../artifacts/acceptance/NEXT-20261223-1211/server15/host-1538.md)完成隔离验证。均未部署或计为实机交付通过。

**12 月 23 日 14 时 45 分。** [原库复核](../artifacts/acceptance/NEXT-20261223-1211/outage/gate-1445.json)确认 2,460 份已签收、未结 0。共享任务仍在使用摩托罗拉相关资源，OFF33 没有启动。先核对[最新接续](../artifacts/acceptance/NEXT-20261223-1211/README.md)。[Windows 重连](../artifacts/acceptance/NEXT-20261223-1211/win14/README.md)新增 467 ms 的分段已核清，未改退避。[Android 联合回归](../artifacts/acceptance/NEXT-20261223-1211/android/combo14/README.md)在模拟文件桥上消除了 84 个旧成员快照发布情形，晚锁屏仍有 4 个暂时外露场景。宿主及编译检查均不抵扣实机。当前测速仍为 500/800 条。

**12 月 23 日 13 时 58 分。** [本机 OFF32 分段对照](../artifacts/acceptance/NEXT-20261223-1211/win13/README.md)确认实验中继断开 1,804.971 秒，100/100 在 10 秒内自动入库。末条上界 2,702 → 3,213 ms，起始历史 500 → 720 条，复网至进入同步多等 467 ms。[CHECK100 重启回读](../artifacts/acceptance/NEXT-20261223-1211/outage/final-CHECK100.json)双 Windows 各 820 条，签收 2,460，水位 4,922，未结 0。[本候选测速](../artifacts/acceptance/NEXT-20261223-1211/outage/coverage-CHECK100.json)已完成 500/800 条，1,500 份均已验签、入库并观测到可见事件。虚拟机 OFF33 启动前有跨项目任务冲突，未发新消息。先查[单批接续记录](../artifacts/acceptance/NEXT-20261223-1211/outage/README.md)及最新现场。另有 [Android 签收顺序修订](../artifacts/acceptance/NEXT-20261223-1211/android/fair13/host.md)和[服务计时模块离线测试](../artifacts/acceptance/NEXT-20261223-1211/server13/README.md)通过隔离验证，均未部署。第一阶段仍未完成。

**12 月 23 日 13 时 05 分。** [四端新旧实测与分段结果](../artifacts/acceptance/NEXT-20261223-1211/README.md)已收录 live10 的 SEED37、LAN42、CHECK98、M15MO03 和 CHECK99。两手机各 100 条冷收均在 10 秒内入库，四源局域网 P95 上界为 620、622、759、731 ms，1,200 份均已签收、入库并有可见记录。另一次摩托罗拉 220 条补收末条上界 51,336 → 20,509 ms，起始历史量不同，第 151 条前仍等 9,723 ms。[CHECK99](../artifacts/acceptance/NEXT-20261223-1211/final-CHECK99.json)双 Windows 各 720 条，两副本 2,160 份，未结 0。OFF32 已占用，13:04:37 已断开本机实验中继。先检查[新批次目录](../artifacts/acceptance/NEXT-20261223-1211/outage/README.md)及现场状态，不按旧命令重跑，不能把进行中当成通过。

**12 月 23 日 12 时 29 分。** [四端独立候选与清退记录](../artifacts/acceptance/NEXT-20261223-1211/README.md)为最新交接入口。live09 已停止，5,805 份签收全部核清，禁用旧版接续步骤。live10 使用 Windows v29、Android inbox10 和经 647 项回归的独立控制器。PREP10 实际部署回读及 [CHECK97](../artifacts/acceptance/NEXT-20261223-1211/final-CHECK97.json) 零发送复读均通过。任一手机未连续收齐 100 条、签收不清、冷收耗时超过 10 秒或时钟无法核实，均禁止开始四端新发送。执行前检查新目录中是否有后续记录，不重放已有批次。

**12 月 23 日 11 时 58 分。** [M15MO02 中断核对与 CHECK96 复读](../artifacts/acceptance/FOUR-20261223-AM/handoff-CHECK96.md)确认虚拟机独立发收及重启，摩托罗拉实验包恢复后自动补收 220/220，逐条可见 27。新投递 660 份已全部签收。首百条因校准超过 60 秒时效缺测，整批测速未通过，禁止重发。第 100 至 101 条间隔 23,052 ms。双 Windows 零发送复读各 1,935 条，双副本签收 5,805，未结 0。独立双探针控制器组合通过 622 项隔离测试，未部署，尚无实机提速结论。

**12 月 23 日 10 时 39 分。** [CHECK95 复读与服务端操作身份](../artifacts/acceptance/FOUR-20261223-AM/README.md)确认原版两台 Windows 离屏重启后各读回 1,715 条，5,145 份签收、未结 0，未新增发送。停 LG 的 M15LG01 旧批已核对两副本各 1,320 次写入与签收操作的设备公钥身份。只读拉取缺独立日志。摩托罗拉连续有其他回归任务，停摩托罗拉的 220 条新批只完成计划检查。不得重跑 CHECK95 或在其他作业间抢用手机。六项尚有缺口。

**12 月 23 日 09 时 21 分。** [六项进度和 CHECK95 接续](../artifacts/acceptance/NIGHT-20261223-0921/README.md)记录四端原版实测与本轮隔离结果。六项均有缺口。Windows 保存信任失败后排队发送仍错误选人的 8 组、Android 在线群发在提交前处理移除后仍写入该目标的文本与文件 2 组，复测均已拦截。候选通过 Android 635 项、Windows 33 组配对和 24 组排队验证，未部署。本机核清旧版 CHECK94 的 5,145 份签收，未结 0。10:20 后须重新核实现场，先复读、独立封存，再考虑 220 条专项。

**12 月 23 日 08 时 24 分。** [补收、验证群与附件回归](../artifacts/acceptance/NIGHT-20261223-0824/README.md)使用真实宿主 SQLite 和模拟传输。在 8 个点击位置，自动补收中提交文本前等待的签收数中位从 25 降至 1，P95 和最大均从 50 降至 1，实际时延待测。Android 验证群的 12 组解码、成员合并与收件人筛选中，偏差从 7 降至 0。Windows 选中文件后同路径替换导致误用内容从 16/16 降至 0/16。Android 组合 585 项通过，Windows 62 组配对及 18 组重选通过。历史信任来源、密封期间成员变化和实际交付仍待测。候选未部署，CHECK94 现场保留。10:20 前不调度四端，第一阶段尚未通过。

**12 月 23 日 07 时 20 分。** [自动补收与发送复测](../artifacts/acceptance/NIGHT-20261223-0720/README.md)在隔离副本中复现 Android 排队期间切换会话或编辑草稿后可能发错对象或正文。修复后，文本选错对象从 7/64 降至 0/64，正文错误从 9/64 降至 0/64，文件选错对象从 12/87 降至 0/87。首批签收中点击发送的 3 组模拟对照，提交前等待签收数中位由 75 降至 25，实际耗时待实机验证。Windows 同文新稿误清的 24 例复测均通过。Android 540 项宿主测试、Windows 62 组观察及两端百人联系人乱序合并和冲突回滚通过。未部署，现场仍为 CHECK94，10:20 前不调度四端，第一阶段仍未通过。

**12 月 23 日 06 时 20 分。** [自动收件与联系人互通复测](../artifacts/acceptance/NIGHT-20261223-0620/README.md)中，Android 连续限流的 5 组虚拟时钟对照在限流届满后的额外等待均从 3 秒降至 0 秒。另 6 组已有提示与轮询交错时，启动后的普通同步次数合计从 12 降至 6。339 项宿主回归通过。Windows 和 Android 互换同一合成联系人的 8 个版本，两端乱序接收 14 次并逐次重开、重复接收，版本与删除状态逐项一致。未部署，未增加实机样本或变更第一阶段结论。现场保持 CHECK94，10:20 前不安排四端。

**12 月 23 日 05 时 20 分。** [本轮隔离复测](../artifacts/acceptance/NIGHT-20261223-0520/README.md)中，Android 限流到期至进入普通同步的额外等待在 12 组虚拟时钟样本上中位数从 2,361.5 降至 0 毫秒，P95 从 4,900 降至 0.999 毫秒。两侧各观察到 36 次普通同步。没有实机收发新样本。另修复 Android 锁定后旧弹层和文件回调仍可操作、Windows 过期认证覆盖新锁定等问题。Android 294 项宿主检查与 Windows 28 个观察点、联合编译通过，均未部署。原 live09 保持 CHECK94，第一阶段仍未通过。10:20 前不调度四端，新组合补丁仅用于下一独立候选。

**12 月 23 日 04 时 20 分。** [隔离复测与新候选](../artifacts/acceptance/NIGHT-20261223-0420/README.md)修复了 Android 同步入口读取与保存时序、本地锁和外部导入问题。两平台各 8 组联系人冲突中，误写入并生成待签收记录的情况均从 6 组降至 0 组。Android 213 项宿主检查与 Windows 联合编译通过，均未部署。更新重启后复核本机原服务仍连续，CHECK94 未结 0。10:20 前不调度四端，现场继续用原客户端和控制器。新组合补丁仅供独立候选使用。

**12 月 23 日 03 时 23 分。** [宿主故障复测](../artifacts/acceptance/NIGHT-20261223-0323/README.md)发现 Android 普通配置在编辑同步入口时可能卡住自动收件。保存合法入口后两次唤醒，原逻辑完成 0 次，隔离修复后完成 2 次。私有实验固定地址的对照前后都完成 2 次。Windows 新的签收轮转候选仅通过合成故障和联合编译。均未部署，仍按 CHECK94 和原控制器接续，实机通过数不变。

**12 月 23 日 02 时 23 分。** [隔离故障复测和长历史对照](../artifacts/acceptance/NIGHT-20261223-0223/README.md)记录了 Android 签收重试、签名及确认状态写入失败、Windows 连续发送和冲突退避。新补丁未部署。局部索引缩短了空队列查询时间，4,900 条历史下整批签收没有提速。仍按 CHECK94 和原版本接续。[跨日检查](../artifacts/acceptance/NIGHT-20261223-0223/handoff/README.md)仅核验脱敏记录，现场仍须独立检查。10:20 前不安排四端，之后为两次零发送复读与 MD-15 共预留至少 5,550 秒，另留预检、封存和清退时间。

**12 月 23 日 01 时 20 分。** [本轮复核、两处修复及对照结果](../artifacts/acceptance/NIGHT-20261223-0120/README.md)均来自隔离副本和旧记录。Android 多设备账户须使用账户恢复词入口，旧版单设备备份恢复入口存在误用风险。Windows 签收冲突时的合成排队 P95 从 245.545 降至 0.918 毫秒，真实局域网两批的原发送锁等待最大仅 0.024 毫秒。不能宣称实机提速。两项均未部署，仍以 CHECK94、原控制器和原客户端为准。

**12 月 23 日凌晨。** [隔离验证与控制器顺序](../artifacts/acceptance/NIGHT-20261223-0022/README.md)更新了独立候选的第三份补丁。在自动冷收证据封存后、首次打开聊天之前分别只读两机列表，观测单列。594 项控制器回归通过。Flutter 宿主验证发现列表不动时也能发生图层重挂，不能据此补记可见事件。Windows 四批签收组间的再次拉取都在第 100 条入库之后。以上均未部署或新增实机成绩，live09 保持 CHECK94 和原控制器。

**12 月 22 日夜间复核。** [同一信封与会话的原始记录](../artifacts/acceptance/NIGHT-20261222-2321/visibility/原信封复核.md)显示，两机各 100 条冷收、各 100 条前台复网均进入列表，入库到列表 P95 为 325 至 342 毫秒。逐条可见仍缺冷收 160、N3 150 份。Flutter 宿主复现了缓存行滚入后不重建造成的漏测，无法据此认定旧消息在屏幕显示。详见[本轮隔离验证和接续](../artifacts/acceptance/NIGHT-20261222-2321/README.md)。尚未部署，实机沿用 CHECK94 和原包。

**12 月 22 日 23 时 16 分。** [夜间隔离准备](../artifacts/acceptance/NIGHT-20261222-2252/README.md)完成 Android 独立包构建和验签，171 项宿主测试、566 项控制器测试通过。Windows 候选复核本地 477 个文件，远端复读为模拟验证。均未部署，不增加实机分数。实机仍沿用下方 CHECK94 与原候选。后续先按[六组索引](../artifacts/acceptance/NIGHT-20261222-2252/coverage/README.md)查缺。

**12 月 22 日 22 时 47 分。** 先看[晚间实测表](../artifacts/acceptance/FOUR-20261222-EVENING/README.md)、[收尾状态](../artifacts/acceptance/FOUR-20261222-EVENING/postflight.json)和之后的批次。停 LG 的 MD-15 实测 220 条，MD-18 两部手机分别退出超过 30 分钟，各补齐 120 条。两机前 100 条上界分别为 7,043、3,505 ms，全批为 18,716、13,851 ms。停摩托罗拉的 MD-15 在确认第 66 条后中断，原信封全核清，未发 154 条作废。[CHECK94](../artifacts/acceptance/FOUR-20261222-PM/final-CHECK94.json) 双 Windows 各读回 1,715 条，签收 5,145 份，两副本水位 10,292，未结 0。四端已清退。第一阶段未通过。

**下一窗口。** 保留 live09 的原服务和原身份，不重建。原部署仍用 v28、inbox9a、cargo-stage1-v2。后续按[新工具摘要](../artifacts/acceptance/FOUR-20261222-PM/tool-review-dispatch.json)及上游 CHECK89、CHECK87 核对。确认服务连续、原始库存、部署、时钟、设备、容量、队列、预约和跨项目锁，执行零发送双机复读。时间足够时以新批复测停摩托罗拉的 MD-15，按最新清账 CHECK 先做只读预检。已使用的任何标签不得再开。M15MO02 仅在 22:47 做过只读预检，当时保护前余量不足，未启动。服务有效期至 12 月 23 日 14:24:30，另留清退时间。Android 续页与限流修复仅通过隔离验证。Windows 新观测接口未部署。不得将实验补丁用于原候选或把这两项记为实机提速。

**12 月 22 日 21 时 16 分。** [晚间实测和基准对账](../artifacts/acceptance/FOUR-20261222-EVENING/README.md)中，OFF30 中断后按原 ID 全部补收，OFF31 完成摩托罗拉断网 30 分钟自动恢复，100 条末条入库上界 4,604 ms。CHECK90 双 Windows 重启各读回 1,189 条，签收 3,567 份，未结 0。live09 已有 N1 和 N3 各 400 条，2,400 份均入库验签，LG 与摩托罗拉仍缺 77 和 73 份逐条可见。移动网络暂缓。保留原始中断与缺测。M15LG01 已启动，先核对控制器和最新记录，禁止重入或重发。

**12 月 22 日 19 时 20 分接续。** [四批 Windows 复网和两轮局域网分段](../artifacts/acceptance/EVENING-20261222-1920/README.md)均按原事件复算。四批均在第 21 次保存完成 100 条入库，105 次签收相关保存全部在此之后。LAN41 中 LG 发出的两条确定超过 1 秒的消息，在三个接收端各自入库最慢的两条中均有出现。对应本机负载也较高，原因未定。保留所有样本，正式测速前避开重负载。19 时未新增发送，20:20 仍优先核验 CHECK87 后的现场并复测摩托罗拉。

**12 月 22 日 18 时 53 分。** [4,900 条合成历史对照](../artifacts/acceptance/EVENING-20261222-1820/README.md)中，本机实验库所在卷的收件及游标写入 22 次降至 20 次，100 条末条却从 7,046.514 ms 增至 7,475.220 ms。主节点与传输使用替身。先保留 v28，不能据此宣称候选提速。Android 超过两页的续页补丁通过 79 项隔离测试，未部署。Windows 重启与跨批核验定向回归 28 项通过。未新增实机发送，20 时 20 分按下文优先处理摩托罗拉 N3。

**12 月 22 日 17 时 58 分复核。** [晚间准备和六项进度](../artifacts/acceptance/EVENING-20261222-PREP/README.md)记录了 CHECK87 后的 2,967 份签收、未结 0、虚拟机退役部署清理和独立补丁对照。第一阶段按每小时 20 分接续，保护时段跳过受保护设备，已有控制器运行时不重入。20 时 20 分优先复测摩托罗拉的 N3。待新批次重启对账后，再用[单端停机控制器](../scripts/stage1/mixed_session.py)做手机目标 MD-15 和 MD-18。Windows 写入优化和两端观测补丁尚未部署。离线回归、历史回放和只读预检均不增加实机样本。

**12 月 22 日晚间复测前。** [只读核验和离线回归](../artifacts/acceptance/CONTINUE-20261222-PM/README.md)再次确认 CHECK87 的 2,967 份签收，未结 0。没有新的发送。实验包停止时两机均无可确认的前台活动，Wi-Fi 路由检查完成。OFF29 的超时更符合前台检查时限，手机角色与原因仍待查。现场时间、保护段和占用重新核实，正式前台检查仍由原控制器执行。新 Windows 观测补丁仅为后续独立候选准备，不替换 live09。[400 项工具回归](../artifacts/acceptance/CONTINUE-20261222-PM/regression.json)保留了原控制器及候选摘要。

**12 月 22 日下午实测。** [live09 四端实测](../artifacts/acceptance/FOUR-20261222-PM/README.md)使用 v28、inbox9a、cargo-stage1-v2。两手机冷收各 100/100，LAN41 四源 P95 为 693 至 843 ms。OFF25、OFF26、OFF28 本机、虚拟机、LG 复网末条上界分别为 2,702、4,463、6,895 ms。LG 有 77 条缺可见记录。OFF27 时钟检查中断，仅发 89 条，剩余 11 条作废。OFF29 已发 100 条，约 18 分 44 秒时监控超时。两次中断均只按原 ID 清账，189 条已全部核清，禁止补发。两次不计入 N3。[CHECK87](../artifacts/acceptance/FOUR-20261222-PM/final-CHECK87.json)两台 Windows 各 989 条，水位 5,936，签收 2,967 份，未结 0。

**接续 live09。** 先查[收尾](../artifacts/acceptance/FOUR-20261222-PM/postflight.json)及其后最新记录。四端已退出，私有服务和回环 TLS 留待接续。不要重建或重复准备。按[已部署清单](../artifacts/acceptance/PARALLEL-20261222-PM/candidate-inbox9a-v2.json)与[中断后工具基线](../artifacts/acceptance/FOUR-20261222-PM/tool-review-post-CHECK87.json)复核，检查实际在运行的服务、证书、两份库存、命令队列、时钟、签名、锁、设备空闲、容量和时间余量。若服务已离线或身份不连续，先对账，禁止用原编号重建。20 时 20 分窗口若状态连续，先用 CHECK88 零发送重启复读。预留至少 4,160 秒，用新批次 OFF30 从本机发往摩托罗拉，使用 `--four --count 100 --monotonic --vault --outage V-A --ui-source` 及固定 APK 路径和摘要。之后 CHECK89 复读。上述候选标签仅限尚未占用时使用。出现超时先查 `failure.json` 及可用的 `probe-timeout.json`，不得拼接或推定前台状态。按[六项分工](../artifacts/acceptance/PARALLEL-20261222-PM/README.md)继续独立批次和长历史。新候选准备双手机积压时至少预留 6,570 秒。

**12 月 22 日上午对照。** [live08 四端收发与断网补收](../artifacts/acceptance/FOUR-20261222-AM/README.md)使用 Windows v28 和 Android inbox8b。两手机冷启动各 100/100，LAN40 四端可见上界 P95 为 684 至 834 ms。OFF21 至 OFF24 四端各连续断开实验中继 30 分钟，复网后各 100/100 在 10 秒内自动入库。本机、虚拟机、LG、摩托罗拉末条上界分别为 2,431、3,190、8,429、5,274 ms。[网络测速汇总](../artifacts/acceptance/FOUR-20261222-AM/speed-coverage.json)核实 800 条及 2,400 份签收。手机断网恢复缺 143 份逐条可见事件。Windows 为离屏，仍须核实长历史、真实画面及其余第一阶段项目。OFF19、OFF20 中断的 144 条已按原 ID 全部核清，剩余 56 条未发，禁止重发或续发。

**live08 已结束。** [CHECK80](../artifacts/acceptance/FOUR-20261222-AM/final-CHECK80.json)两台 Windows 各 1,044 条，签收 3,132 份，未结 0。四端退出后应用更新中断服务，[复核](../artifacts/acceptance/FOUR-20261222-AM/after-update.json)确认 live08 已离线。保留原库，不复用该编号和身份。下文各旧版本操作只供复核。

### 12 月 21 日晚记录

**12 月 21 日晚。** 先读[本机复测和中断对账](../artifacts/acceptance/FOUR-20261221-EVE/README.md)及现场最新状态。[CHECK72](../artifacts/acceptance/FOUR-20261221-EVE/final-CHECK72.json) 双机各 1,560 条，双副本水位 9,362，签收 4,680 份，未结 0。OFF17、OFF18 先后遇到 LG 实验包退出前台，两组原信封均已核清，禁止重发。Windows v26 在网络已通时的[两次自然启动补收](../artifacts/acceptance/FOUR-20261221-EVE/windows-restart-backlog.json)分别用时 3,867、3,833 ms，均缺少连续前台断网 30 分钟的 N3 恢复计时。先确保没有其他控制器、人在使用或后台任务冲突，不要因锁暂时释放就反复唤醒设备。

### 12 月 21 日下午记录

**2026-12-21 16:37 [CHECK69](../artifacts/acceptance/FOUR-20261221-PM/final-CHECK69.json)。** [下午实测及下一版清单](../artifacts/acceptance/FOUR-20261221-PM/README.md)。live07 两机 v26 已离屏重启，各读回 1,360 条。水位 8,162，4,080 份验签，未结 0。已清退四端和转发，仅保留回环服务。服务预计最晚到 12 月 22 日 10:31，实际剩余寿命以当时检查为准。

v25 / inbox7b 已完成双机冷收、LAN39 及 [OFF13 至 OFF16](../artifacts/acceptance/FOUR-20261221-PM/N3-recovery.json) 四批断网实测。摩托罗拉发送 N1 可见 P95 上界 1,023 ms，本机断网恢复仅 75/100 在 10 秒内入库，末条上界 11,505 ms。第一阶段未通过。同条件不再重复刷盘。新一轮先用 v26 / inbox7c 核对两手机冷收和四端轮发，再优先复测本机 U-W 断网恢复，检查名册请求的时间并集和累计耗时、末次入库及签收。名册查询仍须逐封独立核验。

### 12 月 21 日上午记录

**2026-12-21 11:24 接续点为 [CHECK63](../artifacts/acceptance/FOUR-20261221-AM/final-CHECK63.json)。** [LAN38 中断与 LAN39 结果](../artifacts/acceptance/FOUR-20261221-AM/README.md)优先于旧记录。v25 / inbox7b 冷收上界为 LG 8,822、摩托罗拉 3,777 ms。四端完整轮发 400 条，1,200 份可见且验签。摩托罗拉发送的三目标可见 P95 上界为 1,023 ms，其余三个来源小于 1,000 ms。第一阶段未通过。已清退客户端和 LAN 转发，保留 live07 回环服务，最晚至 12 月 22 日 10:31 左右。两台 Windows 各读回 960 条，水位 5,762，2,880 份验签，无未结项。不追加或重放 LAN38。优先处理集中停顿和同候选 V-W、U-W 前台断网重连，再测两手机前台断网。先核清实际状态。

**2026-12-21 上午。** 先读[本轮记录](../artifacts/acceptance/FOUR-20261221-AM/README.md)及随后最新的现场对账。live06 已离线并过期，live07 使用独立的 lab7、全新身份及分盘目录，不能重放 live06 的任何命令。控制器会在创建批次前核对配置剩余时长，扣除服务端提前退出的 10 秒。准备两手机积压时还须给下一整批 100 条四端轮发预留 4,160 秒，并检查两部手机的时段、预约和锁。端点和证书仍须在线核验。

### 12 月 20 日晚的接续记录

**2026-12-20 21:01，当前接续点为 [CHECK60](../artifacts/acceptance/FOUR-20261220-EVE/final-CHECK60.json)。** [当晚记录及下一步](../artifacts/acceptance/FOUR-20261220-EVE/README.md)优先于下方历史步骤。如有更新批次，以核实后的最新状态为准。live06 的 4,200 条历史、12,600 份验签均已对齐，未结 0。客户端、实验包和转发均已退出。两手机今晚停止使用，次日恢复原保护段。隔离服务预计最多维持到 12 月 21 日约 10:25，次日首次检查先核剩余寿命，来不及完成批次就保留证据并转新环境。不得在即将退出的环境上先发积压。

v24 / inbox6f 已做双手机冷收、LAN37、OFF11 和 OFF12，禁止重复同条件发送。第一阶段未达标。先修复 Windows 两次强制保存随历史增长的性能问题，补充重连与长历史复测。保持落盘顺序及原有证据。仅通过合成测试的 [Windows 文件试验](../artifacts/acceptance/FOUR-20261220-EVE/windows-storage-offline.json)不得上线。N2、同候选四端 N3 和其余适用第一阶段清单继续待验。

### 12 月 20 日实测经过

**2026-12-20 19:53。** 已完成 [inbox6f 新版冷收和 LAN37](../artifacts/acceptance/FOUR-20261220-EVE/README.md)。两手机冷收上界分别 7,399 和 3,452 ms，N1 本机和虚拟机逐源上界 P95 仍超标。CHECK58 对齐 12,000 份，随后启动 OFF11、计划 OFF12。优先核实当前控制器和锁，若在执行不得操作设备、重复启动或改动现场。只读查看本轮记录。断网结束后分别核对 [两阶段规则](acceptance-stages.md) 中的恢复、签名、来源与渲染指标。Android 恢复的 `by_target[目标].sync_phases` 按校准墙钟分开统计联通到首次产生入库的同步与实际处理耗时，不能由此推算期间的每一次失败重试。

**2026-12-20 晚间初次接续。** 先读[晚间记录](../artifacts/acceptance/FOUR-20261220-EVE/README.md)及其后的最新记录。今晚按[单日例外](acceptance-lab.md#共享设备与冲突规避)执行，两部手机均须在 22:00 前清退。已用编号不可复用。[LAN36](../artifacts/acceptance/FOUR-20261220-EVE/LAN36-stage1.json) 的 Windows 虚拟机发送可见 P95 上界 1,068 ms，超出 N1 目标。本机 1,000 ms，两部手机 855 和 849 ms。两个副本 9,900 份已签收，[CHECK55](../artifacts/acceptance/FOUR-20261220-EVE/final-CHECK55.json) 之后开始 OFF09，接续前先核对晚间报告和最新现场。已启动的批次先核实共享进程、执行锁与命令，禁止叠加。

**2026 年 12 月 20 日从 [live06 下午现场记录](../artifacts/acceptance/FOUR-20261220-PM/README.md)接续，另见[早间记录](../artifacts/acceptance/FOUR-20261220-AM/README.md)。** live01 至 live05 已停用。live01 保留原未结指令和 200 份积压，禁止用 W5D 或旧身份重跑。live02 正常关闭，live03 至 live05 已离线。live05 离线时的两份库存与 [CHECK37](../artifacts/acceptance/FOUR-20261219-EVE/final-CHECK37.json) 对齐。不得跨环境移植身份或历史。另见 [12 月 19 日晚间记录](../artifacts/acceptance/FOUR-20261219-EVE/README.md)和 [LAN27 故障记录](../artifacts/acceptance/FOUR-20261219-PM/continued.md)。

LAN27 与 LAN28 分别实发 269 和 240 条，均按实际 ID 对账。LAN31 历史量 4,889 条时仍有明显长尾。live06 用已做首次并发回归的 cargo-contact-v1，重建四端身份与独立存储。LAN33 在较小历史量下 400 条全部一秒内可见，不能推定历史量增大后仍然达标。OFF01、OFF02 两部手机分别完成断网恢复，OFF03 虚拟机整批用时 11,735 ms，入库阶段 101 次保存累计 8,428 ms。12 月 20 日 13:03 已在 VM 回收 live02 至 live05 的旧部署副本，本机保留全部原包。之后先按存储规则核对余量。

**12 月 20 日 16:52 已清退。** 当时现场 v24 / inbox6d，服务端 cargo-contact-v1。[LAN35](../artifacts/acceptance/FOUR-20261220-PM/LAN35-audit.json) 双手机各补收 100 条，四端轮发 400 条均在一秒内可见，P95 为 796 ms。虚拟机和本机断开 30 分钟后恢复用时分别为 8,739 与 6,151 ms，最后签收 30,641 与 27,810 ms。两者入库后的完整保存从 205 次减至 110 次。LG 发送给离线虚拟机时，其他目标有超时的消息从 20 条减到 5 条。[五轮重连记录](../artifacts/acceptance/FOUR-20261220-PM/OFF03-OFF07-reconnect.json)显示，断开后 Windows 自动同步失败到下一轮重试约 5 秒，OFF06 单次恢复到首次同步占 4,197 ms。仍需核查大库、签收和重连等待。

[下午终态](../artifacts/acceptance/FOUR-20261220-PM/final-CHECK53.json)对应私有 `live06/post-CHECK53.json`，SHA-256 为 `fefe2cd32d9005ac46ef4ad9bfde7cb720f570f469663b4a0990cfd633a3d7a8`，复制水位 16,802。两台电脑重启各读回 2,800 条，[全历史核验](../artifacts/acceptance/FOUR-20261220-PM/history-CHECK53.json) 8,400 份均已签收，未收 0。两手机、两 Windows 客户端、U-W 专用回环和 LAN 转发已退出。[清退后设备空间](../artifacts/acceptance/FOUR-20261220-PM/space-end.json)已核对。集群和证书前端预期最晚约为 12 月 21 日 10:25，可能提前离线。先核实进程、端点和实际库存。若有更晚的批次或未结命令，先做只读核对，不执行发送。

[OFF08](../artifacts/acceptance/FOUR-20261220-PM/OFF08-outage.json) LG 入库和签收均 100 条，列表数据源 78 条、旧版按设备屏幕矩形记录为可见 29 条。旧版可能计入聊天列表视口之外的缓存行。[缺测的 22 条](../artifacts/acceptance/FOUR-20261220-PM/OFF08-page-order.json)入库时已有至少 51 条较晚发出的消息入库，与默认 50 条分页有关。不得从签收倒填可见时间。优先复核乱序补收与用户手动分页共存的改进。摩托罗拉尚无新旁路的断网实测记录。

**17:12 离线候选已核对。** inbox6e 在 [OFF08 同顺序回放](../apps/envelope_app/test/android_off08_order_test.dart)中使活动单聊列表覆盖由 78 增至 100 条。首次实测时核实运行包、两个副本、未收集合与签名。inbox6e 的可见事件要求消息行同时与设备屏幕和聊天列表视口相交，且当前路由、前台和消息匹配。与 inbox6d 的手机及最慢三端可见数据只并列展示，禁止把差值解释为速度变化。使用 `--compare-to` 时查看 `comparison.json` 的 `visibility_scope`。只有两份原始报告各自与同目录计划中的样本和来源对应，且 Android 包完整哈希相同，才自动计算这两类可见时间的中位数差。否则保留前后分布，差值留空。单独的 Windows 目标和其他时延指标仍按原口径对比。单独对比入库、签收及列表首次出现。截至 17:12 该候选尚无真机数据，之后实测以晚间报告为准。

17:17 离线验证通过 243 项工具测试。用 LAN33 和 LAN34 原报告重算，同一 APK 的 48 个中位数差均可计算。LAN34 和 LAN35 的 APK 不同，自动保留 38 个同口径差值，6 条指向手机的路径和 4 个来源的三端最慢可见差值留空。各自的样本数、分布和旧报告均未变更。历史判据已另行核实一致的两轮仍可人工复核对比。未启动新实机批次。

以下为 16:52 时的计划，晚间已执行，禁止照抄编号。先核对编号，再对新版做零发送读回、双机各 100 条新积压、冷收和四端各发 100 条。之后依次测 LG（候选 OFF09，`--outage U-A --ui-source`）和摩托罗拉（候选 OFF10，`--outage V-A --ui-source`）各断网 30 分钟、各 100 条。每批前后独立检查，确认所有命令和信封，若余量不足则先清退并在下一安全窗口接续。先对账再切换设备，按余量选择批次。若手机仍是相同版本且没有新条件，不重复同一组已执行的负载。保护时段及跨项目预约优先。

### 下一轮

1. 检查北京时间、余量、执行锁、打卡和训练的跨项目预约与进程，以及两部 USB 手机身份。按[手机保护时段和单日例外](acceptance-lab.md#共享设备与冲突规避)取最早清退时间。若存在预约、占用或不明状态则立即让行。检查 Windows 测试进程与 VM 转发、未执行命令、LAN 监听、上轮 phones-stopped、当前两个 HTTP 端点、私有 TLS 和两份库存。不要用旧 ready 文件代替活性检测。
2. 先读最新报告和故障记录。若有未结批次先核实信封和命令，不重复发送。仅回环 TLS 失效时，可在端口空闲时用原私有证书恢复同一前端。若服务失效则留存中断与最终库存，不把旧身份或旧信封移到新环境。独立包 com.iamlouis.envelope.lab7 只分配到 live07，若必须新建环境先扩展固定白名单和构建校验，禁止清除已有数据或自动回退到其他包。
3. [下一候选 Windows v26 和 Android inbox7c](../artifacts/acceptance/FOUR-20261221-PM/candidate-inbox7c.json) 已完成构建和离线回归。CHECK69 只验证 Windows 零发送读回。实发基线为 [v25 / inbox7b](../artifacts/acceptance/FOUR-20261221-AM/candidate-inbox7b.json)。使用手机构建参数 `-SeventhLab`，严禁部署二进制或差量试验存储。先核验最新清单及版本，检查标签必须全新。用新标签检查原库存、七组 VM 时差和已读库，逐项对齐上轮 post-CHECK 快照。以下各步单独检查，不得一键连跑。准备积压前至少预留 6,570 秒，覆盖下一轮四端实发。余量不足时不准备积压。

```powershell
$base = Join-Path $env:LOCALAPPDATA 'EnvelopeAcceptance'
$apk = Join-Path $base 'envelope-lab-profile-inbox7c-arm64.apk'
$hash = 'FE3290AB9E6046418EE5DFF54DD3CCA2DA5079FD2F4D68E982A8897901A68F15'
if ((Get-FileHash -LiteralPath $apk).Hash -ne $hash) { throw 'Wrong APK' }
python -B scripts/acceptance_live.py live07 --inspect --binary windows-live-v26 --tag $checkTag
# 确认双副本无未结项、余量足够再准备积压
python -B scripts/acceptance_live.py live07 --windows --binary windows-live-v26 --tag $seedTag --count 50 --vault
# 核实 200 份原始积压和 100 份电脑签收后才启动
python -B scripts/acceptance_live.py live07 --four --binary windows-live-v26 --tag $lanTag --count 100 --monotonic --vault `
  --apk $apk --sha256 $hash --recover-from $seedTag --compare-to "$base/live07/batch-LAN39/report.json"
```

4. 双手机连续冷启动头 10 秒不扫描整库，保留实际启动时刻。自动补收结束前不能提前打开会话、手动同步或发送。主控制器和看护进程按 480 + 每来源条数 × 35 秒控制操作时间，并在开跑前额外预留 180 秒。按上述条件每来源 20 条须预留 22 分 40 秒，每来源 100 条须预留 69 分 20 秒。出现校时超时仅重试读取日期，先复核设备预约，连续两次失败即停止。收发命令不自动重试。

   自 SEED34、LAN39 起，在线轮发或准备积压时若已收到 VM 发前只读探针完整回包，往返大于 500 且不超过 2,000 ms，宿主墙钟与单调时间差不超过 20 ms，原时差在有效范围且与本次区间相符，可在保存首次慢读、复核预约和锁后再读一次。第二次仍按 500 ms 门槛，异常即停。未知回包、明确时差漂移、断网测试和独立重启检查不得使用此路径。每个 `vm-slow-probe-*.json` 连同 `vm-wall-checks.json` 一起核对。

   LAN39 后的 N1 轮发另存 `host-cpu.json`，按顺序关联发送前检查间的宿主 CPU 汇总变化，缺测不补值。目录用时见 `acceptance_live_phases.py` 的 `directory_wait`。inbox7b 起 `preload` 为真实采用情况，`groups` 只是上次 SQL 起始至本次打开的墙钟间隔，不得替代预读决策。
5. 归档使用 `scripts/acceptance_live_archive.py --batch <批次目录> --out <归档目录>`，阶段测量用 `scripts/acceptance_live_phases.py --batch <批次目录> --out <新文件>`，服务告警用 `scripts/acceptance_live_stalls.py --batch <批次目录> --etcd-root <db_root> --out <新文件>`，对比用 `scripts/acceptance_live_compare.py --dir <归档目录> --tags <多个批次> --out <新文件>`。Windows v15 的 --vault 包含 --phases 并另留每个成功保存的纯数字耗时，必须检查数量和缺测。禁止归档整个运行目录、私钥或未脱敏日志。单条可见超过一秒也会触发诊断退出码 1，正式 P95 按[规约](acceptance-latency.md)逐来源判定。
6. v18 起主节点重新发现后恢复并发提交。v19 按上次认证读取长度预分配。v20 只在 inspect 时按已认证内容统计原始 JSON 各项字节数。用 `scripts/acceptance_live_sizes.py --batch <目录> --out <新文件>` 导出，`scripts/acceptance_live_write_overlap.py --batch <目录> --out <新文件>` 检查两机写入时间交叠。结束后用新标签做零发送 inspect，再用 `scripts/acceptance_live_history.py --batch <末次完整批次目录> --check <重启检查目录> --out <新文件>` 按历史逐条核实，保留冷收没有可见时间的数量。原有实验性差异存储只在合成环境测试过，不得替换现场存储或降低刷盘、签名、回滚及撤销检查。v21 在单页查询时取消无变化的游标写入，v22 增加 U-W 专用断网诊断，v23 合并同页同设备最多五条已验证文本的原子提交。计数器、签收、逐条新鲜目录校验与强制落盘继续保留。正式 N1/N2 每来源各 100 条、前台断网 30 分钟 N3、单调时钟和[完整清单](multi-device-acceptance-plan.md)仍需真实证据。

### 前台断网实验

每批先按上文确认上轮清退、双副本无积压且实测版本已完成双机冷启动补收，重新核验保护时间。只选一个目标，每批用一个新标签，检查 `$base/live07/batch-$tag` 不存在。目标 U-A、V-A、V-W、U-W 分别由 V-W、U-W、U-A、V-A 发 100 条。目标是本机 U-W 时，须使用支持专用回环的 v22 或后续已验证的版本，核查专用端口均空闲。详见[链路和分盘说明](acceptance-cluster.md)。

```powershell
if ($target -notin 'U-A','V-A','U-W','V-W') { throw 'Unknown offline device' }
$extra = @(if ($target -in 'U-A','V-A') { '--ui-source' })
python -B scripts/acceptance_live.py live07 --four --binary windows-live-v26 --tag $tag --count 100 `
  --monotonic --vault --apk $apk --sha256 $hash --outage $target @extra
# 原始记录全部保留，以下程序只分析已有记录
python -B scripts/acceptance_live_offline.py --batch "$base/live07/batch-$tag" --out "$dir/$tag-outage.json"
```

- 断开两路实验连接后才开始发送。保留拒绝日志、会话及单调时间。两部手机每隔约 30 秒抽查一次活动前台和路由。连续至少 30 分钟后独立读两副本，必须精确匹配本轮 100 份待收和另两个目标各 100 份已验签信封才恢复。恢复后头 32 秒不额外校时、不重开会话、不人工同步。自 OFF03 起另存 `foreground.json`，以抽查时刻核对最后一次前台状态，不能把抽查当成连续录像。
- 自 OFF18 起，前台检查发现实验包离开时另存 `foreground-failure.json`，只记角色、距断开时间和此前抽查数，仍按中断处理。不可抢回前台、拼接时长或重发。先检查设备实际占用，等安全空闲再做新批次。
- 若 Windows 为待收端，且断网中断时已实发完整 100 条，先用 `verify_pending` 核实仅该端有 100 份待收，另两端已签 200 份。原批次保持只读。确认无在途指令、版本一致、空间和锁允许后，用原身份离屏只读启动 Windows，自然补收，不打开会话或手工同步。另建私有恢复目录，`after.json` 使用原批次的 `before.json` 作基线重新核验 300 份，`events.json` 保留原事件并追加 Windows 新事件。再用新标签做一次零发送重启检查。运行 `python -B scripts/acceptance_live_interrupted.py --batch <中断目录> --recovery <恢复目录> --check <重启目录> --target U-W --out <新报告.json>` 核对信封集合、旧签收、事件前缀、重启后的历史、丢失和重复。报告只证明中断后对账结果，不产生 N3 时延。未实发完整的批次逐一对账，不使用此程序推断未发送部分。
- 通用在线报告按原点击时间判一秒，刻意离线的目标会超时，退出码 1 仍须保留。只有断网专用分析才能从恢复时刻计算该目标入库、可见和签收的耗时。记录原报告所有问题、控制器异常、信封与逻辑 ID、校时探针、投递方向和签名，不用后续指标覆盖首次观测。任一批次中断先核实已有命令和信封，不重发。结束时用全新标签执行零发送检查和逐条重启对账。
- 附加 `--ui-source` 仅限配有旁路的新版手机包和 Android 断网目标。它单独读取 `files/lab/ui_source.jsonl`，用原入库信封、方向、逻辑 ID 与进程单调时钟会话核实列表数据源首次出现。`list_projection` 记录列表数据源，`page_observations` 以发送端单调点击顺序统计缺测项入库时已有多少条后发记录入库。它们均不能替代 `visible`。未经采集的历史记录保留缺测。inbox6abc 不含该旁路。从 inbox6d 开始包含此功能，仅对 Android 为断网目标的 100 条连续测试开启。每次更换 APK 都要单独核对可见事件的采集方式，在同一判据的两轮之间计算差值。
- 断网专用分析逐份核对待收至已签收的变化，新的两次库存还对比两个副本的不可变绑定集合摘要。历史 OFF01 无此摘要。完整行的哈希包括可变状态，不可用来证明绑定始终不变。报告只输出汇总和摘要，不导出 ID 与原始日志。

### 第一阶段速度诊断

每个完成的四端局域网或单端断网批次另存一份诊断。保持原始报告和失败退出码，先核对两副本、命令及设备清退，再确定下一步。

```powershell
python -B scripts/acceptance_stage1.py --batch "$base/live07/batch-$tag" --out "$dir/$tag-stage1.json"
```

退出码 0 仅表示当前批次未发现所列速度诊断问题，1 表示结果已保存且有待修复或补证项，2 表示输入、输出或证据无效。读 `issues` 和原始 `original_issues`。普通四端批次按 N1 目标检查双手机冷收、每个发送端 100 条、单调上界 P95 和反馈。保留每端首次尝试和一秒上、下界超限数。冷收同时记录启动指令前的主机单调时间与校准墙钟。仅用冷收结束、首次新发前的首组探针，核实同一进程和 60 秒有效期。冷收的单调时钟上界见 `cold_monotonic`。LAN36 及更早批次缺少启动单调时间，保留 `missing_host_mono_ms`，禁止反推补填。断网批次按 N3 检查指定端恢复后 100 份全部入库的单调上界，单独记录列表及几何可见缺测。手机列表完整不证明每行在屏幕上出现过。该工具不认证物理网络、N2、真实屏幕、完整阶段或正式发布。N2 另按[时延规约](acceptance-latency.md)实测。

### 追加诊断

- v24 在业务已完整提交后将一批待上传的独立签名合并保存，结果回包的状态仍逐份落盘。用 `python -B scripts/acceptance_live_result_writes.py --batch <批次目录> --out <批次外新文件>` 复核 Windows 断网收件过程。按实际完成时刻分别统计最后入库、最后签收及两者之间的保存次数，检查 `profile.complete`、跨边界的 `open`、每次同步的结果请求与合并次数。`reconnect_interval` 只在原始记录足以还原跨恢复的完整重试间隔时给出结果，分别查看恢复至首次同步及首次同步到最后入库。全部保存文件长度之和不能当成磁盘剩余量或净占用。
- 用 `python -B scripts/acceptance_live_action.py --batch <批次目录> --device U-A --out <批次外新文件>` 分析 Android 发出 100 条时的点击等待、目录、封装、入队和最慢在线目标可见时间。摩托罗拉发送时用 `V-A`。仅在已核实断网目标和待收清单的场景排除刻意断开的目标，另用断网报告核对该目标。各目标超时数和至少一个目标超时的消息数分别报告，不能互相代替。

- 从 live04 起可以按[分盘说明](acceptance-cluster.md)保持服务器程序不变，将 etcd 与 SQLite 放在另一块 SSD。控制器在 Windows 部署前检查进程和两侧命令目录，并核实 HTTP、私有 TLS 叶证书固定值和两个服务节点的身份与水位。遇到未完成命令必须先对账。不要删除指令或依赖重启重放。
- `--vault` 采集 Windows 每次保存的各阶段耗时。用 `python -B scripts/acceptance_live_storage.py --batch <批次目录> --out <新文件>` 核对保存次数、各次起止时间和记录数量。有缺失时保留数量差异，不计算正常统计。先确定每条消息从点击起的一秒固定窗口，再判断是否与耗时至少 250 ms 的保存相交。保存和服务告警的时间相关性不足以证明因果。
- 归档后用 `python -B scripts/acceptance_live_path.py --dir <归档目录> --tag <轮次> --out <新文件>` 查看从点击到入队、入队到最晚可见目标的入库、该目标入库到可见三个阶段。逐条相减后计算分位。最晚目标并列或时序不明时保留缺测。整条消息的入库和签收分位分别取各自最晚目标。
- 四端都支持应用内单调时钟后，可在 `--four` 在线轮增加 `--monotonic`。禁止在旧版本或空库初始化时使用。此开关只在冷启动补收结束并打开会话后开始校时，启动、补收和原始墙钟诊断仍独立保存。每组探针通过原有文件命令通道采集各端进程时钟，首条消息前、收尾以及中途约每 30 秒各采一组。进程重启、时钟倒退或探针失败时停止新发送。
- 用 `python -B scripts/acceptance_live_monotonic.py --batch <批次目录> --out <新文件>` 按进程和消息核对每个事件。对 60 秒内的有效探针取不确定区间最窄的一组，计入 100 ppm 漂移和毫秒截断余量。lower、upper 为各消息三目标可见时间的保守下界和上界。若无法确定持久入队与对端入库的先后，单列 ambiguous_order。缺少事件或存在时序歧义都会以非零状态退出。任何离屏批次都不满足正式前台条件，不得改写前台标志或折算为正式通过。

- 需要单独复核校时时，可在已签收完毕的隔离环境使用 `--four --probe-clocks` 配合当前构建与新标签，保留 7 组探针并对账，不发送消息。不得与补收、初始化或在线标志混用。

- 从 live05 起，Android 通过单次 ADB 握手做应用进程校时。先检查私有命令目录，得到就绪标记、复查预约后再开始计时并发出一次时钟探针。无效回应按缺测处理，不能补发业务命令。Windows 本机状态目录按[分盘说明](acceptance-cluster.md)核对。
- 用 `python -B scripts/acceptance_live_discovery.py --batch <完整批次> --out <新文件>` 分析超过 1 秒的目标投递。只输出相对时间和预定义阶段。同一次同步内两次读取配置、之间读取两次状态且未拉取，只描述请求顺序。旧版未记录状态原因，不得推定发生了哪种错误。Windows 的发现次数按进程会话统计，Android 的探测次数按包含该阶段的投递统计，一次拉取可能含多份投递。缺失字段不能按零次处理。
- Windows v16 起，三个目标同时发送后可在首个请求成功时给同批回执一个最多 25 ms 的合并等待预算。实际唤醒可能较晚。`--vault` 补充记录等待次数、超时、同一持锁段内首个请求前后保存次数。用 `scripts/acceptance_live_storage.py` 查看 `sends.before_upload_ms`，从每条消息获得发送锁到发起首次上传，分开记录两次保存和其余开销。两次保存无法配对或时序冲突时保留缺测。v17 和 Android inbox5x 可在已验证的正常主节点短暂落后一次提交时追加一次只读状态请求。仍需签名验证和水位持久化。不得用计时优化改变计数器预留、待发保存或签收证据。

### 12 月 19 日上午历史快照

**截至 2026-12-19 上午，先读 [live04 复测报告](../artifacts/acceptance/FOUR-20261219-AM/README.md)**。后续若有新记录按实际最新轮次执行。live03 在上午检查时 HTTP 与 TLS 都已离线，原 3,660 份信封已全部验签，对账无变动。此前的 live02 正常结束，live01 中断，均禁止复用。live04 是独立身份、独立包和新库。

最后一次在线批次 LAN20，随后 CHECK21 重启两端读取各 1,180 条，CAL21 只对四端做了时钟探测。11:13 已确认手机停用、本机和 VM 工作进程、VM 转发、未执行指令和 LAN 监听均为零。双副本水位 7,082，3,540 份全验签，无待收。[最后对账](../artifacts/acceptance/FOUR-20261219-AM/CAL21.json)绑定了 LAN20 和 CAL21。私有目录 `live04/post-CAL21.json` 的 SHA-256 为 `db7ae1d0ff6bd43cd5a779f4bca5ba476bab609ddf924fb302edb93625e22e4f`。仅保留临时回环，预计最晚 2026-12-20 10:22 左右结束，宿主退出可能提前离线。

### 既有轮次

2026-12-18 晚间启动 Windows 时 `live01` 的两个服务端进程端点均已不可用。退出原因未定。两份原数据库的 200 个待收信封与暂停前逐一相同，旧实验按中断记录，禁止复用其身份或将新实验成绩归给旧信封。以 `artifacts/acceptance/FOUR-20261218-PM/` 的最新记录为准。

晚间重建的集群编号为 `live02`。控制器仅为这个编号选择独立包 `com.iamlouis.envelope.lab2`，看护进程也使用相同映射。旧包 `com.iamlouis.envelope.lab` 保持原状。离线构建用 `./apps/envelope_app/tool/build-private-lab.ps1 -Mode profile -Offline -SecondLab`。目前共分配五个固定实验包。以实际构建哈希核验安装包。保持工作日程和保护窗口。重启后登录原会话前先查两个副本、上次退出、未完成指令和每台设备的状态。

- 空库初始化只执行一次 `--four --prepare`，无发送。按 `phones-stopped.json` 确认手机已退出。需要新一轮冷启动时，先核实无其他积压，再用 `--windows --count 50` 让两台电脑各发 50 条。预期两台手机各积压 100 份。若命令中断，先查两个实际副本和已提交的命令，后续只补差额，不能直接重跑。
- `--four --recover-from` 接收本轮准备批次标签。将两份当前库存与这轮计划的 200 个信封精确匹配后才唤醒。先完成自动补收，再进入聊天页。若看护中止，核实两台都已退出并保留旧批次记录。确认原有信封仅发生合法签收进展后，可附加 `--resume-partial` 和中断批次标签，以新标签继续对账。跨中断只证明最终收齐，不能证明连续恢复耗时。
- LG 的双通道维护每分钟可能短暂持有设备锁。持锁时暂停新的 ADB 指令并重查，释放后再检查打卡进程。真实打卡或训练、长时间占用、不明状态、看护失效必须让行。不能关闭外部看护、抢锁或改计划。每批关停时核实实验包退出、Windows 两个进程和 VM 转发进程退出、实验 LAN 监听关闭。

## 首轮操作记录（live01 已中断，不再执行）

1. 查本机日期、[共享排除时段](acceptance-lab.md)、既有运行进程和最近报告。仅在 10:00–17:45 或 20:15–23:30 且余量足够时接触两部手机。不做提前唤醒、解锁、清数据、全局 ADB 重启或无线替代。冲突时结束手机轮次，保留失败样本，继续离线分析。
2. 本轮编号为 `live01`，位于 `%LOCALAPPDATA%\EnvelopeAcceptance`，本机集群预计在 2026-12-19 17:28:48 左右收尾。启动会话也可能提前结束。必须检查两个真实进程端点和 TLS 前端。执行器先验证双方状态与所属集群。旧的 ready 文件只能说明曾经启动过。若仅回环 TLS 前端掉线，核对端口空闲后按[启动手册](acceptance-cluster.md)重新启动同一前端，复用原私有证书。不要重建尚健康的集群。
3. 北京时间 2026-12-18 20:20 开始。核实 `batch-W5D/after.json` 的文件 SHA-256 为 `f7a60b5fa8f035ef2f3aa2bf0db678631d835766e1eb43d00064ace3981b5b04`。两副本一致，水位 450，手机各待收 100 份，已验签 124 份。不要提前发送消息、单独打开手机应用或手动刷新。先检查已冻结的构建与报告，再启动四端。以下组合包含 Android 整页原子写入和 Windows 自动同步让路。每轮使用新标签。

```powershell
$base = Join-Path $env:LOCALAPPDATA 'EnvelopeAcceptance'
$apk = Join-Path $base 'envelope-lab-profile-inbox-arm64.apk'
$hash = '074E664A41B5C1C2DE4AEA8DDA71BAFD2CEF8042C60A153D24A87014BDCDBA77'
$prior = Join-Path $base 'live01/batch-W5D/after.json'
if ((Get-FileHash -LiteralPath $prior).Hash -ne 'f7a60b5fa8f035ef2f3aa2bf0db678631d835766e1eb43d00064ace3981b5b04') { throw 'Original inventory changed' }
$wifi = 'artifacts/acceptance/FOUR-20261218/02.json'
python -B scripts/acceptance_live.py live01 --four --recover-from W5D --tag LAN03 --binary windows-live-v6 --count 3 --apk $apk --sha256 $hash --compare-to $wifi
```

4. 首次恢复用 `--recover-from W5D`。先逐份比对旧快照、两个当前副本、手机原配置及是否存在未执行指令。只启动 Activity，等应用自然拉取。两部手机各 100 份全部唯一入库、两个副本签收验签完毕并落盘保存 `backlog.json` 后，才允许加载会话做新消息测速。超过 10 秒须保留失败，收齐后继续测速。若中断，查 `recovery-*.json`、手机事件、最后对账、已提交命令、手机清退和 Windows 进程。不要重放旧批次。恢复实验失败时另建同规模积压复测，不能把空邮箱算作补收成功。
5. 旧夹具若已失效，先保留两份快照、旧事件和未收清单。旧签名身份无法复建，原补收实验应记录为中断。按[集群手册](acceptance-cluster.md)使用全新 live 编号、全新基线及设备身份，另行准备空的独立实验包状态。禁止复用旧计数器、覆盖其他应用或绕过证书校验。旧版手机实验包有原身份时会拒绝加载不同身份。需要先处理原实验的留档和隔离。

## 实现和证据

- 补收核清后检查 `batch-LAN03` 的 `plan.json`、`events.json`、`after.json`、两份 `*-inspect.json`、`report.json` 和 `comparison.json`。后续在线批次去掉 `--recover-from`，保留 `--compare-to`，先定向修复失败项，再按剩余安全时长尽量执行 `--count 100`。按来源列出每个目标及全部三个目标中最慢一端的可见时间。样本数不足 20 或缺测时不报诊断 P95。首轮 Wi-Fi 每源仅一条，逐路径与新版样本中位数并列，注明样本数量和构建差异，禁止推算旧版 P95。后续以相同条件的修复前后批次另做比较。汇报两部手机收齐耗时、丢失数、重复数和签收，分别列出新消息反馈、入库、可见时间及未达标项，给出脱敏证据链接。

- 前置条件为 Python 的 paramiko 与 cryptography、本地已确认的 SSH 主机密钥、私有设备清单、USB ADB、匹配的 Android 构建工具与签名。Android 构建入口为 `apps/envelope_app/tool/build-private-lab.ps1`。Windows 的独立程序和 VM 转发器按[构建说明](../apps/envelope_windows/Envelope.Windows.Acceptance/README.md)发布到用户私有目录。VM 转发器仅连接指定主机，命令走 SFTP。控制器不改 SSH 配置。LAN 只绑定实验接口，按来源 IP 放行加密链路，结束时关闭。地址变化须重新核实，禁止扩为全网段。
- `--count` 是每个发送端的样本数。每条分别给对方两台设备及己方另一台设备，核对每个目标唯一的信封和方向。`--windows` 只起两台电脑，不执行手机探测，会为两部手机各留下每条消息的一份待收。这个模式出现待收时返回 1，不能作为完整通过。Windows 运行后另从加密库回读检查重复。
- `--inspect` 在两端加载原 Windows 实验库并检查重复及重启前后状态，不下发发送命令。启动时仍然会自动同步。若先前异常中断，先复核两端 `state/in` 中的指令均已有 `state/out` 响应，并对照真实库存和签收，避免重放。控制通道短暂读取失败只重读同一个结果文件。
- 手机执行器检查预计时长、锁和外部任务，核对包名、独立签名构建哈希和设备身份。实验包自动保留原数据，按本轮时差修正实验协议验时，不修改系统时间。USB 只传控制和采集，应用使用校验证书的 Wi-Fi 链路。独立看护进程在超时、共享锁冲突和保护段之前尝试清退。退出时检查 `phones-stopped.json` 或 `watch-*.stop.json`。看护依赖本机保持运行和 ADB 可达。
- 恢复统计从启动 Activity 前的主机时刻开始，按两份快照中实际待收 ID 关联入库和签收。未收齐、重复、时钟异常时不填完成耗时。该轮包含冷启动。正式 N3 要求保持前台、按单个目标控制断网和恢复，另按[性能规约](acceptance-latency.md)执行。
- 报告使用多次探针中最小往返时间估计墙钟时差，供查找慢路径。严禁将其直接换成正式单调时间戳。新消息的缺失、签收不一致、显示或反馈超限都须查证。空基线、仅服务签收、样本数不足、分段观察均不构成交付通过。私有目录包含试验私钥，不归档整个目录，仅导出脱敏汇总。
