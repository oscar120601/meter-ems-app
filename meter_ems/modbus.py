"""精簡 Modbus TCP 用戶端：只有讀取用的功能碼 1 到 4，沒有任何寫入功能。

取自台大電表工具（現場驗證過），拿掉寫入。重試由排程決定，這裡一次只問一次。
"""
from __future__ import annotations

import socket
import struct
import time

from .errors import CommError

EXC_TEXT = {1: "不支援的功能碼", 2: "暫存器位址不存在", 3: "資料值不合法", 4: "設備內部錯誤", 6: "設備忙碌",
            10: "閘道器路徑錯誤", 11: "閘道器後端設備沒有回應"}


class ModbusError(CommError):
    pass


class ModbusTCPClient:
    def __init__(self, host: str, port: int, timeout: float = 1.5):
        self.host, self.port, self.timeout = host, port, timeout
        self._sock: socket.socket | None = None
        self._tid = 0

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def _connect(self) -> None:
        try:
            self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as e:
            raise ModbusError(f"連不到 {self.host}:{self.port}", "connect") from e

    def _recv(self, n: int, deadline: float) -> bytes:
        buf = b""
        while len(buf) < n:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError
            self._sock.settimeout(left)
            part = self._sock.recv(n - len(buf))
            if not part:
                raise ConnectionError("閘道器關閉連線")
            buf += part
        return buf

    def read(self, unit: int, function: int, address: int, count: int) -> list[int]:
        """功能碼 3、4 回傳暫存器內容；1、2 回傳每個開關量的 0 或 1。"""
        if function not in (1, 2, 3, 4):
            raise ValueError("只支援讀取")
        if self._sock is None:
            self._connect()
        self._tid = (self._tid + 1) & 0xFFFF
        try:
            self._sock.settimeout(self.timeout)            # 上一次讀取會把它改成剩下的時間
            self._sock.sendall(struct.pack(">HHHBBHH", self._tid, 0, 6, unit, function, address, count))
            deadline = time.monotonic() + self.timeout
            while True:
                tid, proto, length, who = struct.unpack(">HHHB", self._recv(7, deadline))
                if proto or not 2 <= length <= 260:
                    raise ConnectionError("回應長度不合理")
                body = self._recv(length - 1, deadline)
                if tid == self._tid:
                    break                      # 上一次逾時的遲到回應直接丟掉
        except TimeoutError:
            self.close()                       # 換新連線，遲到的回應才不會混進下一台
            raise ModbusError("設備沒有回應", "timeout") from None
        except OSError as e:
            self.close()
            raise ModbusError(f"連線中斷（{e}）", "connect") from e
        if who != unit:                        # 有些閘道器會把上一台遲到的回應當成這一台的，數值不能用
            self.close()
            raise ModbusError(f"回應的站號是 {who}，不是問的 {unit}", "protocol")
        if body[0] == function | 0x80:
            code = body[1] if len(body) > 1 else 0
            kind = "timeout" if code in (10, 11) else "exception"
            raise ModbusError(EXC_TEXT.get(code, f"例外碼 {code}"), kind, code)
        size = (count + 7) // 8 if function < 3 else count * 2
        if body[0] != function or len(body) != 2 + size or body[1] != size:
            self.close()
            raise ModbusError("回應格式不符", "protocol")
        if function < 3:
            return [body[2 + i // 8] >> i % 8 & 1 for i in range(count)]
        return list(struct.unpack(f">{count}H", body[2:]))
