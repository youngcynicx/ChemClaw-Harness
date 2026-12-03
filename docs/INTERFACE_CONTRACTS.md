# 接口契约（当前与拟议）

- **Protocol → Campaign：** Harness 已有 chemclaw.campaign.plan.v2，包含带 depends_on 的 steps、targets、requirements；Protocol 指版本化定义，Campaign 指一次带 run_id 的执行实例。Max 现有 experiment/job 是相邻语义，不直接等同。
- **Sample / Material / Container：** Harness 分开 sample_id、vial_id、cap_id、lot/库存和 source，位置为 dock、module-slot、station、held 或 unknown。Lab 库存条目不是样品，PhoneNode 本地行号不是全局 ID。适配时保留 namespace 和原始 ID，不按名称合并。
- **Workspace / Robot / Skill：** Harness 拥有坐标系、运动、台面和能力设备；约定 table_v03、m/rad、wxyz 四元数。API 客户端不能绕过轨迹审计或把名义位置宣称为实际。
- **Task / Action / Observation：** 计划步骤和提交事件不同；一次重试不是再次实验提交。Observation 带来源及阶段，读回缺失保留 unknown，禁止用预期覆盖。
- **Evidence / Event / Audit：** Harness 已有 chemclaw.campaign.event.v2，run_id 和 seq 定位事件；能力、编译、快照、events、SSE、样品和录像索引使用 /api/v2。写状态仅归运行时。跨仓拟议 envelope 包含 schema、producer、run_id、event_seq、entity IDs、status、evidence_ref 和 digest。幂等按来源+run_id+seq，不用墙钟。将“报告了”“仿真验证”“实测”分开；不把前一笔试剂误归于混匀步骤。
- **安全边界：** 默认本机/仿真；真实机器人不可由跨仓客户端直接发运动命令。优先稳定读接口和测试夹具。现有字段定义见随存的 INTERFACE_CONTRACT.md 与 EVENT_API.md。
