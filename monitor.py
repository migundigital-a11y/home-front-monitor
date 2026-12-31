# -*- coding: utf-8 -*-
"""מד העורף: איסוף מקורות ציבוריים, חישוב מדדי תחושה והגשת לוח מצב מקומי.

הרצה:  python monitor.py          (שרת על http://127.0.0.1:8765, רענון כל 5 דקות)
        python monitor.py --once   (איסוף חד-פעמי וכתיבת data.json)
ספרייה תקנית בלבד, בלי התקנות.
"""
import html
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(BASE, "data.json")
HISTORY_FILE = os.path.join(BASE, "history.json")
PORT = 8765
REFRESH_SECONDS = 300
WINDOW_HOURS = 24
try:
    from zoneinfo import ZoneInfo
    IL = ZoneInfo("Asia/Jerusalem")
except Exception:  # ב-Windows ללא חבילת tzdata
    IL = timezone(timedelta(hours=2))  # שעון חורף; בקיץ 3


def gnews(query):
    q = urllib.parse.quote(query + " when:1d")
    return "https://news.google.com/rss/search?q=%s&hl=he&gl=IL&ceid=IL:he" % q


# (שם, סוג, כתובת). סוג: news = תקשורת, social = רשתות חברתיות
RSS = [
    ("ynet", "news", "https://www.ynet.co.il/Integration/StoryRss2.xml"),
    ("וואלה", "news", "https://rss.walla.co.il/feed/1?type=main"),
    ("מעריב", "news", "https://www.maariv.co.il/Rss/RssFeedsMivzakiChadashot"),
    ("ישראל היום", "news", "https://www.israelhayom.co.il/rss.xml"),
    ("גלובס", "news", "https://www.globes.co.il/webservice/rss/rssfeeder.asmx/FeederNode?iID=2"),
    ("ערוץ 7", "news", "https://www.inn.co.il/Rss.aspx"),
    ("מבזקים", "news", "https://rss.mivzakim.net/rss/category/1"),
    ("JPost", "news", "https://www.jpost.com/rss/rssfeedsfrontpage.aspx"),
    ("Google News", "news", gnews("מקלטים OR \"פיקוד העורף\"")),
    ("Google News", "news", gnews("איראן הסלמה OR תקיפה OR כוננות")),
    ("Google News", "news", gnews("חיזבאללה OR חמאס OR החות'ים")),
    ("Google News", "news", gnews("חרדה OR דריכות OR הצטיידות מלחמה")),
]
# ערוצי טלגרם ציבוריים (תצוגת הרשת, ללא התחברות)
TELEGRAM = [
    ("אבו עלי אקספרס", "abualiexpress"),
    ("צה\"ל", "idfofficial"),
    ("חדשות ישראל ללא צנזורה", "News_il_h"),
    ("עדכונים מהארץ והעולם", "idkunim_il"),
    ("ליאל דפנה", "lieldaphna"),
    ("עמית סגל", "amitsegal"),
    ("N12 צ'אט", "N12chat"),
]
MARKET_QUERIES = ["israel iran", "israel airspace", "hezbollah"]

# מילון הסיווג. כל פריט יכול להשתייך לכמה קטגוריות.
LEXICON = {
    "escalation": r"תקיפה|תקיפות|תקף|תקפ[וה]|הסלמה|כוננות|שיגור|טיל|כטב[\"״]?ם|מתקפה|איום|מאיימ|אזעק|מלחמה|חיסול|חוסל|אולטימטום|strike|attack|escalat|missile|retaliat|high alert|war\b",
    "anxiety": r"חרדה|חשש|חוששים|פחד|דאגה|מודאג|דריכות|מתיחות|מתוחים|לחץ|אגירה|הצטיידות|מצטיידים|פאניקה|fear|anxi|worr|tension|panic|on edge",
    "preparedness": r"מקלט|ממ[\"״]?ד|מיגון|ממוגן|פיקוד העורף|הנחיות|התגוננות|חירום|כוננות|תרגיל|מוכנות|היערכות|נערכ|shelter|home front|preparedness|emergency",
    "calm": r"הפסקת אש|רגיעה|הרגעה|שיחות|מגעים|הסדר|דיפלומט(?:יה|ית)|אין שינוי בהנחיות|ללא שינוי|כרגיל|בלם|נסוג|ceasefire|talks|de-?escalat|diplomac|negotiat",
    "resilience": r"חוסן|אחדות|התנדבות|מתנדבים|סיוע הדדי|שגרה|מוכנים|resilien|volunteer",
}
# רק פריטים שנוגעים לביטחון נספרים
SECURITY = r"איראן|טהרן|איראני|חיזבאללה|לבנון|חמאס|עזה|חות|תימן|סוריה|צה[\"״]?ל|ביטחונ|מלחמה|טיל|כטב|מקלט|ממ[\"״]?ד|פיקוד העורף|מיגון|הסלמה|הפסקת אש|כוננות|\bIran|Hezbollah|Hamas|Houthi|\bIDF\b|shelter|ceasefire"
NOISE = r"תוכן שיווקי|קזינו|casino|מבצעי סוף|קופון|להזמנה"
FOREIGN = r"רוסיה|אוקראינ|Russia|Ukrain"
CITIES = ["תל אביב", "ירושלים", "חיפה", "באר שבע", "רמת גן", "הרצליה", "רעננה", "גבעתיים",
          "פתח תקווה", "ראשון לציון", "חולון", "בת ים", "נתניה", "אשדוד", "אשקלון",
          "כפר סבא", "הוד השרון", "רחובות", "מודיעין", "קריית שמונה", "נהריה", "צפת",
          "טבריה", "אילת", "שדרות", "דימונה", "אופקים", "בני ברק", "רמת השרון", "עכו"]

state_lock = threading.Lock()


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (home-front-monitor)"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read(4_000_000)


def clean(text):
    text = re.sub(r"<br\s*/?>", " ", text or "")
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"https?://\S+", "", html.unescape(text))
    return re.sub(r"\s+", " ", text).strip()


def parse_date(value):
    if not value:
        return None
    value = value.strip()
    for parser in (parsedate_to_datetime, datetime.fromisoformat):
        try:
            d = parser(value.replace("Z", "+00:00"))
            return d if d.tzinfo else d.replace(tzinfo=IL)
        except (ValueError, TypeError):
            pass
    return None


def read_rss(source):
    name, kind, url = source
    items = []
    for node in ET.fromstring(fetch(url)).iter("item"):
        title = clean(node.findtext("title"))
        if title:
            items.append({"source": name, "kind": kind, "title": title[:260],
                          "link": (node.findtext("link") or "").strip(),
                          "time": parse_date(node.findtext("pubDate"))})
    return items


def read_telegram(channel):
    name, handle = channel
    page = fetch("https://t.me/s/" + handle).decode("utf-8", "replace")
    items = []
    for block in page.split("tgme_widget_message_wrap")[1:]:
        text = re.search(r'tgme_widget_message_text[^>]*>(.*?)</div>', block, re.S)
        when = re.search(r'<time datetime="([^"]+)"', block)
        post = re.search(r'data-post="([^"]+)"', block)
        if text and when and post:
            title = clean(text.group(1))
            if title:
                items.append({"source": name, "kind": "social", "title": title[:260],
                              "link": "https://t.me/" + post.group(1),
                              "time": parse_date(when.group(1))})
    return items


def read_markets():
    found = {}
    now = datetime.now(timezone.utc)
    for query in MARKET_QUERIES:
        url = ("https://gamma-api.polymarket.com/public-search?events_status=active&limit_per_type=20&q="
               + urllib.parse.quote(query))
        for event in json.loads(fetch(url)).get("events", []):
            for m in event.get("markets", []):
                question = m.get("question") or ""
                end = parse_date(m.get("endDate"))
                if m.get("closed") or not m.get("active") or not end or end < now + timedelta(days=1):
                    continue
                if not re.search(r"ceasefire continues|airspace closed|Hezbollah target|Lebanon by|Syria by", question):
                    continue
                if not re.search(r"Israel|Hezbollah", question):
                    continue
                prices = json.loads(m.get("outcomePrices") or "[]")
                if prices:
                    found[question] = {"question": question, "yes": float(prices[0]),
                                       "end": end.date().isoformat(),
                                       "volume": round(float(m.get("volume") or 0)),
                                       "link": "https://polymarket.com/event/" + event.get("slug", "")}
    return sorted(found.values(), key=lambda x: (x["question"].split(" by ")[0].split(" through ")[0], x["end"]))


def classify(item):
    text = item["title"]
    if re.search(NOISE, text, re.I) or not re.search(SECURITY, text, re.I):
        return None
    if re.search(FOREIGN, text) and not re.search(r"ישראל|איראן|Israel|Iran", text):
        return None
    item["tags"] = [tag for tag, pattern in LEXICON.items() if re.search(pattern, text, re.I)]
    return item


def scale(share, full_at):
    """ממיר שיעור פריטים לציון 0-10, כאשר full_at הוא השיעור שנותן 10."""
    return round(min(10.0, 10.0 * share / full_at), 1)


def compute(items):
    total = len(items)

    def share(tag, subset=items):
        return sum(tag in i["tags"] for i in subset) / len(subset) if subset else 0

    idx = {
        "escalation": scale(share("escalation"), 0.60),
        "anxiety": scale(share("anxiety"), 0.20),
        "preparedness": scale(share("preparedness"), 0.25),
        "calm": scale(share("calm"), 0.30),
    }
    tension = 0.45 * idx["escalation"] + 0.30 * idx["anxiety"] + 0.25 * idx["preparedness"] - 0.20 * (idx["calm"] - 5)
    idx["tension"] = round(max(0.0, min(10.0, tension)), 1)
    by_kind = {}
    for kind in ("news", "social"):
        sub = [i for i in items if i["kind"] == kind]
        by_kind[kind] = {"count": len(sub),
                         **{t: round(100 * share(t, sub)) for t in LEXICON}}
    cities = {}
    for i in items:
        if "preparedness" in i["tags"] or "anxiety" in i["tags"]:
            for city in CITIES:
                if city in i["title"]:
                    cities[city] = cities.get(city, 0) + 1
    return idx, by_kind, sorted(cities.items(), key=lambda c: -c[1])[:12], total


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, value):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False)
    os.replace(tmp, path)


def private_signal(now):
    """אות מספרי בלבד שנוצר במחשב המשתמש (telegram_private.py). ישן מ-6 שעות = מתעלמים."""
    signal = load_json(os.path.join(BASE, "private_signal.json"), None)
    try:
        if now - datetime.fromisoformat(signal["updated"]) <= timedelta(hours=6) and "indices" in signal:
            return {"updated": signal["updated"], "volume": signal["volume"],
                    "indices": {k: float(v) for k, v in signal["indices"].items()}}
    except (TypeError, KeyError, ValueError, AttributeError):
        pass
    return None


def collect():
    now = datetime.now(timezone.utc)
    jobs = [(s[0], lambda s=s: read_rss(s)) for s in RSS]
    jobs += [(c[0], lambda c=c: read_telegram(c)) for c in TELEGRAM]

    def run(job):
        try:
            return job[0], job[1](), None
        except Exception as error:  # מקור שנפל לא עוצר את האיסוף
            return job[0], [], type(error).__name__

    sources, items, seen = {}, [], set()
    with ThreadPoolExecutor(10) as pool:
        for name, got, error in pool.map(run, jobs):
            status = sources.setdefault(name, {"name": name, "fetched": 0, "used": 0, "error": None})
            status["fetched"] += len(got)
            status["error"] = error or status["error"]
            for item in got:
                key = re.sub(r"\W", "", item["title"])[:60]
                when = item["time"]
                if not when or not (now - timedelta(hours=WINDOW_HOURS) <= when <= now + timedelta(minutes=15)):
                    continue
                if key in seen or not classify(item):
                    continue
                seen.add(key)
                status["used"] += 1
                item["time"] = when.astimezone(IL).isoformat(timespec="minutes")
                items.append(item)
    items.sort(key=lambda i: i["time"], reverse=True)
    try:
        markets, market_error = read_markets(), None
    except Exception as error:
        markets, market_error = [], type(error).__name__

    # חיפושי Google News נבחרים לפי נושא ולכן מטים את השיעורים: הם מוצגים בעדכונים אך לא נספרים במדדים
    sample = [i for i in items if i["source"] != "Google News"]
    indices, by_kind, _, total = compute(sample)
    cities = compute(items)[2]
    private = private_signal(now)
    if private:  # המדד הכולל: 75% מקורות ציבוריים, 25% אות הטלגרם
        private["public_tension"] = indices["tension"]
        indices["tension"] = round(0.75 * indices["tension"] + 0.25 * private["indices"].get("tension", indices["tension"]), 1)
    stamp = datetime.now(IL).isoformat(timespec="minutes")
    with state_lock:
        history = load_json(HISTORY_FILE, [])
        if total >= 20:  # לא רושמים נקודה כשהאיסוף נכשל
            history = (history + [{"t": stamp, **indices}])[-2000:]
            save_json(HISTORY_FILE, history)
        save_json(DATA_FILE, {"updated": stamp, "total": total, "indices": indices,
                              "by_kind": by_kind, "cities": cities, "markets": markets,
                              "market_error": market_error, "sources": list(sources.values()),
                              "items": items[:200], "private": private, "history": history[-300:]})
    print("%s  פריטים: %d  מדד מתיחות: %s" % (stamp, total, indices["tension"]), flush=True)


FILES = {"/": ("index.html", "text/html"), "/index.html": ("index.html", "text/html"),
         "/data.json": ("data.json", "application/json"),
         "/assessment.json": ("assessment.json", "application/json")}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        entry = FILES.get(self.path.split("?")[0])  # רק הקבצים האלה נחשפים
        path = os.path.join(BASE, entry[0]) if entry else None
        if not path or not os.path.exists(path):
            self.send_error(404)
            return
        with open(path, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", entry[1] + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def loop():
    while True:
        try:
            collect()
        except Exception as error:
            print("שגיאה באיסוף:", error, flush=True)
        time.sleep(REFRESH_SECONDS)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if "--once" in sys.argv:
        collect()
    else:
        threading.Thread(target=loop, daemon=True).start()
        print("הלוח זמין בכתובת http://127.0.0.1:%d" % PORT, flush=True)
        ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
