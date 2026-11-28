/* Live cover-wall client.
 *
 * Guarantees implemented here, mirroring the delivery contract:
 *
 * 1. A booth whose image is still the wanted one keeps showing it; images are
 *    never reloaded merely because an unrelated booth changed.
 * 2. Loaded covers that are still needed are reused as-is (the same <img> is
 *    reparented when a cover moves between booths).
 * 3. At most one not-yet-mounted image exists at any moment: image requests
 *    are serialised through a single in-flight slot, and a late image whose
 *    booth no longer wants it is retained only as the sole preload.
 * 4. A late/old image can never re-mount a cover that has been withdrawn:
 *    every load completion is checked against the *current* plan and the
 *    monotonic generation before touching the DOM.
 * 5. One subject is never shown twice: mounted images always reflect a single
 *    server plan (whose matching already enforces uniqueness), and all DOM
 *    changes for a plan happen in one synchronous reconciliation.
 */
(function () {
  "use strict";

  var config = window.WALL_DISPLAY || {};
  var grid = document.getElementById("wall-grid");
  var genLabel = document.getElementById("wall-generation");
  var POLL_MS = Number(config.pollMs) || 2000;

  var currentGen = 0;
  var wanted = new Map();          // booth -> {coverId, subjectId, url, name}
  var wantedCoverToBooth = new Map();
  var displayed = new Map();       // booth -> coverId currently mounted
  var images = new Map();          // coverId -> HTMLImageElement (loaded)
  var inflight = null;             // {coverId, url, gen, img}
  var loadQueue = [];              // booths waiting for an image, in order
  var slotEls = new Map();         // booth -> section element

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) { node.className = className; }
    if (text != null) { node.textContent = text; }
    return node;
  }

  function renderWaiting(slot, booth) {
    var canvas = slot.querySelector(".slot-canvas");
    canvas.innerHTML = "";
    canvas.appendChild(el("div", "slot-empty", "暂空 · 正在等图"));
    displayed.delete(booth);
  }

  function mountImage(booth, cover) {
    var slot = slotEls.get(booth);
    var img = images.get(cover.coverId);
    if (!img || !slot) { return false; }
    var canvas = slot.querySelector(".slot-canvas");
    canvas.innerHTML = "";
    img.classList.add("slot-image");
    img.setAttribute("data-cover-id", String(cover.coverId));
    img.alt = (cover.name || "主角") + " 的封面";
    canvas.appendChild(img);
    canvas.appendChild(el("div", "slot-name", cover.name || ("封面 #" + cover.coverId)));
    displayed.set(booth, cover.coverId);
    return true;
  }

  function dropImage(coverId) {
    var img = images.get(coverId);
    if (img && img.parentNode) { img.parentNode.removeChild(img); }
    images.delete(coverId);
  }

  function unmountedCoverCount() {
    var count = 0;
    images.forEach(function (img, coverId) {
      if (!img.parentNode) { count += 1; }
    });
    return count;
  }

  function pumpLoader() {
    if (inflight) { return; }
    while (loadQueue.length) {
      var booth = loadQueue.shift();
      var cover = wanted.get(booth);
      if (!cover) { continue; }                       // booth emptied meanwhile
      if (displayed.get(booth) === cover.coverId) { continue; }
      if (images.has(cover.coverId)) {
        mountImage(booth, cover);                     // became available meanwhile
        continue;
      }
      if (inflight === null) {
        startLoad(cover);
        return;
      }
    }
  }

  function startLoad(cover) {
    var img = new Image();
    inflight = { coverId: cover.coverId, url: cover.url, gen: currentGen, img: img };
    img.onload = function () {
      var request = inflight;
      inflight = null;
      if (!request || request.coverId !== cover.coverId) { return; }
      handleLoaded(cover.coverId, img);
      pumpLoader();
    };
    img.onerror = function () {
      // The server renders stopped covers as 410; leave the booth waiting and
      // let the next poll reconcile the plan instead of retrying blindly.
      inflight = null;
      pumpLoader();
    };
    img.src = cover.url;
  }

  function handleLoaded(coverId, img) {
    var booth = wantedCoverToBooth.get(coverId);
    if (booth == null || !wanted.has(booth) || wanted.get(booth).coverId !== coverId) {
      // Late image: the cover left the plan while loading.  It may be kept
      // only as the single preload; otherwise it is discarded so it can
      // never resurrect a withdrawn cover.
      if (unmountedCoverCount() === 0) {
        images.set(coverId, img);
      }
      return;
    }
    images.set(coverId, img);
    var cover = wanted.get(booth);
    if (displayed.get(booth) !== coverId) {
      mountImage(booth, cover);
    }
  }

  function buildSlots(boothCount) {
    grid.innerHTML = "";
    slotEls.clear();
    for (var booth = 1; booth <= boothCount; booth++) {
      var section = el("section", "wall-slot live-slot");
      section.setAttribute("data-booth", String(booth));
      section.appendChild(el("div", "slot-label", "展位 " + booth));
      section.appendChild(el("div", "slot-canvas"));
      grid.appendChild(section);
      slotEls.set(booth, section);
    }
  }

  function reconcile(wall) {
    currentGen = wall.generation;
    wanted.clear();
    wantedCoverToBooth.clear();
    // buildSlots() clears the grid and detaches mounted <img> nodes, but the
    // nodes themselves stay in ``images`` and are re-used (re-parented) below
    // instead of being fetched a second time.
    displayed.clear();
    buildSlots(wall.booth_count);

    var wantedCoverIds = new Set();
    wall.booths.forEach(function (entry) {
      if (entry.cover_id != null) {
        var cover = {
          coverId: entry.cover_id,
          subjectId: entry.subject_id,
          url: entry.image_url,
          name: entry.subject_name
        };
        wanted.set(entry.booth, cover);
        wantedCoverToBooth.set(cover.coverId, entry.booth);
        wantedCoverIds.add(cover.coverId);
      }
    });

    // Withdrawn / no-longer-candidate covers come down immediately, including
    // any image still buffered for them.
    Array.from(images.keys()).forEach(function (coverId) {
      if (!wantedCoverIds.has(coverId)) { dropImage(coverId); }
    });

    loadQueue = [];
    // One synchronous pass over one plan: no intermediate state is painted,
    // so the same subject can never appear twice during a reshuffle.
    wall.booths.forEach(function (entry) {
      var slot = slotEls.get(entry.booth);
      var cover = wanted.get(entry.booth);
      if (!cover) {
        renderWaiting(slot, entry.booth);
        return;
      }
      if (images.has(cover.coverId)) {
        mountImage(entry.booth, cover);       // reuse / reparent, no reload
      } else {
        renderWaiting(slot, entry.booth);
        loadQueue.push(entry.booth);
      }
    });

    // Enforce the "at most one buffered not-yet-mounted image" cap explicitly.
    var spare = [];
    images.forEach(function (img, coverId) {
      if (!img.parentNode) { spare.push(coverId); }
    });
    spare.slice(1).forEach(dropImage);

    // Keep an in-flight load aligned with the new queue: if it is still
    // wanted it gets served first; otherwise the completion is discarded (or
    // retained as the single preload) by handleLoaded().
    if (inflight && wantedCoverIds.has(inflight.coverId)) {
      var targetBooth = wantedCoverToBooth.get(inflight.coverId);
      if (targetBooth != null &&
          displayed.get(targetBooth) !== inflight.coverId) {
        loadQueue = [targetBooth].concat(
          loadQueue.filter(function (b) { return b !== targetBooth; })
        );
      }
    }
    pumpLoader();

    genLabel.setAttribute("data-generation", String(wall.generation));
    genLabel.textContent =
      "排法代次 " + wall.generation + " · 候选 " + wall.candidate_count + " 张";
  }

  function applyState(wall) {
    if (!wall || !wall.configured) { return; }
    if (wall.generation < currentGen) { return; }   // stale poll, never roll back
    if (wall.generation === currentGen && currentGen !== 0) { return; }
    reconcile(wall);
  }

  function poll() {
    fetch(config.stateUrl, { headers: { Accept: "application/json" } })
      .then(function (resp) {
        if (!resp.ok) { throw new Error("state " + resp.status); }
        return resp.json();
      })
      .then(function (data) { applyState(data.wall); })
      .catch(function () { /* keep the current wall on transient errors */ });
  }

  // First paint comes from the embedded state; polling only applies newer gens.
  currentGen = (config.initial && config.initial.generation) || 0;
  if (config.initial) { reconcile(config.initial); }
  setInterval(poll, POLL_MS);
})();
