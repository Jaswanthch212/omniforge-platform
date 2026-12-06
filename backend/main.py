import uuid
import json
import re
from pathlib import Path
from datetime import datetime
from typing import Dict, Any
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, FileResponse
from pydantic import BaseModel
import httpx
from database import init_db, get_conn

init_db()
app = FastAPI(title="OmniForge AI Platform")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

FRONTEND_INDEX = Path(__file__).parent.parent / "frontend" / "index.html"

class ChatRequest(BaseModel):
    username: str
    message: str
    mode: str = "assistant"

class ClarifyRequest(BaseModel):
    prompt: str

class BuildAppRequest(BaseModel):
    username: str
    name: str
    prompt: str
    answers: Dict[str, str]

class AdminEditRequest(BaseModel):
    app_id: str
    title: str
    subtitle: str
    accent_color: str
    cta_text: str

class SuperAdminCommand(BaseModel):
    action: str
    payload: Dict[str, Any]

def get_config() -> Dict[str, str]:
    conn = get_conn()
    rows = conn.execute("SELECT key, value FROM system_config").fetchall()
    conn.close()
    return {r["key"]: r["value"] for r in rows}

async def call_llm(system_prompt: str, user_prompt: str) -> str:
    cfg = get_config()
    api_key = cfg.get("api_key", "").strip()
    model = cfg.get("active_model", "gemini-2.5-flash").strip()

    if not api_key:
        return ""

    async with httpx.AsyncClient(timeout=25.0) as client:
        try:
            # Free Gemini Developer API (works for both AIza... and AQ.Ab... Free Tier keys)
            if api_key.startswith("AIza") or api_key.startswith("AQ."):
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
                res = await client.post(url, json={
                    "systemInstruction": {"parts": [{"text": system_prompt}]},
                    "contents": [{"role": "user", "parts": [{"text": user_prompt}]}]
                })
                data = res.json()
                if "error" in data:
                    return f"Gemini API Error ({data['error'].get('code')}): {data['error'].get('message')}"
                return data["candidates"][0]["content"]["parts"][0]["text"]

            # OpenRouter / OpenAI-compatible Key
            else:
                res = await client.post(
                    "https://openrouter.ai/api/v1/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}"},
                    json={
                        "model": model,
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_prompt}
                        ]
                    }
                )
                data = res.json()
                return data["choices"][0]["message"]["content"]
        except Exception as e:
            return f"Connection Error: {str(e)}"

def extract_html(raw: str) -> str:
    match = re.search(r"```html\s*(.*?)```", raw, re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    match_generic = re.search(r"```\s*(<!DOCTYPE html>.*?)```", raw, re.DOTALL | re.IGNORECASE)
    if match_generic:
        return match_generic.group(1).strip()
    return raw.strip()

# --- Serve Frontend UI directly at http://127.0.0.1:8000/ ---
@app.get("/")
async def serve_ui():
    if FRONTEND_INDEX.exists():
        return FileResponse(FRONTEND_INDEX)
    return HTMLResponse("<h3>frontend/index.html not found</h3>", status_code=404)

# --- 1. AI Assistant ---
@app.post("/api/chat")
async def chat(req: ChatRequest):
    conn = get_conn()
    user = conn.execute("SELECT * FROM users WHERE username = ?", (req.username,)).fetchone()
    if not user or user["status"] != "active":
        conn.close()
        raise HTTPException(status_code=403, detail="User inactive or not found")

    if user["role"] != "super_admin" and user["used_today"] >= user["daily_quota"]:
        conn.close()
        raise HTTPException(status_code=429, detail="Daily free quota reached")

    conn.execute("UPDATE users SET used_today = used_today + 1 WHERE username = ?", (req.username,))
    conn.commit()
    conn.close()

    cfg = get_config()
    sys_prompt = (
        f"You are OmniForge AI ({req.mode} mode). "
        + (cfg["super_admin_directive"] if user["role"] == "super_admin" else "Help the user clearly and concisely.")
    )
    reply = await call_llm(sys_prompt, req.message)
    if not reply:
        reply = "Add your free Gemini (AIza... or AQ...) or OpenRouter API key in the Super Admin tab to activate live AI responses."
    return {"reply": reply, "role": user["role"]}

# --- 2. Smart Prompt Clarifier ---
@app.post("/api/builder/clarify")
async def clarify_prompt(req: ClarifyRequest):
    questions = [
        {"id": "theme", "question": "Visual Theme & Style", "options": ["Modern Dark", "Clean Minimal Light", "Luxury Gold & Black", "Vibrant Gradient"]},
        {"id": "auth", "question": "User Access & Admin Mode", "options": ["Public Access + Owner /admin", "Customer Login + Owner /admin"]},
        {"id": "module", "question": "Database & Workflow Module", "options": ["Appointments & Service Pricing", "E-Commerce Catalog & Orders", "Lead Capture & CRM", "SecOps / Defensive Audit Dashboard"]}
    ]
    return {"prompt": req.prompt, "questions": questions}

# --- 3. Real AI Full-Stack App Generator ---
@app.post("/api/builder/build")
async def build_app(req: BuildAppRequest):
    app_id = uuid.uuid4().hex[:8]
    admin_data = {
        "title": req.name,
        "subtitle": req.prompt,
        "accent_color": "#6366f1",
        "cta_text": "Book / Submit Now"
    }

    generator_system = """You are an elite full-stack web app generator.
Generate a COMPLETE, single-file responsive HTML + Tailwind CSS (via CDN) + Vanilla JS application.
CRITICAL RULES:
1. Include a top navbar with the app title and a subtle link to '/live/APP_ID_PLACEHOLDER/admin' labeled 'Owner /admin'.
2. Build real, interactive UI matching the user's prompt (e.g., if it's a booking app, show realistic service cards with prices, interactive service selector, customer name/phone/date form, and a 'Live Saved Entries' section below).
3. Wire all form submissions to POST JSON to '/api/app-data/APP_ID_PLACEHOLDER' with body { "record_type": "booking", "data": { ...formFields } }, and load existing entries on page load via GET '/api/app-data/APP_ID_PLACEHOLDER'.
4. Output ONLY valid HTML inside ```html ... ``` tags."""

    generator_user = (
        f"App Name: {req.name}\n"
        f"User Prompt: {req.prompt}\n"
        f"Preferences: Theme={req.answers.get('theme')}, Access={req.answers.get('auth')}, Module={req.answers.get('module')}"
    )

    ai_raw = await call_llm(generator_system, generator_user)
    if ai_raw and "<html" in ai_raw.lower():
        html_code = extract_html(ai_raw).replace("APP_ID_PLACEHOLDER", app_id)
    else:
        html_code = f"""<!DOCTYPE html>
<html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{req.name}</title><script src="https://cdn.tailwindcss.com"></script></head>
<body class="bg-slate-950 text-slate-100 min-h-screen p-6">
  <div class="max-w-3xl mx-auto space-y-6">
    <div class="flex justify-between items-center border-b border-slate-800 pb-4">
      <div>
        <h1 class="text-2xl font-bold text-indigo-400">{req.name}</h1>
        <p class="text-sm text-slate-400">{req.prompt}</p>
      </div>
      <a href="/live/{app_id}/admin" class="text-xs bg-amber-600/20 text-amber-300 border border-amber-500/30 px-3 py-1.5 rounded-lg">Owner /admin</a>
    </div>
    <div class="bg-slate-900 border border-slate-800 rounded-xl p-5 space-y-3">
      <h2 class="font-semibold">Submit New Entry / Booking</h2>
      <input id="fName" placeholder="Full Name" class="w-full bg-slate-950 border border-slate-800 rounded px-3 py-2 text-sm" />
      <input id="fDetail" placeholder="Service / Details (e.g., Consultation - ₹999)" class="w-full bg-slate-950 border border-slate-800 rounded px-3 py-2 text-sm" />
      <button onclick="submitData()" class="bg-indigo-600 hover:bg-indigo-500 px-5 py-2 rounded-lg text-sm font-medium">Save to 24/7 Database</button>
    </div>
    <div class="bg-slate-900 border border-slate-800 rounded-xl p-5">
      <h3 class="font-semibold mb-3 text-sm text-slate-300">Live Saved Database Records</h3>
      <div id="recordsList" class="space-y-2 text-xs text-slate-300">Loading...</div>
    </div>
  </div>
  <script>
    async function loadRecords() {{
      const res = await fetch('/api/app-data/{app_id}');
      const rows = await res.json();
      document.getElementById('recordsList').innerHTML = rows.length
        ? rows.map(r => `<div class="p-2.5 bg-slate-950 rounded border border-slate-800"><b>${{r.data.name || 'Entry'}}</b> — ${{r.data.detail || JSON.stringify(r.data)}} <span class="text-slate-500">(${{r.created_at}})</span></div>`).join('')
        : '<p class="text-slate-500">No records yet. Submit the form above!</p>';
    }}
    async function submitData() {{
      const name = document.getElementById('fName').value;
      const detail = document.getElementById('fDetail').value;
      if (!name) return alert('Enter a name');
      await fetch('/api/app-data/{app_id}', {{
        method: 'POST', headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify({{ record_type: 'entry', data: {{ name, detail }} }})
      }});
      document.getElementById('fName').value = '';
      document.getElementById('fDetail').value = '';
      loadRecords();
    }}
    loadRecords();
  </script>
</body></html>"""

    conn = get_conn()
    conn.execute("""
        INSERT INTO apps (id, owner, name, prompt, specs_json, html_code, admin_data_json, status, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'draft', ?)
    """, (app_id, req.username, req.name, req.prompt, json.dumps(req.answers), html_code, json.dumps(admin_data), datetime.utcnow().isoformat()))
    conn.commit()
    conn.close()

    return {"app_id": app_id, "html_code": html_code, "admin_data": admin_data}

# --- 4. Per-App Persistent Database Endpoints ---
@app.get("/api/app-data/{app_id}")
async def get_app_data(app_id: str):
    conn = get_conn()
    rows = conn.execute("SELECT id, record_type, data_json, created_at FROM app_records WHERE app_id = ? ORDER BY id DESC", (app_id,)).fetchall()
    conn.close()
    return [{"id": r["id"], "record_type": r["record_type"], "data": json.loads(r["data_json"]), "created_at": r["created_at"]} for r in rows]

@app.post("/api/app-data/{app_id}")
async def add_app_data(app_id: str, request: Request):
    body = await request.json()
    conn = get_conn()
    conn.execute(
        "INSERT INTO app_records (app_id, record_type, data_json, created_at) VALUES (?, ?, ?, ?)",
        (app_id, body.get("record_type", "entry"), json.dumps(body.get("data", body)), datetime.utcnow().strftime("%Y-%m-%d %H:%M"))
    )
    conn.commit()
    conn.close()
    return {"status": "saved"}

# --- 5. Live /admin Editor & Built-In App Admin Route ---
@app.post("/api/apps/admin-edit")
async def admin_edit(req: AdminEditRequest):
    conn = get_conn()
    row = conn.execute("SELECT * FROM apps WHERE id = ?", (req.app_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="App not found")

    html = row["html_code"].replace(row["name"], req.title)
    conn.execute(
        "UPDATE apps SET name=?, html_code=?, updated_at=? WHERE id=?",
        (req.title, html, datetime.utcnow().isoformat(), req.app_id)
    )
    conn.commit()
    conn.close()
    return {"status": "updated", "html_code": html}

@app.post("/api/apps/{app_id}/deploy")
async def deploy_app(app_id: str, request: Request):
    conn = get_conn()
    row = conn.execute("SELECT * FROM apps WHERE id = ?", (app_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="App not found")

    base_url = str(request.base_url).rstrip("/")
    live_url = f"{base_url}/live/{app_id}"
    conn.execute("UPDATE apps SET status='live', live_url=? WHERE id=?", (live_url, app_id))
    conn.commit()
    conn.close()
    return {"status": "live", "live_url": live_url}
@app.get("/live/{app_id}")
async def serve_live_app(app_id: str):
    conn = get_conn()
    row = conn.execute("SELECT html_code, status FROM apps WHERE id = ?", (app_id,)).fetchone()
    conn.close()
    if not row or row["status"] == "suspended":
        return HTMLResponse("<h2>App offline or suspended by Super Admin.</h2>", status_code=403)
    return HTMLResponse(row["html_code"])

@app.get("/live/{app_id}/admin")
async def serve_app_admin(app_id: str):
    conn = get_conn()
    row = conn.execute("SELECT * FROM apps WHERE id = ?", (app_id,)).fetchone()
    records = conn.execute("SELECT * FROM app_records WHERE app_id = ? ORDER BY id DESC", (app_id,)).fetchall()
    conn.close()
    if not row:
        return HTMLResponse("<h2>App not found</h2>", status_code=404)

    rec_items = [
        f"<div class='p-3 bg-slate-950 rounded border border-slate-800 text-xs'><b>#{r['id']}</b> ({r['created_at']}): {r['data_json']}</div>"
        for r in records
    ]
    rec_html = "".join(rec_items) if rec_items else "<p class='text-xs text-slate-500'>No customer submissions yet.</p>"

    admin_page = (
        "<!DOCTYPE html><html><head><meta charset='UTF-8'>"
        f"<title>Owner /admin — {row['name']}</title>"
        "<script src='https://cdn.tailwindcss.com'></script></head>"
        "<body class='bg-slate-950 text-slate-100 p-6'>"
        "<div class='max-w-3xl mx-auto space-y-6'>"
        "<div class='flex justify-between items-center border-b border-slate-800 pb-4'>"
        f"<h1 class='text-xl font-bold text-amber-400'>Owner /admin Dashboard — {row['name']}</h1>"
        f"<a href='/live/{app_id}' class='text-xs bg-indigo-600 px-3 py-1.5 rounded'>View Live App</a>"
        "</div>"
        "<div class='bg-slate-900 border border-slate-800 rounded-xl p-5 space-y-3'>"
        "<h2 class='font-semibold text-sm'>Instant App Title / Branding Update</h2>"
        f"<input id='newTitle' value=\"{row['name']}\" class='w-full bg-slate-950 border border-slate-800 rounded px-3 py-2 text-sm' />"
        "<button onclick='saveUpdate()' class='bg-amber-600 px-4 py-2 rounded text-sm font-medium'>Publish Live Change</button>"
        "</div>"
        "<div class='bg-slate-900 border border-slate-800 rounded-xl p-5 space-y-2'>"
        f"<h2 class='font-semibold text-sm mb-2'>Live Database Records ({len(records)})</h2>"
        f"{rec_html}"
        "</div></div>"
        "<script>"
        "async function saveUpdate() {"
        "  await fetch('/api/apps/admin-edit', {"
        "    method: 'POST', headers: {'Content-Type': 'application/json'},"
        f"    body: JSON.stringify({{ app_id: '{app_id}', title: document.getElementById('newTitle').value, subtitle: '', accent_color: '#6366f1', cta_text: '' }})"
        "  });"
        "  alert('Live app updated!');"
        "  location.reload();"
        "}"
        "</script></body></html>"
    )
    return HTMLResponse(admin_page)

# --- 6. SUPER ADMIN MASTER CONTROL CENTER ---
@app.get("/api/superadmin/overview")
async def superadmin_overview():
    conn = get_conn()
    users = [dict(r) for r in conn.execute("SELECT * FROM users").fetchall()]
    apps = [dict(r) for r in conn.execute("SELECT id, owner, name, status, live_url, updated_at FROM apps").fetchall()]
    cfg = get_config()
    conn.close()
    return {"users": users, "apps": apps, "config": cfg}

@app.post("/api/superadmin/command")
async def superadmin_command(cmd: SuperAdminCommand):
    conn = get_conn()
    if cmd.action == "set_config":
        for k, v in cmd.payload.items():
            conn.execute("INSERT OR REPLACE INTO system_config (key, value) VALUES (?, ?)", (k, str(v)))
    elif cmd.action == "add_user":
        count = conn.execute("SELECT COUNT(*) FROM users WHERE role='creator'").fetchone()[0]
        max_u = int(get_config().get("max_users", 5))
        if count >= max_u:
            conn.close()
            raise HTTPException(status_code=400, detail=f"Initial cap of {max_u} users reached.")
        conn.execute("INSERT INTO users (username, role, daily_quota) VALUES (?, 'creator', ?)",
                     (cmd.payload["username"], cmd.payload.get("daily_quota", 50)))
    elif cmd.action == "suspend_app":
        conn.execute("UPDATE apps SET status='suspended' WHERE id=?", (cmd.payload["app_id"],))
    elif cmd.action == "delete_app":
        conn.execute("DELETE FROM apps WHERE id=?", (cmd.payload["app_id"],))
    elif cmd.action == "toggle_user":
        conn.execute("UPDATE users SET status=? WHERE username=?", (cmd.payload["status"], cmd.payload["username"]))
    conn.commit()
    conn.close()
    return {"status": "executed", "action": cmd.action}

# --- END OF FILE ---