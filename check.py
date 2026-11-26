#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Jira 变动巡检：Meng ZHENG / Lucia RUAN / Qian CHEN

每次运行：
  1) 拉取三人在 Jira 上「未关闭」的全部 ticket（当前状态快照）
  2) 和上一次运行保存的 state.json 对比
  3) 输出中文变动报告为 report.html；默认同时更新 state.json

用法：
  python3 check.py            # 巡检 + 更新基准
  python3 check.py --dry-run  # 只巡检，不更新基准（调试用）
  python3 check.py --baseline # 只看当前清单，不做对比、不更新基准
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import datetime

PEOPLE = ["Meng ZHENG", "Lucia RUAN", "Qian CHEN", "Liying KANG"]
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(BASE_DIR, "state.json")
FEISHU_WEBHOOK_FILE = os.path.join(BASE_DIR, "feishu_webhook.txt")
FEISHU_WEBHOOK_ENV = "JIRA_FEISHU_WEBHOOK"
JIRA_BASE = "https://jiranium-fashion-mdm.atlassian.net"
FIELDS = "key,summary,status,assignee,updated,priority,duedate,description,reporter,issuetype"

TWG = shutil.which("twg") or os.path.expanduser("~/.local/bin/twg")


# ---------- twg 调用 ----------

def _run_query(jql, first=100, max_pages=20):
    issues, cursor = [], None
    for _ in range(max_pages):
        cmd = [TWG, "jira", "workitem", "query", "--jql", jql,
               "--fields", FIELDS, "--first", str(first), "-o", "json"]
        if cursor:
            cmd += ["--after", cursor]
        p = subprocess.run(cmd, capture_output=True, text=True)
        if p.returncode != 0:
            raise RuntimeError("twg 查询失败：%s\n%s" % (jql, (p.stderr or p.stdout)[:600]))
        try:
            payload = json.loads(p.stdout)
        except json.JSONDecodeError:
            raise RuntimeError("twg 输出不是 JSON：%s" % p.stdout[:600])
        page = payload.get("data", {}).get("issues") or []
        issues.extend(page)
        info = payload.get("pageInfo") or {}
        cursor = info.get("nextCursor")
        if not info.get("hasNextPage") or not cursor:
            break
    return issues


# ---------- 字段处理 ----------

def adf_text(node):
    """把 Jira 富文本(ADF)压成纯文本，用于比对内容有没有改。"""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return " ".join(adf_text(x) for x in node)
    if isinstance(node, dict):
        if node.get("type") == "text":
            return node.get("text", "")
        parts = [adf_text(node.get("content"))]
        if node.get("type") in ("paragraph", "heading", "listItem", "bulletList",
                                "orderedList", "tableRow", "codeBlock", "blockquote"):
            parts.append("\n")
        return "".join(parts)
    return ""


def norm(s):
    return " ".join((s or "").split())


def to_ticket(issue):
    desc = norm(adf_text(issue.get("description")))
    assignee = (issue.get("assignee") or {}).get("displayName") or ""
    return {
        "key": issue.get("key", ""),
        "summary": norm(issue.get("summary")),
        "status": (issue.get("status") or {}).get("name", "") or "",
        "status_category": ((issue.get("status") or {}).get("statusCategory") or {}).get("name", "") or "",
        "assignee": assignee,
        "priority": (issue.get("priority") or {}).get("name", "") or "",
        "duedate": issue.get("duedate") or "",
        "updated": issue.get("updated") or "",
        "desc_sha": hashlib.sha256(desc.encode("utf-8")).hexdigest()[:16],
        "desc_len": len(desc),
        "url": issue.get("url", ""),
    }


def load_state():
    if not os.path.exists(STATE_PATH):
        return None
    with open(STATE_PATH, encoding="utf-8") as f:
        return json.load(f)


def save_state(state):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE_PATH)


def jira_url(key):
    return "https://jiranium-fashion-mdm.atlassian.net/browse/%s" % key


# ---------- HTML 报告 ----------

CSS = """
<style>
  * { margin: 0; padding: 0; box-sizing: border-box; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
    background: #f5f5f5; color: #172b4d; padding: 32px 24px 64px; line-height: 1.6;
  }
  .wrap { max-width: 760px; margin: 0 auto; }
  h1 { font-size: 22px; margin-bottom: 20px; display: flex; align-items: center; gap: 10px; }
  h1 span { font-size: 13px; color: #6b778c; font-weight: normal; margin-left: auto; }
  .meta { font-size: 13px; color: #6b778c; margin-bottom: 28px; }
  .section { background: #fff; border-radius: 8px; padding: 20px 24px; margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.08); }
  .section h2 { font-size: 17px; margin-bottom: 14px; }
  .row { display: flex; align-items: flex-start; gap: 10px; padding: 8px 0; }
  .row + .row { border-top: 1px solid #eee; }
  .icon { font-size: 16px; min-width: 24px; text-align: center; }
  .detail { flex: 1; font-size: 14px; }
  .detail .change { font-size: 12px; color: #6b778c; margin-top: 2px; }
  a.btn {
    display: inline-block; padding: 4px 10px; font-size: 12px; font-weight: 600;
    color: #0052cc; background: #deebff; border-radius: 3px; text-decoration: none;
    white-space: nowrap;
  }
  a.btn:hover { background: #b3d4ff; }
  .empty { font-size: 14px; color: #6b778c; padding: 12px 0; }
  .summary { font-size: 13px; color: #6b778c; margin-top: 20px; padding: 10px 16px; background: #fff; border-radius: 6px; }
  .removed .detail { color: #6b778c; }
  .removed .detail .change { color: #8993a4; }
  .pri {
    display: inline-block; padding: 1px 6px; border-radius: 3px;
    font-size: 11px; font-weight: 600; margin-right: 6px; vertical-align: 1px;
  }
  .pri-highest { background: #ffebe6; color: #bf2600; }
  .pri-high { background: #fff0b3; color: #974f0c; }
  .pri-medium { background: #e3fcef; color: #006644; }
  .pri-low { background: #f4f5f7; color: #6b778c; }
  .status { font-size: 12px; color: #6b778c; }
  .stat-line { font-size: 12px; color: #6b778c; margin-bottom: 12px; }
  .overdue { color: #bf2600; font-weight: 600; }
</style>
"""


def html_escape(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def ticket_button(t):
    url = t.get("url") or jira_url(t["key"])
    key = html_escape(t["key"])
    summary = html_escape(t["summary"] or "（无标题）")
    status = html_escape(t.get("status") or "")
    s = '<a class="btn" href="%s" target="_blank">%s</a> %s' % (url, key, summary)
    if status:
        s += ' <span style="color:#6b778c;font-size:12px;">（%s）</span>' % status
    return s


PRIORITY_ORDER = {"Highest": 0, "High": 1, "Medium": 2, "Low": 3}


def pri_class(t):
    p = (t.get("priority") or "").strip()
    return {"Highest": "pri-highest", "High": "pri-high",
            "Medium": "pri-medium", "Low": "pri-low"}.get(p, "pri-low")


def pri_rank(t):
    return PRIORITY_ORDER.get((t.get("priority") or "").strip(), 4)


def days_overdue(t):
    """截止日期已过的天数；无截止日期或格式异常返回 0。"""
    due = (t.get("duedate") or "").strip()
    if not due:
        return 0
    try:
        d = datetime.strptime(due[:10], "%Y-%m-%d")
    except ValueError:
        return 0
    delta = (datetime.now() - d).days
    return delta if delta > 0 else 0


def overdue_tickets(cur_open):
    """未关闭且截止日期已过的 ticket，按优先级、超期天数排序。"""
    out = [t for t in cur_open.values() if days_overdue(t) > 0]
    out.sort(key=lambda t: (pri_rank(t), -days_overdue(t)))
    return out


def workload_section(cur_open):
    """每人当前手上的全部未关闭 ticket（按优先级排序），让报告能一眼看到各自在做什么。"""
    parts = []
    for name in PEOPLE:
        mine = [t for t in cur_open.values() if person_of(t) == name]
        mine.sort(key=lambda t: (pri_rank(t), t.get("updated") or ""))

        parts.append('<div class="section"><h2>%s 当前手上（%d 张）</h2>'
                     % (html_escape(name), len(mine)))
        if not mine:
            parts.append('<div class="empty">当前没有未关闭的 ticket。</div>')
            parts.append('</div>')
            continue

        # 构成概览：优先级分布 + 状态分布
        pd, sd = {}, {}
        for t in mine:
            p = (t.get("priority") or "").strip() or "未定级"
            pd[p] = pd.get(p, 0) + 1
            s = (t.get("status") or "").strip() or "未知状态"
            sd[s] = sd.get(s, 0) + 1
        p_str = " · ".join("%s %d" % (k, pd[k]) for k in
                           sorted(pd, key=lambda x: PRIORITY_ORDER.get(x, 4)))
        s_str = " · ".join("%s %d" % (k, v) for k, v in
                           sorted(sd.items(), key=lambda x: -x[1]))
        parts.append('<div class="stat-line">优先级：%s<br>状态：%s</div>'
                     % (html_escape(p_str), html_escape(s_str)))

        rows = []
        for t in mine:
            url = t.get("url") or jira_url(t["key"])
            pri = (t.get("priority") or "").strip()
            badge = ('<span class="pri %s">%s</span>' % (pri_class(t), html_escape(pri))
                     if pri else "")
            status_txt = html_escape(t.get("status") or "")
            due = (t.get("duedate") or "").strip()
            od = days_overdue(t)
            if od > 0:
                meta = ('%s · <span class="overdue">⚠️ 已超期 %d 天（截止 %s）</span>'
                        % (status_txt, od, html_escape(due))) if status_txt else \
                    ('<span class="overdue">⚠️ 已超期 %d 天（截止 %s）</span>' % (od, html_escape(due)))
            elif due:
                meta = '%s · 截止 %s' % (status_txt, html_escape(due)) if status_txt \
                    else '截止 %s' % html_escape(due)
            else:
                meta = status_txt
            rows.append('<div class="row"><div class="detail">%s'
                        '<a class="btn" href="%s" target="_blank">%s</a> %s'
                        '<div class="status">%s</div></div></div>'
                        % (badge, url, html_escape(t["key"]),
                           html_escape(t["summary"] or "（无标题）"),
                           meta))
        parts.append("\n".join(rows))
        parts.append('</div>')
    return "\n".join(parts)


def person_section(name, b):
    if not any((b.get(k) or []) for k in ("new", "status", "content", "fields", "touch")):
        return ""
    rows = []

    for t in b.get("new", []):
        rows.append('<div class="row">'
                    '<div class="icon">🆕</div>'
                    '<div class="detail">%s<div class="change">新分配</div></div>'
                    '</div>' % ticket_button(t))

    for t, note in b.get("status", []):
        rows.append('<div class="row">'
                    '<div class="icon">🔁</div>'
                    '<div class="detail">%s<div class="change">%s</div></div>'
                    '</div>' % (ticket_button(t), html_escape(note)))

    for t, note in b.get("content", []):
        rows.append('<div class="row">'
                    '<div class="icon">✏️</div>'
                    '<div class="detail">%s<div class="change">%s</div></div>'
                    '</div>' % (ticket_button(t), html_escape(note)))

    for t, note in b.get("fields", []):
        rows.append('<div class="row">'
                    '<div class="icon">📅</div>'
                    '<div class="detail">%s<div class="change">%s</div></div>'
                    '</div>' % (ticket_button(t), html_escape(note)))

    for t, note in b.get("touch", []):
        rows.append('<div class="row">'
                    '<div class="icon">💬</div>'
                    '<div class="detail">%s<div class="change">%s</div></div>'
                    '</div>' % (ticket_button(t), html_escape(note)))

    if not rows:
        return ""
    return ('<div class="section"><h2>%s</h2>' % html_escape(name)
            + "\n".join(rows) + '</div>')


def build_html(cur_open, prev_state, gone_now):
    now = datetime.now()
    parts = ['<!DOCTYPE html><html lang="zh"><head><meta charset="utf-8">'
             '<title>Jira 变动日报 · %s</title>' % now.strftime("%Y-%m-%d"),
             CSS, '</head><body><div class="wrap">']

    parts.append('<h1>Jira 变动日报<div><span>%s</span></div></h1>'
                 % html_escape(now.strftime("%Y-%m-%d %H:%M")))

    # 顶部固定入口：跳 Jira 看监控名单全部未完成 ticket（跟 PEOPLE 联动）
    all_jql = ("assignee in (%s) AND statusCategory != Done ORDER BY updated DESC"
               % ", ".join('"%s"' % p for p in PEOPLE))
    parts.append('<div class="meta"><a class="btn" href="%s" target="_blank">'
                 '在 Jira 查看全部未完成 ticket（实时）</a></div>'
                 % (JIRA_BASE + "/issues/?jql=" + urllib.parse.quote(all_jql)))

    if not prev_state:
        parts.append('<div class="meta">首次运行（没有历史基准）。以下为当前清单，本次运行后会记录基准，下次起报变化。</div>')
        parts.append('<div class="meta">当前未关闭 ticket 共 %d 张</div>' % len(cur_open))
        parts.append('</div><div class="wrap">')
        parts.append(workload_section(cur_open))
        parts.append('</body></html>')
        return "\n".join(parts)

    prev_open = prev_state.get("open", {})
    prev_at = prev_state.get("generated_at", "上次运行")

    parts.append('<div class="meta">对比基准：%s（当时未关闭 %d 张）</div>'
                 % (html_escape(prev_at), len(prev_open)))

    new_keys = sorted(set(cur_open) - set(prev_open))
    common = sorted(set(cur_open) & set(prev_open))
    removed = sorted(set(prev_open) - set(cur_open))

    buckets = {name: {"new": [], "status": [], "content": [], "fields": [], "touch": []} for name in PEOPLE}
    for k in new_keys:
        t = cur_open[k]
        buckets.setdefault(person_of(t), {"new": [], "status": [], "content": [], "fields": [], "touch": []})
        buckets[person_of(t)]["new"].append(t)
    for k in common:
        t, p = cur_open[k], prev_open[k]
        b = buckets.setdefault(person_of(t), {"new": [], "status": [], "content": [], "fields": [], "touch": []})
        msgs = []
        if t["status"] != p.get("status"):
            msgs.append("状态 %s → %s" % (p.get("status") or "?", t["status"] or "?"))
        if t["desc_sha"] != p.get("desc_sha"):
            msgs.append("描述内容有改动")
        if t["summary"] != p.get("summary"):
            msgs.append("标题有改动")
        fmsgs = []
        for f, label in (("priority", "优先级"), ("duedate", "截止日期")):
            if (t.get(f) or "") != (p.get(f) or ""):
                fmsgs.append("%s %s → %s" % (label, p.get(f) or "空", t.get(f) or "空"))
        if msgs:
            b["status" if any("状态" in m for m in msgs) else "content"].append((t, "；".join(msgs)))
        if fmsgs:
            b["fields"].append((t, "；".join(fmsgs)))
        if not msgs and not fmsgs and t["updated"] != p.get("updated"):
            b["touch"].append((t, "有更新但未改动关键字段（可能新增评论）"))

    changed_any = bool(new_keys or removed) or any(
        any(b[k] for k in ("status", "content", "fields", "touch")) for b in buckets.values())

    parts.append('</div><div class="wrap">')

    if not changed_any:
        parts.append('<div class="section"><div class="empty">和上次相比没有任何变化。</div></div>')

    for name in PEOPLE:
        parts.append(person_section(name, buckets.get(name) or {}))

    if removed:
        rows = []
        for k in removed:
            p = prev_open[k]
            g = gone_now.get(k)
            url = (g.get("url") if g else p.get("url")) or jira_url(k)
            if not g:
                note = "已关闭或已改派（详情未取到）"
            elif g["assignee"] and g["assignee"] not in PEOPLE:
                note = "已改派给 %s" % g["assignee"]
            elif g.get("status_category") == "Done" or g.get("status") in ("Done", "Closed", "Resolved"):
                note = "已关闭（%s）" % (g.get("status") or "Done")
            else:
                note = "状态 %s" % (g.get("status") or "未知")
            rows.append('<div class="row">'
                        '<div class="icon">🔴</div>'
                        '<div class="detail"><a class="btn" href="%s" target="_blank">%s</a> %s'
                        '<div class="change">%s</div></div>'
                        '</div>'
                        % (url, html_escape(k), html_escape(p.get("summary", "")), html_escape(note)))
        parts.append('<div class="section removed"><h2>移出关注（不再挂在三人名下）</h2>%s</div>' % "\n".join(rows))

    totals = {n: sum(1 for k, t in cur_open.items() if person_of(t) == n) for n in PEOPLE}
    parts.append('<div class="summary">当前未关闭：%s</div>'
                 % html_escape("，".join("%s %d 张" % (n, totals.get(n, 0)) for n in PEOPLE)))

    # 每人当前手上的全部内容（全量快照，不只变化）
    parts.append('<h1 style="margin-top:32px;">每人当前手上</h1>')
    parts.append(workload_section(cur_open))

    parts.append('</div></body></html>')
    return "\n".join(parts)


def person_of(t):
    return t.get("assignee") or "（未分配）"


def write_report(html):
    report_path = os.path.join(BASE_DIR, "report.html")
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(html + "\n")
    return report_path


# ---------- 飞书推送 ----------

def load_webhook():
    """优先读环境变量，其次读同目录 feishu_webhook.txt。"""
    val = os.environ.get(FEISHU_WEBHOOK_ENV, "").strip()
    if val:
        return val
    try:
        with open(FEISHU_WEBHOOK_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _diff(prev_state, cur_open):
    """返回 (新分配, 有变化, 移出)。prev_state 为空时视为无基准。"""
    if not prev_state:
        return [], [], []
    prev_open = prev_state.get("open", {})
    new_keys = sorted(set(cur_open) - set(prev_open))
    removed = sorted(set(prev_open) - set(cur_open))
    common = sorted(set(cur_open) & set(prev_open))

    changed = []
    for k in common:
        t, p = cur_open[k], prev_open[k]
        if t["status"] != p.get("status"):
            changed.append((k, t))
        elif t["desc_sha"] != p.get("desc_sha"):
            changed.append((k, t))
        elif t["summary"] != p.get("summary"):
            changed.append((k, t))
        elif t["updated"] != p.get("updated"):
            changed.append((k, t))
    return new_keys, changed, removed


def _ticket_line(key, t, note="", with_person=True):
    url = t.get("url") or "%s/browse/%s" % (JIRA_BASE, key)
    title = (t.get("summary") or "").strip()
    if len(title) > 60:
        title = title[:60] + "…"
    bits = [b for b in ([t.get("status"), person_of(t), t.get("priority")] if with_person
                        else [t.get("status"), t.get("priority")]) if b]
    suffix = "（%s）" % " · ".join(bits) if bits else ""
    if note:
        suffix = "（%s）%s" % (note, suffix)
    return "- [%s](%s) %s%s" % (key, url, title, suffix)


def build_feishu_card(cur_open, prev_state, gone_now, overdue=None):
    today = datetime.now().strftime("%Y-%m-%d")
    new_keys, changed, removed = _diff(prev_state, cur_open)
    overdue = overdue or []

    elements = []

    if prev_state is None:
        head = "首次运行，已建立基准。当前未关闭 **%d 张**。" % len(cur_open)
    else:
        head = ("**新分配 %d 张 · 有变化 %d 张 · 移出 %d 张**"
                % (len(new_keys), len(changed), len(removed)))
    if overdue:
        head += "\n\n**⚠️ 另有 %d 张已超期未关闭**" % len(overdue)
    elements.append({"tag": "div", "text": {"tag": "lark_md", "content": head}})

    elements.append({"tag": "hr"})

    if overdue:
        lines = ["**⚠️ 超期未关闭（%d 张）**" % len(overdue)]
        for t in overdue[:8]:
            lines.append(_ticket_line(t["key"], t, note="超期 %d 天" % days_overdue(t)))
        if len(overdue) > 8:
            lines.append("… 另有 %d 张" % (len(overdue) - 8))
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(lines)}})
        elements.append({"tag": "hr"})

    # 每人当前手上的全部 ticket：逐条显示单号+标题+状态+优先级
    for name in PEOPLE:
        mine = [t for t in cur_open.values() if person_of(t) == name]
        mine.sort(key=lambda t: (pri_rank(t), t.get("updated") or ""))
        lines = ["**%s（%d 张）**" % (name, len(mine))]
        if not mine:
            lines.append("-（无未关闭 ticket）")
        for t in mine:
            od = days_overdue(t)
            note = "⚠️ 超期 %d 天" % od if od > 0 else ""
            lines.append(_ticket_line(t["key"], t, note=note, with_person=False))
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(lines)}})
        elements.append({"tag": "hr"})

    if new_keys:
        lines = ["**🆕 新分配**"]
        for k in new_keys[:8]:
            lines.append(_ticket_line(k, cur_open[k]))
        if len(new_keys) > 8:
            lines.append("… 另有 %d 张" % (len(new_keys) - 8))
        elements.append({"tag": "hr"})
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(lines)}})

    if changed:
        lines = ["**🔄 有变化**"]
        for k, t in changed[:8]:
            lines.append(_ticket_line(k, t))
        if len(changed) > 8:
            lines.append("… 另有 %d 张" % (len(changed) - 8))
        elements.append({"tag": "hr"})
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(lines)}})

    if removed:
        lines = ["**✅ 移出 / 关闭**"]
        for k in removed[:8]:
            t = gone_now.get(k, {"summary": "", "status": "已移出"})
            lines.append(_ticket_line(k, t))
        if len(removed) > 8:
            lines.append("… 另有 %d 张" % (len(removed) - 8))
        elements.append({"tag": "hr"})
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(lines)}})

    if prev_state is not None and not (new_keys or changed or removed):
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": "今日三人名下 ticket 无任何变化。"}})

    jql = ("assignee in (%s) AND statusCategory != Done ORDER BY updated DESC"
           % ", ".join('"%s"' % p for p in PEOPLE))
    search_url = "%s/issues/?jql=%s" % (JIRA_BASE, urllib.parse.quote(jql))
    elements.append({"tag": "hr"})
    elements.append({
        "tag": "action",
        "actions": [{
            "tag": "button",
            "text": {"tag": "plain_text", "content": "在 Jira 查看全部"},
            "type": "primary",
            "url": search_url,
        }],
    })

    template = "red" if overdue else "blue"
    title = "Jira 日报 · %s" % today
    if overdue:
        title += " · ⚠️ %d 张超期" % len(overdue)

    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": template,
                "title": {"tag": "plain_text", "content": title},
            },
            "elements": elements,
        },
    }


def send_feishu(payload):
    webhook = load_webhook()
    if not webhook:
        print("未配置飞书 webhook，跳过推送（见 feishu_webhook.txt）。", file=sys.stderr)
        return False
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        webhook, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            body = r.read().decode("utf-8", "replace")
    except Exception as e:
        print("飞书推送失败：%s" % e, file=sys.stderr)
        return False
    ok = '"code":0' in body or '"StatusCode":0' in body
    if ok:
        print("飞书推送成功。", file=sys.stderr)
    else:
        print("飞书推送失败：%s" % body, file=sys.stderr)
    return ok


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--baseline", action="store_true")
    ap.add_argument("--no-feishu", action="store_true", help="只生成报告，不推送到飞书群")
    args = ap.parse_args()

    names = ", ".join('"%s"' % p for p in PEOPLE)
    open_jql = "assignee in (%s) AND statusCategory != Done ORDER BY updated DESC" % names
    try:
        cur = {t["key"]: t for t in (to_ticket(i) for i in _run_query(open_jql))}
    except Exception as e:
        print("巡检失败：%s" % e, file=sys.stderr)
        return 1

    prev = None if args.baseline else load_state()

    gone_now = {}
    if prev:
        removed = sorted(set(prev.get("open", {})) - set(cur))
        if removed:
            jql = "key in (%s)" % ", ".join(removed)
            try:
                gone_now = {t["key"]: t for t in (to_ticket(i) for i in _run_query(jql))}
            except Exception:
                gone_now = {}

    html = build_html(cur, prev, gone_now)

    if not args.dry_run and not args.baseline:
        report_path = write_report(html)
        save_state({
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "people": PEOPLE,
            "open": cur,
        })
        print("已写入报告：%s" % report_path, file=sys.stderr)

    # 同时输出纯文本摘要到 stdout，方便对话里展示
    _print_text_summary(cur, prev, gone_now)

    if not args.dry_run and not args.baseline and not args.no_feishu:
        new_keys, changed, removed = _diff(prev, cur)
        overdue = overdue_tickets(cur)
        if new_keys or changed or removed or overdue:
            send_feishu(build_feishu_card(cur, prev, gone_now, overdue))
        else:
            print("无变化、无超期：按规则不推群。", file=sys.stderr)
    return 0


def _print_text_summary(cur_open, prev_state, gone_now):
    """打印一份简短纯文本摘要到 stdout，供对话里引用。"""
    overdue = overdue_tickets(cur_open)
    od_line = ""
    if overdue:
        od_line = "超期未关闭 %d 张：%s。" % (
            len(overdue),
            "，".join("%s（超 %d 天）" % (t["key"], days_overdue(t)) for t in overdue))

    if not prev_state:
        totals = {n: sum(1 for k, t in cur_open.items() if person_of(t) == n) for n in PEOPLE}
        print("当前未关闭：%s，共 %d 张。%s完整报告见 jira-watch/report.html"
              % ("，".join("%s %d 张" % (n, totals.get(n, 0)) for n in PEOPLE), len(cur_open),
                 od_line + " " if od_line else ""))
        return

    prev_open = prev_state.get("open", {})
    new_keys, changed, removed = _diff(prev_state, cur_open)

    totals = {n: sum(1 for k, t in cur_open.items() if person_of(t) == n) for n in PEOPLE}
    print("今日变动：新分配 %d 张 / 有变化 %d 张 / 移出 %d 张。"
          "当前未关闭 %s。%s完整报告见 jira-watch/report.html"
          % (len(new_keys), len(changed), len(removed),
             "，".join("%s %d 张" % (n, totals.get(n, 0)) for n in PEOPLE),
             (od_line + " ") if od_line else ""))


if __name__ == "__main__":
    sys.exit(main())