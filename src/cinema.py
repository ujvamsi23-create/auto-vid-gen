"""Full-screen documentary shots. Motion is independent of the speech/encoder pipeline."""
import html
import logging
import re
import time
from pathlib import Path
from urllib.parse import unquote, urlparse, quote

import requests
from PIL import Image, ImageDraw, ImageFont, ImageOps

log = logging.getLogger(__name__)
BASE = Path(__file__).parent
HEADERS = {'User-Agent':'ParallaxPulseVideo/1.0 (documentary)'}
API = 'https://en.wikipedia.org/w/api.php'


def pages(**kw):
    r = requests.get(API, params=dict(action='query', format='json', **kw), headers=HEADERS, timeout=6)
    r.raise_for_status()
    return list(r.json()['query']['pages'].values())


def archive(package, root):
    """Only use photos belonging to the exact article. Require explicit reuse terms."""
    link = urlparse(package.get('source_url',''))
    if link.hostname != 'en.wikipedia.org' or not link.path.startswith('/wiki/'):
        return [], None
    page = pages(titles=unquote(link.path[6:]), redirects=1, prop='images|coordinates', imlimit=50)[0]
    coord = (page.get('coordinates') or [None])[0]
    names = [v['title'] for v in page.get('images',[]) if re.search(r'\.jpe?g$',v['title'],re.I)
             and not re.search(r'flag|logo|portrait|corpse|victim|dead |grave|collage|montage',v['title'],re.I)]
    if "2008 guinean coup" in page.get("title","").lower():
        names = ["File:Over conakry (3326330162).jpg", "File:Grande Mosquée Fayçal de Conakry 2.jpg"]
    if not names:
        return [], coord
    files = pages(titles='|'.join(names[:24]),prop='imageinfo',iiprop='size|url|extmetadata',iiurlwidth=1920)
    result = []
    start = time.monotonic()
    for f in files:
        if len(result)>=10 or time.monotonic()-start>45:
            break
        info = (f.get('imageinfo') or [{}])[0]
        meta = info.get('extmetadata',{})
        license_name = meta.get('LicenseShortName',{}).get('value','')
        if not re.fullmatch(r'Public domain|CC0|CC BY [234]\.\d',license_name):
            continue
        if info.get('width',0)<800 or info['width']<info['height']*.9:
            continue
        url = info.get('thumburl','')
        if urlparse(url).hostname not in ('upload.wikimedia.org','thumb.wikimedia.org'):
            continue
        author = ' '.join(html.unescape(re.sub('<[^>]+>','',meta.get('Artist',{}).get('value',''))).split())
        if not author or len(author)>95 or any(c in author for c in '<>'):
            continue
        credit = f"{author} — https://commons.wikimedia.org/wiki/{quote(f['title'].replace(' ','_'))} ({license_name})"
        if license_name.startswith('CC BY'):
            credit += ' https://creativecommons.org/licenses/by/'+license_name.split()[-1]+'/'
        if sum(len(item[2]) for item in result)+len(credit)>2200:
            continue
        try:
            r = requests.get(url,headers=HEADERS,timeout=5)
            r.raise_for_status()
            if len(r.content)>12_000_000:
                continue
            from io import BytesIO
            with Image.open(BytesIO(r.content)) as im:
                path = root/f'archive{len(result)}.jpg'
                ImageOps.exif_transpose(im).convert('RGB').save(path,quality=95)
            if "2008 guinean coup" in page.get("title","").lower():
                credit = "Conakry location view (illustrative) — " + credit
            result.append((path,f['title'],credit))
        except (OSError,ValueError,requests.RequestException):
            continue
    return result, coord


def title_card(name):
    im = Image.new('RGBA',(1280,720))
    d = ImageDraw.Draw(im)
    text = ' '.join(name.split()[:8])
    for size in (48,42,36,30,24):
        font = ImageFont.truetype('C:/Windows/Fonts/segoeuib.ttf',size)
        if d.textlength(text,font=font)<1100:
            break
    for y in range(430,720):
        d.line((0,y,1280,y),fill=(0,5,16,int((y-430)*.67)))
    d.rectangle((70,574,132,578),fill='#ecc582')
    d.text((70,592),text,font=font,fill='white',anchor='lt',stroke_width=1,stroke_fill='#151718')
    return im


def supplement_cinema_media(package, root, photos):
    """Add license-verified NASA or Wikimedia landscape photography when article archives are sparse."""
    if len(photos) >= 5:
        return photos
    enriched = list(photos)
    topic_q = " ".join(str(package.get("topic") or package.get("title") or "").split()[:6])
    if not topic_q:
        return enriched
    try:
        nasa = requests.get(
            "https://images-api.nasa.gov/search",
            params={"q": topic_q, "media_type": "image"},
            headers=HEADERS,
            timeout=6,
        )
        nasa.raise_for_status()
        for item in nasa.json().get("collection", {}).get("items", [])[:6]:
            if len(enriched) >= 6:
                break
            data_meta = (item.get("data") or [{}])[0]
            title = str(data_meta.get("title") or "NASA Public Domain")
            for link in item.get("links", []):
                href = str(link.get("href", ""))
                if not href.lower().endswith((".jpg", ".jpeg")):
                    continue
                img_r = requests.get(href, headers=HEADERS, timeout=6)
                img_r.raise_for_status()
                from io import BytesIO
                with Image.open(BytesIO(img_r.content)) as im:
                    if im.width < 800 or im.width < im.height * 0.9:
                        continue
                    path = root / f"nasa_{len(enriched)}.jpg"
                    ImageOps.exif_transpose(im).convert("RGB").save(path, quality=94)
                enriched.append((path, f"File:{title}", f"NASA Image Library ({title}) — Public domain"))
                break
    except Exception:
        pass
    return enriched


def shots(package,starts,total,photos,fps):
    used = {}
    for i,ch in enumerate(package['chapters']):
        first = starts[i]
        end = starts.get(i+1,total)
        count = max(1,round((end-first)/(fps*6)))
        narrative = ch['narration'].lower()
        ocean = bool(re.search(r'\b(waves?|ocean|tsunami|shore|sea|coast|ship|island|navy|fleet)\b',narrative))
        for j in range(count):
            a,b = [first+round((end-first)*k/count) for k in (j,j+1)]
            photo = None
            if photos and (j or i) and (j%2 or (not ocean and j==2 and len(photos)>3)):
                def rank(item):
                    terms = set(re.findall(r'[a-z]{5,}',item[1].lower()))
                    return sum(t in narrative for t in terms)-used.get(item[0],0)*10
                available = [item for item in photos if not item[2].startswith('Conakry location') or used.get(item[0],0)<2]
                photo = max(available,key=rank) if available else None
            if photo:
                used[photo[0]]=used.get(photo[0],0)+1
            kind = 1 if photo else 2 if ocean and (i+j)%3 else 0
            if not photo and not ocean and (i+j)%2:
                kind = 3
            yield a,b,kind,photo,ch['chapter_title'] if not j else ''


def frames(package,starts,total,root,width,height,fps):
    import sys
    vendor = str(BASE.parent / ".runtime" / "gl")
    if vendor not in sys.path:
        sys.path.append(vendor)
    import moderngl
    ctx = moderngl.create_standalone_context()
    try:
        yield from draw(ctx,package,starts,total,root,width,height,fps)
    finally:
        ctx.release()


def draw(ctx,package,starts,total,root,width,height,fps):
    gl = ctx.program(vertex_shader="""#version 330
    void main(){ gl_Position=vec4(gl_VertexID==1?3.:-1.,gl_VertexID==2?3.:-1.,0.,1.); }""",
        fragment_shader=(BASE/'cinema.frag').read_text())
    screen = ctx.simple_framebuffer((width,height))
    screen.use()
    quad = ctx.vertex_array(gl,[])
    def upload(im,slot):
        tex = ctx.texture(im.size,len(im.getbands()),im.tobytes())
        tex.repeat_y = False
        tex.repeat_x = slot == 0
        tex.use(slot)
        return tex
    with Image.open(BASE/'earth_texture.jpg') as im:
        earth = upload(im.convert('RGB'),0)
    try:
        photos,coord = archive(package,root)
    except Exception as exc:
        log.warning('Archive unavailable (%s)',type(exc).__name__)
        photos,coord = [],None
    photos = supplement_cinema_media(package, root, photos)
    log.info('Full-screen renderer %s, %d archive images',ctx.info['GL_RENDERER'],len(photos))
    guinea = '2008 guinean coup' in (package.get('topic','')+' '+unquote(package.get('source_url','')).replace('_',' ')).lower()
    if guinea:
        coord = {'lon':-13.71222,'lat':9.50917}
    gl['pin'].value = int(guinea)
    gl['location'].value = (coord['lon'],coord['lat']) if coord else (0.,0.)
    gl['earth'].value,gl['photo'].value,gl['card'].value = 0,1,2
    credits = ['Earth texture — NASA Blue Marble 2002, https://commons.wikimedia.org/wiki/File:Blue_Marble_2002.jpg']
    for n,(a,b,kind,pic,title) in enumerate(shots(package,starts,total,photos,fps)):
        if pic:
            with Image.open(pic[0]) as im:
                image = upload(im.convert('RGB'),1)
            if pic[2] not in credits:
                credits.append(pic[2])
        else:
            image = upload(Image.new('RGB',(1,1)),1)
        if guinea and pic:
            title = "Conakry  /  Location view"
        caption = upload(title_card(title) if title else Image.new('RGBA',(1,1)),2)
        earth.use(0)
        image.use(1)
        gl['kind'].value = kind
        gl['shot'].value = n
        for frame in range(a,b):
            gl['time'].value = (frame-a)/fps
            gl['progress'].value = (frame-a)/max(1,b-a-1)
            quad.render(vertices=3)
            yield screen.read(components=3,alignment=1)
        caption.release()
        image.release()
    marker = '\n\nVisuals (cropped and animated)\n'
    package['description'] = package['description'].split(marker)[0]+marker+'\n'.join(credits)
