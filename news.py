#!/usr/bin/env python3
"""EV news teller: collect electric vehicle news from RSS feeds and build one web page.

    python news.py            collect once and write site/index.html
    python news.py --open     the same, then open the page in your browser
    python news.py --watch    keep collecting every 5 minutes

Needs Python 3.9 or newer and nothing else. The outlets are in feeds.json. An outlet marked
"only_ev" covers other subjects too, so only its electric vehicle stories are kept.
"""
import argparse
import html
import json
import re
import sys
import time
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
KEEP_HOURS = 7 * 24      # stories older than this are dropped
MAX_PER_FEED = 40        # newest entries taken from each feed
MAX_FEED_BYTES = 8_000_000
SUMMARY_CHARS = 260
MERGE_HOURS = 72         # alike headlines further apart than this are separate stories

# What counts as electric vehicle news. EV and its relatives must be in capitals.
EV = re.compile(
    r"\b(?:[BP]H?)?EVs?\b|\b(?i:"
    r"(?:electric|battery[- ]powered)[- ](?:\w+[- ]){0,2}?(?:vehicle|car|suv|sedan|hatchback|scooter|bike|motorcycle|"
    r"motorbike|two[- ]wheeler|three[- ]wheeler|rickshaw|bus|buse|truck|van|pickup|mobility|crossover)s?|"
    r"e-?(?:scooter|bike|rickshaw|bus|buse|truck|mobility|2w|3w)s?|electric mobility|plug-in hybrids?|"
    r"tesla|cybertruck|rivian|polestar|ola electric|ather(?: energy)?|bharat charge|pm e-drive|"
    r"solid-state batter(?:y|ies)|charging (?:station|network|point|hub)s?|superchargers?)\b")

# A story gets every topic whose words appear in it. Order is the order on the page.
TOPICS = {
    "Cars": r"cars?|suvs?|sedans?|hatchbacks?|crossovers?|pickups?|cybertruck|model [3ysx]|test drive|facelift",
    "Two & three wheelers": r"scooters?|e-?bikes?|motorcycles?|motorbikes?|bikes?|two[- ]wheelers?|three[- ]wheelers?|"
                            r"e?-?rickshaws?|e2w|e3w|ola electric|ather",
    "Buses & trucks": r"bus|buses|e-?bus(?:es)?|trucks?|e-?trucks?|vans?|lorr(?:y|ies)|semi|fleets?",
    "Batteries": r"batter(?:y|ies)|lithium|solid-state|sodium-ion|lfp|cells?|gigafactor(?:y|ies)|catl|recycling",
    "Charging": r"charg(?:er|ers|ing)|superchargers?|swapping|chademo|nacs|ccs2?|v2g|vehicle-to-grid",
    "Policy": r"polic(?:y|ies)|subsid(?:y|ies)|tariffs?|tax|taxes|gst|incentives?|government|ministry|minister|"
              r"mandates?|regulat(?:ion|ions|or|ors)|fame|pm e-drive|pli|zev|emissions?",
    "Business": r"sales|deliver(?:y|ies)|registrations|profits?|revenue|ipo|shares?|stock|funding|invest(?:s|ment|ments|or|ors)?|"
                r"raises|earnings|quarter|market share|layoffs?|crore|billion|million",
}
TOPICS = {name: re.compile(rf"\b(?:{pattern})\b", re.I) for name, pattern in TOPICS.items()}
INDIA = re.compile(
    r"\b(?:India|Indian|Delhi|Mumbai|Bengaluru|Bangalore|Chennai|Hyderabad|Pune|Maharashtra|Karnataka|Gujarat|"
    r"Tamil Nadu|Kerala|Uttar Pradesh|Mahindra|Tata Motors|Ola Electric|Ather|TVS|Bajaj|Hero MotoCorp|Vida|crore|lakh)\b")

STOPWORDS = set(
    "a an the and or but of to in on at for from by with as is are was were be been has have had "
    "it its his her their he she they after before over amid into out up down not no new says say "
    "said will would could may can how why what who when where this that than about more "
    "live updates update latest news video watch".split()
)


# ---------- choosing stories and topics ----------

def topics_for(text, region):
    found = ["India"] if region == "India" or INDIA.search(text) else []
    return found + [name for name, pattern in TOPICS.items() if pattern.search(text)]


# ---------- reading feeds ----------

def fetch(url):
    request = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; NewsTeller/1.0; RSS reader)",
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*;q=0.5",
    })
    with urllib.request.urlopen(request, timeout=20) as response:
        data = response.read(MAX_FEED_BYTES + 1)
    if len(data) > MAX_FEED_BYTES:
        raise ValueError("feed is too large")
    return data


def local(tag):
    """'{http://namespace}title' -> 'title'"""
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def clean(text):
    text = html.unescape(text or "")
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", text)
    text = re.sub(r"</?[a-zA-Z][^>]*>|<!--.*?-->", " ", text, flags=re.S)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def shorten(text):
    """Keep about two sentences, cut at a word."""
    text = re.sub(r"\s*(The post .+ appeared first on .+|Continue reading\W*|Read more\W*)$", "", text)
    sentences = re.split(r"(?<=[.!?।])\s+(?=[^a-z])", text)
    short = sentences[0]
    for sentence in sentences[1:]:
        if len(short) >= 80 or len(short) + len(sentence) > SUMMARY_CHARS:
            break
        short += " " + sentence
    if len(short) > SUMMARY_CHARS:
        short = short[:SUMMARY_CHARS].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"
    return short


def parse_date(text):
    text = (text or "").strip()
    if not text:
        return None
    try:
        date = parsedate_to_datetime(text)
    except (ValueError, TypeError, IndexError):
        try:
            date = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    return date.timestamp()


def parse_feed(data, feed, now):
    """Read RSS 2.0, RSS 1.0 (RDF) and Atom."""
    root = ET.fromstring(data.lstrip())
    items, entries = [], 0
    for node in root.iter():
        if local(node.tag) not in ("item", "entry"):
            continue
        fields, link = {}, ""
        for child in node:
            name = local(child.tag)
            if name == "link":
                href = child.get("href")
                if href and child.get("rel", "alternate") == "alternate":
                    link = link or href
                elif child.text:
                    link = link or child.text
            elif name not in fields:
                fields[name] = "".join(child.itertext())
        title, link = clean(fields.get("title")), link.strip()
        if not title or not re.match(r"https?://", link):
            continue
        entries += 1
        body = clean(fields.get("description") or fields.get("summary")
                                or fields.get("encoded") or fields.get("content"))
        text = f"{title}. {body[:600]}"
        if feed.get("only_ev") and not EV.search(text):
            continue
        summary = shorten(body)
        if summary.lower() == title.lower():
            summary = ""
        when = next((d for d in map(parse_date, (
            fields.get("pubdate"), fields.get("published"),
            fields.get("date"), fields.get("updated"))) if d), None)
        items.append({
            "title": title, "link": link, "summary": summary,
            "source": feed["source"], "topics": topics_for(text, feed.get("region")),
            "time": min(when, now) if when else now, "dated": bool(when),
        })
    if not entries:
        raise ValueError("no stories in the feed")
    items.sort(key=lambda item: -item["time"])
    return items[:MAX_PER_FEED]


def collect(feeds, now):
    def one(feed):
        try:
            return parse_feed(fetch(feed["url"]), feed, now), None
        except Exception as error:  # one broken outlet must not stop the others
            return [], f"{type(error).__name__}: {error}"

    items, failed = [], []
    with ThreadPoolExecutor(max_workers=12) as pool:
        for feed, (found, error) in zip(feeds, pool.map(one, feeds)):
            print(f"  {'FAILED' if error else 'ok':6} {feed['source']}: "
                  f"{error or str(len(found)) + ' stories'}")
            items += found
            if error:
                failed.append(feed["source"])
    return items, failed


# ---------- merging duplicates ----------

def words(title):
    found = re.findall(r"[^\W_]+", re.sub(r"['’]s\b", "", title.lower()))
    return {w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w
            for w in found if w not in STOPWORDS and (len(w) > 1 or w.isdigit())}


def same_story(a, b):
    shared = len(a & b)
    return (a == b and shared > 0) or (shared >= 3 and shared / len(a | b) >= 0.45)


def merge(items):
    """Group the same story from several outlets, newest group first."""
    groups = []
    for item in sorted(items, key=lambda i: -i["time"]):
        w = words(item["title"])
        for group in groups:
            if any(item["link"] == m["link"] for m in group["members"]) or (
                    group["members"][0]["time"] - item["time"] < MERGE_HOURS * 3600
                    and same_story(w, group["words"])):
                group["members"].append(item)
                break
        else:
            groups.append({"words": w, "members": [item]})

    stories = []
    for group in groups:
        members = group["members"]
        lead = next((m for m in members if m["summary"]), members[0])
        links = {}
        for m in [lead] + members:
            links.setdefault(m["source"], m["link"])
        stories.append({
            "title": lead["title"], "summary": lead["summary"],
            "time": int(members[0]["time"]) if members[0]["dated"] else None,
            "topics": [t for t in ["India", *TOPICS] if any(t in m["topics"] for m in members)],
            "links": [{"source": s, "url": u} for s, u in links.items()],
        })
    return stories


# ---------- building the page ----------

def write(path, text):
    """Replace the file in one step, so a reader never sees half a page."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def build(feeds_file, out, state_file):
    now = time.time()
    feeds = json.loads(feeds_file.read_text(encoding="utf-8"))
    print(f"Collecting from {len(feeds)} feeds...")
    fresh, failed = collect(feeds, now)
    if not fresh:
        print("No feed answered, so the old page was left as it is. Check the internet connection.")
        return False

    try:
        old = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = []
    listed = {f["source"] for f in feeds}
    known = {i["link"]: i for i in old if i["source"] in listed}
    for item in fresh:
        key = item["link"]
        if not item["dated"] and key in known:
            item["time"] = known[key]["time"]  # keep the time it was first seen
        known[key] = item
    items = [i for i in known.values() if now - i["time"] < KEEP_HOURS * 3600]

    stories = merge(items)
    data = {"built": int(now), "feeds": len(feeds), "failed": failed,
            "topics": ["India", *TOPICS], "stories": stories}
    # "<" is escaped so that no headline can close the script tag
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    write(out.with_name("news.json"), payload)  # an open page checks this file for new stories
    template = (HERE / "template.html").read_text(encoding="utf-8")
    write(out, template.replace("/*NEWS_DATA*/null", payload))
    write(state_file, json.dumps(items, ensure_ascii=False))
    print(f"{len(stories)} stories from {len(feeds) - len(failed)} of {len(feeds)} feeds -> {out}")
    return True


def main():
    parser = argparse.ArgumentParser(description="Collect EV news and build the page.")
    parser.add_argument("--open", action="store_true", help="open the page when it is ready")
    parser.add_argument("--watch", action="store_true", help="keep running and collect again and again")
    parser.add_argument("--minutes", type=int, default=5, help="minutes between runs with --watch")
    parser.add_argument("--feeds", type=Path, default=HERE / "feeds.json")
    parser.add_argument("--out", type=Path, default=HERE / "site" / "index.html")
    parser.add_argument("--state", type=Path, default=HERE / "data" / "stories.json")
    args = parser.parse_args()

    ok = build(args.feeds, args.out, args.state)
    if args.open and args.out.exists():
        webbrowser.open(args.out.resolve().as_uri())
    while args.watch:
        print(f"Next run in {args.minutes} minutes. Press Ctrl+C to stop.")
        time.sleep(max(args.minutes, 5) * 60)
        try:
            build(args.feeds, args.out, args.state)
        except Exception as error:
            print(f"This run failed and will be tried again: {error}")
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        pass
