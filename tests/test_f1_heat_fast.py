"""F1：長期間用電熱圖局部異常快算（任務單 24-8，4.9）。"""
import random

import pytest

from meter_ems.analysis import Analysis
from meter_ems.store import B15
from tests.test_heat import DAY, make_site, put


def _exact_hourly_sum(st, weights: dict[str, int], t0: int, t1: int, off: int) -> dict[int, float]:
    """整段全部走完整 energy_spans 的基準答案（用於逐格比對）。"""
    raw: dict[int, float] = {}
    cnt: dict[int, int] = {}
    for pid, s in weights.items():
        spans = st.energy_spans([pid], t0, t1).get(pid, {})
        for t, (gain, prev) in spans.items():
            if t - prev <= B15:
                h = (t + off) // 3600 * 3600 - off
                raw[h] = raw.get(h, 0.0) + s * gain
                cnt[h] = cnt.get(h, 0) + 1
    need = 4 * len(weights)
    return {h: v for h, v in raw.items() if cnt.get(h, 0) >= need and t0 <= h < t1}


def _fast_hourly_sum(st, weights: dict[str, int], t0: int, t1: int, off: int) -> tuple[dict[int, float], set[str]]:
    """呼叫 hourly_energy15 並把 fallback 與尾段交給 energy_spans，回傳與 Analysis._heat 相同的每小時結果。"""
    got, agg_end, fb = st.hourly_energy15(weights, t0, t1, off)
    raw: dict[int, float] = {h: v for h, (v, _n) in got.items()}
    cnt: dict[int, int] = {h: n for h, (_v, n) in got.items()}
    for pid in fb:
        s = weights[pid]
        for t, (gain, prev) in st.energy_spans([pid], t0, t1).get(pid, {}).items():
            if t - prev <= B15:
                h = (t + off) // 3600 * 3600 - off
                raw[h] = raw.get(h, 0.0) + s * gain
                cnt[h] = cnt.get(h, 0) + 1
    if agg_end < t1:
        for pid, s in weights.items():
            if pid in fb:
                continue
            for t, (gain, prev) in st.energy_spans([pid], agg_end, t1).get(pid, {}).items():
                if t - prev <= B15:
                    h = (t + off) // 3600 * 3600 - off
                    raw[h] = raw.get(h, 0.0) + s * gain
                    cnt[h] = cnt.get(h, 0) + 1
    need = 4 * len(weights)
    return {h: v for h, v in raw.items() if cnt.get(h, 0) >= need and t0 <= h < t1}, fb


@pytest.mark.parametrize("seed", range(20))
def test_f1_randomized_parity_with_full_algorithm(tmp_path, seed):
    """隨機混合單筆暴增、暴減、單/多筆 0、未登記歸零、登記換表、斷線、頭尾與月界讀錯、同顆多次、合計扣減，逐格與完整算法相同。"""
    rng = random.Random(240800 + seed)
    # 7 顆只有度數的電表：m0..m5 加總，sub 掛在 m0 底下（扣減，sign=-1）
    devs = [
        {"id": f"m{i}", "line": "L", "topic": f"m{i}", "name": f"M{i}", "category": "空調", "role": "branch",
         "points": {"energy_kwh": {"path": "e"}}}
        for i in range(6)
    ] + [
        {"id": "sub", "line": "L", "topic": "sub", "name": "子盤", "category": "照明", "role": "branch", "parent": "m0",
         "points": {"energy_kwh": {"path": "e"}}},
    ]
    s, st, q, _an, _ = make_site(tmp_path, devs)
    off = q.off
    # 70 天跨兩個月界（涵蓋頭前 1 天、主期間 68 天、尾後 1 天含 sample 尾段）
    t0 = q.day0(1_790_000_000)
    t1 = t0 + 68 * DAY
    rolled = t1 - 6 * 3600          # 最後 6 小時留在 sample 未彙總，測尾段邊界
    all_ts = list(range(t0 - DAY, t1 + 6 * 3600, B15))
    weights = {f"m{i}:energy_kwh": 1 for i in range(6)} | {"sub:energy_kwh": -1}

    events = []
    for mid, pid in enumerate(weights):
        val = 1000.0 + mid * 100.0
        series = []
        for ts in all_ts:
            val += rng.uniform(0.5, 3.0)
            series.append([ts, val])

        # 每顆電表隨機注入 1～4 種異常（涵蓋頭尾、月界、多筆 0、歸零、換表、斷線）
        n_anom = rng.randint(1, 4)
        for _ in range(n_anom):
            kind = rng.choice(["spike", "dip", "zero1", "zero_many", "reset", "change", "gap", "head_err", "tail_err", "month_edge"])
            if kind == "head_err":
                idx = rng.randint(92, 100)          # 接近 t0
                series[idx][1] = series[idx][1] + 50000.0
            elif kind == "tail_err":
                idx = len(series) - rng.randint(25, 32)  # 接近 rolled / agg_end
                series[idx][1] = 0.0
            elif kind == "month_edge":
                idx = 96 * 31 + rng.randint(-2, 2)
                series[idx][1] = max(0.1, series[idx][1] - 400.0)
            else:
                idx = rng.randint(110, len(series) - 50)
                if kind == "spike":
                    series[idx][1] += 20000.0
                elif kind == "dip":
                    series[idx][1] = max(1.0, series[idx][1] - 300.0)
                elif kind == "zero1":
                    series[idx][1] = 0.0
                elif kind == "zero_many":
                    run_len = rng.randint(2, 10)
                    for k in range(idx, min(len(series) - 30, idx + run_len)):
                        series[k][1] = 0.0
                elif kind == "reset":
                    base = 0.0
                    for k in range(idx, len(series)):
                        series[k][1] = base
                        base += rng.uniform(0.5, 2.5)
                elif kind == "change":
                    old_v = series[idx - 1][1] + 0.5
                    base = rng.uniform(0.0, 5.0)
                    ev_ts = series[idx][0]
                    events.append((pid, ev_ts, "change", old_v, base, "換表", "test", ev_ts))
                    for k in range(idx, len(series)):
                        series[k][1] = base
                        base += rng.uniform(0.5, 2.5)
                elif kind == "gap":
                    gap_len = rng.randint(1, 12)
                    for k in range(idx, min(len(series) - 30, idx + gap_len)):
                        series[k][1] = None

        agg_rows = [(ts, v, v, v, v) for ts, v in series if v is not None and ts < rolled]
        samp_rows = [(st.ids[pid], ts, v) for ts, v in series if v is not None and ts >= rolled]
        put(st, pid, agg_rows, rolled)
        if samp_rows:
            st.insert(samp_rows)

    if events:
        with st.lock:
            st.db.executemany(
                "insert or ignore into meter_event(pid, ts, kind, old, new, note, who, made) values(?,?,?,?,?,?,?,?)",
                events,
            )
            st.db.commit()

    want = _exact_hourly_sum(st, weights, t0, t1, off)
    got, fb = _fast_hourly_sum(st, weights, t0, t1, off)

    # 1. 有值的小時集合必須完全一致（包含哪幾格留空！）
    assert set(got) == set(want), f"seed={seed} diff hours: got-want={len(set(got)-set(want))}, want-got={len(set(want)-set(got))}"
    # 2. 每一小時數值逐格相等
    for h in want:
        assert got[h] == pytest.approx(want[h], rel=1e-6, abs=1e-6), (seed, h, got[h], want[h])
    # 3. 區域異常時不應全部退回 fallback（至少多數走局部快算）
    assert len(fb) < len(weights), (seed, fb)
    # 4. 透過 Analysis._heat（含上層扣減 sub：m0..m5 在空調、sub 掛在 m0 底下屬於照明）逐格核對
    if seed < 5:
        heat_out = _an._heat("cat.空調", "energy_kwh", t0, t1, t0, t1)
        got_heat = {d["day"] + h * 3600: v for d in heat_out["days"] for h, v in enumerate(d["kw"]) if v is not None}
        assert set(got_heat) == set(want)
        for h in want:
            assert got_heat[h] == pytest.approx(want[h], rel=1e-6, abs=1e-6)


def test_f1_unlocalizable_always_zero_or_noisy_falls_back_safely(tmp_path):
    """一直是 0、整段都在跳（判斷不了範圍）時整顆交回完整算法，數字仍逐格相同。"""
    devs = [
        {"id": f"m{i}", "line": "L", "topic": f"m{i}", "name": f"M{i}", "category": "空調", "role": "branch",
         "points": {"energy_kwh": {"path": "e"}}}
        for i in range(6)
    ]
    s, st, q, _an, _ = make_site(tmp_path, devs)
    off = q.off
    t0 = q.day0(1_790_000_000)
    t1 = t0 + 70 * DAY
    ts_all = list(range(t0 - DAY, t1, B15))
    weights = {f"m{i}:energy_kwh": 1 for i in range(6)}

    for i in range(4):
        put(st, f"m{i}:energy_kwh", [(t, 100.0 + k, 100.0 + k, 100.0 + k, 100.0 + k) for k, t in enumerate(ts_all)], t1)
    # m4：整段一直是 0
    put(st, "m4:energy_kwh", [(t, 0.0, 0.0, 0.0, 0.0) for t in ts_all], t1)
    # m5：整段每 4 筆亂跳一次（> 16 個異常區段）
    put(st, "m5:energy_kwh", [(t, 500.0 + k + (999.0 if k % 40 == 0 else 0.0), 0.0, 0.0, 500.0 + k + (999.0 if k % 40 == 0 else 0.0)) for k, t in enumerate(ts_all)], t1)

    want = _exact_hourly_sum(st, weights, t0, t1, off)
    got, fb = _fast_hourly_sum(st, weights, t0, t1, off)
    assert "m4:energy_kwh" in fb and "m5:energy_kwh" in fb
    assert all(f"m{i}:energy_kwh" not in fb for i in range(4))
    assert set(got) == set(want)
    for h in want:
        assert got[h] == pytest.approx(want[h], rel=1e-6, abs=1e-6)


def test_f1_full_year_one_error_each_stays_local_and_exact(tmp_path):
    """366 天、每顆只有度數的電表各有 1 筆讀錯：只重算讀錯的那一段，不整顆重算，數字和完整算法相同。"""
    n_meters = 12
    devs = [
        {"id": f"m{i}", "line": "L", "topic": f"m{i}", "name": f"M{i}", "category": "空調", "role": "branch",
         "points": {"energy_kwh": {"path": "e"}}}
        for i in range(n_meters)
    ]
    _s, st, q, _an, _ = make_site(tmp_path, devs)
    t0 = q.day0(1_790_000_000)
    t1 = t0 + 366 * DAY
    base = t0 - 4 * B15
    for i in range(n_meters):
        bad = 4 + (i * 30 + 10) * 96 + 40
        vals = [1000.0 + k * 0.5 for k in range(366 * 96 + 4)]
        vals[bad] = vals[bad] + 50000.0 if i % 2 == 0 else 0.0
        put(st, f"m{i}:energy_kwh", [(base + k * B15, v, v, v, v) for k, v in enumerate(vals)], t1)

    weights = {f"m{i}:energy_kwh": 1 for i in range(n_meters)}
    got, fb = _fast_hourly_sum(st, weights, t0, t1, q.off)
    assert fb == set(), f"不應整顆重算：{fb}"
    want = _exact_hourly_sum(st, weights, t0, t1, q.off)
    assert set(got) == set(want)
    assert all(got[h] == pytest.approx(want[h], rel=1e-6, abs=1e-6) for h in want)
    assert got[t0 + 5 * DAY] == pytest.approx(n_meters * 2.0)
