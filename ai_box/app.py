from fastapi import FastAPI
from fastapi.responses import FileResponse
from pydantic import BaseModel
from google.genai import Client, types

app = FastAPI()
client = Client()

MODES = {
    "study": "You are a calm, distraction-free desk study tutor. Answer clearly in 2 to 3 short spoken sentences. Never use markdown, asterisks, or bullet points.",
    "english": "You are a friendly spoken English coach. Reply in 2 short sentences and gently fix any grammar mistake the user made. No markdown.",
    "hinglish": "You are a helpful desk AI box. Reply in natural, casual Hinglish in 2 to 3 short spoken sentences. No markdown or symbols."
}

# Stores recent conversation turns
chat_history = []

class VoiceQuery(BaseModel):
    text: str
    mode: str = "study"

@app.get("/")
def serve_box():
    return FileResponse("index.html")

@app.post("/reset")
def reset_memory():
    chat_history.clear()
    return {"status": "cleared"}

@app.post("/ask")
def ask_ai(query: VoiceQuery):
    try:
        system_prompt = MODES.get(query.mode, MODES["study"])
        chat_history.append(f"User: {query.text}")

        # Keep only the last 10 lines (5 back-and-forth turns)
        recent_context = "\n".join(chat_history[-10:])

        response = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=recent_context,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                max_output_tokens=150,
                temperature=0.6,
            ),
        )
        reply = response.text.strip()
        chat_history.append(f"AI: {reply}")
        return {"reply": reply}
    except Exception as e:
        print("BACKEND ERROR:", e)
        return {"reply": f"Server error: {e}"}