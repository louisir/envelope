# 首次设备发送的联系人并发写入回归

北京时间 2026 年 12 月 19 日，15:26:41–15:28:23 完成离线增量编译，15:28:30–15:28:36 运行 1 个独立 HA 集成用例，通过 1 个，失败 0 个。测试框架计时为 5.52 秒，包含启动集群和校验，不能用作消息延迟。

## 结果

用两个新账户分别登记两台设备。发送设备的独立联系人记录尚不存在。对同一条消息进行三次独立封装和签名，目标为对方两台设备和本账户的另一台设备。

|核验|结果|
|---|---|
|并发提交前在同一个空联系人快照上调用原始业务准备函数|3 个不同邮箱键，3 份变更各自要求创建同一个发送者联系人，期望版本均为 0。此步骤只计算变更，没有写入提交或发出请求|
|同时发起三份真实 HTTP StoreEnvelope 请求|首次响应均为 200，未重试，没有单副本暂存|
|提交和证明|控制面提交序号由 2 增至 5。3 个不同提交，3 份回执均与原绑定匹配且通过双副本签名校验|
|两份 SQLite 副本|每份副本均追平至 5。各有 3 条版本为 1 的邮箱记录，联系人版本为 1，3 个已提交的准备记录中仅有 1 份写入该联系人|
|重放与冲突|原请求重放返回原提交序号。使用相同操作 ID 改绑过期时间后重新签名，收到 409 ID_CONFLICT。两项完成后提交序号仍为 5|
|运行隔离|三台新 etcd 的进程均无可见主窗口，启动参数仅绑定和公布 127.0.0.1，数据目录各自独立。测试后新进程全部退出，原有三个 etcd 进程的 PID 和启动时间未变|

## 原因和修复范围

设备名单同时保存账户根联系人和设备成员。设备首次发送仍可能需要单独创建该设备的联系人。旧路径在并行准备时都可能读到版本 0，先完成的提交把版本推进到 1，后续提交会触发版本冲突。该用例实证了三个准备结果对同一键的竞争条件。没有运行旧版复现，也没有读取现场错误正文，无法单凭现场 409 确认其唯一成因。

修复仅协调同一 Coordinator 上普通提交路径中尚无联系人记录的 StoreEnvelope。按发送者随机散列到 64 个固定锁，进入锁后重新检查本地记录。若已提交就立即放行，否则持锁到本次提交返回。随后仍按现有流程重新取授权时间、校验主节点与设备权限、核对身份、配额和版本、取得双副本证明并应用提交。既有联系人会多一次本地索引读取，无须等待锁。不同新发送者若散列到同一位置可能短暂互等。其他类型的命令并发写入同一个联系人时仍遵守原有冲突规则。

本次验证使用仓库调试构建，回环 HTTP、两台真实服务端节点、两个独立 SQLite 数据库和独立三成员 etcd。仅用例自身创建的合成身份和数据参与验证。未部署到现场，未验证完整四端时延、生产负载或所有 HA 故障场景。

## 复现

在仓库根目录的独立 PowerShell 进程执行。内部测试工具以 CREATE_NO_WINDOW 启动子进程，在新目录和回环临时端口运行。用例通过精确名称选取。

```powershell
$env:CARGO_TARGET_DIR = (Resolve-Path -LiteralPath 'target').Path
$env:PROTOC = (Resolve-Path -LiteralPath 'target/tools/protoc/bin/protoc.exe').Path
$env:ETCD_BIN = (Resolve-Path -LiteralPath 'target/tools/etcd-v3.6.14-windows-amd64/etcd.exe').Path
$env:ETCD_ENDPOINTS = $null
$env:ENVELOPE_FIXTURE_DIR = $null
$env:HTTP_PROXY = $null
$env:HTTPS_PROXY = $null
$env:ALL_PROXY = $null
$env:NO_PROXY = '127.0.0.1,localhost,::1'
$env:GOMAXPROCS = '1'
$env:RUST_TEST_THREADS = '1'
$env:RAYON_NUM_THREADS = '1'
$env:CARGO_NET_OFFLINE = 'true'
cargo test --offline --locked -j 1 -p envelope-server --test ha_runtime --no-run
if ($LASTEXITCODE) { exit $LASTEXITCODE }
cargo test --offline --locked -j 1 -p envelope-server --test ha_runtime multi_device::first_sender_contact_concurrent_store -- --ignored --exact --test-threads=1 --nocapture
```

## 本次测试输出摘录

```text
test multi_device::first_sender_contact_concurrent_store ... Cold proposals: 3 distinct mailbox keys, 3 creations of one sender contact at expected_version=0
First three device stores (status, error code): [(200, ""), (200, ""), (200, "")]
Verified head 2->5, 3 double-signed receipts, one contact creation per replica, exact replay and 409 ID_CONFLICT
ok
test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 5 filtered out; finished in 5.52s
```

## SHA-256

|文件|哈希|
|---|---|
|apps/envelope-server/src/ha/coordinator.rs|A616CDD1251FF47F044FD15A8ABC8C8B939EE15F64C77E7F6448E098F350029A|
|apps/envelope-server/tests/support/multi_device_runtime.rs|13B06D8720DB59A8A26F8131F0E4E2197C06024248520366964F1AF5894A9389|
|apps/envelope-server/tests/ha_runtime.rs|134D6E258973AD2049C19EBC4ADBF9E0C3DC5A700C50854312200B7AB0CB039E|
|target/debug/deps/ha_runtime-660ba6546fcf8996.exe|AA2E2258F12214DF098B9487E9FB05DF7D56A1A2B50FCB6B3FD29EA6EC5C2A02|
|etcd.exe|7CDB4C5AA6D0FAE803422288251E57C81310C860A7089BB4B9D787FF575EAF06|
|protoc.exe|5A1B5350308309C9729CE4484A798981F281C10909144C4BDEFD6A37688E4B1F|
