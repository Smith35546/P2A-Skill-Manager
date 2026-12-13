"use strict";
const pages = [...document.querySelectorAll("[data-page]")];
function menuState(el, expanded) {
  el.setAttribute("aria-expanded", String(expanded));
  el.textContent = expanded ? "收起" : "菜单";
  document.getElementById(el.getAttribute("aria-controls")).classList.toggle("shown", expanded);
}
for (const menu of document.querySelectorAll(".menu")) {
  menu.addEventListener("click", () => menuState(menu, menu.getAttribute("aria-expanded") !== "true"));
  menu.closest("header").addEventListener("keydown", event => {
    if (event.key === "Escape" && menu.getAttribute("aria-expanded") === "true") {
      menuState(menu, false);
      menu.focus();
    }
  });
}
for (const group of document.querySelectorAll('[role="tablist"]')) {
  const tabs = [...group.querySelectorAll("button")];
  function select(next) {
    for (const tab of tabs) {
      const active = tab === next;
      tab.setAttribute("aria-selected", String(active));
      tab.tabIndex = active ? 0 : -1;
      document.getElementById(tab.getAttribute("aria-controls")).hidden = !active;
    }
  }
  tabs.forEach((tab,i) => {
    tab.addEventListener("click", () => select(tab));
    tab.addEventListener("keydown", event => {
      const n = tabs.length;
      const target = {ArrowRight:(i+1)%n,ArrowLeft:(i+n-1)%n,Home:0,End:n-1}[event.key];
      if (!Number.isInteger(target)) return;
      event.preventDefault();
      select(tabs[target]);
      tabs[target].focus();
    });
  });
}
const units = document.querySelectorAll("[data-unit]");
for (const unit of units) {
  unit.addEventListener("click", () => {
    const key = unit.dataset.unit;
    for (const button of units) button.setAttribute("aria-pressed", String(button === unit));
    const bars = [...document.querySelectorAll(".barline")];
    const values = bars.map(bar => Number(bar.dataset[key]));
    bars.forEach((bar,i) => {
      bar.querySelector("b").textContent = values[i].toLocaleString("en-US");
      bar.querySelector("i").style.width = (values[i]/Math.max(...values)*100)+"%";
    });
    document.getElementById("total").textContent = values.reduce((a,b) => a+b,0).toLocaleString("en-US");
    document.getElementById("count-note").textContent = key === "wire"
      ? "统计完整的 JSON-RPC 消息，包含转义、结构化副本等。这个样本里，两次正文读取合计 12,758 个参考 Token。"
      : "只计一份返回文本，包含返回的元数据。这个样本里，两次正文读取合计 6,094 个参考 Token。";
  });
}
if (pages.length > 1) {
  function showPage(move) {
    const skip = location.hash.match(/^#main([0-6])$/);
    const active = skip ? pages[Number(skip[1])] : pages.find(p => p.dataset.page===location.hash.slice(2)) || pages[0];
    for (const page of pages) {
      page.hidden = page !== active;
      menuState(page.querySelector(".menu"), false);
    }
    document.title = active.querySelector("h1").textContent + " · P2A Skill Manager";
    if (move) active.querySelector("main").focus({preventScroll:true});
    if (skip) active.querySelector("main").scrollIntoView();
    else window.scrollTo(0,0);
  }
  window.addEventListener("hashchange", () => showPage(true));
  document.addEventListener("click", e => {
    const a = e.target.closest('a[href^="#/"]');
    if (a && a.hash === location.hash) showPage(true);
  });
  showPage(false);
}

const demo = document.querySelector(".diagnostic");
if (demo) {
  const buttons = demo.querySelectorAll("button[data-mode]");
  for (const b of buttons) b.addEventListener("click", () => {
    const full = b.dataset.mode === "full";
    demo.classList.toggle("saturated",full);
    for (const item of buttons) item.setAttribute("aria-pressed",String(b===item));
    demo.querySelector("#queue-note").textContent = full ? "已满 64 条，丢弃新事件" : "最多暂存 64 条，当前可入队";
    demo.querySelector("#sim-note").textContent = full
      ? "新事件没有入队。后台线程继续处理队列中的旧事件，已经返回的正常响应不受影响。"
      : "新事件进入队列，后台线程负责写出。正常响应无需等待日志写完。";
  });
}
