/* Editor-side logic for the cover-wall administration page.
 *
 * All persistent state lives on the server; this script only posts the
 * editor's choices and re-renders the plan preview from the state endpoint.
 */
(function () {
  "use strict";

  var cfg = window.WALL_ADMIN_STATE || {};
  var notice = document.getElementById("wall-notice");
  var boothInput = document.getElementById("booth-count");
  var saveConfigBtn = document.getElementById("save-config");
  var planPreview = document.getElementById("plan-preview");

  function setNotice(text, kind) {
    notice.textContent = text || "";
    notice.className = "status-notice" + (kind ? " " + kind : "");
  }

  function postJson(url, body) {
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {})
    }).then(function (resp) {
      return resp.json().then(function (data) {
        if (!resp.ok || data.ok === false) {
          throw new Error(data.error || ("请求失败（" + resp.status + "）"));
        }
        return data;
      });
    });
  }

  function renderPlan(wall) {
    planPreview.setAttribute("data-generation", String(wall.generation));
    planPreview.innerHTML = "";
    wall.booths.forEach(function (booth) {
      var slot = document.createElement("div");
      slot.className = "wall-slot";
      slot.setAttribute("data-booth", String(booth.booth));
      var label = document.createElement("div");
      label.className = "slot-label";
      label.textContent = "展位 " + booth.booth;
      slot.appendChild(label);
      if (booth.cover_id) {
        var img = document.createElement("img");
        img.src = booth.image_url;
        img.alt = (booth.subject_name || "主角") + " 的封面";
        slot.appendChild(img);
        var name = document.createElement("div");
        name.className = "slot-name";
        name.textContent = booth.subject_name || ("封面 #" + booth.cover_id);
        slot.appendChild(name);
      } else {
        var empty = document.createElement("div");
        empty.className = "slot-empty";
        empty.textContent = "暂空 · 正在等图";
        slot.appendChild(empty);
      }
      planPreview.appendChild(slot);
    });
  }

  function syncCheckboxes(wall) {
    var byLink = {};
    (wall.stored_covers || []).forEach(function (row) {
      byLink[row.link_id] = row;
    });
    document.querySelectorAll(".booth-checks").forEach(function (group) {
      var linkId = Number(group.getAttribute("data-link-id"));
      var stored = byLink[linkId];
      group.querySelectorAll('input[type="checkbox"]').forEach(function (box) {
        box.checked = !!(stored && stored.booths.indexOf(Number(box.value)) >= 0);
      });
    });
  }

  function applyState(wall) {
    cfg.boothCount = wall.booth_count || cfg.boothCount;
    if (wall.booth_count && Number(boothInput.value) !== wall.booth_count) {
      boothInput.value = String(wall.booth_count);
    }
    renderPlan(wall);
    syncCheckboxes(wall);
  }

  function rebuildBoothChecks(boothCount) {
    document.querySelectorAll(".booth-checks").forEach(function (group) {
      var checked = {};
      group.querySelectorAll('input[type="checkbox"]').forEach(function (box) {
        checked[box.value] = box.checked;
      });
      group.innerHTML = "";
      for (var n = 1; n <= boothCount; n++) {
        var label = document.createElement("label");
        label.className = "booth-check";
        var input = document.createElement("input");
        input.type = "checkbox";
        input.value = String(n);
        if (checked[String(n)]) { input.checked = true; }
        label.appendChild(input);
        label.appendChild(document.createTextNode(" 展位 " + n));
        group.appendChild(label);
      }
    });
  }

  saveConfigBtn.addEventListener("click", function () {
    var count = Number(boothInput.value);
    setNotice("正在保存展位设置…");
    postJson(cfg.configUrl, { booth_count: count })
      .then(function (data) {
        rebuildBoothChecks(data.config.booth_count);
        return fetch(cfg.stateUrl).then(function (r) { return r.json(); });
      })
      .then(function (data) {
        applyState(data.wall);
        setNotice("展位设置已保存，排法已按当前候选与授权重算。", "success");
      })
      .catch(function (err) {
        setNotice(err.message, "error");
      });
  });

  document.querySelectorAll(".save-cover").forEach(function (button) {
    button.addEventListener("click", function () {
      var row = button.closest(".cover-row");
      var linkId = Number(row.getAttribute("data-link-id"));
      var booths = [];
      row.querySelectorAll(".booth-checks input:checked").forEach(function (box) {
        booths.push(Number(box.value));
      });
      setNotice("正在保存封面授权…");
      postJson(cfg.coversUrl, { link_id: linkId, booths: booths })
        .then(function (data) {
          applyState(data.wall);
          setNotice("已保存；现场展墙下次轮询即自动换位。", "success");
        })
        .catch(function (err) {
          setNotice(err.message, "error");
        });
    });
  });

  document.querySelectorAll(".remove-cover").forEach(function (button) {
    button.addEventListener("click", function () {
      var row = button.closest(".cover-row");
      var linkId = Number(row.getAttribute("data-link-id"));
      setNotice("正在撤下封面…");
      postJson(cfg.removeUrlTemplate + linkId + "/remove", {})
        .then(function (data) {
          applyState(data.wall);
          setNotice("封面已从展墙候选中撤下。", "success");
        })
        .catch(function (err) {
          setNotice(err.message, "error");
        });
    });
  });

  if (cfg.initial) {
    applyState(cfg.initial);
  }
})();
