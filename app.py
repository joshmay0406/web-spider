import os, re, time, threading
from collections import deque
from urllib.parse import urljoin, urlparse, urldefrag
from urllib.robotparser import RobotFileParser
from flask import Flask, render_template, request, jsonify

import requests
from bs4 import BeautifulSoup

app = Flask(__name__)
UA = "CART3RMobileCrawler/1.0 (polite public-web research crawler)"
robots_cache = {}
jobs = {}
lock = threading.Lock()

def allowed(url):
    p = urlparse(url)
    origin = f"{p.scheme}://{p.netloc}"
    if origin not in robots_cache:
        rp = RobotFileParser()
        rp.set_url(urljoin(origin, "/robots.txt"))
        try:
            rp.read()
            robots_cache[origin] = rp
        except Exception:
            robots_cache[origin] = None
    rp = robots_cache[origin]
    return bool(rp and rp.can_fetch(UA, url))

def crawl(job_id, seeds, keyword, max_pages, delay, same_domain):
    job = jobs[job_id]
    q = deque(seeds)
    seen, rows = set(), []
    domains = {urlparse(u).netloc.lower() for u in seeds}
    session = requests.Session()
    session.headers.update({"User-Agent": UA})
    while q and len(seen) < max_pages and not job["stop"]:
        url = urldefrag(q.popleft())[0]
        if url in seen:
            continue
        seen.add(url)
        p = urlparse(url)
        if p.scheme not in ("http", "https") or (same_domain and p.netloc.lower() not in domains):
            continue
        if not allowed(url):
            job["status"] = f"Skipped (robots.txt): {url}"
            continue
        try:
            r = session.get(url, timeout=15, allow_redirects=True)
            r.raise_for_status()
            if "text/html" not in r.headers.get("Content-Type", "").lower() or len(r.content) > 5_000_000:
                continue
            soup = BeautifulSoup(r.text, "html.parser")
            for tag in soup(["script", "style", "noscript", "svg"]):
                tag.decompose()
            title = soup.title.get_text(" ", strip=True) if soup.title else "(no title)"
            text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
            matched = not keyword or keyword.lower() in (title + " " + text).lower()
            if matched:
                pos = text.lower().find(keyword.lower()) if keyword else 0
                snippet = text[max(0, pos-100):pos+260] if text else ""
                rows.append({"title": title, "url": r.url, "snippet": snippet})
                job["results"] = rows
            for a in soup.find_all("a", href=True):
                nxt = urldefrag(urljoin(r.url, a["href"]))[0]
                np = urlparse(nxt)
                if np.scheme in ("http", "https") and (not same_domain or np.netloc.lower() in domains):
                    if nxt not in seen:
                        q.append(nxt)
            job["status"] = f"Crawled {len(seen)} pages • {len(rows)} matches"
        except requests.RequestException:
            job["status"] = f"Could not fetch: {url}"
        time.sleep(delay)
    job["done"] = True
    job["status"] = f"Finished • {len(seen)} pages checked • {len(rows)} matches"

@app.get("/")
def home():
    return render_template("index.html")

@app.post("/api/crawl")
def start_crawl():
    data = request.get_json(force=True)
    seeds = [x.strip() for x in data.get("urls", "").splitlines() if x.strip()]
    if not seeds:
        return jsonify(error="Enter at least one website URL."), 400
    normalized = []
    for u in seeds:
        if not urlparse(u).scheme:
            u = "https://" + u
        p = urlparse(u)
        if p.scheme not in ("http", "https") or not p.netloc:
            return jsonify(error=f"Invalid URL: {u}"), 400
        normalized.append(u)
    try:
        limit = max(1, min(100, int(data.get("max_pages", 20))))
        delay = max(1, min(20, int(data.get("delay", 2))))
    except (TypeError, ValueError):
        return jsonify(error="Page limit and delay must be numbers."), 400
    import uuid
    jid = uuid.uuid4().hex
    jobs[jid] = {"results": [], "status": "Starting…", "done": False, "stop": False}
    t = threading.Thread(target=crawl, args=(jid, normalized,
        data.get("keyword", "").strip(), limit, delay,
        bool(data.get("same_domain", True))), daemon=True)
    t.start()
    return jsonify(job_id=jid)

@app.get("/api/status/<jid>")
def status(jid):
    job = jobs.get(jid)
    if not job:
        return jsonify(error="Crawl not found"), 404
    return jsonify(status=job["status"], done=job["done"], results=job["results"])

@app.post("/api/stop/<jid>")
def stop(jid):
    if jid in jobs:
        jobs[jid]["stop"] = True
        return jsonify(ok=True)
    return jsonify(error="Crawl not found"), 404

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
