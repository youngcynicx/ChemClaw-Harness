# ChemClaw Harness

## Agent Runtime v0.4.1b-agent.1

Agent Runtime 将自然语言需求转换为结构化计划，并在本地 MuJoCo 中完成仿真、审计与同步录像。安装脚本使用已验收的本地发行包恢复冻结仿真资源。

[安装与运行](agent-runtime/README.md)

## v0.3.0 稳定快照

面向通用自主湿实验机器人与 Agent 的物理执行层。本候选从已验收的 v0.3.0 ZIF-8 离线 MuJoCo 发布源码包筛选导入，保留原目录结构，不是原始 Git 历史，也不是整个 6.5 GB 验收归档。

**验证范围：** 双 FR3、1200 × 1200 mm 仿真台面、协议编译、工位重构、技能预检、轨迹独立审计、SQLite 状态和 Web 回放。三个布局六次完整仿真。真实材料晶相、粒径和产率未测量，视觉及跨实验泛化未验收。

## 开发与复现
依赖 Python 3.12、MuJoCo 3.5.0、NumPy 2.5.5。Web 投影测试另需 Node.js；录像需有渲染能力的 OpenGL 和 FFmpeg。无机器人连接，也不上传本地运行档案。候选内最小验证：
```sh
python -B -m unittest discover -s tests -p test_protocol_world.py -v
node --test tests/web_model.test.mjs
```
完整场景依赖本地已封存的 E 运行资源。第三方模型授权未确认前不随 Git 分发；见[证据索引](docs/EVIDENCE_INDEX.md)。用于完整复现时，请使用本地封存包而非把未审查文件补提交进 Git。运行输出用独立目录。

- [架构](docs/ARCHITECTURE.md) · [接口](docs/INTERFACE_CONTRACTS.md) · [版本](docs/VERSION_HISTORY.md)
- [路线图](docs/ROADMAP.md) · [贡献和导入规则](docs/CONTRIBUTING.md) · [资产清单](CHEMCLAW_ASSET_INVENTORY.md)
