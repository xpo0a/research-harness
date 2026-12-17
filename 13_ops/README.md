# 运行层

在 Linux 的项目根目录执行。Python 环境需安装 psutil。所有路径相对项目根，监控输入仅使用 experiments/，运行状态仅写入 runtime/。首次部署请使用空目录，运行目录与程序目录仅限受信任的本机操作员写入。

```bash
python -B 13_ops/test_portable_ops.py
python -B 13_ops/cw.py init
mkdir -p experiments/example
printf '%s' '{"state":"FINISHED","done":3,"total":3}' > experiments/example/progress.json
python -B 13_ops/cw.py snapshot
python -B 13_ops/cw.py status
```

需要持续更新时分两个终端运行 `python -B 13_ops/cw.py controller` 和 `python -B 13_ops/cw.py guard`。停止服务后才可单次采样。采集器只读外部进度文件，发现脚本也不会执行它。自动生成的复核建议仍待评审。迁移时不要继承已有队列、审核回执或身份凭据。

默认不接受提交、不启动作业。可在无 GPU 环境观察 CPU 任务。设置 CW_REQUIRE_GPU=1 时读取 GPU 失败会报警。若要实际计算，先隔离 Linux 用户和工作目录，限定 CPU 亲和性及 CUDA_VISIBLE_DEVICES，确认 taskset 可用，人工安装可信 Python 入口到 13_ops/programs/。程序仅按约定写 CW_RUN_DIR 与 CW_PROGRESS，按 CW_TOTAL 报告 done 和 total。只有明确授权后才在授权进程和 controller 中设置 CW_ENABLE_EXECUTION=1。仍须由上层核对计划、执行请求及脚本摘要。超时触发报警，不会杀死进程。未内置不可信脚本沙箱。
