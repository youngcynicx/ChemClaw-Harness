# 证据索引

完整证据留在原 Windows 项目，下面是基于目录 E:/chemclaw robo 的相对索引，不是远程链接。不会把生产或原始 SQLite、实验日志、MP4 或整个发行 ZIP 塞进 Git。

| 定位 | SHA-256 / 说明 |
|---|---|
| ChemClaw_Harness_v0.2-AB.zip | 67d87a4707b7679ff5161e09b5f3c056a94261dae49da647da92f1e1d963d87c |
| ChemClaw_Harness_v0.2-CD.zip | 54940eff5ff141b4ab3a64c918c941707a39d1dec73f417b87b5308c91f8c2a1；含 records.jsonl |
| ChemClaw_Harness_v0.2-E/release/final_20261203/ChemClaw_Harness_v0.2-E.zip | 6643da77fb956a1d51cbd59f303d3270db0060b6549ce0b35dc1c080abf498ae，先前已核；本轮不另写 |
| ChemClaw_Harness_v0.3_Release_Source.zip | 284b6c6fc1817befc729442cf0405805ddcbfa0214cf3c0f8edf0204e7210a23，本次计算匹配，全部成员 CRC 可读 |
| ChemClaw_Harness_v0.3.zip | c16e8f9ed0f2ebb2b797ff7a4bfedd9abf377c49f3eef4d627a7fef0a29aea36，本轮读取 sidecar，未重新计算 6.5 GB |
| ChemClaw_v03_Scheduling_Review.zip | 27538df54517fb9ec18ca42faeed9f757fddd2f1afada2f591bbdb2be207e；保留源码、测试、数据定位 |
| ChemClaw_v03_DEVELOPMENT_REPORT.md | 六次 Gate 4、轨迹审计、故障注入、证据索引 |
| ChemClaw_v03_Demo.mp4 | 14,712,335 bytes，同次仿真 4:27 演示；不是实机视频 |
| ChemClaw_Harness_v0.3/evidence/release-verification/checks.json | 发行复核收据；final-cli.log 为已通过，无待定或失败 |
| ChemClaw_Harness_v0.3/evidence/integration-full/runs/ZIF8-6CFDD94069D84FEF | sample、inventory、events、audit、trajectory、video/video_index 同一默认运行 |
| baseline/e_runtime/chem-real-to-sim/sim/assets/fairino3_v6/SOURCE.json | FAIR-INNOVATION/frcobot_ros2 固定提交 eea6fb85abd4f3d6beb5913eaab37bf2161a220b；来源文件许可栏为 TODO。模型/网格暂留本地不上传。 |

原 v0.3 验收：grid ×4、services ×1、split ×1，均 399 节点/18 样品归档；2,317 应用轨迹，16 故障注入、64 候选拒绝留档。E 的 M0/M1/B2 主预算皆为 30/42；配对计费节省 5.07% 低于 10% 预设阈值，不声称研究优势。此文不将完整仿真原数据视为可公开，也不将名义液量或仿真净距等同于材料或实机性能。
