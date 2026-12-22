#!/usr/bin/python3
"""Live agent test: a small real task, a status check, the screen-permission question, and a stop.
Uses a little Claude usage (Sonnet). Usage: tests/live_agents.py

Runs against a real running daemon on your own desktop; some checks assume optional pieces (Audio Mixer
channels, a soundboard, Spotifast playlists, a touchscreen, Steam games) and fail without them.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from live import Client  # noqa: E402


def wait_agent(c, pred, timeout=240):
    return c.wait(lambda e: e.get("event") == "agents" and any(pred(a) for a in e["agents"]), timeout)


def main():
    c = Client()
    res = []

    def check(name, good, info=""):
        res.append(bool(good))
        print(f"{'PASS' if good else 'FAIL'}  {name}  {info}", flush=True)

    # 1. a normal task with a spoken summary
    c.do("have an agent tell me how much free space is left on my home drive", tool="agent")
    time.sleep(6)
    c.do("how's the agent doing", "running", tool="agent_status")
    ev = c.wait(lambda e: e.get("event") == "history" and e["entry"]["tool"] == "agent_done", 300)
    check("agent finished with a spoken summary", ev and ev["entry"]["ok"] and len(ev["entry"]["say"]) > 10,
          repr(ev and ev["entry"]["say"]))

    # 2. screen: must ask before looking
    c.do("look at my screen and tell me which app is in the middle of the touchscreen", tool="agent")
    time.sleep(1.5)
    check("screen task asks first", c.pending and "screen" in c.pending["say"].lower(), repr(c.pending and c.pending["say"]))
    c.answer(True)
    ev = c.wait(lambda e: e.get("event") == "history" and e["entry"]["tool"] == "agent_done", 400)
    check("screen agent answered", ev and ev["entry"]["ok"], repr(ev and ev["entry"]["say"]))

    # 3. stop
    c.do("have an agent count slowly to 300 with sleep 1 between each number in a shell loop", tool="agent")
    time.sleep(12)
    c.do("stop the agent", tool="agent_stop")
    time.sleep(3)
    c.do("how's the agent doing", "no agents are running", tool="agent_status")
    print(f"\n{sum(res) + sum(c.results)}/{len(res) + len(c.results)} passed")


if __name__ == "__main__":
    main()
