# ChemClaw 总体架构（多仓库）

**决策：保留多仓库。** Core/Agent/Harness/PhoneNode/Bench 是逻辑边界，不是当前 Git 迁移目标。Max 和 Lab 同源且分化，继续在各自环境独立运行。Harness 原生状态仍为 v0.3 SQLite + EventStore；未接入其他 Core。

| 层 | 负责 | 不负责 |
|---|---|---|
| Core | 实验、样品、库存、事件和证据；参考 Max，保留 Lab 库存与策略线 | 代替机器人实测、跨进程共享 SQLite |
| Agent | 从实验意图生成受限计划，解释异常与请求确认；参考 Max/Pi、Lab 的 Agent 边界 | 直接写物理状态、绕过预检 |
| Harness | 仿真场景、资源/工作空间、技能与轨迹、应用读回及计划提交 | 把计划当作已发生动作 |
| PhoneNode | Termux 本地服务与消息桥接，轻量查询及受限命令 | 镜像真实库存或直接启用硬件控制 |
| Bench | 冻结协议、环境、对照与审计，保存失败和版本 | 生产状态写入或用演示替代对照 |

推荐依赖：Agent → 版本化 Harness/Core API；Harness 通过适配器输出运行事实给 Core；PhoneNode 只调用授权接口；Bench 从各子项目获取不可变证据。跨进程事件沿稳定 ID 去重，不以数据库 schema 共享作为整合方式。当前合并是文档和契约层整合，不是假定互操作已实现。

实体及证据契约见[接口说明](docs/INTERFACE_CONTRACTS.md)。FTMR、ShadowPolicy 独立；Auto-DFT/Auto-Modeling 后续可用输入输出文件或 API 适配。
