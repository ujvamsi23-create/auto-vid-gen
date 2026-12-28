"""Narrated, reproducible perception experiments. Rendering never submits an upload."""
from pathlib import Path
import asyncio, json, subprocess, wave, os, shutil, time
BASE=Path(__file__).resolve().parents[1]
ROOT=BASE/'data/growth'
ROOT.mkdir(exist_ok=True,parents=True)
FF=os.getenv('FFMPEG_BIN') or shutil.which('ffmpeg') or next((BASE/'tmp/ffbin').rglob('ffmpeg*.exe'),r'C:\Program Files (x86)\EaseUS\Fixo\ffmpeg.exe')
SOUND='https://www.physicsclassroom.com/class/sound/Lesson-3/Interference-and-Beats'
CASES=[
 ("Why Do Two Steady Sounds Start Pulsing?",'Beats from two steady sound frequencies',SOUND,[
 "Listen. Can you count the pulses?",
 "That's two steady tones. One vibrates four hundred times a second. The other, four hundred and two.",
 "When their peaks line up, the sound gets louder. When a peak meets a dip, it fades. The difference gives you two pulses every second.",
 "Now I’ll move the second tone up just two more. How fast is it pulsing now?"]),
 ("Can You Make This Dot Disappear?",'Testing the blind spot of the right eye','https://www.exploratorium.edu/snacks/blind-spot',[
 "This orange dot never moves. Can you make it disappear?",
 "Hold your phone upright. Close your left eye. Keep your right eye on the plus sign.",
 "Slowly bring the phone closer, then move it back. Keep looking at the plus.",
 "When the dot lands on your blind spot, it vanishes. That's where the optic nerve leaves your eye. There are no light receptors there. Open both eyes. There it is."]),
 ("How Adding a Sound Can Make Silence",'Phase cancellation in a digital audio signal',SOUND,[
 "I'm going to make this sound disappear by adding another sound.",
 "Here's the first wave.",
 "Now I’ll add an upside down copy.",
 "They cancel. Every positive value meets an equal negative one. The result in this audio track is zero.",
 "Slide the copy back into line, and the waves add together. Same two signals. Completely different result."])]
def voice(i,j):
 path=ROOT/f'{i}-{j}.wav'
 if path.exists():return path
 import edge_tts
 for retry in range(6):
  try:
   mp=path.with_suffix('.mp3')
   asyncio.run(asyncio.wait_for(edge_tts.Communicate(CASES[i][3][j],'en-US-AndrewNeural',rate='+0%').save(str(mp)),32))
   subprocess.run([str(FF),'-loglevel','error','-y','-i',str(mp),'-ar','48000','-ac','1',str(path)],check=True,timeout=30)
   with wave.open(str(path)) as w:assert w.getnframes()>12000
   print('Voice',i,j,flush=True)
   return path
  except Exception as e:
   path.unlink(missing_ok=True)
   print('Voice retry',i,j,type(e).__name__,flush=True)
   time.sleep(3)
 raise RuntimeError('Narrator unavailable')
if __name__=='__main__':
 for i,c in enumerate(CASES):
  for j in range(len(c[3])):voice(i,j)

