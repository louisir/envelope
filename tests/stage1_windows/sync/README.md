# D3 多设备绑定与同步

从仓库根目录执行。先核查[实验保护规则](../../../docs/acceptance-lab.md)和[现场接续](../../../docs/acceptance-live.md)，每次使用新的 Temp 工作副本、证据目录及虚拟机编号。主机和虚拟机无桌面操作。Android 隔离包没有桌面启动入口，使用 USB instrumentation 和应用私有目录。测试控制器传递公开的绑定请求与授权包，不读取或传输账户私钥。消息与同步事件走私有局域网中继。

## 构建和运行

1. 在本机临时目录新建 `Envelope-D3-*` 作为 `$work`。依照 [NET-01](../net01/README.md) 和 [bundle](../net01/four.py) 准备带私有中继测试支持的 Rust 程序、两端原生库、etcd 及 `Net01.csproj` 的 Windows 隔离发布输出。发布目录为 `$work/win/worker`，须另复制匹配的 `envelope_ffi.dll`。
2. 运行 `python -B tests/stage1_windows/net01/android/prepare.py $work --sync`。在生成的 `phone` 副本构建 arm64 profile APK，开启 ENVELOPE_PRIVATE_LAB，关闭 ENVELOPE_ADB_BRIDGE，核对内置原生库与 `$work/stripped.so`。仅使用 `com.iamlouis.envelope.syn03`。每个设备状态文件由 Android Keystore 保护，数据库使用独立 SQLCipher 存储。新绑定和重新绑定使用不同目录。
3. 在 `artifacts/acceptance` 下准备空父目录 `$out`。示例中 `$probe` 和 `$run` 是两个独立未使用的 VM 编号。每步成功才可继续。换候选时新建父目录重新预检，更新已有测试包前核实其旧哈希并在预检传入 `--previous`。

```powershell
$s = 'tests/stage1_windows/sync'
python -X utf8 -B "$s/sync.py" $work "$out/host" --host
if ($LASTEXITCODE) { throw 'host' }
python -X utf8 -B "$s/check/verify.py" "$out/host" "$work/win/worker/envelope_ffi.dll"
if ($LASTEXITCODE) { throw 'host proof' }
python -X utf8 -B "$s/sync.py" $work "$out/zero" --vm $probe --probe
if ($LASTEXITCODE) { throw 'zero' }
python -X utf8 -B "$s/sync.py" $work "$out/four" --vm $run
if ($LASTEXITCODE) { throw 'retain interrupted evidence' }
python -X utf8 -B "$s/check/verify.py" "$out/four" "$work/win/worker/envelope_ffi.dll"
```

## 如何读证据

- `--host` 用本机四个 Windows 后台进程模拟角色，每个账户在撤销期间发送两条，不能代替实机。实机每个账户发送 20 条。
- `devices.json` 的初始标识只用于空库和独立存储预检。实际身份以 `trace.jsonl` 中的 root、request、approve、complete、revoke 响应和双库签名名单为准。首次绑定和重绑各自核对完整请求、确认码、设备公钥、根账户及加密快照。
- 每个阶段重新启动相应的客户端进程。撤销时两个关联端均离线。重绑后再次打开旧存储，以旧凭据发起签名拉取。检查器要求真实的 403 和 AUTH_FAILED，核对旧端历史、新端历史、有效目标、每份回执及两份名单。任何中断均需单独清退、对账和保留，不复用身份、不拼接。
- `check/verify.py` 仅新建一次 `verified.json`。复核旧证据时调用其中的 `verify(folder, library)`，传入两个 Path，返回结果与原文件比对。原始跟踪和数据库保留在受保护的本地目录中。
- 客户端调用应用的绑定与同步逻辑，Android 授权及撤销使用隔离密钥存储和测试审批。没有模拟系统认证、剪贴板、文件选取或真人确认，不据此核销真实 UI 验收。
