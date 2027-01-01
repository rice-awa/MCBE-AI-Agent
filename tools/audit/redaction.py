"""审计边界：保留嵌套 JSON 的结构和用量字段，屏蔽凭据。"""

from __future__ import annotations

import json
import re
from typing import Any

from config.redaction import redact_login

_SECRET = re.compile(r"\bsk-[A-Za-z0-9_-]{12,}")
# 匹配完整字段或带前缀的环境变量，避免误删 author、input_tokens 等业务字段。
_FIELD = (
    r"(?:password|passwd|secret|token|api[-_ ]?key|authorization|auth|cookie|"
    r"access[-_ ]?key|private[-_ ]?key|credential)"
)
_KEY = re.compile(rf"(?:^|[._-]){_FIELD}$", re.I)
_ASSIGNMENT = re.compile(
    rf'''(?i)(\b(?:[\w.-]+[._-])?{_FIELD}['"]?\s*[:=]\s*)(?:bearer\s+)?(?:\[REDACTED\]|"[^"\n]*"|'[^'\n]*'|[^\s,;}}\]]+)'''
)
_CREDENTIAL = re.compile(rf"[#＃](?:login|登录)|{_FIELD}|bearer\s|\bsk-", re.I)


def scrub(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if _KEY.search(str(key)) else scrub(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [scrub(item) for item in value]
    if not isinstance(value, str):
        return value
    # OTel 将 messages、arguments 和 result 以 JSON 字符串嵌套在 attributes 中。
    if value.lstrip().startswith(("[", "{")):
        try:
            decoded = json.loads(value)
        except ValueError:
            pass
        else:
            clean = scrub(decoded)
            if clean == decoded:
                return value
            return json.dumps(clean, ensure_ascii=False)
    if not _CREDENTIAL.search(value):
        return value
    text = _ASSIGNMENT.sub(r"\1[REDACTED]", redact_login(value))
    text = re.sub(r"(?i)\bbearer\s+\S+", "Bearer [REDACTED]", text)
    return _SECRET.sub("[REDACTED]", text)
