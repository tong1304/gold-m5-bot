"""GOLD M5 2027: deterministic closed-bar analysis, no order execution."""
from dataclasses import dataclass
import numpy as np
import pandas as pd

VERSION = "2027.12-preview"

@dataclass(frozen=True)
class Config:
    # User-confirmed MT5 settings: SMA 14/30, Close, shift 0.
    fast: int = 14
    slow: int = 30
    ma_method: str = "SMA"
    signal_method: str = "SMA"
    reward_risk: float = 2.0
    max_spread_atr: float = .15
    max_entry_drift_atr: float = .30
    pullback_bars: int = 8

def indicator_profile(cfg):
    return {
        "ma": {"yellow":{"period":cfg.fast,"method":cfg.ma_method,"applied_to":"Close","shift":0},
               "purple":{"period":cfg.slow,"method":cfg.ma_method,"applied_to":"Close","shift":0},
               "green":{"period":1,"method":"SMA","applied_to":"Close","shift":0,"role":"diagnostic_only"}},
        "osma":{"fast_ema":4,"slow_ema":9,"signal_period":4,"signal_method":cfg.signal_method,"applied_to":"Close"},
        "macd_fast":{"fast_ema":6,"slow_ema":13,"signal_period":5,"signal_method":cfg.signal_method,"applied_to":"Close","source_settings_verified":False},
        "macd_slow":{"fast_ema":12,"slow_ema":26,"signal_period":9,"signal_method":cfg.signal_method,"applied_to":"Close"},
        "rsi":{"period":14,"applied_to":"Close","display_levels":[30,70],"strategy_midline":50},
        "ac":{"ao_fast_sma":5,"ao_slow_sma":34,"ac_sma":5,"applied_to":"Median"},
        "zigzag_reference":{"depth":12,"deviation":5,"backstep":3,"used_for_signals":False},
        "structure":{"method":"confirmed_pivots","left_bars":2,"right_bars":2},
        "atr":{"period":14}
    }

def ma(x, n, method="EMA"):
    if method == "EMA":
        return x.ewm(span=n, adjust=False, min_periods=n).mean()
    if method == "SMA":
        return x.rolling(n).mean()
    if method == "LWMA":
        w = np.arange(1, n+1, dtype=float)
        return x.rolling(n).apply(lambda a: np.dot(a, w)/w.sum(), raw=True)
    if method == "SMMA":
        return wilder(x,n)
    raise ValueError("Unsupported MA method")

def wilder(x,n):
    x = x.astype(float)
    values=x.to_numpy(dtype=float)
    out=np.full(len(values),np.nan,dtype=float)
    seed=x.rolling(n).mean().first_valid_index()
    if seed is not None:
        j=x.index.get_loc(seed)
        out[j]=values[j-n+1:j+1].mean()
        for k in range(j+1,len(values)):
            out[k]=(out[k-1]*(n-1)+values[k])/n
    return pd.Series(out,index=x.index)

def macd(c, a, b, s, method):
    main = ma(c,a)-ma(c,b)
    sig = ma(main,s,method)
    return main, sig

def indicators(frame, cfg):
    f = frame.copy().reset_index(drop=True)
    c,h,l = f.close,f.high,f.low
    f["fast"],f["slow"] = ma(c,cfg.fast,cfg.ma_method),ma(c,cfg.slow,cfg.ma_method)
    f["ma1"] = ma(c,1,"SMA")
    a,b = macd(c,4,9,4,cfg.signal_method)
    f["osma"] = a-b
    f["macd_fast"],f["signal_fast"] = macd(c,6,13,5,cfg.signal_method)
    f["macd_slow"],f["signal_slow"] = macd(c,12,26,9,cfg.signal_method)
    d = c.diff()
    up,down = wilder(d.clip(lower=0),14),wilder(-d.clip(upper=0),14)
    f["rsi"] = 100-100/(1+up/down.replace(0,np.nan))
    f.loc[(down==0)&(up>0),"rsi"]=100
    f.loc[(down==0)&(up==0),"rsi"]=50
    median=(h+l)/2
    ao=ma(median,5,"SMA")-ma(median,34,"SMA")
    f["ac"]=ao-ma(ao,5,"SMA")
    tr=pd.concat([h-l,(h-c.shift()).abs(),(l-c.shift()).abs()],axis=1).max(axis=1)
    f["atr"]=wilder(tr,14)
    return f

class CandleDataError(ValueError):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code=code
        self.details=details

def closed_m5(raw, now):
    """Assumes UTC candle OPEN timestamps; rejects stale and malformed data."""
    now=pd.Timestamp(now)
    if now.tzinfo is None:
        raise ValueError("now must be timezone aware")
    now=now.tz_convert("UTC")
    cols=["datetime","open","high","low","close"]
    f=raw[cols].copy()
    f["datetime"]=pd.to_datetime(f.datetime,utc=True,errors="raise")
    for k in cols[1:]:
        f[k]=pd.to_numeric(f[k],errors="raise")
    f=f.sort_values("datetime").reset_index(drop=True)
    f=f[f.datetime+pd.Timedelta(minutes=5)<=now].reset_index(drop=True)
    if len(f)<1200 or f.datetime.duplicated().any():
        raise CandleDataError("INSUFFICIENT_OR_DUPLICATE_CANDLES","Insufficient or duplicate candles",closed_count=len(f))
    if not np.isfinite(f[cols[1:]].to_numpy()).all():
        raise CandleDataError("NONFINITE_CANDLES","Non-finite candles")
    if ((f.low<=0)|(f.high<f[["open","close","low"]].max(axis=1))|(f.low>f[["open","close"]].min(axis=1))).any():
        raise CandleDataError("INVALID_OHLC","Invalid OHLC")
    if not (f.datetime==f.datetime.dt.floor("5min")).all():
        raise CandleDataError("UNALIGNED_M5_TIMESTAMPS","Unaligned M5 timestamps")
    last_close=f.datetime.iloc[-1]+pd.Timedelta(minutes=5)
    expected=now.floor("5min")
    if last_close<expected:
        details={"latest_closed_at":last_close.isoformat(),"expected_closed_at":expected.isoformat(),
                 "seconds_since_expected_close":float((now-expected).total_seconds())}
        if now-expected<=pd.Timedelta(seconds=90):
            raise CandleDataError("AWAITING_LATEST_CLOSED_CANDLE","Stale M5 close; waiting for latest candle",**details)
        raise CandleDataError("STALE_M5_DATA","Stale M5 close",**details)
    if not (f.datetime.tail(12).diff().dropna()==pd.Timedelta(minutes=5)).all():
        raise CandleDataError("RECENT_M5_GAP","Recent M5 gap")
    return f

def higher(f, minutes, now):
    g=f.set_index("datetime").resample(f"{minutes}min",label="left",closed="left")
    r=g.agg({"open":"first","high":"max","low":"min","close":"last"})
    r=r[g.close.count()==minutes//5].dropna().reset_index()
    return r[r.datetime+pd.Timedelta(minutes=minutes)<=pd.Timestamp(now)].reset_index(drop=True)

def pivots(f, n=2):
    """A pivot is known only after n subsequent CLOSED bars."""
    if n<1 or len(f)<2*n+1:
        return [],[]
    def find(series,highest):
        values=series.to_numpy(dtype=float)
        windows=np.lib.stride_tricks.sliding_window_view(values,2*n+1)
        extreme=np.nanmax(windows,axis=1) if highest else np.nanmin(windows,axis=1)
        valid=(windows[:,n]==extreme)&((windows==extreme[:,None]).sum(axis=1)==1)
        return [(int(i+n),float(values[i+n])) for i in np.flatnonzero(valid)]
    return find(f.high,True),find(f.low,False)

def bias(f):
    a,b=f.iloc[-1],f.iloc[-4]
    if a.fast>a.slow and a.fast>b.fast and a.slow>b.slow and a.close>a.slow:
        return 1
    if a.fast<a.slow and a.fast<b.fast and a.slow<b.slow and a.close<a.slow:
        return -1
    return 0

def snapshot(f, minutes):
    """Expose values of the last CLOSED bar without altering signal rules."""
    row,prev=f.iloc[-1],f.iloc[-2]
    keys=("close","fast","slow","ma1","osma","macd_fast","signal_fast",
          "macd_slow","signal_slow","rsi","ac","atr")
    out={k:float(row[k]) if np.isfinite(row[k]) else None for k in keys}
    out["closed_at"]=(row.datetime+pd.Timedelta(minutes=minutes)).isoformat()
    out["ac_color"]="green" if row.ac>prev.ac else "red" if row.ac<prev.ac else "unchanged"
    return out

def analyze(raw, now, cfg=Config(), quote=None):
    """Return WAIT or a paper signal. No future bars, no ZigZag repaint."""
    if not (0<cfg.fast<cfg.slow<=60 and cfg.reward_risk>=2 and 3<=cfg.pullback_bars<=20):
        raise ValueError("Invalid configuration")
    try:
        f=closed_m5(raw,now)
    except CandleDataError as exc:
        return {"version":VERSION,"symbol":"GOLD","timeframe":"M5","state":"WAIT","reason":exc.code,
                "data_diagnostics":exc.details,"live_orders_allowed":False}
    frames=[indicators(df,cfg) for df in (higher(f,60,now),higher(f,15,now),f)]
    return evaluate_frames(frames,now,cfg,quote)

def direction_for(directions,mode="strict"):
    h,m,s=directions
    if mode=="strict":
        return s if s and h==m==s else 0
    if mode=="neutral_h1":
        return s if s and m==s and h in (0,s) else 0
    if mode=="m5_only":
        return s
    raise ValueError("Unknown trend filter")

def evaluate_frames(frames,now,cfg,quote=None,mode="strict",diagnostics=True):
    """Shared live/replay decision; frames contain only closed bars."""
    slot=frames[-1].datetime.iloc[-1]+pd.Timedelta(minutes=5)
    result={"version":VERSION,"symbol":"GOLD","timeframe":"M5","closed_at":slot.isoformat(),"state":"WAIT","live_orders_allowed":False}
    def wait(reason,**kw):
        return {**result,"reason":reason,**kw}
    for df,m in zip(frames,[60,15,5]):
        if len(df)<100 or pd.Timestamp(now)-(df.datetime.iloc[-1]+pd.Timedelta(minutes=m))>=pd.Timedelta(minutes=m):
            return wait("HIGHER_TIMEFRAME_NOT_READY")
    h1,m15,m5=frames
    directions=[bias(x) for x in (h1,m15,m5)]
    if diagnostics:
        result["indicators"]={name:snapshot(df,minutes) for name,df,minutes in (("H1",h1,60),("M15",m15,15),("M5",m5,5))}
    result["bias"]=directions
    age=float((pd.Timestamp(now)-slot).total_seconds())
    result["seconds_since_close"]=age
    result["entry_window_open"]=0<=age<=90
    if not result["entry_window_open"]:
        return wait("AWAITING_NEXT_M5_CLOSE")
    d=direction_for(directions,mode)
    if not d:
        return wait("MTF_NOT_ALIGNED",bias=directions)
    a,b,c=m5.iloc[-1],m5.iloc[-2],m5.iloc[-3]
    atr=float(a.atr)
    if not np.isfinite(atr) or atr<=0:
        return wait("ATR_NOT_READY")
    hi,lo=pivots(m5.tail(70).reset_index(drop=True))
    structure=len(hi)>=2 and len(lo)>=2 and d*(hi[-1][1]-hi[-2][1])>0 and d*(lo[-1][1]-lo[-2][1])>0
    prior=m5.iloc[-cfg.pullback_bars-1:-1]
    if d==1:
        touched=((prior.low<=prior.fast+.15*atr)&(prior.close>=prior.slow)).any()
        trigger=a.close>max(b.high,c.high) and a.close>a.open and a.close>a.fast
        stop=float(prior.low.min()-.15*atr)
    else:
        touched=((prior.high>=prior.fast-.15*atr)&(prior.close<=prior.slow)).any()
        trigger=a.close<min(b.low,c.low) and a.close<a.open and a.close<a.fast
        stop=float(prior.high.max()+.15*atr)
    diff=m5.macd_fast.tail(4)-m5.signal_fast.tail(4)
    crosses=any(d*diff.iloc[i]>0 and d*diff.iloc[i-1]<=0 for i in (-3,-2,-1))
    checks={
        "MTF":True,"structure":bool(structure),"pullback":bool(touched),
        "osma":bool(d*(a.osma-b.osma)>0 and d*(b.osma-c.osma)>0),
        "macd_fast":bool(crosses and d*diff.iloc[-1]>0),
        "macd_slow":bool(d*a.macd_slow>0),
        "rsi":bool(d*(a.rsi-50)>0),
        "ac":bool(d*(a.ac-b.ac)>0 and d*(b.ac-c.ac)>0),
        "price_confirmation":bool(trigger)
    }
    if not all(checks.values()):
        return wait("SETUP_INCOMPLETE",checks=checks,bias=directions)
    if quote is None:
        return wait("NO_LIVE_BID_ASK",checks=checks)
    try:
        bid,ask=float(quote["bid"]),float(quote["ask"])
        ts=pd.Timestamp(quote["timestamp"])
        if ts.tzinfo is None:
            raise ValueError("quote timezone missing")
        age=(pd.Timestamp(now)-ts).total_seconds()
    except (KeyError,TypeError,ValueError,OverflowError):
        return wait("INVALID_QUOTE",checks=checks)
    if not (np.isfinite([bid,ask,age]).all() and 0<bid<=ask and -2<=age<=15):
        return wait("STALE_OR_INVALID_QUOTE",checks=checks)
    if ask-bid>cfg.max_spread_atr*atr:
        return wait("SPREAD_TOO_HIGH",checks=checks)
    entry=ask if d==1 else bid
    risk=d*(entry-stop)
    if abs(entry-a.close)>cfg.max_entry_drift_atr*atr or not .5*atr<=risk<=3*atr:
        return wait("ENTRY_DRIFT_OR_STOP_RANGE",checks=checks)
    target=entry+d*cfg.reward_risk*risk
    barriers=[p for _,p in (hi if d==1 else lo) if d*(p-entry)>0]
    if barriers and min(d*(p-entry) for p in barriers)<cfg.reward_risk*risk:
        return wait("INSUFFICIENT_ROOM_TO_TARGET",checks=checks)
    return {**result,"state":"PAPER_SIGNAL","side":"BUY" if d==1 else "SELL",
            "setup":"TREND_PULLBACK","entry":entry,"sl":stop,"tp1":entry+d*risk,
            "tp2":target,"tp3":entry+d*3*risk,"rr":cfg.reward_risk,
            "atr":atr,"rsi":float(a.rsi),"osma":float(a.osma),"spread":ask-bid,
            "quote_at":ts.isoformat(),"checks":checks}
