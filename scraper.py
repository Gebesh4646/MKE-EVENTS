import base64
import hashlib
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from typing import List, Optional
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

GEMINI_API_KEY = os.environ["GEMINI_API_KEY"].strip()
SUPABASE_URL = "https://brpbrmnxkmovobymlsms.supabase.co"
SUPABASE_SECRET_KEY = os.environ["SUPABASE_SECRET_KEY"].strip()

TZ = ZoneInfo("America/Chicago")
NOW_MKE = datetime.now(TZ)
TODAY_ISO = NOW_MKE.strftime("%Y-%m-%d")
CUTOFF_ISO = (NOW_MKE - timedelta(days=2)).strftime("%Y-%m-%d")

MAX_ENRICH_PER_RUN = 100
SOCIAL = ("facebook.com", "fb.me", "instagram.com")
BAD_ADDRESSES = ("648 n plankinton", "648 n. plankinton")
UA = {"User-Agent": "MKE-Events-Discovery/1.0 (local-milwaukee-calendar)"}

client = genai.Client(api_key=GEMINI_API_KEY)

GENRES = [
    "Rock & Indie", "Hip-Hop & R&B", "Electronic & DJ",
    "Jazz & Blues", "Folk & Country", "Metal & Punk",
    "Classical & Acoustic", "Other",
]

SOURCES = [
    ("Milwaukee Art Museum", 1, "https://mam.org/events/"),
    ("Cactus Club", 1, "https://www.cactusclubmilwaukee.com/events/"),
    ("Milwaukee Public Market Classes", 1, "https://milwaukeepublicmarket.org/class/cooking-classes"),
    ("The Cooperage", 1, "https://www.cooperagemke.com/upcoming-events"),
    ("X-Ray Arcade", 1, "https://xrayarcade.com/calendar"),
    ("Discovery World", 1, "https://discoveryworld.org/calendar-of-events/list/"),
    ("Urban Ecology Center", 1, "https://urbanecologycenter.org/calendar"),
    ("Linneman's Riverwest Inn", 1, "https://linnemans.com/events/"),
    ("I Heart Indie Markets", 1, "https://www.iheartindiemarkets.com/milwaukee"),
    ("Milwaukee County Parks", 1, "https://county.milwaukee.gov/EN/Parks/Experience/Events-Calendar"),
    ("Milwaukee Sports & Social", 1, "https://milwaukeesportsandsocial.com/collections/available-leagues-in-milwaukee-wi"),
    ("Wisconsin Bike Fed", 1, "https://wisconsinbikefed.org/events/"),
    ("Soul Roll MKE Bike Calendar", 1, "https://sites.google.com/nwscdc.org/2026-soul-roll-mke-calendar/home"),
    ("Badgerland Striders", 1, "https://www.ticketsignup.io/MemberOrg/BadgerlandStriders"),
    ("Wisconsin Go Hiking Club", 2, "https://www.meetup.com/wisconsin-go-hiking-club/"),
    ("Historic Milwaukee Walking Tours", 1, "https://historicmilwaukee.org/tours/walking-tours/"),
    ("Waukesha Skateland", 1, "https://waukesha.skate-land.com/"),
    ("AllEvents MKE Health & Wellness", 2, "https://allevents.in/milwaukee/health-wellness"),
    ("Urban Milwaukee", 2, "https://urbanmilwaukee.com/events/list/"),
    ("Historic Third Ward", 2, "https://www.historicthirdward.org/happenings"),
    ("Visit Milwaukee (Free Events)", 2, "https://www.visitmilwaukee.org/events/free-events/"),
    ("Discover Milwaukee", 2, "https://www.discovermilwaukee.com/play/major-events-calendar/"),
]

MPL_BRANCH_ADDRESSES = {
    "atkinson": "1960 W Atkinson Ave, Milwaukee, WI 53209",
    "bay view": "2566 S Kinnickinnic Ave, Milwaukee, WI 53207",
    "capitol": "3969 N 74th St, Milwaukee, WI 53216",
    "center street": "2727 W Fond du Lac Ave, Milwaukee, WI 53210",
    "central": "814 W Wisconsin Ave, Milwaukee, WI 53233",
    "east branch": "2320 N Cramer St, Milwaukee, WI 53211",
    "east library": "2320 N Cramer St, Milwaukee, WI 53211",
    "good hope": "7715 W Good Hope Rd, Milwaukee, WI 53223",
    "martin luther king": "2901 N Martin Luther King Jr Dr, Milwaukee, WI 53212",
    "mlk": "2901 N Martin Luther King Jr Dr, Milwaukee, WI 53212",
    "mitchell street": "906 W Historic Mitchell St, Milwaukee, WI 53204",
    "tippecanoe": "3912 S Howell Ave, Milwaukee, WI 53207",
    "villard square": "5190 N 35th St, Milwaukee, WI 53209",
    "washington park": "2121 N Sherman Blvd, Milwaukee, WI 53208",
    "zablocki": "3501 W Oklahoma Ave, Milwaukee, WI 53215",
}


class EventItem(BaseModel):
    title: str = Field(description="Short name of the event, show, class, walk, ride, skate, or workshop")
    date_text: str = Field(description="Date and time as listed")
    event_date: Optional[str] = Field(default=None, description="Start date in strict YYYY-MM-DD format, or null if undated/recurring")
    venue: str = Field(description="Specific venue, library branch, park, rink, or location in Greater Milwaukee")
    category: str = Field(description="One of: Workshops, Pop-Ups, Live Music, Sports & Wellness, Food & Drink, Arts & Culture, Kids & Family, or Other")
    music_genre: Optional[str] = Field(default=None, description=f"ONLY if category is 'Live Music', pick one of: {', '.join(GENRES)}. Otherwise null.")
    price: str = Field(description="Exact price, 'Free' ONLY if entry/admission is explicitly free, or 'Check link'")
    summary: str = Field(description="Clear 1-2 sentence description of what happens at the event")
    source_url: str = Field(description="EXACT direct URL to this specific event's detail/registration page")


class ExtractionResult(BaseModel):
    events: List[EventItem]


class PageDetails(BaseModel):
    price: str = Field(description="Exact ticket price like '$15', 'Free' ONLY if entry is explicitly free, or 'Check link'")
    venue_name: Optional[str] = Field(default=None, description="Exact venue, library branch, park, or building name")
    street_address: Optional[str] = Field(default=None, description="Full street address of the event venue in SE Wisconsin (NEVER a website footer/office address), or null")


def sb_headers(upsert: bool = False):
    h = {"apikey": SUPABASE_SECRET_KEY, "Content-Type": "application/json"}
    if not SUPABASE_SECRET_KEY.startswith("sb_"):
        h["Authorization"] = f"Bearer {SUPABASE_SECRET_KEY}"
    if upsert:
        h["Prefer"] = "resolution=merge-duplicates,return=representation"
    return h


def is_bad_addr(s: str) -> bool:
    low = (s or "").lower()
    return any(b in low for b in BAD_ADDRESSES)


def clean_iso_date(val: Optional[str]) -> Optional[str]:
    if not val:
        return None
    try:
        return datetime.strptime(val.strip()[:10], "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        return None


def make_event_key(e: dict) -> str:
    raw = f"{e['title']}|{e['date_text']}|{e['venue']}".lower().strip()
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def extract_with_retry(prompt: str, retries: int = 4):
    models = ["gemini-3.5-flash-lite", "gemini-2.5-flash"]
    for model_name in models:
        for attempt in range(1, retries + 1):
            try:
                ai_resp = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=ExtractionResult,
                    ),
                )
                return json.loads(ai_resp.text).get("events", [])
            except Exception as e:
                is_transient = "503" in str(e) or "429" in str(e)
                if is_transient and attempt < retries:
                    wait = 8 * attempt
                    print(f"   {model_name} busy. Retrying in {wait}s ({attempt}/{retries})...")
                    time.sleep(wait)
                elif is_transient and model_name != models[-1]:
                    print(f"   Switching to fallback model {models[-1]}...")
                    break
                else:
                    raise
    return []


def upsert_to_supabase(events: list, source_name: str, trust_tier: int) -> int:
    if not events:
        return 0
    rows, seen = [], set()
    for e in events:
        key = make_event_key(e)
        if key in seen:
            continue
        seen.add(key)
        e["event_key"] = key
        e["event_date"] = clean_iso_date(e.get("event_date"))
        if e.get("category") != "Live Music":
            e["music_genre"] = None
        e["city"] = "Milwaukee"
        e["sources"] = [source_name]
        e["trust_tier"] = trust_tier
        rows.append(e)

    resp = requests.post(
        f"{SUPABASE_URL}/rest/v1/events?on_conflict=event_key",
        headers=sb_headers(upsert=True),
        json=rows,
        timeout=20,
    )
    if resp.status_code in (200, 201):
        return len(resp.json())
    print(f"   Supabase error ({resp.status_code}): {resp.text}")
    return 0


def scrape_mpl_rss() -> int:
    print("\n--- Milwaukee Public Library (Direct RSS Feed, Tier 1) ---")
    requests.delete(
        f"{SUPABASE_URL}/rest/v1/events?source_url=eq.https://mpl.libnet.info/events",
        headers=sb_headers(),
        timeout=15,
    )
    payload = base64.b64encode(json.dumps({
        "feedType": "rss",
        "filters": {"location": ["all"], "ages": ["all"], "types": ["all"], "tags": [], "term": "", "days": 14},
    }).encode("utf-8")).decode("
