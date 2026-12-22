"""Built-in matcher: turn a spoken sentence into a tool call without any AI.

match(text, ctx) -> (tool, args) or None.  ctx: {"profiles": [...], "last": (tool, args) or None}
"""
import difflib
import re

NUM_WORDS = {"zero": 0, "ten": 10, "fifteen": 15, "twenty": 20, "twenty-five": 25, "thirty": 30, "thirty-five": 35,
             "forty": 40, "forty-five": 45, "fifty": 50, "sixty": 60, "seventy": 70, "seventy-five": 75,
             "eighty": 80, "ninety": 90, "hundred": 100, "a hundred": 100, "one hundred": 100, "five": 5}

UP = r"\b(up|raise|increase|louder|crank|boost|higher|bump|brighter|brighten|more)\b"
DOWN = r"\b(down|lower|decrease|quieter|reduce|drop|softer|less|dim|dimmer|darker|darken)\b"
LITTLE = r"\b(a little|little bit|a bit|a tad|a touch|slightly|a smidge|a hair|just a little|tiny bit|a notch)\b"
LOT = r"\b(a lot|way|much|a bunch|a ton|significantly|heaps|loads|big)\b"

CHANNELS = {"system": "System", "notifications": "System", "music": "Music", "spotify": "Music", "song": "Music",
            "songs": "Music", "tunes": "Music", "tune": "Music", "browser": "Browser", "firefox": "Browser", "youtube": "Browser", "video": "Browser",
            "chat": "Chat", "discord": "Chat", "call": "Chat", "game": "Games", "games": "Games",
            "gaming": "Games", "soundboard": "Soundboard", "sound board": "Soundboard", "mic": "Mic",
            "microphone": "Mic", "mike": "Mic"}
MIXES = {"headphones": "Headphones", "headphone": "Headphones", "headset": "Headphones", "speaker": "Speaker",
         "speakers": "Speaker", "soundbar": "Speaker", "sound bar": "Speaker", "record": "Record",
         "recording": "Record"}
SCREEN_WORDS = r"\b(monitors?|screens?|displays?|bright\w*|dim\w*|darker|darken)\b"
AUDIO_WORDS = r"\b(volume|audio|sound|loud\w*|quiet\w*)\b"
MON_WORDS = r"\b(left|side|vertical|portrait|main|big|middle|center|centre|primary|gaming|all|both)\b"


def norm(text):
    t = text.lower().strip()
    t = t.replace("%", " percent ").replace("’", "'")
    t = re.sub(r"[^\w\s'.-]", " ", t)
    t = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", t)
    t = re.sub(r"\b(please|pls|thanks|thank you|for me|real quick|would you|could you|can you|will you|"
               r"i want you to|i need you to|i'd like you to|go ahead and|hey|okay|ok|um|uh|just)\b", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def number(t):
    if re.search(r"\b(all the way up|max|maximum|full|fully up)\b", t):
        return 100
    if re.search(r"\bhalf(way)?\b", t) and not re.search(r"\band a half\b", t):
        return 50
    m = re.search(r"\b(\d{1,3})(?:\s*percent)?\b", t)
    if m:
        return min(100, int(m.group(1)))
    for w in sorted(NUM_WORDS, key=len, reverse=True):
        if re.search(rf"\b{w}\b", t):
            return NUM_WORDS[w]
    return None


def find_word(t, table):
    for w in sorted(table, key=len, reverse=True):
        if re.search(rf"\b{re.escape(w)}\b", t):
            return table[w], w
    return None, None


def direction_amount(t):
    """-> (direction, amount, size)"""
    n = number(t)
    size = "little" if re.search(LITTLE, t) else "lot" if re.search(LOT, t) else "normal"
    up, down = re.search(UP, t), re.search(DOWN, t)
    by = re.search(r"\bby\b", t)
    if re.search(r"\b(to|at)\s+(\d|max|half|zero|a hundred|one hundred|" + "|".join(NUM_WORDS) + r")", t) and not by:
        return "set", n, size
    if up and not (down and down.start() < up.start()):
        return "up", n, size
    if down:
        return "down", n, size
    if n is not None:
        return "set", n, size
    return None, None, size


def audio_target(t):
    mix, mw = find_word(t, MIXES)
    rest = t.replace(mw, " ") if mw else t
    ch, _ = find_word(rest, CHANNELS)
    if mix and re.search(r"\b(on|in|to|through|for)\s+(my |the )?" + re.escape(mw or ""), t) and ch:
        return ch, mix
    if ch:
        if not mix and re.search(r"\b(everywhere|overall|master|globally|(all|every|both)( of)?( my| the)? "
                                 r"(mix|mixes|outputs?))\b", t):
            mix = "all"
        return ch, mix or ""
    return (mix or ""), ""


def match(text, ctx=None):
    ctx = ctx or {}
    t = norm(text)
    if not t:
        return None
    last = ctx.get("last")

    # --- control words
    if re.fullmatch(r"(stop|cancel|never ?mind|shut up|be quiet|quiet|stop talking|that's enough|enough)( that| it)?", t):
        return "stop", {}
    if re.search(r"\b(stop|kill|cancel|end)\b.*\b(agents?|tasks?)\b", t):
        return "agent_stop", {"which": "all" if re.search(r"\b(all|every|agents|tasks)\b", t) else "last"}
    if re.fullmatch(r"(say (that|it) again|repeat( that| it)?|what did you say|come again|pardon|what was that)", t):
        return "repeat", {}
    if re.fullmatch(r"(undo( that| it)?|put it back|revert( that| it)?|change it back|go back to how it was)", t):
        return "undo", {}
    if re.fullmatch(r"(yes|yeah|yep|yup|sure|do it|go ahead|confirm(ed)?|approved?|okay do it|go for it|"
                    r"that's fine|yes do it|allow( it)?|permission granted|you have permission)", t):
        return "confirm", {"answer": True}
    if re.fullmatch(r"(no|nope|nah|don't|do not|deny|denied|no don't|no thanks|not now)", t):
        return "confirm", {"answer": False}
    if re.search(r"\b(type|paste)\b (that|it)( out| in)?$", t):
        return "type_last", {}
    if re.fullmatch(r"copy (that|it)( to (the |my )?clipboard)?", t):
        return "copy_last", {}
    if re.search(r"\b(make|save|turn|remember)\b.*\b(a |as a |into a )?(command|shortcut)\b", t):
        m = re.search(r"\b(?:called|named|as)\s+(?!a\b)(.+)$", t)
        return "command_create", {"name": m.group(1).strip() if m else ""}

    # --- explicit agent / web (before anything that keys on single words like "game" or "up")
    m = re.search(r"\b(?:have|get|prompt|tell|ask|make|spin up|start|launch|use)\b (?:an? |the )?(?:claude|agent|"
                  r"claude agent|claude code)\b(?: to| and)? (.+)$", t)
    if m:
        return "agent", {"task": m.group(1)}
    m = re.search(r"^(?:look up|search(?: the web| online| google| the internet)?(?: for)?|google|find out|"
                  r"look online for)\b (.+)$", t)
    if m:
        return "ask", {"question": m.group(1), "web": True}
    asking = bool(re.match(r"^(who|when|where|why|how (do|to|does|did|can|many|much|long|far|old|tall|big)|tell me|"
                           r"explain|what (is|are|was|were|does|do|did) (a|an|the)\b)", t))

    # --- follow-ups on the last thing
    if last and last[0] in ("volume", "brightness") and last[1].get("direction") == "set":
        last = (last[0], dict(last[1], direction="up"))      # "set it to 40" ... "a little more"
    if last and last[0] in ("volume", "brightness") and last[1].get("direction") in ("up", "down"):
        if re.fullmatch(r"(a )?(little |bit |tad )*(more|again|keep going|even more|more than that|further)( than that)?", t):
            return last[0], dict(last[1], amount=None, size="little" if "little" in t or "bit" in t else
                                 last[1].get("size", "normal"))
        if re.fullmatch(r"(too much|not (that|so) much|less|back a (bit|little)|a (bit|little) less|too far)", t):
            flip = "down" if last[1]["direction"] == "up" else "up"
            return last[0], dict(last[1], direction=flip, amount=None, size="little")
    # --- soundboard
    m = re.search(r"\bplay (?:the |a |my )?(.+?) (?:sound(?: effect)?|sfx|clip)$", t) or \
        re.search(r"\bplay (?:the |a |my )?(.+?) (?:on|from) (?:the |my )?sound ?board$", t) or \
        re.search(r"^sound ?board (.+)$", t)
    if m:
        return "soundboard", {"name": m.group(1), "action": "play"}
    if re.search(r"\b(stop|kill|silence)\b.*\b(sounds?|sound ?board|sfx)\b", t):
        return "soundboard", {"name": "", "action": "stop"}

    if last and last[0] in ("spotify_play", "music_play", "playlist_play") and re.search(
            r"\b(other one|wrong (one|song|playlist|thing)|not that( one)?|different one|next result|"
            r"(that's|that is|this is) not what i (meant|wanted|asked for))\b", t):
        return "music_play", {"request": "", "again": 1}

    # --- the agents' own desk
    mm = re.search(r"\b(hide|show|close|open|bring|stop|quit)\b.*\b(agent'?s?|claude'?s?) (own )?"
                   r"(desk|desktop|display|browser|screen)\b", t)
    if mm and len(t.split()) <= 12:
        return "agent_desk", {"state": {"hide": "hide", "close": "stop", "stop": "stop", "quit": "stop"}.get(
            mm.group(1), "show")}

    # --- the assistant's own panel
    mm = re.search(r"\b(hide|show|close|open|bring back)\b.*\b(the |your |voice |assistant )*(panel|ui|interface)\b", t)
    if mm and len(t.split()) <= 8:
        return "panel", {"state": "hide" if mm.group(1) in ("hide", "close") else "show"}

    if re.search(r"\b(silent|quiet|mute) mode\b|\b(stop|quit) (talking|speaking|replying out loud) (for now|for a while|until)\b|"
                 r"\bdon't (talk|speak)( back| out loud)?\b|\b(talk|speak) (again|back again)\b|"
                 r"\b(you can|start) (talk|speak)(ing)?( again)?\b|\bunmute yourself\b|\bmute yourself\b", t):
        off = re.search(r"\b(off|again|you can|start|unmute|disable|leave|exit)\b", t)
        return "silent_mode", {"state": "off" if off else "on"}

    # --- help, notes, status, briefing
    if re.search(r"^(help|what can you do|what can i (say|ask)|what do you do|what are your commands|"
                 r"list (your |the )?commands|what commands)\b", text.lower().strip(" ?.!")):
        return "help", {}
    if re.search(r"\b(claude|tokens?|ai)\b.*\b(usage|used|use|using|spent|burn\w*|left)\b|\b(usage|used|use|using)\b.*\b(claude|tokens?)\b", t) \
            and re.search(r"\b(how much|how many|what('s| is)|show|tell)\b", t):
        return "claude_usage", {}
    m = re.match(r"^(?:please )?(?:remember|keep in mind|don't forget|do not forget)\b[ :,]*(?:that )?(.+)$", t)
    if m and not re.search(r"\bcommand\b|^remember (me|to)\b|\?$", t) and len(m.group(1).split()) >= 2:
        return "remember", {"fact": m.group(1)}
    if re.search(r"^what do you (remember|know) about me\b|^what (have you|do you have) remembered\b|\bwhat('s| is) in your memory\b", t):
        return "memories", {}
    m = re.match(r"^forget (?:about |that )?(.+)$", t)
    if m and not re.search(r"\b(it|never mind)\b$", t):
        return "forget", {"what": m.group(1)}
    m = re.match(r"^(?:take a note|make a note|note|note that|note to self|write down|jot down)\b[ :,]*(?:that )?(.+)$", t)
    if m and not re.search(r"\bcommand\b", t):
        return "note", {"text": m.group(1)}
    if re.search(r"\b(read|what are|show|tell me)\b.*\b(my )?notes\b", t):
        return "notes_read", {}
    if re.search(r"\b(how('s| is| are)|what('s| is| are)|status)\b.*\b(agents?|tasks?)\b.*\b(doing|going|up to|status|working)?", t) \
            and re.search(r"\b(agents?|tasks?)\b", t) and not re.search(r"\b(stop|kill|cancel|start|have|get)\b", t):
        return "agent_status", {}
    if re.fullmatch(r"(good morning|good afternoon|good evening|brief me|give me (a|the) (briefing|rundown|update)|"
                    r"what's (going on|up)|status report)", t):
        return "briefing", {}
    if re.search(r"\b(how bright|what('s| is) (my |the )?brightness)\b", t):
        return "brightness_query", {}

    # --- alarms and reminders at a clock time
    CLOCK = (r"((?:\d{1,2}[:. ]?\d{2}|\d{1,2})(?:\s*(?:a\.?m\.?|p\.?m\.?|am|pm|o'clock))?"
             r"(?:\s+(?:in the |this |at )?(?:morning|afternoon|evening|night|tonight))?|noon|midday|midnight)")
    m = re.search(r"\bremind me (?:at|by) " + CLOCK + r"(?: to| that| about)? ?(.*)$", t) or \
        re.search(r"\bremind me (?:to |that |about )(?P<l>.+?) (?:at|by) " + CLOCK + "$", t)
    if m:
        gd = m.groupdict()
        return "alarm", ({"at": m.group(2), "label": gd["l"]} if gd.get("l") else
                         {"at": m.group(1), "label": m.group(2).strip()})
    m = re.search(r"\b(?:alarm|wake me(?: up)?|get me up|timer (?:until|till|til))\b.*?\b(?:for|at|to|until|till)? ?" + CLOCK, t)
    if m and re.search(r"\d|noon|midday|midnight", m.group(1)) and not re.search(r"\b(cancel|stop|clear|delete)\b", t):
        if not re.search(r"\b\d+ ?(minutes?|mins?|hours?|hrs?|seconds?|secs?)\b", t):
            return "alarm", {"at": m.group(1), "label": ""}
        return "timer", {"duration": re.sub(r".*\balarm\b", "", t), "label": ""}

    # --- timers and reminders
    m = re.search(r"\bremind me (?:in (?P<d1>.+?) to (?P<l1>.+)|to (?P<l2>.+?) in (?P<d2>.+))$", t)
    if m:
        return "timer", {"duration": m.group("d1") or m.group("d2"), "label": m.group("l1") or m.group("l2")}
    m = re.search(r"\b(?:cancel|stop|clear|delete|remove)\b (.*?)\b(timers?|reminders?|alarms?)\b", t)
    if m:
        label = re.sub(r"\b(my|the|all|every|that|this|of|a|an)\b", " ", m.group(1)).strip()
        kind = "alarm" if m.group(2).startswith("alarm") else "timer" if m.group(2).startswith("timer") else ""
        return "timer_cancel", {"label": label, "kind": "" if re.search(r"\b(all|every|everything)\b", t) else kind}
    if re.search(r"\b(how (long|much time)|time)\b.*\b(left|remaining)\b", t) or re.fullmatch(r"(any |what )?timers", t):
        return "timer_list", {}
    UNIT = r"(?:seconds?|secs?|minutes?|mins?|hours?|hrs?)"
    NAMED = r"(?:for|called|named|labell?ed|to)\s+(?:the |my |a |an )?"
    m = re.search(rf"\b(?:set |start )?(?:a |an |the )?(?:(?P<l>(?!{UNIT}\b|timer\b|half\b)[a-z]+) )?timer "
                  rf"(?:for |of )?(?P<d>.+)$", t)
    if m:
        d, label = m.group("d"), m.group("l") or ""
        if label in ("set", "start", "new", "another", "quick", "second", "kitchen") and label != "kitchen":
            label = ""
        m2 = re.match(rf"(.+?(?:{UNIT}|half))\s+{NAMED}(.+)$", d)
        if m2:
            d, label = m2.group(1), m2.group(2)
        before = re.search(rf"((?:\d+|[a-z]+)(?: and a half)? {UNIT}) timer\b", t)
        if before and not re.search(rf"\d|{UNIT}|\bhalf\b", d):      # "a 10 minute timer for the pizza"
            label, d = re.sub(rf"^{NAMED}", "", d), before.group(1)
        return "timer", {"duration": d, "label": re.sub(r"^(the|my|a|an) ", "", label)}
    m = re.search(rf"\b(?:set |start )?(?:a |an )?(.+?) timer(?:\s+{NAMED}(.+))?$", t)
    if m:
        return "timer", {"duration": m.group(1), "label": m.group(2) or ""}

    # --- info
    if re.search(r"\bwhat('s| is)? ?(the )?time\b|\bwhat time is it\b", t) or t == "time":
        return "time", {}
    if re.search(r"\bwhat('s| is)? ?(the |today's )?(date|day)\b|\bwhat day is it\b", t):
        return "date", {}
    if re.search(r"\b(weather|forecast|temperature outside|how (cold|hot|warm) is it|is it (going to |gonna )?"
                 r"(rain|snow)\w*|do i need a (coat|jacket)|(will|is) it (going to |gonna )?(rain|snow|storm|be (cold|hot|warm|nice))\w*)\b", t):
        return "weather", {"when": "tomorrow" if "tomorrow" in t else "now"}

    # --- Claude sessions
    if re.search(r"\bwhat (was|have|am|did) i (been )?(work\w*|do\w*)\b", t) or \
            re.search(r"\b(recap|summar\w+)\b.*\b(claude|sessions?|chats?|work)\b", t):
        when = ("yesterday" if "yesterday" in t else "week" if "week" in t else "today")
        return "claude_recap", {"when": when}
    m = re.search(r"^(?:please |can you |could you )?(?:continue|pick up|resume|keep going on|go back to)\b "
                  r"(?:with |on |the |my |that |working on )*(.+?)"
                  r"(?: thing| session| chat| task| conversation)?(?: from (?:last night|yesterday|earlier|today))?$", t)
    # only a short, direct "continue the X session": a long sentence that merely contains "continue" is not this
    if m and not re.search(r"\b(music|song|playing|playback|video|what i said|off of|where (i|we) left)\b", t) and \
            2 < len(m.group(1)) and len(m.group(1).split()) <= 6 and \
            re.search(r"\b(thing|session|chat|task|conversation|claude|project|work)\b", t):
        return "claude_continue", {"what": m.group(1), "task": ""}

    # --- Discord
    if re.search(r"\b(un)?deafen\b", t):
        return "discord", {"action": "deafen"}
    if re.search(r"\b(leave|disconnect|hang up|get out of)\b.*\b(voice|call|channel|vc|discord)\b", t):
        return "discord", {"action": "leave"}
    if re.search(r"\b(un)?mute\b", t) and (re.search(r"\bdiscord\b", t) or re.search(r"\b(me|myself)\b", t)) \
            and not re.search(r"\b(mic|microphone|mike)\b", t):
        return "discord", {"action": "mute"}

    # --- night mode / screen
    if re.search(r"\bnight ?(mode|light|colou?r|time mode|shift)\b|\bwarm (screen|colou?rs?)\b|\bblue light\b", t):
        state = ("off" if re.search(r"\b(off|disable|stop|out of|no more|turn it off|kill)\b", t) else
                 "auto" if re.search(r"\b(auto\w*|schedule|normal)\b", t) else
                 "on" if re.search(r"\b(on|enable|start|into|in|go|do|put|use|activate)\b", t) else "toggle")
        return "night_mode", {"state": state}
    if re.search(SCREEN_WORDS, t) and not re.search(r"\bscreenshot\b|\b(look|see|check|read|what's on)\b", t) \
            and not re.search(r"\b(lock|blank|black out)\b", t):
        d, n, size = direction_amount(t)
        if d:
            mw = re.search(MON_WORDS, t)
            if re.search(r"\b(touch ?screen|touch|small|little|bottom|edge|third)\b (monitor|screen|display|one)|"
                         r"\btouch ?screen\b", t):
                return "brightness", {"which": "touchscreen", "direction": d, "amount": n, "size": size}
            return "brightness", {"which": mw.group(1) if mw else "all", "direction": d, "amount": n, "size": size}
    if re.search(r"\b(sleep|suspend)\b", t) and re.search(r"\b(upload\w*|download\w*|transfer\w*|sync\w*|backup)\b", t):
        if re.search(r"\b(don'?t|do not|cancel|stop|never ?mind|no longer)\b", t):
            return "timer_cancel", {"kind": "sleepwatch"}
        if re.search(r"\b(when|once|after|until|as soon as|finish\w*|done|complete\w*)\b", t):
            m = re.search(r"\b((?:google )?drive |steam |the |my |this |that )*(upload|download|transfer|sync|backup)s?\b", t)
            return "sleep_after", {"what": m.group(0) if m else "upload",
                                   "blank": bool(re.search(r"\b(blank|black ?out)\b", t))}
    m = re.search(r"\b(shut ?down|power off|turn off|restart|reboot|sleep|suspend)\b.*\b(pc|computer|machine|desktop)\b|"
                  r"\bput (the |my )?(pc|computer) to (sleep)\b|^(go to sleep|shut ?down|restart|reboot)$", t)
    if m and not re.search(r"\b(server|host|proxmox|vm|container|bot|service|monitors?|screens?|"
                           r"displays?)\b", t):
        w = m.group(0)
        return "power", {"action": "sleep" if re.search(r"sleep|suspend", w) else
                         "restart" if re.search(r"restart|reboot", w) else "shutdown"}
    if re.search(r"\block\b.*\b(pc|computer|screen|it|session|machine)\b|^lock$", t):
        return "lock", {}
    SCR = r"(?:computer )?(screens?|monitors?|displays?)"
    if re.search(rf"\bun ?blank\b|\b(turn|switch|bring|put) (my |the |all (of )?(my |the )?)?{SCR} (back )?on\b|"
                 rf"\bturn on (my |the |all (of )?(my |the )?)?{SCR}\b|\bwake (up )?(my |the )?{SCR}\b", t):
        return "blank_screens", {"state": "off"}
    if re.search(rf"\b(blank|black out|blackout)\b.*\b{SCR}\b|"
                 rf"\b(turn|switch) off (my |the |all (of )?(my |the )?)?{SCR}\b|"
                 rf"\b(turn|switch) (my |the |all (of )?(my |the )?)?{SCR} off\b", t):
        return "blank_screens", {"state": "on"}
    if re.search(r"\bscreen ?shot\b|\bscreen grab\b|\bcapture (the |my )?screen\b", t):
        return "screenshot", {}

    # --- music
    if not re.search(r"\b(volume|level|loud|quiet)\b", t) and re.search(
            r"\b(what('s| is)?|which|who('s| is)) (this |that |the )?(song|track|music|playing|singing|artist)\b|"
                 r"\bwhat('s| is) (this|playing)\b|\bname of this song\b|\bwhat am i listening to\b", t):
        return "now_playing", {}
    if re.search(r"\b(what|which|list|show|tell me)\b.*\bplaylists\b|\b(what|which) (are )?(my )?daily mix(es)?\b", t):
        return "playlist_list", {"filter": "daily" if "daily" in t else ""}
    m = re.search(r"\b(?:what(?:'s| is)? (?:kind|type|sort) of (?:playlist|music) is|what(?:'s| is) (?:on|in)|"
                  r"describe|summari[sz]e|tell me about)\b (?:my |the )?(.+?)(?: playlist)?$", t)
    if m and ("playlist" in t or "mix" in t):
        return "playlist_describe", {"name": m.group(1)}
    if re.search(r"\b(don'?t|do not|hate|sick of|tired of|not a fan)\b.*\b(like|song|track|this|one)\b", t) and \
            re.search(r"\b(song|track|this one|music)\b", t):
        return "media", {"action": "next"}
    if re.search(r"\b(like|save|heart|favou?rite)\b (this|that|the) (song|track)\b", t):
        return "spotify_like", {}
    if re.search(r"\bshuffle\b", t) and not re.search(r"\bplay\b .+ \bon shuffle\b", t):
        return "spotify_mode", {"what": "shuffle", "state": "off" if re.search(r"\b(off|stop|no|don't|disable|un)\w*", t)
                                else "on" if re.search(r"\b(on|enable|start|turn on)\b", t) else "toggle"}
    if re.search(r"\b(repeat|loop)\b (this|that|the|it)\b|\b(repeat|loop) (on|off|mode)\b|\bon repeat\b|\bstop (repeating|looping)\b", t):
        return "spotify_mode", {"what": "repeat", "state": "off" if re.search(r"\b(off|stop|no|don't)\b", t)
                                else "track" if re.search(r"\b(song|track|this|it)\b", t) else "on"}
    m = re.search(r"\b(?:skip|jump|go|fast forward|rewind|seek)\b (?:ahead |forward |back |backwards? )?(?:by )?(\d+) ?(seconds?|secs?|minutes?|mins?)\b", t)
    if m:
        sec = int(m.group(1)) * (60 if m.group(2).startswith("m") else 1)
        return "spotify_seek", {"seconds": -sec if re.search(r"\b(back|backwards?|rewind)\b", t) else sec}
    m = re.search(r"\b(?:queue(?: up)?|add) (.+?)(?: to (?:the |my )?queue| next)?$", t)
    if m and ("queue" in t or t.endswith(" next")) and not re.search(r"\bcommand\b", t):
        return "spotify_queue", {"query": m.group(1)}
    m = re.search(r"\bplay (.+?) next$", t)
    if m:
        return "spotify_queue", {"query": m.group(1)}
    if re.search(r"\b(skip|next)\b( (this|the|that|a))?( (song|track|one))?$|\bnext (song|track)\b|\bskip (it|this|that)\b", t):
        return "media", {"action": "next"}
    if re.search(r"\b(previous|last|go back a?)( (song|track|one))\b|\bgo back\b$|\bprevious\b$", t):
        return "media", {"action": "previous"}
    if re.search(r"\b(restart|start over|replay|from the (top|beginning|start))\b.*\b(song|track|it|this|that)?\b", t) \
            and re.search(r"\b(song|track|this|that|it|over)\b", t) and not re.search(r"\b(service|server|bot|vm|container|pc|computer)\b", t):
        return "media", {"action": "restart"}
    if re.fullmatch(r"(play ?pause|pause play|toggle (the )?(music|playback))", t):
        return "media", {"action": "playpause"}
    if re.search(r"\b(pause|stop)\b( (the|my|this))?( (music|song|playback|spotify|track))?$", t) and \
            re.search(r"\b(pause|music|song|playback|spotify|track)\b", t):
        return "media", {"action": "pause"}
    if re.fullmatch(r"(resume|unpause|continue|play)( (the|my|some))?( (music|song|playback|spotify|it))?", t):
        return "media", {"action": "play"}
    m = re.search(r"\b(?:play|put on|throw on|listen to)\b (.+)$", t)
    if m:
        q = m.group(1).strip()
        q = re.sub(r"\b(on|in|from) spotify\b", "", q).strip()
        if q:                               # what they meant is worked out by the music brain, not by word rules
            return "music_play", {"request": q}

    # --- OBS
    if re.search(r"\b(start|begin|stop|end|finish)\b.*\brecord\w*\b", t) and not re.search(r"\b(mix|channel|volume)\b", t):
        return "obs_record", {"action": "stop" if re.search(r"\b(stop|end|finish)\b", t) else "start"}

    # --- mic effects
    m = re.search(r"\b(noise (?:suppression|cancell?ing|cancell?ation|gate)|denoise|compress(?:or|ion)|equali[sz]er|limiter)\b", t)
    if m:
        ch, _mx = audio_target(t)
        state = ("off" if re.search(r"\b(off|disable|remove|stop|no)\b", t) else
                 "on" if re.search(r"\b(on|enable|add|use|start)\b", t) else
                 "toggle" if re.search(r"\b(toggle|switch|flip)\b", t) else None)
        if state:                               # a question about an effect must never flip it
            return "mixer_fx", {"effect": m.group(1), "target": ch or "Mic", "state": state}

    # --- default audio levels
    AUD = r"\b(audio|sound|volumes?|levels?|mixer|mix)\b"
    if re.search(AUD, t) and re.search(r"\b(save|make|set|keep|store|remember)\b.*\b(default|normal|standard)\b", t) \
            and re.search(r"\b(this|these|current|as|now)\b", t):
        return "audio_default", {"action": "save"}
    if re.search(AUD, t) and re.search(r"\b(reset|restore|default|defaults|back to normal|normal|fix)\b", t) \
            and not re.search(r"\d", t):
        return "audio_default", {"action": "restore"}

    # --- mute / volume
    m = re.search(r"\b(?:turn|switch) (off|on) (?:my |the )?(.+)|\b(?:turn|switch) (?:my |the )?(.+?) (off|on)$", t)
    if m:                                   # "turn off the speaker" = mute it
        what, onoff = (m.group(2), m.group(1)) if m.group(1) else (m.group(3), m.group(4))
        ch, mix = audio_target(what)
        if ch == "Music" and not mix and len(what.split()) <= 2:
            return "media", {"action": "pause" if onoff == "off" else "play"}
        if ch and len(what.split()) <= 4:
            return "mute", {"target": ch, "mix": mix, "state": "on" if onoff == "off" else "off"}
    if re.search(r"\b(un)?mute\b|\bsilence\b", t):
        ch, mix = audio_target(t)
        state = "off" if re.search(r"\bunmute\b", t) else "toggle" if re.search(r"\btoggle\b", t) else "on"
        return "mute", {"target": ch or "Headphones", "mix": mix, "state": state}
    ch, mix = audio_target(t)
    if (ch or mix or re.search(AUDIO_WORDS, t) or re.search(r"\bturn (it|that|this) (up|down)\b", t)) and \
            (not asking or not re.search(r"\bhow (do|to|does|did|can)\b", t)) and (not asking or re.search(AUDIO_WORDS, t)):
        d, n, size = direction_amount(t)
        if d:
            return "volume", {"target": ch, "mix": mix, "direction": d, "amount": n, "size": size}
        if re.search(r"\b(what|how loud|how high|where)\b", t):
            return "volume_query", {"target": ch, "mix": mix}

    # --- modes / profiles (custom commands are matched before this, in the daemon)
    m = re.search(r"\b(?:into|in|to|on|use|activate|enable|start|go)\b (?:the |my )?([\w' -]+?) (?:mode|profile)\b", t) or \
        re.search(r"^([\w' -]+?) (?:mode|profile)$", t)
    if m:
        name = re.sub(r"^(put|switch|set|change|go|keep)\s+(me |it |audio |sound |the audio |my audio |on me )*"
                      r"(in|into|to|on)?\s*", "", m.group(1)).strip()
        name = re.sub(r"\b(audio|sound|mixer|me|my|the|on|in|into|to|a)\b", " ", name).split()
        name = " ".join(name)
        if name:
            profs = ctx.get("profiles") or []
            if difflib.get_close_matches(name.lower(), [p.lower() for p in profs], 1, 0.6):
                return "mixer_profile", {"name": name}
            return "unknown_mode", {"name": name}

    # --- apps
    m = re.search(r"^(?:open|launch|start|run|bring up|fire up|boot up)\b (?:up )?(?:the |my )?(.+)$", t)
    if m and not re.search(r"\b(agent|task|record\w*|timer)\b", t):
        return "open", {"name": re.sub(r"\b(app|application|game|program)\b", "", m.group(1)).strip()}
    m = re.search(r"^(?:close|quit|exit|kill|shut)\b (?:down )?(?:the |my )?(.+)$", t)
    if m and not re.search(r"\b(agent|task|timer|pc|computer|host|server|vm)\b", t):
        return "close_app", {"name": re.sub(r"\b(app|application|window|windows|program)\b", "", m.group(1)).strip()}

    # --- work for an agent
    if re.match(r"^(update|upgrade|fix|install|uninstall|deploy|debug|set up|setup|configure|build|write|"
                r"clean up|investigate|figure out|find out why|troubleshoot|repair|migrate|back up|backup)\b", t):
        return "agent", {"task": t}
    return None


def is_question(text):
    t = norm(text)
    return bool(re.match(r"^(what|who|whom|whose|when|where|why|how|is|are|was|were|does|do|did|should|which|"
                         r"tell me|explain|define|what's|who's|how's|convert|calculate|translate|will|would|has|have|am)\b", t)) or \
        text.strip().endswith("?")


def strip_wake(text, wake_words):
    """-> (is_command, rest). True when the text starts with a wake word (loosely heard)."""
    words = text.strip().split()
    i = 0
    while i < len(words) and re.sub(r"\W", "", words[i].lower()) in ("hey", "ok", "okay", "yo", "hi", "so", "um", "uh"):
        i += 1
    if i >= len(words):
        return False, text
    w = re.sub(r"[^\w]", "", words[i].lower())
    heard = {"computer": ["computer", "computa", "komputer", "computor", "kompyuter"],
             "jarvis": ["jarvis", "jarvi", "jarvus", "jervis", "jarves", "jarvice", "jarbis", "garvis",
                        "charvis", "jarviss", "jarvas", "jarvish", "jarv"]}
    for wake in wake_words:
        cands = heard.get(wake, [wake])
        if w in cands or (w != wake + "s" and difflib.SequenceMatcher(None, w, wake).ratio() >= 0.82):
            return True, " ".join(words[i + 1:]).lstrip(" ,.!?:;-")
    return False, text


def only_prefix(text):
    """True when the text so far is just 'hey'/'okay' and the wake word may still follow."""
    words = [re.sub(r"\W", "", w.lower()) for w in text.split()]
    return bool(words) and all(w in ("hey", "ok", "okay", "yo", "hi", "so", "um", "uh", "") for w in words)
