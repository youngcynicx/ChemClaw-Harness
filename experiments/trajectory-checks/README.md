# 三瓶任务的轨迹检查、分组与取样时钟

[返回项目首页](../../README.md) · [英文复算指南](data/README.md) · [100 张表的字段说明](data/DATA_DICTIONARY.md) · [文件索引](data/file_index.csv)

本目录收录 2026-12-14 整理的离线仿真实验。主比较采用 v0.3.2 的 ZIF-8 任务，另用 v0.4.1 检查 Stöber 任务和连续程序入口。保留 28 次新增正式请求的结果，其中 23 次完成、5 次规划中止。另有一次运动前的序列化错误，单列在 [S58](data/S58_technical.csv)，修正后重新运行。

## 直接复算

以下命令从本目录运行。需 Python 3.10 或更新版本，保留断言，不使用 `-O`。数据已展开，无需下载额外压缩包。

```sh
python -B data/verify_files.py
python -B data/recompute.py
```

前者检查 SHA-256、表头和行数，后者核对规划记录、执行摘要、泵时钟和局部几何。S01–S100 共 225,083 行，包含相互引用的记录和派生表。行数不代表独立试验数。

### 对照与预期结果

| 问题 | 复算命令 | 如何读结果 |
| --- | --- | --- |
| 相同预算能否保留三瓶？ | `python -B data/budget.py --layout split` | L 在原限额下中止。扩额后 L 用 813 次、P 用 105 次达到同一方案。 |
| 拆批总能降低成本吗？ | `python -B data/partition_costs.py --layout perm_3120` | L 的整组、二加一、逐瓶成本依次是 339、402、259 次。 |
| 调整候选顺序会怎样？ | `python -B data/order_count.py` | 原始 Split 保留 44 个布置。固定两个限额时，L 和 P 分别能在 45.27% 和 84.92% 的排列中成功。 |
| 原来选出的检查位置能否迁移？ | `python -B data/choose_checks.py --cohort d2_xm30 --positions 1 2 3` | D2 沿 x 负向移动 30 mm 后，固定前三步要 223 次。再检查第 4 步降为 99 次。 |
| 要求更大的局部间隔后是否仍然节省调用？ | `python -B data/gap_verify.py` | 对 W32 瓶身和 W64 盖子增加 0.10 mm 采样条件后，两种规则都选第 15 项，L 和 P 分别用 945 和 113 次。 |
| 搜索时间会改变取样先后吗？ | `python -B data/grid_wait.py --fraction 1` | 固定原有运动，计入末组全部实测搜索等待。两对空缓存中 S07、S08 仍更晚，四对预填全部判定和四对仅复用通过项时均更早。 |

[独立排列计数](tools/order_audit.py)可用 `python -B tools/order_audit.py` 复算。在原始 Split 清单中，若前 16 项内存在通过者，覆盖所有这类排序所需的最小调用额度为 P 142 次、L 1067 次。

G 记录生成调用，C 记录进入的候选，A 记录按顺序读取的判定。调用数和经过时间分别统计。B1 的预分组共用额度，三瓶全部有方案才算成功。B2 允许调度器替换尚未启动的原组。Grid 的取样差值按保留整组减去拆批计算，负数表示更早。计入等待属于固定运动下的推算。

## 从记录回到实验

| 内容 | 数据 |
| --- | --- |
| 34 个布局的规划、拒绝与已选轨迹 | [S18](data/S18_searches.csv) · [S19](data/S19_candidates.csv) · [S20](data/S20_checks.csv) · [S21](data/S21_selected.csv) |
| 实际仿真请求和运动记录摘要 | [S13](data/S13_campaigns.csv) · [S14](data/S14_applied_paths.csv) · [S33](data/S33_integrated.csv) · [S34](data/S34_integrated_paths.csv) |
| 候选排序与局部间隔 | [S41](data/S41_placements.csv) · [S43](data/S43_order_counts.csv) · [S88](data/S88_interval_bounds.csv) |
| 末组动作、样品时差与搜索实测 | [S49](data/S49_grid_actions.csv) · [S50](data/S50_parent_changes.csv) · [S100](data/S100_final_search_times.csv) · [判定查询序列](data/grid_trace.txt) |

34 个布局含 Grid、Services、24 种 Split 排列和 8 个空位微移。原始 Split 的第 13 项在指定物体对上的插值间隔仅为 0.0561–0.0571 mm。该界只覆盖这一对模拟几何体。实物装配误差、剂量与材料性质均未测量。

## 重新运行仿真

已具备授权的本地 v0.3.2 发行目录时，可在安装 MuJoCo 3.5.0 和 NumPy 2.5.5 的 Python 3.12 环境下复做四次核心搜索。将路径替换为本地发行目录及一个尚不存在的输出目录。

```sh
python -B simulation/analysis/replicate_split.py --release "/path/to/ChemClaw_Harness_v0.3.2" --out "/path/to/new_run"
```

对照包括原始规则的 360 次中止和扩额重跑，以及隔离副本的 P、L 搜索。脚本读取 [data](data/) 中的同一批基准记录。可比对[同机核查结果](simulation/same_host_check/report.json)和[发行输入摘要](simulation/same_host_check/input_sha256.json)。

完整研究由 [23 个阶段](simulation/analysis/run_stages.py)组成。运行 `python -B simulation/analysis/run_stages.py` 只打印步骤。要创建独立工作目录，运行 `python -B simulation/analysis/create_lab.py --out "/path/to/new_study"`，让新目录与 `ChemClaw_Harness_v0.3.2` 同级。进入新目录后使用 `python -B analysis/run_stages.py --run model` 开始第一阶段。后续阶段按打印的依赖顺序运行，部分还需要 v0.4.1、历史事件、回执和完整轨迹。这里只分发仿真驱动和提取后的记录，未包含原始数据库、模型网格、发行包或录像。
