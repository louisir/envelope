# Windows v16 多目标收据提交离线回归

2026-12-19 14:27:51–14:27:55，北京时间。Release 构建以警告为错误，结果为 0 警告、0 错误。连续三个独立进程均通过多设备回归套件。下表列出其中 13 个针对收据提交的断言。测试使用真实设备身份算法、封装和请求签名，传输、收据校验响应及持久化故障由进程内测试夹具提供。未访问真实账户、服务或设备。

## 行为与边界

发送前的计数器预留和全部待发子项仍分别强制保存。只有首组（最多三个目标）的首个请求成功且仍有连续未完成响应时，才有一次 25 毫秒的共同等待预算。请求已完成时直接处理。遇到空位或失败时停止合并，仍按原操作和顺序处理。超出等待预算的在途请求继续由正常处理路径负责。已成功的连续响应逐份验证后共享一次原子提交。每个目标在对应提交成功后才通知。

等待占用引擎锁，可能延后首份响应的本地完成时间。计时器受系统调度影响，预算不代表实际墙钟保证。慢响应仍会消耗原有 HTTP 超时和收尾时间。实机复测可核对 `store_batch_wait`、`store_batch_timeout`、`store_batch_resume` 的出现次数和间隔，以及 `save_start` 至 `save_done` 的数量和耗时。离线测试只验证提交行为。

## 测试断言

|场景|验证结果|
|---|---|
|ready|三份响应均已完成，未开等待，三份合并一次提交|
|fast-siblings|首份成功后两份在途响应完成，未超时，三份合并一次提交|
|slow-last|第三份阻塞，前两份先提交，第三份随后单独提交|
|slow-second|第二份阻塞，首份先提交，第三份不越过第二份|
|fast-then-slow|第二份很快完成、第三份阻塞，只开启一个等待窗口，前两份先提交|
|busy|第二份已返回 429，首份持久化后才重试第二份|
|busy-first|第一份已返回 429，未开等待，只重试首份|
|busy-during-wait|等待中第二份返回 429，立即结束等待，首份提交后重试第二份|
|bad-proof|第二份证明不匹配，恢复完整批次后逐一处理，仅保留第二份待重试|
|write-once|整批保存失败一次，回滚后按原序逐份保存|
|write-always|持续保存失败，内存与原待发状态一致，无提前完成通知|
|cancel|第二份验证时取消，回滚全部临时状态|
|cancel-during-wait|等待时取消，未验证或保存任何新结果，原待发状态保留|

所有场景均断言首个请求前发生两次独立保存、操作 ID 与密文不变、重试使用新的请求 nonce，且内存最终状态与测试存储一致。阻塞场景保持目标请求未完成，检查超时标记和先行提交，计时允许 10 至不足 250 毫秒的调度容差。快响应由进程内事件释放，不用短暂休眠模拟网络。

## 测试构建摘要

使用 `DOTNET_PROCESSOR_COUNT=2`，从测试输出目录执行 `dotnet Envelope.Windows.Tests.dll --verify-multidevice --keep-scratch`。下列 SHA-256 对应离线测试构建，部署版应单独核对。

|文件|SHA-256|
|---|---|
|EnvelopeClientEngine.MultiDevice.cs|f9ffa8d8931ff58f581e540d622287c92308d227f5d3faaac2d0f6fe175f52d4|
|MultiDeviceAccountVerification.cs|6e000ac2f41326756a93ad33c68a780efc50acb0ca1497ff48b14ee3b654dc3b|
|Tests/Program.cs|fc022b5574519c6de0ecf1b21ce3969a78c915c4916b229714b4f38e12eed5a7|
|Envelope.Windows.Core.dll|30c7a93443f291ff98cbf4755151f86a410ea1c9367b174bc7880008262c7885|
|Envelope.Windows.Tests.dll|b9835f826b8b77fa08a65960a93d433b0835898aa5ca1c5cfc43b2b4e836e6e9|
|envelope_ffi.dll|0e4dfdef8baf908059023ca205f9e1b14c184bc257bf16d86479a5025de30b25|
