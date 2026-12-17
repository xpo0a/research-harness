# 迁移研究流程

在新的 Linux 项目根目录用独立 Python 环境安装 `14_flow/requirements.txt`，其中列出生效的主要依赖。原始参考环境的完整版本记录在 `14_flow/requirements.lock`。不要复用其他课题的运行目录、审批记录或 SQLite 快照。

```sh
PYTHONPATH=13_ops python -B -m unittest discover -s 14_flow
python -B 14_flow/app.py status
```

测试包含临时目录内的 CPU 合成作业和本机回环接口。运行控制器、监测与流程服务正常后，用 `python -B 14_flow/verify_live.py` 核对计划、作业、检查点和心跳。

默认规则支持 replication、diagnosis、sensitivity 和 external。未知类型保持阻断。external 需要另行完成准入，不能通过通用授权入口执行。迁移前应依据新课题制定准入规则并验证。默认 24 小时后未处理的人工复核暂停自动跟进，保留人工入口，通过 CW_REVIEW_HOURS 配置整数小时。

AGY、Codex 的 CLI 传输默认关闭。先确认可信安装位置、账号和对外传输策略。显式设置 CW_ENABLE_AGENTS=1，可用 CW_AGENT_PATH 指定可信的 Linux 可执行文件搜索路径，在其中放置 agy、codex 和运行它们所需的解释器。AGY 只评估匿名风险，Codex 只对账并在明确授权后核对预算。计划通过不等于允许执行。自动复核不授予运行权限。

## 证据输入

由负责复核的操作者在项目根下维护 `runtime/evidence.json`，使用 UTF-8 JSON 对象，最大 256 KiB。不要提交到版本库。该文件仅用于展示。缺失时没有可引用的结论，格式损坏时撤回展示。

- claims 数组的每条记录需要四个字段。scope 固定为“开发集”，text 为经复核的发现和局限，source 为核验出处，checks 为非空的作业编号数组。系统不读取 source 指向的文件，需在登记前人工核验。
- 可选 recoveries 数组记录中断任务与补做凭据的对应关系。前端按 revision、source、checks、proof、done、total、label、progress 核对。不要只凭相似名称、序号或完成时间建立关系。
- 若接受新的研究类型，需同时调整本地规则、验收逻辑和相应测试，防止将程序执行状态误当作科研验收。
