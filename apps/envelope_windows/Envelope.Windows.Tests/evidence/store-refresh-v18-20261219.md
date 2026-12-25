# Windows v18 首个存储请求前主节点证明过期回归

北京时间 2026-12-19 16:22:29–16:22:52，最终候选在 Windows Release 下完成验证。构建使用 `dotnet build`、`--no-restore` 和 `-warnaserror`，0 警告、0 错误。先运行 `--verify-multidevice --keep-scratch`，再运行无参数的完整 Windows 默认离线验证套件，均以退出码 0 结束。测试输出位于 `Envelope.Windows.Tests/bin/renew-store-20261219-c`。未运行交互解锁、真实设备、现场服务或验收客户端。

## 修复依据

旧路径在整批待发项保存后逐项检查主节点证明。若此时证明已过期，三项都不会启动。随后第一项完成正常发现，余下两项仍轮流等待前一项验证和保存回执，导致存储请求完全串行。这可以解释现场配置请求后出现的串行时序。离线验证没有测量现场证明到期时刻，不能证明每个现场样本的成因。

v18 仅在首批有多个目标、第 0 项仍在固定有效期内、主节点原处于就绪状态且明确因证明过期未启动任何请求时，先执行首项原本需要的发现。发现成功后再次检查取消、固定到期时间和新的主节点证明，按原逻辑独立签名并启动存储请求。首项发现或签名失败时只记录一次首项失败，后续目标继续走原有逐项路径。已启动的请求始终由原有完成、重试和验证流程接管。

## 新增 10 个离线场景

测试在计数器预留、待发项分别保存后，将测试客户端内存中的主节点证明设为刚过期。设备身份、封装及正常请求签名使用实际原生库。网络应答、发现与回执验证接口、持久化故障由进程内夹具控制。原有 HA 签名向量和持久化回归也在默认套件内执行。

|场景|通过的断言|
|---|---|
|expired|第一份响应必须等到第三份请求进入才能返回。只重新发现一次，三个请求重叠，每个操作 ID 仅发一次，依序验收后共享一次保存|
|expired-busy|首份短 429 只按原规则重试该项一次，操作 ID 不变，使用新 nonce，其他两项不重发|
|expired-long-busy|首份长 429 保留待发和下次尝试时间，没有即时重发|
|expired-conflict|首份 409 不重发，其他两份照常验证保存|
|expired-discovery-busy|发现返回长 429，首份不发出存储请求，后续两份仍按原顺序各发一次|
|expired-invalid|发现校验失败，首份保持待发，后续两份使用新发现的证明|
|expired-sign-failure|首份签名失败，未发出该项请求，未重新发现，后续两份正常完成|
|expired-save-failure|新任期水位保存失败，内存和持久化水位均还原，首项未发，后续项重新发现|
|expired-cancel|发现期间取消，不发存储请求、不提交回执，原待发批次仍完整|
|mid-expiry|第一份已经启动才发生过期，未走提前发现分支，后续按原流程依序处理|

以上场景均检查操作身份、请求次数、密文、独立计数器预留和待发保存，以及完成后的内存与持久化一致性。原有 13 个并行存储与回执回归、HA 发现与重新绑定、设备恢复、原生安全、存储和备份、应用锁、消息与群组、网络回环等默认测试均通过。

现场可用 `store_refresh_start`、`store_refresh_dispatched` 或 `store_refresh_failed` 对齐 `discover_initial`、`http_store` 和 `http_end`。首份派发标记只表示已启动存储尝试，仍需核实三份实际请求的重叠、耗时、签收和故障。当前无 v18 四端测速结论。

## SHA-256

|文件|哈希|
|---|---|
|EnvelopeClientEngine.MultiDevice.cs|31371E0ACCD84BAAFCD76E864786E717C87DD535CED60EE1DE1E3B010774D03E|
|EnvelopeHaServerClient.cs|0D185BEE03FA348F01607ACB0B460AEFE66445F057EBED54B35EBBBA58B7852C|
|HaProtocolVerification.cs|B46D6972CCB76FC6E5B45BE3FE72C387B5D752604DD00A9B70F0BBD73589DFBD|
|MultiDeviceAccountVerification.cs|4DC20CEC1E3CA6F1E329F45DA6FF1FC3061BABF5D85AA3D112BAF9DA83E1E308|
|离线测试输出 Envelope.Windows.Core.dll|84C7BEB17FCC47DF78E50B233A2A9622EDBD4F02CFBE0DE409B369E8E623AABC|
|Envelope.Windows.Tests.dll|899C837F295B267809837F24DE8B11270623D825DD092627A91ECCF9B30E0DF3|
|envelope_ffi.dll|0E4DFDEF8BAF908059023CA205F9E1B14C184BC257BF16D86479A5025DE30B25|
