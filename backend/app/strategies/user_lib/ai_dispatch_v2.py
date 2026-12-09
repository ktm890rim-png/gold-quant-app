"""AI Dispatch v2 (browser PAPER observer). Registration only; execution exists solely in the browser sim."""
from ..base import BaseStrategy

class ObserverStrategy(BaseStrategy):
    name = 'AI Dispatch v2 (browser PAPER observer)'
    description = "Disabled observation pin. No backend execution signals."
    def generate_signals(self, df):
        result = df.copy()
        result["signal"] = 0
        result["sl_price"] = float("nan")
        result["tp_price"] = float("nan")
        return result

STRATEGY_CLASS = ObserverStrategy
