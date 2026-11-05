"""
title: Inline Visualizer
author: inline-visualizer
version: 1.2.0
required_open_webui_version: 0.10.2
description: Renders interactive HTML/SVG/chart visualizations inline in the chat, Claude-style. Pair it with the "visualize" skill, which teaches the model how to write them. Requires "iframe Sandbox Allow Same Origin" in Settings -> Interface for prompt-sending buttons, per-message state, and live theme sync.
"""

from __future__ import annotations

import asyncio
import html as html_lib
import json
import re
from typing import Literal

from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

BUILD = "1.2.0"

#: A fragment larger than this is almost certainly a runaway loop or a pasted
#: dataset; refuse it with a readable error instead of shipping megabytes into
#: every page load of the chat.
MAX_WIDGET_BYTES = 200_000
MAX_SPEC_BYTES = 1_000_000

# ---------------------------------------------------------------------------
# Design tokens
#
# Light/dark tuned to read well on Open WebUI's chat surface (white /
# gray-900). Ramps are the nine "color encodes meaning" ramps the skill
# teaches; each is fill / stroke / heading text / secondary text, so an SVG
# group can be recolored with one class and stay legible in both themes.
# ---------------------------------------------------------------------------

THEME_CSS = """
:root {
  --color-text-primary:#1F2937; --color-text-secondary:#5B6572; --color-text-tertiary:#8A94A6;
  --color-text-info:#2563EB; --color-text-success:#047857; --color-text-warning:#B45309; --color-text-danger:#B91C1C;
  --color-bg-primary:#FFFFFF; --color-bg-secondary:#F7F8FA; --color-bg-tertiary:#EEF0F4;
  --color-border-tertiary:rgba(15,23,42,.10); --color-border-secondary:rgba(15,23,42,.18); --color-border-primary:rgba(15,23,42,.30);
  --accent:#5B4BE0; --accent-fg:#FFFFFF; --accent-subtle:rgba(91,75,224,.10);
  --tooltip-bg:#1F2937; --tooltip-fg:#F9FAFB;
  --ok:#047857; --warn:#B45309; --danger:#B91C1C; --info:#2563EB;
  --ok-subtle:rgba(4,120,87,.10); --warn-subtle:rgba(180,83,9,.10); --danger-subtle:rgba(185,28,28,.10); --info-subtle:rgba(37,99,235,.10);
  --ramp-purple-fill:#EEEDFE; --ramp-purple-stroke:#534AB7; --ramp-purple-th:#3C3489; --ramp-purple-ts:#534AB7;
  --ramp-teal-fill:#E1F5EE;   --ramp-teal-stroke:#0F6E56;   --ramp-teal-th:#085041;   --ramp-teal-ts:#0F6E56;
  --ramp-coral-fill:#FAECE7;  --ramp-coral-stroke:#993C1D;  --ramp-coral-th:#712B13;  --ramp-coral-ts:#993C1D;
  --ramp-pink-fill:#FBEAF0;   --ramp-pink-stroke:#993556;   --ramp-pink-th:#72243E;   --ramp-pink-ts:#993556;
  --ramp-gray-fill:#F1EFE8;   --ramp-gray-stroke:#5F5E5A;   --ramp-gray-th:#444441;   --ramp-gray-ts:#5F5E5A;
  --ramp-blue-fill:#E6F1FB;   --ramp-blue-stroke:#185FA5;   --ramp-blue-th:#0C447C;   --ramp-blue-ts:#185FA5;
  --ramp-green-fill:#EAF3DE;  --ramp-green-stroke:#3B6D11;  --ramp-green-th:#27500A;  --ramp-green-ts:#3B6D11;
  --ramp-amber-fill:#FAEEDA;  --ramp-amber-stroke:#854F0B;  --ramp-amber-th:#633806;  --ramp-amber-ts:#854F0B;
  --ramp-red-fill:#FCEBEB;    --ramp-red-stroke:#A32D2D;    --ramp-red-th:#791F1F;    --ramp-red-ts:#A32D2D;
  --font-sans: -apple-system, BlinkMacSystemFont, 'Inter', 'Segoe UI', Roboto, Ubuntu, Cantarell, 'Noto Sans', sans-serif;
  --font-mono: ui-monospace, SFMono-Regular, 'SF Mono', Menlo, Consolas, monospace;
  --radius-md:8px; --radius-lg:12px; --radius-xl:16px;
}
:root[data-theme="dark"] {
  --color-text-primary:#E7E9EE; --color-text-secondary:#A7B0BF; --color-text-tertiary:#7B8494;
  --color-text-info:#7EB0FF; --color-text-success:#5ED3A8; --color-text-warning:#F0B429; --color-text-danger:#FF8A8A;
  --color-bg-primary:#1A1A1A; --color-bg-secondary:#242424; --color-bg-tertiary:#2E2E2E;
  --color-border-tertiary:rgba(255,255,255,.10); --color-border-secondary:rgba(255,255,255,.18); --color-border-primary:rgba(255,255,255,.30);
  --accent:#A79BFF; --accent-fg:#14131F; --accent-subtle:rgba(167,155,255,.14);
  --tooltip-bg:#E7E9EE; --tooltip-fg:#15161A;
  --ok:#5ED3A8; --warn:#F0B429; --danger:#FF8A8A; --info:#7EB0FF;
  --ok-subtle:rgba(94,211,168,.12); --warn-subtle:rgba(240,180,41,.12); --danger-subtle:rgba(255,138,138,.12); --info-subtle:rgba(126,176,255,.12);
  --ramp-purple-fill:#3C3489; --ramp-purple-stroke:#AFA9EC; --ramp-purple-th:#CECBF6; --ramp-purple-ts:#AFA9EC;
  --ramp-teal-fill:#085041;   --ramp-teal-stroke:#5DCAA5;   --ramp-teal-th:#9FE1CB;   --ramp-teal-ts:#5DCAA5;
  --ramp-coral-fill:#712B13;  --ramp-coral-stroke:#F0997B;  --ramp-coral-th:#F5C4B3;  --ramp-coral-ts:#F0997B;
  --ramp-pink-fill:#72243E;   --ramp-pink-stroke:#ED93B1;   --ramp-pink-th:#F4C0D1;   --ramp-pink-ts:#ED93B1;
  --ramp-gray-fill:#444441;   --ramp-gray-stroke:#B4B2A9;   --ramp-gray-th:#D3D1C7;   --ramp-gray-ts:#B4B2A9;
  --ramp-blue-fill:#0C447C;   --ramp-blue-stroke:#85B7EB;   --ramp-blue-th:#B5D4F4;   --ramp-blue-ts:#85B7EB;
  --ramp-green-fill:#27500A;  --ramp-green-stroke:#97C459;  --ramp-green-th:#C0DD97;  --ramp-green-ts:#97C459;
  --ramp-amber-fill:#633806;  --ramp-amber-stroke:#EF9F27;  --ramp-amber-th:#FAC775;  --ramp-amber-ts:#EF9F27;
  --ramp-red-fill:#791F1F;    --ramp-red-stroke:#F09595;    --ramp-red-th:#F7C1C1;    --ramp-red-ts:#F09595;
}
"""

BASE_CSS = """
*,*::before,*::after{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
html,body{margin:0;padding:0;background:transparent}
body{font-family:var(--font-sans);font-size:15px;line-height:1.55;color:var(--color-text-primary);
  padding:2px 2px 1px;overflow-x:hidden;font-weight:400;-webkit-font-smoothing:antialiased}
#iv-root{position:relative}
h1,h2,h3,h4,h5,h6{margin:0 0 .4em;font-weight:500;line-height:1.3;color:var(--color-text-primary)}
h1{font-size:1.375rem} h2{font-size:1.175rem} h3{font-size:1.025rem} h4,h5,h6{font-size:.9375rem}
p{margin:0 0 .7em} p:last-child{margin-bottom:0}
a{color:var(--accent);text-decoration:none} a:hover{text-decoration:underline}
small,.muted{color:var(--color-text-secondary)} .faint{color:var(--color-text-tertiary)}
code,kbd,samp,pre{font-family:var(--font-mono);font-size:.85em}
code{background:var(--color-bg-tertiary);border-radius:5px;padding:.12em .35em}
pre{background:var(--color-bg-secondary);border:1px solid var(--color-border-tertiary);border-radius:var(--radius-md);
  padding:.7em .85em;overflow:auto;margin:0 0 .7em}
pre code{background:none;padding:0}
blockquote{margin:0 0 .7em;padding:.15em 0 .15em .85em;border-left:3px solid var(--color-border-secondary);color:var(--color-text-secondary)}
hr{border:0;border-top:1px solid var(--color-border-tertiary);margin:1em 0}
kbd{background:var(--color-bg-tertiary);border:1px solid var(--color-border-secondary);border-bottom-width:2px;
  border-radius:5px;padding:.08em .35em;font-size:.78em;white-space:nowrap}
mark{background:var(--warn-subtle);color:inherit;border-radius:3px;padding:0 .15em}
ul,ol{margin:0 0 .7em;padding-left:1.25em} li{margin:.15em 0}
table{border-collapse:collapse;width:100%;margin:0 0 .8em;font-size:.9em}
th,td{text-align:left;padding:.45em .6em;border-bottom:1px solid var(--color-border-tertiary);vertical-align:top}
th{font-weight:500;color:var(--color-text-secondary);font-size:.8em;letter-spacing:.02em;text-transform:uppercase}
tbody tr:last-child td{border-bottom:0}
tbody tr:hover{background:var(--color-bg-secondary)}
th[align=right],td[align=right],.num{text-align:right;font-variant-numeric:tabular-nums}
figure{margin:0 0 .8em} figcaption{color:var(--color-text-secondary);font-size:.82em;margin-top:.45em}
img,svg,video,canvas{max-width:100%}
svg{display:block;height:auto}
details{border:1px solid var(--color-border-tertiary);border-radius:var(--radius-md);padding:.5em .75em;margin:0 0 .6em;background:var(--color-bg-secondary)}
details>summary{cursor:pointer;font-weight:500;list-style:none}
details>summary::-webkit-details-marker{display:none}
details>summary::before{content:"\\25B8";display:inline-block;width:1em;color:var(--color-text-tertiary);transition:transform .15s}
details[open]>summary::before{transform:rotate(90deg)}
details[open]>summary{margin-bottom:.5em}
button,.btn{font:inherit;font-size:.875rem;font-weight:500;color:var(--color-text-primary);background:var(--color-bg-secondary);
  border:1px solid var(--color-border-secondary);border-radius:var(--radius-md);padding:.42em .8em;cursor:pointer;
  transition:background .12s,border-color .12s,transform .06s}
button:hover,.btn:hover{background:var(--color-bg-tertiary)}
button:active,.btn:active{transform:translateY(1px)}
button.primary{background:var(--accent);border-color:transparent;color:var(--accent-fg)}
button.primary:hover{filter:brightness(1.06)}
button[disabled]{opacity:.55;cursor:not-allowed}
input,select,textarea{font:inherit;font-size:.875rem;color:var(--color-text-primary);background:var(--color-bg-primary);
  border:1px solid var(--color-border-secondary);border-radius:var(--radius-md);padding:.4em .6em;max-width:100%}
input[type=range]{padding:0;border:0;background:transparent;accent-color:var(--accent);width:100%}
input[type=checkbox],input[type=radio]{accent-color:var(--accent);width:1em;height:1em;padding:0}
select{appearance:none;-webkit-appearance:none;padding-right:1.9em;
  background-image:url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 12 12'><path d='M3 4.5l3 3 3-3' fill='none' stroke='%238A94A6' stroke-width='1.5' stroke-linecap='round' stroke-linejoin='round'/></svg>");
  background-repeat:no-repeat;background-position:right .6em center}
label{font-size:.875rem;color:var(--color-text-secondary)}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:4px}
::selection{background:var(--accent-subtle)}
/* Layout helpers */
.card{background:var(--color-bg-secondary);border:1px solid var(--color-border-tertiary);border-radius:var(--radius-lg);padding:1rem 1.15rem}
.card.plain{background:transparent}
.row{display:flex;flex-wrap:wrap;gap:.6rem;align-items:center}
.row.between{justify-content:space-between}
.col{display:flex;flex-direction:column;gap:.6rem}
.grid{display:grid;gap:.75rem;grid-template-columns:repeat(auto-fit,minmax(160px,1fr))}
.metric{font-size:1.65rem;font-weight:500;line-height:1.15;font-variant-numeric:tabular-nums;color:var(--color-text-primary)}
.metric-label{font-size:.78rem;color:var(--color-text-secondary);text-transform:uppercase;letter-spacing:.04em}
.badge{display:inline-flex;align-items:center;gap:.3em;font-size:.72rem;font-weight:500;border-radius:999px;
  padding:.16em .6em;background:var(--color-bg-tertiary);color:var(--color-text-secondary)}
.badge.ok{background:var(--ok-subtle);color:var(--ok)} .badge.warn{background:var(--warn-subtle);color:var(--warn)}
.badge.danger{background:var(--danger-subtle);color:var(--danger)} .badge.info{background:var(--info-subtle);color:var(--info)}
.stack>*+*{margin-top:.6rem}
.nowrap{white-space:nowrap}
/* SVG utility classes */
.t{fill:var(--color-text-primary);font-family:var(--font-sans);font-size:13px}
.ts{fill:var(--color-text-secondary);font-family:var(--font-sans);font-size:12px}
.th{fill:var(--color-text-primary);font-family:var(--font-sans);font-size:14px;font-weight:500}
.box{fill:var(--color-bg-secondary);stroke:var(--color-border-secondary);stroke-width:1}
.node{cursor:pointer;transition:filter .12s,opacity .12s} .node:hover{filter:brightness(1.06)}
.node:active{opacity:.9}
.arr{stroke:var(--color-text-secondary);stroke-width:1.4;fill:none;marker-end:url(#iv-arrow)}
.leader{stroke:var(--color-border-secondary);stroke-width:1;stroke-dasharray:3 3;fill:none}
.c-purple{--c-fill:var(--ramp-purple-fill);--c-stroke:var(--ramp-purple-stroke);--c-th:var(--ramp-purple-th);--c-ts:var(--ramp-purple-ts)}
.c-teal{--c-fill:var(--ramp-teal-fill);--c-stroke:var(--ramp-teal-stroke);--c-th:var(--ramp-teal-th);--c-ts:var(--ramp-teal-ts)}
.c-coral{--c-fill:var(--ramp-coral-fill);--c-stroke:var(--ramp-coral-stroke);--c-th:var(--ramp-coral-th);--c-ts:var(--ramp-coral-ts)}
.c-pink{--c-fill:var(--ramp-pink-fill);--c-stroke:var(--ramp-pink-stroke);--c-th:var(--ramp-pink-th);--c-ts:var(--ramp-pink-ts)}
.c-gray{--c-fill:var(--ramp-gray-fill);--c-stroke:var(--ramp-gray-stroke);--c-th:var(--ramp-gray-th);--c-ts:var(--ramp-gray-ts)}
.c-blue{--c-fill:var(--ramp-blue-fill);--c-stroke:var(--ramp-blue-stroke);--c-th:var(--ramp-blue-th);--c-ts:var(--ramp-blue-ts)}
.c-green{--c-fill:var(--ramp-green-fill);--c-stroke:var(--ramp-green-stroke);--c-th:var(--ramp-green-th);--c-ts:var(--ramp-green-ts)}
.c-amber{--c-fill:var(--ramp-amber-fill);--c-stroke:var(--ramp-amber-stroke);--c-th:var(--ramp-amber-th);--c-ts:var(--ramp-amber-ts)}
.c-red{--c-fill:var(--ramp-red-fill);--c-stroke:var(--ramp-red-stroke);--c-th:var(--ramp-red-th);--c-ts:var(--ramp-red-ts)}
.c-purple>.box,.c-teal>.box,.c-coral>.box,.c-pink>.box,.c-gray>.box,.c-blue>.box,.c-green>.box,.c-amber>.box,.c-red>.box,
.c-purple .box,.c-teal .box,.c-coral .box,.c-pink .box,.c-gray .box,.c-blue .box,.c-green .box,.c-amber .box,.c-red .box{fill:var(--c-fill);stroke:var(--c-stroke)}
.c-purple>.th,.c-teal>.th,.c-coral>.th,.c-pink>.th,.c-gray>.th,.c-blue>.th,.c-green>.th,.c-amber>.th,.c-red>.th,
.c-purple .th,.c-teal .th,.c-coral .th,.c-pink .th,.c-gray .th,.c-blue .th,.c-green .th,.c-amber .th,.c-red .th{fill:var(--c-th)}
.c-purple>.ts,.c-teal>.ts,.c-coral>.ts,.c-pink>.ts,.c-gray>.ts,.c-blue>.ts,.c-green>.ts,.c-amber>.ts,.c-red>.ts,
.c-purple .ts,.c-teal .ts,.c-coral .ts,.c-pink .ts,.c-gray .ts,.c-blue .ts,.c-green .ts,.c-amber .ts,.c-red .ts{fill:var(--c-ts)}
.c-purple>.t,.c-teal>.t,.c-coral>.t,.c-pink>.t,.c-gray>.t,.c-blue>.t,.c-green>.t,.c-amber>.t,.c-red>.t,
.c-purple .t,.c-teal .t,.c-coral .t,.c-pink .t,.c-gray .t,.c-blue .t,.c-green .t,.c-amber .t,.c-red .t{fill:var(--c-th)}
.c-purple>.arr,.c-teal>.arr,.c-coral>.arr,.c-pink>.arr,.c-gray>.arr,.c-blue>.arr,.c-green>.arr,.c-amber>.arr,.c-red>.arr,
.c-purple .arr,.c-teal .arr,.c-coral .arr,.c-pink .arr,.c-gray .arr,.c-blue .arr,.c-green .arr,.c-amber .arr,.c-red .arr{stroke:var(--c-stroke)}
/* Toolbar + error card live in the wrapper, not the model's markup */
.iv-bar{position:fixed;top:2px;right:2px;display:flex;gap:2px;opacity:0;transition:opacity .15s;z-index:2147483000}
.iv-bar:hover,html:hover .iv-bar{opacity:1}
.iv-bar button{padding:.2em .45em;font-size:.72rem;background:var(--color-bg-secondary);border-color:var(--color-border-tertiary)
  ;border-radius:6px;color:var(--color-text-secondary);box-shadow:0 1px 3px rgba(0,0,0,.12)}
.iv-toast{position:fixed;left:50%;bottom:10px;transform:translateX(-50%) translateY(6px);background:var(--color-text-primary);
  color:var(--color-bg-primary);font-size:.8rem;padding:.4em .8em;border-radius:999px;opacity:0;pointer-events:none;
  transition:opacity .18s,transform .18s;z-index:2147483001;max-width:90%}
.iv-toast.show{opacity:1;transform:translateX(-50%) translateY(0)}
.iv-error{border:1px solid var(--danger);background:var(--danger-subtle);border-radius:var(--radius-lg);padding:.7rem .85rem;
  color:var(--color-text-primary);font-size:.85rem;margin:2px 0}
.iv-error b{color:var(--danger)}
.iv-error pre{max-height:9em;margin:.45em 0 0;font-size:.75rem;background:transparent;border:0;padding:0;color:var(--color-text-secondary)}
.iv-error .row{margin-top:.5rem}
/* Vega injects its tooltip as HTML; theme it so it is not a white box on a dark card. */
.vg-tooltip{background:var(--tooltip-bg) !important;color:var(--tooltip-fg) !important;
  border:1px solid var(--color-border-secondary) !important;border-radius:var(--radius-md) !important;
  padding:.4em .6em !important;font-family:var(--font-sans) !important;font-size:12px !important;
  box-shadow:none !important}
.vg-tooltip th,.vg-tooltip td{color:var(--tooltip-fg) !important;border:0 !important;padding:1px 6px !important}
@media (prefers-reduced-motion: reduce){*{animation-duration:.01ms !important;transition-duration:.01ms !important}}
@media print{.iv-bar,.iv-toast{display:none}}
"""

# ---------------------------------------------------------------------------
# Runtime: bridges, theme, height reporting, error surface.
# Kept dependency-free so it works in an opaque-origin sandbox.
# ---------------------------------------------------------------------------

RUNTIME_JS = r"""
(function () {
  "use strict";
  var doc = document;
  function root() { return doc.getElementById("iv-root") || doc.body; }
  var IV = (window.IV = window.IV || {});
  IV.build = "__BUILD__";
  IV.errors = [];
  IV.messageId = doc.documentElement.getAttribute("data-message-id") || "";
  IV.preflight = doc.documentElement.getAttribute("data-preflight") === "1";
  // Set when the app theme follows the OS ("system"); the parent is unreadable in
  // an opaque frame, but prefers-color-scheme still tracks a system-theme user.
  IV.followOS = doc.documentElement.getAttribute("data-follow-os") === "1";

  function post(msg) {
    msg.__iv = true;
    try { window.parent.postMessage(msg, "*"); } catch (e) {}
  }

  /* ---------- storage shim ----------
     An opaque-origin frame throws on every localStorage access. Model-written
     widgets reach for it constantly, so swap in an in-memory implementation
     instead of letting an uncaught SecurityError kill the visual. */
  (function installStorageShim() {
    function memory() {
      var data = {};
      return {
        getItem: function (k) { k = String(k); return Object.prototype.hasOwnProperty.call(data, k) ? data[k] : null; },
        setItem: function (k, v) { data[String(k)] = String(v); },
        removeItem: function (k) { delete data[String(k)]; },
        clear: function () { data = {}; },
        key: function (i) { var keys = Object.keys(data); return i < keys.length ? keys[i] : null; },
        get length() { return Object.keys(data).length; }
      };
    }
    ["localStorage", "sessionStorage"].forEach(function (name) {
      var ok = false;
      try { void window[name].length; ok = true; } catch (e) { ok = false; }
      if (ok) return;
      try {
        Object.defineProperty(window, name, { value: memory(), configurable: true, writable: false });
      } catch (e) {}
    });
  })();

  /* ---------- theme ---------- */
  // Canvas 2D and SVG-in-<img> contexts cannot resolve var(--font-sans); resolve
  // the stack once and hand libraries a real font list.
  IV.fontStack = function () {
    var v = getComputedStyle(doc.documentElement).getPropertyValue("--font-sans").trim();
    return v || "system-ui, -apple-system, Segoe UI, Roboto, sans-serif";
  };
  function isDark() {
    return doc.documentElement.getAttribute("data-theme") === "dark";
  }
  function themeListeners() { return (IV._themeFns = IV._themeFns || []); }
  IV.theme = function () { return isDark() ? "dark" : "light"; };
  // Fires only when the theme actually changes. Calling back immediately would
  // run a model's re-theme code before the chart it refers to exists.
  IV.onTheme = function (fn) {
    if (typeof fn === "function") themeListeners().push(fn);
  };
  IV.colors = function () {
    var cs = getComputedStyle(doc.documentElement);
    var names = ["purple", "teal", "coral", "pink", "gray", "blue", "green", "amber", "red"];
    var out = { text: cs.getPropertyValue("--color-text-primary").trim(),
                textSecondary: cs.getPropertyValue("--color-text-secondary").trim(),
                grid: cs.getPropertyValue("--color-border-tertiary").trim(),
                surface: cs.getPropertyValue("--color-bg-secondary").trim(),
                accent: cs.getPropertyValue("--accent").trim(),
                tooltipBg: cs.getPropertyValue("--tooltip-bg").trim(),
                tooltipFg: cs.getPropertyValue("--tooltip-fg").trim(), ramp: {} };
    names.forEach(function (n) {
      out.ramp[n] = cs.getPropertyValue("--ramp-" + n + "-stroke").trim();
      out.ramp[n + "Fill"] = cs.getPropertyValue("--ramp-" + n + "-fill").trim();
    });
    return out;
  };
  function setTheme(t) {
    var want = t === "dark" ? "dark" : "light";
    if (doc.documentElement.getAttribute("data-theme") === want) return;
    doc.documentElement.setAttribute("data-theme", want);
    measure();
    themeListeners().forEach(function (fn) { try { fn(want); } catch (e) {} });
    window.dispatchEvent(new CustomEvent("iv:theme", { detail: { theme: want } }));
  }
  IV.setTheme = setTheme;

  // Same-origin (opt-in Open WebUI setting) gives us the real app theme, live.
  function syncFromParent() {
    try {
      var p = window.parent;
      if (!p || p === window) return false;
      var cls = p.document.documentElement.className || "";
      // "her" is a light theme (General.svelte maps her -> light).
      if (/(^|\s)(dark|oled-dark)(\s|$)/.test(cls)) return true;
      if (/(^|\s)(light|her)(\s|$)/.test(cls)) return false;
    } catch (e) { /* cross-origin: keep the server-rendered theme */ }
    return null;
  }
  function watchParentTheme() {
    var initial = syncFromParent();
    if (initial === null) {
      // Opaque frame. The baked theme is authoritative, but when the user's app
      // theme is "system" the OS preference *is* the app preference, so follow it.
      if (IV.followOS) {
        try {
          var mq = window.matchMedia("(prefers-color-scheme: dark)");
          var onChange = function (e) { setTheme(e.matches ? "dark" : "light"); };
          if (mq.addEventListener) mq.addEventListener("change", onChange);
          else if (mq.addListener) mq.addListener(onChange);
        } catch (e) {}
      }
      return;
    }
    setTheme(initial ? "dark" : "light");
    try {
      new MutationObserver(function () {
        var d = syncFromParent();
        if (d !== null) setTheme(d ? "dark" : "light");
      }).observe(window.parent.document.documentElement, { attributes: true, attributeFilter: ["class"] });
    } catch (e) {}
  }

  /* ---------- height ---------- */
  var lastH = 0;
  function measure() {
    var body = doc.body, r = root();
    // Content height, never the iframe's own viewport: the document element's
    // scrollHeight is clamped to the current frame height, so the frame could
    // only ever grow. body is auto-height, so its rect is the content.
    var h = Math.ceil(Math.max(
      body ? body.getBoundingClientRect().height : 0,
      body ? body.scrollHeight : 0,
      r ? r.getBoundingClientRect().bottom : 0
    ) + 4);
    h = Math.max(24, Math.min(h, 8000));
    if (Math.abs(h - lastH) >= 2) {
      lastH = h;
      // "iframe:height" is the message FullHeightIframe.svelte resizes on. The
      // "iv:height" alias keeps older readers working.
      post({ type: "iframe:height", height: h });
      post({ type: "iv:height", height: h });
    }
  }
  IV.refreshHeight = measure;
  try { new ResizeObserver(measure).observe(doc.documentElement); } catch (e) {}
  if (doc.body) { try { new ResizeObserver(measure).observe(doc.body); } catch (e) {} }
  window.addEventListener("load", measure);
  doc.addEventListener("DOMContentLoaded", measure);
  [60, 150, 350, 700, 1200, 2000, 3500, 6000].forEach(function (ms) { setTimeout(measure, ms); });

  /* ---------- error surface ---------- */
  function errorCard(title, detail) {
    var box = doc.createElement("div");
    box.className = "iv-error";
    var b = doc.createElement("b"); b.textContent = "Visualization error: ";
    box.appendChild(b);
    box.appendChild(doc.createTextNode(title));
    if (detail) {
      var pre = doc.createElement("pre"); pre.textContent = detail;
      box.appendChild(pre);
    }
    var row = doc.createElement("div"); row.className = "row";
    var fix = doc.createElement("button"); fix.className = "primary"; fix.textContent = "Ask to fix this";
    fix.onclick = function () {
      IV.sendPrompt("The visualization above failed to render. Error: " + title + ". Please fix it and show it again.");
    };
    var copy = doc.createElement("button"); copy.textContent = "Copy error";
    copy.onclick = function () {
      IV.copyText(title + (detail ? "\n" + detail : ""));
    };
    row.appendChild(fix); row.appendChild(copy);
    box.appendChild(row);
    var host = root();
    (host && host.parentNode || doc.body || doc.documentElement).appendChild(box);
    measure();
  }
  function report(err, where, lowInfo) {
    var msg = (err && (err.message || err.reason && err.reason.message || err)) + "";
    var line = err && err.lineno ? " (line " + err.lineno + ":" + (err.colno || 0) + ")" : "";
    var text = (where ? where + ": " : "") + msg + line;
    if (IV.errors.length < 12) IV.errors.push(text);
    post({ type: "iv:error", message: msg, where: where || "", line: err && err.lineno || 0,
           lowInfo: !!lowInfo });
    if (!IV._cardShown && !lowInfo) {
      IV._cardShown = true;
      errorCard(msg.length > 300 ? msg.slice(0, 300) : msg, String(err && err.stack || "").split("\n").slice(0, 6).join("\n"));
    }
  }
  IV.reportError = report;
  window.addEventListener("error", function (e) {
    if (e.target && e.target !== window && (e.target.tagName === "SCRIPT" || e.target.tagName === "LINK" || e.target.tagName === "IMG")) {
      report({ message: "Could not load " + (e.target.src || e.target.href), stack: "" }, "resource");
      return;
    }
    var text = (e && (e.message || (e.error && e.error.message))) || "";
    // Chrome reports this whenever a ResizeObserver changes layout. It is not an
    // error the user or the model can act on, and it must not cost a retry.
    if (/^ResizeObserver loop/.test(text)) return;
    var low = !e.error && /^Script error\.?$/.test(text);
    report(e.error || e, "script", low);
  }, true);
  window.addEventListener("unhandledrejection", function (e) { report(e.reason || { message: "unhandled promise rejection" }, "promise"); });

  /* ---------- bridges ---------- */
  // In the hidden preflight frame nothing may happen for real: no prompt, no
  // tab, no clipboard write.
  IV.sendPrompt = function (text) {
    if (!text || IV.preflight) return;
    post({ type: "input:prompt:submit", text: String(text) });
  };
  IV.fillPrompt = function (text) {
    if (!text || IV.preflight) return;
    post({ type: "input:prompt", text: String(text) });
  };
  IV.openLink = function (url) {
    if (IV.preflight) return;
    try { window.open(url, "_blank", "noopener,noreferrer"); }
    catch (e) { post({ type: "iv:open", url: String(url) }); }
  };
  IV.copyText = function (text) {
    if (IV.preflight) return;
    var s = String(text == null ? "" : text);
    function done() { IV.toast("Copied", "success"); }
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(s).then(done, fallback);
        return;
      }
    } catch (e) {}
    fallback();
    function fallback() {
      var ta = doc.createElement("textarea");
      ta.value = s; ta.style.position = "fixed"; ta.style.opacity = "0";
      doc.body.appendChild(ta); ta.select();
      try { doc.execCommand("copy"); done(); } catch (e) { IV.toast("Copy failed", "warn"); }
      doc.body.removeChild(ta);
    }
  };
  IV.toast = function (message, kind) {
    if (IV.preflight) return;
    var el = doc.getElementById("iv-toast");
    if (!el) {
      el = doc.createElement("div"); el.id = "iv-toast"; el.className = "iv-toast";
      el.setAttribute("role", "status"); el.setAttribute("aria-live", "polite");
      doc.body.appendChild(el);
    }
    el.textContent = String(message);
    el.style.borderLeft = "";
    if (kind === "warn") el.style.background = "var(--warn)";
    else if (kind === "error") el.style.background = "var(--danger)";
    else if (kind === "info") el.style.background = "var(--info)";
    else el.style.background = "var(--color-text-primary)";
    el.classList.add("show");
    clearTimeout(IV._toastTimer);
    IV._toastTimer = setTimeout(function () { el.classList.remove("show"); }, 2200);
  };
  // State survives reloads when Open WebUI allows same-origin; otherwise it is
  // per-page-load only, which still keeps controls consistent while reading.
  var mem = (window.__ivMem = window.__ivMem || {});
  function stateKey(k) { return "iv:" + (IV.messageId || "x") + ":" + k; }
  IV.saveState = function (k, v) {
    mem[k] = v;
    var payload = JSON.stringify(v);
    try {
      var ls = window.parent.localStorage;
      // Same-origin frames share the app's storage; keep our keys from piling up
      // across a long-lived chat.
      var mine = [];
      for (var i = 0; i < ls.length; i++) {
        var key = ls.key(i);
        if (key && key.indexOf("iv:") === 0) mine.push(key);
      }
      while (mine.length > 200) { ls.removeItem(mine.shift()); }
      ls.setItem(stateKey(k), payload);
      return;
    } catch (e) {}
    try { localStorage.setItem(stateKey(k), payload); } catch (e) {}
  };
  IV.loadState = function (k, fallback) {
    try { var p = window.parent.localStorage.getItem(stateKey(k)); if (p !== null) return JSON.parse(p); } catch (e) {}
    try { var l = localStorage.getItem(stateKey(k)); if (l !== null) return JSON.parse(l); } catch (e) {}
    return k in mem ? mem[k] : fallback;
  };
  // Aliases the skill documents; same functions, friendlier names.
  window.sendPrompt = IV.sendPrompt;
  window.fillPrompt = IV.fillPrompt;
  window.openLink = IV.openLink;
  window.copyText = IV.copyText;
  window.toast = IV.toast;
  window.saveState = IV.saveState;
  window.loadState = IV.loadState;

  /* ---------- export ---------- */
  function download(blob, name) {
    var url = URL.createObjectURL(blob);
    var a = doc.createElement("a");
    a.href = url; a.download = name; a.rel = "noopener";
    doc.body.appendChild(a); a.click();
    setTimeout(function () { URL.revokeObjectURL(url); a.remove(); }, 4000);
  }
  IV.downloadHTML = function () {
    var clone = doc.documentElement.cloneNode(true);
    var bar = clone.querySelector(".iv-bar"); if (bar) bar.remove();
    var toast = clone.querySelector("#iv-toast"); if (toast) toast.remove();
    download(new Blob(["<!DOCTYPE html>\n" + clone.outerHTML], { type: "text/html" }), (IV.title || "visualization") + ".html");
  };
  // A stylesheet for the exported image: the document's own <style> plus every
  // custom property resolved to its current value. `getComputedStyle(...).cssText`
  // is empty in Chromium, and an <img> cannot see the page's cascade or its
  // data-theme attribute.
  function exportCSS() {
    var cs = getComputedStyle(doc.documentElement);
    // Every <style>, not just the wrapper's: the model may ship its own.
    var css = "";
    var styles = doc.querySelectorAll("style");
    for (var j = 0; j < styles.length; j++) css += styles[j].textContent + "\n";
    // Names to resolve: every `--token:` in the document's <style> (THEME_CSS
    // plus any the widget adds), plus, on engines that enumerate custom
    // properties by index, those too — that leg covers <link> sheets and runtime
    // setProperty. Chromium 131 exposes none by index, so for it the list is just
    // the <style> declarations; indexing `cs` used to leave this block empty.
    // getPropertyValue works on every build. The regex has no left boundary, so
    // selectors like `.a--b` add junk names — harmless: only names that resolve
    // to a value are kept.
    var seen = {}, names = [];
    function add(n) { if (n && !seen[n]) { seen[n] = 1; names.push(n); } }
    var m, re = /--[\w-]+(?=\s*:)/g;
    while ((m = re.exec(css)) !== null) add(m[0]);
    for (var k = 0; k < cs.length; k++) { var p = cs[k]; if (p && p.indexOf("--") === 0) add(p); }
    var vars = "";
    for (var i = 0; i < names.length; i++) {
      var val = cs.getPropertyValue(names[i]).trim();
      if (val) vars += names[i] + ":" + val + ";";
    }
    // The resolved values go last: THEME_CSS's plain :root has the same
    // specificity, and the [data-theme] block cannot match inside an <img>.
    return css + ":root{" + vars + "}";
  }
  IV._exportCSS = exportCSS;  // exposed for the regression test
  IV.downloadPNG = function () {
    var target = root() || doc.body;
    var canvasEl = target.querySelector("canvas");
    if (canvasEl) {
      try { download(dataURLtoBlob(canvasEl.toDataURL("image/png")), (IV.title || "visualization") + ".png"); return; }
      catch (e) {}
    }
    var svg = target.querySelector("svg");
    var w = Math.max(320, Math.ceil(target.getBoundingClientRect().width));
    var h = Math.max(120, Math.ceil(target.getBoundingClientRect().height));
    var src;
    if (svg) {
      src = new XMLSerializer().serializeToString(svg);
      if (!/xmlns=/.test(src.slice(0, 300))) src = src.replace("<svg", '<svg xmlns="http://www.w3.org/2000/svg"');
    } else {
      src = '<foreignObject x="0" y="0" width="' + w + '" height="' + h + '">' +
            '<div xmlns="http://www.w3.org/1999/xhtml" style="font-family:' + IV.fontStack() +
            ';color:var(--color-text-primary)">' + target.innerHTML + "</div></foreignObject>";
    }
    var wrapped = '<svg xmlns="http://www.w3.org/2000/svg" width="' + w + '" height="' + h + '">' +
      "<style>" + exportCSS() + "</style>" + src + "</svg>";
    var img = new Image();
    var blobUrl = URL.createObjectURL(new Blob([wrapped], { type: "image/svg+xml;charset=utf-8" }));
    img.onload = function () {
      var c = doc.createElement("canvas");
      c.width = w * 2; c.height = h * 2;
      var ctx = c.getContext("2d");
      ctx.scale(2, 2);
      ctx.fillStyle = IV.theme() === "dark" ? "#1A1A1A" : "#FFFFFF";
      ctx.fillRect(0, 0, w, h);
      ctx.drawImage(img, 0, 0, w, h);
      URL.revokeObjectURL(blobUrl);
      try { download(dataURLtoBlob(c.toDataURL("image/png")), (IV.title || "visualization") + ".png"); }
      catch (e) { IV.toast("Export blocked in this sandbox", "warn"); }
    };
    img.onerror = function () { URL.revokeObjectURL(blobUrl); IV.toast("Nothing to export yet", "warn"); };
    img.src = blobUrl;
  };
  function dataURLtoBlob(d) {
    var parts = d.split(","), mime = parts[0].match(/:(.*?);/)[1];
    var bin = atob(parts[1]), arr = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
    return new Blob([arr], { type: mime });
  }
  IV.toggleFullscreen = function () {
    var el = doc.documentElement;
    try {
      if (doc.fullscreenElement) { doc.exitFullscreen(); return; }
      var p = el.requestFullscreen ? el.requestFullscreen() : null;
      if (p && p.catch) p.catch(function () { IV.toast("Fullscreen is blocked here. Open the chat in a tab.", "warn"); });
    } catch (e) { IV.toast("Fullscreen is blocked here", "warn"); }
  };

  /* ---------- toolbar ---------- */
  function buildBar() {
    if (doc.documentElement.getAttribute("data-toolbar") === "off") return;
    var bar = doc.createElement("div");
    bar.className = "iv-bar";
    function btn(label, title, fn) {
      var b = doc.createElement("button");
      b.type = "button"; b.textContent = label; b.title = title; b.setAttribute("aria-label", title);
      b.onclick = function (e) { e.stopPropagation(); fn(); };
      bar.appendChild(b);
    }
    btn("⤢", "Fullscreen", IV.toggleFullscreen);
    btn("PNG", "Download PNG", IV.downloadPNG);
    btn("HTML", "Download standalone HTML", IV.downloadHTML);
    doc.body.appendChild(bar);
  }

  /* ---------- shared SVG defs (arrow marker inherits stroke color) ---------- */
  function addDefs() {
    var host = doc.createElementNS("http://www.w3.org/2000/svg", "svg");
    host.setAttribute("width", "0"); host.setAttribute("height", "0");
    host.setAttribute("aria-hidden", "true"); host.style.position = "absolute";
    host.innerHTML = '<defs><marker id="iv-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0 L10 5 L0 10 z" fill="context-stroke"/></marker></defs>';
    doc.body.appendChild(host);
  }

  /* ---------- theme adapters for the bundled libraries ---------- */
  function hookCharts() {
    if (!window.Chart) return;
    var c = IV.colors();
    try {
      window.Chart.defaults.font.family = IV.fontStack();
      window.Chart.defaults.font.size = 12;
      window.Chart.defaults.color = c.textSecondary;
      window.Chart.defaults.borderColor = c.grid;
      window.Chart.defaults.plugins.legend.labels.boxWidth = 10;
      window.Chart.defaults.plugins.legend.labels.boxHeight = 10;
      window.Chart.defaults.maintainAspectRatio = false;
      window.dispatchEvent(new CustomEvent("iv:chart-defaults"));
    } catch (e) {}
  }
  IV.themeCharts = hookCharts;
  IV.retheme = function () {
    var c = IV.colors();
    try {
      if (window.Chart) {
        window.Chart.defaults.color = c.textSecondary;
        window.Chart.defaults.borderColor = c.grid;
        Object.values(window.Chart.instances || {}).forEach(function (ch) {
          try { ch.update("none"); } catch (e) {}
        });
      }
    } catch (e) {}
    window.dispatchEvent(new CustomEvent("iv:retheme", { detail: c }));
  };
  IV.onTheme(function () { setTimeout(IV.retheme, 30); });

  function start() {
    watchParentTheme();
    addDefs();
    buildBar();
    hookCharts();
    measure();
    post({ type: "iv:ready", title: IV.title || "" });
  }
  if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", start);
  else start();
})();
"""


#: Hosts a visualization may download *code* from.
CSP_LIBS = "https://cdn.jsdelivr.net https://cdnjs.cloudflare.com https://unpkg.com https://esm.sh"
#: Hosts needed only for web fonts.
CSP_FONTS = "https://fonts.googleapis.com https://fonts.gstatic.com"
#: Kept for callers that just want "the allowlisted hosts".
CSP_CDN = f"{CSP_LIBS} {CSP_FONTS}"


def build_csp(level: str) -> str:
    """Content-Security-Policy for the widget document.

    `strict` is the default: arbitrary inline script (that is the point) and
    library downloads from four public CDNs, but no fetch()/XHR and no remote
    images, so a visualization cannot exfiltrate the conversation.
    """
    if level == "open":
        return (
            "default-src * data: blob: 'unsafe-inline' 'unsafe-eval'; "
            "script-src * 'unsafe-inline' 'unsafe-eval' blob:; "
            "style-src * 'unsafe-inline'; img-src * data: blob:; "
            "connect-src *; font-src * data:; media-src * data: blob:; frame-src *"
        )
    libs = CSP_LIBS if level != "offline" else ""
    fonts = CSP_FONTS if level != "offline" else ""
    # Remote images are a deliberate escalation: at strict only data:/blob:
    # images load, so a widget cannot beacon out through an <img src>.
    img = "data: blob:" + (" https:" if level == "balanced" else "")
    media = "data: blob:" + (" https:" if level == "balanced" else "")
    return (
        "default-src 'none'; "
        f"script-src 'unsafe-inline' 'unsafe-eval' blob: {libs}; "
        f"style-src 'unsafe-inline' {libs}; "
        f"font-src data: {fonts} {libs}; "
        f"img-src {img}; "
        f"media-src {media}; "
        # fetch() is limited to the same CDNs, which is what the map/atlas
        # recipes need. It cannot reach an arbitrary host.
        f"connect-src {libs}; "
        "worker-src blob:; child-src blob:; object-src 'none'; frame-src 'none'; "
        "form-action 'none'; base-uri 'none'"
    )


_DOC_WRAPPER_RE = re.compile(r"^\s*(?:<!doctype[^>]*>\s*)?<html[^>]*>", re.I)
_HEAD_RE = re.compile(r"<head[^>]*>(.*?)</head>", re.I | re.S)
_BODY_RE = re.compile(r"<body[^>]*>(.*?)</body>", re.I | re.S)
_HTML_END_RE = re.compile(r"</html\s*>\s*$", re.I)


def normalize_fragment(code: str) -> str:
    """Accept a fragment, but survive a model that wrapped it in a document.

    A fragment is the contract (style -> content -> script, no doctype/html/
    head/body). When a model ignores that, unwrap rather than render a nested
    document: head children are hoisted to the top so <style>/<link> still
    apply.
    """
    code = (code or "").strip()
    if not code:
        return ""
    lowered = code[:400].lower()
    if not (_DOC_WRAPPER_RE.search(code) or lowered.startswith(("<!doctype", "<html", "<body", "<head"))):
        return code.strip()

    hoisted = ""
    m = _HEAD_RE.search(code)
    if m:
        hoisted = m.group(1).strip()
        code = code[: m.start()] + code[m.end():]
    else:
        # Head without a closing tag (a model cut off mid-document).
        head_open = re.search(r"<head[^>]*>", code, re.I)
        if head_open:
            hoisted = code[head_open.end():].strip()
            code = code[: head_open.start()]

    b = _BODY_RE.search(code)
    if b:
        code = b.group(1).strip()
    else:
        code = _DOC_WRAPPER_RE.sub("", code)
        code = _HTML_END_RE.sub("", code)
        code = re.sub(r"</?body[^>]*>", "", code, flags=re.I)
    code = re.sub(r"<!doctype[^>]*>", "", code, flags=re.I)
    code = re.sub(r"</?html[^>]*>", "", code, flags=re.I) if lowered.startswith("<!doctype") else code
    if hoisted and hoisted not in code:
        code = hoisted + "\n" + code
    return code.strip()


def build_document(
    body: str,
    title: str = "Visualization",
    *,
    theme: str = "light",
    security_level: str = "strict",
    message_id: str = "",
    extra_head: str = "",
    extra_scripts: str = "",
    toolbar: bool = True,
    follows_system: bool = False,
) -> str:
    """Wrap a fragment (or a generated library mount) in the widget document."""
    esc_title = html_lib.escape(title or "Visualization", quote=True)
    runtime = RUNTIME_JS.replace("__BUILD__", BUILD)
    csp = build_csp(security_level)
    msg_attr = html_lib.escape(message_id or "", quote=True)
    return f"""<!DOCTYPE html>
<html lang="en" data-theme="{('dark' if theme == 'dark' else 'light')}" data-iv-build="{BUILD}" data-message-id="{msg_attr}" data-toolbar="{('on' if toolbar else 'off')}" data-follow-os="{('1' if follows_system else '0')}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{html_lib.escape(csp, quote=True)}">
<title>{esc_title}</title>
<style>{THEME_CSS}{BASE_CSS}</style>
{extra_head}
<script>window.IV=window.IV||{{}};IV.title={_js_json(title or "Visualization")};</script>
<script>{runtime}</script>
</head>
<body>
<div id="iv-root">{body}</div>
{extra_scripts}
</body>
</html>"""


# ---------------------------------------------------------------------------
# Declarative charts: the model supplies data + a library spec, not imperative
# code. Same wrapper, less that can go wrong.
# ---------------------------------------------------------------------------

LIBRARY_CDN = {
    "chartjs": "https://cdn.jsdelivr.net/npm/chart.js@4.5.1/dist/chart.umd.min.js",
    "echarts": "https://cdn.jsdelivr.net/npm/echarts@6.1.0/dist/echarts.min.js",
    "plotly": "https://cdn.jsdelivr.net/npm/plotly.js-dist-min@4.1.2/plotly.min.js",
    "vega-lite": "https://cdn.jsdelivr.net/npm/vega@6.4.0/build/vega.min.js\n"
    "https://cdn.jsdelivr.net/npm/vega-lite@6.5.0/build/vega-lite.min.js\n"
    "https://cdn.jsdelivr.net/npm/vega-embed@7.3.0/build/vega-embed.min.js",
    "mermaid": "https://cdn.jsdelivr.net/npm/mermaid@11.12.0/dist/mermaid.min.js",
}


def _js_json(value) -> str:
    """JSON that is safe to embed in a <script>."""
    return json.dumps(value, ensure_ascii=False).replace("</", "<\\/")


CHART_MOUNT = {
    "chartjs": """
<div style="position:relative;width:100%;height:__H__px"><canvas id="iv-canvas"></canvas></div>
<script src="%(cdn)s"></script>
<script>
(function(){
  var cfg = __SPEC__;
  // Chart.js defaults are a translucent blue (rgba(54,162,235,.2)) which is
  // unreadable on a card. When the model names no colour, take the ramps: a
  // saturated stroke for bars and lines, the pale fill only for areas.
  var ORDER = ['teal', 'blue', 'purple', 'amber', 'coral', 'green', 'pink', 'red', 'gray'];
  function palette(cfg, c) {
    var type = String(cfg.type || '').toLowerCase();
    var data = cfg.data || (cfg.data = {});
    var sets = data.datasets || (data.datasets = []);
    var slices = type === 'doughnut' || type === 'pie' || type === 'polarArea';
    sets.forEach(function (ds, i) {
      var ramp = ORDER[i % ORDER.length];
      var stroke = c.ramp[ramp] || c.ramp.teal;
      var fill = c.ramp[ramp + 'Fill'] || stroke;
      var n = (data.labels || ds.data || []).length;
      if (slices) {
        if (!ds.backgroundColor) {
          ds.backgroundColor = [];
          for (var k = 0; k < n; k++) ds.backgroundColor.push(c.ramp[ORDER[k % ORDER.length]]);
        }
        if (!ds.borderColor) ds.borderColor = c.surface;
        if (ds.borderWidth == null) ds.borderWidth = 2;
      } else if (type === 'line' || type === 'radar') {
        if (!ds.borderColor) ds.borderColor = stroke;
        if (!ds.backgroundColor) ds.backgroundColor = ds.fill ? fill : stroke;
        if (!ds.pointBackgroundColor) ds.pointBackgroundColor = stroke;
        if (!ds.pointBorderColor) ds.pointBorderColor = c.surface;
        if (ds.pointRadius == null) ds.pointRadius = 3;
        if (ds.borderWidth == null) ds.borderWidth = 2;
      } else {
        if (!ds.backgroundColor) ds.backgroundColor = stroke;
        if (!ds.borderColor) ds.borderColor = stroke;
        if (ds.borderRadius == null) ds.borderRadius = 4;
      }
    });
  }
  // A JSON spec cannot carry functions, so models write callbacks as strings
  // ("v => v + ' ms'"). Chart.js silently ignores a string; compile it instead.
  function reviveStrings(value, depth) {
    if (!value || typeof value !== 'object' || depth > 12) return value;
    Object.keys(value).forEach(function (key) {
      var v = value[key];
      if (typeof v === 'string' && /(callback|formatter)$/.test(key) && /=>|function[ (]/.test(v)) {
        try { value[key] = new Function('return (' + v + ')')(); } catch (e) { delete value[key]; }
      } else if (v && typeof v === 'object') {
        reviveStrings(v, depth + 1);
      }
    });
    return value;
  }
  function mount(){
    if (!window.Chart) return setTimeout(mount, 60);
    try {
      var c = IV.colors();
      Chart.defaults.font.family = IV.fontStack();
      Chart.defaults.color = c.textSecondary;
      Chart.defaults.borderColor = c.grid;
      Chart.defaults.maintainAspectRatio = false;
      cfg.options = Object.assign({responsive:true, maintainAspectRatio:false,
        plugins:{legend:{labels:{boxWidth:10,boxHeight:10,usePointStyle:true}}}}, cfg.options||{});
      cfg.options.plugins = cfg.options.plugins || {};
      cfg.options.plugins.tooltip = Object.assign({
        backgroundColor: c.tooltipBg, titleColor: c.tooltipFg, bodyColor: c.tooltipFg,
        borderColor: c.tooltipBg, borderWidth: 0, padding: 10, cornerRadius: 6,
        titleFont: { weight: '500' }, displayColors: true, boxPadding: 4
      }, cfg.options.plugins.tooltip || {});
      reviveStrings(cfg.options, 0);
      palette(cfg, c);
      var canvas = document.getElementById('iv-canvas');
      if (!canvas) throw new Error('canvas element was removed');
      var chart = new Chart(canvas, cfg);
      IV.onTheme(function(){
        var cc = IV.colors();
        // Mutate the *config*: chart.update() re-resolves options from it, so
        // writing to chart.options alone is discarded on the next tick.
        var opts = chart.config.options || (chart.config.options = {});
        opts.color = cc.textSecondary;
        opts.borderColor = cc.grid;
        opts.plugins = opts.plugins || {};
        opts.plugins.tooltip = Object.assign(opts.plugins.tooltip || {}, {
          backgroundColor: cc.tooltipBg, titleColor: cc.tooltipFg, bodyColor: cc.tooltipFg,
          borderColor: cc.tooltipBg
        });
        palette(chart.config, cc);
        chart.update('none');
      });
    } catch (e) { IV.reportError(e, 'chartjs'); }
  }
  mount();
})();
</script>
""",
    "echarts": """
<div id="iv-chart" style="width:100%;height:__H__px"></div>
<script src="%(cdn)s"></script>
<script>
(function(){
  var option = __SPEC__;
  var chart = null, el = null;
  // Everything visual is rebuilt from the tokens on every theme change; the
  // raw spec never carries a hard-coded palette from us.
  function themed() {
    var c = IV.colors();
    var o = JSON.parse(JSON.stringify(option));
    o.textStyle = Object.assign({color:c.textSecondary, fontFamily:IV.fontStack()}, o.textStyle||{});
    o.tooltip = Object.assign({
      backgroundColor: c.tooltipBg, borderColor: c.tooltipBg, borderWidth: 0,
      textStyle: { color: c.tooltipFg, fontFamily: IV.fontStack() },
      extraCssText: 'border-radius:8px;padding:8px 10px;'
    }, o.tooltip || {});
    if (!o.color) {
      o.color = ['blue','teal','coral','amber','purple','pink','green','red','gray'].map(function (k) { return c.ramp[k]; });
    }
    return o;
  }
  function mount(){
    if (!window.echarts) return setTimeout(mount, 60);
    try {
      el = document.getElementById('iv-chart');
      chart = echarts.init(el, null, {renderer:'canvas'});
      chart.setOption(themed());
      new ResizeObserver(function(){ if (chart) chart.resize(); }).observe(el);
      IV.onTheme(function(){
        if (!chart) return;
        chart.dispose();
        chart = echarts.init(el, null, {renderer:'canvas'});
        chart.setOption(themed());
      });
    } catch (e) { IV.reportError(e, 'echarts'); }
  }
  mount();
})();
</script>
""",
    "plotly": """
<div id="iv-plot" style="width:100%;height:__H__px"></div>
<script src="%(cdn)s"></script>
<script>
(function(){
  var fig = __SPEC__;
  function mount(){
    if (!window.Plotly) return setTimeout(mount, 60);
    try {
      var c = IV.colors();
      var layout = Object.assign({autosize:true, margin:{l:48,r:16,t:34,b:40}, paper_bgcolor:'rgba(0,0,0,0)',
        plot_bgcolor:'rgba(0,0,0,0)', font:{family:IV.fontStack(), color:c.textSecondary, size:12},
        xaxis:{gridcolor:c.grid, zerolinecolor:c.grid}, yaxis:{gridcolor:c.grid, zerolinecolor:c.grid},
        colorway:['blue','teal','coral','amber','purple','pink','green','red','gray'].map(function (k) { return c.ramp[k]; }),
        legend:{orientation:'h', y:-0.18},
        hoverlabel:{bgcolor:c.tooltipBg, bordercolor:c.tooltipBg,
                    font:{family:IV.fontStack(), color:c.tooltipFg, size:12}}}, fig.layout||{});
      if (!layout.font) layout.font = {};
      layout.font.family = IV.fontStack();
      layout.font.color = layout.font.color || c.textSecondary;
      Plotly.newPlot('iv-plot', fig.data||[], layout, {responsive:true, displayModeBar:false});
      IV.onTheme(function(){
        var cc = IV.colors();
        Plotly.relayout('iv-plot', {
          'font.color': cc.textSecondary,
          'xaxis.gridcolor': cc.grid, 'yaxis.gridcolor': cc.grid,
          'hoverlabel.bgcolor': cc.tooltipBg, 'hoverlabel.bordercolor': cc.tooltipBg,
          'hoverlabel.font.color': cc.tooltipFg
        });
      });
    } catch (e) { IV.reportError(e, 'plotly'); }
  }
  mount();
})();
</script>
""",
    "vega-lite": """
<div id="iv-vega" style="width:100%"></div>
<script src="https://cdn.jsdelivr.net/npm/vega@6.4.0/build/vega.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/vega-lite@6.5.0/build/vega-lite.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/vega-embed@7.3.0/build/vega-embed.min.js"></script>
<script>
(function(){
  var spec = __SPEC__;
  function themed(){
    var c = IV.colors();
    var s = JSON.parse(JSON.stringify(spec));
    var font = IV.fontStack();
    s.config = s.config || {};
    s.config.background = 'transparent';
    s.config.font = font;
    // Merge per key: a model's own axis config must not drop the token colors.
    s.config.axis = Object.assign({labelColor:c.textSecondary, titleColor:c.textSecondary,
      gridColor:c.grid, domainColor:c.grid, tickColor:c.grid, labelFont:font, titleFont:font},
      s.config.axis || {});
    s.config.legend = Object.assign({labelColor:c.textSecondary, titleColor:c.textSecondary, labelFont:font},
      s.config.legend || {});
    s.config.title = Object.assign({color:c.text, subtitleColor:c.textSecondary},
      s.config.title || {});
    s.config.range = Object.assign({category:['blue','teal','coral','amber','purple','pink','green','red','gray']
      .map(function (k) { return c.ramp[k]; })}, s.config.range || {});
    return s;
  }
  function mount(){
    if (!window.vegaEmbed) return setTimeout(mount, 60);
    vegaEmbed('#iv-vega', themed(), {actions:false, renderer:'canvas', theme:null})
      .catch(function(e){ IV.reportError(e,'vega'); });
    IV.onTheme(function(){
      vegaEmbed('#iv-vega', themed(), {actions:false, renderer:'canvas', theme:null})
        .catch(function(){});
    });
  }
  mount();
})();
</script>
""",
    "mermaid": """
<div id="iv-mermaid" style="width:100%;text-align:center"></div>
<script type="application/json" id="iv-mermaid-src">__MERMAID_SRC__</script>
<script src="%(cdn)s"></script>
<script>
(function(){
  var src = JSON.parse(document.getElementById('iv-mermaid-src').textContent);
  var host = document.getElementById('iv-mermaid');
  var seq = 0, rendering = false, dirty = false, lastTheme = null;
  // Mermaid's stock themes hard-code their palette (#333 text), which is
  // unreadable on a dark card. The `base` theme takes our tokens instead.
  function variables() {
    var c = IV.colors();
    return {
      darkMode: IV.theme() === 'dark',
      background: 'transparent',
      fontFamily: IV.fontStack(),
      fontSize: '14px',
      primaryColor: c.ramp.blueFill,
      primaryTextColor: c.text,
      primaryBorderColor: c.ramp.blue,
      secondaryColor: c.ramp.tealFill,
      secondaryTextColor: c.text,
      secondaryBorderColor: c.ramp.teal,
      tertiaryColor: c.ramp.amberFill,
      tertiaryTextColor: c.text,
      tertiaryBorderColor: c.ramp.amber,
      mainBkg: c.ramp.blueFill,
      nodeBorder: c.ramp.blue,
      nodeTextColor: c.text,
      textColor: c.text,
      lineColor: c.textSecondary,
      edgeLabelBackground: c.surface,
      clusterBkg: 'transparent',
      clusterBorder: c.grid,
      titleColor: c.text,
      labelBackground: c.surface,
      labelTextColor: c.text
    };
  }
  function render() {
    // mermaid.render is not reentrant: a second call while one is in flight
    // never settles. Serialise them and coalesce bursts.
    if (rendering) { dirty = true; return; }
    if (lastTheme === IV.theme() && host.querySelector('svg')) return;
    rendering = true;
    lastTheme = IV.theme();
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: 'strict',
      theme: 'base',
      themeVariables: variables(),
      fontFamily: IV.fontStack(),
      flowchart: { useMaxWidth: true, htmlLabels: true, curve: 'basis' },
      sequence: { useMaxWidth: true },
      er: { useMaxWidth: true }
    });
    var id = 'iv-mmd-' + (seq++);
    mermaid.render(id, src).then(function (out) {
      host.innerHTML = out.svg;
      var svg = host.querySelector('svg');
      if (svg) { svg.style.maxWidth = '100%'; svg.style.height = 'auto'; }
      // mermaid leaves a measuring element behind; the rendered <svg> itself
      // carries the render id, so only the "d<id>" node may be removed.
      var orphan = document.getElementById('d' + id);
      if (orphan && !host.contains(orphan) && orphan.parentNode) orphan.parentNode.removeChild(orphan);
      IV.refreshHeight();
      setTimeout(IV.refreshHeight, 200);
    }).catch(function (e) {
      IV.reportError(e, 'mermaid');
    }).then(function () {
      rendering = false;
      if (dirty) { dirty = false; render(); }
    });
  }
  function mount(){
    if (!window.mermaid) return setTimeout(mount, 60);
    render();
    IV.onTheme(function () { render(); });
  }
  mount();
})();
</script>
""",
}


def build_library_document(
    library: str,
    spec: str,
    title: str,
    *,
    height: int = 340,
    theme: str = "light",
    security_level: str = "strict",
    message_id: str = "",
    toolbar: bool = True,
    follows_system: bool = False,
) -> str:
    """Render a declarative chart/diagram from a JSON spec (or mermaid source)."""
    library = (library or "").strip().lower()
    if library not in CHART_MOUNT:
        raise ValueError(f"Unsupported library {library!r}; use one of {sorted(CHART_MOUNT)}")
    if library == "mermaid":
        # Inside <script> the content is raw text, so a JSON string literal is the
        # only escaping that works (entity-escaping turns --> into --&gt;).
        mount = CHART_MOUNT[library].replace("__MERMAID_SRC__", _js_json(spec))
    else:
        payload = _js_json(json.loads(spec))
        mount = CHART_MOUNT[library].replace("__SPEC__", payload)
    cdn = LIBRARY_CDN[library].split("\n")[0] if library != "vega-lite" else ""
    mount = mount.replace("%(cdn)s", cdn).replace("__H__", str(int(height)))
    return build_document(
        mount,
        title,
        theme=theme,
        security_level=security_level,
        message_id=message_id,
        toolbar=toolbar,
        follows_system=follows_system,
    )


# ---------------------------------------------------------------------------
# Pre-flight: compile/execute the widget once in the user's own browser, in a
# hidden sandboxed frame, so a broken widget becomes a retry instead of a
# dead box in the transcript.
# ---------------------------------------------------------------------------

PREFLIGHT_CODE = r"""
return (async () => {
  const html = __HTML__;
  const wait = (ms) => new Promise(r => setTimeout(r, ms));
  const frame = document.createElement('iframe');
  frame.setAttribute('sandbox', 'allow-scripts');
  frame.setAttribute('aria-hidden', 'true');
  frame.style.cssText = 'position:fixed;left:-10000px;top:0;width:760px;height:900px;opacity:0;pointer-events:none;border:0';
  const errors = [];
  let ready = false;
  const onMsg = (e) => {
    // Another embed on the page must not be able to satisfy or fail this check.
    if (e.source !== frame.contentWindow) return;
    const d = e.data || {};
    if (!d.__iv) return;
    if (d.type === 'iv:ready') ready = true;
    if (d.type === 'iv:error' && !d.lowInfo) errors.push((d.where ? d.where + ': ' : '') + d.message);
  };
  window.addEventListener('message', onMsg);
  frame.srcdoc = html;
  document.body.appendChild(frame);
  try {
    for (let i = 0; i < 45 && !ready; i++) await wait(100);
    await wait(900);
  } finally {
    window.removeEventListener('message', onMsg);
    frame.remove();
  }
  return { ok: errors.length === 0, errors: errors.slice(0, 6) };
})();
"""


class Tools:
    """Inline visualizer: interactive HTML/SVG/charts drawn inside the chat."""

    class Valves(BaseModel):
        security_level: Literal["strict", "balanced", "offline", "open"] = Field(
            default="strict",
            description=(
                "strict (default): inline scripts allowed, libraries may load from jsdelivr/cdnjs/unpkg/esm.sh, "
                "fetch() limited to those CDNs, and no remote images. balanced: strict plus remote images. "
                "offline: nothing leaves the instance - no CDN, no remote images; libraries must be inlined. "
                "open: no restrictions at all - only for a trusted, single-user instance."
            ),
        )
        preflight: bool = Field(
            default=True,
            description=(
                "Render the visualization once in the user's browser (hidden frame) before showing it. "
                "When it errors, the model is told and can fix it in the same turn. Costs ~1-4 s per visual."
            ),
        )
        max_fix_attempts: int = Field(
            default=2, description="How many times the model may be asked to retry a failing visualization per message."
        )
        auto_theme: bool = Field(
            default=True,
            description="Detect the user's light/dark theme at render time and keep the visualization in sync when it changes.",
        )
        show_toolbar: bool = Field(
            default=True, description="Show the hover toolbar (fullscreen, PNG, standalone HTML download) on each visualization."
        )

    def __init__(self):
        self.valves = self.Valves()
        self._attempts: dict[str, int] = {}

    # -- helpers ----------------------------------------------------------
    async def _detect_theme(self, __event_call__=None) -> tuple[str, bool, bool]:
        """Return (theme, browser_attached).

        `browser_attached` is False when there is no live page to talk to (API
        client, closed tab); preflight is skipped in that case rather than
        waiting out its own timeout.
        """
        if not __event_call__:
            return "light", False, False
        code = r"""
return (() => {
  let stored = null, cls = '';
  try {
    cls = document.documentElement.className || '';
    stored = localStorage.getItem('theme');
  } catch (e) {}
  // "system" means the app theme tracks the OS, so the widget may follow it too.
  const system = !stored || stored === 'system';
  const out = (theme) => ({ theme, system });
  try {
    // "her" is a LIGHT theme in Open WebUI; only these two are dark.
    if (/(^|\s)(dark|oled-dark)(\s|$)/.test(cls)) return out('dark');
    if (/(^|\s)(light|her)(\s|$)/.test(cls)) return out('light');
    if (stored === 'dark' || stored === 'oled-dark') return out('dark');
    if (stored === 'light' || stored === 'her') return out('light');
    const scheme = getComputedStyle(document.documentElement).colorScheme || '';
    if (/(^|\s)dark(\s|$)/.test(scheme)) return out('dark');
    if (/(^|\s)light(\s|$)/.test(scheme)) return out('light');
  } catch (e) {}
  const dark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
  return out(dark ? 'dark' : 'light');
})();
"""
        if not self.valves.auto_theme:
            # Still prove the page is reachable; the theme just is not wanted.
            code = "return 'light';"
        try:
            result = await asyncio.wait_for(__event_call__({"type": "execute", "data": {"code": code}}), timeout=3)
        except Exception:
            return "light", False, False
        # Older/odd clients may return the bare string instead of the object.
        if isinstance(result, dict):
            return ("dark" if result.get("theme") == "dark" else "light"), True, bool(result.get("system"))
        return ("dark" if result == "dark" else "light"), True, False

    async def _preflight(self, html: str, __event_call__=None) -> dict:
        if not self.valves.preflight:
            return {"ok": True, "errors": []}
        if not __event_call__:
            return {"ok": True, "errors": [], "skipped": "no browser attached"}
        # The hidden frame must not fire prompts, open tabs or copy text for
        # real; the runtime reads this attribute and drops those bridges.
        probe = html.replace("data-iv-build=", 'data-preflight="1" data-iv-build=', 1)
        code = PREFLIGHT_CODE.replace("__HTML__", _js_json(probe))
        try:
            result = await asyncio.wait_for(__event_call__({"type": "execute", "data": {"code": code}}), timeout=25)
        except Exception as exc:  # timeout / no page attached: never block the render
            return {"ok": True, "errors": [], "skipped": f"{type(exc).__name__}"}
        if isinstance(result, dict):
            return result
        return {"ok": True, "errors": []}

    def _retry_key(self, message_id: str, metadata: dict | None) -> str | None:
        if message_id:
            return message_id
        chat_id = (metadata or {}).get("chat_id")
        # No identity at all: do not share one budget across visuals or users.
        return f"chat:{chat_id}" if chat_id else None

    def _clear_retries(self, key: str | None) -> None:
        if key:
            self._attempts.pop(key, None)

    def _allow_retry(self, key: str | None) -> bool:
        if key is None:
            return True
        n = self._attempts.get(key, 0)
        if n >= max(0, self.valves.max_fix_attempts):
            return False
        self._attempts[key] = n + 1
        # Keep the map from growing unbounded in a long-lived process.
        if len(self._attempts) > 512:
            for key in list(self._attempts)[:256]:
                self._attempts.pop(key, None)
        return True

    async def _deliver(self, html: str, title: str, context: dict, __event_emitter__=None):
        """Return the embed, on a channel the frontend actually paints.

        Under native tool calling the embeds attached to a per-call result item
        are not rendered, while the message-level `embeds` event is
        path-independent. Emit that when we have an emitter, and fall back to
        the HTMLResponse return otherwise.
        """
        if __event_emitter__:
            await __event_emitter__({"type": "embeds", "data": {"embeds": [html]}})
            return context
        return HTMLResponse(content=html, headers={"Content-Disposition": "inline"}), context

    # -- tools ------------------------------------------------------------
    async def show_widget(
        self,
        title: str,
        widget_code: str,
        __event_call__=None,
        __event_emitter__=None,
        __message_id__=None,
        __metadata__=None,
    ):
        """
        Show an interactive HTML/SVG visualization inline in the chat, rendered live as part of your answer.

        Call this for anything the user should SEE rather than read: charts, diagrams, dashboards, flowcharts,
        interactive explainers, simulators, comparison tables, timelines, maps, UI mockups. Use it when the user
        asks to "show", "draw", "visualize", "chart", "map out" or "explain visually", and whenever a picture
        carries the idea better than a paragraph.

        Read the `visualize` skill before your first call in a conversation. Required twice over: it defines the
        fragment format, the design tokens, and the exact library URLs that work here.

        `widget_code` is an HTML/SVG fragment - not a document. Order it so content is useful immediately:
        `<style>` first (optional), then the visible markup, then `<script>` last. Never wrap it in
        ```html fences, never include <!DOCTYPE>, <html>, <head> or <body>.

        :param title: Short title shown in the chat and used as the export filename. Sentence case, 2-6 words.
        :param widget_code: The HTML/SVG fragment (up to 200 kB). Inline CSS, inline SVG, CDN <script src> and inline <script> all work. Use the design tokens (var(--color-text-primary), .card, .c-teal, ...) instead of hard-coded colors so it matches light and dark mode.
        :return: Status of the render. If it reports an error, fix `widget_code` and call again.
        """
        errors = []
        if not widget_code or not widget_code.strip():
            errors.append("widget_code is empty")
        code = normalize_fragment(widget_code)
        if not code:
            errors.append("widget_code is empty after removing an HTML document wrapper")
        code_bytes = len(code.encode("utf-8"))
        if code_bytes > MAX_WIDGET_BYTES:
            errors.append(f"widget_code is {code_bytes} bytes; the limit is {MAX_WIDGET_BYTES}. "
                          "Aggregate the data, drop the inline dataset, or split it into two visuals.")
        if errors:
            return {"status": "error", "errors": errors, "hint": "Call show_widget again with a real fragment."}

        message_id = str(__message_id__ or "")
        retry_key = self._retry_key(message_id, __metadata__)
        theme, browser, follows_system = await self._detect_theme(__event_call__)
        level = self.valves.security_level
        html = build_document(
            code,
            title,
            theme=theme,
            security_level=level,
            message_id=message_id,
            toolbar=self.valves.show_toolbar,
            follows_system=follows_system,
        )

        check = await self._preflight(html, __event_call__ if browser else None)
        if not check.get("ok") and self._allow_retry(retry_key):
            return {
                "status": "error",
                "stage": "preflight",
                "errors": check.get("errors", [])[:6],
                "hint": (
                    "The visualization did not render in the browser. Fix the reported problem and call "
                    "show_widget again. Most common causes: a library not loaded before it was used, "
                    "a canvas without a sized wrapper, or an unclosed tag."
                ),
                "not_shown": True,
            }

        if check.get("ok"):
            self._clear_retries(retry_key)
        context = {
            "status": "ok",
            "rendered": True,
            "title": title,
            "mode": theme,
            "security_level": level,
            "bytes": len(code),
            "note": (
                "The visualization is visible to the user above this tool call. Do not repeat its markup or "
                "describe the source; interpret what it shows in the text around it."
            ),
        }
        if self.valves.preflight and check.get("skipped"):
            context["preflight"] = "skipped"
        issue = check.get("errors", [])
        if issue:
            context["shown_with_errors"] = issue[:4]
            context["hint"] = "It stayed visible but a script error was captured; offer to fix it if the user mentions it."
        return await self._deliver(html, title, context, __event_emitter__)

    async def show_chart(
        self,
        title: str,
        library: Literal["chartjs", "echarts", "plotly", "vega-lite", "mermaid"],
        spec: str | dict,
        height: int = 340,
        __event_call__=None,
        __event_emitter__=None,
        __message_id__=None,
        __metadata__=None,
    ):
        """
        Draw a chart or diagram from a declarative spec instead of hand-written JavaScript.

        Prefer this over show_widget for standard charts. You supply data and a spec; the tool handles sizing,
        theming, responsiveness and library loading. Nothing here can throw a JavaScript error, so it is the
        reliable path when a chart is all that is needed.

        Pick the library by what you need:
        - `chartjs` - one or two series, bar/line/pie/doughnut/radar/scatter. Pass a Chart.js config object
          ({"type": "...", "data": {...}, "options": {...}}); colors are applied for you when omitted.
        - `echarts` - richer charts: heatmaps, sankey, treemap, gauge, radar, candlestick, big datasets.
          Pass an ECharts option object.
        - `plotly` - scientific/3D/statistical figures. Pass {"data": [...], "layout": {...}}.
        - `vega-lite` - the most literal route from a table to a chart: pass a Vega-Lite spec with
          {"data": {"values": [...]}, "mark": ..., "encoding": {...}}.
        - `mermaid` - flowcharts, sequence, class, state and ER diagrams from mermaid source text.

        :param title: Short title, sentence case.
        :param library: One of chartjs, echarts, plotly, vega-lite, mermaid.
        :param spec: JSON for the library's spec object, or raw mermaid source when library="mermaid".
        :param height: Plot height in CSS pixels, 180-900. Use ~260 for a small chart, 340 default, 480 for dashboards.
        :return: Status of the render; on error the message says what is wrong with the spec.
        """
        message_id = str(__message_id__ or "")
        retry_key = self._retry_key(message_id, __metadata__)
        try:
            height = 340 if isinstance(height, bool) else int(height)
        except (TypeError, ValueError):
            height = 340
        height = max(180, min(height, 900))
        if spec is None:
            spec = ""
        elif not isinstance(spec, str):
            # Some models send the spec as an object despite the string type.
            try:
                spec = json.dumps(spec)
            except (TypeError, ValueError):
                return {"status": "error", "stage": "spec",
                        "errors": ["spec must be a JSON string or a JSON-serialisable object"]}
        spec_bytes = len(spec.encode("utf-8"))
        if spec_bytes > MAX_SPEC_BYTES:
            return {
                "status": "error",
                "stage": "spec",
                "errors": [f"spec is {spec_bytes} bytes; the limit is {MAX_SPEC_BYTES}. Aggregate or sample."],
            }
        try:
            if library == "mermaid":
                if not (spec or "").strip():
                    raise ValueError("mermaid source is empty")
            else:
                parsed = json.loads(spec)
                if not isinstance(parsed, (dict, list)):
                    raise ValueError("spec must be a JSON object")
        except json.JSONDecodeError as exc:
            return {
                "status": "error",
                "stage": "spec",
                "errors": [f"spec is not valid JSON: {exc.msg} at line {exc.lineno} column {exc.colno}"],
                "hint": "Pass the spec as a JSON string with double quotes - not a JavaScript object literal.",
            }
        except ValueError as exc:
            return {"status": "error", "stage": "spec", "errors": [str(exc)]}

        theme, browser, follows_system = await self._detect_theme(__event_call__)
        try:
            html = build_library_document(
                library,
                spec,
                title,
                height=height,
                theme=theme,
                security_level=self.valves.security_level,
                message_id=message_id,
                toolbar=self.valves.show_toolbar,
                follows_system=follows_system,
            )
        except ValueError as exc:
            return {"status": "error", "stage": "library", "errors": [str(exc)]}

        check = await self._preflight(html, __event_call__ if browser else None)
        if not check.get("ok") and self._allow_retry(retry_key):
            return {
                "status": "error",
                "stage": "preflight",
                "errors": check.get("errors", [])[:6],
                "hint": "Simplify the spec or switch library, then call show_chart again.",
                "not_shown": True,
            }

        if check.get("ok"):
            self._clear_retries(retry_key)
        context = {
            "status": "ok",
            "rendered": True,
            "title": title,
            "library": library,
            "mode": theme,
            "height": height,
            "note": "Visible to the user. Interpret the chart in prose around this call; do not restate the data.",
        }
        return await self._deliver(html, title, context, __event_emitter__)
