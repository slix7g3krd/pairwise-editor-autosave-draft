# pairwise-editor-autosave-draft

## 领域

应用开发

## 主题

编辑器自动保存与草稿

## 说明

组合按输入法保护、撤销按输入粒度、冲突按版本比对。

## 目录

- `web/__init__.py`
- `web/autosave.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_autosave.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
