import asyncio
import os
from asyncio import gather, create_task, sleep as asleep, Event
from os import path as ospath
from aiofiles import open as aiopen
from aiofiles.os import remove as aioremove
from traceback import format_exc
from base64 import urlsafe_b64encode
from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

# ── CONFIG & CORE ─────────────────────────────────────────────────────────────
from config import Var
from bot.core.bot_instance import bot, bot_loop, ani_cache, ffQueue, ffLock, ff_queued
from .tordownload import TorDownloader
from .database import db                # ← MongoDB helpers (see previous answer)
from .func_utils import getfeed, encode, editMessage, sendMessage, convertBytes
from .text_utils import TextEditor
from .ffencoder import FFEncoder
from .tguploader import TgUploader
from .reporter import rep

# ── BUTTON FORMATTER ───────────────────────────────────────────────────────────
btn_formatter = {
    'HDRip': 'HDRip',
    '1080': '1080P',
    '720': '720P',
    '480': '480P',
    '360': '360P'
}

# ── ENSURE POSTER FOLDER ───────────────────────────────────────────────────────
os.makedirs("./downloads/posters", exist_ok=True)


# ── ADMIN COMMANDS ─────────────────────────────────────────────────────────────
@bot.on_message(filters.command("add_rss") & filters.user(Var.ADMINS))
async def add_custom_rss(client, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage:\n`/add_rss https://example.com/rss`")
        await rep.report("Invalid /add_rss command: Missing URL", "error", log=True)
        return
    url = message.command[1]
    if not url.startswith("http"):
        await message.reply_text("Invalid URL format.")
        await rep.report(f"Invalid RSS URL: {url}", "error", log=True)
        return
    ani_cache["custom_rss"].add(url)
    await message.reply_text(f"RSS feed added:\n`{url}`")
    await rep.report(f"RSS feed added: {url}", "info", log=True)


@bot.on_message(filters.command("list_rss") & filters.user(Var.ADMINS))
async def list_rss(client, message: Message):
    feeds = list(ani_cache.get("custom_rss", []))
    if not feeds:
        await message.reply_text("No custom RSS links added yet.")
    else:
        await message.reply_text("Custom RSS Feeds:\n" + "\n".join([f"• {f}" for f in feeds]))
    await rep.report("Listed custom RSS feeds.", "info", log=True)


@bot.on_message(filters.command("remove_rss") & filters.user(Var.ADMINS))
async def remove_rss(client, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage:\n`/remove_rss https://example.com/rss`")
        return
    url = message.command[1]
    if url in ani_cache.get("custom_rss", set()):
        ani_cache["custom_rss"].remove(url)
        await message.reply_text(f"Removed:\n`{url}`")
        await rep.report(f"RSS feed removed: {url}", "info", log=True)
    else:
        await message.reply_text("RSS link not found.")
        await rep.report(f"RSS link not found: {url}", "warning", log=True)


# ── /setchannel  (with optional custom poster) ─────────────────────────────────
@bot.on_message(filters.command("setchannel") & filters.user(Var.ADMINS))
async def set_channel(client, message: Message):
    try:
        if len(message.command) < 3:
            await message.reply_text(
                "<u>Usage</u>:\n"
                "<blockquote expandable>/setchannel &lt;anime_name&gt; &lt;channel_id&gt;\n"
                "Reply with an image to set a custom poster.</blockquote>"
            )
            return

        anime_name = " ".join(message.command[1:-1])
        try:
            channel_id = int(message.command[-1])
        except ValueError:
            await message.reply_text("Invalid channel ID – must be numeric.")
            return

        # Ensure poster directory
        poster_dir = "./downloads/posters"
        os.makedirs(poster_dir, exist_ok=True)

        custom_poster_path = None
        if message.reply_to_message and message.reply_to_message.photo:
            photo = message.reply_to_message.photo

            # Handle both list and single PhotoSize
            if isinstance(photo, list):
                photo = photo[-1]  # highest resolution
            # Now photo is a single PhotoSize object

            custom_poster_path = f"{poster_dir}/{photo.file_unique_id}.jpg"

            # Skip if already exists
            if ospath.exists(custom_poster_path):
                await rep.report(f"Poster already exists: {custom_poster_path}", "info", log=True)
            else:
                dl_msg = await message.reply_text("Downloading poster...")
                try:
                    await asyncio.wait_for(
                        bot.download_media(
                            message.reply_to_message,
                            file_name=custom_poster_path
                        ),
                        timeout=60
                    )
                    await dl_msg.edit_text("Poster downloaded!")
                    await rep.report(f"Poster saved: {custom_poster_path}", "info", log=True)
                except asyncio.TimeoutError:
                    await dl_msg.edit_text("Download timed out!")
                    await rep.report("Poster download timeout", "error", log=True)
                    return
                except Exception as e:
                    await dl_msg.edit_text(f"Download failed: {e}")
                    await rep.report(f"Poster download error: {e}", "error", log=True)
                    return
                finally:
                    await asleep(1)
                    await dl_msg.delete()

        # ---- Anilist lookup ----
        ani_info = TextEditor(anime_name)
        await ani_info.load_anilist()
        ani_id = ani_info.adata.get('id')
        if not ani_id:
            await message.reply_text(f"Anime not found: `{anime_name}`\nTry exact title from Anilist.")
            await rep.report(f"Anime not found: {anime_name}", "error", log=True)
            return

        # ---- Save mapping ----
        await db.set_anime_channel(ani_id, channel_id, custom_poster_path)

        poster_status = f"Set: `{custom_poster_path}`" if custom_poster_path else "Not set"
        await message.reply_text(
            f"<b>Mapping Saved</b>\n\n"
            f"<b>Anime</b>: <i>{anime_name}</i>\n"
            f"<b>ID</b>: <code>{ani_id}</code>\n"
            f"<b>Channel</b>: <code>{channel_id}</code>\n"
            f"<b>Custom Poster</b>: <i>{poster_status}</i>"
        )
        await rep.report(
            f"Mapped {anime_name} ({ani_id}) → {channel_id} | Poster: {custom_poster_path}",
            "info", log=True
        )

    except Exception as e:
        await message.reply_text(f"Error: {str(e)}")
        await rep.report(f"/setchannel error: {format_exc()}", "error", log=True)
        

# ── /removeposter ─────────────────────────────────────────────────────────────
@bot.on_message(filters.command("removeposter") & filters.user(Var.ADMINS))
async def remove_poster(client, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: `/removeposter <anime_name>`")
        return
    anime_name = " ".join(message.command[1:])
    ani_info = TextEditor(anime_name)
    await ani_info.load_anilist()
    ani_id = ani_info.adata.get('id')
    if not ani_id:
        await message.reply_text("Anime not found.")
        return

    old = await db.get_custom_poster(ani_id)
    channel = await db.get_anime_channel(ani_id)
    await db.set_anime_channel(ani_id, channel, None)   # remove poster field
    if old and ospath.exists(old):
        await aioremove(old)

    await message.reply_text(f"Custom poster removed for **{anime_name}**")
    await rep.report(f"Poster removed for ani_id {ani_id}", "info", log=True)


# ── /setsticker ───────────────────────────────────────────────────────────────
@bot.on_message(filters.command("setsticker") & filters.user(Var.ADMINS))
async def set_sticker(client, message: Message):
    sticker_id = None
    if message.reply_to_message and message.reply_to_message.sticker:
        sticker_id = message.reply_to_message.sticker.file_id
    elif len(message.command) >= 2:
        sticker_id = message.command[1]

    if not sticker_id:
        await message.reply_text("Reply to a sticker or give its file_id.")
        return

    try:
        await bot.send_sticker(message.chat.id, sticker=sticker_id)
    except Exception as e:
        await message.reply_text(f"Invalid sticker: {e}")
        return

    await db.set_sticker(sticker_id)
    await message.reply_text(f"Sticker set: `{sticker_id}`")
    await rep.report(f"Sticker set: {sticker_id}", "info", log=True)


# ── /listchannels ─────────────────────────────────────────────────────────────
@bot.on_message(filters.command("listchannels") & filters.user(Var.ADMINS))
async def list_channels(client, message: Message):
    mappings = await db.get_all_anime_channels()
    if not mappings:
        await message.reply_text("No anime channels mapped yet.")
        return

    txt = "<b>Anime → Channel Mapping</b>\n\n"
    for m in mappings:
        ani_id = m["ani_id"]
        channel_id = m["channel_id"]
        poster = m.get("custom_poster")
        mark = " (Custom Poster)" if poster else ""
        try:
            info = TextEditor(f"id:{ani_id}")
            await info.load_anilist()
            name = info.adata.get('title', {}).get('romaji', f"ID:{ani_id}")
        except:
            name = f"ID:{ani_id}"
        txt += f"• <b>{name}</b>{mark} → <code>{channel_id}</code>\n"

    await message.reply_text(txt)
    await rep.report(f"Listed {len(mappings)} mappings", "info", log=True)


# ── RSS FETCHER ───────────────────────────────────────────────────────────────
async def fetch_animes():
    await rep.report("RSS fetch loop started", "info", log=True)
    processed = set()
    tasks = []
    while True:
        await asleep(30)
        if not ani_cache.get('fetch_animes', True):
            continue

        all_rss = Var.RSS_ITEMS + list(ani_cache.get("custom_rss", []))
        for link in all_rss:
            if len(tasks) >= 5:
                await gather(*tasks, return_exceptions=True)
                tasks = []
            info = await getfeed(link, 0)
            if not info or info.link in processed:
                continue
            processed.add(info.link)
            tasks.append(bot_loop.create_task(get_animes(info.title, info.link)))
        tasks = [t for t in tasks if not t.done()]


# ── CORE PROCESSING (with custom poster priority) ─────────────────────────────
async def get_animes(name: str, torrent: str, force: bool = False):
    try:
        ani_info = TextEditor(name)
        await ani_info.load_anilist()
        ani_id = ani_info.adata.get('id')
        ep_no = ani_info.pdata.get("episode_number")
        if not ani_id or not ep_no:
            return

        # ---- ongoing / already done guard ----
        if ani_id not in ani_cache['ongoing']:
            ani_cache['ongoing'].add(ani_id)
        elif not force:
            return

        # ---- quality already uploaded? ----
        ani_data = await db.get_anime(ani_id)
        qual_data = ani_data.get(ep_no) if ani_data else None
        if not (force or not ani_data or not qual_data or
                not all(qual_data.get(q) for q in Var.QUALS)):
            await rep.report(f"{name} already processed", "info", log=True)
            return

        if "[Batch]" in name:
            await rep.report(f"Batch skipped: {name}", "warning", log=True)
            return

        await rep.report(f"New torrent: {name}", "info", log=True)

        # ── POSTER PRIORITY ───────────────────────────────────────
        photo_url = None
        custom = await db.get_custom_poster(ani_id)
        if custom and ospath.exists(custom):
            photo_url = custom
            await rep.report(f"Using custom poster: {custom}", "info", log=True)
        elif Var.ANIME in name and Var.CUSTOM_BANNER and ospath.exists(Var.CUSTOM_BANNER):
            photo_url = Var.CUSTOM_BANNER
        else:
            photo_url = await ani_info.get_poster()

        # ── CAPTION & CHANNELS ───────────────────────────────────
        specific_channel_id = await db.get_anime_channel(ani_id)
        main_caption = await ani_info.get_caption()

        # ---- main channel post ----
        if photo_url and ospath.exists(photo_url):
            with open(photo_url, 'rb') as f:
                main_post_msg = await bot.send_photo(Var.MAIN_CHANNEL, photo=f, caption=main_caption)
        else:
            main_post_msg = await bot.send_photo(
                Var.MAIN_CHANNEL,
                photo=photo_url or "https://envs.sh/YsH.jpg",
                caption=main_caption
            )

        # ---- specific channel post (if mapped) ----
        specific_post_msg = None
        if specific_channel_id:
            try:
                if photo_url and ospath.exists(photo_url):
                    with open(photo_url, 'rb') as f:
                        specific_post_msg = await bot.send_photo(
                            specific_channel_id, photo=f, caption=main_caption)
                else:
                    specific_post_msg = await bot.send_photo(
                        specific_channel_id,
                        photo=photo_url or "https://envs.sh/YsH.jpg",
                        caption=main_caption)
            except Exception as e:
                await rep.report(f"Specific channel post failed: {e}", "error", log=True)

        # ── DOWNLOAD ───────────────────────────────────────────────
        await asleep(1.5)
        stat_msg = await sendMessage(Var.MAIN_CHANNEL,
            f"<b>{name}</b>\n\n<i>Downloading…</i>")

        dl_path = await TorDownloader("./downloads").download(torrent, name)
        if not dl_path or not ospath.exists(dl_path):
            await stat_msg.delete()
            return

        # ── ENCODING QUEUE ─────────────────────────────────────────
        post_id = main_post_msg.id
        ffEvent = Event()
        ff_queued[post_id] = ffEvent
        if ffLock.locked():
            await editMessage(stat_msg,
                f"<b>{name}</b>\n\n<i>Queued for encoding…</i>")
        await ffQueue.put(post_id)
        await ffEvent.wait()
        await ffLock.acquire()

        main_btns = []
        specific_btns = []

        # ---- add join + watch buttons (if specific channel) ----
        if specific_channel_id:
            try:
                invite = await bot.export_chat_invite_link(specific_channel_id)
                main_btns.append([
                    InlineKeyboardButton("JOIN CHANNEL", url=invite),
                    InlineKeyboardButton("WATCH ANIME",
                        url=f"https://t.me/c/{str(specific_channel_id)[4:]}/{specific_post_msg.id}")
                ])
                await editMessage(main_post_msg, main_post_msg.caption.html,
                                 InlineKeyboardMarkup(main_btns))
            except Exception as e:
                await rep.report(f"Invite link error: {e}", "warning", log=True)

        # ── ENCODE + UPLOAD EACH QUALITY ───────────────────────────
        for qual in Var.QUALS:
            filename = await ani_info.get_upname(qual)
            await editMessage(stat_msg,
                f"<b>{name}</b>\n\n<i>Encoding {qual}…</i>")
            await asleep(1.5)

            out_path = await FFEncoder(stat_msg, dl_path, filename, qual).start_encode()
            if not out_path:
                ffLock.release()
                await stat_msg.delete()
                return

            await editMessage(stat_msg,
                f"<b>{filename}</b>\n\n<i>Uploading…</i>")
            await asleep(1.5)

            msg = await TgUploader(stat_msg).upload(out_path, qual)
            msg_id = msg.id
            link = f"https://t.me/{(await bot.get_me()).username}?start={await encode('get-'+str(msg_id * abs(Var.FILE_STORE)))}"

            # ---- buttons per quality ----
            if specific_channel_id:
                if specific_btns and len(specific_btns[-1]) == 1:
                    specific_btns[-1].insert(1,
                        InlineKeyboardButton(btn_formatter[qual], url=link))
                else:
                    specific_btns.append([InlineKeyboardButton(btn_formatter[qual], url=link)])
                if specific_post_msg:
                    await editMessage(specific_post_msg,
                        specific_post_msg.caption.html,
                        InlineKeyboardMarkup(specific_btns))
            else:
                if main_btns and len(main_btns[-1]) == 1:
                    main_btns[-1].insert(1,
                        InlineKeyboardButton(btn_formatter[qual], url=link))
                else:
                    main_btns.append([InlineKeyboardButton(btn_formatter[qual], url=link)])
                await editMessage(main_post_msg,
                    main_post_msg.caption.html,
                    InlineKeyboardMarkup(main_btns))

            await db.save_anime(ani_id, ep_no, qual, post_id)

        # ── FINAL STICKER ───────────────────────────────────────
        sticker = await db.get_sticker()
        if sticker:
            await bot.send_sticker(Var.MAIN_CHANNEL, sticker=sticker)
            if specific_channel_id and specific_post_msg:
                await bot.send_sticker(specific_channel_id, sticker=sticker)

        # ── CLEANUP ─────────────────────────────────────────────
        ffLock.release()
        await stat_msg.delete()
        await aioremove(dl_path)

    except Exception as e:
        await rep.report(f"get_animes error: {format_exc()}", "error", log=True)
    finally:
        if ani_id:
            ani_cache['completed'].add(ani_id)


# ── EXTRA UTILS (backup copy) ─────────────────────────────────────────────────
async def extra_utils(msg_id, out_path):
    msg = await bot.get_messages(Var.FILE_STORE, message_ids=msg_id)
    if Var.BACKUP_CHANNEL != 0:
        for chat in str(Var.BACKUP_CHANNEL).split():
            await msg.copy(int(chat))


# ── START THE RSS LOOP (call it once when the bot starts) ─────────────────────
bot_loop.create_task(fetch_animes())
