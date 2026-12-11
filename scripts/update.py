#!/usr/bin/env python3
"""Refresh data/live.json: SECI's public tender list plus recent tender news.
Standard library only. Run by GitHub Actions every 10 minutes."""
import json, re, sys, time, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
import xml.etree.ElementTree as ET

OUT = Path(__file__).resolve().parent.parent / "data" / "live.json"
SECI_URL = "https://www.seci.co.in/tenders"
UA = {"User-Agent": "Mozilla/5.0 (compatible; UrjaTenderDesk/1.0)"}
NEWS_QUERIES = [
    "SECI tender", "SECI RfS BESS", "NTPC Green Energy tender", "NLC India Renewables tender",
    "NHPC BESS tender", "green hydrogen tender India", "FDRE tender India",
    "wind power tender India ISTS", "solar BESS tender India", "KPCL KREDL tender solar",
]
NOW = datetime.now(timezone.utc)

def get(url, timeout=30):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")

class Rows(HTMLParser):
    def __init__(self):
        super().__init__(); self.rows=[]; self.cur=None; self.cell=None; self.href=None
    def handle_starttag(self, tag, attrs):
        a=dict(attrs)
        if tag=="tr": self.cur={"cells":[], "href":None}
        elif tag in("td","th") and self.cur is not None: self.cell=[]
        elif tag=="a" and self.cur is not None and a.get("href") and not self.cur["href"]:
            self.cur["href"]=a["href"]
    def handle_data(self, d):
        if self.cell is not None: self.cell.append(d)
    def handle_endtag(self, tag):
        if tag in("td","th") and self.cur is not None and self.cell is not None:
            self.cur["cells"].append(" ".join("".join(self.cell).split())); self.cell=None
        elif tag=="tr" and self.cur is not None:
            self.rows.append(self.cur); self.cur=None

DATE = re.compile(r"\b(\d{2})/(\d{2})/(\d{4})\b")
def iso(s):
    m = DATE.search(s or "")
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None

def parse_seci(html):
    p = Rows(); p.feed(html); out=[]
    for r in p.rows:
        c = r["cells"]
        text = " | ".join(c)
        tid = next((x for x in c if re.fullmatch(r"SECI\d{6}", x)), None)
        ref = next((x for x in c if x.startswith("SECI/")), None)
        if not (tid or ref): continue
        dates = [iso(x) for x in c if DATE.fullmatch(x.strip())]
        title = max((x for x in c if x not in (tid, ref) and not DATE.fullmatch(x.strip()) and not x.startswith("SECI-20")), key=len, default="")
        link = urllib.parse.urljoin(SECI_URL, r["href"]) if r["href"] else SECI_URL
        out.append({"id": tid or ref, "ref": ref, "title": title, "published": dates[0] if dates else None,
                    "due": dates[1] if len(dates) > 1 else None, "url": link})
    return out

def parse_news(xml_text):
    items=[]
    root = ET.fromstring(xml_text)
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        pub = it.findtext("pubDate")
        src = it.find("source")
        try: when = parsedate_to_datetime(pub).astimezone(timezone.utc)
        except Exception: continue
        items.append({"title": title, "url": link, "published": when.isoformat(),
                      "source": (src.text if src is not None else "")})
    return items

def main():
    prev = {}
    if OUT.exists():
        try: prev = json.loads(OUT.read_text("utf-8"))
        except Exception: prev = {}
    seen_seci = {x["id"]: x.get("first_seen") for x in prev.get("seci", [])}
    seen_news = {x["url"]: x.get("first_seen") for x in prev.get("news", [])}
    stamp = NOW.isoformat(timespec="seconds")
    status = {}

    seci = []
    try:
        seci = parse_seci(get(SECI_URL))
        status["seci"] = f"ok, {len(seci)} rows"
        if not seci: status["seci"] = "page fetched but no tender rows were found; the page layout may have changed"
    except Exception as e:
        status["seci"] = f"failed: {e}"
        seci = prev.get("seci", [])
    for x in seci:
        x["first_seen"] = x.get("first_seen") or seen_seci.get(x["id"]) or (stamp if prev.get("seci") else None)

    news = {}
    for q in NEWS_QUERIES:
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": q + " when:30d", "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})
        try:
            for n in parse_news(get(url)): news.setdefault(n["url"], n)
        except Exception as e:
            status["news:" + q] = f"failed: {e}"
        time.sleep(0.5)
    cutoff = NOW - timedelta(days=30)
    items = [n for n in news.values() if datetime.fromisoformat(n["published"]) >= cutoff]
    if not items: items = prev.get("news", [])
    for n in items:
        n["first_seen"] = seen_news.get(n["url"]) or (stamp if prev.get("news") else None)
    items.sort(key=lambda n: n["published"], reverse=True)

    # Archive: tenders stay here even after SECI removes them.
    ap = OUT.with_name("archive.json")
    arch = {x["id"]: x for x in (json.loads(ap.read_text("utf-8")) if ap.exists() else [])}
    for x in seci:
        arch[x["id"]] = {k: x.get(k) for k in ("id", "ref", "title", "published", "due", "url")}
    ap.write_text(json.dumps(list(arch.values()), ensure_ascii=False, indent=1), "utf-8")

    data = {"updated": stamp, "status": status, "seci": seci, "news": items[:60]}
    new = json.dumps(data, ensure_ascii=False, indent=1)
    # Keep the file unchanged when only the timestamp moved, so we do not commit every run.
    if prev:
        a = dict(prev); b = dict(data); a.pop("updated", None); b.pop("updated", None)
        if a == b:
            print("no change"); return
    OUT.write_text(new, "utf-8"); print("updated", status)

if __name__ == "__main__":
    main()
