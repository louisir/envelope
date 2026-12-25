# 中继邮箱重放与签收回归

北京时间 2026 年 12 月 25 日 11:10–11:16，在 Windows 本机后台完成离线调试构建、独立 SQLite 回归和临时回环测试。未部署到实机或生产。本轮只验证中继端。没有真实客户端的入库、可见性、延迟或多故障域结果。

## 修复前后

|用例|修复前的观测|修复后的观测|
|---|---|---|
|HA 准备索引错链|构造两条摘要均正确的记录，令第一条索引指向第二条载荷，原读取返回了错误的请求体|拒绝错链及错误参与方。第二条仍可读，已应用水位保持 1|
|旧版先收到带发送者的 ACK 删除记录，后收到回执页|原发送者用同一封装 ID 改投第三人时，冲突断言失败|改投返回冲突。重投原收件人时队列仍为空，新 ID 可投递|
|旧版较短有效期回执重放|初始回执有效 60 秒，另一个回执在 10 毫秒后到达、到第 1 秒截止。用测试时间推进到第 2 秒后重放原消息，重新入队 1 条|重新入队 0 条，原回执仍保留至第 60 秒|
|HA 单条与分组共用载荷校验|修复后新增的独立用例，未计入修复前失败数|正确请求可读，错误尝试 ID 和另一收件人的请求均被拒绝|

HA 读取在一次 SQLite 查询内关联索引和载荷，保留摘要校验并核对尝试、参与方、操作、逻辑摘要及集群范围。单条和分组共用原邮箱绑定校验。完整页遇到下一条有效记录时，在读取下一条载荷之前返回游标。旧版合并回执与 ACK 分别保留较晚的时间和较长的有效期，增加发送者索引，按有效 ACK 的发送者、封装 ID、收件人拒绝冲突。

## 运行记录

在仓库根目录将 CARGO_TARGET_DIR 指向现有 target 缓存，PROTOC 指向 target/tools/protoc/bin/protoc.exe。使用低优先级、单个编译任务与单测试线程。清除本进程的外部 etcd 配置和代理。

```powershell
cargo test --offline --locked -j 1 -p envelope-server --lib --bin envelope-server --no-fail-fast relay_replay -- --test-threads=1
cargo test --offline --locked -j 1 -p envelope-server --lib --bin envelope-server --no-fail-fast -- --test-threads=1
```

1. 第一条命令只加前三条回归，未修复时库失败 1 项、主程序失败 2 项，退出码 1。构建耗时 2 分 42 秒。
2. 修复后第二条命令构建耗时 1 分 29 秒，库通过 30 项、默认忽略 13 项，耗时 4.17 秒。主程序通过 18 项，耗时 1.33 秒。均无失败。
3. 另用相同测试二进制精确运行原先忽略的 `ha::runtime::mailbox_pages_tests::signed_pages_keep_order_receipts_and_terminal_filter_across_100_items`。通过 1 项，耗时 25.57 秒。合计通过 49 项，仍有 12 项未运行。测试耗时不代表收发延迟。

专项使用独立临时目录、单成员 etcd、两个 SQLite 副本和新合成身份。只在 127.0.0.1 监听，核实 etcd 进程无可见主窗口。113 条目标消息中 1 条签收后被过滤，另加 1 条 65537 字节消息。按 50、50、13 三页逐条核对绑定、密文、顺序、收执验签与游标。反向消息未混入。释放会话后读取被拒绝。专项结束已核对临时进程退出、监听消失、专项临时目录释放。D 盘剩余 110057537536 字节，高于保留线 10038486836 字节。常规 Cargo 缓存保留。

## 本次文件 SHA-256

|文件|摘要|
|---|---|
|src/main.rs|7d82b2b48b816ef4fc93a046ab8f10544f318e13030ea9aa416fcb0abfcbdb6b|
|src/legacy_tests.rs|1e4e1f382f9663b11cb65fcc7a240f6c92879a858183fa9c7407117eb34fba7d|
|src/storage/v2.rs|1724fcccbeef0f573027f39ea4eebd8a1b6ec1d284245aecb6c909375fdbf17e|
|src/ha/runtime.rs|ee2e30db3b0ad040e7f890146338461fc0d06c0b538819eb8010a31a4bae2699|
|src/ha/mailbox_read.rs|9767df287801179aca1e50c64bedd3e5945d0b8f93e8102688d9814cced133ea|
|src/ha/business.rs|d9f82ba140a704f5a9e9994be846919c5a0e68adaddeaa44ebd4283dbf4cd2cd|
|库测试二进制|c89a943c40e5d1a19c06b77bbbb4bd6a14d2d42cf223f211051e7262d63e4db6|
|主程序测试二进制|70c46a044bfdd9574fc37f3f40a4a433e525ea618ebd59bb3a1b66beb3d57579|
|etcd.exe|7cdb4c5aa6d0fae803422288251e57c81310c860a7089bb4b9d787ff575eaf06|
