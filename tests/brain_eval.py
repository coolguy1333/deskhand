"""Dry check of the brain (nothing is run): prints what it decides for a list of phrases"""
import sys,time,json; import os; ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0,ROOT)
from vc import brain, tools, spotify, intent, config, daemon
cfg=config.load()
tests=sys.argv[1:] or """turn chat up a little
put music to 70
skip this song
turn chat up and skip this song
play some jams
it's too loud
i can't hear my friends
my eyes hurt, it's too bright
what time is it
what's the weather tomorrow
who won the world series in 2016
how's the homelab doing
set a timer for ten minutes for the pizza
remind me to take out the trash at 7 pm
open steam
close discord
launch a game like Portal 2
mute my mic
i'm going to bed, turn everything off
what's on my left monitor
click the join voice button
scroll down
press enter
look at the error on my screen and fix it
update my website to the latest version
remember that my chat volume should be 60 when i'm gaming
what do you remember about me
thanks
what did i just ask you
what is this song
i don't like this song
make it darker in here
take a screenshot
shut down my computer
can you move my mouse to the left monitor
turn the music down on the speaker
dim the left monitor to 30 and turn on night mode
what was i working on in claude today
read me my notes
stop talking""".splitlines()
ok=0
for q in tests:
    hint=intent.match(q,{"profiles":[],"last":None})
    if hint and hint[0] in ("unknown_mode","confirm"): hint=None
    t=time.time(); r=brain.decide(cfg,tools,q,hint=hint,recent=[],memories=["Their name is Sam."])
    dt=time.time()-t
    steps="; ".join(f"{s['tool']} {json.dumps(s['args'])}" for s in r["steps"]) if r else None
    print(f"{dt:.1f}s {q!r}\n     hint={hint and hint[0]}  => {steps or ''} {('REPLY: '+r['reply']) if r and r['reply'] and not r['steps'] else ''}  [{r and r['think']}]")
