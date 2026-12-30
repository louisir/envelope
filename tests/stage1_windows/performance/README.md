# D6 实机性能复核

本目录是 [D6 当次实验](../../../docs/validation/D6-20261229-PERFORMANCE.md) 的构建输入和证据读取工具。仅适用于已授权的隔离实验机。原候选编号 live12 至 live16、Android 包及 Windows 状态目录已经用过，保留只读，不能重新发起。另行复测需新分配编号、私有身份、冻结清单和空目录，同时更新各处候选白名单。正式应用和正式中继不加载这些探针。

## 实测顺序

1. 查看 [设备与空间保护](../../../docs/acceptance-lab.md) 和 [实机续测](../../../docs/acceptance-live.md)。核验主机负载、磁盘、工作日保护、VM 和时段。每批均需先在摩托罗拉队列获得独立的 envelope 活动票，才可预检手机或使用 ADB。控制脚本由外层持票调用。重新检查共享预约、进程与锁，退出时确认客户端、转发进程及原锁均已释放，再归还队列。
2. 在独立临时目录由 prepare.py 生成手机工程，使用匹配的 arm64 FFI、私有实验开关和 profile 包。windows.py 为长历史批次生成无窗口 WPF 构建输入。stage.py 为冻结的 Windows 构建和 Android APK 校验原生库、复制隔离脚本、固定清单。对照实验仅经私有 HA 收件，保留身份校验、双副本验签和时钟检查。N3 只隔断该手机到私有中继的链路。
3. 每个新现场先单独执行四端 prepare。N3 候选先验证单条基线，再由 U-W 对 V-A 运行独立的 100 条前台断网轮。长历史候选先写入每端 4,900 条本地历史，再按四个来源各发 100 条。使用 restart.py 在各自同一现场零发送重启、读取和校时。完成双库复核后才能改变历史条数。
4. experience.py 在同一长历史现场运行。00 轮把各端本地数据补到 10,000 条，不参与分位数。01 至 30 轮启动全新进程，前 20 轮用于冷启动，全部 30 轮用于打开与翻页。校验真实页边界和输入控件，按最近秩统计。实验包的输入由程序触发，Windows 离屏渲染。冷启动含外部观测开销，Windows 还计入翻页。没有人工键鼠或 Android 按键注入。
5. [追加专项](../../../docs/validation/D6-20261229-SPECIAL.md) 使用 lab15 在断网恢复的 32 秒静默期后，单独通过 sweep.dart 驱动列表滚动和真实帧后观察。lab16 使用修复后的中继和 Windows v33，仍从 4,900 条本地历史起步。两轮分别重启核对，禁止拼接消息或修改原控制器结论。
6. 各批次清退后保留证据。控制脚本不会把跨版本结果合并。以下读取工具只读原始批次，另写不存在的输出文件。原始目录含私有信息，不应上传。

```powershell
python -B .\proof.py n3 $n3Report --batch $outage
python -B .\proof.py lan $lanReport --batch $lan
python -B .\proof.py history $restartReport --batch $original --check $restart
python -B .\load_stats.py $lan $cpuReport
python -B .\proof.py ui $uiReport --batch $experience
python -B .\proof.py viewport $renderReport --batch $outageWithSweep
python -B .\pipeline.py $lan $phaseReport
python -B .\order.py $lan $lanReport $supplement
```

order.py 仅为补充检查。先重算并核对原报告，再对每个时间戳取同进程 60 秒以内全部探针的保守区间交集。无探针、会话变化、区间不相交或先后次序仍有歧义均报错。原报告保留单探针的时延和歧义。

load_stats.py 的分组仅用于排查宿主负载与可见时延的关系。所有速度判定使用全样本。proof.py 的 verified 表示证据可读取且通过一致性检查，具体性能是否达标须另读分位数与 passed。
