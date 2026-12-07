"""Логика СВОИ: события, билеты, отметки на входе, рейтинги. Без Telegram – легко тестировать."""
import secrets
import sqlite3
from datetime import datetime

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT, username TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS clubs(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS staff(club_id INTEGER, user_id INTEGER, PRIMARY KEY(club_id,user_id));
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, club_id INTEGER, title TEXT,
  starts TEXT, price INTEGER DEFAULT 0, min_rank INTEGER DEFAULT 0, capacity INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS tickets(id INTEGER PRIMARY KEY AUTOINCREMENT, event_id INTEGER, user_id INTEGER,
  token TEXT UNIQUE, created TEXT, checked_at TEXT, checked_by INTEGER, UNIQUE(event_id,user_id));
"""


class Store:
    def __init__(self, path="svoi.db"):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    # --- пользователи и клубы
    def touch_user(self, uid, name, username=None):
        self.db.execute("INSERT INTO users(id,name,username,created) VALUES(?,?,?,?) "
                        "ON CONFLICT(id) DO UPDATE SET name=excluded.name, username=excluded.username",
                        (uid, name, username, _now()))
        self.db.commit()

    def club(self, name):
        self.db.execute("INSERT OR IGNORE INTO clubs(name) VALUES(?)", (name,))
        self.db.commit()
        return self.db.execute("SELECT id FROM clubs WHERE name=?", (name,)).fetchone()["id"]

    def clubs(self):
        return self.db.execute("SELECT * FROM clubs ORDER BY name").fetchall()

    def add_staff(self, club_id, uid):
        self.db.execute("INSERT OR IGNORE INTO staff VALUES(?,?)", (club_id, uid))
        self.db.commit()

    def is_staff(self, club_id, uid):
        return self.db.execute("SELECT 1 FROM staff WHERE club_id=? AND user_id=?", (club_id, uid)).fetchone() is not None

    # --- события
    def add_event(self, club_name, title, starts, price=0, min_rank=0, capacity=0):
        cid = self.club(club_name)
        datetime.strptime(starts, "%Y-%m-%d %H:%M")  # валидация формата
        cur = self.db.execute("INSERT INTO events(club_id,title,starts,price,min_rank,capacity) VALUES(?,?,?,?,?,?)",
                              (cid, title, starts, price, min_rank, capacity))
        self.db.commit()
        return cur.lastrowid

    def upcoming(self, now=None):
        now = now or _now()
        return self.db.execute("SELECT e.*, c.name club FROM events e JOIN clubs c ON c.id=e.club_id "
                               "WHERE e.starts>=? ORDER BY e.starts", (now[:16],)).fetchall()

    def event(self, eid):
        return self.db.execute("SELECT e.*, c.name club FROM events e JOIN clubs c ON c.id=e.club_id WHERE e.id=?",
                               (eid,)).fetchone()

    # --- билеты
    def take_ticket(self, eid, uid):
        """Возвращает (ticket_row, ошибка_или_None). Повторный запрос отдаёт тот же билет."""
        ev = self.event(eid)
        if not ev:
            return None, "Событие не найдено"
        t = self.db.execute("SELECT * FROM tickets WHERE event_id=? AND user_id=?", (eid, uid)).fetchone()
        if t:
            return t, None
        if ev["min_rank"]:
            pos = self.rank_of(ev["club_id"], uid)
            if pos is None or pos > ev["min_rank"]:
                return None, f"Закрытая вечеринка: нужен ранг {ev['min_rank']} или выше в «{ev['club']}»"
        if ev["capacity"]:
            n = self.db.execute("SELECT COUNT(*) n FROM tickets WHERE event_id=?", (eid,)).fetchone()["n"]
            if n >= ev["capacity"]:
                return None, "Билеты закончились"
        token = secrets.token_urlsafe(9)
        self.db.execute("INSERT INTO tickets(event_id,user_id,token,created) VALUES(?,?,?,?)", (eid, uid, token, _now()))
        self.db.commit()
        return self.db.execute("SELECT * FROM tickets WHERE token=?", (token,)).fetchone(), None

    def check_in(self, token, staff_uid):
        """Отметка на входе. Возвращает (ok, текст)."""
        t = self.db.execute("SELECT t.*, e.club_id, e.title, c.name club, u.name guest FROM tickets t "
                            "JOIN events e ON e.id=t.event_id JOIN clubs c ON c.id=e.club_id "
                            "JOIN users u ON u.id=t.user_id WHERE t.token=?", (token,)).fetchone()
        if not t:
            return False, "Билет не найден"
        if not self.is_staff(t["club_id"], staff_uid):
            return False, "Сканировать билеты может только персонал клуба"
        if t["checked_at"]:
            return False, f"Уже прошёл в {t['checked_at'][11:16]} – повторный вход по этому билету"
        self.db.execute("UPDATE tickets SET checked_at=?, checked_by=? WHERE id=?", (_now(), staff_uid, t["id"]))
        self.db.commit()
        visits = self.visits(t["user_id"], t["club_id"])
        pos = self.rank_of(t["club_id"], t["user_id"])
        return True, f"✅ {t['guest']} – «{t['title']}». Визит №{visits} в «{t['club']}», ранг #{pos}"

    # --- история и рейтинги
    def visits(self, uid, club_id=None):
        q = "SELECT COUNT(*) n FROM tickets t JOIN events e ON e.id=t.event_id WHERE t.user_id=? AND t.checked_at IS NOT NULL"
        args = [uid]
        if club_id:
            q += " AND e.club_id=?"
            args.append(club_id)
        return self.db.execute(q, args).fetchone()["n"]

    def history(self, uid):
        return self.db.execute("SELECT e.title, e.starts, c.name club FROM tickets t JOIN events e ON e.id=t.event_id "
                               "JOIN clubs c ON c.id=e.club_id WHERE t.user_id=? AND t.checked_at IS NOT NULL "
                               "ORDER BY e.starts DESC", (uid,)).fetchall()

    def club_top(self, club_id, limit=10):
        return self.db.execute("SELECT u.id, u.name, u.username, COUNT(*) n, MIN(t.checked_at) first FROM tickets t "
                               "JOIN events e ON e.id=t.event_id JOIN users u ON u.id=t.user_id "
                               "WHERE e.club_id=? AND t.checked_at IS NOT NULL GROUP BY u.id "
                               "ORDER BY n DESC, first ASC LIMIT ?", (club_id, limit)).fetchall()

    def rank_of(self, club_id, uid):
        for i, r in enumerate(self.club_top(club_id, 100000), 1):
            if r["id"] == uid:
                return i
        return None

    def club_scores(self):
        """Рейтинг клубов: доля гостей, пришедших 2+ раза (только если гостей >= 5, иначе мало данных)."""
        rows = self.db.execute("SELECT c.name, t.user_id, COUNT(*) n FROM tickets t JOIN events e ON e.id=t.event_id "
                               "JOIN clubs c ON c.id=e.club_id WHERE t.checked_at IS NOT NULL "
                               "GROUP BY c.id, t.user_id").fetchall()
        agg = {}
        for r in rows:
            a = agg.setdefault(r["name"], [0, 0])
            a[0] += 1
            a[1] += r["n"] >= 2
        res = [(name, g, round(100 * ret / g)) for name, (g, ret) in agg.items()]
        return sorted(res, key=lambda x: (x[1] >= 5, x[2], x[1]), reverse=True)


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
