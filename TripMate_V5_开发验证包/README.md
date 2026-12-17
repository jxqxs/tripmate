# TripMate V5 开发验证包

本包可验证配置、工具发现和两条旅行规则，包含配套的需求及技术文档。尚无完整 Web 应用、云端代理或真实票务客户端。默认不向任何供应商发送请求，依赖首次安装可能需要联网。

## 先看什么

1. 先看需求文档 §6.2 中的 U01 和 U03，了解时间与费用如何影响用户。
2. 在本目录运行以下命令。默认 app.stage=M00、app.profile=fixture，无需 API Key 或本地模型。
3. 修改 examples 里的输入副本，比较 direct 与 stdio 的输出。再读技术文档 M06，理解两个工具如何接入行程校验。
4. 按技术文档 §1.1 从 M00 开发。用 acceptance.csv 留存验收记录。该表是初始记录，重新运行脚本不会修改它。

## Windows PowerShell

~~~powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe check_ini.py
.\.venv\Scripts\python.exe smoke_mcp.py
.\.venv\Scripts\python.exe calculate.py window examples/window.json --transport stdio
.\.venv\Scripts\python.exe calculate.py budget examples/budget.json --transport direct
~~~

## WSL 或 Linux

~~~bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python check_ini.py
.venv/bin/python smoke_mcp.py
.venv/bin/python calculate.py window examples/window.json --transport stdio
.venv/bin/python calculate.py budget examples/budget.json --transport direct
~~~

## 结果怎样看

- 预期先看到 CONFIG_OK M00 fixture art=fixture，协议验证结束有 14 个样例通过。local_run.txt 保存交付时在 Linux、Python 3.12 环境的实际记录。
- 执行 window 计算，距离最晚抵达还有 2400 秒，减去路程 1200 秒及缓冲 900 秒，可用 300 秒。600 秒活动冲突。把 activity_s 改为 300 即可放入。travel_s 为 null 时结果未知。
- 执行 budget 计算，1200 元预算中的已知费用为 1020 元。移除 slot 4 后为 940 元。将 slot 2 的 unit_fen 改为 null 后，未知项出现，remaining_fen 为 null。
- 时间单位为秒，金额为人民币分。命令行只接受本地 JSON 文件，不传入密钥、订单号、个人信息或远端服务地址。直接调用和协议调用均不会修改行程。
- 如安装失败，先确认解释器和包版本。当前固定版本的 SDK 使用 2025-11-25 协议。不要用这次本机连接推断外部服务支持的版本。

## 文件索引

| 文件 | 用途 |
|---|---|
| 两份 V5 Markdown 文档 | 完整需求、架构、七类只读旅行数据、阶段开发与联调验收 |
| config.ini、check_ini.py | V5 应用配置契约与关键字段检查，使用 UTF-8 |
| rules.py | 时间、费用请求结构，输入约束和确定性计算 |
| travel_mcp.py | 两项工具的 stdio 服务器，由客户端作为子进程启动 |
| calculate.py、examples | 读取 JSON，在直接函数和本机协议两种模式间切换 |
| smoke_mcp.py、requirements.txt | MCP 协议检查及示例所需固定版本依赖 |
| local_run.txt、acceptance.csv | 本机运行证据与 54 行验收登记表。T01–T04 限本地工具，其余待实现或联调 |

请在新的文件夹中解压本包，保留旧版配置。生产环境上线前需对数据库、模型、追踪、地图与票务接入分别验收。
