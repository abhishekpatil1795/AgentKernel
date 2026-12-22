"use strict";
// Browser-only simulation. No trusted identity, real secrets, network, or external tools.
const AgentKernelSandbox = (() => {
  const KEY="agentkernel-sandbox-v2", CODE="demo-only-123", caps=["document.inspect","model.generate","finance.record"], costs={"document.inspect":1,"model.generate":3,"finance.record":1};
  let db = {workspaces:[]};
  try {const saved=JSON.parse(sessionStorage.getItem(KEY)||"null");if(saved&&Array.isArray(saved.workspaces))db=saved;}catch{}
  const save=()=>{try{sessionStorage.setItem(KEY,JSON.stringify(db));}catch{}};
  const id=()=>crypto.randomUUID(), now=()=>new Date().toISOString(), clone=x=>JSON.parse(JSON.stringify(x));
  const fail=(message,status=400)=>{const err=new Error(message);err.status=status;throw err;};
  const name=x=>{if(typeof x!=="string"||!/^[a-zA-Z0-9][a-zA-Z0-9 _.-]{0,39}$/.test(x))fail("Use a fictional name of 1–40 letters, numbers, spaces, dots or hyphens.");return x.trim();};
  const int=(x,max)=>{if(!Number.isInteger(x)||x<0||x>max)fail("Invalid numeric limit.");return x;};
  const find=(items,key)=>items.find(x=>x.id===key)||fail("Record not found.",404);
  function log(w,kind,details={},run_id=null) {w.events.unshift({seq: (w.events[0]?.seq||0)+1,kind,time:now(),run_id,details,hash:"demo-"+id()});if(w.events.length>500)w.events.pop();}
  function create(org,user){return {id:id(),org,members:[{username:user,role:"owner"}],agents:[],workflows:[],runs:[],approvals:[],policies:[],events:[],budget:{limit:1000,spent:0,reserved:0},requests:[]};}
  const nodes=[{key:"inspect",capability:"document.inspect",args:{text:"Fictional invoice INV-001"},depends_on:[]},{key:"summarize",capability:"model.generate",args:{prompt:"Summarize fictional invoice"},depends_on:["inspect"]},{key:"record",capability:"finance.record",args:{reference:"INV-001",amount:100},depends_on:["summarize"]}];
  function seed(){const w=create("demo","owner");w.members.push({username:"approver",role:"approver"});const a={id:id(),name:"Invoice review assistant",version:1,capabilities:caps,providers:["mock-primary","mock-backup"]};w.agents.push(a);w.workflows.push({id:id(),name:"Governed invoice review",version:1,agent_id:a.id,nodes});w.policies=caps.map(capability=>({capability,effect:capability==="finance.record"?"approval":"allow"}));log(w,"sandbox.initialized",{mode:"simulation"});db.workspaces.push(w);save();}
  if(!db.workspaces.some(w=>w.org==="demo"))seed();
  function identity(s){const w=db.workspaces.find(w=>w.id===s?.tenant_id&&w.org===s?.organization);const m=w?.members.find(m=>m.username===s?.username&&m.role===s?.role);return w&&m?{w,m}:null;}
  function valid(s){return !!identity(s);}
  function validateNodes(ns,agent){
    if(!Array.isArray(ns)||!ns.length||ns.length>20||JSON.stringify(ns).length>20000)fail("Use 1–20 bounded steps.");
    const seen=new Set();for(const n of ns){if(!n||typeof n!=="object"||typeof n.key!=="string"||!/^[a-zA-Z0-9_-]{1,40}$/.test(n.key)||seen.has(n.key)||!agent.capabilities.includes(n.capability)||!caps.includes(n.capability)||!Array.isArray(n.depends_on)||!n.args||typeof n.args!=="object"||Array.isArray(n.args))fail("Invalid step key, capability, arguments or dependencies.");seen.add(n.key);}
    const done=new Set(), sorted=[];while(sorted.length<ns.length){const next=ns.find(n=>!done.has(n.key)&&n.depends_on.every(d=>done.has(d)));if(!next)fail("Unknown dependency or cycle.");done.add(next.key);sorted.push(next);}return sorted;
  }
  function stop(w,r,s,status,reason){s.status=status;s.error=reason;r.status=status==="cancelled"?"cancelled":"blocked";log(w,"run."+r.status,{step:s.key,reason},r.id);}
  function advance(w,r,approved=null){
    const flow=find(w.workflows,r.workflow_id);
    for(const n of flow.nodes){const s=r.steps.find(s=>s.key===n.key);if(s.status==="completed")continue;
      const effect=w.policies.find(p=>p.capability===n.capability)?.effect||"deny";
      if(effect==="deny"){stop(w,r,s,"blocked","Capability denied by current policy.");return;}
      if(effect==="approval"&&approved!==n.key){
        s.status="waiting_approval";r.status="waiting_approval";const a={id:id(),run_id:r.id,step_key:n.key,capability:n.capability,args:clone(n.args),digest:"demo-"+id(),expires_at:new Date(Date.now()+3600000).toISOString(),status:"pending"};w.approvals.unshift(a);log(w,"approval.requested",{step:n.key},r.id);return;
      }
      const cost=costs[n.capability];if(r.spent+cost>r.budget||w.budget.spent+cost>w.budget.limit){stop(w,r,s,"blocked","Insufficient synthetic credits.");return;}
      r.spent+=cost;w.budget.spent+=cost;s.status="completed";s.attempts=1;s.result={simulated:true,message:"Synthetic "+n.capability+" completed",credits:cost};log(w,"step.completed",{step:n.key,credits:cost},r.id);
    }r.status="completed";log(w,"run.completed",{spent:r.spent},r.id);
  }
  async function request(path,{method="GET",body={},headers={}}={},session){
    const p=path.split("/").slice(1).map(decodeURIComponent), [res,key,action]=p;
    if(path==="/health/ready")return {status:"simulated"};
    if(res==="auth"&&method==="POST"){
      if(key==="logout")return {ok:true};
      const org=name(body.organization),user=name(body.username);if(body.password!==CODE)fail("Use the shared public demonstration code.",401);
      let w=db.workspaces.find(w=>w.org===org);
      if(key==="register"){if(w)fail("Workspace already exists.");if(db.workspaces.length>=15)fail("Sandbox workspace limit reached.");w=create(org,user);db.workspaces.push(w);log(w,"workspace.created");}
      else if(key!=="login")fail("Unknown action.",404);
      const m=w?.members.find(m=>m.username===user);if(!m)fail("Demo workspace or username not found.",401);save();return {token:"demo-"+id(),tenant_id:w.id,role:m.role};
    }
    const ident=identity(session);if(!ident)fail("Sign in to a fictional workspace first.",401);
    const {w,m}=ident, owner=m.role==="owner";const requireOwner=()=>{if(!owner)fail("Demo owner role required.",403);};
    let result;
    if(method==="GET"){
      if(res==="dashboard")result={agents:w.agents.length,running:0,queued:0,waiting:w.runs.filter(x=>x.status==="waiting_approval").length,workers:2,completed:w.runs.filter(x=>x.status==="completed").length,failed:w.runs.filter(x=>x.status==="failed").length,blocked:w.runs.filter(x=>x.status==="blocked").length,budget:w.budget.limit,spent:w.budget.spent,reserved:0};
      else if(res==="workers")result=[{id:"sim-worker-a",status:"simulated",last_seen:now()},{id:"sim-worker-b",status:"simulated",last_seen:now()}];
      else if(res==="budgets")result=w.budget;
      else if(res==="audit-events")result=w.events;
      else if(res==="runs"&&key){const r=find(w.runs,key);result=action==="replay"?w.events.filter(e=>e.run_id===r.id).slice().reverse():r;}
      else if(["agents","workflows","runs","approvals","policies"].includes(res)&&!key)result=w[res];
      else fail("Unknown sandbox route.",404);
      return clone(result);
    }
    if(res==="approvals"&&method==="POST"){if(owner)fail("A separate demo approver must decide.",403);const a=find(w.approvals,key),r=find(w.runs,a.run_id);if(!["approve","reject"].includes(action)||a.status!=="pending"||r.status!=="waiting_approval")fail("Approval is no longer pending.");const s=r.steps.find(s=>s.key===a.step_key);if(Date.parse(a.expires_at)<Date.now()){a.status="expired";stop(w,r,s,"blocked","Approval expired.");save();fail("Approval expired.");}
      a.status=action==="approve"?"approved":"rejected";log(w,"approval."+a.status,{step:a.step_key},r.id);if(action==="approve")advance(w,r,a.step_key);else stop(w,r,s,"blocked","Approver rejected this action.");result=a;
    }else{requireOwner();
      if(res==="agents"&&method==="POST"){if(w.agents.length>=100)fail("Agent limit reached.");const n=name(body.name);if(!Array.isArray(body.capabilities)||!body.capabilities.length||body.capabilities.some(c=>!caps.includes(c))||!Array.isArray(body.providers)||body.providers.some(p=>!["mock-primary","mock-backup"].includes(p)))fail("Choose registered simulated capabilities and providers.");result={id:id(),name:n,version:1+w.agents.filter(a=>a.name===n).length,capabilities:[...new Set(body.capabilities)],providers:[...new Set(body.providers)]};w.agents.unshift(result);log(w,"agent.registered",{id:result.id});}
      else if(res==="workflows"&&method==="POST"&&!key){if(w.workflows.length>=100)fail("Workflow limit reached.");const n=name(body.name),agent=find(w.agents,body.agent_id);result={id:id(),name:n,agent_id:agent.id,version:1+w.workflows.filter(f=>f.name===n).length,nodes:validateNodes(body.nodes,agent)};w.workflows.unshift(result);log(w,"workflow.registered",{id:result.id});}
      else if(res==="workflows"&&action==="runs"&&method==="POST"){const flow=find(w.workflows,key),requestKey=headers["Idempotency-Key"];if(!requestKey)fail("Missing request key.");const previous=w.requests.find(x=>x.key===requestKey);if(previous)return clone(find(w.runs,previous.id));if(w.runs.length>=200)fail("Run limit reached.");result={id:id(),workflow_id:flow.id,budget:int(body.budget,1000000),priority:int(body.priority,10),spent:0,status:"running",created_at:now(),steps:flow.nodes.map(n=>({key:n.key,capability:n.capability,status:"queued",attempts:0}))};w.runs.unshift(result);w.requests.push({key:requestKey,id:result.id});log(w,"run.submitted",{},result.id);advance(w,result);}
      else if(res==="runs"&&action==="cancel"&&method==="POST"){const r=find(w.runs,key);if(r.status!=="waiting_approval")fail("Only waiting demo runs can be cancelled.");r.status="cancelled";for(const s of r.steps)if(s.status!=="completed")s.status="cancelled";for(const a of w.approvals)if(a.run_id===r.id&&a.status==="pending")a.status="cancelled";log(w,"run.cancelled",{},r.id);result=r;}
      else if(res==="policies"&&method==="PUT"){if(!caps.includes(key)||!["allow","deny","approval"].includes(body.effect))fail("Invalid policy.");w.policies=w.policies.filter(p=>p.capability!==key);result={capability:key,effect:body.effect};w.policies.push(result);log(w,"policy.updated",result);}
      else if(res==="budgets"&&method==="PUT"){const limit=int(body.limit,10000000);if(limit<w.budget.spent)fail("Limit cannot be below spent credits.");w.budget.limit=limit;result=w.budget;log(w,"budget.updated",{limit});}
      else if(res==="members"&&method==="POST"){const username=name(body.username);if(body.password!==CODE||w.members.some(m=>m.username===username)||w.members.length>=30)fail("Invalid or duplicate demo member.");result={username,role:"approver"};w.members.push(result);log(w,"member.created",{username,role:"approver"});}
      else fail("Unknown sandbox operation.",404);
    }save();return clone(result);
  }
  function exportData(s){const ident=identity(s);if(!ident)fail("Sign in first.");const {w}=ident;return clone({mode:"browser-only simulation",agents:w.agents,workflows:w.workflows,runs:w.runs,approvals:w.approvals,policies:w.policies,budget:w.budget,events:w.events});}
  function reset(){db={workspaces:[]};seed();}
  return {request,valid,exportData,reset};
})();
if(typeof module!=="undefined")module.exports=AgentKernelSandbox;
