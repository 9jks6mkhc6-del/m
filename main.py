#!/usr/bin/env python3
"""
СИМКА ДРОП — игра: выбивай красивые виртуальные номера. Бот + Mini App в одном файле.
Зависимости не нужны, только Python 3.9+.

ЗАПУСК
  1. @BotFather -> /newbot -> скопируй токен.
  2. Нужен HTTPS-адрес, ведущий на порт 8080 (хостинг или туннель:
     cloudflared tunnel --url http://localhost:8080).
  3. Свой Telegram ID можно узнать командой /id у этого бота.
  4. BOT_TOKEN=123:abc WEBAPP_URL=https://... ADMIN_IDS=111,222 python3 simka_bot.py
     (или впиши значения прямо в блок НАСТРОЙКИ)

Номера случайные и игровые; могут случайно совпасть с настоящими.
"""
import hashlib, hmac, json, os, random, sqlite3, threading, time
import urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl

# ───────────────────────── НАСТРОЙКИ ─────────────────────────
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
WEBAPP_URL = os.getenv("WEBAPP_URL", "")
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
PORT = int(os.getenv("PORT", "8080"))
DB_PATH = os.getenv("DB_PATH", "simka.db")

START_COINS = 500
ROLL_COST = 100
FREE_EVERY = 3600          # бесплатный ролл раз в час
DAILY_BONUS = 200
REF_BONUS = 300
MARKET_FEE = 5             # % комиссии маркета
MAX_PRICE = 10_000_000
PACKS = {"s": (15, 1000), "m": (25, 5000), "l": (50, 10000), "xl": (75, 20000)}  # id: (звёзды, ₽)

# редкость: (название, шанс в %, цена продажи системе)
RARITY = [("Обычная", 70.0, 20), ("Редкая", 22.0, 80), ("Эпик", 6.5, 250),
          ("Легенда", 1.3, 1000), ("Миф", 0.2, 5000)]
OPERATORS = ["Вжух", "Пельмень", "Кактус", "Космо"]
# тип: (название, цена прокрута, множитель цены продажи). NFT здесь игровые, не в блокчейне
KINDS = {"sim": ("Симка", ROLL_COST, 1), "num": ("NFT номер", 300, 3), "user": ("NFT юз", 300, 3)}
ADJ = ["dark", "lucky", "crazy", "cosmo", "silent", "golden", "mega", "frost", "neon", "wild"]
NOUN = ["fox", "wolf", "cat", "king", "boss", "ninja", "panda", "tiger", "raven", "shark"]
# 6-я редкость, только для NFT юз
SECRET = ("Секрет", 0.1, 20000)

# ───────────────────────── БАЗА ─────────────────────────
lock = threading.RLock()
db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT, coins INTEGER,
  rolls INTEGER DEFAULT 0, free_at INTEGER DEFAULT 0, daily_at INTEGER DEFAULT 0,
  banned INTEGER DEFAULT 0, created INTEGER);
CREATE TABLE IF NOT EXISTS sims(id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER,
  number TEXT UNIQUE, operator TEXT, rarity INTEGER, price INTEGER, created INTEGER);
CREATE TABLE IF NOT EXISTS payments(charge TEXT PRIMARY KEY, uid INTEGER, stars INTEGER,
  coins INTEGER, refunded INTEGER DEFAULT 0, created INTEGER);
CREATE TABLE IF NOT EXISTS promos(code TEXT PRIMARY KEY, coins INTEGER, uses INTEGER);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, val TEXT);
CREATE TABLE IF NOT EXISTS promo_used(code TEXT, uid INTEGER, PRIMARY KEY(code, uid));
""")
if "kind" not in [c[1] for c in db.execute("PRAGMA table_info(sims)")]:
    db.execute("ALTER TABLE sims ADD COLUMN kind TEXT DEFAULT 'sim'")
    db.commit()


if "luck" not in [c[1] for c in db.execute("PRAGMA table_info(users)")]:
    db.execute("ALTER TABLE users ADD COLUMN luck INTEGER DEFAULT 0")
    db.commit()


def apply_chances(ch):
    """ch: проценты Редкой, Эпика, Легенды, Мифа, Секрета. Обычной достаётся остаток."""
    global SECRET
    for i, c in enumerate(ch[:4], 1):
        RARITY[i] = (RARITY[i][0], c, RARITY[i][2])
    RARITY[0] = (RARITY[0][0], round(100 - sum(ch[:4]), 3), RARITY[0][2])
    SECRET = (SECRET[0], ch[4], SECRET[2])


saved = db.execute("SELECT val FROM settings WHERE key='chances'").fetchone()
if saved:
    apply_chances(json.loads(saved[0]))


class GameError(Exception):
    pass


def rows(sql, *a):
    return [dict(r) for r in db.execute(sql, a).fetchall()]


def one(sql, *a):
    r = db.execute(sql, a).fetchone()
    return dict(r) if r else None


def ensure_user(uid, name, ref=None):
    with lock, db:
        if one("SELECT id FROM users WHERE id=?", uid):
            db.execute("UPDATE users SET name=? WHERE id=?", (name, uid))
            return
        db.execute("INSERT INTO users(id,name,coins,created) VALUES(?,?,?,?)",
                   (uid, name, START_COINS, int(time.time())))
        if ref and ref != uid:
            db.execute("UPDATE users SET coins=coins+? WHERE id=?", (REF_BONUS, ref))


def spend(uid, amount):
    cur = db.execute("UPDATE users SET coins=coins-? WHERE id=? AND coins>=?", (amount, uid, amount))
    if not cur.rowcount:
        raise GameError("Не хватает ₽")


def add(uid, amount):
    db.execute("UPDATE users SET coins=coins+? WHERE id=?", (amount, uid))


# ───────────────────────── НОМЕРА ─────────────────────────
def classify(t):
    """t — 7 цифр номера после кода."""
    run = best = 1
    for a, b in zip(t, t[1:]):
        run = run + 1 if a == b else 1
        best = max(best, run)
    if best == 7:
        return 4
    if best >= 5 or t in "0123456789" or t in "9876543210":
        return 3
    if best == 4 or t[3:5] == t[5:7] == t[1:3]:
        return 2
    if best == 3 or t[3:5] == t[5:7] or t == t[::-1]:
        return 1
    return 0


def make_tail(r):
    d = lambda: str(random.randint(0, 9))
    rnd = lambda n: "".join(d() for _ in range(n))
    while True:
        if r == 4:
            t = d() * 7
        elif r == 3:
            if random.random() < 0.3:
                s = random.randint(0, 3)
                t = "0123456789"[s:s + 7]
            else:
                i = random.randint(0, 2)
                t = rnd(i) + d() * 5 + rnd(2 - i)
        elif r == 2:
            i = random.randint(0, 3)
            t = rnd(i) + d() * 4 + rnd(3 - i)
        elif r == 1:
            p = d() + d()
            t = rnd(3) + p + p
        else:
            t = rnd(7)
        if classify(t) == r:
            return t


def make_nick(r):
    """Легенда, Миф и Секрет (r=3..5): 4 случайных символа. Остальные длиннее."""
    pick = random.choice
    abc = "abcdefghijklmnopqrstuvwxyz"
    if r >= 3:
        return "@" + pick(abc) + "".join(pick(abc + "0123456789") for _ in range(3))
    lo, hi = ((9, 12), (7, 8), (5, 6))[r]
    size = random.randint(lo, hi)
    while True:
        base = pick([pick(NOUN), pick(ADJ) + pick(NOUN)])
        if len(base) <= size:
            return "@" + base + "".join(pick("0123456789") for _ in range(size - len(base)))


def rarity(i):
    return SECRET if i == 5 else RARITY[i]


def value(s):
    return rarity(s["rarity"])[2] * KINDS[s["kind"]][2]


def new_sim(uid, kind="sim", force=0):
    table = RARITY + [SECRET] if kind == "user" else RARITY
    weights = [x[1] for x in table]
    if kind == "user":
        weights[0] -= SECRET[1]
    for attempt in range(500):
        if force:
            r = force
        elif attempt % 50 == 0:   # коротких юзов мало: если редкость разобрали, крутим заново
            r = random.choices(range(len(table)), weights=weights)[0]
        t = "" if kind == "user" else make_tail(r)   # у юзов цифр нет, Секрета в make_tail тоже
        if kind == "user":
            number, label = make_nick(r), "NFT юз"
        elif kind == "num":
            number, label = f"+888 {t[:3]} {t[3]} {t[4:]}", "NFT номер"
        else:
            number = f"+7 9{random.randint(0, 99):02d} {t[:3]}-{t[3:5]}-{t[5:]}"
            label = random.choice(OPERATORS)
        try:
            cur = db.execute("INSERT INTO sims(owner,number,operator,rarity,created,kind) VALUES(?,?,?,?,?,?)",
                             (uid, number, label, r, int(time.time()), kind))
            return one("SELECT * FROM sims WHERE id=?", cur.lastrowid)
        except sqlite3.IntegrityError:
            continue
    raise GameError("Не получилось, попробуй ещё раз")


# ───────────────────────── TELEGRAM ─────────────────────────
def tg(method, **params):
    req = urllib.request.Request(f"https://api.telegram.org/bot{BOT_TOKEN}/{method}",
                                 json.dumps(params).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return json.load(e)
        except ValueError:
            return {"ok": False, "description": str(e)}
    except Exception as e:
        return {"ok": False, "description": type(e).__name__}


def check_init_data(raw):
    data = dict(parse_qsl(raw, keep_blank_values=True))
    got = data.pop("hash", "")
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    want = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not BOT_TOKEN or not hmac.compare_digest(got.encode(), want.encode()):
        raise GameError("Открой игру через бота")
    if time.time() - int(data.get("auth_date", 0)) > 86400:
        raise GameError("Сессия устарела, открой игру заново")
    return json.loads(data["user"])


# ───────────────────────── API ─────────────────────────
def state(uid):
    u = one("SELECT * FROM users WHERE id=?", uid)
    now = int(time.time())
    return {"me": u, "admin": uid in ADMIN_IDS,
            "free_in": max(0, u["free_at"] - now), "daily_in": max(0, u["daily_at"] - now),
            "sims": rows("SELECT * FROM sims WHERE owner=? ORDER BY rarity DESC, id DESC", uid),
            "cfg": {"cost": ROLL_COST, "fee": MARKET_FEE, "daily": DAILY_BONUS, "ref": REF_BONUS,
                    "rarity": RARITY + [SECRET], "packs": PACKS, "kinds": KINDS}}


def num(v, lo=1, hi=MAX_PRICE):
    try:
        v = int(v)
    except (TypeError, ValueError, OverflowError):
        raise GameError("Нужно число")
    if not lo <= v <= hi:
        raise GameError(f"Число от {lo} до {hi}")
    return v


def game_action(uid, a, p):
    now = int(time.time())
    u = one("SELECT * FROM users WHERE id=?", uid)
    if a == "roll":
        kind = str(p.get("kind", "sim"))
        if kind not in KINDS:
            raise GameError("Нет такого прокрута")
        if kind == "sim" and u["free_at"] <= now:
            db.execute("UPDATE users SET free_at=? WHERE id=?", (now + FREE_EVERY, uid))
        else:
            # клиент не должен платить случайно, если думал, что ролл бесплатный
            if p.get("free"):
                raise GameError("Бесплатный ролл ещё не готов")
            spend(uid, KINDS[kind][1])
        db.execute("UPDATE users SET rolls=rolls+1 WHERE id=?", (uid,))
        luck = u["luck"]
        if luck == 5 and kind != "user":      # секрет бывает только у юзов, гарант ждёт
            luck = 0
        if luck:
            db.execute("UPDATE users SET luck=0 WHERE id=?", (uid,))
        return {"sim": new_sim(uid, kind, luck)}
    if a == "daily":
        if u["daily_at"] > now:
            raise GameError("Бонус уже забран")
        db.execute("UPDATE users SET daily_at=? WHERE id=?", (now + 86400, uid))
        add(uid, DAILY_BONUS)
        return {"msg": f"+{DAILY_BONUS} игровых ₽"}
    if a in ("sell", "list", "unlist"):
        s = one("SELECT * FROM sims WHERE id=? AND owner=?", num(p.get("id"), 1, 10**12), uid)
        if not s:
            raise GameError("Симка не найдена")
        if a == "sell":
            db.execute("DELETE FROM sims WHERE id=?", (s["id"],))
            add(uid, value(s))
            return {"msg": f"Продано за {value(s)} ₽"}
        price = num(p.get("price")) if a == "list" else None
        db.execute("UPDATE sims SET price=? WHERE id=?", (price, s["id"]))
        return {"msg": "Выставлено на маркет" if price else "Снято с маркета"}
    if a == "buy":
        s = one("SELECT * FROM sims WHERE id=? AND price IS NOT NULL", num(p.get("id"), 1, 10**12))
        if not s or s["price"] != num(p.get("price")):
            raise GameError("Лот уже ушёл или цена изменилась")
        if s["owner"] == uid:
            raise GameError("Это твой лот")
        spend(uid, s["price"])
        add(s["owner"], s["price"] * (100 - MARKET_FEE) // 100)
        db.execute("UPDATE sims SET owner=?, price=NULL WHERE id=?", (uid, s["id"]))
        return {"msg": "Номер твой!"}
    if a == "market":
        return {"lots": rows("""SELECT s.*, u.name seller FROM sims s JOIN users u ON u.id=s.owner
                 WHERE s.price IS NOT NULL ORDER BY s.rarity DESC, s.price LIMIT 100""")}
    if a == "top":
        return {"top": rows("""SELECT u.name, u.coins, COUNT(s.id) sims, COALESCE(MAX(s.rarity),0) best
                 FROM users u LEFT JOIN sims s ON s.owner=u.id WHERE u.banned=0
                 GROUP BY u.id ORDER BY u.coins DESC LIMIT 30""")}
    if a == "promo":
        code = str(p.get("code", "")).strip().upper()
        pr = one("SELECT * FROM promos WHERE code=? AND uses>0", code)
        if not pr:
            raise GameError("Промокод не найден или закончился")
        try:
            db.execute("INSERT INTO promo_used VALUES(?,?)", (code, uid))
        except sqlite3.IntegrityError:
            raise GameError("Ты уже активировал этот код")
        db.execute("UPDATE promos SET uses=uses-1 WHERE code=?", (code,))
        add(uid, pr["coins"])
        return {"msg": f"+{pr['coins']} игровых ₽"}
    if a == "state":
        return {}
    raise GameError("Неизвестное действие")


def broadcast(text, admin):
    ok = 0
    with lock:
        ids = [r["id"] for r in rows("SELECT id FROM users WHERE banned=0")]
    for i in ids:
        ok += bool(tg("sendMessage", chat_id=i, text=text).get("ok"))
        time.sleep(0.05)
    tg("sendMessage", chat_id=admin, text=f"Рассылка: доставлено {ok} из {len(ids)}")


def admin_action(uid, a, p):
    if uid not in ADMIN_IDS:
        raise GameError("Нет доступа")
    if a == "adm_stats":
        with lock:
            return {"stats": one("""SELECT (SELECT COUNT(*) FROM users) users,
                      (SELECT COUNT(*) FROM sims) sims,
                      (SELECT COUNT(*) FROM sims WHERE price IS NOT NULL) lots,
                      (SELECT COALESCE(SUM(stars),0) FROM payments WHERE refunded=0) stars"""),
                    "users": rows("SELECT id,name,coins,banned FROM users ORDER BY created DESC LIMIT 30"),
                    "pays": rows("SELECT rowid rid,* FROM payments ORDER BY created DESC LIMIT 20"),
                    "promos": rows("SELECT * FROM promos")}
    if a == "adm_broadcast":
        text = str(p.get("text", "")).strip()
        if not text:
            raise GameError("Пустой текст")
        threading.Thread(target=broadcast, args=(text[:4000], uid), daemon=True).start()
        return {"msg": "Рассылка запущена"}
    if a == "adm_refund":
        with lock:
            pay = one("SELECT * FROM payments WHERE rowid=? AND refunded=0", num(p.get("rid"), 1, 10**12))
        if not pay:
            raise GameError("Платёж не найден")
        res = tg("refundStarPayment", user_id=pay["uid"], telegram_payment_charge_id=pay["charge"])
        if not res.get("ok"):
            raise GameError(res.get("description", "Ошибка возврата"))
        with lock, db:
            db.execute("UPDATE payments SET refunded=1 WHERE charge=?", (pay["charge"],))
            add(pay["uid"], -pay["coins"])
        return {"msg": "Звёзды возвращены, игровые ₽ списаны"}
    with lock, db:
        if a == "adm_luck":
            target = num(p.get("uid") or uid, 1, 10**15)
            level = num(p.get("level"), 0, 5)
            if level not in (0, 3, 4, 5):
                raise GameError("Гарант только на Легенду, Миф или Секрет")
            if not db.execute("UPDATE users SET luck=? WHERE id=?", (level, target)).rowcount:
                raise GameError("Игрок не найден")
            return {"msg": "Гарант выдан" if level else "Гарант снят"}
        if a == "adm_chances":
            try:
                ch = [float(str(x).replace(",", ".")) for x in p.get("ch", [])]
            except (TypeError, ValueError):
                raise GameError("Впиши числа")
            if len(ch) != 5 or not all(0 <= x <= 100 for x in ch) or not sum(ch) <= 100:
                raise GameError("Проценты от 0, в сумме не больше 100")
            db.execute("INSERT OR REPLACE INTO settings VALUES('chances',?)", (json.dumps(ch),))
            apply_chances(ch)
            return {"msg": "Шансы обновлены, игроки видят новые"}
        if a in ("adm_coins", "adm_ban"):
            target = num(p.get("uid"), 1, 10**15)
            if not one("SELECT id FROM users WHERE id=?", target):
                raise GameError("Игрок не найден")
            if a == "adm_coins":
                add(target, num(p.get("amount"), -MAX_PRICE, MAX_PRICE))
            else:
                db.execute("UPDATE users SET banned=1-banned WHERE id=?", (target,))
                db.execute("UPDATE sims SET price=NULL WHERE owner=?", (target,))
            return {"msg": "Готово"}
        if a == "adm_promo":
            code = str(p.get("code", "")).strip().upper()[:32]
            if not code:
                raise GameError("Впиши код")
            db.execute("INSERT OR REPLACE INTO promos VALUES(?,?,?)",
                       (code, num(p.get("coins")), num(p.get("uses"), 1, 100000)))
            return {"msg": f"Промокод {code} создан"}
    raise GameError("Неизвестное действие")


def api(user, body):
    uid, a = user["id"], str(body.get("a", ""))
    with lock:
        ensure_user(uid, user.get("first_name", "Игрок")[:32])
        if one("SELECT banned FROM users WHERE id=?", uid)["banned"] and uid not in ADMIN_IDS:
            raise GameError("Ты заблокирован")
    if a.startswith("adm_"):
        res = admin_action(uid, a, body)
    elif a == "donate":
        pack = str(body.get("pack"))
        if pack not in PACKS:
            raise GameError("Нет такого набора")
        stars, coins = PACKS[pack]
        r = tg("createInvoiceLink", title=f"{coins} игровых ₽", description="Игровые ₽ для Симка Дроп, не настоящие деньги, вывода нет",
               payload=f"{pack}:{uid}", provider_token="", currency="XTR",
               prices=[{"label": f"{coins} игровых ₽", "amount": stars}])
        if not r.get("ok"):
            raise GameError(r.get("description", "Не удалось создать счёт"))
        res = {"link": r["result"]}
    else:
        with lock, db:          # одна транзакция: либо всё, либо ничего
            res = game_action(uid, a, body)
    with lock:
        res["state"] = state(uid)
    return res


# ───────────────────────── MINI APP ─────────────────────────
HTML = r"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,viewport-fit=cover">
<title>Симка Дроп</title><script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
*{box-sizing:border-box;margin:0;padding:0;-webkit-tap-highlight-color:transparent}
body{font:15px system-ui,sans-serif;color:#f3f7f5;background:radial-gradient(circle at 50% -10%,#14594a,#07130f 60%) fixed;min-height:100vh;padding:14px 14px 100px}
header{display:flex;justify-content:space-between;align-items:center;margin-bottom:14px}
h1{font-size:20px}.coins{background:#ffffff18;padding:8px 14px;border-radius:20px;font-weight:700;color:#ffd45c}
.card{background:#ffffff10;border:1px solid #ffffff18;border-radius:18px;padding:14px;margin-bottom:10px}
.sim{position:relative;border-radius:18px;padding:16px;margin-bottom:10px;color:#111;clip-path:polygon(0 0,88% 0,100% 24%,100% 100%,0 100%)}
.r0{background:linear-gradient(135deg,#eef1f0,#c3cbc8)}.r1{background:linear-gradient(135deg,#d4f6ff,#57c5ee)}
.r2{background:linear-gradient(135deg,#f0d9ff,#ae6cf0)}.r3{background:linear-gradient(135deg,#fff0b0,#ffa51f)}
.r4{background:linear-gradient(120deg,#ff7aa8,#ffd36e,#79f2b0,#72c8ff,#c590ff);background-size:300% 300%;animation:holo 4s linear infinite}
.r5{background:linear-gradient(135deg,#111,#5b0f2e,#111);color:#ffd45c!important;box-shadow:0 0 24px #ff3d7f88;border:1px solid #ffd45c}
.fx{position:fixed;inset:0;pointer-events:none;overflow:hidden;z-index:8}
.flash{position:absolute;inset:0;opacity:0;animation:flash .8s ease-out}@keyframes flash{15%{opacity:1}}
.fx i{position:absolute;top:-14px;width:8px;height:13px;border-radius:2px;animation:fall 2s ease-in forwards}
@keyframes fall{to{transform:translate(var(--x),105vh) rotate(720deg)}}
.title{position:absolute;top:44%;width:100%;text-align:center;font-size:52px;font-weight:900;text-shadow:0 4px 20px #000;animation:title 2.2s forwards}
@keyframes title{0%{transform:scale(3);opacity:0}15%{transform:scale(1);opacity:1}75%{opacity:1}100%{opacity:0;transform:translateY(-40px)}}
.n b{display:inline-block;position:relative}
.n b.roll{opacity:.35;filter:blur(1px)}
.n b.hot{opacity:1;filter:none;color:#e0115f;animation:hot .25s infinite alternate}@keyframes hot{to{transform:scale(1.35)}}
.n b.lock{animation:lock .45s ease-out}
@keyframes lock{0%{transform:translateY(-26px) scale(2.4);color:#e0115f;text-shadow:0 0 18px #ff5fa2}60%{transform:translateY(3px) scale(.9)}100%{transform:none}}
.hit{animation:hit .2s}@keyframes hit{40%{transform:scale(1.035)}}
@keyframes holo{50%{background-position:100% 50%}}
.op{font-weight:800}.tag{font-size:12px;opacity:.65}
.n{font:800 clamp(19px,6.4vw,28px) ui-monospace,Menlo,monospace;margin:14px 0 10px;white-space:nowrap}
button{font:700 14px system-ui;border:0;border-radius:12px;padding:11px 14px;background:#2ee6a0;color:#04231a;cursor:pointer}
button:disabled{opacity:.45}.ghost{background:#0000001f;color:inherit}.tab{background:#ffffff1c!important;color:#fff!important}.card .ghost{background:#ffffff1c;color:#fff}
.row{display:flex;gap:8px;flex-wrap:wrap}.row>*{flex:1}
.big{width:100%;font-size:19px;padding:18px;margin:6px 0;box-shadow:0 8px 30px #2ee6a055}
input,textarea{width:100%;font:15px system-ui;padding:11px;margin:4px 0;border-radius:12px;border:1px solid #ffffff30;background:#00000040;color:#fff}
nav{position:fixed;left:8px;right:8px;bottom:max(8px,env(safe-area-inset-bottom));display:flex;background:#0d211bee;border-radius:20px;padding:5px;z-index:2}
nav button{flex:1;background:none;color:#8aa89d;font-size:11px;padding:8px 0}nav button.on{background:#ffffff18;color:#fff}
nav span{display:block;font-size:19px}h3{margin:14px 0 8px}small{opacity:.6}
.spin{animation:sh .12s linear infinite}@keyframes sh{50%{transform:translateX(4px)}}
.pop{animation:pop .5s}@keyframes pop{0%{transform:scale(.7);opacity:0}70%{transform:scale(1.04)}}
#toast{position:fixed;top:10px;left:20px;right:20px;background:#fff;color:#111;padding:12px;border-radius:14px;text-align:center;font-weight:700;display:none;z-index:9}
</style></head><body>
<header><h1>📶 Симка Дроп</h1><div class="coins" id="coins">…</div></header>
<main id="main"><div class="card">Загрузка…</div></main><div id="toast"></div><nav id="nav"></nav>
<script>
const tg=window.Telegram&&Telegram.WebApp, $=i=>document.getElementById(i);
let S,kind='sim',tab='drop',lots=[],top_=[],adm,last,busy=false,loadedAt=0;
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';');
function toast(t){const e=$('toast');e.textContent=t;e.style.display='block';clearTimeout(e.t);e.t=setTimeout(()=>e.style.display='none',2500)}
function ask(t,ok){tg&&tg.showConfirm&&tg.isVersionAtLeast('6.2')?tg.showConfirm(t,y=>y&&ok()):confirm(t)&&ok()}
async function api(a,p={}){
 if(busy)return;busy=true;
 try{const r=await fetch('api',{method:'POST',headers:{'Content-Type':'application/json','X-Init-Data':tg?tg.initData:''},body:JSON.stringify({a,...p})});
  const j=await r.json();if(j.error){toast(j.error);return}
  S=j.state;loadedAt=Date.now();if(j.msg)toast(j.msg);return j}
 catch(e){toast('Нет связи')}finally{busy=false}
}
const left=k=>Math.max(0,S[k]-Math.floor((Date.now()-loadedAt)/1000));
const hms=s=>[s/3600|0,(s/60|0)%60,s%60].map(x=>String(x).padStart(2,'0')).join(':');
function sim(s,buttons='',cls=''){return `<div class="sim r${s.rarity} ${cls}"><div class="row"><span class="op">◉ ${esc(s.operator)}</span><span class="tag" style="text-align:right;padding-right:26px">${S.cfg.rarity[s.rarity][0]}</span></div><div class="n">${esc(s.number)}</div>${buttons}</div>`}
const btn=(t,f,c='')=>`<button class="${c}" onclick="${f}">${t}</button>`;
const views={
 drop(){const f=left('free_in'),d=left('daily_in'),K=S.cfg.kinds[kind],free=kind=='sim'&&!f;return `${S.me.luck?`<div class="card">🎁 Гарант от админа: <b>${S.cfg.rarity[S.me.luck][0]}</b> на следующем прокруте${S.me.luck==5?' NFT юза':''}</div>`:''}<div class="row" style="margin-bottom:10px">${Object.entries(S.cfg.kinds).map(([k,v])=>btn(v[0],`pick('${k}')`,k==kind?'':'ghost tab')).join('')}</div>`+(last?sim(last,'','pop'):`<div class="sim r0" id="ph"><span class="op">◉ ${K[0]}</span><div class="n">${{sim:'+7 ••• •••-••-••',num:'+888 ••• • •••',user:'@••••'}[kind]}</div></div>`)+
  `<button class="big" id="roll" onclick="roll()">${free?'🎁 Выбить бесплатно':'🎲 Выбить за '+K[1]+' ₽'}</button>
  <div class="row">${btn(d?'Бонус через '+hms(d):'🎁 Бонус +'+S.cfg.daily,"act('daily')",'ghost')}</div>
  <div class="card" style="margin-top:12px">${f?'<small>Бесплатная симка через <b id="t">'+hms(f)+'</b></small>':''}
  ${S.cfg.rarity.slice(0,kind=='user'?6:5).map((r,i)=>`<div class="row"><span>${r[0]}</span><span style="text-align:right">${kind=='user'&&!i?+(r[1]-S.cfg.rarity[5][1]).toFixed(3):r[1]}% · ${r[2]*K[2]} ₽</span></div>`).join('')}</div>`},
 mine(){return S.sims.length?S.sims.map(s=>sim(s,`<div class="row">${s.price?btn('Снять ('+s.price+' ₽)',`act('unlist',{id:${s.id}})`,'ghost'):btn('На маркет',`lot(${s.id})`,'ghost')+btn('Продать '+S.cfg.rarity[s.rarity][2]*S.cfg.kinds[s.kind][2],`sell(${s.id})`,'ghost')}</div>`)).join(''):'<div class="card">Пока пусто. Выбей первую симку 🎲</div>'},
 market(){return `<small>Комиссия с продавца ${S.cfg.fee}%</small><h3></h3>`+(lots.length?lots.map(s=>sim(s,`<div class="row"><span class="tag">${esc(s.seller)}</span>${s.owner==S.me.id?btn('Снять',`act('unlist',{id:${s.id}})`,'ghost'):btn('Купить '+s.price+' ₽',`buy(${s.id},${s.price})`,'ghost')}</div>`)).join(''):'<div class="card">Лотов пока нет</div>')},
 top(){return '<h3>🏆 Богачи</h3>'+top_.map((u,i)=>`<div class="card row"><b>${i+1}. ${esc(u.name)}</b><span style="text-align:right">${u.coins} ₽ · ${u.sims} симок</span></div>`).join('')},
 shop(){return '<h3>⭐ Донат</h3><small>₽ в игре ненастоящие, вывести их нельзя</small><h3></h3>'+Object.entries(S.cfg.packs).map(([k,[st,c]])=>`<div class="card row"><b>${c} ₽</b>${btn(st+' ⭐',`donate('${k}')`)}</div>`).join('')+
  `<h3>Промокод</h3><div class="card"><input id="code" placeholder="Введи код">${btn('Активировать',"act('promo',{code:$('code').value})")}</div>
  <div class="card">👥 Друг по ссылке = +${S.cfg.ref} ₽<br><small>Ссылку даст команда /ref в боте</small></div>`},
 admin(){if(!adm)return '';const s=adm.stats;return `<div class="card">👤 ${s.users} игроков · 📶 ${s.sims} симок · 🏪 ${s.lots} лотов · ⭐ ${s.stars}</div>
  <div class="card"><b>Игрок</b><input id="uid" inputmode="numeric" placeholder="ID игрока"><input id="am" placeholder="₽ (можно с минусом)"><div class="row">${btn('Начислить',"admin('adm_coins',{uid:$('uid').value,amount:$('am').value})")}${btn('Бан / разбан',"admin('adm_ban',{uid:$('uid').value})",'ghost')}</div></div>
  <div class="card"><b>🎯 Гарант на следующий прокрут</b><input id="luid" inputmode="numeric" placeholder="ID игрока (пусто = себе)"><div class="row">${[3,4,5].map(l=>btn(S.cfg.rarity[l][0],`admin('adm_luck',{uid:$('luid').value,level:${l}})`)).join('')}</div><div class="row" style="margin-top:8px">${btn('Снять гарант',"admin('adm_luck',{uid:$('luid').value,level:0})",'ghost')}</div><small>Секрет сработает на прокруте NFT юза. Игрок увидит, что получил гарант.</small></div>
  <div class="card"><b>🎲 Шансы для всех, %</b>${[1,2,3,4,5].map(i=>`<div class="row"><span>${S.cfg.rarity[i][0]}</span><input class="ch" inputmode="decimal" value="${S.cfg.rarity[i][1]}"></div>`).join('')}<small>Обычной достаётся остаток до 100%</small><div class="row">${btn('Сохранить',"admin('adm_chances',{ch:[...document.querySelectorAll('.ch')].map(e=>e.value)})")}</div></div>
  <div class="card"><b>Промокод</b><input id="pc" placeholder="Код"><input id="pv" placeholder="Сумма ₽"><input id="pu" placeholder="Сколько активаций">${btn('Создать',"admin('adm_promo',{code:$('pc').value,coins:$('pv').value,uses:$('pu').value})")}${adm.promos.map(p=>`<div>${esc(p.code)}: ${p.coins} ₽, осталось ${p.uses}</div>`).join('')}</div>
  <div class="card"><b>Рассылка</b><textarea id="bc" rows="3"></textarea>${btn('Отправить всем',"ask('Отправить всем?',()=>admin('adm_broadcast',{text:$('bc').value}))")}</div>
  <h3>Донаты</h3>${adm.pays.map(p=>`<div class="card row"><span>${p.uid}<br>${p.stars} ⭐ → ${p.coins} ₽</span>${p.refunded?'<small>возвращён</small>':btn('Возврат',`ask('Вернуть звёзды?',()=>admin('adm_refund',{rid:${p.rid}}))`,'ghost')}</div>`).join('')||'<small>пока нет</small>'}
  <h3>Новые игроки</h3>${adm.users.map(u=>`<div class="card" onclick="$('uid').value=${u.id};scrollTo(0,0)">${u.banned?'⛔ ':''}${esc(u.name)} · ${u.coins} ₽<br><small>${u.id}</small></div>`).join('')}`}
};
function render(){
 $('coins').textContent=S.me.coins+' ₽';
 const n=[['drop','🎲','Дроп'],['mine','📶','Мои'],['market','🏪','Маркет'],['top','🏆','Топ'],['shop','⭐','Донат']];
 if(S.admin)n.push(['admin','⚙️','Админ']);
 $('nav').innerHTML=n.map(([k,i,t])=>`<button class="${tab==k?'on':''}" onclick="go('${k}')"><span>${i}</span>${t}</button>`).join('');
 $('main').innerHTML=views[tab]();
}
async function go(t){tab=t;
 if(t=='market'){const j=await api('market');if(j)lots=j.lots}
 if(t=='top'){const j=await api('top');if(j)top_=j.top}
 if(t=='admin'){const j=await api('adm_stats');if(j)adm=j}
 render()}
async function act(a,p){const j=await api(a,p);if(j){last=null;await go(tab)}}
async function admin(a,p){const j=await api(a,p);if(j)await go('admin')}
async function roll(){
 const free=kind=='sim'&&!left('free_in'),b=$('roll');b.disabled=true;
 const j=await api('roll',{free,kind});if(!j){b.disabled=false;return}
 const el=document.querySelector('.sim'),n=el.querySelector('.n'),x=j.sim,text=x.number;
 busy=true;$('nav').style.pointerEvents=$('main').style.pointerEvents='none';
 el.className='sim r0 spin';el.querySelector('.op').textContent='◉ Крутим…';
 const tag=el.querySelector('.tag');if(tag)tag.textContent='???';
 const set=kind=='user'?'abcdefghijklmnopqrstuvwxyz0123456789':'0123456789';
 const rnd=()=>set[Math.random()*set.length|0];
 const keep=kind=='user'?1:kind=='num'?5:2;   // префикс не крутится
 n.innerHTML=[...text].map((c,i)=>`<b class="${i<keep||!/[a-z0-9]/i.test(c)?'fix':'roll'}">${c==' '?'&nbsp;':c}</b>`).join('');
 const cells=[...n.querySelectorAll('.roll')], chars=cells.map(e=>e.textContent);
 const shuffle=setInterval(()=>cells.forEach(e=>{if(e.className=='roll')e.textContent=rnd()}),55);
 el.classList.remove('spin');
 // по одной цифре; три последние тянут интригу
 let i=0;
 (function next(){
  const rest=cells.length-i, lvl=x.rarity, big=lvl>=3;
  if(!rest){clearInterval(shuffle);return setTimeout(()=>reveal(j),big?600:200)}
  if(big&&rest<=3){cells[i].classList.add('hot')}
  setTimeout(()=>{
   const c=cells[i];c.textContent=chars[i];c.className='lock';i++;
   tg&&tg.HapticFeedback.impactOccurred(big&&rest<=3?'heavy':'light');
   if(lvl>=2){el.classList.remove('hit');void el.offsetWidth;el.classList.add('hit')}
   next();
  },big?(rest==1?1500:rest<=3?850:350):lvl==2?220:80);
 })();
}
function reveal(j){
 busy=false;$('nav').style.pointerEvents=$('main').style.pointerEvents='';last=j.sim;
 tg&&tg.HapticFeedback.notificationOccurred('success');render();
 const r=last.rarity,color=['#cfd8d5','#57c5ee','#ae6cf0','#ffa51f','#ff5fa2','#ffd45c'][r];
 const fx=document.createElement('div');fx.className='fx';
 fx.innerHTML=`<div class="flash" style="background:radial-gradient(circle,${color}aa,transparent 70%)"></div>`+
  (r?`<div class="title" style="color:${color}">${S.cfg.rarity[r][0]}!</div>`:'')+
  Array.from({length:[0,30,50,80,120,160][r]},(_,i)=>`<i style="left:${Math.random()*100}%;background:${i%3?color:'#fff'};animation-delay:${Math.random()*.6}s;--x:${Math.random()*160-80}px"></i>`).join('');
 document.body.appendChild(fx);setTimeout(()=>fx.remove(),2800);
}
function pick(k){if(busy)return;kind=k;last=null;render()}
function sell(id){ask('Продать боту?',()=>act('sell',{id}))}
function buy(id,price){ask('Купить за '+price+' игровых ₽?',()=>act('buy',{id,price}))}
function lot(id){$('main').innerHTML=sim(S.sims.find(s=>s.id==id))+`<div class="card"><input id="pr" inputmode="numeric" placeholder="Цена в игровых ₽"><div class="row">${btn('Выставить',`act('list',{id:${id},price:$('pr').value})`)}${btn('Отмена',"render()",'ghost')}</div></div>`}
async function donate(pack){const j=await api('donate',{pack});if(j)tg.openInvoice(j.link,s=>{if(s=='paid'){toast('Спасибо! ❤️');setTimeout(()=>act('state'),1500)}})}
setInterval(()=>{const t=$('t');if(t&&S){const f=left('free_in');f?t.textContent=hms(f):render()}},1000);
if(tg){tg.ready();tg.expand()}
api('state').then(j=>j?render():$('main').innerHTML='<div class="card">Открой игру через кнопку в боте 🤖</div>');
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    timeout = 20

    def log_message(self, *a):
        pass

    def send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.split("?")[0] == "/":
            self.send(200, HTML.encode(), "text/html")
        else:
            self.send(404, b"not found", "text/plain")

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", 0))
            if self.path != "/api" or not 0 < size <= 20000:
                raise GameError("Плохой запрос")
            body = json.loads(self.rfile.read(size))
            res = api(check_init_data(self.headers.get("X-Init-Data", "")), body)
        except GameError as e:
            res = {"error": str(e)}
        except Exception as e:
            print("API error:", repr(e))
            res = {"error": "Ошибка сервера"}
        self.send(200, json.dumps(res, ensure_ascii=False).encode(), "application/json")


# ───────────────────────── БОТ ─────────────────────────
def handle_update(up, botname):
    q = up.get("pre_checkout_query")
    if q:
        pack, _, uid = q["invoice_payload"].partition(":")
        ok = (pack in PACKS and uid == str(q["from"]["id"]) and q["currency"] == "XTR"
              and q["total_amount"] == PACKS[pack][0])
        tg("answerPreCheckoutQuery", pre_checkout_query_id=q["id"], ok=ok,
           **({} if ok else {"error_message": "Счёт устарел, открой магазин заново"}))
        return
    m = up.get("message")
    if not m or m["chat"]["type"] != "private":
        return
    uid, text = m["from"]["id"], m.get("text", "")
    name = m["from"].get("first_name", "Игрок")[:32]
    say = lambda t, **kw: tg("sendMessage", chat_id=uid, text=t, **kw)

    pay = m.get("successful_payment")
    if pay:
        pack = pay["invoice_payload"].partition(":")[0]
        stars, coins = PACKS[pack]
        ensure_user(uid, name)
        with lock, db:
            cur = db.execute("INSERT OR IGNORE INTO payments(charge,uid,stars,coins,created) VALUES(?,?,?,?,?)",
                             (pay["telegram_payment_charge_id"], uid, stars, coins, int(time.time())))
            if cur.rowcount:
                add(uid, coins)
        say(f"❤️ Спасибо за поддержку! Начислено {coins} игровых ₽.")
        for a in ADMIN_IDS:
            tg("sendMessage", chat_id=a, text=f"💰 Донат {stars}⭐ от {name} (ID {uid})")
        return

    cmd, _, arg = text.partition(" ")
    ref = int(arg[1:]) if cmd == "/start" and arg.startswith("r") and arg[1:].isdecimal() else None
    ensure_user(uid, name, ref)
    if cmd == "/id":
        say(f"Твой ID: {uid}")
    elif cmd == "/ref":
        say(f"Зови друзей, за каждого +{REF_BONUS} игровых ₽:\nhttps://t.me/{botname}?start=r{uid}")
    elif cmd == "/paysupport":
        say("Проблема с оплатой? Напиши /support и текст, админ ответит или вернёт звёзды.")
    elif cmd == "/support":
        if not arg.strip():
            say("Напиши так: /support твой вопрос")
            return
        for a in ADMIN_IDS:
            tg("sendMessage", chat_id=a, text=f"🆘 {name} (ID {uid}): {arg[:3000]}")
        say("Передал админу ✅")
    elif cmd == "/reply" and uid in ADMIN_IDS:
        to, _, answer = arg.partition(" ")
        if to.isdecimal() and answer:
            say("Отправлено" if tg("sendMessage", chat_id=int(to), text="Ответ админа: " + answer).get("ok")
                else "Не доставлено")
        else:
            say("Формат: /reply ID текст")
    elif cmd == "/terms":
        say("₽ и номера — игровые: это не SIM-карты и не права на номер, на деньги ₽ не меняются. Не звони и не пиши по выпавшим номерам: они случайные и могут принадлежать чужим людям. "
            "Донат — покупка игровых ₽ за Telegram Stars. Вопросы по оплате: /paysupport")
    else:
        say(f"Привет, {name}! 📶\nВыбивай красивые номера, собирай коллекцию и торгуй на маркете.",
            reply_markup={"inline_keyboard": [[{"text": "🎮 Играть", "web_app": {"url": WEBAPP_URL}}]]})


def main():
    if not BOT_TOKEN or not WEBAPP_URL.startswith("https://"):
        raise SystemExit("Задай BOT_TOKEN и WEBAPP_URL (https://...)")
    me = tg("getMe")
    if not me.get("ok"):
        raise SystemExit("Telegram не принял токен или нет связи: " + me.get("description", ""))
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    tg("deleteWebhook")
    tg("setChatMenuButton", menu_button={"type": "web_app", "text": "Играть", "web_app": {"url": WEBAPP_URL}})
    print(f"Бот @{me['result']['username']} запущен, порт {PORT}")
    offset = 0
    while True:
        r = tg("getUpdates", offset=offset, timeout=30,
               allowed_updates=["message", "pre_checkout_query"])
        if not r.get("ok"):
            time.sleep(3)
            continue
        for up in r["result"]:
            try:
                handle_update(up, me["result"]["username"])
            except Exception as e:
                print("Update error:", repr(e))
            offset = up["update_id"] + 1


if __name__ == "__main__":
    main()
