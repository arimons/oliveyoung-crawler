"""사이트 등록부. 새 사이트를 만들면 여기에 한 줄 추가."""
from .oliveyoung import OliveYoung

ADAPTERS = {
    OliveYoung.site: OliveYoung,
    # "amazon": Amazon,     # 나중에 추가
    # "sephora": Sephora,
}
