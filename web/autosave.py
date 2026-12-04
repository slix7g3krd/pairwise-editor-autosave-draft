"""编辑器自动保存与草稿领域模块。

对应六条修复规则：

1. 组合按输入法保护 —— ``asv_ime_guard``
2. 撤销按输入粒度     —— ``asv_undo_granularity``
3. 冲突按版本比对     —— ``asv_version_conflict``
4. 空档按防抖拦截     —— ``asv_empty_guard``
5. 失败按真实反馈     —— ``asv_fail_truth``
6. 草稿按本地兜底     —— ``asv_local_draft``

其余九个函数构成自动保存流水线：装载、构建、渲染、校验、指标、
审计、兜底编排、确定性指纹与事件重放。所有入口均为纯函数（本地草稿
存储以可注入的 dict 承载），对异常入参会归一化而不是抛异常。
"""

from __future__ import annotations

import hashlib
import json
import time

__all__ = [
    "asv_ime_guard",
    "asv_undo_granularity",
    "asv_version_conflict",
    "asv_empty_guard",
    "asv_fail_truth",
    "asv_local_draft",
    "load_autosave",
    "build_autosave",
    "render_autosave",
    "validate_autosave",
    "metrics_autosave",
    "audit_autosave",
    "fallback_autosave",
    "determinism_autosave",
    "replay_autosave",
]

# 输入法组合事件：start/update 期间候选词尚未上屏，compositionend 表示已提交
_COMPOSITION_OPEN_TYPES = {"compositionstart", "compositionupdate"}
_COMPOSITION_TYPES = _COMPOSITION_OPEN_TYPES | {"compositionend"}

# 模块级默认本地草稿存储（生产环境可替换为 IndexedDB / 文件后端的同构 dict 接口）
_DEFAULT_STORE: dict = {}

_STATUS_MESSAGES = {
    "saved": "所有改动已同步到服务器",
    "saving": "正在写入服务器",
    "save_failed": "服务器未确认保存，改动仍保留在本地",
    "offline_pending": "当前离线，改动已写入本地草稿，网络恢复后重试",
    "unsaved": "有尚未保存的改动",
    "conflict": "远端存在新版本，本地改动未覆盖，请合并",
    "idle": "就绪",
}


# ---------------------------------------------------------------------------
# 归一化工具：任何入口收到非法 / 奇怪的入参都退化为安全的空值
# ---------------------------------------------------------------------------

def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


def _num(value, default=0) -> float:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return value
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _time_ms() -> float:
    return time.time() * 1000.0


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _norm_events(value) -> list:
    """把事件入参归一化为事件 dict 列表。"""
    if isinstance(value, list):
        return [e for e in value if isinstance(e, dict)]
    if isinstance(value, dict):
        nested = value.get("events")
        if isinstance(nested, list):
            return [e for e in nested if isinstance(e, dict)]
        return [value]
    return []


def _norm_state(value) -> dict:
    return value if isinstance(value, dict) else {}


# ---------------------------------------------------------------------------
# 1. 组合按输入法保护
# ---------------------------------------------------------------------------

def asv_ime_guard(events=None, state=None, *_ignored):
    """判定自动保存是否会把输入法未上屏的拼音串写进草稿。

    拦截条件（任一满足即阻止保存）：
    - 编辑器状态 ``composing=True``（IME 组合会话进行中）；
    - 事件是 compositionstart / compositionupdate；
    - 事件带 ``isComposing`` / ``composing`` 标记；
    - 状态里存在未提交的组合文本（拼音串）。

    compositionend 表示候选词已经上屏，不再拦截。
    """
    # 兼容只传一个 state dict 的调用方式：状态对象不带事件 type 字段
    if (
        isinstance(events, dict)
        and state is None
        and "type" not in events
        and ("composing" in events or "composition_text" in events
             or "uncommitted_text" in events)
    ):
        events, state = [], events

    evs = _norm_events(events)
    st = state if isinstance(state, dict) else {}

    blocked = False
    reasons = []

    if st.get("composing"):
        blocked = True
        reasons.append("state_composing")

    if _text(st.get("composition_text") or st.get("uncommitted_text")):
        blocked = True
        reasons.append("uncommitted_pinyin")

    for ev in evs:
        ev_type = ev.get("type", "")
        if ev_type in _COMPOSITION_OPEN_TYPES:
            blocked = True
            reasons.append(f"composition_event:{ev_type}")
        if ev.get("isComposing") or ev.get("composing"):
            blocked = True
            reasons.append("event_composing_flag")

    return {
        "guard": "ime",
        "allowed": not blocked,
        "blocked": blocked,
        "reasons": reasons,
        "defer_until": "compositionend",
    }


# ---------------------------------------------------------------------------
# 2. 撤销按输入粒度
# ---------------------------------------------------------------------------

def asv_undo_granularity(state=None, *_ignored):
    """执行一次撤销：恰好回退一个输入单元，而不是回退到上次保存快照。

    旧实现按最后一次保存的版本整体回退，会把整段刚输入的正文一起撤掉。
    本实现只消费 ``undo_stack`` 栈顶的一个 ``input_unit``；保存快照
    （``kind='snapshot'``）是版本检查点，单次撤销绝不允许跳回快照。
    """
    st = _norm_state(state)
    stack = [entry for entry in (st.get("undo_stack") or []) if isinstance(entry, dict)]
    text = _text(st.get("text"))
    undone = None

    while stack:
        entry = stack.pop()
        if entry.get("kind", "input_unit") == "input_unit":
            undone = entry
            text = _text(entry.get("before", text))
            break
        # 遇到快照检查点：放回栈顶并停止，绝不整段回退
        stack.append(entry)
        break

    return {
        "granularity": "input_unit",
        "text": text,
        "undo_stack": stack,
        "undone": undone,
        "units_undone": 1 if undone is not None else 0,
        "restored_snapshot": False,
    }


# ---------------------------------------------------------------------------
# 3. 冲突按版本比对
# ---------------------------------------------------------------------------

def asv_version_conflict(local=None, remote=None, *_ignored):
    """用乐观锁版本号比对双窗口并发保存。

    本地保存请求携带它读取时的 ``base_version``，与远端当前 ``version``
    不一致即判定冲突：拒绝覆盖、不写新版本，把两端文本同时上交合并流程。
    只有版本匹配时才允许写入。
    """
    loc = local if isinstance(local, dict) else {}
    rem = remote if isinstance(remote, dict) else {}

    base_version = loc.get("base_version", loc.get("version"))
    remote_version = rem.get("version", rem.get("base_version"))
    conflict = base_version != remote_version

    return {
        "guard": "version",
        "conflict": conflict,
        "base_version": base_version,
        "remote_version": remote_version,
        "overwrite": not conflict,
        "action": "reject_and_surface" if conflict else "accept",
        "resolution": "manual_merge" if conflict else "none",
        "local_text": _text(loc.get("text")),
        "remote_text": _text(rem.get("text")),
    }


# ---------------------------------------------------------------------------
# 4. 空档按防抖拦截
# ---------------------------------------------------------------------------

def asv_empty_guard(state=None, now=None, *_ignored):
    """固定 30 秒定时器的两道替代防线。

    - 防抖：距最后一次改动不足 ``debounce_ms`` 的保存 tick 一律延后，
      避免在用户全选删除等连续操作的中途落盘；
    - 空挡保护：当已经存在非空的已保存版本时，空白（或纯空白）内容
      不得覆盖最新版本，防止空文档被存成最新版本。
    """
    st = _norm_state(state)
    now = _num(now, _time_ms())

    text = _text(st.get("text"))
    debounce_ms = _num(st.get("debounce_ms"), 1500)
    last_change = _num(st.get("last_change_ts"))
    debounce_until = _num(st.get("debounce_until"), last_change + debounce_ms)

    in_debounce = now < debounce_until
    is_empty = not text.strip()

    snapshots = [s for s in (st.get("snapshots") or []) if isinstance(s, dict)]
    has_nonempty_baseline = (
        bool(st.get("has_nonempty_version"))
        or bool(_text(st.get("last_saved_text")).strip())
        or any(_text(snap.get("text")).strip() for snap in snapshots)
    )

    reasons = []
    if in_debounce:
        reasons.append("debounce_open")
    if is_empty and has_nonempty_baseline:
        reasons.append("empty_overwrite")

    return {
        "guard": "debounce+empty",
        "allowed": not reasons,
        "blocked": bool(reasons),
        "reasons": reasons,
        "empty": is_empty,
        "in_debounce": in_debounce,
        "debounce_until": debounce_until,
    }


# ---------------------------------------------------------------------------
# 5. 失败按真实反馈
# ---------------------------------------------------------------------------

def asv_fail_truth(attempt=None, response=None, *_ignored):
    """把传输层结果映射成真实的 UI 状态。

    铁律：没有服务器明确 ack（``ok``/``ack``），UI 绝不能显示「已保存」。
    断网 -> ``offline_pending``；有错误响应 -> ``save_failed``；
    结果未知 -> ``unsaved``。三种失败态都标记可重试。
    """
    attempt = attempt if isinstance(attempt, dict) else {}
    response = response if isinstance(response, dict) else {}

    online = attempt.get("online", True)
    acknowledged = bool(response.get("ok") or response.get("ack"))

    if acknowledged:
        ui_status = "saved"
        retriable = False
    elif online is False:
        ui_status = "offline_pending"
        retriable = True
    elif response.get("error") or response.get("status"):
        ui_status = "save_failed"
        retriable = True
    else:
        ui_status = "unsaved"
        retriable = True

    return {
        "guard": "fail_truth",
        "ui_status": ui_status,
        "server_ack": acknowledged,
        "honest": acknowledged or ui_status != "saved",
        "pending_retry": not acknowledged,
        "retriable": retriable,
        "message": _STATUS_MESSAGES[ui_status],
    }


# ---------------------------------------------------------------------------
# 6. 草稿按本地兜底
# ---------------------------------------------------------------------------

def asv_local_draft(state=None, store=None, *_ignored):
    """服务器保存未确认时，把内容写入本地草稿兜底。

    ``store`` 是可注入的 dict（生产中换成 IndexedDB / 文件后端）。
    服务器已确认则不再写草稿；本地已有更新草稿时保留新版，避免旧数据
    反向覆盖。返回结构带 ``recoverable``，供重启后恢复流程使用。
    """
    st = _norm_state(state)
    store = store if isinstance(store, dict) else _DEFAULT_STORE

    doc_id = _text(st.get("doc_id")) or "doc-1"
    key = f"draft:{doc_id}"

    if st.get("save_succeeded") or st.get("server_ack"):
        return {
            "drafted": False,
            "reason": "server_acknowledged",
            "key": key,
            "store": store,
            "recoverable": False,
        }

    draft = {
        "doc_id": doc_id,
        "text": _text(st.get("text")),
        "base_version": st.get("base_version", 0),
        "saved_at": _num(st.get("now"), _time_ms()),
        "origin": "local_fallback",
    }

    existing = store.get(key)
    if isinstance(existing, dict) and _num(existing.get("saved_at")) > draft["saved_at"]:
        return {
            "drafted": False,
            "reason": "newer_draft_exists",
            "key": key,
            "draft": existing,
            "store": store,
            "recoverable": True,
        }

    store[key] = draft
    return {
        "drafted": True,
        "reason": "local_fallback",
        "key": key,
        "draft": draft,
        "store": store,
        "recoverable": True,
    }


# ---------------------------------------------------------------------------
# 流水线：装载
# ---------------------------------------------------------------------------

def load_autosave(source=None, *_ignored):
    """从存储源装载自动保存记录并选出可恢复的最新版本。

    支持三种源：记录列表、``{"records": [...]}`` 包装、key->record 的
    存储 dict。同时间戳下本地草稿优先（它持有服务器未确认的改动）。
    """
    records = []
    if isinstance(source, list):
        records = [r for r in source if isinstance(r, dict)]
    elif isinstance(source, dict):
        nested = source.get("records")
        if isinstance(nested, list):
            records = [r for r in nested if isinstance(r, dict)]
        else:
            records = [v for v in source.values() if isinstance(v, dict)]

    def _rank(record):
        is_local = record.get("origin") == "local_fallback" or bool(record.get("draft"))
        return (_num(record.get("saved_at", record.get("ts"))), 1 if is_local else 0)

    ordered = sorted(records, key=_rank, reverse=True)
    latest = ordered[0] if ordered else None
    if latest is None:
        restored_from = "none"
    elif latest.get("origin") == "local_fallback" or latest.get("draft"):
        restored_from = "local_draft"
    else:
        restored_from = "server"

    return {
        "records": ordered,
        "latest": latest,
        "restored_from": restored_from,
        "count": len(ordered),
    }


# ---------------------------------------------------------------------------
# 流水线：构建保存载荷
# ---------------------------------------------------------------------------

def build_autosave(state=None, *_ignored):
    """从编辑器状态构建一次自动保存的请求载荷。

    幂等键与内容哈希全部由内容确定性派生，不含随机数 / 墙上时钟，
    同一份状态构建任意次都得到完全相同的载荷。
    """
    st = _norm_state(state)
    text = _text(st.get("text"))
    doc_id = _text(st.get("doc_id")) or "doc-1"
    base_version = int(_num(st.get("base_version")))
    client_ts = _num(st.get("client_ts", st.get("now")))
    content_hash = _sha256(text)
    idempotency_key = "asv-" + _sha256(f"{doc_id}|{base_version}|{text}")[:16]

    return {
        "doc_id": doc_id,
        "text": text,
        "base_version": base_version,
        "client_ts": client_ts,
        "content_hash": content_hash,
        "content_length": len(text),
        "idempotency_key": idempotency_key,
    }


# ---------------------------------------------------------------------------
# 流水线：UI 渲染
# ---------------------------------------------------------------------------

_RENDER_TABLE = {
    "saved": ("已保存", "positive", "✓", _STATUS_MESSAGES["saved"]),
    "saving": ("保存中…", "neutral", "⏳", _STATUS_MESSAGES["saving"]),
    "save_failed": ("保存失败，点击重试", "negative", "!", _STATUS_MESSAGES["save_failed"]),
    "offline_pending": ("离线模式，已存本地草稿", "warning", "☁", _STATUS_MESSAGES["offline_pending"]),
    "unsaved": ("有未保存的改动", "warning", "●", _STATUS_MESSAGES["unsaved"]),
    "conflict": ("版本冲突，请合并", "negative", "⚠", _STATUS_MESSAGES["conflict"]),
    "idle": ("就绪", "neutral", "○", _STATUS_MESSAGES["idle"]),
}


def render_autosave(status=None, *_ignored):
    """把内部状态渲染成 UI 视图模型（中文文案 + 色调 + 图标 + 可读说明）。"""
    if isinstance(status, dict):
        key = status.get("ui_status")
        ack = bool(status.get("server_ack"))
    else:
        key = status
        ack = True

    if not isinstance(key, str) or key not in _RENDER_TABLE:
        key = "unsaved"
    label, tone, icon, description = _RENDER_TABLE[key]

    # 「已保存」只有在服务器确认时才是诚实的渲染
    honest = True if key != "saved" else ack

    return {
        "status": key,
        "label": label,
        "tone": tone,
        "icon": icon,
        "description": description,
        "live": key == "saving",
        "honest": honest,
    }


# ---------------------------------------------------------------------------
# 流水线：载荷校验
# ---------------------------------------------------------------------------

def validate_autosave(payload=None, *_ignored):
    """校验保存载荷的结构与内容哈希，返回 ``valid`` 与错误码列表。"""
    p = payload if isinstance(payload, dict) else {}
    errors = []

    if not _text(p.get("doc_id")).strip():
        errors.append("doc_id_required")

    text = p.get("text")
    if not isinstance(text, str):
        errors.append("text_must_be_string")

    base_version = p.get("base_version")
    if isinstance(base_version, bool) or not isinstance(base_version, int) or base_version < 0:
        errors.append("base_version_invalid")

    if not isinstance(_num(p.get("client_ts"), None), (int, float)):
        errors.append("client_ts_invalid")

    if not _text(p.get("idempotency_key")).strip():
        errors.append("idempotency_key_required")

    if isinstance(text, str):
        if p.get("content_hash") != _sha256(text):
            errors.append("content_hash_mismatch")
    else:
        errors.append("content_hash_unverifiable")

    return {"valid": not errors, "errors": errors}


# ---------------------------------------------------------------------------
# 流水线：指标
# ---------------------------------------------------------------------------

def metrics_autosave(events=None, *_ignored):
    """汇总事件流上的保存指标：尝试 / 成功 / 失败 / 冲突 / 各护栏拦截数。"""
    final = replay_autosave(events)
    counters = final["counters"]
    attempts = counters["attempts"]

    metrics = dict(counters)
    metrics["success_rate"] = counters["successes"] / attempts if attempts else 0.0
    metrics["final_ui_status"] = final["ui_status"]
    metrics["local_drafts_pending"] = len(final["drafts"])
    return metrics


# ---------------------------------------------------------------------------
# 流水线：审计（哈希链，只追加）
# ---------------------------------------------------------------------------

def audit_autosave(events=None, *_ignored):
    """把事件流转成带 sha256 哈希链的只追加审计记录。

    每条记录包含 ``prev_hash`` 与自身 ``entry_hash``，任何一条被篡改
    都会让 ``chain_valid`` 校验失败。
    """
    evs = _norm_events(events)
    entries = []
    prev_hash = "0" * 64

    for seq, ev in enumerate(evs):
        entry = {
            "seq": seq,
            "ts": _num(ev.get("ts"), seq),
            "action": ev.get("type", "unknown"),
            "outcome": _text(ev.get("outcome")),
            "reason": _text(ev.get("reason")),
        }
        body = json.dumps(entry, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        entry_hash = _sha256(prev_hash + body)
        entry["prev_hash"] = prev_hash
        entry["entry_hash"] = entry_hash
        prev_hash = entry_hash
        entries.append(entry)

    chain_valid = all(
        entries[i]["prev_hash"]
        == (entries[i - 1]["entry_hash"] if i else "0" * 64)
        for i in range(len(entries))
    )
    return {"entries": entries, "chain_valid": chain_valid, "count": len(entries)}


# ---------------------------------------------------------------------------
# 流水线：兜底编排（真实反馈 + 本地草稿）
# ---------------------------------------------------------------------------

def fallback_autosave(state=None, store=None, *_ignored):
    """保存失败时的兜底编排：先给真实反馈，再写本地草稿。

    服务器已确认 -> 直接返回 saved；否则串联 :func:`asv_fail_truth`
    与 :func:`asv_local_draft`，保证 UI 不撒谎且内容可恢复。
    """
    st = _norm_state(state)
    store = store if isinstance(store, dict) else _DEFAULT_STORE

    if st.get("save_succeeded") or st.get("server_ack"):
        return {
            "path": "remote",
            "ui_status": "saved",
            "honest": True,
            "drafted": False,
            "store": store,
        }

    truth = asv_fail_truth(
        {"online": st.get("online", True)},
        st.get("response") if isinstance(st.get("response"), dict) else {},
    )
    draft = asv_local_draft(st, store)

    return {
        "path": "local_fallback",
        "ui_status": truth["ui_status"],
        "honest": truth["honest"],
        "retriable": truth["retriable"],
        "drafted": draft["drafted"],
        "draft": draft.get("draft"),
        "key": draft["key"],
        "store": store,
    }


# ---------------------------------------------------------------------------
# 流水线：确定性指纹
# ---------------------------------------------------------------------------

def determinism_autosave(state=None, *_ignored):
    """验证保存载荷的确定性：重复构建 + 规范化 JSON + 指纹哈希。"""
    payload_a = build_autosave(state)
    payload_b = build_autosave(state)
    canonical = json.dumps(
        payload_a, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    canonical_b = json.dumps(
        payload_b, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    return {
        "payload": payload_a,
        "canonical": canonical,
        "sha256": _sha256(canonical),
        "stable": payload_a == payload_b and canonical == canonical_b,
    }


# ---------------------------------------------------------------------------
# 流水线：事件重放状态机（六条规则的联合验证）
# ---------------------------------------------------------------------------

_COUNTER_KEYS = (
    "attempts",
    "successes",
    "failures",
    "conflicts",
    "ime_blocked",
    "empty_blocked",
    "debounce_deferred",
    "drafts",
    "undos",
    "units_undone",
)


def _default_state(initial=None) -> dict:
    state = {
        "doc_id": "doc-1",
        "text": "",
        "composing": False,
        "composition_text": "",
        "base_version": 0,
        "remote_version": 0,
        "remote_text": "",
        "undo_stack": [],
        "snapshots": [],
        "last_change_ts": 0,
        "debounce_ms": 1500,
        "online": True,
        "ui_status": "idle",
        "drafts": {},
        "trace": [],
        "counters": {key: 0 for key in _COUNTER_KEYS},
    }
    if isinstance(initial, dict):
        nested_counters = initial.get("counters")
        state.update(initial)
        if isinstance(nested_counters, dict):
            state["counters"] = {key: 0 for key in _COUNTER_KEYS}
            state["counters"].update(nested_counters)
        state.setdefault("counters", {key: 0 for key in _COUNTER_KEYS})
    return state


def _push_input_unit(state, before, after, ts):
    if before == after:
        return
    state["undo_stack"].append(
        {"kind": "input_unit", "before": before, "after": after, "ts": ts}
    )


def _resolve_save(state, response, ts):
    """统一处理一次保存的落定结果（成功 / 失败 / 兜底）。"""
    counters = state["counters"]
    if response.get("ok"):
        counters["successes"] += 1
        new_version = int(_num(response.get("version"), state["base_version"] + 1))
        state["snapshots"].append(
            {"text": state["text"], "version": new_version, "ts": ts}
        )
        state["base_version"] = new_version
        state["remote_version"] = new_version
        state["ui_status"] = "saved"
        return {"action": "save_succeeded", "version": new_version}

    counters["failures"] += 1
    truth = asv_fail_truth({"online": state["online"]}, response)
    state["ui_status"] = truth["ui_status"]
    draft = asv_local_draft(
        {"doc_id": state["doc_id"], "text": state["text"],
         "base_version": state["base_version"], "now": ts,
         "save_succeeded": False},
        state["drafts"],
    )
    if draft["drafted"]:
        counters["drafts"] += 1
    return {
        "action": "save_failed",
        "ui_status": truth["ui_status"],
        "drafted": draft["drafted"],
    }


def _handle_save_tick(state, event, ts):
    counters = state["counters"]

    # 规则 1：输入法组合中不保存
    ime = asv_ime_guard([event], state)
    if not ime["allowed"]:
        counters["ime_blocked"] += 1
        return {"action": "save_blocked", "reasons": ime["reasons"]}

    # 规则 4：防抖 + 空挡拦截
    guard = asv_empty_guard(state, ts)
    if not guard["allowed"]:
        for reason in guard["reasons"]:
            if reason == "debounce_open":
                counters["debounce_deferred"] += 1
            elif reason == "empty_overwrite":
                counters["empty_blocked"] += 1
        return {"action": "save_blocked", "reasons": guard["reasons"]}

    # 规则 3：版本比对，双窗口冲突不覆盖
    conflict = asv_version_conflict(
        {"doc_id": state["doc_id"], "text": state["text"],
         "base_version": state["base_version"]},
        {"version": state["remote_version"], "text": state["remote_text"]},
    )
    if conflict["conflict"]:
        counters["conflicts"] += 1
        state["ui_status"] = "conflict"
        return {"action": "conflict_surfaced", "reasons": ["version_mismatch"]}

    counters["attempts"] += 1
    state["ui_status"] = "saving"

    # tick 自带结果时立即落定；离线时直接走失败路径；否则等待 save_response
    result = event.get("result")
    if result is not None:
        response = dict(event)
        response["ok"] = result == "ok"
        return _resolve_save(state, response, ts)
    if not state["online"]:
        return _resolve_save(state, {"ok": False, "error": "offline"}, ts)
    return {"action": "save_pending"}


def _handle_save_response(state, event, ts):
    if event.get("result") == "conflict":
        state["counters"]["conflicts"] += 1
        state["ui_status"] = "conflict"
        return {"action": "conflict_surfaced", "reasons": ["remote_newer"]}
    response = dict(event)
    response["ok"] = bool(event.get("ok", event.get("result") == "ok"))
    return _resolve_save(state, response, ts)


def replay_autosave(events=None, initial=None, *_ignored):
    """把事件日志按时间顺序折叠成最终编辑器 / 保存状态。

    支持的事件类型：compositionstart / compositionupdate / compositionend、
    input、undo、selectall、delete（含 selectall_delete）、network_online /
    network_offline、save_tick（可带 result）、save_response。
    每条事件的处置记录在 ``trace``，聚合计数在 ``counters``。
    """
    evs = _norm_events(events)
    if isinstance(events, dict) and isinstance(events.get("initial"), dict):
        if initial is None:
            initial = events["initial"]
    state = _default_state(initial)

    for idx, event in enumerate(evs):
        event_type = event.get("type", "")
        ts = _num(event.get("ts"), idx)
        trace = {"idx": idx, "type": event_type, "ts": ts}

        if event_type == "compositionstart":
            state["composing"] = True
            trace["action"] = "ime_open"

        elif event_type == "compositionupdate":
            state["composing"] = True
            state["composition_text"] = _text(event.get("text"))
            trace["action"] = "ime_update_uncommitted"

        elif event_type == "compositionend":
            before = state["text"]
            state["composing"] = False
            committed = _text(event.get("text", state.pop("composition_text", "")))
            state["text"] = committed
            _push_input_unit(state, before, committed, ts)
            state["last_change_ts"] = ts
            trace["action"] = "ime_commit"

        elif event_type == "input":
            if event.get("isComposing") or state["composing"]:
                state["counters"]["ime_blocked"] += 1
                trace["action"] = "input_ignored_composing"
            else:
                before = state["text"]
                state["text"] = _text(event.get("text", before))
                _push_input_unit(state, before, state["text"], ts)
                state["last_change_ts"] = ts
                trace["action"] = "input_commit"

        elif event_type in ("delete", "replace_all", "selectall_delete"):
            before = state["text"]
            state["text"] = _text(event.get("text", ""))
            _push_input_unit(state, before, state["text"], ts)
            state["last_change_ts"] = ts
            trace["action"] = "delete"

        elif event_type == "selectall":
            trace["action"] = "selectall"

        elif event_type == "undo":
            result = asv_undo_granularity(state)
            state["text"] = result["text"]
            state["undo_stack"] = result["undo_stack"]
            state["counters"]["undos"] += 1
            state["counters"]["units_undone"] += result["units_undone"]
            trace["action"] = "undo"
            trace["units_undone"] = result["units_undone"]

        elif event_type in ("network_offline", "offline"):
            state["online"] = False
            trace["action"] = "network_offline"

        elif event_type in ("network_online", "online"):
            state["online"] = True
            trace["action"] = "network_online"

        elif event_type == "save_tick":
            trace.update(_handle_save_tick(state, event, ts))

        elif event_type == "save_response":
            trace.update(_handle_save_response(state, event, ts))

        else:
            trace["action"] = "ignored"

        state["trace"].append(trace)

    return state
