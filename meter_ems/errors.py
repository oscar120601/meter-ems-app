"""各通訊格式共用的錯誤。"""


class CommError(Exception):
    """kind：timeout 沒回應／connect 連不到閘道器或伺服器／exception 設備拒絕／protocol 回應格式不對"""

    def __init__(self, msg: str, kind: str, code: int | None = None):
        super().__init__(msg)
        self.kind, self.code = kind, code

    @property
    def refused(self) -> bool:
        """設備拒絕這個讀取範圍：拆小再問有機會成功。"""
        return self.kind == "exception" and self.code in (2, 3)


class Stopped(Exception):
    """找點位時按了停止，或時間到了。不是 CommError，才不會被當成某一台設備的問題而繼續找下去。"""
