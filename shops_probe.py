"""Пробний запуск «Кошика тижня» (крок 3): ціни в картках АТБ, категорії й мережі zakaz.ua. Нічого не публікує."""
import collections, json, re
import requests

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
      "Accept-Language": "uk-UA,uk;q=0.9", "Accept": "application/json, text/html"}

print("===== АТБ: картка товару без алкоголю")
h = requests.get("https://www.atbmarket.com/promo/economy", headers=UA, timeout=30).text
cards = re.split(r'<article class="\s*catalog-item', h)[1:]
print("карток:", len(cards), "| з них алкоголь:", sum("catalog-item--alco" in c[:200] for c in cards))
c = next((c for c in cards if "catalog-item--alco" not in c[:200]), cards[0] if cards else "")
c = re.sub(r"<svg[\s\S]*?</svg>", "", c)
i = c.find("catalog-item__title")
s = re.sub(r"\s+", " ", c[i - 100:i + 2500])
for k in range(0, len(s), 300):
    print("  |", s[k:k + 300])
for p in ("?page=2", "?page=22"):
    r = requests.get("https://www.atbmarket.com/promo/economy" + p, headers=UA, timeout=30)
    print(f"  сторінка {p}: код {r.status_code}, карток {r.text.count('<article class=')}")

print("\n===== zakaz.ua: мережі (stores-api)")
st = requests.get("https://stores-api.zakaz.ua/stores/", headers=UA, timeout=30).json()
ch = collections.defaultdict(list)
for s_ in st:
    ch[s_.get("retail_chain")].append((s_.get("id"), s_.get("name"), (s_.get("city") or "")))
for k, v in ch.items():
    kyiv = [x for x in v if "иїв" in json.dumps(x, ensure_ascii=False) or "kiev" in json.dumps(x).lower()]
    print(f"  {k}: {len(v)} магазинів, у Києві {len(kyiv)}; приклад {v[0]}")
print("  ключі магазину:", list(st[0])[:25])

print("\n===== zakaz.ua: категорії акцій Новуса")
j = requests.get("https://stores-api.zakaz.ua/stores/48201029/products/promotion/?page=1", headers=UA, timeout=30).json()
for cat in (j.get("categories") or [])[:60]:
    print("  ", cat.get("id"), "|", cat.get("title"), "|", cat.get("count"), "|", [x.get("id") for x in (cat.get("children") or [])][:12])
for pc in ("meat-fish-poultry", "meat", "fish", "sausages"):
    r = requests.get(f"https://stores-api.zakaz.ua/stores/48201029/categories/{pc}/products/?only_promo=1&page=1",
                     headers=UA, timeout=30)
    print(f"  категорія {pc}: код {r.status_code}", (r.json().get("count") if r.ok else ""))
print("\nГотово. Нічого не опубліковано.")
