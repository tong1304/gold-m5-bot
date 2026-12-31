import numpy as np
import pandas as pd
import pytest
from analysis_2027.engine import Config, analyze, closed_m5, higher, indicators, pivots

NOW=pd.Timestamp("2027-01-05T12:00:10Z")

def candles():
    t=pd.date_range(end=NOW.floor("5min")-pd.Timedelta(minutes=5),periods=1440,freq="5min")
    p=3500+np.arange(len(t))*.01
    return pd.DataFrame({"datetime":t,"open":p-.02,"high":p+.1,"low":p-.1,"close":p})

def test_forming_bar_excluded():
    f=candles()
    x=f.iloc[-1:].copy()
    x["datetime"]=NOW.floor("5min")
    x["close"]=9999
    assert len(closed_m5(pd.concat([f,x]),NOW))==len(f)

def test_stale_rejected():
    with pytest.raises(ValueError,match="Stale"):
        closed_m5(candles().iloc[:-1],NOW)

def test_recent_gap_rejected():
    with pytest.raises(ValueError,match="gap"):
        closed_m5(candles().drop(index=1435),NOW)

def test_incomplete_higher_bar_excluded():
    f=candles().drop(index=1438)
    h=higher(f,60,NOW)
    assert h.datetime.iloc[-1]<NOW.floor("h")-pd.Timedelta(hours=1)

def test_rsi_and_ac():
    f=indicators(candles(),Config())
    assert f.rsi.iloc[-1]==100
    assert abs(f.ac.iloc[-1])<1e-8

def test_pivots_not_known_early():
    f=pd.DataFrame({"high":[1,2,5,3,2],"low":[0,1,4,2,1]})
    assert pivots(f.iloc[:-1])[0]==[]
    assert pivots(f)[0]==[(2,5.0)]

def test_no_pullback_waits_even_in_trend():
    result=analyze(candles(),NOW)
    assert result["state"]=="WAIT"
    assert result["live_orders_allowed"] is False

def test_bad_config():
    with pytest.raises(ValueError,match="configuration"):
        analyze(candles(),NOW,Config(fast=20,slow=10))


def test_confirmed_mt5_sma_settings():
    cfg=Config()
    assert (cfg.fast,cfg.slow,cfg.ma_method)==(14,30,"SMA")
    raw=candles()
    f=indicators(raw,cfg)
    for name,n in (("fast",14),("slow",30)):
        np.testing.assert_allclose(f[name].to_numpy(),raw.close.rolling(n).mean().to_numpy(),equal_nan=True)
