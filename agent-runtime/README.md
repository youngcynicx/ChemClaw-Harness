# ChemClaw Agent Runtime v0.4.1b-agent.1

Agent Runtime 将自然语言实验需求转换为已注册的结构化计划，使用本地 MuJoCo 执行仿真，并生成轨迹审计、事件时间轴、样品账本以及全景、顶视和 Web 反馈录像。

## Windows 安装

准备已验收的 ChemClaw_Harness_Agent_Runtime_v0.4.1b_agent.1.zip。安装程序会核对整包的 SHA-256，从中恢复本地仿真核心、配置和模型。依赖 Python 3.12、Node.js 22 或更新版本、Chrome 或 Edge，以及可用的 OpenGL。

```powershell
cd agent-runtime
.\install-agent.ps1 -Archive "C:\path\to\ChemClaw_Harness_Agent_Runtime_v0.4.1b_agent.1.zip"
.\chemclaw.cmd doctor
```

如需指定解释器，可给安装脚本传入 `-Python` 和 Python 3.12 的路径。

## 运行

```powershell
.\chemclaw.cmd run --structured examples/zif8-mini.json
.\chemclaw.cmd serve
```

安装后，模型配置示例位于 `configs/model.example.json`，协议示例位于 `examples/`。使用自然语言入口时，在本机配置模型地址与标识，以及环境变量 `CHEMCLAW_API_KEY`，再运行 `chemclaw.cmd model-test`。

完整仿真和录像在本地执行，运行档案写入 `runs/`。依照部署验收范围，真实模型 API 验收延期。

