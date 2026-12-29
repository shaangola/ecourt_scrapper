from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import httpx
import re

app = FastAPI(title="NyaySetu Court API")

# Replace with your actual Google AI Studio / deployed portal origin
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "https://nyay-setu-23pp.vercel.app",
        "*"  # Tighten to your exact domain once live
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

CNR_PATTERN = re.compile(r"^[A-Z0-9]{16}$")

class CaptchaSolveRequest(BaseModel):
    cnr: str
    captcha_text: str
    session_cookies: dict
    
@app.get("/")
def root():
    return {"service": "NyaySetu Court API", "health": "/api/health"}

@app.get("/api/health")
def health():
    return {"status": "ok"}

@app.get("/api/case/{cnr}/init")
async def init_case_lookup(cnr: str):
    """
    1. Normalize CNR (strip hyphens/spaces).
    2. Check your Neon/Supabase cache first.
    3. On cache miss, fetch a fresh eCourts session cookie + CAPTCHA image
       and return them to the React portal so the user solves it once.
    """
    clean_cnr = re.sub(r"[^A-Za-z0-9]", "", cnr).upper()
    if not CNR_PATTERN.match(clean_cnr):
        raise HTTPException(status_code=400, detail="CNR must be 16 alphanumeric characters.")

    # TODO: Query Neon/Supabase table `case_cache` here first.
    # If found and updated today, return {"cached": True, "data": ...}

    return {
        "cached": False,
        "cnr": clean_cnr,
        "captcha_image_base64": None,  # Populate from eCourts captcha endpoint
        "session_cookies": {},         # Forward cookies from httpx.AsyncClient
    }

@app.post("/api/case/verify")
async def verify_case_lookup(payload: CaptchaSolveRequest):
    """
    Submits the user-solved CAPTCHA + session cookies to eCourts,
    parses the HTML into JSON, saves it to Neon/Supabase, and returns it.
    """
    clean_cnr = re.sub(r"[^A-Za-z0-9]", "", payload.cnr).upper()
    if not CNR_PATTERN.match(clean_cnr):
        raise HTTPException(status_code=400, detail="Invalid CNR format.")

    # TODO: POST to eCourts with payload.session_cookies and payload.captcha_text
    # Parse with BeautifulSoup, upsert into `case_cache`, and return JSON.
    return {
        "cnr": clean_cnr,
        "status": "parsed",
        "next_hearing_date": None,
        "court_name": None,
        "parties": None,
    }

@app.get("/api/causelist")
async def get_cause_list(court_code: str, date: str):
    """
    Always serve cause lists from your Neon/Supabase table (pre-fetched
    off-peak via your self-hosted n8n cron workflow or GitHub Actions).
    """
    return {
        "court_code": court_code,
        "date": date,
        "items": []
    }