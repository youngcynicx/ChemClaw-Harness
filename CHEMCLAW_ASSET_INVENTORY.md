# ChemClaw 资产清单 · 2026-12-03

## GitHub 核对
默认分支均为 main（Joey 无分支）；SHA 为默认提交前缀。以下均只读；不迁移、不重命名、不清理。

| 仓库 | 可见性 / SHA / Git 文件数 | 源码、证据与处置 |
|---|---|---|
| [youngcynicx/chemclaw-max](https://github.com/youngcynicx/chemclaw-max) | 公开 · ea9900218b02 · 450 | Python Core、Pi runtime、Web Workbench；2026-11-10 S10-Repair 冻结快照。历史记录 632 Python、94 Web、236 Pi 通过、1 Pi 跳过，未重跑，未调真实模型。保留为 Core/Agent 参考。 |
| [joeyzyum-dev/ChemClaw-Lab](https://github.com/joeyzyum-dev/ChemClaw-Lab) | 公开 · 339768f4529c · 68 | v0.4.0 包版本；SQLite、Event/Policy/Audit、库存及 Bench。150 例历史归档 140 通过、CI 25 金标；B/C 规划不算运行能力。不迁 owner。 |
| [youngcynicx/ChemClaw-PhoneNode](https://github.com/youngcynicx/ChemClaw-PhoneNode) | 公开 · 924ac9f53d4d · 3 | 61 项 ZIP 目录确认 Termux、SQLite、库存、Planner、Lite API、HTTP/WeChat Gateway。115 项通过为报告值，ZIP 未见测试/日志。含真实库存演示库及表格，未读取内容，不镜像，公开附件授权需核查。 |
| [youngcynicx/ftmr-memory-audit](https://github.com/youngcynicx/ftmr-memory-audit) | 公开 · e47801b3dc21 · 130 | 独立可复现研究代码及数据，不合并。 |
| youngcynicx/shadowpolicy-branchworld-evidence-archive | 私有 · cb3547b37f84 · 1 | README 与 historical-evidence-20261202 Release（清单和 4 个归档），不是空仓库，不合并。 |
| [youngcynicx/Auto-DFT](https://github.com/youngcynicx/Auto-DFT) | 公开 · cbeec1eecb05 · 31 | 独立计算工具；未来进程边界适配。 |
| [youngcynicx/auto-modeling](https://github.com/youngcynicx/auto-modeling) | 公开 · 12438f8e81aa · 32 | 独立 CAD 工具；不迁代码。 |
| [youngcynicx/youngcynicx.github.io](https://github.com/youngcynicx/youngcynicx.github.io) | 公开 · 7f7cd1b12026 · 28 | 双语站点与现有实机演示；另有 chemclaw-demo-homepage，在系列入口稳定前不改。 |
| youngcynicx/VedioX | 私有 · c442fc482669 · 105 | 视频知识库，独立维护；核到 Git 标签 v0.1.0。 |
| youngcynicx/codex-connection-test-20261110 | 私有 · 74d553b09ab6 · 1 | 连通性测试，仅 README；无需持续开发，不删除。 |
| [youngcynicx/Joey](https://github.com/youngcynicx/Joey) | 公开 · 空 | 只是总入口候选；不重命名。 |

Max/Lab 的 68 个 Lab 文件中，47 个同路径 blob 完全相同，15 个同路径内容不同，6 个仅见于 Lab。共享模型、策略、测试与接口历史，分化已有 SQLite schema/db、API、库存和 CLI；同包名与入口，禁止混装、共享数据库。此为内容关系，不证明原始 Git 提交祖先。

## Harness 本地资产
项目根目录 E:/chemclaw robo。已验收指原离线记录；独立重跑范围与完整门执行分别记录，不外推至实机。

| 能力 | 实现和证据 | 状态 |
|---|---|---|
| v0.2-A/B 双 FR3、Dock、运动/回放、Spatial API | AB ZIP，sim/spatial_api.py、回放 D0/D1、测试入口 | 已实现／有历史测试；本次未重跑 |
| v0.2-C/D 自主布局、多模块 | CD ZIP/目录，workspace_compiler、workspace_agent、benchmark records、验收日志 | 已实现／历史仿真验收 |
| v0.2-E 强基线与轨迹审计 | final_20261203 封存，tools/trajectory_audit.py、strong_baselines.py、P3 恢复和封存统计 | 已实现／离线验收，E4 未达研究门；不是实机净距证明 |
| v0.3 Protocol / Campaign | chemclaw_v03/protocol.py、runtime.py、planning.py；configs/protocols/zif8_screen.json、3 layout | 已实现／仿真验收；独立重跑协议、账目、候选约束测试 |
| v0.3 Robot Skills / CAD / Scene | motion.py SkillBuilder、scene.py、cad/BOM.csv、cad/build_parts.py、generated、冻结 E 仿真层 | 已实现／仿真验收；CAD 实测、螺纹摩擦与液体物理未验证 |
| v0.3 世界状态、SQLite、Web | world.py、store.py、server.py、web/model.mjs；故障注入和视频事件索引 | 已实现／离线验收；独立重跑前端投影测试 |
| Agent Tools | 历史 C/D workspace_agent.py；Harness v0.3 CLI/API 与能力端点 | 接口已实现；与 Max/Lab/PhoneNode 的统一 Agent 跨仓联动仅设计 |
| 测试 | 5 个 Python 测试模块、1 个 Node 测试模块、布置和故障工具 | 验收归档 25 Python + 4 Web；整合独立复查记于报告 |
| 运行材料 | release-verification/checks.json、6 个运行记录；默认行含事件、样品、库存、审计、轨迹和双机位索引 | 本地保留；视频、SQLite、原始日志不进 Git |
| v0.3.1 | 用户说明由本地 Codex 开发 | 开发中，未审计、未提交、未建立远程开发分支 |
| v0.4 / 顶部视觉 / 真机移植 | 设计与路线图 | 仅有设计／待验证 |

[证据索引](docs/EVIDENCE_INDEX.md)记录封存包、测试与复现边界。
