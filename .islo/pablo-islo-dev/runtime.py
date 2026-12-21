#!/usr/bin/env python3
import argparse, json, os, signal, subprocess, sys, time, urllib.request
from pathlib import Path
p=argparse.ArgumentParser()
p.add_argument("action", choices=["start","verify","health","stop","status"])
p.add_argument("name"); p.add_argument("url"); p.add_argument("target", choices=["yes","no"])
p.add_argument("--accept",default="200"); p.add_argument("command",nargs=argparse.REMAINDER)
a=p.parse_args(); state=Path("/tmp/islo-pablo-islo-dev")/a.name; state.mkdir(parents=True,exist_ok=True)
pidfile=state/"pid"
urlfile=state/"url"
dynamic=":0/" in a.url
if dynamic and urlfile.exists():a.url=urlfile.read_text().strip()
container={"github":"pablo-doubleagent-github","dispatcher":"pablo-doubleagent-dispatcher"}.get(a.name)
def pid():
 if container:
  result=subprocess.run(["docker","inspect","--format","{{.State.Running}}",container],capture_output=True,text=True)
  return 1 if result.returncode==0 and result.stdout.strip()=="true" else None
 try:
  value=int(pidfile.read_text()); os.kill(value,0)
  stat=Path(f"/proc/{value}/stat").read_text().split()[2]
  return value if stat!="Z" else None
 except (OSError,ValueError): return None
def discover_port(root):
 ids={int(root)}; queue=[int(root)]
 while queue:
  parent=queue.pop()
  try:
   for task in Path(f"/proc/{parent}/task").iterdir():
    for child in (task/"children").read_text().split():
     value=int(child)
     if value not in ids:ids.add(value);queue.append(value)
  except OSError:pass
 inodes=set()
 for value in ids:
  try:
   for fd in Path(f"/proc/{value}/fd").iterdir():
    try:
     dest=fd.readlink().as_posix()
     if dest.startswith("socket:["):inodes.add(dest[8:-1])
    except OSError:pass
  except OSError:pass
 for line in Path("/proc/net/tcp").read_text().splitlines()[1:]:
  parts=line.split()
  if parts[3]=="0A" and parts[9] in inodes:return int(parts[1].split(":")[1],16)
 return None
def healthy():
 if ":0/" in a.url and pid():
  port=discover_port(pid())
  if not port:return False
  a.url=a.url.replace(":0/",f":{port}/");urlfile.write_text(a.url)
 try:
  with urllib.request.urlopen(a.url,timeout=2) as r: return str(r.status) in a.accept.split(",")
 except Exception: return False
def wait():
 for _ in range(120):
  if pid() and healthy(): return
  if not pid(): break
  time.sleep(0.5)
 raise SystemExit("process did not become healthy; inspect private runtime log")
if a.action in ["start","verify"]:
 if not pid():
  if dynamic:
   a.url="http://127.0.0.1:0/_doubleagent/health";urlfile.unlink(missing_ok=True)
  cmd=a.command
  if cmd and cmd[0]=="--":cmd=cmd[1:]
  if not cmd:raise SystemExit("missing repository command")
  with (state/"startup.log").open("ab") as log:
   if container:
    cmd.insert(2,"-d")
    subprocess.run(cmd,stdin=subprocess.DEVNULL,stdout=log,stderr=log,check=True)
   else:
    child=subprocess.Popen(cmd,stdin=subprocess.DEVNULL,stdout=log,stderr=log,start_new_session=True)
  if not container:pidfile.write_text(str(child.pid))
 wait()
 if a.action=="verify":print(json.dumps({"schema":1,"targets":[{"name":a.name,"url":a.url}] if a.target=="yes" else []}))
elif a.action=="health":
 wait(); print('{"schema":1,"status":"healthy"}')
elif a.action=="status":print(json.dumps({"schema":1,"state":"running" if pid() else "stopped"}))
else:
 value=pid()
 if container:
  if value:subprocess.run(["docker","stop","--time","15",container],check=True,stdout=subprocess.DEVNULL)
  pidfile.unlink(missing_ok=True)
  sys.exit(0)
 if value:
  os.killpg(value,signal.SIGTERM)
  for _ in range(200):
   if not pid():break
   time.sleep(.1)
  if pid():os.killpg(value,signal.SIGKILL)
 pidfile.unlink(missing_ok=True)
