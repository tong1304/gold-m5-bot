import numpy as np
import pandas as pd
import pytest
from analysis_2027.engine import Config, analyze, closed_m5, higher, indicators, pivots, indicator_profile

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

def test_indicator_profile_and_formulas():
    cfg=Config()
    profile=indicator_profile(cfg)
    assert profile["zigzag_reference"]=={"depth":12,"deviation":5,"backstep":3,"used_for_signals":False}
    raw=candles()
    raw["close"]+=.03*np.sin(np.arange(len(raw)))
    f=indicators(raw,cfg)
    np.testing.assert_allclose(f.ma1,raw.close)
    for fast,slow,period,main_key,signal_key in [(6,13,5,"macd_fast","signal_fast"),(12,26,9,"macd_slow","signal_slow")]:
        expected=raw.close.ewm(span=fast,adjust=False,min_periods=fast).mean()-raw.close.ewm(span=slow,adjust=False,min_periods=slow).mean()
        np.testing.assert_allclose(f[main_key],expected,equal_nan=True)
        np.testing.assert_allclose(f[signal_key],expected.rolling(period).mean(),equal_nan=True)
    m=raw.close.ewm(span=4,adjust=False,min_periods=4).mean()-raw.close.ewm(span=9,adjust=False,min_periods=9).mean()
    np.testing.assert_allclose(f.osma,m-m.rolling(4).mean(),equal_nan=True)

def test_wait_exposes_closed_bar_values():
    r=analyze(candles(),NOW)
    assert r["state"]=="WAIT"
    assert set(r["indicators"])=={"H1","M15","M5"}
    assert r["indicators"]["M5"]["closed_at"]==NOW.floor("5min").isoformat()
    assert r["indicators"]["M5"]["ma1"]==r["indicators"]["M5"]["close"]

def test_normal_between_bar_wait():
    now=NOW.floor("5min")+pd.Timedelta(minutes=4,seconds=18)
    f=candles()
    assert len(closed_m5(f,now))==len(f)
    r=analyze(f,now)
    assert r["state"]=="WAIT"
    assert r["reason"]=="AWAITING_NEXT_M5_CLOSE"
    assert r["entry_window_open"] is False
    assert r["indicators"]["M5"]["close"]==f.close.iloc[-1]

def test_delayed_provider_candle_wait():
    r=analyze(candles().iloc[:-1],NOW)
    assert r["reason"]=="AWAITING_LATEST_CLOSED_CANDLE"
    assert r["state"]=="WAIT"

def test_stale_provider_candle_after_grace():
    r=analyze(candles().iloc[:-1],NOW.floor("5min")+pd.Timedelta(minutes=3))
    assert r["reason"]=="STALE_M5_DATA"
    assert r["live_orders_allowed"] is False

def test_recent_gap_has_specific_reason():
    r=analyze(candles().drop(index=1435),NOW)
    assert r["reason"]=="RECENT_M5_GAP"

def test_backtest_trend_modes():
    from analysis_2027.engine import direction_for
    assert direction_for([0,1,1],"strict")==0
    assert direction_for([0,1,1],"neutral_h1")==1
    assert direction_for([-1,1,1],"neutral_h1")==0
    assert direction_for([-1,0,1],"m5_only")==1

def test_backtest_conservative_exit():
    from analysis_2027.backtest import exit_bar, metrics
    pos={"side":"BUY","sl":99.,"tp2":102.}
    px,reason=exit_bar(pos,{"open":100.,"high":103.,"low":98.},.2,.05)
    assert reason=="BOTH_SL_FIRST" and px==pytest.approx(98.95)
    assert exit_bar(pos,{"open":97.,"high":100.,"low":96.},.2,.05)[1]=="SL_GAP"
    assert metrics([])["win_rate_pct"] is None

def test_backtest_smoke_no_future_bar():
    from analysis_2027.backtest import run_backtest
    raw=candles()
    raw=pd.concat([raw,raw.iloc[-1:].assign(datetime=NOW.floor("5min"),close=9999)])
    r=run_backtest(raw,NOW)
    assert r["state"]=="COMPLETE" and r["bars"]==1440
    assert r["evaluation_bars"]==240
    assert set(r["modes"])=={"strict","neutral_h1","m5_only"}
    assert all(x["all"]["trades"]==0 for x in r["modes"].values())
    assert r["telegram_sent"] is False


def test_vector_pivots_matches_reference_and_ties():
    rng=np.random.default_rng(42)
    f=pd.DataFrame({"high":rng.integers(0,10,300),"low":rng.integers(0,10,300)})
    for n in (1,2,5):
        hi=[];lo=[]
        for i in range(n,len(f)-n):
            h=f.high.iloc[i-n:i+n+1];l=f.low.iloc[i-n:i+n+1]
            if f.high.iloc[i]==h.max() and (h==h.max()).sum()==1: hi.append((i,float(f.high.iloc[i])))
            if f.low.iloc[i]==l.min() and (l==l.min()).sum()==1: lo.append((i,float(f.low.iloc[i])))
        assert pivots(f,n)==(hi,lo)

def test_backtest_progress_and_timeout():
    from analysis_2027.backtest import run_backtest
    calls=[]
    r=run_backtest(candles(),NOW,progress=lambda *args:calls.append(args))
    assert calls[0]==("prepare",0,0)
    assert calls[-1][1]==calls[-1][2]==720
    assert r["processed_steps"]==720
    with pytest.raises(TimeoutError):
        run_backtest(candles(),NOW,time_limit=0)


def test_m5_score_weights_and_risk():
    from analysis_2027.backtest_m5 import WEIGHTS,score_checks,price_candidate
    assert sum(WEIGHTS.values())==100
    assert score_checks({k:True for k in WEIGHTS})==100
    c={"direction":1,"atr":2.,"sl":98.,"signal_close":100.,"barriers":[],"room":None,
       "strategy":"breakout","side":"BUY","score":85,"checks":{}}
    p,reason=price_candidate(c,100.,.30,.05,Config())
    assert reason is None and p["tp2"]-p["fill"]==pytest.approx(2*p["risk"])
    assert price_candidate(c,100.,.31,.05,Config())[1]=="SPREAD_TOO_HIGH"
    c["room"]=101.
    assert price_candidate(c,100.,.30,.05,Config())[1]=="INSUFFICIENT_ROOM_TO_TARGET"

def test_m5_replay_independent_and_no_future(monkeypatch):
    import analysis_2027.backtest_m5 as m
    raw=candles().iloc[:1210].copy()
    now=raw.datetime.iloc[-1]+pd.Timedelta(minutes=5)
    # Force a deterministic candidate to exercise fill/exit path at every threshold.
    def candidate(frame,cfg):
        assert len(frame)==71
        a=frame.iloc[-1]
        return {"breakout":{"direction":1,"atr":2.,"sl":float(a.close)-2,
            "signal_close":float(a.close),"barriers":[],"room":None,
            "strategy":"breakout","side":"BUY","score":85,"checks":{}}},{}
    monkeypatch.setattr(m,"candidates",candidate)
    future=raw.iloc[-1:].assign(datetime=now,close=9999)
    r=m.run_m5_backtest(pd.concat([raw,future]),now,max_hold=1)
    assert r["bars"]==1210 and r["evaluation_bars"]==10
    assert r["higher_timeframes_used"] is False and r["telegram_sent"] is False
    assert r["processed_steps"]==210
    assert set(r["strategies"])==set(m.STRATEGIES)
    assert r["strategies"]["breakout"]["85"]["all"]["trades"]==10
    assert r["strategies"]["breakout"]["90"]["all"]["trades"]==0
    assert r["strategies"]["breakout"]["85"]["recent_trades"][0]["entry_at"]==raw.datetime.iloc[1200].isoformat()

def test_m5_real_candidate_smoke():
    from analysis_2027.backtest_m5 import run_m5_backtest
    raw=candles().iloc[:1205]
    r=run_m5_backtest(raw,raw.datetime.iloc[-1]+pd.Timedelta(minutes=5))
    assert r["state"]=="COMPLETE"
    assert all(len(v)==5 for v in r["strategies"].values())


def test_pullback_management_only_tightens_and_uses_closed_price():
    from analysis_2027.backtest_pullback import update_stop,momentum_exit
    pos={"side":"BUY","fill":100.,"risk":2.,"sl":98.}
    update_stop(pos,{"close":101.,"atr":1.,"high":110.},"break_even",.3,.05,.07)
    assert pos["sl"]==98.
    update_stop(pos,{"close":103.,"atr":1.},"break_even",.3,.05,.07)
    assert pos["sl"]==pytest.approx(100.12)
    update_stop(pos,{"close":104.,"atr":1.},"atr_trail",.3,.05,.07)
    assert pos["sl"]==pytest.approx(102.35)
    update_stop(pos,{"close":103.,"atr":2.},"atr_trail",.3,.05,.07)
    assert pos["sl"]==pytest.approx(102.35)
    assert momentum_exit(pos,{"osma":-.1},{"osma":.1},"osma_exit")
    assert not momentum_exit(pos,{"osma":-.1},{"osma":-.2},"osma_exit")
    sell={"side":"SELL","fill":100.,"risk":2.,"sl":102.}
    update_stop(sell,{"close":97.,"atr":1.},"break_even",.3,.05,.07)
    assert sell["sl"]==pytest.approx(99.88)

def test_pullback_100_variants_and_thresholds(monkeypatch):
    import analysis_2027.backtest_pullback as p
    raw=candles().iloc[:1205].copy()
    now=raw.datetime.iloc[-1]+pd.Timedelta(minutes=5)
    def fake(frame,cfg,modes):
        assert modes==("trend_pullback",)
        a=frame.iloc[-1]
        return {"trend_pullback":{"direction":1,"atr":2.,"sl":float(a.close)-2,
            "signal_close":float(a.close),"barriers":[],"room":None,
            "strategy":"trend_pullback","side":"BUY","score":95,"checks":{}}},{}
    monkeypatch.setattr(p,"candidates",fake)
    r=p.run_pullback(raw,now,max_hold=1)
    assert r["variant_count"]==100 and r["processed_steps"]==505
    assert r["telegram_sent"] is False and r["higher_timeframes_used"] is False
    assert all(v["all"]["trades"]==(0 if v["score"]==100 else 5) for v in r["variants"])
    assert all(sum(s["trades"] for s in v["sessions"].values())==v["all"]["trades"] for v in r["variants"])


def test_opportunity_pivot_advisory_keeps_risk_and_range():
    from analysis_2027.opportunity import opportunity_price
    c={"direction":1,"atr":2.,"sl":98.,"signal_close":100.,"barriers":[101.],
       "room":None,"strategy":"breakout","side":"BUY","score":85,"checks":{}}
    assert opportunity_price(c,100.,.30,.05,Config(),"strict")[1]=="INSUFFICIENT_ROOM_TO_TARGET"
    p,reason=opportunity_price(c,100.,.30,.05,Config(),"pivot_advisory")
    assert reason is None and p["pivot_veto_overridden"] is True
    assert p["sl"]==98. and p["tp2"]-p["fill"]==pytest.approx(2*p["risk"])
    assert opportunity_price(c,100.,.31,.05,Config(),"pivot_advisory")[1]=="SPREAD_TOO_HIGH"
    assert opportunity_price({**c,"room":101.},100.,.30,.05,Config(),"pivot_advisory")[0] is None

def test_opportunity_replay_and_breakeven(monkeypatch):
    import analysis_2027.opportunity as o
    from analysis_2027.backtest import metrics
    raw=candles().iloc[:1205].copy()
    now=raw.datetime.iloc[-1]+pd.Timedelta(minutes=5)
    def fake(frame,cfg):
        assert len(frame)==71
        a=frame.iloc[-1]
        return {"breakout":{"direction":1,"atr":2.,"sl":float(a.close)-2,
            "signal_close":float(a.close),"barriers":[float(a.close)+1],
            "room":None,"strategy":"breakout","side":"BUY","score":85,"checks":{}}},{}
    monkeypatch.setattr(o,"candidates",fake)
    r=o.run_opportunity(raw,now,max_hold=1)
    assert r["variant_count"]==42 and r["processed_steps"]==215
    assert r["telegram_sent"] is False and r["live_orders_allowed"] is False
    assert all(v["all"]["trades"]==(5 if v["strategy"]=="breakout" and v["score"]<=85 and v["room_mode"]=="pivot_advisory" else 0) for v in r["variants"])
    m=metrics([{"net_r":-3e-14,"net_usd_per_oz":-2e-13,"exit_reason":"SL"}])
    assert m["breakeven"]==1 and m["losses"]==0 and m["net_r"]==0


def test_live_opportunity_shared_pricing_and_forming_bar(monkeypatch):
    import analysis_2027.live_opportunity as live
    from dataclasses import replace
    from analysis_2027.opportunity import opportunity_price
    raw=candles()
    close=float(raw.close.iloc[-1])
    c={"direction":1,"atr":2.,"sl":close-2,"signal_close":close,"barriers":[],
       "room":None,"strategy":"trend_pullback","side":"BUY","score":90,"checks":{}}
    def fake(frame,cfg):
        assert len(frame)==71
        assert frame.datetime.iloc[-1]==NOW.floor("5min")-pd.Timedelta(minutes=5)
        assert frame.close.iloc[-1]==close
        return {"trend_pullback":c},{}
    monkeypatch.setattr(live,"candidates",fake)
    q={"bid":close-.1,"ask":close+.1,"timestamp":NOW}
    future=raw.iloc[-1:].assign(datetime=NOW.floor("5min"),close=9999)
    r=live.analyze_opportunities(pd.concat([raw,future]),NOW,quote=q)
    expected,_=opportunity_price(c,close,q["ask"]-q["bid"],.05,replace(Config(),reward_risk=3.),"strict")
    assert r["state"]=="LIVE_SIGNAL" and not r["higher_timeframes_used"]
    assert r["alert_mode"]=="LIVE_MARKET" and r["live_orders_allowed"] is False
    assert not r["live_orders_allowed"] and len(r["signals"])==1
    p=r["signals"][0]
    assert p["entry"]==pytest.approx(expected["fill"])
    assert p["target_price"]==pytest.approx(expected["tp2"])
    assert p["rr"]==3 and "1:3" in live.format_alert(r)
    assert live.analyze_opportunities(raw,NOW,quote={**q,"timestamp":NOW-pd.Timedelta(seconds=30)})["reason"]=="STALE_OR_INVALID_QUOTE"
    assert live.analyze_opportunities(raw,NOW,quote={**q,"ask":close+1})["wait_reasons"]["trend_pullback"]=="SPREAD_TOO_HIGH"
    assert live.analyze_opportunities(raw,NOW+pd.Timedelta(minutes=2),quote=q)["reason"]=="AWAITING_NEXT_M5_CLOSE"
    c["score"]=89
    assert live.analyze_opportunities(raw,NOW,quote=q)["wait_reasons"]["trend_pullback"]=="SCORE_BELOW_THRESHOLD"


def test_live_opportunity_all_profiles_and_conflict(monkeypatch):
    import analysis_2027.live_opportunity as live
    raw=candles()
    close=float(raw.close.iloc[-1])
    def fake(frame,cfg):
        out={}
        for s,profile in live.PROFILES.items():
            d=-1 if s=="reversal" else 1
            out[s]={"direction":d,"atr":2.,"sl":close-d*2,"signal_close":close,
                "barriers":[close-1] if s=="reversal" else [],"room":close+10 if s=="sideway" else None,
                "strategy":s,"side":"BUY" if d==1 else "SELL","score":profile["threshold"],"checks":{}}
        return out,{}
    monkeypatch.setattr(live,"candidates",fake)
    r=live.analyze_opportunities(raw,NOW,quote={"bid":close-.1,"ask":close+.1,"timestamp":NOW})
    assert r["state"]=="LIVE_SIGNAL" and r["direction_conflict"]
    assert {p["strategy"] for p in r["signals"]}==set(live.PROFILES)
    reversal=next(p for p in r["signals"] if p["strategy"]=="reversal")
    assert reversal["pivot_veto_overridden"] and reversal["rr"]==2
    msg=live.format_alert(r)
    assert "Pivot" in msg and "Net R" in msg and "LIVE SIGNAL" in msg and "ยังไม่ผ่านการยืนยันระยะยาว" in msg
    assert all(s in msg for s in ("Trend Pullback","Reversal","Breakout","Sideway"))


def test_half_hour_heartbeat_slots_and_quote_labels():
    from datetime import datetime, timedelta, timezone
    from analysis_2027.heartbeat import heartbeat_slot,next_slot,heartbeat_message,quote_view
    now=datetime(2026,12,31,9,30,0,tzinfo=timezone.utc)
    slot=heartbeat_slot(now)
    assert slot.hour==16 and slot.minute==30
    assert heartbeat_slot(now+timedelta(seconds=119))==slot
    assert heartbeat_slot(now+timedelta(seconds=120)) is None
    assert heartbeat_slot(now-timedelta(seconds=1)) is None
    assert next_slot(now).hour==17 and next_slot(now).minute==0
    q={"bid":3500.0,"ask":3500.4,"timestamp":now}
    scanner={"state":"WAIT","reason":"NO_MANDATORY_SETUP","updated_at":now.isoformat()}
    msg,v=heartbeat_message(slot,now,q,scanner,True)
    assert v["price_state"]=="FRESH" and "3500.20" in msg and "16:30" in msg
    assert "กำลังสแกนตลาด" in msg
    msg,v=heartbeat_message(slot,now+timedelta(minutes=5),q,scanner,True)
    assert v["price_state"]=="STALE" and "ไม่ใช่ราคาปัจจุบัน" in msg
    msg,v=heartbeat_message(slot,now,None,scanner,False)
    assert v["price_state"]=="UNAVAILABLE" and "ตลาดปิดตามตาราง" in msg
    assert quote_view({**q,"ask":3499},now)["price_state"]=="UNAVAILABLE"
    assert quote_view({**q,"timestamp":now+timedelta(minutes=1)},now)["price_state"]=="UNAVAILABLE"
