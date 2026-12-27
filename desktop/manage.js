"use strict";

// Only served by the management window. Nothing on this page writes on load.
(() => {
  const target = document.body.dataset.store;
  const names = {disable:"禁用登记",enable:"启用登记",hold:"暂停准入",restore:"恢复准入"};
  const glyph = {disable:"pause",enable:"check",hold:"lock",restore:"shield"};
  const states = {
    enabled:v=>v?"已启用":"已禁用", approved:v=>v?"已批准":"暂缓", visible:v=>v?"可见":"不可见"
  };
  const effects = {
    disable:"保留档案和原准入关系。已有项目副本和原生入口不受影响。",
    enable:"保留当前准入状态。仅已批准的能力可重新出现在共享目录中。",
    hold:"移除动态准入关系，保留登记和原生入口。原分类与范围将随备份保存。",
    restore:"按暂停前核准的分类和范围恢复准入。登记仍禁用时，共享目录仍不可见。"
  };
  const sheet = node("dialog");
  sheet.id="change-sheet";
  sheet.setAttribute("aria-labelledby","change-title");
  sheet.setAttribute("aria-describedby","change-effect");
  document.body.append(sheet);
  let busy=false;

  async function post(endpoint,value) {
    const response=await fetch("api/"+endpoint,{
      method:"POST",cache:"no-store",headers:{"Content-Type":"application/json"},body:JSON.stringify(value)
    });
    const data=await response.json();
    if(!response.ok)throw new Error(data.error||"操作被拒绝，请刷新后重新核对。");
    return data;
  }
  function message(area,text,ok=false) {
    const box=node("div","manage-result"+(ok?" verified":""));
    box.setAttribute("role",ok?"status":"alert");
    box.append(icon(ok?"check":"info"),node("span","",text));
    area.querySelector(".manage-result")?.remove();
    area.prepend(box);
  }
  window.setupLibrary=({file})=>{
    const area=$("setup"),head=node("div","dark setup-head"),content=node("div","setup-body");
    const heading=node("h2","","创建你的第一个 Skill 库");
    head.append(icon("library"),heading,node("p","","保存在本机，下次启动时自动打开。"));
    const location=node("div","setup-path");
    location.append(icon("doc"),node("code","",file));
    const example=node("div","setup-example");
    example.append(icon("boxes"),node("strong","","p2a-add"),tag("已禁用","hold"),tag("未准入","hold"));
    const create=button("确认创建管理库","commit",initialize,"check");
    const demo=button("先看调度演示","plain",()=>switchTo("demo"),"route");
    const actions=node("div","setup-actions");
    actions.append(create,demo);
    content.append(node("h3","","保存位置"),location,node("h3","","随库创建的示例"),example,
      node("p","","示例仅供查看。建库不会运行 Skill、授予权限或开启监测。"),actions);
    area.append(head,content);
    async function initialize(){
      if(create.disabled||loading.has("library"))return;
      create.disabled=$("refresh").disabled=true;
      create.textContent="正在创建并核对…";
      try{
        const {id}=await post("initialize",{confirmed:true});
        const data=await load("library");
        const row=data?.skills.find(r=>r.id===id);
        if(!row||row.enabled||row.visible||row.status!=="未准入"||row.manage.actions.length){
          throw new Error("尚未核对新库状态，请刷新查看，勿重复提交。");
        }
        message($("library-content"),"管理库已创建。点击 p2a-add 查看示例档案。示例保持禁用，尚未准入。",true);
        $("library-warning").hidden=true;
        $("skills").querySelector(".name")?.focus({preventScroll:true});
      }catch(err){
        create.textContent="请刷新后核对";
        message(area.hidden?$("library-content"):content,err instanceof TypeError||err instanceof SyntaxError
          ?"建库结果未知，请刷新核对，勿重复提交。":err.message);
      }finally{$("refresh").disabled=false}
    }
  };
  function comparison(plan) {
    const grid=node("table","impact");
    const head=grid.createTHead().insertRow();
    for(const title of ["影响项","变更前","变更后"]){
      const th=node("th","",title);th.scope="col";head.append(th);
    }
    const rows=grid.createTBody();
    for(const [field,label] of [["enabled","登记状态"],["approved","动态准入"],["visible","共享目录"]]){
      const tr=rows.insertRow(), changed=plan.before[field]!==plan.after[field];
      const th=node("th","",label);th.scope="row";tr.append(th);
      td(tr,states[field](plan.before[field]));
      td(tr,states[field](plan.after[field]),changed?"changed":"");
    }
    return grid;
  }
  function ask(plan,area,release) {
    const undo=!!plan.fromBackup;
    const op=names[plan.action];
    const heading=node("div","change-heading");
    const title=node("h2","",(undo?"单项恢复":op)+" · "+plan.name);
    title.id="change-title";
    heading.append(node("p","kicker",target+"  /  操作预览"),title,
      node("p","source-lineage",plan.source+"  ·  "+plan.category+"  ·  "+plan.scope),
      node("code","stable-id",plan.id));
    const content=node("div","change-body");
    if(undo)content.append(node("p","recover-note","按备份 "+plan.fromBackup+" 执行「"+op+"」，只恢复这一项。"));
    const totals=node("div","visible-count");
    totals.append(node("span","","共享目录可见总数"),node("b","",plan.visibleBefore+" → "+plan.visibleAfter));
    const effect=node("p","change-effect",effects[plan.action]);effect.id="change-effect";
    const safety=note("确认后先校验备份，再写入"+target+"。预览 3 分钟内有效。");
    content.append(comparison(plan),totals,effect,safety);
    const footer=node("div","change-footer");
    const cancel=button("取消","outline",dismiss);
    cancel.autofocus=true;
    const confirm=button(undo?"确认单项恢复":"确认"+op,"commit",apply);
    footer.append(cancel,confirm);
    sheet.replaceChildren(heading,content,footer);
    let submitting=false;
    sheet.oncancel=e=>{e.preventDefault();dismiss()};
    sheet.showModal();sheet.scrollTop=0;cancel.focus({preventScroll:true});

    function dismiss(){
      if(submitting||!sheet.open)return;
      sheet.close();
      post("cancel",{preview:plan.preview}).catch(()=>{});
      release();
    }
    async function apply(){
      if(submitting||!sheet.open)return;
      submitting=confirm.disabled=cancel.disabled=true;
      confirm.textContent="备份并核对中…";
      let saved;
      try {
        saved=await post("apply",{id:plan.id,action:plan.request,preview:plan.preview,confirmed:true});
        const data=await load("library");
        const current=lib.rows.find(row=>row.id===plan.id);
        if(!saved.verified||!data||!current||current.enabled!==saved.after.enabled||
           current.visible!==saved.after.visible||(current.status==="已批准")!==saved.after.approved||
           current.manage?.history[0]?.revision!==saved.backup) {
          throw new Error("已提交，列表尚未完成核对。请刷新检查，勿重复提交。");
        }
        sheet.close();
        viewRecord(current);
        message($("management"),(undo?"单项恢复":op)+"已完成，状态已核对。备份 "+saved.backup+"。",true);
        $("close").focus({preventScroll:true});
      }catch(err){
        sheet.close();
        const text=err instanceof TypeError||err instanceof SyntaxError
          ?"提交结果未知，请刷新并核对本项备份，勿重复提交。":err.message;
        message(area,text);
        area.querySelectorAll("button").forEach(b=>b.disabled=true);
        area.append(button("刷新并核对","plain",()=>refresh(area,plan.id),"refresh"));
      }finally{release()}
    }
  }
  async function refresh(area,key){
    const data=await load("library"), latest=lib.rows.find(r=>r.id===key);
    if(!area.isConnected||!$("details").open)return;
    if(data&&latest)viewRecord(latest);
    else message(area,"当前记录不可读，请关闭详情后刷新。");
  }
  async function preview(area,row,action){
    if(busy)return;
    busy=true;
    area.setAttribute("aria-busy","true");
    const release=()=>{busy=false;area.removeAttribute("aria-busy")};
    try {
      const plan=await post("preview",{id:row.id,action});
      if(!area.isConnected||!$("details").open){
        post("cancel",{preview:plan.preview}).catch(()=>{});
        return release();
      }
      ask(plan,area,release);
    }catch(err){
      release();
      message(area,err instanceof TypeError||err instanceof SyntaxError?"未取得预览。请检查连接后刷新。":err.message);
    }
  }
  function backups(area,row) {
    const past=row.manage.history;
    const details=node("details","backup-log");
    const summary=node("summary","","备份与恢复 · "+past.length);
    details.append(summary);
    const actions=node("div","recover-actions");
    actions.append(button("恢复上次操作前的状态","outline",()=>preview(area,row,"undo"),"refresh"));
    details.append(actions,node("p","caption","只恢复这项 Skill 最近一次操作改变的状态，保留其他变更。恢复前会再次备份。"));
    const list=node("ol");
    for(const record of past){
      const item=node("li","backup-item");
      const time=node("time","",dateTime(record.at));time.dateTime=record.at;
      item.append(node("span","","#"+record.revision),node("b","",(record.fromBackup?"恢复 · ":"")+names[record.action]),time);
      list.append(item);
    }
    details.append(list);
    if(target==="正式库"){
      details.append(node("p","backup-path","备份保存在本机 backups 目录下，子目录为 "+row.id+"。"));
    }
    area.append(details);
  }

  window.manageSkill=(body,row)=>{
    const area=node("section","management");
    area.setAttribute("aria-label","单项管理");area.id="management";
    body.append(area);
    if(!row.manage.actions.length){
      area.classList.add("locked");
      area.append(icon("lock"),node("b","","仅查看"),node("span","",row.manage.reason));
      return;
    }
    const top=node("div","manage-head");
    top.append(node("b","","单项管理"),tag(target,"purple"));
    const buttons=node("div","manage-actions");
    for(const action of row.manage.actions)
      buttons.append(button(names[action],"outline",()=>preview(area,row,action),glyph[action]));
    area.append(top,buttons,node("p","manage-hint","点击查看预览，确认后自动备份。登记与准入分别变更。"));
    if(row.status==="暂缓")area.append(node("p","manage-hint","暂停前的授权范围为全局共享，原分类为「"+row.manage.category+"」。"));
    if(row.manage.history.length)backups(area,row);
  };
})();
