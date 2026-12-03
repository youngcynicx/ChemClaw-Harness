# 整合结果 · 2026-12-03

完成十一仓只读审计，确认 Max/Lab 的实体和安装冲突；独立研究/工具仓不变。核验本地 v0.3 源码 ZIP 哈希及 CRC，复核实际模块、测试、运行目录和验收收据；原版本数据不改。准备有明确来源的快照候选，而非假造旧 Git 历史。

**安全发现：** 发行源码包并不等于 Git 上传清单。它混有实机运行记录索引、运行日志、硬件标定/网络参数及许可仍为 TODO 的第三方 FR3 模型。本候选排除这些内容、未审查历史材料和大文件；无 License 改动。候选的完整场景验收需本地正式归档，不等于候选能独立运行完整仿真。附导入清单标识原件来源和可追溯哈希。

**复核：** 原工作目录本轮独立运行 7 项协议/状态/Campaign 约束与 4 项 Web 投影测试通过。历史 25 Python、4 Web 与 16 注入均为原始验收证据；此次未独立复跑全门。 



**Private GitHub delivery:** youngcynicx/ChemClaw-Harness was created as Private on 2026-12-03. Local commit cf100f90db8257c5ec8ff21f3c0efaa279a2fc9d was pushed unchanged to import/v0.3.0-baseline. The stable main branch and v0.3.0-source-snapshot tag carry the reviewed source subset and this custody note. The full validated simulator and evidence remain in the local sealed archive; do not infer rights to redistribute the withheld model or real-lab data.

**Scope:** The v0.3.1 local development and branches were not read, modified, or pushed. The ecosystem and portfolio repositories were not modified. Public release, licensing and the final project landing page are separate follow-ups.
