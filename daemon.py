"""刷课浏览器 - 全 CDP 驱动守护
不依赖浏览器扩展（Edge 对命令行扩展有「首次放行、后续禁用」的策略，绕不过）。
所有动作都通过 CDP：
  - 视频暂停 -> Input.dispatchMouseEvent 点视频中心（isTrusted=true）
  - 视频播完 -> 解析目录，点下一节的真实坐标
"""
import json
import os
import random
import shutil
import sys
import time
import urllib.request

from websocket import create_connection

CDP = "http://127.0.0.1:9222"


def _base_dir():
    # PyInstaller onefile unpacks to a temp dir, so __file__ is useless there.
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


BASE = _base_dir()
LOG = os.path.join(BASE, "daemon.log")

CONF = {
    "watch_pct": 0.91,      # 播放到 91% 即跳下一节
    "click_gap": 2.5,       # 同一坐标的最短点击间隔（秒）
    "jump_gap": 5.0,        # 两次跳章的最短间隔
    "poll": 2.0,
}


def log(msg):
    line = time.strftime("[%H:%M:%S] ") + str(msg)
    try:
        print(line, flush=True)
    except Exception:
        pass
    try:
        if os.path.exists(LOG) and os.path.getsize(LOG) > 2_000_000:
            os.remove(LOG)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


# 关闭后可安全删除的缓存目录（不含登录数据）
CACHE_TARGETS = [
    "Default/Service Worker", "Default/Cache", "Default/Code Cache",
    "Default/GPUCache", "Default/DawnWebGPUCache", "Default/DawnGraphiteCache",
    "Default/blob_storage", "BrowserMetrics", "GPUPersistentCache",
    "ShaderCache", "GrShaderCache", "Crashpad", "component_crx_cache",
    "ProvenanceData", "ProvenanceDataAllowList", "ProvenanceDataTensors",
]


def nudge_mouse(conn, rect, tag):
    """在视频区域内发送真实鼠标移动，应对「一段时间没动就判定离开」的检测"""
    try:
        x = int(rect.get("x", 0)) + random.randint(-15, 15)
        y = int(rect.get("y", 0)) + random.randint(-15, 15)
        conn.call("Input.dispatchMouseEvent", {
            "type": "mouseMoved", "x": max(1, x), "y": max(1, y), "button": "none"
        })
        return True
    except Exception:
        return False


def user_just_acted(ts_ms, window_sec=3):
    """用户最近有没有动过鼠标/键盘，动过就别去恢复播放"""
    if not ts_ms:
        return False
    return (time.time() * 1000 - float(ts_ms)) < (window_sec * 1000)


def _dir_size(path):
    total = 0
    for root_dir, _dirs, files in os.walk(path):
        for fn in files:
            try:
                total += os.path.getsize(os.path.join(root_dir, fn))
            except Exception:
                pass
    return total


def clean_cache():
    """浏览器已退出时清掉缓存回升的体积，登录数据不动"""
    profile = os.path.join(BASE, "profile")
    if not os.path.isdir(profile):
        return
    freed = 0
    removed = 0
    for t in CACHE_TARGETS:
        p = os.path.join(profile, *t.split("/"))
        if not os.path.exists(p):
            continue
        sz = _dir_size(p) if os.path.isdir(p) else 0
        try:
            if os.path.isdir(p):
                shutil.rmtree(p, ignore_errors=True)
            else:
                os.remove(p)
        except Exception:
            continue
        if not os.path.exists(p):
            freed += sz
            removed += 1
    if removed:
        log("已清理 %d 项缓存，释放 %.1f MB（登录数据保留）" % (removed, freed / 1024 / 1024))
    total = 0
    for root_dir, _dirs, files in os.walk(BASE):
        for fn in files:
            try:
                total += os.path.getsize(os.path.join(root_dir, fn))
            except Exception:
                pass
    log("当前文件夹占用 %.1f MB" % (total / 1024 / 1024))


def load_conf():
    """从同目录 config.json 覆盖默认值。改参数不必重新打包。"""
    path = os.path.join(BASE, "config.json")
    if not os.path.exists(path):
        return
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            user = json.load(f)
        applied = []
        for k, v in user.items():
            if k in CONF:
                CONF[k] = v
                applied.append("%s=%s" % (k, v))
        if applied:
            log("已应用 config.json: " + ", ".join(applied))
    except Exception as e:
        log("config.json 读取失败，沿用默认值: %s" % e)


# ---------- 注入到页面的防暂停脚本 ----------
# 通过 Page.addScriptToEvaluateOnNewDocument 在 document_start 注入，
# 早于页面自己的脚本，因此能拦住 mouseleave / blur / visibilitychange 的注册。
GUARD_JS = r"""
(function(){
  if (window.__cxGuard) return;
  window.__cxGuard = 1;
  window.__cxLastGesture = 0;

  function pin(proto, prop, val){
    try { Object.defineProperty(proto, prop, {get: function(){return val}, configurable:true}); } catch(e){}
  }
  pin(Document.prototype, 'hidden', false);
  pin(Document.prototype, 'visibilityState', 'visible');
  pin(Document.prototype, 'webkitHidden', false);
  pin(Document.prototype, 'webkitVisibilityState', 'visible');
  try { Document.prototype.hasFocus = function(){ return true; }; } catch(e){}

  var BLOCK = ['visibilitychange','webkitvisibilitychange','blur','pagehide',
               'mouseleave','mouseout','pointerleave','pointerout','focusout'];
  var origAdd = EventTarget.prototype.addEventListener;
  EventTarget.prototype.addEventListener = function(type, fn, opt){
    try {
      if (BLOCK.indexOf(String(type).toLowerCase()) >= 0) return;
    } catch(e){}
    return origAdd.apply(this, arguments);
  };

  function markGesture(){ window.__cxLastGesture = Date.now(); }
  ['pointerdown','mousedown','touchstart','keydown','click'].forEach(function(t){
    try { origAdd.call(document, t, markGesture, true); } catch(e){}
  });

  // 有些播放器不走 addEventListener，而是直接给 onxxx 赋值，这里一并堵住
  ['onmouseout','onmouseleave','onblur','onvisibilitychange','onpagehide',
   'onfocusout','onpointerleave','onpointerout'].forEach(function(prop){
    try {
      Object.defineProperty(window, prop, {
        set: function(){}, get: function(){ return null; }, configurable: true
      });
    } catch(e){}
    try {
      Object.defineProperty(document, prop, {
        set: function(){}, get: function(){ return null; }, configurable: true
      });
    } catch(e){}
  });

  var origPause = HTMLMediaElement.prototype.pause;
  HTMLMediaElement.prototype.pause = function(){
    // 非用户操作触发的暂停直接吞掉
    if (this.tagName === 'VIDEO' && Date.now() - window.__cxLastGesture > 1500) return;
    this.__userPaused = 1;
    return origPause.apply(this, arguments);
  };
  var origPlay = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function(){
    this.__userPaused = 0;
    return origPlay.apply(this, arguments);
  };
})();
"""


def _build_inject_all():
    code_lit = json.dumps(GUARD_JS)
    return """(function(){
  var code = %s;
  var n = 0;
  function walk(win, d){
    if (d > 6) return;
    try {
      if (!win.__cxGuard) { win.eval(code); n++; }
    } catch(e) {}
    var doc;
    try { doc = win.document } catch(e) { return; }
    if (!doc) return;
    var fs = [];
    try { fs = doc.getElementsByTagName('iframe') } catch(e){}
    for (var k = 0; k < fs.length; k++) {
      var cw = null;
      try { cw = fs[k].contentWindow } catch(e){}
      if (cw) walk(cw, d + 1);
    }
  }
  walk(window.top || window, 0);
  return n;
})()""" % code_lit


INJECT_ALL_JS = _build_inject_all()

# 已注册注入的 target，避免重复注册
_injected_targets = set()
_focus_targets = set()


def enable_focus_emulation(conn, target_id):
    """让页面始终认为窗口处于激活状态，即使浏览器在后台或窗口失焦"""
    if target_id in _focus_targets:
        return
    try:
        conn.call("Emulation.setFocusEmulationEnabled", {"enabled": True})
        _focus_targets.add(target_id)
        log("已启用焦点模拟")
    except Exception as e:
        log("焦点模拟失败: %s" % e)


def ensure_guard(conn, target_id):
    """给页面装上防暂停脚本。
    关键：addScriptToEvaluateOnNewDocument 只对**之后加载**的文档生效。
    当前这个文档里播放器的监听器早就绑好了，evaluate 补一脚也拦不住已有的，
    所以注册完必须 reload 一次，让脚本从 document_start 就开始跑（与扩展等价）。"""
    if target_id in _injected_targets:
        return
    try:
        conn.call("Page.enable")
        conn.call("Page.addScriptToEvaluateOnNewDocument", {"source": GUARD_JS})
        _injected_targets.add(target_id)
        log("已注册防暂停脚本（主文档）")
    except Exception as e:
        log("注册防暂停脚本失败: %s" % e)


def inject_all_frames(conn):
    """addScriptToEvaluateOnNewDocument 只覆盖主 frame，
    视频却在第 3 层 iframe 里，所以每轮都往各 frame 补一次。"""
    try:
        r = conn.call("Runtime.evaluate", {"expression": INJECT_ALL_JS, "returnByValue": True})
        n = (r.get("result") or {}).get("result", {}).get("value")
        if n and int(n) > 0:
            log("已向 %d 个 frame 注入防护" % int(n))
        return n
    except Exception:
        return 0


# ---------- 页面内执行的侦察脚本 ----------
PROBE_JS = r"""
(function(){
  function absRect(el, win){
    var r = el.getBoundingClientRect();
    var left = r.left, top = r.top;
    var w = win, guard = 0;
    while (w && w !== window.top && guard++ < 10){
      var f = null;
      try { f = w.frameElement; } catch(e){ break; }
      if (!f) break;
      var fr = f.getBoundingClientRect();
      left += fr.left; top += fr.top;
      w = w.parent;
    }
    return {x: Math.round(left + r.width/2), y: Math.round(top + r.height/2),
            w: Math.round(r.width), h: Math.round(r.height),
            left: Math.round(left), top: Math.round(top)};
  }

  /* ---- 视频 ---- */
  var videos = [];
  function walk(win, depth){
    if (depth > 6) return;
    var doc;
    try { doc = win.document; } catch(e){ return; }
    if (!doc) return;
    try {
      var vs = doc.getElementsByTagName('video');
      for (var i=0;i<vs.length;i++){
        var v = vs[i];
        videos.push({paused: v.paused, ended: v.ended, rs: v.readyState,
                     t: Math.round(v.currentTime||0),
                     d: (isFinite(v.duration)?Math.round(v.duration):-1),
                     rect: absRect(v, win)});
      }
    } catch(e){}
    try {
      var fs = doc.getElementsByTagName('iframe');
      for (var k=0;k<fs.length;k++){
        var cw = null; try { cw = fs[k].contentWindow; } catch(e){}
        if (cw) walk(cw, depth+1);
      }
    } catch(e){}
  }
  walk(window.top || window, 0);

  /* ---- 章节目录（只在顶层文档里找）---- */
  var topDoc = (function(){ try { return window.top.document; } catch(e){ return document; } })();
  var SEL = ['[onclick*="getTeacherAjax"]', '.posCatalog_select', '#mainid li',
             '.chapter_item', '[data-chapterid]', '.catalog_points'];
  function collect(sel){
    var list;
    try { list = topDoc.querySelectorAll(sel); } catch(e){ return []; }
    var out = [], seen = {};
    for (var i=0;i<list.length;i++){
      var el = list[i];
      var blob = (el.getAttribute('onclick')||'') + ' ' + (el.id||'') + ' ' +
                 (el.getAttribute('href')||'') + ' ' + (el.getAttribute('data-chapterid')||'');
      var m = blob.match(/(\d{8,})/);
      if (!m) continue;
      var id = m[1];
      if (seen[id]) continue;
      seen[id] = 1;
      var txt = (el.textContent||'').replace(/\s+/g,' ').trim().slice(0,30);
      var cls = String(el.className||'');
      var iconCls = '';
      try { var ic = el.querySelector('[class*="icon"], i, em'); if (ic) iconCls = String(ic.className||''); } catch(e){}
      // 分类
      var kind = 'unknown';
      if (/测验|测试|作业|考试|讨论|投票|问卷|签到|练习|章节检测|实验|互评|抢答|直播|公告/.test(txt)) kind = 'skip';
      else if (/icon_(video|audio|word|ppt|pdf|book|music|excel)/i.test(iconCls) ||
               /视频|音频|文档|阅读|PPT|课件|电子书|图书|资料|附件/i.test(txt)) kind = 'media';
      else if (/^(\d+\s+[^\d]|第[一二三四五六七八九十百零\d]+[章讲]|专题[一二三四五六七八九十\d]+|模块[一二三四五六七八九十\d]+)/.test(txt)) kind = 'title';
      var active = /active|selected|current|cur\b|on\b/i.test(cls + ' ' + String((el.parentNode||{}).className||''));
      out.push({id: id, text: txt, kind: kind, active: active, rect: absRect(el, window.top)});
    }
    return out;
  }
  var chapters = [];
  for (var s=0;s<SEL.length;s++){
    var got = collect(SEL[s]);
    if (got.length >= 2) { chapters = got; break; }
  }

  var m2 = String(location.href).match(/chapterId=(\d+)/);
  if (!m2) { try { m2 = String(window.top.location.href).match(/chapterId=(\d+)/); } catch(e){} }

  return JSON.stringify({
    url: String(location.href).slice(0,100),
    lastGesture: window.__cxLastGesture || 0,
    video: videos.length ? videos[0] : null,
    videoCount: videos.length,
    chapters: chapters,
    chapterId: m2 ? m2[1] : null
  });
})()
"""


class CDPConn:
    def __init__(self, url):
        self.ws = create_connection(url, timeout=10)
        self.mid = 0

    def call(self, method, params=None):
        self.mid += 1
        payload = {"id": self.mid, "method": method}
        if params:
            payload["params"] = params
        self.ws.send(json.dumps(payload))
        while True:
            r = json.loads(self.ws.recv())
            if r.get("id") == self.mid:
                return r

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


def list_pages():
    with urllib.request.urlopen(CDP + "/json/list", timeout=5) as r:
        return [t for t in json.loads(r.read().decode()) if t.get("type") == "page"]


def real_click(conn, x, y):
    conn.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y, "button": "none"})
    time.sleep(0.03)
    conn.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
    time.sleep(0.06)
    conn.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})


def pick_next(chapters, current_id):
    """从当前章节往后找第一个可跳的节点"""
    idx = -1
    for i, c in enumerate(chapters):
        if c["id"] == current_id:
            idx = i
            break
    if idx < 0:
        for i, c in enumerate(chapters):
            if c.get("active"):
                idx = i
                break
    if idx < 0:
        return None, "定位不到当前章节"

    titles = []
    for i in range(idx + 1, len(chapters)):
        c = chapters[i]
        if c["kind"] == "skip":
            continue
        if c["kind"] == "title":
            titles.append(c)
            continue
        return c, None
    if titles:
        return titles[0], "只剩章标题"
    return None, "后面没有可跳节点"


def main():
    load_conf()
    log("=" * 60)
    log("CDP 全驱动守护启动（不依赖扩展）")
    ok = False
    for _ in range(60):
        try:
            list_pages()
            ok = True
            break
        except Exception:
            time.sleep(1)
    if not ok:
        log("9222 不可用，退出")
        return
    log("已连接 9222")

    last_click = {}
    last_move = {}
    last_jump = {}
    last_state = {}
    fail_count = 0

    while True:
        try:
            pages = list_pages()
        except Exception as e:
            fail_count += 1
            if fail_count == 1:
                log("浏览器没有响应，可能在启动中或已经关闭，等待 ...")
            if fail_count >= 5:
                log("浏览器已关闭，开始清理缓存")
                clean_cache()
                log("守护退出")
                return
            time.sleep(3)
            continue

        for t in pages:
            url = t.get("url", "") or ""
            wsurl = t.get("webSocketDebuggerUrl")
            if not wsurl or "chaoxing" not in url:
                continue

            try:
                conn = CDPConn(wsurl)
                # 所有学习通页面都装防暂停脚本，进课程前就准备好
                ensure_guard(conn, t.get("id"))
                enable_focus_emulation(conn, t.get("id"))
                inject_all_frames(conn)

                if "studentstudy" not in url and "/mycourse/" not in url:
                    conn.close()
                    continue

                r = conn.call("Runtime.evaluate", {"expression": PROBE_JS, "returnByValue": True})
                val = r.get("result", {}).get("result", {}).get("value")
                if not val:
                    conn.close()
                    continue
                d = json.loads(val)
                now = time.time()

                v = d.get("video")
                chs = d.get("chapters") or []
                cur = d.get("chapterId")

                if v:
                    rect = v.get("rect") or {}
                    dur = v.get("d") or -1
                    ct = v.get("t") or 0
                    pct = (ct / dur) if dur > 0 else 0

                    st = (round(pct, 2), v.get("paused"))
                    if last_state.get(t.get("id")) != st:
                        last_state[t.get("id")] = st
                        log("视频 %s/%s (%.0f%%) paused=%s rs=%s 章节=%s" % (
                            ct, dur, pct * 100, v.get("paused"), v.get("rs"), cur))

                    # ---- 保活：定期在视频区域内发真实鼠标移动 ----
                    if not v.get("paused") and rect.get("w", 0) >= 20:
                        mk = t.get("id")
                        if now - last_move.get(mk, 0) > 3:
                            last_move[mk] = now
                            nudge_mouse(conn, rect, "alive")

                    # ---- 播放结束 -> 跳章 ----
                    finished = v.get("ended") or (dur > 0 and pct >= CONF["watch_pct"])
                    if finished and chs:
                        if now - last_jump.get(cur, 0) > CONF["jump_gap"]:
                            nxt, why = pick_next(chs, cur)
                            if nxt:
                                nx = nxt["rect"]["x"]
                                ny = nxt["rect"]["y"]
                                log(">>> 跳章 -> %s (%s) 坐标(%s,%s)%s" % (
                                    nxt["id"], nxt["text"][:20], nx, ny,
                                    ("  [" + why + "]") if why else ""))
                                real_click(conn, nx, ny)
                                last_jump[cur] = now
                                time.sleep(3)
                            else:
                                log("无下一节：%s" % why)
                                last_jump[cur] = now
                    # ---- 暂停 -> 点视频（用户刚手动暂停的不打扰）----
                    elif v.get("paused") and not v.get("ended") and not user_just_acted (d.get("lastGesture") or 0):
                        w, h = rect.get("w", 0), rect.get("h", 0)
                        if w >= 20 and h >= 20:
                            key = (t.get("id"), rect.get("x"), rect.get("y"))
                            if now - last_click.get(key, 0) > CONF["click_gap"]:
                                last_click[key] = now
                                log(">>> 点视频 (%s,%s) size=%sx%s" % (rect.get("x"), rect.get("y"), w, h))
                                real_click(conn, rect.get("x"), rect.get("y"))
                conn.close()
            except Exception:
                pass

        time.sleep(CONF["poll"])


if __name__ == "__main__":
    main()