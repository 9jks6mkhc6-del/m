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
import hashlib, hmac, json, os, random, shutil, sqlite3, tempfile, threading, time, uuid
import urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl

# ───────────────────────── НАСТРОЙКИ ─────────────────────────
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
WEBAPP_URL = os.getenv("WEBAPP_URL", "")
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
PORT = int(os.getenv("PORT", "8080"))
DB_PATH = os.getenv("DB_PATH") or os.path.join(os.getenv("DATA_DIR") or ".", "simka.db")

START_COINS = 500
ROLL_COST = 100
FREE_EVERY = 3600          # бесплатный ролл раз в час
DAILY_BONUS = 200
REF_BONUS = 300
MARKET_FEE = 5             # % комиссии маркета
MAINTENANCE = 0            # 1 = техработы (меняется в админке)
CRAFT_NEED = 5             # сколько предметов одной редкости нужно для крафта
# достижения: (ключ, название, метрика, цель, награда ₽)
ACHIEVEMENTS = [
    ("r1", "Первый прокрут", "rolls", 1, 100), ("r10", "Разогрелся", "rolls", 10, 300),
    ("r100", "Симкоман", "rolls", 100, 2000), ("b3", "Выбей Легенду", "best", 3, 1000),
    ("b4", "Выбей Миф", "best", 4, 3000), ("b5", "Выбей Секрет", "best", 5, 10000),
    ("i20", "Коллекционер: 20 предметов", "items", 20, 500), ("c1", "Первый крафт", "crafted", 1, 200),
    ("f3", "Позови 3 друзей", "refs", 3, 1000)]
MAX_PRICE = 10_000_000
PACKS = {"s": (15, 1000), "m": (25, 5000), "l": (50, 10000), "xl": (75, 20000)}  # id: (звёзды, ₽)

# редкость: (название, шанс в %, цена продажи системе)
RARITY = [("Обычная", 41.0, 25), ("Редкая", 30.0, 50), ("Эпик", 18.0, 100),
          ("Легенда", 8.0, 250), ("Миф", 3.0, 800)]
OPERATORS = ["Вжух", "Пельмень", "Кактус", "Космо"]
# тип: (название, цена прокрута, множитель цены продажи). NFT здесь игровые, не в блокчейне
KINDS = {"sim": ("Симка", ROLL_COST, 1), "num": ("NFT номер", 300, 3), "user": ("NFT юз", 300, 3)}
ADJ = ["dark", "lucky", "crazy", "cosmo", "silent", "golden", "mega", "frost", "neon", "wild"]
NOUN = ["fox", "wolf", "cat", "king", "boss", "ninja", "panda", "tiger", "raven", "shark"]
# 6-я редкость, бывает у всех типов
SECRET = ("Секрет", 1.0, 1000)
CHANNEL = os.getenv("CHANNEL", "")    # @канал для бонуса за подписку (бот должен быть там админом)
SUB_BONUS = 500
STREAK_STEP = 50                      # +столько за каждый день серии, максимум 7 дней
POINTS = [1, 3, 10, 30, 100, 300]     # очки сезона за редкость
SEASON_PRIZES = [5000, 3000, 1000]    # топ-3 недели
QUESTS = [("roll", "Сделай 5 прокрутов", 5, 150), ("craft", "Скрафти предмет", 1, 200),
          ("deal", "Выставь лот на маркет или аукцион", 1, 100)]
BOTNAME = ""

# ───────────────────────── БАЗА ─────────────────────────
lock = threading.RLock()
DB_WARNING = ""


def open_db():
    """Создаёт папку для базы. Если туда нельзя писать, берёт файл рядом с ботом и предупреждает."""
    global DB_PATH, DB_WARNING
    try:
        os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
        if not os.path.exists(DB_PATH) and os.path.exists("simka.db"):
            shutil.copy("simka.db", DB_PATH)          # переносим старую базу на постоянный диск
        conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        conn.execute("PRAGMA user_version=1")          # проверяем, что запись работает
        return conn
    except (OSError, sqlite3.Error) as e:
        DB_WARNING = (f"⚠️ Не могу открыть базу {DB_PATH!r}: {e}. Временно использую simka.db рядом с ботом, "
                      "после перезапуска данные могут пропасть. Проверь DB_PATH.")
        print(DB_WARNING, flush=True)
        DB_PATH = "simka.db"
        return sqlite3.connect(DB_PATH, check_same_thread=False)


db = open_db()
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


db.executescript("""
CREATE TABLE IF NOT EXISTS feed(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, rarity INTEGER,
  number TEXT, at INTEGER);
CREATE TABLE IF NOT EXISTS log(id INTEGER PRIMARY KEY AUTOINCREMENT, admin INTEGER, text TEXT, at INTEGER);
CREATE TABLE IF NOT EXISTS claimed(uid INTEGER, key TEXT, PRIMARY KEY(uid, key));
CREATE TABLE IF NOT EXISTS daily(day INTEGER PRIMARY KEY, rolls INTEGER);
""")
have = [c[1] for c in db.execute("PRAGMA table_info(users)")]
for col in ("seen", "best", "crafted", "refs"):
    if col not in have:
        db.execute(f"ALTER TABLE users ADD COLUMN {col} INTEGER DEFAULT 0")
        if col == "best":
            db.execute("UPDATE users SET best=COALESCE((SELECT MAX(rarity) FROM sims WHERE owner=users.id),0)")
db.commit()

db.executescript("""
CREATE TABLE IF NOT EXISTS auctions(id INTEGER PRIMARY KEY AUTOINCREMENT, sim INTEGER, seller INTEGER,
  bid INTEGER, bidder INTEGER, ends INTEGER);
CREATE TABLE IF NOT EXISTS trades(id INTEGER PRIMARY KEY AUTOINCREMENT, src INTEGER, dst INTEGER,
  give INTEGER, want INTEGER, at INTEGER);
CREATE TABLE IF NOT EXISTS quests(uid INTEGER, day INTEGER, key TEXT, n INTEGER DEFAULT 0,
  done INTEGER DEFAULT 0, PRIMARY KEY(uid, day, key));
CREATE TABLE IF NOT EXISTS season(week INTEGER, uid INTEGER, points INTEGER, PRIMARY KEY(week, uid));
""")
if "auc" not in [c[1] for c in db.execute("PRAGMA table_info(sims)")]:
    db.execute("ALTER TABLE sims ADD COLUMN auc INTEGER DEFAULT 0")
if "streak" not in [c[1] for c in db.execute("PRAGMA table_info(users)")]:
    db.execute("ALTER TABLE users ADD COLUMN streak INTEGER DEFAULT 0")
if "luck_kind" not in [c[1] for c in db.execute("PRAGMA table_info(users)")]:
    db.execute("ALTER TABLE users ADD COLUMN luck_kind TEXT DEFAULT ''")
db.execute("UPDATE users SET coins=0 WHERE coins<0")
# один раз сбрасываем старые сохранённые шансы, чтобы заработали новые
if not db.execute("SELECT 1 FROM settings WHERE key='v3'").fetchone():
    db.execute("DELETE FROM settings WHERE key='chances'")
    db.execute("INSERT INTO settings VALUES('v3','1')")
db.commit()

# настройки, которые меняются из админки: ключ -> (название, мин, макс)
TUNABLE = {"cost_sim": ("Цена симки", 1, 10**6), "cost_num": ("Цена NFT номера", 1, 10**6),
           "cost_user": ("Цена NFT юза", 1, 10**6), "daily": ("Ежедневный бонус", 0, 10**6),
           "ref": ("Бонус за друга", 0, 10**6), "free_min": ("Бесплатная симка раз в, мин", 1, 10**5),
           "fee": ("Комиссия маркета, %", 0, 90), "maintenance": ("Техработы (1 = да)", 0, 1)}


def current_cfg():
    return {"cost_sim": KINDS["sim"][1], "cost_num": KINDS["num"][1], "cost_user": KINDS["user"][1],
            "daily": DAILY_BONUS, "ref": REF_BONUS, "free_min": FREE_EVERY // 60,
            "fee": MARKET_FEE, "maintenance": MAINTENANCE}


def apply_cfg(c):
    global ROLL_COST, DAILY_BONUS, REF_BONUS, FREE_EVERY, MARKET_FEE, MAINTENANCE
    for k in KINDS:
        KINDS[k] = (KINDS[k][0], c["cost_" + k], KINDS[k][2])
    ROLL_COST, DAILY_BONUS, REF_BONUS = c["cost_sim"], c["daily"], c["ref"]
    FREE_EVERY, MARKET_FEE, MAINTENANCE = c["free_min"] * 60, c["fee"], c["maintenance"]


row = db.execute("SELECT val FROM settings WHERE key='cfg'").fetchone()
if row:
    apply_cfg(json.loads(row[0]))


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
            db.execute("UPDATE users SET name=?, seen=? WHERE id=?", (name, int(time.time()), uid))
            return
        now = int(time.time())
        db.execute("INSERT INTO users(id,name,coins,created,seen) VALUES(?,?,?,?,?)",
                   (uid, name, START_COINS, now, now))
        if ref and ref != uid:
            db.execute("UPDATE users SET coins=coins+?, refs=refs+1 WHERE id=?", (REF_BONUS, ref))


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
    if best >= 6:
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
        if r == 5:                                  # секрет: 777 0 777
            a, b = random.sample("0123456789", 2)
            return a * 3 + b + a * 3
        if r == 4:
            x = d()
            t = x * 7 if random.random() < 0.1 else random.choice([x * 6 + d(), d() + x * 6])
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
    table = RARITY + [SECRET]
    weights = [x[1] for x in table]
    weights[0] = max(0, weights[0] - SECRET[1])
    for attempt in range(500):
        if force:
            r = max(force, 0)          # -1 = гарант на Обычную
        elif attempt % 50 == 0:   # коротких юзов мало: если редкость разобрали, крутим заново
            r = random.choices(range(len(table)), weights=weights)[0]
        t = "" if kind == "user" else make_tail(r)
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


def week_now():
    return (int(time.time()) // 86400 + 3) // 7          # неделя с понедельника (UTC)


def bump(uid, key):
    day = int(time.time()) // 86400
    db.execute("INSERT OR IGNORE INTO quests(uid,day,key) VALUES(?,?,?)", (uid, day, key))
    db.execute("UPDATE quests SET n=n+1 WHERE uid=? AND day=? AND key=?", (uid, day, key))


def quest_list(uid):
    have = {r["key"]: r for r in rows("SELECT * FROM quests WHERE uid=? AND day=?", uid, int(time.time()) // 86400)}
    return [{"key": k, "title": t, "goal": goal, "reward": rw, "have": min(have.get(k, {}).get("n", 0), goal),
             "done": have.get(k, {}).get("done", 0)} for k, t, goal, rw in QUESTS]


def mine(uid, pid):
    """Мой свободный предмет (не на аукционе)."""
    s = one("SELECT * FROM sims WHERE id=? AND owner=?", num(pid, 1, 10**12), uid)
    if not s:
        raise GameError("Предмет не найден")
    if s["auc"]:
        raise GameError("Этот предмет сейчас на аукционе")
    return s


def move(sim_id, owner):
    db.execute("UPDATE sims SET owner=?, price=NULL, auc=0 WHERE id=?", (owner, sim_id))
    db.execute("DELETE FROM trades WHERE give=? OR want=?", (sim_id, sim_id))


def player_id(uid, value_):
    to = num(value_, 1, 10**15)
    if to == uid:
        raise GameError("Это твой ID")
    if not one("SELECT id FROM users WHERE id=? AND banned=0", to):
        raise GameError("Игрок не найден. Он должен хоть раз запустить бота")
    return to


def cancel_auction(x):
    if x["bidder"]:
        add(x["bidder"], x["bid"])
    db.execute("UPDATE sims SET auc=0 WHERE id=?", (x["sim"],))
    db.execute("DELETE FROM auctions WHERE id=?", (x["id"],))


def settle():
    """Закрыть законченные аукционы и раздать призы прошлой недели. Возвращает уведомления."""
    out, now, week = [], int(time.time()), week_now()
    with lock, db:
        for x in rows("SELECT * FROM auctions WHERE ends<=?", now):
            sim = one("SELECT * FROM sims WHERE id=?", x["sim"])
            if sim and x["bidder"]:
                got = x["bid"] * (100 - MARKET_FEE) // 100
                add(x["seller"], got)
                move(sim["id"], x["bidder"])
                out += [(x["bidder"], f"🔨 Ты выиграл аукцион: {sim['number']}"),
                        (x["seller"], f"🔨 Продано на аукционе: {sim['number']}, тебе +{got} ₽")]
            elif sim:
                db.execute("UPDATE sims SET auc=0 WHERE id=?", (sim["id"],))
                out.append((x["seller"], f"🔨 Аукцион без ставок, {sim['number']} вернулся к тебе"))
            db.execute("DELETE FROM auctions WHERE id=?", (x["id"],))
        row = one("SELECT val FROM settings WHERE key='week'")
        if row and int(row["val"]) < week:
            best = rows("""SELECT s.uid FROM season s JOIN users u ON u.id=s.uid WHERE s.week=? AND u.banned=0
                           ORDER BY s.points DESC, s.uid LIMIT ?""", int(row["val"]), len(SEASON_PRIZES))
            for place, (w, prize) in enumerate(zip(best, SEASON_PRIZES), 1):
                add(w["uid"], prize)
                out.append((w["uid"], f"🏁 Сезон окончен! Ты {place}-й, приз +{prize} ₽"))
        db.execute("INSERT OR REPLACE INTO settings VALUES('week',?)", (str(week),))
    return out


def send_all(out):
    for uid, text in out:
        tg("sendMessage", chat_id=uid, text=text)


def worker():
    while True:
        try:
            send_all(settle())
        except Exception as e:
            print("Worker error:", repr(e))
        time.sleep(15)


def dropped(uid, sim):
    """Запомнить лучший дроп и записать редкое в зал славы."""
    db.execute("UPDATE users SET best=MAX(best,?) WHERE id=?", (sim["rarity"], uid))
    week, pts = week_now(), POINTS[sim["rarity"]]
    db.execute("INSERT OR IGNORE INTO season VALUES(?,?,0)", (week, uid))
    db.execute("UPDATE season SET points=points+? WHERE week=? AND uid=?", (pts, week, uid))
    if sim["rarity"] >= 3:
        name = one("SELECT name FROM users WHERE id=?", uid)["name"]
        db.execute("INSERT INTO feed(name,rarity,number,at) VALUES(?,?,?,?)",
                   (name, sim["rarity"], sim["number"], int(time.time())))


def progress(uid):
    u = one("SELECT * FROM users WHERE id=?", uid)
    u["items"] = one("SELECT COUNT(*) c FROM sims WHERE owner=?", uid)["c"]
    done = {r["key"] for r in rows("SELECT key FROM claimed WHERE uid=?", uid)}
    return [{"key": k, "title": t, "have": min(u[m], goal), "goal": goal, "reward": rw, "done": k in done}
            for k, t, m, goal, rw in ACHIEVEMENTS]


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


def send_file(chat_id, filename, blob, caption=""):
    mark = uuid.uuid4().hex
    body = b""
    for k, v in (("chat_id", str(chat_id)), ("caption", caption)):
        body += f'--{mark}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    body += (f'--{mark}\r\nContent-Disposition: form-data; name="document"; filename="{filename}"\r\n'
             f'Content-Type: application/octet-stream\r\n\r\n').encode() + blob + f"\r\n--{mark}--\r\n".encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{BOT_TOKEN}/sendDocument", body,
                                 {"Content-Type": "multipart/form-data; boundary=" + mark})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    except Exception as e:
        return {"ok": False, "description": type(e).__name__}


def later(fn, *a, **kw):
    threading.Thread(target=fn, args=a, kwargs=kw, daemon=True).start()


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
                    "rarity": RARITY + [SECRET], "packs": PACKS, "kinds": KINDS, "need": CRAFT_NEED},
            "ach": progress(uid), "quests": quest_list(uid), "bot": BOTNAME,
            "channel": CHANNEL if CHANNEL and not one("SELECT 1 x FROM claimed WHERE uid=? AND key='sub'", uid) else "",
            "sub_bonus": SUB_BONUS,
            "trades": rows("""SELECT t.id, t.src, t.dst, u.name, a.number give, b.number want, a.rarity gr, b.rarity wr FROM trades t
                JOIN users u ON u.id=CASE WHEN t.src=? THEN t.dst ELSE t.src END
                JOIN sims a ON a.id=t.give JOIN sims b ON b.id=t.want
                WHERE t.src=? OR t.dst=? ORDER BY t.id DESC""", uid, uid, uid)}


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
        day = now // 86400
        db.execute("INSERT OR IGNORE INTO daily VALUES(?,0)", (day,))
        db.execute("UPDATE daily SET rolls=rolls+1 WHERE day=?", (day,))
        bump(uid, "roll")
        luck = u["luck"]
        if u["luck_kind"] and u["luck_kind"] != kind:
            luck = 0                      # гарант ждёт прокрут своего типа
        if luck:
            db.execute("UPDATE users SET luck=0, luck_kind='' WHERE id=?", (uid,))
        sim = new_sim(uid, kind, luck)
        dropped(uid, sim)
        return {"sim": sim}
    if a == "craft":
        kind, level = str(p.get("kind")), num(p.get("rarity"), 0, 3)
        if kind not in KINDS:
            raise GameError("Нет такого типа")
        used = rows("SELECT id FROM sims WHERE owner=? AND kind=? AND rarity=? AND price IS NULL AND auc=0 ORDER BY id LIMIT ?",
                    uid, kind, level, CRAFT_NEED)
        if len(used) < CRAFT_NEED:
            raise GameError(f"Нужно {CRAFT_NEED} одинаковой редкости (не на маркете)")
        for x in used:
            db.execute("DELETE FROM sims WHERE id=?", (x["id"],))
            db.execute("DELETE FROM trades WHERE give=? OR want=?", (x["id"], x["id"]))
        sim = new_sim(uid, kind, level + 1)
        bump(uid, "craft")
        db.execute("UPDATE users SET crafted=crafted+1 WHERE id=?", (uid,))
        dropped(uid, sim)
        return {"sim": sim}
    if a == "gift":
        s, to = mine(uid, p.get("id")), player_id(uid, p.get("to"))
        move(s["id"], to)
        return {"msg": "Подарок отправлен 🎁", "notify": (to, f"🎁 {u['name']} дарит тебе {s['number']}")}
    if a == "trade_users":
        q = str(p.get("q", "")).strip()[:32]
        return {"people": rows("""SELECT u.id, u.name, COUNT(s.id) n, MAX(s.rarity) best FROM users u
                JOIN sims s ON s.owner=u.id AND s.auc=0 WHERE u.id!=? AND u.banned=0
                AND (?='' OR instr(u.name, ?)>0 OR CAST(u.id AS TEXT)=?)
                GROUP BY u.id ORDER BY u.seen DESC LIMIT 30""", uid, q, q, q)}
    if a == "trade_items":
        to = player_id(uid, p.get("to"))
        return {"items": rows("SELECT * FROM sims WHERE owner=? AND auc=0 ORDER BY rarity DESC, id DESC LIMIT 100", to)}
    if a == "trade_new":
        s, to = mine(uid, p.get("id")), player_id(uid, p.get("to"))
        want = one("SELECT * FROM sims WHERE id=? AND owner=? AND auc=0", num(p.get("want"), 1, 10**12), to)
        if not want:
            raise GameError("Этого предмета у игрока уже нет")
        if one("SELECT 1 x FROM trades WHERE src=? AND give=? AND want=?", uid, s["id"], want["id"]):
            raise GameError("Такое предложение уже отправлено")
        if one("SELECT COUNT(*) c FROM trades WHERE src=?", uid)["c"] >= 10:
            raise GameError("Слишком много предложений, отмени старые")
        db.execute("INSERT INTO trades(src,dst,give,want,at) VALUES(?,?,?,?,?)", (uid, to, s["id"], want["id"], now))
        return {"msg": "Предложение отправлено",
                "notify": (to, f"🔁 {u['name']} предлагает {s['number']} за твой {want['number']}. Ответь во вкладке «Обмен»")}
    if a in ("trade_ok", "trade_no"):
        t = one("SELECT * FROM trades WHERE id=? AND (src=? OR dst=?)", num(p.get("id"), 1, 10**12), uid, uid)
        if not t:
            raise GameError("Предложения уже нет")
        if a == "trade_no":
            db.execute("DELETE FROM trades WHERE id=?", (t["id"],))
            return {"msg": "Обмен отменён"}
        if t["dst"] != uid:
            raise GameError("Принять может только получатель")
        give = one("SELECT * FROM sims WHERE id=? AND owner=? AND auc=0", t["give"], t["src"])
        want = one("SELECT * FROM sims WHERE id=? AND owner=? AND auc=0", t["want"], uid)
        if not give or not want or one("SELECT banned FROM users WHERE id=?", t["src"])["banned"]:
            raise GameError("Обмен больше недоступен")
        move(give["id"], uid)
        move(want["id"], t["src"])
        return {"msg": "Обмен прошёл ✅", "notify": (t["src"], f"🔁 Обмен принят: ты получил {want['number']}")}
    if a == "auc_new":
        s, start = mine(uid, p.get("id")), num(p.get("price"))
        hours = num(p.get("hours"), 1, 24)
        db.execute("UPDATE sims SET auc=1, price=NULL WHERE id=?", (s["id"],))
        db.execute("DELETE FROM trades WHERE give=? OR want=?", (s["id"], s["id"]))
        db.execute("INSERT INTO auctions(sim,seller,bid,ends) VALUES(?,?,?,?)", (s["id"], uid, start, now + hours * 3600))
        bump(uid, "deal")
        return {"msg": "Аукцион начался 🔨"}
    if a == "auc_list":
        return {"lots": rows("""SELECT s.*, x.id aid, x.bid, x.bidder, x.seller, x.ends - ? "left", u.name seller_name
                FROM auctions x JOIN sims s ON s.id=x.sim JOIN users u ON u.id=x.seller
                WHERE x.ends>? ORDER BY x.ends LIMIT 100""", now, now)}
    if a == "auc_bid":
        x = one("SELECT * FROM auctions WHERE id=? AND ends>?", num(p.get("id"), 1, 10**12), now)
        if not x:
            raise GameError("Аукцион уже закончился")
        if x["seller"] == uid or x["bidder"] == uid:
            raise GameError("Это твой лот" if x["seller"] == uid else "Твоя ставка уже лидирует")
        amount = num(p.get("amount"))
        low = x["bid"] + max(1, x["bid"] // 20) if x["bidder"] else x["bid"]
        if amount < low:
            raise GameError(f"Минимальная ставка {low} ₽")
        spend(uid, amount)                      # ставка замораживается
        if x["bidder"]:
            add(x["bidder"], x["bid"])
        db.execute("UPDATE auctions SET bid=?, bidder=?, ends=MAX(ends,?) WHERE id=?", (amount, uid, now + 60, x["id"]))
        res = {"msg": "Ставка принята"}
        if x["bidder"]:
            res["notify"] = (x["bidder"], f"🔨 Твою ставку перебили, {x['bid']} ₽ вернулись")
        return res
    if a == "quest":
        q = next((x for x in quest_list(uid) if x["key"] == p.get("key")), None)
        if not q or q["done"] or q["have"] < q["goal"]:
            raise GameError("Задание ещё не выполнено")
        db.execute("UPDATE quests SET done=1 WHERE uid=? AND day=? AND key=?", (uid, now // 86400, q["key"]))
        add(uid, q["reward"])
        return {"msg": f"+{q['reward']} ₽"}
    if a == "season":
        week = week_now()
        monday = (week * 7 - 3 + 7) * 86400
        return {"season": {"left": monday - now, "prizes": SEASON_PRIZES,
                "top": rows("""SELECT u.name, s.uid, s.points FROM season s JOIN users u ON u.id=s.uid
                        WHERE s.week=? AND u.banned=0 ORDER BY s.points DESC, s.uid LIMIT 20""", week)}}
    if a == "claim":
        key = str(p.get("key"))
        item = next((x for x in progress(uid) if x["key"] == key), None)
        if not item or item["done"] or item["have"] < item["goal"]:
            raise GameError("Награда пока недоступна")
        db.execute("INSERT INTO claimed VALUES(?,?)", (uid, key))
        add(uid, item["reward"])
        return {"msg": f"+{item['reward']} ₽"}
    if a == "fame":
        return {"feed": rows("SELECT * FROM feed ORDER BY id DESC LIMIT 30")}
    if a == "daily":
        if u["daily_at"] > now:
            raise GameError("Бонус уже забран")
        # серия не сгорает, если забрать в течение суток после открытия
        streak = u["streak"] + 1 if u["daily_at"] and now - u["daily_at"] <= 86400 else 1
        bonus = DAILY_BONUS + STREAK_STEP * (min(streak, 7) - 1)
        db.execute("UPDATE users SET daily_at=?, streak=? WHERE id=?", (now + 86400, streak, uid))
        add(uid, bonus)
        return {"msg": f"+{bonus} ₽ · серия {streak} дн."}
    if a in ("sell", "list", "unlist"):
        s = mine(uid, p.get("id"))
        if a == "sell":
            db.execute("DELETE FROM sims WHERE id=?", (s["id"],))
            db.execute("DELETE FROM trades WHERE give=? OR want=?", (s["id"], s["id"]))
            add(uid, value(s))
            return {"msg": f"Продано за {value(s)} ₽"}
        price = num(p.get("price")) if a == "list" else None
        db.execute("UPDATE sims SET price=? WHERE id=?", (price, s["id"]))
        if price:
            bump(uid, "deal")
        return {"msg": "Выставлено на маркет" if price else "Снято с маркета"}
    if a == "buy":
        s = one("SELECT * FROM sims WHERE id=? AND price IS NOT NULL", num(p.get("id"), 1, 10**12))
        if not s or s["price"] != num(p.get("price")):
            raise GameError("Лот уже ушёл или цена изменилась")
        if s["owner"] == uid:
            raise GameError("Это твой лот")
        spend(uid, s["price"])
        add(s["owner"], s["price"] * (100 - MARKET_FEE) // 100)
        move(s["id"], uid)
        got = s["price"] * (100 - MARKET_FEE) // 100
        return {"msg": "Номер твой!", "notify": (s["owner"], f"💸 Купили {s['number']}! Тебе +{got} ₽")}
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


def log(admin, text):
    db.execute("INSERT INTO log(admin,text,at) VALUES(?,?,?)", (admin, text, int(time.time())))


def dashboard():
    day = int(time.time()) // 86400
    start = day * 86400
    rolls = one("SELECT rolls FROM daily WHERE day=?", day)
    avg = {}
    for k, (_, cost, mult) in KINDS.items():
        table = [(r[1], r[2]) for r in RARITY]
        table[0] = (max(0, table[0][0] - SECRET[1]), table[0][1])
        table.append((SECRET[1], SECRET[2]))
        avg[k] = round(sum(c * v for c, v in table) / 100 * mult)
    return {"stats": one("""SELECT (SELECT COUNT(*) FROM users) users,
              (SELECT COUNT(*) FROM users WHERE created>=?) new,
              (SELECT COUNT(*) FROM users WHERE seen>=?) active,
              (SELECT COUNT(*) FROM sims) sims,
              (SELECT COUNT(*) FROM sims WHERE price IS NOT NULL) lots,
              (SELECT COALESCE(SUM(coins),0) FROM users) coins,
              (SELECT COALESCE(SUM(stars),0) FROM payments WHERE refunded=0) stars,
              (SELECT COALESCE(SUM(stars),0) FROM payments WHERE refunded=0 AND created>=?) stars_today""",
                         start, start, start),
            "rolls_today": rolls["rolls"] if rolls else 0, "avg": avg,
            "by_rarity": rows("SELECT rarity, COUNT(*) c FROM sims GROUP BY rarity"),
            "cfg": current_cfg(), "tunable": TUNABLE,
            "pays": rows("""SELECT p.rowid rid, p.*, u.name FROM payments p LEFT JOIN users u ON u.id=p.uid
                            ORDER BY p.created DESC LIMIT 30"""),
            "promos": rows("SELECT * FROM promos"),
            "log": rows("SELECT * FROM log ORDER BY id DESC LIMIT 30")}


def player(target):
    u = one("SELECT * FROM users WHERE id=?", target)
    if not u:
        raise GameError("Игрок не найден")
    u["stars"] = one("SELECT COALESCE(SUM(stars),0) c FROM payments WHERE uid=? AND refunded=0", target)["c"]
    u["total"] = one("SELECT COUNT(*) c FROM sims WHERE owner=?", target)["c"]
    u["items"] = rows("SELECT * FROM sims WHERE owner=? ORDER BY rarity DESC, id DESC LIMIT 30", target)
    return u


def backup(admin):
    path = os.path.join(tempfile.gettempdir(), f"simka-{uuid.uuid4().hex}.db")
    copy = sqlite3.connect(path)
    with lock:
        db.backup(copy)
    copy.close()
    with open(path, "rb") as f:
        res = send_file(admin, "simka-backup.db", f.read(), "💾 Бэкап базы. Никому не пересылай: тут данные игроков.")
    os.remove(path)
    if not res.get("ok"):
        tg("sendMessage", chat_id=admin, text="Бэкап не отправился: " + res.get("description", ""))


def admin_action(uid, a, p):
    if uid not in ADMIN_IDS:
        raise GameError("Нет доступа")
    target = lambda: num(p.get("uid"), 1, 10**15)
    if a == "adm_dash":
        with lock:
            return {"dash": dashboard()}
    if a == "adm_find":
        q = str(p.get("q", "")).strip()[:32]
        with lock:
            if q.isdecimal():
                found = rows("SELECT id,name,coins,banned FROM users WHERE id=?", int(q) if len(q) < 16 else 0)
            else:
                found = rows("""SELECT id,name,coins,banned FROM users WHERE instr(name, ?) > 0 OR ?=''
                                ORDER BY seen DESC LIMIT 30""", q, q)
        return {"found": found}
    if a == "adm_player":
        with lock:
            return {"player": player(target())}
    if a == "adm_backup":
        later(backup, uid)
        return {"msg": "Отправляю базу тебе в чат с ботом"}
    if a == "adm_broadcast":
        text = str(p.get("text", "")).strip()[:4000]
        if not text:
            raise GameError("Пустой текст")
        if p.get("test"):
            tg("sendMessage", chat_id=uid, text=text)
            return {"msg": "Отправил только тебе"}
        later(broadcast, text, uid)
        with lock, db:
            log(uid, "Рассылка: " + text[:60])
        return {"msg": "Рассылка запущена"}
    if a == "adm_msg":
        text = str(p.get("text", "")).strip()[:3000]
        if not text:
            raise GameError("Пустой текст")
        if not tg("sendMessage", chat_id=target(), text="✉️ Сообщение от админа: " + text).get("ok"):
            raise GameError("Не доставлено")
        return {"msg": "Отправлено"}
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
            db.execute("UPDATE users SET coins=MAX(0,coins-?) WHERE id=?", (pay["coins"], pay["uid"]))
            log(uid, f"Возврат {pay['stars']}⭐ игроку {pay['uid']}")
        return {"msg": "Звёзды возвращены, игровые ₽ списаны"}

    if a == "adm_bonus":
        amount = num(p.get("amount"), 1, 10**6)
        text = str(p.get("text", "")).strip()[:1000] or "🎉 Бонус всем игрокам!"
        with lock, db:
            n = db.execute("UPDATE users SET coins=coins+? WHERE banned=0", (amount,)).rowcount
            log(uid, f"Бонус всем: +{amount} ₽ ({n} игроков)")
        later(broadcast, f"{text}\n💸 +{amount} ₽ уже на балансе", uid)
        return {"msg": f"Выдано {n} игрокам"}

    notify = None
    with lock, db:
        if a == "adm_coins":
            t, amount = target(), num(p.get("amount"), -MAX_PRICE, MAX_PRICE)
            if not db.execute("UPDATE users SET coins=MAX(0,coins+?) WHERE id=?", (amount, t)).rowcount:
                raise GameError("Игрок не найден")
            log(uid, f"{amount:+} ₽ игроку {t}")
        elif a == "adm_ban":
            t = target()
            if t in ADMIN_IDS:
                raise GameError("Админа забанить нельзя")
            if not db.execute("UPDATE users SET banned=1-banned WHERE id=?", (t,)).rowcount:
                raise GameError("Игрок не найден")
            db.execute("UPDATE sims SET price=NULL WHERE owner=?", (t,))
            if one("SELECT banned FROM users WHERE id=?", t)["banned"]:
                for x in rows("SELECT * FROM auctions WHERE seller=?", t):
                    cancel_auction(x)
                db.execute("DELETE FROM trades WHERE src=? OR dst=?", (t, t))
            log(uid, f"Бан/разбан {t}")
        elif a == "adm_luck":
            t = num(p.get("uid") or uid, 1, 10**15)
            level = num(p.get("rarity"), -1, 5)          # -1 = снять
            kind = str(p.get("kind") or "")
            if kind and kind not in KINDS:
                raise GameError("Нет такого типа")
            luck = 0 if level < 0 else (level or -1)
            if not db.execute("UPDATE users SET luck=?, luck_kind=? WHERE id=?",
                              (luck, kind if luck else "", t)).rowcount:
                raise GameError("Игрок не найден. Он должен хоть раз запустить бота")
            what = f"{rarity(level)[0]}, {KINDS[kind][0] if kind else 'любой тип'}" if luck else "снят"
            log(uid, f"Гарант ({what}) игроку {t}")
        elif a == "adm_gift":
            t, level, kind = target(), num(p.get("level"), 0, 5), str(p.get("kind"))
            if kind not in KINDS:
                raise GameError("Нет такого типа")
            player(t)
            sim = new_sim(t, kind, level) if level else None
            if not sim:
                raise GameError("Дарить можно от Редкой и выше")
            notify = (t, f"🎁 Подарок от админа: {sim['number']} ({rarity(level)[0]})")
            log(uid, f"Подарил {sim['number']} игроку {t}")
        elif a == "adm_delitem":
            x = one("SELECT * FROM sims WHERE id=?", num(p.get("id"), 1, 10**12))
            if not x:
                raise GameError("Предмет не найден")
            for auc in rows("SELECT * FROM auctions WHERE sim=?", x["id"]):
                cancel_auction(auc)
            db.execute("DELETE FROM sims WHERE id=?", (x["id"],))
            db.execute("DELETE FROM trades WHERE give=? OR want=?", (x["id"], x["id"]))
            log(uid, f"Удалил {x['number']} у {x['owner']}")
        elif a == "adm_promo":
            code = str(p.get("code", "")).strip().upper()[:32]
            if not code:
                raise GameError("Впиши код")
            coins, uses = num(p.get("coins")), num(p.get("uses"), 1, 100000)
            db.execute("INSERT OR REPLACE INTO promos VALUES(?,?,?)", (code, coins, uses))
            log(uid, f"Промокод {code}: {coins} ₽ × {uses}")
        elif a == "adm_delpromo":
            db.execute("DELETE FROM promos WHERE code=?", (str(p.get("code", "")),))
            log(uid, f"Удалил промокод {p.get('code')}")
        elif a == "adm_settings":
            given = p.get("cfg") if isinstance(p.get("cfg"), dict) else {}
            new = current_cfg()
            for k, (_, lo, hi) in TUNABLE.items():
                if k in given:
                    new[k] = num(given[k], lo, hi)
            db.execute("INSERT OR REPLACE INTO settings VALUES('cfg',?)", (json.dumps(new),))
            apply_cfg(new)
            log(uid, "Изменил настройки")
        elif a == "adm_chances":
            try:
                ch = [float(str(x).replace(",", ".")) for x in p.get("ch", [])]
            except (TypeError, ValueError):
                raise GameError("Впиши числа")
            if len(ch) != 5 or not all(0 <= x <= 100 for x in ch) or not sum(ch) <= 100:
                raise GameError("Проценты от 0, в сумме не больше 100")
            db.execute("INSERT OR REPLACE INTO settings VALUES('chances',?)", (json.dumps(ch),))
            apply_chances(ch)
            log(uid, f"Шансы: {ch}")
        else:
            raise GameError("Неизвестное действие")
    if notify:
        later(tg, "sendMessage", chat_id=notify[0], text=notify[1])
    return {"msg": "Готово ✅"}


def api(user, body):
    uid, a = user["id"], str(body.get("a", ""))
    with lock:
        ensure_user(uid, user.get("first_name", "Игрок")[:32])
        if one("SELECT banned FROM users WHERE id=?", uid)["banned"] and uid not in ADMIN_IDS:
            raise GameError("Ты заблокирован")
    if MAINTENANCE and uid not in ADMIN_IDS:
        raise GameError("🛠 Идут техработы, загляни позже")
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
    elif a == "sub":
        if not CHANNEL:
            raise GameError("Бонус сейчас недоступен")
        r = tg("getChatMember", chat_id=CHANNEL, user_id=uid)
        if not r.get("ok") or r["result"]["status"] not in ("member", "administrator", "creator"):
            raise GameError("Подписка не найдена, подпишись и нажми ещё раз")
        with lock, db:
            if not db.execute("INSERT OR IGNORE INTO claimed VALUES(?,'sub')", (uid,)).rowcount:
                raise GameError("Бонус уже получен")
            add(uid, SUB_BONUS)
        res = {"msg": f"+{SUB_BONUS} ₽ за подписку"}
    else:
        with lock, db:          # одна транзакция: либо всё, либо ничего
            res = game_action(uid, a, body)
        if "notify" in res:        # шлём только после успешной транзакции
            to, text = res.pop("notify")
            later(tg, "sendMessage", chat_id=to, text=text)
    with lock:
        res["state"] = state(uid)
    return res


# ───────────────────────── MINI APP ─────────────────────────
HTML = r"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,viewport-fit=cover">
<title>Симка Дроп</title><script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
*{box-sizing:border-box;margin:0;padding:0;-webkit-tap-highlight-color:transparent}
:root{--mint:#3df2b0;--gold:#ffd45c;--line:#ffffff17;--glass:#ffffff0d}
body{font:15px/1.4 system-ui,-apple-system,sans-serif;color:#eef4ff;background:#080b18;min-height:100vh;padding:12px 14px calc(104px + env(safe-area-inset-bottom));overflow-x:hidden}
body:before,body:after{content:'';position:fixed;width:120vw;height:120vw;border-radius:50%;z-index:-1;filter:blur(70px);opacity:.34;animation:drift 14s ease-in-out infinite alternate}
body:before{background:radial-gradient(#6d4bff,transparent 65%);top:-50vw;left:-40vw}
body:after{background:radial-gradient(#00c896,transparent 65%);bottom:-40vw;right:-50vw;animation-delay:-7s}
@keyframes drift{to{transform:translate(12vw,8vw) scale(1.15)}}
header{display:flex;justify-content:space-between;align-items:center;margin-bottom:14px;gap:8px}
h1{font-size:21px;font-weight:900;letter-spacing:-.5px;background:linear-gradient(90deg,var(--mint),#8ab4ff,#d28bff);-webkit-background-clip:text;background-clip:text;color:transparent;white-space:nowrap}
.pill{background:var(--glass);border:1px solid var(--line);color:#fff;padding:8px 12px;border-radius:99px;font-weight:800}
#coins{color:var(--gold);display:flex;align-items:center;gap:7px}#coins i{font-style:normal;background:var(--gold);color:#241a00;width:18px;height:18px;border-radius:50%;line-height:17px;text-align:center}
.card{background:linear-gradient(160deg,#ffffff14,#ffffff08);border:1px solid var(--line);border-radius:22px;padding:15px;margin-bottom:11px;backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px)}
.sim{position:relative;border-radius:22px;padding:18px;margin-bottom:11px;color:#0c1020;overflow:hidden;box-shadow:0 12px 30px #0007,inset 0 1px 0 #fff9}
.sim:after{content:'';position:absolute;top:-60%;left:-70%;width:45%;height:220%;background:linear-gradient(90deg,transparent,#ffffff80,transparent);transform:rotate(22deg);animation:shine 5s ease-in-out infinite;pointer-events:none}
@keyframes shine{0%,60%{left:-70%}100%{left:160%}}
.chip{display:block;width:38px;height:28px;border-radius:7px;margin-top:10px;background:linear-gradient(135deg,#ffe9a3,#c99a2e);box-shadow:inset 0 0 0 1px #0003;position:relative}
.chip:before{content:'';position:absolute;inset:8px 0;border-block:1px solid #0004}.chip:after{content:'';position:absolute;inset:0 13px;border-inline:1px solid #0004}
.r0{background:linear-gradient(135deg,#f3f6fb,#b9c3d6)}.r1{background:linear-gradient(135deg,#dcf7ff,#4fc3f7)}
.r2{background:linear-gradient(135deg,#f3ddff,#a96cff)}.r3{background:linear-gradient(135deg,#fff3b8,#ff9d1f)}
.r4{background:linear-gradient(120deg,#ff7aa8,#ffd36e,#79f2b0,#72c8ff,#c590ff);background-size:300% 300%;animation:holo 4s linear infinite}
.r5{background:linear-gradient(135deg,#0b0b12,#6b1038,#0b0b12);color:var(--gold);box-shadow:0 0 34px #ff3d7f77,inset 0 0 0 1px var(--gold)}
@keyframes holo{50%{background-position:100% 50%}}
.hero{min-height:178px;display:flex;flex-direction:column;justify-content:space-between}
.op{font-weight:900}.tag{font-size:11px;font-weight:800;text-transform:uppercase;letter-spacing:1px;opacity:.7}
.head{display:flex;justify-content:space-between;align-items:center;gap:8px}
.n{font:800 clamp(19px,6.3vw,29px) ui-monospace,Menlo,monospace;margin:12px 0;white-space:nowrap;position:relative;z-index:1}
.n b{display:inline-block;position:relative}.n b.roll{opacity:.35;filter:blur(1px)}
.n b.hot{opacity:1;filter:none;color:#e0115f;animation:hot .25s infinite alternate}@keyframes hot{to{transform:scale(1.35)}}
.n b.lock{animation:lock .45s ease-out}
@keyframes lock{0%{transform:translateY(-26px) scale(2.4);color:#e0115f;text-shadow:0 0 18px #ff5fa2}60%{transform:translateY(3px) scale(.9)}100%{transform:none}}
.hit{animation:hit .2s}@keyframes hit{40%{transform:scale(1.035)}}
.spin{animation:sh .12s linear infinite}@keyframes sh{50%{transform:translateX(4px)}}
.pop{animation:pop .5s}@keyframes pop{0%{transform:scale(.75);opacity:0}70%{transform:scale(1.04)}}
button{font:800 14px system-ui,-apple-system,sans-serif;border:0;border-radius:15px;padding:12px 14px;background:linear-gradient(135deg,#3df2b0,#22c7e8);color:#04221d;cursor:pointer;position:relative;z-index:1;transition:transform .1s}
button:active{transform:scale(.95)}button:disabled{opacity:.45}
.ghost{background:#0c10201c;color:inherit}.card .ghost,.tab{background:#ffffff14!important;color:#fff!important;border:1px solid var(--line)}.r5 .ghost{background:#ffffff1f}
.row{display:flex;gap:8px;flex-wrap:wrap}.row>*{flex:1}
.seg{display:flex;gap:4px;background:#00000045;border:1px solid var(--line);border-radius:18px;padding:4px;margin-bottom:11px}
.seg button{flex:1;background:none;color:#93a0c0;padding:10px 2px;font-size:13px}.seg button.on{background:#ffffff1f;color:#fff;box-shadow:0 2px 10px #0005}
.big{width:100%;font-size:19px;padding:19px;margin:2px 0 9px;border-radius:20px;background:linear-gradient(110deg,#3df2b0,#22c7e8,#8b7bff,#3df2b0);background-size:250% 100%;animation:flow 4s linear infinite;box-shadow:0 10px 34px #22c7e855}
@keyframes flow{to{background-position:250% 0}}
.odds{display:grid;grid-template-columns:repeat(3,1fr);gap:7px}
.odd{border-radius:14px;padding:9px 6px;text-align:center;color:#0c1020;font-size:11px;font-weight:700}.odd b{display:block;font-size:17px}
.odd.r5{color:var(--gold)}.odd .mono{display:block;font-size:13px;margin:3px 0}
.list{display:flex;align-items:center;gap:11px;cursor:pointer}.list>span:nth-child(2){flex:1;min-width:0;overflow-wrap:anywhere}
.ava{width:40px;height:40px;flex:none;border-radius:14px;display:flex;align-items:center;justify-content:center;font-weight:900;background:linear-gradient(135deg,#8b7bff,#22c7e8)}
.mono{font:800 15px ui-monospace,Menlo,monospace}.dot{width:12px;height:38px;border-radius:6px;flex:none}
.pick{outline:2px solid var(--mint);background:#3df2b01f}
input,textarea,select{width:100%;font:15px system-ui;padding:13px;margin:5px 0;border-radius:14px;border:1px solid var(--line);background:#00000055;color:#fff;outline:none;position:relative;z-index:1}
input:focus,textarea:focus,select:focus{border-color:var(--mint)}
nav{position:fixed;left:10px;right:10px;bottom:max(10px,env(safe-area-inset-bottom));display:flex;background:#121830e8;border:1px solid var(--line);border-radius:26px;padding:6px;z-index:4;backdrop-filter:blur(20px);-webkit-backdrop-filter:blur(20px);box-shadow:0 10px 40px #000a}
nav button{flex:1;min-width:0;background:none;color:#7f8bac;font-size:10px;padding:8px 0;border-radius:19px}nav button.on{background:linear-gradient(160deg,#3df2b033,#8b7bff33);color:#fff}
nav span{display:block;font-size:20px;position:relative}nav .on span{transform:translateY(-2px) scale(1.12)}
.badge{position:absolute;top:0;margin-left:-2px;width:9px;height:9px;border-radius:50%;background:#ff4d7d}
#sheet{position:fixed;inset:0;background:#0009;z-index:6;display:none;align-items:flex-end}#sheet.on{display:flex}
#sbody{width:100%;max-height:88vh;overflow:auto;background:#10152b;border-radius:28px 28px 0 0;border-top:1px solid var(--line);padding:16px 14px calc(18px + env(safe-area-inset-bottom));animation:up .25s ease-out}
@keyframes up{from{transform:translateY(100%)}}
.acts{display:grid;grid-template-columns:1fr 1fr;gap:8px}
h3{margin:16px 2px 9px}small{opacity:.6}
.bar{height:9px;border-radius:9px;background:#00000060;margin:8px 0;overflow:hidden}.bar u{display:block;height:100%;background:linear-gradient(90deg,#3df2b0,#8b7bff)}
.fx{position:fixed;inset:0;pointer-events:none;overflow:hidden;z-index:8}
.flash{position:absolute;inset:0;opacity:0;animation:flash .8s ease-out}@keyframes flash{15%{opacity:1}}
.fx i{position:absolute;top:-14px;width:8px;height:13px;border-radius:2px;animation:fall 2s ease-in forwards}
@keyframes fall{to{transform:translate(var(--x),105vh) rotate(720deg)}}
.title{position:absolute;top:44%;width:100%;text-align:center;font-size:52px;font-weight:900;text-shadow:0 4px 20px #000;animation:title 2.2s forwards}
@keyframes title{0%{transform:scale(3);opacity:0}15%{transform:scale(1);opacity:1}75%{opacity:1}100%{opacity:0;transform:translateY(-40px)}}
#toast{position:fixed;top:12px;left:20px;right:20px;background:#fff;color:#0c1020;padding:13px;border-radius:16px;text-align:center;font-weight:800;display:none;z-index:9;box-shadow:0 10px 30px #0008}
</style></head><body>
<header><h1>СИМКА ДРОП</h1><div style="display:flex;gap:6px"><button class="pill" id="snd" onclick="mute()"></button><button class="pill" id="coins" onclick="go('shop')">…</button></div></header>
<main id="main"><div class="card">Загрузка…</div></main><div id="toast"></div><div id="sheet" onclick="if(event.target==this)closeS()"><div id="sbody"></div></div><nav id="nav"></nav>
<script>
const tg=window.Telegram&&Telegram.WebApp, $=i=>document.getElementById(i);
let S,kind='sim',tab='drop',lots=[],top_=[],feed=[],adm,last,busy=false,loadedAt=0;
let flt='all',cheap=false,sub='ach',at='home',found=[],pl,mview='lots',aucs=[],season,aucAt=0;
let quiet=false,ac;try{quiet=localStorage.getItem('quiet')=='1'}catch(e){}
function beep(f,d=.07,delay=0){if(quiet||!ac)return;const o=ac.createOscillator(),g=ac.createGain(),t=ac.currentTime+delay;o.type='triangle';o.frequency.value=f;g.gain.setValueAtTime(.15,t);g.gain.exponentialRampToValueAtTime(.001,t+d);o.connect(g);g.connect(ac.destination);o.start(t);o.stop(t+d)}
function wake(){try{ac=ac||new(window.AudioContext||window.webkitAudioContext)();ac.resume()}catch(e){}}
function mute(){quiet=!quiet;try{localStorage.setItem('quiet',quiet?'1':'0')}catch(e){}$('snd').textContent=quiet?'🔇':'🔊'}
function share(id){const s=S.sims.find(x=>x.id==id),link='https://t.me/'+S.bot+'?start=r'+S.me.id;
 const url='https://t.me/share/url?url='+encodeURIComponent(link)+'&text='+encodeURIComponent('Смотри, что я выбил: '+s.number+' ('+S.cfg.rarity[s.rarity][0]+') 🔥 Попробуй сам!');
 tg&&tg.openTelegramLink?tg.openTelegramLink(url):open(url)}
function openS(h){$('sbody').innerHTML=h;$('sheet').className='on'}
function closeS(){$('sheet').className=''}
const item=id=>S.sims.find(s=>s.id==id);
const price=s=>S.cfg.rarity[s.rarity][2]*S.cfg.kinds[s.kind][2];
function actions(id){const s=item(id);if(!s)return;openS(sim(s)+(s.auc?'<div class="card">🔨 Предмет на аукционе, дождись окончания</div>':`<div class="acts">
 ${btn('📤 Похвастаться',`share(${id})`)}${btn('🔁 Обменять',`tradeWith(${id})`)}
 ${s.price?btn('🏪 Снять с маркета',`closeS();act('unlist',{id:${id}})`,'tab'):btn('🏪 На маркет',`lot(${id})`,'tab')}${btn('🔨 На аукцион',`aucF(${id})`,'tab')}
 ${btn('🎁 Подарить',`giftF(${id})`,'tab')}${btn('💰 Продать за '+price(s)+' ₽',`closeS();sell(${id})`,'tab')}</div>`)+`<div class="row" style="margin-top:8px">${btn('Закрыть','closeS()','tab')}</div>`)}
function form(id,body,ok,fn){openS(sim(item(id))+`<div class="card">${body}<div class="row">${btn(ok,fn)}${btn('Назад',`actions(${id})`,'ghost')}</div></div>`)}
const lot=id=>form(id,'<input id="pr" inputmode="numeric" placeholder="Цена в игровых ₽">','Выставить',`done('list',{id:${id},price:$('pr').value})`);
const giftF=id=>form(id,'<input id="to" inputmode="numeric" placeholder="ID игрока (узнать: /id)">','🎁 Подарить',`ask('Подарить навсегда?',()=>done('gift',{id:${id},to:$('to').value}))`);
const aucF=id=>form(id,'<input id="st" inputmode="numeric" placeholder="Стартовая ставка ₽"><select id="hr"><option value="1">1 час</option><option value="6">6 часов</option><option value="24">24 часа</option></select>','🔨 Начать',`done('auc_new',{id:${id},price:$('st').value,hours:$('hr').value})`);
async function done(a,p){const j=await api(a,p);if(j){closeS();last=null;await go(tab)}}
// обмен: игрок → что хочу → что отдаю
let tr={step:0},people=[],theirs=[];
const row=(s,fn,cls='')=>`<div class="card list ${cls}" onclick="${fn}"><i class="dot r${s.rarity}"></i><span><span class="mono">${esc(s.number)}</span><br><small>${S.cfg.rarity[s.rarity][0]} · ${S.cfg.kinds[s.kind][0]}</small></span></div>`;
async function findP(){const j=await api('trade_users',{q:$('tq')?$('tq').value:''});if(j){people=j.people;render()}}
async function pickP(i){const u=people[i],j=await api('trade_items',{to:u.id});if(j){theirs=j.items;tr={step:1,user:u,give:tr.give};render();scrollTo(0,0)}}
function pickW(i){tr.want=theirs[i];tr.step=2;render();scrollTo(0,0)}
function pickG(id){tr.give=id;render()}
function trBack(){tr.step--;render()}
function trReset(){tr={step:0};go('trade')}
function tradeWith(id){closeS();tr={step:0,give:id};go('trade')}
async function sendTrade(){const j=await api('trade_new',{id:tr.give,to:tr.user.id,want:tr.want.id});if(j){tr={step:0};await go('trade')}}
function bid(id){act('auc_bid',{id,amount:$('bid'+id).value})}
function setM(k){mview=k;go('market')}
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
function sim(s,buttons='',cls=''){return `<div class="sim r${s.rarity} ${cls}"><div class="head"><span class="op">◉ ${esc(s.operator)}</span><span class="tag">${S.cfg.rarity[s.rarity][0]}</span></div>${s.kind=='sim'?'<i class="chip"></i>':''}<div class="n">${esc(s.number)}</div>${buttons}</div>`}
const btn=(t,f,c='')=>`<button class="${c}" onclick="${f}">${t}</button>`;
const RN=i=>S.cfg.rarity[i][0];
const chips=(list,cur,fn)=>`<div class="row" style="margin-bottom:10px">${list.map(([k,t])=>btn(t,`${fn}('${k}')`,k==cur?'':'ghost tab')).join('')}</div>`;
const KF=[['all','Все'],['sim','Симки'],['num','Номера'],['user','Юзы']];
const byKind=a=>a.filter(s=>flt=='all'||s.kind==flt);
const when=t=>new Date(t*1000).toLocaleString('ru',{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'});
const inp=(id,ph,val='')=>`<input id="${id}" placeholder="${ph}" value="${esc(val)}">`;
function craftCard(){
 const g={};S.sims.forEach(s=>{if(!s.price&&s.rarity<4){const k=s.kind+':'+s.rarity;g[k]=(g[k]||0)+1}});
 const ready=Object.entries(g).filter(([k,c])=>c>=S.cfg.need);
 return `<div class="card"><b>⚒ Крафт</b><br><small>${S.cfg.need} одной редкости и типа = 1 редкостью выше, гарантированно</small>`+
  ready.map(([k,c])=>{const [t,r]=k.split(':');return `<div class="row" style="margin-top:8px">${btn(`${S.cfg.kinds[t][0]}: ${S.cfg.need}×${RN(+r)} → ${RN(+r+1)}`,`craft('${t}',${r})`)}</div>`}).join('')+'</div>';
}
const lvl=()=>Math.floor(Math.sqrt(S.me.rolls/5))+1;
const title=()=>['Новичок','Ловец','Охотник','Барыга','Коллекционер','Магнат','Легенда двора'][Math.min(6,(lvl()-1)/2|0)];
const views={
 drop(){const f=left('free_in'),d=left('daily_in'),K=S.cfg.kinds[kind],free=kind=='sim'&&!f,R=S.cfg.rarity;
  return (S.me.luck?`<div class="card">🎯 Гарант: <b>${RN(Math.max(S.me.luck,0))}</b> · ${S.me.luck_kind?S.cfg.kinds[S.me.luck_kind][0]:'любой прокрут'}</div>`:'')+
  `<div class="seg">${Object.entries(S.cfg.kinds).map(([k,v])=>btn(v[0],`pick('${k}')`,k==kind?'on':'')).join('')}</div>`+
  (last?sim(last,'','hero pop'):`<div class="sim r0 hero" id="ph"><div class="head"><span class="op">◉ ${K[0]}</span><span class="tag">???</span></div>${kind=='sim'?'<i class="chip"></i>':''}<div class="n">${{sim:'+7 ••• •••-••-••',num:'+888 ••• • •••',user:'@••••'}[kind]}</div></div>`)+
  `<button class="big" id="roll" onclick="roll()">${free?'🎁 КРУТИТЬ БЕСПЛАТНО':'🎲 КРУТИТЬ · '+K[1]+' ₽'}</button>`+
  (last&&S.sims.some(s=>s.id==last.id)?`<div class="row" style="margin-bottom:11px">${btn('📤 Похвастаться',`share(${last.id})`,'tab')}${btn('⚙️ Действия',`actions(${last.id})`,'tab')}</div>`:'')+
  `<div class="row" style="margin-bottom:11px">${btn(d?'⏳ Бонус через '+hms(d):'🎁 Ежедневный бонус',"act('daily')",'tab')}</div>`+
  (S.channel?`<div class="card">📢 +${S.sub_bonus} ₽ за подписку на ${esc(S.channel)}<div class="row" style="margin-top:8px">${btn('Открыть канал',"openChannel()",'ghost')}${btn('Проверить',"act('sub')")}</div></div>`:'')+
  `<div class="card">${f?'<small>Бесплатная симка через <b id="t">'+hms(f)+'</b></small>':'<small>Шансы и цена продажи</small>'}<div class="odds" style="margin-top:9px">${R.map((r,i)=>`<div class="odd r${i}">${r[0]}<b>${i?r[1]:+Math.max(0,r[1]-R[5][1]).toFixed(3)}%</b>${r[2]*K[2]} ₽</div>`).join('')}</div></div>`},
 mine(){const list=byKind(S.sims);return craftCard()+chips(KF,flt,'setF')+(list.map(s=>sim(s,`<div class="row">${btn(s.auc?'🔨 На аукционе':s.price?'🏪 На маркете · '+s.price+' ₽':'⚙️ Действия',`actions(${s.id})`,'ghost')}${btn('📤 Похвастаться',`share(${s.id})`,'ghost')}</div>`)).join('')||'<div class="card">Пока пусто 🎲</div>')},
 trade(){const inc=S.trades.filter(t=>t.dst==S.me.id),out=S.trades.filter(t=>t.src==S.me.id);
  const offer=t=>{const me=t.dst==S.me.id,a=me?[t.want,t.wr]:[t.give,t.gr],b=me?[t.give,t.gr]:[t.want,t.wr];
   const c=(x,cap)=>`<div class="odd r${x[1]}" style="flex:1;overflow-wrap:anywhere">${cap}<b class="mono">${esc(x[0])}</b>${RN(x[1])}</div>`;
   return `<div class="card"><div class="head"><b>${esc(t.name)}</b><small>${me?'предлагает тебе':'ждём ответ'}</small></div><div style="display:flex;gap:7px;align-items:center;margin:10px 0">${c(a,'Отдаёшь')}⇄${c(b,'Получаешь')}</div><div class="row">${me?btn('✅ Принять',`ask('Меняемся?',()=>act('trade_ok',{id:${t.id}}))`):''}${btn(me?'✖ Отклонить':'✖ Отменить',`act('trade_no',{id:${t.id}})`,'ghost')}</div></div>`};
  if(tr.step==0)return (inc.length?'<h3>📥 Входящие</h3>'+inc.map(offer).join(''):'')+`<h3>🔁 Новый обмен</h3>${tr.give&&item(tr.give)?`<div class="card">Отдаёшь: <span class="mono">${esc(item(tr.give).number)}</span></div>`:''}<div class="card"><small>1. Выбери, с кем меняться</small><input id="tq" placeholder="Имя или ID игрока"><div class="row">${btn('🔎 Найти','findP()')}</div></div>`+
   (people.map((u,i)=>`<div class="card list" onclick="pickP(${i})"><i class="ava">${esc([...u.name][0]||'?')}</i><span><b>${esc(u.name)}</b><br><small>${u.n} предм. · лучший: ${RN(u.best)}</small></span>›</div>`).join('')||'<div class="card">Пока некого найти. Позови друга: команда /ref в боте</div>')+(out.length?'<h3>📤 Отправленные</h3>'+out.map(offer).join(''):'');
  if(tr.step==1)return `<div class="row">${btn('‹ Назад','trBack()','tab')}</div><h3>2. Что хочешь у ${esc(tr.user.name)}?</h3>`+theirs.map((s,i)=>row(s,`pickW(${i})`)).join('');
  const free=S.sims.filter(s=>!s.auc),ready=free.some(s=>s.id==tr.give);
  return `<div class="row">${btn('‹ Назад','trBack()','tab')}${btn('Отмена','trReset()','tab')}</div><h3>3. Что отдаёшь за <span class="mono">${esc(tr.want.number)}</span>?</h3>`+
   (ready?`<button class="big" onclick="sendTrade()">Отправить предложение</button>`:'')+(free.map(s=>row(s,`pickG(${s.id})`,s.id==tr.give?'pick':'')).join('')||'<div class="card">Тебе пока нечего отдать, выбей что-нибудь</div>')},
 market(){const head=chips([['lots','🏪 Лоты'],['auc','🔨 Аукцион']],mview,'setM')+chips(KF,flt,'setF');
  if(mview=='auc'){const list=byKind(aucs);return head+`<small>Ставка замораживается, если перебьют, вернётся. Комиссия ${S.cfg.fee}%</small><h3></h3>`+(list.map(s=>{const l=Math.max(0,s.left-Math.floor((Date.now()-aucAt)/1000)),low=s.bidder?s.bid+Math.max(1,Math.floor(s.bid/20)):s.bid;return sim(s,`<div class="row"><span class="tag">${esc(s.seller_name)} · ⏳ ${hms(l)}<br><b>${s.bidder?'Ставка':'Старт'}: ${s.bid} ₽</b>${s.bidder==S.me.id?' · лидируешь':''}</span></div>${s.seller!=S.me.id&&s.bidder!=S.me.id?`<div class="row"><input id="bid${s.aid}" inputmode="numeric" value="${low}" style="background:#0009">${btn('Ставка',`bid(${s.aid})`,'ghost')}</div>`:''}`)}).join('')||'<div class="card">Аукционов пока нет. Запусти свой в «Мои» кнопкой 🔨</div>')}
  let list=byKind(lots);if(cheap)list=[...list].sort((a,b)=>a.price-b.price);return head+`<div class="row">${btn(cheap?'Сначала дешёвые':'Сначала редкие','cheap=!cheap;render()','ghost tab')}</div><small>Комиссия с продавца ${S.cfg.fee}%</small><h3></h3>`+(list.length?list.map(s=>sim(s,`<div class="row"><span class="tag">${esc(s.seller)}</span>${s.owner==S.me.id?btn('Снять',`act('unlist',{id:${s.id}})`,'ghost'):btn('Купить '+s.price+' ₽',`buy(${s.id},${s.price})`,'ghost')}</div>`)).join(''):'<div class="card">Лотов пока нет</div>')},
 me(){const next=5*lvl()**2,prev=5*(lvl()-1)**2;
  let h=`<div class="card"><b>${title()} · уровень ${lvl()}</b><br><small>${S.me.rolls} прокрутов · ${S.sims.length} предметов · лучший дроп: ${RN(S.me.best)}</small>
   <div class="bar"><u style="width:${(S.me.rolls-prev)/(next-prev)*100}%"></u></div><small>До уровня ${lvl()+1}: ${next-S.me.rolls}</small></div>`+chips([['ach','🏅 Награды'],['q','📅 Задания']],sub,'setSub')+chips([['season','🏁 Сезон'],['fame','🔥 Зал славы'],['top','🏆 Топ']],sub,'setSub');
  if(sub=='q')h+=`<div class="card">🔥 Серия входов: <b>${S.me.streak} дн.</b><br><small>Забирай ежедневный бонус каждый день, он растёт до 7-го дня</small></div>`+S.quests.map(q=>`<div class="card"><div class="row"><b>${q.title}</b><span style="text-align:right">+${q.reward} ₽</span></div><div class="bar"><u style="width:${q.have/q.goal*100}%"></u></div>${q.done?'<small>✅ получено</small>':q.have>=q.goal?btn('Забрать',`act('quest',{key:'${q.key}'})`):`<small>${q.have} из ${q.goal}</small>`}</div>`).join('')+'<small>Задания обновляются раз в сутки</small>';
  if(sub=='season'&&season)h+=`<div class="card">🏁 До конца: <b>${Math.floor(season.left/86400)} дн. ${Math.floor(season.left%86400/3600)} ч.</b><br><small>Призы: ${season.prizes.join(' / ')} ₽. Очки даются за выбитые и скрафченные предметы: чем реже, тем больше</small></div>`+season.top.map((u,i)=>`<div class="card row"><b>${['🥇','🥈','🥉'][i]||i+1+'.'} ${esc(u.name)}</b><span style="text-align:right">${u.points} очков</span></div>`).join('');
  if(sub=='ach')h+=S.ach.map(a=>`<div class="card"><div class="row"><b>${a.title}</b><span style="text-align:right">+${a.reward} ₽</span></div><div class="bar"><u style="width:${a.have/a.goal*100}%"></u></div>${a.done?'<small>✅ получено</small>':a.have>=a.goal?btn('Забрать',`act('claim',{key:'${a.key}'})`):`<small>${a.have} из ${a.goal}</small>`}</div>`).join('');
  if(sub=='fame')h+=feed.map(f=>`<div class="sim r${f.rarity}"><div class="head"><span class="op">${esc(f.name)}</span><span class="tag">${RN(f.rarity)} · ${when(f.at)}</span></div><div class="n">${esc(f.number)}</div></div>`).join('')||'<div class="card">Пока никто не выбил редкое. Будь первым!</div>';
  if(sub=='top')h+=top_.map((u,i)=>`<div class="card row"><b>${['🥇','🥈','🥉'][i]||i+1+'.'} ${esc(u.name)}</b><span style="text-align:right">${u.coins} ₽ · ${u.sims} шт.</span></div>`).join('');
  return h},
 shop(){return '<h3>⭐ Донат</h3><small>₽ в игре ненастоящие, вывести их нельзя</small><h3></h3>'+Object.entries(S.cfg.packs).map(([k,[st,c]])=>`<div class="card row"><b>${c} ₽</b>${btn(st+' ⭐',`donate('${k}')`)}</div>`).join('')+
  `<h3>Промокод</h3><div class="card"><input id="code" placeholder="Введи код">${btn('Активировать',"act('promo',{code:$('code').value})")}</div>
  <div class="card">👥 Друг по ссылке = +${S.cfg.ref} ₽<br><small>Ссылку даст команда /ref в боте</small></div>`},
 admin(){if(!adm)return '';const s=adm.stats,c=adm.cfg;
  let h=chips([['home','📊 Обзор'],['luck','🎯 Гарант'],['players','👤 Игроки']],at,'setA')+chips([['econ','⚙️ Настройки'],['mail','📣 Рассылка'],['pays','⭐ Донаты']],at,'setA');
  const stat=(v,t)=>`<div class="card" style="min-width:45%;margin:0;text-align:center"><b style="font-size:22px">${v}</b><br><small>${t}</small></div>`;
  if(at=='home'){const max=Math.max(1,...adm.by_rarity.map(x=>x.c));h+=(c.maintenance?'<div class="card">🛠 <b>Техработы включены</b>, игроки не могут играть</div>':'')+
   `<div class="row">${stat(s.users,'игроков, +'+s.new+' сегодня')}${stat(s.active,'активны сегодня')}${stat(adm.rolls_today,'прокрутов сегодня')}${stat(s.stars+' ⭐','донаты, +'+s.stars_today+' сегодня')}${stat(s.sims,'предметов, '+s.lots+' на маркете')}${stat(s.coins,'₽ у игроков')}</div>
   <div class="card" style="margin-top:10px"><b>Предметы по редкости</b>${adm.by_rarity.map(x=>`<div class="row"><span>${RN(x.rarity)}</span><span style="text-align:right">${x.c}</span></div><div class="bar"><u style="width:${x.c/max*100}%"></u></div>`).join('')}</div>
   <div class="row">${btn('💾 Бэкап базы в чат',"admin('adm_backup')")}${btn('🔄 Обновить',"go('admin')",'ghost tab')}</div>
   <h3>Журнал действий</h3><div class="card">${adm.log.map(l=>`<div><small>${when(l.at)}</small> ${esc(l.text)}</div>`).join('')||'<small>пусто</small>'}</div>`}
  if(at=='luck'){h+=`<div class="card"><b>🎯 Гарант на следующий прокрут</b><input id="luid" inputmode="numeric" placeholder="ID игрока (пусто = себе)"><select id="lk"><option value="">Любой тип</option>${Object.entries(S.cfg.kinds).map(([k,v])=>`<option value="${k}">${v[0]}</option>`).join('')}</select>
   <div class="odds" style="margin:8px 0">${S.cfg.rarity.map((r,i)=>`<button class="odd r${i}" onclick="luck(${i})">${r[0]}</button>`).join('')}</div><div class="row">${btn('Снять гарант','luck(-1)','ghost')}</div></div>`}
  if(at=='players'){h+=`<div class="card">${inp('fq','ID или имя (пусто = все)')}<div class="row">${btn('🔎 Найти','find()')}</div></div>`;
   if(pl){h+=`<div class="card"><b>${pl.banned?'⛔ ':''}${esc(pl.name)}</b><br><small>ID ${pl.id} · был ${when(pl.seen||pl.created)}</small><br>${pl.coins} ₽ · ${pl.total} предметов · ${pl.rolls} прокрутов · ${pl.stars} ⭐ · позвал ${pl.refs}
     ${inp('am','Сумма ₽ (можно с минусом)')}<div class="row">${btn('Изменить баланс',"onPl('adm_coins',{amount:$('am').value})")}${btn(pl.banned?'Разбанить':'Забанить',"ask('Точно?',()=>onPl('adm_ban'))",'ghost')}</div></div>
    <div class="card"><b>🎯 Гарант на следующий прокрут</b>${pl.luck?`<br><small>Сейчас: ${RN(Math.max(pl.luck,0))}</small>`:''}<div class="row">${btn('Выбрать','toLuck()')}</div></div>
    <div class="card"><b>🎁 Подарить</b><select id="gk">${Object.entries(S.cfg.kinds).map(([k,v])=>`<option value="${k}">${v[0]}</option>`).join('')}</select><select id="gl">${[1,2,3,4,5].map(l=>`<option value="${l}">${RN(l)}</option>`).join('')}</select>${btn('Подарить',"onPl('adm_gift',{kind:$('gk').value,level:$('gl').value})")}</div>
    <div class="card"><b>✉️ Личное сообщение</b><textarea id="pm" rows="2"></textarea>${btn('Отправить',"onPl('adm_msg',{text:$('pm').value})")}</div>
    <div class="card"><b>Предметы</b>${pl.items.map(x=>`<div class="row" style="margin-top:6px;align-items:center"><span style="flex:3">${esc(x.number)}<br><small>${RN(x.rarity)}</small></span>${btn('🗑',`ask('Удалить предмет?',()=>onPl('adm_delitem',{id:${x.id}}))`,'ghost')}</div>`).join('')||'<br><small>нет</small>'}</div>`}
   h+=found.map(u=>`<div class="card" onclick="openPl(${u.id})">${u.banned?'⛔ ':''}${esc(u.name)} · ${u.coins} ₽<br><small>${u.id}</small></div>`).join('')}
  if(at=='econ'){h+=`<div class="card"><b>💰 Экономика</b>${Object.entries(adm.tunable).map(([k,v])=>`<small>${v[0]}</small><input class="cf" data-k="${k}" inputmode="numeric" value="${c[k]}">`).join('')}<div class="row">${btn('Сохранить','saveCfg()')}</div></div>
   <div class="card"><b>Средний возврат с прокрута при продаже боту</b>${Object.entries(adm.avg).map(([k,v])=>`<div class="row"><span>${S.cfg.kinds[k][0]}</span><span style="text-align:right">${v} ₽ из ${S.cfg.kinds[k][1]} ${v>=S.cfg.kinds[k][1]?'⚠️':''}</span></div>`).join('')}<small>⚠️ значит, что ₽ можно крутить бесконечно</small></div>
   <div class="card"><b>🎲 Шансы для всех, %</b>${[1,2,3,4,5].map(i=>`<div class="row"><span>${RN(i)}</span><input class="ch" inputmode="decimal" value="${S.cfg.rarity[i][1]}"></div>`).join('')}<small>Обычной достаётся остаток. Игроки видят эти числа.</small><div class="row">${btn('Сохранить',"admin('adm_chances',{ch:[...document.querySelectorAll('.ch')].map(e=>e.value)})")}</div></div>`}
  if(at=='mail'){h+=`<div class="card"><b>💸 Деньги всем игрокам</b><input id="bonus" inputmode="numeric" placeholder="Сколько ₽ каждому"><textarea id="btext" rows="2" placeholder="Текст сообщения (можно пусто)"></textarea><div class="row">${btn('Разослать деньги','bonusAll()')}</div></div><div class="card"><b>🎟 Новый промокод</b>${inp('pc','Код')}${inp('pv','Сумма ₽')}${inp('pu','Сколько активаций')}<div class="row">${btn('Создать',"admin('adm_promo',{code:$('pc').value,coins:$('pv').value,uses:$('pu').value})")}</div>${adm.promos.map((p,i)=>`<div class="row" style="margin-top:6px;align-items:center"><span style="flex:3">${esc(p.code)}: ${p.coins} ₽, осталось ${p.uses}</span>${btn('🗑',`admin('adm_delpromo',{code:adm.promos[${i}].code})`,'ghost')}</div>`).join('')}</div>
   <div class="card"><b>📣 Сообщение всем</b><textarea id="bc" rows="4"></textarea><div class="row">${btn('Тест себе',"api('adm_broadcast',{text:$('bc').value,test:1})",'ghost')}${btn('Отправить всем',"sendAll()")}</div></div>`}
  if(at=='pays')h+=adm.pays.map(p=>`<div class="card row"><span style="flex:3">${esc(p.name)} <small>${p.uid}</small><br>${p.stars} ⭐ → ${p.coins} ₽ <small>${when(p.created)}</small></span>${p.refunded?'<small>возвращён</small>':btn('Возврат',`ask('Вернуть звёзды?',()=>admin('adm_refund',{rid:${p.rid}}))`,'ghost')}</div>`).join('')||'<div class="card">Донатов пока нет</div>';
  return h}
};
function render(){
 $('snd').textContent=quiet?'🔇':'🔊';
 $('coins').innerHTML=S.me.coins+' ₽ <i>+</i>';
 const n=[['drop','🎲','Дроп'],['mine','📶','Мои'],['market','🏪','Маркет'],['trade','🔁','Обмен'],['me','👤','Профиль']];
 if(S.admin)n.push(['admin','⚙️','Админ']);
 $('nav').innerHTML=n.map(([k,i,t])=>`<button class="${tab==k?'on':''}" onclick="go('${k}')"><span>${i}${k=='trade'&&S.trades.some(x=>x.dst==S.me.id)?'<i class="badge"></i>':''}</span>${t}</button>`).join('');
 $('main').innerHTML=views[tab]();
}
async function go(t){tab=t;
 if(t=='mine'||t=='me'||t=='trade'||t=='drop')await api('state');
 if(t=='trade'&&tr.step==0){const j=await api('trade_users',{q:''});if(j)people=j.people}
 if(t=='market'){const j=await api(mview=='auc'?'auc_list':'market');if(j){if(mview=='auc'){aucs=j.lots;aucAt=Date.now()}else lots=j.lots}}
 if(t=='me'&&sub=='season'){const j=await api('season');if(j)season=j.season}
 if(t=='me'&&sub=='top'){const j=await api('top');if(j)top_=j.top}
 if(t=='me'&&sub=='fame'){const j=await api('fame');if(j)feed=j.feed}
 if(t=='admin'){const j=await api('adm_dash');if(j)adm=j.dash}
 render()}
async function act(a,p){const j=await api(a,p);if(j){last=null;await go(tab)}}
async function admin(a,p){const j=await api(a,p);if(j)await go('admin')}
function setF(k){flt=k;render()}
function setSub(k){sub=k;go('me')}
function setA(k){at=k;go('admin')}
async function find(){const j=await api('adm_find',{q:$('fq').value});if(j){found=j.found;pl=null;render();if(!found.length)toast('Никого не нашёл')}}
async function openPl(id){const j=await api('adm_player',{uid:id});if(j){pl=j.player;render();scrollTo(0,0)}}
async function onPl(a,p={}){const id=pl.id,j=await api(a,{uid:id,...p});if(j)await openPl(id)}
function saveCfg(){const cfg={};document.querySelectorAll('.cf').forEach(e=>cfg[e.dataset.k]=e.value);admin('adm_settings',{cfg})}
function bonusAll(){const amount=$('bonus').value,text=$('btext').value;ask('Выдать '+amount+' ₽ каждому?',()=>admin('adm_bonus',{amount,text}))}
function luck(rarity){admin('adm_luck',{uid:$('luid').value,kind:$('lk').value,rarity})}
async function toLuck(){const id=pl.id;at='luck';await go('admin');$('luid').value=id}
function sendAll(){const text=$('bc').value;ask('Отправить всем игрокам?',()=>admin('adm_broadcast',{text}))}
async function craft(k,r){wake();const j=await api('craft',{kind:k,rarity:r});if(!j)return;kind=k;last=j.sim;tab='drop';reveal(j)}
async function roll(){
 wake();
 const free=kind=='sim'&&!left('free_in'),b=$('roll');b.disabled=true;
 const j=await api('roll',{free,kind});if(!j){b.disabled=false;return}
 const el=document.querySelector('#main .sim'),n=el.querySelector('.n'),x=j.sim,text=x.number;
 busy=true;$('nav').style.pointerEvents=$('main').style.pointerEvents='none';
 el.className='sim r0 hero spin';el.querySelector('.op').textContent='◉ Крутим…';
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
   const c=cells[i];c.textContent=chars[i];c.className='lock';i++;beep(380+i*45);
   tg&&tg.HapticFeedback.impactOccurred(big&&rest<=3?'heavy':'light');
   if(lvl>=2){el.classList.remove('hit');void el.offsetWidth;el.classList.add('hit')}
   next();
  },big?(rest==1?1500:rest<=3?850:350):lvl==2?220:80);
 })();
}
function reveal(j){
 busy=false;$('nav').style.pointerEvents=$('main').style.pointerEvents='';last=j.sim;
 tg&&tg.HapticFeedback.notificationOccurred('success');render();
 [523,659,784,1047,1319,1568].slice(0,Math.max(1,last.rarity+1)).forEach((f,i)=>beep(f,.22,i*.09));
 const r=last.rarity,color=['#cfd8d5','#57c5ee','#ae6cf0','#ffa51f','#ff5fa2','#ffd45c'][r];
 const fx=document.createElement('div');fx.className='fx';
 fx.innerHTML=`<div class="flash" style="background:radial-gradient(circle,${color}aa,transparent 70%)"></div>`+
  (r?`<div class="title" style="color:${color}">${S.cfg.rarity[r][0]}!</div>`:'')+
  Array.from({length:[0,30,50,80,120,160][r]},(_,i)=>`<i style="left:${Math.random()*100}%;background:${i%3?color:'#fff'};animation-delay:${Math.random()*.6}s;--x:${Math.random()*160-80}px"></i>`).join('');
 document.body.appendChild(fx);setTimeout(()=>fx.remove(),2800);
}
function openChannel(){const u='https://t.me/'+S.channel.replace('@','');tg&&tg.openTelegramLink?tg.openTelegramLink(u):open(u)}
function pick(k){if(busy)return;kind=k;last=null;render()}
function sell(id){ask('Продать боту?',()=>act('sell',{id}))}
function buy(id,price){ask('Купить за '+price+' игровых ₽?',()=>act('buy',{id,price}))}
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
    global BOTNAME
    BOTNAME = me["result"]["username"]
    later(worker)
    print(f"База: {os.path.abspath(DB_PATH)}", flush=True)
    for admin in ADMIN_IDS if DB_WARNING else ():
        tg("sendMessage", chat_id=admin, text=DB_WARNING)
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    tg("deleteWebhook")
    tg("setChatMenuButton", menu_button={"type": "web_app", "text": "Играть", "web_app": {"url": WEBAPP_URL}})
    print(f"Бот @{me['result']['username']} запущен, порт {PORT}", flush=True)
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
