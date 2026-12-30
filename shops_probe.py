"""Пробний запуск «Кошика тижня» (крок 2): дивимось будову сторінки АТБ і відповіді zakaz.ua для Новуса.
Нічого не публікує. Захист від ботів не обходимо (Сільпо віддає перевірку Cloudflare — його не чіпаємо)."""
import json, re
import requests

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
      "Accept-Language": "uk-UA,uk;q=0.9"}

print("===== АТБ")
r = requests.get("https://www.atbmarket.com/promo/economy", headers=UA, timeout=30)
h = r.text
print("код", r.status_code, len(h))
for cls in ("catalog-item", "product-price", "catalog-item__title", "data-price", "itemprop=\"price\"", "application/ld+json"):
    print(f"  «{cls}»: {h.count(cls)}")
i = h.find("catalog-item")
if i < 0:
    i = h.find("грн")
snip = re.sub(r"\s+", " ", h[max(0, i - 200): i + 2200])
for k in range(0, len(snip), 300):
    print("  |", snip[k:k + 300])
pages = sorted(set(int(x) for x in re.findall(r"[?&]page=(\d+)", h)))
print("  сторінки:", pages[-3:] if pages else "—")

print("\n===== Новус (zakaz.ua API)")
r = requests.get("https://stores-api.zakaz.ua/stores/48201029/products/promotion/?page=1",
                 headers={**UA, "Accept": "application/json"}, timeout=30)
print("код", r.status_code)
j = r.json()
print("  тип:", type(j).__name__, "| ключі:", list(j)[:12] if isinstance(j, dict) else len(j))
items = j.get("results") if isinstance(j, dict) else j
print("  count:", j.get("count") if isinstance(j, dict) else "—", "| на сторінці:", len(items or []))
if items:
    print("  ключі товару:", list(items[0])[:40])
    print("  приклад:", json.dumps(items[0], ensure_ascii=False)[:1500])
    for it in items[:15]:
        print("   •", it.get("title"), "|", it.get("price"), "|", it.get("discount"), "|", (it.get("category_id") or ""))
print("\nГотово. Нічого не опубліковано.")
