# Android 私有验收包

在 `apps/envelope_app` 下使用 PowerShell 7 运行以下命令。需先准备项目锁定的 Flutter 工具链、Android SDK 和 ARM64 的 `libenvelope_ffi.so`。

```powershell
./tool/build-private-lab.ps1 -Mode profile -Offline
```

首次缺少 Gradle 缓存时可去掉 `-Offline`。构建脚本仅编译、验签和检查归档，按 SHA-256 保存到 `build/private-lab`，不连接设备。性能验收使用 profile AOT 模式，debug 模式用于诊断。

脚本显式设置 `ENVELOPE_PRIVATE_LAB=true`。默认独立包为 `com.iamlouis.envelope.lab`，可单独指定 `-SecondLab`、`-ThirdLab`、`-FourthLab`、`-FifthLab`、`-SixthLab`、`-SeventhLab` 或 `-EighthLab` 分别选择后缀 `.lab2` 到 `.lab8`。例如 live08 使用 `./tool/build-private-lab.ps1 -Mode profile -Offline -EighthLab`，对应包名 `com.iamlouis.envelope.lab8`。多个选择器同时出现会拒绝构建。

该模式禁用公共 ADB 桥和外部文件导入，禁止 release 签名。Activity 为 `com.iamlouis.envelope.MainActivity`。启动后只显示带 LAB 标识的测试会话，可在锁屏上方展示，不解锁设备。只使用隔离集群和一次性实验身份，调度器须遵守设备占用窗口。

## 命令与恢复

控制器通过实验包的 `run-as` 访问私有目录 `files/lab`，把一条 UTF-8 JSON 命令写入临时文件，再原子重命名为 `cmd.json`。每次等 `<id>.json` 返回再提交下一条。每个 id 使用新的 1 至 64 位字母、数字、下划线或短横线组合，保留 `cmd`、`processing` 和 `bootstrap`。所有响应有 `ok` 与 `now_ms`。不得记录 load 请求正文或私钥。

* `ping` 返回前台状态、会话行数、设备公钥标识、传输主机、时钟修正和同步诊断。
* `load` 接收 `bootstrap` 与 `fixture`。fixture 使用集群已登记的实验设备身份、证书、本方与对方的根联系人和已签名名册。bootstrap 包含 `cluster_id`、`admin_public`、`bootstrap_urls` 和 `tls_der_sha256`。仅允许 https 的 127.0.0.1 端口 38443 与 38444，证书按 DER 的 SHA-256 固定。可选 `lan_host` 只将实际连接重定向至 192.168.20.43 或 192.168.30.26。可选 `clock_offset_ms` 是校时探针测得的参考时钟减手机时钟，范围 ±30000 ms，仅用于 HA 客户端校验和签名。
* `send` 接收 `recipient_key_id` 与以 `LAB` 开头的 `text`。控制器调用真实界面的发送处理函数，不模拟物理点击。

同包名、同签名覆盖安装保留会话、证书固定值和时钟修正。重启后先核验 ping 的 `active`、`chat_open` 和 `device_key_id`。需要调整传输方式或校时值时，以新 id 重新 load 同一实验身份及信任配置。

## 测量边界

`events.jsonl` 的时间为原始设备 Unix 毫秒。跨设备计算需另行校时并报告误差。发送事件的 `click_ms` 表示调用发送处理函数，`feedback_ms` 表示下一帧已显示忙碌或清空输入。随后 `action_ms`、`lookup_ms`、`sealed_ms` 和 `queued_ms` 分别记录等待同步结束、开始查名册、封装完成和本地持久化完成。`submitted_ms` 表示提交尝试和本地界面刷新均已结束，送达仍需验签回执。

接收端按信封写出 `stored`、`visible`、`ack`，后两者均出现后写出汇总 `receive`。`visible_ms` 表示应用处于前台且 Flutter 消息行完成布局并与屏幕范围相交，不能证明物理屏幕点亮或用户已读。`ack_ms` 表示服务器确认复制且本地记账完成。缺失的时间点要作为证据缺失处理。
