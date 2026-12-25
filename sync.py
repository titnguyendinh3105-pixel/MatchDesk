"""MatchDesk: fetch public fixtures, keep last successful data, record changes.
No odds, credentials, or private engine files are published.
"""
import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from concurrent.futures import ThreadPoolExecutor, as_completed

UTC = timezone.utc
NOW = datetime.now(UTC)
TODAY = (NOW + timedelta(hours=7)).date()
START = TODAY - timedelta(days=2)
END = TODAY + timedelta(days=180)
OUT = Path("site/data.json")
ESPN = "https://site.api.espn.com/apis/site/v2/sports/"
LEAGUES = [
    ("epl","football","Anh","Premier League","eng.1"),
    ("seriea","football","Ý","Serie A","ita.1"),
    ("bundesliga","football","Đức","Bundesliga","ger.1"),
    ("superlig","football","Thổ Nhĩ Kỳ","Süper Lig","tur.1"),
    ("primeira","football","Bồ Đào Nha","Primeira Liga","por.1"),
    ("laliga","football","Tây Ban Nha","La Liga","esp.1"),
    ("eredivisie","football","Hà Lan","Eredivisie","ned.1"),
    ("ucl","football","Châu Âu","C1 · Champions League","uefa.champions"),
    ("uel","football","Châu Âu","C2 · Europa League","uefa.europa"),
    ("uecl","football","Châu Âu","C3 · Conference League","uefa.europa.conf"),
    ("nba","basketball","Mỹ","NBA","nba"),
    ("nbl","basketball","Úc","NBL","nbl"),
    ("cba","basketball","Trung Quốc","CBA",None),
    ("kbl","basketball","Hàn Quốc","KBL",None),
    ("euroleague","basketball","Châu Âu","EuroLeague",None),
]

def get(url, params=None):
    if params:
        url += "?" + urlencode(params)
    headers = {"User-Agent": "MatchDesk/2.0 fixture-calendar", "Accept": "application/json"}
    with urlopen(Request(url, headers=headers), timeout=25) as response:
        result = json.load(response)
    if not isinstance(result, dict):
        raise ValueError("Invalid response format")
    if result.get("errors") or result.get("error"):
        raise ValueError("Provider returned an error (check access and quota)")
    return result

def dt(s):
    t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("Missing timezone")
    return t.astimezone(UTC)

def stamp(t):
    return t.isoformat(timespec="seconds").replace("+00:00","Z")

def vn_day(t):
    return (dt(t) + timedelta(hours=7)).date()

def espn_status(x):
    name = x.get("name","")
    if "POSTPON" in name: return "postponed"
    if "CANCEL" in name: return "cancelled"
    if "SUSPEND" in name or "DELAY" in name: return "delayed"
    if x.get("completed"): return "final"
    if x.get("state") == "in": return "live"
    if "TBD" in name: return "tbd"
    return "scheduled"

def from_espn(event, league):
    c = event["competitions"][0]
    teams = {x["homeAway"]:x["team"]["displayName"] for x in c["competitors"]}
    status = espn_status(c.get("status",event.get("status",{})).get("type",{}))
    return {"id":"espn:"+league+":"+str(event["id"]), "league":league,
            "home":teams["home"], "away":teams["away"],
            "start":stamp(dt(c.get("date") or event["date"])),
            "status":status, "time_tbd":bool(c.get("timeValid") is False or event.get("timeValid") is False),
            "source":"ESPN"}

def espn_window(league, sport, slug, lo, hi):
    root = ESPN+("soccer" if sport=="football" else "basketball")+"/"+slug+"/scoreboard"
    a,b = lo.strftime("%Y%m%d"), hi.strftime("%Y%m%d")
    q = get(root, {"dates":a if a==b else a+"-"+b,"limit":500})
    if not isinstance(q.get("events"),list) or not q.get("leagues"):
        raise ValueError("Missing league/events")
    if len(q["events"]) >= 500:
        raise ValueError("Response may be truncated")
    rows = [from_espn(e,league) for e in q["events"]]
    return [r for r in rows if START <= vn_day(r["start"]) <= END]

def describe_error(e):
    # Only include safe diagnostic details; never echo provider bodies or keys.
    code = getattr(e, "code", None)
    if isinstance(code, int):
        return "HTTP " + str(code)
    if isinstance(e, ValueError):
        return str(e)[:150]
    return type(e).__name__

def get_espn(league,sport,slug):
    rows, errors, completed = [], [], []
    first = START - timedelta(days=1)
    daily_end = min(END, TODAY+timedelta(days=30))
    fallback = league == "nbl"
    last = daily_end if fallback else END

    def attempt(lo, hi):
        try:
            rows.extend(espn_window(league,sport,slug,lo,hi))
            completed.append((str(lo),str(hi)))
            return True
        except Exception as e:
            errors.append(str(lo)+": "+describe_error(e))
            return False
        finally:
            time.sleep(0.35)

    # Try a multi-day request first. If the provider does not support it,
    # switch to individual days for the near-term window.
    if not fallback:
        hi = min(last,first+timedelta(days=13))
        if attempt(first,hi):
            lo = hi+timedelta(days=1)
            consecutive = 0
            while lo <= last:
                hi = min(last,lo+timedelta(days=13))
                consecutive = 0 if attempt(lo,hi) else consecutive+1
                if consecutive >= 3: break
                lo = hi+timedelta(days=1)
        else:
            fallback = True
            last = daily_end
    if fallback:
        lo = first
        consecutive = 0
        while lo <= last:
            consecutive = 0 if attempt(lo,lo) else consecutive+1
            if consecutive >= 3: break
            lo += timedelta(days=1)
    expected = (last-first).days+1
    successful_days = sum((datetime.fromisoformat(b)-datetime.fromisoformat(a)).days+1 for a,b in completed)
    state = "error" if not completed else "ok" if successful_days==expected and last==END else "partial"
    if league=="nbl" and successful_days==expected:
        state="ok"  # Only the explicitly reported 30-day window was queried.
    note = ("Daily fallback; near-term window only. " if fallback and league!="nbl" else "")
    note += "; ".join(errors[:3]) if errors else "Response received; completeness not guaranteed"
    return rows, {"provider":"ESPN (unofficial)","state":state,
                  "requested_from":str(START),"requested_to":str(last),
                  "successful_windows":completed,"error_count":len(errors),"note":note}


def get_kbl():
    # Independent lightweight adapter, informed by the MIT-licensed
    # SportsDataverse KBL endpoint documentation and parser schema:
    # https://github.com/titnguyendinh3105-pixel/sportsdataverse-py-4.1-
    # No API key, cookie, proxy or third-party subscription required.
    kst = timezone(timedelta(hours=9))
    rows, windows, errors = [], [], []
    lo = START
    last = END + timedelta(days=1)
    while lo <= last:
        hi = min(last, lo.replace(month=12, day=31))
        a, b = lo.strftime("%Y%m%d"), hi.strftime("%Y%m%d")
        url = "https://api.kbl.or.kr/match/list?" + urlencode({"fromDate": a, "toDate": b})
        try:
            headers = {"User-Agent": "MatchDesk/2.1 fixture-calendar",
                       "Accept": "application/json", "Channel": "WEB", "TeamCode": "XX"}
            with urlopen(Request(url, headers=headers), timeout=25) as response:
                body = json.load(response)
            if not isinstance(body, list):
                raise ValueError("Expected a KBL schedule list")
            batch = []
            for x in body:
                if not isinstance(x, dict):
                    raise ValueError("Invalid KBL record")
                if str(x.get("seasonGrade")) != "1":
                    continue
                if str(x.get("seasonCategory")) not in ("R", "PO", "CP"):
                    continue  # Exclude reserve, cup, all-star and international games.
                date = str(x.get("gameDate", "")).replace("-", "")
                if not re.fullmatch(r"\d{8}", date) or not a <= date <= b:
                    raise ValueError("KBL date outside requested window")
                gid = str(x.get("gmkey", ""))
                if not re.fullmatch(r"S\d+G\d{2}N\d+", gid):
                    raise ValueError("Invalid KBL game identifier")
                home = x.get("tnameFH") or x.get("tnameH")
                away = x.get("tnameFA") or x.get("tnameA")
                if not isinstance(home, str) or not isinstance(away, str) or not home.strip() or not away.strip():
                    continue  # Do not create fake matchups before playoff teams are known.
                clock = str(x.get("gameStart") or "").strip()
                if re.fullmatch(r"\d{3,4}", clock):
                    clock = clock.zfill(4)[:2]+":"+clock.zfill(4)[2:]
                if re.fullmatch(r"\d{2}:\d{2}:\d{2}", clock):
                    clock = clock[:5]
                tbd = not bool(re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clock))
                start = datetime.strptime(date+" "+("12:00" if tbd else clock), "%Y%m%d %H:%M").replace(tzinfo=kst)
                status = ("final" if str(x.get("isEnded"))=="1" else
                          "live" if str(x.get("isStarted"))=="1" else
                          "tbd" if tbd else "scheduled" if start >= NOW else "unknown")
                start = stamp(start.astimezone(UTC))
                if START <= vn_day(start) <= END:
                    batch.append({"id":"kbl:"+gid, "league":"kbl", "home":home.strip(), "away":away.strip(),
                                  "start":start, "status":status, "time_tbd":tbd, "source":"KBL official website (public endpoint)"})
            rows.extend(batch)
            windows.append((str(lo),str(hi)))
        except Exception as e:
            errors.append(str(lo)+": "+describe_error(e))
        time.sleep(1.1)
        lo = hi + timedelta(days=1)
    return rows, {"provider":"KBL / SportsDataverse schema", "state":"partial" if errors and windows else "error" if errors else "ok",
                  "requested_from":str(START), "requested_to":str(END), "successful_windows":windows,
                  "error_count":len(errors), "note":"; ".join(errors) if errors else "Public schedule received; completeness not guaranteed"}

def get_cba():
    # SDV's direct CBA data host is documented to drop datacenter connections.
    # Do not bypass that restriction, use a residential proxy, or guess fixtures.
    # Probe only the public league homepage, not the protected data host.
    from html.parser import HTMLParser
    class VisiblePage(HTMLParser):
        def __init__(self):
            super().__init__()
            self.skip = 0
            self.text = []
        def handle_starttag(self, tag, attrs):
            if tag in ("script","style"): self.skip += 1
        def handle_endtag(self, tag):
            if tag in ("script","style") and self.skip: self.skip -= 1
        def handle_data(self, text):
            if not self.skip and text.strip(): self.text.append(text.strip())
    url = "https://www.cbaleague.com/"
    try:
        with urlopen(Request(url, headers={"User-Agent":"MatchDesk/2.1 fixture-calendar", "Accept":"text/html"}), timeout=15) as response:
            raw = response.read(2_000_000)
            encoding = response.headers.get_content_charset() or "utf-8"
        parser = VisiblePage()
        parser.feed(raw.decode(encoding, errors="replace"))
        dated = sum(bool(re.search(r"20\d{2}-\d{2}-\d{2}", t)) for t in parser.text)
        note = "Official HTML reachable; date markers: "+str(dated)+". Structured match parser not validated; no fixtures imported."
    except Exception as e:
        note = "Official HTML unavailable: "+describe_error(e)+". No proxy or key used."
    return [], {"provider":"CBA official website", "state":"source_pending", "source_url":url, "note":note}

def from_euroleague(x, season):
    # Schema documented by SportsDataverse euroleague_games (MIT client).
    # Use the UTC timestamp supplied by EuroLeague, never venue-local time
    # without an offset. No credentials or third-party subscription.
    ident = str(x.get("identifier") or "")
    game_code = str(x.get("gameCode") or "")
    if not re.fullmatch(r"[1-9]\d*", game_code):
        raise ValueError("Invalid EuroLeague game code")
    expected = season + "_" + game_code
    if ident and ident != expected:
        raise ValueError("Unexpected EuroLeague game identifier")
    actual_season = (x.get("season") or {}).get("code")
    if actual_season and actual_season != season:
        raise ValueError("Unexpected EuroLeague season")
    home = (x.get("local") or {}).get("club") or {}
    away = (x.get("road") or {}).get("club") or {}
    if home.get("isVirtual") or away.get("isVirtual"):
        return None
    if not home.get("code") or not away.get("code"):
        return None
    hn, an = home.get("name"), away.get("name")
    if not isinstance(hn,str) or not isinstance(an,str) or not hn.strip() or not an.strip():
        raise ValueError("Missing EuroLeague team name")
    if x.get("confirmedDate") is False:
        return None
    raw = x.get("utcDate")
    if not isinstance(raw,str) or not raw:
        if x.get("confirmedDate") is True:
            raise ValueError("Missing confirmed EuroLeague UTC date")
        return None
    t = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if t.tzinfo is None:
        t = t.replace(tzinfo=UTC)  # utcDate is explicitly documented as UTC.
    start = stamp(t.astimezone(UTC))
    if not START <= vn_day(start) <= END:
        return None
    status = str(x.get("gameStatus") or "").lower()
    if "cancel" in status: state = "cancelled"
    elif "postpon" in status: state = "postponed"
    elif "suspend" in status or "delay" in status: state = "delayed"
    elif x.get("played") is True or status in ("result","final","finished"): state = "final"
    elif status in ("live","inprogress","in_progress"): state = "live"
    elif x.get("confirmedHour") is False: state = "tbd"
    elif t >= NOW: state = "scheduled"
    else: state = "unknown"
    return {"id":"euroleague:"+expected, "league":"euroleague",
            "home":hn.strip(), "away":an.strip(), "start":start,
            "status":state, "time_tbd":x.get("confirmedHour") is not True,
            "source":"EuroLeague Basketball (public schedule)"}

def get_euroleague():
    y = TODAY.year if TODAY.month >= 7 else TODAY.year - 1
    season = "E" + str(y)
    url = "https://api-live.euroleague.net/v2/competitions/E/seasons/"+season+"/games"
    records, seen = [], set()
    total, offset = None, 0
    for _ in range(30):
        body = get(url, {"limit":100,"offset":offset})
        page = body.get("data")
        count = body.get("total")
        if not isinstance(page,list) or type(count) is not int or count < 0:
            raise ValueError("Invalid EuroLeague schedule envelope")
        if total is not None and count != total:
            raise ValueError("EuroLeague pagination changed during fetch")
        total = count
        for x in page:
            if not isinstance(x,dict):
                raise ValueError("Invalid EuroLeague fixture")
            gid = str(x.get("gameCode") or "")
            if not gid or gid in seen:
                raise ValueError("Duplicate or missing EuroLeague game code")
            seen.add(gid)
            r = from_euroleague(x, season)
            if r is not None:
                records.append(r)
        offset += len(page)
        if offset == total:
            break
        if not page or offset > total:
            raise ValueError("Incomplete EuroLeague pagination")
        time.sleep(1.1)
    if offset != total:
        raise ValueError("Incomplete EuroLeague season")
    return records, {"provider":"EuroLeague Competition Engine (keyless)",
                     "state":"ok", "season":season, "requested_from":str(START),
                     "requested_to":str(END), "season_records":total,
                     "note":"Season schedule received; excludes unconfirmed dates and unknown teams. Coverage limited to published fixtures."}

def fetch_one(l):
    league,sport,_,_,slug = l
    try:
        rows,meta = get_espn(league,sport,slug) if slug else (get_kbl() if league=="kbl" else get_euroleague() if league=="euroleague" else get_cba())
        if meta["state"]=="ok" and not rows:
            meta["state"]="empty_unverified"
        return league,rows,meta
    except Exception as e:
        # Do not print provider response or credentials.
        return league,[],{"provider":"ESPN" if slug else league.upper()+" official website","state":"error","note":type(e).__name__}

def merge(old, results, now):
    previous = {x["id"]:x for x in old.get("matches",[])}
    records = dict(previous)
    status = dict(old.get("coverage",{}))
    changes = list(old.get("changes",[]))
    for league,rows,meta in results:
        meta["checked_at"] = now
        meta["received"] = len({r["id"] for r in rows})
        if meta["state"]=="ok" or (meta["state"]=="partial" and rows):
            meta["last_success"] = now
        else:
            meta["last_success"] = status.get(league,{}).get("last_success")
        status[league]=meta
        for r in rows:
            before=previous.get(r["id"])
            fields=("home","away","start","status","time_tbd")
            delta={k:{"old":before.get(k),"new":r[k]} for k in fields if before is not None and before.get(k)!=r[k]}
            if (before is None and old.get("generated_at")) or (delta and any(k!="status" or r["status"] in ("postponed","cancelled","delayed","scheduled") for k in delta)):
                changes.append({"at":now,"id":r["id"],"league":league,"home":r["home"],"away":r["away"],"kind":"new" if before is None else "changed","fields":delta})
            r["last_seen"]=now
            records[r["id"]]=r
    # Never infer cancellation from absence or delete a fixture on fetch error.
    matches=sorted((r for r in records.values() if vn_day(r["start"])>=START),key=lambda r:(r["start"],r["id"]))
    for lid,m in status.items():
        mine=[r for r in matches if r["league"]==lid]
        m["stored"]=len(mine)
        m["latest_fixture"]=str(max(vn_day(r["start"]) for r in mine)) if mine else None
    return {"schema_version":1,"generated_at":now,"timezone":"Asia/Ho_Chi_Minh","leagues":[{"id":a,"sport":b,"country":c,"name":d} for a,b,c,d,_ in LEAGUES],"matches":matches,"coverage":status,"changes":changes[-1500:]}

def main():
    old=json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        results=list(pool.map(fetch_one,LEAGUES))
    data=merge(old,results,stamp(NOW))
    OUT.parent.mkdir(exist_ok=True)
    tmp=OUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf-8")
    tmp.replace(OUT)
    for k,m in data["coverage"].items():
        print(k,m["state"],m["received"],"received",m["stored"],"stored",m.get("note",""))
    print("Total fixtures:",len(data["matches"]))

if __name__=="__main__":
    main()
