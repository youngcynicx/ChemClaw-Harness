# Harness 架构

详见[跨仓架构](../CHEMCLAW_MASTER_ARCHITECTURE.md)。
```text
configs -> protocol.py -> runtime.py / planning.py
                             -> scene.py / motion.py -> audit.py
                             -> store.py / world.py -> server.py -> web/
                             -> report.py / recording.py
```
规划只提出候选；独立审计与应用读回通过后才能提交世界状态。非预期碰撞、读取不到真实状态、审计缺失走拒绝/保留未知路径。冻结 E 仿真源保留在 baseline/e_runtime 下；不依赖其他 ChemClaw 仓库运行，不在本轮搬目录。
