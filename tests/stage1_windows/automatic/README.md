# D7 追加专项

执行前核对[实验保护要求](../../../docs/acceptance-lab.md)，保留原 D7 和 D4 的首败。只能使用全新实验身份、独立临时目录和私有 HA 测试程序。Android 使用无启动页的专用包 `com.iamlouis.envelope.ab07`，两台 Windows 用无窗口工作进程。禁止在正式服务上启用测试故障或改动系统资源策略。

## 构建

1. 新建本机 `%LOCALAPPDATA%/Temp/Envelope-D7-*`。准备项目同源的 ARM64 和 Windows 原生库，布局与 [D5](../history/README.md) 相同。所有临时目录只对本机实验使用。不要复制签名材料。
2. 在工作目录的 src 下准备独立 Rust 源码副本。运行 `python -B tests/stage1_windows/automatic/probe.py WORK`，仅向该副本注入三个传输失败点。使用工作目录下的 win/rust 作为 Cargo 目标目录编译 `cargo test --locked --offline -p envelope-server --release --test ha_runtime --no-run`。测试点通过 ENVELOPE_D7_TEST=lost 激活，生产源码不包含故障开关。测试时必须指向本机独立 etcd 临时实例。
3. 以 Release、win-x64、非自包含方式发布 net01/Net01.csproj 到 WORK/win/worker，放入同源 envelope_ffi.dll。手机工程使用 `net01/android/prepare.py WORK --automatic`，按 D7 的 ARM64 profile 和私有实验选项构建。另行编译真实 Kotlin 存储实现，不能将测试包当做正式包。
4. 先验证加密存储、同源 FFI、跨端已读互通以及 `auto.py WORK OUT --host`。所有 OUT 必须在本项目验收证据目录中且此前不存在。

## 设备准入和作用范围

每次手机实测均须独立验证 VM、负载和可用空间。按预约、任务锁及工作日 LG 避让检查整段时间。外层必须先排队并开始摩托罗拉的 Envelope 票，确认 active 后才接触手机。每张票只执行一个批次，核实实验进程和锁清退后释放并回读。复测前重新核实包与二进制哈希。不要在不同批次之间拼接投递、签收或耗时。

- `auto.py WORK OUT --vm NUMBER --probe` 先执行零业务部署和清退，生成同级 freeze.json。每个新输出目录需使用独立的未用 VM 编号。
- `auto.py WORK OUT --vm NUMBER` 执行私聊附件、密封、自动备份和跨平台恢复。按测试时间戳走应用的到期判断，不改设备时间。Windows 检查真实目录，Android 用私有文件与测量用时间戳保存接口，正式下载权限和 MediaStore 列表另验。用 `check/verify_auto.py OUT DLL` 离线检查。
- `check/catchup.py WORK OUT --vm NUMBER` 复用冻结候选并额外记录 D4 控制器。实机退出后，两个手机各自发 100 条，在线端重启后各发 10 条。先保持原来的低负载准入，再把私有中继和其三个 etcd 子进程约束到同一个逻辑核，让最低优先级的实验进程占用该核空闲时间。只施压该次实验，不更改现有进程。只有独立验签和压力测量同时满足才报告本项。依次运行 backlog/check/verify.py 和 check/pressure_review.py，入参均为 OUT 和 DLL。
- `check/groups_auto.py WORK OUT --host` 先验证群组场景。改用新 OUT 与 `--vm NUMBER` 验证四台设备和另外两份隔离 Windows 账户的三类群自动归档。核对 `check/groups_review.py OUT DLL`，额外两份账户不是新增实体设备。
- 脚本只在实验工作区使用。原始记录含合成业务内容，外部报告只引用脱敏核验值。不得把 CPU 限核结果当作整机满载保证，也不能把注入传输故障计为自然发生的网络事件。

