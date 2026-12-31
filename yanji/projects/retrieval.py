"""Explainable Chinese/English source retrieval, separate from model inference."""

import math
import re
from collections import Counter

from yanji.retrieval import terms

from .indexing import words

# Use programming concepts rather than project names or snapshot identifiers.
# Each row contributes a single bounded vote, even for APIs with many synonyms.
VOCAB = [
    (
        r"确认消息|确认回执|待确认|(?<![a-z])x?ack(?![a-z])|消息确认|应答|投递成功|成功回执",
        "ack acknowledge xack",
    ),
    (r"死信|dlq\b|无法投递|投递失败", "dlq deadletter deliverycount maxretry"),
    (
        r"消息投递|发送消息|转发|投递|发送失败|broker",
        "send syncsend publish producer relay sendstatus send_ok",
    ),
    (r"消费端|消费者|消费消息|监听消息|消息消费", "onmessage consumer listener consume"),
    (
        r"待确认|待处理消息|认领|空闲|超时消息|xclaim|pending",
        "pending claim xclaim xpending getelapsedtimesincelastdelivery idle",
    ),
    (r"对账|补偿|未完成|重投|重新投递", "reconcile reconciliation unfinished republish retry"),
    (r"重试|次数上限|失败次数|尝试次数", "retry attempts maxretry bumpretry deliverycount"),
    (r"回滚|回补|退回|归还|恢复库存", "rollback rolledback restore refund return stock incr sadd"),
    (
        r"唯一索引|联合唯一|唯一约束|去重|幂等|一人一单|重复(下单|购买|建单|消费)",
        "unique index sismember sadd duplicate exists",
    ),
    (r"库存|超卖|预扣|预减", "stock inventory incrby decrby"),
    (r"入队|入流|写入队列|写入.{0,10}stream|预扣|原子脚本", "xadd outbox eval script"),
    (r"事务|提交事务|扣减|同一事务|落库|超卖", "transactional transaction commit save insert"),
    (r"流水|账本", "ledger journal hset"),
    (r"抢购|秒杀", "seckill flashsale"),
    (r"券|优惠", "coupon voucher"),
    (r"订单号|订单编号", "orderid nextid"),
    (r"建单|落库|创建订单", "create save insert order"),
    (r"轮询|排队|查询结果|订单结果|建单结果|查询状态", "queuing queue query result status"),
    (r"超时|过期订单|到期|关单", "timeout deadline unpaid close rangebyscore delay"),
    (r"支付|付款", "pay paid unpaid payment"),
    (r"取消|撤销", "cancel canceled cancelled"),
    (
        r"定时|间隔|轮询|扫描|周期",
        "scheduled fixeddelay fixeddelaystring cron interval rangebyscore",
    ),
    (r"有序集合|zset", "opsforzset rangebyscore zrange zadd"),
    (r"限流|滑动窗口|限制频率|频率限制", "ratelimit throttle rate window zremrangebyscore zcard"),
    (r"登录|登入|身份|鉴权|认证|令牌", "login token authentication authorize prehandle"),
    (r"续期|续签|刷新令牌", "refresh expire expiration ttl"),
    (r"拦截|请求头", "interceptor prehandle getheader"),
    (r"签到|连续天数|位图", "sign bitmap bitfield setbit"),
    (r"缓存", "cache cached ttl"),
    (r"击穿|重建|互斥|分布式锁", "mutex lock trylock setifabsent rebuild"),
    (r"逻辑过期|缓存失效|缓存过期", "logical expire expired ttl"),
    (r"穿透|布隆|空值", "bloom bloomfilter passthrough null"),
    (r"附近|距离|地理|经纬度", "geo opsforgeo geosearch radius distance longitude latitude"),
    (r"关注|粉丝", "follow follower fans"),
    (r"点赞|喜欢", "like likes liked"),
    (r"滚动分页|游标|翻页", "offset cursor scroll minscore reverserangebyscore"),
    (r"随机|抖动|雪崩", "random jitter"),
    (
        r"压测|负载测试|并发测试|并发请求|性能测试",
        "requests users submit test benchmark executor workers",
    ),
    (r"加锁|解锁|释放锁", "lock unlock setifabsent"),
    (r"超时|重试|退避", "timeout backoff"),
    (r"上传|下载|导出|导入", "upload download export import"),
    (r"请求入口|路由|接口地址", "mapping route getmapping postmapping requestmapping"),
    (r"异常处理|捕获异常", "catch exception except"),
]
EXPANSIONS = [(re.compile(q, re.I), frozenset(v.split())) for q, v in VOCAB]
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z_0-9.$]*")
NOISE = {
    "代码",
    "哪里",
    "找到",
    "还是",
    "判断",
    "就是",
    "那个",
    "发生",
    "哪个",
    "实现",
    "为什么",
    "请问",
    "时候",
    "这里",
    "成功",
    "失败",
    "如果",
    "使用",
    "情况",
    "为何",
}


def tokenize(text):
    base = terms(text)
    split = words(text)
    if split != text:
        base.extend(terms(split))
        base.extend(x.lower() for x in re.findall(r"[a-zA-Z]\w*_\w+", text, re.ASCII))
    return base


def prepare(src):
    """Build once for this read session. Do not retain a deleted snapshot globally."""
    if hasattr(src, "_field_index"):
        return src._field_index
    rows = {}
    df = Counter()
    for key, part in src.parts.items():
        name = set(tokenize(part["name"]))
        filename = set(tokenize(src.filename(key)))
        body = Counter(tokenize(src.body(key)[:9000]))
        df.update(set(body) | name | filename)
        rows[key] = (name, filename, body)
    n = len(rows)
    avg = sum(v[2].total() for v in rows.values()) / max(n, 1) or 1
    idf = {tok: math.log1p((n - count + 0.5) / (count + 0.5)) for tok, count in df.items()}
    src._field_index = (rows, idf, avg)
    return src._field_index


def ranked(src, query, limit=8):
    query = query.strip()[:1500]
    if not query or limit < 1:
        return []
    rows, idf, avg = prepare(src)
    literal = set(tokenize(query)) - NOISE
    ids = {word.lower().rstrip(".") for word in IDENTIFIER.findall(query)}
    expanded = [tokens for pattern, tokens in EXPANSIONS if pattern.search(query)]
    hits = []
    for key, (name, filename, body) in rows.items():
        chunk = src.parts[key]
        exact = chunk["name"].lower() in ids or src.filename(key).lower() in ids
        norm = 0.48 + 0.52 * body.total() / avg
        vocabulary = name | filename | body.keys()
        matched = vocabulary & literal
        score = 0
        for term in sorted(matched):
            tf = body[term] + 3.0 * (term in name) + 0.6 * (term in filename)
            score += idf[term] * 2.2 * tf / (tf + 1.2 * norm)
        score += 40 * exact
        aliases = []
        for group in expanded:
            useful = vocabulary & group
            if not useful:
                continue

            def weight(t, name=name, body=body):
                return (min(4.3, idf[t]) + 0.8) * (1.4 if t in name else 1 if t in body else 0.35)

            best = sorted(useful, key=lambda t: (-weight(t), t))
            score += 1.32 * weight(best[0]) + 0.6 * sum(weight(t) for t in best[1:3])
            aliases.extend(best[:2])
        if not score:
            continue
        if chunk["fn"] or src.filename(key).endswith((".sql", ".lua")):
            score *= 1.15
        hits.append(
            (
                score,
                key,
                sorted(matched, key=lambda t: (-idf[t], t))[:6],
                list(dict.fromkeys(aliases))[:6],
            )
        )
    hits.sort(key=lambda hit: -hit[0])
    return [dict(ref=key, matched=m, expanded=a) for _, key, m, a in hits[:limit]]


def retrieve(src, query, limit=8):
    return [item["ref"] for item in ranked(src, query, limit)]
