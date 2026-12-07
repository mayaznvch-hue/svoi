"""СВОИ – Telegram-бот: афиша, QR-билеты, отметка на входе, история и рейтинги.

Запуск:  BOT_TOKEN=... ADMIN_IDS=123 python bot.py
QR в билете = ссылка t.me/<бот>?start=ci_<токен>. Персонал клуба наводит обычную камеру телефона,
Telegram открывает бота и визит засчитывается. Отдельный сканер не нужен.
"""
import asyncio
import logging
import os

import segno
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton as B, InlineKeyboardMarkup as KB, Message

from core import Store

def _load_env():
    f = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(f):
        for line in open(f, encoding="utf-8"):
            if "=" in line and not line.startswith("#"):
                k, v = line.strip().split("=", 1)
                os.environ.setdefault(k, v)


_load_env()
TOKEN = os.environ.get("BOT_TOKEN", "")
ADMINS = {int(x) for x in os.environ.get("ADMIN_IDS", "").split(",") if x.strip()}
ADMIN_USERNAMES = {x.strip().lstrip("@").lower() for x in os.environ.get("ADMIN_USERNAMES", "").split(",") if x.strip()}
SITE_URL = os.environ.get("SITE_URL", "")
st = Store(os.environ.get("DB_PATH", "svoi.db"))
dp = Dispatcher()
BOT_USERNAME = ""

MENU = KB(inline_keyboard=[[B(text="Афиша", callback_data="afisha")],
                           [B(text="Мои билеты", callback_data="mytickets"), B(text="История", callback_data="history")],
                           [B(text="Рейтинг клубов", callback_data="clubs")]])

WELCOME = ("<b>СВОИ</b>\n\nОдин пропуск на вечеринки разных клубов.\n"
           "Берёшь билет, на входе сканируют QR, визит идёт в твою историю и рейтинг клуба.\n"
           "Чем выше ранг, тем проще попасть на закрытые вечеринки.")


def fmt_date(s):
    d, t = s.split(" ")
    y, m, dd = d.split("-")
    return f"{dd}.{m} {t}"


def qr_png(data: str) -> bytes:
    import io
    buf = io.BytesIO()
    segno.make(data, error="m").save(buf, kind="png", scale=12, border=3, dark="#000", light="#fff")
    return buf.getvalue()


@dp.message(CommandStart())
async def start(m: Message, command: CommandObject):
    st.touch_user(m.from_user.id, m.from_user.full_name, m.from_user.username)
    arg = command.args or ""
    un = (m.from_user.username or "").lower()
    if un in ADMIN_USERNAMES and m.from_user.id not in ADMINS:
        ADMINS.add(m.from_user.id)
        for cl in st.clubs():
            st.add_staff(cl["id"], m.from_user.id)
        await m.answer("Привет! Ты админ бота СВОИ: можешь добавлять вечеринки (/addevent), "
                       "охрану (/addstaff) и сам сканировать билеты всех клубов."
                       + (f"\n\nВсё по стартапу – видение, макеты сайта, канал: {SITE_URL}" if SITE_URL else ""))
    if arg.startswith("ci_"):
        ok, text = st.check_in(arg[3:], m.from_user.id)
        await m.answer(text if ok else "⛔ " + text)
        return
    if arg.startswith("ev_") and arg[3:].isdigit():
        await send_ticket(m, int(arg[3:]), m.from_user.id)
        return
    await m.answer(WELCOME, reply_markup=MENU)


@dp.callback_query(F.data == "afisha")
async def afisha(c: CallbackQuery):
    evs = st.upcoming()
    if not evs:
        await c.message.answer("Пока пусто. Скоро добавим вечеринки.")
        return await c.answer()
    for e in evs[:10]:
        lock = f"\nЗакрыто: ранг {e['min_rank']}+ в клубе" if e["min_rank"] else ""
        price = f"{e['price']} ₽" if e["price"] else "Вход по регистрации"
        await c.message.answer(f"<b>{e['title']}</b>\n{e['club']} · {fmt_date(e['starts'])}\n{price}{lock}",
                               reply_markup=KB(inline_keyboard=[[B(text="Взять билет", callback_data=f"t:{e['id']}")]]))
    await c.answer()


@dp.callback_query(F.data.startswith("t:"))
async def take(c: CallbackQuery):
    st.touch_user(c.from_user.id, c.from_user.full_name, c.from_user.username)
    await send_ticket(c.message, int(c.data[2:]), c.from_user.id)
    await c.answer()


async def send_ticket(m: Message, eid: int, uid: int):
    t, err = st.take_ticket(eid, uid)
    if err:
        await m.answer("⛔ " + err)
        return
    e = st.event(eid)
    link = f"https://t.me/{BOT_USERNAME}?start=ci_{t['token']}"
    cap = (f"<b>{e['title']}</b>\n{e['club']} · {fmt_date(e['starts'])}\n\n"
           f"Покажи этот QR на входе. Билет личный, по нему пускают один раз.")
    if e["price"]:
        cap += f"\nОплата {e['price']} ₽ на входе (онлайн-оплата – в следующей версии)."
    await m.answer_photo(BufferedInputFile(qr_png(link), "ticket.png"), caption=cap)


@dp.callback_query(F.data == "mytickets")
async def mytickets(c: CallbackQuery):
    rows = st.db.execute("SELECT t.event_id FROM tickets t JOIN events e ON e.id=t.event_id "
                         "WHERE t.user_id=? AND t.checked_at IS NULL ORDER BY e.starts", (c.from_user.id,)).fetchall()
    if not rows:
        await c.message.answer("Активных билетов нет. Загляни в афишу.", reply_markup=MENU)
    for r in rows:
        await send_ticket(c.message, r["event_id"], c.from_user.id)
    await c.answer()


@dp.callback_query(F.data == "history")
async def history(c: CallbackQuery):
    uid = c.from_user.id
    h = st.history(uid)
    if not h:
        await c.message.answer("История пуста: засчитываются только визиты, отсканированные на входе.")
        return await c.answer()
    lines = [f"<b>Твоя история</b> · {len(h)} вечеринок\n"]
    lines += [f"{fmt_date(r['starts'])[:5]} · {r['title']} · {r['club']}" for r in h[:15]]
    ranks = []
    for cl in st.clubs():
        pos = st.rank_of(cl["id"], uid)
        if pos:
            ranks.append(f"{cl['name']}: #{pos}")
    if ranks:
        lines.append("\n<b>Ранг в клубах</b>\n" + "\n".join(ranks))
    await c.message.answer("\n".join(lines))
    await c.answer()


@dp.callback_query(F.data == "clubs")
async def clubs(c: CallbackQuery):
    sc = st.club_scores()
    if not sc:
        await c.message.answer("Пока нет данных о визитах.")
        return await c.answer()
    lines = ["<b>Клубы, куда возвращаются</b>\n(доля гостей, которые пришли 2+ раз)\n"]
    for i, (name, guests, pct) in enumerate(sc, 1):
        note = "" if guests >= 5 else " · мало данных"
        lines.append(f"{i}. {name} – {pct}% из {guests} гостей{note}")
    await c.message.answer("\n".join(lines))
    await c.answer()


@dp.message(Command("top"))
async def top(m: Message, command: CommandObject):
    name = (command.args or "").strip()
    cl = st.db.execute("SELECT id,name FROM clubs WHERE name=?", (name,)).fetchone() if name else None
    if not cl:
        return await m.answer("Формат: /top Название клуба\nКлубы: " + ", ".join(r["name"] for r in st.clubs()))
    rows = st.club_top(cl["id"])
    txt = "\n".join(f"{i}. {r['name']} – {r['n']}" for i, r in enumerate(rows, 1)) or "Пока пусто"
    await m.answer(f"<b>Топ гостей · {cl['name']}</b>\n{txt}")


# --- админка (ADMIN_IDS)
@dp.message(Command("addevent"))
async def addevent(m: Message, command: CommandObject):
    if m.from_user.id not in ADMINS:
        return
    try:
        club, title, starts, price, *rest = [x.strip() for x in (command.args or "").split("|")]
        min_rank = int(rest[0]) if rest else 0
        eid = st.add_event(club, title, starts, int(price), min_rank)
    except Exception:
        return await m.answer("Формат:\n/addevent Клуб | Название | 2026-12-11 23:00 | цена | мин.ранг(необяз.)")
    await m.answer(f"Событие #{eid} добавлено.\nСсылка для поста в канале:\nhttps://t.me/{BOT_USERNAME}?start=ev_{eid}")


@dp.message(Command("addstaff"))
async def addstaff(m: Message, command: CommandObject):
    if m.from_user.id not in ADMINS:
        return
    try:
        club, uid = [x.strip() for x in (command.args or "").split("|")]
        st.add_staff(st.club(club), int(uid))
    except Exception:
        return await m.answer("Формат: /addstaff Клуб | telegram_id")
    await m.answer("Готово: этот человек теперь может сканировать билеты клуба.")


@dp.message(Command("myid"))
async def myid(m: Message):
    await m.answer(f"Твой id: <code>{m.from_user.id}</code>")


async def main():
    global BOT_USERNAME
    from aiogram.client.default import DefaultBotProperties
    proxy = os.environ.get("TG_PROXY")
    session = None
    if proxy:
        from aiogram.client.session.aiohttp import AiohttpSession
        session = AiohttpSession(proxy=proxy)
    bot = Bot(TOKEN, session=session, default=DefaultBotProperties(parse_mode="HTML"))
    BOT_USERNAME = (await bot.get_me()).username
    await dp.start_polling(bot)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    if not TOKEN:
        raise SystemExit("Нужен BOT_TOKEN (получить у @BotFather)")
    asyncio.run(main())
