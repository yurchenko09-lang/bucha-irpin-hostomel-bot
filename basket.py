"""«Кошик тижня»: найбільші знижки на продукти в АТБ (сайт atbmarket.com) і в мережах
з онлайн-магазину zakaz.ua (Novus, Auchan, METRO — київські магазини).
Береться лише те, що сайти віддають звичайному запиту; захист від ботів не обходимо:
якщо мережа не відповідає — вона просто випадає з поста."""
from __future__ import annotations

import html
import re
import time
from datetime import date, datetime

import requests

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
      "Accept-Language": "uk-UA,uk;q=0.9"}
TIMEOUT = 30
ZAKAZ = "https://stores-api.zakaz.ua/stores/"

# Групи кошика. Порядок перевірки важливий: риба, ковбаси й молочне (яйця курячі) — раніше за «м'ясо».
GROUPS = [
    ("fish", "🐟", "Риба й морепродукти",
     r"риб|оселед|скумбр|лосос|сьомг|форел|хек|минта|тун[ецк]|кревет|кальмар|мід[іi]|ікр[аи]|карас|короп|товстолоб|"
     r"пангас|судак|дорад|сибас|шпрот|сардин|тріск|мойв|салак|кета|горбуш|пікш|окун|щук|камбал|креветк"),
    ("sausage", "🌭", "Ковбаси й делікатеси",
     r"ковбас|сосиск|сардельк|шинк|бекон|балик|сальцесон|салям|буженин|карбонад|грудинк|сервелат|хамон|прошуто|"
     r"кабанос|мисливськ|лікарськ|ковбаск|сало\b|сало "),
    ("dairy", "🥛", "Молочне та яйця",
     r"молоко|молочн|кефір|сметан|сир\b|сир |сирок|творог|кисломолоч|йогурт|ряжанк|масло вершк|масло солод|"
     r"вершки|яйц|айран|бринз|моцарел|гауда|пармезан"),
    ("meat", "🥩", "М'ясо й птиця",
     r"свинин|ялович|теляч|курк|кур[яи]ч|курч|бройлер|індич|індик|качк|качин|гуск|кролик|фарш|стегн|гоміл|крил|"
     r"ребр|шашлик|ошийок|лопатк|окіст|вирізк|печінк|серц|шлунк|тушк|відбивн|стейк|біфштекс|котлет|фрикадел|голяшк|"
     r"бедро|стегно|грудк|філе кур|філе індич|куряче філе|філе свин"),
    ("grocery", "🌾", "Бакалія",
     r"гречк|гречан|\bрис\b|пшон|вівсян|пластівц|макарон|спагет|вермішел|борошн|цукор|олія|крупа|горох|квасол|"
     r"сочевиц|булгур|кускус|манн|перлов|ячн"),
    ("veg", "🥦", "Овочі та фрукти",
     r"картопл|цибул|морква|буряк|капуст|огір|помідор|томат|яблук|банан|апельсин|мандарин|часник|перець солодк|"
     r"лимон|груш|кабач|баклажан|гарбуз|хурм|ківі|грейпфрут|авокадо|виноград|броколі|салат айсберг"),
]
DISPLAY = ["meat", "sausage", "fish", "dairy", "grocery", "veg"]   # порядок у пості
GROUP_RE = [(k, e, t, re.compile(rx, re.I)) for k, e, t, rx in GROUPS]
# Що точно не продукт кошика, навіть якщо в назві є «курка» чи «сир».
EXCLUDE = re.compile(
    r"корм|для кот|для собак|для тварин|котів|собак|чипс|снек|сухарик|крекер|соус|кетчуп|майонез|приправ|бульйон|"
    r"нагетс|оливков|сушен|сухофрукт|кубик|кранчі|пастил|смузі|джем|варення|шоколад|цукерк|печиво|торт|тістечк|морозив|вафл|батончик|мило|шампун|\bгель|крем для|зубн|пральн|порошок|"
    r"дитяч|пюре дит|\bчай|\bкава|сік|нектар|напій|вода|пиво|вино|горілк|лікер|ром |віскі|коньяк|пельмен|вареник|піц|"
    r"бургер|сендвіч|ролл|суші|салат з|салат «|закуск|снеки|ароматиз|жуйк|попкорн|насіння|горіх|сухофрукт",
    re.I)
CHAIN_URL = {"АТБ": "https://www.atbmarket.com/promo/economy", "Novus": "https://novus.zakaz.ua/uk/promotions/",
             "Auchan": "https://auchan.zakaz.ua/uk/promotions/", "METRO": "https://metro.zakaz.ua/uk/promotions/"}
# Категорії zakaz.ua, у яких шукати акції (за назвою, бо в кожної мережі свої коди категорій).
ZAKAZ_CATS = re.compile(r"м.ясо|риба|морепродукт|молоч|яйц|бакалі|фрукт|овоч", re.I)


# Латинські літери-«двійники» в назвах (Нaпій з латинською a) — замінюємо на кириличні перед перевіркою.
LOOKALIKE = str.maketrans("aceiopxyAСEIOPXKMHTB", "асеіорхуАСЕІОРХКМНТВ")
# Делікатесні сири — це не «кошик», а свято; їх не беремо.
EXOTIC = re.compile(r"раклет|горгонзол|маскарпон|\bбри\b|камамбер|пармезан|рокфор|дор блю|бурат|фета|халумі|чеддер|"
                    r"фует|сальчічон|хамон|прошуто|ікра червона|ікра лосос|gorgonzol|mascarpon|raclette|\bbrie\b|camembert|"
                    r"parmesan|parmigiano|grana padano|roquefort|\bfeta\b|cheddar|burrata|halloumi|jamon|prosciutto", re.I)


def classify(title: str) -> str | None:
    t = title.translate(LOOKALIKE)
    if EXCLUDE.search(t) or EXOTIC.search(t) or EXOTIC.search(title) or EXCLUDE.search(title):
        return None
    best = None                       # перемагає група, слово якої стоїть у назві найраніше
    for k, _e, _t, rx in GROUP_RE:
        m = rx.search(t)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), k)
    return best[1] if best else None


# ───────────── АТБ ─────────────

def _atb_page(sess: requests.Session, page: int) -> list[dict]:
    url = CHAIN_URL["АТБ"] + (f"?page={page}" if page > 1 else "")
    r = sess.get(url, timeout=TIMEOUT)
    r.raise_for_status()
    out = []
    for card in re.split(r'<article class="\s*catalog-item', r.text)[1:]:
        if "catalog-item--alco" in card[:300]:
            continue
        m_t = re.search(r'catalog-item__title[^>]*>\s*<a href="([^"]+)"[^>]*>([^<]+)</a>', card)
        m_new = re.search(r'<data value="([\d.]+)" class="product-price__top"', card)
        m_old = re.search(r'<data value="([\d.]+)" class="product-price__bottom"', card)
        if not (m_t and m_new and m_old):
            continue
        new, old = float(m_new[1]), float(m_old[1])
        if old <= new:
            continue
        unit = re.search(r'product-price__unit">\s*/?\s*([^<\s]+)', card)
        till = re.search(r"до\s+(\d{2}\.\d{2})", html.unescape(re.sub(r"<[^>]+>", " ", card)))
        out.append({"chain": "АТБ", "title": html.unescape(m_t[2]).strip(), "price": new, "old": old,
                    "pct": round((1 - new / old) * 100), "unit": (unit[1] if unit else "шт"),
                    "till": till[1] if till else "", "url": "https://www.atbmarket.com" + m_t[1]})
    return out


def fetch_atb(sess: requests.Session, max_pages: int = 30) -> list[dict]:
    items, seen = [], set()
    for p in range(1, max_pages + 1):
        got = _atb_page(sess, p)
        new = [x for x in got if x["url"] not in seen]
        if not new:
            break
        seen.update(x["url"] for x in new)
        items += new
        time.sleep(0.7)
    return items


# ───────────── zakaz.ua (Novus, Auchan, METRO) ─────────────

def fetch_zakaz(sess: requests.Session, chain: str, store: str) -> list[dict]:
    cats = sess.get(f"{ZAKAZ}{store}/categories/", timeout=TIMEOUT, headers={"Accept": "application/json"})
    cats.raise_for_status()
    ids = [c["id"] for c in cats.json() if ZAKAZ_CATS.search(c.get("title") or "")]
    items = []
    for cid in ids:
        for page in range(1, 6):
            r = sess.get(f"{ZAKAZ}{store}/products/promotion/", timeout=TIMEOUT,
                         params={"category_id": cid, "per_page": 100, "page": page},
                         headers={"Accept": "application/json"})
            if r.status_code == 404:
                break
            r.raise_for_status()
            res = r.json().get("results") or []
            for it in res:
                d = it.get("discount") or {}
                if not d.get("status") or it.get("is_alcohol") or it.get("is_nicotine") or not it.get("in_stock", True):
                    continue
                new, old = (it.get("price") or 0) / 100, (d.get("old_price") or 0) / 100
                if not new or old <= new:
                    continue
                till = d.get("due_date") or ""
                items.append({"chain": chain, "title": (it.get("title") or "").strip(), "price": new, "old": old,
                              "pct": round((1 - new / old) * 100), "unit": "кг" if it.get("unit") == "kg" else "шт",
                              "till": f"{till[8:10]}.{till[5:7]}" if len(till) >= 10 else "",
                              "url": it.get("web_url") or CHAIN_URL.get(chain, "")})
            if len(res) < 100:
                break
            time.sleep(0.4)
        time.sleep(0.4)
    return items


def collect(cfg: dict) -> tuple[list[dict], dict]:
    """→ (усі акційні продукти з груп кошика, {мережа: кількість або текст помилки})."""
    sess = requests.Session()
    sess.headers.update(UA)
    items, status = [], {}
    sources = [("АТБ", lambda: fetch_atb(sess, cfg.get("atb_max_pages", 30)))]
    for chain, store in (cfg.get("zakaz_stores") or {}).items():
        sources.append((chain, lambda c=chain, s=store: fetch_zakaz(sess, c, s)))
    for chain, fn in sources:
        try:
            got = fn()
            ok = []
            for x in got:
                g = classify(x["title"])
                if g:
                    x["group"] = g
                    ok.append(x)
            items += ok
            status[chain] = f"{len(got)} акцій, у кошик підходить {len(ok)}"
        except Exception as e:
            status[chain] = f"помилка: {e}"
    return items, status


def _days_left(till: str, today: date) -> int:
    if not till:
        return 99
    d, m = int(till[:2]), int(till[3:5])
    y = today.year + (1 if m < today.month - 6 else 0)
    try:
        return (date(y, m, d) - today).days
    except ValueError:
        return 99


def pick(items: list[dict], cfg: dict, today: date | None = None) -> dict[str, list[dict]]:
    """По кожній групі — найбільші знижки, не більше max_per_chain від однієї мережі, без дублів назв,
    лише акції, що діють ще min_days_left днів (щоб встигнути на вихідних)."""
    min_pct, per_group, per_chain = cfg.get("min_discount", 10), cfg.get("per_group", 4), cfg.get("max_per_chain", 1)
    today = today or date.today()
    min_left = cfg.get("min_days_left", 2)
    out = {}
    for k, *_ in GROUPS:
        cand = sorted((x for x in items if x["group"] == k and x["pct"] >= min_pct
                       and _days_left(x["till"], today) >= min_left), key=lambda x: (-x["pct"], x["price"]))
        chosen, by_chain, names = [], {}, set()
        for x in cand:
            key = re.sub(r"[^а-яіїєґa-z]", "", x["title"].lower())[:12]
            if key in names or by_chain.get(x["chain"], 0) >= per_chain:
                continue
            chosen.append(x)
            names.add(key)
            by_chain[x["chain"]] = by_chain.get(x["chain"], 0) + 1
            if len(chosen) >= per_group:
                break
        if chosen:
            out[k] = chosen
    return out


def _money(v: float) -> str:
    return f"{v:.2f}".replace(".", ",")


def build(sel: dict[str, list[dict]], now: datetime, chains: list[str]) -> str:
    def e(s):
        return html.escape(s, quote=False)
    lines = ["🛒 <b>Кошик тижня</b> — найбільші знижки на продукти",
             f"<i>{' · '.join(chains)}</i>"]
    info = {k: (emo, t) for k, emo, t, _rx in GROUPS}
    for k in DISPLAY:
        emo, title = info[k]
        rows = sel.get(k)
        if not rows:
            continue
        lines += ["", f"{emo} <b>{title}</b>"]
        for x in rows:
            unit = "/кг" if x["unit"] == "кг" else ""
            till = f", до {x['till']}" if x["till"] else ""
            name = x["title"] if len(x["title"]) <= 60 else x["title"][:58].rstrip() + "…"
            lines.append(f"• {e(name)} — <b>{_money(x['price'])} ₴{unit}</b> <s>{_money(x['old'])}</s> "
                         f"−{x['pct']}% · <a href=\"{e(x['url'])}\">{e(x['chain'])}</a>{till}")
    lines += ["", f"Ціни з сайтів мереж на {now:%d.%m}, {now:%H:%M}; у конкретному магазині можуть відрізнятися. "
                  "Novus, Auchan, METRO — за даними zakaz.ua (київські магазини).",
              "", "📤 <i>Перешліть у сімейний чат — хай теж заощадять.</i>"]
    text = "\n".join(lines)
    visible = len(html.unescape(re.sub(r"<[^>]+>", "", text)))   # Telegram рахує текст без розмітки й посилань
    if visible > 4000 and any(len(v) > 1 for v in sel.values()):   # ліміт Telegram — скорочуємо найдовшу групу
        k = max(sel, key=lambda g: len(sel[g]))
        return build({**sel, k: sel[k][:-1]}, now, chains)
    return text
