import discord
from discord.ext import commands
from discord import app_commands
import yt_dlp
import asyncio
from collections import deque

# ==================== CONFIG ====================
import os
BOT_TOKEN = os.environ.get("BOT_TOKEN")

# ==================== YT-DLP OPTIONS ====================
YDL_OPTS = {
    "format": "bestaudio/best",
    "quiet": True,
    "no_warnings": True,
    "noplaylist": False,
    "default_search": "ytsearch",
    "source_address": "0.0.0.0",
    "extractor_args": {"youtube": {"skip": ["dash", "hls"]}},
    "http_headers": {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"
    },
}

FFMPEG_OPTS = {
    "before_options": "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
    "options": "-vn",
}

# ==================== BOT SETUP ====================
intents = discord.Intents.default()
intents.message_content = True
intents.voice_states = True

bot = commands.Bot(command_prefix="!", intents=intents)
tree = bot.tree

# ==================== MUSIC STATE ====================
class GuildMusicState:
    def __init__(self):
        self.queue: deque = deque()
        self.current = None
        self.loop = False
        self.loop_queue = False
        self.volume = 0.5

music_states: dict[int, GuildMusicState] = {}

def get_state(guild_id: int) -> GuildMusicState:
    if guild_id not in music_states:
        music_states[guild_id] = GuildMusicState()
    return music_states[guild_id]

# ==================== HELPER ====================
async def fetch_song(query: str):
    loop = asyncio.get_event_loop()
    def _fetch():
        with yt_dlp.YoutubeDL(YDL_OPTS) as ydl:
            if not query.startswith("http"):
                info = ydl.extract_info(f"ytsearch:{query}", download=False)
                if info and "entries" in info and info["entries"]:
                    return info["entries"][0]
            else:
                info = ydl.extract_info(query, download=False)
                if info and "entries" in info:
                    return info["entries"][0]
                return info
    try:
        return await loop.run_in_executor(None, _fetch)
    except Exception as e:
        print(f"[fetch error] {e}")
        return None

async def fetch_playlist(url: str):
    loop = asyncio.get_event_loop()
    def _fetch():
        opts = {**YDL_OPTS, "extract_flat": True}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if info and "entries" in info:
                return list(info["entries"])
            return []
    try:
        return await loop.run_in_executor(None, _fetch)
    except Exception as e:
        print(f"[playlist error] {e}")
        return []

async def connect_voice(vc_channel):
    """เชื่อมต่อ Voice พร้อม retry"""
    for attempt in range(3):
        try:
            vc = await vc_channel.connect(timeout=30.0, reconnect=True, self_deaf=True)
            return vc
        except Exception as e:
            print(f"[voice connect attempt {attempt+1}] {e}")
            await asyncio.sleep(2)
    return None

async def play_next(guild: discord.Guild, text_channel):
    state = get_state(guild.id)
    vc = guild.voice_client

    if not vc or not vc.is_connected():
        return

    if state.loop and state.current:
        song = state.current
    elif state.queue:
        song = state.queue.popleft()
        if state.loop_queue:
            state.queue.append(song)
        state.current = song
    else:
        state.current = None
        await text_channel.send("⏹️ **คิวเพลงหมดแล้ว** ออกจาก Voice ใน 60 วินาที...")
        await asyncio.sleep(60)
        if vc.is_connected() and not vc.is_playing():
            await vc.disconnect()
        return

    info = await fetch_song(song.get("webpage_url") or song.get("url") or song.get("title", ""))
    if not info:
        await text_channel.send(f"❌ โหลดเพลงไม่ได้ ข้ามไปเพลงถัดไป...")
        return await play_next(guild, text_channel)

    stream_url = info.get("url")
    if not stream_url:
        await text_channel.send("❌ ไม่พบ stream URL")
        return await play_next(guild, text_channel)

    source = discord.FFmpegPCMAudio(stream_url, **FFMPEG_OPTS)
    source = discord.PCMVolumeTransformer(source, volume=state.volume)

    def after(err):
        if err:
            print(f"[player error] {err}")
        asyncio.run_coroutine_threadsafe(play_next(guild, text_channel), bot.loop)

    vc.play(source, after=after)

    duration = info.get("duration")
    dur_str = f"{duration//60}:{duration%60:02d}" if duration else "?"
    loop_status = "🔂 เพลง" if state.loop else ("🔁 คิว" if state.loop_queue else "ปิด")

    em = discord.Embed(title="🎵 กำลังเล่น", color=0x1db954)
    em.add_field(name="เพลง", value=f"[{info['title']}]({info.get('webpage_url','')})", inline=False)
    em.add_field(name="ความยาว", value=dur_str, inline=True)
    em.add_field(name="เสียง", value=f"{int(state.volume*100)}%", inline=True)
    em.add_field(name="Loop", value=loop_status, inline=True)
    if info.get("thumbnail"):
        em.set_thumbnail(url=info["thumbnail"])
    em.set_footer(text=f"คิวเหลือ {len(state.queue)} เพลง")
    await text_channel.send(embed=em)

# ==================== /เล่น ====================
@tree.command(name="เล่น", description="เล่นเพลงจาก YouTube (ชื่อเพลง หรือ URL)")
@app_commands.describe(เพลง="ชื่อเพลง หรือ YouTube URL")
async def cmd_play(interaction: discord.Interaction, เพลง: str):
    await interaction.response.defer()

    if not interaction.user.voice or not interaction.user.voice.channel:
        return await interaction.followup.send("❌ กรุณาเข้า Voice Channel ก่อน!", ephemeral=True)

    vc_channel = interaction.user.voice.channel
    guild = interaction.guild
    state = get_state(guild.id)

    vc = guild.voice_client
    if vc is None:
        await interaction.followup.send("🔗 กำลังเชื่อมต่อ Voice...")
        vc = await connect_voice(vc_channel)
        if vc is None:
            return await interaction.followup.send("❌ เชื่อมต่อ Voice ไม่ได้ ลองใหม่อีกครั้ง หรือเปลี่ยนเน็ตครับ")
    elif vc.channel != vc_channel:
        await vc.disconnect()
        await asyncio.sleep(1)
        vc = await connect_voice(vc_channel)
        if vc is None:
            return await interaction.followup.send("❌ เชื่อมต่อ Voice ไม่ได้")

    if "youtube.com/playlist" in เพลง or "list=" in เพลง:
        await interaction.followup.send("📋 กำลังโหลด Playlist...")
        entries = await fetch_playlist(เพลง)
        if not entries:
            return await interaction.followup.send("❌ โหลด Playlist ไม่ได้")
        for e in entries:
            state.queue.append(e)
        await interaction.followup.send(f"✅ เพิ่ม **{len(entries)}** เพลงจาก Playlist เข้าคิวแล้ว!")
    else:
        info = await fetch_song(เพลง)
        if not info:
            return await interaction.followup.send("❌ ไม่พบเพลงที่ค้นหา")
        state.queue.append(info)
        if vc.is_playing() or vc.is_paused():
            dur = info.get("duration")
            dur_str = f"{dur//60}:{dur%60:02d}" if dur else "?"
            em = discord.Embed(title="➕ เพิ่มเข้าคิว", color=0x3498db)
            em.add_field(name="เพลง", value=info["title"], inline=False)
            em.add_field(name="ความยาว", value=dur_str, inline=True)
            em.add_field(name="ตำแหน่ง", value=f"#{len(state.queue)}", inline=True)
            if info.get("thumbnail"):
                em.set_thumbnail(url=info["thumbnail"])
            return await interaction.followup.send(embed=em)
        else:
            await interaction.followup.send("▶️ กำลังโหลดเพลง...")

    if not vc.is_playing() and not vc.is_paused():
        await play_next(guild, interaction.channel)

# ==================== /หยุด ====================
@tree.command(name="หยุด", description="หยุดเพลงชั่วคราว / เล่นต่อ")
async def cmd_pause(interaction: discord.Interaction):
    vc = interaction.guild.voice_client
    if not vc:
        return await interaction.response.send_message("❌ บอทไม่ได้อยู่ใน Voice Channel", ephemeral=True)
    if vc.is_playing():
        vc.pause()
        await interaction.response.send_message("⏸️ **หยุดเพลงชั่วคราว**")
    elif vc.is_paused():
        vc.resume()
        await interaction.response.send_message("▶️ **เล่นต่อแล้ว**")
    else:
        await interaction.response.send_message("❌ ไม่มีเพลงที่กำลังเล่น", ephemeral=True)

# ==================== /ข้าม ====================
@tree.command(name="ข้าม", description="ข้ามเพลงปัจจุบัน")
async def cmd_skip(interaction: discord.Interaction):
    vc = interaction.guild.voice_client
    if not vc or not vc.is_playing():
        return await interaction.response.send_message("❌ ไม่มีเพลงที่กำลังเล่น", ephemeral=True)
    vc.stop()
    await interaction.response.send_message("⏭️ **ข้ามเพลงแล้ว**")

# ==================== /คิว ====================
@tree.command(name="คิว", description="ดูรายการเพลงในคิว")
async def cmd_queue(interaction: discord.Interaction):
    state = get_state(interaction.guild.id)
    if not state.current and not state.queue:
        return await interaction.response.send_message("📭 ไม่มีเพลงในคิว", ephemeral=True)

    em = discord.Embed(title="🎶 คิวเพลง", color=0x9b59b6)
    if state.current:
        em.add_field(name="▶️ กำลังเล่น", value=state.current.get("title", "ไม่ทราบ"), inline=False)
    if state.queue:
        q_list = list(state.queue)[:10]
        lines = [f"`{i+1}.` {s.get('title','ไม่ทราบ')}" for i, s in enumerate(q_list)]
        if len(state.queue) > 10:
            lines.append(f"... และอีก {len(state.queue)-10} เพลง")
        em.add_field(name=f"📋 ถัดไป ({len(state.queue)} เพลง)", value="\n".join(lines), inline=False)

    loop_status = "🔂 เพลงเดียว" if state.loop else ("🔁 ทั้งคิว" if state.loop_queue else "ปิด")
    em.set_footer(text=f"Loop: {loop_status} | เสียง: {int(state.volume*100)}%")
    await interaction.response.send_message(embed=em)

# ==================== /ล้างคิว ====================
@tree.command(name="ล้างคิว", description="ล้างรายการเพลงทั้งหมดในคิว")
async def cmd_clear(interaction: discord.Interaction):
    state = get_state(interaction.guild.id)
    state.queue.clear()
    await interaction.response.send_message("🗑️ **ล้างคิวเพลงทั้งหมดแล้ว**")

# ==================== /เสียง ====================
@tree.command(name="เสียง", description="ปรับระดับเสียง (1-100)")
@app_commands.describe(ระดับ="ระดับเสียง 1-100")
async def cmd_volume(interaction: discord.Interaction, ระดับ: int):
    if not 1 <= ระดับ <= 100:
        return await interaction.response.send_message("❌ ระดับเสียงต้องอยู่ระหว่าง 1-100", ephemeral=True)
    state = get_state(interaction.guild.id)
    state.volume = ระดับ / 100
    vc = interaction.guild.voice_client
    if vc and vc.source:
        vc.source.volume = state.volume
    await interaction.response.send_message(f"🔊 ตั้งระดับเสียงเป็น **{ระดับ}%**")

# ==================== /loop ====================
@tree.command(name="loop", description="เปิด/ปิด Loop")
@app_commands.describe(โหมด="เลือกโหมด loop")
@app_commands.choices(โหมด=[
    app_commands.Choice(name="🔂 เพลงเดียว", value="song"),
    app_commands.Choice(name="🔁 ทั้งคิว", value="queue"),
    app_commands.Choice(name="⏹️ ปิด", value="off"),
])
async def cmd_loop(interaction: discord.Interaction, โหมด: app_commands.Choice[str]):
    state = get_state(interaction.guild.id)
    if โหมด.value == "song":
        state.loop = True
        state.loop_queue = False
        await interaction.response.send_message("🔂 **Loop เพลงเดียว** เปิดอยู่")
    elif โหมด.value == "queue":
        state.loop = False
        state.loop_queue = True
        await interaction.response.send_message("🔁 **Loop ทั้งคิว** เปิดอยู่")
    else:
        state.loop = False
        state.loop_queue = False
        await interaction.response.send_message("⏹️ **ปิด Loop** แล้ว")

# ==================== /ออก ====================
@tree.command(name="ออก", description="เตะบอทออกจาก Voice Channel")
async def cmd_leave(interaction: discord.Interaction):
    vc = interaction.guild.voice_client
    if not vc:
        return await interaction.response.send_message("❌ บอทไม่ได้อยู่ใน Voice Channel", ephemeral=True)
    state = get_state(interaction.guild.id)
    state.queue.clear()
    state.current = None
    state.loop = False
    state.loop_queue = False
    if vc.is_playing():
        vc.stop()
    await vc.disconnect()
    await interaction.response.send_message("👋 **ออกจาก Voice Channel แล้ว**")

# ==================== /กำลังเล่น ====================
@tree.command(name="กำลังเล่น", description="ดูเพลงที่กำลังเล่นอยู่")
async def cmd_nowplaying(interaction: discord.Interaction):
    state = get_state(interaction.guild.id)
    if not state.current:
        return await interaction.response.send_message("❌ ไม่มีเพลงที่กำลังเล่น", ephemeral=True)
    s = state.current
    em = discord.Embed(title="🎵 กำลังเล่นอยู่", color=0x1db954)
    em.add_field(name="เพลง", value=s.get("title", "ไม่ทราบ"), inline=False)
    dur = s.get("duration")
    if dur:
        em.add_field(name="ความยาว", value=f"{dur//60}:{dur%60:02d}", inline=True)
    em.add_field(name="เสียง", value=f"{int(state.volume*100)}%", inline=True)
    if s.get("thumbnail"):
        em.set_thumbnail(url=s["thumbnail"])
    await interaction.response.send_message(embed=em)

# ==================== /ช่วยเหลือ ====================
@tree.command(name="ช่วยเหลือ", description="ดูคำสั่งทั้งหมด")
async def cmd_help(interaction: discord.Interaction):
    em = discord.Embed(title="🎵 Music Bot — คำสั่งทั้งหมด", color=0x1db954)
    em.add_field(name="▶️ เล่นเพลง", value=(
        "`/เล่น [ชื่อ/URL]` — เล่นเพลงหรือเพิ่มเข้าคิว\n"
        "`/หยุด` — Pause / Resume\n"
        "`/ข้าม` — ข้ามเพลง\n"
        "`/กำลังเล่น` — ดูเพลงปัจจุบัน"
    ), inline=False)
    em.add_field(name="📋 คิวเพลง", value=(
        "`/คิว` — ดูรายการในคิว\n"
        "`/ล้างคิว` — ล้างคิวทั้งหมด\n"
        "`/loop` — เปิด/ปิด Loop"
    ), inline=False)
    em.add_field(name="⚙️ อื่นๆ", value=(
        "`/เสียง [1-100]` — ปรับระดับเสียง\n"
        "`/ออก` — เตะบอทออกจาก Voice\n"
        "`/ช่วยเหลือ` — แสดงเมนูนี้"
    ), inline=False)
    em.set_footer(text="รองรับ YouTube URL, Playlist, และค้นหาชื่อเพลง")
    await interaction.response.send_message(embed=em)

# ==================== BOT EVENTS ====================
@bot.event
async def on_ready():
    print(f"✅ บอทออนไลน์: {bot.user}")
    await tree.sync()
    print("✅ Synced slash commands!")
    await bot.change_presence(
        activity=discord.Activity(type=discord.ActivityType.listening, name="🎵 /เล่น")
    )

if __name__ == "__main__":
    bot.run(BOT_TOKEN)
