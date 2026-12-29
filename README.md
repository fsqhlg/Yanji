# 研迹 · Yanji

面向技术资料的单用户研究工作台。提出问题，选择本地文档、技术笔记、arXiv 或中文维基，逐步查看研究计划、工具返回和引用原文。工作进程在服务端运行，关闭浏览器不会停止任务。

## 先看一次真实的错误

原文把 30 天写给了评审记录，模型却拿它回答备份保留期。运行下方的重放命令，能用同一批 Qwen 决策和原始检索顺序，对照执行器如何处理这类错配、缺失信息和来源冲突。

## 从第一个任务开始

Python 3.12，建议在独立虚拟环境中运行。

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m scripts.replay
python -m uvicorn app:app --host 127.0.0.1 --port 8031
```

访问 <http://127.0.0.1:8031>。

Windows 下可在仓库根目录用 PowerShell 启动本地模式。联网检索需要 Linux，离线回放和内置资料库在 Windows 下均可使用。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -X utf8 -m uvicorn app:app --host 127.0.0.1 --port 8031
```

本仓库提供完整应用源码、测试和经过核对的演示样例。逐题指标、历史实验归档和个人材料未随代码发布。依赖额外归档的测试在缺少文件时会注明原因并跳过。

1. 进入「运行回放」，选择「数字错配 · 原回答」，点 D1 核对归纳请求实际包含的原文。再点「对照拦截后」，退一步查看执行器如何将 `finish` 改成 `abstain`。五份真实模型记录均可离线查看，不会再次调用模型。
2. 切到「中断恢复与幂等」，打开「预算试算」。在「刚好够用」和「少 1 token」间切换，查看最后一次归纳为什么可能发不出去。试算只用当前进度以前的历史回执和上下文大小。
3. 进入「新建研究」，选择第一个示例，点击「单步运行」，刷新后继续。点击报告中的 D1 查看引用原文，再导出 Markdown 和 JSON 证据包。

演示时也可以运行 `python -m scripts.portable`。用支持本地 HTML 的新版浏览器打开 `artifacts/yanji-replay.html`，即可离线逐步回放。若浏览器限制打开本地文件，可运行 `python -m http.server 8033 --bind 127.0.0.1 --directory artifacts`，再访问 <http://127.0.0.1:8033/yanji-replay.html>。打包器只读取五份固定示例和前端资源，先核对样例指纹和运行记录。它不读取工作台数据库。

默认策略在本地做 BM25 检索和原文摘录，不依赖付费接口。要让模型自主选择工具、改写搜索词、归纳结论，在启动前配置以下一种后端，并在页面「设置」中开启「模型决策」。可在创建时调低本次任务的预算，运行中点「用量明细」查看已计量、估算和未发送的请求。

- **本地模型**。在 127.0.0.1:8032 运行支持原生工具调用的 llama-server，设置 `YANJI_LOCAL_MODEL=1` 和 `RESEARCH_MODEL` 指定模型别名。服务不会将 OpenAI 密钥传给本地模型。
- **OpenAI**。通过服务端环境变量设置 `RESEARCH_API_KEY`，可选 `RESEARCH_MODEL`，默认 `gpt-4.1-mini`。模型会收到问题、候选标题和所选片段并产生费用。不要上传密钥或包含机密的材料。

「新建研究」会清空文档并关闭模型、混合检索和收藏召回。「复用设置」会展开沿用的选项，文档需重新添加。调用 HTTP API 时，从 `GET /config` 读取 `model`。自 0.4 起，启用模型的 `POST /jobs` 请求需要在 JSON 中同时传入 `"model": true` 和 `"expected_model": "local/qwen3-1.7b"`，后者以实际确认过的完整标识为准。配置变化返回 409，不会创建任务或自动改用其他服务。离线请求省略这两个字段即可。

## 可选组件

- **混合检索**。安装 `requirements-semantic.txt`，运行 `python -m scripts.fetch_embeddings artifacts/bge`，设置 `YANJI_EMBEDDINGS=artifacts/bge`。在研究设置里按任务开启。下载脚本固定了模型版本和文件校验值。
- **MCP**。安装 `requirements-mcp.txt`，设置 `YANJI_MCP=1`，审批后的在线搜索通过本地 stdio 子进程执行。也可单独使用 `python -m yanji.mcp_server`，接入者自行负责网络授权。
- **联网**。需要 Linux 和 libseccomp.so.2。检索前展示发往固定数据源的关键词，解析 XML / JSON 的进程不能打开文件或联网。不可用时保留本地模式。
- **数据**。默认 SQLite 文件为 `research.db`，可用 `YANJI_DB` 另行指定。早期版本数据库会保留原表并迁移快照，请先备份。服务仅面向单用户，在本机或有身份验证的私有网关使用。可用 `YANJI_PASSWORD` 设置额外 HTTP Basic 口令，用户名为 `yanji`。远程访问需 HTTPS。

文档和运行记录默认保留在本机库。任务完成或终止后可以点「删除研究」，确认后一起删除当前任务的文档、事件、结果和源自它的收藏。其他任务的既有快照、下载文件、旧版迁移保留表与备份独立存在。此操作只做数据库逻辑删除，不能保证擦除磁盘或已发送到外部服务的数据。

## 测试

```bash
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -t . -v
python -m playwright install chromium
python smoke.py
python -m scripts.drill
```

后端测试采用隔离数据库和可控的模型响应。浏览器测试自动启动本机服务，不需要付费凭证。模型权重、数据库、上传文件和临时截图不入库。

## 设计边界

一次决策与一次工具调用分别保存。SQLite 事务把状态和事件绑定在同一个版本。工作进程会定期续租，失联后可由其他进程接手，过期写入会被拒绝。模型调用前先预留用量，回执丢失则按估算记账。外部请求仍可能因中断而重发，可以用 `python -m scripts.drill` 进行故障演练。

下载 Markdown 可以核对已读摘录与最终归纳请求实际包含的原文。JSON 审计还会重建证据窗口并核对指纹。对自带文档中的部分中文数值问题，程序能识别相邻的适用条件、计量单位与新旧条款。语义支持、时效性和来源独立性仍需读者判断。

## 代码导览

- [HTTP 接口与使用示例](docs/API.md)涵盖创建、暂停、恢复、审批、导出与删除。
- [任务执行器](yanji/runner.py)负责调度与重试，[存储层](yanji/store.py)保存租约和检查点。
- [证据核对](yanji/grounding.py)检查数字和适用条件，导出的记录可运行 `python -m scripts.audit 文件.json` 离线审核。
- [检索评测脚本](scripts/bench.py)可使用自行准备的候选数据进行重排对比。运行 `python -m scripts.bench --help` 查看参数。
