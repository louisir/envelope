# 四端消息时延验收

适用范围是 [MD-14、MD-36](multi-device-acceptance-plan.md) 的四端前台文字收发和新增的自动补收测试。下面的数值为开测前冻结的目标。后台通知、锁屏、强停、文件、HA 故障和 72 小时长测另行取证。

## 执行

2026-12-22 起按[第一阶段范围](acceptance-stages.md)暂缓 N2。下方第一阶段示例在生成、评估两步均指定 `--stage1`，只统计 N1、N3 各 400 条，共 800 条消息和 2,400 份投递，冷启动另计。计划和报告将 N2 列入 `deferred_networks`，不计分、不阻塞。正式全量评估两步都不加此选项。两种计划不能混用。

在仓库根目录用 Python 标准库运行。每轮使用新的运行编号，锁定候选包、服务端、四个角色和网络环境。U-A 与 U-W 属于同一个测试账户，V-A 与 V-W 属于另一个，A 为 Android，W 为 Windows。设备调度、前台权限和受控测试账户由外层编排器管理。工具离线运行，不连接手机、不启动桌面程序，也不控制网络。

```powershell
$run = 'RUN-001'
$dir = "artifacts/acceptance/$run/latency"
python -B scripts/acceptance_latency.py plan --stage1 --run-id $run --out "$dir/plan.json"
# 驱动执行计划并封存 JSONL 后，按输入文件重复传入 --events
python -B scripts/acceptance_latency.py evaluate --stage1 --plan "$dir/plan.json" `
  --events "$dir/controller.jsonl" --events "$dir/U-A.jsonl" --events "$dir/U-W.jsonl" `
  --events "$dir/V-A.jsonl" --events "$dir/V-W.jsonl" --out "$dir/report.json"
```

| 退出码 | 含义 |
| --- | --- |
| 0 | 计划已生成，或本轮全部时延检查通过 |
| 1 | 已输出失败报告，含漏测、超时、校时不足、集合不符或性能超标 |
| 2 | 参数、输入、校时一致性或输出错误，不能使用旧报告判定本轮结果 |

报告和计划仅新建。评估时会按运行编号重新生成计划并逐项核对。归档原始文件和报告，核对报告中的 `plan_sha256` 和按参数顺序排列的 `event_files_sha256`。应同时检查进程退出码、运行编号、新报告的 `latency_passed` 及输入哈希。工具不验证事件来源、物理网络或签名，`formal_case_passed` 恒为 false。正式验收还需真实 UI 证据和 [独立签名对账](multi-device-acceptance-plan.md#d3-只读采集与逐设备对账)。

## 正式全量负载和判定

三个网络场景各四个发送源，每源每场景独立执行 100 条，共 1,200 条文字和 3,600 次目标投递。在 `plan.json` 的每个 `batches[]` 中，`source` 发给对方账户，`targets` 标明自己另一个端的出站镜像和对方两端的入站。顺序发送 `samples` 的每个键作为纯文本，值是该文本的 UTF-8 SHA-256。每个实际发送与接收端应分别从自己的业务数据计算摘要。测试载荷只使用这些编号，不写入日常消息或密钥。

| 网络 | 条件和门槛 |
| --- | --- |
| N1 | 稳定局域网，前台经实际多设备中继。点击到三个目标全部持久入库且可见，逐发送源 P95 ≤ 1,000 ms |
| N2 | 手机走移动网络，电脑使用独立网络。相同口径，逐发送源 P95 ≤ 3,000 ms |
| N3 | 每批只断开计划 `offline` 指定的目标，保持前台。离线至少 30 分钟，其间发送 100 条。恢复前从隔离 HA 邮箱独立读取仍待领取的 100 个信封 ID，恢复后仅靠自动同步，最后一条入库 ≤ 10,000 ms |
| 全部 | 每次点击到本地 UI 给出反馈 ≤ 100 ms，允许显示正在发送。每条消息与镜像必须恰好出现一次，方向、摘要、逻辑 ID 和目标信封 ID 全部对应 |

N3 轮流使 V-W、V-A、U-W、U-A 离线。对离线目标按恢复网络的起点计时，另两个在线目标从发送点击计时。每个批次必须保留发送时刻、入库、UI 投影可见和 ACK 的观测。整个测量期间禁止手动点同步或调用强制刷新接口。独立执行原 MD-18 的手动补收、分页或重启用例时，使用其他运行编号。

## 采集器约定

由执行端将设备和控制器的实际观测写为 UTF-8 JSONL，每行一个完整对象。文件和行顺序不影响匹配。每行均需 `run_id`、`device`、`type`，其余字段严格按下表提供。不能输出未知字段、重复 JSON 键、私钥、口令、真实正文或系统日志。时间和计数是非负整数，逻辑 ID、信封 ID 和探针 ID 使用字母、数字、点、冒号、下划线和短横线。

| type | 其余必填字段 |
| --- | --- |
| clock | `clock_id`、`host_send_ms`、`device_ms`、`host_receive_ms`。控制器发起探针，设备读取本地单调时钟，控制器收到响应 |
| send / receive 共用 | `sample_id`、`clock_id`、`logical_message_id`、`body_sha256`、`visible_count`、`foreground`。计数来自最终业务对账，前台状态为布尔值 |
| send 独有 | `click_ms`、`feedback_ms`、`queued_ms`、`envelope_ids`。发送端实际点击、首次反馈和持久待发提交时间。投递映射由发送端读取各目标的真实信封 ID |
| receive 独有 | `envelope_id`、`direction`、`sync`、`stored_ms`、`visible_ms`、`ack_ms`。接收端的实际信封、方向、同步触发方式、持久化、可见和签收时间。方向为 incoming 或 outgoing，自动触发写 auto |
| reconnect | `batch_id`、`offline_ms`、`online_ms`、`pending_envelope_ids`。控制器记录目标链路已断开的时间、开始恢复链路的时间及恢复前该批真实积压的信封 ID 数组。禁止从计划或发送清单复制积压集合 |
| timeout / failure | `sample_id`。运行器在超时或失败时追加，后续重试成功仍须保留。未观察到结束事件也不能补填成功 |

发送和接收事件各在一个端对一条逻辑消息汇总一次。网络层重试不重复上报事件。对重复显示或重复入库，保留实际计数并报错。若出现错投、人工同步或丢失，照实写入。可见时间取接收端首次把持久消息呈现在会话 UI 的时刻，补收批次以 UI 数据源对该消息可见的时间另记；ACK 取该目标持久接收后生成签名结果的时刻。不同步骤只提供其真实观测，不能用 HTTP 成功、发件人送达图标或脚本读取时间替代。

下列片段仅示意第一条消息的 U-A 和 V-A 观测，摘要和 ID 需替换为真实记录。缺少另两端和其他样本，直接评估会失败。

```jsonl
{"run_id":"RUN-001","device":"U-A","type":"clock","clock_id":"p1","host_send_ms":9998,"device_ms":9000,"host_receive_ms":10002}
{"run_id":"RUN-001","device":"V-A","type":"clock","clock_id":"p1","host_send_ms":9999,"device_ms":85000,"host_receive_ms":10003}
{"run_id":"RUN-001","device":"U-A","type":"send","sample_id":"RUN-001-N1-U-A-0001","clock_id":"p1","logical_message_id":"m1","body_sha256":"729b0c04f7a587e6ab09386c35f1ba459a1ff7255ecb20369f119cb70b05d2c4","visible_count":1,"foreground":true,"click_ms":9100,"feedback_ms":9130,"queued_ms":9200,"envelope_ids":{"U-W":"e1","V-A":"e2","V-W":"e3"}}
{"run_id":"RUN-001","device":"V-A","type":"receive","sample_id":"RUN-001-N1-U-A-0001","clock_id":"p1","logical_message_id":"m1","body_sha256":"729b0c04f7a587e6ab09386c35f1ba459a1ff7255ecb20369f119cb70b05d2c4","visible_count":1,"foreground":true,"envelope_id":"e2","direction":"incoming","sync":"auto","stored_ms":85350,"visible_ms":85380,"ack_ms":85365}
```

## 校时和报告

控制器所有探针和断网事件使用同一个连续单调时钟。其余时刻使用各设备自己的连续单调时钟，每设备的探针编号在本轮唯一。测量期间若控制器或设备重启导致计时基准变化，新开一轮。不要以 UTC 墙钟或文件时间代替。探针要走独立控制通道，避免测试断网本身切断测量。

事件绑定同设备上 60 秒内的探针。对探针时刻与事件时刻的本地差值 Δ，控制器时间范围为探针发起与响应两端分别加 Δ，再按相对漂移 100 ppm 向外取整到毫秒。跨端耗时采用结束上界减开始下界。若无法证明接收在待发持久提交后、补收在恢复后，标记问题并检查探针精度。仪器精度会影响结果，正式跑测前先确认能满足这个漂移假设。

报告 `batches[]` 按网络和发送源拆分。每个目标分别列出入库、可见和 ACK 的 P50、P95、最大值与缺测数。N1/N2 的 `slowest_visible_ms` 对每条消息取三个接收目标中最慢的可见耗时，再按最近秩计算百分位。N3 的 `recovery_ms` 为整批最后入库耗时。超限样本列在 `outliers` 便于定位。任一失败、超时、漏测或重复都会阻止通过。缺失的时延占用最慢排名，遇到缺失排名时结果为 null。

执行 `python -B -m unittest discover -s tests -p test_acceptance_latency.py -v` 可离线复核校时、分位数、错投、积压、超时、重复和输入校验。测试中的合成数据只用于检验判定器。
