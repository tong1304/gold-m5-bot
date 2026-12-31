"""M5 opportunity alerts for manual live-market review; reuse 2027.9 replay rules."""
from dataclasses import replace
import numpy as np
import pandas as pd
from analysis_2027.engine import Config, VERSION, CandleDataError, closed_m5, indicators, snapshot
from analysis_2027.backtest_m5 import candidates
from analysis_2027.opportunity import opportunity_price

# Frozen exploratory profiles, not automatically optimized on rolling backtests.
# Score is a rule score, not a probability. Only the pullback profile was
# positive in both reported partitions; every sample remains small.
PROFILES = {
    "trend_pullback": {"threshold":90,"target_r":3.0,"room_mode":"strict","evidence":"SMALL_SAMPLE_POSITIVE_BOTH"},
    "reversal": {"threshold":90,"target_r":2.0,"room_mode":"pivot_advisory","evidence":"SMALL_SAMPLE_MIXED"},
    "breakout": {"threshold":90,"target_r":3.0,"room_mode":"strict","evidence":"NEGATIVE_NET_R"},
    "sideway": {"threshold":70,"target_r":2.0,"room_mode":"strict","evidence":"VERY_SMALL_SAMPLE"},
}
SLIPPAGE=.05
COMMISSION=.07
MAX_HOLD_BARS=48

def analyze_opportunities(raw,now,cfg=Config(),quote=None):
    if not (0<cfg.fast<cfg.slow<=60 and 3<=cfg.pullback_bars<=20):
        raise ValueError("Invalid configuration")
    result={"version":VERSION,"symbol":"GOLD","timeframe":"M5",
            "strategy_mode":"opportunity_live_alert","alert_mode":"LIVE_MARKET","higher_timeframes_used":False,
            "state":"WAIT","live_orders_allowed":False,"profiles":PROFILES,
            "signals":[]}
    def wait(reason,**kw):
        return {**result,"reason":reason,**kw}
    try:
        f=closed_m5(raw,now)
    except CandleDataError as exc:
        return wait(exc.code,data_diagnostics=exc.details)
    # Same causal indicator and exact 71-bar setup window as opportunity replay.
    low=indicators(f.tail(2400),cfg)
    slot=low.datetime.iloc[-1]+pd.Timedelta(minutes=5)
    now=pd.Timestamp(now)
    age=float((now-slot).total_seconds())
    result.update(closed_at=slot.isoformat(),seconds_since_close=age,
                  entry_window_open=0<=age<=90,indicators={"M5":snapshot(low,5)})
    if not result["entry_window_open"]:
        return wait("AWAITING_NEXT_M5_CLOSE")
    setups,reasons=candidates(low.tail(71),cfg)
    result["setups"]={s:{"side":c["side"],"score":c["score"],"checks":c["checks"]} for s,c in setups.items()}
    result["wait_reasons"]=dict(reasons)
    if not setups:
        return wait("NO_MANDATORY_SETUP")
    if quote is None:
        return wait("NO_LIVE_BID_ASK")
    try:
        bid,ask=float(quote["bid"]),float(quote["ask"])
        ts=pd.Timestamp(quote["timestamp"])
        if ts.tzinfo is None:
            raise ValueError("quote timezone missing")
        age=float((now-ts).total_seconds())
    except (KeyError,TypeError,ValueError,OverflowError):
        return wait("INVALID_QUOTE")
    if not (np.isfinite([bid,ask,age]).all() and 0<bid<=ask and -2<=age<=15 and ts>=slot):
        return wait("STALE_OR_INVALID_QUOTE")
    result.update(quote_at=ts.isoformat(),bid=bid,ask=ask,spread=ask-bid,
                  assumed_slippage_each_side=SLIPPAGE,assumed_roundtrip_commission=COMMISSION,
                  max_hold_bars=MAX_HOLD_BARS)
    for strategy,profile in PROFILES.items():
        c=setups.get(strategy)
        if c is None:
            continue
        if c["score"]<profile["threshold"]:
            result["wait_reasons"][strategy]="SCORE_BELOW_THRESHOLD"
            continue
        rr=profile["target_r"]
        p,reason=opportunity_price(c,(bid+ask)/2,ask-bid,SLIPPAGE,
                                   replace(cfg,reward_risk=rr),profile["room_mode"])
        if p is None:
            result["wait_reasons"][strategy]=reason
            continue
        d=c["direction"]
        # price_candidate uses adverse slippage and stores the selected target in tp2
        # regardless of R. Expose it unambiguously as target_price.
        result["signals"].append({**p,"entry":p["fill"],"target_price":p["tp2"],
            "rr":rr,"room_mode":profile["room_mode"],"threshold":profile["threshold"],
            "evidence":profile["evidence"],"quote_entry":ask if d==1 else bid,
            "atr":c["atr"],"signal_close":c["signal_close"]})
    if not result["signals"]:
        return wait("NO_QUALIFIED_OPPORTUNITY")
    result["signals"].sort(key=lambda p:(p["strategy"]!="trend_pullback",-p["score"],p["strategy"]))
    result["direction_conflict"]=len({p["side"] for p in result["signals"]})>1
    result["state"]="LIVE_SIGNAL"
    result["reason"]="M5_OPPORTUNITY"
    # Independent opportunities, no knowledge of manual positions.
    return result

def format_alert(signal):
    t=pd.Timestamp(signal["closed_at"]).tz_convert("Asia/Bangkok")
    q=pd.Timestamp(signal["quote_at"]).tz_convert("Asia/Bangkok")
    labels={"trend_pullback":"Trend Pullback","reversal":"Reversal",
            "breakout":"Breakout","sideway":"Sideway"}
    evidence={"SMALL_SAMPLE_POSITIVE_BOTH":"ผลย้อนหลังบวกทั้งสองช่วง แต่ตัวอย่างน้อย",
              "SMALL_SAMPLE_MIXED":"ผลย้อนหลังไม่สม่ำเสมอ",
              "NEGATIVE_NET_R":"ผลย้อนหลัง Net R ติดลบ — สังเกตการณ์เท่านั้น",
              "VERY_SMALL_SAMPLE":"ข้อมูลย้อนหลังน้อยมาก"}
    lines=[f"GOLD M5 | ANALYSIS 2027 • LIVE SIGNAL",
           f"แท่งปิด {t:%d/%m/%Y %H:%M} น. | ราคาอ้างอิง {q:%H:%M:%S} น.",
           f"Bid {signal['bid']:.2f} / Ask {signal['ask']:.2f} | Spread {signal['spread']:.2f}"]
    if signal["direction_conflict"]:
        lines.append("⚠️ สัญญาณต่างทิศทางในแท่งเดียวกัน — ไม่ใช่คำสั่งให้เปิดทั้งสองฝั่ง")
    for p in signal["signals"]:
        icon="🟢" if p["side"]=="BUY" else "🔴"
        lines.extend(["",f"{icon} {p['side']} | {labels[p['strategy']]}",
            f"Score {p['score']}/100 (ไม่ใช่ % ชนะ) | R:R 1:{p['rr']:g}",
            f"Entry ประมาณ {p['entry']:.2f} | ราคาเสนอ {p['quote_entry']:.2f}",
            f"SL {p['sl']:.2f} | TP {p['target_price']:.2f}",
            evidence[p["evidence"]]])
        if p["pivot_veto_overridden"]:
            lines.append("⚠️ มีแนว Pivot ก่อนถึงเป้าหมาย (advisory)")
    lines.extend(["","กรอบทดสอบถือไม่เกิน 48 แท่ง (4 ชม.)",
                  "สัญญาณจากตลาดจริง • กลยุทธ์ยังไม่ผ่านการยืนยันระยะยาว",
                  "ไม่เปิดออเดอร์อัตโนมัติ • ไม่ทราบสถานะออเดอร์ของคุณ",
                  "ราคา LSE อาจต่างจากโบรกเกอร์ ตรวจราคาและความเสี่ยงก่อนตัดสินใจ"])
    return "\n".join(lines)
