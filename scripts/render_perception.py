"""Vertical interactive Shorts with sample-aligned sound demonstrations."""
import math, subprocess, wave, json, functools
import numpy as np
from PIL import Image,ImageDraw,ImageFont
from scripts.perception import ROOT,FF,CASES,voice
from src.safety_filter import validate_package_safety

RATE=48000
FPS=30
MINT='#61f6cc'
GOLD='#ffab54'
WHITE='#f8fafb'
DIM='#a1b4cb'
PI=math.pi

@functools.lru_cache(None)
def font(size,bold=True):
    return ImageFont.truetype('C:/Windows/Fonts/'+('segoeuib.ttf' if bold else 'segoeui.ttf'),size)

def audio(index):
    blocks=[]
    marks=[]
    pauses=[[3.5,.3,2.5,3.25],[.15,.6,5,.7],[.25,2,.95,.2,2.3]][index]
    for j,gap in enumerate(pauses):
        with wave.open(str(voice(index,j))) as f:
            assert (f.getframerate(),f.getnchannels(),f.getsampwidth())==(RATE,1,2)
            data=np.frombuffer(f.readframes(f.getnframes()),'<i2').astype(float)/32768
        data*=.74/max(.12,np.max(abs(data)))
        start=sum(map(len,blocks))/RATE
        marks.append((start,start+len(data)/RATE))
        blocks.extend([data,np.zeros(round(gap*RATE))])
    track=np.concatenate(blocks)
    def example(j,hz,offset=0):
        a=round((marks[j][1]+.08)*RATE)
        b=round(((marks[j+1][0] if j+1<len(marks) else len(track)/RATE)-.07)*RATE)
        t=np.arange(b-a)/RATE
        env=np.clip(np.minimum(t,t[-1]-t)/.035,0,1)
        for freq,phase in zip(hz,[0,offset]):
            track[a:b]+=.09*env*np.sin(2*PI*freq*t+phase)
    if index==0:
        example(0,[400,402]);example(2,[400,402]);example(3,[400,404])
    if index==2:
        example(1,[400]);example(2,[400,400],PI);example(4,[400,400])
    return track,marks

def background(i):
    yy,xx=np.mgrid[:1920:8,:1080:8]
    light=np.exp(-((xx-450)**2+(yy-910)**2)/380000)
    col=np.array([7,14,30])+light[:,:,None]*np.array([8,24,33])
    im=Image.fromarray(col.astype('uint8')).resize((1080,1920))
    if i!=1:
        d=ImageDraw.Draw(im)
        for x in range(90,950,40):
            for y in range(530,1300,40):
                d.ellipse((x,y,x+2,y+2),fill='#295064')
    return im

def frame(index,t,dur,marks,bg):
    im=bg.copy();d=ImageDraw.Draw(im)
    def label(y,st,sz=48,color=WHITE,bold=True,x=500):
        while d.textlength(st,font=font(sz,bold))>845:sz-=2
        d.text((x,y),st,fill=color,font=font(sz,bold),anchor='mm')
    j=max(k for k,m in enumerate(marks) if t>=m[0])
    elapsed=t-marks[j][1]-.08
    label(201,'THE 50-SECOND PARADOX     /     0'+str(index+1),29,MINT)
    d.rounded_rectangle((108,261,892,268),3,fill='#2a4259')
    d.rounded_rectangle((108,261,109+783*t/dur,268),3,fill=MINT)
    if index==1:
        stage=0 if j==0 else 1 if j==1 else 2 if j==2 else 3 if t<marks[3][1]-1.8 else 4
        label(398,['Lose the orange dot','Close your left eye','Focus on the plus','Your blind spot','Open both eyes'][stage],75)
        label(530,['Hold your phone upright','Right eye on the plus','Move closer, then back','No light receptors here','The dot was always there'][stage],42,DIM)
        d.line((128,901,222,901),WHITE,14);d.line((175,854,175,948),WHITE,14)
        d.ellipse((799,873,855,929),fill=GOLD)
        if stage==3:
            d.ellipse((416,1196,584,1364),outline=MINT,width=6)
            d.line((572,1314,666,1356),MINT,18)
            d.line((327,1261,571,1310),GOLD,4)
            d.ellipse((562,1300,583,1321),GOLD)
            label(1440,'Where the optic nerve exits',37)
        else:label(1400,'Did it vanish?' if stage==4 else 'Keep your gaze on  +',44,MINT)
    else:
        def line(y,values,color,w=8):
            d.line([(95+810*k/(len(values)-1),y-float(v)) for k,v in enumerate(values)],color,width=w,joint='curve')
        x=np.linspace(0,2*PI,360)
        if index==0:
            delta=4 if j==3 and elapsed>=0 else 2
            phase=2*PI*delta*elapsed
            label(402,'Count the pulses' if j==0 else 'Two steady tones' if j==1 else 'The difference' if j==2 else 'Now count again',76)
            a=np.sin(4*x-3*t);b=np.sin(4*x-3*t+phase)
            for y,v,hz,color in [(650,a,400,MINT),(887,b,400+delta,GOLD)]:
                label(y-123,str(hz)+' Hz',36,color)
                line(y,v*64,color)
            line(1220,(a+b)*85,WHITE,10)
            label(1030,'SUM',28,DIM)
            label(1490,('4 pulses per second' if elapsed>1.7 else 'What changed?') if j==3 else '2 pulses per second' if j==2 else 'Sound on   •   Low volume',44,MINT)
        else:
            cancel=j in (2,3)
            phase=PI if cancel else 0.
            if j==4:phase=PI*(1-min(1,(t-marks[4][0])/2.2))
            label(399,['Add sound. Get silence.','One sound','Add its opposite','They cancel','Line them up'][j],72)
            v=np.sin(x*3-t*3)
            z=np.sin(x*3-t*3+phase) if j>=2 else v*0
            line(640,v*98,MINT)
            label(783,'+',65,DIM)
            line(921,z*98,GOLD)
            label(1100,'=',64,DIM)
            line(1300,(v+z)*84,WHITE)
            label(1540,'Signal = 0' if cancel else 'Same phase' if j==4 else 'Sound on   •   Low volume',40,MINT)
    return im

def render(index):
    title,topic,url,lines=CASES[index]
    p=dict(format='9:16',genre='explainer',topic=topic,title=title,source_url=url,
           source_name='Exploratorium' if index==1 else 'The Physics Classroom',
           narration=' '.join(lines),description=['Hear 400 Hz and 402 Hz together. Count the beats, then try 404 Hz. Use low volume.',
           'A blind spot experiment for your phone. Keep your right eye on the plus and move slowly.',
           'A waveform and its inverted copy cancel when mixed digitally. Listen at low volume.'][index],
           hashtags=['#Perception','#Science','#Experiment'],series='perception-v1')
    validate_package_safety(p)
    samples,marks=audio(index);dur=len(samples)/RATE
    prefix=ROOT/('experiment-'+str(index+1))
    with wave.open(str(prefix.with_suffix('.wav')),'wb') as w:
        w.setparams((1,2,RATE,0,'NONE',''));w.writeframes((samples*32767).astype('<i2').tobytes())
    bg=background(index)
    dst=prefix.with_suffix('.mp4')
    args=[str(FF),'-v','error','-y','-nostdin','-f','rawvideo','-pix_fmt','rgb24','-s','1080x1920','-framerate','30','-i','pipe:0','-i',str(prefix.with_suffix('.wav')),'-c:v','libx264','-preset','veryfast','-crf','18','-threads','4','-pix_fmt','yuv420p','-c:a','aac','-b:a','192k','-movflags','+faststart',str(dst)]
    with subprocess.Popen(args,stdin=subprocess.PIPE) as enc:
        for n in range(math.ceil(dur*FPS)):
            im=frame(index,n/FPS,dur,marks,bg)
            if n==90:im.resize((324,576)).save(prefix.with_suffix('.png'))
            enc.stdin.write(im.tobytes())
        enc.stdin.close()
        if enc.wait():raise RuntimeError('Encode failed')
    subprocess.run([str(FF),'-v','error','-xerror','-i',str(dst),'-f','null','-'],check=True)
    prefix.with_suffix('.json').write_text(json.dumps(p,indent=2),encoding='utf8')
    print(dst.name,dur,dst.stat().st_size,flush=True)
if __name__=='__main__':
    for i in range(3):render(i)
