"""Dry check of the brain (nothing is run): each test phrase -> the tool it picks"""
import sys,time,json,re; import os; ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0,ROOT); sys.path.insert(0,os.path.join(ROOT,'tests'))
from vc import daemon, intent, tools
import test_intent
D=[c for c in vars(daemon).values() if isinstance(c,type) and hasattr(c,'run_plan')][0]
d=D()
bad=0; tot=0; times=[]
extra={"i can't hear my friends":"volume","how's the homelab doing":"ask","click the join voice button":"screen_click","look at the error on my screen and fix it":"agent","how do i exit vim":"ask","what's on my left monitor":"screen_look","scroll down":"pointer","press enter":"press_key","remember that i like my chat at 60":"remember","move steam to the main monitor":"window_move","open my downloads folder":"open","who won the world series in 2016":"ask","what do you remember about me":"memories","it's too loud":"volume","move my mouse to the left monitor":"pointer","type hello world":"type_text","forget that thing about chat volume":"forget","update the uptime monitor":"agent","play some jams":"music_play"}
cases=[(k,v[0]) for k,v in test_intent.CASES.items()]+list(extra.items())
for q,exp in cases:
    hint=intent.match(q,{"profiles":[],"last":None})
    if hint and hint[0] in("unknown_mode","confirm"): hint=None
    if hint and hint[0]=="stop": continue
    t=time.time(); plan=d.think(q,hint); times.append(time.time()-t); tot+=1
    if not plan: print("NO PLAN",q); bad+=1; continue
    low=q.lower()
    if len(plan["steps"])>1 and not re.search(r"\b(and|then|also|plus|after that|both|everything)\b|,",low): plan["steps"]=plan["steps"][:1]
    for st in plan["steps"]:
        if st["tool"]=="agent" and intent.is_question(q) and not re.search(r"\b(can|could|will|would) you\b|\bplease\b|\b(fix|install|update|set up|do it)\b",low): st["tool"]="ask"
    for st in plan["steps"]:
        if st["tool"]=="ask" and hint and hint[0]=="agent" and not intent.is_question(q): st["tool"]="agent"
    steps=[d.plan_step(s,q,hint,len(plan["steps"])==1) for s in plan["steps"]]
    got=[s[0] for s in steps if s]
    okk = got==[exp] or (exp=="several" and len(got)>1) or (exp in got and len(got)>1 and exp!="several")
    if not okk:
        bad+=1; print(f"DIFF {q!r}: expected {exp}, hint={hint and hint[0]}, brain={[ (s[0],s[1]) for s in steps if s] or plan['reply']}  [{plan['think']}]")
times.sort(); print(f"{tot-bad}/{tot} agree; median {times[len(times)//2]*1000:.0f} ms, p90 {times[int(len(times)*.9)]*1000:.0f} ms, max {times[-1]*1000:.0f} ms")
