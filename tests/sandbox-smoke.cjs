"use strict";
const assert=require("node:assert/strict");
const sandbox=require("../site/sandbox.js");
const request=(path,method="GET",body={},session=null,headers={})=>sandbox.request(path,{method,body,headers},session);
const auth=async(org,user,mode="login")=>({...await request("/auth/"+mode,"POST",{organization:org,username:user,password:"demo-only-123"}),organization:org,username:user});
(async()=>{
 sandbox.reset();
 await assert.rejects(request("/agents"),/Sign in/);
 await assert.rejects(request("/auth/login","POST",{organization:"demo",username:"owner",password:"real-secret"}),/shared public/);
 const owner=await auth("demo","owner"), approver=await auth("demo","approver");
 const other=await auth("other","tester","register");
 assert.equal((await request("/agents","GET",{},other)).length,0);
 const initial=await request("/dashboard","GET",{},owner);
 assert.equal(initial.agents,0);
 assert.equal(initial.workers,0);
 assert.deepEqual(await request("/workers","GET",{},owner),[]);
 assert.deepEqual(await request("/workflows","GET",{},owner),[]);
 const capabilities=["document.inspect","model.generate","finance.record"];
 for (const capability of capabilities) {
   await request("/policies/"+capability,"PUT",{effect:capability==="finance.record"?"approval":"allow"},owner);
 }
 const agent=await request("/agents","POST",{name:"Invoice assistant",capabilities,providers:["mock-primary"]},owner);
 await request("/workflows","POST",{name:"Invoice review",agent_id:agent.id,nodes:[
   {key:"inspect",capability:"document.inspect",args:{text:"Fictional invoice"},depends_on:[]},
   {key:"summarize",capability:"model.generate",args:{prompt:"Summarize the invoice"},depends_on:["inspect"]},
   {key:"record",capability:"finance.record",args:{reference:"INV-001",amount:100},depends_on:["summarize"]}
 ]},owner);
 const flow=(await request("/workflows","GET",{},owner))[0];
 const run=await request("/workflows/"+flow.id+"/runs","POST",{budget:5,priority:0},owner,{"Idempotency-Key":"test"});
 assert.equal(run.status,"waiting_approval");assert.equal(run.spent,4);
 assert.equal((await request("/workflows/"+flow.id+"/runs","POST",{budget:5,priority:0},owner,{"Idempotency-Key":"test"})).id,run.id);
 await assert.rejects(request("/runs/"+run.id,"GET",{},other),/not found/);
 const approval=(await request("/approvals","GET",{},owner))[0];
 await assert.rejects(request("/approvals/"+approval.id+"/approve","POST",{},owner),/separate demo approver/);
 await assert.rejects(request("/policies/document.inspect","PUT",{effect:"deny"},approver),/owner role/);
 await request("/approvals/"+approval.id+"/approve","POST",{},approver);
 assert.equal((await request("/runs/"+run.id,"GET",{},owner)).status,"completed");
 assert.equal((await request("/budgets","GET",{},owner)).spent,5);
 await assert.rejects(request("/approvals/"+approval.id+"/approve","POST",{},approver),/no longer pending/);
 await request("/policies/document.inspect","PUT",{effect:"deny"},owner);
 const denied=await request("/workflows/"+flow.id+"/runs","POST",{budget:5,priority:0},owner,{"Idempotency-Key":"denied"});
 assert.equal(denied.status,"blocked");assert.equal(denied.spent,0);
 await request("/policies/document.inspect","PUT",{effect:"allow"},owner);
 const limited=await request("/workflows/"+flow.id+"/runs","POST",{budget:2,priority:0},owner,{"Idempotency-Key":"limited"});
 assert.equal(limited.status,"blocked");assert.equal(limited.spent,1);
 await assert.rejects(request("/budgets","PUT",{limit:0},owner),/below spent/);
 await assert.rejects(request("/workflows","POST",{name:"Cycle",agent_id:flow.agent_id,nodes:[{key:"a",capability:"document.inspect",args:{},depends_on:["a"]}]},owner),/cycle/);
 assert.ok(sandbox.exportData(owner).events.length>0);
 assert.equal(sandbox.exportData(other).runs.length,0);
 sandbox.reset();assert.equal(sandbox.valid(other),false);
 console.log("Sandbox regression checks passed: anonymous access, invalid code, signup, tenant simulation, approval separation/replay, idempotency, policy deny, budget enforcement, DAG cycle, export and reset.");
})().catch(e=>{console.error(e);process.exitCode=1;});
