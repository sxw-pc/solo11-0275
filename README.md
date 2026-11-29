# APIService 消费者退役协调庭

# 项目生成提示词：APIService 消费者退役协调庭

面向集群扩展 API 维护者和客户端团队实现独立可运行的云原生控制面素材源项目。扩展 APIService 从 v1 退役时，消费者实际调用、客户端能力声明、替代端点可用性及迁移豁免共同决定能否下线旧端点。边界：模拟 APIService 路由与合成客户端流量；不改变 CRD 模式或真实控制面路由。

技术栈：Python 3.11+ 标准库、SQLite、unittest；`python -m apiretire` 单命令启动。所有写操作采用 SQLite IMMEDIATE 事务，业务请求按对象 UID、代际与内容摘要幂等；冲突、乱序、部分失败与迟到回执保留原始证据。



## 业务入口与持久状态

| 子系统 | 对象与决定 | 持久实体 |

| --- | --- | --- |

| 服务版本簿 | APIService 版本及替代端点及其关联业务凭据：裁定新旧端点何时可提供服务 | service_versions, route_windows, health_receipts |

| 消费者契约庭 | 客户端能力与迁移承诺及其关联业务凭据：裁定哪个客户端仍有旧版本使用权 | consumers, capability_claims, migration_exemptions |

| 退役仲裁台 | 退役计划与实际调用证据及其关联业务凭据：裁定旧端点何时可停止服务 | usage_windows, retire_plans, cutover_receipts |



## 离线运行

在项目根目录执行以下命令。所有输入均为合成样例，SQLite 数据库由命令首次运行时初始化。

`python -m apiretire service --db state.sqlite --fixture fixtures/service_normal.json`

`python -m apiretire service --db state.sqlite --fixture fixtures/service_failure.json`

`python -m apiretire consumer --db state.sqlite --fixture fixtures/consumer_normal.json`

`python -m apiretire consumer --db state.sqlite --fixture fixtures/consumer_failure.json`

`python -m apiretire retire --db state.sqlite --fixture fixtures/retire_normal.json`

`python -m apiretire retire --db state.sqlite --fixture fixtures/retire_failure.json`

`python -m apiretire demo --db demo.sqlite`

`python -m apiretire replay --db demo.sqlite`

`python -B -m apiretire.callback_audit`

`python -B -m apiretire.callback_board --db state.sqlite --ticket direct --init`

`python -m unittest discover -s tests -v`



正常与失败 fixture 可按上述顺序在同一数据库中执行。demo 按完整业务依赖顺序加载 `fixtures/path.json`；建议对 demo 使用空数据库路径。

每条命令必须有唯一 `event_id`。同一编号及内容重试返回原结果；同一编号不同内容返回 `event_identity_conflict`。事件输入、结果与业务表在一个 `BEGIN IMMEDIATE` 事务中写入。

replay 从原始事件重建独立内存数据库，比较每条决定和所有业务表；它校验的是本地确定性，不代表已接入真实 Kubernetes、云平台或硬件。



## 回调编带

`apiretire.callback_board` 在本地台板上执行手填帧带，并能对一份签条自动编带交付完整回执。帧语义：`+X` 压入接件席，`-` 弹栈顶，`.` 空等，字母帧是结果（由当拍栈顶接走）。根 R 常驻、含根最多三层、禁止重复入栈、每拍至多一帧；结果只能在自己的 `[ready, expires]` 闭区间内、交给签条逐项认可的当前席，且每份只实交一次。

自动编带 `plan` 做精确搜索：先求最后回根最早的完成拍，再于该拍的全部合法带中取整带字典序最小者——因此初次进席的选择已计入后续释放时刻与收尾帧数。`execute` 规划后把整带真正送进 `play`，用台板实际回执核对原件、窗口与权限，只有 `callbacks_closed` 且回到 R 才签发；上限 12 份结果、36 帧。台板本身不写事件库，拒绝或重试不会产生部分成功或重复交件，执行前后原任务与接件凭证身份保持不变。

```bash
# provision a v2 service, consumers and active claims, then auto-tape a ticket
python -B -m apiretire.callback_board --db state.sqlite --ticket direct --init

# auto-tape the relay ticket against the existing original ledger
python -B -m apiretire.callback_board --db state.sqlite --ticket relay

# cold-check a literal tape without planning
python -B -m apiretire.callback_board --db state.sqlite --ticket direct --tape '+B,d,.,e,.,c,b,+A,a,-'
```

`--fixture` 接受结果文件路径或内联 JSON；`--ticket` 接受 fixture 内的签条名、签条 JSON 文件或内联 JSON。非零退出码表示未闭合或未通过核对。`python -B -m apiretire.callback_audit` 用真实台板复跑具名 `direct`、`relay`、`ordinary`、`ordinary_extra_tick` 与 `rebuilt_B` 场景。



## 运行边界

模拟 APIService 路由与合成客户端流量；不改变 CRD 模式或真实控制面路由。
