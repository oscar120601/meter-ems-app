"""從 JSON 內容取值（MQTT、REST API 共用）。"""
from __future__ import annotations

import re

WORDS = {"on": 1.0, "true": 1.0, "off": 0.0, "false": 0.0}
STEP = re.compile(r"\[([^\]=]+)=([^\]]*)\]|[^.\[\]]+")


def number(v) -> float:
    if isinstance(v, str) and v.strip().lower() in WORDS:
        return WORDS[v.strip().lower()]
    return float(v)


def pick(data, path: str):
    """path 用點分隔，數字代表清單的第幾個（從 0 算），[id=M1] 代表清單裡 id 是 M1 的那一個。

    鍵本身含點時，整串先試一次。找不到就丟 KeyError、IndexError、TypeError 或 ValueError。
    """
    if isinstance(data, dict) and path in data:
        return data[path]
    for m in STEP.finditer(path):
        if m[1]:
            data = next((x for x in data if isinstance(x, dict) and str(x.get(m[1])) == m[2]), None)
            if data is None:
                raise KeyError(m[0])
        else:
            data = data[int(m[0])] if isinstance(data, list) else data[m[0]]
    return data


NAMES = ("id", "name", "tag", "key", "code", "sn", "serial")       # 清單裡常用來分辨是哪一台的欄位


def leaves(data, path: str = "", limit: int = 5000):
    """列出內容裡所有數值的 (path, 值)，path 可以直接給 pick 用。"""
    todo = [(path, data)]
    while todo and limit > 0:
        p, x = todo.pop(0)
        if isinstance(x, dict):
            todo[:0] = [(f"{p}.{k}" if p else str(k), v) for k, v in x.items()]
        elif isinstance(x, list):
            key = next((k for k in NAMES if x and all(isinstance(i, dict) and isinstance(i.get(k), (str, int)) and not isinstance(i[k], bool) for i in x)
                        and len({str(i[k]) for i in x}) == len(x)), None)
            todo[:0] = [(f"{p}.{step}" if p else step, v) for i, v in enumerate(x) for step in [f"[{key}={v[key]}]" if key else str(i)]]
        elif x is not None:
            try:
                v = number(x)
                if v == v and abs(v) != float("inf") and (not p or pick(data, p) is x):        # 名稱裡有特殊符號時，path 可能寫不出來
                    limit -= 1
                    yield p, v
            except (ValueError, TypeError, KeyError, IndexError):
                pass
