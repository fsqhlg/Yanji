# 跨项目源码调查评测

这轮评测检验在 CityLife 上调试过的研迹能否迁移到未参与该轮调试的仓库。基于 Yanji `19d363a`，只新增题库、评测脚本与行摘要支持。跑分后没有根据结果修改检索器、提示词或题目重抽答案。

## 版本和取样

| 公开快照 | 已索引文件 | 跳过候选文件 | 测试集词法命中 | 增强命中 | 增强完整命中 |
| --- | ---: | ---: | ---: | ---: | ---: |
| [fsqhlg/FlowPay](https://github.com/fsqhlg/FlowPay/tree/4ca055a148a519c0f524438d3637cb0c5ea21e7d) | 175 | 1 | 35/42 | 36/42 | 16/20 |
| [yangzongzhuan/RuoYi-Vue](https://github.com/yangzongzhuan/RuoYi-Vue/tree/e7e155063cfd8d6993625835b5bd3910260cc981) | 266 | 0 | 22/46 | 23/46 | 10/20 |
| [macrozheng/mall](https://github.com/macrozheng/mall/tree/dcaa93b3150352e5044708d7211b5bed0af4509f) | 287 | 237 | 30/56 | 35/56 | 11/20 |
| [psf/requests](https://github.com/psf/requests/tree/c184a0aa7339f34552864ca8adcd1b9b5191e9ea) | 36 | 1 | 39/50 | 40/50 | 15/20 |

每个仓库 25 题，前 20 题为测试集，后 5 题留作开发集。测试集前 5 题预选为云端对照。问题、判分要点和行标注由 AI 阅读已索引源码后编写，在本轮运行前固定。没有随机采样、独立人工标注或真实用户流量验证。部分问题带标识符，但所有题目都没有预置起始片段。跳过数只计通过语言、目录等筛选后的候选文件。mall 超过索引容量，结论仅覆盖已索引部分。

两种检索均取前 8 个源码片段。同一片段可覆盖多个目标行，召回率分母是目标行总数。完整命中按题目统计，要求所有目标行都在前 8 段。MRR 按第一个相关片段的排名倒数计算，没命中记零。

- 测试集 80 题。词法检索命中 126/194，完整命中 48/80，MRR 为 0.438。增强检索命中 134/194，完整命中 52/80，MRR 为 0.538。
- 开发集 20 题。两种检索均命中 11/40，完整命中 5/20。两种方法的全部 100 题分别命中 137/234 和 145/234。开发集表现明显偏低，按题序划分可能引入难度差异。
- 20 道云端题的增强检索覆盖 43/67。检索命中只说明片段包含该行，后续截取窗口、行筛选和模型引用还可能丢失证据。

## 同题对照

| 模式 | 生成 | 答全 | 部分 | 有误 | 未作答 | 执行失败 | 调用 | Tokens |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 直接提问 | 20 | 1 | 1 | 6 | 12 | 0 | 20 | 6,216 |
| 单次检索 | 20 | 13 | 3 | 0 | 4 | 0 | 20 | 36,991 |
| 受限 Agent | 17 | 12 | 4 | 1 | 0 | 3 | 62 | 76,794 |
| 完整 Agent | 17 | 12 | 2 | 1 | 2 | 3 | 62 | 82,102 |

四组均使用 `deepseek-flash`，每题每组一次运行。直接提问只给仓库名与问题，保留只依据材料回答的系统指令，因此容易拒答。单次检索把增强检索前 8 段各截取前 1,100 个字符。前两组只输出答案。受限组关闭分支分析、调用追踪、谓词跟踪和配对写入，保留语法分块、检索、只读工具、引用校验和失败恢复。完整组使用正式调查执行器。各 Agent 上限 4 次调用，受限组只用于独立评测进程。两组都启用验证，未单独测量禁用验证的影响。

由同一 AI 对照固定源码和预写要点逐项复核。答全要求覆盖全部核心问题且没有关键实现错误，部分表示有遗漏，有误表示与源码冲突，未作答表示没有确定结论，执行失败表示没有产出报告。该评分针对主要回答，不能替代每个附带断言的独立审计。直接提问和单次检索不要求结构化引用，无法用同一分母比较引用覆盖。样本小且调用预算、输出结构有差异，1 题差距不足以证明稳定优劣。

完整 Agent 读到 45/67 个目标行，最终引用 40/67，答全且引齐 10/20。受限组分别为 47/67、43/67、10/20。读取统计包括失败任务留下的工具记录，未生成报告的题目引用记零。四组总计 164 次请求、202,103 tokens。

| 完整 Agent | 生成 | 答全 | 读到 | 引用 | 答全且引齐 |
| --- | ---: | ---: | ---: | ---: | ---: |
| FlowPay | 4/5 | 3/5 | 11/13 | 8/13 | 3/5 |
| RuoYi-Vue | 4/5 | 3/5 | 12/17 | 10/17 | 2/5 |
| mall | 4/5 | 3/5 | 12/20 | 12/20 | 3/5 |
| Requests | 5/5 | 3/5 | 10/17 | 10/17 | 2/5 |

## 优先排查的失败

1. FlowPay 预算题的工具搜索没有命中关键行。单次检索能找到，值得对比调查工具的候选筛选与单次检索的上下文拼接。
2. FlowPay 的 S4 范围切换题已读到三个目标行，输出仍因字段或引用校验未通过而失败。需要区分格式错误和证据缺失。
3. RuoYi-Vue 的参数查询题漏掉最后的空值返回。Requests 的超时题把基类占位实现当成子类，子类方法还被分在多个片段。下一轮可在开发集验证类归属、长方法续读和返回路径覆盖。
4. mall 的订单题没取得可引用证据。对于大仓库，需要分别记录索引缺失、排名遗漏和工具未读，不能把所有失败归到模型。

## 在本地复跑

安装 `requirements-projects.txt`，从仓库根目录运行。下面的 PowerShell 片段只下载和静态解析公开压缩包，不执行其中的代码。只使用可信的 GitHub 原始归档。版本标识与行摘要用于检测错配，不能证明整个下载包可信。

```powershell
$root = "artifacts/cross-project"
New-Item -ItemType Directory -Force -Path $root | Out-Null
foreach ($name in "flowpay","ruoyi-vue","mall","requests") {
    $suite = Get-Content "docs/investigation-cases.$name.json" -Raw -Encoding utf8 | ConvertFrom-Json
    Invoke-WebRequest "https://codeload.github.com/$($suite.repo)/zip/$($suite.sha)" -OutFile "$root/$($suite.sha).zip"
}
python -m scripts.cross_project --archives $root --out "$root/retrieval.json"
```

### 可选付费实验

请先检查题库、公开快照和发往服务端的范围。以下命令使用服务端环境中的 `DEEPSEEK_API_KEY`，该变量应由密钥管理器注入。每次命令明确授权一个批次，批次内按模型、题目、最大次数和敏感模式检查预览，并逐次确认。**四组全跑最多 200 次付费调用**，包括发送公开源码片段。只在独立进程运行，生产工作台仍逐条人工确认。输出放在本机，勿将数据库和原始响应提交到仓库。

```powershell
python -m scripts.cross_probe --archives $root --out "$root/run" --mode agent --confirm-public-batch
python -m scripts.cross_probe --archives $root --out "$root/run" --mode limited --confirm-public-batch
python -m scripts.cross_probe --archives $root --out "$root/run" --mode rag --confirm-public-batch
python -m scripts.cross_probe --archives $root --out "$root/run" --mode direct --confirm-public-batch
python -m scripts.cross_report $root
```

打开输出目录中的 `index.html`。同一个目录会跳过已有运行，未完成的占位文件会阻止重复计费。新一轮实验请用独立输出目录。离线评测不要求云端调用。

报告默认把新回答标为未复核。复核后可在根输出目录写入 `review.json`，按题号保存 `note` 和 `labels`。每个模式的标签含 `mark` 和 `sha256`，摘要来自本次实际答案的 UTF-8 字节，失败时用错误信息。标记 A、P、X、N、F 分别对应答全、部分、有误、未作答、执行失败。原答变化后旧标签会失效。
