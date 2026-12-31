# 从 HTTP 调用研迹

本地地址为 `http://127.0.0.1:8031`，接口版本可查看 `GET /openapi.json`。请只在本机或有鉴权的私有网络使用。配置 `YANJI_PASSWORD` 后，所有请求都需要 HTTP Basic，用户名是 `yanji`。浏览器写操作要求同源。所有 POST 使用 `application/json` 且需带 Content-Length，上限 350,000 字节。模型密钥只放服务端。

## 走完一次离线研究

先按 [README](../README.md) 启动服务。在仓库根目录、同一虚拟环境下运行下面的 Python 示例。它会创建一个内置笔记任务，不使用模型、不发外部请求。程序不删除运行结果。示例里用同步请求等待任务暂停或完成，长期运行的客户端应采用流式读取。

```python
import os
import secrets

import httpx
from scripts.audit import inspect

password = os.getenv("YANJI_PASSWORD")
auth = ("yanji", password) if password else None
with httpx.Client(
    base_url="http://127.0.0.1:8031", auth=auth, trust_env=False, timeout=30
) as client:
    key = secrets.token_hex(16)
    reply = (
        client.post(
            "/jobs",
            headers={"Idempotency-Key": key},
            json={"topic": "长任务中断后怎样恢复？", "source": "library"},
        )
        .raise_for_status()
        .json()
    )
    job = "/jobs/" + str(reply["id"])
    state = client.get(job).raise_for_status().json()
    for action in ("step", "run"):
        previous = state["version"]
        client.post(
            job + "/control", json={"action": action, "version": previous}
        ).raise_for_status()
        stream = client.get(job + "/events", headers={"Last-Event-ID": str(previous)})
        ids = [
            int(s[4:]) for s in stream.raise_for_status().text.splitlines() if s.startswith("id: ")
        ]
        state = client.get(job).raise_for_status().json()
        assert ids == list(range(previous + 1, state["version"] + 1))
        print(state["status"], state["step"], ids)
    packet = client.get(job + "/export/json").raise_for_status().json()
    assert not inspect(packet)
    print(packet["report"])
```

## 创建时的约定

`POST /jobs` 默认创建一个暂停任务。使用 `?run=true` 连续运行，或 `?run=step` 创建并执行一步。启动方式和任务在同一个事务中保存。响应为 `{"id": 1}` 这样的对象。建议每次新建生成一个独立请求键，只有在重发同一次请求时才沿用它。请求头 `Idempotency-Key` 最长 100 字符。相同键、输入、启动方式和模型将返回原编号，重发单步创建也不会追加执行。输入、启动方式或模型改变，或原任务已删除时返回 409。旧版布尔参数及其请求指纹保留。

创建时使用 `?run=step` 后，不要再发送一次单步控制。响应中断时重发相同的创建请求并读取当前任务，后续若要再执行一步，按最新版本提交控制。原子提交只保证本库的任务和启动意图。工作进程已发出但尚未记账的外部请求仍按[恢复与预算策略](../README.md#设计边界)处理。

|字段|默认值|含义|
|---|---|---|
|`topic`|必填|研究问题，1 至 200 字符|
|`source`|`library`|内置笔记。其他选项为 `notes`、`arxiv`、`wiki`|
|`notes`|空数组|只用于 `notes`。1 至 6 条 `{"title":"标题","text":"正文"}`，正文总计不超过 40,000 字符|
|`skill`|`brief`|证据简报。选择 `compare` 时至少引用两个不同出处|
|`model`|`false`|开启后由指定模型选择工具。云端模型会收到问题、标题、选中片段及执行反馈|
|`token_budget`|`36000`|整数，范围 1 至 36,000。仅模型任务可调低。显式传默认值和省略兼容同一个创建键。更改额度后沿用原键返回 409|
|`expected_model`|`null`|模型模式必填。使用用户确认过的 `GET /config` 返回值 `model`，如 `local/qwen3-1.7b`。服务更换时停止并让使用者重新选择|
|`memory`|`false`|允许在任务创建时授权的收藏范围内召回片段。被移除或过期的内容不能新召回|
|`hybrid`|`false`|使用服务端已配置的本地 BGE 与 BM25 融合检索，适用于内置笔记、上传文档和收藏|

### 核对引用出处

选择 `skill=compare` 后，`GET /jobs/{id}` 和 JSON 导出中的 `source_coverage` 分别记录最低出处数 `required`、已读出处数 `read` 和实际引用数 `cited`。`groups` 每组列出同源的已读编号 `refs` 和其中真正用到的 `cited`。计数依据是证据的 URL，上传文档以正文指纹生成地址。相同正文只改文件名仍算一个出处。交叉核对若有结论，离线审计会根据实际引用重算出处数，即使旧包没有这个字段也会检查。

每次检索最多接收 6 段候选。若同源片段占满名额，执行器会用仍在相关性门槛以内、通过去重的另一出处替换本批末尾的一段。已保存的编号不变。只剩最后一次阅读机会且还差一个出处时，若有其他出处可读，工具参数只允许选择它。整次任务最多读取 5 段，未降低相关性门槛。出处数不能证明各方独立或支持结论。

收藏中的上传文档片段保留原文档地址。即使新任务选择内置资料库，引用这类收藏的模型提议仍会按用户文档的规则核对字段、单位和限定条件。检查仅使用已保存的片段与当时的可见窗口，不再打开源任务或自动补入未收藏的私有段落。

### 核对任务预算

创建后预算随任务保存，暂停、刷新和重启均沿用原值。自定义额度写入任务、创建事件和导出的 JSON，缺省时按 36,000 处理。已计用量为 `usage.input + usage.output + usage.estimated`。每轮发送前用 `context.bytes + GET /config 返回的 reservation_base` 预留。余额不足时，`limit` 事件记录本轮所需的 `required_tokens`，没有本轮 `usage`，也不扣减或发送。

只有一个有效的非零输入或输出分项时，事件用 `reported_minimum` 标出已知下界。按预留、下界与有效的 `reported_total` 中的最大值估算，若总数低于下界则停止并报错。两项完整时按分项计量，总数若与分项和冲突则保守记账并报错。用 `python -m scripts.audit 文件.json` 核对事件、预算与用量。发送后收到的实际用量可能超限，应用无法撤回该次调用。

## 控制、订阅与审批

- `GET /jobs` 返回最近 50 条摘要。下一页传 `?before=上一页最后的编号`。详情 `GET /jobs/{id}` 返回状态、版本、事件、候选元数据和已读证据。完整上传文档不会出现在列表中。
- `POST /jobs/{id}/control` 传 `{"action":"step","version":1}`。可用动作为 `step`、`run`、`pause`、`cancel`、`approve`、`renew`、`deny`。暂停会等本轮完成。取消不会撤回已经交给服务商的请求。若客户端在响应回来前掉线，先读取当前版本。
- `GET /jobs/{id}/events` 是 SSE 流。事件 ID 是顺序版本号。用 `after` 查询参数或 `Last-Event-ID` 请求头恢复，两者并存时取较大值。等待审批、暂停、结束及失败的任务在补齐后断流。发送恢复命令后重新订阅。
- 状态为 `waiting` 时先展示固定来源、`pending.args.query` 和 `pending.expires`。用响应头 `Yanji-Approval-TTL-Ms` 显示剩余时间，最终有效性由服务端判断。审批、刷新和拒绝都须提交本次 `version` 与 `pending.challenge`。只有 `approve` 能授权本次只读请求及有限重试。过期的 `approve` 仅换发凭证。
- 刷新审批用 `renew`。即使服务端认为原凭证仍在有效期内，也只换发一次性凭证，保持 `waiting`。返回后必须重新核对，禁止自动补发 `approve`。其他页面持有的旧凭证或版本会得到 409。
- `GET /jobs/{id}/evidence/D1` 可检查原文和片段。已完成任务可 `POST /jobs/{id}/review`，示例为 `{"version":11,"index":0,"verdict":"partial"}`，索引从 0 开始。支持 `supported`、`partial`、`unsupported` 和 `clear`。
- `GET /jobs/{id}/export/json` 或 `/export/md` 只导出已完成的任务。JSON 内含问题、已读文档快照、用量和事件，分享前检查敏感信息。归档示例可用 `GET /examples/restore` 读取，与实时任务隔离。
- `GET /jobs/{id}/changes/{previous}?version=当前版本` 在同一数据库快照中读取两份已完成的研究。较早的编号必须小于当前编号，问题和来源类型必须完全相同。返回两版结论和已读引用，`same` 代表文字和引用均相同，`relinked` 代表原句仍在但引用有变，`only` 代表文字只出现在一版。位置或内容校验失败时返回 409。此接口不新增任务，不继承历史核对标记，也不调用外部服务。
- `GET /memory` 列出可用收藏。`POST /jobs/{id}/memory/D1` 发送 `{}` 保存一条已读摘录。`DELETE /memory/{entry}` 移除指定收藏。确认后可用 `DELETE /jobs/{id}?version=当前版本` 清理已完成或已取消的任务，范围见[保留策略](../README.md#可选组件)。

## 异常处理

|HTTP 状态|处理方式|
|---|---|
|401、403|核对服务端凭证和请求来源|
|404|核对任务编号、证据是否已读或任务是否已删除|
|409|重新获取任务与配置，确认版本、状态、授权和请求键。不要给不确定的计费请求换键重试|
|413、415、422|检查长度、Content-Type、字段和文档上限|
|503|核对模型、BGE 文件和联网解析沙箱是否可用。避免未经许可切换后端|

HTTP 201 只表示任务创建成功。后续工具异常会通过状态和事件暴露。若任务进入 `failed`，读取 `error`、最后一个事件和剩余预算，处理问题后再以当前版本恢复。
