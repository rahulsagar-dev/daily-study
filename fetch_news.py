"""Collects news and words into data.json. GitHub runs this every morning."""
import datetime, html, json, os, pathlib, re, time
import urllib.parse, urllib.request, urllib.robotparser
import xml.etree.ElementTree as ET

AGENT = "DailyStudyBot/1.0 (personal study app)"
HINDU = "https://www.thehindu.com/"
TOI = "https://timesofindia.indiatimes.com/rssfeeds/"
# (publisher, feed address, section used when no keyword matches)
FEEDS = [
    ("The Hindu", HINDU + "news/national/feeder/default.rss", "National and Polity"),
    ("The Hindu", HINDU + "news/international/feeder/default.rss", "Defence and International"),
    ("The Hindu", HINDU + "business/feeder/default.rss", "Economy and Business"),
    ("The Hindu", HINDU + "sci-tech/feeder/default.rss", "Science and Technology"),
    ("The Hindu", HINDU + "sport/feeder/default.rss", "Sports"),
    ("Indian Express", "https://indianexpress.com/section/india/feed/", "National and Polity"),
    ("Times of India", TOI + "-2128936835.cms", "National and Polity"),
    ("BusinessLine", "https://www.thehindubusinessline.com/economy/feeder/default.rss", "Economy and Business"),
    ("The Hindu", HINDU + "opinion/editorial/feeder/default.rss", "Editorials"),
    ("PIB", "https://www.pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Regid=3", "National and Polity"),
]
# The reader's own format, most important first
SECTIONS = {
    "National and Polity": "central government schemes, new boards or missions, major bills, elections to "
                           "constitutional offices, landmark Supreme Court rulings",
    "Economy and Business": "Union Budget targets, GDP or inflation figures, RBI policy such as repo rate "
                            "or liquidity, FDI changes, major sector reforms",
    "Reports, Indices and Environment": "global or national rankings and indices, wildlife or forest counts, "
                                        "sustainability reports, climate milestones",
    "Appointments and Obituaries": "heads of important bodies, governors, service chiefs, international "
                                   "leaders, deaths of prominent people",
    "Awards and Honours": "Padma, Bharat Ratna, National Film Awards, Nobel and major state or "
                          "international honours",
    "Defence and International": "military exercises, summits, treaties, India's neighbours and global ties",
    "Science and Technology": "ISRO and space missions, AI and digital public infrastructure, biotech and "
                              "health breakthroughs",
    "Sports": "winners of major tournaments, Indian medals and titles, hosting rights (not match reports)",
    "Editorials": "newspaper editorials on national or international issues",
}
GENERAL = {"National and Polity", "Defence and International"}  # mixed feeds that need checking
RULES = [
    ("Awards and Honours", r"padma|bharat ratna|nobel|award|honou?red|prize"),
    ("Appointments and Obituaries", r"appoint(ed|s|ment)|sworn in|takes charge|passes away|dies at"),
    ("Reports, Indices and Environment", r"index|ranking|report|census|wildlife|forest|climate|emission|tiger|species"),
    ("Defence and International", r"military|navy|army|air force|exercise|summit|treaty|bilateral|defence"),
    ("Science and Technology", r"isro|satellite|space|artificial intelligence|vaccine|quantum|biotech"),
    ("Economy and Business", r"rbi|gdp|inflation|repo|budget|fdi|gst|fiscal|sebi"),
    ("National and Polity", r"supreme court|cabinet|parliament|bill|scheme|mission|election commission"),
]
SKIP = re.compile(r"\b(murder|killed|killing|stabbed|assault|suicide|rape|arrested|robbery|theft|accident|gossip|box office|bollywood|"
                  r"actor|actress|trailer|sensex|nifty|stocks?|share price|horoscope)\b", re.I)
PER_SECTION, KEEP_DAYS, WORDS_PER_DAY = 8, 7, 8  # stories per section per day
SEEDS = ("stubborn generous angry clever poor rich brave lazy talkative secret harmful praise "
         "criticise increase reduce hatred happy sad careful rude humble proud honest deceive "
         "calm noisy short lengthy clear confusing friendly hostile strict weak strong wasteful "
         "thrifty beginner expert shortage plenty").split()

# Any AI service with an "OpenAI compatible" chat address works
# The first service is the main one. The second (names ending _2) is the backup.
AI_SERVICES = [tuple(os.environ.get(name + end, "").strip() for name in ("AI_URL", "AI_MODEL", "AI_KEY"))
               for end in ("", "_2")]
AI_FAILS = [0, 0]  # failures in a row for each service
AI_LIMIT = 60  # most summaries to ask for in one run
ROBOTS = {}


def download(url, data=None, headers=None):
    request = urllib.request.Request(url, data=data, headers={"User-Agent": AGENT, **(headers or {})})
    with urllib.request.urlopen(request, timeout=120 if data else 30) as response:
        return response.read()


def clean(text):
    text = re.sub(r"<[^>]+>", " ", html.unescape(text or ""))
    return " ".join(html.unescape(text).split())


def short(text, limit=300):
    text = " ".join(re.split(r"(?<=[.!?])\s+", text)[:2])
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "..."


def section_for(title, fallback):
    for name, pattern in RULES:
        if re.search(rf"\b({pattern})\b", title, re.I):
            return name
    return fallback


def parse_feed(data, source, fallback):
    stories = []
    for item in ET.fromstring(data.strip()).findall("./channel/item"):
        title = clean(item.findtext("title"))
        link = (item.findtext("link") or "").strip()
        if title and link.startswith("http") and not SKIP.search(title):
            match = None if fallback == "Editorials" else section_for(title, None)
            stories.append({"title": title, "link": link, "source": source,
                            "section": match or fallback,
                            "sure": bool(match) or fallback not in GENERAL,
                            "what": short(clean(item.findtext("description")))})
    return stories


def allowed(url):
    """Respect each site's robots.txt rules."""
    parts = urllib.parse.urlparse(url)
    base = f"{parts.scheme}://{parts.netloc}"
    if base not in ROBOTS:
        rules = urllib.robotparser.RobotFileParser()
        try:
            rules.parse(download(base + "/robots.txt").decode("utf-8", "ignore").splitlines())
        except Exception:
            rules = None
        ROBOTS[base] = rules
    return ROBOTS[base] is not None and ROBOTS[base].can_fetch(AGENT, url)


def article_text(url):
    if not allowed(url):
        return ""
    page = download(url).decode("utf-8", "ignore")
    page = re.sub(r"(?is)<(script|style).*?</\1>", " ", page)
    paragraphs = [clean(p) for p in re.findall(r"(?is)<p\b[^>]*>(.*?)</p>", page)]
    return " ".join(p for p in paragraphs if len(p) > 60)[:6000]


def chat(service, prompt):
    """Send one request and return the JSON object in the reply."""
    url, model, key = service
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}]}).encode()
    reply = json.loads(download(url, body, {"Authorization": f"Bearer {key}",
                                            "Content-Type": "application/json"}))
    content = reply["choices"][0]["message"]["content"]
    return json.loads(content[content.index("{"):content.rindex("}") + 1])


def ask(service, title, text):
    guide = "\n".join(f"- {name}: {about}" for name, about in SECTIONS.items())
    prompt = ("You sort news for an SSC CGL and IB ACIO student. Sections:\n" + guide +
              "\nUse section \"Skip\" for local protests, party politics and statements, crime, "
              "celebrity news, stock prices, match reports, and anything unlikely to be asked in these exams. "
              "Use ONLY the article below. Reply with JSON only, in simple English: "
              '{"section": "one section name or Skip", "what": "2 short lines on what happened", "points": ["3 or 4 key facts"], '
              '"why": "1 line on why it matters for SSC CGL or IB ACIO"}. '
              f"Do not copy sentences.\n\nTitle: {title}\nArticle: {text}")
    result = chat(service, prompt)
    if result["section"] == "Skip":
        return {"section": "Skip"}
    if result["section"] not in SECTIONS:
        raise ValueError("unknown section")
    return {"section": result["section"], "what": str(result["what"]), "why": str(result["why"]),
            "points": [str(p) for p in result["points"]][:4]}


def working():
    """Services that are filled in and have not failed 3 times in a row."""
    return [i for i, service in enumerate(AI_SERVICES) if all(service) and AI_FAILS[i] < 3]


def ai_summary(title, text):
    for i in working():
        try:
            result = ask(AI_SERVICES[i], title, text)
            AI_FAILS[i] = 0
            return result
        except Exception as problem:  # never print the key
            AI_FAILS[i] += 1
            print(f"AI service {i + 1} failed: {problem}")
        finally:
            time.sleep(5)  # stay within free limits
    return None


def new_words(seen, today):
    words, start = [], today.toordinal() * WORDS_PER_DAY
    for turn in range(WORDS_PER_DAY * 2):
        if len(words) >= WORDS_PER_DAY:
            break
        seed = SEEDS[(start + turn) % len(SEEDS)]
        found = []
        query = urllib.parse.urlencode({"ml": seed, "md": "fd", "max": 80})
        try:
            results = json.loads(download("https://api.datamuse.com/words?" + query))
        except Exception as problem:
            print("Words failed:", problem)
            continue
        for item in results:
            word = item["word"]
            rate = next((float(t[2:]) for t in item.get("tags", []) if t.startswith("f:")), 0)
            if (word.isalpha() and word.islower() and len(word) >= 6 and word not in seen
                    and 0.05 <= rate <= 5 and item.get("defs")):
                found.append((word, item["defs"][0].partition("\t")[2]))
        if found:
            word, meaning = found[today.toordinal() % min(len(found), 10)]
            words.append({"word": word, "meaning": meaning, "like": seed, "date": today.isoformat()})
            seen.add(word)
    return words


def ai_vocabulary(used_words, used_answers, today):
    """Ask the AI for today's words and one word substitutions. Returns None if it cannot."""
    prompt = ("Make today's English vocabulary practice for SSC CGL: moderately difficult words of the "
              "kind asked in that exam, not everyday words. Reply with JSON only: "
              '{"words": [{"word": "", "pos": "Noun, Verb, Adjective or Adverb", "meaning": "simple English", "synonyms": ["3 words"], '
              '"antonyms": ["3 words"], "tone": "Positive, Negative or Neutral", "example": "one sentence"}], '
              '"oneword": [{"phrase": "the description", "word": "the single word"}]}. '
              "Give 12 words and 8 one word substitutions. Do not use any of these: "
              + ", ".join(sorted(used_words | used_answers)[-600:]))
    for i in working():
        try:
            result = chat(AI_SERVICES[i], prompt)
            words, ones = [], []
            for w in result["words"]:
                name = str(w["word"]).strip().lower()
                tone = str(w["tone"]).strip().capitalize()
                if name and name not in used_words and tone in ("Positive", "Negative", "Neutral"):
                    used_words.add(name)
                    words.append({"word": name, "pos": str(w["pos"]), "meaning": str(w["meaning"]), "tone": tone,
                                  "synonyms": [str(x) for x in w["synonyms"]][:4],
                                  "antonyms": [str(x) for x in w["antonyms"]][:4],
                                  "example": str(w["example"]), "date": today.isoformat()})
            for o in result["oneword"]:
                name = str(o["word"]).strip().lower()
                if name and name not in used_answers:
                    used_answers.add(name)
                    ones.append({"phrase": str(o["phrase"]), "word": name, "date": today.isoformat()})
            if words and ones:
                AI_FAILS[i] = 0
                return words[:WORDS_PER_DAY], ones[:5]
        except Exception as problem:
            AI_FAILS[i] += 1
            print(f"AI words from service {i + 1} failed: {problem}")
        time.sleep(5)
    return None


def update_vocabulary(old, today):
    words, ones = old.get("words", []), old.get("oneword", [])
    day = today.isoformat()
    if any(w["date"] == day and "pos" in w for w in words):
        return words, ones  # today's set is already there
    earlier = [w for w in words if w["date"] != day]
    made = ai_vocabulary({w["word"] for w in earlier}, {o["word"] for o in ones}, today)
    if made:
        return made[0] + earlier, made[1] + [o for o in ones if o["date"] != day]
    if len(earlier) == len(words):  # no AI: simple words without tone or antonyms
        words = new_words({w["word"] for w in words}, today) + words
    return words, ones


def main():
    path = pathlib.Path("data.json")
    old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5, minutes=30)))
    today = now.date()
    cutoff = (today - datetime.timedelta(days=KEEP_DAYS)).isoformat()
    stories = [s for s in old.get("stories", []) if s["date"] > cutoff]
    words, oneword = update_vocabulary(old, today)  # first, before news uses the AI limit
    skipped = old.get("skipped", [])
    known = {s["link"] for s in stories} | set(skipped)
    added, problems = {}, []

    for source, url, fallback in FEEDS:
        try:
            for story in parse_feed(download(url), source, fallback):
                if story["link"] not in known:
                    known.add(story["link"])
                    added.setdefault(story["section"], {}).setdefault(source, []).append(story)
        except Exception as problem:
            problems.append(source)
            print(f"Feed failed: {url} ({problem})")

    pools = []
    for name in SECTIONS:
        queues = list(added.get(name, {}).values())
        pool = []
        while any(queues):  # take turns between publishers
            pool += [q.pop(0) for q in queues if q]
        pools.append(pool[:PER_SECTION * 2])
    candidates = []
    while any(pools):  # take turns between sections, so each gets AI summaries
        candidates += [p.pop(0) for p in pools if p]

    count = {name: sum(1 for s in stories if s["date"] == today.isoformat() and s["section"] == name)
             for name in SECTIONS}
    fresh, calls = [], 0
    for story in candidates:
        if count.get(story["section"], 0) >= PER_SECTION:
            continue
        sure = story.pop("sure")
        story["date"] = today.isoformat()
        result = None
        if working() and calls < AI_LIMIT:
            try:
                text = article_text(story["link"])
                if len(text) > 500:  # too little text means blocked or subscriber only
                    calls += 1
                    result = ai_summary(story["title"], text)
            except Exception as problem:
                print("No AI summary:", story["link"], problem)
        if result and result["section"] == "Skip":
            skipped.append(story["link"])
            continue
        if result:
            story.update(result, ai=True)
        elif not sure:  # cannot tell whether it fits your format, so leave it out
            continue
        if count.get(story["section"], 0) < PER_SECTION:
            count[story["section"]] = count.get(story["section"], 0) + 1
            fresh.append(story)

    if not fresh and not stories:
        raise SystemExit("No news could be collected. See the messages above.")
    path.write_text(json.dumps({"updated": now.strftime("%d %b %Y, %I:%M %p"), "failed": sorted(set(problems)),
                                "stories": fresh + stories, "words": words, "oneword": oneword,
                                "skipped": skipped[-1000:]},
                               ensure_ascii=False), encoding="utf-8")
    print(f"Added {len(fresh)} stories, {sum(1 for s in fresh if s.get('ai'))} AI summaries. Failed feeds: {problems or 'none'}")


if __name__ == "__main__":
    main()