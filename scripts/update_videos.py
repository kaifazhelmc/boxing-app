#!/usr/bin/env python3
"""每日更新拳擊跟練的新影片清單（GitHub Actions 執行）。

做法（不需要 API 金鑰）：
1. 從 SEED_VIDEOS（已知好用的影片）找出它們的頻道 ID，存在 data/channels.json 快取
2. 讀每個頻道的公開 RSS（最新 15 部），只留 Switch 健身拳擊系列的完整跟練影片
3. 依標題判斷遊戲跟練與強度，確認片長至少 10 分鐘
4. 寫入 videos-new.json，App 打開時會自動合併

若設定了 repo secret YOUTUBE_API_KEY，會額外用 YouTube 搜尋找最近 30 天的新影片。
"""
import json, os, re, sys, time, unicodedata, urllib.request, urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "videos-new.json")
CH_CACHE = os.path.join(ROOT, "data", "channels.json")
KEEP_DAYS = 365          # 自動影片保留一年，精選跟練永久保留
MAX_ITEMS = 160          # 自動更新清單上限（不含精選）
MAX_PER_CHANNEL = 24     # 單一頻道的自動影片上限
MIN_SECONDS = 600        # 未確認滿 10 分鐘的影片不收
MAX_LEN_FETCH = 100       # 每次最多去抓幾部影片的長度

# 用這些影片找出要追蹤的頻道（每個頻道放一部即可）
SEED_VIDEOS = [
    "YLhtPnGE5kE",  # tnkk：健身拳擊2 幾乎每天上傳
    "QPJ8MHGXgSM",  # FitBoxing3 晨練直播
    "0wx2CCrmXGI",  # 健身拳擊3 每日訓練
    "lKrgwGzo-yE",  # 健身拳擊2 深夜每日
    "3QX2b0-GF90",  # 中文 每日運動
    "E9mxCo5iD7k",  # 中文 運動記錄
    "-FaPnAVQwaw",  # Fitness Boxing 2 減重日記
    "1iYiZloUaEY",  # TheRoy：北斗拳擊每日跟練
    "dad7exy-rLI",  # おつるい：健身拳擊各教練
    "8A-ExjgT0cI",  # Anime Game Archive：北斗神拳
    "l6ZhXqqLxl0",  # Ryu Nishikiyama：北斗神拳訓練
    "KAjcFuUJbFw",  # Segata No Ken：北斗神拳訓練
    "0znJP8C5sBs",  # Pocky：初音未來每日跟練
    "9y4sGbeDD1M",  # 소파리 체육관：健身拳擊3
    "yl2gUGSttkk",  # とあん：北斗神拳每日訓練
    "JMlP6ic-JOI",  # C&D備忘錄：健身拳擊3
]

GAME_KW = re.compile(r"fitness\s*boxing|fit\s*boxing|フィット\s*ボクシング|健身拳[擊击]|피트니스\s*복싱", re.I)
WORKOUT_KW = re.compile(r"daily|workout|exercise|training|follow\s*along|gameplay|playthrough|デイリー|エクササイズ|ミクササイズ|トレーニング|運動|訓練|训练|跟練|跟练|遊玩|遊戲|プレイ|플레이|운동|트레이닝|每天|每日", re.I)
SKIP_KW = re.compile(r"#shorts|#memes?\b|開箱|unbox|review|評測|trailer|預告|\bCM\b|outfit|服裝|信賴度|比賽|fight night|highlights?|\bvs\b|ネタバレ|アチーブメント|配信|I Tried|challenge —|exit strategy|#boxingcombos?|#cotw|免費？", re.I)
TUTORIAL_KW = re.compile(r"怎麼打|教學|教学|技巧|錯誤|tutorial|how to|learn|解説|解説動画|攻略", re.I)
STRETCH_KW = re.compile(r"stretch|伸展|ストレッチ|暖身|warm.up|cool.down", re.I)

# 健身拳擊教練（片假名 → 英文名）
TRAINERS = {"ヒロ": "Hiro", "ベルナルド": "Bernardo", "リン": "Lin", "エヴァン": "Evan", "エバン": "Evan", "ローラ": "Laura",
            "レオ": "Leo", "ジャニス": "Janice", "マルティナ": "Martina", "ステラ": "Stella", "アイシャ": "Aisha",
            "ルーシー": "Lucy", "ナオ": "Nao", "セリア": "Celia", "ヴァネッサ": "Vanessa", "ルカ": "Luka"}
HARD_KW = re.compile(r"hiit|tabata|高強度|ハード|intense|爆汗|advanced|進階|no mercy|鬼モード", re.I)
LIGHT_KW = re.compile(r"beginner|初學|入門|輕|かるい|easy|low impact|stretch|伸展|ストレッチ", re.I)
MIN_KW = re.compile(r"(\d{1,2})\s*(?:-|~)?\s*(?:min|分鐘|分|minute)", re.I)

UA = {"User-Agent": "Mozilla/5.0 (boxing-app updater)", "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8"}


def get(url, timeout=20):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def channel_of(video_id):
    html = get(f"https://www.youtube.com/watch?v={video_id}&hl=zh-TW")
    m = re.search(r'"channelId":"(UC[\w-]{22})"', html) or re.search(r'itemprop="channelId" content="(UC[\w-]{22})"', html)
    return m.group(1) if m else None


def nice_title(raw):
    """把日文／半形的直播標題整理成好讀的中文標題。回傳 (標題, 類型或 None)"""
    t = unicodedata.normalize("NFKC", raw).strip()
    m = re.match(r"【フィットボクシング\s*(\d?)\s*(feat\.\s*初音ミク)?/([^】]*)】\s*(.*?)の(?:ミクササイズ|エクササイズ)", t)
    if m:
        num, miku, inner, when = m.groups()
        game = "健身拳擊×初音未來" if miku else f"健身拳擊{num}"
        parts = [x.strip() for x in inner.split("/") if x.strip()]
        first = re.sub(r"\(CV\.[^)]*\)", "", parts[0]).strip() if parts else ""
        d = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日", when)
        day = re.search(r"([\d,]+)日目", when)
        when_txt = f"{int(d.group(2))}/{int(d.group(3))}" if d else (f"第 {day.group(1).replace(',', '')} 天" if day else "")
        if first == "ストレッチ":
            return f"{game} 伸展 {when_txt}".strip(), "stretch"
        if miku:
            return f"{game}〈{first}〉{when_txt}".strip(), None
        who = TRAINERS.get(first, first)
        return f"{game} 每日訓練 {when_txt}（{who} 教練）".strip(), None
    m = re.match(r"「フィットボクシング\s*(\d?).*?」をプレイします!?\s*第(\d+)回", t)
    if m:
        return f"健身拳擊{m.group(1)} 每日遊玩 第 {m.group(2)} 回", None
    t = re.sub(r"#\S+", "", t)                      # 拿掉 hashtag
    t = re.sub(r"フィットボクシング|Fit ?Boxing", "健身拳擊", t, flags=re.I)
    t = re.sub(r"\s+", " ", t).strip(" |｜-")
    return t[:60], None


def iso_dur(d):
    m = re.match(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", d or "")
    if not m:
        return None
    dd, h, mi, se = (int(x) if x else 0 for x in m.groups())
    return dd * 86400 + h * 3600 + mi * 60 + se


def seconds_by_api(ids, key):
    """官方 API（有設定 YOUTUBE_API_KEY 時）：一次查 50 部，最準"""
    out = {}
    for i in range(0, len(ids), 50):
        q = urllib.parse.urlencode({"part": "contentDetails", "id": ",".join(ids[i:i + 50]), "key": key})
        data = json.loads(get("https://www.googleapis.com/youtube/v3/videos?" + q))
        for it in data.get("items", []):
            sec = iso_dur(it["contentDetails"].get("duration"))
            if sec:
                out[it["id"]] = sec
    return out


DIAG = {"printed": False}


def search_seconds(video_id):
    """從 YouTube 公開搜尋卡片讀取指定影片的片長（影片頁不可用時）。"""
    url = "https://www.youtube.com/results?" + urllib.parse.urlencode({"search_query": video_id, "hl": "en"})
    html = get(url)
    response = re.search(r"\bytInitialData\s*=\s*", html)
    if not response:
        return None
    data = json.JSONDecoder().raw_decode(html[response.end():])[0]
    pending = [data]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            video = node.get("videoRenderer")
            if isinstance(video, dict) and video.get("videoId") == video_id:
                length = video.get("lengthText") or {}
                shown = length.get("simpleText") or "".join(run.get("text", "") for run in length.get("runs", []))
                if re.fullmatch(r"\d+(?::\d+){1,2}", shown):
                    seconds = 0
                    for part in shown.split(":"):
                        seconds = seconds * 60 + int(part)
                    return seconds
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)
    return None


def video_seconds(video_id):
    """沒有 API 金鑰時：先試 YouTube 內部播放器 API，再試影片頁面；讀不到回傳 None"""
    try:
        body = json.dumps({"videoId": video_id, "context": {"client": {"clientName": "WEB", "clientVersion": "2.20250101.00.00", "hl": "zh-TW"}}}).encode()
        req = urllib.request.Request("https://www.youtube.com/youtubei/v1/player?prettyPrint=false", data=body,
                                     headers={**UA, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            j = json.loads(r.read().decode("utf-8", "replace"))
        details = j.get("videoDetails") or {}
        sec = int(details.get("lengthSeconds") or 0)
        if details.get("videoId") == video_id and sec:
            return sec
        if not DIAG["printed"]:
            print("  player API 沒有長度：", (j.get("playabilityStatus") or {}).get("status"), (j.get("playabilityStatus") or {}).get("reason"))
    except Exception as ex:
        if not DIAG["printed"]:
            print("  player API 失敗：", ex)
    try:
        html = get(f"https://www.youtube.com/watch?v={video_id}&hl=zh-TW")
    except Exception:
        return search_seconds(video_id)
    # 影片頁中的推薦影片也可能含 lengthSeconds；只接受目前影片的 player response。
    response = re.search(r"\bytInitialPlayerResponse\s*=\s*", html)
    if response:
        try:
            details = json.JSONDecoder().raw_decode(html[response.end():])[0].get("videoDetails") or {}
            sec = int(details.get("lengthSeconds") or 0)
            if details.get("videoId") == video_id and sec:
                return sec
        except (ValueError, AttributeError):
            pass
    m = re.search(r'itemprop="duration" content="(PT[^"]+)"', html)
    if m:
        return iso_dur(m.group(1))
    if not DIAG["printed"]:
        DIAG["printed"] = True
        t = re.search(r"<title>(.*?)</title>", html, re.S)
        print(f"  影片頁面讀不到長度（{len(html)} 字元，標題：{t.group(1)[:60] if t else '無'}，含 not a bot：{'not a bot' in html}）")
    return search_seconds(video_id)


def classify(title, desc=""):
    text = f"{title} {desc}"
    src = "game" if GAME_KW.search(text) else "coach"
    intensity = "hard" if HARD_KW.search(title) else "light" if LIGHT_KW.search(title) else "normal"
    vtype = "stretch" if re.search(r"stretch|伸展|ストレッチ", title, re.I) and not re.search(r"box|拳|ボクシング", title, re.I) else \
        "tutorial" if TUTORIAL_KW.search(re.sub(r"#\S+", "", title)) else "daily"
    m = MIN_KW.search(title)
    minutes = int(m.group(1)) if m and 3 <= int(m.group(1)) <= 90 else None
    return src, intensity, vtype, minutes


def from_rss(channel_id):
    # 頻道 RSS 偶爾會對雲端主機回 404，改用「上傳的影片」播放清單 RSS 備援
    urls = [f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}",
            f"https://www.youtube.com/feeds/videos.xml?playlist_id=UU{channel_id[2:]}"]
    xml, err = None, None
    for u in urls:
        try:
            xml = get(u)
            break
        except Exception as ex:
            err = ex
    if xml is None:
        raise err
    ns = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015", "media": "http://search.yahoo.com/mrss/"}
    root = ET.fromstring(xml)
    author = root.findtext("a:title", default="", namespaces=ns)
    out = []
    for e in root.findall("a:entry", ns):
        vid = e.findtext("yt:videoId", namespaces=ns)
        title = e.findtext("a:title", default="", namespaces=ns)
        pub = e.findtext("a:published", default="", namespaces=ns)
        desc = e.findtext("media:group/media:description", default="", namespaces=ns)
        out.append({"id": vid, "title": title, "published": pub[:10], "channel": author, "desc": desc[:300]})
    return out


def from_api(key):
    after = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    queries = ["健身拳擊 每日訓練", "Fitness Boxing 2 daily workout", "Fitness Boxing 3 daily workout",
               "フィットボクシング デイリー", "Fitness Boxing Fist of the North Star workout",
               "Fitness Boxing feat Hatsune Miku workout", "フィットボクシング 初音ミク デイリー", "피트니스 복싱 데일리 운동"]
    out = []
    for q in queries:
        params = urllib.parse.urlencode({"part": "snippet", "q": q, "type": "video", "videoEmbeddable": "true",
                                         "order": "date", "publishedAfter": after,
                                         "maxResults": 15, "key": key})
        data = json.loads(get("https://www.googleapis.com/youtube/v3/search?" + params))
        for it in data.get("items", []):
            sn = it["snippet"]
            out.append({"id": it["id"]["videoId"], "title": sn["title"], "published": sn["publishedAt"][:10],
                        "channel": sn["channelTitle"], "desc": sn.get("description", "")[:300]})
    return out


def main():
    channels = {vid: cid for vid, cid in load_json(CH_CACHE, {}).items() if vid in SEED_VIDEOS}
    for vid in SEED_VIDEOS:
        if vid in channels:
            continue
        try:
            cid = channel_of(vid)
            if cid:
                channels[vid] = cid
                print(f"channel {vid} -> {cid}")
        except Exception as ex:
            print(f"! 找不到 {vid} 的頻道：{ex}")
        time.sleep(1)
    os.makedirs(os.path.dirname(CH_CACHE), exist_ok=True)
    with open(CH_CACHE, "w", encoding="utf-8") as f:
        json.dump(channels, f, ensure_ascii=False, indent=1)

    found = []
    for cid in sorted(set(channels.values())):
        try:
            found += from_rss(cid)
        except Exception as ex:
            print(f"! RSS 失敗 {cid}：{ex}")
        time.sleep(0.5)
    key = os.environ.get("YOUTUBE_API_KEY", "").strip()
    if key:
        try:
            found += from_api(key)
        except Exception as ex:
            print(f"! API 搜尋失敗：{ex}")

    old = {v["id"]: v for v in load_json(OUT, {}).get("videos", [])}
    cutoff = (datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    today = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    # 經人工檢查並確認片長的精選跟練不受日期與頻道上限影響。
    curated = {vid: v for vid, v in old.items() if v.get("curated")
               and v.get("src") == "game" and v.get("type") == "daily"
               and v.get("sec", 0) >= MIN_SECONDS and GAME_KW.search(v.get("orig") or v.get("title", ""))}
    pool = {}
    # 新資料優先，舊清單保留已確認片長的影片。
    for v in found + list(old.values()):
        vid = v.get("id")
        if not vid or vid in pool or vid in curated:
            continue
        orig = unicodedata.normalize("NFKC", v.get("orig") or v["title"])
        desc = v.get("desc", "")
        if not GAME_KW.search(orig) or not WORKOUT_KW.search(orig) or SKIP_KW.search(orig):
            continue
        _, intensity, vtype, minutes = classify(orig, desc)
        title, t2 = nice_title(orig)
        # 跟練需要拳擊訓練本身，排除獨立伸展、操作教學與遊戲評論。
        if (vtype != "daily" or t2 == "stretch"
                or (STRETCH_KW.search(orig) and not re.search(r"daily|workout|每日|訓練|训练|デイリー|トレーニング", orig, re.I))):
            continue
        prev = old.get(vid, {})
        pool[vid] = {"id": vid, "title": title, "orig": orig, "type": t2 or vtype, "int": intensity,
                     "min": prev.get("min") or minutes, "src": "game", "channel": v.get("channel", ""),
                     "published": v.get("published", ""), "added": prev.get("added", today)}
        if "sec" in prev:
            pool[vid]["sec"] = prev["sec"]

    vids = [v for v in pool.values() if (v.get("published") or v.get("added", "")) >= cutoff]
    vids.sort(key=lambda v: v.get("published", ""), reverse=True)

    # 抓影片實際長度：不足 10 分鐘及無法確認長度的影片先不發布
    need = [v for v in vids if "sec" not in v]
    secs = {}
    if key and need:
        try:
            secs = seconds_by_api([v["id"] for v in need], key)
        except Exception as ex:
            print(f"! API 查長度失敗：{ex}")
    fetched = 0
    for v in need:
        sec = secs.get(v["id"])
        if not sec and fetched < MAX_LEN_FETCH:
            try:
                sec = video_seconds(v["id"])
            except Exception as ex:
                print(f"! 長度讀取失敗 {v['id']}：{ex}")
            fetched += 1
            time.sleep(0.4)
        if sec:
            v["sec"] = sec
            v["min"] = max(1, round(sec / 60))
    print(f"長度：{sum(1 for v in vids if 'sec' in v)} / {len(vids)} 部已知")
    vids = [v for v in vids if v.get("sec", 0) >= MIN_SECONDS]

    per = {}
    keep = []
    for v in vids:
        ch = v.get("channel", "")
        per[ch] = per.get(ch, 0) + 1
        if per[ch] <= MAX_PER_CHANNEL:
            keep.append(v)
    vids = keep[:MAX_ITEMS] + list(curated.values())
    new_count = len([v for v in vids if v["id"] not in old])
    result = {"updated": datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M"), "videos": vids}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print(f"共 {len(vids)} 部（精選 {len(curated)} 部），本次新增 {new_count} 部")


if __name__ == "__main__":
    sys.exit(main())
