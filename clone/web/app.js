const NS = "http://www.w3.org/2000/svg";
const $ = (s) => document.querySelector(s);

const state = {
  topology: { devices: [], links: [] },
  catalog: {},
  status: {},
  captures: [],
  mode: "demo",
  selected: null,
  connectMode: false,
  connectFrom: null,
  drag: null,
};

async function api(path, opts = {}) {
  const r = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!r.ok) {
    let msg = r.status;
    try { msg = (await r.json()).detail || msg; } catch (e) {}
    throw new Error(msg);
  }
  return r.json();
}

function el(tag, attrs = {}, parent) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (parent) parent.appendChild(e);
  return e;
}

function usedPorts(devId) {
  const used = new Set();
  for (const l of state.topology.links) {
    if (l.a === devId) used.add(l.a_port);
    if (l.b === devId) used.add(l.b_port);
  }
  return used;
}

function firstFreePort(dev) {
  const used = usedPorts(dev.id);
  const n = state.catalog[dev.type].ports;
  for (let i = 0; i < n; i++) if (!used.has(i)) return i;
  return null;
}

function devById(id) {
  return state.topology.devices.find((d) => d.id === id);
}

function center(d) {
  return { x: d.x + 60, y: d.y + 32 };
}

function renderPalette() {
  const p = $("#palette");
  p.innerHTML = '<div class="palette-title">设备</div>';
  for (const [type, cfg] of Object.entries(state.catalog)) {
    const card = document.createElement("div");
    card.className = "dev-card";
    card.innerHTML = `<span class="dev-dot" style="background:${cfg.color}"></span>
      <span>${cfg.label}<small>${cfg.ports} 端口 · ${cfg.ram}</small></span>`;
    card.onclick = () => addDevice(type);
    p.appendChild(card);
  }
}

async function addDevice(type) {
  const wrap = $("#canvas-wrap").getBoundingClientRect();
  const n = state.topology.devices.length;
  const x = 80 + (n % 5) * 170;
  const y = 80 + Math.floor(n / 5) * 110;
  try {
    const d = await api("/api/devices", {
      method: "POST",
      body: JSON.stringify({ type, x, y }),
    });
    state.topology.devices.push(d);
    state.selected = d.id;
    render();
  } catch (e) { alert("添加失败：" + e.message); }
}

function renderDevices() {
  const g = $("#devices");
  g.innerHTML = "";
  for (const d of state.topology.devices) {
    const cfg = state.catalog[d.type];
    const st = state.status[d.id] || "stopped";
    const color = st === "running" ? "#3fb950" : st === "stopped" ? "#7d8899" : "#d29922";
    const node = el("g", { class: "dev" + (state.selected === d.id ? " selected" : ""), transform: `translate(${d.x},${d.y})` }, g);
    el("rect", { class: "box", width: 120, height: 64, rx: 10 }, node);
    el("circle", { class: "st", cx: 12, cy: 12, r: 5, fill: color }, node);
    el("text", { class: "name", x: 24, y: 16 }, node).textContent = d.name;
    el("text", { class: "kind", x: 12, y: 46 }, node).textContent = cfg.label;
    node.addEventListener("pointerdown", (ev) => startDrag(ev, d, node));
    node.addEventListener("click", (ev) => {
      if (state.drag && state.drag.moved) return;
      ev.stopPropagation();
      onDeviceClick(d);
    });
    node.addEventListener("dblclick", (ev) => {
      ev.stopPropagation();
      if (state.connectMode) return;
      state.selected = d.id;
      render();
      openConsole();
    });
  }
}

function renderLinks() {
  const g = $("#links");
  g.innerHTML = "";
  for (const l of state.topology.links) {
    const a = devById(l.a), b = devById(l.b);
    if (!a || !b) continue;
    const pa = center(a), pb = center(b);
    const line = el("line", { class: "link", x1: pa.x, y1: pa.y, x2: pb.x, y2: pb.y }, g);
    line.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      if (!confirm("删除这条连线？")) return;
      try {
        await api("/api/links/" + l.id, { method: "DELETE" });
        state.topology.links = state.topology.links.filter((x) => x.id !== l.id);
        render();
      } catch (e) { alert("删除失败：" + e.message); }
    });
  }
}

function renderInspector() {
  const box = $("#inspector");
  const d = devById(state.selected);
  if (!d) { box.classList.add("hidden"); return; }
  box.classList.remove("hidden");
  const cfg = state.catalog[d.type];
  $("#ins-name").textContent = d.name;
  $("#ins-type").textContent = cfg.label;
  $("#ins-status").textContent = state.status[d.id] || "stopped";
  const used = usedPorts(d.id);
  $("#ins-ports").textContent = `${used.size} / ${cfg.ports}`;

  const pm = $("#ins-portmap");
  pm.innerHTML = "";
  for (let i = 0; i < cfg.ports; i++) {
    const cap = state.captures.find((c) => c.dev_id === d.id && c.port === i);
    const chip = document.createElement("div");
    chip.className = "port" + (used.has(i) ? " used" : "") + (cap ? " capturing" : "");
    chip.textContent = i;
    chip.title = `${cfg.if_prefix}${i} ${used.has(i) ? "已连接" : "空闲"} · 点击${cap ? "停止抓包并下载" : "开始抓包"}`;
    chip.onclick = () => toggleCapture(d, i, !!cap);
    pm.appendChild(chip);
  }

  const isPc = d.type === "pc";
  document.querySelectorAll(".pc-only").forEach((n) => n.classList.toggle("off", !isPc));
  if (isPc) {
    $("#ins-pc").textContent = d.pc && d.pc.ip ? `${d.pc.ip} / ${d.pc.mask}` : "未配置";
  }

  const list = $("#ins-links");
  list.innerHTML = "";
  const links = state.topology.links.filter((l) => l.a === d.id || l.b === d.id);
  if (!links.length) {
    list.innerHTML = '<div class="muted">暂无连接</div>';
  }
  for (const l of links) {
    const mine = l.a === d.id;
    const other = devById(mine ? l.b : l.a);
    if (!other) continue;
    const myPort = mine ? l.a_port : l.b_port;
    const otherPort = mine ? l.b_port : l.a_port;
    const ocfg = state.catalog[other.type];
    const row = document.createElement("div");
    row.className = "link-row";
    row.innerHTML = `<span>${cfg.if_prefix}${myPort}</span>
      <span class="arrow">↔</span>
      <span>${other.name} ${ocfg.if_prefix}${otherPort}</span>`;
    const del = document.createElement("button");
    del.textContent = "×";
    del.title = "删除连线";
    del.onclick = async () => {
      try {
        await api("/api/links/" + l.id, { method: "DELETE" });
        state.topology.links = state.topology.links.filter((x) => x.id !== l.id);
        render();
      } catch (e) { alert("删除失败：" + e.message); }
    };
    row.appendChild(del);
    list.appendChild(row);
  }
}

function render() {
  renderPalette();
  renderLinks();
  renderDevices();
  renderInspector();
  const badge = $("#mode");
  if (state.mode !== "docker") {
    badge.textContent = "演示模式（无 Docker）";
    badge.className = "badge demo";
  } else if (!state.wiring) {
    badge.textContent = "Docker 模式 · 需要 root + Linux";
    badge.className = "badge demo";
    badge.title = "起路由器和连线需要 Linux 宿主机上的 root / ip / nsenter";
  } else {
    badge.textContent = "Docker 模式";
    badge.className = "badge docker";
  }
}

async function refresh() {
  const s = await api("/api/state");
  state.status = s.status;
  state.mode = s.mode;
  state.wiring = s.wiring;
  try { state.captures = await api("/api/captures"); } catch (e) { state.captures = []; }
  if (state.drag) return;
  state.topology = s.topology;
  state.catalog = s.catalog;
  render();
}

function startDrag(ev, d, node) {
  if (state.connectMode) return;
  const wrap = $("#canvas-wrap").getBoundingClientRect();
  state.drag = {
    id: d.id,
    dx: ev.clientX - wrap.left - d.x,
    dy: ev.clientY - wrap.top - d.y,
    x0: d.x,
    y0: d.y,
    moved: false,
  };
  node.setPointerCapture(ev.pointerId);
  const move = (e) => {
    const dr = state.drag;
    if (!dr) return;
    d.x = Math.max(0, e.clientX - wrap.left - dr.dx);
    d.y = Math.max(0, e.clientY - wrap.top - dr.dy);
    if (Math.abs(d.x - dr.x0) > 2 || Math.abs(d.y - dr.y0) > 2) dr.moved = true;
    node.setAttribute("transform", `translate(${d.x},${d.y})`);
    renderLinks();
  };
  const up = async () => {
    node.removeEventListener("pointermove", move);
    node.removeEventListener("pointerup", up);
    const dr = state.drag;
    state.drag = null;
    if (dr && dr.moved) {
      try {
        await api("/api/devices/" + d.id, { method: "PATCH", body: JSON.stringify({ x: d.x, y: d.y }) });
      } catch (e) {}
    }
    render();
  };
  node.addEventListener("pointermove", move);
  node.addEventListener("pointerup", up);
}

async function onDeviceClick(d) {
  if (state.connectMode) {
    if (!state.connectFrom) {
      state.connectFrom = d.id;
      $("#hint").textContent = `已选 ${d.name}，再点另一台设备完成连线`;
      return;
    }
    if (state.connectFrom === d.id) {
      state.connectFrom = null;
      $("#hint").textContent = "已取消";
      return;
    }
    const a = devById(state.connectFrom);
    const pa = firstFreePort(a), pb = firstFreePort(d);
    if (pa === null || pb === null) { alert("端口已用完"); return; }
    try {
      const link = await api("/api/links", {
        method: "POST",
        body: JSON.stringify({ a: a.id, a_port: pa, b: d.id, b_port: pb }),
      });
      state.topology.links.push(link);
      state.connectFrom = null;
      $("#hint").textContent = "连线成功";
      render();
    } catch (e) { alert("连线失败：" + e.message); }
    return;
  }
  state.selected = d.id;
  render();
}

async function startSelected() {
  const d = devById(state.selected);
  if (!d) return;
  try {
    await api(`/api/devices/${d.id}/start`, { method: "POST" });
    state.status[d.id] = "running";
    render();
  } catch (e) { alert("启动失败：" + e.message); }
}

async function stopSelected() {
  const d = devById(state.selected);
  if (!d) return;
  try {
    await api(`/api/devices/${d.id}/stop`, { method: "POST" });
    state.status[d.id] = "stopped";
    render();
  } catch (e) { alert("停止失败：" + e.message); }
}

async function renameSelected() {
  const d = devById(state.selected);
  if (!d) return;
  const name = prompt("设备名称", d.name);
  if (!name || name.trim() === d.name) return;
  try {
    const r = await api("/api/devices/" + d.id, {
      method: "PATCH",
      body: JSON.stringify({ name: name.trim() }),
    });
    d.name = r.name;
    render();
  } catch (e) { alert("重命名失败：" + e.message); }
}

async function resetSelected() {
  const d = devById(state.selected);
  if (!d) return;
  if (!confirm(`重置 ${d.name}？容器和已保存的配置都会清空。`)) return;
  try {
    const r = await api(`/api/devices/${d.id}/reset`, { method: "POST" });
    state.status[d.id] = r.status;
    render();
    $("#hint").textContent = `${d.name} 已重置并重新启动`;
  } catch (e) { alert("重置失败：" + e.message); }
}

function openPcConfig() {
  const d = devById(state.selected);
  if (!d || d.type !== "pc") return;
  const c = d.pc || {};
  $("#pc-title").textContent = `${d.name} · IP 配置`;
  $("#pc-ip").value = c.ip || "";
  $("#pc-mask").value = c.mask || "255.255.255.0";
  $("#pc-gw").value = c.gateway || "";
  $("#pc-dns1").value = c.dns1 || "";
  $("#pc-dns2").value = c.dns2 || "";
  $("#pc-msg").textContent = "";
  $("#pc-config").classList.remove("hidden");
  $("#pc-ip").focus();
}

async function savePcConfig() {
  const d = devById(state.selected);
  if (!d) return;
  const body = {
    ip: $("#pc-ip").value.trim(),
    mask: $("#pc-mask").value.trim(),
    gateway: $("#pc-gw").value.trim(),
    dns1: $("#pc-dns1").value.trim(),
    dns2: $("#pc-dns2").value.trim(),
  };
  const btn = $("#pc-save");
  btn.disabled = true;
  $("#pc-msg").textContent = "正在应用...";
  try {
    const r = await api(`/api/devices/${d.id}/pc-config`, {
      method: "POST",
      body: JSON.stringify(body),
    });
    d.pc = r.pc;
    render();
    $("#pc-msg").textContent = r.applied
      ? "已写入并应用。"
      : "已保存。设备未运行或还没连线，启动 / 连线后会自动应用。";
  } catch (e) {
    $("#pc-msg").textContent = "保存失败：" + e.message;
  } finally {
    btn.disabled = false;
  }
}

async function exportConfig() {
  const d = devById(state.selected);
  if (!d) return;
  try {
    const r = await api(`/api/devices/${d.id}/config`);
    const blob = new Blob([r.text || ""], { type: "text/plain;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${d.name.replace(/[\\/:*?"<>|]/g, "_")}.cfg`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 2000);
    $("#hint").textContent = `已导出 ${d.name} 的配置`;
  } catch (e) {
    alert("导出失败：" + e.message);
  }
}

function importConfig() {
  const d = devById(state.selected);
  if (!d) return;
  const input = $("#cfg-file");
  input.value = "";
  input.onchange = async () => {
    const file = input.files[0];
    if (!file) return;
    const text = await file.text();
    const warn = d.type === "router"
      ? `导入 ${file.name} 到 ${d.name}？设备会重启并加载新配置，当前运行配置会丢失。`
      : `导入 ${file.name} 到 ${d.name}？当前 IP 配置会被覆盖。`;
    if (!confirm(warn)) return;
    try {
      const r = await api(`/api/devices/${d.id}/config`, {
        method: "POST",
        body: JSON.stringify({ text }),
      });
      if (r.restarted) state.status[d.id] = r.status;
      await refresh();
      $("#hint").textContent = r.restarted
        ? `${d.name} 已重启并加载新配置`
        : r.applied
          ? `${d.name} 配置已应用`
          : `${d.name} 配置已保存，启动后生效`;
    } catch (e) {
      alert("导入失败：" + e.message);
    }
  };
  input.click();
}

async function toggleCapture(d, port, stop) {
  try {
    const r = await api(`/api/devices/${d.id}/capture`, {
      method: "POST",
      body: JSON.stringify({ port, start: !stop }),
    });
    if (stop) {
      if (r.file) {
        const a = document.createElement("a");
        a.href = `/api/captures/${encodeURIComponent(r.file)}`;
        a.download = r.file;
        a.click();
      }
      $("#hint").textContent = r.file ? `抓包已保存：${r.file}` : "抓包已停止";
    } else {
      $("#hint").textContent = `正在 ${d.name} ${state.catalog[d.type].if_prefix}${port} 抓包，再点端口停止`;
    }
    await refresh();
  } catch (e) {
    alert("抓包失败：" + e.message);
  }
}

async function exportScenario() {
  try {
    const r = await api("/api/scenario/export");
    const blob = new Blob([JSON.stringify(r, null, 2)], {
      type: "application/json;charset=utf-8",
    });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    const ts = new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-");
    a.download = `ensp-scene-${ts}.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 2000);
    $("#hint").textContent = `已导出场景：${r.devices.length} 台设备，${r.links.length} 条连线`;
  } catch (e) {
    alert("导出场景失败：" + e.message);
  }
}

function importScenario() {
  const input = $("#scene-file");
  input.value = "";
  input.onchange = async () => {
    const file = input.files[0];
    if (!file) return;
    let data;
    try {
      data = JSON.parse(await file.text());
    } catch (e) {
      alert("不是合法的 JSON 文件");
      return;
    }
    const msg = `导入 ${file.name}？当前拓扑（${state.topology.devices.length} 台设备）会被替换，`
      + `现有容器和配置会删除。\n新场景：${(data.devices || []).length} 台设备，`
      + `${(data.links || []).length} 条连线。`;
    if (!confirm(msg)) return;
    try {
      const r = await api("/api/scenario/import", {
        method: "POST",
        body: JSON.stringify(data),
      });
      state.selected = null;
      await refresh();
      $("#hint").textContent = `场景已导入：${r.devices} 台设备，${r.links} 条连线。点“全部启动”运行。`;
    } catch (e) {
      alert("导入场景失败：" + e.message);
    }
  };
  input.click();
}

async function delSelected() {
  const d = devById(state.selected);
  if (!d) return;
  if (!confirm(`删除 ${d.name}？容器和已保存的配置都会删除。`)) return;
  try {
    await api("/api/devices/" + d.id, { method: "DELETE" });
    state.selected = null;
    await refresh();
  } catch (e) { alert("删除失败：" + e.message); }
}

let consoleWs = null;
let term = null;
let fitAddon = null;

function ensureTerm() {
  if (term) return;
  term = new Terminal({
    cursorBlink: true,
    fontSize: 13,
    fontFamily: 'Consolas, "Cascadia Mono", "Microsoft YaHei", monospace',
    theme: {
      background: "#0a0e14",
      foreground: "#c8d3e0",
      cursor: "#4f8cff",
      selectionBackground: "#264f78",
    },
    scrollback: 5000,
  });
  fitAddon = new FitAddon.FitAddon();
  term.loadAddon(fitAddon);
  term.open($("#console-term"));
  term.onData((d) => {
    if (consoleWs && consoleWs.readyState === 1) {
      consoleWs.send(JSON.stringify({ t: "i", d }));
    }
  });
  term.onResize(({ cols, rows }) => {
    if (consoleWs && consoleWs.readyState === 1) {
      consoleWs.send(JSON.stringify({ t: "r", c: cols, r: rows }));
    }
  });
}

function openConsole() {
  const d = devById(state.selected);
  if (!d) return;
  $("#console").classList.remove("hidden");
  $("#console-title").textContent = `${d.name} 控制台`;
  ensureTerm();
  term.reset();
  requestAnimationFrame(() => {
    fitAddon.fit();
    term.focus();
  });
  if (consoleWs) {
    consoleWs.onmessage = null;
    consoleWs.onclose = null;
    try { consoleWs.close(); } catch (e) {}
  }
  const proto = location.protocol === "https:" ? "wss" : "ws";
  consoleWs = new WebSocket(`${proto}://${location.host}/ws/console/${d.id}`);
  consoleWs.onmessage = (e) => {
    let m;
    try { m = JSON.parse(e.data); } catch (err) { term.write(e.data); return; }
    if (m.t === "o") term.write(m.d);
    else if (m.t === "x") term.write("\r\n\x1b[90m[会话结束]\x1b[0m\r\n");
  };
  consoleWs.onopen = () => {
    fitAddon.fit();
    consoleWs.send(JSON.stringify({ t: "r", c: term.cols, r: term.rows }));
    term.focus();
  };
  consoleWs.onclose = () => {
    term.write("\r\n\x1b[90m[连接已关闭]\x1b[0m\r\n");
  };
}

async function openSelfcheck() {
  const box = $("#selfcheck");
  const body = $("#selfcheck-body");
  box.classList.remove("hidden");
  body.innerHTML = '<div class="muted">检查中...</div>';
  try {
    const r = await api("/api/selfcheck");
    body.innerHTML = "";
    for (const c of r.checks) {
      const row = document.createElement("div");
      row.className = "sc-row " + (c.ok ? "ok" : "bad");
      for (const [cls, text] of [
        ["sc-mark", c.ok ? "✓" : "✗"],
        ["sc-name", c.name],
        ["sc-detail", c.detail || ""],
      ]) {
        const span = document.createElement("span");
        span.className = cls;
        span.textContent = text;
        row.appendChild(span);
      }
      body.appendChild(row);
    }
    const summary = document.createElement("div");
    summary.className = "sc-summary";
    summary.textContent = r.ok ? "全部通过，可以启动设备。" : "有项目未通过，见上。";
    body.appendChild(summary);
  } catch (e) {
    body.innerHTML = `<div class="sc-row bad"><span class="sc-mark">✗</span>自检失败：${e.message}</div>`;
  }
}

function bind() {
  $("#btn-connect").onclick = () => {
    state.connectMode = !state.connectMode;
    state.connectFrom = null;
    $("#btn-connect").classList.toggle("active", state.connectMode);
    $("#hint").textContent = state.connectMode
      ? "依次点击两台设备完成连线"
      : "从左侧拖入设备，点“连线”后依次点两台设备";
  };
  $("#btn-start-all").onclick = async () => {
    $("#hint").textContent = "正在启动全部设备...";
    try {
      const r = await api("/api/start-all", { method: "POST" });
      state.status = r.status;
      render();
      $("#hint").textContent = r.ok ? "全部设备已启动" : "部分设备启动失败：" + r.errors.join("；");
    } catch (e) {
      $("#hint").textContent = "启动失败：" + e.message;
    }
  };
  $("#btn-stop-all").onclick = async () => {
    if (!confirm("停止全部设备？没 save 的配置会丢失。")) return;
    $("#hint").textContent = "正在停止全部设备...";
    try {
      const r = await api("/api/stop-all", { method: "POST" });
      state.status = r.status;
      render();
      $("#hint").textContent = "全部设备已停止";
    } catch (e) {
      $("#hint").textContent = "停止失败：" + e.message;
    }
  };
  $("#btn-clear").onclick = async () => {
    if (!confirm("清空整个拓扑？所有设备容器和配置都会删除。")) return;
    for (const d of [...state.topology.devices]) {
      try { await api("/api/devices/" + d.id, { method: "DELETE" }); } catch (e) {}
    }
    state.selected = null;
    await refresh();
  };
  $("#btn-start").onclick = startSelected;
  $("#btn-stop").onclick = stopSelected;
  $("#btn-del").onclick = delSelected;
  $("#btn-console").onclick = openConsole;
  $("#btn-pc").onclick = openPcConfig;
  $("#btn-export-cfg").onclick = exportConfig;
  $("#btn-import-cfg").onclick = importConfig;
  $("#btn-rename").onclick = renameSelected;
  $("#btn-reset").onclick = resetSelected;
  $("#btn-selfcheck").onclick = openSelfcheck;
  $("#btn-scene-export").onclick = exportScenario;
  $("#btn-scene-import").onclick = importScenario;
  $("#selfcheck-close").onclick = () => $("#selfcheck").classList.add("hidden");
  $("#pc-close").onclick = () => $("#pc-config").classList.add("hidden");
  $("#pc-cancel").onclick = () => $("#pc-config").classList.add("hidden");
  $("#pc-save").onclick = savePcConfig;
  for (const id of ["#pc-ip", "#pc-mask", "#pc-gw", "#pc-dns1", "#pc-dns2"]) {
    $(id).addEventListener("keydown", (e) => {
      if (e.key === "Enter") savePcConfig();
    });
  }
  $("#console-close").onclick = () => {
    $("#console").classList.add("hidden");
    if (consoleWs) {
      consoleWs.onmessage = null;
      consoleWs.onclose = null;
      try { consoleWs.close(); } catch (e) {}
      consoleWs = null;
    }
  };
  $("#bg").addEventListener("click", () => {
    state.selected = null;
    render();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      $("#selfcheck").classList.add("hidden");
      $("#pc-config").classList.add("hidden");
    }
  });
}

bind();
window.addEventListener("resize", () => {
  if (term && !$("#console").classList.contains("hidden")) fitAddon.fit();
});
refresh().catch((e) => {
  $("#hint").textContent = "后端未连接：" + e.message;
});
setInterval(() => { refresh().catch(() => {}); }, 5000);
