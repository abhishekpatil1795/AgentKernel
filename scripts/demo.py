"""Reproducible local fault-injection demonstration through the API and real worker processes."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import httpx

def wait_for(fn,timeout=20):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        try:
            result=fn()
            if result:return result
        except httpx.RequestError:pass
        time.sleep(.1)
    raise RuntimeError("Timed out")

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",help="Optional new local DB path to preserve the demonstration (must not exist)")
    parser.add_argument("--report",help="Optional JSON report path")
    args=parser.parse_args()
    with tempfile.TemporaryDirectory() as d:
        db=Path(args.db or (Path(d)/"demo.db")).resolve()
        if db.exists():raise SystemExit("Demo requires a fresh DB")
        env={**os.environ,"AGENTKERNEL_DB":str(db)}
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0));port=sock.getsockname()[1]
        procs=[]
        def launch(*cmd):
            proc=subprocess.Popen([sys.executable,*cmd],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            procs.append(proc);return proc
        start=time.monotonic()
        records=[]
        def proof(name,**data):
            records.append({"check":name,**data});print(json.dumps(records[-1]),flush=True)
        try:
            launch("-m","agentkernel","--port",str(port))
            with httpx.Client(base_url=f"http://127.0.0.1:{port}/api/v1",timeout=5,trust_env=False) as c:
                wait_for(lambda:c.get("/health/ready").status_code==200)
                pw=secrets.token_urlsafe(16)
                def request(method,path,token=None,**kwargs):
                    headers=kwargs.pop("headers",{})
                    if token:headers["Authorization"]="Bearer "+token
                    res=c.request(method,path,headers=headers,**kwargs);res.raise_for_status();return res.json()
                creds={"organization":"Demo Enterprise","username":"owner","password":pw}
                owner=request("POST","/auth/register",json=creds)["token"]
                reviewer_pw=secrets.token_urlsafe(16)
                invitation=request("POST","/members",owner,json={"username":"reviewer"})
                env.pop("DATABASE_URL",None)
                code=subprocess.check_output([sys.executable,"-m","agentkernel.invite",invitation["id"]],env=env,text=True).strip()
                request("POST","/auth/accept",json={"invitation":code,"password":reviewer_pw})
                approver=request("POST","/auth/login",json={**creds,"username":"reviewer","password":reviewer_pw})["token"]
                other=request("POST","/auth/register",json={**creds,"organization":"Other Enterprise"})["token"]
                agent=request("POST","/agents",owner,json={"name":"Invoice security","capabilities":["document.inspect","model.generate","finance.record"],"providers":["mock-primary","mock-backup"]})
                for cap,effect in [("document.inspect","allow"),("model.generate","allow"),("finance.record","approval")]:
                    request("PUT","/policies/"+cap,owner,json={"effect":effect})
                nodes=[
                  {"key":"inspect","capability":"document.inspect","args":{"text":"Synthetic invoice 100 credits"}},
                  {"key":"analyze","capability":"model.generate","args":{"prompt":"Analyze synthetic invoice","simulate_failure":True}},
                  {"key":"record","capability":"finance.record","args":{"reference":"INV-001","amount":100},"depends_on":["inspect","analyze"]}]
                flow=request("POST","/workflows",owner,json={"name":"Invoice validation","agent_id":agent["id"],"nodes":nodes})
                def submit(key,budget=20):
                    return request("POST",f"/workflows/{flow['id']}/runs",owner,json={"budget":budget},headers={"Idempotency-Key":key})
                run=submit("demo-run");rid=run["id"]
                assert submit("demo-run")["id"]==rid
                assert c.get("/runs/"+rid,headers={"Authorization":"Bearer "+other}).status_code==404
                proof("tenant isolation and idempotent submission",run_id=rid)
                delayed=launch("-m","agentkernel.worker","--id","crash-worker","--lease","1.5","--delay","10")
                def details():return request("GET","/runs/"+rid,owner)
                claimed=wait_for(lambda: next((s for s in details()["steps"] if s["status"]=="RUNNING"),None))
                crash_time=time.monotonic();delayed.kill();delayed.wait(timeout=5)
                proof("worker killed during lease",step=claimed["key"],attempt=claimed["attempts"])
                launch("-m","agentkernel.worker","--id","worker-a")
                launch("-m","agentkernel.worker","--id","worker-b")
                approvals=wait_for(lambda: [a for a in request("GET","/approvals",owner) if a["run_id"]==rid and a["status"]=="PENDING"])
                assert any(s["attempts"]>=2 for s in details()["steps"])
                proof("worker recovery and authorized mock fallback",seconds=round(time.monotonic()-crash_time,3))
                aid=approvals[0]["id"]
                assert c.post(f"/approvals/{aid}/approve",headers={"Authorization":"Bearer "+owner}).status_code==403
                request("POST",f"/approvals/{aid}/approve",approver)
                final=wait_for(lambda:(x if (x:=details())["status"]=="COMPLETED" else None))
                assert final["spent"]==5 and final["reserved"]==0
                assert any(s["result"].get("provider")=="mock-backup" for s in final["steps"] if s["result"])
                proof("independent role approval and settlement",spent=final["spent"])
                before=request("GET","/budgets",owner)
                replay=request("GET",f"/runs/{rid}/replay",owner)
                assert replay["audit_chain_valid"] and not replay["external_effects"] and before==request("GET","/budgets",owner)
                proof("recorded replay",event_count=len(replay["events"]))
                request("PUT","/policies/finance.record",owner,json={"effect":"deny"})
                denied=submit("deny-run")
                failure=wait_for(lambda:(x if (x:=request("GET","/runs/"+denied["id"],owner))["status"]=="FAILED" else None))
                assert any(s["error"]=="Capability denied" for s in failure["steps"])
                proof("unauthorized action blocked")
                budget=submit("budget-run",0)
                wait_for(lambda:request("GET","/runs/"+budget["id"],owner)["status"]=="FAILED")
                assert any(a["kind"]=="budget.exceeded" for a in request("GET","/audit-events",owner))
                proof("budget exhaustion blocked")
                proof("audit chain valid",valid=request("GET","/audit/verify",owner)["valid"])
                report={"status":"passed","checks":records,"duration_seconds":round(time.monotonic()-start,3),"mode":"local SQLite WAL with real worker processes and mock tools"}
                print(json.dumps(report,indent=2))
                if args.report:Path(args.report).write_text(json.dumps(report,indent=2)+"\n")
        finally:
            for proc in procs:
                if proc.poll() is None:proc.terminate()
            for proc in procs:
                try:proc.wait(timeout=3)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()

if __name__=="__main__":main()
