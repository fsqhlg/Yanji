# CityLife 深度调查复核

在 [CityLife f337261](https://github.com/fsqhlg/CityLife/tree/f337261777aa6b3d1961e66b88eaf120d6f4dbd0) 的只读快照上，用本机 Qwen3 4B 对照两类问题。源码位置以链接中的提交为准。片段编号由索引器生成，换解析器后编号可能变化。

## 只有收到 RocketMQ 成功回执才会执行 ack 吗？

**不会限定在成功回执这一种情形。** 这里的 [ack](<https://github.com/fsqhlg/CityLife/blob/f337261777aa6b3d1961e66b88eaf120d6f4dbd0/src/main/java/com/hmdp/task/SeckillOutboxRelay.java#L219-L221>) 调用 Redis Stream 的 `acknowledge`。在正常转发分支，[send](<https://github.com/fsqhlg/CityLife/blob/f337261777aa6b3d1961e66b88eaf120d6f4dbd0/src/main/java/com/hmdp/mq/SeckillMessageProducer.java#L31-L48>) 依赖非空的发送结果和 `SEND_OK` 才返回 true。其他路径可以在跳过发送或发送失败后调用 ack。

从 `SeckillOutboxRelay.processRecord` 进入深度调查，检查失败和提前返回分支。表中各行按程序顺序判断，只有前面的提前返回均未触发时，才继续往下。

| 条件 | 源码中的动作 | 核对位置 |
| --- | --- | --- |
| 消息解析结果为 null | 先调用 moveToDlq，再调用 ack，随后返回 | [173–177](<https://github.com/fsqhlg/CityLife/blob/f337261777aa6b3d1961e66b88eaf120d6f4dbd0/src/main/java/com/hmdp/task/SeckillOutboxRelay.java#L173-L177>) |
| 流水已为 DONE、CANCELED 或 ROLLED_BACK | 跳过本次投递，调用 ack 后返回 | [181–188](<https://github.com/fsqhlg/CityLife/blob/f337261777aa6b3d1961e66b88eaf120d6f4dbd0/src/main/java/com/hmdp/task/SeckillOutboxRelay.java#L181-L188>) |
| send 返回 true | 调用 ack 后返回 | [191–196](<https://github.com/fsqhlg/CityLife/blob/f337261777aa6b3d1961e66b88eaf120d6f4dbd0/src/main/java/com/hmdp/task/SeckillOutboxRelay.java#L191-L196>) |
| send 返回 false 且 deliveryCount 达到 maxRetry | 先在 204 行调用 moveToDlq，再在 205 行调用 ack | [199–206](<https://github.com/fsqhlg/CityLife/blob/f337261777aa6b3d1961e66b88eaf120d6f4dbd0/src/main/java/com/hmdp/task/SeckillOutboxRelay.java#L199-L206>) |
| send 返回 false 且 deliveryCount 小于 maxRetry | 该方法内没有直接调用 ack | [199–208](<https://github.com/fsqhlg/CityLife/blob/f337261777aa6b3d1961e66b88eaf120d6f4dbd0/src/main/java/com/hmdp/task/SeckillOutboxRelay.java#L199-L208>) |

程序按语法树核对了 5 条候选路径，假设中间调用正常返回。若写死信的调用抛出异常，不能据此断定后续确认仍会发生。实际投递、消费、重试和死信落地情况需要运行证据。

## 预扣库存和写入 Redis Stream 分别发生在哪里？

这次未指定起点。首个检索结果指向 `seckill.lua`，完整阅读后可以对照两处操作。

- [第 30 行](<https://github.com/fsqhlg/CityLife/blob/f337261777aa6b3d1961e66b88eaf120d6f4dbd0/src/main/resources/seckill.lua#L30>) 用 `INCRBY KEYS[1] -1` 预扣库存。第 12 行的 GET 只读取库存。
- [第 34–37 行](<https://github.com/fsqhlg/CityLife/blob/f337261777aa6b3d1961e66b88eaf120d6f4dbd0/src/main/resources/seckill.lua#L34-L37>) 用 `XADD` 向 `KEYS[3]` 追加消息。Java 里的 RocketMQ 转发是更下游的步骤。
- **模型原文有一处解释错误。** `XADD` 中的 `*` 要求 Redis 自动生成条目 ID。ID 由毫秒部分和序列号组成。模型将 `*` 直接解释为时间戳，详见 [Redis XADD 文档](https://redis.io/docs/latest/commands/xadd/)。
- 模型正文里的 `L301:30` 和 `L301:34` 混用了前缀。页面中实际可点击的证据属于片段 `S301`，对应文件第 30、34 行。

## 这次验收覆盖了什么

| 已保存的本机记录 | 模型调用 | 模型返回的总 tokens | 报告引用的不同源码行 |
| --- | ---: | ---: | ---: |
| 指定 Java 方法，第一轮后暂停再恢复 | 4 | 5,437 | 10 |
| 从问题检索 Lua 实现 | 4 | 5,991 | 2 |

以上是两次开发期间保存的运行记录。工具选择策略在两次运行间有调整，复跑时步骤和用量可能不同。逐字比对 12 处引用均与快照一致。两道题用于检查定位、控制流和引用，不能推算通用回答准确率。DeepSeek 仅进行了本地请求预览和模拟响应测试。
