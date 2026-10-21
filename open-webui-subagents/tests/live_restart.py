#!/usr/bin/env python
"""Live restart test: kill -9 the dev server mid-run, restart it, touch the tool from ANOTHER chat,
and expect the orphaned run's own parent to be briefed (failed/orphaned + health check).
Needs docs/dev-server.sh on :3112. python tests/live_restart.py"""
import sys,time,subprocess,os,urllib.request; sys.path.insert(0,'tests'); import live_smoke as L
api=L.Api("http://localhost:3112").signin("admin@example.com","sub-admin")
cid,am=L.send(api,(sys.argv[1] if len(sys.argv) > 1 else "qwen3.8-27b"),"Delegate to the researcher agent with the subagent tool: 'Write a detailed 3000-word essay on the history of trains, with many sections.' Then end your turn.")
idx=L.wait(lambda: L.run_index(api,cid),300,"indexed"); rid,child=next(iter(idx.items()))
L.wait(lambda: L.messages(api,cid)[am].get("done"),300,"t1"); time.sleep(3)
pid=subprocess.check_output(["pgrep","-f","open-webui serve --host 0.0.0.0 --port 3112"]).split()[0].decode()
os.kill(int(pid),9); time.sleep(2)
subprocess.Popen("setsid nohup docs/dev-server.sh >> /tmp/owui_subagents.log 2>&1 &",shell=True)
for _ in range(80):
    time.sleep(3)
    try: urllib.request.urlopen("http://localhost:3112/api/version",timeout=2); break
    except Exception: pass
api=L.Api("http://localhost:3112").signin("admin@example.com","sub-admin")
# Touch the tool from a DIFFERENT chat: the orphan's own parent is never queried.
oc,oam=L.send(api,(sys.argv[1] if len(sys.argv) > 1 else "qwen3.8-27b"),"Call subagent_tasks with action='list'. Reply with its output.")
L.wait(lambda:(x:=L.messages(api,oc)[oam]).get("done") and x,300,"other chat")
bs=L.wait(lambda: L.briefings(L.messages(api,cid)),240,"orphan briefing in the untouched parent")
print("orphan parent briefed without being queried:", rid in bs[0]["content"], "| orphaned" in bs[0]["content"] or "orphaned" in bs[0]["content"])
print(bs[0]["content"][:400])
