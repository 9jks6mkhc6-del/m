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

Номера вымышленные: коды +7 0XX в России не выдаются.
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
# секретные юзы-слова (только для NFT юз)
WORDS = ("mama papa love king gold boss cool star moon wolf fire lion hero cash rich baby "
         "life dark good best luck team wave snow rain blue pink time game play").split()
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
CREATE TABLE IF NOT EXISTS promo_used(code TEXT, uid INTEGER, PRIMARY KEY(code, uid));
""")
if "kind" not in [c[1] for c in db.execute("PRAGMA table_info(sims)")]:
    db.execute("ALTER TABLE sims ADD COLUMN kind TEXT DEFAULT 'sim'")
    db.commit()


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
    """Юзы 4–12 символов. 4 буквы = редкие, чем красивее тем реже. r=5: слово."""
    pick = random.choice
    abc = "abcdefghijklmnopqrstuvwxyz"
    cons, vow = "bdfgklmnprstvz", "aeiou"
    while True:
        if r == 5:
            return "@" + pick(WORDS)
        if r == 0:                                                 # 5–12 букв и цифр
            size = random.randint(5, 12)
            base = pick([pick(NOUN), pick(ADJ) + pick(NOUN)])
            if len(base) > size:
                continue
            return "@" + base + "".join(pick("0123456789") for _ in range(size - len(base)))
        if r == 4:
            name = pick(abc) * 4                                   # @aaaa
        elif r == 3:
            a, b = random.sample(abc, 2)
            name = a + b + b + a                                   # @anna
        elif r == 2:
            name = (pick(cons) + pick(vow)) * 2                    # @nana
        else:
            name = pick(cons) + pick(vow) + pick(cons) + pick(vow)  # @togi
            if name[:2] == name[2:]:
                continue
        if name not in WORDS:
            return "@" + name


def rarity(i):
    return SECRET if i == 5 else RARITY[i]


def value(s):
    return rarity(s["rarity"])[2] * KINDS[s["kind"]][2]


def new_sim(uid, kind="sim"):
    table = RARITY + [SECRET] if kind == "user" else RARITY
    weights = [x[1] for x in table]
    if kind == "user":
        weights[0] -= SECRET[1]
    for attempt in range(500):
        if attempt % 50 == 0:   # коротких юзов мало: если редкость разобрали, крутим заново
            r = random.choices(range(len(table)), weights=weights)[0]
        t = make_tail(r)
        if kind == "user":
            number, label = make_nick(r), "NFT юз"
        elif kind == "num":
            number, label = f"+888 {t[:3]} {t[3]} {t[4:]}", "NFT номер"
        else:
            number = f"+7 0{random.randint(0, 99):02d} {t[:3]}-{t[3:5]}-{t[5:]}"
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
        return {"sim": new_sim(uid, kind)}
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
 drop(){const f=left('free_in'),d=left('daily_in'),K=S.cfg.kinds[kind],free=kind=='sim'&&!f;return `<div class="row" style="margin-bottom:10px">${Object.entries(S.cfg.kinds).map(([k,v])=>btn(v[0],`pick('${k}')`,k==kind?'':'ghost tab')).join('')}</div>`+(last?sim(last,'','pop'):`<div class="sim r0" id="ph"><span class="op">◉ ${K[0]}</span><div class="n">${{sim:'+7 0•• •••-••-••',num:'+888 ••• • •••',user:'@••••'}[kind]}</div></div>`)+
  `<button class="big" id="roll" onclick="roll()">${free?'🎁 Выбить бесплатно':'🎲 Выбить за '+K[1]+' ₽'}</button>
  <div class="row">${btn(d?'Бонус через '+hms(d):'🎁 Бонус +'+S.cfg.daily,"act('daily')",'ghost')}</div>
  <div class="card" style="margin-top:12px">${f?'<small>Бесплатная симка через <b id="t">'+hms(f)+'</b></small>':''}
  ${S.cfg.rarity.slice(0,kind=='user'?6:5).map((r,i)=>`<div class="row"><span>${r[0]}</span><span style="text-align:right">${kind=='user'&&!i?(r[1]-S.cfg.rarity[5][1]).toFixed(1):r[1]}% · ${r[2]*K[2]} ₽</span></div>`).join('')}</div>`},
 mine(){return S.sims.length?S.sims.map(s=>sim(s,`<div class="row">${s.price?btn('Снять ('+s.price+' ₽)',`act('unlist',{id:${s.id}})`,'ghost'):btn('На маркет',`lot(${s.id})`,'ghost')+btn('Продать '+S.cfg.rarity[s.rarity][2]*S.cfg.kinds[s.kind][2],`sell(${s.id})`,'ghost')}</div>`)).join(''):'<div class="card">Пока пусто. Выбей первую симку 🎲</div>'},
 market(){return `<small>Комиссия с продавца ${S.cfg.fee}%</small><h3></h3>`+(lots.length?lots.map(s=>sim(s,`<div class="row"><span class="tag">${esc(s.seller)}</span>${s.owner==S.me.id?btn('Снять',`act('unlist',{id:${s.id}})`,'ghost'):btn('Купить '+s.price+' ₽',`buy(${s.id},${s.price})`,'ghost')}</div>`)).join(''):'<div class="card">Лотов пока нет</div>')},
 top(){return '<h3>🏆 Богачи</h3>'+top_.map((u,i)=>`<div class="card row"><b>${i+1}. ${esc(u.name)}</b><span style="text-align:right">${u.coins} ₽ · ${u.sims} симок</span></div>`).join('')},
 shop(){return '<h3>⭐ Донат</h3><small>₽ в игре ненастоящие, вывести их нельзя</small><h3></h3>'+Object.entries(S.cfg.packs).map(([k,[st,c]])=>`<div class="card row"><b>${c} ₽</b>${btn(st+' ⭐',`donate('${k}')`)}</div>`).join('')+
  `<h3>Промокод</h3><div class="card"><input id="code" placeholder="Введи код">${btn('Активировать',"act('promo',{code:$('code').value})")}</div>
  <div class="card">👥 Друг по ссылке = +${S.cfg.ref} ₽<br><small>Ссылку даст команда /ref в боте</small></div>`},
 admin(){if(!adm)return '';const s=adm.stats;return `<div class="card">👤 ${s.users} игроков · 📶 ${s.sims} симок · 🏪 ${s.lots} лотов · ⭐ ${s.stars}</div>
  <div class="card"><b>Игрок</b><input id="uid" inputmode="numeric" placeholder="ID игрока"><input id="am" placeholder="₽ (можно с минусом)"><div class="row">${btn('Начислить',"admin('adm_coins',{uid:$('uid').value,amount:$('am').value})")}${btn('Бан / разбан',"admin('adm_ban',{uid:$('uid').value})",'ghost')}</div></div>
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
 const el=document.querySelector('.sim');el.classList.add('spin');const n=el.querySelector('.n');
 busy=true;$('nav').style.pointerEvents='none';
 const i=setInterval(()=>n.textContent=kind=='user'?'@'+Math.random().toString(36).slice(2,6):kind=='num'?'+888 '+String(Math.random()).slice(2,5)+' '+String(Math.random()).slice(5,6)+' '+String(Math.random()).slice(6,9):'+7 0'+String(Math.random()).slice(2,4)+' '+String(Math.random()).slice(2,5)+'-'+String(Math.random()).slice(2,4)+'-'+String(Math.random()).slice(2,4),60);
 setTimeout(()=>{clearInterval(i);busy=false;$('nav').style.pointerEvents='';last=j.sim;tg&&tg.HapticFeedback.notificationOccurred('success');render()},1300);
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
        say("₽ и номера — игровые: не настоящие телефонные номера, на деньги не меняются. "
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
