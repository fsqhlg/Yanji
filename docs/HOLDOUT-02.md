# 四仓源码调查盲测

[逐题数据](holdout-02.json) · [离线统计脚本](../scripts/holdout_report.py) · [混合检索的工作流程](HYBRID-SEARCH.md)

同样的 24 道题，旧版完整答对 **8 道**，合并版答对 **19 道**。12 道仅合并版答对，1 道仅旧版答对，7 道都答对，4 道都没答全。纯中文题的收益最大，带标识符的问题出现一次退步。

后续针对这 5 题的修复和三轮复测见[四仓稳定性回归](STABILITY-03.md)。下文保留修复前的单轮结果。

## 固定版本与判分

- 比较 [旧版 60defa6](https://github.com/fsqhlg/Yanji/commit/60defa6c66bd1c30907a5317cf16eac195103c04) 和 [合并版 91d40d6](https://github.com/fsqhlg/Yanji/commit/91d40d6061e2f3e982cf60779d81d9b73b491ede)。两版均启用 `adaptive`，使用 `deepseek-flash`，不提供起始片段。每题每版只运行一次，含内部纠偏最多 4 次请求，未在看到答案后重跑。
- 这 4 个仓库事先选定，未参与本轮开发。合并版运行测试并冻结后，直接阅读固定快照，按每个仓库 4 道纯中文题、2 道带标识符题编写问题、评分要点和 89 处行号。检索前锁定题集，只向系统提供问题和被测快照。
- 共得到 48 份最终回答。逐题随机打乱两版回答的左右位置，隐藏模式后由编题的同一 AI 按要点评分，锁定后再恢复版本。回答风格可能透露组别。没有独立人工裁判，也无法排除基础模型接触过公开源码。
- 每道题都能通过静态源码回答。只有完整正确得到 1 分，部分正确、明显错误、未能判断和失败均计 0 分。引用覆盖按文件路径和行号精确比对，允许答案用等价证据得分。即使引用能定位，推论也可能错误。

## 每个仓库的表现

| 固定提交 | 旧版答对 | 合并版答对 | 旧版引用覆盖 | 合并版引用覆盖 |
| --- | ---: | ---: | ---: | ---: |
| [Gson · e44a74a](https://github.com/google/gson/tree/e44a74aa314719656369f5f6773fe0d358f8a8cd) | 2/6 | 5/6 | 8/18 | 17/18 |
| [Click · fb0a8e1](https://github.com/pallets/click/tree/fb0a8e1a6283e5267478120a6cc0a01909fff3b0) | 1/6 | 4/6 | 9/25 | 23/25 |
| [Axios · e9c14fc](https://github.com/axios/axios/tree/e9c14fc86c19d0ae803f6b4f0cb318e6c94b1787) | 2/6 | 5/6 | 7/23 | 21/23 |
| [Immer · 06364d1](https://github.com/immerjs/immer/tree/06364d1444eb72619418154391762dc589c65890) | 3/6 | 5/6 | 10/23 | 18/23 |

| 指标 | 旧版 | 合并版 |
| --- | ---: | ---: |
| 完整正确 | 8/24（33.3%） | 19/24（79.2%） |
| 纯中文完整正确 | 1/16 | 13/16 |
| 带标识符完整正确 | 7/8 | 6/8 |
| 部分正确 / 实质错误 / 未能判断 | 2 / 4 / 10 | 2 / 2 / 1 |
| 报告引用命中参考行 | 34/89 | 79/89 |
| 纯中文题引用命中参考行 | 6/60 | 53/60 |
| 模型请求 | 48 | 60 |
| 输入与输出合计 Token | 64,678 | 90,934 |
| 平均每题耗时 | 3.70 秒 | 4.70 秒 |

两版共 108 次请求，155,612 Token。耗时不含下载、建索引，受并发和网络影响。合并版 16 道纯中文题均启用了本地 BGE 重排。两版之间还更改了查询改写、选段、引文校验和调用控制等逻辑，无法单独估计 BGE 的贡献。两种提问方式的内容也不同，不能把组间差异视为给同一问题加上函数名的效果。

## 复盘 5 道未答全的题

| 编号 | 问题 | 复核结论 |
| --- | --- | --- |
| H01 | Gson 数组作为字符串取值 | 只找到元素个数检查，漏读了 [单元素继续取字符串](https://github.com/google/gson/blob/e44a74aa314719656369f5f6773fe0d358f8a8cd/gson/src/main/java/com/google/gson/JsonArray.java#L266) 的委托。 |
| H10 | Click 主动退出 | 顺序答对，选行时没有保留[签名中的默认退出码 0](https://github.com/pallets/click/blob/fb0a8e1a6283e5267478120a6cc0a01909fff3b0/src/click/core.py#L834)。 |
| H11 | Click 查询默认值 | 两版都看到了辅助函数调用，却漏掉了 [UNSET 的检查](https://github.com/pallets/click/blob/fb0a8e1a6283e5267478120a6cc0a01909fff3b0/src/click/core.py#L787)，误答为原值返回。 |
| H17 | Axios 的取消检查顺序 | 唯一退步题。检索命中了函数，最终材料漏掉[请求转换前的检查](https://github.com/axios/axios/blob/e9c14fc86c19d0ae803f6b4f0cb318e6c94b1787/lib/core/dispatchRequest.js#L73)和[响应转换前的检查](https://github.com/axios/axios/blob/e9c14fc86c19d0ae803f6b4f0cb318e6c94b1787/lib/core/dispatchRequest.js#L103)，模型仍判为证据充分。 |
| H19 | Immer 修改函数抛错后的清理 | 读到清理函数，没找到 [produce 中的 finally 分支](https://github.com/immerjs/immer/blob/06364d1444eb72619418154391762dc589c65890/src/core/immerClass.ts#L108-L115)，合并版停止推断。 |

H15 有一处提问歧义。“没提供校验函数”可能指用户没传配置，也可能指执行时函数缺失。预设要点按 [settle 执行时的分支](https://github.com/axios/axios/blob/e9c14fc86c19d0ae803f6b4f0cb318e6c94b1787/lib/core/settle.js#L16-L21) 判定。保留原判分，若剔除该题，旧版为 8/23，合并版为 18/23。

## 如何核对

在仓库根目录使用 Python 3.12 运行以下命令。只需标准库，离线统计不产生 API 费用。

```bash
python -m scripts.holdout_report
python -m unittest tests.test_holdout_report
```

数据文件中的 `targets` 是预设源码位置，`cited` 是本题实际引用命中的目标序号，从 1 开始。每版分别记录请求数、总 Token 和秒数。评分用 A 表示完整正确，P 表示部分正确，X 表示实质错误，N 表示未能判断，F 表示没有最终回答。

公开数据仅用于重算已记录的指标，原始回答、工具日志、请求和数据库保留在本地。原始题集和评分的 SHA-256 用于识别实验批次。公开文件去除了原始引文并调整排版，摘要与原件不同。要重新运行真实模型，需分别检出两个固定版本、按上述提交准备快照、在本机配置模型和密钥，使用各版本 `scripts.cross_probe.investigate`。再次运行的模型输出可能不同。题集已公开，后续开发应将它用于回归，另选留出项目检验泛化。
