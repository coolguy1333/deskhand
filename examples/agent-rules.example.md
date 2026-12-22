# Your own rules for every voice-control agent.
# Each line that is not a comment becomes one more HARD RULE in the instructions every agent gets
# (see "HARD RULES" in vc/agents.py). Lines starting with # are ignored. Keep them short and concrete.
# No secrets here: agents read this file and it is sent to Claude with every agent job.
#
# Examples:
# - Never reboot or shut down the servers in the rack (server1, server2).
# - Never touch the virtual machines with IDs 900-999: they belong to someone else.
# - Leave the repositories in ~/school exactly as they are.
# - My 3D printer is sent jobs through its web page; always ask before starting a print.
