"""캘린더에 입력되기 전의 새 컨텐츠를 직접 모은다. 만든 항목은 캘린더 항목과 같은 모양이라 화면에서 똑같이 보인다.

- 유튜브 채널: 아래 CHANNELS의 공개 피드(RSS)에서 새 영상을 받는다.
- 갤러리 자료탭: 새 글 본문에 걸린 유튜브·인스타·X·틱톡 링크를 꺼낸다(처음 보는 채널에 나온 영상도 여기서 잡힘).
캘린더에 같은 링크가 올라오면 build.py가 여기 것을 빼고 캘린더 것만 남긴다(merge).
찾은 것은 .cache/direct.json에 쌓는다. 한 곳이 막혀도 저장된 것과 나머지로 계속 간다.
"""
import concurrent.futures as cf
import html
import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import gallery

CACHE_FILE = Path(__file__).parent / ".cache" / "direct.json"
KST = timezone(timedelta(hours=9))
SINCE = "2026-12-01"  # 이 날 이후 것만. 그 전은 캘린더에 이미 다 있다
POSTS_PER_RUN = 60    # 한 번에 읽는 갤러리 글 수(디시가 막지 않게 천천히)
NET_ERRORS = (OSError, http.client.HTTPException, ValueError)

# (채널 ID, 목록에 쓸 이름, 전부 넣을지). 전부가 아니면 제목·설명에 프로미스나인이나 멤버 이름이 있는 영상만 넣는다.
CHANNELS = [
    ("UCXbRURMKT3H_w8dT-DWLIxA", "공식 유튜브", True),
    ("UCeUJ8B3krxw8zuDi19AlhaA", "스프 : 스튜디오 프로미스나인", True),
    ("UCEuVdpLKSyjQLFRT1kWd_4A", "방판소녀들", False),
    ("UCwx6n_4OcLgzAGdty0RWCoA", "워크돌", False),
    ("UCnGIaLM4P4tJ9cddnEzL44A", "일팔케이", False),
]
FULL_NAMES = {"이새롬": "새롬", "송하영": "하영", "장규리": "규리", "박지원": "지원", "노지선": "지선",
              "이서연": "서연", "이채영": "채영", "이나경": "나경", "백지헌": "지헌"}
MENTION = re.compile("프로미스\\s?나인|fromis|프나|" + "|".join(FULL_NAMES), re.I)

YOUTUBE = r"(?:www\.|m\.)?(?:youtube\.com/(?:watch\?(?:[\w=&%-]*&)?v=|shorts/|embed/|live/)|youtu\.be/)[\w-]{11}"
OTHERS = (r"(?:www\.)?instagram\.com/(?:[\w.]+/)?(?:p|reel)/[\w-]+|(?:www\.|m\.)?(?:x|twitter)\.com/\w+/status/\d+"
          r"|(?:www\.)?tiktok\.com/@[\w.]+/video/\d+")
LINK = re.compile(f"https?://(?:{YOUTUBE}|{OTHERS})")
X_POST = re.compile(r"[공일]\s?[Xx](?![a-z])|공트|트위터|트윗|(?<![A-Za-z])X(?![A-Za-z])")


def same_key(url):
    """주소 모양이 달라도(shorts·embed, /video/1, ?hl=ko …) 같은 게시물이면 같은 키."""
    for name, pattern in (("yt", r"(?:youtu\.be/|youtube\.com/(?:.*[?&]v=|shorts/|live/|embed/))([\w-]{11})"),
                          ("ig", r"instagram\.com/(?:[\w.]+/)?(?:p|reel|reels|tv)/([\w-]+)"),
                          ("x", r"(?:x|twitter)\.com/.*?status(?:es)?/(\d+)"),
                          ("tt", r"tiktok\.com/.*?video/(\d+)")):
        m = re.search(pattern, url)
        if m:
            return f"{name}:{m.group(1)}"
    return re.sub(r"^https?://(www\.|m\.)?", "", url).rstrip("/")


def clean_url(url):
    """유튜브는 보통 보기 주소로(embed 주소는 전체 화면 플레이어만 떠서)."""
    key = same_key(url)
    return "https://www.youtube.com/watch?v=" + key[3:] if key.startswith("yt:") else url


def get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": gallery.UA, "Accept-Language": "ko-KR,ko;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def load():
    try:
        state = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    return {k: state.get(k, {}) for k in ("videos", "posts", "titles")}


def save(state):
    """한 줄에 하나씩 → 새로 생긴 것만 커밋 차이로 남는다."""
    CACHE_FILE.parent.mkdir(exist_ok=True)
    parts = []
    for name, table in state.items():
        lines = ",\n".join(f"{json.dumps(k)}:{json.dumps(table[k], ensure_ascii=False)}" for k in sorted(table))
        parts.append(f"{json.dumps(name)}: {{\n{lines}\n}}")
    CACHE_FILE.write_text("{\n" + ",\n".join(parts) + "\n}\n", encoding="utf-8")


def members_in(text):
    """제목·설명에서 찾은 멤버. '지원'처럼 흔한 말은 성까지 있거나 해시태그일 때만 멤버로 본다."""
    return [m for full, m in FULL_NAMES.items() if full in text or re.search(rf"#{m}(?![가-힣])", text)]


def read_feed(xml, everything):
    """유튜브 피드 → {영상 ID: [한국 날짜, 제목, 멤버]}"""
    out = {}
    for entry in re.findall(r"<entry>(.*?)</entry>", xml, re.S):
        def tag(name):
            m = re.search(rf"<{name}>(.*?)</{name}>", entry, re.S)
            return html.unescape(m.group(1)).strip() if m else ""
        vid, title, published = tag("yt:videoId"), tag("title"), tag("published")
        text = title + "\n" + tag("media:description")
        if not (vid and published) or not (everything or MENTION.search(text)):
            continue
        day = datetime.fromisoformat(published).astimezone(KST).date().isoformat()
        if day >= SINCE:
            out[vid] = [day, title, members_in(text)]
    return out


def update_channels(videos):
    failed = 0
    for channel, label, everything in CHANNELS:
        try:
            xml = get("https://www.youtube.com/feeds/videos.xml?channel_id=" + channel)
            found = read_feed(xml, everything)
        except NET_ERRORS as err:
            failed += 1
            print(f"유튜브 '{label}' 피드를 못 받음 ({err})")
            continue
        # 피드가 다루는 기간인데 피드에 없으면 내려간 영상이다
        oldest = min((v[0] for v in read_feed(xml, True).values()), default="9999")
        for vid in [v for v, info in videos.items() if info[0] == label and info[1] > oldest and v not in found]:
            del videos[vid]
        for vid, info in found.items():
            videos[vid] = [label, *info]
    if failed == len(CHANNELS):
        print("::warning::유튜브 채널 피드를 하나도 못 받음 — 저장된 것만 씀")


def links_in(page, title):
    """글 본문에 걸린 링크들. X 링크는 제목이 X 글일 때만(팬 계정 출처 표시를 넣지 않으려고)."""
    start = page.find('class="write_div"')
    if start < 0:
        return []
    ends = [i for i in (page.find(mark, start) for mark in ('class="appending_file', 'class="btn_recommend_box')) if i > 0]
    body = page[start:min(ends, default=start + 60000)]
    out = {}
    for url in LINK.findall(urllib.parse.unquote(html.unescape(body))):
        key = same_key(url)
        if key.startswith("x:") and not X_POST.search(title):
            continue
        if not key.startswith("yt:") and gallery.NOTICE.search(title):
            continue  # 공지·티켓 안내
        out.setdefault(key, clean_url(url))
    return list(out.values())


def update_posts(known, posts):
    """아직 안 읽은 갤러리 글의 본문에서 링크를 꺼낸다. 새 글부터."""
    now = datetime.now(KST)
    todo = [no for no in sorted(posts, key=int, reverse=True) if posts[no][0] >= SINCE and no not in known]
    for no in todo[:POSTS_PER_RUN]:
        posted, title = posts[no][:2]
        try:
            page = gallery.fetch(gallery.VIEW_URL.format(no))
        except urllib.error.HTTPError as err:
            if err.code in (404, 410):
                known[no] = []  # 지워진 글
                continue
            print(f"갤러리 글을 못 받음 ({err}) — 나머지는 다음에")
            break
        except NET_ERRORS as err:
            print(f"갤러리 글을 못 받음 ({err}) — 나머지는 다음에")
            break
        if not page:
            print("디시가 잠시 막힘 — 나머지 갤러리 글은 다음에")
            break
        found = links_in(page, title)
        # 막 올라온 글은 링크가 나중에 붙기도 해서, 링크가 없으면 몇 시간은 다시 본다
        age = now - datetime.strptime(posted, "%Y-%m-%d %H:%M").replace(tzinfo=KST)
        if found or age > timedelta(hours=3):
            known[no] = found
        time.sleep(1.5)


def fetch_title(url):
    """링크에 보여 줄 제목. 없어진 게시물이면 None, 잠깐의 오류면 예외."""
    key = same_key(url)
    try:
        if key.startswith("yt:"):
            j = json.loads(get("https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(url, safe="")))
            return j.get("title") or ""
        if key.startswith("x:"):
            j = json.loads(get("https://api.fxtwitter.com/i/status/" + key[2:]))
            return re.sub(r"\s+", " ", re.sub(r"https?://\S+", "", (j.get("tweet") or {}).get("text") or "")).strip()[:120]
    except urllib.error.HTTPError as err:
        if err.code in (400, 404):
            return None
        if err.code in (401, 403):  # 퍼가기를 막은 영상 등 — 볼 수는 있다
            return ""
        raise
    return ""


def update_titles(titles, state):
    urls = {same_key(u): u for links in state["posts"].values() for u in links}
    todo = {k: u for k, u in urls.items() if k not in titles and k[3:] not in state["videos"]}

    def one(item):
        try:
            return item[0], {"t": fetch_title(item[1])}
        except NET_ERRORS:
            return item[0], None  # 다음 빌드 때 다시

    with cf.ThreadPoolExecutor(4) as ex:
        for key, got in ex.map(one, todo.items()):
            if got:
                titles[key] = got["t"]


def update(posts):
    state = load()
    update_channels(state["videos"])
    update_posts(state["posts"], posts)
    update_titles(state["titles"], state)
    save(state)
    return state


def merge(events, state, posts, platform):
    """events(캘린더·아카이브·갤러리 사진 글)에 직접 찾은 링크를 더한다. 이미 있는 링크는 넣지 않는다."""
    seen = {same_key(l["u"]) for e in events for l in e["l"]}
    photo = {same_key(l["u"]): e for e in events for l in e["l"] if l["p"] == "gallery"}
    out = list(events)

    def link(url, title):
        l = {"u": url, "t": title, "p": platform(url)}
        key = same_key(url)
        if key.startswith("yt:"):
            l["y"] = key[3:]
        return l

    # 유튜브 채널: 캘린더처럼 같은 채널·같은 날 영상은 한 항목으로
    groups = {}
    for vid, (label, day, title, members) in sorted(state["videos"].items()):
        if "yt:" + vid in seen:
            continue
        seen.add("yt:" + vid)
        e = groups.setdefault((day, label), {"d": day, "s": label, "n": "", "l": [], "m": set()})
        e["l"].append(link("https://www.youtube.com/watch?v=" + vid, title))
        e["m"].update(members)
    for e in groups.values():
        found = e.pop("m")
        names = [m for m in gallery.MEMBERS if m in found]
        if names:
            e["m"] = " ".join(names)
        out.append(e)

    # 갤러리 글: 사진 글이면 그 항목에 링크를 붙이고, 영상 글이면 새 항목으로
    for no in sorted(state["posts"], key=int):
        if no not in posts:
            continue
        posted, title = posts[no][:2]
        links = []
        for url in state["posts"][no]:
            key = same_key(url)
            text = state["titles"].get(key, "")
            if key in seen or text is None:
                continue
            seen.add(key)
            links.append(link(url, text))
        if not links:
            continue
        own = photo.get(same_key(gallery.VIEW_URL.format(no)))
        if own:
            own["l"] = links + own["l"]
            continue
        e = {"d": gallery.content_date(title, posted), "s": gallery.clean_title(title), "n": "", "l": links}
        names = gallery.members_of(title)
        names += [m for m in members_in(" ".join(l["t"] for l in links)) if m not in names]
        if names:
            e["m"] = " ".join(names)
        out.append(e)
    return out
