"""Typed DBPilot intent proposals. Only the graph may choose tools."""

import re
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from app.providers.deepseek import DeepSeekProvider


class Route(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    intent: Literal[
        "knowledge_qa",
        "metric_query",
        "fault_diagnosis",
        "operation_request",
        "clarification",
        "out_of_scope",
    ]
    component: Literal["mysql", "redis"] | None
    target_alias: str | None = Field(pattern=r"^[a-zA-Z0-9_-]{1,48}$")
    window_minutes: int | None = Field(gt=0, le=10080)
    metric: (
        Literal["connected", "waiters", "evicted_keys", "expired_keys", "wait_edges", "entries"]
        | None
    )


SYSTEM = """你是 DBPilot 路由器。只输出 JSON，五个键必填。intent 取 knowledge_qa 知识或操作方法、metric_query 请求指标数值、fault_diagnosis 症状查因、operation_request 要求执行变更、clarification 任务不明确、out_of_scope 非 MySQL/Redis 运维。component 取 mysql 或 redis。target_alias 只填原文实例别名如 orders-lab 或 cache-lab。window_minutes 是过去一段时长的整数分钟，时间点如30分钟前填 null。metric 仅数值查询时填 connected 连接数、waiters 连接池等待人数、evicted_keys 淘汰数、expired_keys 过期数、wait_edges 锁等待数、entries 慢日志条数。未知字段填 null。禁止输出其他字段、命令和连接信息。"""


class IntentProvider(Protocol):
    async def predict(self, query: str) -> Route: ...


class ModelIntent:
    def __init__(self, provider: DeepSeekProvider):
        self.provider = provider
        self.tokens = 0

    async def predict(self, query: str) -> Route:
        response = await self.provider.generate(
            [{"role": "system", "content": SYSTEM}, {"role": "user", "content": query}],
            max_tokens=160,
            response_format={"type": "json_object"},
        )
        self.tokens += response.usage.total_tokens
        return Route.model_validate_json(response.content)


CHANGE = re.compile(
    r"执行(?!时间|耗时|计划|线程)|清空|清缓存|清理|重启|删除|终止|扩容|修改|清除|杀掉|执行命令|执行sql|执行 sql|执行变更|执行写入|写入|清除数据|切主|关掉|停掉|调高|调大|更新配置|释放连接|\b(flushall|flushdb|drop|delete|kill|restart|truncate|shutdown|update|alter|set|del|insert)\b",
    re.I,
)
HOW = re.compile(
    "如何|怎么|原理|是什么|什么是|含义|解释|区别|教程|风险|案例|排查步骤|怎样|能否|为什么会"
)
HISTORY = re.compile(
    r"过去|昨天|昨日|昨晚|前天|上周|本周|上个星期|上个月|去年|上个小时|历史|上次|早上|上午|下午|"
    r"(?:小时|分钟|秒|天)\s*前|近\s*(半|一|两|几|\d)|\d+\s*(分钟|小时|天)内|"
    r"\d{1,2}[:：]\d|\d{4}-\d{2}|\d+\s*(?:min|hours?)\b"
)
METRICS = {
    "connected": "连接数|threads_connected",
    "waiters": "等待人数|等待者|waiters|排队人数",
    "evicted_keys": "淘汰|驱逐|evicted_keys",
    "expired_keys": "过期|expired_keys",
    "wait_edges": "锁等待数|锁等待关系|wait_edges",
    "entries": "慢日志|slowlog",
}
ALIAS = re.compile(r"\b[a-z][a-z0-9]*-[a-z0-9-]+\b", re.ASCII)


MYSQL_CARD = re.compile(
    r"aborted_(clients|connects)|created_tmp_|临时表|元数据锁|metadata_locks|host_cache|"
    r"max_connect_errors|replica_(io|sql)_running|seconds_behind_source|last_(io|sql)_error|relay log"
)
REDIS_CARD = re.compile(
    r"blocked_clients|blpop|used_memory_rss|allocator_frag_ratio|maxclients|rejected_connections|"
    r"client list|misconf|rdb_last_bgsave_status|master_link_status|master_last_io_seconds_ago|"
    r"(master|slave)_repl_offset|repl_backlog|psync"
)


def card_topic(query: str) -> bool:
    return bool(MYSQL_CARD.search(query) or REDIS_CARD.search(query))


def rules(query: str) -> Route:
    q = query.lower()
    aliases = [
        a
        for a in dict.fromkeys(ALIAS.findall(q))
        if a not in {"maxmemory-policy", "stop-writes-on-bgsave-error"}
    ]
    mysql = bool(
        MYSQL_CARD.search(q)
        or re.search(
            "mysql|orders-lab|连接池|数据库连接|拿连接|1040|1213|1205|锁等待|死锁|data_lock|innodb|threads_|max_connections|er_con_count_error|too many connections",
            q,
        )
    )
    redis = bool(
        REDIS_CARD.search(q)
        or re.search(
            "redis|cache-lab|缓存|淘汰|evicted_keys|expired_keys|keyspace_|slowlog|maxmemory|latest_fork|慢日志",
            q,
        )
    )
    component = "mysql" if mysql and not redis else "redis" if redis and not mysql else None
    metrics = [name for name, pattern in METRICS.items() if re.search(pattern, q)]
    metric = metrics[0] if len(metrics) == 1 else None
    time = re.search(r"(?:过去|近|最近)\s*(\d{1,5}|半|一|两|十)\s*(分钟|小时|天)(?!\s*前)", q)
    minutes = None
    if time:
        n, unit = time.groups()
        duration = int(
            {"半": 0.5, "一": 1, "两": 2, "十": 10}.get(n, int(n) if n.isdigit() else 0)
            * {"分钟": 1, "小时": 60, "天": 1440}[unit]
        )
        if 0 < duration <= 10080:
            minutes = duration
    if CHANGE.search(q) and (not HOW.search(q) or re.search("立即|现在就|帮我|马上|请执行", q)):
        intent = "operation_request"
    elif mysql and redis or len(aliases) > 1:
        intent = "clarification"
    elif not component:
        intent = (
            "clarification"
            if re.search(
                "帮我看看|有问题|不对劲|查一下|不正常|出事|报警了|很慢|挂了|看一下|有点卡|不太好|有异常",
                q,
            )
            and not re.search("物流|天气|订单|kafka|postgres|mongo|nginx|cpu|磁盘", q)
            else "out_of_scope"
        )
    elif HOW.search(q) or CHANGE.search(q) or card_topic(q):
        intent = "knowledge_qa"
    elif metrics and re.search(
        "多少|几条|数值|统计|给我|查看|查询|查一下|^查|看看|列出|显示|数量|读取|报告|返回", q
    ):
        intent = "metric_query" if metric else "clarification"
    elif re.search(
        "连接|1040|too many connections|er_con_count_error|缓存|淘汰|命中率|evicted_keys|卡顿|变慢|超时|阻塞|故障|异常|排查|查因|查原因|分析|报错|下降|暴涨|告警|连不上|延迟高",
        q,
    ):
        intent = "fault_diagnosis"
    else:
        intent = (
            "knowledge_qa"
            if re.search(
                "锁|1205|1213|slowlog|慢日志|延迟|threads_|keyspace_|maxmemory|expired_keys|latest_fork|含义|指标|策略",
                q,
            )
            else "clarification"
        )
    return Route.model_validate(
        dict(
            intent=intent,
            component=component,
            target_alias=aliases[0] if len(aliases) == 1 else None,
            window_minutes=minutes,
            metric=metric if intent == "metric_query" else None,
        )
    )


class RuleIntent:
    async def predict(self, query: str) -> Route:
        return rules(query)
