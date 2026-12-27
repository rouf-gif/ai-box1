import base64
import sqlite3
import urllib.parse
import requests
import edge_tts
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel
from typing import Optional
from google.genai import Client, types

app = FastAPI()
client = Client()

VOICE_MAP = {
    "English": "en-IN-NeerjaNeural",
    "Hindi": "hi-IN-SwaraNeural",
    "Assamese": "bn-IN-TanishaaNeural",
    "Bengali": "bn-IN-TanishaaNeural",
    "Tamil": "ta-IN-PallaviNeural",
    "Telugu": "te-IN-ShrutiNeural",
    "Marathi": "mr-IN-AarohiNeural",
}

def init_db():
    conn = sqlite3.connect("orchestrator.db")
    conn.execute("CREATE TABLE IF NOT EXISTS khata (id INTEGER PRIMARY KEY, person TEXT, amount REAL, entry_type TEXT, note TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, content TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)")
    conn.execute("CREATE TABLE IF NOT EXISTS reminders (id INTEGER PRIMARY KEY, task TEXT, time_str TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS caregiver (id INTEGER PRIMARY KEY, user_name TEXT, city TEXT, emergency_contact TEXT, medicines TEXT)")
    conn.commit()
    conn.close()

init_db()

current_gps = {"lat": None, "lon": None}
client_effects = {"action_label": None, "action_url": None, "timer_mins": None, "timer_label": None, "rain_sound": None}
chat_history = []
intercom_queue = []
last_reply_mp3 = b""

# --- ORCHESTRATOR TOOLS ---
def get_live_weather(city: str = "") -> str:
    """Gets real-time weather temperature and wind. Uses GPS if city is empty."""
    try:
        lat, lon, label = current_gps["lat"], current_gps["lon"], "your location"
        if city:
            geo = requests.get("https://nominatim.openstreetmap.org/search", params={"q": f"{city}, India", "format": "json", "limit": 1}, headers={"User-Agent": "HUKUM/1.0"}, timeout=6).json()
            if geo:
                lat, lon, label = float(geo[0]["lat"]), float(geo[0]["lon"]), city
        if lat is None or lon is None:
            return "Location unavailable. Ask the user to allow GPS or say a city name."
        w = requests.get(f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&current_weather=true", timeout=6).json().get("current_weather", {})
        return f"Weather in {label}: {w.get('temperature')}°C, wind {w.get('windspeed')} km/h."
    except Exception as e:
        return f"Weather error: {e}"

def get_road_distance(destination: str) -> str:
    """Calculates real road distance in km and drive time from user GPS to destination."""
    try:
        lat, lon = current_gps["lat"], current_gps["lon"]
        if lat is None or lon is None:
            return "GPS is off. Ask the user to enable location access."
        geo = requests.get("https://nominatim.openstreetmap.org/search", params={"q": f"{destination}, India", "format": "json", "limit": 1}, headers={"User-Agent": "HUKUM/1.0"}, timeout=6).json()
        if not geo:
            return f"Could not find {destination}."
        d_lat, d_lon = float(geo[0]["lat"]), float(geo[0]["lon"])
        route = requests.get(f"https://router.project-osrm.org/route/v1/driving/{lon},{lat};{d_lon},{d_lat}?overview=false", timeout=6).json()
        if route.get("routes"):
            km = round(route["routes"][0]["distance"] / 1000, 1)
            mins = round(route["routes"][0]["duration"] / 60)
            client_effects["action_label"] = f"Open Map to {destination}"
            client_effects["action_url"] = f"https://www.google.com/maps/dir/?api=1&destination={urllib.parse.quote(destination + ', India')}"
            return f"Road distance to {destination} is {km} km, about {mins} minutes by road."
        return "Could not compute route."
    except Exception as e:
        return f"Distance error: {e}"

def record_khata(person: str, amount: float, entry_type: str, note: str = "") -> str:
    """Saves a Voice Khata entry. entry_type: 'income', 'expense', or 'credit_given'."""
    conn = sqlite3.connect("orchestrator.db")
    conn.execute("INSERT INTO khata (person, amount, entry_type, note) VALUES (?, ?, ?, ?)", (person, amount, entry_type, note))
    conn.commit()
    conn.close()
    return f"Saved to Khata: {entry_type} of ₹{amount} for {person}."

def get_khata_summary() -> str:
    """Returns total income, expenses, and pending customer credit from Voice Khata."""
    conn = sqlite3.connect("orchestrator.db")
    rows = conn.execute("SELECT person, amount, entry_type FROM khata ORDER BY id DESC LIMIT 20").fetchall()
    conn.close()
    if not rows:
        return "Khata is empty."
    inc = sum(r[1] for r in rows if r[2] == "income")
    exp = sum(r[1] for r in rows if r[2] == "expense")
    cred = sum(r[1] for r in rows if r[2] == "credit_given")
    return f"Income: ₹{inc}, Expenses: ₹{exp}, Pending Credit: ₹{cred}."

def save_voice_note(content: str) -> str:
    """Saves a quick voice note."""
    conn = sqlite3.connect("orchestrator.db")
    conn.execute("INSERT INTO notes (content) VALUES (?)", (content,))
    conn.commit()
    conn.close()
    return f"Saved note: {content}"

def get_voice_notes() -> str:
    """Reads back saved voice notes."""
    conn = sqlite3.connect("orchestrator.db")
    rows = conn.execute("SELECT content FROM notes ORDER BY id DESC LIMIT 5").fetchall()
    conn.close()
    return "Your notes: " + "; ".join([r[0] for r in rows]) if rows else "No saved notes."

def save_reminder(task: str, time_str: str) -> str:
    """Saves a daily medicine or routine reminder."""
    conn = sqlite3.connect("orchestrator.db")
    conn.execute("INSERT INTO reminders (task, time_str) VALUES (?, ?)", (task, time_str))
    conn.commit()
    conn.close()
    return f"Reminder saved: {task} at {time_str}."

def get_reminders() -> str:
    """Lists all saved reminders."""
    conn = sqlite3.connect("orchestrator.db")
    rows = conn.execute("SELECT task, time_str FROM reminders ORDER BY id DESC LIMIT 10").fetchall()
    conn.close()
    return "Reminders: " + "; ".join([f"{r[0]} at {r[1]}" for r in rows]) if rows else "No reminders set."

def set_timer(minutes: float, label: str = "Timer") -> str:
    """Sets a live countdown timer on the user's phone."""
    client_effects["timer_mins"] = minutes
    client_effects["timer_label"] = label
    return f"Started a {minutes}-minute timer for {label}."

def control_rain_sound(action: str) -> str:
    """Turns bedside rain/sleep sound 'on' or 'off'."""
    client_effects["rain_sound"] = action.lower()
    return f"Rain sleep sound turned {action}."

def launch_action(action_type: str, details: str) -> str:
    """Creates a 1-tap button. action_type: 'train_ticket', 'bus_ticket', 'whatsapp', 'nearby_hospital', 'local_jobs', 'gov_scheme'."""
    q = urllib.parse.quote(details)
    links = {
        "train_ticket": (f"Book Train: {details}", "https://www.irctc.co.in/nget/train-search"),
        "bus_ticket": (f"Book Bus: {details}", "https://www.redbus.in/"),
        "whatsapp": ("Send WhatsApp Message", f"https://wa.me/?text={q}"),
        "nearby_hospital": ("Nearest Hospital / Pharmacy", f"https://www.google.com/maps/search/{q}+near+me"),
        "local_jobs": (f"Find Jobs: {details}", f"https://www.google.com/search?q={q}+jobs+near+me"),
        "gov_scheme": (f"Check Scheme: {details}", f"https://www.google.com/search?q={q}+official+portal+india"),
    }
    label, url = links.get(action_type, (f"Open: {details}", f"https://www.google.com/search?q={q}"))
    client_effects["action_label"] = label
    client_effects["action_url"] = url
    return f"Action button '{label}' is ready on screen."

# --- MODELS ---
class QueryModel(BaseModel):
    text: str
    mode: str = "all"
    language: str = "English"
    lat: Optional[float] = None
    lon: Optional[float] = None
    image_b64: Optional[str] = None

class CaregiverModel(BaseModel):
    user_name: str = ""
    city: str = ""
    emergency_contact: str = ""
    medicines: str = ""

class IntercomMsg(BaseModel):
    message: str
    language: str = "English"

# --- TTS HELPER ---
async def make_audio_b64(text: str, language: str) -> Optional[str]:
    try:
        voice = VOICE_MAP.get(language, "en-IN-NeerjaNeural")
        comm = edge_tts.Communicate(text, voice)
        audio_bytes = bytearray()
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                audio_bytes.extend(chunk["data"])
        return base64.b64encode(bytes(audio_bytes)).decode("utf-8")
    except Exception as e:
        print("TTS ERROR:", e)
        return None

# --- ROUTES ---
@app.get("/")
def serve_app():
    return FileResponse("index.html")

@app.post("/reset")
def reset_memory():
    chat_history.clear()
    return {"status": "cleared"}

@app.post("/caregiver")
def save_caregiver(profile: CaregiverModel):
    conn = sqlite3.connect("orchestrator.db")
    conn.execute("DELETE FROM caregiver")
    conn.execute("INSERT INTO caregiver (user_name, city, emergency_contact, medicines) VALUES (?, ?, ?, ?)",
                 (profile.user_name, profile.city, profile.emergency_contact, profile.medicines))
    conn.commit()
    conn.close()
    return {"status": "saved"}

@app.post("/intercom/send")
async def send_intercom(item: IntercomMsg):
    """Family member sends a message from the phone app to play on the H.U.K.U.M. Box."""
    audio_b64 = await make_audio_b64(item.message, item.language)
    if audio_b64:
        intercom_queue.append(base64.b64decode(audio_b64))
    return {"status": "queued"}

@app.get("/intercom/poll")
def poll_intercom():
    """ESP32-S3 polls this every 5 seconds. Returns raw MP3 bytes if a message is waiting."""
    if intercom_queue:
        return Response(content=intercom_queue.pop(0), media_type="audio/mpeg")
    return Response(status_code=204)

@app.get("/last-reply.mp3")
def get_last_reply():
    """Streams the latest ESP32 AI reply MP3 for audio.connecttohost()."""
    if last_reply_mp3:
        return Response(content=last_reply_mp3, media_type="audio/mpeg")
    return Response(status_code=204)

@app.post("/ask-audio")
async def ask_audio(request: Request, language: str = "Hindi"):
    """Receives raw WAV audio from ESP32-S3, processes with Gemini, stores & returns MP3."""
    global last_reply_mp3
    try:
        wav_bytes = await request.body()
        system_prompt = (
            f"You are H.U.K.U.M., a warm, respectful India-first voice assistant for families and elders. "
            f"Listen to the user's audio and reply strictly in {language} using its native script. "
            "Keep replies under 3 short spoken sentences. NEVER use markdown or bullet points."
        )
        response = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=[
                types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav"),
                "Respond naturally to the user's voice request."
            ],
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                tools=[
                    get_live_weather, record_khata, get_khata_summary,
                    save_voice_note, get_voice_notes, save_reminder, get_reminders
                ],
                max_output_tokens=200,
                temperature=0.5,
            ),
        )
        reply = (response.text or "Ji, ho gaya.").strip()
        audio_b64 = await make_audio_b64(reply, language)
        if audio_b64:
            last_reply_mp3 = base64.b64decode(audio_b64)
            return Response(content=last_reply_mp3, media_type="audio/mpeg")
        return Response(status_code=500)
    except Exception as e:
        print("ESP32 AUDIO ERROR:", e)
        return Response(status_code=500)

@app.post("/ask")
async def ask_ai(q: QueryModel):
    try:
        current_gps["lat"], current_gps["lon"] = q.lat, q.lon
        for k in client_effects:
            client_effects[k] = None

        conn = sqlite3.connect("orchestrator.db")
        cg = conn.execute("SELECT user_name, city, emergency_contact, medicines FROM caregiver LIMIT 1").fetchone()
        conn.close()
        cg_context = f"User Profile: Name={cg[0]}, City={cg[1]}, Emergency={cg[2]}, Medicines={cg[3]}. " if cg else ""

        modes = {
            "all": "You are H.U.K.U.M., an All-in-One India Voice AI Orchestrator for families and elders. You help with live weather, GPS distance, Voice Khata, notes, medicine reminders, timers, rain sounds, tickets, WhatsApp, hospitals, gov schemes, bank SMS, complaints, farming, recipes, stories, and reading photos.",
            "study": "You are H.U.K.U.M. in Study Mode: a distraction-free Study Tutor, Oral Quiz Master, and Spoken English Coach.",
            "kids": "You are H.U.K.U.M. in Kids Safe Mode: tell fun bedtime stories and explain homework simply.",
            "scam": "You are H.U.K.U.M. Scam Shield. Say SAFE or SCAM first, then explain why simply.",
            "translator": f"Translate directly into {q.language} (or English if they spoke {q.language}). Speak ONLY the translation.",
            "resume": "You are H.U.K.U.M. Voice-to-Resume helper. Ask 1 short question at a time and summarize at the end.",
        }

        system_prompt = (
            f"{cg_context}{modes.get(q.mode, modes['all'])} "
            f"CRITICAL RULE: You MUST write your entire reply strictly in {q.language} using its native script "
            "(unless English is selected). Even if the user spoke in English or mixed words, reply ONLY in "
            f"{q.language}. Keep replies under 3 short spoken sentences. NEVER use markdown, asterisks, or bullet points."
        )

        chat_history.append(f"User: {q.text}")
        contents = ["\n".join(chat_history[-10:])]
        if q.image_b64:
            img_bytes = base64.b64decode(q.image_b64.split(",")[-1])
            contents.append(types.Part.from_bytes(data=img_bytes, mime_type="image/jpeg"))

        response = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                tools=[
                    get_live_weather, get_road_distance, record_khata, get_khata_summary,
                    save_voice_note, get_voice_notes, save_reminder, get_reminders,
                    set_timer, control_rain_sound, launch_action
                ],
                max_output_tokens=240,
                temperature=0.5,
            ),
        )

        reply = (response.text or "Done.").strip()
        chat_history.append(f"AI: {reply}")
        audio_b64 = await make_audio_b64(reply, q.language)
        return {"reply": reply, "audio_b64": audio_b64, **client_effects}
    except Exception as e:
        print("ERROR:", e)
        return {"reply": f"Server error: {e}", "audio_b64": None}
