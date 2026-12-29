"""統一點位：不論來源是哪種通訊格式，量測項目一律用這裡的代號與單位。

unit：存進資料庫的單位，等於 units.py 該維度的標準單位；設備用別的單位時，在點位寫 unit 讓程式換算。
speed：fast 跟著線路的短週期讀，slow 用長週期讀（累積值、溫濕度變化慢，不必一直問）。
lo／hi：合理範圍，超出就當成壞值不存（電表重開機、位址填錯時常見）。
use：累積值（度數、水量、運轉時數）相減之後叫什麼。有 use 的只能用增量算用量，不能取平均。
states：開關量的 0 和 1 各代表什麼。取平均就是「1」占的時間比例。
"""
from __future__ import annotations

from dataclasses import dataclass

from .units import standard


@dataclass(frozen=True)
class Quantity:
    id: str
    name: str
    dim: str
    group: str
    speed: str
    lo: float
    hi: float
    digits: int = 1
    use: str = ""
    states: tuple = ()

    @property
    def unit(self) -> str:
        return standard(self.dim).name

    @property
    def counter(self) -> bool:
        return bool(self.use)


ONOFF, FAULT = ("停止", "運轉"), ("正常", "故障")
_Q = [
    # 電力
    ("power_kw", "有效功率", "power", "電力", "fast", -1e6, 1e6, 1),
    ("power_a_kw", "R 相功率", "power", "電力", "fast", -1e6, 1e6, 2),
    ("power_b_kw", "S 相功率", "power", "電力", "fast", -1e6, 1e6, 2),
    ("power_c_kw", "T 相功率", "power", "電力", "fast", -1e6, 1e6, 2),
    ("reactive_kvar", "無效功率", "reactive", "電力", "fast", -1e6, 1e6, 1),
    ("apparent_kva", "視在功率", "apparent", "電力", "fast", -1e6, 1e6, 1),
    ("demand_max_kw", "電表記錄的最大需量", "power", "電力", "slow", 0, 1e6, 1),
    ("current_a", "R 相電流", "current", "電力", "fast", 0, 1e5, 1),
    ("current_b", "S 相電流", "current", "電力", "fast", 0, 1e5, 1),
    ("current_c", "T 相電流", "current", "電力", "fast", 0, 1e5, 1),
    ("current_n", "中性線電流", "current", "電力", "fast", 0, 1e5, 1),
    ("current_avg", "平均電流", "current", "電力", "fast", 0, 1e5, 1),
    ("voltage_a", "R 相電壓", "voltage", "電力", "fast", 0, 5e5, 1),
    ("voltage_b", "S 相電壓", "voltage", "電力", "fast", 0, 5e5, 1),
    ("voltage_c", "T 相電壓", "voltage", "電力", "fast", 0, 5e5, 1),
    ("voltage_ab", "RS 線電壓", "voltage", "電力", "fast", 0, 5e5, 1),
    ("voltage_bc", "ST 線電壓", "voltage", "電力", "fast", 0, 5e5, 1),
    ("voltage_ca", "TR 線電壓", "voltage", "電力", "fast", 0, 5e5, 1),
    ("voltage_ll", "平均線電壓", "voltage", "電力", "fast", 0, 5e5, 1),
    ("thd_v_pct", "電壓總諧波", "percent", "電力", "slow", 0, 1000, 1),
    ("thd_i_pct", "電流總諧波", "percent", "電力", "slow", 0, 1000, 1),
    ("pf", "功因", "none", "電力", "fast", -1.01, 1.01, 2),
    ("freq_hz", "頻率", "frequency", "電力", "slow", 0, 400, 2),
    ("energy_kwh", "正向電能", "energy", "電力", "slow", 0, 1e12, 1, "用電量"),
    ("energy_rev_kwh", "反向電能", "energy", "電力", "slow", 0, 1e12, 1, "反向電量"),
    ("energy_kvarh", "無效電能", "reactive_energy", "電力", "slow", 0, 1e12, 1, "無效電量"),
    # 環境
    ("temp_c", "溫度", "temperature", "環境", "slow", -50, 200, 1),
    ("humidity_pct", "相對濕度", "percent", "環境", "slow", 0, 100, 0),
    ("dewpoint_c", "露點", "temperature", "環境", "slow", -80, 100, 1),
    ("co2_ppm", "二氧化碳 CO₂", "ppm", "環境", "slow", 0, 1e5, 0),
    ("pm25_ugm3", "PM2.5", "dust", "環境", "slow", 0, 1e5, 0),
    ("pm10_ugm3", "PM10", "dust", "環境", "slow", 0, 1e5, 0),
    ("tvoc_ugm3", "總揮發性有機物 TVOC", "dust", "環境", "slow", 0, 1e6, 0),
    # 水
    ("flow_lpm", "水流量", "water_flow", "水", "slow", 0, 1e6, 0),
    ("water_m3", "累積水量", "volume", "水", "slow", 0, 1e12, 1, "用水量"),
    ("water_rev_m3", "反向累積水量", "volume", "水", "slow", 0, 1e12, 1, "反向水量"),
    ("water_level_pct", "水位（%）", "percent", "水", "slow", 0, 110, 0),
    ("water_level_m", "水位", "length", "水", "slow", -100, 1000, 2),
    ("water_temp_c", "水溫", "temperature", "水", "slow", -20, 200, 1),
    ("water_ph", "酸鹼值", "ph", "水", "slow", 0, 14, 2),
    ("conductivity_uscm", "導電度", "conductivity", "水", "slow", 0, 1e6, 0),
    ("chlorine_mgl", "餘氯", "mgl", "水", "slow", 0, 1000, 2),
    ("turbidity_ntu", "濁度", "turbidity", "水", "slow", 0, 1e5, 2),
    # 空調與設備回授
    ("water_supply_c", "冰水出水溫度", "temperature", "空調", "slow", -20, 150, 1),
    ("water_return_c", "冰水回水溫度", "temperature", "空調", "slow", -20, 150, 1),
    ("cw_supply_c", "冷卻水出水溫度", "temperature", "空調", "slow", -20, 150, 1),
    ("cw_return_c", "冷卻水回水溫度", "temperature", "空調", "slow", -20, 150, 1),
    ("delta_t_k", "供回水溫差", "temp_diff", "空調", "slow", -200, 200, 1),
    ("cooling_kw", "冷凍能力", "thermal", "空調", "slow", -1e6, 1e6, 1),
    ("heating_kw", "製熱能力", "thermal", "空調", "slow", -1e6, 1e6, 1),
    ("cooling_kwh", "累積冷量", "heat", "空調", "slow", 0, 1e12, 1, "用冷量"),
    ("heating_kwh", "累積熱量", "heat", "空調", "slow", 0, 1e12, 1, "用熱量"),
    ("supply_air_c", "送風溫度", "temperature", "空調", "slow", -50, 200, 1),
    ("return_air_c", "回風溫度", "temperature", "空調", "slow", -50, 200, 1),
    ("mixed_air_c", "混風溫度", "temperature", "空調", "slow", -50, 200, 1),
    ("outdoor_air_c", "外氣溫度", "temperature", "空調", "slow", -50, 200, 1),
    ("setpoint_c", "溫度設定值", "temperature", "空調", "slow", -50, 200, 1),
    ("airflow_cmh", "風量", "air_flow", "空調", "fast", 0, 1e7, 0),
    ("air_speed_ms", "風速", "speed", "空調", "fast", 0, 100, 1),
    ("static_pressure_kpa", "靜壓", "pressure", "空調", "slow", -1e3, 1e5, 3),
    ("diff_pressure_kpa", "壓差", "pressure", "空調", "slow", -1e3, 1e5, 3),
    ("pressure_kpa", "壓力", "pressure", "設備回授", "slow", -1e3, 1e5, 1),
    ("valve_pct", "閥門開度", "percent", "設備回授", "fast", 0, 100, 0),
    ("damper_pct", "風門開度", "percent", "設備回授", "fast", 0, 100, 0),
    ("load_pct", "負載率", "percent", "設備回授", "fast", 0, 300, 0),
    ("speed_hz", "運轉頻率", "frequency", "設備回授", "fast", 0, 400, 1),
    ("speed_rpm", "轉速", "rpm", "設備回授", "fast", 0, 1e6, 0),
    # 氣體與燃料
    ("gas_m3", "累積瓦斯量", "gas_volume", "氣體與燃料", "slow", 0, 1e12, 1, "瓦斯用量"),
    ("gas_flow_m3h", "瓦斯流量", "gas_flow", "氣體與燃料", "slow", 0, 1e7, 1),
    ("air_nm3", "累積壓縮空氣量", "normal_volume", "氣體與燃料", "slow", 0, 1e12, 1, "壓縮空氣用量"),
    ("air_flow_nm3h", "壓縮空氣流量", "normal_flow", "氣體與燃料", "slow", 0, 1e7, 1),
    ("steam_kg", "累積蒸汽量", "mass", "氣體與燃料", "slow", 0, 1e12, 0, "蒸汽用量"),
    ("steam_flow_kgh", "蒸汽流量", "mass_flow", "氣體與燃料", "slow", 0, 1e7, 0),
    ("oil_l", "累積油量", "oil_volume", "氣體與燃料", "slow", 0, 1e12, 1, "用油量"),
    ("oil_flow_lph", "油流量", "oil_flow", "氣體與燃料", "slow", 0, 1e7, 1),
    # 狀態
    ("run_state", "運轉狀態", "none", "狀態", "fast", 0, 1, 0, "", ONOFF),
    ("fault_state", "故障狀態", "none", "狀態", "fast", 0, 1, 0, "", FAULT),
    ("run_hours", "累積運轉時數", "hours", "狀態", "slow", 0, 1e7, 1, "運轉時數"),
    # 虛擬點位算出來、沒有單位的值，例如總用電除以設備用電
    ("calc", "計算值", "none", "計算", "fast", -1e12, 1e12, 2),
]
QUANTITIES: dict[str, Quantity] = {q[0]: Quantity(*q) for q in _Q}
ELECTRIC = ("energy_kwh", "energy_rev_kwh")         # 可以用功率推算的電能；總用電、電費、碳排只看正向電能


def of(pid: str) -> Quantity:
    """點位「迴路:量測代號」→ 量測項目。"""
    return QUANTITIES[pid.rsplit(":", 1)[1]]
