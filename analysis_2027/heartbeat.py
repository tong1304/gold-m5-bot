"""Read-only half-hour Telegram heartbeat, separate from entry signals."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from math import isfinite

THAI = ZoneInfo("Asia/Bangkok")
GRACE_SECONDS = 120
FRESH_SECONDS = 60

def heartbeat_slot(now):
    local = now.astimezone(THAI)
    slot = local.replace(minute=30 if local.minute>=30 else 0,second=0,microsecond=0)
    return slot if 0 <= (local-slot).total_seconds() < GRACE_SECONDS else None

def next_slot(now):
    local=now.astimezone(THAI)
    return local.replace(minute=30 if local.minute>=30 else 0,second=0,microsecond=0)+timedelta(minutes=30)

def quote_view(quote, now):
    if not quote:
        return {"price_state":"UNAVAILABLE"}
    try:
        bid,ask=float(quote["bid"]),float(quote["ask"])
        ts=quote["timestamp"]
        if not isinstance(ts,datetime):
            ts=datetime.fromisoformat(str(ts).replace("Z","+00:00"))
        if ts.tzinfo is None:
            return {"price_state":"UNAVAILABLE"}
        age=(now-ts).total_seconds()
        if not all(isfinite(v) for v in (bid,ask,age)) or not 0<bid<=ask or age < -2:
            return {"price_state":"UNAVAILABLE"}
    except (KeyError,TypeError,ValueError,OverflowError):
        return {"price_state":"UNAVAILABLE"}
    return {"price_state":"FRESH" if age<=FRESH_SECONDS else "STALE",
            "bid":bid,"ask":ask,"mid":(bid+ask)/2,"quote_at":ts.isoformat(),
            "quote_age_seconds":round(age,1)}

def heartbeat_message(slot,now,quote,scanner,scheduled_open):
    q=quote_view(quote,now)
    state=scanner.get("state","NOT_STARTED")
    age=None
    try:
        ts=datetime.fromisoformat(scanner["updated_at"])
        age=max(0,(now-ts).total_seconds())
    except (KeyError,TypeError,ValueError):
        pass
    healthy=age is not None and age<=120 and state not in ("NOT_STARTED","MARKET_CLOSED") and scanner.get("reason")!="DATA_OR_CONFIGURATION_ERROR"
    scan_label=("ตลาดปิดตามตาราง" if not scheduled_open else "กำลังสแกนตลาด" if healthy else "ตรวจสอบระบบสแกน / ข้อมูลล่าช้า")
    lines=["💓 GOLD M5 | รายงานสถานะบอท",
           f"รอบ {slot:%d/%m/%Y %H:%M} น. (เวลาไทย)",
           f"ส่งเมื่อ {now.astimezone(THAI):%H:%M:%S} น.",
           "บอทแจ้งเตือน: ออนไลน์",f"ระบบวิเคราะห์: {scan_label}"]
    if q["price_state"]=="UNAVAILABLE":
        lines.append("ราคา GOLD: ยังไม่มีราคา Bid/Ask ที่ตรวจสอบได้")
    else:
        fresh=q["price_state"]=="FRESH" and scheduled_open
        lines.extend([f"ราคา GOLD {'ปัจจุบัน (กลาง Bid/Ask)' if fresh else 'ล่าสุดที่ได้รับ (ไม่ใช่ราคาปัจจุบัน)'}: {q['mid']:.2f}",
            f"Bid {q['bid']:.2f} | Ask {q['ask']:.2f}",
            f"เวลาราคา {datetime.fromisoformat(q['quote_at']).astimezone(THAI):%d/%m %H:%M:%S} น."])
    lines.extend([f"สถานะสแกนล่าสุด: {state}"+(f" ({scanner['reason']})" if scanner.get("reason") else ""),
                  "รายงานสถานะเท่านั้น ไม่ใช่สัญญาณเปิดออเดอร์"])
    return "\n".join(lines),q
