import os, sqlite3, asyncio
from aiohttp import web
from aiogram import Bot, Dispatcher
from aiogram.filters import CommandStart
from aiogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo

TOKEN=os.getenv("BOT_TOKEN","")
WEBAPP_URL=os.getenv("WEBAPP_URL","")
DB=os.getenv("DATA_DIR","/app/data")+"/clicker.db"
os.makedirs(os.path.dirname(DB),exist_ok=True)

def con():
    c=sqlite3.connect(DB); c.row_factory=sqlite3.Row; return c

def init():
    c=con()
    c.execute("""CREATE TABLE IF NOT EXISTS users(
      user_id INTEGER PRIMARY KEY, username TEXT DEFAULT '', name TEXT DEFAULT 'Игрок',
      balance INTEGER DEFAULT 0, energy INTEGER DEFAULT 1000, max_energy INTEGER DEFAULT 1000,
      power INTEGER DEFAULT 1, level INTEGER DEFAULT 1, auto_per_sec INTEGER DEFAULT 0)""")
    c.commit(); c.close()

def get(uid):
    c=con(); r=c.execute("SELECT * FROM users WHERE user_id=?",(uid,)).fetchone(); c.close(); return r

async def start(m:Message):
    if not WEBAPP_URL:
        await m.answer("SCM Clicker установлен. Осталось указать WEBAPP_URL.")
        return
    kb=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="🎮 Открыть SCM Clicker", web_app=WebAppInfo(url=WEBAPP_URL))]])
    await m.answer("🔥 <b>SCM CLICKER</b>\n\nКликай, прокачивай силу и собирай SCM Coins.",
                   reply_markup=kb,parse_mode="HTML")

async def user_api(r):
    d=await r.json(); uid=int(d.get("user_id",0))
    c=con()
    c.execute("INSERT OR IGNORE INTO users(user_id,username,name) VALUES(?,?,?)",
              (uid,d.get("username",""),d.get("name","Игрок")))
    c.execute("UPDATE users SET username=?,name=? WHERE user_id=?",
              (d.get("username",""),d.get("name","Игрок"),uid))
    c.commit(); row=c.execute("SELECT * FROM users WHERE user_id=?",(uid,)).fetchone()
    c.close(); return web.json_response(dict(row))

async def click_api(r):
    d=await r.json(); uid=int(d.get("user_id",0))
    c=con(); row=c.execute("SELECT * FROM users WHERE user_id=?",(uid,)).fetchone()
    if not row: c.close(); return web.json_response({"error":"user_not_found"},status=404)
    n=min(max(int(d.get("amount",1)),1),50,row["energy"])
    gain=n*row["power"]
    c.execute("UPDATE users SET balance=balance+?,energy=energy-? WHERE user_id=?",(gain,n,uid))
    c.commit(); row=c.execute("SELECT * FROM users WHERE user_id=?",(uid,)).fetchone()
    c.close(); return web.json_response(dict(row))

async def upgrade_api(r):
    d=await r.json(); uid=int(d.get("user_id",0)); kind=d.get("kind")
    c=con(); row=c.execute("SELECT * FROM users WHERE user_id=?",(uid,)).fetchone()
    if not row: c.close(); return web.json_response({"error":"user_not_found"},status=404)
    if kind=="power":
        cost=100*row["power"]
        if row["balance"]<cost: c.close(); return web.json_response({"error":"not_enough"},status=400)
        c.execute("UPDATE users SET balance=balance-?,power=power+1 WHERE user_id=?",(cost,uid))
    elif kind=="energy":
        cost=150*(row["max_energy"]//1000)
        if row["balance"]<cost: c.close(); return web.json_response({"error":"not_enough"},status=400)
        c.execute("UPDATE users SET balance=balance-?,max_energy=max_energy+500,energy=max_energy+500 WHERE user_id=?",(cost,uid))
    else: c.close(); return web.json_response({"error":"bad_upgrade"},status=400)
    c.commit(); row=c.execute("SELECT * FROM users WHERE user_id=?",(uid,)).fetchone()
    c.close(); return web.json_response(dict(row))

async def leaderboard(r):
    c=con(); rows=c.execute("SELECT name,balance,level,power FROM users ORDER BY balance DESC LIMIT 20").fetchall()
    c.close(); return web.json_response([dict(x) for x in rows])

async def health(r): return web.json_response({"ok":True,"service":"scm-clicker"})

async def main():
    if not TOKEN: raise RuntimeError("BOT_TOKEN is empty")
    init(); bot=Bot(TOKEN); dp=Dispatcher(); dp.message.register(start,CommandStart())
    app=web.Application()
    app.router.add_get("/health",health); app.router.add_post("/api/user",user_api)
    app.router.add_post("/api/click",click_api); app.router.add_post("/api/upgrade",upgrade_api)
    app.router.add_get("/api/leaderboard",leaderboard)
    app.router.add_get("/",lambda r:web.FileResponse("index.html"))
    runner=web.AppRunner(app); await runner.setup()
    await web.TCPSite(runner,"0.0.0.0",int(os.getenv("PORT","3000"))).start()
    await dp.start_polling(bot)

if __name__=="__main__": asyncio.run(main())
