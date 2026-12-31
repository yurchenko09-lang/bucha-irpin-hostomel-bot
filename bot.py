"""
Бот для Telegram-каналу Бучанського району (Буча · Ірпінь · Гостомель).

Що робить (повністю автоматично):
  • Ранковий пост  — погода, якість повітря, курс НБУ, тривоги за ніч.
  • Тижнева статистика тривог — щопонеділка.
  • Попередження про погане повітря — якщо індекс AQI вищий за поріг (раз на день).

Запускається за розкладом (GitHub Actions кожні 30 хв). Сам вирішує, чи час
щось публікувати, і пам'ятає, що вже опубліковано, у файлі state.json.

Змінні середовища:
  BOT_TOKEN      — токен бота від @BotFather
  CHAT_ID        — куди публікувати: @назва_каналу, або ваш числовий ID для тестів
  ALERTS_TOKEN   — токен alerts.in.ua (необов'язково: без нього блок тривог пропускається)
  DRY_RUN=1      — нічого не надсилати, лише надрукувати пост у лог
  FORCE=morning|weekly|air|news|cinema|fuel|outages|jokes|recipes|toasts|traffic|laws|report — примусово зібрати пост зараз (для перевірки)
  ADMIN_CHAT_ID  — ваш особистий чат: сповіщення про збої та щоденний звіт
  BIRTHDAYS      — дні народження для календаря (JSON, див. build_calendar)
"""

import html
import json
import re
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

BASE = Path(__file__).parent
CFG = json.loads((BASE / "config.json").read_text(encoding="utf-8"))
STATE_FILE = BASE / "state.json"
TZ = ZoneInfo(CFG["timezone"])

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("CHAT_ID", "").strip()
ALERTS_TOKEN = os.getenv("ALERTS_TOKEN", "").strip()
DRY_RUN = os.getenv("DRY_RUN", "").strip() in ("1", "true", "yes") or not BOT_TOKEN
FORCE = os.getenv("FORCE", "").strip().lower()
ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID", "").strip()   # ваш особистий чат: сюди йдуть збої та щоденний звіт
ERRLOG: list[str] = []                                   # помилки поточного запуску

HTTP = requests.Session()
HTTP.headers["User-Agent"] = "bucha-region-bot/1.0"
TIMEOUT = 20


# ───────────────────────────── утиліти ─────────────────────────────

def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def now_kyiv() -> datetime:
    return datetime.now(TZ)


def esc(s) -> str:
    return html.escape(str(s), quote=False)


def fmt_duration(td: timedelta) -> str:
    mins = int(round(td.total_seconds() / 60))
    h, m = divmod(mins, 60)
    if h and m:
        return f"{h} год {m} хв"
    if h:
        return f"{h} год"
    return f"{m} хв"


def plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


UA_WEEKDAYS = ["понеділок", "вівторок", "середа", "четвер", "пʼятниця", "субота", "неділя"]
UA_MONTHS_GEN = ["січня", "лютого", "березня", "квітня", "травня", "червня", "липня",
                 "серпня", "вересня", "жовтня", "листопада", "грудня"]


def ua_date(d: date) -> str:
    return f"{d.day} {UA_MONTHS_GEN[d.month - 1]}"


def err(task: str, e) -> None:
    """Записати помилку задачі: у лог і в список для сповіщення адміну."""
    print(f"✗ {task}: {e}", file=sys.stderr)
    ERRLOG.append(f"{task}: {str(e)[:300]}")


def send_admin(text: str) -> None:
    """Службове повідомлення вам особисто (не в канал)."""
    if DRY_RUN or not ADMIN_CHAT_ID:
        print("──── адміну ────\n" + text)
        return
    try:
        HTTP.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                  data={"chat_id": ADMIN_CHAT_ID, "text": text, "parse_mode": "HTML",
                        "disable_web_page_preview": "true"}, timeout=TIMEOUT)
    except Exception as e:
        print(f"[адмін] не вдалося надіслати: {e}", file=sys.stderr)


def mark_posted(state: dict, name: str, now: datetime) -> None:
    """Що й коли опубліковано сьогодні — для щоденного звіту."""
    log = state.get("posts_log") or {}
    if log.get("date") != now.date().isoformat():
        log = {"date": now.date().isoformat(), "items": {}}
    log["items"][name] = now.strftime("%H:%M")
    state["posts_log"] = log


def send_photo(png: bytes, caption: str, name: str = "calendar_preview.png") -> None:
    if DRY_RUN:
        (BASE / name).write_bytes(png)
        print(f"──── DRY RUN: фото ({name}) ────")
        print(caption)
        print("──────────────────────")
        return
    r = HTTP.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto",
                  data={"chat_id": CHAT_ID, "caption": caption, "parse_mode": "HTML"},
                  files={"photo": (name, png, "image/jpeg" if name.lower().endswith((".jpg", ".jpeg")) else "image/png")},
                  timeout=60)
    if not r.ok:
        raise RuntimeError(f"Telegram помилка {r.status_code}: {r.text[:300]}")


def send(text: str, silent: bool = False) -> None:
    if DRY_RUN:
        print("──── DRY RUN: пост" + (" (без звуку)" if silent else "") + " ────")
        print(text)
        print("──────────────────────")
        return
    if not CHAT_ID:
        raise RuntimeError("CHAT_ID не задано")
    r = HTTP.post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
        data={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML",
              "disable_web_page_preview": "true", "disable_notification": "true" if silent else "false"},
        timeout=TIMEOUT,
    )
    if not r.ok:
        raise RuntimeError(f"Telegram помилка {r.status_code}: {r.text[:300]}")


# ───────────────────────────── погода ─────────────────────────────

WMO = {
    0: ("☀️", "ясно"), 1: ("🌤", "переважно ясно"), 2: ("⛅️", "мінлива хмарність"),
    3: ("☁️", "хмарно"), 45: ("🌫", "туман"), 48: ("🌫", "туман з памороззю"),
    51: ("🌦", "легка мряка"), 53: ("🌦", "мряка"), 55: ("🌧", "сильна мряка"),
    56: ("🌧", "крижана мряка"), 57: ("🌧", "крижана мряка"),
    61: ("🌦", "невеликий дощ"), 63: ("🌧", "дощ"), 65: ("🌧", "сильний дощ"),
    66: ("🌧", "крижаний дощ"), 67: ("🌧", "сильний крижаний дощ"),
    71: ("🌨", "невеликий сніг"), 73: ("🌨", "сніг"), 75: ("❄️", "сильний сніг"),
    77: ("🌨", "снігова крупа"), 80: ("🌦", "короткочасний дощ"), 81: ("🌧", "зливи"),
    82: ("⛈", "сильні зливи"), 85: ("🌨", "короткочасний сніг"), 86: ("❄️", "сильний короткочасний сніг"),
    95: ("⛈", "гроза"), 96: ("⛈", "гроза з градом"), 99: ("⛈", "сильна гроза з градом"),
}


def get_weather() -> dict:
    p = CFG["weather_point"]
    r = HTTP.get("https://api.open-meteo.com/v1/forecast", params={
        "latitude": p["lat"], "longitude": p["lon"], "timezone": CFG["timezone"],
        "forecast_days": 1, "wind_speed_unit": "ms",
        "current": "temperature_2m,apparent_temperature,weather_code",
        "daily": ",".join([
            "weather_code", "temperature_2m_max", "temperature_2m_min",
            "precipitation_sum", "precipitation_probability_max",
            "wind_speed_10m_max", "wind_gusts_10m_max", "sunrise", "sunset",
        ]),
    }, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def weather_block(w: dict, with_sun: bool = True) -> str:
    d = {k: v[0] for k, v in w["daily"].items()}
    cur = w.get("current", {})
    icon, desc = WMO.get(int(d["weather_code"]), ("🌡", ""))
    # код погоди за день — це «найгірше, що можливе протягом доби»; якщо ймовірність опадів невелика — так і кажемо
    if int(d["weather_code"]) >= 51 and (d.get("precipitation_probability_max") or 0) < 50:
        desc = f"{desc} (можливо)"
    tmin, tmax = round(d["temperature_2m_min"]), round(d["temperature_2m_max"])
    lines = [f"{icon} <b>Погода:</b> {desc}, від {tmin:+d}° до {tmax:+d}°"]
    if cur:
        lines.append(f"Зараз {round(cur['temperature_2m']):+d}°, "
                     f"відчувається як {round(cur['apparent_temperature']):+d}°")
    rain_p = d.get("precipitation_probability_max")
    if rain_p is not None and rain_p >= 30:
        lines.append(f"☔️ Імовірність опадів {int(rain_p)}%"
                     + (f", до {d['precipitation_sum']:.0f} мм" if d["precipitation_sum"] >= 1 else ""))
    lines.append(f"💨 Вітер до {d['wind_speed_10m_max']:.0f} м/с, пориви до {d['wind_gusts_10m_max']:.0f} м/с")
    sr, ss = d["sunrise"][-5:], d["sunset"][-5:]
    if with_sun:
        lines.append(f"🌅 Схід {sr} · захід {ss}")

    ww = CFG["weather_warnings"]
    warn = []
    if d["wind_gusts_10m_max"] >= ww["gusts_ms"]:
        warn.append(f"сильні пориви вітру до {d['wind_gusts_10m_max']:.0f} м/с")
    if d["temperature_2m_max"] >= ww["heat_c"]:
        warn.append(f"спека до {tmax:+d}°")
    if d["temperature_2m_min"] <= ww["frost_c"]:
        warn.append(f"сильний мороз до {tmin:+d}°")
    if d["precipitation_sum"] >= ww["precip_mm"]:
        warn.append(f"сильні опади, до {d['precipitation_sum']:.0f} мм")
    if int(d["weather_code"]) in (95, 96, 99):
        warn.append("гроза")
    if warn:
        lines.append("⚠️ <b>Увага:</b> " + "; ".join(warn))
    return "\n".join(lines)


# ─────────────────────────── якість повітря ───────────────────────────

def get_air() -> dict:
    p = CFG["weather_point"]
    r = HTTP.get("https://air-quality-api.open-meteo.com/v1/air-quality", params={
        "latitude": p["lat"], "longitude": p["lon"], "timezone": CFG["timezone"],
        "current": "european_aqi,pm2_5,pm10",
    }, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()["current"]


def aqi_label(aqi: float) -> tuple[str, str, str]:
    """Європейський індекс якості повітря (AQI) → значок, опис, порада."""
    if aqi <= 20:
        return "🟢", "чисте", "можна сміливо провітрювати й гуляти"
    if aqi <= 40:
        return "🟢", "нормальне", "можна провітрювати"
    if aqi <= 60:
        return "🟡", "трохи забруднене", "людям з астмою чи алергією краще менше бути надворі"
    if aqi <= 80:
        return "🟠", "забруднене", "зачиніть вікна й скоротіть прогулянки"
    if aqi <= 100:
        return "🔴", "сильно забруднене", "зачиніть вікна, без потреби не виходьте надвір"
    return "🟣", "небезпечно забруднене", "залишайтеся вдома з зачиненими вікнами"


AIR_WARNED_IN_MORNING = False


def air_line(a: dict) -> str:
    global AIR_WARNED_IN_MORNING
    aqi = a.get("european_aqi")
    if aqi is None:
        return ""
    icon, label, advice = aqi_label(aqi)
    if aqi > CFG["air"]["aqi_threshold"]:
        AIR_WARNED_IN_MORNING = True
    return f"{icon} <b>Повітря {label}</b> — {advice}"


# ───────────────────────────── курс НБУ ─────────────────────────────

def nbu_rate(code: str, d: date) -> float | None:
    r = HTTP.get("https://bank.gov.ua/NBUStatService/v1/statdirectory/exchange",
                 params={"valcode": code, "date": d.strftime("%Y%m%d"), "json": ""},
                 timeout=TIMEOUT)
    r.raise_for_status()
    data = r.json()
    return float(data[0]["rate"]) if data else None


def currency_block(today: date) -> str:
    flags = {"USD": "🇺🇸", "EUR": "🇪🇺", "PLN": "🇵🇱", "GBP": "🇬🇧"}
    parts = []
    for code in CFG["currencies"]:
        now = nbu_rate(code, today)
        prev = nbu_rate(code, today - timedelta(days=1))
        if now is None:
            continue
        s = f"{flags.get(code, '')} {code} {now:.2f}"
        if prev:
            diff = now - prev
            if abs(diff) >= 0.005:
                s += f" ({'▲' if diff > 0 else '▼'}{abs(diff):.2f})"
        parts.append(s)
    return "💵 <b>Курс НБУ:</b> " + " · ".join(parts) if parts else ""


# ───────────────────────────── тривоги ─────────────────────────────

_alerts_cache: list | None = None


def _parse_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(TZ)


def is_relevant(a: dict) -> bool:
    """Тривога стосується нас, якщо оголошена: на всю область, на весь Бучанський район
    або саме в Бучанській / Ірпінській / Гостомельській громаді.
    (Тривоги в інших громадах району — Бородянка, Макарів тощо — не рахуємо.)"""
    ac = CFG["alerts"]
    if a.get("alert_type") != "air_raid":
        return False
    lt = a.get("location_type")
    title = str(a.get("location_title") or "").lower()
    if lt == "oblast":
        # лише тривога на всю Київську область; «м. Київ» теж має тип oblast, але це не наш регіон
        return ac.get("count_whole_oblast", True) and ac.get("oblast_title", "київська область") in title
    if lt == "raion":
        return any(w.lower() in title for w in ac["raion_words"])
    return any(w.lower() in title for w in ac["match_words"])


def get_alert_history() -> list[tuple[datetime, datetime | None]]:
    """Повітряні тривоги за ~місяць, що стосуються нашого району: список (початок, кінець)."""
    global _alerts_cache
    if _alerts_cache is not None:
        return _alerts_cache
    uid = CFG["alerts"]["oblast_uid"]
    r = HTTP.get(f"https://api.alerts.in.ua/v1/regions/{uid}/alerts/month_ago.json",
                 headers={"Authorization": f"Bearer {ALERTS_TOKEN}"}, timeout=TIMEOUT)
    r.raise_for_status()
    items = r.json().get("alerts", [])
    # історія може не містити тривог, що тривають просто зараз — додаємо активні
    active_ids = None
    try:
        ra = HTTP.get("https://api.alerts.in.ua/v1/alerts/active.json",
                      headers={"Authorization": f"Bearer {ALERTS_TOKEN}"}, timeout=TIMEOUT)
        ra.raise_for_status()
        active = ra.json().get("alerts", [])
        active_ids = {a.get("id") for a in active}
        seen = {a.get("id") for a in items}
        items += [a for a in active if a.get("id") not in seen]
    except Exception as e:
        print(f"[warn] active alerts: {e}", file=sys.stderr)
    # «незакриті» записи в історії, яких немає серед активних, — застарілі, не рахуємо їх як «триває»
    if active_ids is not None:
        items = [a for a in items if a.get("finished_at") or a.get("id") in active_ids]
    rel = [a for a in items if is_relevant(a) and a.get("started_at")]
    print(f"[тривоги] усього в історії: {len(items)}, наших: {len(rel)}")
    for a in sorted(rel, key=lambda x: x["started_at"])[-8:]:  # діагностика: останні наші тривоги
        print(f"   │ {a.get('location_type')}: {a.get('location_title')} · "
              f"{a.get('started_at')} → {a.get('finished_at') or 'триває'}")
    _alerts_cache = [(_parse_dt(a["started_at"]), _parse_dt(a.get("finished_at"))) for a in rel]
    return _alerts_cache


def merge_intervals(alerts, start: datetime, end: datetime):
    """Обрізає тривоги до вікна [start, end] і зливає ті, що перекриваються
    (напр. тривога по області + по району одночасно = одна тривога)."""
    iv = []
    for s, f in alerts:
        f = f or end  # ще триває
        s2, f2 = max(s, start), min(f, end)
        if f2 > s2:
            iv.append([s2, f2])
    iv.sort()
    merged = []
    for s, f in iv:
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], f)
        else:
            merged.append([s, f])
    return merged


def night_alerts_block(now: datetime) -> str:
    if not ALERTS_TOKEN:
        return ""
    h = CFG["morning"]["night_from_hour"]          # 0 = від початку доби (00:00), 22 = з 22:00 вчора
    start = now.replace(hour=h, minute=0, second=0, microsecond=0)
    if start > now:
        start -= timedelta(days=1)
    alerts = get_alert_history()
    merged = merge_intervals(alerts, start, now)
    active_now = any(s <= now and (f is None or f > now) for s, f in alerts)
    label = "Від початку доби" if h == 0 else f"З {h:02d}:00"
    if not merged:
        return f"🌙 <b>{label}</b> тривог не було"
    total = sum((f - s for s, f in merged), timedelta())
    n = len(merged)
    txt = (f"🌙 <b>{label}:</b> {n} {plural(n, 'тривога', 'тривоги', 'тривог')}, "
           f"загалом {fmt_duration(total)}")
    if active_now:
        txt += "\n🔴 <b>Тривога триває зараз</b>"
    return txt


# ───────────────────────────── пости ─────────────────────────────

def safe(fn, *args):
    """Виконує блок; якщо джерело недоступне — пропускає його, а не весь пост."""
    try:
        return fn(*args)
    except Exception as e:
        print(f"[warn] {fn.__name__}: {e}", file=sys.stderr)
        return ""


def greeting(now: datetime) -> str:
    h = now.hour
    if 5 <= h < 12:
        return "☀️ <b>Доброго ранку, громадо!</b>"
    if 12 <= h < 18:
        return "🌤 <b>Доброго дня, громадо!</b>"
    if 18 <= h < 23:
        return "🌆 <b>Доброго вечора, громадо!</b>"
    return "🌙 <b>Доброї ночі, громадо!</b>"


def namedays_line(d: date) -> str:
    """Іменини за новим церковним календарем (файл namedays.json)."""
    data = json.loads((BASE / "namedays.json").read_text(encoding="utf-8"))
    names = data.get(f"{d.month:02d}-{d.day:02d}")
    return f"🎂 <b>Іменини:</b> {esc(', '.join(names))}" if names else ""


UA_HISTORY = re.compile(
    r"україн|ки[їє]в|козак|гетьман|запорі[зж]|січ[іо]в|льв[іо]в|харк[іо]в|одес|дніпр|черніг|полтав|"
    r"буч[аіу]|ірпін|ірпен|гостомел|хмельницьк|шевченк|іван[аом]? франк|лес[іяю] українк|мазеп|сагайдачн|"
    r"чорнобил|крим|донбас|донецьк|луганськ|волин|галич|переяслав|житомир|вінниц|черкас|херсон|миколаїв|"
    r"ужгород|чернівц|тернопіл|луцьк|полісс|поділл|"
    r"(?<![а-яіїєґ])(оун|упа|унр|зунр|срср)(?![а-яіїєґ])", re.I)


def _wiki_clean(t: str) -> str:
    t = re.sub(r"<ref[^>]*/>|<ref[^>]*>.*?</ref>", "", t, flags=re.S)
    for _ in range(3):
        t = re.sub(r"\{\{[^{}]*\}\}", "", t)
    t = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", t)
    t = re.sub(r"\[https?://\S+\s*([^\]]*)\]", r"\1", t)
    t = re.sub(r"<[^>]+>", "", t).replace("'''", "").replace("''", "")
    return re.sub(r"\s+", " ", t).strip(" *:;")


def history_event(d: date) -> str:
    """Одна подія цього дня, пов'язана з Україною, з української Вікіпедії («Події»)."""
    title = f"{d.day}_{UA_MONTHS_GEN[d.month - 1]}"
    api = "https://uk.wikipedia.org/w/api.php"
    hdr = {"User-Agent": "bucha-region-bot/1.0 (Telegram channel; contact via GitHub)"}
    secs = HTTP.get(api, params={"action": "parse", "page": title, "prop": "sections", "format": "json"},
                    headers=hdr, timeout=TIMEOUT).json()["parse"]["sections"]
    idx = next((x["index"] for x in secs if x["line"].strip().startswith("Події")), None)
    if not idx:
        return ""
    wt = HTTP.get(api, params={"action": "parse", "page": title, "prop": "wikitext", "section": idx, "format": "json"},
                  headers=hdr, timeout=TIMEOUT).json()["parse"]["wikitext"]["*"]
    events = []
    for line in wt.splitlines():
        if not line.startswith("*"):
            continue
        t = _wiki_clean(line)
        m = re.match(r"^(\d{3,4})\s*(?:р\.)?\s*[—–-]+\s*(.+)$", t)
        if m and UA_HISTORY.search(m.group(2)) and 20 <= len(m.group(2)) <= 260:
            events.append((m.group(1), m.group(2).rstrip(".")))
    if not events:
        return ""
    year, text = events[(d.toordinal() * 7) % len(events)]      # стабільний вибір на день
    return f"{year} — {text[0].upper() + text[1:]}"


def day_length(sr: str, ss: str) -> str:
    try:
        h1, m1 = map(int, sr.split(":")); h2, m2 = map(int, ss.split(":"))
        mins = (h2 * 60 + m2) - (h1 * 60 + m1)
        return f"{mins // 60} год {mins % 60:02d} хв"
    except Exception:
        return ""


def build_calendar(now: datetime, w: dict | None) -> tuple[bytes, str]:
    import calendar_card as cc
    today = now.date()
    sr = ss = ""
    if w:
        sr, ss = w["daily"]["sunrise"][0][-5:], w["daily"]["sunset"][0][-5:]
    names = json.loads((BASE / "namedays.json").read_text(encoding="utf-8")).get(f"{today.month:02d}-{today.day:02d}")
    # дні народження зберігаються в секреті BIRTHDAYS (не в публічному репозиторії):
    # {"10-18": {"title": "День народження Мілани", "text": "привітання…"}, …}
    try:
        bd = json.loads(os.getenv("BIRTHDAYS", "") or "{}").get(f"{today.month:02d}-{today.day:02d}")
    except Exception as e:
        bd = None
        err("дні народження (секрет BIRTHDAYS)", e)
    bds = bd if isinstance(bd, list) else [bd] if bd else []
    # і з holidays.json → "birthdays": {"10-18": "Мілани"} — коротко: «Вітаємо!»
    who = cc.HOL.get("birthdays", {}).get(f"{today.month:02d}-{today.day:02d}")
    for n in (who if isinstance(who, list) else [who] if who else []):
        bds.append({"title": f"День народження {n}", "text": "Вітаємо! 🎉"})
    png, meta = cc.render(today, sr, ss, day_length(sr, ss), names, CFG["area_name"],
                          birthdays=[b["title"] for b in bds])
    hol = meta["holidays"]
    cap = [f"🗓 <b>{ua_date(today).capitalize()}, {UA_WEEKDAYS[today.weekday()]}</b>"]
    for b in bds:
        cap.append(f"🎂 <b>{esc(b['title'])}!</b> {esc(b.get('text', ''))}".strip())
    lines = ([f"🇺🇦 {esc(h)}" for h in hol["state"]] + [f"⛪️ {esc(h)}" for h in hol["church"]] +
             [f"🛠 {esc(h)}" for h in hol["professional"]] + [f"🌍 {esc(h)}" for h in hol.get("world", [])])
    if lines:
        cap.append("\n".join(lines))
    ev = safe(history_event, today)
    if ev:
        cap.append(f"📜 <b>Цей день в історії:</b> {esc(ev)}")
    if names and meta.get("names_cut"):
        cap.append(f"🎂 <b>Іменини:</b> {esc(', '.join(names))}")
    caption = "\n\n".join(cap)
    if len(caption) > 1000:                       # ліміт підпису до фото в Telegram — 1024 символи
        caption = caption[:990].rsplit("\n", 1)[0] + "\n…"
    return png, caption


def build_morning(now: datetime, w: dict | None = None, with_calendar: bool = False) -> str:
    today = now.date()
    head = (f"{greeting(now)}\n" + (esc(CFG['area_name']) if with_calendar else
            f"{UA_WEEKDAYS[today.weekday()].capitalize()}, {ua_date(today)} · {esc(CFG['area_name'])}"))
    if w is None:
        w = safe(get_weather)
    blocks = [
        safe(night_alerts_block, now),
        weather_block(w, with_sun=not with_calendar) if w else "",
        (air_line(a) if (a := safe(get_air)) else ""),
        safe(currency_block, today),
        "" if with_calendar else safe(namedays_line, today),
    ]
    body = "\n\n".join(b for b in blocks if b)
    if not body:
        raise RuntimeError("жодне джерело не відповіло — пост не публікуємо")
    return f"{head}\n\n{body}"


def build_weekly(now: datetime) -> str:
    if not ALERTS_TOKEN:
        raise RuntimeError("немає ALERTS_TOKEN")
    # попередній тиждень: понеділок 00:00 — понеділок 00:00
    this_monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    start, end = this_monday - timedelta(days=7), this_monday
    merged = merge_intervals(get_alert_history(), start, end)
    period = f"{ua_date(start.date())} — {ua_date((end - timedelta(days=1)).date())}"
    if not merged:
        return f"📊 <b>Тиждень {period}</b>\n\nЖодної повітряної тривоги в районі 🙏"

    total = sum((f - s for s, f in merged), timedelta())
    longest = max(merged, key=lambda x: x[1] - x[0])
    night = sum(1 for s, _ in merged if s.hour >= 22 or s.hour < 6)
    by_day = {}
    for s, f in merged:
        by_day.setdefault(s.date(), []).append(f - s)
    worst_day, worst = max(by_day.items(), key=lambda kv: sum(kv[1], timedelta()))
    n = len(merged)
    prev = merge_intervals(get_alert_history(), start - timedelta(days=7), start)
    prev_total = sum((f - s for s, f in prev), timedelta())

    lines = [
        f"📊 <b>Тривоги за тиждень</b>\n{period} · {esc(CFG['area_name'])}",
        "",
        f"🔔 {n} {plural(n, 'тривога', 'тривоги', 'тривог')}, загалом <b>{fmt_duration(total)}</b>",
        f"🌙 З них нічних: {night}",
        f"⏱ Найдовша: {fmt_duration(longest[1] - longest[0])} "
        f"({UA_WEEKDAYS[longest[0].weekday()]}, {longest[0]:%H:%M}–{longest[1]:%H:%M})",
        f"📅 Найважчий день: {UA_WEEKDAYS[worst_day.weekday()]} — {fmt_duration(sum(worst, timedelta()))}",
    ]
    if prev:
        diff = total - prev_total
        mins = int(diff.total_seconds() // 60)
        if abs(mins) >= 30:
            word = "більше" if mins > 0 else "менше"
            lines.append(f"📈 Це на {fmt_duration(abs(diff))} {word}, ніж минулого тижня")
    return "\n".join(lines)


def build_air_warning(a: dict) -> str:
    aqi = a["european_aqi"]
    icon, label, advice = aqi_label(aqi)
    return (f"{icon} <b>Увага: повітря {label}</b>\n{esc(CFG['area_name'])}\n\n"
            f"Рівень забруднення зараз {aqi:.0f} (норма — до 40).\n\n"
            f"Що робити: {advice}. Особливо це стосується дітей, "
            "літніх людей і тих, хто має проблеми з диханням.")


# ───────────────────────────── новини ─────────────────────────────

import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime


def fetch_news() -> list[dict]:
    nc = CFG["news"]
    r = HTTP.get("https://news.google.com/rss/search",
                 params={"q": nc["query"], "hl": "uk", "gl": "UA", "ceid": "UA:uk"},
                 timeout=TIMEOUT)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    items = []
    for it in root.iter("item"):
        src = it.find("source")
        source = (src.text or "").strip() if src is not None else ""
        source_url = src.get("url", "") if src is not None else ""
        title = (it.findtext("title") or "").strip()
        if source and title.endswith(" - " + source):
            title = title[: -len(source) - 3].strip()
        try:
            pub = parsedate_to_datetime(it.findtext("pubDate")).astimezone(TZ)
        except Exception:
            pub = None
        items.append({"title": title, "link": (it.findtext("link") or "").strip(),
                      "id": (it.findtext("guid") or it.findtext("link") or title).strip(),
                      "source": source, "source_url": source_url, "pub": pub})
    return items


def _words(t: str) -> set:
    return {w for w in re.findall(r"\w+", t.lower()) if len(w) > 3}


def similar(a: str, b: str) -> bool:
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return False
    return len(wa & wb) / len(wa | wb) >= 0.5


def select_news(items: list[dict], state: dict, now: datetime):
    """Повертає (відібрані, відкинуті з причиною)."""
    nc = CFG["news"]
    must = [re.compile(p, re.I) for p in nc["must_match"]]
    # стоп-слово = початок слова ("футбол" ловить "футболісти");
    # з пробілом у кінці ("гол ") — лише ціле слово (щоб не ловити "голова")
    stop = [re.compile(r"(?<!\w)" + re.escape(w.strip().lower()) + (r"\b" if w.endswith(" ") else ""))
            for w in nc["stop_words"]]
    seen = set(state.get("news_seen", []))
    recent_titles = [t for t, ts in state.get("news_recent", [])
                     if now.timestamp() - ts < 48 * 3600]
    picked, rejected = [], []
    for n in sorted(items, key=lambda x: x["pub"] or now):
        t, tl = n["title"], n["title"].lower()
        reason = None
        if n["id"] in seen:
            reason = "вже публікувалось"
        elif not n["pub"] or n["pub"].date() != now.date():
            reason = "не сьогодні"
        elif any(b in n["source_url"].lower() or b in n["source"].lower() for b in nc["blocked_sources"]):
            reason = "спортивне джерело"
        elif any(p.search(tl) for p in stop):
            reason = "спорт/стоп-слово"
        elif not any(p.search(t) for p in must):
            reason = "місто не в заголовку"
        elif any(similar(t, x) for x in recent_titles + [p["title"] for p in picked]):
            reason = "дубль"
        if reason:
            rejected.append((n, reason))
        else:
            picked.append(n)
    return picked, rejected


def format_news(n: dict) -> str:
    when = f" · {n['pub']:%H:%M}" if n["pub"] else ""
    return (f"📰 <b>{esc(n['title'])}</b>\n"
            f"{esc(n['source'])}{when}\n"
            f'<a href="{html.escape(n["link"], quote=True)}">Читати →</a>')


def run_news(state: dict, now: datetime) -> None:
    nc = CFG["news"]
    today = now.date().isoformat()
    picked, rejected = select_news(fetch_news(), state, now)

    if FORCE == "news":  # режим перегляду: показати, що відібрано і чому відкинуто
        print(f"\n=== ВІДІБРАНО: {len(picked)} ===")
        for n in picked:
            print(f"✅ [{n['pub']:%d.%m %H:%M}] {n['title']}  — {n['source']}")
        print(f"\n=== ВІДКИНУТО: {len(rejected)} ===")
        for n, why in rejected:
            ts = f"{n['pub']:%d.%m %H:%M}" if n["pub"] else "?"
            print(f"❌ ({why}) [{ts}] {n['title']}  — {n['source']}")
        print()
        if DRY_RUN:
            return

    if state.get("news_day") != today:
        state["news_day"], state["news_today"] = today, 0
    left = min(nc["max_per_run"], nc["max_per_day"] - state.get("news_today", 0))
    seen = state.setdefault("news_seen", [])
    recent = state.setdefault("news_recent", [])
    for n in picked[:max(left, 0)]:
        send(format_news(n))
        seen.append(n["id"])
        recent.append([n["title"], now.timestamp()])
        state["news_today"] = state.get("news_today", 0) + 1
        print(f"✓ новина: {n['title']}")
    state["news_seen"] = seen[-500:]
    state["news_recent"] = [x for x in recent if now.timestamp() - x[1] < 48 * 3600]


# ───────────────────────────── кіно ─────────────────────────────

from html.parser import HTMLParser

TIME_RE = re.compile(r"^\s*([01]?\d|2[0-3]):[0-5]\d\s*$")
DATE_RE = re.compile(r"(\d{1,2})\s+(січ|лют|бер|кві|тра|чер|лип|сер|вер|жов|лис|гру)\w*", re.I)
FMT_RE = re.compile(r"^\s*(2D|3D|4DX|IMAX|ScreenX)\s*$", re.I)
MONTH_BY_PREFIX = {p: i + 1 for i, p in enumerate(
    ["січ", "лют", "бер", "кві", "тра", "чер", "лип", "сер", "вер", "жов", "лис", "гру"])}


class VkinoParser(HTMLParser):
    """Іде по сторінці кінотеатру vkino.com.ua згори вниз:
    посилання на фільм (/show/...) задає поточний фільм, текст із датою — поточну дату,
    посилання з текстом «ГГ:ХХ» — сеанс поточного фільму на поточну дату."""

    def __init__(self, today: date):
        super().__init__()
        self.today = today
        self.film = None
        self.fmt = ""
        self.day = None          # дата блоку розкладу (None = ще не траплялась)
        self.a_href = None
        self.a_text = []
        self.result: dict[str, set] = {}
        self.time_links = 0

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.a_href = dict(attrs).get("href", "") or ""
            self.a_text = []

    def handle_endtag(self, tag):
        if tag != "a" or self.a_href is None:
            return
        text = " ".join("".join(self.a_text).split())
        href, self.a_href = self.a_href, None
        if TIME_RE.match(text):
            self.time_links += 1
            if self.film and (self.day is None or self.day == self.today):
                label = self.film + (f" ({self.fmt.upper()})" if self.fmt.upper() == "3D" else "")
                self.result.setdefault(label, set()).add(text.strip().zfill(5))
        elif "/show/" in href and text:
            self.film, self.fmt = text, ""
        else:
            self._check_text(text)

    def handle_data(self, data):
        if self.a_href is not None:
            self.a_text.append(data)
        else:
            self._check_text(data)

    def _check_text(self, data):
        if FMT_RE.match(data):
            self.fmt = data.strip()
            return
        m = DATE_RE.search(data)
        if m and len(data.strip()) < 40:
            try:
                self.day = date(self.today.year, MONTH_BY_PREFIX[m.group(2)[:3].lower()], int(m.group(1)))
            except ValueError:
                pass


def get_cinema_today(url: str, today: date) -> dict[str, list]:
    r = HTTP.get(url, timeout=TIMEOUT)
    r.raise_for_status()
    p = VkinoParser(today)
    p.feed(r.text)
    print(f"[кіно] {url}: знайдено посилань-сеансів {p.time_links}, фільмів на сьогодні {len(p.result)}")
    return {f: sorted(t) for f, t in p.result.items()}


def build_cinema(now: datetime) -> str:
    today = now.date()
    parts = []
    for c in CFG["cinema"]["cinemas"]:
        try:
            films = get_cinema_today(c["url"], today)
        except Exception as e:
            print(f"[warn] кіно {c['name']}: {e}", file=sys.stderr)
            continue
        # лише сеанси, що ще попереду
        films = {f: [t for t in ts if t > f"{now:%H:%M}"] for f, ts in films.items()}
        films = {f: ts for f, ts in films.items() if ts}
        if not films:
            continue
        lines = [f"📍 <b>{esc(c['name'])}</b>"]
        for f, ts in sorted(films.items(), key=lambda kv: kv[1][0]):
            lines.append(f"• {esc(f)} — {', '.join(ts)}")
        lines.append(f'<a href="{html.escape(c["url"], quote=True)}">Квитки та деталі →</a>')
        parts.append("\n".join(lines))
    if not parts:
        raise RuntimeError("не вдалося отримати розклад жодного кінотеатру")
    head = f"🎬 <b>Кіно сьогодні</b> · {UA_WEEKDAYS[today.weekday()]}, {ua_date(today)}"
    return head + "\n\n" + "\n\n".join(parts)


# ───────────────────────────── пальне ─────────────────────────────

class TableParser(HTMLParser):
    """Збирає всі рядки всіх таблиць сторінки як списки тексту клітинок."""
    def __init__(self):
        super().__init__()
        self.rows, self.row, self.cell = [], None, None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            self.cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None and self.row is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if self.row:
                self.rows.append(self.row)
            self.row = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)


NUM_RE = re.compile(r"\d{2,3}[.,]\d{1,2}")


FUEL_META = {"minfin_updated": ""}


def get_wog_station(station_id: int) -> dict:
    """Ціни на конкретній АЗК WOG з відкритого API мережі: {пальне: ціна}. Беремо звичайне пальне, не Mustang."""
    r = HTTP.get(f"https://api.wog.ua/fuel_stations/{station_id}", timeout=TIMEOUT)
    r.raise_for_status()
    out = {}
    for f in r.json().get("data", {}).get("fuels", []):
        name, brand, price = str(f.get("name", "")), str(f.get("brand", "")).lower(), f.get("price")
        if not price or "mustang" in brand:
            continue
        key = {"95": "А-95", "ДП": "ДП", "ГАЗ": "Газ"}.get(name.upper() if name != "95" else "95")
        if key and key not in out:
            out[key] = round(price / 100, 2)
    return out


UA_HEADERS = {"Accept-Language": "uk",
              "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}


def _num(v) -> float | None:
    m = NUM_RE.search(str(v))
    return float(m.group().replace(",", ".")) if m else None


def site_okko() -> dict:
    """OKKO: API сайту okko.ua — коди A-95, DP (звичайне, не Pulls), SPBT (газ)."""
    j = HTTP.get("https://www.okko.ua/api/uk/fuels", headers=UA_HEADERS, timeout=TIMEOUT).json()
    found = {}
    def walk(o):
        if isinstance(o, list):
            for x in o: walk(x)
        elif isinstance(o, dict):
            if "price" in o and "fuel_code" in o:
                found.setdefault(str(o["fuel_code"]).upper(), _num(o["price"]))
            for x in o.values(): walk(x)
    walk(j)
    return {k: v for k, v in {"А-95": found.get("A-95"), "ДП": found.get("DP"), "Газ": found.get("SPBT")}.items() if v}


def site_upg() -> dict:
    """UPG: головна upg.ua — у коді сторінки є JSON «objmap» з цінами (A-95, EURO DIESEL, Газ)."""
    h = HTTP.get("https://upg.ua/", headers=UA_HEADERS, timeout=TIMEOUT).text
    m = re.search(r"var\s+objmap\s*=\s*(\{.*?\});", h, re.S)
    if not m:
        return {}
    fuels = {str(f.get("Title", "")).upper(): _num(f.get("Price")) for f in json.loads(m.group(1)).get("FuelsAsArray", [])}
    return {k: v for k, v in {"А-95": fuels.get("A-95"), "ДП": fuels.get("EURO DIESEL") or fuels.get("ДП"),
                              "Газ": fuels.get("ГАЗ")}.items() if v}


def site_klo() -> dict:
    """KLO: головна klo.ua — блоки «general-price-item» (А-95, Diesel Euro, Газ)."""
    h = HTTP.get("https://www.klo.ua/", headers=UA_HEADERS, timeout=TIMEOUT).text
    items = {html.unescape(t).strip().lower(): _num(v) for t, v in re.findall(
        r'general-price-item__title">\s*([^<]+?)\s*</div>\s*<div class="general-price-item__value">\s*([^<]+)</div>', h)}
    return {k: v for k, v in {"А-95": items.get("а-95"), "ДП": items.get("diesel euro"), "Газ": items.get("газ")}.items() if v}


def site_wog(station_id: int) -> dict:
    return get_wog_station(station_id)


SITE_PARSERS = {"okko": site_okko, "upg": site_upg, "klo": site_klo}


def get_fuel_prices() -> dict:
    """{мережа: {пальне: ціна}} з таблиці цін за мережами."""
    fc = CFG["fuel"]
    r = HTTP.get(fc["url"], timeout=TIMEOUT, headers={
        "Accept-Language": "uk",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"})
    r.raise_for_status()
    gap = r"(?:\s|&nbsp;|&#160;|\xa0|<[^>]+>)*"          # між словами можуть бути теги й нерозривні пробіли
    m_upd = re.search(r"оновлення:" + gap + r"(\d{2}\.\d{2})\.\d{4}" + gap + r"(\d{1,2}:\d{2})", r.text)
    FUEL_META["minfin_updated"] = f"{m_upd.group(1)} {m_upd.group(2)}" if m_upd else ""
    p = TableParser()
    p.feed(r.text)
    cols, header_len = None, 0
    result = {}
    for row in p.rows:
        low = [c.lower() for c in row]
        # рядок-заголовок: шукаємо, в якій колонці яке пальне
        found = {}
        for fuel, aliases in fc["fuels"].items():
            for i, c in enumerate(low):
                # "а-95" не має збігтися з "а-95+" / "а-95 преміум"
                # колонка підходить, якщо в заголовку є ключове слово, але це не преміум-версія
                if any(a in c for a in aliases) and not any(x in c for x in ("+", "прем", "prem", "плюс")) \
                        and len(c) < 25:
                    found[fuel] = i
                    break
        if len(found) >= 2:
            cols, header_len = found, len(row)
            continue
        if not cols or not row:
            continue
        # назва мережі — у першій клітинці з літерами (перед нею може бути логотип чи номер)
        name = next((c for c in low if re.search(r"[a-zа-яіїє]", c)), "")
        net = next((n for n, al in fc["networks"].items() if any(a in name for a in al)), None)
        if not net or net in result:
            continue
        # якщо в рядку даних більше клітинок, ніж у заголовку (логотип, номер тощо),
        # вирівнюємо колонки по правому краю
        shift = len(row) - header_len
        prices = {}
        for fuel, i in cols.items():
            j = i + shift
            if 0 <= j < len(row) and (m := NUM_RE.search(row[j])):
                v = float(m.group().replace(",", "."))
                lo, hi = fc["sane"][fuel]
                if lo <= v <= hi:
                    prices[fuel] = v
                else:
                    print(f"[пальне] підозріла ціна {net} {fuel}={v}, пропускаю")
        if prices:
            result[net] = prices
    print(f"[пальне] рядків у таблицях: {len(p.rows)}, колонки: {cols}, мереж знайдено: {list(result)}")
    for row in p.rows[:12]:  # для діагностики: як виглядає таблиця
        print("   │ " + " | ".join(row)[:160])
    return result


def build_fuel(now: datetime, prices: dict, prev: dict, source: dict | None = None, evening: bool = False) -> str:
    fuels = list(CFG["fuel"]["fuels"])
    source = source or {}
    changes = []
    w = max(len(n) for n in prices) + 2
    lines = [" " * w + "".join(f"{f:>8}" for f in fuels)]
    for net in CFG["fuel"]["networks"]:
        if net not in prices:
            continue
        cells = ""
        for f in fuels:
            v = prices[net].get(f)
            cells += f"{v:8.2f}" if v else f"{'—':>8}"
            old = prev.get(net, {}).get(f)
            if v and old and abs(v - old) >= 0.01:
                d = v - old
                changes.append(f"{'🔺' if d > 0 else '🔻'} {net}, {f}: {'+' if d > 0 else '−'}{abs(d):.2f} грн")
        star = "*" if source.get(net) == "minfin" else ""
        lines.append(f"{net + star:<{w}}{cells}")
    title = "Ціни на пальне ввечері" if evening else "Ціни на пальне"
    txt = (f"⛽️ <b>{title}</b> · {ua_date(now.date())}\n"
           f"<pre>{esc(chr(10).join(lines))}</pre>")
    if changes:
        txt += "\n<b>Зміни:</b>\n" + "\n".join(changes)
    elif prev:
        txt += "\nЦіни без змін ✅"
    note = "грн за літр · ціни з сайтів мереж"
    if any(v == "minfin" for v in source.values()):
        note += " · * дані Мінфіну" + (f" на {FUEL_META['minfin_updated']}" if FUEL_META.get("minfin_updated") else "")
    txt += f"\n<i>{note}</i>"
    return txt


def run_fuel(state: dict, now: datetime) -> None:
    """Ціни з офіційних сайтів мереж (основне джерело). Якщо сайт мережі не відповів —
    беремо її ціни з таблиці Мінфіну. Перевіряємо при кожному запуску у вікні годин
    і публікуємо, щойно щось змінилось (і щопонеділка)."""
    fc = CFG["fuel"]
    today = now.date().isoformat()
    prices, source, errs = {}, {}, []
    for net, cfg in fc.get("sites", {}).items():
        try:
            if cfg.get("type") == "wog":
                p = site_wog(cfg["station"])
            else:
                p = SITE_PARSERS[cfg["type"]]()
            p = {f: v for f, v in p.items() if fc["sane"][f][0] <= v <= fc["sane"][f][1]}
            if len(p) >= 2:
                prices[net], source[net] = p, "site"
            else:
                errs.append(f"{net}: на сайті знайдено замало цін {p}")
        except Exception as e:
            errs.append(f"{net}: {e}")
    missing = [n for n in fc["networks"] if n not in prices]
    if missing:
        try:
            mf = get_fuel_prices()
            for n in missing:
                if mf.get(n):
                    prices[n], source[n] = mf[n], "minfin"
        except Exception as e:
            errs.append(f"Мінфін: {e}")
    for e in errs:
        print(f"[пальне] {e}", file=sys.stderr)
    print(f"[пальне] джерела: {source}; ціни: {prices}")
    state["fuel_sources"] = {"date": today, "src": source, "errs": errs[:5]}
    if len(prices) < 2:
        raise RuntimeError("ціни отримано менше ніж для 2 мереж: " + "; ".join(errs))

    prev = state.get("fuel_last", {})
    # порівнюємо лише мережі, які вдалось отримати зараз
    changed = any(prices[n] != prev.get(n) for n in prices)
    posted_today = state.get("last_fuel_post") == today
    weekly = now.weekday() in fc["always_weekdays"] and not posted_today
    # вечірній пост — щодня, навіть без змін (config: fuel.evening_hour)
    eh = fc.get("evening_hour")
    evening = eh is not None and now.hour >= eh and state.get("last_fuel_evening") != today
    if FORCE == "fuel" or changed or weekly or evening or (not fc["only_if_changed"] and not posted_today):
        send(build_fuel(now, prices, prev, source, evening=evening and not changed))
        print("✓ пальне")
        if not FORCE and not DRY_RUN:
            mark_posted(state, "пальне", now)
        if not FORCE:
            state["fuel_last"] = {**prev, **prices}
            state["last_fuel_post"] = today
            if eh is not None and now.hour >= eh:
                state["last_fuel_evening"] = today
    else:
        print("пальне: без змін, пост не потрібен")
    state["last_fuel"] = today



# ───────────────────────────── графіки відключень ─────────────────────────────
# Дані ДТЕК Київські регіональні електромережі у готовому вигляді з відкритих джерел
# (Світлобот, hasshowl, zkolesnyk). Графік однаковий для всієї області й залежить від черги за адресою.

OUT_OFF = {"no": (0, 60), "first": (0, 30), "second": (30, 60)}
OUT_MAYBE = {"maybe": (0, 60), "mfirst": (0, 30), "msecond": (30, 60)}


def _hm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def _out_line(hours: dict) -> str:
    """Години однієї черги → «06:00–07:00, 13:30–17:30» (можливі відключення — з позначкою)."""
    def spans(kinds):
        out = []
        for i in range(1, 25):
            k = kinds.get(hours.get(str(i), "yes"))
            if not k:
                continue
            a, b = (i - 1) * 60 + k[0], (i - 1) * 60 + k[1]
            if out and out[-1][1] == a:
                out[-1][1] = b
            else:
                out.append([a, b])
        return [f"{_hm(a)}–{_hm(b)}" for a, b in out]
    parts = spans(OUT_OFF) + [f"можливо {x}" for x in spans(OUT_MAYBE)]
    return ", ".join(parts)


def _light(v: str) -> str:
    """Скільки годин зі світлом за добу (можливі відключення не віднімаємо) → «💡 21,5 год · »."""
    off = 0
    for part in v.split(", "):
        m = re.fullmatch(r"(\d\d):(\d\d)–(\d\d):(\d\d)", part)
        if m:
            a, b = int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])
            off += b - a
    h = (24 * 60 - off) / 60
    return (f"💡 {h:g}".replace(".", ",") + " год · ") if off else ""


OUT_RAW: dict = {}          # сирі дані по годинах (для картинки), заповнює get_outages
OUT_NOTICE: dict = {"text": ""}


SLOT2HOUR = {(0, 0): "yes", (1, 1): "no", (1, 0): "first", (0, 1): "second",
             (2, 2): "maybe", (2, 0): "mfirst", (0, 2): "msecond", (1, 2): "no", (2, 1): "no"}


def _days_from_fact(fact: dict) -> dict:
    """DisconSchedule.fact (сайт ДТЕК) → {дата: {черга: {"1".."24": стан}}}."""
    out = {}
    for ts, groups in (fact.get("data") or {}).items():
        day = datetime.fromtimestamp(int(ts), TZ).date().isoformat()
        out[day] = {q.replace("GPV", ""): h for q, h in groups.items()}
    return out


def _from_zkolesnyk(oc: dict, now: datetime) -> tuple[dict, str, str]:
    r = HTTP.get(oc["url"], timeout=TIMEOUT)
    r.raise_for_status()
    d = r.json()
    checked = _parse_dt(d.get("fetched_at"))
    if not checked or now - checked.astimezone(TZ) > timedelta(hours=oc.get("max_age_hours", 6)):
        raise RuntimeError(f"дані застарілі (остання перевірка {d.get('fetched_at')})")
    raw = {}
    for day, groups in (d.get("days") or {}).items():
        raw[day] = {q: {str(h + 1): SLOT2HOUR.get((int(sl[2 * h]), int(sl[2 * h + 1])), "no") for h in range(24)}
                    for q, sl in groups.items()}
    return raw, str(d.get("dtek_updated") or ""), d.get("notice") or ""


SB_BASE = "https://raw.githubusercontent.com/Svitlobot-official/timetables/main/"
SB_SLOT = {0: "yes", 1: "no", 2: "first", 3: "second"}
OUT_SRC: dict = {"name": ""}   # звідки взято графік — для підпису (Світлобот вимагає згадки, CC BY 4.0)


def _from_svitlobot(oc: dict, now: datetime) -> tuple[dict, str, str]:
    """Відкриті дані Світлобота (CC BY 4.0): kyiv_oblast/<черга>.json, 24 години на день."""
    region = oc.get("svitlobot_region", "kyiv_oblast")
    idx = HTTP.get(SB_BASE + "index.json", timeout=TIMEOUT)
    idx.raise_for_status()
    files = [g["file"] for g in idx.json().get("groups", []) if g.get("region") == region]
    if not files:
        raise RuntimeError(f"немає регіону {region}")
    raw, src_upd = {}, []
    for f in files:
        r = HTTP.get(SB_BASE + f, timeout=TIMEOUT)
        r.raise_for_status()
        g = r.json()
        src_upd.append(g.get("source_updated_at") or g.get("updated_at") or "")
        for day in g.get("days") or []:
            sl = day.get("slots")
            if sl and len(sl) == 24:
                raw.setdefault(day["date"], {})[g["group"]] = {str(h + 1): SB_SLOT.get(int(v), "no") for h, v in enumerate(sl)}
    today = now.date().isoformat()
    if today not in raw:
        raise RuntimeError("немає графіка на сьогодні")
    raw = {d: q for d, q in raw.items() if d >= today}
    last = max((x for x in src_upd if x), default="")
    dt_ = _parse_dt(last)
    upd = dt_.astimezone(TZ).strftime("%d.%m.%Y %H:%M") if dt_ else ""
    return raw, upd, ""


def _from_hasshowl(oc: dict, now: datetime) -> tuple[dict, str, str]:
    """hasshowl/outage-schedules-ua — формат outage-data-ua (fact.data), один файл на область."""
    r = HTTP.get(oc.get("hasshowl_url", "https://raw.githubusercontent.com/hasshowl/outage-schedules-ua/data/kyiv-region.json"),
                 timeout=TIMEOUT)
    r.raise_for_status()
    d = r.json()
    raw = _days_from_fact(d.get("fact") or {})
    today = now.date().isoformat()
    if today not in raw:
        raise RuntimeError("немає графіка на сьогодні")
    raw = {k: v for k, v in raw.items() if k >= today}
    return raw, str((d.get("fact") or {}).get("update") or ""), ""


def get_outages(oc: dict, now: datetime) -> tuple[dict, str]:
    """→ ({"2026-12-05": {"1.1": "09:30–11:30, …", "1.2": ""}}, "05.12.2026 09:22"). Порожній рядок — без відключень.
    Джерела по черзі: Світлобот (відкриті дані) → hasshowl → zkolesnyk."""
    errs = []
    for name, fn in (("Світлобот", lambda: _from_svitlobot(oc, now)),
                     ("hasshowl", lambda: _from_hasshowl(oc, now)),
                     ("zkolesnyk", lambda: _from_zkolesnyk(oc, now))):
        try:
            raw, upd, notice = fn()
            if not raw:
                raise RuntimeError("порожньо")
            print(f"[відключення] джерело: {name}, оновлено {upd}, дні: {', '.join(sorted(raw))}")
            break
        except Exception as e:
            errs.append(f"{name}: {e}")
            print(f"[відключення] {name} не спрацював: {e}")
    else:
        raise RuntimeError("; ".join(errs))
    OUT_SRC["name"] = name
    OUT_NOTICE["text"] = notice
    days = {}
    for day, qs in raw.items():
        OUT_RAW[day] = qs
        days[day] = {q: _out_line(qs[q]) for q in sorted(qs, key=lambda x: [int(n) for n in x.split(".")])}
    return days, upd


def build_outages(d: date, now: datetime, sched: dict, upd: str, prev: dict | None = None) -> str:
    when = "сьогодні" if d == now.date() else "завтра" if d == now.date() + timedelta(days=1) else ""
    title = f"{when}, {ua_date(d)}" if when else ua_date(d)
    if prev is None:
        head = f"💡 <b>Графік відключень на {title}</b>"
        rows = [f"<code>{q}</code>  {_light(v)}{v or 'без відключень'}" for q, v in sched.items()]
    elif not any(sched.values()):
        head = f"💡 <b>Графіки відключень на {when or title} скасовано</b>"
        rows = []
    else:
        head = f"⚡️ <b>Графік відключень на {when or title} змінено</b>"
        rows = []
        for q, v in sched.items():
            hours = v or "без відключень"
            if prev.get(q, "") != v:
                hours = f"<b>{hours}</b>"                                    # змінені черги — жирним
            rows.append(f"<code>{q}</code>  {_light(v)}{hours}")
        rows += ["", "<b>Жирним</b> — черги, для яких години змінились."]
    foot = "Буча · Ірпінь · Гостомель — графік за чергами однаковий для всієї області.\n"
    via = " (через <a href=\"https://svitlobot.in.ua\">Світлобот</a>)" if OUT_SRC.get("name") == "Світлобот" else ""
    foot += f"Дані ДТЕК{via}{', оновлено ' + upd[:16] if upd else ''}. Свою чергу шукайте за адресою на " \
            f"<a href=\"https://www.dtek-krem.com.ua/ua/shutdowns\">сайті ДТЕК</a>."
    return head + ("\n\n" + "\n".join(rows) if rows else "") + "\n\n" + foot


def send_outages(d: date, now: datetime, sched: dict, upd: str, prev: dict | None = None) -> None:
    """Пост про графік: картинкою (якщо ввімкнено outages.image) з текстом у підписі."""
    text = build_outages(d, now, sched, upd, prev)
    raw = OUT_RAW.get(d.isoformat())
    if not CFG["outages"].get("image", True) or not raw or (prev is not None and not any(sched.values())):
        send(text)                                    # «скасовано» — без картинки
        return
    import outage_card
    changed = {q for q, v in sched.items() if prev is not None and prev.get(q, "") != v}
    title = "Графік відключень змінено" if prev is not None else "Графік відключень"
    png = outage_card.render(d, raw, title, upd, changed, CFG["area_name"],
                             via="Світлобот" if OUT_SRC.get("name") == "Світлобот" else "")
    # під картинкою — лише заголовок і рядок про дані: усі години вже на картинці.
    # Щоб повернути повний список годин у підписі — config.json → outages → "caption": "full"
    if CFG["outages"].get("caption", "short") != "full" or len(text) > 1000:   # ліміт підпису — 1024 символи
        text = text.split("\n\n")[0] + "\n\n" + text.split("\n\n")[-1]
    send_photo(png, text, f"outages_preview_{d.isoformat()}.png")


def run_outages(state: dict, now: datetime) -> None:
    oc = CFG["outages"]
    days, upd = get_outages(oc, now)
    today, tomorrow = now.date(), now.date() + timedelta(days=1)
    if FORCE == "outages":
        for d in (today, tomorrow):
            if d.isoformat() in days:
                send_outages(d, now, days[d.isoformat()], upd)
        return
    st = {k: v for k, v in (state.get("outages") or {}).items() if k >= today.isoformat()}
    if "outages_morning" not in state and today.isoformat() in st:
        state["outages_morning"] = today.isoformat()   # перший запуск нової версії: сьогодні графік уже був
    for d in (today, tomorrow):
        key = d.isoformat()
        sched = days.get(key)
        if sched is None:
            continue
        prev = st.get(key)
        mh = oc.get("morning_hour")
        if d == today and mh is not None and state.get("outages_morning") != key:
            # ранковий пост «на сьогодні» — щодня о mh, навіть якщо графік уже був увечері
            if now.hour < mh:
                continue                     # до ранку не публікуємо й зміни — усе піде одним ранковим постом
            state["outages_morning"] = key
            st[key] = sched
            if not any(sched.values()):
                continue                     # сьогодні без відключень — мовчимо
            send_outages(d, now, sched, upd)
            if not DRY_RUN:
                mark_posted(state, "відключення", now)
            print(f"✓ відключення {key} (ранок)")
            continue
        if prev is None:
            # графік на завтра публікуємо ввечері; на сьогодні — одразу, якщо ще не публікували
            if d == tomorrow and now.hour < oc.get("tomorrow_hour", 18):
                continue
            if not any(sched.values()):
                if d == today:
                    st[key] = sched          # сьогодні без відключень — мовчимо, але стежимо за змінами
                continue
            send_outages(d, now, sched, upd)
        elif prev != sched:
            if not oc.get("changes", True):
                st[key] = sched
                continue
            send_outages(d, now, sched, upd, prev)
        else:
            continue
        st[key] = sched
        if not DRY_RUN:
            mark_posted(state, "відключення", now)
        print(f"✓ відключення {key}")
    state["outages"] = st



# ───────────────────────────── анекдот дня ─────────────────────────────
# Анекдоти — у jokes.json (порядок уже перемішано так, щоб схожі не йшли поруч).
# Ідемо по черзі без повторів; коли список закінчиться — публікації припиняються, доки не допишете нові.
# У дні з відключеннями першими беремо жарти про світло (light: true), в інші дні їх бережемо.

def pick_joke(state: dict, now: datetime) -> dict | None:
    jokes = json.loads((BASE / CFG["jokes"].get("file", "jokes.json")).read_text(encoding="utf-8"))
    used = set(state.get("jokes_used") or [])
    avail = [j for j in jokes if j["id"] not in used]
    if not avail:                                       # усе вже було — не повторюємо, просто мовчимо
        return None
    dark = any((state.get("outages") or {}).get(now.date().isoformat(), {}).values())
    pref = [j for j in avail if j.get("light") == dark]
    return (pref or avail)[0] if avail else None


def run_jokes(state: dict, now: datetime) -> None:
    j = pick_joke(state, now)
    if not j:
        print("· анекдоти закінчились — допишіть нові в jokes.json")
        return
    send(f"😄 <b>Анекдот дня</b>\n\n{esc(j['text'])}")
    if not FORCE:
        used = set(state.get("jokes_used") or [])
        state["jokes_used"] = sorted(used | {j["id"]})
        state["last_joke"] = now.date().isoformat()
        if not DRY_RUN:
            mark_posted(state, "анекдот", now)
    print(f"✓ анекдот №{j['id']}")



# ───────────────────────────── дорога до Києва (TomTom) ─────────────────────────────
# Час у дорозі з урахуванням заторів. Ключ — секрет TOMTOM_KEY (безкоштовний план Freemium).
TOMTOM_KEY = os.getenv("TOMTOM_KEY", "").strip()


def tomtom_route(a: str, b: str) -> dict:
    url = f"https://api.tomtom.com/routing/1/calculateRoute/{a}:{b}/json"
    r = HTTP.get(url, params={"key": TOMTOM_KEY, "traffic": "true", "computeTravelTimeFor": "all",
                              "departAt": "now", "routeType": "fastest"}, timeout=TIMEOUT)
    if r.status_code != 200:
        raise RuntimeError(f"TomTom {r.status_code}: {r.text[:200]}")
    return r.json()["routes"][0]["summary"]


def build_traffic(now: datetime, rows: list) -> str:
    lines = []
    for name, s in rows:
        t = round(s["travelTimeInSeconds"] / 60)
        delay = round(s.get("trafficDelayInSeconds", 0) / 60)
        lines.append(f"• {esc(name)}: <b>{t} хв</b>" + (f" (+{delay} через затори)" if delay >= 2 else " — без заторів"))
    return f"🚗 <b>Дорога до Києва</b> · {now:%H:%M}\n\n" + "\n".join(lines)


def run_traffic(state: dict, now: datetime) -> None:
    if not TOMTOM_KEY:
        raise RuntimeError("немає секрету TOMTOM_KEY")
    rows = []
    for rt in CFG["traffic"]["routes"]:
        s = tomtom_route(rt["from"], rt["to"])
        rows.append((rt["name"], s))
        if FORCE == "traffic":       # тест: усе, що віддав TomTom
            print(f"[traffic] {rt['name']}: {s.get('lengthInMeters')} м, зараз {s.get('travelTimeInSeconds')} с, "
                  f"затримка {s.get('trafficDelayInSeconds')} с, без заторів {s.get('noTrafficTravelTimeInSeconds')} с, "
                  f"історично {s.get('historicTrafficTravelTimeInSeconds')} с, live {s.get('liveTrafficIncidentsTravelTimeInSeconds')} с")
    send(build_traffic(now, rows))
    print("✓ дорога")



# ───────────────────────────── кухня без світла ─────────────────────────────
# Рецепти — у recipes.json, по черзі без повторів (коли закінчаться — рубрика мовчить).
# Якщо завтра довго без світла — беремо рецепт «поки є світло» (cat: prep) з поясненням.
# Взимку частіше гаряче: газ і термос. Пости — без звуку.

REC_CAT = {"gas": "🔥 на газовій плитці", "thermos": "🫙 у термосі, без плити", "nocook": "🥗 без готування",
           "prep": "⚡ поки є світло", "nofridge": "🧊 без холодильника", "station": "🔋 на зарядній станції"}


def _max_off_hours(day_iso: str) -> float:
    raw = OUT_RAW.get(day_iso) or {}
    w = {"no": 1, "first": .5, "second": .5}
    return max((sum(w.get(v, 0) for v in h.values()) for h in raw.values()), default=0)


def pick_recipe(state: dict, now: datetime) -> tuple[dict | None, str]:
    recs = json.loads((BASE / CFG["recipes"].get("file", "recipes.json")).read_text(encoding="utf-8"))
    used = set(state.get("recipes_used") or [])
    avail = [r for r in recs if r["id"] not in used]
    if not avail:
        return None, ""
    tomorrow = (now.date() + timedelta(days=1)).isoformat()
    off = _max_off_hours(tomorrow)
    if off >= CFG["recipes"].get("prep_if_off_hours", 12):
        prep = [r for r in avail if r["cat"] == "prep"]
        if prep:
            return prep[0], f"Завтра до {off:g} год без світла — ось що приготувати заздалегідь, поки воно є."
    if now.month in (11, 12, 1, 2, 3) and not state.get("last_recipe_hot"):   # взимку — через раз гаряче
        hot = [r for r in avail if r["cat"] in ("gas", "thermos")]
        if hot:
            return hot[0], ""
    return avail[0], ""


def build_recipe(r: dict, lead: str = "") -> str:
    steps = "\n".join(f"{i}. {esc(t)}" for i, t in enumerate(r["steps"], 1))
    return (f"🍲 <b>Кухня без світла</b>\n"
            + (f"<i>{esc(lead)}</i>\n" if lead else "")
            + f"\n<b>{esc(r['title'])}</b> · {REC_CAT.get(r['cat'], '')}\n\n"
            f"⏱ {esc(r['time'])}\n🧺 {esc(r['ingredients'])}\n\n{steps}\n\n💡 {esc(r['tip'])}")


def run_recipes(state: dict, now: datetime) -> None:
    r, lead = pick_recipe(state, now)
    if not r:
        print("· рецепти закінчились — допишіть нові в recipes.json")
        return
    send(build_recipe(r, lead), silent=True)
    if not FORCE:
        state["recipes_used"] = sorted(set(state.get("recipes_used") or []) | {r["id"]})
        state["last_recipe"] = now.date().isoformat()
        state["last_recipe_hot"] = r["cat"] in ("gas", "thermos")
        if not DRY_RUN:
            mark_posted(state, "рецепт", now)
    print(f"✓ рецепт №{r['id']}")



# ───────────────────────────── тост вихідного дня ─────────────────────────────
# Тости — у toasts.json, по черзі без повторів; щосуботи, без звуку. Закінчились — рубрика мовчить.

def run_toasts(state: dict, now: datetime) -> None:
    toasts = json.loads((BASE / CFG["toasts"].get("file", "toasts.json")).read_text(encoding="utf-8"))
    used = set(state.get("toasts_used") or [])
    avail = [t for t in toasts if t["id"] not in used]
    if not avail:
        print("· тости закінчились — допишіть нові в toasts.json")
        return
    t = avail[0]
    send(f"🥂 <b>Тост вихідного дня</b>\n\n{esc(t['text'])}\n\n<i>Гарних вихідних, громадо!</i>", silent=True)
    if not FORCE:
        state["toasts_used"] = sorted(used | {t["id"]})
        state["last_toast"] = now.date().isoformat()
        if not DRY_RUN:
            mark_posted(state, "тост", now)
    print(f"✓ тост №{t['id']}")


# ───────────────────── кошик тижня ─────────────────────

def run_basket(state: dict, now: datetime) -> None:
    import basket
    bc = CFG["basket"]
    items, status = basket.collect(bc)
    for ch, st in status.items():
        print(f"[кошик] {ch}: {st}")
    sel = basket.pick(items, bc, now.date())
    chains = [c for c in ["АТБ", *bc.get("zakaz_stores", {})] if any(x["chain"] == c for v in sel.values() for x in v)]
    if sum(len(v) for v in sel.values()) < bc.get("min_items", 8):
        raise RuntimeError(f"замало товарів для поста ({sum(len(v) for v in sel.values())})")
    send(basket.build(sel, now, chains))
    if not FORCE:
        state["last_basket"] = now.date().isoformat()
        if not DRY_RUN:
            mark_posted(state, "кошик", now)
    print(f"✓ кошик тижня: {', '.join(f'{k} {len(v)}' for k, v in sel.items())}")


# ───────────────────── укази й постанови ─────────────────────

def _walk_records(obj, out):
    """Шукає в JSON будь-якої будови словники, схожі на документ (є назва й ідентифікатор)."""
    if isinstance(obj, dict):
        keys = {k.lower() for k in obj}
        if keys & {"nazva", "title", "name", "назва"} and keys & {"nreg", "dokid", "id", "n_reg"}:
            out.append(obj)
        for v in obj.values():
            _walk_records(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _walk_records(v, out)


def _pick(d: dict, *names):
    for k, v in d.items():
        if k.lower() in names and v:
            return str(v)
    return ""


def fetch_rada_docs() -> list[dict]:
    lc = CFG["laws"]
    ua = "OpenData"
    try:
        t = HTTP.get(lc["rada_token_url"], timeout=TIMEOUT, headers={"User-Agent": "OpenData"})
        if t.ok:
            ua = t.json().get("token") or ua
            print("[укази] токен Ради отримано")
    except Exception as e:
        print(f"[укази] токен не отримано ({e}), пробую з User-Agent OpenData")
    for url in lc["rada_list_urls"]:
        try:
            r = HTTP.get(url, timeout=TIMEOUT, headers={"User-Agent": ua})
            print(f"[укази] {url} → {r.status_code}, {len(r.content)} байт")
            if not r.ok:
                continue
            data = r.json()
        except Exception as e:
            print(f"[укази] {url}: {e}")
            continue
        recs = []
        _walk_records(data, recs)
        print(f"[укази] записів знайдено: {len(recs)}")
        if recs:
            print("[укази] приклад запису:", json.dumps(recs[0], ensure_ascii=False)[:400])
        docs = []
        for d in recs:
            nreg = _pick(d, "nreg", "n_reg")
            docs.append({
                "id": nreg or _pick(d, "dokid", "id"),
                "title": _pick(d, "nazva", "title", "name", "назва"),
                "meta": json.dumps(d, ensure_ascii=False).lower(),
                "date": _pick(d, "orgdat", "date", "data", "datа"),
                "link": f"https://zakon.rada.gov.ua/laws/show/{nreg}" if nreg else "",
            })
        if docs:
            return docs
    return []


class PresidentDocsParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.href, self.text, self.docs = None, [], []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            h = dict(attrs).get("href", "") or ""
            if re.search(r"/documents/\d{3,}", h):
                self.href, self.text = h, []

    def handle_data(self, data):
        if self.href is not None:
            self.text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.href is not None:
            t = " ".join("".join(self.text).split())
            if len(t) > 8:
                m = re.search(r"/documents/(\d+?)(\d{4})-", self.href)
                num = f"{m.group(1)}/{m.group(2)}" if m else ""
                link = self.href if self.href.startswith("http") else "https://www.president.gov.ua" + self.href
                self.docs.append({"id": "pres-" + (num or link), "title": t, "num": num,
                                  "meta": ("указ президента " + t).lower(), "date": "", "link": link})
            self.href = None


def fetch_president_docs() -> list[dict]:
    r = HTTP.get(CFG["laws"]["president_url"], timeout=TIMEOUT, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124 Safari/537.36"})
    r.raise_for_status()
    p = PresidentDocsParser()
    p.feed(r.text)
    print(f"[укази] сайт Президента: документів {len(p.docs)}")
    return p.docs


def kw_match(text: str, kw: str) -> bool:
    """Ключ із кількох слів ("воєнн стан") збігається, якщо в тексті є всі ці основи слів."""
    return all(part in text for part in kw.split())


def classify_doc(d: dict):
    """Повертає (видавець, тема) або None, якщо документ нецікавий."""
    lc = CFG["laws"]
    text = (d["title"] + " " + d["meta"]).lower()
    pub = next((p for p, al in lc["publishers"].items() if any(a in text for a in al)), None)
    if not pub:
        return None
    if any(kw_match(text, x) for x in lc["exclude"]):
        return None
    title = d["title"].lower()
    topic = next((t for t, kws in lc["topics"].items() if any(kw_match(title, k) for k in kws)), None)
    return (pub, topic) if topic else None


def run_laws(state: dict, now: datetime) -> None:
    lc = CFG["laws"]
    docs = []
    try:
        docs = fetch_rada_docs()
    except Exception as e:
        print(f"[укази] API Ради: {e}")
    if not docs:
        print("[укази] API Ради не дав даних — беру укази з сайту Президента")
        docs = fetch_president_docs()
    seen = set(state.get("laws_seen", []))
    picked, skipped = [], 0
    for d in docs:
        if not d["id"] or d["id"] in seen:
            continue
        c = classify_doc(d)
        if c:
            picked.append((d, *c))
        else:
            skipped += 1
    print(f"[укази] нових документів: {len(picked) + skipped}, з них за темами: {len(picked)}")
    for d, pub, topic in picked:
        print(f"   ✅ {topic} | {pub} | {d['title'][:120]}")

    if picked:
        lines = [f"📜 <b>Важливі рішення тижня</b>\n<i>укази Президента й постанови Уряду, що стосуються кожного</i>"]
        for d, pub, topic in picked[: lc["max_items"]]:
            icon = topic.split()[0]
            who = "Указ Президента" if pub == "Президент" else "Постанова Кабміну"
            link = f' · <a href="{html.escape(d["link"], quote=True)}">текст</a>' if d["link"] else ""
            lines.append(f"{icon} <b>{esc(d['title'])}</b>\n{who}{link}")
        send("\n\n".join(lines))
        print("✓ укази")
        if not FORCE and not DRY_RUN:
            mark_posted(state, "укази", now)
    else:
        print("[укази] важливих документів немає — пост не публікую")

    if not FORCE:
        state["laws_seen"] = (list(seen) + [d["id"] for d in docs if d["id"]])[-2000:]
        state["last_laws"] = now.date().isoformat()


# ───────────────────────────── розклад ─────────────────────────────

# ───────────────────── самоконтроль: збої та щоденний звіт ─────────────────────

def notify_errors(state: dict, now: datetime) -> None:
    log = [x for x in state.get("errlog", []) if now.timestamp() - x[0] < 7 * 86400]
    sent = state.get("err_sent", {})
    fresh = []
    for e in ERRLOG:
        log.append([now.timestamp(), e])
        key = e.split(":")[0]
        if now.timestamp() - sent.get(key, 0) >= 6 * 3600:
            sent[key] = now.timestamp()
            fresh.append(e)
    state["errlog"] = log[-60:]
    state["err_sent"] = sent
    if fresh and not FORCE:
        send_admin("⚠️ <b>Бот: збій</b> · " + now.strftime("%d.%m %H:%M") + "\n\n" +
                   "\n".join(f"• {esc(x)}" for x in fresh) +
                   "\n\n<i>Та сама помилка повториться в сповіщенні не раніше ніж за 6 год.</i>")


def build_report(state: dict, now: datetime) -> str:
    today = now.date().isoformat()
    rc = CFG.get("monitor", {})
    L = [f"📋 <b>Звіт бота</b> · {ua_date(now.date())}"]
    # пости за день
    items = (state.get("posts_log") or {}).get("items", {}) if (state.get("posts_log") or {}).get("date") == today else {}
    expect = ["ранковий пост"] + (["кіно"] if CFG.get("cinema", {}).get("enabled") else [])
    posts = [f"{'✅' if n in items else '❌'} {n}" + (f" {items[n]}" if n in items else " — не вийшов") for n in expect]
    posts += [f"✅ {n} {t}" for n, t in items.items() if n not in expect]
    L.append("\n<b>Пости сьогодні:</b>\n" + "\n".join(posts))
    # пальне: звідки взялись ціни
    fs = state.get("fuel_sources") or {}
    if fs.get("date") == today:
        src = " · ".join(f"{n} {'✅' if v == 'site' else '⚠️Мінфін'}" for n, v in fs.get("src", {}).items())
        L.append(f"\n⛽️ <b>Пальне</b> (перевірка {state.get('last_fuel', '?')}): {src}")
        if fs.get("errs"):
            L.append("   " + "; ".join(esc(e) for e in fs["errs"][:3]))
    else:
        L.append("\n⛽️ <b>Пальне:</b> ❌ сьогодні жодної перевірки")
    # воркер тривог
    url = rc.get("worker_url")
    if url:
        try:
            st = HTTP.get(url.rstrip("/") + "/status", timeout=TIMEOUT).json()
            hb = st.get("hb") or {}
            age = (now.timestamp() * 1000 - hb.get("t", 0)) / 60000 if hb.get("t") else None
            b = st.get("stan_bota") or {}
            line = "🛰 <b>Воркер тривог:</b> "
            line += (f"✅ працює (остання відмітка {int(age)} хв тому)" if age is not None and age < 90
                     else "❌ немає відміток роботи понад 1,5 год — перевірте Cloudflare")
            line += f"\n   Тривог за день: {b.get('count', '?')}" + (" · 🔴 зараз триває" if b.get("active") else "")
            if hb.get("err"):
                line += f"\n   Остання помилка: {esc(str(hb['err'])[:150])}"
            L.append("\n" + line)
            ps = HTTP.get(url.rstrip("/") + "/ps", timeout=TIMEOUT).json()
            L.append("📡 <b>Джерела руху загроз:</b> " + " · ".join(
                f"{ch} {'✅ ' + str(v.get('povidomlen')) if v.get('povidomlen') else '❌ ' + esc(str(v.get('pomylka', 'порожньо'))[:60])}"
                for ch, v in ps.items()))
        except Exception as e:
            L.append(f"\n🛰 <b>Воркер тривог:</b> ❌ не відповідає ({esc(str(e)[:120])})")
    # помилки за добу
    errs = [x for x in state.get("errlog", []) if now.timestamp() - x[0] < 86400] + [[now.timestamp(), e] for e in ERRLOG]
    if errs:
        L.append(f"\n⚠️ <b>Помилок за добу: {len(errs)}</b>\n" + "\n".join(
            f"• {datetime.fromtimestamp(t, TZ):%H:%M} {esc(e[:150])}" for t, e in errs[-5:]))
    else:
        L.append("\n✅ Помилок за добу не було")
    return "\n".join(L)


# ───────────────────────────── головна ─────────────────────────────

def main() -> int:
    now = now_kyiv()
    today = now.date().isoformat()
    state = load_state()
    print(f"Запуск {now:%Y-%m-%d %H:%M} ({CFG['timezone']}), dry_run={DRY_RUN}, force={FORCE or '-'}")
    errors = 0

    # 0. Разові святкові пости (config.json → special_posts): у час «at» або впродовж window_hours після нього
    for sp in CFG.get("special_posts", []):
        at = datetime.fromisoformat(sp["at"]).replace(tzinfo=TZ)
        done = set(state.get("special_done") or [])
        if FORCE == "special" or (not FORCE and sp["id"] not in done
                                  and at <= now < at + timedelta(hours=sp.get("window_hours", 3))):
            try:
                img = (BASE / sp["image"]).read_bytes()
                send_photo(img, sp["caption"], name=Path(sp["image"]).name)
                if not FORCE and not DRY_RUN:
                    state["special_done"] = sorted(done | {sp["id"]})
                    mark_posted(state, "святковий пост", now)
                print(f"✓ святковий пост {sp['id']}")
            except Exception as e:
                errors += 1
                err("святковий пост", e)

    # 1. Ранковий пост
    m = CFG["morning"]
    due = not FORCE and m["hour"] <= now.hour < m["latest_hour"] and state.get("last_morning") != today
    if FORCE == "morning" or due:
        try:
            w = safe(get_weather)
            cal_ok = False
            if CFG.get("calendar", {}).get("enabled", True):
                try:
                    png, cap = build_calendar(now, w)
                    send_photo(png, cap)
                    cal_ok = True
                    print("✓ відривний календар")
                except Exception as e:
                    err("відривний календар", e)
            send(build_morning(now, w, with_calendar=cal_ok))
            if not FORCE:
                state["last_morning"] = today
                if AIR_WARNED_IN_MORNING:  # попередження вже було в ранковому пості
                    state["last_air"] = today
            print("✓ ранковий пост")
            if not FORCE and not DRY_RUN:
                mark_posted(state, "ранковий пост", now)
        except Exception as e:
            errors += 1
            err("ранковий пост", e)

    # 2. Тижнева статистика
    wk = CFG["weekly"]
    week_id = f"{now.isocalendar().year}-W{now.isocalendar().week}"
    due = (not FORCE and ALERTS_TOKEN and now.weekday() == wk["weekday"] and wk["hour"] <= now.hour < wk["latest_hour"]
           and state.get("last_weekly") != week_id)
    if FORCE == "weekly" or due:
        try:
            send(build_weekly(now))
            if not FORCE:
                state["last_weekly"] = week_id
            print("✓ тижнева статистика")
            if not FORCE and not DRY_RUN:
                mark_posted(state, "тижнева статистика", now)
        except Exception as e:
            errors += 1
            err("тижнева статистика", e)

    # 3. Попередження про якість повітря
    ac = CFG["air"]
    if FORCE == "air" or (not FORCE and ac["enabled"] and (ac["from_hour"] <= now.hour <= ac["to_hour"]
                                             and state.get("last_air") != today)):
        try:
            a = get_air()
            aqi = a.get("european_aqi")
            print(f"AQI зараз: {aqi}")
            if aqi is not None and (aqi > ac["aqi_threshold"] or FORCE == "air"):
                send(build_air_warning(a))
                if not FORCE:
                    state["last_air"] = today
                print("✓ попередження про повітря")
                if not FORCE and not DRY_RUN:
                    mark_posted(state, "повітря", now)
        except Exception as e:
            errors += 1
            err("якість повітря", e)

    # 4. Новини громади
    nc = CFG.get("news", {})
    if FORCE == "news" or (not FORCE and nc.get("enabled") and nc["from_hour"] <= now.hour < nc["to_hour"]):
        try:
            run_news(state, now)
        except Exception as e:
            errors += 1
            err("новини", e)

    # 5. Кіно
    cc = CFG.get("cinema", {})
    due = (not FORCE and cc.get("enabled") and now.weekday() in cc["weekdays"]
           and cc["hour"] <= now.hour < cc["latest_hour"] and state.get("last_cinema") != today)
    if FORCE == "cinema" or due:
        try:
            send(build_cinema(now))
            if not FORCE:
                state["last_cinema"] = today
            print("✓ кіно")
            if not FORCE and not DRY_RUN:
                mark_posted(state, "кіно", now)
        except Exception as e:
            errors += 1
            err("кіно", e)

    # 6. Ціни на пальне
    fc = CFG.get("fuel", {})
    due = not FORCE and fc.get("enabled") and fc["hour"] <= now.hour < fc["latest_hour"]
    if FORCE == "fuel" or due:
        try:
            run_fuel(state, now)
        except Exception as e:
            errors += 1
            err("пальне", e)

    # 6а. Графіки відключень світла (ДТЕК)
    oc = CFG.get("outages", {})
    due = not FORCE and oc.get("enabled") and oc.get("from_hour", 6) <= now.hour < oc.get("to_hour", 23)
    if FORCE == "outages" or due:
        try:
            run_outages(state, now)
        except Exception as e:
            errors += 1
            err("відключення", e)

    # 6б. Анекдот дня
    jc = CFG.get("jokes", {})
    due = (not FORCE and jc.get("enabled") and jc["hour"] <= now.hour < jc.get("latest_hour", 23)
           and state.get("last_joke") != today)
    if FORCE == "jokes" or due:
        try:
            run_jokes(state, now)
        except Exception as e:
            errors += 1
            err("анекдот", e)

    # 6в. Дорога до Києва (поки лише ручна перевірка: force=traffic)
    tc = CFG.get("traffic", {})
    due = (not FORCE and tc.get("enabled") and now.weekday() < 5 and now.hour in tc.get("hours", [])
           and state.get("last_traffic") != today + now.strftime("%H"))
    if FORCE == "traffic" or due:
        try:
            run_traffic(state, now)
            if not FORCE:
                state["last_traffic"] = today + now.strftime("%H")
        except Exception as e:
            errors += 1
            err("дорога", e)

    # 6г. Кухня без світла (після графіків — щоб знати, скільки завтра без світла)
    rc_ = CFG.get("recipes", {})
    due = (not FORCE and rc_.get("enabled") and now.weekday() in rc_.get("weekdays", [])
           and rc_["hour"] <= now.hour < rc_.get("latest_hour", 22) and state.get("last_recipe") != today)
    if FORCE == "recipes" or due:
        try:
            if not OUT_RAW and CFG.get("outages", {}).get("enabled"):
                safe(get_outages, CFG["outages"], now)          # підтягнути графік на завтра
            run_recipes(state, now)
        except Exception as e:
            errors += 1
            err("рецепт", e)

    # 6д. Тост вихідного дня (субота)
    tc_ = CFG.get("toasts", {})
    due = (not FORCE and tc_.get("enabled") and now.weekday() == tc_.get("weekday", 5)
           and tc_["hour"] <= now.hour < tc_.get("latest_hour", 22) and state.get("last_toast") != today)
    if FORCE == "toasts" or due:
        try:
            run_toasts(state, now)
        except Exception as e:
            errors += 1
            err("тост", e)

    # 6е. Кошик тижня (п'ятниця)
    bk_ = CFG.get("basket", {})
    due = (not FORCE and bk_.get("enabled") and now.weekday() == bk_.get("weekday", 4)
           and bk_["hour"] <= now.hour < bk_.get("latest_hour", 21) and state.get("last_basket") != today)
    if FORCE == "basket" or due:
        try:
            run_basket(state, now)
        except Exception as e:
            errors += 1
            err("кошик", e)

    # 7. Укази й постанови (щотижневий дайджест)
    lc = CFG.get("laws", {})
    due = (not FORCE and lc.get("enabled") and now.weekday() == lc["weekday"]
           and lc["hour"] <= now.hour < lc["latest_hour"] and state.get("last_laws") != today)
    if FORCE == "laws" or due:
        try:
            run_laws(state, now)
        except Exception as e:
            errors += 1
            err("укази", e)

    # 8. Щоденний звіт вам особисто
    rc = CFG.get("monitor", {})
    due = (not FORCE and rc.get("enabled") and rc.get("report_hour") is not None and rc["report_hour"] <= now.hour < rc.get("report_latest", 23)
           and state.get("last_report") != today)
    if FORCE == "report" or due:
        try:
            send_admin(build_report(state, now))
            if not FORCE:
                state["last_report"] = today
            print("✓ звіт")
        except Exception as e:
            err("звіт", e)

    # 9. Збої — одразу вам особисто (та сама помилка не частіше ніж раз на 6 год); вмикається в config.json → monitor.enabled
    if rc.get("enabled"):
        notify_errors(state, now)

    if not (DRY_RUN and FORCE):
        save_state(state)
    return 1 if errors and FORCE else 0


if __name__ == "__main__":
    sys.exit(main())
