"""虛擬點位：用公式把點位加加減減，當成一個迴路來看。不另外存讀值，每次由來源算出來，來源修正過就跟著變。"""
from __future__ import annotations

import json
import math
import secrets
import threading
import time
from dataclasses import dataclass, field

from .alerts import Rule
from .config import Circuit
from .quantities import ELECTRIC, QUANTITIES

METER = ("power_kw", "reactive_kvar", "energy_kwh")         # 可以直接相加減的量
MAX_TERMS = 200
MAX_VIRTUAL = 200


@dataclass(frozen=True)
class Formula:
    """分子除以分母；沒有分母就是單純加減。{點位: 倍數}"""
    num: dict[str, float]
    den: dict[str, float] = field(default_factory=dict)
    fine: int = 60                      # 一格至少幾秒，來源才都讀得到

    @property
    def pids(self) -> list[str]:
        return list(dict.fromkeys([*self.num, *self.den]))

    def value(self, v: dict[str, float]) -> float | None:
        """缺任何一個來源就不算，免得把少掉的部分當成用電。"""
        if any(p not in v for p in self.pids):
            return None
        a = sum(k * v[p] for p, k in self.num.items())
        if not self.den:
            return a
        b = sum(k * v[p] for p, k in self.den.items())
        return a / b if abs(b) > 1e-9 else None


@dataclass
class VirtualCircuit(Circuit):
    formulas: dict[str, Formula] = field(default_factory=dict)
    text: str = ""
    alert: Rule | None = None


class NameTaken(ValueError):
    """還原虛擬點位時名稱已被別人使用，請使用者改新名稱。"""


class Virtuals:
    """虛擬點位的設定，存在資料庫裡，改了馬上生效。"""

    def __init__(self, q, trash=None):
        self.q, self.site, self.store, self.trash, self.lock = q, q.site, q.store, trash, threading.RLock()
        self.real = {c.id: c for c in self.site.circuits}
        self.broken: dict[str, str] = {}
        self.reload()

    # ---------------------------------------------------------------- 檢查與組合
    def build(self, id: str, d: dict) -> VirtualCircuit:
        name = str(d.get("name") or "").strip()[:60]
        if not name:
            raise ValueError("請填名稱")
        kind, terms, den = d.get("kind"), d.get("terms") or [], d.get("den") or []
        if kind not in ("meter", "value"):
            raise ValueError("沒有這種虛擬點位")
        if not terms or len(terms) + len(den) > MAX_TERMS:
            raise ValueError(f"請選 1 到 {MAX_TERMS} 個來源")
        if kind == "meter":
            if den:
                raise ValueError("電表加減不能有分母")
            cs = [self._circuit(t) for t in terms]
            ks = [_factor(t) for t in terms]
            qs = [k for k in METER if all(k in c.points for c in cs)]
            if "power_kw" not in qs and "energy_kwh" not in qs:
                raise ValueError("選到的迴路沒有共同的功率或電能點位，不能加減")
            fs = {k: self._formula([(f"{c.id}:{k}", f) for c, f in zip(cs, ks)], []) for k in qs}
            text = _text([(c.name, f) for c, f in zip(cs, ks)])
        else:
            k = d.get("quantity")
            if k not in QUANTITIES or QUANTITIES[k].counter:
                raise ValueError("請選計算結果是哪一種量測")
            a, b = [(self._pid(t), _factor(t)) for t in terms], [(self._pid(t), _factor(t)) for t in den]
            fs = {k: self._formula(a, b)}
            text = _text([(self._name(p), f) for p, f in a]) if not b else f"（{_text([(self._name(p), f) for p, f in a])}）÷（{_text([(self._name(p), f) for p, f in b])}）"
        return VirtualCircuit(id, name, "虛擬點位", "", "virtual", {x: None for x in fs}, None, formulas=fs, text=text, alert=_alert(d.get("alert"), id, name, "power_kw" if kind == "meter" else k, fs))

    def _circuit(self, t: dict) -> Circuit:
        c = self.real.get(str(t.get("id")))
        if c is None:
            raise ValueError(f"找不到迴路「{t.get('id')}」，可能已從設定檔移除")
        return c

    def _pid(self, t: dict) -> str:
        c, k = self._circuit(t), str(t.get("quantity"))
        if k not in c.points:
            raise ValueError(f"「{c.name}」沒有這個量測項目")
        if QUANTITIES[k].counter:
            raise ValueError("累積電能請用「電表加減」" if k in ELECTRIC else f"「{QUANTITIES[k].name}」是一直往上加的讀數，不能用在點位計算")
        return f"{c.id}:{k}"

    def _name(self, pid: str) -> str:
        cid, k = pid.rsplit(":", 1)
        return self.real[cid].point_name(k)

    def _formula(self, num, den) -> Formula:
        def merge(xs):
            out: dict[str, float] = {}
            for p, f in xs:
                if p in out:
                    raise ValueError("同一個來源選了兩次")
                out[p] = f
            return out
        a, b = merge(num), merge(den)
        slow = max(self.q._interval(*p.rsplit(":", 1)) for p in [*a, *b])
        return Formula(a, b, max(60, math.ceil(2 * slow)))

    # ---------------------------------------------------------------- 存取
    def rows(self) -> list[dict]:
        c = self.store.reader()
        try:
            return [{"id": i, "name": n, **json.loads(s), "note": note, "who": who, "made": made}
                    for i, n, s, note, who, made in c.execute("select id, name, spec, note, who, made from virtual order by name")]
        finally:
            c.close()

    def reload(self) -> None:
        with self.lock:
            good: dict[str, VirtualCircuit] = {}
            self.broken = {}
            for r in self.rows():
                try:
                    good[r["id"]] = self.build(r["id"], r)
                except (ValueError, TypeError, KeyError, AttributeError) as e:      # 來源迴路被移除：先停用，不影響其他
                    self.broken[r["id"]] = str(e)
            self.q.set_virtual(good)

    def list(self) -> list[dict]:
        by = self.q.by
        return [r | {"text": by[r["id"]].text if r["id"] in by else "", "error": self.broken.get(r["id"]), "quantities": list(by[r["id"]].points) if r["id"] in by else []} for r in self.rows()]

    def save(self, d: dict, who: str) -> dict:
        with self.lock:
            old, i = {r["id"] for r in self.rows()}, d.get("id") or None
            if i and i not in old:
                raise ValueError("找不到這個虛擬點位，可能已經刪除")
            if not i and len(old) >= MAX_VIRTUAL:
                raise ValueError(f"虛擬點位最多 {MAX_VIRTUAL} 個")
            trashed = self.trash.item_ids("virtual") if self.trash is not None else set()
            while not i:
                x = "v-" + secrets.token_hex(4)
                i = x if x not in old and x not in self.real and x not in trashed else None
            c = self.build(i, d)
            if any(r["name"] == c.name and r["id"] != i for r in self.rows()) or any(x.name == c.name for x in self.real.values()):
                raise ValueError(f"已經有「{c.name}」，請換一個名稱")
            keep = {"kind": d["kind"], "terms": [_term(t, d["kind"]) for t in d["terms"]], **({"quantity": d["quantity"], "den": [_term(t, "value") for t in d.get("den") or []]} if d["kind"] == "value" else {}),
                    **({"alert": {"above": c.alert.above, "below": c.alert.below, "for_min": c.alert.for_s / 60}} if c.alert else {})}
            with self.store.lock:
                self.store.db.execute("insert or replace into virtual(id, name, spec, note, who, made) values(?,?,?,?,?,?)",
                                      (i, c.name, json.dumps(keep, ensure_ascii=False), str(d.get("note") or "").strip()[:200], who, int(time.time())))
                self.store.db.commit()
            self.reload()
        return {"id": i, "text": c.text}

    def remove(self, i: str, who: str = "") -> None:
        with self.lock:
            row = next((r for r in self.rows() if r["id"] == i), None)
            if row is None:
                raise ValueError("找不到這個虛擬點位，可能已經刪除")
            if self.trash is not None:
                self.trash.put("virtual", row["id"], row["name"], row, who)
            with self.store.lock:
                n = self.store.db.execute("delete from virtual where id=?", (i,)).rowcount
                self.store.db.commit()
            if not n:
                raise ValueError("找不到這個虛擬點位，可能已經刪除")
            self.reload()

    def restore(self, trash_id: int, who: str = "", new_name: str | None = None) -> dict:
        if self.trash is None:
            raise ValueError("找不到回收桶")
        with self.lock:
            row = self.trash.get(trash_id, "virtual")
            if row is None:
                raise ValueError("回收桶裡找不到這個虛擬點位，可能已經還原或過期")
            p = dict(row["payload"])
            vid = p["id"]
            existing = self.rows()
            if any(r["id"] == vid for r in existing):
                self.trash.pop(trash_id)
                return {"id": vid, "name": p["name"], "already": True, "message": f"「{p['name']}」還在，已移除回收桶裡多餘的紀錄"}
            if len(existing) >= MAX_VIRTUAL:
                raise ValueError(f"虛擬點位已經達到上限（{MAX_VIRTUAL} 個），請先刪除一個再還原")
            if new_name is not None:
                p["name"] = new_name.strip()[:60]
            c = self.build(vid, p)
            if any(r["name"] == c.name for r in existing) or any(x.name == c.name for x in self.real.values()):
                raise NameTaken(f"已經有「{c.name}」，請輸入新名稱再還原")
            keep = {"kind": p["kind"], "terms": [_term(t, p["kind"]) for t in p["terms"]],
                    **({"quantity": p["quantity"], "den": [_term(t, "value") for t in p.get("den") or []]} if p["kind"] == "value" else {}),
                    **({"alert": {"above": c.alert.above, "below": c.alert.below, "for_min": c.alert.for_s / 60}} if c.alert else {})}
            with self.store.lock:
                self.store.db.execute("insert into virtual(id, name, spec, note, who, made) values(?,?,?,?,?,?)",
                                      (vid, c.name, json.dumps(keep, ensure_ascii=False), str(p.get("note") or "").strip()[:200], who or p.get("who", ""), int(time.time())))
                self.store.db.commit()
            self.trash.pop(trash_id)
            self.reload()
            return {"id": vid, "name": c.name, "text": c.text, "already": False}

    def preview(self, d: dict) -> dict:
        """還沒儲存前先算算看：現在的值、最近一天的用電量。"""
        c = self.build("preview", d)
        live, out, now = self.q.live(), [], int(time.time())
        for k, f in c.formulas.items():
            m = QUANTITIES[k]
            if not m.counter:
                out.append({"name": m.name, "unit": m.unit, "digits": max(m.digits, 1), "value": f.value({p: live[p]["v"] for p in f.pids if p in live and not live[p]["stale"]})})
        if "energy_kwh" in c.formulas:
            f = c.formulas["energy_kwh"]
            out.append({"name": "最近 24 小時用電量", "unit": "kWh", "digits": 1, "value": f.value(self.store.energy(f.pids, now - 86400, now + 1))})
        return {"text": c.text, "values": out}


def _alert(a: dict | None, id: str, name: str, quantity: str, formulas) -> Rule | None:
    """上下限告警。電表加減看功率，點位計算看算出來的值。"""
    if not a or a.get("above") is None and a.get("below") is None:
        return None
    if quantity not in formulas:
        raise ValueError("選到的迴路沒有共同的功率點位，不能設告警")
    hi, lo, m = (None if a.get(k) is None else float(a[k]) for k in ("above", "below", "for_min"))
    m = 10 if m is None else m
    if any(x is not None and not math.isfinite(x) for x in (hi, lo)) or not 1 <= m <= 1440:
        raise ValueError("告警的上下限要是數字，持續時間要在 1 到 1440 分鐘之間")
    if hi is not None and lo is not None and hi <= lo:
        raise ValueError("告警的上限要大於下限")
    return Rule(f"{id}:{quantity}", name, hi, lo, m * 60)


def _factor(t: dict) -> float:
    k = float(t.get("k", 1))
    if not math.isfinite(k) or k == 0 or abs(k) > 1e6:
        raise ValueError("倍數不能是 0，也不能太大")
    return k


def _term(t: dict, kind: str) -> dict:
    return {"id": t["id"], "k": _factor(t), **({"quantity": t["quantity"]} if kind == "value" else {})}


def _text(terms: list[tuple[str, float]]) -> str:
    out = ""
    for name, k in terms:
        out += ("－" if k < 0 else "＋" if out else "") + name + ("" if abs(k) == 1 else f"×{abs(k):g}")
    return out
