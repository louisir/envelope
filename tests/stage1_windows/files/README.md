# D5 四端文件与便携备份专项

只用于独立实验账户。使用 Win11 本机、Win11 虚拟机、LG 和摩托罗拉，线上载荷只发给本轮生成的联系人。每台设备一个独立身份。不能把结果用于判定同账户多端文件扇出、归档迁移或 MD-31 通过。

## 构建

沿用 [NET-01](../net01) 的独立临时目录和 [四端规则](../../../docs/acceptance-lab.md)。新目录名以 `Envelope-D5-` 开头。准备前核对空间和占用。用同一候选的 Release 版 Windows FFI、Android arm64 FFI、Release 隔离 HA 测试程序和 etcd。Windows 发布 `net01/Net01.csproj` 到工作目录的 `win/worker`，同目录放入已核对的 FFI。对新目录执行 `python -B tests/stage1_windows/net01/android/prepare.py WORK --files`，在生成的 phone 下构建仅 arm64 的 profile 包，定义 `ENVELOPE_PRIVATE_LAB=true` 和 `ENVELOPE_ADB_BRIDGE=false`。核对签名、独立包名、APK 内 FFI 与 stripped.so。不要覆盖正式包。

Android 使用无 Activity 的独立 instrumentation，文件读写适配到应用私有目录，保留应用的分片、传输、拆封、备份解码和数据库路径。恢复词、密钥、备份原件均保留在设备端。控制器仅转交合成测试文件的离线密封件。Windows 使用独立凭据库及测试目录。禁止把个人联系人、正式身份或真实业务资料作为输入。

## 顺序

1. 先用 `python -B scripts/acceptance_batch.py files/files.py WORK OUT W normal --host` 在本机验证独立 Windows 客户端。WORK、OUT 请替换成实际绝对路径。OUT 必须是 artifacts/acceptance 下尚未创建的目录。四端和离线大文件批次同样使用[自动清理入口](../../../docs/acceptance-lab.md#第一阶段批次自动清理)，保留对应控制器及参数。
2. 实机每批先执行[共享设备、空间与负载检查](../../../docs/acceptance-lab.md)，遵守 LG 工作日避让、摩托罗拉全天 FIFO。仅在取得 active 并复核全部前提后运行。入口本身不代领队列。用 `--vm 新编号 --probe` 代替 `--host`，零发送预检成功后，在共同父目录生成 freeze.json。退出并确认 retired.json、进程及原锁，立即交还队列。若中断，先核实清退，保留失败证据。
3. 新票、新编号、新 OUT 运行 `--vm 新编号`，同父目录复用冻结清单。不得覆盖或重放旧目录。每个收件方在提交时退出，重开补收。每组文件有随机种子，大小为 8192 字节。先逐条核对清单与分片签收，再用一条群消息及群成员事件作为恢复样本。离线文件按错投、篡改、正确目标和重放顺序验证。Android 同时检查测试目录净增文件数。重开后对照消息与文件，向新隔离库恢复便携备份。结束即清退并释放。
4. 离线执行 `python -B tests/stage1_windows/files/check_files.py OUT WORK/win/worker/envelope_ffi.dll`，在独立新文件保存输出。核对两个 SQLite 副本、逐项签名、每个目标、测试源和重开后实际读出的文件。该检查针对当前便携备份合同，明确标记历史与附件未恢复。若产品增加归档能力，应为新合同单独增加正向验收。

应用私有目录中的读回副本只验证可读字节。系统文档提供器、默认查看器、完整断网、跨机备份迁移和重新授权仍需分别验证。

备份定向复测使用独立工作目录和新的证据父目录。将上述入口换为 `backup.py`，仍先预检，再另领票执行。升级前必须确认旧包是上轮专用测试包，预检用 `--previous` 传入旧包完整 SHA-256。该入口只建群、接受邀请、发一条带标记的测试消息并在两部手机上检查备份。用 `check_backup.py` 离线核验。首批 `check_files.py` 检出额外群消息事件时仍输出报告并以非零状态退出，保留首败。
