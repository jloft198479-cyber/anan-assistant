# web/ —— 旧版「课堂网页窗」（已下线，非现行入口）

> **状态：过期留档，等待清理（2026-12-16 全链路校对登记为 B-01）。**

## 这是什么

早期的课堂形态：一个 1280×800 的网页窗，顶栏带课件标题、「模拟」徽标、形象切换，底部是聊天框
（`index.html` / `app.js` / `style.css`），配 `setup.html` 做 Key 填写页。当时的口径是
「按住 V 提问、空格下一页、PageUp/PageDown 翻页、F 全屏」。

## 为什么还在这儿

- 它是**桌宠形态之前**的产品形态。现行唯一入口是 `启动桌宠.cmd` → `main.py --pet`（Win32 分层窗口
  + 底部横条 + 字幕流，见 `pet.py` / `bar.py` / `composer.py`）。
- 网页这条链路（`main.py` 的非 `--pet` 分支 → `pywebview` → `web/index.html`）**代码仍能跑**，
  但已不是交付路径，里面的快捷键与文案（V 键、空格翻页、模拟徽标）都是旧口径，**不要照它写文档或教程**。
- `web/assets/characters/` 里除了桌宠共用的形象，还留着 `hamster/`（3 张 webp，无 `avatar.json`，
  所以不会出现在形象清单里，但会随包白带一份）。

## 现状口径看哪里

| 想知道 | 看 |
|---|---|
| 老师怎么用（唯一入口、快捷键、命令） | `packaging/使用说明.txt` |
| 真实 UI 与交互 | `src/digital_human/pet.py`、`bar.py`、`composer.py`、`settings_ui.py` |
| 产品定义 | `AGENTS.md` |
| 开发规程 | `docs/开发手册.md` |

## 若要清理（尚未执行）

需一并处理：`web/`（保留 `assets/characters/` 中被桌宠引用的形象）→ `main.py` 非 `--pet` 分支与
`app.py` / `JsApi` → `pyproject.toml` 的 `pywebview` 依赖 → `packaging/digital-human.spec` 的
`("web", "web")` → `tests/test_app.py` → `web/assets/characters/hamster/`。
这是一次「拆一整套」的清理，不是改文案，单独立项做。