"""
Власний «знімач» графіка ДТЕК КРЕМ (Київська область) — запасне джерело.
Сайт dtek-krem.com.ua захищений від роботів, тому відкриваємо його справжнім браузером
(Playwright + Google Chrome, який уже встановлений на серверах GitHub Actions)
і беремо графік, який сторінка сама кладе у змінну DisconSchedule.fact.

Формат DisconSchedule.fact: {"data": {"<unix-час доби>": {"GPV1.1": {"1": "yes"|"no"|"first"|"second"|"maybe"|..., ... "24": ...}}},
                             "update": "29.12.2026 10:02", "today": <unix>}
"""
import json
import re

URL = "https://www.dtek-krem.com.ua/ua/shutdowns"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def scrape(timeout_s: int = 60) -> dict:
    """→ {"fact": {...}, "notice": "текст банера", "title": "..."}; виняток, якщо графік не знайдено."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome", headless=True,
                                        args=["--disable-blink-features=AutomationControlled"])
        except Exception:
            browser = p.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled"])
        ctx = browser.new_context(locale="uk-UA", user_agent=UA, viewport={"width": 1366, "height": 900})
        page = ctx.new_page()
        page.goto(URL, wait_until="domcontentloaded", timeout=timeout_s * 1000)
        fact = None
        for _ in range(8):                       # захист сайту інколи перезавантажує сторінку — чекаємо
            page.wait_for_timeout(3000)
            try:
                fact = page.evaluate("() => (window.DisconSchedule && window.DisconSchedule.fact) || null")
            except Exception:
                fact = None
            if fact and fact.get("data"):
                break
        html = page.content()
        title = page.title()
        notice = ""
        try:
            notice = page.evaluate("""() => {
                const sel = ['.m-attention__text', '[class*="attention"]', '[class*="Attention"]', '.alert'];
                for (const s of sel) { const e = document.querySelector(s);
                    if (e && e.innerText && e.innerText.trim().length > 20) return e.innerText.trim(); }
                return ''; }""")
        except Exception:
            pass
        browser.close()
    if not fact or not fact.get("data"):
        m = re.search(r"DisconSchedule\.fact\s*=\s*(\{.*?\})\s*[;\n<]", html, re.S)
        if m:
            fact = json.loads(m.group(1))
    if not fact or not fact.get("data"):
        raise RuntimeError(f"графік на сторінці не знайдено (заголовок сторінки: «{title}», {len(html)} символів)")
    return {"fact": fact, "notice": notice, "title": title}


if __name__ == "__main__":                       # ручна перевірка: python dtek_scrape.py
    r = scrape()
    f = r["fact"]
    print("title:", r["title"]); print("update:", f.get("update")); print("notice:", r["notice"][:200])
    for ts, g in f["data"].items():
        print(ts, list(g)[:3], json.dumps(g.get("GPV1.1"), ensure_ascii=False)[:200])
