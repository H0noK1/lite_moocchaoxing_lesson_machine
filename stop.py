"""优雅关闭刷课浏览器
1. 用 CDP 的 Browser.close 让 Edge 正常退出
2. 清掉浏览产生的缓存（Service Worker / Cache / 崩溃报告等），体积能压回去
不读取、不保存、不改写任何 cookie，登录信息原样保留。
"""
import json
import os
import shutil
import sys
import time
import urllib.request

from websocket import create_connection

CDP = "http://127.0.0.1:9222"

# 关闭后可以安全删除的缓存目录（不含登录数据）
CACHE_TARGETS = [
    "Default/Service Worker",
    "Default/Cache",
    "Default/Code Cache",
    "Default/GPUCache",
    "Default/DawnWebGPUCache",
    "Default/DawnGraphiteCache",
    "Default/blob_storage",
    "BrowserMetrics",
    "GPUPersistentCache",
    "ShaderCache",
    "GrShaderCache",
    "Crashpad",
    "component_crx_cache",
    "ProvenanceData",
    "ProvenanceDataAllowList",
    "ProvenanceDataTensors",
]


def _base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


BASE = _base_dir()
LOG = os.path.join(BASE, "daemon.log")


def log(msg):
    line = time.strftime("[%H:%M:%S] ") + str(msg)
    try:
        print(line, flush=True)
    except Exception:
        pass
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def dir_size(path):
    total = 0
    for root, dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except Exception:
                pass
    return total


def clean_cache():
    profile = os.path.join(BASE, "profile")
    if not os.path.isdir(profile):
        return
    freed = 0
    removed = 0
    for t in CACHE_TARGETS:
        p = os.path.join(profile, *t.split("/"))
        if not os.path.exists(p):
            continue
        sz = dir_size(p) if os.path.isdir(p) else os.path.getsize(p)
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
        log("已清理 %d 项缓存，释放 %.1f MB（登录数据未动）" % (removed, freed / 1024 / 1024))


def close_browser():
    try:
        v = json.loads(urllib.request.urlopen(CDP + "/json/version", timeout=4).read().decode())
    except Exception:
        log("浏览器未在运行（9222 无响应）")
        return False
    try:
        ws = create_connection(v["webSocketDebuggerUrl"], timeout=8)
        ws.send(json.dumps({"id": 1, "method": "Browser.close"}))
        time.sleep(1)
        ws.close()
        log("已请求浏览器正常退出")
        for _ in range(15):
            time.sleep(1)
            try:
                urllib.request.urlopen(CDP + "/json/version", timeout=2)
            except Exception:
                log("浏览器已退出")
                return True
        log("浏览器 15 秒内未退出")
        return False
    except Exception as e:
        log("关闭失败: %s" % e)
        return False


def main():
    closed = close_browser()
    if closed:
        # 留一点时间让文件句柄释放
        time.sleep(2)
        clean_cache()
        total = 0
        for root, dirs, files in os.walk(BASE):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except Exception:
                    pass
        log("当前文件夹占用 %.1f MB" % (total / 1024 / 1024))
    else:
        log("跳过缓存清理")


if __name__ == "__main__":
    main()
