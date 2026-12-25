# 统一验收清单和复验记录

本工具读取 [产品清单](acceptance-checklist.md)、[多设备方案](multi-device-acceptance-plan.md) 和 [HA 方案](relay-ha-acceptance.md)，并记录 [产品计划](acceptance-plan.md) 的 SHA-256。工具只读原文和指定证据，在新路径输出 JSON。运行不需要连接设备。

按[两阶段验收标准](acceptance-stages.md)安排执行顺序。第一阶段在独立记录中列出适用实例、版本、证据与问题，第二阶段仍需完整候选矩阵。不得为取得第一阶段结论而裁剪原目录、跳过门槛或将未执行项填为不适用。

## 冻结清单

2026-12-22 起，第一阶段汇总时将 N2 移动网络收发实例单列为暂缓，不计入本阶段通过率分子、分母及阻塞数。同一个用例的 N1、N3 实例照常计入。完整发布清单及其评估规则不变。

在仓库根目录用 PowerShell 7 和 Python 3.10 或更新版本运行。先生成无候选清单，从中导出范围表。

```powershell
$dir = 'artifacts/acceptance/RUN-001'
python -B scripts/acceptance_cases.py plan --out "$dir/catalog.json"
$catalog = Get-Content -Raw -Encoding utf8 "$dir/catalog.json" | ConvertFrom-Json -AsHashtable
$catalog.matrix | ConvertTo-Json -Depth 10 | Set-Content -Encoding utf8 "$dir/matrix.json"
```

当前共 112 条产品、40 条多设备、24 条 HA 原始条目，部分内容重叠。清单保留每个编号、来源文件与行号、优先级、场景标题、范围及 HA 显式交叉引用。相互关联的用例各自核验，不能让一个通过结论自动覆盖其他用例。文档数量或结构改变时，需要复核解析规则。

当前按原文可确定的方向生成 406 个初始实例。它们是起点，尚需展开各型号、系统版本、网络、数据边界、故障切点、配置和重复次数。每个父用例在 `matrix.json` 中有一项。可由编排器按运行环境补充真实变体，复核后登记适用范围与复核人。示例如下。

```json
{
  "REL-01": {
    "variants": ["A_LG", "A_Moto", "W_PC", "W_VM"],
    "basis": "按候选清单分别核验两部手机和两个 Windows 环境",
    "reviewer": "qa-reviewer"
  }
}
```

示例仅是片段，实际文件保留全部父用例。每个 `minimum_axes` 至少保留一个同名变体或以其加下划线开头的变体。实例 ID 由父用例、下划线、变体名组成。未明确固定方向的初始变体用 `base`，例如 `HA-06_base_S1_stop_process_01`。相同父用例内变体不区分大小写判重。

清单的 `review_hint` 提醒复核旧迁移和单活描述、群聊与文件在单设备和多设备下的双重要求。新建多设备账户采用专项方案，旧范围需要分清兼容路径和限制提示。HA 放行门槛保持独立。未复核的条目保留在 `pending_review`。缺测试环境、未实现或无法核实的项目应保留阻塞状态。

下一步将完整候选清单的 SHA-256 绑定到计划。候选清单需覆盖源码、APK、Windows 包、共享原生库、服务端和测试信任配置。每个运行使用独立目录。

```powershell
$candidate = (Get-FileHash -Algorithm SHA256 "$dir/candidate-manifest.json").Hash.ToLowerInvariant()
python -B scripts/acceptance_cases.py plan --matrix "$dir/matrix.json" --candidate-sha256 $candidate --out "$dir/plan.json"
$planHash = (Get-FileHash -Algorithm SHA256 "$dir/plan.json").Hash.ToLowerInvariant()
```

## 收集结果

`results.json` 使用 UTF-8。以下哈希占位符须替换为文件实际的小写 64 位十六进制 SHA-256。证据路径统一相对于结果文件目录，使用正斜杠。拒绝绝对路径、上级路径、跨目录逃逸、空文件和哈希不符。

```json
{
  "run_id": "RUN-001",
  "plan_sha256": "<planHash>",
  "candidate_sha256": "<candidate>",
  "attempts": [
    {
      "instance_id": "REL-01_A_LG",
      "attempt": 1,
      "status": "passed",
      "evidence": {"path": "proof/REL-01_A_LG-1.json", "sha256": "<proofHash>"}
    }
  ]
}
```

实际执行的通过或失败都需要独立的证据单。证据单包含结果顶层的三个绑定字段和本次尝试中除 `evidence` 外的所有字段，并记录起止时间、执行者、预期、实测现象，以及至少一个真实证据文件。时间用带时区的 ISO 8601 表示。保存脱敏日志、逐设备签名对账、[性能报告](acceptance-latency.md) 或 UI 证据。以下字段只是结构示例。

```json
{
  "run_id": "RUN-001",
  "plan_sha256": "<planHash>",
  "candidate_sha256": "<candidate>",
  "instance_id": "REL-01_A_LG",
  "attempt": 1,
  "status": "passed",
  "executor": "<执行者>",
  "started_at": "2026-12-18T10:00:00+08:00",
  "finished_at": "2026-12-18T10:01:00+08:00",
  "expected": "<需要核对的版本、签名与包摘要>",
  "actual": "<实际读取结果和逐项比较>",
  "files": [{"path": "raw/REL-01_A_LG.log", "sha256": "<rawHash>"}]
}
```

- `passed` 和 `failed` 均核验对应证据。失败需附 `issue_id`。
- `blocked` 需附 `issue_id` 引用阻塞记录。`not_run` 或未填写的实例均按未执行计算。
- 同一实例从尝试 1 开始按顺序追加。每次复验登记 `retest_of` 为上一次序号，`reason` 说明复验原因。对上次失败或阻塞还要登记 `resolved_issue` 对应原问题编号。再次失败时继续记录本次 `issue_id`。复验时间不得早于上次结束。漏掉早期失败证据、调换次数或重复记录都会阻止通过。
- 代码、安装包或配置变化后，在新目录重新冻结候选与实例。历史结果仅保留作缺陷追溯，不能混到新计划里。无候选摘要的初始目录只供盘点。

## 2026-12-25 起的通过证据

NET-01 按四方向、单设备或多设备、五种路径场景生成 40 个必验实例。GRP 按群主平台与适用群种分开。MD-31 按发起平台逐一验证普通群、验证群、共识群、文件、离线、已读、归档、恢复、P2P 与旧协议隔离。使用新计划，历史批次保留原判定和首败。

- GRP 和 MD-31 的 passed 证明须含正向操作结果 `positive_observation`、对应异常或边界结果 `negative_observation` 和 `feature_operational: true`。旧协议隔离同时核对新协议正常工作。未接入时登记阻塞及问题号。
- NET-01 的 passed 证明额外包含 `sent` 和 `received` 两个非空数组。原始附件须包含发送前冻结的目标名单、链路、重启复读、接收及验签记录。对账覆盖全部观测，包括意外投递。禁止依据实际收件人反推名单或仅保留成功子集。
- `sent` 每条含 `source, platform, logical_id, body_sha256, targets`。平台用 A 或 W，目标含 `device, platform, role, envelope_id`，role 用 peer 或 mirror。多设备使用 U/V 固定双端组合。一个批次同一发送源，编号、设备和摘要均脱敏。
- `received` 每目标一条，含 `logical_id, device, envelope_id, body_sha256`。逐份核对 `verified, reopened, ack_verified` 均为 true，`false_success` 为 false，`stored, displayed` 各为整数 1（业务记录数）。`attempts` 按先后记录原 envelope_id、via（direct、route、mailbox）和 result（failed、ack_lost、confirmed）。confirmed 表示签收已核实，只有最后一次为 confirmed。
- 指定方向的 peer 按实例依次证明直连、直连失败查 route 后重连、前两路失败转 mailbox 中继、全断后三路失败且 `pending_after_restart: true` 再恢复、丢回执后原件重试。其余目标各自对账。格式示例见 [sample_delivery](../tests/test_acceptance_cases.py)，仅供离线自测。原始日志真实性、身份归属与权限仍须复核。

## 汇总与边界

```powershell
python -B scripts/acceptance_cases.py evaluate --plan "$dir/plan.json" --results "$dir/results.json" --out "$dir/cases-report.json"
python -B -m unittest discover -s tests -p test_acceptance_cases.py -v
```

退出码 0 表示生成成功或本轮所有已冻结实例都已核对为通过。1 表示证据汇总未通过。2 表示输入、范围、候选、源文档或输出错误，不得沿用旧报告。编排器应核对 `run_id`、`candidate_sha256`、`plan_sha256`、`results_sha256` 与 `cases_passed`。按 `summary`、`parents`、`instances` 和 `errors` 定位未执行、待复核、阻塞、失败及无效记录。

自动汇总只给全部实例通过的严格结论。P2 例外、排除项、风险接受与签署按产品计划单独审议。哈希核对可发现文件缺失、错用证据和内容变化，不能证明采集方诚实、人工身份属实或用例展开完整。仍需独立复核真实设备、负载、故障证据和试点。报告的 `formal_case_passed` 恒为 false。
