# 桌面端迁移

Windows 与 Linux 均使用 Python 3.10+ 标准库和 OpenSSH 客户端。先验证目标机 SSH 主机密钥，并在用户 SSH 配置中定义专用别名。桌面端只监听本机回环地址。启动前在本目录放置随附的 index.html。

| 环境变量 | 作用 |
|---|---|
| CW_SSH_HOST | 必填，OpenSSH 别名，用户和端口在 SSH 配置中指定 |
| CW_REMOTE_ROOT | 必填，Linux 服务端的项目绝对路径 |
| CW_REMOTE_PYTHON | 远端 Python，默认 runtime/cwflow/env/bin/python，相对于项目根目录 |
| CW_PORT | 本机 HTTP 端口，默认 18762 |
| CW_DISABLE_SYNC | 默认 1，只有显式设置为 0 才会同步 REG |

Linux 运行示例

~~~sh
CW_SSH_HOST=research CW_REMOTE_ROOT=/srv/research python3 -B bridge.py
~~~

Windows PowerShell 运行示例

~~~powershell
$env:CW_SSH_HOST = 'research'
$env:CW_REMOTE_ROOT = '/srv/research'
python -B bridge.py
~~~

访问 <http://127.0.0.1:18762/>。服务端需支持 14_flow/app.py 的 stream、review、revise、triage 和 notes 子命令。浏览器无执行授权入口。

## 可选的 REG

需要 Node.js 18+ 和提供 project(..., 'cli') 的受信任 REG 插件。先在隔离副本验证。指定 CW_REG_VAULT 为笔记库真实绝对路径，CW_REG_FOLDER 为相对项目目录，CW_REG_GRAPH 为图谱 ID，CW_REG_PARENT 为图谱内已有父节点 ID，CW_REG_SHA256 为已独立核实的 .obsidian/plugins/reg-graph/main.js 的 SHA-256 小写十六进制值。启用 CW_DISABLE_SYNC=0 后会写入实验状态及计划摘要，并从工作流节点的「人工备注」区将形如「- P-0123456789 | 意见」的行发回实验服务器。不要在这些行填写敏感信息。未启用时无需 Node 或笔记库。

## 隔离测试

~~~sh
python -B test_bridge.py
node test_knowledge.cjs
~~~

测试仅使用本机临时 HTTP、模拟 SSH、内存图谱和合成数据。
