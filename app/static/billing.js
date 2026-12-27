(() => {
  const $ = id => document.getElementById(id);
  const pos = $("pos"), cart = new Map();
  let customer = null, token = pos.dataset.token, timer;
  const inr = n => "₹" + n.toFixed(2);
  const get = async url => {
    const r = await fetch(url, {headers: {Accept: "application/json"}});
    if (r.redirected) location.reload();
    return r.json();
  };
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };
  function add(p) {
    const line = cart.get(p.id) || {...p, qty: 0};
    if (line.qty >= p.quantity) { $("error").textContent = "No more stock of " + p.name; return; }
    line.qty++;
    cart.set(p.id, line);
    $("search").value = "";
    $("results").replaceChildren();
    $("error").textContent = "";
    draw();
    $("search").focus();
  }
  function draw() {
    $("cart").replaceChildren(...[...cart.values()].map(l => {
      const tr = document.createElement("tr"), qty = el("input", "", "qty"), cell = el("td", ""),
            remove = el("button", "✕", "ghost"), last = el("td", "");
      Object.assign(qty, {type: "number", min: 1, max: l.quantity, value: l.qty});
      qty.onchange = () => { l.qty = Math.min(l.quantity, Math.max(1, Math.floor(qty.value) || 1)); draw(); };
      remove.onclick = () => { cart.delete(l.id); draw(); };
      cell.append(qty); last.append(remove);
      tr.append(el("td", l.name), cell, el("td", inr(+l.price), "n"), el("td", inr(l.price * l.qty), "n"), last);
      return tr;
    }));
    totals();
  }
  // Preview only. The server recalculates everything with exact decimals.
  function totals() {
    const lines = [...cart.values()], sub = lines.reduce((s, l) => s + l.price * l.qty, 0);
    const off = Math.min(sub, (+$("discount").value || 0) + (+$("redeem").value || 0) * pos.dataset.point);
    let gst = 0, total = 0;
    for (const l of lines) {
      const net = l.price * l.qty * (sub ? 1 - off / sub : 0);
      const tax = pos.dataset.inclusive === "1" ? net - net * 100 / (100 + +l.rate) : net * l.rate / 100;
      gst += tax;
      total += pos.dataset.inclusive === "1" ? net : net + tax;
    }
    $("subtotal").textContent = inr(sub);
    $("gst").textContent = inr(gst);
    $("total").textContent = inr(total);
    $("change").textContent = inr(Math.max(0, (+$("cash").value || 0) - total));
  }
  $("search").addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const q = $("search").value.trim();
      if (!q) return $("results").replaceChildren();
      const found = await get("/api/products?q=" + encodeURIComponent(q));
      $("results").replaceChildren(...found.map(p => {
        const b = el("button", `${p.name} · ₹${p.price} · ${p.quantity} in stock`, "ghost");
        b.onclick = () => add(p);
        return b;
      }));
    }, 200);
  });
  $("search").addEventListener("keydown", async e => {
    if (e.key !== "Enter") return;
    e.preventDefault();
    clearTimeout(timer);
    const q = $("search").value.trim();
    if (!q) return;
    $("search").value = "";  // ready for the next scan
    const found = await get("/api/products?q=" + encodeURIComponent(q));
    const hit = found.find(p => p.exact) || (found.length === 1 && found[0]);
    if (hit) add(hit); else $("error").textContent = "No single match for " + q;
  });
  $("phone").addEventListener("input", async () => {
    const phone = $("phone").value.trim();
    customer = null;
    $("customer").textContent = "";
    if (phone.length < 6) return;
    const c = await get("/api/customer?phone=" + encodeURIComponent(phone));
    if ($("phone").value.trim() !== phone) return;
    customer = c;
    $("customer").textContent = c ? `${c.name} · ${c.points} points` : "Not found. Add them under Customers.";
  });
  ["discount", "redeem", "cash"].forEach(id => $(id).addEventListener("input", totals));
  $("method").addEventListener("change", () => $("cashbox").hidden = $("method").value !== "Cash");
  document.querySelectorAll("[data-cash]").forEach(b => b.onclick = () => { $("cash").value = b.dataset.cash; totals(); });
  $("pay").addEventListener("click", async () => {
    $("pay").disabled = true;
    $("error").textContent = "";
    try {
      const r = await fetch("/api/invoices", {method: "POST", headers: {
        "Content-Type": "application/json", "X-CSRF-Token": document.querySelector("meta[name=csrf]").content},
        body: JSON.stringify({items: [...cart.values()].map(l => ({id: l.id, qty: l.qty})), token,
          method: $("method").value, discount: $("discount").value, redeem: $("redeem").value,
          customer_id: customer && customer.id})});
      if (r.redirected) return location.reload();
      const data = await r.json();
      if (r.ok) return location.assign(data.url);
      $("error").textContent = data.error;
    } catch {
      $("error").textContent = "Could not confirm the save. Check Invoices before retrying.";
    }
    $("pay").disabled = false;
  });
  // Camera scanning where the browser supports it.
  if ("BarcodeDetector" in window) {
    $("camera").hidden = false;
    $("camera").onclick = async () => {
      let stream;
      try { stream = await navigator.mediaDevices.getUserMedia({video: {facingMode: "environment"}}); }
      catch { $("error").textContent = "Camera not available"; return; }
      const video = $("video"), detector = new BarcodeDetector();
      video.srcObject = stream; video.hidden = false; await video.play();
      const stop = () => { stream.getTracks().forEach(t => t.stop()); video.hidden = true; };
      video.onclick = stop;
      const scan = async () => {
        if (video.hidden) return;
        const [code] = await detector.detect(video);
        if (!code) return requestAnimationFrame(scan);
        stop();
        $("search").value = code.rawValue;
        $("search").dispatchEvent(new KeyboardEvent("keydown", {key: "Enter"}));
      };
      scan();
    };
  }
})();
