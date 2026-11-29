/* ER2 Console Frontend */
const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

const TAB_TITLES = {
  dashboard: "总览",
  ppe: "PPE / NSS",
  cpu: "CPU / LED",
  sfp: "SFP+",
  switch: "交换机",
  nvme: "NVMe",
  network: "网络",
  firewall: "防火墙",
  shell: "终端",
  system: "系统",
};

let activeTab = "dashboard";
let pollTimer = null;
let fwState = null;
let ctCache = [];
let shellLoaded = false;

function icon(name, cls = "") {
  return `<svg class="ic ${cls}"><use href="/icons/sprite.svg#ic-${name}"></use></svg>`;
}

function toast(msg, isErr = false) {
  const el = $("#toast");
  el.textContent = msg;
  el.className = "toast" + (isErr ? " err" : "");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.add("hidden"), 2800);
}

function fmtBytes(b) {
  if (!b || b < 0) return "0 B";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0, v = Number(b);
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return `${v.toFixed(i === 0 ? 0 : 1)} ${u[i]}`;
}

function fmtRate(mbps) {
  if (!mbps || mbps < 0.01) return "0.00M";
  if (mbps >= 1000) return `${(mbps / 1000).toFixed(2)}G`;
  return `${mbps.toFixed(2)}M`;
}

function fmtUptime(sec) {
  const d = Math.floor(sec / 86400);
  const h = Math.floor((sec % 86400) / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = Math.floor(sec % 60);
  return (d ? `${d}d ` : "") + `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function applyTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  localStorage.setItem("er2_theme", theme);
  const isDark = theme === "dark";
  $("#theme-icon").innerHTML = `<use href="/icons/sprite.svg#ic-${isDark ? "sun" : "moon"}"></use>`;
  $("#theme-label").textContent = isDark ? "浅色" : "深色";
  if (activeTab === "dashboard") refreshTelemetry();
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (res.status === 401) {
    $("#login-overlay").classList.remove("hidden");
    throw new Error("Unauthorized");
  }
  return await res.json();
}

/* ==================== CHARTS ==================== */
function drawChart(canvasId, seriesList, yMaxFixed = null) {
  const canvas = $(canvasId);
  if (!canvas) return;
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.getBoundingClientRect();
  if (rect.width < 10) return;
  canvas.width = Math.round(rect.width * dpr);
  canvas.height = Math.round(rect.height * dpr);
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  const W = rect.width, H = rect.height;
  const padL = 40, padR = 10, padT = 10, padB = 18;
  const cw = W - padL - padR, ch = H - padT - padB;

  ctx.clearRect(0, 0, W, H);
  let yMax = yMaxFixed;
  if (!yMax) {
    let m = 1;
    for (const s of seriesList) for (const v of s.data) if (v > m) m = v;
    yMax = m * 1.15;
  }

  ctx.strokeStyle = cssVar("--chart-grid");
  ctx.fillStyle = cssVar("--muted");
  ctx.font = "11px monospace";
  ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const y = padT + (ch * i) / 4;
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
    const val = yMax * (1 - i / 4);
    ctx.fillText(val >= 100 ? Math.round(val) : val.toFixed(1), 4, y + 4);
  }

  for (const s of seriesList) {
    const arr = s.data;
    if (arr.length < 2) continue;
    ctx.beginPath();
    arr.forEach((v, idx) => {
      const x = padL + (cw * idx) / (arr.length - 1);
      const y = padT + ch - (Math.min(v, yMax) / yMax) * ch;
      if (idx === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = s.color;
    ctx.lineWidth = 2;
    ctx.stroke();

    if (s.fillAlpha) {
      ctx.save();
      ctx.globalAlpha = s.fillAlpha;
      ctx.lineTo(padL + cw, padT + ch);
      ctx.lineTo(padL, padT + ch);
      ctx.closePath();
      ctx.fillStyle = s.color;
      ctx.fill();
      ctx.restore();
    }
  }
}

/* ==================== DASHBOARD ==================== */
async function refreshTelemetry() {
  try {
    const data = await api("/api/telemetry");
    const L = data.latest || {};
    const H = data.history || [];
    if (!L.cpu) return;

    $("#top-uptime").textContent = fmtUptime(L.uptime || 0);
    const cpuTemp = (L.thermals || []).find((t) => t.name.includes("cpu"))?.temp_c ?? L.thermals?.[0]?.temp_c ?? 0;
    const sfpTemp = (L.thermals || []).find((t) => t.source === "sfp")?.temp_c;
    $("#top-temp").textContent = `${cpuTemp}°C`;
    const sfpNet = L.net?.sfp;
    $("#top-sfp").textContent = sfpNet ? `SFP+ ${fmtRate(sfpNet.rx_mbps)} / ${fmtRate(sfpNet.tx_mbps)}` : "SFP+ --";

    if (activeTab !== "dashboard") return;

    $("#kpi-cpu").textContent = `${L.cpu.total.toFixed(1)}%`;
    $("#bar-cpu").style.width = `${Math.min(100, L.cpu.total)}%`;
    $("#kpi-cpu-sub").textContent = `${L.cpu.freq_mhz} MHz · ${L.cpu.governor} · ${L.cpu.loadavg.join(" ")}`;

    $("#kpi-mem").textContent = `${L.memory.percent}%`;
    $("#bar-mem").style.width = `${Math.min(100, L.memory.percent)}%`;
    $("#kpi-mem-sub").textContent = `${fmtBytes(L.memory.used)} / ${fmtBytes(L.memory.total)}`;

    $("#kpi-ct").textContent = `${L.conntrack.count}`;
    $("#bar-ct").style.width = `${Math.min(100, L.conntrack.percent)}%`;
    $("#kpi-ct-sub").textContent = `HW ${L.conntrack.hw_offloaded ?? 0} · SW ${L.conntrack.sw_offloaded ?? 0} · /${L.conntrack.max}`;

    $("#kpi-temp").textContent = `${cpuTemp}°C`;
    $("#bar-temp").style.width = `${Math.min(100, (cpuTemp / 95) * 100)}%`;
    $("#kpi-temp-sub").textContent = sfpTemp != null ? `SFP+ ${sfpTemp}°C` : `${L.thermals.length} 路`;

    $("#dash-cores").innerHTML = (L.cpu.cores || []).map((c) => `
      <div class="bar-row">
        <div class="bar-row-head"><span>CPU${c.id}${c.online ? "" : " OFF"}</span><span>${c.usage.toFixed(1)}% · ${c.freq_mhz}MHz</span></div>
        <div class="meter"><div class="meter-fill fill-primary" style="width:${Math.min(100, c.usage)}%"></div></div>
      </div>`).join("");

    $("#dash-thermals").innerHTML = (L.thermals || []).map((t) => {
      const cls = t.temp_c >= 75 ? "fill-danger" : (t.temp_c >= 65 ? "fill-warn" : "fill-ok");
      return `<div class="bar-row">
        <div class="bar-row-head"><span>${esc(t.name)}</span><span>${t.temp_c}°C</span></div>
        <div class="meter"><div class="meter-fill ${cls}" style="width:${Math.min(100, (t.temp_c / 95) * 100)}%"></div></div>
      </div>`;
    }).join("");

    const c1 = cssVar("--chart-1"), c2 = cssVar("--chart-2"), c3 = cssVar("--chart-3");
    drawChart("#chart-net", [
      { data: H.map((x) => x.wan_rx_mbps || 0), color: c1, fillAlpha: 0.14 },
      { data: H.map((x) => x.wan_tx_mbps || 0), color: c2, fillAlpha: 0.10 },
      { data: H.map((x) => x.lan_rx_mbps || 0), color: c3 },
    ]);
    drawChart("#chart-cpu", [
      { data: H.map((x) => x.cpu || 0), color: c1, fillAlpha: 0.14 },
      { data: H.map((x) => x.cpu_temp || 0), color: c3 },
      { data: H.map((x) => x.mem || 0), color: c2 },
    ], 100);

    $$(".port-tile").forEach((tile) => {
      const p = tile.dataset.port;
      const nr = L.net?.[p];
      const rEl = tile.querySelector(".port-rates");
      if (nr && rEl) rEl.textContent = `RX ${fmtRate(nr.rx_mbps)}  TX ${fmtRate(nr.tx_mbps)}`;
    });
  } catch (e) { /* handled */ }
}

async function loadDashboardStatic() {
  const ov = await api("/api/overview");
  const sw = ov.switch;
  const sys = ov.system;
  const L = ov.telemetry.latest || {};
  const visible = (sw.ports || []).filter((p) => p.name !== "eth1");
  $("#dash-ports").innerHTML = visible.map((p) => {
    const is10g = p.speed_mbps >= 10000;
    const upCls = p.carrier ? (is10g ? "sfp-up" : "up") : "";
    const ledCls = p.carrier ? (is10g ? "on-10g" : "on") : "";
    const spd = p.carrier ? (p.speed_mbps >= 1000 ? `${p.speed_mbps / 1000}G` : `${p.speed_mbps}M`) + " " + p.duplex : "DOWN";
    const nr = L.net?.[p.name];
    const icName = p.name === "sfp" ? "cable" : "ethernet-port";
    return `<div class="port-tile ${upCls}" data-port="${esc(p.name)}">
      <div class="port-top">
        <span class="port-title">${icon(icName)} ${esc(p.name.toUpperCase())}</span>
        <span class="port-led ${ledCls}"></span>
      </div>
      <div class="port-speed">${esc(spd)}${p.bridge ? " · " + esc(p.bridge) : ""}</div>
      <div class="port-rates">${nr ? `RX ${fmtRate(nr.rx_mbps)}  TX ${fmtRate(nr.tx_mbps)}` : "--"}</div>
    </div>`;
  }).join("");

  $("#dash-sys-summary").innerHTML = [
    ["型号", sys.model],
    ["系统", sys.os],
    ["内核", sys.kernel.split(" ").slice(2, 4).join(" ")],
    ["TCP / UDP", `${L.conntrack?.tcp ?? 0} / ${L.conntrack?.udp ?? 0}`],
    ["PPE 卸载", `HW ${L.conntrack?.hw_offloaded ?? 0} · SW ${L.conntrack?.sw_offloaded ?? 0}`],
    ["失败服务", `${(sys.failed_units || []).length}`],
  ].map(([k, v]) => `<div class="kv-item"><span class="kv-k">${esc(k)}</span><span class="kv-v">${esc(v)}</span></div>`).join("");
}

/* ==================== PPE / NSS ==================== */
async function loadPPE() {
  const d = await api("/api/ppe");
  $("#ppe-offload-mode").value = d.offload_mode;
  const badgeMap = { hw: ["HW", "badge-ok"], sw: ["SW", "badge-primary"], off: ["OFF", ""] };
  const [bTxt, bCls] = badgeMap[d.offload_mode] || badgeMap.off;
  $("#ppe-mode-badge").textContent = bTxt;
  $("#ppe-mode-badge").className = "badge " + bCls;

  const allDevs = ["sfp", "wan", "lan1", "lan2", "lan3"];
  $("#ppe-dev-checks").innerHTML = allDevs.map((dev) =>
    `<label class="switch-row"><input type="checkbox" class="ppe-dev-cb" value="${dev}" ${d.ppe_devices.includes(dev) ? "checked" : ""} /> ${dev}</label>`
  ).join("");
  $("#ppe-flowtable-box").textContent = d.live_flowtable || "--";

  $("#sys-ip-fwd").checked = d.sysctls.ip_forward;
  $("#sys-ip6-fwd").checked = d.sysctls.ipv6_forward;
  $("#sys-ct-liberal").checked = d.sysctls.nf_conntrack_tcp_be_liberal;
  $("#sys-tcp-cc").value = d.sysctls.tcp_congestion_control || "bbr";
  $("#sys-qdisc").value = d.sysctls.default_qdisc || "fq";
  $("#sys-ct-max").value = d.sysctls.nf_conntrack_max || 65536;

  let nicHtml = "";
  for (const [dev, feats] of Object.entries(d.nic_offloads || {})) {
    nicHtml += `<div class="muted mt-12">${dev.toUpperCase()}</div><div class="check-group">`;
    for (const [fname, info] of Object.entries(feats)) {
      nicHtml += `<label class="switch-row"><input type="checkbox" class="nic-feat-cb" data-dev="${dev}" data-feat="${fname}" ${info.on ? "checked" : ""} ${info.fixed ? "disabled" : ""} /> ${fname}</label>`;
    }
    nicHtml += `</div>`;
  }
  $("#ppe-nic-offloads").innerHTML = nicHtml;
  $$(".nic-feat-cb").forEach((cb) => cb.addEventListener("change", async () => {
    const r = await api("/api/ppe", { method: "POST", body: JSON.stringify({ nic_feature: { dev: cb.dataset.dev, feature: cb.dataset.feat, on: cb.checked } }) });
    toast(r.ok ? "已更新" : (r.errors?.join("; ") || "失败"), !r.ok);
    loadPPE();
  }));

  $("#ppe-clocks-tbl").innerHTML = `<thead><tr><th>时钟</th><th>状态</th><th>频率</th></tr></thead><tbody>` +
    (d.nss_clocks || []).map((c) => `<tr><td>${esc(c.name)}</td><td><span class="badge ${c.enabled ? "badge-ok" : ""}">${c.enabled ? "ON" : "OFF"}</span></td><td>${c.rate_mhz} MHz</td></tr>`).join("") + `</tbody>`;

  $("#ppe-ports-tbl").innerHTML = `<thead><tr><th>端口</th><th>RX</th><th>RX Drop</th><th>TX</th><th>TX Drop</th></tr></thead><tbody>` +
    (d.ports || []).map((p) => `<tr><td>${esc(p.name)}</td><td>${p.rx_pkts}</td><td>${p.rx_drop}</td><td>${p.tx_pkts}</td><td>${p.tx_drop}</td></tr>`).join("") + `</tbody>`;
  $("#ppe-qm-tbl").innerHTML = `<thead><tr><th>Queue</th><th>TX</th><th>Pend</th><th>Drop</th></tr></thead><tbody>` +
    (d.queues || []).map((q) => `<tr><td>Q${q.queue}</td><td>${q.tx}</td><td>${q.pend}</td><td>${q.drop}</td></tr>`).join("") + `</tbody>`;

  $("#ppe-irqs-tbl").innerHTML = `<thead><tr><th>IRQ</th><th>通道</th><th>CPU0</th><th>CPU1</th><th>CPU2</th><th>CPU3</th><th>亲和</th></tr></thead><tbody>` +
    (d.edma_irqs || []).map((x) => `<tr><td>${x.irq}</td><td>${esc(x.name)}</td><td>${x.cpus[0]}</td><td>${x.cpus[1]}</td><td>${x.cpus[2]}</td><td>${x.cpus[3]}</td><td>${esc(x.affinity)}</td></tr>`).join("") + `</tbody>`;

  $("#ppe-raw-debugfs").textContent =
    `# cpu_code\n${d.debugfs.cpu_code}\n\n# bm\n${d.debugfs.bm}\n\n# edma err_stats\n${d.edma_stats.err_stats}`;
}

/* ==================== CPU & LED ==================== */
async function loadCPU() {
  const d = await api("/api/cpu");
  $("#cpu-gov").innerHTML = (d.available_governors || []).map((g) => `<option value="${g}" ${g === d.governor ? "selected" : ""}>${g}</option>`).join("");
  const fOpts = (sel) => (d.available_frequencies_khz || []).map((f) => `<option value="${f}" ${f === sel ? "selected" : ""}>${Math.round(f / 1000)} MHz</option>`).join("");
  $("#cpu-min-freq").innerHTML = fOpts(d.min_freq_khz);
  $("#cpu-max-freq").innerHTML = fOpts(d.max_freq_khz);
  $("#cpu-boost").value = d.boost ? "1" : "0";

  $("#cpu-core-controls").innerHTML = (d.cores || []).map((c) => `
    <div class="kv-item">
      <span><strong>CPU${c.id}</strong> · ${c.cur_freq_mhz} MHz</span>
      <label class="switch-row">
        <input type="checkbox" class="core-cb" data-id="${c.id}" ${c.online ? "checked" : ""} ${c.id === 0 ? "disabled" : ""} />
        ${c.id === 0 ? "ON" : (c.online ? "ON" : "OFF")}
      </label>
    </div>`).join("");
  $$(".core-cb").forEach((cb) => cb.addEventListener("change", async () => {
    const r = await api("/api/cpu", { method: "POST", body: JSON.stringify({ core_online: { id: Number(cb.dataset.id), online: cb.checked } }) });
    toast(r.ok ? "已更新" : "失败", !r.ok);
    loadCPU();
  }));

  $("#led-controls").innerHTML = (d.leds || []).map((l) => `
    <div class="sub-card">
      <div class="card-header">
        <span class="inline-flex">${icon("lightbulb")} <strong>${esc(l.name)}</strong></span>
        <span class="badge ${l.brightness ? "badge-ok" : ""}">${esc(l.trigger)}</span>
      </div>
      <div class="inline-flex">
        <select class="led-trig-sel" data-led="${esc(l.name)}">
          ${(l.available_triggers || []).map((t) => `<option value="${t}" ${t === l.trigger ? "selected" : ""}>${t}</option>`).join("")}
        </select>
        <button class="btn btn-secondary btn-sm led-toggle" data-led="${esc(l.name)}" data-val="${l.brightness ? 0 : 1}">${l.brightness ? "关" : "开"}</button>
      </div>
    </div>`).join("");
  $$(".led-trig-sel").forEach((s) => s.addEventListener("change", async () => {
    await api("/api/cpu", { method: "POST", body: JSON.stringify({ led: { name: s.dataset.led, trigger: s.value } }) });
    toast("已更新");
    loadCPU();
  }));
  $$(".led-toggle").forEach((b) => b.addEventListener("click", async () => {
    await api("/api/cpu", { method: "POST", body: JSON.stringify({ led: { name: b.dataset.led, trigger: "none", brightness: Number(b.dataset.val) } }) });
    toast("已更新");
    loadCPU();
  }));
}

/* ==================== SFP+ ==================== */
async function loadSFP() {
  const d = await api("/api/sfp");
  const e = d.eeprom || {};
  $("#sfp-kpis").innerHTML = [
    ["链路", d.carrier ? (d.link.Speed || "10000Mb/s") : "DOWN", d.ips.join(", ") || "--", "cable"],
    ["模块", `${e["Vendor name"] || "--"} ${e["Vendor PN"] || ""}`, e["Vendor SN"] || "--", "radio"],
    ["光功率", e["Laser output power"]?.split("/")[1]?.trim() || "--", `RX ${e["Receiver signal average optical power"]?.split("/")[1]?.trim() || "--"}`, "activity"],
    ["温度 / 电压", e["Module temperature"]?.split("/")[0]?.trim() || "--", e["Module voltage"] || "--", "thermometer"],
  ].map(([l, v, s, ic]) => `<div class="card kpi-card"><div class="kpi-head"><span class="kpi-label">${esc(l)}</span>${icon(ic, "ic-muted")}</div><div class="kpi-val" style="font-size:18px">${esc(v)}</div><div class="kpi-meta">${esc(s)}</div></div>`).join("");

  $("#sfp-role").value = d.role;
  $("#sfp-static-ip").value = d.static_ip || "";
  $("#sfp-gateway").value = d.gateway || "";
  $("#sfp-static-fields").classList.toggle("hidden", d.role !== "static");
  $("#sfp-mtu").value = d.mtu || 1500;
  $("#sfp-led-trig").value = d.led_trigger || "netdev";
  $("#sfp-pause-rx").checked = !!d.pause?.rx;
  $("#sfp-pause-tx").checked = !!d.pause?.tx;

  $("#sfp-sm-list").innerHTML = Object.entries(d.state_machine || {}).map(([k, v]) =>
    `<div class="kv-item"><span class="kv-k">${esc(k)}</span><span class="kv-v">${esc(v)}</span></div>`
  ).join("") || `<div class="muted">--</div>`;

  $("#sfp-eeprom-list").innerHTML = Object.entries(e).map(([k, v]) =>
    `<div class="kv-item"><span class="kv-k">${esc(k)}</span><span class="kv-v">${esc(v)}</span></div>`
  ).join("") || `<div class="muted">--</div>`;
}

/* ==================== SWITCH ==================== */
async function loadSwitch() {
  const d = await api("/api/switch");
  $("#sw-vlan-filter").checked = !!d.vlan_filtering;
  $("#sw-ports-tbl").innerHTML = `<thead><tr><th>端口</th><th>链路</th><th>网桥</th><th>RX / TX</th><th>错包</th><th>速率</th><th>操作</th></tr></thead><tbody>` +
    (d.ports || []).map((p) => {
      const spd = p.carrier ? `${p.speed_mbps}M ${p.duplex}` : "DOWN";
      const isDSA = ["wan", "lan1", "lan2", "lan3"].includes(p.name);
      const isUser = isDSA || p.name === "sfp";
      return `<tr>
        <td><strong>${esc(p.name)}</strong></td>
        <td><span class="badge ${p.carrier ? "badge-ok" : ""}">${esc(spd)}</span></td>
        <td>${esc(p.bridge || "-")}</td>
        <td>${fmtBytes(p.rx_bytes)} / ${fmtBytes(p.tx_bytes)}</td>
        <td>${p.rx_errors + p.tx_errors}</td>
        <td>${isDSA ? `<select class="sw-spd-sel" data-port="${p.name}" style="width:88px;padding:4px">
          <option value="">--</option><option value="auto">Auto</option><option value="2500">2.5G</option><option value="1000">1G</option><option value="100">100M</option>
        </select>` : "-"}</td>
        <td>${isUser ? `<div class="inline-flex">
          <button class="btn btn-sm ${p.admin_up ? "btn-danger" : "btn-primary"} sw-state-btn" data-port="${p.name}" data-up="${p.admin_up ? 0 : 1}">${p.admin_up ? "关" : "开"}</button>
          <button class="btn btn-sm btn-secondary sw-br-btn" data-port="${p.name}" data-in="${p.bridge ? 0 : 1}">${p.bridge ? "移出桥" : "入桥"}</button>
        </div>` : "-"}</td>
      </tr>`;
    }).join("") + `</tbody>`;

  $$(".sw-state-btn").forEach((b) => b.addEventListener("click", async () => {
    const r = await api("/api/switch", { method: "POST", body: JSON.stringify({ action: "port_state", port: b.dataset.port, admin_up: b.dataset.up === "1" }) });
    toast(r.ok ? "已更新" : "失败", !r.ok);
    loadSwitch();
  }));
  $$(".sw-br-btn").forEach((b) => b.addEventListener("click", async () => {
    const r = await api("/api/switch", { method: "POST", body: JSON.stringify({ action: "port_bridge", port: b.dataset.port, in_bridge: b.dataset.in === "1" }) });
    toast(r.ok ? "已更新" : "失败", !r.ok);
    loadSwitch();
  }));
  $$(".sw-spd-sel").forEach((s) => s.addEventListener("change", async () => {
    if (!s.value) return;
    const r = await api("/api/switch", { method: "POST", body: JSON.stringify({ action: "port_speed", port: s.dataset.port, mode: s.value }) });
    toast(r.ok ? "已下发" : (r.errors?.join("; ") || "失败"), !r.ok);
    setTimeout(loadSwitch, 800);
  }));

  const vRows = [];
  for (const item of (d.vlans || [])) {
    for (const v of (item.vlans || [])) {
      vRows.push(`<tr><td>${esc(item.ifname)}</td><td>${v.vlan}</td><td>${esc((v.flags || []).join(", "))}</td>
        <td><button class="btn btn-danger btn-sm vlan-del" data-port="${esc(item.ifname)}" data-vid="${v.vlan}">${icon("trash")}</button></td></tr>`);
    }
  }
  $("#sw-vlans-tbl").innerHTML = `<thead><tr><th>接口</th><th>VID</th><th>标志</th><th></th></tr></thead><tbody>${vRows.join("") || "<tr><td colspan='4' class='muted'>--</td></tr>"}</tbody>`;
  $$(".vlan-del").forEach((b) => b.addEventListener("click", async () => {
    await api("/api/switch", { method: "POST", body: JSON.stringify({ action: "vlan_edit", op: "del", port: b.dataset.port, vid: Number(b.dataset.vid) }) });
    toast("已删除"); loadSwitch();
  }));

  $("#sw-fdb-tbl").innerHTML = `<thead><tr><th>MAC</th><th>端口</th><th>VLAN</th><th>状态</th></tr></thead><tbody>` +
    (d.fdb || []).map((f) => `<tr><td>${esc(f.mac)}</td><td>${esc(f.ifname)}</td><td>${f.vlan}</td><td>${esc(f.state || "-")}</td></tr>`).join("") + `</tbody>`;
}

/* ==================== NVME ==================== */
async function loadNVMe() {
  const d = await api("/api/nvme");
  $("#pci-tbl").innerHTML = `<thead><tr><th>插槽</th><th>ID</th><th>当前</th><th>最大</th></tr></thead><tbody>` +
    (d.pci_devices || []).map((p) => `<tr><td>${esc(p.slot)}</td><td>${esc(p.vendor)}:${esc(p.device)}</td><td>${esc(p.link_speed)} ×${esc(p.link_width)}</td><td>${esc(p.max_speed)} ×${esc(p.max_width)}</td></tr>`).join("") + `</tbody>`;
  $("#lspci-box").textContent = d.lspci || "--";

  $("#mounts-list").innerHTML = (d.mounts || []).map((m) => `
    <div class="bar-row">
      <div class="bar-row-head">
        <span><strong>${esc(m.mountpoint)}</strong> ${fmtBytes(m.used)} / ${fmtBytes(m.total)}</span>
        <div class="inline-flex">
          <span>${m.percent}%</span>
          <button class="btn btn-secondary btn-sm trim-btn" data-mp="${esc(m.mountpoint)}">TRIM</button>
          ${m.mountpoint.startsWith("/mnt/") ? `<button class="btn btn-danger btn-sm umount-btn" data-mp="${esc(m.mountpoint)}">卸载</button>` : ""}
        </div>
      </div>
      <div class="meter"><div class="meter-fill fill-ok" style="width:${m.percent}%"></div></div>
    </div>`).join("");
  $$(".trim-btn").forEach((b) => b.addEventListener("click", async () => {
    const r = await api("/api/nvme", { method: "POST", body: JSON.stringify({ action: "fstrim", mountpoint: b.dataset.mp }) });
    toast(r.ok ? (r.output || "完成") : r.error, !r.ok);
  }));
  $$(".umount-btn").forEach((b) => b.addEventListener("click", async () => {
    const r = await api("/api/nvme", { method: "POST", body: JSON.stringify({ action: "umount", mountpoint: b.dataset.mp }) });
    toast(r.ok ? "已卸载" : r.error, !r.ok); loadNVMe();
  }));

  if (!d.nvme_devices || !d.nvme_devices.length) {
    $("#nvme-devices-box").innerHTML = `<div class="muted">无 NVMe 设备</div>`;
  } else {
    $("#nvme-devices-box").innerHTML = d.nvme_devices.map((nd) => {
      const sm = d.nvme_smart?.[nd.DevicePath] || {};
      return `<div class="sub-card mb-12">
        <div class="card-header"><strong>${esc(nd.DevicePath)} · ${esc(nd.ModelNumber)}</strong><span class="badge badge-primary">${fmtBytes(nd.PhysicalSize)}</span></div>
        <div class="kv-grid">
          <div class="kv-item"><span class="kv-k">SN</span><span class="kv-v">${esc(nd.SerialNumber)}</span></div>
          <div class="kv-item"><span class="kv-k">温度</span><span class="kv-v">${sm.temperature_c ?? "--"}°C</span></div>
          <div class="kv-item"><span class="kv-k">寿命</span><span class="kv-v">${sm.percent_used ?? "--"}%</span></div>
          <div class="kv-item"><span class="kv-k">通电</span><span class="kv-v">${sm.power_on_hours ?? "--"} h</span></div>
          <div class="kv-item"><span class="kv-k">错误</span><span class="kv-v">${sm.media_errors ?? 0}</span></div>
          <div class="kv-item"><span class="kv-k">备用块</span><span class="kv-v">${sm.avail_spare ?? "--"}%</span></div>
        </div>
        <div class="btn-row mt-12">
          <button class="btn btn-primary btn-sm nvme-mount" data-dev="${esc(nd.DevicePath)}" data-persist="0">挂载 /mnt/nvme</button>
          <button class="btn btn-secondary btn-sm nvme-mount" data-dev="${esc(nd.DevicePath)}" data-persist="1">挂载 + fstab</button>
          <button class="btn btn-danger btn-sm nvme-fmt" data-dev="${esc(nd.DevicePath)}">格式化 ext4</button>
        </div>
      </div>`;
    }).join("");
    $$(".nvme-mount").forEach((b) => b.addEventListener("click", async () => {
      const r = await api("/api/nvme", { method: "POST", body: JSON.stringify({ action: "mount", device: b.dataset.dev, mountpoint: "/mnt/nvme", persist_fstab: b.dataset.persist === "1" }) });
      toast(r.ok ? "已挂载" : r.error, !r.ok); loadNVMe();
    }));
    $$(".nvme-fmt").forEach((b) => b.addEventListener("click", async () => {
      if (!confirm(`确认格式化 ${b.dataset.dev} 为 ext4？`)) return;
      const r = await api("/api/nvme", { method: "POST", body: JSON.stringify({ action: "format_ext4", device: b.dataset.dev }) });
      toast(r.ok ? "已格式化" : r.error, !r.ok); loadNVMe();
    }));
  }

  const rows = [];
  const walk = (arr, depth = 0) => {
    for (const x of (arr || [])) {
      rows.push(`<tr><td>${"&nbsp;&nbsp;".repeat(depth)}${esc(x.name)}</td><td>${esc(x.size)}</td><td>${esc(x.type)}</td><td>${esc(x.fstype || "-")}</td><td>${esc(x.label || "-")}</td><td>${esc(x.mountpoint || "-")}</td></tr>`);
      if (x.children) walk(x.children, depth + 1);
    }
  };
  walk(d.blockdevices);
  $("#lsblk-tbl").innerHTML = `<thead><tr><th>设备</th><th>容量</th><th>类型</th><th>FS</th><th>卷标</th><th>挂载</th></tr></thead><tbody>${rows.join("")}</tbody>`;
}

/* ==================== NETWORK ==================== */
async function loadNetwork() {
  const d = await api("/api/network");
  $("#net-lan-addr").value = d.lan_config.address;
  $("#net-lan-dhcp").checked = !!d.lan_config.dhcp_server;
  $("#net-lan-offset").value = d.lan_config.pool_offset;
  $("#net-lan-size").value = d.lan_config.pool_size;
  $("#net-lan-dns").value = d.lan_config.dns;

  $("#net-wan-mode").value = d.wan_config.mode;
  $("#net-wan-addr").value = d.wan_config.address || "";
  $("#net-wan-gw").value = d.wan_config.gateway || "";
  $("#net-wan-dns").value = d.wan_config.dns || "";
  $("#net-wan-static").classList.toggle("hidden", d.wan_config.mode !== "static");

  $("#net-routes-tbl").innerHTML = `<thead><tr><th>目标</th><th>网关</th><th>接口</th><th>Metric</th><th></th></tr></thead><tbody>` +
    (d.routes || []).map((r) => `<tr>
      <td>${esc(r.dst)}</td><td>${esc(r.gateway || "-")}</td><td>${esc(r.dev || "-")}</td><td>${r.metric ?? "-"}</td>
      <td>${r.protocol !== "kernel" ? `<button class="btn btn-danger btn-sm rt-del" data-dst="${esc(r.dst)}">${icon("trash")}</button>` : ""}</td>
    </tr>`).join("") + `</tbody>`;
  $$(".rt-del").forEach((b) => b.addEventListener("click", async () => {
    const r = await api("/api/network", { method: "POST", body: JSON.stringify({ action: "route_del", dst: b.dataset.dst }) });
    toast(r.ok ? "已删除" : r.error, !r.ok); loadNetwork();
  }));

  $("#net-neigh-tbl").innerHTML = `<thead><tr><th>IP</th><th>MAC</th><th>接口</th><th>状态</th></tr></thead><tbody>` +
    (d.neighbors || []).map((n) => `<tr><td>${esc(n.ip)}</td><td>${esc(n.mac)}</td><td>${esc(n.dev)}</td><td>${esc(n.state)}</td></tr>`).join("") + `</tbody>`;
}

/* ==================== FIREWALL ==================== */
async function loadFirewall() {
  const [d, ct] = await Promise.all([api("/api/firewall"), api("/api/conntrack?limit=150")]);
  fwState = d.config;
  ctCache = ct.entries || [];

  $("#fw-nat").checked = !!fwState.nat_enabled;
  $("#fw-syn").checked = !!fwState.syn_flood_protect;
  $("#fw-mss").checked = !!fwState.mss_clamping;
  $("#fw-ping").checked = !!fwState.wan_allow_ping;
  $("#fw-ssh").checked = !!fwState.wan_allow_ssh;
  $("#fw-webui").checked = !!fwState.wan_allow_webui;

  $("#fw-pf-tbl").innerHTML = `<thead><tr><th>名称</th><th>协议</th><th>入接口</th><th>外部端口</th><th>目标</th><th></th></tr></thead><tbody>` +
    (fwState.port_forwards || []).map((pf, idx) => `<tr>
      <td>${esc(pf.name || "-")}</td><td>${esc(pf.proto)}</td><td>${esc(pf.in_iface)}</td><td>${esc(pf.ext_port)}</td><td>${esc(pf.dest_ip)}:${esc(pf.dest_port)}</td>
      <td><button class="btn btn-danger btn-sm pf-del" data-idx="${idx}">${icon("trash")}</button></td>
    </tr>`).join("") + `</tbody>`;
  $$(".pf-del").forEach((b) => b.addEventListener("click", async () => {
    fwState.port_forwards.splice(Number(b.dataset.idx), 1);
    const r = await api("/api/firewall", { method: "POST", body: JSON.stringify(fwState) });
    toast(r.ok ? "已删除" : r.error, !r.ok); loadFirewall();
  }));

  $("#fw-cr-tbl").innerHTML = `<thead><tr><th>名称</th><th>链</th><th>动作</th><th>协议</th><th>源</th><th>端口</th><th></th></tr></thead><tbody>` +
    (fwState.custom_rules || []).map((cr, idx) => `<tr>
      <td>${esc(cr.name || "-")}</td><td>${esc(cr.chain)}</td><td><span class="badge ${cr.action === "accept" ? "badge-ok" : "badge-danger"}">${esc(cr.action)}</span></td>
      <td>${esc(cr.proto)}</td><td>${esc(cr.src_ip || "*")}</td><td>${esc(cr.dst_port || "*")}</td>
      <td><button class="btn btn-danger btn-sm cr-del" data-idx="${idx}">${icon("trash")}</button></td>
    </tr>`).join("") + `</tbody>`;
  $$(".cr-del").forEach((b) => b.addEventListener("click", async () => {
    fwState.custom_rules.splice(Number(b.dataset.idx), 1);
    const r = await api("/api/firewall", { method: "POST", body: JSON.stringify(fwState) });
    toast(r.ok ? "已删除" : r.error, !r.ok); loadFirewall();
  }));

  $("#fw-listen-tbl").innerHTML = `<thead><tr><th>协议</th><th>监听</th><th>进程</th><th>PID</th></tr></thead><tbody>` +
    (d.listening_ports || []).map((p) => `<tr><td>${esc(p.proto)}</td><td>${esc(p.local)}</td><td>${esc(p.process)}</td><td>${p.pid || "-"}</td></tr>`).join("") + `</tbody>`;

  renderConntrack();
  $("#fw-ruleset-box").textContent = d.ruleset || "";
}

function renderConntrack() {
  const q = ($("#ct-filter")?.value || "").trim().toLowerCase();
  const list = q ? ctCache.filter((c) => `${c.src}:${c.sport} ${c.dst}:${c.dport} ${c.proto}`.toLowerCase().includes(q)) : ctCache;
  $("#fw-ct-tbl").innerHTML = `<thead><tr><th>协议</th><th>源</th><th>目的</th><th>状态</th><th>加速</th></tr></thead><tbody>` +
    list.slice(0, 80).map((c) => `<tr>
      <td>${esc(c.proto)}</td><td>${esc(c.src)}:${esc(c.sport)}</td><td>${esc(c.dst)}:${esc(c.dport)}</td>
      <td>${esc(c.state || "-")}</td>
      <td>${c.hw_offloaded ? `<span class="badge badge-ok">PPE HW</span>` : (c.sw_offloaded ? `<span class="badge badge-primary">SW</span>` : `<span class="badge">CPU</span>`)}</td>
    </tr>`).join("") + `</tbody>`;
}

/* ==================== SHELL ==================== */
function getShellUrl() {
  const proto = location.protocol === "https:" ? "https:" : "http:";
  return `${proto}//${location.hostname}:7681/`;
}

function ensureShell(force = false) {
  const url = getShellUrl();
  $("#btn-shell-popout").href = url;
  if (!shellLoaded || force) {
    $("#shell-frame").src = url;
    shellLoaded = true;
  }
}

/* ==================== SYSTEM ==================== */
async function loadSystem() {
  const d = await api("/api/system");
  $("#sys-info-list").innerHTML = [
    ["主机名", d.hostname],
    ["型号", d.model],
    ["系统", d.os],
    ["内核", d.kernel],
    ["失败服务", (d.failed_units || []).length ? d.failed_units.join(", ") : "0"],
  ].map(([k, v]) => `<div class="kv-item"><span class="kv-k">${esc(k)}</span><span class="kv-v">${esc(v)}</span></div>`).join("");
  $("#sys-uboot-box").textContent = d.uboot_env || "--";
  loadLogs("dmesg");
}

async function loadLogs(src) {
  const d = await api(`/api/logs?source=${encodeURIComponent(src)}&lines=120`);
  $("#sys-logs-box").textContent = d.text || "--";
}

/* ==================== NAVIGATION & EVENTS ==================== */
function switchTab(tab) {
  activeTab = tab;
  $$(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  $$(".tab-pane").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
  $("#page-title").textContent = TAB_TITLES[tab] || tab;
  $("#sidebar").classList.remove("open");

  if (tab === "dashboard") { loadDashboardStatic(); refreshTelemetry(); }
  else if (tab === "ppe") loadPPE();
  else if (tab === "cpu") loadCPU();
  else if (tab === "sfp") loadSFP();
  else if (tab === "switch") loadSwitch();
  else if (tab === "nvme") loadNVMe();
  else if (tab === "network") loadNetwork();
  else if (tab === "firewall") loadFirewall();
  else if (tab === "shell") ensureShell(false);
  else if (tab === "system") loadSystem();
}

function bindEvents() {
  $$(".nav-item").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
  $("#btn-menu").addEventListener("click", () => $("#sidebar").classList.toggle("open"));
  $("#btn-theme").addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme") || "light";
    applyTheme(cur === "dark" ? "light" : "dark");
  });

  $("#login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("#login-error").textContent = "";
    const res = await fetch("/api/auth/login", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: $("#login-user").value, password: $("#login-pass").value }),
    });
    const d = await res.json();
    if (d.ok) {
      $("#login-overlay").classList.add("hidden");
      initApp();
    } else {
      $("#login-error").textContent = d.error || "登录失败";
    }
  });
  $("#btn-logout").addEventListener("click", async () => {
    await api("/api/auth/logout", { method: "POST" });
    $("#login-overlay").classList.remove("hidden");
  });

  $("#btn-ppe-save-offload").addEventListener("click", async () => {
    const devs = $$(".ppe-dev-cb:checked").map((x) => x.value);
    const r = await api("/api/ppe", { method: "POST", body: JSON.stringify({ offload_mode: $("#ppe-offload-mode").value, ppe_devices: devs }) });
    toast(r.ok ? "已应用" : (r.errors?.join("; ") || "失败"), !r.ok);
    loadPPE();
  });
  $("#btn-ppe-balance-irq").addEventListener("click", async () => {
    await api("/api/ppe", { method: "POST", body: JSON.stringify({ balance_edma_irqs: true }) });
    toast("已均衡");
    loadPPE();
  });
  $("#btn-ppe-save-sysctl").addEventListener("click", async () => {
    const r = await api("/api/ppe", {
      method: "POST",
      body: JSON.stringify({
        ip_forward: $("#sys-ip-fwd").checked,
        ipv6_forward: $("#sys-ip6-fwd").checked,
        nf_conntrack_tcp_be_liberal: $("#sys-ct-liberal").checked,
        tcp_congestion_control: $("#sys-tcp-cc").value,
        default_qdisc: $("#sys-qdisc").value,
        nf_conntrack_max: Number($("#sys-ct-max").value),
      }),
    });
    toast(r.ok ? "已保存" : (r.errors?.join("; ") || "失败"), !r.ok);
    loadPPE();
  });
  $("#btn-ppe-refresh").addEventListener("click", loadPPE);

  $$("[data-cpu-preset]").forEach((b) => b.addEventListener("click", async () => {
    const r = await api("/api/cpu", { method: "POST", body: JSON.stringify({ preset: b.dataset.cpuPreset }) });
    toast(r.ok ? "已应用" : "失败", !r.ok);
    loadCPU();
  }));
  $("#btn-cpu-apply").addEventListener("click", async () => {
    const r = await api("/api/cpu", {
      method: "POST",
      body: JSON.stringify({
        governor: $("#cpu-gov").value,
        min_freq_khz: Number($("#cpu-min-freq").value),
        max_freq_khz: Number($("#cpu-max-freq").value),
        boost: $("#cpu-boost").value === "1",
      }),
    });
    toast(r.ok ? "已应用" : (r.errors?.join("; ") || "失败"), !r.ok);
    loadCPU();
  });
  $("#btn-cpu-rps-on").addEventListener("click", async () => { await api("/api/cpu", { method: "POST", body: JSON.stringify({ rps_enable: true }) }); toast("RPS 已开启"); });
  $("#btn-cpu-rps-off").addEventListener("click", async () => { await api("/api/cpu", { method: "POST", body: JSON.stringify({ rps_enable: false }) }); toast("RPS 已关闭"); });

  $("#sfp-role").addEventListener("change", () => $("#sfp-static-fields").classList.toggle("hidden", $("#sfp-role").value !== "static"));
  $("#btn-sfp-save").addEventListener("click", async () => {
    const r = await api("/api/sfp", {
      method: "POST",
      body: JSON.stringify({
        role: $("#sfp-role").value,
        static_ip: $("#sfp-static-ip").value,
        gateway: $("#sfp-gateway").value,
        mtu: Number($("#sfp-mtu").value),
        led_trigger: $("#sfp-led-trig").value,
        pause: { rx: $("#sfp-pause-rx").checked, tx: $("#sfp-pause-tx").checked },
      }),
    });
    toast(r.ok ? "已保存" : (r.error || r.errors?.join("; ") || "失败"), !r.ok);
    setTimeout(loadSFP, 600);
  });
  $("#btn-sfp-up").addEventListener("click", async () => { await api("/api/sfp", { method: "POST", body: JSON.stringify({ admin_up: true }) }); toast("已开启"); setTimeout(loadSFP, 600); });
  $("#btn-sfp-down").addEventListener("click", async () => { await api("/api/sfp", { method: "POST", body: JSON.stringify({ admin_up: false }) }); toast("已关闭"); setTimeout(loadSFP, 600); });

  $("#sw-vlan-filter").addEventListener("change", async () => {
    const r = await api("/api/switch", { method: "POST", body: JSON.stringify({ action: "vlan_filtering", enabled: $("#sw-vlan-filter").checked }) });
    toast(r.ok ? "已更新" : "失败", !r.ok); loadSwitch();
  });
  $("#btn-vlan-add").addEventListener("click", async () => {
    const r = await api("/api/switch", {
      method: "POST",
      body: JSON.stringify({ action: "vlan_edit", op: "add", port: $("#vlan-port").value, vid: Number($("#vlan-vid").value), pvid: $("#vlan-pvid").checked, untagged: $("#vlan-untagged").checked }),
    });
    toast(r.ok ? "已添加" : (r.error || r.errors?.join("; ") || "失败"), !r.ok); loadSwitch();
  });

  $("#btn-pci-rescan").addEventListener("click", async () => {
    await api("/api/nvme", { method: "POST", body: JSON.stringify({ action: "rescan" }) });
    toast("已重扫"); loadNVMe();
  });

  $("#net-wan-mode").addEventListener("change", () => $("#net-wan-static").classList.toggle("hidden", $("#net-wan-mode").value !== "static"));
  $("#btn-net-save-lan").addEventListener("click", async () => {
    const newAddr = $("#net-lan-addr").value.trim();
    if (!confirm(`确认更新 br-lan 为 ${newAddr}？`)) return;
    const r = await api("/api/network", {
      method: "POST",
      body: JSON.stringify({
        action: "save_lan", address: newAddr, dhcp_server: $("#net-lan-dhcp").checked,
        pool_offset: Number($("#net-lan-offset").value), pool_size: Number($("#net-lan-size").value), dns: $("#net-lan-dns").value,
      }),
    });
    toast(r.ok ? `已生效 (${r.new_ip})` : r.error, !r.ok);
  });
  $("#btn-net-save-wan").addEventListener("click", async () => {
    const r = await api("/api/network", {
      method: "POST",
      body: JSON.stringify({ action: "save_wan", mode: $("#net-wan-mode").value, address: $("#net-wan-addr").value, gateway: $("#net-wan-gw").value, dns: $("#net-wan-dns").value }),
    });
    toast(r.ok ? "已保存" : r.error, !r.ok); loadNetwork();
  });
  $("#btn-rt-add").addEventListener("click", async () => {
    const r = await api("/api/network", { method: "POST", body: JSON.stringify({ action: "route_add", dst: $("#rt-dst").value, gateway: $("#rt-gw").value, dev: $("#rt-dev").value }) });
    toast(r.ok ? "已添加" : r.error, !r.ok); loadNetwork();
  });
  $("#btn-diag-ping").addEventListener("click", async () => {
    $("#diag-output").textContent = "...";
    const r = await api("/api/network", { method: "POST", body: JSON.stringify({ action: "diag_ping", host: $("#diag-host").value, iface: $("#diag-iface").value }) });
    $("#diag-output").textContent = r.output || r.error || "--";
  });

  $("#btn-fw-save-opts").addEventListener("click", async () => {
    if (!fwState) return;
    fwState.nat_enabled = $("#fw-nat").checked;
    fwState.syn_flood_protect = $("#fw-syn").checked;
    fwState.mss_clamping = $("#fw-mss").checked;
    fwState.wan_allow_ping = $("#fw-ping").checked;
    fwState.wan_allow_ssh = $("#fw-ssh").checked;
    fwState.wan_allow_webui = $("#fw-webui").checked;
    const r = await api("/api/firewall", { method: "POST", body: JSON.stringify(fwState) });
    toast(r.ok ? "已应用" : r.error, !r.ok); loadFirewall();
  });
  $("#btn-pf-add").addEventListener("click", async () => {
    if (!fwState) return;
    fwState.port_forwards.push({
      name: $("#pf-name").value || "rule",
      proto: $("#pf-proto").value,
      in_iface: $("#pf-iface").value,
      ext_port: $("#pf-ext").value.trim(),
      dest_ip: $("#pf-dip").value.trim(),
      dest_port: ($("#pf-dport").value || $("#pf-ext").value).trim(),
      enabled: true,
    });
    const r = await api("/api/firewall", { method: "POST", body: JSON.stringify(fwState) });
    toast(r.ok ? "已添加" : r.error, !r.ok); loadFirewall();
  });
  $("#btn-cr-add").addEventListener("click", async () => {
    if (!fwState) return;
    fwState.custom_rules.push({
      name: $("#cr-name").value || "rule",
      chain: $("#cr-chain").value,
      action: $("#cr-action").value,
      proto: $("#cr-proto").value,
      src_ip: $("#cr-src").value.trim(),
      dst_port: $("#cr-dport").value.trim(),
      enabled: true,
    });
    const r = await api("/api/firewall", { method: "POST", body: JSON.stringify(fwState) });
    toast(r.ok ? "已添加" : r.error, !r.ok); loadFirewall();
  });
  $("#ct-filter").addEventListener("input", renderConntrack);
  $("#btn-ct-flush").addEventListener("click", async () => {
    if (!confirm("确认清空连接表？")) return;
    await api("/api/conntrack/flush", { method: "POST" });
    toast("已清空"); loadFirewall();
  });

  $("#btn-shell-reload").addEventListener("click", () => ensureShell(true));

  $$("[data-log-src]").forEach((b) => b.addEventListener("click", () => loadLogs(b.dataset.logSrc)));
  $("#btn-change-pw").addEventListener("click", async () => {
    const r = await api("/api/system/password", { method: "POST", body: JSON.stringify({ password: $("#new-pw").value }) });
    toast(r.ok ? "已更新" : r.error, !r.ok);
    if (r.ok) $("#new-pw").value = "";
  });
  $("#btn-reboot").addEventListener("click", async () => {
    if (!confirm("确认重启设备？")) return;
    await api("/api/system/reboot", { method: "POST" });
    toast("正在重启...");
  });
}

async function initApp() {
  switchTab("dashboard");
  clearInterval(pollTimer);
  pollTimer = setInterval(refreshTelemetry, 1000);
}

window.addEventListener("DOMContentLoaded", async () => {
  applyTheme(localStorage.getItem("er2_theme") || "light");
  bindEvents();
  const st = await (await fetch("/api/auth/status", { credentials: "same-origin" })).json();
  if (!st.authenticated && st.auth_required) {
    $("#login-overlay").classList.remove("hidden");
  } else {
    initApp();
  }
});
