# -*- coding: utf-8 -*-
"""
Trend Radar — ערוץ דחוף 🚨
רץ כל 10 דקות (משימת Windows TrendRadar_Alerts) ושולח פוש רק על אירוע יוצא דופן באמת.
החלטות נתן (02.12.2026): מעט ובטוח · בלילה רק אירוע ענק · כרגע רק לנתן.

איך זה עובד:
1. אוסף פריטים מהשעה האחרונה: ערוצי טלגרם ישראליים, מבזקי ynet, BBC/DW/France 24/Times of Israel,
   Insider Paper, ו-GDACS (אסון טבע ברמה אדומה).
2. מאחד דיווחים על אותו אירוע (כמו בבריף). מועמד = אירוע שדווח בכמה מקורות, או שיש בו מילה של אירוע חריג.
3. Gemini נותן לכל מועמד חדש ציון דחיפות 0-100 ובודק שזה לא אירוע שכבר נשלח.
4. נשלח רק מעל הסף: 90 ביום, 97 בשעות השקטות (23:00-07:00). אירוע אחד = פוש אחד,
   לכל היותר פוש אחד בכל ריצה, ותקרה של 2 פושים ביום.

שימוש:  python alert.py [--dry] [--threshold N]
  --dry         לא שולח, מדפיס מועמדים וציונים (לבדיקה)
  --threshold   סף אחר לבדיקה
"""
import sys, os, re, json, time, hashlib, datetime as dt
import requests
import brief   # משתמשים באותם מקורות, איחוד וסודות של הבריף

BASE = brief.BASE
STATE = os.path.join(BASE, "alerts_state.json")
RECIPIENTS = brief.CHAT_IDS[:1]          # כרגע רק הנמען הפרטי, לא הקבוצה
DAY_THRESHOLD = 90
QUIET_THRESHOLD = 97
QUIET_HOURS = (23, 7)                    # 23:00 עד 07:00
DAILY_CAP = 2
WINDOW_MIN = 60                          # מסתכלים על השעה האחרונה
# המודלים ה"קלים" ערבבו מספרים ונתנו ציונים מנופחים בבדיקה — לכן החזקים קודם
JUDGE_MODELS = ["gemini-3.5-flash", "gemini-2.5-flash", "gemini-flash-latest", "gemini-3.5-flash-lite"]

SEVERE = re.compile(
    r"פיגוע|מחבל|אזעק|ירי רקטות|שיגור|יירוט|רעידת אדמה|צונאמי|נרצח|נרצחה|נהרג|נהרגו|הרוגים|חוסל|"
    r"הלך לעולמו|הלכה לעולמה|נפטר|נפטרה|מת בגיל|מתה בגיל|התפטר|התפטרה|פוטר|נעצר|ראש הממשלה|"
    r"פיצוץ|קריסה|התרסק|התרסקות|חטיפה|נחטף|הותר לפרסום|אסון|שריפת ענק|מלחמה|הפיכה|"
    r"breaking|killed|dead|dies|died|death of|assassinat|explosion|earthquake|tsunami|attack|"
    r"shooting|crash|resign|coup|invasion|missile|airstrike|hostage|emergency", re.I)


def log(msg):
    brief.log(f"[alert] {msg}")


def load_state():
    try:
        s = json.load(open(STATE, encoding="utf-8"))
    except Exception:
        s = {}
    s.setdefault("sent", [])      # [{t, headline, words}]
    s.setdefault("judged", {})    # signature -> {t, score}
    cutoff = (dt.datetime.now() - dt.timedelta(days=2)).isoformat()
    s["sent"] = [x for x in s["sent"] if x["t"] >= cutoff]
    s["judged"] = {k: v for k, v in s["judged"].items() if v["t"] >= cutoff}
    return s


def save_state(s):
    json.dump(s, open(STATE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def gather():
    win_h = WINDOW_MIN / 60
    items = []
    for name, h in brief.TELEGRAM_IL + brief.TELEGRAM_FOREIGN:
        for it in brief.telegram_posts(name, h, "il" if (name, h) in brief.TELEGRAM_IL else "tg_foreign", max_items=10):
            if brief.fresh(it["when"], win_h):
                items.append(it)
    items += brief.rss_items("ynet מבזקים", "https://www.ynet.co.il/Integration/StoryRss1854.xml", "ynet",
                             per_feed=20, hours=win_h)
    for name, url in brief.WORLD_RSS.items():
        items += brief.rss_items(name, url, "world", per_feed=15, hours=win_h)
    for a in brief.gdacs_alerts():
        if a["level"] == "Red":
            items.append(dict(src="GDACS", title=f"RED ALERT: {a['title']}", link=a["link"],
                              when=brief.NOW, kind="disaster"))
    return items


def signature(c):
    return hashlib.sha1(c["rep"]["link"].encode("utf-8")).hexdigest()[:16]


def candidates(clusters):
    out = []
    for c in clusters:
        text = " ".join(i["title"] for i in c["items"])
        multi = len(c["sources"]) >= 2
        severe = bool(SEVERE.search(text))
        if c["rep"]["kind"] == "disaster" or (multi and severe) or len(c["sources"]) >= 3 or severe:
            out.append(c)
    return out[:20]


def judge(cands, sent):
    lines = []
    for i, c in enumerate(cands):
        titles = " || ".join(dict.fromkeys(x["title"][:200] for x in c["items"]))[:600]
        lines.append(f"[c{i}] {len(c['sources'])} מקורות ({', '.join(c['sources'][:5])}) | {titles}")
    already = "\n".join(f"- {x['headline']} [{x.get('event', '')}]" for x in sent) or "(אין)"
    prompt = f"""אתה עורך משמרת בכיר בדסק חדשות ישראלי (ynet). תפקידך להחליט אם להקפיץ פוש דחוף לעורך סושיאל.
העורך ביקש "מעט ובטוח": בממוצע פוש אחד ביום לכל היותר, ורוב הימים אפס. תהיה קמצן.

כן פוש (90+), רק דברים כאלה:
- פיגוע בישראל או נגד ישראלים עם הרוגים/פצועים רבים · מטח רקטות/טילים על מרכז הארץ או אזעקות נרחבות
- חיסול/התנקשות במנהיג או בכיר מאוד באזור · פרוץ מלחמה או מבצע צבאי חדש · נפילת ממשלה/התפטרות ראש ממשלה
- מוות פתאומי של אישיות מוכרת לכל ישראלי (ישראלית או עולמית ענקית)
- אסון גדול: בישראל, או בעולם עם עשרות-מאות הרוגים (רעידת אדמה, התרסקות מטוס נוסעים, פיגוע ענק)
- אירוע עולמי היסטורי שכל העולם עוצר בשבילו

לא פוש (מתחת ל-80), גם אם יש הרוגים או "BREAKING":
- עוד תקיפה בלחימה מתמשכת (אוקראינה-רוסיה, עזה, לבנון) עם מספר הרוגים "רגיל" לאותה מלחמה
- פוליטיקה שגרתית, מו"מ קואליציוני, הצבעות בקונגרס/כנסת, הצהרות, מעצרים, משפטים, חקירות
- תאונות דרכים, רצח בודד, אירועים מקומיים בחו"ל
- עדכון או פרט חדש לאירוע שכבר דווח

ציון urgency 0-100:  97+ = אירוע ענק שמשנה את היום ·  90-96 = חריג ודחוף מאוד ·  70-89 = חשוב אבל לא פוש ·  מתחת = שגרה.
event: מזהה קצר באנגלית לאירוע (למשל "kyiv-drone-strike-german-embassy"). שני מועמדים על אותו אירוע מקבלים אותו event.
already_sent = true אם זה אותו אירוע כמו אחד מאלה שכבר נשלחו (גם אם בניסוח אחר או עם פרטים חדשים):
{already}

החזר JSON בלבד: רשימה של אובייקטים
[{{"id": "c0", "source_words": "4-6 מילים ראשונות מהכותרת המקורית, מילה במילה", "urgency": 0, "already_sent": false, "event": "short-slug", "headline": "כותרת עברית קצרה עד 10 מילים", "what": "שורה אחת בעברית: מה קרה, רק לפי הכותרות"}}]
החזר אובייקט אחד לכל מועמד, עם ה-id שלו בדיוק כפי שמופיע בסוגריים המרובעים. אל תמציא פרטים שלא בכותרות.

המועמדים:
""" + "\n".join(lines)
    last = None
    for model in JUDGE_MODELS:
        try:
            r = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                params={"key": brief.GEMINI_KEY}, timeout=90, json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.1, "maxOutputTokens": 4000,
                                         "responseMimeType": "application/json"}})
            data = r.json()
            parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
            text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
            if not text:
                raise ValueError(f"no text (status {r.status_code})")
            res = json.loads(re.sub(r"^```(json)?|```$", "", text.strip()).strip())
            return res if isinstance(res, list) else res.get("items", []), model
        except Exception as e:
            last = f"{model}: {e}"
            time.sleep(2)
    raise RuntimeError(last)


def fmt(c, v):
    esc = brief.esc
    when = brief.hhmm(c["first"]) if c["first"] else ""
    links = []
    for it in c["items"][:3]:
        links.append(f'<a href="{brief.html.escape(it["link"], quote=True)}">{esc(it["src"].split(" · ")[0])}</a>')
    return (f"🚨 <b>{esc(v.get('headline') or c['rep']['title'][:120])}</b>\n"
            f"{esc(v.get('what', ''))}\n"
            f"<i>{len(c['sources'])} מקורות · {when}</i>  " + " · ".join(links))


def main():
    args = sys.argv[1:]
    dry = "--dry" in args
    now = dt.datetime.now()
    quiet = now.hour >= QUIET_HOURS[0] or now.hour < QUIET_HOURS[1]
    threshold = QUIET_THRESHOLD if quiet else DAY_THRESHOLD
    if "--threshold" in args:
        threshold = int(args[args.index("--threshold") + 1])
    if "--window" in args:   # לבדיקה: להסתכל אחורה יותר משעה
        global WINDOW_MIN
        WINDOW_MIN = int(args[args.index("--window") + 1])

    s = load_state()
    sent_today = [x for x in s["sent"] if x["t"][:10] == now.strftime("%Y-%m-%d")]
    if len(sent_today) >= DAILY_CAP and not dry:
        return   # הגענו לתקרה היומית — שקט עד מחר

    clusters = brief.cluster(gather(), threshold=0.3)
    cands = candidates(clusters)
    new = [c for c in cands if signature(c) not in s["judged"]] if not dry else cands
    if not new:
        if dry:
            print("אין מועמדים בשעה האחרונה")
        return

    try:
        verdicts, model = judge(new, s["sent"])
    except Exception as e:
        log(f"judge failed: {e}")
        return

    stamp = now.isoformat(timespec="seconds")
    best = []
    for v in verdicts:
        try:
            c = new[int(str(v["id"]).lstrip("cC"))]
        except Exception:
            continue
        # בדיקת התאמה: המילים שהמודל ציטט חייבות להופיע באחת הכותרות של המועמד, אחרת הוא התבלבל במספרים
        echo = brief.words(v.get("source_words", ""))
        pool = set().union(*(brief.words(i["title"]) for i in c["items"]))
        if not echo or len(echo & pool) < max(1, len(echo) // 2):
            if dry:
                print(f"  ⚠️ דילוג: התאמה לא ודאית ({v.get('id')}: {v.get('source_words')})")
            continue
        score = int(v.get("urgency", 0))
        s["judged"][signature(c)] = {"t": stamp, "score": score}
        if dry:
            print(f"{score:3d} {'(כבר נשלח) ' if v.get('already_sent') else ''}| {len(c['sources'])} מקורות | {v.get('headline')} | {c['rep']['title'][:80]}")
        # חסימה כפולה: גם Gemini וגם דמיון מילים מול מה שכבר נשלח
        dup = v.get("already_sent") or any(
            brief.jaccard(c["words"] if "words" in c else brief.words(c["rep"]["title"]), set(x["words"])) >= 0.3
            for x in s["sent"])
        if score >= threshold and not dup:
            best.append((score, c, v))

    # אירוע אחד = פוש אחד: מאותו event לוקחים רק את הציון הגבוה, ובכל ריצה שולחים לכל היותר אחד
    best.sort(key=lambda x: -x[0])
    seen_events, unique = {x.get("event") for x in s["sent"]}, []
    for b in best:
        ev = b[2].get("event") or signature(b[1])
        if ev in seen_events:
            continue
        seen_events.add(ev)
        unique.append(b)
    room = min(DAILY_CAP - len(sent_today), 1)
    best = unique
    for score, c, v in best[:max(room, 0)]:
        msg = fmt(c, v)
        if dry:
            print("\n--- היה נשלח ---\n" + msg)
            continue
        for cid in RECIPIENTS:
            r = requests.post(f"https://api.telegram.org/bot{brief.BOT_TOKEN}/sendMessage", timeout=30, data={
                "chat_id": cid, "parse_mode": "HTML", "disable_web_page_preview": "true", "text": msg}).json()
            if not r.get("ok"):
                log(f"send failed: {r.get('description')}")
        s["sent"].append({"t": stamp, "headline": v.get("headline", ""), "score": score, "event": v.get("event", ""),
                          "words": sorted(brief.words(c["rep"]["title"]))})
        log(f"SENT score={score} quiet={quiet} | {v.get('headline')}")

    if not dry:
        save_state(s)
    log(f"checked {len(new)} new candidates ({model}), top={max((int(v.get('urgency', 0)) for v in verdicts), default=0)}, threshold={threshold}, sent={len(best[:max(room, 0)]) if not dry else 0}")


if __name__ == "__main__":
    main()
