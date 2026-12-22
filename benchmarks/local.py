"""Local single-host benchmark. Direct kernel calls, not HTTP or real AI latency."""
import argparse
import json
import platform
import statistics
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from agentkernel.auth import Principal, register
from agentkernel.contracts import Agent,Workflow,RunRequest
from agentkernel.kernel import create_agent,create_workflow,set_policy,submit,claim,execute,finish
from agentkernel.store import Store

def percentile(values,p):
    return sorted(values)[min(len(values)-1,max(0,int((len(values)-1)*p)))]

def main():
    args=argparse.ArgumentParser(description=__doc__)
    args.add_argument("--runs",type=int,default=100)
    args.add_argument("--workers",type=int,default=4)
    args.add_argument("--output",default=None)
    a=args.parse_args()
    assert 1<=a.runs<=1000 and 1<=a.workers<=16
    with tempfile.TemporaryDirectory() as d:
        s=Store(d+"/benchmark.db");s.initialize()
        u=register(s,"Benchmark","operator","not-production-secret")
        p=Principal(u["tenant_id"],u["user_id"],u["role"])
        with s.tx() as db:db.execute("UPDATE tenants SET budget=? WHERE id=?",(a.runs+100,p.tenant_id))
        agent=create_agent(s,p,Agent(name="Benchmark",capabilities=["document.inspect"],providers=["mock-primary"]))
        set_policy(s,p,"document.inspect","allow")
        flow=create_workflow(s,p,Workflow(name="Single step",agent_id=agent["id"],nodes=[{"key":"inspect","capability":"document.inspect","args":{"text":"Synthetic benchmark text"}}]))
        submissions=[]
        begin=time.perf_counter()
        for i in range(a.runs):
            start=time.perf_counter();submit(s,p,flow["id"],RunRequest(budget=1),f"bench-{i}");submissions.append((time.perf_counter()-start)*1000)
        submission_seconds=time.perf_counter()-begin
        def worker(i):
            timings=[]
            while True:
                start=time.perf_counter();c=claim(s,f"bench-{i}",10)
                if not c:break
                assert finish(s,c,execute(c))
                timings.append((time.perf_counter()-start)*1000)
            return timings
        start=time.perf_counter()
        with ThreadPoolExecutor(max_workers=a.workers) as pool:times=[t for timings in pool.map(worker,range(a.workers)) for t in timings]
        elapsed=time.perf_counter()-start
        with s.read() as db:
            completed=db.execute("SELECT count(*) FROM runs WHERE status='COMPLETED'").fetchone()[0]
            reserved,spent=db.execute("SELECT reserved,spent FROM tenants WHERE id=?",(p.tenant_id,)).fetchone()
        assert completed==a.runs and spent==a.runs and reserved==0
        def stats(x):return {f"p{int(p*100)}_ms":round(percentile(x,p),3) for p in (.5,.95,.99)}
        result={"environment":platform.platform(),"python":platform.python_version(),"mode":"direct kernel calls; SQLite WAL, single host, one tenant, synthetic one-step workflows; threads (not network workers)",
                "requested":a.runs,"completed":completed,"workers":a.workers,"errors":0,
                "submit_seconds":round(submission_seconds,4),"execute_seconds":round(elapsed,4),
                "execution_throughput_runs_per_second":round(completed/elapsed,2),
                "submission_latency":stats(submissions),"claim_execute_commit_latency":stats(times),
                "credited_spend":spent,"reserved":reserved,
                "limitations":"Not an HTTP benchmark, not real AI calls, no remote services. Does not establish production capacity."}
        print(json.dumps(result,indent=2))
        if a.output:Path(a.output).write_text(json.dumps(result,indent=2)+"\n")
if __name__=="__main__":main()
