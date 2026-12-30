# Envelope HA v2 部署与恢复

## 现网拓扑（2026-12-31 复核）

签名配置为 `config_epoch=4`，数据代际为 `control_generation=1`。三台业务中继都能当选主节点，任一时刻仅持有有效租约且完成追平的主节点提供业务。所有业务节点均留存第 1、2、3 版管理员签名配置，用于验证历史提交。本次已启用 `account-devices`，参见[升级记录及四端签收验证](../../../docs/validation/PRODUCTION-20261231.md)。

| 节点 | 运行位置 | 角色 | 客户端入口 |
| --- | --- | --- | --- |
| s1 | 121.199.52.175 | 业务中继、etcd 投票者 | https://envelope.iamlouis.online |
| s2 | NUC，Windows 10 原生服务 | 业务中继、etcd 投票者 | https://envelope2.iamlouis.online |
| s3 | 内网 192.168.30.31，Windows 11 原生服务 | 业务中继、etcd 客户端 | https://envelope3.iamlouis.online |
| q-gcp | 34.3.107.22 | etcd 投票者 | 无 |
| S2 和 S3 公网入口 | 39.108.89.198 | Caddy 和两套独立 FRPS | 分别转发至 NUC 和 .31 |

### 写入与接管

- 控制面需要三票中至少两票。业务层正常提交需要本地及另一台不同中继的两份有效落盘证明。第三台通过已提交的决策链补读并验证正文。切换后，历史回执继续使用原来的证明。
- 单台中继离线时，剩余两台在控制面多数可用且复制链路正常时可以继续提交。三台都使用管理员签名的同一份配置，各自拥有独立签名密钥和双向 TLS 证书。三节点运行配置使用 `peer_urls` 映射，将其余两个节点 ID 分别指向本机回环隧道的 HTTPS 地址。
- S2 和 S3 共用 39 的公网入口及转发。39 故障可能同时切断两条入口和复制通道。此时即使 S1 与 Q 仍能形成控制面多数，也不能保证双副本提交。单份暂存仍按 `staged_single` 显示，原节点恢复后再补齐。

### 增减中继与自动发现

Android 0.115.261222.091145.721 和 Windows 0.15.261222.091145.721 开始使用动态成员名单。更早的双节点、三节点版本要先升级一次。以后在同一协议和信任根内调整名单，客户端会在下一次发现时更新，在线期间有短暂的状态缓存。只改 DNS 不会改变成员授权。

1. 保留至少一个发行包内的 HTTPS 引导地址，使全新安装和长期离线的设备仍能请求 `/v2/cluster/config`。可将旧域名迁移至新的发现服务。新地址须出现在签名名单内才能接收业务。客户端会合并仍有效的已验签缓存和内置入口，并校验新配置的集群、签名、有效期和版本。
2. 管理员递增 `config_epoch`，使每台中继有唯一的 ID、公钥和 HTTPS 地址。业务成员至少两台，签名配置紧凑序列化后上限为 16 KiB。当前控制面保持三票，业务增删与投票成员变更独立。仅变更业务列表时，保留 `control_generation` 与投票者。
3. 新增节点使用独立身份、业务权限、证书和经过验证的快照。更新各节点的 `peer_urls`，键必须覆盖除自己以外的全部现任业务节点。同步更新隧道、证书校验和网关名单。配置变更前确认没有未处理的单份暂存或回执，保留签名配置历史和快照。
4. 激活新名单前检查保留节点拥有完整的提交数据。启用同一份管理员签名配置并核实控制面实际版本，运行中的服务需加载新配置。逐台检查最新进度、状态签名和新旧消息的回执。移除节点时同步撤销对应业务授权及隧道，保留验证历史所需的旧公钥。不能用旧配置回滚，恢复旧成员也应递增版本。

如果所有内置入口和客户端最后已知的地址都不可达，客户端无法自行找到未曾获知的地址。更换协议或信任根需要单独的兼容和迁移安排。

### 服务和验证

- NUC 使用 `C:\ProgramData\EnvelopeHA`。后台查看 `Get-Service EnvelopeHA,EnvelopeGateway,EnvelopeTunnel,Envelope3Tunnel,EnvelopeEtcd,EnvelopeEtcdBridge`。
- .31 使用 `C:\ProgramData\EnvelopeS3`。后台查看 `Get-Service Envelope3HA,Envelope3Gateway,Envelope3Tunnel,W32Time`。保留原管理隧道。专用 FRPC 在专用网络上只向 39 的 TCP 443 建连。校时服务使用阿里云 NTP。
- S1 和 Q 上的 `envelope-frpc.service` 与 `envelope-frpc3.service` 分别连接 S2 和 S3 的转发服务。更换业务叶证书时检查 NUC 和 .31 的网关指纹白名单。签名配置到期日为 2027-12-22，请在到期前续签。
- 分别检查三个入口的 `/v2/health`、`/v2/cluster/config` 和带新随机 nonce 的 `/v2/cluster/status`。正常时三个节点最终追平，只有一台返回 `ready=true`。备用节点可以返回 `role=follower`、`mode=unavailable`、`ready=false`。接管验证还应检查签名回执、密文补读和重复操作去重。
- 更新 Windows 节点时，保存上一版签名配置后核对文件摘要和服务读取权限。尤其要检查 `cluster-3.json`，NUC 对应 `NT SERVICE\EnvelopeHA`，.31 对应 `NT SERVICE\Envelope3HA`。签名配置只需读取权限，避免扩大目录授权。
- 快照备份必须同时提供第 1、2、3 版历史配置。重建使用新目录和新的节点实例标识，保留原有数据直到验收完成。禁止复制其他中继的私钥或带身份的运行数据库直接上线。

## 2026-09-20 的 Linux 初装记录（历史）

以下 IP、端口、Linux 安装脚本、故障注入脚本和旧部署清单对应原有拓扑。原 S2 已卸载。这些脚本不能用于更新 Windows NUC 或重建当前生产集群。已有数据的恢复请先查阅[恢复手册](recovery.md)。

这是已核对目标的**分阶段安装脚本**。运行 prepare 只生成本地私密部署包；运行 apply 才修改 VPS。首次部署使用三个空 etcd 成员，已有数据节点必须使用恢复流程，不可重新 bootstrap。

| 节点 | 地址 | 角色 | 公开接口 |
| --- | --- | --- | --- |
| s1 | 121.199.52.175 | 业务副本、etcd 投票者 | https://envelope.iamlouis.online/v2/ |
| s2 | 67.230.178.13 | 业务副本、etcd 投票者 | https://npvwxzkfdqkck.work/v2/ |
| q-gcp | 34.3.107.22 | etcd 投票者，无业务正文 | 无 |

2026-09-20 的只读检查：S1 没有 Nginx；S2 的公共 443 是 Nginx stream，YourTurn HTTPS 由 `127.0.0.1:9443` 承接，另有 Xray/Hysteria；Q 另有 caddy-naive/Xray/Hysteria。脚本只向 S2 现有 YourTurn HTTPS server 加一个 include，不改 stream、现有 location 或其他服务。

## 本地准备

使用 PowerShell 7，仓库根目录运行。`cluster.json` 和 `bootstrap.json` 必须已由维护者生成并核对签名根。Linux 可执行文件必须是 `envelope-server-ha`，不是旧 v1 主程序。

```powershell
./scripts/deploy-ha-prepare.ps1 -ServerBinary ./artifacts/server/envelope-server-ha -RecoveryBinary ./artifacts/server/envelope-ha-recovery
$bundle = (Resolve-Path ./keys/ha-v2-20260920/deployment).Path
```

prepare 验证 etcd 3.6.14 Linux 压缩包 SHA256，生成两套离线 CA（客户端/服务端 CA 与独立 peer CA）和 397 天叶证书。CA 私钥、etcd `root` 管理员私钥、Envelope 管理员签名私钥不上传；节点只得到自己必需的叶私钥。私密包位于 Git 忽略的 keys 下，并限制为当前 Windows 用户 ACL。再次运行不会覆盖旧 CA。到期前须计划续签，不能删除 CA 后盲目重新生成。

若 Linux 二进制尚未构建，可省略 `-ServerBinary` 先生成证书，然后将同一已验证二进制分别放进包的 `s1/envelope-server-ha` 与 `s2/envelope-server-ha`。不重新生成证书。

## 顺序与现场门槛

1. 核对 SSH host key、DNS A/AAAA、当前服务与防火墙、磁盘空间和时钟。云安全组须允许三台 VPS 之间 TCP 2379/2380，以及 S1/S2 之间 TCP 19444；S1 公网需 80/443。主机防火墙仅新增这三个内部端口的独立规则链，不清空全局规则。
2. 安装基础包；S1 新装 Nginx/certbot 会启动新的 HTTP 服务。先完成并记录现有服务基线。
3. 启动全部三个 etcd 成员，随后启用 RBAC；在 RBAC 验证前不启动业务程序。
4. S1 用真实 ACME 证书；S2 复用现有域名证书。检查 DNS、续期定时器与证书链。
5. 安装两个业务副本，配置内部 mTLS 和公开 `/v2/` 代理；最后做协议级与故障验收。

```powershell
./scripts/deploy-ha-apply.ps1 -Bundle $bundle -Phase prerequisites
./scripts/deploy-ha-apply.ps1 -Bundle $bundle -Phase etcd
./scripts/deploy-ha-rbac.ps1 -Bundle $bundle -Action Bootstrap
./scripts/deploy-ha-apply.ps1 -Bundle $bundle -Phase acme -Nodes s1
./scripts/deploy-ha-apply.ps1 -Bundle $bundle -Phase runtime -Nodes s1,s2
./scripts/deploy-ha-apply.ps1 -Bundle $bundle -Phase proxy -Nodes s1,s2
./scripts/deploy-ha-apply.ps1 -Bundle $bundle -Phase verify
./scripts/deploy-ha-rbac.ps1 -Bundle $bundle -Action Verify
```

RBAC 工具仅建立本地 loopback→S1 loopback 的 SSH 隧道，管理私钥保留本机。`root` 无密码，仅允许证书 CN 身份；`envelope-s1/s2` 只能读写 `/envelope/envelope-managed-20260920/g/1/`。工具验证业务身份可读该前缀且无法读取无关前缀。Bootstrap 是一次性操作；中途失败后需检查 `user list`/`role list`，不能反复重建或关闭鉴权。

etcd 心跳 500ms、选举超时 5s；Envelope 业务租约仍由协议控制。默认 etcd 配额 1GiB 是容量上限，不是已验收容量；控制平面的不可变记录会增长，须监控数据库大小、告警、内存、磁盘延迟并完成目标负载与 72 小时测试。自动 compaction 只压缩 etcd 历史版本，不删除业务需要的当前记录。不要盲目删除控制键或同时 defrag 三个成员。

## 服务和接口边界

- `/etc/envelope-ha/runtime.json`：业务配置；`public_concurrency` 默认 `{"business":16,"discovery":8}`，分别限制每节点业务和发现 HTTP 请求；可配置范围为 1–64 / 1–32，修改后重启业务服务。复制准备仍单独限制 4 个操作及 32 MiB 载荷预算。这些是保护上限，不代表吞吐或同时在线人数；数据库 `/var/lib/envelope-ha/envelope.sqlite3`，WAL/FULL durability 由业务进程验证。
- `envelope-etcd.service`：2379 客户端和 2380 peer 均强制 mTLS；peer 使用独立 CA；监控只绑定 loopback2381。
- `envelope-ha.service`：只绑定 `127.0.0.1:19093/19094`；Nginx19444 强制客户端证书，并覆盖 `X-Envelope-Peer`，业务程序再核对对端 CN。
- `/v2/`：按 Nginx HTTP 层可见来源 30 请求/秒、突发60、并发32，正文16MiB；禁止缓存和代理自动重试。S1 可按公网 IP 区分；S2 现有443 stream未传递原来源，因此其额度由所有进入9443的用户共享。没有为了此功能改写原代理的 PROXY protocol；不能宣称 S2 已实现公网 IP 独立限流。
- 外部直接连接内部端口必须失败；从 S1/S2 使用正确证书访问对端内部接口必须成功；使用错误角色证书必须失败。

## 备份、失败与回滚

一致快照、显式新 incarnation 重建及 etcd 配置 CAS 激活的具体命令见 [恢复操作手册](recovery.md)。

每个阶段保留被覆盖文件到 `/var/backups/envelope-ha/<时间>-<阶段>/`，目录 root0700。运行时更新先停止 Envelope 自身服务，并用 SQLite backup API 生成一致快照；不会覆盖旧数据库。二进制按时间保留在 `/opt/envelope-ha/releases/`，`current` 原子切换。

```powershell
./scripts/deploy-ha-rbac.ps1 -Bundle $bundle -Action Snapshot -SnapshotPath ./keys/ha-v2-20260920/etcd-before-release.db
```

控制面快照和两个 SQLite 快照必须带各自 applied/commit index、配置 epoch、generation、incarnation 记录；单独快照文件不证明三份状态一致。故障恢复按协议重新验证全部证据。不得把旧 SQLite 直接接回更高控制水位，不得用 `--force-new-cluster` 隐藏丢失的控制记录。坏盘恢复必须使用恢复工具和新的 node incarnation；控制多数永久丢失需要显式灾难恢复、新 generation 和旧 generation 隔离。

代理变更先 `nginx -t`，成功才 reload。脚本在修改前登记 site、snippets、conf.d；失败或普通中断会恢复旧文件、撤销本阶段新建文件和空目录，回滚不 reload。详见 [恢复与失败处理](recovery.md)。脚本不能补救掉电或 SIGKILL，仍须保留阶段备份并在恢复后执行 `nginx -t`。不要重启所有代理来修复单个 include。

新版本已经接收写入后，只能回退到兼容 v2 协议/数据格式的二进制并保留当前数据；不能恢复旧快照抹掉已确认消息。首装失败可停止本次新增 Envelope 单元并恢复本次 Nginx 文件；保留数据库、快照、日志用于调查。防火墙撤销只删除 ENVELOPE_HA 规则链及其入口，不改其他规则。

## 未结束投递配额与恢复保留预算

2026-11-11 起，`runtime.json` 可增加以下 `capacity` 对象；省略字段使用下列默认值，拼错字段、零值及非法上下界会拒绝启动：

```json
"capacity": {
  "mailbox_messages": 1000,
  "mailbox_bytes": 268435456,
  "global_bytes": 1073741824,
  "database_bytes": 68719476736
}
```

前三项限制**尚未正式终结的设备投递**，不是生命周期累计流量。暂存只预留一次，升级不再占额；Delivered/Rejected/Expired 双副本决定和释放在同一 etcd 事务中提交。拉取、Deferred、控制面暂存结果或时钟刚过 TTL 不释放。历史终态的旧累计值会在主节点后台逐页迁移，幂等且保留未结束额度；不能手动清空 usage、quota 或 staged 键来制造空闲容量。

`database_bytes` 是每业务节点 SQLite 主文件加 WAL 的**新正文准入预算**。接近预算时返回 `RATE_LIMITED`；保守余量用于结果、过期和并发准备。它不是文件系统硬配额，不保证实际空盘空间，不覆盖 etcd，也不自动回收已提交正文/准备日志/决定/墓碑。领取和逻辑终态不会让文件立刻缩小。应监控业务文件、WAL、实际可用盘、etcd 库大小/NOSPACE、积压与处理速率；根据实测放大系数配置，不能把默认64 GiB当作已证明可运行72小时的容量。扩容前停止接收新正文，保留终态处理空间；日志保留边界未经恢复演练不得删除。

**升级与配置变更须协调所有业务节点。** 当前集群中 S1、S2、S3 都有可能当选主节点。即使只需两份落盘证明，停写范围仍要覆盖三台。Q 仅为控制面投票者。

1. 在获准维护窗口内停止业务写入。核对各节点 applied/commit index，保留一致的业务和控制面快照、历史签名配置及恢复材料。先验证恢复条件，再切换版本。
2. 统一更换各业务节点的兼容二进制，A/W 使用配套的共享 FFI。按[配置激活流程](recovery.md)生成并激活新的管理员签名 `config_epoch`，各节点填入相同的 `capacity`。策略以 `capacity/policy/<config_epoch>` 固定，重复启动必须一致。更改策略使用新 epoch，不能直接删除策略键。
3. 核对各节点签名状态、配置版本、进度与主节点就绪状态。启用多设备前先确认各节点均声明 `account-devices`，再以获准的测试账户核对名单、提交、接收和最终回执。只看到正常主节点不足以证明支持多设备。
4. 快照须覆盖策略、quota 账本和 usage，不单独恢复计数。新旧计数程序不得混跑。发生异常须保持停写，按已验证的恢复方案处理，不可直接换回旧二进制继续写入。

单副本暂存过期新增独立签名域 `ExpireStagedEnvelope`，正文仍为 staged_single，只有过期墓碑有双副本证明；旧 FFI 不理解此证明。此次仅完成本地工程验证，没有替生产执行上述升级。相关回归和验收状态见[多设备计划](../../../docs/multi-device-acceptance-plan.md)。

## 验收证据

已有工程证据、容量/保留限制和待测项目汇总于 [v1.0.1 验证记录](../../../docs/ha-v1.0.1-verification.md)。

进程 healthy、TLS 正确、etcd quorum 都不是端到端交付证明。还需保存真实客户端注册→发送→双副本回执→收取→签名结果→发送者 Delivered 的证据，以及 S1 故障切换、失去两个投票者拒绝权威写入、恢复回补、64MiB 文件完整性、Windows/Android 互通和现有 YourTurn/Xray/Hysteria 无回归。正式 v1.0.1 包生成时间和各二进制 SHA256 应与这些运行实例对应。

参考：[etcd TLS](https://etcd.io/docs/v3.6/op-guide/security/)、[证书 CN 身份与 RBAC](https://etcd.io/docs/v3.6/op-guide/authentication/rbac/)、[快照与维护](https://etcd.io/docs/v3.6/op-guide/maintenance/)。
