"""每天抓取仓库 Issue 与评论，把有实质内容的反馈追加到 反馈台账.md。

无外部依赖，用 Actions 自带的 GITHUB_TOKEN 调 REST API。

V1.1（2026-12-09）修复与加固：
  1) 致命错误：NOISE 正则里的 "+1" 没转义，re.compile 直接抛
     "nothing to repeat at position 27"，脚本一 import 就死，
     所以 feedback-ledger 每次运行 4~11 秒就红，台账永远是"尚无反馈"。
     现改为 \\+1，并把整段噪声词收敛成白名单。
  2) 议题列表原来只取第一页（100 条），改为按页翻到空页为止。
  3) 跳过机器人账号（github-actions / dependabot 等）与纯链接、纯表情评论。
  4) 去掉 HTML 注释、图片语法后再判断"是否有实质内容"。
  5) API 出错时打印 HTTP 状态并退出 1，不再静默吞掉。
  6) 同一轮按 URL 去重、只取最近 MAX_ROWS 条，按时间正序落表，避免一次灌满。
  7) 删除从未使用的 STRONG_FILE。
"""
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

REPO = os.environ.get("REPO", "kjz197997/intraday-t-rules")
TOKEN = os.environ.get("GH_TOKEN", "")
LEDGER = "反馈台账.md"
API = "https://api.github.com"
CST = timezone(timedelta(hours=8))
MAX_ROWS = 40          # 单轮最多追加多少行，防止第一次跑把整屏灌满
MAX_PAGES = 5          # 议题最多翻 5 页（500 条）

# 纯附和/无信息量的短评论，不进台账
NOISE = re.compile(r"^\s*(\+|顶|支持|同意|已阅|mark|up|\+1|nice|good job|lgtm|same|同上)\s*$", re.I)
HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
IMG_MD = re.compile(r"!\[[^\]]*\]\([^)]*\)")
LINK_ONLY = re.compile(r"^\s*(<[^>]+>|https?://\S+)\s*$", re.I)
BOT_LOGIN = re.compile(r"(bot|github-actions|dependabot|renovate)", re.I)


def api(path):
    if not TOKEN:
        sys.exit("GH_TOKEN 未设置，无法访问 GitHub API")
    req = urllib.request.Request(API + path, headers={
        "Authorization": "Bearer " + TOKEN,
        "Accept": "application/vnd.github+json",
        "User-Agent": "feedback-bot",
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        sys.stderr.write("GitHub API %s -> HTTP %s\n" % (path, e.code))
        raise


def clean(t, n=220):
    t = HTML_COMMENT.sub(" ", t or "")
    t = IMG_MD.sub(" ", t)
    t = re.sub(r"\s+", " ", t).strip()
    t = t.replace("|", "｜").replace("\r", " ").replace("\n", " ")
    return t[:n] + ("…" if len(t) > n else "")


def meaningful(text):
    t = HTML_COMMENT.sub(" ", text or "")
    t = IMG_MD.sub(" ", t).strip()
    if len(t) < 8:
        return False
    if NOISE.match(t):
        return False
    if LINK_ONLY.match(t):
        return False
    return True


def list_issues():
    out = []
    for page in range(1, MAX_PAGES + 1):
        items = api("/repos/%s/issues?state=all&per_page=100&page=%d"
                    "&sort=created&direction=desc" % (REPO, page))
        if not items:
            break
        out.extend(items)
        if len(items) < 100:
            break
    return out


def collect():
    rows = []
    seen_url = set()
    for it in list_issues():
        if "pull_request" in it:                    # PR 不是反馈
            continue
        user = (it.get("user") or {}).get("login", "")
        if BOT_LOGIN.search(user):
            continue
        num = it["number"]
        title = it.get("title", "")
        created = it.get("created_at", "")
        if meaningful(it.get("body", "")):
            rows.append({"num": num, "title": title, "url": it["html_url"],
                         "kind": "议题", "body": clean(it.get("body", "")),
                         "created": created})
            seen_url.add(it["html_url"])
        try:
            comments = api("/repos/%s/issues/%d/comments?per_page=100" % (REPO, num))
        except Exception as e:                       # 单条评论失败不影响整体
            sys.stderr.write("跳过 #%d 评论：%s\n" % (num, e))
            comments = []
        for c in comments:
            url = c.get("html_url", "")
            if not url or url in seen_url:
                continue
            if BOT_LOGIN.search((c.get("user") or {}).get("login", "")):
                continue
            if not meaningful(c.get("body", "")):
                continue
            seen_url.add(url)
            rows.append({"num": num, "title": title, "url": url, "kind": "评论",
                         "body": clean(c.get("body", "")),
                         "created": c.get("created_at", "")})
    rows.sort(key=lambda r: r["created"] or "")
    return rows


def main():
    today = datetime.now(CST).strftime("%Y-%m-%d")
    rows = collect()
    if not rows:
        print("no meaningful feedback")
        return 0
    try:
        with open(LEDGER, encoding="utf-8") as f:
            old = f.read()
    except FileNotFoundError:
        old = ("# 反馈台账（自动回填）\n\n"
               "| 抓取日期 | 来源 | 反馈要点 | 我的判断/处理 |\n|---|---|---|---|\n")
    add = []
    for r in rows:
        if r["url"] in old:
            continue
        add.append("| %s | [#%s](%s) %s · %s | %s | 待人工判断 |"
                   % (today, r["num"], r["url"], r["kind"],
                      clean(r["title"], 40), r["body"]))
    add = add[-MAX_ROWS:]
    if not add:
        print("no new feedback to append")
        return 0
    with open(LEDGER, "w", encoding="utf-8", newline="\n") as f:
        f.write(old.rstrip() + "\n" + "\n".join(add) + "\n")
    print("appended %d rows" % len(add))
    return 0


if __name__ == "__main__":
    sys.exit(main())
