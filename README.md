# 研迹 · Yanji

研迹是一个单用户研究工作台，可以核对文档里的说法，也可以沿着 GitHub 项目的源码追问。每条引用都能打开原文，方便你检查模型遗漏了哪些条件。

| 我想做什么 | 入口 | 准备工作 |
| --- | --- | --- |
| 比较两份文档、查看模型犯过的错误、回放任务 | [研究工作台](http://127.0.0.1:8031/) | 内置示例和本地检索无需 API Key |
| 读懂仓库、核对简历描述、模拟面试、调查代码路径 | [项目研究](http://127.0.0.1:8031/projects) | 安装项目依赖，启动本地代码模型，导入公开仓库 |

## 中文源码调查

[自适应混合检索、回归结果和下一轮云端盲测](docs/HYBRID-SEARCH.md) · 旧题回归完整答对 28/30，纯中文 14/15。四个新仓库的独立盲测尚未执行。

## 从一个实际问题看效果

**CityLife 只有收到 RocketMQ 成功回执后才会确认 Redis Stream 消息吗？**

在 [CityLife 的固定版本](https://github.com/fsqhlg/CityLife/tree/f337261777aa6b3d1961e66b88eaf120d6f4dbd0) 中，`SeckillOutboxRelay.processRecord` 有 5 条候选路径，其中 4 条调用 `ack`。例如，流水已经结束时会跳过发送并确认消息。发送失败且达到重试上限时，也会在转入死信的调用正常返回后确认消息。

只读发送成功的分支，很容易把它误写成唯一条件。[展开逐行复核记录](docs/CITYLIFE-INVESTIGATION.md)可以查看每条分支、源码行号和异常边界。静态分析无法证明某次投递是否成功，排查线上事件还需要日志和运行记录。

## 快速启动

在仓库根目录使用 Python 3.12。下面的命令安装两个工作台所需的依赖。只体验文档研究时，可将 `requirements-projects.txt` 换成 `requirements.txt`。

### Windows · PowerShell

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-projects.txt
.\.venv\Scripts\python.exe -X utf8 -m uvicorn app:app --host 127.0.0.1 --port 8031
```

### Linux

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-projects.txt
python -m uvicorn app:app --host 127.0.0.1 --port 8031
```

打开 [研究工作台](http://127.0.0.1:8031/)。在「运行回放」里选择「数字错配 · 原回答」，点击 D1。原文将 30 天写给了评审记录，模型却拿它回答备份保留期。切换到「对照拦截后」，查看执行器为何拒绝这条结论。

## 用两个文件核对出处

新建研究，选择「我的文档」和「交叉核对」，输入「两馆的夜间巡检分别由谁负责？」。把下表的两段正文分别保存为 UTF-8 文本文件，一起上传。默认本地策略即可演示。

|文件|正文|
|---|---|
|北馆值班手册.md|北馆夜间巡检由值班工程师负责，闭馆后检查供电和温控。|
|南馆值班手册.md|南馆夜间巡检由安保组负责，交班前记录门禁状态。|

「出处核对」列出已读和实际引用的出处数。点 D1 或 D2 查看原文，再用同一文件的两个改名副本重复一次，检查为何少一个出处。不同片段可能来自同一文档，两个地址也可能互相转述。[接口和计数规则](docs/API.md#核对引用出处)说明了自动检查的边界。

## 调查自己的项目

1. 在另一个终端启动支持结构化输出的 llama.cpp 服务。将模型路径换成本机 GGUF 文件。
2. 在启动研迹的终端设置 `YANJI_CODE_MODEL` 为 `local-code`，然后重新运行上面的 uvicorn 命令。PowerShell 使用 `$env:YANJI_CODE_MODEL = "local-code"`，Linux 使用 `export YANJI_CODE_MODEL=local-code`。
3. 打开 [项目研究](http://127.0.0.1:8031/projects)，导入 `https://github.com/fsqhlg/CityLife`。核对快照提交号，再在「深度调查」中输入上面的提问。查看工具返回的文件、行号和分支，逐条核对回答。默认分支更新后可能与示例有差异。

```bash
llama-server -m "model.gguf" --alias local-code --host 127.0.0.1 --port 8032 -c 12288 --parallel 1 --no-webui --jinja
```

**可选的 DeepSeek 调用**只用于已有项目的深度调查。通过服务端环境变量 `DEEPSEEK_API_KEY` 注入密钥。页面会预览将发送的问题、源码片段和工具结果，点击「确认发送本次请求」才会发出这一次请求并可能产生费用。请勿将密钥写进源码、前端配置或提交记录。详见[项目研究指南](docs/PROJECTS.md)。

## 自适应 Agentic RAG

在「项目研究 → 深度调查」中选择自适应模式。检索先保留关键实现，遇到歧义或多路径问题再追加工具。云端仍需逐次确认。

[阅读四项目复测、失败样本与复跑方法](docs/ADAPTIVE-RAG.md)。在下方原有题集上，80 道检索题的目标行召回从 69.1% 提高到 93.3%。20 道 Flash 复测题的核心答全数从 12 提高到 20，Token 消耗从 82,102 降至 32,976。题目已参与迭代，未验证未见项目的准确率。

## 跨项目泛化评测

[查看题集、失败分析与复跑方法](docs/CROSS-PROJECT.md)。在 FlowPay、RuoYi-Vue、mall、Requests 的 100 道固定问题中，80 道用于测试、20 道留作开发。增强检索在测试集命中 134/194 个目标行，词法基线为 126/194。

预选的 20 道测试题另跑了四组 DeepSeek Flash 对照。按源码逐题复核，单次检索答全 13 题，完整 Agent 答全 12 题，其中 10 题引齐目标行。小样本结果尚未显示多步调查稳定优于单次检索。

## CityLife 实测与修复

**DeepSeek Flash 在修复后连续两轮完成 8/8 题，每轮最终报告都引用了 27/27 个目标源码行。** 两轮共 16 个独立任务，其中 4 个触发过恢复。所有调用都计入每题 4 次的上限。

| 同一快照、同一题集 | 生成报告 | 目标行引用 | 模型调用 | Tokens |
| --- | ---: | ---: | ---: | ---: |
| [修复前](https://github.com/fsqhlg/Yanji/commit/ba269393877fb6e0ffc18f8fd2235954897e844b) | 4/8 | 16/27 | 32 | 47,249 |
| 修复后第一轮 | 8/8 | 27/27 | 24 | 37,670 |
| 修复后第二轮 | 8/8 | 27/27 | 23 | 36,268 |

### 哪些问题影响了结果

- **模型输出不完整或包含多条指令。** [DeepSeek 适配器](yanji/projects/deepseek.py)只接受一个完整对象。重复引用先去重，未知行号、超限引用和被截断的输出仍会被拦截。
- **选错工具会耗尽调查预算。** [调查执行器](yanji/projects/investigation_routes.py)丢弃无效指令，优先从当前允许的只读操作中选择替代步骤。预算允许时，提前整理报告，给纠错留一次机会。云端请求仍需逐次预览确认，页面会显示恢复原因和操作。
- **找到一侧更新，漏掉另一侧。** [源码调查](yanji/projects/investigation.py)在候选 Java 方法中查找同文件、同字段、旧值相同而新值不同的更新链。支付和超时关单都要求数据库中的旧状态为 `UNPAID`，两处写入条件都需要引用。
- **引用正确，结论仍可能相反。** 调试时模型引用了布隆过滤器的判断行，却把键缺失解释成了拦截。现在会追踪可识别的布尔常量返回值和调用方的取反条件。对非空 ID，键缺失时 `mightContain` 返回 `true`，调用方跳过拦截，继续执行 `queryWithMutex`。

<details>
<summary>逐题查看引用覆盖和恢复记录</summary>

| 调查问题 | 修复前 | 第一轮 | 第二轮 |
| --- | ---: | ---: | ---: |
| 确认消息的例外路径 | 6/6 | 6/6 | 6/6 |
| Lua 预扣库存与入队 | 未完成 | 2/2 | 2/2 |
| 待确认消息的认领 | 3/3 | 3/3 | 3/3 |
| 支付与超时关单竞争 | 未完成 | 2/2 | 2/2 |
| 登录态续期与清理 | 3/3 | 3/3 | 3/3 |
| 店铺查询与缓存策略 | 未完成 | 3/3 | 3/3 |
| 滑动窗口限流 | 未完成 | 4/4 | 4/4 |
| 秒杀对账与补偿 | 4/4 | 4/4 | 4/4 |

第一轮中，登录态题重新生成了报告，限流题两次改用本地只读工具。第二轮中，Lua 题和限流题各触发一次只读回退。两轮共 5 次恢复，涉及 4 个任务。

另有两轮开发调试未计入最终复测。第一次在第 4 题遇到截断后停止，第二次完成 8 题，引用覆盖 26/27，但出现了上述缓存判断错误。含调试和最终复测，本次修复共调用 85 次，消耗 134,633 tokens。

</details>

### 复核方法与局限

在「项目研究」中核对 [CityLife 快照](https://github.com/fsqhlg/CityLife/tree/f337261777aa6b3d1961e66b88eaf120d6f4dbd0)，按[固定题集](docs/investigation-cases.citylife.json)使用相同问题和起始片段。选择 `deepseek-flash`，设置每题最多 4 次调用，每轮新建任务。在「调查评测」中对照[评分逻辑](yanji/projects/investigation_bench.py)核查每个目标行。

完成表示生成了通过结构校验的报告。引用覆盖按最终报告命中的目标行计数，失败题计零。**引用覆盖率不能代替答案准确率。** 例如，对账题还要检查 `catch` 覆盖的完整范围，查询订单或标记完成时抛出异常也可能增加重试计数。本次复测只覆盖单个项目的固定题集，模型输出可能变化。静态分析不能证明生产运行结果。

### 其他开发评测

| 固定题集 | 观察结果 | 衡量内容 |
| --- | --- | --- |
| [16 道检索题](docs/project-cases.citylife.json) | 前 8 个结果命中的目标从 12/25 提升到 22/25，完整命中的题目从 7/16 提升到 13/16 | 关键代码有没有被找到 |
| [8 道深度调查题](docs/investigation-cases.citylife.json) | 本地 Qwen3 4B 的工具结果覆盖 27/27 个目标，最终引用覆盖 24/27，6/8 题引用齐全 | 找到的证据有没有写入回答 |

以上是开发阶段在单个项目上的记录。题集已收录，个人数据库和历史逐题输出未公开。引用齐全仍可能解释错误，需结合源码复核。

## 文档研究与离线回放

在已激活的虚拟环境中运行 `python -m scripts.replay` 可重放五份固定示例，不会再次调用模型。运行 `python -m scripts.portable` 可生成 `artifacts/yanji-replay.html`，用浏览器离线查看。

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
python -m pip install -r requirements-dev.txt -r requirements-projects.txt
python -m ruff check .
python -m unittest discover -s tests -t . -v
python -m playwright install chromium
python smoke.py
python -m scripts.drill
```

后端测试采用隔离数据库和可控的模型响应。浏览器测试自动启动本机服务，不需要付费凭证。模型权重、数据库、上传文件和临时截图不入库。

缺少历史评测归档时，相关测试会跳过。Linux 沙箱测试需要对应的系统支持。

## 设计边界

一次决策与一次工具调用分别保存。SQLite 事务把状态和事件绑定在同一个版本。工作进程会定期续租，失联后可由其他进程接手，过期写入会被拒绝。模型调用前先预留用量，回执丢失则按估算记账。外部请求仍可能因中断而重发，可以用 `python -m scripts.drill` 进行故障演练。

下载 Markdown 可以核对已读摘录与最终归纳请求实际包含的原文。JSON 审计还会重建证据窗口并核对指纹。对自带文档中的部分中文数值问题，程序能识别相邻的适用条件、计量单位与新旧条款。语义支持、时效性和来源独立性仍需读者判断。

## 代码导览

- [项目研究模块](yanji/projects/)包含源码索引、静态追踪、调查工具与引用验证。
- [HTTP 接口与使用示例](docs/API.md)涵盖创建、暂停、恢复、审批、导出与删除。
- [任务执行器](yanji/runner.py)负责调度与重试，[存储层](yanji/store.py)保存租约和检查点。
- [证据核对](yanji/grounding.py)检查数字和适用条件，导出的记录可运行 `python -m scripts.audit 文件.json` 离线审核。
- [检索评测脚本](scripts/bench.py)可使用自行准备的候选数据进行重排对比。运行 `python -m scripts.bench --help` 查看参数。
