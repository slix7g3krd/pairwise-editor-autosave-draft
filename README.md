# pairwise-editor-autosave-draft

## 领域

应用开发

## 主题

编辑器自动保存与草稿

## 说明

组合按输入法保护、撤销按输入粒度、冲突按版本比对、空档按防抖拦截、
失败按真实反馈、草稿按本地兜底。六条规则分别落在六个 `asv_*` 入口，
并由 `replay_autosave` 事件重放状态机串联验证。

## 目录

- `web/__init__.py`
- `web/autosave.py`：15 个入口，纯函数实现（本地草稿存储为可注入的 dict）
- `tests/test_autosave.py`：15 个参数化契约用例
- `scripts/verify_scenarios.py`：六个真实故障场景的端到端验证脚本
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
python -I scripts/verify_scenarios.py
```

初始状态：15 个用例全部失败；当前：15 个用例全部通过，32 项场景断言全部通过。
