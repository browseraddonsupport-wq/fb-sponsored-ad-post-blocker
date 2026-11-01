"""Builds tests/runner.html: content.js plus every fixture, run in one page.

Why a generated HTML file rather than a node test runner: content.js is a
content script that talks to a live DOM and the WebExtension API, and there is
no JS runtime on this machine anyway. A browser page is the only place it can
actually execute, and file:// cannot fetch the fixtures, so they are inlined.

Usage:  python tests/build.py   then open tests/runner.html in any browser.
"""
import io, json, os, glob, sys, subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def read(p):
    return io.open(os.path.join(ROOT, p), encoding="utf-8").read()

fixtures = []
for path in sorted(glob.glob(os.path.join(ROOT, "tests", "fixtures", "*.json"))):
    data = json.loads(io.open(path, encoding="utf-8").read())
    data["name"] = os.path.splitext(os.path.basename(path))[0]
    fixtures.append(data)

# Optional git ref: `python tests/build.py v1.1.52` tests that version's
# content.js instead of the working tree, writing runner-<ref>.html. Lets a
# regression be attributed to a release rather than argued about.
ref = sys.argv[1] if len(sys.argv) > 1 else None
if ref:
    src = subprocess.check_output(["git", "show", ref + ":content.js"], cwd=ROOT).decode("utf-8")
else:
    src = read("content.js")

html = """<!doctype html><meta charset="utf-8"><title>fbsb fixture tests</title>
<style>
 body{font:13px ui-monospace,Menlo,Consolas,monospace;margin:16px;background:#111;color:#ddd}
 .pass{color:#4ade80} .fail{color:#f87171} .why{color:#888;margin-left:2em}
 h1{font-size:15px} #sandbox{position:absolute;left:-99999px;top:0;width:1000px}
</style>
<h1>F.B. Sponsored/Ad Post Blocker — fixture tests</h1>
<pre id="out">running...</pre>
<div id="sandbox"></div>
<script>
// Minimal WebExtension stubs. The extension only needs storage + runtime here.
window.browser = {
  runtime: { getManifest: function(){ return { version: "fixture" }; },
             sendMessage: function(){ return Promise.resolve(); },
             onMessage: { addListener: function(){} } },
  // set() is backed by a real object, not a no-op: the in-feed marker writes
  // the page it just marked through it, and a stub that silently swallowed
  // that would let a broken write pass the suite.
  storage: { local: { get: function(d){ return Promise.resolve(Object.assign({}, d)); },
                      set: function(o){ Object.assign(window.__written, o); return Promise.resolve(); } },
             onChanged: { addListener: function(){} } }
};
window.__written = {};
// A page that is not being drawn runs no animation frames, and scheduleScan
// waits for one. With the harness in a background tab or a collapsed pane,
// every fixture that depends on a scheduled scan failed - and passed again once
// it was on screen. document.hidden does not always say so: an embedded pane
// can report "visible" and still draw nothing, and one frame that never came
// left the scan queue stuck with 1,678 roots in it. So race the frame against
// a short timer and run the callback once, on whichever comes first.
(function () {
  var raf = window.requestAnimationFrame.bind(window);
  window.requestAnimationFrame = function (cb) {
    var done = false;
    var run = function (t) { if (!done) { done = true; cb(t); } };
    raf(run);
    setTimeout(function () { run(performance.now()); }, 50);
    return 0;
  };
})();
window.__FIXTURES__ =FIXTURES_JSON;
</script>
<script>
CONTENT_JS
</script>
<script>
(function () {
  var out = document.getElementById("out");
  var sandbox = document.getElementById("sandbox");
  var NL = String.fromCharCode(10);
  // The sandbox is 1000px wide on purpose. Left to shrink-wrap its contents it
  // came out at feed-post width, which made it indistinguishable from a card -
  // so a document-wide sweep could select the sandbox itself, hide it, and
  // every fixture after that point sat inside a hidden container and "failed"
  // for a reason that had nothing to do with the fixture.
  // If content.js did not parse, nothing below is defined and the page sits on
  // "running..." forever - which looks exactly like an infinite loop and has
  // twice cost far longer to diagnose than the typo behind it.
  if (typeof scanRoot !== "function") {
    out.innerHTML = "<span class='fail'>ERROR</span>  content.js did not parse - " +
      "nothing is defined. Open the console on this page for the SyntaxError.";
    return;
  }

  var lines = [], pass = 0, fail = 0;

  // The marker goes on whatever findPostContainer returned - usually an
  // ANCESTOR of the card div, not the card itself. And getComputedStyle on a
  // descendant of a display:none element reports that descendant's own
  // display, never "none", so checking the card directly misses every real
  // hide. The first run of this harness failed all six hiding fixtures for
  // this reason while the extension was working correctly.
  //
  // Ask the question the user asks instead: is it still on screen?
  // Is the post still on screen? Asked of the post itself, not of whether a
  // hide marker exists somewhere inside it.
  //
  // This used to return true if ANY element in the fixture carried the
  // marker. So a post with only its picture hidden - name, text and reactions
  // all still showing - counted as hidden, and passed. That is exactly the bug
  // that reached the screen four times, and not one fixture could see it.
  function isGone(el) {
    var r = el.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) return true;
    if (getComputedStyle(el).visibility === "hidden") return true;
    return false;
  }

  // Three outcomes, not two. "hidden" means the whole post is gone. "partial"
  // means something inside it was hidden while the post still stands - never
  // right, whichever way the fixture expected. "visible" means nothing in it
  // was touched at all, which is what a false-positive guard has to prove.
  function outcome(host, card) {
    if (isGone(card)) return "hidden";
    return host.querySelector("[data-fbsb-hidden]") ? "partial" : "visible";
  }

  var i = 0;
  function next() {
    if (i >= window.__FIXTURES__.length) {
      lines.push("");
      lines.push((fail === 0 ? "ALL PASS" : fail + " FAILED") + "  (" + pass + " passed)");
      out.innerHTML = lines.join(NL);
      window.__RESULT__ = { pass: pass, fail: fail, text: lines.join(NL) };
      return;
    }
    var f = window.__FIXTURES__[i++];
    sandbox.innerHTML = "";

    // Portals live outside the card, as they do on the real page.
    if (f.portal) {
      var p = document.createElement("div");
      p.innerHTML = f.portal;
      document.body.appendChild(p);
    }

    // portalRemove reproduces the race Facebook actually runs: insert the
    // label, then empty and remove it in the SAME synchronous task, so that by
    // the time an async MutationObserver callback reads the added node its text
    // is already gone. Only the removal record still carries it.
    //
    // This one needs the real observer - the removal handling lives in its
    // callback - so the card is built one turn later, after the callback has
    // flushed. The observer is a microtask and fires fine in a hidden tab;
    // only scheduleScan's requestAnimationFrame does not.
    if (f.portalRemove) {
      var holder = document.createElement("div");
      holder.innerHTML = f.portalRemove;
      document.body.appendChild(holder);
      var span = holder.firstElementChild;
      span.textContent = "";
      holder.remove();
      setTimeout(function () { buildAndCheck(f); }, 0);
      return;
    }
    buildAndCheck(f);
  }

  // Everything that can throw, in one place, so buildAndCheck can report a
  // throw as a failed fixture instead of stopping the run.
  function driveFixture(f, host, card) {
    // Drive the same two steps the MutationObserver performs, rather than
    // waiting on it. scheduleScan defers through requestAnimationFrame, which
    // does not fire reliably in a background or hidden tab - the first runs of
    // this harness reported every fixture as "not hidden" for that reason
    // alone. This still exercises the real pipeline: cache, classify, resolve,
    // hide. What it does not cover is the observer's own wiring.
    if (f.portal) cacheLabelTargets(document.body);
    cacheLabelTargets(host);
    scanRoot(host);

    // The card was fine when we first saw it, and became an ad afterwards.
    // This is the ordering the live page actually runs and the one 1.1.70 got
    // wrong: a card is inserted with its byline label live, so the shape rule
    // correctly declines to hide it, and Facebook deletes that label a beat
    // later in a mutation whose target is no longer inside the card. Scanning
    // an UNRELATED root here is the point - if the fix only re-checked the
    // subtree that changed, it would still miss this, which is precisely how
    // the bug survived a passing suite.
    // Press "This is an ad" the way a person does: point at the post's
    // picture, then click the button that appears. Written for the
    // Renaissance Roofing report, where the click took the picture and left
    // the post - and where nothing else would have finished the job, because
    // a lead-form ad never links off Facebook and so the shape rule never
    // looks at it. A fixture that let the sweep hide the card as well proved
    // nothing: the first draft of it passed on the code it was written for.
    // "This is NOT an ad" the same way, on a post that is showing. `cardAfter`
    // then swaps in a fresh post from the same page - as a reload would, when
    // nothing remembers the click - so only the keep list can spare it.
    if (f.markAsAd || f.markNotAd || f.markerInside) {
      var pic = null, area = 0;
      host.querySelectorAll("img, video").forEach(function (m) {
        var mr = m.getBoundingClientRect();
        if (mr.width * mr.height > area) { area = mr.width * mr.height; pic = m; }
      });
      if (pic) {
        var pr = pic.getBoundingClientRect();
        pic.dispatchEvent(new MouseEvent("mouseover", {
          bubbles: true, clientX: pr.left + pr.width / 2, clientY: pr.top + pr.height / 2
        }));
        var bar = document.getElementById("fbsb-mark-bar");
        var btn = document.getElementById(f.markNotAd ? "fbsb-not-ad" : "fbsb-mark");
        // The bar, where there is one: since 1.1.90 the buttons sit in it and
        // only the bar is shown and hidden.
        var shown = bar ? bar.style.display !== "none" : btn && btn.style.display !== "none";
        // Where the buttons were placed, against the part of the picture that
        // is actually visible - the `.clip` frame cropping it. Read from the
        // bar's own top: the harness does not load content.css, so the bar is
        // not fixed-position here and its box says nothing.
        if (f.markerInside) {
          var clip = host.querySelector(".clip").getBoundingClientRect();
          var barTop = bar ? parseFloat(bar.style.top) : NaN;
          window.__markerOk = shown && barTop >= clip.top && barTop <= clip.bottom;
          window.__markerWhere = "buttons at " + Math.round(barTop) + ", picture visible from " + Math.round(clip.top);
        }
        if (btn && shown && (f.markAsAd || f.markNotAd)) btn.click();
      }
      if (f.cardAfter) {
        host.innerHTML = f.cardAfter;
        lastSweepAt = 0;
        scanRoot(host);
      }
    }

    // A viewer opening inside a card we already hid. Facebook builds the photo
    // and comment viewers out of nodes already on the page, so this is not
    // hypothetical - a user reported clicking into comments and getting a
    // blank screen. The hide has to let go, whatever earned it.
    if (f.dialogAfterHide) {
      var dialog = document.createElement("div");
      dialog.setAttribute("role", "dialog");
      dialog.textContent = "comments";
      (card || host).appendChild(dialog);
    }

    // The reference arriving late, on its own: the attribute is set once the
    // scans the card's insertion queued have run, and nothing is scanned after,
    // so only the observer can see it. Set any sooner and those queued scans
    // find it - which passed on the code that missed it live, where one ad's
    // came 20s after its "Ad" span. Needs `waitMs` past the delay.
    // `unrenderedWhileLate` names an element to take out of layout while the
    // reference arrives and put back after, as Facebook's feed column was when
    // a late reference hid the whole of it. Name one the extension does not
    // hide itself, or putting it back undoes the hide being tested.
    if (f.refLater) {
      setTimeout(function () {
        var unrendered = f.unrenderedWhileLate ? host.querySelector(f.unrenderedWhileLate) : null;
        if (unrendered) unrendered.style.display = "none";
        var later = host.querySelector("[data-late-ref]");
        if (later) later.setAttribute("aria-labelledby", later.getAttribute("data-late-ref"));
        if (unrendered) setTimeout(function () { unrendered.style.display = ""; }, 0);
      }, 150);
    }

    if (f.danglingAfterScan) {
      var late = host.querySelector("[data-late-ref]");
      if (late) late.setAttribute("aria-labelledby", late.getAttribute("data-late-ref"));
      lastSweepAt = 0; // the 500ms throttle is a cost control, not behaviour
      var elsewhere = document.createElement("div");
      document.body.appendChild(elsewhere);
      scanRoot(elsewhere);
    }

    // The placeholder's buttons, pressed as a person would, then every rule run
    // again - which is what the next scan does anyway. Show used to last only
    // until then: the label that hid the post was still there, and hid it again.
    // `reload` swaps in a fresh copy of the card, as a page reload does, so only
    // what was written to the keep list can spare it; assert with `check`, since
    // the card captured above is gone.
    if (f.clickShow || f.clickKeep) {
      var press = sandbox.querySelector(f.clickKeep ? ".fbsb-keep-btn" : ".fbsb-show-btn:not(.fbsb-keep-btn)");
      if (!press) throw new Error("no " + (f.clickKeep ? "keep" : "Show") + " button on the placeholder");
      press.click();
      if (f.reload) host.innerHTML = f.card;
      lastSweepAt = 0;
      scanRoot(host);
    }

    // A label that goes missing for a moment inside a post already hidden. The
    // text is blanked and restored in place - a change the observer does not
    // report - while something else is added to the post, which it does. That
    // addition makes the extension re-check the hide, and at that moment there
    // is no label: the ad is given back, and nothing used to look at it again.
    // Needs `waitMs` past the re-check.
    // Two rules settling on different elements of one post: `hideTwice` names
    // the order, and `placeholders` how many placeholders may result.
    if (f.hideTwice) {
      var inner = host.querySelector(".inner"), outer = host.querySelector(".outer");
      var order = f.hideTwice === "inner-first" ? [inner, outer] : [outer, inner];
      // As the shape rule hides: its re-check looks for what put the post
      // there, a link off Facebook, which a hide by fiat would not have.
      order.forEach(function (el) { if (!hiddenPosts.has(el)) hidePost(el, "sponsored", el, "shape"); });
    }

    // Something changes inside a post the shape rule hid - a video loading.
    // The sweep is held off, and so are the scans still queued from building
    // this card: either one re-hides the ad whatever the re-check decides, so
    // with them free to run this passed on the code it was written against.
    // The question is whether the hide is dropped in the first place.
    // One tick later, so the observer has queued those scans before they are
    // dropped.
    if (f.mutateAfterHide) {
      var inside = card || host;
      setTimeout(function () {
        pendingRoots.clear();
        inside.appendChild(document.createElement("div"));
        lastSweepAt = performance.now();
      }, 0);
    }

    if (f.labelBlinks) {
      var blink = host.querySelector("[data-blink]").firstChild;
      blink.data = "";
      (card || host).appendChild(document.createElement("div"));
      setTimeout(function () { blink.data = f.labelBlinks; }, 0);
    }

  }

  function buildAndCheck(f) {
    // isImplausiblyShallow discards any label within 10 levels of <body> as a
    // portal decoy, and a real feed post sits far deeper than that. Without
    // this nesting every fixture "fails" for a reason that has nothing to do
    // with the fixture - which is exactly what the first run of this harness
    // reported.
    var chain = sandbox;
    for (var n = 0; n < 16; n++) {
      var w = document.createElement("div");
      chain.appendChild(w);
      chain = w;
    }
    var host = document.createElement("div");
    host.innerHTML = f.card;
    chain.appendChild(host);

    // A second card-shaped element beside the fixture, so the bottom of the
    // chain looks like the feed: a container holding more than one post.
    // Without it the 16 nesting wrappers are indistinguishable from a card's
    // own wrappers - each holds exactly one child of the same width - and the
    // climb that expands a hide to the whole card walked straight out of the
    // fixture and into the harness. On the real page those wrappers belong to
    // the card; here they do not, and nothing said so.
    // Captured BEFORE the scan, and this matters. Setting style.display
    // re-serialises the whole style attribute, so "width:680px" comes back as
    // "width: 680px" with a space and this selector stops matching the very
    // element it was written for. The assertion then fell back to the outer
    // wrapper, the dialog hook appended to the wrong node, and a working fix
    // reported as a failure.
    var card = host.querySelector("[style*='width:680px']") || host.firstElementChild;

    var neighbour = document.createElement("div");
    neighbour.style.cssText = "width:680px;height:400px";
    neighbour.textContent = "a neighbouring post, so this container is a feed";
    chain.appendChild(neighbour);

    // Some rules are off by default - the shape-based one that can hide a real
    // post, for instance - so a fixture can switch them on for itself.
    //
    // Reset to defaults FIRST. Without it an override leaks into every later
    // fixture: the guard proving the shape rule is off by default was itself
    // run with the rule left on by the fixture before it, and failed.
    Object.assign(settings, DEFAULT_SETTINGS);
    // Which page the fixture is on. Reset every time, or a permalink set by
    // one fixture would silently spare every card in the ones after it.
    window.__FBSB_TEST_URL__ = f.url || null;
    window.__written = {};
    if (f.settings) Object.assign(settings, f.settings);

    // A throw in here used to stop the run dead: the page sat on "running..."
    // with no output and nothing in the console, which looks exactly like an
    // infinite loop and is a much worse thing to debug than a failing test.
    // An editing mistake that deleted a function definition cost several
    // minutes that way. Report it as a failure against the fixture that hit it.
    try {
      driveFixture(f, host, card);
    } catch (err) {
      fail++;
      lines.push("<span class='fail'>ERROR</span>  " + f.name + "   threw: " + err.message);
      out.innerHTML = lines.join(NL);
      next();
      return;
    }

    // Let the observer and the rAF-coalesced scan run, as they would live.
    setTimeout(function () {
      // A fixture may name the element whose fate it is about - for instance
      // one post among two, where the other is meant to be hidden.
      var target = f.check ? host.querySelector(f.check) : card;
      var got = f.check ? (isGone(target) ? "hidden" : "visible") : outcome(host, card);
      var ok = got === f.expect;
      // And, where it matters, what the click wrote down. The half-hide came
      // with an empty advertiser list: the page name was read from inside the
      // picture, which holds no link to the page.
      if (ok && f.recorded) {
        var written = (window.__written[f.recordedKey || "adPages"] || "");
        if (written.toLowerCase().indexOf(f.recorded.toLowerCase()) === -1) {
          ok = false;
          got += ", recorded " + JSON.stringify(written) + " not " + JSON.stringify(f.recorded);
        }
      }
      if (ok && f.placeholders !== undefined) {
        var count = sandbox.querySelectorAll(".fbsb-placeholder").length;
        var tracked = 0;
        hiddenPosts.forEach(function (info, el) { if (host.contains(el)) tracked++; });
        if (count !== f.placeholders || tracked !== f.placeholders) {
          ok = false;
          got += ", " + count + " placeholders, " + tracked + " hides tracked";
        }
      }
      // Who the placeholder says the hidden post is from.
      if (ok && f.placeholderSays !== undefined) {
        var who = sandbox.querySelector(".fbsb-ph-who");
        var said = who ? who.textContent : null;
        if (said !== f.placeholderSays) {
          ok = false;
          got += ", placeholder names " + JSON.stringify(said);
        }
      }
      if (ok && f.markerInside && !window.__markerOk) {
        ok = false;
        got += ", " + (window.__markerWhere || "buttons never shown");
      }
      // And what the click took off the other list: `cleared` names a list and
      // the page that must have been written out of it.
      if (ok && f.cleared) {
        for (var ck in f.cleared) {
          var after = window.__written[ck];
          if (after === undefined || after.toLowerCase().indexOf(f.cleared[ck].toLowerCase()) !== -1) {
            ok = false;
            got += ", " + ck + " still " + JSON.stringify(after === undefined ? settings[ck] : after);
          }
        }
      }
      if (ok) { pass++; } else { fail++; }
      lines.push((ok ? "<span class='pass'>PASS</span>" : "<span class='fail'>FAIL</span>") +
                 "  " + f.name + "   expected " + f.expect + ", got " + got);
      if (!ok) lines.push("<span class='why'>" + f.why + "</span>");
      out.innerHTML = lines.join(NL);
      next();
    }, f.waitMs || 120);
  }
  next();
})();
</script>
"""

# Three times now an escape sequence has been eaten on its way into
# content.js: a word-boundary escape twice, arriving as a literal backspace
# so the boundary matched nothing, and a newline escape once, arriving as a
# real line break that split a regex across two lines and stopped the whole
# file parsing. All three read correctly in an editor. Bytes do not lie, so
# check the bytes.
control = [(i, b) for i, b in enumerate(src.encode("utf-8"))
           if b < 32 and b not in (9, 10, 13)]
if control:
    where = ", ".join("byte %d = 0x%02x" % (i, b) for i, b in control[:5])
    raise SystemExit("content.js contains control characters (%s). An escape was "
                     "eaten - check the bytes, not the rendering." % where)


POPUP_SMOKE_TEMPLATE = """<style>%s</style>
%s
<script>
// Stubs, not mocks: each returns the shape popup.js expects and nothing more.
// storage is backed by a real object so the reveal toggle can be seen to
// persist, which is the behaviour worth checking.
// Seeded with every hide option ON, and get() deliberately slow. That is the
// race that wiped a user's settings in 1.1.82: typing into a text box before
// the stored values had loaded wrote the form's unticked defaults over all of
// them. With a fast stub the window never opens and the bug cannot be seen.
const store = { hideSponsored: true, hideSuggested: true, hideUnfollowed: true,
                hideAppBanner: true, hideUnlabeledAds: true };
window.chrome = {
  storage: { local: {
    get: (d) => new Promise((resolve) => setTimeout(() => resolve(Object.assign({}, d,
      Object.fromEntries(Object.entries(store).filter(([k]) => k in (d || {}))))), 200)),
    set: (o) => { Object.assign(store, o); return Promise.resolve(); }
  }},
  permissions: { contains: () => Promise.resolve(true), request: () => Promise.resolve(true) },
  tabs: {
    query: () => Promise.resolve([{ id: 1, url: "https://www.facebook.com/" }]),
    sendMessage: () => Promise.resolve({ version: "smoke", layout: "desktop", viewport: "1x1",
      bodyClass: "x", classified: 10, anchored: 9, hidden: 4, deferred: 0, pending: 0, reveals: 0,
      lateText: 0, rescued: 0, unlabeled: 2, released: 0, thresholds: "t", feed: "f",
      timing: { uptimeMs: 1000, scanMs: 1, scans: 1, elements: 1, observerMs: 1,
                observerCalls: 1, retryMs: 0, retryTicks: 0 },
      samples: [], unhidden: [], survey: { hidden: 4, visible: 1, dangling: 0, resolving: 1 },
      shapeHides: [{ who: "Fabletics -> /FableticsMen", why: "ts=no subj=1 perma=no",
                     links: ["/FableticsMen", "/l.php"] }],
      boot: "running" }),
    reload: () => {}
  },
  runtime: { sendMessage: () => Promise.resolve({ count: 4 }) }
};
window.__store = store;
</script>
<script>%s</script>
"""

# --- popup smoke page -------------------------------------------------------
# The fixture harness covers detection and never touches the popup, so popup
# regressions are invisible until someone opens it on a phone. This renders the
# real popup.html/css/js against stubbed extension APIs, which is enough to
# catch a broken selector, a listener wired to a missing element, or a panel
# that shows when it should not.
def write_popup_smoke():
    import re as _re
    phtml = io.open(os.path.join(ROOT, "popup", "popup.html"), encoding="utf-8").read()
    pcss = "".join(io.open(os.path.join(ROOT, "popup", f), encoding="utf-8").read()
                   for f in ("tokens.css", "popup.css"))
    pjs = io.open(os.path.join(ROOT, "popup", "popup.js"), encoding="utf-8").read()
    body = _re.search(r"<body>(.*)</body>", phtml, _re.S).group(1)
    body = body.replace('<script src="popup.js"></script>', "")
    page = POPUP_SMOKE_TEMPLATE % (pcss, body, pjs)
    io.open(os.path.join(ROOT, "tests", "popup-smoke.html"), "w",
            encoding="utf-8", newline="\n").write(page)


write_popup_smoke()

html = html.replace("FIXTURES_JSON", json.dumps(fixtures))
html = html.replace("CONTENT_JS", src)
io.open(os.path.join(ROOT, "tests", "runner-" + ref + ".html" if ref else "runner.html"), "w", encoding="utf-8", newline="\n").write(html)
print("wrote tests/runner%s.html  (%d fixtures)" % ("-" + ref if ref else "", len(fixtures)))
