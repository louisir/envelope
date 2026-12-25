# 首次联系人写入修复的 Release 候选

北京时间 2026-12-19 15:56:37 完成三轮验证和哈希回读。候选为 `%LOCALAPPDATA%\EnvelopeAcceptance\cargo-contact-v1\release\deps\ha_runtime-ef8de32e35f00a40.exe`，长度 17,159,168 字节。按完整路径和 SHA-256 区分同名构建。本次仅在 `--list` 列出的 7 个测试中确认 `acceptance_fixture::serve` 存在，未启动该入口。

## 三次独立回归

|开始时间（北京时间）|测试框架总用时|三目标首次 HTTP 状态|控制面提交序号|双签回执|每个副本的联系人创建次数|
|---|---:|---|---|---:|---:|
|15:56:15|2.80 秒|200 / 200 / 200|2 → 5|3|1|
|15:56:21|2.60 秒|200 / 200 / 200|2 → 5|3|1|
|15:56:26|0.81 秒|200 / 200 / 200|2 → 5|3|1|

每轮都使用新生成的设备身份和两个账户，各自创建三成员 etcd、两个回环 HTTP 服务和两份 SQLite 数据库。提交前只计算原始变更，证明 3 个邮箱键各不相同，3 个请求均要求同一发送者联系人的期望版本为 0。随后一次并发提交三份独立签名的密文。共 9 份初次请求均成功。两份副本均追平全部提交，且逐条校验邮箱绑定及两份签名。每轮重放原请求后提交序号不增加，改绑后重新签名仍返回 409 ID_CONFLICT。

三个运行目录互相独立。9 个新 etcd 进程的直接父进程均匹配上述候选路径，客户端和同伴监听及公布地址均为 127.0.0.1，测试父进程和子进程的主窗口句柄均为零。每轮结束后其 3 个子进程均已退出，原有进程的编号和启动时刻未变。见[逐轮脱敏输出与进程核验](first-sender-contact-release-20261219.json)。

计时包含集群启动和断言，不能用作四端消息延迟样本。此处验证了并发竞争条件和新构建的行为。现场 409 的具体原因尚需相应错误码确认。未运行旧版重现，未做真实设备验收。另见[实现范围与调试回归](first-sender-contact-20261219.md)。

## 构建和筛选

15:53:01–15:56:12 使用独立的新目录 `%LOCALAPPDATA%\EnvelopeAcceptance\cargo-contact-v1`。事先从未运行的本地 Cargo Release 缓存逐文件复制 2,176 个第三方依赖编译缓存文件，没有创建硬链接，没有复制 Envelope 库、应用或测试二进制、身份、密钥或数据库。随后离线重新编译 envelope-core、envelope-server-core 和 envelope-server，核对 rustc 的优化级别为 2。运行测试时清空子进程的代理、ETCD_ENDPOINTS 和 ENVELOPE_FIXTURE_DIR。

```powershell
$env:CARGO_PROFILE_RELEASE_OPT_LEVEL = '2'
$env:PROTOC = (Resolve-Path -LiteralPath 'target/tools/protoc/bin/protoc.exe').Path
$env:ETCD_BIN = (Resolve-Path -LiteralPath 'target/tools/etcd-v3.6.14-windows-amd64/etcd.exe').Path
$env:GOMAXPROCS = '1'
$env:RAYON_NUM_THREADS = '1'
# 重新编译用独立新目录，保留已冻结的候选。
$env:CARGO_TARGET_DIR = Join-Path $env:LOCALAPPDATA ("EnvelopeAcceptance\cargo-contact-" + [guid]::NewGuid().ToString('N'))
cargo test --release --offline --locked -j 2 -p envelope-server --test ha_runtime --no-run
if ($LASTEXITCODE) { exit $LASTEXITCODE }
$candidate = (Get-ChildItem -LiteralPath (Join-Path $env:CARGO_TARGET_DIR 'release\deps') -Filter 'ha_runtime-*.exe' -File).FullName
$expected = (Get-FileHash -LiteralPath $candidate).Hash
& $candidate --list
foreach ($run in 1..3) {
    if ((Get-FileHash -LiteralPath $candidate).Hash -ne $expected) { throw 'Binary changed' }
    & $candidate multi_device::first_sender_contact_concurrent_store --ignored --exact --test-threads=1 --nocapture
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
}
```

## SHA-256

|文件|哈希|
|---|---|
|release/deps/ha_runtime-ef8de32e35f00a40.exe|201D41B0AB8FDCB0B49ECD846AA2569DF320572D057D463658F25D5E92518527|
|release/envelope-server-ha.exe（同批构建，未单独运行）|E28B6718E3C2216DB47039CBC5EE2986E659F10F84960CE4F6E47E81E73857A5|
|src/ha/coordinator.rs|A616CDD1251FF47F044FD15A8ABC8C8B939EE15F64C77E7F6448E098F350029A|
|tests/support/multi_device_runtime.rs|13B06D8720DB59A8A26F8131F0E4E2197C06024248520366964F1AF5894A9389|
|tests/ha_runtime.rs|134D6E258973AD2049C19EBC4ADBF9E0C3DC5A700C50854312200B7AB0CB039E|
|tests/support/acceptance_fixture.rs|727997224D66322EF5F867BD88D5BC42B75A2CB5CF52C8464A8D1D839EB716D1|
|Cargo.lock|791E5C4C57A2AA5C41D960B57237D908744496AF9A6EF0EBA6B0A2BA6276CC67|
|etcd.exe|7CDB4C5AA6D0FAE803422288251E57C81310C860A7089BB4B9D787FF575EAF06|
|protoc.exe|5A1B5350308309C9729CE4484A798981F281C10909144C4BDEFD6A37688E4B1F|
|first-sender-contact-release-20261219.json|DF56C33AF886CDD0DD51956285C65F13C1815F3517C10D98A910C135A735ECEF|
