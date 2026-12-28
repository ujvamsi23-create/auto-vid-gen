"""Local trial log. The public count is a snapshot, not a Studio 48-hour report."""
import csv
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
import requests


def public_views(video_id):
    if not re.fullmatch(r'[\w-]{11}', video_id):
        return None
    response = requests.get('https://www.youtube.com/watch', params={'v':video_id},
                            headers={'Accept-Language':'en-US'}, timeout=(4,8))
    response.raise_for_status()
    marker = '"videoDetails":{"videoId":"' + video_id + '"'
    if marker not in response.text:
        return None
    body = response.text.split(marker,1)[1].split('"playerConfig":',1)[0]
    count = re.search(r'"viewCount":"(\d+)"',body)
    return int(count[1]) if count else None


def record(db,now=None,fetch=public_views):
    folder=Path(db.db_path).parent/'growth'
    if not folder.is_dir():
        return
    now=now or datetime.now(timezone.utc)
    with db._connect() as c:
        cfg=c.execute("SELECT value FROM pipeline_state WHERE key='growth_trial_v1'").fetchone()
        if not cfg:
            return
        rows=c.execute("""SELECT title,youtube_url,updated_at,script_json FROM episodes
            WHERE status='PUBLISHED' AND youtube_url LIKE '%/shorts/%' AND updated_at>=?
            ORDER BY updated_at""",(json.loads(cfg[0])['start'],)).fetchall()
    log=folder/'observations.csv'
    seen=set()
    if log.exists():
        with log.open(encoding='utf8',newline='') as f:
            seen={(row['url'],row['target_hours']) for row in csv.DictReader(f)}
    for title,url,stamp,package in rows:
        age=(now-datetime.fromisoformat(stamp)).total_seconds()/3600
        if age < 24 or age>192:
            continue
        target=max(h for h in [24,48,168] if h<=age)
        if (url,str(target)) in seen:
            continue
        try:
            views=fetch(url.split('/')[-1].split('?')[0])
        except requests.RequestException:
            continue
        if views is None:
            continue
        new=not log.exists()
        with log.open('a',encoding='utf8',newline='') as f:
            w=csv.writer(f)
            if new:
                w.writerow(['url','series','target_hours','age_hours','observed_utc','public_views','title'])
            w.writerow([url,json.loads(package).get('series','regular'),target,round(age,2),
                        now.isoformat(),views,("'"+title if title.startswith(('=','+','-','@')) else title)])
        # Spread read requests over multiple worker passes.
        break
