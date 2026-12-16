// Keep the select as the form value and share its existing change handler.
(function () {
  const select = document.getElementById("restaurant-boro");
  const trigger = document.getElementById("location-trigger");
  const menu = document.getElementById("location-menu");
  if (!select || !menu || !trigger || !menu.showPopover) return;

  const items = Array.from(select.options, (option, index) => {
    if (option.value === "__manual__") menu.append(document.createElement("hr"));
    const item = document.createElement("button");
    item.type = "button";
    item.tabIndex = -1;
    item.setAttribute("role", "menuitemradio");
    item.textContent = option.text;
    item.addEventListener("click", () => {
      select.selectedIndex = index;
      syncSelection();
      menu.hidePopover();
      trigger.focus();
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    menu.append(item);
    return item;
  });

  function syncSelection() {
    const label = select.selectedOptions[0].text;
    const manual = select.value === "__manual__";
    trigger.textContent = manual ? "" : label;
    trigger.setAttribute("aria-label", manual ? "Change location" : "Choose a location, currently " + label);
    items.forEach((item, index) => {
      item.setAttribute("aria-checked", String(index === select.selectedIndex));
    });
  }

  function positionMenu() {
    if (!menu.matches(":popover-open")) return;
    const rect = trigger.getBoundingClientRect();
    const gutter = 8;
    const below = window.innerHeight - rect.bottom - gutter * 2;
    const above = rect.top - gutter * 2;
    const opensAbove = menu.scrollHeight > below && above > below;
    menu.style.maxHeight = Math.max(0, opensAbove ? above : below) + "px";
    menu.style.left = Math.max(gutter, Math.min(rect.left,
      document.documentElement.clientWidth - menu.offsetWidth - gutter)) + "px";
    menu.style.top = (opensAbove ? rect.top - menu.offsetHeight - gutter : rect.bottom + gutter) + "px";
  }

  menu.addEventListener("toggle", () => {
    const open = menu.matches(":popover-open");
    trigger.setAttribute("aria-expanded", String(open));
    if (open) {
      positionMenu();
      items[select.selectedIndex].focus({ preventScroll: true });
    }
  });
  trigger.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      menu.showPopover();
    }
  });
  menu.addEventListener("keydown", (event) => {
    const index = items.indexOf(document.activeElement);
    let next;
    switch (event.key) {
      case "ArrowDown": next = (index + 1) % items.length; break;
      case "ArrowUp": next = (index + items.length - 1) % items.length; break;
      case "Home": next = 0; break;
      case "End": next = items.length - 1; break;
      case "Tab":
        menu.hidePopover();
        trigger.focus();
        return;
      case "Escape":
        event.preventDefault();
        menu.hidePopover();
        trigger.focus();
        return;
      default:
        if (event.key.length !== 1 || event.key === " ") return;
        next = items.findIndex(item => item.textContent.toLowerCase().startsWith(event.key.toLowerCase()));
        if (next < 0) return;
    }
    event.preventDefault();
    items[next].focus();
  });

  window.addEventListener("resize", positionMenu);
  window.addEventListener("scroll", positionMenu, true);
  window.addEventListener("pageshow", syncSelection);
  syncSelection();
  select.hidden = true;
  trigger.hidden = false;
})();
