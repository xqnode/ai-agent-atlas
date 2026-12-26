/* AI Agent 应用开发体系大全 (ai-agent-atlas) · 零外部依赖前端增强 */
(function () {
  "use strict";

  var root = document.documentElement;
  var basePath = (root.getAttribute("data-base-path") || "").replace(/\/+$/, "");

  /* 1. Theme Toggle (SVG icons controlled via CSS [data-theme]) */
  var themeBtn = document.getElementById("atlas-theme-toggle");
  function syncThemeA11y() {
    if (!themeBtn) return;
    var dark = root.getAttribute("data-theme") === "dark";
    themeBtn.setAttribute("aria-label", dark ? "切换到浅色主题" : "切换到深色主题");
    themeBtn.setAttribute("title", dark ? "切换到浅色主题" : "切换到深色主题");
    themeBtn.setAttribute("aria-pressed", dark ? "true" : "false");
  }
  syncThemeA11y();
  if (themeBtn) {
    themeBtn.addEventListener("click", function () {
      var next = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
      root.classList.add("theme-switching");
      root.setAttribute("data-theme", next);
      void root.offsetHeight;
      root.classList.remove("theme-switching");
      try {
        localStorage.setItem("atlas-theme", next);
      } catch (e) {}
      syncThemeA11y();
    });
  }

  /* 2. Sidebar Drawer (Mobile) & Collapse (Desktop) */
  var menuBtn = document.getElementById("atlas-menu-toggle");
  var sidebarEl = document.querySelector(".atlas-sidebar");
  var backdrop = document.getElementById("atlas-sidebar-backdrop");
  var isMobileViewport = function () {
    return window.innerWidth <= 1024;
  };
  function syncSidebarA11y() {
    var visible = isMobileViewport()
      ? document.body.classList.contains("sidebar-open")
      : !document.body.classList.contains("sidebar-collapsed");
    if (menuBtn) menuBtn.setAttribute("aria-expanded", visible ? "true" : "false");
    if (sidebarEl) {
      sidebarEl.inert = !visible;
      sidebarEl.setAttribute("aria-hidden", visible ? "false" : "true");
    }
  }
  function closeMobileDrawer() {
    document.body.classList.remove("sidebar-open");
    syncSidebarA11y();
  }
  syncSidebarA11y();
  if (menuBtn) {
    menuBtn.addEventListener("click", function () {
      if (isMobileViewport()) {
        document.body.classList.toggle("sidebar-open");
      } else {
        document.body.classList.toggle("sidebar-collapsed");
      }
      syncSidebarA11y();
    });
  }
  if (backdrop) {
    backdrop.addEventListener("click", closeMobileDrawer);
  }
  window.addEventListener("resize", function () {
    if (!isMobileViewport()) {
      document.body.classList.remove("sidebar-open");
    }
    syncSidebarA11y();
  });

  /* 3. Code Copy Buttons (preserves inline SVG icons) */
  document.querySelectorAll(".code-copy").forEach(function (btn) {
    var timer = null;
    btn.addEventListener("click", function () {
      var block = btn.closest(".code-block");
      var codeEl = block && block.querySelector("pre code");
      if (!codeEl) return;
      var text = codeEl.innerText || codeEl.textContent || "";
      var labelEl = btn.querySelector(".code-copy-text");
      function onCopied() {
        if (timer) clearTimeout(timer);
        if (labelEl) labelEl.textContent = "已复制";
        btn.classList.add("copied");
        timer = setTimeout(function () {
          if (labelEl) labelEl.textContent = "复制";
          btn.classList.remove("copied");
        }, 1600);
      }
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(onCopied).catch(function () {
          fallbackCopy(text, onCopied);
        });
      } else {
        fallbackCopy(text, onCopied);
      }
    });
  });

  function fallbackCopy(text, done) {
    var ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand("copy");
      done();
    } catch (e) {}
    document.body.removeChild(ta);
  }

  /* 4. Offline Chinese Full-Text Search Modal */
  var searchModal = document.getElementById("atlas-search-modal");
  var searchInput = document.getElementById("atlas-search-input");
  var searchResults = document.getElementById("atlas-search-results");
  var searchClose = document.getElementById("atlas-search-close");
  var searchIndex = null;
  var searchLoading = false;
  var activeResultIdx = -1;
  var prevSearchFocus = null;

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function loadSearchIndex(cb) {
    if (searchIndex) {
      cb(searchIndex);
      return;
    }
    if (searchLoading) return;
    searchLoading = true;
    fetch(basePath + "/search-index.json")
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (data) {
        searchIndex = Array.isArray(data) ? data : [];
        searchLoading = false;
        cb(searchIndex);
      })
      .catch(function () {
        searchLoading = false;
        if (searchResults) {
          searchResults.innerHTML = '<div class="atlas-search-empty">搜索索引加载失败，请稍后重试。</div>';
        }
      });
  }

  function openSearch() {
    if (!searchModal) return;
    prevSearchFocus = document.activeElement;
    closeMobileDrawer();
    searchModal.classList.add("open");
    searchModal.setAttribute("aria-hidden", "false");
    if (searchInput) {
      searchInput.focus();
      searchInput.select();
    }
    loadSearchIndex(function () {
      renderSearch(searchInput ? searchInput.value : "");
    });
  }

  function closeSearch() {
    if (!searchModal) return;
    searchModal.classList.remove("open");
    searchModal.setAttribute("aria-hidden", "true");
    activeResultIdx = -1;
    if (prevSearchFocus && typeof prevSearchFocus.focus === "function") {
      try { prevSearchFocus.focus(); } catch (e) {}
    }
    prevSearchFocus = null;
  }

  function highlightText(text, terms) {
    var src = String(text || "");
    var unique = [];
    var seen = Object.create(null);
    terms.forEach(function (t) {
      var low = (t || "").toLowerCase();
      if (low && !seen[low]) {
        seen[low] = true;
        unique.push(t);
      }
    });
    if (unique.length === 0) return escapeHtml(src);
    unique.sort(function (a, b) {
      return b.length - a.length;
    });
    var pattern = new RegExp(
      unique
        .map(function (t) {
          return t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
        })
        .join("|"),
      "gi"
    );
    var out = "";
    var lastIdx = 0;
    var m;
    while ((m = pattern.exec(src)) !== null) {
      if (m.index > lastIdx) {
        out += escapeHtml(src.slice(lastIdx, m.index));
      }
      out += "<mark>" + escapeHtml(m[0]) + "</mark>";
      lastIdx = m.index + m[0].length;
      if (m[0].length === 0) {
        pattern.lastIndex += 1;
      }
    }
    if (lastIdx < src.length) {
      out += escapeHtml(src.slice(lastIdx));
    }
    return out;
  }

  function buildSnippet(content, terms) {
    var lower = content.toLowerCase();
    var pos = -1;
    for (var i = 0; i < terms.length; i++) {
      var idx = lower.indexOf(terms[i]);
      if (idx !== -1 && (pos === -1 || idx < pos)) pos = idx;
    }
    var start = Math.max(0, pos === -1 ? 0 : pos - 34);
    var slice = content.slice(start, start + 128);
    if (start > 0) slice = "…" + slice;
    if (start + 128 < content.length) slice = slice + "…";
    return highlightText(slice, terms);
  }

  function renderSearch(rawQuery) {
    if (!searchResults) return;
    if (!searchIndex) {
      searchResults.innerHTML = '<div class="atlas-search-empty">正在加载全站检索索引…</div>';
      return;
    }
    var query = (rawQuery || "").trim().toLowerCase();
    if (!query) {
      searchResults.innerHTML =
        '<div class="atlas-search-empty">输入关键词搜索全书章节、14 套图鉴、12 段防坑代码与高频面试题（如：KV Cache、RAG 越权、幂等、SSE）</div>';
      activeResultIdx = -1;
      return;
    }
    var terms = query.split(/\s+/).filter(Boolean);
    var scored = [];
    for (var i = 0; i < searchIndex.length; i++) {
      var doc = searchIndex[i];
      var titleL = (doc.title || "").toLowerCase();
      var sectionL = (doc.section || "").toLowerCase();
      var headingsL = (doc.headings || "").toLowerCase();
      var bodyL = (doc.content || "").toLowerCase();
      var score = 0;
      var allMatched = true;
      for (var t = 0; t < terms.length; t++) {
        var term = terms[t];
        var hit = false;
        if (titleL.indexOf(term) !== -1) {
          score += 12;
          hit = true;
        }
        if (headingsL.indexOf(term) !== -1) {
          score += 6;
          hit = true;
        }
        if (sectionL.indexOf(term) !== -1) {
          score += 3;
          hit = true;
        }
        if (bodyL.indexOf(term) !== -1) {
          score += 2;
          hit = true;
        }
        if (!hit) {
          allMatched = false;
          break;
        }
      }
      if (allMatched && score > 0) {
        scored.push({ doc: doc, score: score });
      }
    }
    scored.sort(function (a, b) {
      return b.score - a.score;
    });
    if (scored.length === 0) {
      searchResults.innerHTML = '<div class="atlas-search-empty">未找到匹配内容，请尝试更短或换一个关键词。</div>';
      activeResultIdx = -1;
      return;
    }
    var html = scored
      .slice(0, 16)
      .map(function (entry, idx) {
        var d = entry.doc;
        return (
          '<a class="atlas-search-item' +
          (idx === 0 ? " selected" : "") +
          '" href="' +
          escapeHtml(d.url) +
          '">' +
          '<div class="atlas-search-item-meta">' +
          escapeHtml(d.section || "全书目录") +
          "</div>" +
          '<div class="atlas-search-item-title">' +
          highlightText(d.title, terms) +
          "</div>" +
          '<div class="atlas-search-item-snippet">' +
          buildSnippet(d.content || d.description || "", terms) +
          "</div>" +
          "</a>"
        );
      })
      .join("");
    searchResults.innerHTML = html;
    activeResultIdx = 0;
  }

  document.querySelectorAll("[data-open-search]").forEach(function (el) {
    el.addEventListener("click", openSearch);
  });
  if (searchClose) searchClose.addEventListener("click", closeSearch);
  if (searchModal) {
    searchModal.addEventListener("click", function (ev) {
      if (ev.target === searchModal) closeSearch();
    });
  }
  if (searchInput) {
    searchInput.addEventListener("input", function () {
      renderSearch(searchInput.value);
    });
  }

  /* 5. Image Lightbox for Galleries & Architecture Diagrams */
  var lightbox = document.getElementById("atlas-lightbox");
  var lbImg = document.getElementById("atlas-lightbox-img");
  var lbViewport = document.getElementById("atlas-lightbox-viewport");
  var lbStage = document.getElementById("atlas-lightbox-stage");
  var lbCaption = document.getElementById("atlas-lightbox-caption");
  var lbCounter = document.getElementById("atlas-lightbox-counter");
  var lbZoom = document.getElementById("atlas-lightbox-zoom");
  var lbPrev = document.getElementById("atlas-lightbox-prev");
  var lbNext = document.getElementById("atlas-lightbox-next");
  var lbClose = document.getElementById("atlas-lightbox-close");
  var zoomImages = Array.prototype.slice.call(
    document.querySelectorAll('.atlas-article img[data-zoomable="true"]')
  );
  var lbIndex = -1;
  var lbZoomed = false;
  var prevLightboxFocus = null;

  function padIndex(n, total) {
    var width = total >= 10 ? 2 : 1;
    var s = String(n);
    while (s.length < width) s = "0" + s;
    return s;
  }

  function setLightboxZoom(nextZoom) {
    lbZoomed = Boolean(nextZoom);
    if (lightbox) lightbox.classList.toggle("is-zoomed", lbZoomed);
    if (lbViewport) {
      lbViewport.scrollTop = 0;
      lbViewport.scrollLeft = 0;
    }
    if (lbZoom) {
      var span = lbZoom.querySelector("span");
      if (span) span.textContent = lbZoomed ? "适应" : "放大";
      lbZoom.setAttribute("aria-pressed", lbZoomed ? "true" : "false");
    }
  }

  function showLightbox(idx) {
    if (!lightbox || !lbImg || idx < 0 || idx >= zoomImages.length) return;
    if (!lightbox.classList.contains("open")) {
      prevLightboxFocus = document.activeElement;
    }
    lbIndex = idx;
    setLightboxZoom(false);
    var target = zoomImages[lbIndex];
    lbImg.src = target.getAttribute("src") || "";
    lbImg.alt = target.getAttribute("alt") || "";
    if (lbCaption) lbCaption.textContent = target.getAttribute("alt") || "架构图鉴预览";
    if (lbCounter) {
      lbCounter.textContent =
        padIndex(lbIndex + 1, zoomImages.length) + " / " + padIndex(zoomImages.length, zoomImages.length);
    }
    if (lbPrev) {
      lbPrev.disabled = lbIndex <= 0;
      lbPrev.style.display = zoomImages.length <= 1 ? "none" : "";
    }
    if (lbNext) {
      lbNext.disabled = lbIndex >= zoomImages.length - 1;
      lbNext.style.display = zoomImages.length <= 1 ? "none" : "";
    }
    lightbox.classList.add("open");
    lightbox.setAttribute("aria-hidden", "false");
    document.body.style.overflow = "hidden";
    if (lbClose) lbClose.focus();
  }

  function closeLightbox() {
    if (!lightbox) return;
    lightbox.classList.remove("open", "is-zoomed");
    lightbox.setAttribute("aria-hidden", "true");
    document.body.style.overflow = "";
    if (lbImg) lbImg.removeAttribute("src");
    lbIndex = -1;
    lbZoomed = false;
    if (prevLightboxFocus && typeof prevLightboxFocus.focus === "function") {
      try { prevLightboxFocus.focus(); } catch (e) {}
    }
    prevLightboxFocus = null;
  }

  zoomImages.forEach(function (img, idx) {
    img.setAttribute("tabindex", "0");
    img.setAttribute("role", "button");
    img.setAttribute("aria-label", (img.getAttribute("alt") || "架构图鉴") + "（点击或按回车放大查看）");
    img.addEventListener("click", function () {
      showLightbox(idx);
    });
    img.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        showLightbox(idx);
      }
    });
  });
  if (lbImg) {
    lbImg.addEventListener("click", function (ev) {
      ev.stopPropagation();
      setLightboxZoom(!lbZoomed);
    });
  }
  if (lbZoom) {
    lbZoom.addEventListener("click", function () {
      setLightboxZoom(!lbZoomed);
    });
  }
  if (lbPrev) lbPrev.addEventListener("click", function () { showLightbox(lbIndex - 1); });
  if (lbNext) lbNext.addEventListener("click", function () { showLightbox(lbIndex + 1); });
  if (lbClose) lbClose.addEventListener("click", closeLightbox);
  if (lightbox) {
    lightbox.addEventListener("click", function (ev) {
      if (ev.target === lightbox || ev.target === lbStage || ev.target === lbViewport) {
        closeLightbox();
      }
    });
  }

  function trapModalTab(container, ev) {
    var focusables = Array.prototype.slice
      .call(container.querySelectorAll('input, button, a[href], [tabindex]:not([tabindex="-1"])'))
      .filter(function (el) {
        return !el.disabled && el.offsetParent !== null;
      });
    if (focusables.length === 0) return;
    var first = focusables[0];
    var last = focusables[focusables.length - 1];
    if (ev.shiftKey && document.activeElement === first) {
      ev.preventDefault();
      last.focus();
    } else if (!ev.shiftKey && document.activeElement === last) {
      ev.preventDefault();
      first.focus();
    }
  }

  /* 6. Global Keyboard Shortcuts */
  document.addEventListener("keydown", function (ev) {
    if (lightbox && lightbox.classList.contains("open")) {
      if (ev.key === "Escape") {
        ev.preventDefault();
        closeLightbox();
      } else if (ev.key === "Tab") {
        trapModalTab(lightbox, ev);
      } else if (ev.key === "ArrowLeft" && lbIndex > 0) {
        showLightbox(lbIndex - 1);
      } else if (ev.key === "ArrowRight" && lbIndex < zoomImages.length - 1) {
        showLightbox(lbIndex + 1);
      }
      return;
    }

    if (searchModal && searchModal.classList.contains("open")) {
      if (ev.isComposing || ev.keyCode === 229) return;
      var items = searchResults ? searchResults.querySelectorAll(".atlas-search-item") : [];
      if (ev.key === "Escape") {
        ev.preventDefault();
        closeSearch();
      } else if (ev.key === "Tab") {
        trapModalTab(searchModal, ev);
      } else if (document.activeElement === searchInput) {
        if (ev.key === "ArrowDown" && items.length) {
          ev.preventDefault();
          activeResultIdx = (activeResultIdx + 1) % items.length;
          updateSelectedResult(items);
        } else if (ev.key === "ArrowUp" && items.length) {
          ev.preventDefault();
          activeResultIdx = (activeResultIdx - 1 + items.length) % items.length;
          updateSelectedResult(items);
        } else if (ev.key === "Enter" && items.length && activeResultIdx >= 0) {
          ev.preventDefault();
          items[activeResultIdx].click();
        }
      }
      return;
    }

    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "k") {
      ev.preventDefault();
      openSearch();
      return;
    }

    var tag = ev.target && ev.target.tagName ? ev.target.tagName.toLowerCase() : "";
    if (ev.key === "/" && tag !== "input" && tag !== "textarea" && !ev.ctrlKey && !ev.metaKey) {
      ev.preventDefault();
      openSearch();
    } else if (ev.key === "Escape") {
      closeMobileDrawer();
    }
  });

  function updateSelectedResult(items) {
    items.forEach(function (el, idx) {
      el.classList.toggle("selected", idx === activeResultIdx);
      if (idx === activeResultIdx) {
        el.scrollIntoView({ block: "nearest" });
      }
    });
  }

  /* 7. Right-Side TOC Scrollspy & Reading Progress Hairline */
  var progressBar = document.getElementById("atlas-progress");
  var tocNav = document.querySelector(".atlas-toc");
  var tocLinks = Array.prototype.slice.call(document.querySelectorAll(".atlas-toc-list a"));
  var headings = tocLinks
    .map(function (a) {
      var id = (a.getAttribute("href") || "").replace(/^#/, "");
      return id ? { link: a, el: document.getElementById(decodeURIComponent(id)) } : null;
    })
    .filter(function (pair) {
      return pair && pair.el;
    });

  var lastActiveToc = null;
  var scrollTicking = false;

  function syncScrollUI() {
    scrollTicking = false;
    if (progressBar) {
      var docHeight = document.documentElement.scrollHeight - window.innerHeight;
      var ratio = docHeight > 0 ? Math.min(1, Math.max(0, window.scrollY / docHeight)) : 0;
      progressBar.style.transform = "scaleX(" + ratio.toFixed(4) + ")";
    }
    if (headings.length > 0) {
      var threshold = 104;
      var current = headings[0];
      for (var i = 0; i < headings.length; i++) {
        var top = headings[i].el.getBoundingClientRect().top;
        if (top <= threshold) {
          current = headings[i];
        } else {
          break;
        }
      }
      if (window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 24) {
        current = headings[headings.length - 1];
      }
      if (current !== lastActiveToc) {
        headings.forEach(function (h) {
          h.link.classList.toggle("active", h === current);
        });
        lastActiveToc = current;
        if (tocNav && current && current.link) {
          var navRect = tocNav.getBoundingClientRect();
          var linkRect = current.link.getBoundingClientRect();
          if (linkRect.top < navRect.top + 36 || linkRect.bottom > navRect.bottom - 36) {
            tocNav.scrollTo({
              top: current.link.offsetTop - tocNav.clientHeight * 0.35,
              behavior: "auto",
            });
          }
        }
      }
    }
  }

  if (progressBar || headings.length > 0) {
    window.addEventListener(
      "scroll",
      function () {
        if (!scrollTicking) {
          scrollTicking = true;
          window.requestAnimationFrame(syncScrollUI);
        }
      },
      { passive: true }
    );
    window.addEventListener("resize", syncScrollUI, { passive: true });
    syncScrollUI();
  }
})();
