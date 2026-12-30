"""Пробний запуск «Кошика тижня» (крок 4): дерево категорій zakaz.ua і фільтр акцій за категорією. Нічого не публікує."""
import json
import requests

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
      "Accept-Language": "uk", "Accept": "application/json"}
B = "https://stores-api.zakaz.ua/stores/"
for sid, nm in (("48201029", "Новус"), ("48246401", "Ашан"), ("48215610", "METRO")):
    print(f"\n===== {nm} {sid}: категорії")
    r = requests.get(B + sid + "/categories/", headers=UA, timeout=30)
    print("код", r.status_code)
    if r.ok:
        for c in r.json():
            print(f"  {c.get('id')} | {c.get('title')} | {c.get('count')} | діти:",
                  ", ".join(f"{x.get('id')}" for x in (c.get('children') or []))[:400])
    if nm != "Новус":
        continue
    for q in ("promotion/?category_id=meat-fish-poultry", "categories/meat-fish-poultry/products/?promotion=true",
              "categories/meat-fish-poultry/products/?only_discount=true", "categories/meat-fish-poultry/products/?filters=promotion",
              "promotion/?per_page=100", "promotion/?page=2"):
        r = requests.get(B + sid + "/products/" + q if q.startswith("promotion") else B + sid + "/" + q, headers=UA, timeout=30)
        if r.ok:
            j = r.json()
            res = j.get("results") or []
            print(f"  {q}: count {j.get('count')}, на сторінці {len(res)}, зі знижкою {sum(bool((x.get('discount') or {}).get('status')) for x in res)},"
                  f" батьки {sorted(set(x.get('parent_category_id') for x in res))[:6]}")
        else:
            print(f"  {q}: код {r.status_code}")
print("\nГотово. Нічого не опубліковано.")
