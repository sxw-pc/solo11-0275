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

`python -m unittest discover -s tests -v`



正常与失败 fixture 可按上述顺序在同一数据库中执行。demo 按完整业务依赖顺序加载 `fixtures/path.json`；建议对 demo 使用空数据库路径。

每条命令必须有唯一 `event_id`。同一编号及内容重试返回原结果；同一编号不同内容返回 `event_identity_conflict`。事件输入、结果与业务表在一个 `BEGIN IMMEDIATE` 事务中写入。

replay 从原始事件重建独立内存数据库，比较每条决定和所有业务表；它校验的是本地确定性，不代表已接入真实 Kubernetes、云平台或硬件。



## 运行边界

模拟 APIService 路由与合成客户端流量；不改变 CRD 模式或真实控制面路由。
