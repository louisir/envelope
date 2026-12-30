# D5 多设备文件与历史

专用入口 `history.py` 复用 D3 绑定、终态和清退逻辑。测试客户端 `com.iamlouis.envelope.his05` 仅供隔离实验，不能安装到正式包名或用于生产。所有账户、设备和服务均从全新隔离目录创建。原生库来自同批源码，两端使用同一份协议实现。

## 执行条件

先按 [实验室要求](../../../docs/acceptance-lab.md)核对容量、预约、低负载、队列、设备锁和网络。排队前只看 Windows 实机及 VM，持有 Motorola 有效票后才访问手机。核对两台指定手机的 WLAN 源地址，各连接只允许对应地址。不要在共享任务运行期间切换网络。实验进程均须在后台启动，控制器不能代领设备。零业务和实发分开领用，清退核验后立即释放。

- `net01/android/prepare.py <work> --history` 在隔离工作区生成测试副本。构建 profile APK、Windows Release 测试程序和私有中继。核对 APK 内原生库及宿主程序哈希。
- `history.py <work> <host> --host` 只做本机预演。每个输出目录必须全新，工作目录在本机临时目录下，以 Envelope-D5- 开头。
- `history.py <work> <batch>/zero --vm <新编号> --probe` 部署、验证和清退，成功才生成 freeze.json。如已装有同包名候选，必须用已核实的旧 APK 哈希显式传入 `--previous`。
- `history.py <work> <batch>/four --vm <另一新编号>` 校验候选一致，双账户各绑定一部手机和一台电脑。先让其他进程退出，再分端发送文件，全部重新启动补收。密封流经测试夹具传递，密封和拆封调用产品方法。恢复时在主端新库重新授权，撤销原设备，用同账户另一平台的加密归档验证两次合并，重启后再双向发信。
- `check/check_history.py <batch>/four <同批 envelope_ffi.dll>` 独立离线对账。校验双方签收、两个数据库、测试种子生成的文件 SHA-256、冷启动清单和反例。结果写入新的 verified.json。保留中断首败，禁止跨批拼接。完整 MD-31 还有群聊、网络和 UI 等独立要求。

设备恢复词只在原设备的安全存储与进程内使用。归档和密封件在控制器命令日志中仅留散列。保留的私有实验目录和原始数据库不应提交或外传。

## 多设备群聊与历史

沿用上面的队列、容量、预演和清退要求。隔离包名为 `com.iamlouis.envelope.mdg05`。U-A、U-W 绑定一个账户，V-W、V-A 绑定另一个。C-W 和 D-W 是在 U-W 上额外启用的两份独立成员状态，不增加实机台数。

1. 用 `net01/android/prepare.py <work> --account-groups` 生成测试副本，按上文构建，先执行 `history/account_groups.py <work> <host> --host` 预演。
2. 领取设备、复查预约与负载，执行 `history/account_groups.py <work> <batch>/zero --vm <新编号> --probe`。覆盖本专项已知候选时附加 `--previous <已核实的旧 APK SHA-256>`。确认清退后释放队列。
3. 再次领用并复查，执行 `history/account_groups.py <work> <batch>/four --vm <另一新编号>`。控制器核对同一父目录下的 freeze.json。异常时保留原目录，确认两台 Windows 及两部手机均无残留测试进程再释放。重跑使用全新的输出子目录与 VM 编号。
4. 释放后执行 `history/check/check_groups.py <batch>/four <同批 envelope_ffi.dll>`。独立核验三类群的成员与控制历史、逐设备收件集合、双库签收、附件字节散列、密封件、归档和换机后的冷启动清单。通过才生成 verified.json。仅认同一批完整证据。
5. 长批次在隔离中继启用 `ENVELOPE_D4_AUDIT=1`。中继每 30 秒记录首次观察到的请求摘要和观察时间，结果保存在 guard-times.json。收尾时按相同字节的观察时间核对已过窗口的请求，仍须通过双库终态和签名检查。不要调整系统时钟或生产校验。
