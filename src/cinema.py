"""Full-screen documentary shots. Motion is independent of the speech/encoder pipeline."""
import html
import logging
import re
import time
from pathlib import Path
from urllib.parse import unquote, urlparse, quote

import requests
from PIL import Image, ImageDraw, ImageFont

from src.photography import commons_photos, nasa_photos, save_hd_photo
from src.render_guardrails import full_hd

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
    files = pages(titles='|'.join(names[:24]),prop='imageinfo',iiprop='size|url|extmetadata',iiurlwidth=3200)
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
        if not full_hd(info.get('width',0), info.get('height',0)) or info['width']<info['height']*.9:
            continue
        url = info.get('thumburl') or info.get('url','')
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
        path = root/f'archive{len(result)}.jpg'
        if save_hd_photo(url, path):
            if "2008 guinean coup" in page.get("title","").lower():
                credit = "Conakry location view (illustrative) — " + credit
            result.append((path,f['title'],credit))
    return result, coord


def title_card(name):
    im = Image.new('RGBA',(1920,1080))
    d = ImageDraw.Draw(im)
    text = ' '.join(name.split()[:8])
    for size in (72,63,54,45,36):
        font = ImageFont.truetype('C:/Windows/Fonts/segoeuib.ttf',size)
        if d.textlength(text,font=font)<1650:
            break
    for y in range(645,1080):
        d.line((0,y,1920,y),fill=(0,5,16,int((y-645)*.45)))
    d.rectangle((105,861,198,867),fill='#ecc582')
    d.text((105,888),text,font=font,fill='white',anchor='lt',stroke_width=1,stroke_fill='#151718')
    return im


def supplement_cinema_media(package, root, photos):
    subject = package.get("subject") or package.get("topic") or package.get("title") or ""
    q = " ".join(str(subject).split()[:6])
    selected = photos + nasa_photos(q, root, 8 - len(photos))
    if len(selected) < 4 and q:
        selected.extend(commons_photos([q], root, 6 - len(selected)))
    return selected


def shots(package,starts,total,photos,fps):
    used = {}
    last_photo = None
    for i,ch in enumerate(package['chapters']):
        first = starts[i]
        end = starts.get(i+1,total)
        count = max(1,round((end-first)/(fps*6)))
        narrative = ch['narration'].lower()
        ocean = bool(re.search(r'\b(waves?|ocean|tsunami|shore|sea|coast|ship|island|navy|fleet)\b',narrative))
        for j in range(count):
            a,b = [first+round((end-first)*k/count) for k in (j,j+1)]
            photo = None
            # Lead with relevant imagery. Keep geographic context for coastal stories.
            use_photo = count == 1 or j % 2 == 1 or (not ocean and (j == 0 or len(photos) > 3))
            if photos and use_photo:
                def rank(item):
                    terms = set(re.findall(r'[a-z]{4,}',item[1].lower())) - {'file','jpeg','image','with','view'}
                    return sum(t in narrative for t in terms)-used.get(item[0],0)*10
                available = [item for item in photos if item[0] != last_photo and (
                    not item[2].startswith('Conakry location') or used.get(item[0],0)<2)]
                photo = max(available,key=rank) if available else None
            last_photo = photo[0] if photo else None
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
    if len(photos) < min(4, max(1, round(total/(fps*12)))):
        package["visual_review"] = "Insufficient subject photography for a documentary"
    log.info('Full-screen renderer %s, %d archive images',ctx.info['GL_RENDERER'],len(photos))
    guinea = '2008 guinean coup' in (package.get('topic','')+' '+unquote(package.get('source_url','')).replace('_',' ')).lower()
    if guinea:
        coord = {'lon':-13.71222,'lat':9.50917}
    gl['pin'].value = int(guinea)
    gl['location'].value = (coord['lon'],coord['lat']) if coord else (0.,0.)
    gl['earth'].value,gl['photo'].value,gl['card'].value = 0,1,2
    credits = []
    for n,(a,b,kind,pic,title) in enumerate(shots(package,starts,total,photos,fps)):
        if kind == 0 and not any(c.startswith("Earth texture") for c in credits):
            credits.append("Earth texture — NASA Blue Marble 2002, https://commons.wikimedia.org/wiki/File:Blue_Marble_2002.jpg")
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
    if credits:
        package['description'] = package['description'].split(marker)[0]+marker+'\n'.join(credits)
