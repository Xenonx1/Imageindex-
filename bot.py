import os, re, time, asyncio, logging, aiohttp
from aiohttp import web
from telethon import TelegramClient, Button, events, utils
from telethon.sessions import StringSession
from telethon.tl.types import Chat, MessageActionTopicCreate, MessageActionTopicEdit
import db, ai, context, auto, torrents

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("bot")
ADMINS = {int(x) for x in os.environ["ADMIN_ID"].split(",") if x.strip()}
PUBLIC = os.getenv("PUBLIC_INLINE", "").lower() == "true"
bot = TelegramClient(StringSession(), int(os.environ["API_ID"]), os.environ["API_HASH"],
                     flood_sleep_threshold=600)
jobs = {}                       # chat_id -> index task
paused = False
wake = asyncio.Event()
recent = {}                     # (chat, msg) -> (photo, time); avoids refetching
fetch_lock = asyncio.Lock()     # one history request at a time across all groups

HELP = """/add <id or @username>, /chats, /remove <id>
/index [id] load old images (resumes), /reindex [id], /stop
/check, /topics, /title <id> <name>, /stats
AI: /tagstatus, /tagpause, /tagresume, /retry [all]
/batch [count] name - reply to the first image to tag a whole set
/purge - delete blocked images from their chats
/autotag - redo tags from file names
Send me a .torrent file to tag matching images
/tagset name - reply to one image to tag its whole set
/tag - reply to an image in an added chat to tag it again
/tags [word] - popular tags as search buttons
Search: @botname words, #tag, word*"""

USAGE = {"tag": "Reply to an image with /tag to redo its AI tags.",
         "batch": "Reply to the first image: /batch [count] name",
         "tagset": "Reply to any image of a set: /tagset name"}

def topic_of(m):
    r = m.reply_to
    if r and getattr(r, "forum_topic", False):
        return r.reply_to_top_id or r.reply_to_msg_id
    return None

def is_torrent(m):
    return bool(m.document and (m.file.name or "").lower().endswith(".torrent") and m.file.size < 5_000_000)

async def ingest(m, chat):
    """Saves one message; also learns forum topic names from service messages."""
    action = getattr(m, "action", None)
    if isinstance(action, (MessageActionTopicCreate, MessageActionTopicEdit)) and action.title:
        tid = m.id if isinstance(action, MessageActionTopicCreate) else topic_of(m)
        chat.setdefault("topics", {})[str(tid)] = action.title
        await db.d.chats.update_one({"_id": chat["_id"]}, {"$set": {f"topics.{tid}": action.title}})
        return 0
    if m is not None and is_torrent(m):
        try:
            await torrents.store(await m.download_media(file=bytes))
        except Exception:
            log.exception("torrent")
    if m is None or not m.photo:
        return 0
    topic = chat.get("topics", {}).get(str(topic_of(m)), "")
    n = await db.add_image(m, chat["_id"], chat["title"], topic)
    wake.set()
    return n

async def run_index(chat_id, reply=None):
    try:
        await db.d.chats.update_one({"_id": chat_id}, {"$set": {"indexing": True}})
        chat = await db.d.chats.find_one({"_id": chat_id})
        probe = await bot.send_message(chat_id, ".")     # bots can't read history: find newest ID
        await probe.delete()
        status = await reply(f"Indexing {chat['title']}...") if reply else None
        found = 0
        skip = {"files": 0, "videos": 0, "saved already": 0, "text/deleted": 0}
        for n, start in enumerate(range(chat["last_id"] + 1, probe.id, 100)):
            ids = list(range(start, min(start + 100, probe.id)))
            async with fetch_lock:
                batch = await bot.get_messages(chat_id, ids=ids)
                await asyncio.sleep(2)      # leaves room for inline searches
            for m in batch:
                new = await ingest(m, chat)
                found += new
                if not new:
                    kind = ("saved already" if m and m.photo else "videos" if m and m.video
                            else "files" if m and m.document else "text/deleted")
                    skip[kind] += 1
            await db.d.chats.update_one({"_id": chat_id}, {"$set": {"last_id": ids[-1]}})
            if status and n % 20 == 0:
                await status.edit(f"{chat['title']}: {ids[-1]}/{probe.id}, new images {found}\nSkipped: {skip}")
        await db.d.chats.update_one({"_id": chat_id}, {"$set": {"indexing": False}})
        await (status.edit if status else notify)(f"Done: {chat['title']}, {found} new images.\nSkipped: {skip}")
    except Exception as exc:
        log.exception("index")
        if reply:
            await reply(f"Indexing {chat_id} stopped: {exc}\nIt will retry by itself.")
    finally:
        if jobs.get(chat_id) is asyncio.current_task():
            jobs.pop(chat_id)

async def notify(text):
    for a in ADMINS:
        try:
            await bot.send_message(a, text)
        except Exception:
            pass

async def autopilot():
    """Starts and resumes indexing, and retries failed tags up to 3 times."""
    while True:
        try:
            async for c in db.d.chats.find({"stopped": {"$ne": True},
                                            "$or": [{"indexing": True}, {"last_id": 0}]}):
                if c["_id"] not in jobs:
                    jobs[c["_id"]] = asyncio.create_task(run_index(c["_id"]))
            r = await db.d.images.update_many({"status": "error", "tries": {"$not": {"$gte": 3}}},
                                              {"$set": {"status": "new"}, "$inc": {"tries": 1}})
            if r.modified_count:
                wake.set()
        except Exception:
            log.exception("autopilot")
        await asyncio.sleep(300)

async def tag_set(chat_id, msg_id, name):
    """Tags the whole set around one image: neighbours with the same source name."""
    rows = await db.d.images.find({"chat_id": chat_id, "status": {"$ne": "blocked"},
                                   "msg_id": {"$gte": msg_id - 600, "$lte": msg_id + 600}}
                                  ).sort("msg_id", 1).to_list()
    at = next((i for i, r in enumerate(rows) if r["msg_id"] == msg_id), None)
    if at is None:
        return 0
    async def source(r):
        return (await context.find(bot, fetch_lock, chat_id, r["msg_id"]))[1], auto.stem(r["caption"])
    mine, members = await source(rows[at]), [rows[at]]
    for side in (rows[at + 1:], rows[:at][::-1]):
        last = msg_id
        for r in side:
            if abs(r["msg_id"] - last) > 3:
                break
            other = await source(r)
            if any(a and b and a != b for a, b in zip(mine, other)):
                break
            members.append(r)
            last = r["msg_id"]
    await db.d.images.update_many({"_id": {"$in": [r["_id"] for r in members]}}, {"$addToSet": {
        "tags": db.slug(name), "words": {"$each": db.words(name)}}})
    return len(members)

async def tagger():
    told = ""
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=180)) as http:
        while True:
            wake.clear()
            try:
                row = None if paused else await db.d.images.find_one({"status": "new"}, sort=[("_id", -1)])
                if not row:
                    await wake.wait()
                    continue
                m = await bot.get_messages(row["chat_id"], ids=row["msg_id"])
                if not m or not m.photo:
                    await db.d.images.delete_one({"_id": row["_id"]})
                    continue
                album, zipname = await context.find(bot, fetch_lock, row["chat_id"], row["msg_id"])
                saved = await db.d.settings.find_one({"_id": "ai"})    # set by the Colab cell
                if saved:
                    ai.URL = saved["url"]
                status, caption, tags = await ai.describe(http, await m.download_media(file=bytes),
                                                          " | ".join(filter(None, [zipname, album])))
                change = {"$set": {"status": status, "ai": caption}}
                if status != "blocked" and (zipname or album):
                    extra = [db.slug(zipname)] if zipname else []
                    change["$addToSet"] = {"tags": {"$each": extra},
                                           "words": {"$each": db.words(zipname, album)}}
                if status == "ok":
                    extra = [db.slug(zipname)] if zipname else []
                    change["$addToSet"] = {"tags": {"$each": tags + extra},
                        "words": {"$each": db.words(caption, " ".join(tags), zipname, album)}}
                await db.d.images.update_one({"_id": row["_id"]}, change)
                told = ""
                await asyncio.sleep(float(os.getenv("AI_DELAY", "7")))
            except ai.Busy as exc:
                log.warning("AI busy: %s", exc)
                if "check AI_KEY" in str(exc) and told != str(exc):
                    told = str(exc)
                    await notify(f"Tagging problem: {exc}")
                await asyncio.sleep(exc.wait)
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                log.warning("AI server unreachable, will retry: %s", exc)
                await asyncio.sleep(60)
            except Exception:
                log.exception("tagger")
                if row:
                    await db.d.images.update_one({"_id": row["_id"]}, {"$set": {"status": "error"}})
                await asyncio.sleep(10)

@bot.on(events.NewMessage(pattern=r"^/(\w+)(?:@\w+)?(?:\s+(.+))?$", func=lambda e: e.sender_id in ADMINS))
async def command(e):
    global paused
    cmd, arg = e.pattern_match[1].lower(), (e.pattern_match[2] or "").strip()
    if cmd == "tag" and e.is_reply:
        m = await e.get_reply_message()
        r = await db.d.images.update_one({"chat_id": e.chat_id, "msg_id": m.id, "status": {"$ne": "blocked"}},
                                         {"$set": {"status": "new"}})
        wake.set()
        return await e.reply("Queued." if r.matched_count else "That image isn't in the index.")
    if cmd == "batch" and e.is_reply:
        first = (await e.get_reply_message()).id
        head, _, rest = arg.partition(" ")
        count, name = (int(head), rest) if head.isdigit() and rest else (100, arg)
        if not db.slug(name):
            return await e.reply("Use: /batch [count] name, as a reply to the first image")
        rows = await db.d.images.find({"chat_id": e.chat_id, "msg_id": {"$gte": first}},
                                      {"_id": 1}).sort("msg_id", 1).limit(min(count, 2000)).to_list()
        await db.d.images.update_many({"_id": {"$in": [r["_id"] for r in rows]}}, {"$addToSet": {
            "tags": db.slug(name), "words": {"$each": db.words(name)}}})
        return await e.reply(f"Tagged {len(rows)} images #{db.slug(name)}")
    if cmd == "tagset" and e.is_reply:
        if not db.slug(arg):
            return await e.reply("Use: /tagset name, as a reply to an image")
        n = await tag_set(e.chat_id, (await e.get_reply_message()).id, arg)
        return await e.reply(f"Tagged {n} images #{db.slug(arg)}" if n else "That image isn't in the index.")
    if cmd in USAGE and not e.is_reply:
        return await e.reply(USAGE[cmd])
    if not e.is_private:
        return
    num = int(arg) if arg.lstrip("-").isdigit() else None
    chats = await db.d.chats.find().to_list()
    if cmd in ("start", "help"):
        await e.reply(HELP)
    elif cmd == "add" and arg:
        try:
            ent = await bot.get_entity(num or arg)
            if isinstance(ent, Chat):
                return await e.reply("Convert the basic group to a supergroup first.")
            chat_id, title = utils.get_peer_id(ent), utils.get_display_name(ent)
        except Exception as exc:
            return await e.reply(f"Can't open it. Make the bot admin there. {exc}")
        await db.d.chats.update_one({"_id": chat_id}, {"$set": {"title": title},
                                    "$setOnInsert": {"last_id": 0, "indexing": False}}, upsert=True)
        if chat_id not in jobs:
            jobs[chat_id] = asyncio.create_task(run_index(chat_id, e.respond))
        await e.reply(f"Added {title}. Indexing starts by itself.")
    elif cmd == "tags":
        word = arg.lstrip("#").lower()
        pipe = [{"$match": {"status": {"$ne": "blocked"}}}, {"$unwind": "$tags"}]
        if word:
            pipe.append({"$match": {"tags": {"$regex": re.escape(word)}}})
        pipe += [{"$group": {"_id": "$tags", "n": {"$sum": 1}}}, {"$sort": {"n": -1, "_id": 1}},
                 {"$limit": 40}]
        cur = await db.d.images.aggregate(pipe, allowDiskUse=True)
        found = await cur.to_list()
        if not found:
            return await e.reply("No matching tags yet.")
        buttons = [Button.switch_inline(f"#{t['_id']} ({t['n']})"[:60], f"#{t['_id']}", same_peer=True)
                   for t in found]
        await e.reply("Tap a tag to search. Filter with /tags word",
                      buttons=[buttons[i:i + 2] for i in range(0, len(buttons), 2)])
    elif cmd == "chats":
        lines = [f"{c['title']} | {c['_id']} | {await db.d.images.count_documents({'chat_id': c['_id']})} images"
                 for c in chats]
        await e.reply("\n".join(lines) or "No chats. Use /add.")
    elif cmd == "remove" and num:
        if num in jobs:
            jobs.pop(num).cancel()
        r = await db.d.images.delete_many({"chat_id": num})
        c = await db.d.chats.delete_one({"_id": num})
        await e.reply(f"Removed, {r.deleted_count} images deleted." if c.deleted_count else "Not added.")
    elif cmd in ("index", "reindex"):
        targets = [c["_id"] for c in chats if not num or c["_id"] == num]
        if not targets:
            return await e.reply("Use /add first.")
        for cid in targets:
            if cid in jobs:
                if cmd == "index":
                    await e.reply(f"{cid} is already indexing.")
                    continue
                jobs.pop(cid).cancel()
            await db.d.chats.update_one({"_id": cid}, {"$set": {"stopped": False, "indexing": True}
                                        | ({"last_id": 0} if cmd == "reindex" else {})})
            jobs[cid] = asyncio.create_task(run_index(cid, e.respond))
    elif cmd == "stop":
        for cid in list(jobs):
            jobs.pop(cid).cancel()
        await db.d.chats.update_many({}, {"$set": {"indexing": False, "stopped": True}})
        await e.reply("Stopped. /index resumes.")
    elif cmd == "check":
        lines = []
        for c in chats:
            try:
                p = await bot.get_permissions(c["_id"], "me")
                lines.append(f"{c['title']}: {'admin ✓' if p.is_admin else 'NOT admin ✗'}")
            except Exception as exc:
                lines.append(f"{c['title']}: ✗ {type(exc).__name__}")
        await e.reply("\n".join(lines) or "No chats.")
    elif cmd == "topics":
        lines = [f"{c['title']}: #{db.slug(t)}" for c in chats for t in c.get("topics", {}).values()]
        await e.reply("\n".join(lines)[:4000] or "No topics found yet.")
    elif cmd == "title" and len(arg.split(maxsplit=1)) == 2 and arg.split()[0].lstrip("-").isdigit():
        cid, name = arg.split(maxsplit=1)
        cid = int(cid)
        await db.d.chats.update_one({"_id": cid}, {"$set": {"title": name}})
        await db.d.images.update_many({"chat_id": cid}, {"$addToSet": {
            "tags": db.slug(name), "words": {"$each": db.words(name)}}})
        await e.reply(f"Name set. Tag: #{db.slug(name)}")
    elif cmd in ("stats", "tagstatus"):
        cur = await db.d.images.aggregate([{"$group": {"_id": "$status", "n": {"$sum": 1}}}])
        lines = [f"{r['_id']}: {r['n']}" for r in await cur.to_list()]
        lines.append(f"name-tagged: {await db.d.images.count_documents({'named': True})}")
        await e.reply("\n".join(lines + [f"model: {ai.MODEL}", "PAUSED" if paused else "running"]))
    elif cmd in ("tagpause", "tagresume"):
        paused = cmd == "tagpause"
        wake.set()
        await e.reply("Paused." if paused else "Resumed.")
    elif cmd == "purge":
        rows = await db.d.images.find({"status": "blocked"}, {"chat_id": 1, "msg_id": 1}).to_list()
        if arg.lower() != "confirm":
            return await e.reply(f"{len(rows)} blocked images. /purge confirm deletes them from their "
                                 "chats for good, without showing them.")
        by_chat, done, failed, errors = {}, 0, 0, set()
        for r in rows:
            by_chat.setdefault(r["chat_id"], []).append(r)
        deleter, session = bot, os.getenv("SESSION_STRING", "").strip()
        if session:                     # a user account can delete old posts
            deleter = TelegramClient(StringSession(session), int(os.environ["API_ID"]),
                                     os.environ["API_HASH"], receive_updates=False)
            await deleter.connect()
            if not await deleter.is_user_authorized():
                await deleter.disconnect()
                return await e.reply("SESSION_STRING is invalid or expired.")
            await deleter.get_dialogs()     # learns the chats
        for cid, items in by_chat.items():
            for n in range(0, len(items), 100):
                part = items[n:n + 100]
                try:
                    p = await deleter.get_permissions(cid, "me")
                    if not p.delete_messages:
                        raise PermissionError("no delete permission")
                    await deleter.delete_messages(cid, [r["msg_id"] for r in part])
                    await db.d.images.delete_many({"_id": {"$in": [r["_id"] for r in part]}})
                    done += len(part)
                except Exception as exc:
                    log.exception("purge")
                    failed += len(part)
                    errors.add(f"{cid}: {type(exc).__name__}: {exc}"[:200])
        if deleter is not bot:
            await deleter.disconnect()
        await e.reply("\n".join([f"Deleted {done}. Failed {failed}."] + sorted(errors))[:4000])
    elif cmd == "autotag":
        r = await db.d.images.update_many({}, {"$set": {"named": False}})
        await e.reply(f"Name tagging will redo {r.modified_count} images.")
    elif cmd == "retry":
        again = ["error", "refused"] + (["ok"] if arg.lower() == "all" else [])
        r = await db.d.images.update_many({"status": {"$in": again}}, {"$set": {"status": "new"}})
        wake.set()
        await e.reply(f"Queued {r.modified_count} again.")
    else:
        await e.reply({"add": "Use: /add -100...", "remove": "Use: /remove -100...",
                       "title": "Use: /title -100... name"}.get(cmd, "Unknown command. See /help"))

@bot.on(events.NewMessage())
async def live(e):
    if e.sender_id in ADMINS and e.is_private and is_torrent(e.message):
        try:
            title, count, tagged = await torrents.store(await e.message.download_media(file=bytes))
            await e.reply(f"{title[:200]}: {count} images listed, {tagged} indexed images tagged.")
        except Exception as exc:
            await e.reply(f"Couldn't read that torrent: {exc}")
    elif e.photo or is_torrent(e.message):
        chat = await db.d.chats.find_one({"_id": e.chat_id})
        if chat:
            await ingest(e.message, chat)

@bot.on(events.MessageDeleted())
async def deleted(e):
    if e.chat_id:
        await db.d.images.delete_many({"chat_id": e.chat_id, "msg_id": {"$in": e.deleted_ids}})

@bot.on(events.InlineQuery())
async def inline(e):
    admin = e.sender_id in ADMINS
    if not (admin or PUBLIC):
        return await e.answer([], private=True)
    offset = int(e.offset or 0)
    if e.text.startswith("like:"):
        rows = await db.similar(e.text[5:].strip(), 30, offset, not admin)
    else:
        rows = await db.search(e.text, 30, offset, tagged_only=not admin)
    by_chat, photos = {}, {}
    context.busy_until = time.time() + 60        # name tagger steps aside while you search
    if len(recent) > 3000:
        recent.clear()
    for r in rows:
        k = (r["chat_id"], r["msg_id"])
        if k in recent and time.time() - recent[k][1] < 1800:
            photos[k] = recent[k][0]
        else:
            by_chat.setdefault(k[0], []).append(k[1])

    async def fetch(cid, ids):
        try:
            for m in await bot.get_messages(cid, ids=ids):
                if m and m.photo:
                    photos[(cid, m.id)] = m.photo
                    recent[(cid, m.id)] = (m.photo, time.time())
        except Exception as exc:
            log.warning("cannot read %s: %s", cid, exc)

    if by_chat:          # answer within Telegram's time limit, even if some chats are slow
        _, late = await asyncio.wait([asyncio.create_task(fetch(c, i)) for c, i in by_chat.items()], timeout=6)
        for task in late:
            task.cancel()
    results = []
    for r in rows:
        k = (r["chat_id"], r["msg_id"])
        if k in photos:
            buttons = [Button.switch_inline(f"#{t}"[:30], f"#{t}", same_peer=True)
                       for t in db.best_tags(r.get("tags", []))]
            buttons.append(Button.switch_inline("Similar", f"like:{r['_id']}", same_peer=True))
            results.append(await e.builder.photo(photos[k], id=str(photos[k].id),
                                                 buttons=[[x] for x in buttons]))
    await e.answer(results, gallery=True, private=True, cache_time=5,
                   next_offset=str(offset + 30) if len(rows) == 30 else None)

async def main():
    app = web.Application()
    app.router.add_get("/", lambda _: web.Response(text="ok"))
    app.router.add_get("/health", lambda _: web.Response(text="ok"))
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", "10000"))).start()
    await db.init(os.environ["MONGODB_URL"])
    await bot.start(bot_token=os.environ["BOT_TOKEN"])
    worker = asyncio.create_task(tagger())
    totals = asyncio.create_task(db.refresh_counts())
    namer = asyncio.create_task(auto.worker(bot, fetch_lock))
    pilot = asyncio.create_task(autopilot())
    await bot.run_until_disconnected()

if __name__ == "__main__":
    bot.loop.run_until_complete(main())
