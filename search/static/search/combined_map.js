(() => {
  const CATEGORIES = ["farmers_market", "grocery", "restaurant_google"];

  const CATEGORY_LABELS = {
    farmers_market: "Farmers market",
    grocery: "Grocery (Shop Healthy)",
    restaurant_google: "Restaurant",
  };

  // Restaurants in the site blue, farmers markets mint, groceries coral.
  // Both restaurant sources share the blue.
  const DARK = window.__theme && window.__theme() === "dark";
  const PIN_COLORS = {
    farmers_market: DARK ? "#3cc9b2" : "#2bb59f",
    grocery: DARK ? "#f59682" : "#ef7c66",
    restaurant_google: DARK ? "#6f95e6" : "#3458a5",
  };
  const PIN_STROKE = DARK ? "#0e1116" : "#ffffff";

  const state = {
    map: null,
    points: {
      farmers_market: [],
      grocery: [],
      restaurant_google: [],
    },
    visibility: {
      farmers_market: true,
      grocery: true,
      restaurant_google: true,
    },
    openKey: "",
    openPoint: null,
    reviewFilter: "all",
    reviewsExpanded: false,
    docked: true, // details open in the side panel, not a popup
    popup: null,
    panelHome: null,
  };

  function readJson(id) {
    const el = document.getElementById(id);
    if (!el) return null;
    return JSON.parse(el.textContent);
  }

  function setStatus(text) {
    const status = document.getElementById("map-status");
    if (status) status.textContent = text;
  }

  function located(points) {
    return points.filter((point) => point.lat != null && point.lng != null);
  }

  function visiblePoints() {
    return CATEGORIES.flatMap((category) => (
      state.visibility[category] ? located(state.points[category]) : []
    ));
  }

  function featureCollection(category) {
    return {
      type: "FeatureCollection",
      features: located(state.points[category]).map((point) => ({
        type: "Feature",
        geometry: { type: "Point", coordinates: [point.lng, point.lat] },
        properties: {
          name: point.name || "",
          address: point.address || "",
          category: point.category || category,
          kind: point.kind || point.category || category,
          key: point.key || "",
          url: point.url || "",
        },
      })),
    };
  }

  function visibleLayerIds() {
    if (!state.map) return [];
    return CATEGORIES.filter((category) => state.visibility[category] && state.map.getLayer(category));
  }

  function syncSource(category) {
    const source = state.map?.getSource(category);
    if (source) source.setData(featureCollection(category));
  }

  function csrfToken() {
    return document.querySelector("[name=csrfmiddlewaretoken]")?.value || "";
  }

  function panelElement() {
    return document.getElementById("community-panel");
  }

  function clearNode(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function addText(parent, tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    el.textContent = text;
    parent.appendChild(el);
    return el;
  }

  function communityUrl(point, action) {
    const kind = encodeURIComponent(point.kind || point.category);
    const key = encodeURIComponent(point.key || "");
    const suffix = action ? `${action}/` : "";
    return `/community/${kind}/${key}/${suffix}`;
  }

  function renderPanel(point, payload, createdCommentId) {
    const panel = panelElement();
    if (!panel || state.openKey !== point.key) return;
    const token = csrfToken();
    clearNode(panel);
    // 59: place panel: header, health, menu and links come from our server.
    const head = document.createElement("div");
    head.className = "pp-slot";
    addText(head, "h2", "pp-name", payload.name || point.name || "");
    panel.appendChild(head);
    const q = new URLSearchParams({
      key: point.key || "", name: payload.name || point.name || "", address: payload.address || point.address || "",
      category: point.category || "", lat: point.lat ?? "", lng: point.lng ?? "",
    });
    const header = fetch("/search/panel/?" + q.toString(), { headers: { "X-Requested-With": "fetch" } })
      .then((r) => (r.ok ? r.text() : ""))
      .then((html) => {
        if (!html || !head.isConnected || state.openKey !== point.key) return;
        head.innerHTML = html;
        head.querySelectorAll(".pp-tabs a").forEach((a) => {
          a.classList.toggle("is-on", a.dataset.tab === panel.dataset.tab);
        });
        head.querySelector(".pp-write")?.addEventListener("click", (e) => {
          e.preventDefault();
          const box = panel.querySelector(".community-review-composer, .pp-login");
          box?.scrollIntoView({ behavior: "smooth", block: "center" });
          const open = panel.querySelector(".community-write-review");
          const form = panel.querySelector(".community-form--visitor");
          if (open && form && form.hidden) open.click();
          if (!open) panel.querySelector(".pp-login a")?.focus();
        });
        head.querySelectorAll(".pp-tabs a").forEach((a) => a.addEventListener("click", (e) => {
          e.preventDefault();
          const target = a.getAttribute("href") === "#pp-reviews"
            ? (panel.querySelector(".pp-community") || head.querySelector("#pp-reviews"))
            : head.querySelector(a.getAttribute("href"));
          target?.scrollIntoView({ behavior: "smooth", block: "start" });
          head.querySelectorAll(".pp-tabs a").forEach((x) => x.classList.toggle("is-on", x === a));
        }));
      })
      .catch(() => {});
    const community = document.createElement("div");
    community.className = "pp-community";
    panel.appendChild(community);

    // 102: reviews tab.
    const config102 = readJson("combined-map-config");
    const loginUrl = payload.login_url || config102?.loginUrl || "/login/";
    const stars = (n) => "★".repeat(Math.round(n || 0)) + "☆".repeat(5 - Math.round(n || 0));
    const initials = (name) => (name || "?").split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join("");
    const rvHead = (name, meta, src) => {
      const h = document.createElement("div");
      h.className = "rv-head";
      const av = document.createElement("span");
      av.className = "rv-av rv-av--" + src;
      av.textContent = initials(name);
      const box = document.createElement("div");
      const nm = document.createElement("div");
      nm.className = "rv-name";
      nm.textContent = name;
      if (src === "app") { const b = document.createElement("span"); b.className = "rv-badge"; b.textContent = "Healthy Eats"; nm.appendChild(b); }
      const mt = document.createElement("div");
      mt.className = "rv-meta";
      mt.innerHTML = meta;
      box.append(nm, mt);
      h.append(av, box);
      return h;
    };
    const clamp = (p) => {
      p.classList.add("rv-text");
      const more = document.createElement("button");
      more.type = "button";
      more.className = "rv-more";
      more.textContent = "Read more";
      more.addEventListener("click", () => { const open = p.classList.toggle("is-open"); more.textContent = open ? "Show less" : "Read more"; });
      requestAnimationFrame(() => { if (p.scrollHeight <= p.clientHeight + 2) more.remove(); });
      return more;
    };

    // 104: score cards (Google / Healthy Eats) + Write a review link.
    const google = payload.google || {};
    const sum = document.createElement("div");
    sum.className = "rv-sum rv-sum--b";
    const card = (title, value, sub, empty) => {
      const d = document.createElement("div");
      d.className = "rv-score" + (empty ? " is-empty" : "");
      d.innerHTML = `<div class="rv-score__t">${title}</div><div class="rv-score__v">${value}</div><div class="rv-score__s">${sub}</div>`;
      return d;
    };
    const cards = document.createElement("div");
    cards.className = "rv-scores";
    cards.append(
      google.rating
        ? card("Google", `${Number(google.rating).toFixed(1)} <i>★</i>`, (google.reviews || []).length ? "Google reviews" : "Google rating", false)
        : card("Google", "–", "No rating", true),
      payload.average_rating == null
        ? card("Healthy Eats", "–", "No reviews yet", true)
        : card("Healthy Eats", `${payload.average_rating} <i>★</i>`, `${payload.rating_count} review${payload.rating_count === 1 ? "" : "s"}`, false),
    );
    sum.appendChild(cards);
    const pencil = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/></svg>';
    if (payload.authenticated) {
      const comp = createVisitorForm(point, payload);
      const btn = comp.querySelector(".community-write-review");
      if (btn) { btn.classList.add("rv-link"); btn.innerHTML = pencil + "Write a review"; }
      sum.appendChild(comp);
    } else {
      const a = document.createElement("a");
      a.className = "rv-link";
      a.href = loginUrl;
      a.innerHTML = pencil + "Write a review";
      sum.appendChild(a);
    }
    panel.appendChild(sum);

    const pills = document.createElement("div");
    pills.className = "rv-pills";
    [["all", "All"], ["google", "Google"], ["app", "Healthy Eats"], ["photo", "With photos"]].forEach(([k, label]) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "rv-pill" + (k === state.reviewFilter ? " is-on" : "");
      b.textContent = label;
      b.dataset.f = k;
      pills.appendChild(b);
    });
    panel.appendChild(pills);

    const list = document.createElement("div");
    list.className = "rv-list";
    (google.reviews || []).forEach((review) => {
      const block = renderGoogleReview(point, payload, review);
      Array.from(block.children).forEach((el) => {
        if (el.tagName === "STRONG" || (el.tagName === "SPAN" && el.classList.contains("muted"))) el.remove();
      });
      const firstP = block.querySelector(":scope > p:not(.muted)");
      const loginP = Array.from(block.querySelectorAll(":scope > p.muted")).find((p) => p.textContent.includes("to comment"));
      if (loginP) { loginP.className = "rv-actions"; loginP.innerHTML = `<a href="${loginUrl}">Reply</a>`; }
      const meta = `<span class="rv-stars">${review.rating ? stars(review.rating) : ""}</span>${review.relative_time ? " · " + review.relative_time : ""} · Google`;
      block.prepend(rvHead(review.author_name || "Google reviewer", meta, "google"));
      if (firstP) firstP.after(clamp(firstP));
      block.classList.add("rv-card");
      block.dataset.src = "google";
      // Healthy Eats comments under a Google review count as Healthy Eats (#195).
      if ((review.comments || []).length) block.dataset.appComments = "1";
      list.appendChild(block);
    });
    (payload.comments || []).forEach((comment) => {
      const block = renderComment(point, payload, comment);
      const strong = block.querySelector(":scope > strong");
      if (strong) strong.remove();
      const firstP = block.querySelector(":scope > p");
      const appMeta = `${comment.rating ? `<span class="rv-stars">${stars(comment.rating)}</span> · ` : ""}Healthy Eats review`;
      block.prepend(rvHead(comment.author || "User", appMeta, "app"));
      if (firstP) firstP.after(clamp(firstP));
      block.classList.add("rv-card");
      block.dataset.src = "app";
      if ((comment.photos || []).length) block.dataset.photo = "1";
      list.appendChild(block);
    });
    // Shown when no review matches the chosen filter (#195).
    const empty = document.createElement("p");
    empty.className = "rv-empty";
    empty.setAttribute("role", "status");
    empty.hidden = true;
    list.appendChild(empty);
    const emptyMessages = {
      all: "No reviews yet. Be the first to write one.",
      google: "No Google reviews yet.",
      app: "No Healthy Eats reviews or comments yet.",
      photo: "No reviews or comments with photos yet.",
    };
    panel.appendChild(list);

    if ((payload.photos || []).length) {
      const strip = document.createElement("div");
      strip.className = "rv-photos";
      payload.photos.forEach((photo) => strip.appendChild(renderPhoto(point, photo)));
      list.before(strip);
    }

    const PAGE = 4;
    const moreBtn = document.createElement("button");
    moreBtn.type = "button";
    moreBtn.className = "rv-showmore";
    moreBtn.textContent = "Show more reviews";
    panel.appendChild(moreBtn);
    const apply = () => {
      const filter = state.reviewFilter;
      let shown = 0, hiddenByPage = 0;
      list.querySelectorAll(".rv-card").forEach((card) => {
        let ok = filter === "all" || card.dataset.src === filter;
        if (filter === "app" && card.dataset.appComments === "1") ok = true;
        if (filter === "photo") {
          // Photos on the review itself or on any comment/reply under it.
          ok = card.dataset.photo === "1" || Boolean(card.querySelector(".community-photo img"));
        }
        const fits = ok && (state.reviewsExpanded || shown < PAGE);
        card.hidden = !fits;
        if (ok) { if (fits) shown++; else hiddenByPage++; }
      });
      moreBtn.hidden = hiddenByPage === 0;
      empty.hidden = shown !== 0;
      empty.textContent = empty.hidden ? "" : emptyMessages[filter] || emptyMessages.all;
    };
    pills.addEventListener("click", (e) => {
      const b = e.target.closest(".rv-pill");
      if (!b) return;
      pills.querySelectorAll(".rv-pill").forEach((x) => x.classList.toggle("is-on", x === b));
      state.reviewFilter = b.dataset.f;
      apply();
    });
    moreBtn.addEventListener("click", () => { state.reviewsExpanded = true; apply(); });
    apply();

    if (createdCommentId) {
      header.then(() => {
        if (!head.isConnected || panel.dataset.tab !== "reviews") return;
        const reply = list.querySelector(`[data-comment-id="${CSS.escape(String(createdCommentId))}"]`);
        if (reply && !reply.closest("[hidden]")) reply.scrollIntoView({ block: "nearest" });
      });
    }

    const hidden = document.createElement("input");
    hidden.type = "hidden";
    hidden.name = "csrfmiddlewaretoken";
    hidden.value = token;
    panel.appendChild(hidden);
  }

  function showCommunityMessage(text) {
    const panel = panelElement();
    if (!panel) return;
    clearNode(panel);
    addText(panel, "p", "muted", text);
  }

  async function loadCommunityPanel(point) {
    const panel = panelElement();
    state.reviewFilter = "all";
    state.reviewsExpanded = false;
    if (!point.key) {
      showCommunityMessage("This point has no saved identity, so reviews cannot be loaded.");
      return;
    }
    if (panel) {
      panel.dataset.tab = "overview";
      clearNode(panel);
      addText(panel, "h2", "", point.name || "Reviews");
      addText(panel, "p", "muted", "Loading reviews…");
      if (!panel.classList.contains("in-popup")) panel.scrollIntoView({ block: "nearest" });
    }
    const params = new URLSearchParams({
      name: point.name || "",
      address: point.address || "",
    });
    const requestKey = point.key;
    try {
      const response = await fetch(`${communityUrl(point)}?${params.toString()}`, {
        headers: { Accept: "application/json" },
      });
      const payload = await response.json();
      if (state.openKey !== requestKey) return;
      if (!response.ok) {
        showCommunityMessage(payload.error || "Could not load reviews.");
        return;
      }
      renderPanel(point, payload);
    } catch (_error) {
      if (state.openKey === requestKey) showCommunityMessage("Could not load reviews.");
    }
  }

  function renderPhoto(point, photo) {
    const figure = document.createElement("figure");
    figure.className = "community-photo";
    const image = document.createElement("img");
    image.src = photo.url;
    image.alt = photo.author ? `Photo from ${photo.author}` : "Visitor photo";
    figure.appendChild(image);
    if (photo.author) addText(figure, "figcaption", "muted", photo.author);
    // #192: the uploader or the comment's author can remove a photo.
    if (photo.can_delete && photo.id) {
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "community-reply-toggle";
      remove.textContent = "Remove photo";
      remove.addEventListener("click", async () => {
        if (!window.confirm("Remove this photo?")) return;
        await postCommunity(point, `photo/${photo.id}/delete`, new FormData());
      });
      figure.appendChild(remove);
    }
    if (photo.can_report && photo.id) {
      figure.appendChild(createReportControl(point, { photoId: photo.id, label: "Report photo" }));
    }
    return figure;
  }

  // Must match community.models.ContentReport.REASON_CHOICES.
  const REPORT_REASONS = [
    ["spam", "Spam or advertising"],
    ["offensive", "Offensive or abusive"],
    ["false_info", "False or misleading information"],
    ["off_topic", "Not about this place"],
    ["other", "Something else"],
  ];

  // A "Report" toggle plus its small form. Sends to /community/<kind>/<key>/report/
  // and shows the answer in place; the panel is not re-rendered.
  function createReportControl(point, options) {
    const wrap = document.createElement("div");
    wrap.className = "community-report";
    const form = document.createElement("form");
    form.className = "community-form community-form--report";

    const select = document.createElement("select");
    select.name = "reason";
    select.required = true;
    select.setAttribute("aria-label", "Why are you reporting this?");
    const blank = document.createElement("option");
    blank.value = "";
    blank.textContent = "Why are you reporting this?";
    select.appendChild(blank);
    REPORT_REASONS.forEach(([value, label]) => {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = label;
      select.appendChild(option);
    });
    form.appendChild(select);

    const details = document.createElement("textarea");
    details.name = "details";
    details.rows = 2;
    details.maxLength = 500;
    details.placeholder = "Add details (optional)";
    details.setAttribute("aria-label", "Details (optional)");
    form.appendChild(details);

    const submit = document.createElement("button");
    submit.type = "submit";
    submit.className = "btn";
    submit.textContent = "Send report";
    form.appendChild(submit);

    const status = document.createElement("p");
    status.className = "muted community-report__status";
    status.setAttribute("role", "status");
    status.hidden = true;

    const toggle = createToggle(options.label || "Report", form);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (!select.value) return;
      const data = new FormData(form);
      if (options.commentId) data.set("comment_id", String(options.commentId));
      if (options.photoId) data.set("photo_id", String(options.photoId));
      submit.disabled = true;
      let message = "Could not send the report.";
      let ok = false;
      try {
        const response = await fetch(communityUrl(point, "report"), {
          method: "POST",
          body: data,
          headers: { Accept: "application/json", "X-CSRFToken": csrfToken() },
          redirect: "manual",
        });
        if (response.type === "opaqueredirect" || response.status === 302 || response.status === 0) {
          message = "Log in to report.";
        } else {
          const payload = await response.json().catch(() => ({}));
          ok = response.ok;
          message = payload.message || payload.error || message;
        }
      } catch (_error) {
        // keep the default message
      }
      submit.disabled = false;
      status.textContent = message;
      status.className = ok ? "muted community-report__status" : "community-error community-report__status";
      status.hidden = false;
      if (ok) {
        form.hidden = true;
        toggle.textContent = "Reported";
        toggle.disabled = true;
      }
    });
    wrap.append(toggle, form, status);
    return wrap;
  }

  function createToggle(label, form) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "community-reply-toggle";
    button.textContent = label;
    form.hidden = true;
    button.addEventListener("click", () => {
      form.hidden = !form.hidden;
      if (!form.hidden) {
        form.querySelector("textarea, input[type='file']")?.focus();
      }
    });
    return button;
  }

  function renderGoogleReview(point, payload, review) {
    const block = document.createElement("div");
    block.className = "community-entry";
    addText(block, "strong", "", review.author_name || "Google reviewer");
    if (review.rating) addText(block, "span", "muted", ` ${review.rating}/5`);
    if (review.relative_time) addText(block, "span", "muted", ` · ${review.relative_time}`);
    if (review.text) addText(block, "p", "", review.text);

    (review.comments || []).forEach((comment) => {
      block.appendChild(
        renderComment(point, payload, comment, { underReview: true }),
      );
    });

    if (payload.authenticated && review.id) {
      const form = createThreadForm(point, {
        placeholder: "Write a comment on this Google review",
        submitLabel: "Post comment",
        googleReviewId: review.id,
        includePhoto: true,
      });
      block.append(createToggle("Comment", form), form);
    } else if (!payload.authenticated && review.id) {
      const login = document.createElement("p");
      login.className = "muted";
      const link = document.createElement("a");
      const config = readJson("combined-map-config");
      link.href = payload.login_url || config?.loginUrl || "/login/";
      link.textContent = "Log in";
      login.appendChild(link);
      login.appendChild(document.createTextNode(" to comment"));
      block.appendChild(login);
    }
    return block;
  }

  function renderComment(point, payload, comment, options = {}) {
    const block = document.createElement("div");
    if (comment.id) block.dataset.commentId = comment.id;
    if (options.isReply || options.underReview) {
      block.className = "community-entry community-entry--reply";
    } else {
      block.className = "community-entry";
    }
    addText(block, "strong", "", comment.author || "User");
    addText(block, "p", "", comment.text || "");
    (comment.photos || []).forEach((photo) => {
      block.appendChild(renderPhoto(point, photo));
    });
    if (comment.edited_at) {
      addText(block, "p", "muted", "Edited");
    }
    if (comment.can_report && comment.id) {
      block.appendChild(createReportControl(point, { commentId: comment.id }));
    }

    (comment.replies || []).forEach((reply) => {
      block.appendChild(renderComment(point, payload, reply, { isReply: true }));
    });

    if (payload.authenticated && comment.id) {
      const actions = document.createElement("div");
      actions.className = "community-comment-actions";
      const isTopLevelReview = !options.isReply && !options.underReview;

      if (isTopLevelReview) {
        const replyForm = createThreadForm(point, {
          placeholder: "Write a reply",
          submitLabel: "Post reply",
          parentId: comment.id,
          includePhoto: true,
        });
        actions.append(createToggle("Reply", replyForm));
        // #192: only the comment's author may attach photos to it.
        const photoForm = comment.is_mine ? createPhotoForm(point, comment.id) : null;
        if (photoForm) actions.append(createToggle("Add photo", photoForm));
        actions.append(replyForm);
        if (photoForm) actions.append(photoForm);
      }

      if (comment.is_mine) {
        const editForm = createEditCommentForm(point, comment, {
          includeRating: isTopLevelReview,
        });
        actions.append(createToggle("Edit", editForm));
        actions.append(editForm);
        if (comment.can_delete) {
          const remove = document.createElement("button");
          remove.type = "button";
          remove.className = "community-reply-toggle";
          remove.textContent = "Delete";
          remove.addEventListener("click", async () => {
            if (!window.confirm("Delete this review?")) return;
            await postCommunity(point, `comment/${comment.id}/delete`, new FormData());
          });
          actions.append(remove);
        }
      }

      if (actions.childNodes.length) block.appendChild(actions);
    }
    return block;
  }

  function createEditCommentForm(point, comment, options = {}) {
    const form = document.createElement("form");
    form.className = "community-form community-form--reply";
    form.hidden = true;

    let stars = null;
    if (options.includeRating) {
      stars = document.createElement("div");
      stars.className = "review-stars review-stars--composer";
      stars.setAttribute("role", "radiogroup");
      stars.setAttribute("aria-label", "Your rating");
      const formId = `edit-comment-${comment.id}`;
      for (let value = 5; value >= 1; value -= 1) {
        const input = document.createElement("input");
        input.type = "radio";
        input.name = "rating";
        input.id = `${formId}-star-${value}`;
        input.value = String(value);
        if (comment.rating === value) input.checked = true;
        const label = document.createElement("label");
        label.htmlFor = input.id;
        label.textContent = `${value} ${value === 1 ? "star" : "stars"}`;
        stars.append(input, label);
      }
      form.appendChild(stars);
    }

    const textarea = document.createElement("textarea");
    textarea.name = "text";
    textarea.rows = 3;
    textarea.maxLength = 2000;
    textarea.value = comment.text || "";
    textarea.setAttribute("aria-label", "Edit comment");
    form.appendChild(textarea);

    const submit = document.createElement("button");
    submit.type = "submit";
    submit.className = "btn";
    submit.textContent = "Save";
    form.appendChild(submit);

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const data = new FormData();
      data.set("text", (textarea.value || "").trim());
      if (options.includeRating) {
        const ratingInput = form.querySelector('input[name="rating"]:checked');
        if (ratingInput) data.set("rating", ratingInput.value);
      }
      await postCommunity(point, `comment/${comment.id}/edit`, data);
    });
    return form;
  }

  function createAddPhotosControl(fileInput) {
    const wrap = document.createElement("div");
    wrap.className = "community-add-photos-wrap";

    fileInput.hidden = true;
    wrap.appendChild(fileInput);

    const button = document.createElement("button");
    button.type = "button";
    button.className = "community-add-photos-btn";
    button.textContent = "Add photos";
    button.addEventListener("click", () => fileInput.click());

    const status = document.createElement("span");
    status.className = "muted community-add-photos-btn__status";
    fileInput.addEventListener("change", () => {
      status.textContent = fileInput.files?.[0] ? fileInput.files[0].name : "";
    });

    wrap.append(button, status);
    return wrap;
  }

  function createPhotoForm(point, commentId) {
    const form = document.createElement("form");
    form.className = "community-form community-form--reply";

    const file = document.createElement("input");
    file.type = "file";
    file.name = "photo";
    file.accept = "image/*";
    file.required = true;
    file.setAttribute("aria-label", "Photo for this comment");
    form.appendChild(createAddPhotosControl(file));

    const submit = document.createElement("button");
    submit.type = "submit";
    submit.className = "btn";
    submit.textContent = "Upload photo";
    form.appendChild(submit);

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const photo = file.files?.[0];
      if (!photo) return;
      const photoData = new FormData();
      photoData.set("photo", photo);
      photoData.set("comment_id", String(commentId));
      await postCommunity(point, "photo", photoData);
    });
    return form;
  }

  function createThreadForm(point, options) {
    const form = document.createElement("form");
    form.className = "community-form community-form--reply";

    const textarea = document.createElement("textarea");
    textarea.name = "text";
    textarea.rows = 2;
    textarea.maxLength = 2000;
    textarea.placeholder = options.placeholder || "Write a comment";
    textarea.required = true;
    textarea.setAttribute("aria-label", options.placeholder || "Comment");
    form.appendChild(textarea);

    let file = null;
    if (options.includePhoto) {
      file = document.createElement("input");
      file.type = "file";
      file.name = "photo";
      file.accept = "image/*";
      file.setAttribute("aria-label", "Photo (optional)");
      form.appendChild(createAddPhotosControl(file));
    }

    const submit = document.createElement("button");
    submit.type = "submit";
    submit.className = "btn";
    submit.textContent = options.submitLabel || "Post";
    form.appendChild(submit);

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const text = (textarea.value || "").trim();
      if (!text) return;
      const commentData = new FormData();
      commentData.set("text", text);
      if (options.parentId) commentData.set("parent_id", String(options.parentId));
      if (options.googleReviewId) {
        commentData.set("google_review_id", String(options.googleReviewId));
      }
      let payload = await postCommunity(point, "comment", commentData, {
        deferRender: true,
      });
      if (!payload) return;
      const createdCommentId = payload.created_comment_id;
      const photo = file?.files?.[0];
      if (photo && createdCommentId) {
        const photoData = new FormData();
        photoData.set("photo", photo);
        photoData.set("comment_id", String(createdCommentId));
        const next = await postCommunity(point, "photo", photoData, {
          deferRender: true,
        });
        if (!next) return;
        payload = next;
      }
      renderPanel(point, payload, createdCommentId);
    });
    return form;
  }

  function createVisitorForm(point, payload) {
    const wrap = document.createElement("div");
    wrap.className = "community-review-composer";

    const openButton = document.createElement("button");
    openButton.type = "button";
    openButton.className = "btn community-write-review";
    openButton.textContent = "Write a review";
    wrap.appendChild(openButton);

    const form = document.createElement("form");
    form.className = "community-form community-form--visitor";
    form.hidden = true;

    const formId = `community-${(point.key || "pin").replace(/[^a-zA-Z0-9_-]/g, "-")}`;
    const stars = document.createElement("div");
    stars.className = "review-stars review-stars--composer";
    stars.setAttribute("role", "radiogroup");
    stars.setAttribute("aria-label", "Your rating");
    for (let value = 5; value >= 1; value -= 1) {
      const input = document.createElement("input");
      input.type = "radio";
      input.name = "rating";
      input.id = `${formId}-star-${value}`;
      input.value = String(value);
      input.required = true;
      if (payload.user_rating === value) input.checked = true;
      const label = document.createElement("label");
      label.htmlFor = input.id;
      label.textContent = `${value} ${value === 1 ? "star" : "stars"}`;
      stars.append(input, label);
    }
    form.appendChild(stars);

    const textarea = document.createElement("textarea");
    textarea.name = "text";
    textarea.rows = 4;
    textarea.maxLength = 2000;
    textarea.placeholder = "Share details of your own experience at this place";
    textarea.setAttribute("aria-label", "Comment (optional)");
    form.appendChild(textarea);

    const file = document.createElement("input");
    file.type = "file";
    file.name = "photo";
    file.accept = "image/*";
    file.setAttribute("aria-label", "Photo (optional)");
    const photosControl = createAddPhotosControl(file);
    const photoStatus = photosControl.querySelector(".community-add-photos-btn__status");
    form.appendChild(photosControl);

    const actions = document.createElement("div");
    actions.className = "community-review-actions";

    const submit = document.createElement("button");
    submit.type = "submit";
    submit.className = "btn";
    submit.textContent = "Leave review";
    submit.disabled = !payload.user_rating;

    const cancel = document.createElement("button");
    cancel.type = "button";
    cancel.className = "community-review-cancel";
    cancel.textContent = "Cancel";
    cancel.addEventListener("click", () => {
      form.hidden = true;
      openButton.hidden = false;
      form.reset();
      photoStatus.textContent = "";
      submit.disabled = !payload.user_rating;
    });

    actions.append(photosControl, cancel, submit); // step181: one row
    form.appendChild(actions);

    stars.addEventListener("change", () => {
      submit.disabled = !form.querySelector('input[name="rating"]:checked');
    });

    openButton.addEventListener("click", () => {
      openButton.hidden = true;
      form.hidden = false;
      textarea.focus();
    });

    form.addEventListener("submit", (event) => {
      event.preventDefault();
      submitVisitorContribution(point, form);
    });

    wrap.appendChild(form);
    return wrap;
  }

  const COMMUNITY_PHOTO_MAX_BYTES = 8 * 1024 * 1024; // match community.views.PHOTO_MAX_BYTES

  async function postCommunity(point, action, formData, options = {}) {
    formData.set("name", point.name || "");
    formData.set("address", point.address || "");
    const panel = panelElement();
    try {
      const response = await fetch(communityUrl(point, action), {
        method: "POST",
        body: formData,
        headers: {
          Accept: "application/json",
          "X-CSRFToken": csrfToken(),
        },
        redirect: "manual",
      });
      if (response.type === "opaqueredirect" || response.status === 302 || response.status === 0) {
        showCommunityMessage("Log in to post.");
        return null;
      }
      // nginx 413 has no JSON body (Testing Party #177).
      if (response.status === 413) {
        if (panel) {
          addText(
            panel,
            "p",
            "community-error",
            "Photo is too large (max 8 MB). Nothing else was saved — try a smaller image."
          );
        }
        return null;
      }
      let payload = null;
      try {
        payload = await response.json();
      } catch (_parseError) {
        if (panel) addText(panel, "p", "community-error", "Could not save.");
        return null;
      }
      if (!response.ok) {
        if (panel) addText(panel, "p", "community-error", payload.error || "Could not save.");
        return null;
      }
      if (!options.deferRender) renderPanel(point, payload);
      return payload;
    } catch (_error) {
      if (panel) addText(panel, "p", "community-error", "Could not save.");
      return null;
    }
  }

  async function submitVisitorContribution(point, form) {
    const ratingInput = form.querySelector('input[name="rating"]:checked');
    if (!ratingInput) return;

    const submit = form.querySelector('button[type="submit"]');
    if (submit && submit.dataset.busy === "1") return; // Testing Party #178
    if (submit) {
      submit.dataset.busy = "1";
      submit.disabled = true;
    }

    const panel = panelElement();
    const text = (form.querySelector('textarea[name="text"]')?.value || "").trim();
    const photo = form.querySelector('input[name="photo"]')?.files?.[0];

    // Validate photo before saving rating/comment so a failed upload can't half-save (#177).
    if (photo && photo.size > COMMUNITY_PHOTO_MAX_BYTES) {
      if (panel) {
        addText(
          panel,
          "p",
          "community-error",
          "Photo must be 8 MB or smaller. Try a smaller image."
        );
      }
      if (submit) {
        submit.dataset.busy = "0";
        submit.disabled = !form.querySelector('input[name="rating"]:checked');
      }
      return;
    }

    try {
      // One post per submit: rating lives on the new review (not UserRating).
      const commentData = new FormData();
      commentData.set("rating", ratingInput.value);
      commentData.set("text", text);
      let payload = await postCommunity(point, "comment", commentData, {
        deferRender: true,
      });
      if (!payload) return;
      const createdCommentId = payload.created_comment_id || null;

      if (photo) {
        const photoData = new FormData();
        photoData.set("photo", photo);
        if (createdCommentId) photoData.set("comment_id", String(createdCommentId));
        const next = await postCommunity(point, "photo", photoData, {
          deferRender: true,
        });
        if (!next) return;
        payload = next;
      }

      renderPanel(point, payload);
      if (panel) panel.scrollIntoView({ block: "nearest" });
    } finally {
      if (submit) {
        submit.dataset.busy = "0";
        // Form may have been replaced by renderPanel; only re-enable if still in the DOM.
        if (document.body.contains(submit)) {
          submit.disabled = !form.querySelector('input[name="rating"]:checked');
        }
      }
    }
  }

  function pointFromFeature(feature) {
    const properties = feature.properties || {};
    return {
      name: properties.name || "",
      address: properties.address || "",
      category: properties.category || "",
      kind: properties.kind || properties.category || "",
      key: properties.key || "",
      url: properties.url || "",
      lng: feature.geometry && feature.geometry.coordinates ? feature.geometry.coordinates[0] : null,
      lat: feature.geometry && feature.geometry.coordinates ? feature.geometry.coordinates[1] : null,
    };
  }

  function cardFor(key) {
    return Array.from(document.querySelectorAll(".result[data-key]")).find(
      (card) => card.dataset.key === key
    );
  }

  function highlightCard(key, scroll) {
    document.querySelectorAll(".result[data-key]").forEach((card) => {
      card.classList.toggle("active", card.dataset.key === key);
    });
    const card = cardFor(key);
    if (card && scroll) card.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  function rememberPanelHome(panel) {
    if (!state.panelHome) {
      state.panelHome = panel.parentNode || document.querySelector(".community-panel-slot");
    }
  }

  function restorePanelHome() {
    const panel = panelElement();
    if (!panel) return;
    panel.classList.remove("in-popup");
    rememberPanelHome(panel);
    if (state.panelHome && panel.parentNode !== state.panelHome) {
      state.panelHome.appendChild(panel);
    }
  }

  function resizeMapSoon() {
    if (!state.map) return;
    requestAnimationFrame(() => state.map.resize());
  }

  function showCommunityPanel() {
    const layout = document.querySelector(".combined-map-layout");
    if (!layout || layout.classList.contains("is-panel-open")) {
      resizeMapSoon();
      return;
    }
    layout.classList.add("is-panel-open");
    resizeMapSoon();
  }

  function hideCommunityPanel() {
    const layout = document.querySelector(".combined-map-layout");
    if (!layout || !layout.classList.contains("is-panel-open")) {
      resizeMapSoon();
      return;
    }
    layout.classList.remove("is-panel-open");
    resizeMapSoon();
  }

  function attachExpandTab(popup) {
    const content = popup.getElement()?.querySelector(".maplibregl-popup-content");
    if (!content || content.querySelector(".panel-edge-tab--expand")) return;
    content.classList.add("has-panel-edge-tab");
    popup.getElement()?.classList.add("has-panel-edge-tab");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "panel-edge-tab panel-edge-tab--expand";
    button.setAttribute("aria-label", "Expand details to the side");
    button.innerHTML = '<span aria-hidden="true">›</span>';
    button.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      dockPanel();
    });
    content.appendChild(button);
  }

  function dockPanel() {
    state.docked = true;
    const popup = state.popup;
    state.popup = null;
    restorePanelHome();
    if (popup) popup.remove();
    showCommunityPanel();
    state.reclampPanelWidth?.();
  }

  function collapsePanelToPopup() {
    const point = state.openPoint;
    state.docked = false;
    hideCommunityPanel();
    if (point) showPointPopup(point);
  }

  function showPointPopup(point) {
    const panel = panelElement();
    const gl = window.maplibregl;
    if (!panel || !gl || !state.map || point.lat == null || point.lng == null) {
      state.docked = true;
      restorePanelHome();
      showCommunityPanel();
      return;
    }
    if (state.popup) {
      const previous = state.popup;
      state.popup = null;
      previous.remove();
    }
    rememberPanelHome(panel);
    panel.classList.add("in-popup");
    const popup = new gl.Popup({ maxWidth: "none", closeOnClick: false, offset: 16, anchor: "bottom" })
      .setLngLat([point.lng, point.lat])
      .setDOMContent(panel)
      .addTo(state.map);
    popup.on("close", () => {
      if (state.popup === popup) state.popup = null;
      if (state.docked) return;
      if (state.selectedMarker) {
        state.selectedMarker.remove();
        state.selectedMarker = null;
      }
      restorePanelHome();
    });
    state.popup = popup;
    attachExpandTab(popup);
    state.map.easeTo({ center: [point.lng, point.lat], offset: [0, 170] });
  }

  // A blue drop marks the place that is open.
  function markSelected(point) {
    if (state.selectedMarker) state.selectedMarker.remove();
    state.selectedMarker = null;
    if (!state.map || !window.maplibregl || point.lat == null || point.lng == null) return;
    const el = document.createElement("div");
    el.className = "selected-pin";
    el.innerHTML =
      '<svg width="34" height="44" viewBox="0 0 34 44" aria-hidden="true">' +
      '<path d="M17 2C9 2 3 8 3 16c0 10 14 25 14 25s14-15 14-25C31 8 25 2 17 2z" fill="#3458a5" stroke="#ffffff" stroke-width="2.5"/>' +
      '<circle cx="17" cy="16" r="5.5" fill="#ffffff"/></svg>';
    state.selectedMarker = new maplibregl.Marker({ element: el, anchor: "bottom" })
      .setLngLat([point.lng, point.lat])
      .addTo(state.map);
  }

  function openPoint(point) {
    state.openKey = point.key || "";
    state.openPoint = point;
    // 94: red dot on the place being viewed.
    if (state.map && point.lat != null && point.lng != null) {
      if (!state.selDot) {
        const el = document.createElement("div");
        el.className = "sp-sel-dot";
        state.selDot = new maplibregl.Marker({ element: el });
      }
      state.selDot.setLngLat([point.lng, point.lat]).addTo(state.map);
    }
    window.__spClearSel = () => { if (state.selDot) state.selDot.remove(); };
    markSelected(point);
    highlightCard(state.openKey, true);
    if (state.docked) {
      if (state.popup) {
        const popup = state.popup;
        state.popup = null;
        popup.remove();
      }
      restorePanelHome();
      showCommunityPanel();
    } else {
      showPointPopup(point);
    }
    loadCommunityPanel(point);
  }

  function pointByKey(key) {
    return CATEGORIES.flatMap((category) => state.points[category]).find(
      (point) => point.key === key
    );
  }

  function bindSplitter() {
    const layout = document.querySelector(".combined-map-layout");
    const splitter = document.getElementById("combined-map-splitter");
    if (!layout || !splitter) return;

    // Change this number to set the default reviews-panel width when it opens.
    // Width stays while you click other pins; a full page reload resets to this.
    const DEFAULT_PANEL_WIDTH = 300;
    const MIN_PANEL = 200;
    const MAX_PANEL = 420;

    function clampWidth(width) {
      const layoutWidth = layout.getBoundingClientRect().width;
      // Keep at least half the map visible, and never exceed the CSS max.
      const maxForLayout = Math.max(160, Math.min(MAX_PANEL, Math.floor(layoutWidth * 0.48)));
      const minForLayout = Math.min(MIN_PANEL, maxForLayout);
      return Math.round(Math.min(maxForLayout, Math.max(minForLayout, width)));
    }

    function currentWidth() {
      return Number.parseInt(
        getComputedStyle(layout).getPropertyValue("--community-panel-width"),
        10,
      ) || DEFAULT_PANEL_WIDTH;
    }

    function applyWidth(width) {
      const next = clampWidth(width);
      layout.style.setProperty("--community-panel-width", `${next}px`);
      splitter.setAttribute("aria-valuenow", String(next));
      return next;
    }

    function reclamp() {
      applyWidth(currentWidth());
    }

    // Drop any previously saved width so reloads always start at the default.
    localStorage.removeItem("combined-map-panel-width");
    applyWidth(DEFAULT_PANEL_WIDTH);
    state.reclampPanelWidth = reclamp;

    let dragging = false;

    function onPointerMove(event) {
      if (!dragging) return;
      const bounds = layout.getBoundingClientRect();
      const width = bounds.right - event.clientX - 10;
      applyWidth(width);
    }

    function stopDragging() {
      if (!dragging) return;
      dragging = false;
      layout.classList.remove("is-resizing");
      window.removeEventListener("pointermove", onPointerMove);
      window.removeEventListener("pointerup", stopDragging);
    }

    splitter.addEventListener("pointerdown", (event) => {
      if (window.matchMedia("(max-width: 900px)").matches) return;
      event.preventDefault();
      dragging = true;
      layout.classList.add("is-resizing");
      splitter.setPointerCapture?.(event.pointerId);
      window.addEventListener("pointermove", onPointerMove);
      window.addEventListener("pointerup", stopDragging);
    });

    splitter.addEventListener("keydown", (event) => {
      const current = currentWidth();
      if (event.key === "ArrowLeft") {
        event.preventDefault();
        applyWidth(current + 16);
      } else if (event.key === "ArrowRight") {
        event.preventDefault();
        applyWidth(current - 16);
      }
    });

    window.addEventListener("resize", () => {
      reclamp();
      if (state.map) state.map.resize();
    });
  }

  function bindPanelCollapse() {
    document.getElementById("community-panel-collapse")?.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      collapsePanelToPopup();
    });
  }

  function bindCards() {
    document.querySelectorAll(".result[data-key]").forEach((card) => {
      card.addEventListener("click", (event) => {
        if (event.target.closest("a")) return;
        const point = pointByKey(card.dataset.key);
        if (!point) return;
        if (state.map && point.lat != null && point.lng != null) {
          state.map.flyTo({ center: [point.lng, point.lat], zoom: Math.max(state.map.getZoom(), 15) });
        }
        openPoint(point);
      });
    });
  }

  function addUserMarker() {
    const userPos = readJson("user-location");
    if (!userPos || !state.map) return;
    const dot = document.createElement("div");
    dot.className = "user-location-dot";
    dot.title = "You are here";
    new maplibregl.Marker({ element: dot }).setLngLat([userPos.lng, userPos.lat]).addTo(state.map);
  }

  function initMap() {
    const mapElement = document.getElementById("combined-map");
    const points = readJson("combined-map-data") || [];
    if (!mapElement) return;
    if (!window.maplibregl) {
      setStatus("The map library could not be loaded. Check your internet connection and refresh.");
      return;
    }

    points.forEach((point) => {
      const category = point.category;
      if (state.points[category]) state.points[category].push(point);
    });
    readJson("result-points")?.forEach((point) => {
      if (!pointByKey(point.key) && state.points[point.category]) {
        state.points[point.category].push(point);
      }
    });
    bindCards();
    bindSplitter();
    bindPanelCollapse();

    const opening = visiblePoints();
    const userPos = readJson("user-location");
    if (userPos) opening.push(userPos);
    const mapOptions = {
      container: mapElement,
      style: "https://tiles.openfreemap.org/styles/" + ((window.__theme && window.__theme() === "dark") ? "dark" : "positron"),
      maxZoom: 18,
      attributionControl: false,
      customAttribution:
        '&copy; <a href="https://openfreemap.org/">OpenFreeMap</a> contributors &middot; ' +
        '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    };
    if (opening.length) {
      const bounds = new maplibregl.LngLatBounds();
      opening.forEach((point) => bounds.extend([point.lng, point.lat]));
      mapOptions.bounds = bounds;
      mapOptions.fitBoundsOptions = { padding: 48, maxZoom: 13 };
    } else {
      mapOptions.center = [-73.95, 40.72];
      mapOptions.zoom = 10;
    }

    // Preserve the camera on reload or pagination within the same search.
    const filters = new URLSearchParams(location.search);
    filters.delete("page");
    filters.sort();
    const filterQuery = filters.toString();
    try {
      const saved = JSON.parse(sessionStorage.getItem("sp-map-view") || "null");
      if (saved?.filterQuery === filterQuery && Array.isArray(saved.center)) {
        delete mapOptions.bounds;
        delete mapOptions.fitBoundsOptions;
        mapOptions.center = saved.center;
        mapOptions.zoom = saved.zoom;
      }
    } catch (e) { /* storage off: use the default view */ }
    state.map = new maplibregl.Map(mapOptions);
    // step182: theme toggle swaps the map style in place.
    window.addEventListener("sp-theme", (e) => {
      // step219: keep our sources/layers (pins, clusters, selected dot) across the swap.
      state.map.setStyle(
        "https://tiles.openfreemap.org/styles/" + (e.detail === "dark" ? "dark" : "positron"),
        {
          transformStyle: (prev, next) => {
            if (!prev) return next;
            const baseSources = new Set(Object.keys(next.sources || {}));
            const baseLayers = new Set((next.layers || []).map((l) => l.id));
            const sources = { ...next.sources };
            Object.keys(prev.sources || {}).forEach((id) => {
              if (!baseSources.has(id) && !/^openmaptiles$|^ne2_|^natural_earth/.test(id)) sources[id] = prev.sources[id];
            });
            const ours = (prev.layers || []).filter((l) => !baseLayers.has(l.id) && l.source && sources[l.source] && !baseSources.has(l.source));
            return { ...next, sources, layers: [...next.layers, ...ours] };
          },
        },
      );
    });
    state.map.on("moveend", () => {
      try {
        const ctr = state.map.getCenter();
        sessionStorage.setItem("sp-map-view", JSON.stringify({
          filterQuery,
          center: [ctr.lng, ctr.lat],
          zoom: state.map.getZoom(),
        }));
      } catch (e) { /* ignore */ }
    });
    // The list follows the map: only places inside the map view stay listed.
    const listCards = () => Array.from(document.querySelectorAll(".result[data-key]"));
    function filterListToMap() {
      const cards = listCards();
      if (!cards.length || !state.map) return;
      const view = state.map.getBounds();
      let shown = 0;
      cards.forEach((card) => {
        const point = pointByKey(card.dataset.key);
        const inside = !point || point.lat == null || point.lng == null || view.contains([point.lng, point.lat]);
        card.hidden = !inside;
        if (inside) shown += 1;
      });
      const all = shown === cards.length;
      const count = document.getElementById("sp-count");
      const inview = document.getElementById("sp-inview");
      if (count) count.hidden = !all;
      if (inview) {
        inview.hidden = all;
        inview.querySelector("b").textContent = String(shown);
      }
      let empty = document.getElementById("sp-inview-empty");
      if (!shown) {
        if (!empty) {
          empty = document.createElement("p");
          empty.id = "sp-inview-empty";
          empty.className = "sp-empty";
          empty.textContent = "No places in this part of the map. Move the map or press Show all.";
          cards[0].parentNode.insertBefore(empty, cards[0]);
        }
        empty.hidden = false;
      } else if (empty) {
        empty.hidden = true;
      }
    }
    state.map.on("moveend", filterListToMap);
    state.map.once("idle", filterListToMap);
    document.getElementById("sp-show-all")?.addEventListener("click", () => {
      const bounds = new maplibregl.LngLatBounds();
      listCards().forEach((card) => {
        const point = pointByKey(card.dataset.key);
        if (point && point.lat != null && point.lng != null) bounds.extend([point.lng, point.lat]);
      });
      if (!bounds.isEmpty()) state.map.fitBounds(bounds, { padding: 48, maxZoom: 15 });
    });
    state.map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "bottom-right");
    // 55: "my location" under the zoom buttons; uses the page's own location button.
    state.map.addControl({
      onAdd() {
        const box = document.createElement("div");
        box.className = "maplibregl-ctrl maplibregl-ctrl-group";
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "sp-map-locate";
        btn.title = "Use my location";
        btn.setAttribute("aria-label", "Use my location");
        btn.innerHTML = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="3.2" fill="currentColor"/><circle cx="12" cy="12" r="7"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3"/></svg>';
        let me = null;
        btn.addEventListener("click", () => {
          if (!navigator.geolocation) return;
          btn.classList.add("is-busy");
          navigator.geolocation.getCurrentPosition((pos) => {
            btn.classList.remove("is-busy");
            const here = [pos.coords.longitude, pos.coords.latitude];
            if (!me) {
              const dot = document.createElement("div");
              dot.className = "user-location-dot";
              me = new maplibregl.Marker({ element: dot }).setLngLat(here).addTo(state.map);
            } else {
              me.setLngLat(here);
            }
            state.map.flyTo({ center: here, zoom: Math.max(state.map.getZoom(), 15), speed: 0.9, curve: 1.4, essential: true });
          }, () => {
            btn.classList.remove("is-busy");
            btn.title = "Location is off for this site";
          }, { enableHighAccuracy: true, timeout: 10000, maximumAge: 60000 });
        });
        box.appendChild(btn);
        return box;
      },
      onRemove() {},
    }, "bottom-right");
    state.map.addControl(
      new maplibregl.AttributionControl({ compact: true }),
      "bottom-right",
    );

    state.map.on("error", (event) => {
      if (!state.map.isStyleLoaded() || event.sourceId === "openmaptiles") {
        setStatus("The map could not load. Check your internet connection and refresh.");
      }
    });

    // Far out, nearby places merge into one bubble with a count (MapLibre
    // clustering); zooming in or clicking a bubble splits them up.
    function addPinLayers() {
      if (state.map.getSource(CATEGORIES[0])) return;
      if (!DARK && state.map.getLayer("water")) {
        state.map.setPaintProperty("water", "fill-color", "#dde8f6");
      }
      CATEGORIES.forEach((category) => {
        const visibility = state.visibility[category] ? "visible" : "none";
        state.map.addSource(category, {
          type: "geojson",
          data: featureCollection(category),
          cluster: true,
          clusterRadius: 48,
          clusterMaxZoom: 14,
        });
        state.map.addLayer({
          id: `${category}-clusters`,
          type: "circle",
          source: category,
          filter: ["has", "point_count"],
          layout: { visibility },
          paint: {
            "circle-color": PIN_COLORS[category],
            "circle-opacity": 0.6,
            // Bigger bubble for more places: 2 places ~14px, 5,000+ ~56px.
            "circle-radius": [
              "interpolate", ["linear"], ["get", "point_count"],
              2, 14, 10, 18, 50, 24, 200, 31, 1000, 41, 5000, 56,
            ],
          },
        });
        state.map.addLayer({
          id: `${category}-count`,
          type: "symbol",
          source: category,
          filter: ["has", "point_count"],
          layout: {
            visibility,
            "text-field": ["get", "point_count_abbreviated"],
            "text-font": ["Noto Sans Bold"],
            "text-size": [
              "interpolate", ["linear"], ["get", "point_count"],
              2, 11, 200, 13, 1000, 15, 5000, 17,
            ],
            "text-allow-overlap": true,
          },
          paint: { "text-color": "#ffffff" },
        });
        state.map.addLayer({
          id: category,
          type: "circle",
          source: category,
          filter: ["!", ["has", "point_count"]],
          layout: { visibility },
          paint: {
            "circle-radius": ["interpolate", ["linear"], ["zoom"], 8, 5, 14, 7, 17, 9],
            "circle-color": PIN_COLORS[category],
            "circle-stroke-color": PIN_STROKE,
            "circle-stroke-width": 2,
          },
        });
        [category, `${category}-clusters`].forEach((layer) => {
          state.map.on("mouseenter", layer, () => {
            state.map.getCanvas().style.cursor = "pointer";
          });
          state.map.on("mouseleave", layer, () => {
            state.map.getCanvas().style.cursor = "";
          });
        });
        state.map.on("click", `${category}-clusters`, async (event) => {
          const feature = event.features && event.features[0];
          if (!feature) return;
          const source = state.map.getSource(category);
          try {
            const zoom = await source.getClusterExpansionZoom(feature.properties.cluster_id);
            state.map.easeTo({ center: feature.geometry.coordinates, zoom });
          } catch (error) {
            state.map.easeTo({ center: feature.geometry.coordinates, zoom: state.map.getZoom() + 2 });
          }
        });
      });

      if (!state.clickBound) state.clickBound = true, state.map.on("click", (event) => {
        const layers = visibleLayerIds();
        if (!layers.length) return;
        const feature = state.map.queryRenderedFeatures(event.point, { layers })[0];
        if (!feature) return;
        openPoint(pointFromFeature(feature));
      });

      setStatus(`${visiblePoints().length} places on the map`);
    }

    state.map.on("style.load", () => {
      state.map.resize();
      addPinLayers();
    });
    if (state.map.isStyleLoaded()) addPinLayers();
    addUserMarker();
  }

  // Sidebar: hide filters that don't apply, and "Use my location".
  function bindFilterForm() {
    const form = document.getElementById("filter-form");
    if (!form) return;

    function sync() {
      const types = Array.from(form.querySelectorAll('input[name="types"]'));
      const checked = types.filter((input) => input.checked).map((input) => input.value);
      form.querySelectorAll("[data-for-type]").forEach((section) => {
        const show = !checked.length || checked.includes(section.dataset.forType);
        section.hidden = !show;
        section.disabled = !show;
      });
      const google = form.querySelector('input[name="source"][value="google"]');
      const googleFilters = document.getElementById("google-filters");
      if (googleFilters && google) {
        googleFilters.hidden = !google.checked;
        googleFilters.disabled = !google.checked;
      }
    }
    form.addEventListener("change", sync);
    sync();

    const status = document.getElementById("loc-status");
    document.getElementById("use-location")?.addEventListener("click", () => {
      if (!navigator.geolocation) {
        status.textContent = "Your browser does not support location.";
        return;
      }
      status.textContent = "Getting your location...";
      navigator.geolocation.getCurrentPosition(
        (pos) => {
          form.elements.lat.value = pos.coords.latitude;
          form.elements.lng.value = pos.coords.longitude;
          // GPS replaces a typed place, so the chip reads "Near me".
          if (form.elements.zip) form.elements.zip.value = "";
          form.submit();
        },
        () => {
          status.textContent = "Could not get your location. Allow location access in the browser and try again.";
        }
      );
    });
    document.getElementById("clear-location")?.addEventListener("click", (event) => {
      form.elements.lat.value = "";
      form.elements.lng.value = "";
      form.elements.distance.value = "";
      // ZIP-derived “from here” needs the ZIP cleared too, or it comes back.
      if (event.currentTarget.dataset.clearZip && form.elements.zip) {
        form.elements.zip.value = "";
      }
      form.submit();
    });
  }

  bindFilterForm();
  initMap();
})();
