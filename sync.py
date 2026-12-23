"""MatchDesk: fetch public fixtures, keep last successful data, record changes.
No odds, credentials, or private engine files are published.
"""
import json
import os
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
BASKET = "https://v1.basketball.api-sports.io/"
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
]

def get(url, params=None, key=None):
    if params:
        url += "?" + urlencode(params)
    headers = {"User-Agent": "MatchDesk/2.0 fixture-calendar", "Accept": "application/json"}
    if key:
        headers["x-apisports-key"] = key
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


def get_basket(league):
    key = os.environ.get("API_BASKETBALL_KEY","")
    if not key:
        return [],{"provider":"API-Basketball","state":"key_required","note":"Set API_BASKETBALL_KEY in GitHub Actions secrets"}
    search = league.upper()
    q = get(BASKET+"leagues",{"search":search},key)
    expected = ("china",) if league=="cba" else ("southkorea","korearepublic","korea")
    def norm(v): return re.sub(r"[^a-z0-9]","",v.lower())
    choices = [x for x in q.get("response",[]) if norm(x["name"])==league and norm(x["country"]["name"]) in expected]
    if len(choices)!=1:
        raise ValueError("Could not uniquely identify league")
    item = choices[0]
    y = TODAY.year if TODAY.month>=7 else TODAY.year-1
    seasons = {str(x["season"]) for x in item.get("seasons",[])}
    wanted = [str(y)+"-"+str(y+1),str(TODAY.year)]
    selected = next((x for x in wanted if x in seasons),None)
    if not selected:
        raise ValueError("Current season unavailable")
    q = get(BASKET+"games",{"league":item["id"],"season":selected,"timezone":"UTC"},key)
    if q.get("paging",{}).get("total",1)>1:
        raise ValueError("Paginated response not supported")
    if not isinstance(q.get("response"),list):
        raise ValueError("Missing games")
    rows = []
    for x in q["response"]:
        start = stamp(dt(x["date"]))
        if not START <= vn_day(start) <= END: continue
        status = x["status"]["short"]
        state = {"NS":"scheduled","FT":"final","AOT":"final","POST":"postponed","CANC":"cancelled","SUSP":"delayed","ABD":"cancelled"}.get(status,"live" if status in ("Q1","Q2","Q3","Q4","OT","BT","HT") else "unknown")
        rows.append({"id":"apisports:"+league+":"+str(x["id"]),"league":league,"home":x["teams"]["home"]["name"],"away":x["teams"]["away"]["name"],"start":start,"status":state,"time_tbd":False,"source":"API-Basketball"})
    return rows,{"provider":"API-Basketball","state":"ok","season":selected,"requested_from":str(START),"requested_to":str(END),"note":"Season response received; completeness not guaranteed"}

def fetch_one(l):
    league,sport,_,_,slug = l
    try:
        rows,meta = get_espn(league,sport,slug) if slug else get_basket(league)
        if meta["state"]=="ok" and not rows:
            meta["state"]="empty_unverified"
        return league,rows,meta
    except Exception as e:
        # Do not print provider response or credentials.
        return league,[],{"provider":"ESPN" if slug else "API-Basketball","state":"error","note":type(e).__name__}

def merge(old, results, now):
    previous = {x["id"]:x for x in old.get("matches",[])}
    records = dict(previous)
    status = dict(old.get("coverage",{}))
    changes = list(old.get("changes",[]))
    for league,rows,meta in results:
        meta["checked_at"] = now
        meta["received"] = len({r["id"] for r in rows})
        if meta["state"]=="ok":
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
