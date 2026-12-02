# -*- coding: utf-8 -*-
"""
Trend Radar v3 — בריף מרוכז לטלגרם: הודעה אחת לכל דוח, עם סעיפים מתקפלים.
שימוש:  python brief.py morning|evening [--force] [--dry]
  --force  שולח גם אם השעה רחוקה מהמועד או שהדוח כבר נשלח היום
  --dry    לא שולח, רק מדפיס את ההודעה
  --me     שולח רק לנתן (בדיקה), לא לקבוצת ניו מדיה

מקורות: ערוצי טלגרם ישראליים, Google Trends, ynet,
ועכשיו גם (בהשראת World Monitor, הכול חינמי):
  1. סוכנויות עולם ב-RSS: BBC World, BBC Middle East, DW, France 24, Times of Israel
  2. GDELT: מה העיתונות העולמית כותבת על ישראל והאזור ב-24 השעות האחרונות
  3. GDACS: התרעות אסונות טבע ברמה כתומה/אדומה
סיפורים זהים ממקורות שונים מאוחדים (דמיון מילים, כמו ב-World Monitor),
וסיפור שמופיע בכמה מקורות מקבל סימון 🔁 ועדיפות.

הסודות (טוקן, chat ids, מפתח Gemini): במחשב בקובץ secrets.json שליד הסקריפט (לא עולה ל-GitHub),
ובענן במשתני הסביבה TG_BOT_TOKEN, TG_CHAT_IDS, GEMINI_KEY (GitHub Secrets).
השעות מחושבות לפי שעון ישראל (בענן מוגדר TZ=Asia/Jerusalem).
"""
import sys, os, re, html, json, time, datetime as dt
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
import requests
from bs4 import BeautifulSoup

BASE = os.path.dirname(os.path.abspath(__file__))
_SECRETS_FILE = os.path.join(BASE, "secrets.json")
if os.path.exists(_SECRETS_FILE):        # במחשב: מהקובץ
    SECRETS = json.load(open(_SECRETS_FILE, encoding="utf-8"))
else:                                    # בענן (GitHub Actions): ממשתני סביבה סודיים
    SECRETS = {"bot_token": os.environ["TG_BOT_TOKEN"],
               "chat_ids": [x.strip() for x in os.environ["TG_CHAT_IDS"].split(",") if x.strip()],
               "gemini_key": os.environ["GEMINI_KEY"]}
BOT_TOKEN = SECRETS["bot_token"]
CHAT_IDS = SECRETS["chat_ids"]          # הראשון = הנמען הפרטי, השאר = קבוצות
GEMINI_KEY = SECRETS["gemini_key"]
# אם מודל אחד עמוס/נגמרה לו המכסה — עוברים לבא בתור
GEMINI_MODELS = ["gemini-3.5-flash", "gemini-2.5-flash", "gemini-flash-latest",
                 "gemini-3.5-flash-lite", "gemini-2.5-flash-lite"]

# מועד כל דוח (שעה מקומית). ריצה שמאחרת ביותר מ-MAX_LATE_H שעות מדלגת,
# כדי שדוחות לא יצטברו ויישלחו יחד כשהמחשב מתעורר.
SLOTS = {"morning": 8, "evening": 20}
MAX_LATE_H = 3

TELEGRAM_IL = [
    ("אבו עלי אקספרס", "abualiexpress"),
    ("מבזקי רעם", "ramreports"),
    ("דניאל עמרם ללא צנזורה", "danielamram3"),
    ("חדשות מהשטח", "lelotsenzura"),
]
TELEGRAM_FOREIGN = [("Insider Paper", "insiderpaper")]
YNET_RSS = {"מבזקים": 1854, "חדשות": 2, "כלכלה": 6, "ספורט": 3, "תרבות/בידור": 538}
WORLD_RSS = {
    "BBC World": "https://feeds.bbci.co.uk/news/world/rss.xml",
    "BBC Middle East": "https://feeds.bbci.co.uk/news/world/middle_east/rss.xml",
    "DW": "https://rss.dw.com/rdf/rss-en-world",
    "France 24": "https://www.france24.com/en/rss",
    "Times of Israel": "https://www.timesofisrael.com/feed/",
}
GDELT_QUERY = "(israel OR gaza OR iran OR lebanon OR hezbollah OR hamas) sourcelang:english"
GDACS_RSS = "https://www.gdacs.org/xml/rss.xml"

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) TrendRadar/3.0"}
NOW = dt.datetime.now(dt.timezone.utc)
LOCAL_NOW = dt.datetime.now()
TITLES = {"morning": "☕ בריף בוקר", "evening": "🌙 סיכום ערב"}
TG_LIMIT = 4000   # מגבלת טלגרם היא 4096 תווים להודעה


def log(msg):
    print(msg, flush=True)               # בענן זה מופיע ביומן של GitHub
    try:
        with open(os.path.join(BASE, "last_run.log"), "a", encoding="utf-8") as f:
            f.write(f"{dt.datetime.now().isoformat(timespec='seconds')}  {msg}\n")
    except Exception:
        pass


def fetch(url, timeout=25, **kw):
    r = requests.get(url, headers=HEADERS, timeout=timeout, **kw)
    r.raise_for_status()
    return r


def hhmm(when):
    return when.astimezone().strftime("%H:%M")


def fresh(when, hours=24):
    return when is not None and 0 <= (NOW - when).total_seconds() <= hours * 3600


# ---------- איסוף ----------
# כל פריט: dict(src, title, link, when, kind)  kind = il / world / trend / ynet / tg_foreign

def telegram_posts(name, handle, kind, max_items=6):
    out = []
    try:
        soup = BeautifulSoup(fetch(f"https://t.me/s/{handle}").text, "html.parser")
        for m in reversed(soup.select("div.tgme_widget_message")):
            t_el = m.select_one("a.tgme_widget_message_date time")
            x_el = m.select_one("div.tgme_widget_message_text")
            if not t_el or not x_el:
                continue
            try:
                when = dt.datetime.fromisoformat(t_el.get("datetime"))
            except Exception:
                continue
            if not fresh(when):
                continue
            text = x_el.get_text(" ", strip=True)
            if not text:
                continue
            l_el = m.select_one("a.tgme_widget_message_date")
            out.append(dict(src=name, title=text[:280], when=when, kind=kind,
                            link=l_el.get("href") if l_el else f"https://t.me/{handle}"))
            if len(out) >= max_items:
                break
    except Exception as e:
        log(f"telegram {handle} failed: {e}")
    return out


def google_trends(geo):
    out = []
    try:
        root = ET.fromstring(fetch(f"https://trends.google.com/trending/rss?geo={geo}").content)
        ns = {"ht": "https://trends.google.com/trending/rss"}
        for item in root.iter("item"):
            title = (item.findtext("title") or "").strip()
            if not title:
                continue
            traf = (item.findtext("ht:approx_traffic", default="", namespaces=ns) or "").strip()
            out.append(dict(src=f"Google Trends {geo}", title=f"{title} ({traf} חיפושים)", when=None,
                            kind="trend", link=f"https://www.google.com/search?q={requests.utils.quote(title)}"))
            if len(out) >= 10:
                break
    except Exception as e:
        log(f"trends {geo} failed: {e}")
    return out


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def rss_items(name, url, kind, per_feed=12, hours=24):
    """קורא RSS 2.0 וגם RDF (DW). מחזיר רק פריטים מ-24 השעות האחרונות."""
    out = []
    try:
        root = ET.fromstring(fetch(url).content)
        for it in root.iter():
            if _local(it.tag) != "item":
                continue
            f = {_local(c.tag): (c.text or "").strip() for c in it}
            title, link = f.get("title", ""), f.get("link", "")
            when = None
            for key in ("pubDate", "date", "updated"):
                if f.get(key):
                    try:
                        when = (parsedate_to_datetime(f[key]) if key == "pubDate"
                                else dt.datetime.fromisoformat(f[key].replace("Z", "+00:00")))
                        if when.tzinfo is None:
                            when = when.replace(tzinfo=dt.timezone.utc)
                    except Exception:
                        when = None
                    break
            if not title or not link or not fresh(when, hours):
                continue
            out.append(dict(src=name, title=title, link=link, when=when, kind=kind))
            if len(out) >= per_feed:
                break
    except Exception as e:
        log(f"rss {name} failed: {e}")
    return out


def gdelt_articles(max_items=25):
    """GDELT: כתבות מהעיתונות העולמית על ישראל והאזור, 24 שעות אחרונות (חינם, בלי מפתח)."""
    out = []
    params = {"query": GDELT_QUERY, "mode": "ArtList", "timespan": "24h",
              "maxrecords": str(max_items), "sort": "HybridRel", "format": "json"}
    try:
        try:
            r = fetch("https://api.gdeltproject.org/api/v2/doc/doc", timeout=40, params=params)
        except requests.HTTPError:
            time.sleep(8)   # GDELT מבקש לפחות 5 שניות בין בקשות; ניסיון אחד נוסף
            r = fetch("https://api.gdeltproject.org/api/v2/doc/doc", timeout=40, params=params)
        for a in r.json().get("articles", []):
            try:
                when = dt.datetime.strptime(a["seendate"], "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
            except Exception:
                when = None
            if a.get("title") and a.get("url"):
                out.append(dict(src=f"GDELT · {a.get('domain', '')}", title=a["title"],
                                link=a["url"], when=when, kind="world"))
    except Exception as e:
        log(f"gdelt failed: {e}")
    return out


def gdacs_alerts():
    """GDACS: אסונות טבע ברמת התרעה כתומה/אדומה מה-24 השעות האחרונות."""
    out = []
    try:
        root = ET.fromstring(fetch(GDACS_RSS, timeout=40).content)
        for it in root.iter("item"):
            f = {_local(c.tag): (c.text or "").strip() for c in it}
            level = f.get("alertlevel", "")
            if level not in ("Orange", "Red"):
                continue
            try:
                when = parsedate_to_datetime(f.get("pubDate", ""))
            except Exception:
                continue
            if not fresh(when):
                continue
            out.append(dict(level=level, title=f.get("title", ""), link=f.get("link", "")))
    except Exception as e:
        log(f"gdacs failed: {e}")
    return out[:4]


def gather():
    items = []
    for name, h in TELEGRAM_IL:
        items += telegram_posts(name, h, "il")
    for name, h in TELEGRAM_FOREIGN:
        items += telegram_posts(name, h, "tg_foreign")
    for cat, fid in YNET_RSS.items():
        for it in rss_items(f"ynet {cat}", f"https://www.ynet.co.il/Integration/StoryRss{fid}.xml", "ynet", per_feed=8):
            items.append(it)
    for name, url in WORLD_RSS.items():
        items += rss_items(name, url, "world", per_feed=10)
    items += gdelt_articles()
    items += google_trends("IL") + google_trends("US")
    return items, gdacs_alerts()


# ---------- איחוד סיפורים כפולים (בהשראת brief-dedup-jaccard של World Monitor) ----------
STOP = set("""the a an in on at to for of is are was were has have had be been by from with as it its says say said
according reports report officials official us new will can could would may also who that this after about over more
up out into than some other של את על עם זה זו גם כי לא אם או הוא היא הם הן אחרי לפני בין כל יותר עוד""".split())


def words(title):
    t = re.sub(r"\s*[-–—|]\s*(Reuters|AP News|BBC( News)?|France 24|DW|Times of Israel|ynet)\s*$", "", title, flags=re.I)
    t = re.sub(r"[^\w\s]", " ", t.lower())
    return {w for w in t.split() if len(w) > 2 and w not in STOP}


def jaccard(a, b):
    if not a or not b:
        return 0.0
    i = len(a & b)
    return i / (len(a) + len(b) - i)


def cluster(items, threshold=0.4):
    clusters = []
    for it in items:
        w = words(it["title"])
        for c in clusters:
            if jaccard(w, c["words"]) >= threshold:
                c["items"].append(it)
                c["words"] |= w
                break
        else:
            clusters.append({"words": set(w), "items": [it]})
    out = []
    for c in clusters:
        srcs = sorted({i["src"].split(" · ")[0] for i in c["items"]})
        times = [i["when"] for i in c["items"] if i["when"]]
        out.append(dict(rep=c["items"][0], items=c["items"], sources=srcs,
                        first=min(times) if times else None))
    # כמה שיותר מקורות = יותר חשוב (convergence), ואז הכי טרי
    out.sort(key=lambda c: (-len(c["sources"]), -(c["first"].timestamp() if c["first"] else 0)))
    return out


# ---------- Gemini ----------
SCHEMA_HINT = {
    "morning": """{
 "must": [ {"id": 0, "headline": "...", "why": "..."} ],          // 3-4 הכי חשובים כרגע, ישראל + עולם
 "world": [ {"id": 0, "headline": "...", "why": "..."} ],         // 4 מהעולם (עדיפות למה שעוד לא בתקשורת הישראלית)
 "israel": [ {"id": 0, "headline": "...", "why": "..."} ],        // 4 מישראל
 "breakout": [ {"id": 0, "headline": "...", "angle": "..."} ],    // 3 "לפני פיצוץ": טרנדים/מבזקים שעוד יגדלו, angle = רעיון תוכן קצר ל-ynet
 "ynet": [ {"id": 0, "headline": "..."} ],                        // 5 כתבות ynet שכדאי לדחוף בסושיאל
 "trend_line": "..."                                              // שורה אחת: המגמה של היום
}""",
    "evening": """{
 "must": [ {"id": 0, "headline": "...", "why": "..."} ],          // 5 הסיפורים של היום
 "world": [ {"id": 0, "headline": "...", "why": "..."} ],         // 3 מהעולם
 "breakout": [ {"id": 0, "headline": "...", "angle": "..."} ],    // 3 שכדאי לעקוב אחריהם מחר + רעיון תוכן
 "trend_line": "..."                                              // שורה אחת: מה מחכה מחר
}""",
}


def gemini_select(clusters, mode):
    lines = []
    for i, c in enumerate(clusters[:140]):
        r = c["rep"]
        t = f" {hhmm(c['first'])}" if c["first"] else ""
        multi = f" [{len(c['sources'])} מקורות: {', '.join(c['sources'][:4])}]" if len(c["sources"]) > 1 else f" [{c['sources'][0]}]"
        lines.append(f"{i} | {r['kind']}{t}{multi} | {r['title']}")
    prompt = f"""אתה עורך חדשות בכיר שמכין בריף טלגרם קצר ומרוכז לנתן, עורך סושיאל ויוצר תוכן ב-ynet.
לפניך רשימת סיפורים מ-24 השעות האחרונות, כל אחד עם מספר (id). סיפור שמופיע בכמה מקורות כבר אוחד, ומספר המקורות מסומן.
סוגים: il = מבזקי טלגרם ישראליים, world = סוכנויות ועיתונות עולמית, ynet = כתבות ynet, trend = חיפושים בגוגל, tg_foreign = טלגרם זר.

בחר והחזר JSON בלבד במבנה הזה (mode={mode}):
{SCHEMA_HINT[mode]}

חוקים:
- השתמש רק ב-id מהרשימה. אל תמציא סיפורים, מספרים או פרטים שלא כתובים בכותרת.
- headline: כותרת עברית קצרה וחדה, עד 12 מילים. why: חצי משפט, עד 15 מילים, למה זה חשוב.
- אותו id לא יופיע ביותר מסעיף אחד.
- תעדף סיפורים עם כמה מקורות, סיפורים חדשים, ודברים שמעניינים קהל ישראלי. דלג על כתבות מגזין ישנות.
- אם אין מספיק פריטים טובים לסעיף, החזר פחות. עדיף מעט וחד.

הרשימה:
""" + "\n".join(lines)
    last_err = None
    for model in GEMINI_MODELS:
        try:
            r = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                params={"key": GEMINI_KEY}, timeout=120, json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.4, "maxOutputTokens": 8000,
                                         "responseMimeType": "application/json"}})
            data = r.json()
            cand = (data.get("candidates") or [{}])[0]
            parts = (cand.get("content") or {}).get("parts") or []
            text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
            if not text:
                raise ValueError(f"no text (status {r.status_code}, {str(data.get('error', cand.get('finishReason')))[:120]})")
            text = re.sub(r"^```(json)?|```$", "", text.strip()).strip()
            return json.loads(text), model
        except Exception as e:
            last_err = f"{model}: {e}"
            log(f"gemini {last_err}")
            time.sleep(2)
    raise RuntimeError(last_err)


# ---------- עיצוב ההודעה ----------
def esc(s):
    return html.escape(str(s or ""), quote=False)


def link(c, text):
    return f'<a href="{html.escape(c["rep"]["link"], quote=True)}">{esc(text)}</a>'


def badge(c):
    n = len(c["sources"])
    return f" 🔁{n}" if n > 1 else ""


def render(mode, picks, clusters, alerts, engine):
    """בונה הודעה אחת. הסעיף הראשון גלוי, השאר מתקפלים (לוחצים כדי לפתוח)."""
    head = f"<b>{TITLES[mode]}</b> · <i>{LOCAL_NOW.strftime('%d.%m · %H:%M')}</i>"
    used = set()

    def get(i):
        try:
            i = int(i)
        except Exception:
            return None
        if i in used or not (0 <= i < len(clusters)):
            return None
        used.add(i)
        return clusters[i]

    def lines_for(key, extra="why"):
        out = []
        for p in picks.get(key) or []:
            c = get(p.get("id"))
            if not c:
                continue
            tail = p.get(extra) or ""
            tail = f" — {esc(tail)}" if tail and extra == "why" else (f"\n   💡 {esc(tail)}" if tail else "")
            out.append(f"• {link(c, p.get('headline') or c['rep']['title'])}{badge(c)}{tail}")
        return out

    sections = []   # (כותרת, שורות, מתקפל?)
    must = lines_for("must")
    sections.append(("⚡ <b>חובה לדעת</b>" if mode == "morning" else "📊 <b>הסיפורים של היום</b>", must, False))
    if alerts:
        sections.append(("🌋 <b>התרעות אסונות (GDACS)</b>",
                         [f"• {'🔴' if a['level'] == 'Red' else '🟠'} <a href=\"{html.escape(a['link'], quote=True)}\">{esc(a['title'])}</a>"
                          for a in alerts], True))
    sections.append(("🌍 <b>העולם</b>", lines_for("world"), True))
    if mode == "morning":
        sections.append(("🇮🇱 <b>ישראל</b>", lines_for("israel"), True))
    sections.append(("🚀 <b>לפני פיצוץ</b>" if mode == "morning" else "🔭 <b>למחר</b>",
                     lines_for("breakout", extra="angle"), True))
    if mode == "morning":
        sections.append(("🗞️ <b>ynet לדחוף</b>", lines_for("ynet", extra=""), True))

    trend = picks.get("trend_line")
    foot = f"\n📈 {esc(trend)}" if trend else ""
    foot += f"\n<i>🔁 = כמה מקורות מדווחים · {engine}</i>"

    def build(secs):
        body = [head]
        for title, lines, fold in secs:
            if not lines:
                continue
            block = title + "\n" + "\n".join(lines)
            body.append(f"<blockquote expandable>{block}</blockquote>" if fold else block)
        return "\n\n".join(body) + "\n" + foot

    msg = build(sections)
    # אם ארוך מדי: מורידים פריט אחרון מהסעיף הכי ארוך עד שנכנס
    while len(msg) > TG_LIMIT:
        biggest = max(sections, key=lambda s: len(s[1]))
        if not biggest[1]:
            break
        biggest[1].pop()
        msg = build(sections)
    return msg


def fallback_picks(clusters, mode):
    """בלי Gemini: לוקחים את הסיפורים עם הכי הרבה מקורות, לפי סוג."""
    def top(kinds, n, skip):
        out = []
        for i, c in enumerate(clusters):
            if i in skip or c["rep"]["kind"] not in kinds:
                continue
            out.append({"id": i, "headline": c["rep"]["title"][:140]})
            skip.add(i)
            if len(out) >= n:
                break
        return out
    skip = set()
    picks = {"must": top({"il", "world", "ynet"}, 4, skip),
             "world": top({"world", "tg_foreign"}, 4, skip),
             "israel": top({"il", "ynet"}, 4, skip),
             "breakout": top({"trend"}, 3, skip)}
    if mode == "evening":
        picks.pop("israel")
    return picks


# ---------- שליחה ----------
def send(text, only_me=False):
    ok = []
    for cid in (CHAT_IDS[:1] if only_me else CHAT_IDS):
        try:
            r = requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage", timeout=30, data={
                "chat_id": cid, "parse_mode": "HTML", "disable_web_page_preview": "true", "text": text}).json()
        except Exception as e:
            r = {"ok": False, "description": str(e)}
        if not r.get("ok"):
            log(f"send to {cid} failed: {r.get('description')}")
        ok.append(bool(r.get("ok")))
    return ok


STATE = os.path.join(BASE, "sent_state.json")


def already_sent(key):
    try:
        return json.load(open(STATE, encoding="utf-8")).get(key, False)
    except Exception:
        return False


def mark_sent(key):
    try:
        s = json.load(open(STATE, encoding="utf-8"))
    except Exception:
        s = {}
    s[key] = True
    s = {k: v for k, v in s.items() if k >= (LOCAL_NOW - dt.timedelta(days=14)).strftime("%Y-%m-%d")}
    json.dump(s, open(STATE, "w", encoding="utf-8"))


def main():
    args = sys.argv[1:]
    mode = next((a for a in args if a in SLOTS), "morning")
    force, dry = "--force" in args, "--dry" in args
    key = f"{LOCAL_NOW:%Y-%m-%d}-{mode}"

    if not force:
        late_h = LOCAL_NOW.hour + LOCAL_NOW.minute / 60 - SLOTS[mode]
        if late_h < -0.5 or late_h > MAX_LATE_H:
            log(f"mode={mode} skipped: {late_h:+.1f}h from slot (stale run, not piling up)")
            return
        if already_sent(key):
            log(f"mode={mode} skipped: already sent today")
            return

    items, alerts = gather()
    by_kind = {}
    for it in items:
        by_kind[it["kind"]] = by_kind.get(it["kind"], 0) + 1
    clusters = cluster(items)
    try:
        picks, model = gemini_select(clusters, mode)
        engine = model
    except Exception as e:
        picks, engine = fallback_picks(clusters, mode), "מצב גיבוי"
        log(f"gemini failed, fallback: {e}")
    msg = render(mode, picks, clusters, alerts, engine)

    if dry:
        print(msg)
        print(f"\n[{len(msg)} chars | items {by_kind} | clusters {len(clusters)} | alerts {len(alerts)} | {engine}]")
        return
    only_me = "--me" in args       # בדיקה: שולח רק לנתן, לא לקבוצה
    ok = send(msg, only_me)
    if any(ok) and not only_me:
        mark_sent(key)
    log(f"mode={mode} engine={engine} items={by_kind} clusters={len(clusters)} alerts={len(alerts)} chars={len(msg)} sent={sum(ok)}/{len(ok)}")


if __name__ == "__main__":
    main()
