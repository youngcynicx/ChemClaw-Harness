# ChemClaw Harness

ChemClaw Harness 在 MuJoCo 中模拟双臂实验工作台。从实验协议出发，系统编排任务、搬运试剂架、规划操作轨迹，并在执行后记录样品状态和事件时间。右臂负责搬运、开盖与回位，左臂负责移液。

| 想做什么 | 入口 | 需要准备 |
| --- | --- | --- |
| 复算最新的规划与取样实验 | [实验说明](experiments/trajectory-checks/README.md) · [数据字典](experiments/trajectory-checks/data/DATA_DICTIONARY.md) | Python 3.10+ 标准库 |
| 从自然语言或结构化计划启动仿真 | [Agent Runtime v0.4.1b-agent.1](agent-runtime/README.md) | 本地发行包和仿真环境 |
| 阅读协议编译、状态提交和回放实现 | [v0.3.0 源码](chemclaw_v03/) · [接口](docs/INTERFACE_CONTRACTS.md) · [测试](tests/) | 完整场景需另备模型 |

## 最新实验 · 什么时候检查轨迹会改变分组决策？

机器人计划一次准备三瓶工作液。第一个候选方案中，开盖后的瓶身在回位时会碰到邻瓶的盖子。等整套动作生成后再检查，规划器会把大量预算花在最终要放弃的方案上。提前检查能否让三瓶留在同一组？

在 **34 个指定布局**上，固定候选顺序、通过标准和三瓶任务，每次搜索最多生成 360 次、查看 16 个候选。所有入选动作都必须通过检查才能开始执行。

| 检查时机 | 预算内找到完整方案的布局 | 原始 Split 找到首个解的生成调用数 |
| --- | ---: | ---: |
| L · 生成整个候选后 | 18 / 34 | 813 |
| R · 搬架动作规划完后 | 34 / 34 | 309 |
| P · 规划到首次开瓶后 | 34 / 34 | 105 |
| E · 每生成一个动作后 | 34 / 34 | 91 |

在 Split 上，L 原本在第 7 个候选中途用尽额度。把上限放宽到 1080 次后，它与 P 都选中第 13 个候选。P 节省的 **708 次调用**全部来自被拒的候选。两次完整仿真执行了相同的 377 段运动，提交时刻也一致。

在另一组 Grid 对照中，保留末组三瓶让仿真提前 42.81 秒结束，S07 和 S08 却分别晚取样 18.15 和 16.73 秒。原仿真时钟不计规划等待。[实验说明](experiments/trajectory-checks/README.md)给出了拆批反例、几何间隔及把实测搜索时间计为等待后的结果。

### 从仓库根目录复算

```sh
python -B experiments/trajectory-checks/data/verify_files.py
python -B experiments/trajectory-checks/data/budget.py --calls 360 --candidates 16 --width 3
python -B experiments/trajectory-checks/data/recompute.py
```

以上命令只读取仓库内的记录，无需安装 MuJoCo、联网或连接设备。完整复算通过时最后一行是 `All supplied numerical checks passed.`。

## 软件版本与运行范围

主实验基于 Harness v0.3.2，跨协议和连续任务检查使用 v0.4.1。仓库根目录保留 v0.3.0 的 ZIF-8 离线源码快照。三者的模型、配置与记录要按版本配套使用。Agent Runtime 的安装与命令见[独立指南](agent-runtime/README.md)。

v0.3.0 的基础检查可从仓库根目录运行。

```sh
python -B -m unittest discover -s tests -p test_protocol_world.py -v
node --test tests/web_model.test.mjs
```

这里的结果限于仿真和软件测试。布局计数不能外推为实机成功率，仿真也未测量真实加液量、晶相、粒径或产率。第三方模型、原始运行库和录像保留在本地。

[架构](docs/ARCHITECTURE.md) · [版本历史](docs/VERSION_HISTORY.md) · [历史证据](docs/EVIDENCE_INDEX.md) · [资产清单](CHEMCLAW_ASSET_INVENTORY.md) · [贡献规则](docs/CONTRIBUTING.md)
