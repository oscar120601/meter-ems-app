"""REST API 與資料庫共用：一次請求（一個網址或一句查詢）拿回一整份資料，再從裡面取出各個點位。

好幾台設備常常共用同一個網址或同一句查詢，所以同一輪只真的問一次，不會重複打擾對方的系統。
"""
from __future__ import annotations

from dataclasses import dataclass

from .config import Device, Line
from .errors import CommError
from .scheduler import LineWorker


@dataclass
class SourceRead:
    source: str
    regs: list

    @property
    def size(self) -> int:
        return 0

    def covers(self, r) -> bool:
        return source(r) == self.source


def source(r) -> str:
    return getattr(r, "url", None) or r.query


def make_reads(regs, _gap: int = 0) -> list[SourceRead]:
    by: dict[str, list] = {}
    for r in regs:
        by.setdefault(source(r), []).append(r)
    return [SourceRead(s, rs) for s, rs in by.items()]


class SourceWorker(LineWorker):
    make_reads = staticmethod(make_reads)
    probe_s = 60                                    # 問的是伺服器，不是串在同一條線上的電表，可以早點再試

    def __init__(self, line: Line, devices: list[Device], sink, client=None, **kw):
        super().__init__(line, devices, sink, client, **kw)
        self.keep_s = line.interval_s / 2
        self.cache: dict[str, tuple[float, str, object]] = {}
        self.wanted: dict[tuple[str, str], list] = {}      # (設備, 來源) → 要取的點位
        for d in devices:
            for c in d.circuits:
                for p in c.points.values():
                    for r in p.regs:
                        self.wanted.setdefault((d.id, source(r)), []).append(r)

    def _load(self, device: Device, src: str):
        now = self.clock()
        t, owner, got = self.cache.get(src, (float("-inf"), "", None))
        if not 0 <= now - t < self.keep_s or isinstance(got, CommError) and owner == device.id:
            try:
                got = self.client.load(src)
            except CommError as e:
                if e.kind == "connect":
                    raise
                got = e
            self.cache[src] = (self.clock(), device.id, got)
        if isinstance(got, CommError):
            raise got
        return got

    def _fetch(self, device: Device, rd: SourceRead) -> dict:
        data = self._load(device, rd.source)
        h, mem, regs = self.health[device.id], {}, self.wanted[(device.id, rd.source)]
        for r in regs:
            try:
                key, value = self.extract(device, r, data)
                mem[key] = value
                h.unsupported.discard(r)
            except (KeyError, IndexError, TypeError, ValueError, OverflowError):
                h.unsupported.add(r)                # 這次沒有這個值；下次還會再找
        if not mem:
            raise CommError(self.nothing, "protocol")
        return mem

    nothing = "回應裡找不到設定的點位，請核對 path"

    def extract(self, device: Device, r, data):
        raise NotImplementedError
