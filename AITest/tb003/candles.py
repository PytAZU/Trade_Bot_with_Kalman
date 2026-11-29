"""No extrapolation, no silent replacement of previously processed bars."""
from .models import GapError, ConflictError

class CandleProcessor:
    def __init__(self,repo,step_ms): self.repo,self.step_ms=repo,step_ms
    def classify(self,candle):
        candle.validate_interval(self.step_ms)
        last=self.repo.last_timestamp()
        if last is not None and candle.timestamp<=last:
            old=self.repo.candle(candle.timestamp)
            if old==candle: return 'duplicate'
            raise ConflictError(f'changed or unknown old candle {candle.timestamp}')
        if last is not None and candle.timestamp!=last+self.step_ms:
            raise GapError(f'expected {last+self.step_ms}, got {candle.timestamp}')
        return 'new'
    def validate_batch(self,candles,start=None,end=None):
        unique={}
        for candle in candles:
            candle.validate_interval(self.step_ms)
            if candle.timestamp in unique and unique[candle.timestamp]!=candle: raise ConflictError('conflicting history duplicates')
            unique[candle.timestamp]=candle
        ordered=[unique[k] for k in sorted(unique)]
        if start is not None and end is not None:
            if end<start: return []
            if not ordered or ordered[0].timestamp!=start or ordered[-1].timestamp!=end or len(ordered)!=(end-start)//self.step_ms+1: raise GapError('history range incomplete')
        if any(b.timestamp-a.timestamp!=self.step_ms for a,b in zip(ordered,ordered[1:])): raise GapError('history contains a gap')
        return ordered
