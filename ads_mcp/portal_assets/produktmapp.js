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
  const resets = [];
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
      resets.push(reset);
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
    return icon;
  });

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
})();
