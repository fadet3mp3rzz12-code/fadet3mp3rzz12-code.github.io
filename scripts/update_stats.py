"""
The "robot". GitHub runs this for free every few hours.

It refreshes the data block inside index.html (between /*DATA-START*/ and
/*DATA-END*/):
  - your newest YouTube upload (from the channel's public RSS feed)
  - your YouTube banner and icon (so the page matches if you change them)
  - follower counts for YouTube, YouTube Plays, Kick and Twitch

If any site blocks it, the old value is kept, so the page never breaks.
To set a number by hand, put it in manual_counts.json; that always wins.
"""
import json, re, datetime, urllib.request

YT_CHANNEL_ID = "UC0-S9Wju_WFwa4k0_gsOCaQ"
HANDLES = {
    "youtube":     "Twinblad3z",
    "youtube_alt": "twinbladeplays",
    "kick":        "twinblad3z",
    "twitch":      "twinblad3z",
}

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


def get(url, headers=None, data=None):
    h = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9",
         "Cookie": "CONSENT=YES+1; SOCS=CAI"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h, data=data)
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8", "ignore")


def to_number(text):
    """Turns '1.2K' or '3,401' into a number."""
    text = text.replace(",", "").strip().upper()
    mult = 1
    if text.endswith("K"): mult, text = 1_000, text[:-1]
    elif text.endswith("M"): mult, text = 1_000_000, text[:-1]
    return int(float(text) * mult)


def youtube_page(handle):
    return get(f"https://www.youtube.com/@{handle}")


def youtube_subs(html):
    m = re.search(r'([\d.,]+[KM]?) subscribers?', html)
    return to_number(m.group(1)) if m else None


def kick(handle):
    data = json.loads(get(f"https://kick.com/api/v2/channels/{handle}",
                          {"Accept": "application/json"}))
    return data.get("followers_count")


def twitch(handle):
    # Twitch's own public website uses this to show follower counts
    body = json.dumps({"query": 'query{user(login:"%s"){followers{totalCount}}}' % handle}).encode()
    data = json.loads(get("https://gql.twitch.tv/gql",
                          {"Client-Id": "kimne78kx3ncx6brgo4mv6wki5h1ko",
                           "Content-Type": "application/json"}, body))
    return data["data"]["user"]["followers"]["totalCount"]


def latest_video():
    xml = get(f"https://www.youtube.com/feeds/videos.xml?channel_id={YT_CHANNEL_ID}")
    entry = xml.split("<entry>", 1)[1]
    vid = re.search(r"<yt:videoId>([^<]+)", entry).group(1)
    title = re.search(r"<title>([^<]+)", entry).group(1)
    title = (title.replace("&amp;", "&").replace("&quot;", '"')
                  .replace("&#39;", "'").replace("&lt;", "<").replace("&gt;", ">"))
    published = re.search(r"<published>([^<]+)", entry).group(1)[:10]
    return {"id": vid, "title": title, "published": published}


def run(name, fn):
    try:
        result = fn()
        if result is None:
            print(f"MISS {name}: not found on page, kept old value")
        else:
            print(f"OK   {name}: {result if not isinstance(result, str) or len(result) < 80 else result[:80] + '...'}")
        return result
    except Exception as e:
        print(f"FAIL {name}: {e} (kept old value)")
        return None


page = open("index.html", encoding="utf-8").read()
m = re.search(r"/\*DATA-START\*/(.*?)/\*DATA-END\*/", page, re.S)
data = json.loads(m.group(1))

v = run("latest video", latest_video)
if v and re.fullmatch(r"[\w-]{11}", v["id"]):
    v["title"] = v["title"][:200]
    data["latest"] = v

main_html = run("youtube page", lambda: youtube_page(HANDLES["youtube"]))
if main_html:
    n = run("youtube", lambda: youtube_subs(main_html))
    if isinstance(n, int): data["counts"]["youtube"] = n
    av = re.search(r'(https://yt3\.googleusercontent\.com/[\w-]+)=s\d+-c-k', main_html)
    if av: data["avatar"] = av.group(1) + "=s400-c-k-c0x00ffffff-no-rj"
    bn = re.search(r'(https://yt3\.googleusercontent\.com/[\w-]+)=w\d+-fcrop64=([\w,]+)', main_html)
    if bn: data["banner"] = f"{bn.group(1)}=w2120-fcrop64={bn.group(2)}-k-c0xffffffff-no-nd-rj"

n = run("youtube_alt", lambda: youtube_subs(youtube_page(HANDLES["youtube_alt"])))
if isinstance(n, int): data["counts"]["youtube_alt"] = n

for key, fn in (("kick", kick), ("twitch", twitch)):
    n = run(key, lambda: fn(HANDLES[key]))
    if isinstance(n, int): data["counts"][key] = n

try:
    manual = json.load(open("manual_counts.json"))
except FileNotFoundError:
    manual = {}
for key, n in manual.items():
    if key in HANDLES and isinstance(n, int):
        data["counts"][key] = n
        print(f"HAND {key}: {n}")

data["updated"] = datetime.date.today().isoformat()
# Escape < > & so text from the internet (e.g. a video title) can never
# break out of the data block and run as code on the page.
safe_json = (json.dumps(data, indent=2, ensure_ascii=False)
             .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))
new_block = "/*DATA-START*/" + safe_json + "/*DATA-END*/"
page = page[:m.start()] + new_block + page[m.end():]
open("index.html", "w", encoding="utf-8").write(page)
