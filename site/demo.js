"use strict";
const $=id=>document.getElementById(id);
const stages=["document","model","invoice"];
let waiting=false, spent=0;
function event(message){const li=document.createElement("li");li.textContent=message;$("events").append(li);}
function step(id,state){$(id).querySelector(".state").textContent=state;}
function status(state){$("status").textContent=state;}
function credits(n){spent=n;$("credits").textContent=n;}
function finish(state){waiting=false;status(state);$("approval").hidden=true;$("start").disabled=false;$("scenario").disabled=false;}
function reset(){waiting=false;stages.forEach(id=>step(id,"Ready"));credits(0);$("limit").textContent="/ 5";$("events").replaceChildren();event("Choose a scenario to start.");finish("Ready");}
$("reset").addEventListener("click",reset);
$("start").addEventListener("click",()=>{reset();const mode=$("scenario").value;$("events").replaceChildren();event("Workflow submitted; task lease claimed.");$("start").disabled=true;$("scenario").disabled=true;
if(mode==="deny"){step("document","Denied");event("Policy denied document capability. No credits consumed.");finish("Denied");return;}
step("document","Completed");credits(1);event("Document inspected; 1 credit settled.");
if(mode==="budget"){$("limit").textContent="/ 2";step("model","Blocked");event("Credit reservation refused: 3 credits needed, 1 available.");finish("Budget blocked");return;}
step("model","Completed");credits(4);event("Mock model returned; 3 credits settled.");step("invoice","Awaiting approval");status("Approval needed");event("Sensitive synthetic action paused.");waiting=true;$("approval").hidden=false;});
$("approve").addEventListener("click",()=>{if(!waiting)return;event("Simulated approver granted exact action.");step("invoice","Completed");credits(spent+1);event("Synthetic invoice recorded; 1 credit settled.");event("Outcome available for recorded replay.");finish("Completed");});
$("reject").addEventListener("click",()=>{if(!waiting)return;step("invoice","Rejected");event("Approver rejected action; no invoice credit consumed.");finish("Rejected");});
