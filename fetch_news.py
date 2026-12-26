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
    ("PIB", "https://www.pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Regid=3", "National and Polity"),
]
RULES = [
    ("Awards and Honours", r"padma|bharat ratna|nobel|award|honou?red|prize"),
    ("Appointments and Obituaries", r"appoint(ed|s|ment)|sworn in|takes charge|passes away|dies at"),
    ("Reports, Indices and Environment", r"index|ranking|report|census|wildlife|forest|climate|emission|tiger|species"),
    ("Defence and International", r"military|navy|army|air force|exercise|summit|treaty|bilateral|defence"),
    ("Science and Technology", r"isro|satellite|space|artificial intelligence|vaccine|quantum|biotech"),
    ("Economy and Business", r"rbi|gdp|inflation|repo|budget|fdi|gst|fiscal|sebi"),
    ("National and Polity", r"supreme court|cabinet|parliament|bill|scheme|mission|election commission"),
]
SKIP = re.compile(r"\b(murder|killed|killing|stabbed|assault|suicide|rape|arrested|robbery|theft|accident|gossip|box office|bollywood|"                  r"actor|actress|trailer|sensex|nifty|stocks?|share price|horoscope)\b", re.I)
PER_SECTION, KEEP_DAYS, WORDS_PER_DAY = 8, 7, 8
SEEDS = ("stubborn generous angry clever poor rich brave lazy talkative secret harmful praise "
         "criticise increase reduce hatred happy sad careful rude humble proud honest deceive "
         "calm noisy short lengthy clear confusing friendly hostile strict weak strong wasteful "
         "thrifty beginner expert shortage plenty").split()

# Any AI service with an "OpenAI compatible" chat address works
# The first service is the main one. The second (names ending _2) is the backup.
AI_SERVICES = [tuple(os.environ.get(name + end, "").strip() for name in ("AI_URL", "AI_MODEL", "AI_KEY"))
               for end in ("", "_2")]
AI_FAILS = [0, 0]  # failures in a row for each service
AI_LIMIT = 40  # most summaries to ask for in one run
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
            stories.append({"title": title, "link": link, "source": source,
                            "section": section_for(title, fallback),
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


def ask(service, title, text):
    url, model, key = service
    prompt = ("Use ONLY the article below. Reply with JSON only, in simple English: "
              '{"what": "2 short lines on what happened", "points": ["3 or 4 key facts"], '
              '"why": "1 line on why it matters for SSC CGL or IB ACIO"}. '
              f"Do not copy sentences.\n\nTitle: {title}\nArticle: {text}")
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}]}).encode()
    reply = json.loads(download(url, body, {"Authorization": f"Bearer {key}",
                                               "Content-Type": "application/json"}))
    content = reply["choices"][0]["message"]["content"]
    result = json.loads(content[content.index("{"):content.rindex("}") + 1])
    return {"what": str(result["what"]), "why": str(result["why"]),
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


def main():
    path = pathlib.Path("data.json")
    old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5, minutes=30)))
    today = now.date()
    cutoff = (today - datetime.timedelta(days=KEEP_DAYS)).isoformat()
    stories = [s for s in old.get("stories", []) if s["date"] > cutoff]
    known = {s["link"] for s in stories}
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

    fresh = []
    for by_source in added.values():
        queues = list(by_source.values())
        picked = []
        while len(picked) < PER_SECTION and any(queues):  # take turns between publishers
            picked += [q.pop(0) for q in queues if q]
        fresh += picked[:PER_SECTION]

    calls = 0
    for story in fresh:
        story["date"] = today.isoformat()
        if working() and calls < AI_LIMIT:
            try:
                text = article_text(story["link"])
                if len(text) > 500:  # too little text means blocked or subscriber only
                    calls += 1
                    result = ai_summary(story["title"], text)
                    if result:
                        story.update(result, ai=True)
            except Exception as problem:
                print("No AI summary:", story["link"], problem)

    words = old.get("words", [])
    if not any(w["date"] == today.isoformat() for w in words):
        words = new_words({w["word"] for w in words}, today) + words

    if not fresh and not stories:
        raise SystemExit("No news could be collected. See the messages above.")
    path.write_text(json.dumps({"updated": now.strftime("%d %b %Y, %I:%M %p"), "failed": sorted(set(problems)),
                                "stories": fresh + stories, "words": words},
                               ensure_ascii=False), encoding="utf-8")
    print(f"Added {len(fresh)} stories, {sum(1 for s in fresh if s.get('ai'))} AI summaries. Failed feeds: {problems or 'none'}")


if __name__ == "__main__":
    main()
