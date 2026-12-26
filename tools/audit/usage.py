"""审计用量：请求计入输入 / 输出，chat span 补充缓存、推理和费用。"""

from __future__ import annotations

import sqlite3
from typing import Any

REASONING_KEY = "gen_ai.usage.details.reasoning_tokens"
CACHE_KEYS = {
    "cache_read_tokens": (
        "gen_ai.usage.cache_read.input_tokens",
        "gen_ai.usage.details.cache_read_tokens",
    ),
    "cache_write_tokens": (
        "gen_ai.usage.cache_creation.input_tokens",
        "gen_ai.usage.details.cache_write_tokens",
    ),
}
COST_KEY = "operation.cost"


def _metric(key: str) -> str:
    # attributes_json 超出审计上限会截断；缺失、截断与显式 0 要区分。
    return f"""CASE WHEN json_valid(attributes_json)
        THEN json_extract(attributes_json, '$."{key}"') END"""


# 表达式索引自动覆盖既有数据以及后续的 span upsert。查询必须使用同一表达式，
# 让 SQLite 直接读取索引值，而不是每次刷新都解析长消息。
_REASONING = _metric(REASONING_KEY)
_COST = _metric(COST_KEY)
# 同一计数可同时出现在标准字段和 details 中，优先标准字段（包括显式 0）。
_CACHE = {
    name: f"COALESCE({_metric(primary)}, {_metric(alias)})"
    for name, (primary, alias) in CACHE_KEYS.items()
}
CHAT_USAGE_INDEX = f"""
CREATE INDEX IF NOT EXISTS idx_chat_usage_v2
    ON spans(trace_id, {_REASONING}, {_COST}, {", ".join(_CACHE.values())}) WHERE operation = 'chat';
"""


def query_usage(
    conn: sqlite3.Connection,
    *,
    start: float | None,
    end: float | None,
    bucket: str,
    offset_minutes: int,
    player: str | None,
    model: str | None,
    default_conversation: str,
) -> dict[str, Any]:
    """在同一读快照中汇总 [start, end) 内的请求。时区偏移以东为正。"""

    params = {
        "start": start,
        "end": end,
        "width": 3600 if bucket == "hour" else 86400,
        "offset": offset_minutes * 60,
        "player": player,
        "model": model,
        "default": default_conversation,
    }
    filtered = """
        WITH filtered AS (
            SELECT trace_id, player, model, input_tokens, output_tokens,
                   COALESCE(NULLIF(conversation, ''), :default) AS conversation,
                   (COALESCE(started_at, created_at) + :offset) / :width AS slot
            FROM requests
            WHERE (:start IS NULL OR COALESCE(started_at, created_at) >= :start)
              AND (:end IS NULL OR COALESCE(started_at, created_at) < :end)
              AND (:player IS NULL OR player = :player)
              AND (:model IS NULL OR model = :model)
        )
    """

    # 先按 trace 折叠多次模型调用，避免重复计算请求输入、输出。
    cache_sums = ", ".join(f"SUM({expr}) AS {name}" for name, expr in _CACHE.items())
    grouped = (
        filtered
        + f"""
        , cache AS (
            SELECT trace_id, {cache_sums}
            FROM spans INDEXED BY idx_chat_usage_v2
            WHERE operation = 'chat'
              AND trace_id IN (SELECT trace_id FROM filtered WHERE trace_id != '')
            GROUP BY trace_id
        )
    """
    )

    def groups(columns: str, clause: str) -> list[dict[str, Any]]:
        sql = f"""
            SELECT {columns}, SUM(input_tokens) AS input_tokens,
                   SUM(output_tokens) AS output_tokens,
                   SUM(cache_read_tokens) AS cache_read_tokens,
                   SUM(cache_write_tokens) AS cache_write_tokens
            FROM filtered LEFT JOIN cache USING (trace_id) {clause}
        """
        return [dict(row) for row in conn.execute(grouped + sql, params)]

    # CAST 向零截断；负时区下 epoch 附近的时间桶也需要向下取整。
    series = groups(
        "(CAST(slot AS INTEGER) - (slot < CAST(slot AS INTEGER))) * :width - :offset AS time",
        "GROUP BY time ORDER BY time",
    )
    ranked = "GROUP BY name ORDER BY SUM(input_tokens + output_tokens) DESC, name"
    players = groups("COALESCE(NULLIF(player, ''), '未知玩家') AS name", ranked)
    models = groups("COALESCE(NULLIF(model, ''), '未知模型') AS name", ranked)
    sessions = groups(
        "player, conversation",
        """WHERE TRIM(player) != '' GROUP BY player, conversation
           ORDER BY SUM(input_tokens + output_tokens) DESC, player, conversation LIMIT 10""",
    )
    # 不把多条 chat 直接 JOIN 到请求总量上，避免按模型调用次数重复统计。
    details = conn.execute(
        filtered
        + f"""
            SELECT SUM({_REASONING}) AS reasoning_tokens, SUM({_COST}) AS cost,
                   {cache_sums}
            FROM spans INDEXED BY idx_chat_usage_v2
            WHERE operation = 'chat'
              AND trace_id IN (SELECT trace_id FROM filtered WHERE trace_id != '')
        """,
        params,
    ).fetchone()
    return {
        "input_tokens": sum(row["input_tokens"] for row in series),
        "output_tokens": sum(row["output_tokens"] for row in series),
        **dict(details),
        "series": series,
        "models": models,
        "players": players,
        "sessions": sessions,
    }
