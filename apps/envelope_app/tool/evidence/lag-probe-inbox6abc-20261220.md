# Android inbox6abc 单条提交滞后诊断与构建

北京时间 2026 年 12 月 20 日 10:51。基线的 [LAN32 日志统计](../../../../artifacts/acceptance/FOUR-20261220-AM/LAN32-slow.json) 中，LG 300 份投递里 5 份涉及补充状态读取，其中 4 份恢复就绪，1 份抛出异常。慢样本含 30 ms 读取阶段和 468 ms 退避。原始计时涵盖状态 GET、验签及落盘，现有数据不能证明该次异常发生在 GET 超时。本文只记录离线验证，不推断现场提速。

## 改动

仅当近期的正常主节点和两个新状态通过原有校验、同任期且相差一条提交，才启用原有补充探测。仍先等待 40 ms，再以新 nonce 最多发出一次只读 GET。等待和 GET 共用 100 ms，GET 最长 60 ms。遇到正常发现回退时，从原先的 500 ms 中扣除已耗时间。未增加业务请求、未改动限流和失效策略，完整校验及水位持久化仍需成功后才会建立租约。验签和数据库写入没有施加新的超时。

保留原有计数和总时长，增加以下数值字段。

|字段|观测内容|
|---|---|
|pull_lag_get_ms|GET 的耗时，不含随后的校验和水位写入|
|pull_lag_timeout|GET 抛出 TimeoutException|
|pull_lag_get_failed|其他 GET 失败，含限流|
|pull_lag_verify_failed|验证状态失败|
|pull_lag_save_failed|水位保存失败|
|pull_lag_not_ready|已持久化的状态未显示主节点就绪|
|pull_lag_rejected|主节点声明就绪却未通过补充探测的严格租约检查|

## 复核

- 使用仓库锁定的 SDK 和指定的原生 FFI 库。Dart 对客户端与测试文件静态分析通过，Flutter 全套 210 项通过，含 28 项单条滞后专项。
- 模拟状态 GET 延时 38 ms，水位提交再阻塞 120 ms。在阻塞期间没有激活地址，也没有业务请求。释放后只发出一次拉取。模拟 GET 超时、带相同文本的传输错误、错误 nonce、验签抛 TimeoutException、落盘抛 TimeoutException，分别按故障阶段统计。其他探测失败保留原有回退路径，HTTP 429 按原策略终止探测。
- 使用 `./tool/build-private-lab.ps1 -Mode profile -Offline -SixthLab` 生成 com.iamlouis.envelope.lab6，版本 1.0.1 (1)。私有标志开启，公开 ADB 桥关闭。签名方案 v2。静态检查已确认 AOT 包含新增计数。
- 首次 Gradle 增量产物在 libbarhopper_v3.so 前留下 9,704,803 字节的未引用间隙。保留原归档和旧 profile 打包缓存，只重建 profile 打包输出。最终使用 inbox6abc，条目间最大空洞为 0 字节。两个包的 543 个条目解包后逐一比对完全相同，签名证书一致，均通过 apksigner 验证。

|产物或文件|SHA-256|
|---|---|
|inbox6ab，56,172,197 B|27830AE3A4A63B6124468C576F57D4BEFF702F6D46471ADF1B66E08E457E3502|
|inbox6abc，46,457,751 B|F0646F46F5118AD7D943248FDBB15AD614BE9EDB956C2AD4386827054A04E0E9|
|lib/arm64-v8a/libapp.so|CDDABD5B373D5F8F310F5D6FB60FEE7A64E924692AA5C46DDAD070FC26AE8242|
|lib/arm64-v8a/libenvelope_ffi.so|23941A3410048EA5542D70F82763E9018689A360C51AC6FD7B7F3803824F6626|
|lib/android_relay_ha_client.dart|D6A558C657FC29C8E77E0848B283573E6ED254A3CE31BCAA92826A7B5AC6618C|
|test/android_relay_ha_client_test.dart|7234D612C4824384EE852646F322E2300A408E3E23B8E97F5427F47FC7283B82|
