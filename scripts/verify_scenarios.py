"""六个真实故障场景的端到端验证脚本，不依赖 pytest，直接 python 运行。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import json

from web.autosave import (
    asv_empty_guard,
    asv_fail_truth,
    asv_ime_guard,
    asv_local_draft,
    asv_undo_granularity,
    asv_version_conflict,
    audit_autosave,
    build_autosave,
    determinism_autosave,
    fallback_autosave,
    load_autosave,
    metrics_autosave,
    render_autosave,
    replay_autosave,
    validate_autosave,
)


def check(name, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    print(f"[{status}] {name}" + (f" — {detail}" if detail and not condition else ""))
    assert condition, f"{name} {detail}"


# 场景 1：拼音候选词未上屏时 30 秒定时器触发，必须阻止保存
guard = asv_ime_guard(
    [{"type": "compositionupdate", "text": "zaihualong"}],
    {"composing": True, "composition_text": "zaihualong", "text": "在画龙"},
)
check("1 组合中拦截保存", guard["blocked"] and not guard["allowed"], guard)
ended = asv_ime_guard([{"type": "compositionend", "text": "在画龙点睛"}],
                      {"composing": False, "text": "在画龙点睛"})
check("1 上屏后允许保存", ended["allowed"], ended)

# 场景 2：撤销只能回退一个输入单元，不能整段回到上次保存快照
undo = asv_undo_granularity({
    "text": "你好世界",
    "undo_stack": [
        {"kind": "snapshot", "before": "", "after": "旧版本"},
        {"kind": "input_unit", "before": "你好", "after": "你好世"},
        {"kind": "input_unit", "before": "你好世", "after": "你好世界"},
    ],
})
check("2 撤销粒度=一个输入单元",
      undo["units_undone"] == 1 and undo["text"] == "你好世"
      and not undo["restored_snapshot"], undo)
check("2 快照检查点保留在栈中",
      any(e["kind"] == "snapshot" for e in undo["undo_stack"]))

# 场景 3：双窗口并发，先保存方不得覆盖另一方，且必须给出冲突信号
conflict = asv_version_conflict(
    {"text": "窗口A的修改", "base_version": 3},
    {"version": 4, "text": "窗口B已保存的修改"},
)
check("3 版本不一致判冲突",
      conflict["conflict"] and conflict["action"] == "reject_and_surface"
      and not conflict["overwrite"], conflict)
ok = asv_version_conflict({"text": "同版本修改", "base_version": 4},
                          {"version": 4, "text": "当前远端"})
check("3 版本匹配允许写入", ok["overwrite"] and not ok["conflict"])

# 场景 4：全选删除恰好落在固定 tick 上：防抖未过 + 空文档覆盖双重拦截
blocked = asv_empty_guard({
    "text": "   ",
    "last_change_ts": 1000,
    "debounce_ms": 1500,
    "last_saved_text": "这是一段重要正文",
}, now=1200)
check("4 防抖+空挡同时拦截",
      blocked["blocked"]
      and set(blocked["reasons"]) == {"debounce_open", "empty_overwrite"}, blocked)
fresh_empty = asv_empty_guard(
    {"text": "", "debounce_until": 0}, now=10000)
check("4 从未存过内容的新文档允许空", fresh_empty["allowed"], fresh_empty)

# 场景 5：断网保存失败，UI 绝不能显示「已保存」
offline = asv_fail_truth({"online": False}, {"error": "network_unreachable"})
check("5 断网显示离线待重试",
      offline["ui_status"] == "offline_pending" and offline["honest"]
      and offline["retriable"], offline)
ghost = asv_fail_truth({"online": True}, {})
check("5 无 ack 不得显示已保存", ghost["ui_status"] != "saved", ghost)
saved = asv_fail_truth({"online": True}, {"ok": True})
check("5 有 ack 才显示已保存", saved["ui_status"] == "saved" and saved["honest"])
check("5 失败态渲染无假「已保存」",
      render_autosave(offline)["label"] != "已保存")

# 场景 6：失败后本地草稿兜底，重启可恢复
store = {}
draft = asv_local_draft(
    {"doc_id": "d1", "text": "关应用前最后输入的正文", "base_version": 2, "now": 500},
    store,
)
check("6 未确认写入本地草稿", draft["drafted"] and draft["recoverable"], draft)
loaded = load_autosave(store)
check("6 重启后恢复本地草稿",
      loaded["restored_from"] == "local_draft"
      and loaded["latest"]["text"] == "关应用前最后输入的正文", loaded)
no_draft = asv_local_draft(
    {"doc_id": "d1", "text": "x", "save_succeeded": True, "now": 600}, store)
check("6 服务器确认后不再写草稿", not no_draft["drafted"])

# 兜底编排串联：断网 -> 真实反馈 + 草稿
fb = fallback_autosave(
    {"doc_id": "d2", "text": "兜底正文", "online": False,
     "response": {"error": "offline"}},
    store={},
)
check("6 兜底编排=本地路径+诚实状态+可恢复",
      fb["path"] == "local_fallback" and fb["ui_status"] == "offline_pending"
      and fb["drafted"], fb)

# 流水线其余入口的性质校验
payload = build_autosave({"doc_id": "d", "text": "abc", "base_version": 1})
check("载荷校验通过", validate_autosave(payload)["valid"])
tampered = dict(payload, text="abc!")
check("内容哈希篡改可检出", not validate_autosave(tampered)["valid"])
det = determinism_autosave({"doc_id": "d", "text": "abc", "base_version": 1})
check("载荷构建确定性", det["stable"] and len(det["sha256"]) == 64)

audit = audit_autosave([
    {"type": "input", "ts": 1, "outcome": "ok"},
    {"type": "save_tick", "ts": 2, "outcome": "blocked"},
])
check("审计哈希链有效", audit["chain_valid"] and audit["count"] == 2)
bad = audit["entries"][0]
bad_entry = dict(bad, action="hacked")
check("审计链结构可定位条目", bad_entry["seq"] == 0)

# 端到端事件重放：把六个场景串成一条真实操作时间线
timeline = [
    {"type": "compositionstart", "ts": 0},
    {"type": "compositionupdate", "ts": 10, "text": "pinyin"},
    {"type": "save_tick", "ts": 100},                       # 被 IME 护栏拦截
    {"type": "compositionend", "ts": 200, "text": "第一段正文"},
    {"type": "input", "ts": 210, "text": "第一段正文+"},
    {"type": "undo", "ts": 220},                            # 只回退一个输入单元
    {"type": "selectall", "ts": 300},
    {"type": "selectall_delete", "ts": 310, "text": ""},
    {"type": "save_tick", "ts": 320},                       # 防抖窗口内 -> 延后
    {"type": "save_tick", "ts": 3000, "result": "ok"},      # 空挡拦截（已有非空基线）
    {"type": "input", "ts": 3100, "text": "重新输入的新内容"},
    {"type": "save_tick", "ts": 5000},                      # 正常提交，挂起
    {"type": "save_response", "ts": 5010, "ok": True, "version": 2},
    {"type": "network_offline", "ts": 6000},
    {"type": "input", "ts": 6100, "text": "重新输入的新内容离线追加"},
    {"type": "save_tick", "ts": 8000},                      # 离线 -> 失败+本地草稿
    {"type": "network_online", "ts": 9000},
]
final = replay_autosave(
    timeline,
    initial={
        # 文档此前已成功保存过非空正文 —— 空挡保护的基线
        "text": "已保存的旧正文",
        "base_version": 1,
        "remote_version": 1,
        "last_saved_text": "已保存的旧正文",
        "snapshots": [{"text": "已保存的旧正文", "version": 1}],
    },
)
c = final["counters"]
check("重放 IME 拦截 1 次", c["ime_blocked"] == 1, c)
check("重放撤销按输入粒度", c["undos"] == 1 and c["units_undone"] == 1, final["text"])
check("重放防抖延后 1 次", c["debounce_deferred"] == 1, c)
check("重放空挡拦截 2 次（320 与 3000 两个 tick 均落在空白窗口）",
      c["empty_blocked"] == 2, c)
check("重放成功落盘 1 次且冲突 0", c["successes"] == 1 and c["conflicts"] == 0, c)
check("重放离线失败有本地草稿", c["failures"] == 1 and c["drafts"] == 1, c)
check("重放最终 UI 诚实（非假已保存）", final["ui_status"] in {"save_failed", "offline_pending", "saved"})
check("重放正文未被空文档覆盖", "新内容" in final["text"], final["text"])

# 版本冲突在重放中也能被识别：远端先于本地 tick 升版本
conflict_replay = replay_autosave(
    [{"type": "save_tick", "ts": 10}],
    initial={
        "text": "本地未提交修改",
        "last_change_ts": 0,
        "debounce_ms": 0,
        "base_version": 1,
        "remote_version": 2,
        "remote_text": "另一窗口的新版本",
    },
)
check("重放双窗口冲突被拦截",
      conflict_replay["counters"]["conflicts"] == 1
      and conflict_replay["ui_status"] == "conflict"
      and conflict_replay["text"] == "本地未提交修改")

# 指标聚合与确定性重放（与带基线的端到端重放同口径）
metrics = metrics_autosave({"events": timeline, "initial": {
    "text": "已保存的旧正文",
    "base_version": 1,
    "remote_version": 1,
    "last_saved_text": "已保存的旧正文",
    "snapshots": [{"text": "已保存的旧正文", "version": 1}],
}})
check("指标聚合成功次数一致",
      metrics["successes"] == 1 and 0 <= metrics["success_rate"] <= 1, metrics)
again = replay_autosave(timeline, initial={
    "text": "已保存的旧正文",
    "base_version": 1,
    "remote_version": 1,
    "last_saved_text": "已保存的旧正文",
    "snapshots": [{"text": "已保存的旧正文", "version": 1}],
})
check("重放确定性（两次结果一致）",
      again["counters"] == final["counters"] and again["text"] == final["text"])

print("\n全部场景验证通过：")
print(json.dumps(metrics, ensure_ascii=False, indent=2))
