import os
import json
import time
import asyncio
import threading
import subprocess
import pytz
import requests
import yfinance as yf
import telebot
import edge_tts
import imageio_ffmpeg
from flask import Flask, request
from google import genai
from google.genai import types
from apscheduler.schedulers.background import BackgroundScheduler

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
RENDER_URL = os.getenv("RENDER_EXTERNAL_URL", "https://nazeer-ai-bot.onrender.com")
DEFAULT_CHAT_ID = os.getenv("MY_CHAT_ID")

IST = pytz.timezone("Asia/Kolkata")
bot = telebot.TeleBot(TELEGRAM_TOKEN, threaded=False)
client = genai.Client(api_key=GEMINI_API_KEY)
app = Flask(__name__)

# Per-user studio session storage for merging 4 Google Flow clips + Voiceover
USER_SESSIONS = {}

WATCHLIST_FILE = "watchlist.json"
DEFAULT_STOCKS = [
    "INFY.NS", "ITC.NS", "TCS.NS", "HDFCBANK.NS", "HINDUNILVR.NS",
    "RELIANCE.NS", "SUNPHARMA.NS", "TITAN.NS", "LT.NS", "ICICIBANK.NS"
]

def load_watchlist():
    if os.path.exists(WATCHLIST_FILE):
        with open(WATCHLIST_FILE, "r") as f:
            return json.load(f)
    return DEFAULT_STOCKS.copy()

def save_watchlist(stocks):
    with open(WATCHLIST_FILE, "w") as f:
        json.dump(stocks, f)

def ask_ai(prompt: str, use_search: bool = False) -> str:
    cfg = types.GenerateContentConfig(tools=[{"google_search": {}}]) if use_search else None
    try:
        res = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=cfg,
        )
        if res and res.text:
            return res.text
    except Exception:
        pass

    if not GROQ_API_KEY:
        raise RuntimeError("Gemini quota reached and GROQ_API_KEY is missing.")

    models = ["llama-3.1-8b-instant", "openai/gpt-oss-120b", "qwen/qwen3-32b"]
    last_err = ""
    for m in models:
        try:
            r = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {GROQ_API_KEY}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": m,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.7,
                },
                timeout=30,
            )
            if r.status_code == 200:
                return r.json()["choices"][0]["message"]["content"]
            last_err = f"{m} ({r.status_code})"
        except Exception as e:
            last_err = str(e)
    raise RuntimeError(f"AI Error: {last_err}")

def get_live_gold_report() -> str:
    try:
        gold_hist = yf.Ticker("GC=F").history(period="2d")
        usd_inr_hist = yf.Ticker("INR=X").history(period="2d")
        if gold_hist.empty or usd_inr_hist.empty:
            raise ValueError("Market feed temporarily unavailable")

        oz_usd = float(gold_hist["Close"].iloc[-1])
        usd_inr = float(usd_inr_hist["Close"].iloc[-1])
        base_10g_inr = (oz_usd / 31.1034768) * usd_inr * 10
        retail_24k = round(base_10g_inr * 1.0918)
        retail_22k = round(retail_24k * 0.916)
        retail_18k = round(retail_24k * 0.750)

        return (
            "🪙 *లైవ్ ఇండియా / హైదరాబాద్ & కోదాడ స్పాట్ బంగారం ధరలు (10 గ్రాములు)*\n\n"
            f"• *24K (999 స్వచ్ఛమైనది):* ₹{retail_24k:,}\n"
            f"• *22K (916 ఆభరణాలు):* ₹{retail_22k:,}\n"
            f"• *18K బంగారం:* ₹{retail_18k:,}\n\n"
            f"📊 _అంతర్జాతీయ స్పాట్: ${oz_usd:,.2f}/oz | USD/INR: ₹{usd_inr:.2f}_"
        )
    except Exception as e:
        return f"⚠️ లైవ్ బంగారం ధర లోడ్ కాలేదు: {e}"

@bot.message_handler(commands=["gold"])
def handle_gold_cmd(message):
    bot.reply_to(message, get_live_gold_report(), parse_mode="Markdown")


# ==========================================
# FEATURE 1: డైలీ ఆటో మార్కెట్ & బంగారం అలర్ట్ (/daily_on)
# ==========================================
def get_daily_market_report() -> str:
    try:
        nifty = yf.Ticker("^NSEI").history(period="2d")
        nifty_close = float(nifty["Close"].iloc[-1])
        nifty_prev = float(nifty["Close"].iloc[-2])
        nifty_chg = ((nifty_close - nifty_prev) / nifty_prev) * 100
        nifty_line = f"📈 *Nifty 50:* {nifty_close:,.2f} ({nifty_chg:+.2f}%)\n\n"
    except Exception:
        nifty_line = "📈 *Nifty 50:* డేటా లోడ్ కాలేదు\n\n"

    gold_info = get_live_gold_report()
    return f"🌅 *మన కోదాడ గుడ్ మార్నింగ్ అప్‌డేట్*\n\n{nifty_line}{gold_info}"

scheduler = BackgroundScheduler(timezone=IST)

def send_daily_alert_job(chat_id: int):
    try:
        report = get_daily_market_report()
        bot.send_message(chat_id, report, parse_mode="Markdown")
    except Exception as e:
        print(f"Daily alert error: {e}")

@bot.message_handler(commands=["daily_on"])
def handle_daily_on(message):
    chat_id = message.chat.id
    job_id = f"daily_{chat_id}"
    if scheduler.get_job(job_id):
        scheduler.remove_job(job_id)

    scheduler.add_job(
        send_daily_alert_job,
        "cron",
        hour=9,
        minute=15,
        args=[chat_id],
        id=job_id
    )
    bot.reply_to(
        message,
        f"✅ డైలీ మార్కెట్ & కోదాడ బంగారం ధరల అలర్ట్ ఆన్ (ON) అయింది PAPPA!\n"
        f"ప్రతిరోజూ ఉదయం 9:15 గంటలకు ఈ చాట్ (ID: `{chat_id}`) కు ఆటోమేటిక్‌గా మెసేజ్ వస్తుంది.",
        parse_mode="Markdown"
    )

@bot.message_handler(commands=["daily_off"])
def handle_daily_off(message):
    job_id = f"daily_{message.chat.id}"
    if scheduler.get_job(job_id):
        scheduler.remove_job(job_id)
        bot.reply_to(message, "🛑 డైలీ అలర్ట్ ఆఫ్ (OFF) చేయబడింది.")
    else:
        bot.reply_to(message, "ℹ️ ప్రస్తుతం ఏ డైలీ అలర్ట్‌లు ఆన్‌లో లేవు.")

if DEFAULT_CHAT_ID:
    scheduler.add_job(
        send_daily_alert_job,
        "cron",
        hour=9,
        minute=15,
        args=[int(DEFAULT_CHAT_ID)],
        id=f"daily_{DEFAULT_CHAT_ID}"
    )
scheduler.start()


# ==========================================
# FEATURE 2: ఫండమెంటల్ స్టాక్ స్క్రీనర్ (/fundamental)
# ==========================================
@bot.message_handler(commands=["fundamental"])
def handle_fundamental(message):
    parts = message.text.split()
    if len(parts) < 2:
        bot.reply_to(message, "దయచేసి స్టాక్ పేరు ఇవ్వండి. ఉదాహరణకు: `/fundamental TATAMOTORS`", parse_mode="Markdown")
        return

    raw_symbol = parts[1].upper()
    symbol = raw_symbol if raw_symbol.endswith((".NS", ".BO")) else f"{raw_symbol}.NS"
    bot.reply_to(message, f"🔍 *{symbol}* ఫండమెంటల్ వివరాలు పరిశీలిస్తున్నాను...", parse_mode="Markdown")

    try:
        stock = yf.Ticker(symbol)
        info = stock.info

        name = info.get("longName", symbol)
        price = info.get("currentPrice", "N/A")
        pe = info.get("trailingPE", "N/A")
        roe = info.get("returnOnEquity", 0)
        roe_pct = f"{roe * 100:.2f}%" if roe else "N/A"
        debt_eq = info.get("debtToEquity", "N/A")
        high_52 = info.get("fiftyTwoWeekHigh", "N/A")
        low_52 = info.get("fiftyTwoWeekLow", "N/A")

        ai_prompt = (
            f"Analyze these stock fundamentals for a safe long-term Indian Zerodha investor in simple Telugu script (3 short bullet points, no complex jargon): "
            f"Company: {name}, Price: {price}, P/E: {pe}, ROE: {roe_pct}, Debt-to-Equity: {debt_eq}, 52W High: {high_52}, 52W Low: {low_52}."
        )
        ai_analysis = ask_ai(ai_prompt)

        report = (
            f"📊 *{name} ({symbol})*\n"
            f"💰 *ధర:* ₹{price} | *52W:* ₹{low_52} - ₹{high_52}\n"
            f"📈 *P/E:* {pe} | *ROE:* {roe_pct} | *Debt/Eq:* {debt_eq}\n\n"
            f"🤖 *AI విశ్లేషణ:*\n{ai_analysis}"
        )
        bot.send_message(message.chat.id, report, parse_mode="Markdown")
    except Exception as e:
        bot.send_message(message.chat.id, f"❌ {symbol} వివరాలు పొందడంలో లోపం: {e}")


# ==========================================
# FEATURE 3: ASN TOONS & సైనేజ్ AI ప్రాంప్ట్ (/prompt)
# ==========================================
@bot.message_handler(commands=["prompt"])
def handle_prompt(message):
    user_idea = message.text.replace("/prompt", "", 1).strip()
    if not user_idea:
        bot.reply_to(
            message,
            "మీరు ఏ బొమ్మ లేదా వీడియో చేయాలనుకుంటున్నారో తెలుగులో రాయండి.\n"
            "ఉదాహరణకు: `/prompt కొంటె కామయ్య పల్లెటూరి రోడ్డు మీద సైకిల్ తొక్కుతూ నవ్వడం`",
            parse_mode="Markdown"
        )
        return

    bot.reply_to(message, "🎨 హై-క్వాలిటీ AI ప్రాంప్ట్ సిద్ధం చేస్తున్నాను...")

    try:
        sys_instruction = (
            "You are an expert prompt engineer for 2D/3D Indian cartoon animation (ASN TOONS style, vibrant colors, expressive characters, 16:9 aspect ratio) "
            "and graphic design/engraving. Write headings in Telugu script, and provide TWO ready-to-copy English prompts:\n"
            "1. **ASN TOONS యానిమేషన్ ప్రాంప్ట్ (Google Flow / Leonardo AI కోసం)**\n"
            "2. **వెక్టర్ / హై-కాంట్రాస్ట్ సిల్హౌట్ ప్రాంప్ట్ (సైనేజ్ / లేజర్ ఎన్‌గ్రేవింగ్ కోసం)**\n"
            f"Keep the English prompts vivid, detailed, and directly copy-pasteable.\n\nUser Idea: {user_idea}"
        )
        reply_text = ask_ai(sys_instruction)
        bot.send_message(message.chat.id, reply_text, parse_mode="Markdown")
    except Exception as e:
        bot.send_message(message.chat.id, f"❌ ప్రాంప్ట్ తయారీలో లోపం: {e}")


# ==========================================
# UPGRADED FEATURE 4: GOOGLE FLOW PRO 1080p HD STUDIO
# (/flow = 9:16 Shorts | /flow_wide = 16:9 YouTube)
# ==========================================
async def _voice_async(text: str, out: str, voice: str = "te-IN-MohanNeural"):
    comm = edge_tts.Communicate(text, voice, rate="+5%", pitch="+2Hz")
    await comm.save(out)

def make_telugu_voice(text: str, out: str):
    asyncio.run(_voice_async(text, out))

def get_media_duration(ffmpeg_exe: str, file_path: str) -> float:
    try:
        res = subprocess.run([ffmpeg_exe, "-i", file_path], stderr=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        for line in res.stderr.splitlines():
            if "Duration:" in line:
                t_str = line.split("Duration:")[1].split(",")[0].strip()
                h, m, s = t_str.split(":")
                return float(h) * 3600 + float(m) * 60 + float(s)
    except Exception:
        pass
    return 0.0

def cleanup_session(chat_id: int):
    sess = USER_SESSIONS.pop(chat_id, None)
    if sess:
        for f in sess.get("clips", []):
            if os.path.exists(f):
                os.remove(f)
        aud = sess.get("audio")
        if aud and os.path.exists(aud):
            os.remove(aud)

@bot.message_handler(commands=["clearclips"])
def handle_clear_clips(message):
    cleanup_session(message.chat.id)
    bot.reply_to(message, "🧹 పాత వీడియో క్లిప్‌లు క్లియర్ చేయబడ్డాయి. ఇప్పుడు కొత్తగా `/flow` లేదా `/flow_wide` ప్రారంభించండి!", parse_mode="Markdown")

def start_flow_generation(message, aspect_mode: str):
    chat_id = message.chat.id
    cmd_name = "/flow_wide" if aspect_mode == "16:9" else "/flow"
    topic = message.text.replace(cmd_name, "", 1).strip()
    if not topic:
        topic = "కొంటె కామయ్య పిసినారితనం కథ"

    cleanup_session(chat_id)
    format_label = "16:9 YouTube Full HD" if aspect_mode == "16:9" else "9:16 Shorts Full HD"
    bot.reply_to(
        message,
        f"🎬 *Google Flow Pro ({format_label})* కోసం *'{topic}'* హై-క్వాలిటీ స్క్రిప్ట్, 4 సినిమాటిక్ ప్రాంప్ట్‌లు & తెలుగు వాయిస్ సిద్ధం చేస్తున్నాను...",
        parse_mode="Markdown"
    )

    try:
        prompt = (
            f"Create a 4-scene Telugu comedy moral story for ASN TOONS on: '{topic}'. "
            "Return ONLY a valid JSON object (no markdown fences) with keys: "
            "'character_sheet' (highly detailed consistent visual description in English: character age, facial features, traditional South Indian village outfit colors, hairstyle, Pixar 3D stylized look), "
            "'scenes' (array of 4 objects, each having: "
            "'telugu_voice' - 2 crisp, natural, expressive spoken Telugu sentences timed for ~7.5 seconds, "
            f"'flow_prompt' - ultra-detailed 3D Pixar-style animated video prompt for Google Flow/Veo in {aspect_mode} aspect ratio, specifying camera angle like medium shot/tracking shot, expressive character action, rich Telugu village background, warm golden sunlight, 4k photorealistic textures)."
        )
        raw = ask_ai(prompt)
        s_idx = raw.find("{")
        e_idx = raw.rfind("}") + 1
        data = json.loads(raw[s_idx:e_idx])

        char_desc = data.get("character_sheet", "")
        scenes = data.get("scenes", [])[:4]

        full_telugu_script = " ... ".join([s["telugu_voice"] for s in scenes])
        audio_path = f"flow_voice_{chat_id}.mp3"
        make_telugu_voice(full_telugu_script, audio_path)

        USER_SESSIONS[chat_id] = {
            "topic": topic,
            "audio": audio_path,
            "clips": [],
            "aspect": aspect_mode
        }

        msg_lines = [f"🎥 *GOOGLE FLOW PRO 1080p STUDIO ({format_label}): {topic}*\n"]
        for i, sc in enumerate(scenes, 1):
            msg_lines.append(f"*Scene {i} (8 sec):*")
            msg_lines.append(f"🗣️ _{sc['telugu_voice']}_")
            msg_lines.append(
                f"📋 Copy Prompt:\n`{char_desc}. {sc['flow_prompt']}, 3D Pixar animation style, 4k detailed textures, cinematic lighting, smooth camera motion, {aspect_mode} aspect ratio`\n"
            )

        msg_lines.append(
            f"👉 *తదుపరి స్టెప్:* Google Flow లో **{aspect_mode}** సెలెక్ట్ చేసి ఈ 4 క్లిప్‌లను జనరేట్ చేయండి. ఆపై వాటిని **1 నుండి 4 వరుసగా ఈ చాట్‌లో అప్‌లోడ్ చేయండి** — 4వ క్లిప్ రాగానే నేను ఆటోమేటిక్‌గా ఆడియో-వీడియో సింక్ చేసి **1080p Full HD** వీడియో పంపుతాను!"
        )
        bot.send_message(chat_id, "\n".join(msg_lines), parse_mode="Markdown")

    except Exception as e:
        bot.send_message(chat_id, f"⚠️ లోపం: {e}")

@bot.message_handler(commands=["flow"])
def handle_google_flow_shorts(message):
    start_flow_generation(message, "9:16")

@bot.message_handler(commands=["flow_wide"])
def handle_google_flow_wide(message):
    start_flow_generation(message, "16:9")

def merge_flow_clips_task(chat_id: int, topic: str, clip_paths: list, audio_path: str, aspect_mode: str):
    temp_norm = []
    raw_concat = f"concat_{chat_id}.mp4"
    out_path = f"asn_final_1080p_{chat_id}.mp4"
    list_file = f"list_{chat_id}.txt"

    # Full HD 1080p dimensions
    if aspect_mode == "16:9":
        target_w, target_h = 1920, 1080
    else:
        target_w, target_h = 1080, 1920

    try:
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()

        # Step 1: Normalize all 4 clips to Full HD 1080p 30fps High Quality H.264
        for idx, cp in enumerate(clip_paths):
            norm_p = f"norm_{chat_id}_{idx}.mp4"
            temp_norm.append(norm_p)
            cmd = [
                ffmpeg_exe, "-y", "-i", cp,
                "-vf", f"scale={target_w}:{target_h}:force_original_aspect_ratio=increase,crop={target_w}:{target_h},fps=30,format=yuv420p",
                "-c:v", "libx264", "-profile:v", "high", "-level", "4.1",
                "-preset", "veryfast", "-crf", "18", "-an", norm_p
            ]
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        with open(list_file, "w") as lf:
            for np in temp_norm:
                lf.write(f"file '{np}'\n")

        # Step 2: Concatenate all 4 HD clips
        concat_cmd = [
            ffmpeg_exe, "-y", "-f", "concat", "-safe", "0", "-i", list_file,
            "-c:v", "copy", raw_concat
        ]
        subprocess.run(concat_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        # Step 3: Auto-sync video speed to match Telugu Voiceover duration perfectly
        vid_dur = get_media_duration(ffmpeg_exe, raw_concat)
        aud_dur = get_media_duration(ffmpeg_exe, audio_path)

        if vid_dur > 0 and aud_dur > 0:
            # Slightly stretch or compress video speed so it ends exactly with the voiceover + 0.5s buffer
            target_dur = aud_dur + 0.5
            pts_factor = max(0.75, min(1.35, target_dur / vid_dur))
            merge_cmd = [
                ffmpeg_exe, "-y", "-i", raw_concat, "-i", audio_path,
                "-filter:v", f"setpts={pts_factor:.4f}*PTS",
                "-c:v", "libx264", "-profile:v", "high", "-preset", "veryfast", "-crf", "18",
                "-c:a", "aac", "-ar", "48000", "-b:a", "192k",
                "-shortest", "-movflags", "+faststart", out_path
            ]
        else:
            merge_cmd = [
                ffmpeg_exe, "-y", "-i", raw_concat, "-i", audio_path,
                "-c:v", "copy", "-c:a", "aac", "-ar", "48000", "-b:a", "192k",
                "-shortest", "-movflags", "+faststart", out_path
            ]

        subprocess.run(merge_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        with open(out_path, "rb") as vf:
            bot.send_video(
                chat_id,
                vf,
                width=target_w,
                height=target_h,
                supports_streaming=True,
                caption=f"🎬 *ASN TOONS 1080p FULL HD ({aspect_mode}):* {topic}",
                parse_mode="Markdown"
            )
    except Exception as e:
        bot.send_message(chat_id, f"⚠️ వీడియో మెర్జింగ్ లోపం: {e}")
    finally:
        for f in temp_norm + clip_paths + [list_file, raw_concat, out_path, audio_path]:
            if f and os.path.exists(f):
                os.remove(f)

@bot.message_handler(content_types=["video", "document"])
def handle_uploaded_clip(message):
    chat_id = message.chat.id

    if message.content_type == "document":
        mime = getattr(message.document, "mime_type", "") or ""
        if not mime.startswith("video/"):
            bot.reply_to(message, "దయచేసి వీడియో ఫైల్ (MP4) పంపండి పప్పా.")
            return
        file_id = message.document.file_id
    else:
        file_id = message.video.file_id

    if chat_id not in USER_SESSIONS or not os.path.exists(USER_SESSIONS[chat_id]["audio"]):
        bot.reply_to(
            message,
            "⚠️ ముందుగా **`/flow కథ పేరు`** (Shorts కోసం) లేదా **`/flow_wide కథ పేరు`** (16:9 YouTube కోసం) పంపండి పప్పా!",
            parse_mode="Markdown"
        )
        return

    sess = USER_SESSIONS[chat_id]
    clip_num = len(sess["clips"]) + 1

    try:
        file_info = bot.get_file(file_id)
        downloaded = bot.download_file(file_info.file_path)
        clip_path = f"raw_clip_{chat_id}_{clip_num}.mp4"
        with open(clip_path, "wb") as f:
            f.write(downloaded)

        sess["clips"].append(clip_path)

        if clip_num < 4:
            bot.reply_to(
                message,
                f"✅ *క్లిప్ {clip_num}/4 అందింది!* ఇంకో *{4 - clip_num}* క్లిప్(లు) పంపండి...",
                parse_mode="Markdown"
            )
        else:
            bot.reply_to(
                message,
                "🎉 *4/4 క్లిప్‌లు అందాయి!* ఇప్పుడు అన్నింటినీ కలిపి తెలుగు వాయిస్ ఓవర్‌తో **1080p Full HD** లో సింక్ చేస్తున్నాను (20-30 సెకన్లు)...",
                parse_mode="Markdown"
            )
            clips_copy = sess["clips"].copy()
            audio_copy = sess["audio"]
            topic_copy = sess["topic"]
            aspect_copy = sess.get("aspect", "9:16")
            USER_SESSIONS.pop(chat_id, None)
            threading.Thread(
                target=merge_flow_clips_task,
                args=(chat_id, topic_copy, clips_copy, audio_copy, aspect_copy),
                daemon=True
            ).start()

    except Exception as e:
        bot.reply_to(message, f"⚠️ క్లిప్ డౌన్‌లోడ్ లోపం: {e}")


# ==========================================
# WATCHLIST & GENERAL CHAT HANDLERS
# ==========================================
@bot.message_handler(commands=["watchlist"])
def handle_watchlist(message):
    bot.reply_to(message, "📊 మీ Zerodha లాంగ్-టర్మ్ సేఫ్టీ వాచ్‌లిస్ట్ లోడ్ అవుతోంది...")
    stocks = load_watchlist()
    results = []
    for sym in stocks:
        try:
            hist = yf.Ticker(sym).history(period="1y")
            if hist.empty:
                continue
            cmp = round(hist["Close"].iloc[-1], 2)
            dma200 = round(hist["Close"].tail(200).mean(), 2)
            high52 = hist["High"].max()
            disc = round(((cmp - high52) / high52) * 100, 1)
            name = sym.replace(".NS", "")
            status = "🎯 బెస్ట్ డిస్కౌంట్" if (cmp >= dma200 and disc <= -15) else (
                "✅ సేఫ్ ట్రెండ్" if cmp >= dma200 else "⚠️ 200-DMA కింద"
            )
            results.append((disc, f"• *{name}*: ₹{cmp} | 200-DMA: ₹{dma200} | {status} ({disc}%)"))
        except Exception:
            continue

    results.sort(key=lambda x: x[0])
    msg = "📋 *మీ Zerodha లాంగ్-టర్మ్ సేఫ్టీ వాచ్‌లిస్ట్*\n\n" + "\n".join([r[1] for r in results])
    bot.send_message(message.chat.id, msg, parse_mode="Markdown")

@bot.message_handler(commands=["addstock"])
def add_stock(message):
    parts = message.text.split()
    if len(parts) < 2:
        bot.reply_to(message, "ఉదాహరణ: `/addstock TATAMOTORS`", parse_mode="Markdown")
        return
    sym = parts[1].upper()
    if not sym.endswith(".NS"):
        sym += ".NS"
    stocks = load_watchlist()
    if sym not in stocks:
        stocks.append(sym)
        save_watchlist(stocks)
    bot.reply_to(message, f"✅ {sym} మీ వాచ్‌లిస్ట్‌లో చేర్చబడింది!")

@bot.message_handler(commands=["delstock"])
def del_stock(message):
    parts = message.text.split()
    if len(parts) < 2:
        return
    sym = parts[1].upper()
    if not sym.endswith(".NS"):
        sym += ".NS"
    stocks = load_watchlist()
    if sym in stocks:
        stocks.remove(sym)
        save_watchlist(stocks)
    bot.reply_to(message, f"🗑️ {sym} తీసివేయబడింది.")

@bot.message_handler(func=lambda m: True)
def handle_all(message):
    text_lower = message.text.lower()
    if any(k in text_lower for k in ["gold", "బంగారం", "bangaram", "22k", "24k"]):
        bot.reply_to(message, get_live_gold_report(), parse_mode="Markdown")
        return

    try:
        reply = ask_ai(f"Reply in helpful, polite Telugu to: {message.text}")
        bot.reply_to(message, reply)
    except Exception as e:
        bot.reply_to(message, f"సర్వర్ బిజీగా ఉంది: {e}")

@app.route(f"/{TELEGRAM_TOKEN}", methods=["POST"])
def telegram_webhook():
    json_str = request.get_data().decode("utf-8")
    update = telebot.types.Update.de_json(json_str)
    bot.process_new_updates([update])
    return "OK", 200

@app.route("/")
def health_check():
    webhook_url = f"{RENDER_URL}/{TELEGRAM_TOKEN}"
    try:
        requests.get(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/setWebhook?url={webhook_url}", timeout=10)
    except Exception:
        pass
    return "ASN TOONS & Zerodha Bot Webhook Active!", 200

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    webhook_url = f"{RENDER_URL}/{TELEGRAM_TOKEN}"
    try:
        requests.get(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/setWebhook?url={webhook_url}", timeout=10)
        print("Webhook set successfully!")
    except Exception as e:
        print(f"Webhook setup error: {e}")
    app.run(host="0.0.0.0", port=port)
