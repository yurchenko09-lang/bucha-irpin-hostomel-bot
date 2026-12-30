"""Пробний запуск «Кошика тижня»: лише перевіряє, чи віддають сайти АТБ, Сільпо й Новус
сторінки акцій нашому боту на GitHub. Нічого не публікує, нічого не зберігає в репозиторії.
Захист від ботів не обходимо: якщо сайт не пускає — просто фіксуємо це в лозі."""
import json, re, html
import requests

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
      "Accept-Language": "uk-UA,uk;q=0.9"}
MEAT = re.compile(r"свин|ялов|тел[яи]|кур|індич|фарш|філе|стегн|гоміл|крил|ковбас|сосиск|сардельк|шинк|бекон|"
                  r"балик|паштет|риб|оселед|скумбр|лосос|форел|хек|минта|тунець|кревет|кальмар|мідії|ікра", re.I)


def text_of(s: str) -> str:
    s = re.sub(r"<(script|style|svg)[\s\S]*?</\1>", " ", s, flags=re.I)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def probe(name: str, url: str, **kw):
    print(f"\n===== {name}: {url}")
    try:
        r = requests.get(url, headers=UA, timeout=30, **kw)
    except Exception as e:
        print(f"  ✗ помилка з'єднання: {e}")
        return None
    body = r.text
    title = re.search(r"<title[^>]*>([^<]*)", body, re.I)
    print(f"  код {r.status_code}, {len(body)} символів, тип {r.headers.get('content-type', '')[:40]}")
    print(f"  заголовок: {title.group(1).strip()[:120] if title else '—'}")
    low = body.lower()
    for mark in ("captcha", "cloudflare", "incapsula", "access denied", "just a moment", "blocked"):
        if mark in low:
            print(f"  ⚠ на сторінці є «{mark}» — можливо, захист від ботів")
    return r


def show_prices(t: str, n: int = 8):
    hits = re.findall(r"([А-ЯІЇЄҐA-Z«][^₴]{5,90}?)\s(\d{1,5}[.,]\d{2})\s*грн", t)
    print(f"  знайдено цін «… NN.NN грн»: {len(hits)}")
    meat = [h for h in hits if MEAT.search(h[0])]
    print(f"  з них м'ясо/риба/ковбаса: {len(meat)}")
    for nm, pr in (meat or hits)[:n]:
        print(f"    • {nm.strip()[-70:]} — {pr} грн")


# АТБ
for u in ("https://www.atbmarket.com/promo/economy", "https://www.atbmarket.com/catalog/economy"):
    r = probe("АТБ", u)
    if r is not None and r.ok:
        show_prices(text_of(r.text))

# Сільпо
r = probe("Сільпо", "https://silpo.ua/offers")
if r is not None and r.ok:
    show_prices(text_of(r.text))
    m = re.search(r'<script id="(?:serverApp-state|ng-state)"[^>]*>([\s\S]{0,400})', r.text)
    print("  дані Angular у сторінці:", "є" if m else "немає")

# Новус (через zakaz.ua)
r = probe("Новус", "https://novus.zakaz.ua/uk/promotions/")
if r is not None and r.ok:
    show_prices(text_of(r.text))
r = probe("zakaz.ua API (список магазинів)", "https://stores-api.zakaz.ua/stores/")
if r is not None and r.ok:
    try:
        st = r.json()
        nov = [s for s in st if "novus" in json.dumps(s, ensure_ascii=False).lower()]
        print(f"  магазинів усього {len(st)}, Новус: {len(nov)}")
        for s in nov[:5]:
            print("   ", s.get("id"), s.get("name"), (s.get("address") or {}).get("city") if isinstance(s.get("address"), dict) else s.get("city"))
        if nov:
            sid = nov[0].get("id")
            p = probe("zakaz.ua API (акції Новус)", f"https://stores-api.zakaz.ua/stores/{sid}/products/promotion/?page=1")
            if p is not None and p.ok:
                j = p.json()
                items = j.get("results") if isinstance(j, dict) else j
                print(f"  ключі: {list(j)[:10] if isinstance(j, dict) else 'список'}; товарів на сторінці: {len(items or [])}")
                for it in (items or [])[:6]:
                    print("    •", it.get("title"), it.get("price"), it.get("discount", {}) if isinstance(it.get("discount"), dict) else "")
    except Exception as e:
        print("  не JSON:", e)
print("\nГотово. Нічого не опубліковано.")
