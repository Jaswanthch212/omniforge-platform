import uuid
import json
import re
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, List, Optional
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

class LoginRequest(BaseModel):
    username: str
    password: str

class ChatMessage(BaseModel):
    role: str
    text: str

class ChatRequest(BaseModel):
    username: str
    message: str
    history: List[ChatMessage] = []
    mode: str = "assistant"

class BuildAppRequest(BaseModel):
    username: str
    name: str
    app_type: str
    theme: str
    features: str
    prompt: str

class ModifyAppRequest(BaseModel):
    username: str
    app_id: str
    instruction: str

class AdminEditRequest(BaseModel):
    app_id: str
    title: str
    subtitle: str = ""
    accent_color: str = "#6366f1"
    cta_text: str = ""

class SuperAdminCommand(BaseModel):
    action: str
    payload: Dict[str, Any]

def get_config() -> Dict[str, str]:
    conn = get_conn()
    rows = conn.execute("SELECT key, value FROM system_config").fetchall()
    conn.close()
    return {r["key"]: r["value"] for r in rows}

async def call_llm(system_prompt: str, user_prompt: str, history: Optional[List[ChatMessage]] = None) -> str:
    cfg = get_config()
    api_key = cfg.get("api_key", "").strip()
    model = cfg.get("active_model", "gemini-3.5-flash-lite").strip()

    if not api_key:
        return ""

    async with httpx.AsyncClient(timeout=45.0) as client:
        try:
            if api_key.startswith("AIza") or api_key.startswith("AQ."):
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
                contents = []
                if history:
                    for h in history[-10:]:
                        role = "user" if h.role == "user" else "model"
                        contents.append({"role": role, "parts": [{"text": h.text}]})
                contents.append({"role": "user", "parts": [{"text": user_prompt}]})

                res = await client.post(url, json={
                    "systemInstruction": {"parts": [{"text": system_prompt}]},
                    "contents": contents,
                    "generationConfig": {"temperature": 0.4}
                })
                data = res.json()
                if "error" in data:
                    return f"Gemini API Error ({data['error'].get('code')}): {data['error'].get('message')}"
                return data["candidates"][0]["content"]["parts"][0]["text"]
            else:
                messages = [{"role": "system", "content": system_prompt}]
                if history:
                    for h in history[-10:]:
                        messages.append({"role": "user" if h.role == "user" else "assistant", "content": h.text})
                messages.append({"role": "user", "content": user_prompt})

                res = await client.post(
                    "https://openrouter.ai/api/v1/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}"},
                    json={"model": model, "messages": messages}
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

@app.get("/")
async def serve_ui():
    if FRONTEND_INDEX.exists():
        return FileResponse(FRONTEND_INDEX)
    return HTMLResponse("<h3>frontend/index.html not found</h3>", status_code=404)

# --- 1. Authentication ---
@app.post("/api/auth/login")
async def login(req: LoginRequest):
    conn = get_conn()
    user = conn.execute(
        "SELECT * FROM users WHERE LOWER(username) = LOWER(?)",
        (req.username.strip(),)
    ).fetchone()
    if not user or user["password"] != req.password:
        conn.close()
        raise HTTPException(status_code=401, detail="Invalid username or password")
    if user["status"] != "active":
        conn.close()
        raise HTTPException(status_code=403, detail="Account suspended by Super Admin")

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    conn.execute("UPDATE users SET last_login = ? WHERE id = ?", (now_str, user["id"]))
    conn.commit()
    conn.close()

    return {
        "username": user["username"],
        "role": user["role"],
        "daily_quota": user["daily_quota"],
        "used_today": user["used_today"]
    }

# --- 2. High-Accuracy AI Assistant with Context Memory ---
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
        "You are OmniForge AI, an expert, accurate, and structured assistant. "
        "Understand the full conversation context, give exact answers without fluff, and format code or steps cleanly. "
        + (cfg.get("super_admin_directive", "") if user["role"] == "super_admin" else "")
    )
    reply = await call_llm(sys_prompt, req.message, req.history)
    if not reply:
        reply = "Super Admin has not configured the API key yet. Please contact Super Admin."
    else:
        conn = get_conn()
        conn.execute(
            "INSERT INTO chat_logs (username, user_message, ai_reply, created_at) VALUES (?, ?, ?, ?)",
            (req.username, req.message, reply, datetime.now().strftime("%Y-%m-%d %H:%M"))
        )
        conn.commit()
        conn.close()

    return {"reply": reply, "role": user["role"]}

# --- 3. Full-Stack App Builder + Iterative Modifications ---
@app.post("/api/builder/build")
async def build_app(req: BuildAppRequest):
    app_id = uuid.uuid4().hex[:8]
    admin_data = {
        "title": req.name,
        "subtitle": req.prompt,
        "accent_color": "#6366f1",
        "cta_text": "Submit"
    }

    generator_system = """You are an elite full-stack web app generator.
Generate a COMPLETE, deeply functional, single-file HTML + Tailwind CSS (via CDN) + Vanilla JS application.
CRITICAL QUALITY & DEPTH RULES (NEVER GENERATE SHALLOW PLACEHOLDERS):
1. Include a clean top navbar with the app title and a subtle link to '/live/APP_ID_PLACEHOLDER/admin' labeled 'Owner /admin'.
2. DEPTH & COMPLETENESS: Every tab, button, syllabus topic, dashboard card, and exercise MUST work completely. Never write 'coming soon' or 2-line dummy text.
3. FOR LEARNING / COURSE / CODING APPS:
   - Include rich, multi-paragraph explanations, syntax tables, step-by-step examples, and interactive MCQ quizzes with instant score checking for EVERY topic in the sidebar.
   - ALSO wire a 'Generate Deep AI Lesson & Practice' button (or automatic fetch on topic click) to POST JSON to '/api/app-ai/APP_ID_PLACEHOLDER' with { "topic": selectedTopic, "instruction": "Give a comprehensive masterclass lesson with 3 code examples, edge cases, and 2 practice challenges." } and render `data.content` inside the lesson container!
   - If the app involves Python coding, include a working interactive Code Lab using Pyodide CDN (`https://cdn.jsdelivr.net/pyodide/v0.25.1/full/pyodide.js`) OR a rich interactive runner so users can write real Python code and click 'Run Code' to see live stdout output!
   - When calling '/api/app-ai/APP_ID_PLACEHOLDER', ALWAYS parse JSON with `const data = await res.json(); container.innerHTML = data.content;` (NEVER use `res.text()`).
4. FOR DATA / TRACKER / BUSINESS APPS:
   - Wire all form submissions to POST JSON to '/api/app-data/APP_ID_PLACEHOLDER' with { "record_type": "entry", "data": { ...fields } }, and fetch existing records on load via GET '/api/app-data/APP_ID_PLACEHOLDER'.
5. Output ONLY valid HTML inside ```html ... ``` tags."""

    generator_user = (
        f"App Name: {req.name}\n"
        f"App Category / Type: {req.app_type}\n"
        f"Visual Theme & Design Style: {req.theme}\n"
        f"Required Interactive Features: {req.features}\n"
        f"Detailed User Requirements: {req.prompt}"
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
        <span class="text-[11px] uppercase tracking-wider text-indigo-400">{req.app_type} • {req.theme}</span>
        <h1 class="text-2xl font-bold">{req.name}</h1>
        <p class="text-sm text-slate-400">{req.prompt}</p>
      </div>
      <a href="/live/{app_id}/admin" class="text-xs bg-amber-600/20 text-amber-300 border border-amber-500/30 px-3 py-1.5 rounded-lg">Owner /admin</a>
    </div>
    <div class="bg-slate-900 border border-slate-800 rounded-xl p-5 space-y-3">
      <h2 class="font-semibold">Add New Entry</h2>
      <input id="fName" placeholder="Title / Name" class="w-full bg-slate-950 border border-slate-800 rounded px-3 py-2 text-sm" />
      <input id="fDetail" placeholder="Details / Value" class="w-full bg-slate-950 border border-slate-800 rounded px-3 py-2 text-sm" />
      <button onclick="submitData()" class="bg-indigo-600 hover:bg-indigo-500 px-5 py-2 rounded-lg text-sm font-medium">Save Record</button>
    </div>
    <div class="bg-slate-900 border border-slate-800 rounded-xl p-5">
      <h3 class="font-semibold mb-3 text-sm text-slate-300">Saved Database Records</h3>
      <div id="recordsList" class="space-y-2 text-xs text-slate-300">Loading...</div>
    </div>
  </div>
  <script>
    async function loadRecords() {{
      const res = await fetch('/api/app-data/{app_id}');
      const rows = await res.json();
      document.getElementById('recordsList').innerHTML = rows.length
        ? rows.map(r => `<div class="p-2.5 bg-slate-950 rounded border border-slate-800"><b>${{r.data.name || 'Entry'}}</b> — ${{r.data.detail || JSON.stringify(r.data)}} <span class="text-slate-500">(${{r.created_at}})</span></div>`).join('')
        : '<p class="text-slate-500">No records yet.</p>';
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

    specs = json.dumps({"app_type": req.app_type, "theme": req.theme, "features": req.features})
    conn = get_conn()
    conn.execute("""
        INSERT INTO apps (id, owner, name, prompt, specs_json, html_code, admin_data_json, status, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'draft', ?)
    """, (app_id, req.username, req.name, req.prompt, specs, html_code, json.dumps(admin_data), datetime.now().strftime("%Y-%m-%d %H:%M")))
    conn.commit()
    conn.close()

    return {"app_id": app_id, "name": req.name, "html_code": html_code}

@app.post("/api/builder/modify")
async def modify_app(req: ModifyAppRequest):
    conn = get_conn()
    user = conn.execute("SELECT * FROM users WHERE username = ?", (req.username,)).fetchone()
    row = conn.execute("SELECT * FROM apps WHERE id = ?", (req.app_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="App not found")
    if not user or (user["role"] != "super_admin" and row["owner"] != req.username):
        conn.close()
        raise HTTPException(status_code=403, detail="Not authorized to modify this app")
    conn.close()

    mod_system = """You are an expert full-stack web developer modifying an existing single-file HTML/Tailwind/JS web app.
Apply ONLY the requested changes cleanly while preserving all existing working features, database endpoints ('/api/app-data/APP_ID'), and '/live/APP_ID/admin' links.
Output the COMPLETE updated HTML inside ```html ... ``` tags."""

    mod_user = (
        f"App ID: {req.app_id}\n"
        f"Requested Changes / Modifications:\n{req.instruction}\n\n"
        f"Current HTML Code:\n```html\n{row['html_code']}\n```"
    )

    ai_raw = await call_llm(mod_system, mod_user)
    if not ai_raw or "<html" not in ai_raw.lower():
        raise HTTPException(status_code=500, detail=ai_raw or "AI failed to generate modified code.")

    updated_html = extract_html(ai_raw)
    conn = get_conn()
    conn.execute(
        "UPDATE apps SET html_code = ?, updated_at = ? WHERE id = ?",
        (updated_html, datetime.now().strftime("%Y-%m-%d %H:%M"), req.app_id)
    )
    conn.commit()
    conn.close()

    return {"app_id": req.app_id, "html_code": updated_html, "status": "modified"}

@app.get("/api/apps/list")
async def list_apps(username: str):
    conn = get_conn()
    user = conn.execute("SELECT role FROM users WHERE username = ?", (username,)).fetchone()
    if not user:
        conn.close()
        raise HTTPException(status_code=404, detail="User not found")

    if user["role"] == "super_admin":
        rows = conn.execute("SELECT id, owner, name, prompt, specs_json, status, live_url, updated_at FROM apps ORDER BY updated_at DESC").fetchall()
    else:
        rows = conn.execute("SELECT id, owner, name, prompt, specs_json, status, live_url, updated_at FROM apps WHERE owner = ? ORDER BY updated_at DESC", (username,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]

@app.get("/api/apps/{app_id}/code")
async def get_app_code(app_id: str, username: str):
    conn = get_conn()
    user = conn.execute("SELECT role FROM users WHERE username = ?", (username,)).fetchone()
    row = conn.execute("SELECT * FROM apps WHERE id = ?", (app_id,)).fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="App not found")
    if not user or (user["role"] != "super_admin" and row["owner"] != username):
        raise HTTPException(status_code=403, detail="Access denied")
    return dict(row)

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
        (app_id, body.get("record_type", "entry"), json.dumps(body.get("data", body)), datetime.now().strftime("%Y-%m-%d %H:%M"))
    )
    conn.commit()
    conn.close()
    return {"status": "saved"}
@app.post("/api/app-ai/{app_id}")
async def app_embedded_ai(app_id: str, request: Request):
    body = await request.json()
    topic = body.get("topic") or body.get("prompt") or body.get("query") or "Current Lesson"
    instruction = body.get("instruction", "Explain in detail with practical code examples and a quick exercise.")
    conn = get_conn()
    row = conn.execute("SELECT name, prompt FROM apps WHERE id = ?", (app_id,)).fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="App not found")

    sys_p = (
        f"You are the built-in AI tutor inside '{row['name']}' ({row['prompt']}). "
        f"Provide a deep, specific, practical masterclass specifically on the topic: '{topic}'. "
        "CRITICAL FORMATTING RULES: "
        "1. Output ONLY clean HTML tags (<h3>, <p>, <pre><code>, <ul><li>, <strong>). "
        "2. NEVER wrap output in ```html fences, NEVER output JSON, and NEVER output literal '\\n' text. "
        "3. Tailor every code example directly to the specific topic requested—never give generic boilerplate."
    )
    reply = await call_llm(sys_p, f"Topic: {topic}\nTask: {instruction}")
    if not reply:
        reply = "<p class='text-amber-300'>Super Admin API key is not configured yet. Please add your Gemini API key in the Super Admin tab.</p>"
    else:
        reply = re.sub(r"^```html\s*|```$", "", reply.strip(), flags=re.IGNORECASE).replace("\\n", "\n")

    return {"content": reply}
# --- 5. Live App & App Admin Routes ---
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
        (req.title, html, datetime.now().strftime("%Y-%m-%d %H:%M"), req.app_id)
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
    if "up.railway.app" in base_url and base_url.startswith("http://"):
        base_url = base_url.replace("http://", "https://", 1)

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
        f"    body: JSON.stringify({{ app_id: '{app_id}', title: document.getElementById('newTitle').value }})"
        "  });"
        "  alert('Live app updated!');"
        "  location.reload();"
        "}"
        "</script></body></html>"
    )
    return HTMLResponse(admin_page)

# --- 6. SUPER ADMIN MASTER CONTROL CENTER ---
@app.get("/api/superadmin/overview")
async def superadmin_overview(username: str):
    conn = get_conn()
    caller = conn.execute("SELECT role FROM users WHERE username = ?", (username,)).fetchone()
    if not caller or caller["role"] != "super_admin":
        conn.close()
        raise HTTPException(status_code=403, detail="Super Admin privileges required")

    users = [dict(r) for r in conn.execute("SELECT id, username, password, role, status, daily_quota, used_today, last_login FROM users").fetchall()]
    apps = [dict(r) for r in conn.execute("SELECT id, owner, name, prompt, specs_json, status, live_url, updated_at FROM apps ORDER BY updated_at DESC").fetchall()]
    logs = [dict(r) for r in conn.execute("SELECT id, username, user_message, ai_reply, created_at FROM chat_logs ORDER BY id DESC LIMIT 40").fetchall()]
    cfg = get_config()
    conn.close()
    return {"users": users, "apps": apps, "logs": logs, "config": cfg}

@app.post("/api/superadmin/command")
async def superadmin_command(cmd: SuperAdminCommand):
    conn = get_conn()
    caller = conn.execute("SELECT role FROM users WHERE username = ?", (cmd.payload.get("admin_username", ""),)).fetchone()
    if not caller or caller["role"] != "super_admin":
        conn.close()
        raise HTTPException(status_code=403, detail="Super Admin privileges required")

    if cmd.action == "set_config":
        for k, v in cmd.payload.items():
            if k != "admin_username":
                conn.execute("INSERT OR REPLACE INTO system_config (key, value) VALUES (?, ?)", (k, str(v)))
    elif cmd.action == "add_user":
        count = conn.execute("SELECT COUNT(*) FROM users WHERE role='creator'").fetchone()[0]
        max_u = int(get_config().get("max_users", 5))
        if count >= max_u:
            conn.close()
            raise HTTPException(status_code=400, detail=f"Cap of {max_u} users reached.")
        conn.execute(
            "INSERT INTO users (username, password, role, daily_quota) VALUES (?, ?, 'creator', ?)",
            (cmd.payload["username"].strip(), cmd.payload["password"].strip(), int(cmd.payload.get("daily_quota", 50)))
        )
    elif cmd.action == "reset_password":
        conn.execute(
            "UPDATE users SET password = ? WHERE username = ?",
            (cmd.payload["new_password"].strip(), cmd.payload["username"])
        )
    elif cmd.action == "delete_user":
        if cmd.payload["username"] != "admin":
            conn.execute("DELETE FROM users WHERE username = ?", (cmd.payload["username"],))
    elif cmd.action == "toggle_user":
        conn.execute("UPDATE users SET status=? WHERE username=?", (cmd.payload["status"], cmd.payload["username"]))
    elif cmd.action == "suspend_app":
        conn.execute("UPDATE apps SET status='suspended' WHERE id=?", (cmd.payload["app_id"],))
    elif cmd.action == "delete_app":
        conn.execute("DELETE FROM apps WHERE id=?", (cmd.payload["app_id"],))
    conn.commit()
    conn.close()
    return {"status": "executed", "action": cmd.action}