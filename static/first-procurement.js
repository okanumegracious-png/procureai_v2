/* Account-aware first procurement guide. Progress is derived from real workspace records. */
(() => {
  const panel=document.getElementById("firstProcurement");
  if(!panel)return;
  const steps=["project","request","supplier","quote","order"];
  let identity="default:member";
  let snapshot=null;
  let projects=[];
  const storageKey=()=> "procureai:first-procurement-dismissed:"+identity;
  const safeRead=key=>{try{return window.localStorage.getItem(key)==="1"}catch(_){return false}};
  const safeWrite=key=>{try{window.localStorage.setItem(key,"1")}catch(_){}};
  const count=(value)=>Array.isArray(value)?value.length:Number(value||0);
  const getCompletion=()=>{
    const metrics=snapshot?.metrics||{};
    return {
      project:projects.length>0,
      request:count(snapshot?.requests)>0,
      supplier:count(metrics.suppliers ?? snapshot?.suppliers)>0,
      quote:count(snapshot?.quotes)>0,
      order:count(snapshot?.orders)>0
    };
  };
  const render=()=>{
    if(!snapshot)return;
    const complete=getCompletion();
    const done=steps.filter(key=>complete[key]).length;
    const next=steps.find(key=>!complete[key]);
    if(done===steps.length){panel.hidden=true;return}
    panel.hidden=safeRead(storageKey());
    if(panel.hidden)return;
    panel.querySelector("#firstProcurementProgressFill").style.width=(done/steps.length*100)+"%";
    panel.querySelector("#firstProcurementProgressText").textContent=done+" of "+steps.length+" milestones complete";
    const labels={project:"Create a project",request:"Record your first requirement",supplier:"Add a supplier",quote:"Collect a quotation",order:"Review a purchase order"};
    panel.querySelector("#firstProcurementNextLabel").textContent=next?labels[next]:"All milestones complete";
    steps.forEach((key,index)=>{
      const row=panel.querySelector('[data-onboarding-step="'+key+'"]');
      row.classList.toggle("is-complete",complete[key]);
      row.classList.toggle("is-next",key===next);
      const button=row.querySelector("button");
      button.disabled=Boolean(next&&key!==next);
      button.setAttribute("aria-label",labels[key]+(complete[key]?", completed":""));
    });
  };
  const refreshProjects=async()=>{
    try{
      const response=await fetch("/api/projects",{credentials:"same-origin",cache:"no-store"});
      if(response.ok){const data=await response.json();projects=data.projects||[]}
    }catch(_){}
    render();
  };
  window.addEventListener("procureai:workspace-ready",event=>{
    const d=event.detail||{};
    identity=String(d.tenantId||"default")+":"+String(d.userId||"member");
    panel.hidden=safeRead(storageKey());
    if(snapshot)render();
  });
  window.addEventListener("procureai:dashboard-ready",event=>{
    snapshot=event.detail||{};
    refreshProjects();
  });
  panel.querySelector("#dismissFirstProcurement").addEventListener("click",()=>{
    safeWrite(storageKey());panel.hidden=true;
  });
  panel.addEventListener("click",event=>{
    const button=event.target.closest("[data-onboarding-action]");
    if(!button)return;
    const action=button.dataset.onboardingAction;
    const targets={project:()=>document.querySelector('[data-modal="projectModal"]')?.click(),request:()=>document.querySelector('[data-modal="requestModal"]')?.click(),supplier:()=>document.querySelector('.nav-item[data-page="suppliers"]')?.click(),quote:()=>document.querySelector('.nav-item[data-page="quotes"]')?.click(),order:()=>document.querySelector('.nav-item[data-page="orders"]')?.click()};
    targets[action]?.();
  });
})();
