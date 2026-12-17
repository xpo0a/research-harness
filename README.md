# Research Harness

可迁移的研究工作台。首页只回答完成事项、已有证据、研究阻碍和今天需要决定的事。原计划、作业和告警仍可追溯。仓库只包含框架、合成演示和测试。团队需单独保管项目协议、数据、作业程序和服务凭据。

## 从空目录开始

使用 Python 3.10 或更新版本。只读演示不需要 GPU、SSH、Node 或模型账户。

```sh
python -B smoke.py
python -B demo.py
```

访问 http://127.0.0.1:18800/ 。演示只提供合成数据，拒绝提交。已安装 Playwright 和 Chromium 或 Edge 时可运行 `python -B smoke.py --browser`。

## Linux 服务

从仓库根目录执行。默认不开启外部代理、笔记同步和计算提交。requirements.txt 给出兼容范围，requirements.lock 记录参考环境的版本，部署时应使用目标平台可用的受信任软件源或离线轮包。

```sh
python3 -m venv runtime/cwflow/env
. runtime/cwflow/env/bin/activate
python -m pip install -r 14_flow/requirements.txt
python -B verify_install.py
python -B 13_ops/cw.py init
python -B 13_ops/cw.py snapshot
python -B 14_flow/app.py sync
python -B 14_flow/app.py status
PYTHONPATH=13_ops python -B -m unittest discover -s 14_flow
```

持续服务需用同一个虚拟环境，在三个终端或独立服务中分别运行下列命令。即时快照仅用于服务启动之前。不要让新旧两个调度器共用运行目录。

```sh
python -B 13_ops/cw.py controller
python -B 13_ops/cw.py guard
python -B 14_flow/app.py daemon
```

参阅 [运行层](13_ops/README.md) 和 [流程层](14_flow/FLOW.md)。按 [桌面配置](14_flow/desktop/MIGRATE.md) 指定服务器与项目目录，再运行桌面桥。首次迁移先用隔离副本验收，核实版本、观察范围、可用硬件及告警。运行目录位于仓库根目录下的 runtime，属于本地状态。迁移生产状态前停写并备份，包括工作流数据库、计划版本、意见和回执。确认没有活动作业或重复提交风险后才能恢复执行。不要复用其他主机的资源绑定、进程号或过期授权。

## 审批与证据

- 开启 CW_ENABLE_AGENTS=1 前需单独配置并核准代理服务。AGY 提供评审意见，Codex 只在总控给定的任务范围内工作。计划评审不等于执行授权。启用计算必须先按运行层文档配置程序与预算。
- CW_REVIEW_HOURS 默认 24。到期仅暂停等待人工答复的分支，仍可在暂停队列处理。每个进程都要使用相同设置。普通项只核对元数据。
- 项目维护者在 runtime/evidence.json 提供经复核的摘要。文件应由受信任流程原子写入。只展示关联作业正常结束、计数一致且无告警的结论。界面无法代替科学复核。不要根据相似作业名推断修复成功。

```json
{"claims":[{"scope":"开发集","source":"验收报告第 2 页","text":"合成例的三个检查项一致。","checks":["fixture"]}],"recoveries":[]}
```

可选的 recoveries 条目需要原计划完整 revision、原作业 source、原进度 done 和 total、名称 label、进展 progress、依据 proof 以及 checks 数组。数组每项为 [补做或正式作业编号, 应完成项数]。流程版本、原作业状态或任一凭据不匹配时，不显示已修复。新领域的样本资格、统计标准、资源规则和外部执行器由项目另行配置和验收。
