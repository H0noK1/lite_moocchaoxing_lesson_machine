"""刷课浏览器 - 全 CDP 驱动守护
不依赖浏览器扩展（Edge 对命令行扩展有「首次放行、后续禁用」的策略，绕不过）。
所有动作都通过 CDP：
  - 视频暂停 -> Input.dispatchMouseEvent 点视频中心（isTrusted=true）
  - 视频播完 -> 解析目录，点下一节的真实坐标
"""
import json
import os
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
            if "studentstudy" not in url and "/mycourse/" not in url:
                continue

            try:
                conn = CDPConn(wsurl)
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
                    # ---- 暂停 -> 点视频 ----
                    elif v.get("paused") and not v.get("ended"):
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