(() => {
  const folder = document.querySelector("[data-product-folder]");
  if (!folder) return;

  const stage = folder.querySelector(".product-folder__stage");
  const front = folder.querySelector(".product-folder__front");
  const choices = folder.querySelector(".product-folder__choices");
  const hint = folder.querySelector(".product-folder__hint");
  const cards = [...folder.querySelectorAll(".channel-card")];
  if (!cards.length) return;

  const statusOf = (card) => card.querySelector(".channel-state");
  const firstRowSize = Math.ceil(cards.length / 2);
  const resets = cards.map(() => () => {});
  const icons = cards.map((card, index) => {
    const title = card.querySelector("h2");
    const status = statusOf(card);
    const icon = document.createElement("button");
    const tile = document.createElement("span");
    const backRow = index < firstRowSize;
    const rowIndex = backRow ? index : index - firstRowSize;
    const rowSize = backRow ? firstRowSize : cards.length - firstRowSize;
    const offset = rowIndex - (rowSize - 1) / 2;

    title.tabIndex = -1;
    icon.type = "button";
    icon.className = "product-folder__icon";
    icon.dataset.row = backRow ? "back" : "front";
    icon.style.setProperty("--offset", offset);
    icon.style.setProperty("--curve", Math.abs(offset));
    icon.style.setProperty("--delay", `${index * 24}ms`);
    icon.setAttribute("aria-label", `${title.textContent}, ${status.textContent}`);
    icon.title = title.textContent;
    icon.setAttribute("aria-controls", card.id);
    icon.setAttribute("aria-pressed", "false");

    tile.className = "product-folder__tile";
    tile.setAttribute("aria-hidden", "true");
    const mark = card.querySelector(".product-icon img");
    if (mark) tile.append(mark.cloneNode(true));
    else tile.textContent = title.textContent.replace(/ Ads$/, "");

    if (status.matches(".channel-state--good, .channel-state--warning")) {
      const dot = document.createElement("span");
      dot.className = "product-folder__dot";
      if (status.classList.contains("channel-state--warning")) dot.dataset.warning = "";
      tile.append(dot);
    }
    icon.append(tile);
    icon.addEventListener("click", () => {
      select(index, true);
      history.replaceState(history.state, "", `#${card.id}`);
    });
    choices.append(icon);

    return icon;
  });

  function bindDisconnect(card) {
    const title = card.querySelector("h2");
    const local = [];
    for (const form of card.querySelectorAll('form[action$="/koppla-bort"]')) {
      const submit = form.querySelector("button");
      const cancel = document.createElement("button");
      const originalLabel = submit.getAttribute("aria-label");
      const originalText = submit.textContent;
      const disconnectTarget = (originalLabel || originalText).replace(/^Koppla bort\s*/i, "") || title.textContent;
      cancel.type = "button";
      cancel.className = "product-folder__cancel";
      cancel.textContent = "Avbryt";
      cancel.hidden = true;
      form.append(cancel);
      const reset = () => {
        delete submit.dataset.armed;
        submit.textContent = originalText;
        if (originalLabel) submit.setAttribute("aria-label", originalLabel);
        else submit.removeAttribute("aria-label");
        cancel.hidden = true;
      };
      local.push(reset);
      cancel.addEventListener("click", () => {
        reset();
        submit.focus();
      });
      form.addEventListener("submit", (event) => {
        if (submit.dataset.armed) return;
        event.preventDefault();
        for (const clear of resets) clear();
        submit.dataset.armed = "true";
        submit.textContent = "Bekräfta bortkoppling";
        submit.setAttribute("aria-label", `Bekräfta bortkoppling av ${disconnectTarget}`);
        cancel.hidden = false;
      });
    }
    resets[cards.indexOf(card)] = () => local.forEach(reset => reset());
  }

  function enableSearch(card) {
    for (const list of card.querySelectorAll(".channel-accounts ul")) {
      const search = document.createElement("input");
      search.type = "search";
      search.placeholder = "Sök namn eller ID";
      search.setAttribute("aria-label", "Sök bland visade konton");
      const count = document.createElement("small");
      count.setAttribute("role","status");
      const rows = [...list.children];
      const normalize = s => s.toLocaleLowerCase("sv").replace(/[\s-]/g,"");
      const labels = rows.map(row=>normalize(row.textContent));
      search.addEventListener("input", () => {
        const q = normalize(search.value);
        let matches = 0;
        rows.forEach((row,i) => {
          row.hidden = !labels[i].includes(q);
          if (!row.hidden) matches++;
        });
        count.textContent = matches + " av " + rows.length;
      });
      list.before(search,count);
      count.textContent = rows.length + " visade";
    }
  }

  function updateIcon(index) {
    const card = cards[index], icon = icons[index];
    const state = statusOf(card);
    icon.setAttribute("aria-label", card.querySelector("h2").textContent + ", " + state.textContent);
    icon.title = icon.getAttribute("aria-label");
    icon.querySelector(".product-folder__dot")?.remove();
    if (!state.classList.contains("channel-state--neutral")) {
      const dot = document.createElement("span");
      dot.className = "product-folder__dot";
      if (!state.classList.contains("channel-state--good")) dot.dataset.warning = "";
      if (state.classList.contains("channel-state--error")) dot.dataset.error = "";
      icon.querySelector(".product-folder__tile").append(dot);
    }
    const good = cards.filter(c=>c.dataset.check==="reachable").length;
    const pending = cards.filter(c=>c.dataset.check==="pending").length;
    folder.querySelector(".product-folder__count").textContent =
      pending ? "Kontrollerar · " + (cards.length-pending) + "/" + cards.length : good + " av " + cards.length + " verifierade";
  }

  async function load(index) {
    const card = cards[index];
    if (card.getAttribute("aria-busy")==="true") return;
    card.setAttribute("aria-busy","true");
    card.dataset.check="pending";
    const status = statusOf(card);
    status.className="channel-state channel-state--neutral";
    status.textContent="Kontrollerar…";
    updateIcon(index);
    const key = card.id.replace(/-konton$/, "");
    const controller = new AbortController();
    const timeout = setTimeout(()=>controller.abort(), 30000);
    try {
      const params = new URLSearchParams();
      const pageKey = {linkedin:"sida", meta:"meta_sida"}[key];
      const cursor = pageKey && new URLSearchParams(location.search).get(pageKey);
      if (cursor) params.set(pageKey,cursor);
      const response = await fetch("/anslutningar/"+key+"/kontrollera?"+params, {
        method:"POST", cache:"no-store", signal:controller.signal, redirect:"error"
      });
      if (!response.ok) throw new Error(String(response.status));
      const template=document.createElement("template");
      template.innerHTML=await response.text();
      const next=template.content.querySelector("#"+card.id);
      if (!next || !statusOf(next)) throw new Error();
      const focused=card.contains(document.activeElement);
      card.replaceChildren(...next.childNodes);
      card.dataset.check=next.dataset.check;
      card.querySelector("h2").tabIndex=-1;
      if(focused) card.querySelector("h2").focus({preventScroll:true});
      bindDisconnect(card);
      enableSearch(card);
    } catch (error) {
      card.dataset.check="unavailable";
      resets[index]();
      card.querySelector(".channel-card__body").replaceChildren(status);
      card.querySelector(".channel-card__primary").replaceChildren();
      card.querySelector(".channel-card__secondary").replaceChildren();
      const fallback=document.createElement("a");
      fallback.href="/anslutningar";
      fallback.textContent="Visa anslutningar";
      card.querySelector(".channel-card__primary").append(fallback);
      status.className="channel-state channel-state--error";
      status.textContent=error.message==="401" ? "Logga in igen" : "Kunde inte kontrollera";
    } finally {
      clearTimeout(timeout);
      card.removeAttribute("aria-busy");
      const controls=card.querySelector(".channel-card__secondary");
      controls.querySelector(".check-again")?.remove();
      const button=document.createElement("button");
      button.type="button";
      button.className="check-again subtle";
      button.textContent="Testa anslutning";
      button.onclick=()=>load(index);
      controls.prepend(button);
      updateIcon(index);
    }
  }

  function select(index, focusPanel = false) {
    for (const reset of resets) reset();
    for (const [position, card] of cards.entries()) {
      const selected = position === index;
      card.hidden = !selected;
      icons[position].setAttribute("aria-pressed", String(selected));
    }
    hint.hidden = index >= 0;
    if (focusPanel) cards[index].querySelector("h2").focus();
  }

  let pinned = false;
  let pointerInside = false;
  let pointerType = "";
  const isOpen = () => front.getAttribute("aria-expanded") === "true";

  function setOpen(open) {
    if (!open && choices.contains(document.activeElement)) front.focus({ preventScroll: true });
    front.setAttribute("aria-expanded", String(open));
    choices.inert = !open;
    for (const icon of icons) icon.tabIndex = open ? 0 : -1;
    folder.classList.toggle("is-open", open);
  }

  front.addEventListener("pointerenter", (event) => {
    if (event.pointerType === "mouse") {
      pointerInside = true;
      setOpen(true);
    }
  });
  stage.addEventListener("pointerleave", (event) => {
    if (event.pointerType === "mouse") {
      pointerInside = false;
      if (!pinned && !choices.contains(document.activeElement)) setOpen(false);
    }
  });
  front.addEventListener("pointerdown", (event) => { pointerType = event.pointerType; });
  front.addEventListener("click", (event) => {
    pinned = event.detail === 0 || pointerType !== "mouse" ? !isOpen() : !pinned;
    setOpen(pinned);
  });
  folder.addEventListener("focusout", (event) => {
    if (!pinned && !pointerInside && !stage.contains(event.relatedTarget)) setOpen(false);
  });
  folder.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    const armed = folder.querySelector("button[data-armed]");
    if (armed) {
      for (const reset of resets) reset();
      armed.focus();
    } else if (isOpen()) {
      pinned = false;
      setOpen(false);
      front.focus();
    } else return;
    event.preventDefault();
  });

  function selectFromHash() {
    const target = cards.findIndex((card) => `#${card.id}` === location.hash);
    if (target >= 0) select(target);
  }

  folder.querySelector(".product-folder__count").textContent =
    `${cards.filter((card) => statusOf(card).classList.contains("channel-state--good")).length} av ${cards.length} anslutna`;
  setOpen(false);
  select(-1);
  selectFromHash();
  window.addEventListener("hashchange", selectFromHash);
  folder.classList.add("is-enhanced");
  stage.hidden = false;
  cards.forEach((card,index)=>load(index));
})();
